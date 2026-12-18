"""Multi-gameweek transfer planning as ONE mixed-integer linear program
(2026-09-19).

This project already solves the SINGLE-gameweek squad-selection problem
exactly, as a MILP (`optimization/squad.py::optimise_squad`, PuLP + CBC).
The MULTI-gameweek transfer problem - "which transfers, in which gameweek,
over the next H gameweeks" - was solved by a different method entirely:
`optimization/transfers.py::search_transfer_sequences`, a beam search. A
beam search is a heuristic. It keeps the `beam_width` best-looking partial
paths at each step and discards the rest, so it carries no optimality
guarantee at all: a sequence whose first move looks mediocre but whose
third move is decisive can be pruned before that third move is ever
enumerated. Production runs it at beam_width=5 with a continuation search
at width 3, and one real invocation takes minutes.

The published work on this problem (Bhattacharya et al., "A data-driven
framework for team selection in Fantasy Premier League", arXiv:2505.02170)
formulates it instead as a mixed-integer linear program over a rolling
multi-week horizon, which is also what the stronger public FPL solvers do.
That is what this module implements, against the SAME per-player, per-
gameweek expected-points primitive the beam search already uses
(`expected_points_window(..., from_event=t)`), so the two are directly
comparable rather than two different questions.

**This module does not replace the beam search.** It is registered as an
independent second opinion, in the same spirit as
`models/external_benchmark.py`'s Solio cross-check: when both planners are
run over the same horizon and pool, the MILP's objective value is a real
upper bound on what the beam search can achieve, so the gap between them is
a measurement of how much the heuristic is leaving on the table. Replacing
`search_transfer_sequences` outright is a separate decision that needs that
measurement first, not an assumption.

## What is modelled

Decision variables, for every player p in the pool and gameweek t in the
horizon:

- `x[p,t]`  - p is one of the 15 squad members at t
- `s[p,t]`  - p is one of the 11 starters at t
- `c[p,t]`  - p is captain at t
- `tin[p,t]`/`tout[p,t]` - p is transferred in/out at t

and per gameweek: `ft[t]` (free transfers available), `fuse[t]` (free
transfers actually consumed), `hits[t]` (transfers paid for at -4 each),
`bank[t]` (money in the bank, tenths).

Objective: maximise total expected points across the horizon - starters at
full weight, the captain counted a second time, bench members at
`squad.py`'s own bench weights - minus `HIT_COST` per paid transfer. This
is deliberately the same scoring convention `squad.py` uses for one
gameweek, extended over H of them.

Constraints: squad size 15 and per-position quotas every gameweek; at most
`rules.squad_team_limit` players per club; exactly 11 starters within the
real formation bounds from `element_types`; exactly one captain, who must
be a starter; squad continuity (`x[p,t] - x[p,t-1] == tin[p,t] -
tout[p,t]`), anchored at t0 by the real current squad; free-transfer
accounting with the real `min(carry + 1, cap)` rollover rule; and bank
continuity, never negative.

## What is NOT modelled, deliberately

- **Free hit.** Wildcard, bench boost and triple captain ARE modelled (see
  the chip block in `plan_transfers_milp`). Free hit is not, and it is not
  merely a harder objective term: the squad reverts the following gameweek,
  so squad continuity stops being a single chain and needs a parallel set of
  variables for the one-week team plus a restore constraint. Modelling it as
  "a wildcard that does not persist" would silently let the solver keep a
  free-hit squad forever. `MilpPlanResult.chips_modelled` reports exactly
  which chips a given solve considered, so a caller can never assume more
  than was actually done.
- **Selling-price rules.** FPL sells a player at purchase price plus half
  the rounded-down profit. This project stores no purchase price anywhere
  (checked: no `purchase_price`/`selling_price` column exists in any
  migration), so `search_transfer_sequences` already treats sell price as
  current price. This module makes the SAME approximation on purpose - a
  different one would make the two planners incomparable, which is the
  whole point of running them together.
- **Price changes over the horizon.** Prices are held at today's value.
  The beam search treats price movement as a tie-break nudge only, never a
  hard constraint, so again neither planner models it as money.
- **Anything stochastic.** The objective is expected points. Robustness and
  outcome distribution stay where they already live
  (`models/scenario_sampling.py`, `models/robustness.py`).

These are stated here rather than discovered later: a planner that silently
assumed any of them would produce a number that looks authoritative and
isn't.
"""
import logging
import sqlite3
import time
from dataclasses import dataclass

import pulp

from fpl_agent.models.expected_points import expected_points_window
from fpl_agent.models.rules import current_season, get_rule
from fpl_agent.optimization.squad import (
    _BENCH_GKP_WEIGHT,
    _BENCH_WEIGHT,
    PlayerCandidate,
    build_player_pool,
)
from fpl_agent.optimization.transfers import (
    HIT_COST,
    TransferSequence,
    TransferSequenceStep,
)

_logger = logging.getLogger("fpl_agent.milp_planner")

# Pool size per position, on top of whoever is already in the squad. The
# full league is ~660 players; at 8 gameweeks that is ~5k binaries for `x`
# alone before `s`/`c`/`tin`/`tout`, which CBC will not close in any time
# a dashboard can wait for. Restricting to the plausible transfer targets
# per position is the same move the beam search makes implicitly by only
# ever scoring a candidate shortlist - made explicit and configurable here.
_DEFAULT_POOL_PER_POSITION = 30

# CBC is given a wall-clock ceiling rather than being allowed to run to
# proven optimality. On a real 8-GW horizon it typically proves optimality
# in seconds; the cap exists so a pathological instance degrades to "best
# found so far, honestly labelled" instead of hanging a dashboard regen.
_DEFAULT_TIME_LIMIT_SECONDS = 120


@dataclass(frozen=True)
class MilpPlanResult:
    """A solved plan plus the provenance a caller needs to report it
    honestly. `status` is CBC's own status string ("Optimal", "Not
    Solved", "Infeasible", ...) - a caller must not present a
    non-Optimal result as a proven best plan, and `proven_optimal` says
    so directly rather than making every call site re-derive it."""
    sequence: TransferSequence | None
    status: str
    proven_optimal: bool
    objective_value: float | None
    horizon: int
    pool_size: int
    solve_seconds: float
    # Which chips this solve actually considered. An empty tuple means the
    # plan is transfer-only - never present it as chip-aware. Free hit is
    # never in here; see the chip block in plan_transfers_milp for why.
    chips_modelled: tuple[str, ...] = ()


def make_solver(time_limit_seconds: float):
    """CBC unless `FPL_MILP_SOLVER=highs` and HiGHS (`highspy`) is installed. Measured 2026-10-27 on the real squad: the
    five-gameweek plan solve took 1.1s on CBC and 4.0s on HiGHS (same proven optimum); an eleven-gameweek solve with the
    bench boost hit a 120s limit on both, HiGHS with the better incumbent (664.9 against 657.3). The week plan runs dozens
    of five-gameweek solves, so CBC stays the default."""
    import os

    if os.environ.get("FPL_MILP_SOLVER", "").lower() == "highs":
        try:
            solver = pulp.HiGHS(msg=False, timeLimit=time_limit_seconds)
            if solver.available():
                return solver
        except Exception:
            pass
    return pulp.PULP_CBC_CMD(msg=0, timeLimit=time_limit_seconds)


def _position_of(c: PlayerCandidate) -> str:
    return c.position


def _bench_weight_for(position: str, bench_weight: float | None) -> float:
    """Mirrors `squad.py::optimise_squad`'s own nested `_bench_weight_for`
    exactly, including its real special case: a benched goalkeeper is worth
    materially less than an outfield bench player, because he only ever
    scores if the starting keeper does not play at all."""
    if position == "GKP" and bench_weight is None:
        return _BENCH_GKP_WEIGHT
    return _BENCH_WEIGHT if bench_weight is None else bench_weight


# A same-club, same-role swap is allowed when the buy projects this much more over the rest of the horizon: twice the
# transfer bar, a judgement (Muharemović over Bogle, 4.6 over five gameweeks, was blocked).
SIDEWAYS_MARGIN = 3.0


def _gw_xp(conn: sqlite3.Connection, player_id: int, event: int, cache: dict) -> float:
    """The SAME primitive `transfers.py::_player_gw_ev` uses, with the same
    cache key shape, so a MILP plan and a beam plan scored over the same
    horizon are reading identical per-player numbers. Any divergence between
    the two planners is then a difference in SEARCH, never in valuation -
    which is the only thing that makes comparing them meaningful."""
    from fpl_agent.models.pundit_views import view_factor

    key = (player_id, event)
    if key not in cache:
        from fpl_agent.models.track_record import apply

        from fpl_agent.models.learned_correction import delta

        base = expected_points_window(conn, player_id, 1, from_event=event).total_median + delta(conn, player_id, event)
        cache[key] = apply(conn, player_id, max(0.0, base) * view_factor(conn, player_id, event))
    return cache[key]


HOLD_WEEKS = 3


def plan_transfers_milp(
    conn: sqlite3.Connection,
    squad_ids: list[int],
    free_transfers: int,
    bank_tenths: int,
    start_event: int,
    horizon_gw: int = 5,
    pool_per_position: int = _DEFAULT_POOL_PER_POSITION,
    bench_weight: float | None = None,
    time_limit_seconds: int = _DEFAULT_TIME_LIMIT_SECONDS,
    used_chip_names: frozenset[str] = frozenset(),
    model_chips: bool = True,
    xp_cache: dict | None = None,
    max_first_gw_transfers: int | None = None,
    sell_prices_tenths: dict[int, int] | None = None,
    league_pool: list[PlayerCandidate] | None = None,
    forced_in_first: frozenset[int] = frozenset(),
    forced_out_first: frozenset[int] = frozenset(),
    transfer_penalty: float = 0.0,
    xp_scale: dict[int, float] | None = None,
    evidence_matches: dict[int, int] | None = None,
    evidence_k: float = 0.0,
    sell_penalty: dict[int, float] | None = None,
    buy_penalty: dict[int, float] | None = None,
    wildcard_first: bool = False,
    terminal_value: dict[int, float] | None = None,
    sideways_ok: frozenset[int] | None = None,
    role_group: dict[int, str] | None = None,
    chip_fixed: dict[str, int] | None = None,
) -> MilpPlanResult:
    """Solve the whole horizon at once and return it as the same
    `TransferSequence` the beam search produces, so every existing consumer
    (`path_detail`, `checkpoint_breakdown`, the dashboard's plan rendering)
    reads it without modification.

    `squad_ids` must be the real current 15. `free_transfers`/`bank_tenths`
    are the real current state - this function never re-derives them, for
    the same reason the rest of the decision layer doesn't
    (`models/free_transfers.py` is the single source of truth).

    `max_first_gw_transfers` caps how many transfers the first gameweek may
    make (0 = roll now, keep planning). It is how a caller prices "act now"
    against "roll now" with the same solver instead of two different models.
    `sell_prices_tenths` overrides what an OWNED player raises when sold
    (FPL pays purchase price plus half the profit, not the current price);
    anything absent falls back to the current price. `forced_in_first`/
    `forced_out_first` pin first-gameweek moves already decided, so a caller can
    build a recommendation one move at a time and price each against the best
    plan that still contains the earlier ones. `transfer_penalty` charges every
    transfer that many points in the objective only (reported totals stay pure
    expected points), so a plan stops making moves that do not earn their keep.
    `xp_scale` multiplies chosen players' projections in every gameweek - a
    stress test asks what a plan is worth if one of them is simply worse than
    projected. `league_pool` lets a caller
    that solves the same horizon several times build the ~560-player pool once.
    """
    if len(squad_ids) != 15:
        return MilpPlanResult(None, f"Infeasible (squad has {len(squad_ids)} players, expected 15)",
                              False, None, horizon_gw, 0, 0.0)

    started = time.monotonic()
    cache = xp_cache if xp_cache is not None else {}
    season = current_season(conn)
    club_limit = get_rule(conn, season, "rules.squad_team_limit", 3)
    ft_cap = 1 + get_rule(conn, season, "rules.max_extra_free_transfers", default=4)

    position_requirements = {
        r["singular_name_short"]: r["squad_select"]
        for r in conn.execute("SELECT singular_name_short, squad_select FROM element_types").fetchall()
    }
    play_bounds = {
        r["singular_name_short"]: (r["squad_min_play"], r["squad_max_play"])
        for r in conn.execute("SELECT singular_name_short, squad_min_play, squad_max_play FROM element_types").fetchall()
    }

    events = list(range(start_event, start_event + horizon_gw))

    # Pool = everyone currently owned (they must be representable at t0, and
    # a plan that cannot express "keep this player" is not a plan) plus the
    # strongest transfer targets per position.
    owned = set(squad_ids)
    league = league_pool if league_pool is not None else build_player_pool(conn, n_gw=horizon_gw)
    by_id = {c.player_id: c for c in league}
    pool: list[PlayerCandidate] = [c for c in league if c.player_id in owned]
    missing_owned = owned - {c.player_id for c in pool}
    if missing_owned:
        # A squad member filtered out of the league pool (injured, flagged,
        # low start confidence) still has to exist as a variable or the
        # model cannot represent the real starting position.
        from fpl_agent.optimization.squad import build_player_pool_for_ids
        pool.extend(build_player_pool_for_ids(conn, missing_owned, start_event))
    for position in position_requirements:
        ranked = sorted(
            (c for c in league if c.position == position and c.player_id not in owned),
            key=lambda c: c.xp, reverse=True,
        )
        pool.extend(ranked[:pool_per_position])
    # A player forced in has to exist as a variable; outside the top of his position he would otherwise be silently
    # dropped and the constraint skipped (found 2026-11-02: "get me Rice" returned routes without Rice).
    pool.extend(c for c in league if c.player_id in forced_in_first)

    pool = list({c.player_id: c for c in pool}.values())
    if any(p not in {c.player_id for c in pool} for p in forced_in_first):
        return MilpPlanResult(None, "Infeasible (a forced player is not in the buyable pool)",
                              False, None, horizon_gw, len(pool), time.monotonic() - started)
    if len(pool) < 15:
        return MilpPlanResult(None, "Infeasible (pool smaller than a legal squad)",
                              False, None, horizon_gw, len(pool), time.monotonic() - started)

    xp = {
        (c.player_id, t): _gw_xp(conn, c.player_id, t, cache) * (xp_scale or {}).get(c.player_id, 1.0)
        for c in pool for t in events
    }
    # Evidence shrink (objective only, like `transfer_penalty`; reported totals stay pure expected points): each value is
    # pulled toward its position's league-wide average for a gameweek by k / (n + k), n = the player's matches with
    # minutes in the last 380 days. The optimizer otherwise favours whoever looks best, and a thin record looks best by
    # luck more often. See week_plan.EVIDENCE_K for the replay it rests on.
    obj = xp
    if evidence_matches is not None and evidence_k > 0:
        means: dict[str, list[float]] = {}
        for c in league:
            means.setdefault(c.position, []).append(c.xp / max(horizon_gw, 1))
        pos_mean = {k: sum(v) / len(v) for k, v in means.items() if v}
        position_of = {c.player_id: c.position for c in pool}
        obj = {}
        for (p, t), v in xp.items():
            n = evidence_matches.get(p, 0)
            w = n / (n + evidence_k)
            obj[(p, t)] = w * v + (1 - w) * pos_mean.get(position_of.get(p, ""), v)
    price = {c.player_id: c.price_tenths for c in pool}
    sell_price = {p: min((sell_prices_tenths or {}).get(p, price[p]), price[p]) for p in price}
    pos = {c.player_id: c.position for c in pool}
    club = {c.player_id: c.team_id for c in pool}
    ids = [c.player_id for c in pool]

    prob = pulp.LpProblem("fpl_multiweek_transfers", pulp.LpMaximize)

    x = {(p, t): pulp.LpVariable(f"x_{p}_{t}", cat="Binary") for p in ids for t in events}
    s = {(p, t): pulp.LpVariable(f"s_{p}_{t}", cat="Binary") for p in ids for t in events}
    cap = {(p, t): pulp.LpVariable(f"c_{p}_{t}", cat="Binary") for p in ids for t in events}
    tin = {(p, t): pulp.LpVariable(f"in_{p}_{t}", cat="Binary") for p in ids for t in events}
    tout = {(p, t): pulp.LpVariable(f"out_{p}_{t}", cat="Binary") for p in ids for t in events}

    ft = {t: pulp.LpVariable(f"ft_{t}", lowBound=0, upBound=ft_cap, cat="Integer") for t in events}
    fuse = {t: pulp.LpVariable(f"fuse_{t}", lowBound=0, upBound=ft_cap, cat="Integer") for t in events}
    hits = {t: pulp.LpVariable(f"hits_{t}", lowBound=0, cat="Integer") for t in events}
    bank = {t: pulp.LpVariable(f"bank_{t}", lowBound=0, cat="Continuous") for t in events}

    # --- chips -----------------------------------------------------------
    # Modelled: wildcard (waives this gameweek's hit cost entirely), bench
    # boost (the bench scores at full weight instead of its discount), and
    # triple captain (the captain counts a third time). Each is at most one
    # binary per gameweek, at most one use across the horizon, and at most
    # one chip in any single gameweek.
    #
    # FREE HIT IS NOT MODELLED. It is not a harder objective term - it is a
    # different problem: the squad reverts the following gameweek, so squad
    # continuity stops being a chain and needs a parallel set of variables
    # for the one-week team plus a restore constraint. Bolting it on as
    # "wildcard that does not persist" would silently let the solver keep a
    # free-hit squad forever, which is the kind of quiet modelling lie this
    # module's docstring exists to prevent. `chips_modelled` reports which
    # chips were actually considered rather than a bare True.
    chip_kinds = [c for c in ("wildcard", "bboost", "3xc") if c not in used_chip_names] if model_chips else []
    chip = {
        (k, t): pulp.LpVariable(f"chip_{k}_{t}", cat="Binary")
        for k in chip_kinds for t in events
    }
    # Triple-captain contribution: tcap[p,t] == cap[p,t] AND chip[3xc,t].
    # Standard AND linearisation - the >= leg is what stops the solver
    # claiming the bonus without actually playing the chip.
    tcap = {
        (p, t): pulp.LpVariable(f"tcap_{p}_{t}", cat="Binary")
        for p in ids for t in events
    } if "3xc" in chip_kinds else {}
    # Bench-boost contribution: bbp[p,t] == (p benched at t) AND chip[bboost,t].
    bbp = {
        (p, t): pulp.LpVariable(f"bbp_{p}_{t}", cat="Binary")
        for p in ids for t in events
    } if "bboost" in chip_kinds else {}

    for k in chip_kinds:
        prob += pulp.lpSum(chip[(k, t)] for t in events) <= 1
    # A chip the manager has already booked for a gameweek (chip_fixed {"bboost": 16}) is played there.
    for k, t in (chip_fixed or {}).items():
        if k in chip_kinds and t in events:
            prob += chip[(k, t)] == 1
    for t in events:
        if chip_kinds:
            prob += pulp.lpSum(chip[(k, t)] for k in chip_kinds) <= 1
        if "3xc" in chip_kinds:
            for p in ids:
                prob += tcap[(p, t)] <= cap[(p, t)]
                prob += tcap[(p, t)] <= chip[("3xc", t)]
                prob += tcap[(p, t)] >= cap[(p, t)] + chip[("3xc", t)] - 1
        if "bboost" in chip_kinds:
            for p in ids:
                prob += bbp[(p, t)] <= x[(p, t)] - s[(p, t)]
                prob += bbp[(p, t)] <= chip[("bboost", t)]
                prob += bbp[(p, t)] >= (x[(p, t)] - s[(p, t)]) + chip[("bboost", t)] - 1

    # --- objective -------------------------------------------------------
    # Starter at full xp, captain counted a second time (so a captained
    # starter scores 2x), bench at squad.py's own weights. Minus real hit
    # cost. Identical convention to optimise_squad, summed over the horizon.
    prob += (
        pulp.lpSum(obj[(p, t)] * s[(p, t)] for p in ids for t in events)
        + pulp.lpSum(obj[(p, t)] * cap[(p, t)] for p in ids for t in events)
        + pulp.lpSum(
            _bench_weight_for(pos[p], bench_weight) * obj[(p, t)] * (x[(p, t)] - s[(p, t)])
            for p in ids for t in events
        )
        # Triple captain: the captain already counts twice above, so this
        # adds the third helping only in the gameweek the chip is played.
        # Empty when the chip is unavailable or chips are off entirely -
        # `tcap`/`bbp` are not populated then, so the terms must not be
        # indexed at all rather than summed over an empty dict.
        + (pulp.lpSum(obj[(p, t)] * tcap[(p, t)] for p in ids for t in events) if tcap else 0)
        # Bench boost: the bench is already counted at its discount above,
        # so this tops it up to full value rather than double counting it.
        + (pulp.lpSum(
            (1.0 - _bench_weight_for(pos[p], bench_weight)) * obj[(p, t)] * bbp[(p, t)]
            for p in ids for t in events
        ) if bbp else 0)
        - HIT_COST * pulp.lpSum(hits[t] for t in events)
        - transfer_penalty * pulp.lpSum(tin[(p, t)] for p in ids for t in events)
        # The football eye's gate (objective only): selling a player the football read backs, or buying one it is
        # against, has to earn this much more (week_plan.EYE_PENALTY).
        - pulp.lpSum((sell_penalty or {}).get(p, 0.0) * tout[(p, t)] for p in ids for t in events if (sell_penalty or {}).get(p))
        - pulp.lpSum((buy_penalty or {}).get(p, 0.0) * tin[(p, t)] for p in ids for t in events if (buy_penalty or {}).get(p))
        # What the squad left at the end of the horizon is worth beyond it (objective only): without it a plan happily
        # ends holding players whose fixtures turn the week after the window closes.
        + pulp.lpSum(v * x[(p, events[-1])] for p, v in (terminal_value or {}).items() if p in pos)
    )

    for t in events:
        prob += pulp.lpSum(x[(p, t)] for p in ids) == 15
        prob += pulp.lpSum(s[(p, t)] for p in ids) == 11
        prob += pulp.lpSum(cap[(p, t)] for p in ids) == 1

        for position, required in position_requirements.items():
            prob += pulp.lpSum(x[(p, t)] for p in ids if pos[p] == position) == required
        for position, (min_play, max_play) in play_bounds.items():
            starters = pulp.lpSum(s[(p, t)] for p in ids if pos[p] == position)
            prob += starters >= min_play
            prob += starters <= max_play

        for team_id in {club[p] for p in ids}:
            prob += pulp.lpSum(x[(p, t)] for p in ids if club[p] == team_id) <= club_limit

        # No sideways swaps (2026-11-26, the manager: "why would I sell one Brighton defender for another?"): selling a
        # player and buying a team-mate in his position the same week is allowed only when the seller's own place is in
        # doubt (`sideways_ok`). Otherwise the two share a fixture and a defence, and the edge is projection noise.
        # A team-mate in another role is not a sideways swap (2026-12-15: Bogle, a full-back, for a Leeds centre-back
        # who earns defensive-contribution points most weeks), so the groups are by role where the role engine knows it.
        if sideways_ok is not None:
            role = {p: (role_group or {}).get(p) or pos[p] for p in ids}
            for team_id, position in {(club[p], role[p]) for p in ids}:
                group = [p for p in ids if club[p] == team_id and role[p] == position]
                sellers = [p for p in group if p in owned and p not in sideways_ok]
                if sellers and len(group) > 1:
                    for q in sellers:
                        # Unless the team-mate is much better from here to the horizon (2026-12-18, the manager: "change
                        # it if it's much better than what is in my team"): then the edge is more than noise.
                        rest_q = sum(xp[(q, u)] for u in events if u >= t)
                        blocked = [p for p in group if p != q
                                   and sum(xp[(p, u)] for u in events if u >= t) - rest_q < SIDEWAYS_MARGIN]
                        if blocked:
                            prob += tout[(q, t)] + pulp.lpSum(tin[(p, t)] for p in blocked) <= 1

        for p in ids:
            prob += cap[(p, t)] <= s[(p, t)]
            prob += s[(p, t)] <= x[(p, t)]
            # A player can never be bought and sold in the same gameweek -
            # without this the model can manufacture free transfer churn.
            prob += tin[(p, t)] + tout[(p, t)] <= 1

    # --- squad continuity ------------------------------------------------
    for i, t in enumerate(events):
        for p in ids:
            prev = (1 if p in owned else 0) if i == 0 else x[(p, events[i - 1])]
            prob += x[(p, t)] - prev == tin[(p, t)] - tout[(p, t)]
            # A player bought is kept at least HOLD_WEEKS gameweeks (2026-11-26: the road ahead bought Van Hecke in
            # GW13 and sold him in GW14 - churn no manager would make, and a sign the earlier buy was noise).
            for j in range(max(0, i - HOLD_WEEKS + 1), i):
                prob += tin[(p, events[j])] + tout[(p, t)] <= 1

    # --- free transfers, hits, bank --------------------------------------
    for i, t in enumerate(events):
        transfers_t = pulp.lpSum(tin[(p, t)] for p in ids)
        if i == 0 and max_first_gw_transfers is not None:
            prob += transfers_t <= max_first_gw_transfers
        if i == 0:
            for p in forced_in_first:
                if (p, t) in tin:
                    prob += tin[(p, t)] == 1
            for p in forced_out_first:
                if (p, t) in tout:
                    prob += tout[(p, t)] == 1

        # fuse = min(transfers, ft). Both <= constraints are stated; the
        # objective does the rest, because every unit of fuse the solver
        # can legally claim removes a -4 hit, so it is always pushed to the
        # binding value rather than left slack.
        prob += fuse[t] <= transfers_t
        prob += fuse[t] <= ft[t]
        # Wildcard waives the hit entirely for its gameweek. big_m only has
        # to dominate the largest transfer count a legal squad can make in
        # one week (15 - a full rebuild), so it is tight rather than the
        # arbitrary huge constant that makes a MILP relax badly.
        if i == 0 and wildcard_first:
            # A wildcard (or free hit) drafted for the first gameweek of the solve: any number of moves, no hit.
            prob += hits[t] >= 0
        elif "wildcard" in chip_kinds:
            prob += hits[t] >= transfers_t - fuse[t] - 15 * chip[("wildcard", t)]
        else:
            prob += hits[t] >= transfers_t - fuse[t]

        if i == 0:
            prob += ft[t] == min(free_transfers, ft_cap)
        else:
            prev_t = events[i - 1]
            # ft_next = min(cap, ft_prev - fuse_prev + 1). Stated as two
            # upper bounds: ft is only ever beneficial (it buys future
            # transfers without a hit), so the solver pushes it up to
            # whichever bound binds, which is exactly the real rule.
            prob += ft[t] <= ft_cap
            prob += ft[t] <= ft[prev_t] - fuse[prev_t] + 1
            if i == 1 and wildcard_first:
                prob += ft[t] <= 1
            # A wildcard BURNS whatever free transfers were banked: FPL
            # gives you exactly one the following gameweek, regardless of
            # how many you had saved. Without this the rollover above is
            # unconstrained during a wildcard week - the solver has no
            # reason to spend `fuse` when hits are already waived, so it
            # banks the lot and walks into the next gameweek with a full
            # allowance it never earned. Confirmed live before this fix: a
            # GW6 wildcard making 10 transfers still reported ft=5 at GW7,
            # inflating the whole chips-on plan.
            if "wildcard" in chip_kinds:
                prob += ft[t] <= 1 + (ft_cap - 1) * (1 - chip[("wildcard", prev_t)])

        spend = pulp.lpSum(price[p] * tin[(p, t)] for p in ids)
        raised = pulp.lpSum(sell_price[p] * tout[(p, t)] for p in ids)
        prev_bank = bank_tenths if i == 0 else bank[events[i - 1]]
        prob += bank[t] == prev_bank + raised - spend

    solver = make_solver(time_limit_seconds)
    solve_started = time.monotonic()
    prob.solve(solver)
    status = pulp.LpStatus[prob.status]
    solve_seconds = time.monotonic() - started
    cbc_seconds = time.monotonic() - solve_started

    # CBC reports LpStatus "Optimal" even when it stopped on the time limit
    # and returned only its best incumbent (confirmed live 2026-09-19: a
    # 240s-limited chips solve ran 247s, reported "Optimal", and returned a
    # HIGHER objective than the same model with an ADDITIONAL constraint -
    # impossible for a true optimum, since a tighter feasible set cannot
    # raise a maximum). Trusting that status would publish a heuristic
    # answer under an exactness claim, which is the one thing this module
    # must never do. Treat a solve that ran to the limit as unproven.
    hit_time_limit = cbc_seconds >= time_limit_seconds * 0.98
    proven_optimal = status == "Optimal" and not hit_time_limit
    if status == "Optimal" and hit_time_limit:
        status = "Optimal (unproven - stopped at time limit)"
        _logger.info(
            "milp planner: CBC stopped at the %ss limit; reporting its incumbent as NOT proven optimal",
            time_limit_seconds,
        )

    if not status.startswith("Optimal") or prob.objective is None:
        return MilpPlanResult(None, status, False, None, horizon_gw, len(pool), solve_seconds)

    objective_value = float(pulp.value(prob.objective))
    sequence = _sequence_from_solution(
        conn, ids, events, x, s, cap, tin, tout, hits, bank, ft, xp, pos, by_id, owned, bench_weight,
        chip=chip, chip_kinds=chip_kinds, tcap=tcap, bbp=bbp,
    )
    return MilpPlanResult(
        sequence=sequence,
        status=status,
        proven_optimal=proven_optimal,
        objective_value=round(objective_value, 2),
        horizon=horizon_gw,
        pool_size=len(pool),
        solve_seconds=round(solve_seconds, 2),
        chips_modelled=tuple(chip_kinds),
    )


def _name_of(conn: sqlite3.Connection, player_id: int, by_id: dict) -> str:
    c = by_id.get(player_id)
    if c is not None:
        return c.web_name
    row = conn.execute("SELECT web_name FROM players WHERE id=?", (player_id,)).fetchone()
    return row["web_name"] if row else str(player_id)


def _pair_by_position(outs: list[int], ins: list[int], pos: dict[int, str]) -> list[tuple[int, int]]:
    """Squad composition is fixed at every gameweek, so within one gameweek the
    players sold and bought balance exactly by position. Pairing them by player
    id instead reads as "sold a goalkeeper, bought a midfielder" - a nonsense
    transfer that was never made."""
    remaining = list(ins)
    pairs: list[tuple[int, int]] = []
    for p_out in outs:
        match = next((i for i in remaining if pos[i] == pos[p_out]), None)
        if match is None:
            match = remaining[0]
        remaining.remove(match)
        pairs.append((p_out, match))
    return pairs


def _sequence_from_solution(
    conn, ids, events, x, s, cap, tin, tout, hits, bank, ft, xp, pos, by_id, owned, bench_weight,
    chip=None, chip_kinds=(), tcap=None, bbp=None,
) -> TransferSequence:
    """Rebuild the solver's answer as a `TransferSequence`.

    `gw_ev` per step follows the same contract `transfers.py` documents:
    each step's own post-hit-cost contribution, such that summing them
    reproduces `total_net_ev` exactly. A gameweek with two transfers in it
    becomes two steps sharing that gameweek, with the gameweek's EV and hit
    cost attributed to the first of them, so the sum stays exact rather
    than being double counted.
    """
    def on(var) -> bool:
        return pulp.value(var) is not None and pulp.value(var) > 0.5

    steps: list[TransferSequenceStep] = []
    total_ev = 0.0
    total_hits = 0.0
    squad_prev = set(owned)
    chips_played: list[str] = []

    for t in events:
        squad_t = {p for p in ids if on(x[(p, t)])}
        chip_here = next(
            (k for k in chip_kinds if chip is not None and on(chip[(k, t)])), None
        )
        if chip_here is not None:
            chips_played.append(chip_here)
        bb_here = chip_here == "bboost"
        tc_here = chip_here == "3xc"
        gw_ev = sum(
            xp[(p, t)] * (
                1.0 if on(s[(p, t)])
                # Bench boost pays the bench in full for this gameweek only.
                else (1.0 if bb_here else _bench_weight_for(pos[p], bench_weight))
            )
            # Captain counts twice normally, three times under triple captain.
            + (xp[(p, t)] * (2.0 if tc_here else 1.0) if on(cap[(p, t)]) else 0.0)
            for p in squad_t
        )
        gw_hits = float(pulp.value(hits[t]) or 0.0)
        total_ev += gw_ev
        total_hits += gw_hits * HIT_COST

        ins = sorted(p for p in ids if on(tin[(p, t)]))
        outs = sorted(p for p in ids if on(tout[(p, t)]))
        net_gw_ev = gw_ev - gw_hits * HIT_COST

        if not ins and not outs:
            steps.append(TransferSequenceStep(
                event=t, player_out_id=None, player_out_name=None,
                player_in_id=None, player_in_name=None, uses_hit=False,
                chip_played=chip_here,
                resulting_squad_ids=tuple(sorted(squad_t)), gw_ev=round(net_gw_ev, 2),
            ))
        else:
            paired = _pair_by_position(outs, ins, pos)
            for idx, (p_out, p_in) in enumerate(paired):
                steps.append(TransferSequenceStep(
                    event=t,
                    player_out_id=p_out, player_out_name=_name_of(conn, p_out, by_id),
                    player_in_id=p_in, player_in_name=_name_of(conn, p_in, by_id),
                    uses_hit=gw_hits > 0,
                    chip_played=chip_here if idx == 0 else None,
                    resulting_squad_ids=tuple(sorted(squad_t)),
                    # Attribute the gameweek's whole net contribution to its
                    # first step so sum(step.gw_ev) == total_net_ev holds.
                    gw_ev=round(net_gw_ev, 2) if idx == 0 else 0.0,
                ))
        squad_prev = squad_t

    final_event = events[-1]
    return TransferSequence(
        steps=tuple(steps),
        final_squad_ids=tuple(sorted(squad_prev)),
        final_free_transfers=int(pulp.value(ft[final_event]) or 0),
        final_bank_tenths=int(round(float(pulp.value(bank[final_event]) or 0.0))),
        total_net_ev=round(total_ev - total_hits, 2),
        tiebreak_adjustment=0.0,  # the MILP takes no tie-break nudges at all
        chips_used=tuple(chips_played),
    )
