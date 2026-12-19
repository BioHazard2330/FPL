"""This gameweek's transfer decision, planned as a set rather than a single swap.

The beam search behind `strategic_planner.py` makes at most one transfer per
gameweek. A manager sitting on five free transfers (the cap) was therefore
handed one swap worth a point or two, while the planner's own cross-check
showed the exact solver finding 13-29 more points over five gameweeks. Rolling
at the cap also throws a transfer away, which no single-swap planner can say.

This module asks the question the manager is actually facing: given the real
squad, free transfers and bank, which moves do I make this gameweek, and what
does each one earn? It uses `milp_planner` for the arithmetic (squad rules,
free-transfer rollover with the cap, hit costs, XI selection) and builds the
answer one move at a time:

1. Price rolling this gameweek and re-planning optimally from the next.
2. Add the single best first-gameweek transfer to that. Then force it, and add
   the best second one on top. Repeat while the move still earns its keep.

Each move therefore has a marginal value measured against the best plan that
already contains the moves before it, and the list is nested: stopping early
never changes the moves above the stopping point.

Assumptions, stated rather than discovered later:
- `MIN_MOVE_GAIN` (points over the horizon, net of any hit) is the least a move
  must add to be recommended. It is a judgement, not a fitted value: the
  model's measured per-player error is 2.8 points, so a move worth a single
  point over five gameweeks is indistinguishable from nothing.
- Projections are the same per-gameweek expected points the beam search uses,
  including the start-probability discount, so any disagreement between the two
  planners is search, not valuation.
- Sell prices use the current price. FPL pays purchase price plus half the
  profit, and this project cannot read purchase prices reliably, so
  `affordability` reports whether the plan still fits under the strictest
  reconstruction available.
- Captain: the top projection takes the armband unless another starter is within
  `CAPTAIN_TIE_BAND` points of it, in which case the one whose points come more
  from goals and assists does. A doubled appearance or clean-sheet point is the
  least valuable thing a captain can return.
- Lineup: the manager's current eleven is kept wherever a better player at the
  same position is ahead by less than `LINEUP_MIN_SWAP_GAIN` expected points. A
  tenth of a point is not a reason to rebuild a lineup, and a tool that says
  otherwise is not credible about the swaps that matter.
- The road ahead (`LONG_HORIZON_GW` gameweeks) is the same solver with each
  transfer charged `MIN_MOVE_GAIN` in the objective, so a later week makes a
  move only if it would earn the same bar this week's moves had to. It is a
  projection of how this week's plan continues, never a set of decisions.
- Chips are not part of the decision. Free hit is never modelled; wildcard,
  bench boost and triple captain are left to `chips.py`.
"""
import json
import logging
import sqlite3
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone

from fpl_agent.models.projection_memo import scoped
from fpl_agent.database.decisions import latest_decision_of_type, log_decision
from fpl_agent.optimization.locked_squad import LockedSquadState, get_locked_squad
from fpl_agent.optimization.milp_planner import plan_transfers_milp
from fpl_agent.optimization.squad import _BENCH_WEIGHT, PlayerCandidate, build_player_pool, resolve_projected_xi

_logger = logging.getLogger("fpl_agent.week_plan")

def assumptions(min_move_gain: float, horizon: int, mae: float | None) -> list[str]:
    """What the plan rests on, in the words the ADVANCED screen shows. The
    measured error is passed in rather than written here, so the text can never
    quote a number the calibration table has since moved off."""
    error = (
        f"the model's measured error is {mae:.1f} points per player per gameweek" if mae is not None
        else "there are too few settled predictions to measure the model's error yet"
    )
    return [
        f"A transfer has to add {min_move_gain:g} points over {horizon} gameweeks to be recommended. That is a judgement, "
        f"not a fitted number: {error}.",
        "Sell prices are current prices. FPL pays purchase price plus half the rise, which this project cannot read "
        "reliably, so the plan reports whether it still fits under the strictest reading.",
        "Every projection comes from the one model. Solio's is shown beside the player coming in as a check and never feeds it.",
        "A predicted start percentage is blended half and half with the player's own record of 60-minute matches for the "
        "next gameweek, and less for each gameweek after (fitted on 216 finished team matches; it can raise a chance the "
        "record undersells, never past an injury doubt).",
        f"The moves are judged by points over {horizon} gameweeks. Price changes, double gameweeks not yet announced and "
        "chips are outside the decision.",
    ]


DECISION_TYPE = "week_plan"
HORIZON_GW = 5
MIN_MOVE_GAIN = 1.5
POOL_PER_POSITION = 25
SOLVE_SECONDS = 60
CAPTAIN_TIE_BAND = 0.5
LINEUP_MIN_SWAP_GAIN = 0.4
LONG_HORIZON_GW = 8
FREE_TRANSFER_CAP = 5


@dataclass(frozen=True)
class PlayerRef:
    player_id: int
    name: str
    position: str
    team_short: str
    team_id: int
    price_tenths: int
    xp_next: float
    xp_horizon: float
    start_percent: int | None
    price_trend: str
    solio_next: float | None
    duties: list[str] = field(default_factory=list)
    match_analysis_xp: float = 0.0
    price_p_rise: float | None = None
    price_p_fall: float | None = None
    xp_by_gw: list[float] = field(default_factory=list)


@dataclass(frozen=True)
class MoveStress:
    gain_with_others: float
    gain_if_half: float
    breakeven_drop_pct: float | None
    survives_half: bool


@dataclass(frozen=True)
class Alternative:
    out: PlayerRef
    into: PlayerRef
    gain: float
    cost_tenths: int


@dataclass(frozen=True)
class PlannedMove:
    out: PlayerRef
    into: PlayerRef
    gain: float
    cost_tenths: int
    stress: MoveStress | None = None
    timing: str = "any"
    timing_note: str = ""
    alternatives: list[Alternative] = field(default_factory=list)
    confidence: dict | None = None


@dataclass(frozen=True)
class LineupPlayer:
    player_id: int
    name: str
    position: str
    team_short: str
    team_id: int
    xp: float
    start_percent: int | None
    floor: float | None = None
    ceiling: float | None = None


@dataclass(frozen=True)
class Lineup:
    starting: list[LineupPlayer]
    bench: list[LineupPlayer]
    captain_id: int | None
    vice_id: int | None
    xp_total: float
    captain_note: str | None = None
    bench_gain: float | None = None


@dataclass(frozen=True)
class CurveStep:
    moves: int
    total: float
    gain_vs_roll: float


@dataclass(frozen=True)
class WeekPlan:
    event: int
    horizon: int
    free_transfers: int
    free_transfers_known: bool
    bank_tenths: int
    roll_total: float
    plan_total: float
    gain_vs_roll: float
    moves: list[PlannedMove]
    declined: list[PlannedMove]
    curve: list[CurveStep]
    ft_after: int
    bank_after_tenths: int
    affordability: str
    lineup_now: Lineup
    lineup_after: Lineup
    lineup_set_by_you: Lineup | None
    road_ahead: dict | None
    chip_outlook: dict
    solver: dict
    proven_optimal: bool
    min_move_gain: float
    squad_ids: list[int]
    computed_at: str
    notes: list[str] = field(default_factory=list)
    captain_ladder: list[dict] = field(default_factory=list)
    team_outlook: dict = field(default_factory=dict)
    calibration: str = ""
    matches_finished: int = 0
    eye: dict = field(default_factory=dict)
    xp_index: dict = field(default_factory=dict)
    changes: dict | None = None
    rank: dict | None = None


SOFT_REFRESH_MINUTES = 10


def finished_match_count(conn: sqlite3.Connection) -> int:
    """Premier League matches whose final whistle has been read. Every result changes team strength, form, minutes and
    availability, so the plan is rebuilt as the count grows rather than waiting for its timer."""
    return conn.execute("SELECT COUNT(*) AS n FROM match_intelligence WHERE status = 'FULL_TIME' AND competition = 'Premier League'").fetchone()["n"]


def new_results_since(conn: sqlite3.Connection, detail: dict) -> int:
    """Matches finished since the plan was made; zero for a plan stored before the count was kept."""
    if "matches_finished" not in detail:
        return 0
    return max(0, finished_match_count(conn) - int(detail["matches_finished"]))


def calibration_id(conn: sqlite3.Connection | None = None) -> str:
    """Identifies what changes a projection without changing any input row: the qualitative adjustment sizes, the projection
    model version and, with `conn`, the pundit views in force. A stored plan made under a different id is rebuilt."""
    from fpl_agent.models.expected_points import MODEL_VERSION, PROJECTION_REVISION
    from fpl_agent.models.pundit_views import signature
    from fpl_agent.models.qualitative_feed import CALIBRATED_FRACTIONS, MAX_ADJUSTMENT_FRACTION

    sizes = ",".join(f"{s}:{d}={v}" for (s, d), v in sorted(CALIBRATED_FRACTIONS.items()))
    from fpl_agent.models.track_record import K as TRACK_K, ROT

    tuned = ""
    if conn is not None:
        from fpl_agent.models.self_tuning import sizes as tuned_sizes

        t = tuned_sizes(conn)
        TRACK_K, ROT = t.get("track", TRACK_K), t.get("rot", ROT)
        tuned = (f"|eye={t['eye']}" if t.get("eye") else "") + (f"|form={t['form']}" if t.get("form") else "")             + (f"|evk={t['evidence_k']}" if t.get("evidence_k", 3) != 3 else "")
    base = f"{MODEL_VERSION}|{PROJECTION_REVISION}|{sizes}|default={MAX_ADJUSTMENT_FRACTION}|track={TRACK_K}|rot={ROT}{tuned}"
    views = signature(conn) if conn is not None else ""
    booked = chip_booking(conn) if conn is not None else {}
    if conn is not None:
        from fpl_agent.models.learned_correction import tag

        base += f"|{tag(conn)}" if tag(conn) else ""
    base += f"|chips={json.dumps(booked, sort_keys=True)}" if booked else ""
    return f"{base}|views={views}" if views else base


def _start_percents(conn: sqlite3.Connection, ids: set[int]) -> dict[int, int]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT player_id, start_percent FROM player_start_probability WHERE player_id IN ({marks})", tuple(ids),
    ).fetchall()
    return {r["player_id"]: r["start_percent"] for r in rows}


def _solio_next(conn: sqlite3.Connection, ids: set[int]) -> dict[int, float]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT player_id, pr_points FROM solio_player_projection WHERE snapshot_id="
        f"(SELECT MAX(id) FROM solio_snapshot) AND player_id IN ({marks})", tuple(ids),
    ).fetchall()
    return {r["player_id"]: r["pr_points"] for r in rows if r["pr_points"] is not None}


def _set_piece_duties(conn: sqlite3.Connection, ids: set[int]) -> dict[int, list[str]]:
    """First-choice set-piece duties, from the FPL site's own set-piece notes. A
    penalty taker is worth roughly half a point a match on his own, and a player
    whose duty changed this month has no history in the goal-share a projection
    is built from, so the model cannot see it - the plan shows it instead."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT player_id, penalties_order, corners_order, direct_fk_order FROM player_setpiece_history "
        f"WHERE valid_until IS NULL AND player_id IN ({marks})", tuple(ids),
    ).fetchall()
    out: dict[int, list[str]] = {}
    for r in rows:
        duties = [
            label for label, order in (
                ("penalties", r["penalties_order"]), ("free kicks", r["direct_fk_order"]), ("corners", r["corners_order"]),
            ) if order == 1
        ]
        if duties:
            out[r["player_id"]] = duties
    return out


def _price_trends(conn: sqlite3.Connection, ids: set[int]) -> dict[int, str]:
    from fpl_agent.models.price_forecast import classify_price_change

    return {pid: classify_price_change(conn, pid).direction for pid in ids}


def _price_probabilities(conn: sqlite3.Connection, ids: set[int]) -> dict[int, tuple[float | None, float | None]]:
    from fpl_agent.models.price_forecast import classify_price_change

    out = {}
    for pid in ids:
        f = classify_price_change(conn, pid)
        if f.calibrated:
            out[pid] = (f.p_rise, f.p_fall)
    return out


def pick_captains(starting: list[PlayerCandidate], xp_cache: dict, event: int):
    ranked = sorted(starting, key=lambda c: c.xp, reverse=True)
    if not ranked:
        return None, None

    def attacking(c: PlayerCandidate) -> float:
        projection = xp_cache.get((c.player_id, event))
        parts = getattr(projection, "components", None)
        return (parts.goals + parts.assists) if parts is not None else 0.0

    contenders = [c for c in ranked if ranked[0].xp - c.xp <= CAPTAIN_TIE_BAND]
    captain = max(contenders, key=lambda c: (attacking(c), c.xp))
    others = [c for c in ranked if c.player_id != captain.player_id]
    vice = next((c for c in others if c.team_id != captain.team_id), others[0] if others else None)
    return captain, vice


def prefer_current_eleven(
    starting: list[PlayerCandidate], bench: list[PlayerCandidate], current_ids: set[int],
    min_gain: float = LINEUP_MIN_SWAP_GAIN,
) -> tuple[list[PlayerCandidate], list[PlayerCandidate]]:
    start, benched = list(starting), list(bench)
    for incoming in sorted((c for c in start if c.player_id not in current_ids), key=lambda c: c.xp):
        keepers = [
            b for b in benched
            if b.player_id in current_ids and b.position == incoming.position and incoming.xp - b.xp < min_gain
        ]
        if keepers:
            restored = max(keepers, key=lambda c: c.xp)
            start[start.index(incoming)] = restored
            benched[benched.index(restored)] = incoming
    return start, benched


# How much a transfer decision trusts a thin record (2026-10-29). The solver favours whoever projects best, and a player
# whose projection rests on little evidence is more often there by luck, so each value in the objective is pulled toward
# its position's league-wide average by k / (n + k) (reported totals stay pure expected points). n is the player's whole
# stored record: every match with minutes in any season we hold, plus his minutes abroad where a cross-league prior exists
# (as 90s). The first version counted only the last 380 days, which made a regular back from a loan abroad look unknown
# (N.Jackson: 65 Premier League matches in 2023-25 and a season at Bayern, counted as 7) - the manager caught it. Replayed
# with the fixture-reading plan over 2021-22 to 2025-26, three free transfers a round, career evidence: k 0 / 3 / 6 / 12 ->
# 7,301 / 7,351 / 7,325 / 7,299, k = 3 ahead in 4 of 5 seasons (+24, +5, +32, -26, +15). (The 380-day count scored 7,419
# but carries the loan blind spot.) A regular with 60 matches keeps 95% of his own value; a promoted player with eight
# keeps 73%.
EVIDENCE_K = 3.0


def _evidence_k(conn: sqlite3.Connection) -> float:
    """The thin-record shrink as refitted on this season's settled weeks (`self_tuning`), `EVIDENCE_K` as fallback."""
    try:
        from fpl_agent.models.self_tuning import sizes

        return float(sizes(conn).get("evidence_k", EVIDENCE_K))
    except Exception:
        return EVIDENCE_K


def evidence_matches(conn: sqlite3.Connection) -> dict[int, int]:
    """Each player's stored record in matches: every match with minutes in any season, plus 90s abroad from the
    cross-league priors."""
    out = {r[0]: r[1] for r in conn.execute(
        "SELECT player_id, COUNT(*) FROM player_match_stats_history WHERE minutes > 0 AND player_id IS NOT NULL GROUP BY player_id")}
    for r in conn.execute("SELECT player_id, SUM(minutes) FROM player_cross_league_prior WHERE player_id IS NOT NULL GROUP BY player_id"):
        out[r[0]] = out.get(r[0], 0) + int((r[1] or 0) / 90)
    return out


# The football eye's gate (2026-10-29, the manager's call: "the football eye needs to be very important, not just data").
# The football read (`models/football_read`) weighs a player's craft, chance volume, creation, duties, minutes and
# fixtures, each marked by whether that kind of evidence carries from match to match, into a verdict. Selling a player it
# backs, or buying one it is against, must earn EYE_PENALTY more than any other move (so 3.0 instead of 1.5 over the
# horizon), in this week's moves and on the road ahead. It only ever holds a move back, never forces one; there is no
# history of the verdicts to replay it on, so it is a judgement, and the GW report keeps score of what it blocked.
EYE_PENALTY = 1.5
MANAGER_BLOCK = 50.0


_SIDEWAYS: dict[tuple, tuple[float, frozenset[int]]] = {}


def _sideways_ok(conn: sqlite3.Connection, squad_ids) -> frozenset[int]:
    """Owned players whose place is in doubt (a red flag, or the start feed, starts or a fit regular against him): only
    they may be swapped for a team-mate in the same position (`milp_planner`'s no-sideways rule)."""
    import time

    key = (id(conn), tuple(sorted(squad_ids)))
    hit = _SIDEWAYS.get(key)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    from fpl_agent.models.move_checks import check_player

    out = set()
    for pid in squad_ids:
        try:
            flags = check_player(conn, pid)
        except Exception:
            continue
        if any(f["level"] == "red" or f["check"] in ("feed", "starts", "contest", "flagged") for f in flags):
            out.add(pid)
    got = frozenset(out)
    _SIDEWAYS[key] = (time.time(), got)
    return got


_ROLE_GROUP = {"CB": "CB", "FB": "FB", "WB": "FB", "DM": "CM", "CM": "CM", "AM": "AM", "W": "W", "ST": "ST", "GK": "GK"}
_ROLES: dict = {}


def _role_groups(conn: sqlite3.Connection, squad_ids) -> dict[int, str]:
    """Each player's role group (CB, FB, CM, AM, W, ST) at the clubs of the squad, from his usual slot this season; a
    player the role engine has no starts for is left out and grouped by FPL position."""
    import time

    key = (id(conn), tuple(sorted(squad_ids)))
    hit = _ROLES.get(key)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    try:
        from fpl_agent.models.roles import player_roles

        ids = [r[0] for r in conn.execute(
            f"SELECT id FROM players WHERE team_id IN (SELECT team_id FROM players WHERE id IN ({','.join('?' * len(squad_ids))}))",
            tuple(squad_ids))]
        got = {pid: _ROLE_GROUP.get(r["usual"].split("-")[0]) for pid, r in player_roles(conn, ids).items() if r.get("usual")}
        got = {k: v for k, v in got.items() if v}
    except Exception:
        _logger.exception("role groups failed - the sideways rule groups by FPL position")
        got = {}
    _ROLES[key] = (time.time(), got)
    return got


# The football read's verdict per player, kept two minutes: one plan build gates the same pool twice (2026-12-19: 1,296
# reads, 60 of 143 seconds).
_READ_LABELS: dict = {}
_READ_LABEL_SECONDS = 120


def eye_gates(conn: sqlite3.Connection, squad_ids: list[int] | set[int], pool: list,
              why: dict[int, list] | None = None) -> tuple[dict[int, float], dict[int, float], dict[int, str]]:
    """(sell penalties, buy penalties, verdict labels) from the football read of the squad and the candidate pool.
    `why`, if given, collects every buy gate that fired per candidate as [gate, penalty] (models/gate_ledger.py)."""

    def note(p: int, gate: str, pen: float) -> None:
        if why is not None:
            why.setdefault(p, []).append([gate, pen])
    from fpl_agent.models.football_read import football_read

    import time

    labels: dict[int, str] = {}
    db = conn.execute("PRAGMA database_list").fetchone()[2] or id(conn)
    now = time.monotonic()
    for pid in set(squad_ids) | {c.player_id for c in pool}:
        hit = _READ_LABELS.get((db, pid))
        if hit is not None and now - hit[0] < _READ_LABEL_SECONDS:
            labels[pid] = hit[1]
            continue
        try:
            labels[pid] = football_read(conn, pid)["verdict"]["label"]
        except Exception:
            continue
        _READ_LABELS[(db, pid)] = (now, labels[pid])
    squad = set(squad_ids)
    # The multi-lens verdict (models/verdict.py) decides protection: the football read backing a player on his expected
    # numbers no longer keeps him when his returns, value and track record say otherwise (2026-11-24: the plan kept
    # protecting Palmer, -1 to 8 points a week at £9.8m, because the read backed his expected output).
    try:
        from fpl_agent.models.verdict import build as build_verdicts

        verdicts = build_verdicts(conn, list(squad | {c.player_id for c in pool}), with_checks=False)
    except Exception:
        _logger.exception("verdicts failed - the football read gates alone")
        verdicts = {}
    sell = {}
    doubt = _sideways_ok(conn, list(squad))
    for p in squad:
        v = verdicts.get(p)
        if v is not None:
            if v["label"] == "Strong":
                # Tested the same day on this season (GW8-11): Strong-verdict players projected 3+ came in 0.93 under
                # their projection, Good ones 0.57 over, so a hard hold (tried for Silva's sake) was not kept; the
                # verdict protects at the eye gate's size, and only while his place is not in doubt.
                if p not in doubt:
                    sell[p] = EYE_PENALTY
        elif labels.get(p) == "backs him":
            sell[p] = EYE_PENALTY
    buy = {p: EYE_PENALTY for p, lab in labels.items() if p not in squad and lab == "against him"}
    for p in buy:
        note(p, "football read against", EYE_PENALTY)
    for p, v in verdicts.items():
        if p not in squad and v["label"] in ("Weak", "Avoid"):
            buy[p] = EYE_PENALTY
            note(p, "verdict " + v["label"], EYE_PENALTY)

    # The pundit's first look (models/pundit_engine, 2026-12-04, user: "look at how a player is actually doing + how the
    # team is functioning first, only then the math"): only a player who is starting, playing well over his last six
    # gameweeks (newest weighted most) in a unit that is working, and not outplayed for much less in his position, may
    # be bought; the solver chooses among those. Replayed GW7-13 on the top 150 projections a week: approved players beat
    # their frozen projection by +0.17, those refused on form, team or value fell 0.25 short, non-starters 0.73.
    # An owned player Flying and starting is held at twice the eye gate; one Quiet or worse loses protection.
    try:
        from fpl_agent.models.pundit_engine import buy_blocks, squad_reads

        for p in buy_blocks(conn, [c.player_id for c in pool], squad):
            buy[p] = max(buy.get(p, 0.0), MANAGER_BLOCK)
            note(p, "pundit would not sign", MANAGER_BLOCK)
        keep, release = squad_reads(conn, squad)
        for p in keep:
            sell[p] = max(sell.get(p, 0.0), 2 * EYE_PENALTY)
        for p in release - keep:
            sell.pop(p, None)
    except Exception:
        _logger.exception("pundit engine failed - the other gates stand")
    # The manager's own eye (models/eye_journal) overrides the read: rated +1 or better protects, -1 or worse unprotects
    # an owned player and gates a target.
    try:
        from fpl_agent.models.eye_journal import gate_adjustments

        protect, unprotect, block = gate_adjustments(conn)
        for p in protect & squad:
            sell[p] = EYE_PENALTY
        for p in unprotect & squad:
            sell.pop(p, None)
        # The manager's own "no" is final (2026-11-26): at EYE_PENALTY the plan kept routing to players he had turned
        # down by name (Odegaard, De Cuyper), so a -1 or worse read blocks the purchase outright.
        for p in block - squad:
            buy[p] = MANAGER_BLOCK
            note(p, "your eye: no", MANAGER_BLOCK)
    except Exception:
        _logger.exception("eye journal gate failed - the read's gate stands")
    # Pre-flight checks (models/move_checks.py): a candidate benched last match, flagged, or off the start feed is held
    # back the same way as one the read is against.
    try:
        from fpl_agent.models.move_checks import buy_gates

        for p, pen in buy_gates(conn, [c.player_id for c in pool], squad).items():
            buy[p] = max(buy.get(p, 0.0), pen)
            note(p, "pre-flight red" if pen > EYE_PENALTY else "pre-flight amber", pen)
    except Exception:
        _logger.exception("pre-flight checks failed - the read's gate stands")
    # The manager's own words (2026-11-27, `models/press_reads`): a target his manager has said will miss out is not
    # bought; one said to be a doubt or dropped must earn the bar twice. An owned player said to be out loses protection.
    try:
        from fpl_agent.models.press_reads import latest_label, reads as press_reads

        for p, entries in press_reads(conn).items():
            lab = latest_label(entries)
            if p in squad:
                if lab == "out":
                    sell.pop(p, None)
            elif lab == "out":
                buy[p] = max(buy.get(p, 0.0), MANAGER_BLOCK)
                note(p, "press: out", MANAGER_BLOCK)
            elif lab in ("doubt", "dropped"):
                buy[p] = max(buy.get(p, 0.0), EYE_PENALTY)
                note(p, "press: " + lab, EYE_PENALTY)
    except Exception:
        _logger.exception("press reads failed - the other gates stand")
    return sell, buy, labels


BENCH_TRIALS = 4000


def order_bench(
    starting: list[tuple[int, str]], keepers: list[int], outfield: list[tuple[int, str]],
    p_zero: dict[int, float], xp: dict[int, float], trials: int = BENCH_TRIALS, seed: int = 20261029,
) -> tuple[list[int], float, float]:
    """The outfield bench order that brings on the most expected points under FPL's automatic substitutions.

    Each trial draws who plays (a player sits out with his chance of no minutes) and applies `gw_review.automatic_subs`
    for every order of the outfield bench; a substitute who comes on scores his projection given that he plays
    (projection over the chance of minutes). Returns (best order, its expected bench points, the given order's). Common
    random numbers across orders, so the difference is the order's, not the draw's."""
    import itertools
    import random

    from fpl_agent.models.gw_review import automatic_subs

    rng = random.Random(seed)
    everyone = [pid for pid, _ in starting] + keepers + [pid for pid, _ in outfield]
    draws = [{pid: rng.random() >= p_zero.get(pid, 0.0) for pid in everyone} for _ in range(trials)]
    pos = dict(starting) | dict(outfield) | {k: "GKP" for k in keepers}
    if_played = {pid: xp.get(pid, 0.0) / max(1.0 - p_zero.get(pid, 0.0), 0.05) for pid in everyone}

    def value(order: tuple[int, ...]) -> float:
        total = 0.0
        for d in draws:
            if all(d[pid] for pid, _ in starting):
                continue
            squad = [{"player_id": pid, "position": pos[pid], "starting": True, "minutes": 90 if d[pid] else 0} for pid, _ in starting]
            squad += [{"player_id": pid, "position": pos[pid], "starting": False, "minutes": 90 if d[pid] else 0}
                      for pid in keepers + list(order)]
            total += sum(if_played[into] for _, into in automatic_subs(squad))
        return total / trials

    given = tuple(pid for pid, _ in outfield)
    scored = {order: value(order) for order in itertools.permutations(given)}
    best = max(scored, key=lambda o: (round(scored[o], 6), o == given))
    return list(best), scored[best], scored[given]


def _lineup(
    conn: sqlite3.Connection, squad_ids: set[int], event: int, xp_cache: dict, starts: dict[int, int],
    current_xi_ids: set[int] | None = None,
) -> Lineup:
    xi = resolve_projected_xi(conn, squad_ids, event, xp_cache=xp_cache)
    if current_xi_ids:
        kept_start, kept_bench = prefer_current_eleven(xi.starting, xi.bench, current_xi_ids)
        xi = type(xi)(starting=kept_start, bench=kept_bench, captain=None, vice_captain=None)

    def row(c: PlayerCandidate) -> LineupPlayer:
        return LineupPlayer(
            player_id=c.player_id, name=c.web_name, position=c.position, team_short=c.team_short,
            team_id=c.team_id, xp=round(c.xp, 2), start_percent=starts.get(c.player_id),
            floor=round(c.floor, 2), ceiling=round(c.ceiling, 2),
        )

    starting_order = {"GKP": 0, "DEF": 1, "MID": 2, "FWD": 3}
    starting = sorted(xi.starting, key=lambda c: (starting_order[c.position], -c.xp))
    keepers = [c for c in xi.bench if c.position == "GKP"]
    outfield = sorted((c for c in xi.bench if c.position != "GKP"), key=lambda c: -c.xp)
    bench_gain = None
    if len(outfield) > 1:
        from fpl_agent.models.expected_points import _player_match_rates

        p_zero = {}
        for c in list(xi.starting) + list(xi.bench):
            try:
                p_zero[c.player_id] = _player_match_rates(conn, c.player_id)["minutes_probs"].p_zero
            except Exception:
                p_zero[c.player_id] = 0.0
        order, best, plain = order_bench(
            [(c.player_id, c.position) for c in xi.starting], [c.player_id for c in keepers],
            [(c.player_id, c.position) for c in outfield], p_zero, {c.player_id: c.xp for c in list(xi.starting) + list(xi.bench)},
        )
        by_id = {c.player_id: c for c in outfield}
        outfield = [by_id[pid] for pid in order]
        bench_gain = round(best - plain, 2)
    bench = keepers + outfield
    captain, vice = pick_captains(xi.starting, xp_cache, event)
    top = max(xi.starting, key=lambda c: c.xp, default=None)
    captain_note = None
    if captain is not None and top is not None and captain.player_id != top.player_id:
        captain_note = (
            f"{captain.web_name} over {top.web_name}: the projections are within {CAPTAIN_TIE_BAND:g} xP, "
            f"and more of his points come from goals and assists."
        )
    return Lineup(
        starting=[row(c) for c in starting], bench=[row(c) for c in bench],
        captain_id=captain.player_id if captain else None, vice_id=vice.player_id if vice else None,
        xp_total=round(sum(c.xp for c in xi.starting) + (captain.xp if captain else 0.0), 2),
        captain_note=captain_note, bench_gain=bench_gain,
    )


def _lineup_as_set(locked: LockedSquadState, xp_by_id: dict[int, float], starts: dict[int, int]) -> Lineup | None:
    xi = locked.xi
    if not xi.starting:
        return None

    def row(c) -> LineupPlayer:
        return LineupPlayer(
            player_id=c.player_id, name=c.web_name, position=c.position, team_short=c.team_short,
            team_id=c.team_id, xp=round(xp_by_id.get(c.player_id, c.xp), 2), start_percent=starts.get(c.player_id),
            floor=round(c.floor, 2), ceiling=round(c.ceiling, 2),
        )

    starting = sorted(xi.starting, key=lambda c: ({"GKP": 0, "DEF": 1, "MID": 2, "FWD": 3}[c.position], -c.xp))
    captain_id = xi.captain.player_id if xi.captain else None
    xp_total = sum(xp_by_id.get(c.player_id, c.xp) for c in xi.starting) + (
        xp_by_id.get(captain_id, 0.0) if captain_id is not None else 0.0
    )
    return Lineup(
        starting=[row(c) for c in starting], bench=[row(c) for c in xi.bench],
        captain_id=captain_id, vice_id=xi.vice_captain.player_id if xi.vice_captain else None,
        xp_total=round(xp_total, 2),
    )


def squad_sell_prices(conn: sqlite3.Connection, squad_ids: list[int]) -> dict[int, int]:
    """What each owned player raises when sold, in tenths: current price, less the half of any rise FPL keeps
    (`_strict_sell_shortfall_tenths`). Passed to every plan solve so a plan is never over budget at FPL's own prices
    (2026-11-20: the plan's four GW11 moves were £0.1m short in FPL because Konsa's sale was priced at £4.9m, not £4.7m)."""
    out = {}
    for pid in squad_ids:
        row = conn.execute("SELECT value_tenths FROM player_price_history WHERE player_id=? AND valid_until IS NULL", (pid,)).fetchone()
        if row is not None:
            out[pid] = int(row["value_tenths"]) - _strict_sell_shortfall_tenths(conn, [pid])
    return out


def _strict_sell_shortfall_tenths(conn: sqlite3.Connection, out_ids: list[int]) -> int:
    """Largest amount the sales could raise below current price, if purchase
    prices are what the transfer log says. FPL pays back half of any rise."""
    from fpl_agent.ingestion.my_team import get_my_team_entry_id

    entry_id = get_my_team_entry_id(conn)
    if entry_id is None:
        return 0
    free_hit_events = {
        r["event"] for r in conn.execute(
            "SELECT DISTINCT event FROM my_team_picks WHERE entry_id=? AND active_chip='freehit'", (entry_id,),
        ).fetchall()
    }
    transfers = [
        dict(r) for r in conn.execute(
            "SELECT * FROM my_team_transfers WHERE entry_id=? ORDER BY transfer_time", (entry_id,),
        ).fetchall()
    ]
    first_deadline = conn.execute("SELECT deadline_time FROM events WHERE id=1").fetchone()
    shortfall = 0
    for pid in out_ids:
        current = conn.execute(
            "SELECT value_tenths FROM player_price_history WHERE player_id=? AND valid_until IS NULL", (pid,),
        ).fetchone()
        if current is None:
            continue
        ins = [t for t in transfers if t["element_in"] == pid and t["event"] not in free_hit_events]
        outs = [t for t in transfers if t["element_out"] == pid and t["event"] not in free_hit_events]
        if ins and (not outs or ins[-1]["transfer_time"] > outs[-1]["transfer_time"]):
            bought = ins[-1]["element_in_cost"]
        else:
            row = conn.execute(
                "SELECT value_tenths FROM player_price_history WHERE player_id=? AND valid_from<=? "
                "ORDER BY valid_from DESC LIMIT 1", (pid, first_deadline["deadline_time"] if first_deadline else ""),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT value_tenths FROM player_price_history WHERE player_id=? ORDER BY valid_from ASC LIMIT 1",
                    (pid,),
                ).fetchone()
            bought = row["value_tenths"] if row else current["value_tenths"]
        if current["value_tenths"] > bought:
            shortfall += current["value_tenths"] - (bought + (current["value_tenths"] - bought) // 2)
    return shortfall


def move_timing(out: "PlayerRef", into: "PlayerRef") -> tuple[str, str]:
    """When to make a move, not whether to. A price that is moving against you
    makes waiting cost money; a rotation call that is still open makes acting
    early cost information, because team news lands before the deadline. When
    both are true the move is marked as such rather than resolved by a guess."""
    price_moving = into.price_trend == "RISE_LIKELY" or out.price_trend == "FALL_LIKELY"
    doubts = [p for p in (out, into) if p.start_percent is not None and p.start_percent < 70]
    if price_moving and doubts:
        return "split", (
            f"The price is moving, but {doubts[0].name}'s start is not settled ({doubts[0].start_percent}%). "
            "Waiting risks a price change; acting risks the team news."
        )
    if price_moving:
        mover = into.name if into.price_trend == "RISE_LIKELY" else out.name
        direction = "rise" if into.price_trend == "RISE_LIKELY" else "fall"
        p = into.price_p_rise if into.price_trend == "RISE_LIKELY" else out.price_p_fall
        odds = f" ({round(100 * p)}% tonight)" if p is not None else ""
        return "early", f"{mover} is likely to {direction} in price{odds}. Make this before the next overnight price change."
    if doubts:
        return "late", (
            f"{doubts[0].name}'s start is in doubt ({doubts[0].start_percent}%). "
            "Team news lands before the deadline: wait for it."
        )
    return "any", ""


def _ref(
    c: PlayerCandidate, xp_next: float, starts: dict, trends: dict, solio: dict, duties: dict, match_xp: dict,
    price_probs: dict | None = None,
) -> PlayerRef:
    p_rise, p_fall = (price_probs or {}).get(c.player_id, (None, None))
    return PlayerRef(
        price_p_rise=p_rise, price_p_fall=p_fall,
        duties=duties.get(c.player_id, []), match_analysis_xp=round(match_xp.get(c.player_id, 0.0), 2),
        player_id=c.player_id, name=c.web_name, position=c.position, team_short=c.team_short, team_id=c.team_id,
        price_tenths=c.price_tenths, xp_next=round(xp_next, 2), xp_horizon=round(c.xp, 2),
        start_percent=starts.get(c.player_id), price_trend=trends.get(c.player_id, "STABLE"),
        solio_next=round(solio[c.player_id], 2) if c.player_id in solio else None,
    )


@dataclass(frozen=True)
class _Selection:
    accepted: list
    declined: list
    curve: list
    final: object
    proven: bool
    roll_total: float
    first_moves: object
    joints: list = field(default_factory=list)


def _first_moves(result, event: int) -> list[tuple[int, int]]:
    steps = [s for s in result.sequence.steps if s.event == event and s.player_in_id is not None]
    return [(s.player_out_id, s.player_in_id) for s in steps]


def _eye_held_back(solve, event: int, min_move_gain: float, selection, eye_sell: dict, eye_buy: dict) -> list[list[int]] | None:
    """The first-gameweek moves the same selection would make with the eye's gate lifted, where they differ from the
    plan and touch a gated player: what the eye held back, kept so the gameweek report can score the gate. None when
    the open run failed; [] when the gate changed nothing."""
    if not eye_sell and not eye_buy:
        return []
    try:
        open_sel = select_moves(lambda k, fin, fout, scale=None, banned=frozenset(): solve(k, fin, fout, scale, banned, gated=False), event, min_move_gain)
    except Exception:
        _logger.exception("ungated selection failed - the eye's held-back moves are not recorded")
        return None
    if open_sel is None:
        return None
    gated = set(selection.first_moves(selection.final)) if selection.accepted else set()
    opened = open_sel.first_moves(open_sel.final) if open_sel.accepted else []
    return [[o, i] for o, i in opened if (o, i) not in gated and (o in eye_sell or i in eye_buy)]


# A plan rebuilt for the same gameweek keeps its standing call unless a different one beats it by the bar any move has
# to clear: the moves the last plan recommended get half the bar off on each side of the swap in the solver's objective
# (reported gains stay pure expected points, and each move still has to clear the bar on its own). Rebuilds within one
# gameweek moved the GW9 recommendation six times in a week on near-equal options (2026-11-02); a call that flips on
# noise cannot be acted on.
STANDING_BONUS = MIN_MOVE_GAIN / 2
XP_INDEX_SIZE = 250


def standing_moves(previous: dict | None, event: int, squad_ids: list[int]) -> list[tuple[int, int]]:
    """The last stored plan's moves for this same gameweek that are still open (seller owned, buyer not)."""
    if not previous or previous.get("event") != event:
        return []
    owned = set(squad_ids)
    out = []
    for m in previous.get("moves") or []:
        o, i = m["out"]["player_id"], m["into"]["player_id"]
        if o in owned and i not in owned:
            out.append((o, i))
    return out


def plan_changes(conn: sqlite3.Connection, previous: tuple | None, event: int, pairs: list[tuple[int, int]],
                 captain_id: int | None, xp_index: dict, standing: list[tuple[int, int]]) -> dict | None:
    """What changed since the last plan for this gameweek, and why: moves dropped and added with each player's projection
    over the horizon before and after, news logged for them since, results in, and whether the model itself changed."""
    if not previous:
        return None
    prev, prev_at = previous[0], previous[1]
    if prev.get("event") != event:
        return None
    prev_pairs = [(m["out"]["player_id"], m["into"]["player_id"]) for m in prev.get("moves") or []]
    prev_index = dict(prev.get("xp_index") or {})
    for m in list(prev.get("moves") or []) + list(prev.get("declined") or []):
        for side in ("out", "into"):
            x = m[side]
            prev_index.setdefault(str(x["player_id"]), round(sum(x.get("xp_by_gw") or []), 2) if x.get("xp_by_gw") else None)
    ids = {p for pair in set(prev_pairs) ^ set(pairs) for p in pair}
    names = {r["id"]: r["web_name"] for r in conn.execute(
        f"SELECT id, web_name FROM players WHERE id IN ({','.join('?' * len(ids | {captain_id or 0, prev.get('lineup_after', {}).get('captain_id') or 0}))})",
        sorted(ids | {captain_id or 0, prev.get("lineup_after", {}).get("captain_id") or 0}),
    )} if ids or captain_id else {}
    news: dict[int, list[str]] = {}
    if ids:
        for r in conn.execute(
            f"SELECT entity_id, event_type, new_value, fpl_impact FROM change_events WHERE entity = 'player' AND entity_id IN "
            f"({','.join('?' * len(ids))}) AND detected_at > ? ORDER BY detected_at", (*sorted(ids), prev_at),
        ):
            news.setdefault(r["entity_id"], []).append(r["fpl_impact"] or f"{r['event_type']}: {r['new_value']}")

    def who(pid: int) -> dict:
        return {"player_id": pid, "name": names.get(pid), "xp_before": prev_index.get(str(pid)), "xp_after": xp_index.get(str(pid)),
                "news": news.get(pid, [])[-3:]}

    prev_cap = prev.get("lineup_after", {}).get("captain_id")
    return {
        "since": prev_at,
        "model_changed": prev.get("calibration") != calibration_id(conn),
        "matches_finished": max(0, finished_match_count(conn) - (prev.get("matches_finished") or 0)),
        "dropped": [{"out": who(o), "into": who(i)} for o, i in prev_pairs if (o, i) not in pairs],
        "added": [{"out": who(o), "into": who(i)} for o, i in pairs if (o, i) not in prev_pairs],
        "kept": len([p for p in pairs if p in prev_pairs]),
        "standing_bonus": STANDING_BONUS if standing else 0.0,
        "captain": {"from": names.get(prev_cap), "to": names.get(captain_id)} if prev_cap != captain_id else None,
    }


JOINT_LOOKAHEAD = 2


def select_moves(solve, event: int, min_move_gain: float, max_moves: int = 5) -> _Selection | None:
    """Builds the move list one transfer at a time. `solve(k, forced_in,
    forced_out)` must return the best plan that makes at most `k` first-
    gameweek transfers and includes the forced ones; `solve(0)` is rolling now.
    A move is kept while the plan it produces beats the previous plan by at
    least `min_move_gain`. When the next move does not, up to `JOINT_LOOKAHEAD`
    more are tried as a set and kept together if the set clears the bar for
    every move in it: a sale that only pays by funding the next purchase is
    worth nothing alone and a lot as a pair, and stopping at the first move
    under the bar could never see it. The first move or set that does not
    clear is reported as declined, never silently dropped."""
    roll = solve(0, frozenset(), frozenset())
    if roll.sequence is None:
        return None
    roll_total = roll.sequence.total_net_ev
    proven = roll.proven_optimal
    accepted: list[tuple[int, int, float]] = []
    declined: list[tuple[int, int, float]] = []
    joints: list[dict] = []
    curve = [CurveStep(0, roll_total, 0.0)]
    previous_total = roll_total
    final = roll
    forced_in: frozenset[int] = frozenset()
    forced_out: frozenset[int] = frozenset()
    k = 1
    while k <= max_moves:
        trial = solve(k, forced_in, forced_out)
        proven = proven and trial.proven_optimal
        if trial.sequence is None:
            break
        total = trial.sequence.total_net_ev
        gain = total - previous_total
        curve.append(CurveStep(k, total, round(total - roll_total, 2)))
        new = [m for m in _first_moves(trial, event) if m[1] not in forced_in]
        if not new:
            break
        step = trial
        added = new[:1]
        if gain < min_move_gain:
            step = None
            for extra in range(1, JOINT_LOOKAHEAD + 1):
                if k + extra > max_moves:
                    break
                wider = solve(k + extra, forced_in, forced_out)
                proven = proven and wider.proven_optimal
                if wider.sequence is None:
                    break
                wider_new = [m for m in _first_moves(wider, event) if m[1] not in forced_in]
                if len(wider_new) < extra + 1:
                    break
                wider_gain = wider.sequence.total_net_ev - previous_total
                curve.append(CurveStep(k + extra, wider.sequence.total_net_ev, round(wider.sequence.total_net_ev - roll_total, 2)))
                if wider_gain >= (extra + 1) * min_move_gain:
                    step, added = wider, wider_new
                    joints.append({"moves": [(o, i) for o, i in wider_new], "gain": round(wider_gain, 2), "first_alone": round(gain, 2)})
                    break
            if step is None:
                declined.append((new[0][0], new[0][1], round(gain, 2)))
                break
            gain = step.sequence.total_net_ev - previous_total
        share = round(gain / len(added), 2)
        accepted.extend((o, i, share if len(added) > 1 else round(gain, 2)) for o, i in added)
        pairs = _first_moves(step, event)
        forced_in = frozenset(i for _, i in pairs)
        forced_out = frozenset(o for o, _ in pairs)
        previous_total = step.sequence.total_net_ev
        final = step
        k = len(pairs) + 1
    curve = sorted({c.moves: c for c in curve}.values(), key=lambda c: c.moves)
    return _Selection(accepted, declined, curve, final, proven, roll_total, lambda result: _first_moves(result, event), joints)


def build_chip_outlook(conn: sqlite3.Connection, event: int, bench_xp_this_week: float, horizon: int = LONG_HORIZON_GW) -> dict:
    """Which chips are still available, and whether the fixture list gives any of
    them a reason to be played. A bench boost on an ordinary gameweek returns
    the bench's expected points and nothing else; its value comes from a double
    gameweek, so the outlook states plainly whether one is scheduled."""
    from fpl_agent.ingestion.my_team import get_my_team_entry_id, get_used_chips
    from fpl_agent.models.fixtures import detect_blank_double_gws

    entry_id = get_my_team_entry_id(conn)
    used = get_used_chips(conn, entry_id, event) if entry_id is not None else set()
    available = [c for c in ("wildcard", "freehit", "bboost", "3xc") if c not in used]
    anomalies = detect_blank_double_gws(conn, event, horizon)
    doubles: dict[int, list[str]] = {}
    blanks: dict[int, list[str]] = {}
    for a in anomalies:
        (doubles if a.kind == "double" else blanks).setdefault(a.event, []).append(a.team_short_name)
    return {
        "available": available,
        "double_gameweeks": [{"event": e, "teams": sorted(t)} for e, t in sorted(doubles.items())],
        "blank_gameweeks": [{"event": e, "teams": sorted(t)} for e, t in sorted(blanks.items())],
        "bench_boost_this_week": round(bench_xp_this_week, 1),
        "horizon": horizon,
    }


def build_road_ahead(
    conn: sqlite3.Connection, squad_ids: list[int], free_transfers: int, bank: int, event: int, pool: list,
    cache: dict, pairs: list[tuple[int, int]], min_move_gain: float, horizon: int = LONG_HORIZON_GW,
) -> dict | None:
    """How the plan continues over a longer horizon, given this week's moves.
    Weeks with no move are kept as explicit rolls: they carry the free-transfer
    bank, which is the point of waiting."""
    eye_sell, eye_buy, _ = eye_gates(conn, squad_ids, pool)
    common = dict(
        start_event=event, horizon_gw=horizon, pool_per_position=POOL_PER_POSITION, bench_weight=_BENCH_WEIGHT,
        time_limit_seconds=SOLVE_SECONDS, xp_cache=cache, league_pool=pool, **booked_chip_args(conn, event, horizon),
        transfer_penalty=min_move_gain, evidence_matches=evidence_matches(conn), evidence_k=_evidence_k(conn),
        sideways_ok=_sideways_ok(conn, squad_ids), role_group=_role_groups(conn, squad_ids), sell_penalty=eye_sell, buy_penalty=eye_buy, sell_prices_tenths=squad_sell_prices(conn, squad_ids),
    )
    plan = plan_transfers_milp(
        conn, squad_ids, free_transfers, bank, max_first_gw_transfers=len(pairs),
        forced_in_first=frozenset(i for _, i in pairs), forced_out_first=frozenset(o for o, _ in pairs), **common,
    )
    roll = plan_transfers_milp(conn, squad_ids, free_transfers, bank, max_first_gw_transfers=0, **common)
    if plan.sequence is None or roll.sequence is None:
        return None
    weeks = []
    for e in range(event, event + horizon):
        weeks.append({
            "event": e,
            "moves": [
                {"out": s.player_out_name, "into": s.player_in_name, "hit": bool(s.uses_hit),
                 "out_id": s.player_out_id, "in_id": s.player_in_id}
                for s in plan.sequence.steps if s.event == e and s.player_in_id is not None
            ],
            "squad_ids": list(next(s.resulting_squad_ids for s in plan.sequence.steps if s.event == e)),
        })
    banked = free_transfers
    for week in weeks:
        week["free_transfers"] = banked
        banked = min(banked - min(len(week["moves"]), banked) + 1, FREE_TRANSFER_CAP)
    ids = {m[k] for w in weeks for m in w["moves"] for k in ("out_id", "in_id") if m[k]}
    if ids:
        codes = {r["id"]: (r["code"], r["team_code"], r["pos"]) for r in conn.execute(
            "SELECT p.id, p.code, t.code AS team_code, et.singular_name_short AS pos FROM players p JOIN teams t ON t.id = p.team_id "
            f"JOIN element_types et ON et.id = p.element_type WHERE p.id IN ({','.join('?' * len(ids))})", sorted(ids))}
        for w in weeks:
            for m in w["moves"]:
                for side in ("out", "in"):
                    code = codes.get(m[f"{side}_id"])
                    if code:
                        m[f"{side}_photo"], m[f"{side}_team_code"], m["position"] = code
    try:
        _why_later(conn, weeks, event, bank, pairs, cache)
    except Exception:
        _logger.exception("why-later notes failed - the road ahead is unaffected")
    return {
        "horizon": horizon, "total": plan.sequence.total_net_ev, "roll_total": roll.sequence.total_net_ev,
        "gain_vs_roll": round(plan.sequence.total_net_ev - roll.sequence.total_net_ev, 2),
        "proven": plan.proven_optimal and roll.proven_optimal, "weeks": weeks,
        "final_free_transfers": banked,
    }


def _why_later(conn: sqlite3.Connection, weeks: list[dict], event: int, bank: int, pairs: list[tuple[int, int]], cache: dict) -> None:
    """For every move the road ahead makes after this week: what it would add this week and in its own week (the
    player's points in that gameweek alone, `_gw_xp`), and whether it could be paid for now on its own, at strict
    sale prices after this week's moves. The reasons a solver waits, set out; the solve itself is unchanged."""
    from fpl_agent.optimization.milp_planner import _gw_xp

    def price(pid: int) -> int:
        row = conn.execute("SELECT value_tenths FROM player_price_history WHERE player_id=? AND valid_until IS NULL", (pid,)).fetchone()
        return row["value_tenths"] if row else 0

    bank_now = bank + sum(price(o) - _strict_sell_shortfall_tenths(conn, [o]) - price(i) for o, i in pairs)
    for week in weeks:
        if week["event"] == event:
            continue
        for m in week["moves"]:
            o, i = m["out_id"], m["in_id"]
            short = price(i) - (price(o) - _strict_sell_shortfall_tenths(conn, [o])) - bank_now
            m["why_later"] = {
                "gain_this_week": round(_gw_xp(conn, i, event, cache) - _gw_xp(conn, o, event, cache), 2),
                "gain_in_its_week": round(_gw_xp(conn, i, week["event"], cache) - _gw_xp(conn, o, week["event"], cache), 2),
                "short_now_tenths": max(0, short),
            }


_PLANNED_CHIPS = ("bboost", "3xc")


def _chip_window_end(conn: sqlite3.Connection, chip: str, event: int) -> int | None:
    row = conn.execute(
        "SELECT stop_event FROM chip_windows WHERE name=? AND start_event<=? AND stop_event>=? ORDER BY stop_event LIMIT 1",
        (chip, event, event),
    ).fetchone()
    return row["stop_event"] if row is not None else None


def build_chip_plan(
    conn: sqlite3.Connection, event: int, squads_by_event: dict[int, list[int]], available: list[str],
) -> list[dict]:
    """When to play each bench boost or triple captain still in hand before its window closes.

    Read along the plan of record: the squad the road ahead expects in each gameweek (its last squad beyond its horizon),
    with the eleven, bench and armband picked from that gameweek's projections. A bench boost is worth the bench's points
    that week, a triple captain the captain's once more; a chip that expires unused is worth nothing, so the best week in
    the window is the recommendation and every week's value is kept to show how much the choice matters. Moves made only to
    feed a chip (fodder bought for one bench boost) are outside this: the solver that would weigh them cannot prove an
    answer over eleven gameweeks inside the run's time budget."""
    from fpl_agent.optimization.squad import resolve_projected_xi

    if not squads_by_event:
        return []
    last = max(squads_by_event)
    xi_cache: dict[int, object] = {}

    def xi_at(e: int):
        if e not in xi_cache:
            xi_cache[e] = resolve_projected_xi(conn, set(squads_by_event[min(e, last)]), e)
        return xi_cache[e]

    out = []
    for chip in _PLANNED_CHIPS:
        if chip not in available:
            continue
        end = _chip_window_end(conn, chip, event)
        if end is None or end < event:
            continue
        ladder = []
        for e in range(event, end + 1):
            xi = xi_at(e)
            if chip == "bboost":
                chosen = list(xi.bench)
            else:
                chosen = [xi.captain] if xi.captain is not None else []
            ladder.append({
                "event": e, "worth": round(sum(c.xp for c in chosen), 2),
                "players": [{"player_id": c.player_id, "name": c.web_name, "xp": round(c.xp, 2)} for c in chosen],
                "beyond_plan": e > last,
            })
        best = max(ladder, key=lambda w: w["worth"])
        out.append({
            "chip": chip, "event": best["event"], "worth": best["worth"], "players": best["players"],
            "window_ends": end, "this_week": ladder[0]["worth"],
            "ladder": [{"event": w["event"], "worth": w["worth"], "beyond_plan": w["beyond_plan"]} for w in ladder],
        })
    return out


def stress_moves(solve, pairs: list[tuple[int, int]], bar: float, event: int) -> list[MoveStress | None]:
    """What each move is worth if the player coming in simply returns less than
    projected. `solve(k, forced_in, forced_out, scale)` is the same planner with
    that player's projection multiplied by `scale` in every gameweek. Each move
    is priced against the best plan that makes all the OTHER moves and nothing
    else, at full projection and at half. The drop that would take the move to
    the bar is read off the line between the two - an interpolation, not a third
    solve, and described as such where it is shown."""
    stresses: list[MoveStress | None] = []
    for _out_id, in_id in pairs:
        others = [p for p in pairs if p[1] != in_id]
        o_in, o_out = frozenset(i for _, i in others), frozenset(o for o, _ in others)
        try:
            values = {}
            for scale in (1.0, 0.5):
                with_move = solve(len(pairs), frozenset(i for _, i in pairs), frozenset(o for o, _ in pairs), {in_id: scale})
                without = solve(len(others), o_in, o_out, {in_id: scale})
                if with_move.sequence is None or without.sequence is None:
                    raise ValueError("unsolved")
                values[scale] = with_move.sequence.total_net_ev - without.sequence.total_net_ev
        except Exception:
            stresses.append(None)
            continue
        full, half = values[1.0], values[0.5]
        if full <= bar:
            breakeven = 0.0
        elif half >= bar:
            breakeven = None
        elif full - half > 1e-9:
            breakeven = round((full - bar) / (full - half) * 50.0, 0)
        else:
            breakeven = None
        stresses.append(MoveStress(
            gain_with_others=round(full, 2), gain_if_half=round(half, 2), breakeven_drop_pct=breakeven,
            survives_half=half >= bar,
        ))
    return stresses


ALTERNATIVES_PER_MOVE = 2


def find_alternatives(solve, pairs: list[tuple[int, int]], event: int, count: int = ALTERNATIVES_PER_MOVE):
    """For each move: the best way to spend the same transfer if the player
    coming in is not available, not wanted or has just been announced as injured.
    `solve(k, forced_in, forced_out, scale, banned)` is the planner with `banned`
    removed from the pool. Every other move stays forced, so an alternative is
    priced against the best plan that makes the other moves and never buys the
    banned player: with Cherki unavailable the question is what the slot is worth
    then, not what it was worth beside a plan that still buys him next week. The next alternative bans the one before, so the list is
    a ranking and not three versions of one idea. An alternative worth nothing or
    less is not listed: the honest answer there is that the slot is not worth
    spending."""
    found: list[list[tuple[int, int, float]]] = []
    for _out_id, in_id in pairs:
        others = [p for p in pairs if p[1] != in_id]
        o_in, o_out = frozenset(i for _, i in others), frozenset(o for o, _ in others)
        alts: list[tuple[int, int, float]] = []
        try:
            base = solve(len(others), o_in, o_out, None, frozenset({in_id}))
            if base.sequence is None:
                found.append(alts)
                continue
            banned = {in_id}
            for _ in range(count):
                trial = solve(len(pairs), o_in, o_out, None, frozenset(banned))
                if trial.sequence is None:
                    break
                new = [m for m in _first_moves(trial, event) if m[1] not in o_in]
                gain = trial.sequence.total_net_ev - base.sequence.total_net_ev
                if not new or gain <= 0:
                    break
                alts.append((new[0][0], new[0][1], round(gain, 2)))
                banned.add(new[0][1])
        except Exception:
            _logger.exception("alternative search failed for a move - the move itself is unaffected")
        found.append(alts)
    return found


def build_captain_ladder(conn: sqlite3.Connection, squad_after: set[int], event: int, horizon: int, xp_cache: dict) -> list[dict]:
    """Who takes the armband in each of the next gameweeks if this squad is kept.
    A pick that changes from week to week is information the manager needs
    before choosing between two similar targets: the player who captains for
    one week and is benched the next is worth less than the one who does it for
    four. Same expected points as the lineup, no extra model."""
    from fpl_agent.optimization.squad import build_player_pool_for_ids

    ladder = []
    for e in range(event, event + horizon):
        pool = build_player_pool_for_ids(conn, squad_after, e, xp_cache=xp_cache)
        ranked = sorted(pool, key=lambda c: c.xp, reverse=True)[:3]
        if ranked:
            ladder.append({
                "event": e,
                "picks": [{"player_id": c.player_id, "name": c.web_name, "team_id": c.team_id, "xp": round(c.xp, 2)} for c in ranked],
            })
    return ladder


def compact_team_outlook(conn: sqlite3.Connection, event: int) -> dict[str, dict]:
    """Every club's attack and defence standing over the next six gameweeks and
    its next fixture, keyed by team id, so each player in a transfer can be set
    against the football his club is about to play. See `models/fixture_outlook`."""
    from fpl_agent.models.fixture_outlook import team_fixture_outlook

    out = {}
    for tid, row in team_fixture_outlook(conn, event).items():
        first = row["events"].get(str(event)) or next(iter(row["events"].values()), [])
        out[str(tid)] = {
            "short": row["short"], "attack_rank": row["attack_rank"], "defence_rank": row["defence_rank"],
            "clubs": row["clubs_ranked"], "xg_for_total": row["xg_for_total"], "cs_total": row["cs_total"],
            "fixtures": row["fixtures"], "next": first,
        }
    return out


CHIP_BOOKING_KEY = "chip_booking"
EXCLUDED_CLUBS_KEY = "plan_excluded_team_ids"


def chip_booking(conn: sqlite3.Connection) -> dict[str, int]:
    """Chips the manager has said he will play, and when (`fpl book-chip bboost 16`): {"bboost": 16}."""
    row = conn.execute("SELECT value FROM app_meta WHERE key=?", (CHIP_BOOKING_KEY,)).fetchone()
    try:
        return {str(k): int(v) for k, v in json.loads(row["value"]).items()} if row and row["value"] else {}
    except (ValueError, TypeError):
        return {}


def booked_chip_for(conn: sqlite3.Connection, event: int) -> str | None:
    """The chip booked for this gameweek, if any ("bboost", "3xc", ...)."""
    return next((chip for chip, ev in chip_booking(conn).items() if ev == event), None)


def set_chip_booking(conn: sqlite3.Connection, booking: dict[str, int]) -> None:
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (CHIP_BOOKING_KEY, json.dumps(booking), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def booked_chip_args(conn: sqlite3.Connection, event: int, horizon: int) -> dict:
    """Solver arguments that play each booked chip in its gameweek (only booked chips are modelled; a booking in a
    past gameweek or beyond the horizon is ignored), so every transfer before it is chosen with the chip in mind."""
    fixed = {k: t for k, t in chip_booking(conn).items() if k in ("bboost", "3xc") and event <= t < event + horizon}
    if not fixed:
        return {"model_chips": False}
    return {"model_chips": True, "used_chip_names": frozenset({"wildcard", "bboost", "3xc"} - set(fixed)), "chip_fixed": fixed}


def excluded_team_ids(conn: sqlite3.Connection) -> set[int]:
    """Clubs the manager will not buy from (`fpl exclude-club`). A preference, not a projection: players already owned
    can still be kept or sold, nobody from these clubs is bought."""
    row = conn.execute("SELECT value FROM app_meta WHERE key=?", (EXCLUDED_CLUBS_KEY,)).fetchone()
    if row is None or not row["value"]:
        return set()
    return {int(t) for t in row["value"].split(",") if t.strip().isdigit()}


def set_excluded_team_ids(conn: sqlite3.Connection, team_ids: set[int]) -> None:
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (EXCLUDED_CLUBS_KEY, ",".join(str(t) for t in sorted(team_ids)), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def _buyable_pool(conn: sqlite3.Connection, horizon: int, squad_ids: list[int]) -> list[PlayerCandidate]:
    excluded = excluded_team_ids(conn)
    league = build_player_pool(conn, n_gw=horizon)
    if not excluded:
        return league
    owned = set(squad_ids)
    return [c for c in league if c.team_id not in excluded or c.player_id in owned]


@scoped

def _with_captain(lineup: Lineup, captain: int, vice: int | None, note: str) -> Lineup:
    xp = {p.player_id: p.xp for p in lineup.starting}
    return replace(lineup, captain_id=captain, vice_id=vice, captain_note=note,
                   xp_total=round(sum(xp.values()) + xp.get(captain, 0.0), 2))


def _apply_rank_review(
    conn: sqlite3.Connection, event: int, curve: list, moves: list, squad_now: set[int], lineup_now: Lineup,
    lineup_after: Lineup, lineup_cache: dict, starts: dict[int, int], current_xi_ids: set[int], plan_gain: float,
) -> tuple[dict | None, Lineup, Lineup]:
    """The rank review (`optimization/rank_review.py`) over roll, each run of the plan's first moves and the plan, and
    the armband: the armband among near-tied starters goes to the best chance of a top-10k finish."""
    from fpl_agent.optimization.rank_review import RankOption, rank_review

    def option(key: str, label: str, lu: Lineup, gain: float) -> RankOption:
        return RankOption(key, label, [p.player_id for p in lu.starting], [p.player_id for p in lu.bench],
                          lu.captain_id, lu.vice_id, gain, lu.xp_total)

    gains = {getattr(c, "moves", None): getattr(c, "gain_vs_roll", None) for c in curve}
    options = [option("roll", "Roll", lineup_now, 0.0)]
    squad = set(squad_now)
    for k, m in enumerate(moves[:-1], start=1):
        squad = (squad - {m.out.player_id}) | {m.into.player_id}
        lu = _lineup(conn, set(squad), event, lineup_cache, starts, current_xi_ids)
        names = ", ".join(f"{x.out.name} to {x.into.name}" for x in moves[:k])
        options.append(option(f"first_{k}", f"Only {names}", lu, gains.get(k) or sum(x.gain for x in moves[:k])))
    plan_opt = option("plan", "The plan" if moves else "The plan (roll)", lineup_after, plan_gain)
    options.append(plan_opt)

    review = rank_review(conn, event, options, plan_opt, {p.player_id: p.xp for p in lineup_after.starting})
    if review is None:
        return None, lineup_after, lineup_now
    best = review["best_captain"]
    if best is not None and best != lineup_after.captain_id:
        rows = {c["player_id"]: c for c in review["captains"]}
        names = {p.player_id: p.name for p in lineup_after.starting}
        was = rows.get(lineup_after.captain_id) or max(review["captains"], key=lambda c: c["xp"])
        pick = rows[best]
        note = (
            f"{names[best]} over {names.get(was['player_id'], was['player_id'])}: projections within {CAPTAIN_TIE_BAND:g} xP "
            f"({pick['xp']:.2f} against {was['xp']:.2f}); the top 10k captain {names[best]} "
            f"{pick['field_captain_share'] * 100:.0f}% and {names.get(was['player_id'], '')} "
            f"{was['field_captain_share'] * 100:.0f}%, and the chance of a top-10k finish is "
            f"{pick['chance'] * 100:.1f}% against {was['chance'] * 100:.1f}%."
        )
        same_squad = {p.player_id for p in lineup_now.starting} == {p.player_id for p in lineup_after.starting}
        lineup_after = _with_captain(lineup_after, best, pick["vice"], note)
        if same_squad:
            lineup_now = _with_captain(lineup_now, best, pick["vice"], note)
    review["captain_id"] = lineup_after.captain_id
    return review, lineup_after, lineup_now


def build_week_plan(
    conn: sqlite3.Connection, horizon: int = HORIZON_GW, min_move_gain: float = MIN_MOVE_GAIN,
) -> WeekPlan | None:
    locked = get_locked_squad(conn)
    if locked is None or locked.source != "synced_real":
        return None
    squad_ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(squad_ids) != 15:
        return None
    event = locked.event + 1
    bank = int(round(locked.bank_tenths or 0))
    ft_known = locked.free_transfers is not None
    free_transfers = locked.free_transfers if ft_known else 1

    pool = _buyable_pool(conn, horizon, squad_ids)
    by_id = {c.player_id: c for c in pool}
    cache: dict = {}

    evidence = evidence_matches(conn)
    sell_prices = squad_sell_prices(conn, squad_ids)
    eye_sell, eye_buy, eye_labels = eye_gates(conn, squad_ids, pool)
    previous = latest_week_plan(conn)
    standing = standing_moves(previous[0] if previous else None, event, squad_ids)
    sell_pen, buy_pen = dict(eye_sell), dict(eye_buy)
    for o, i in standing:
        sell_pen[o] = sell_pen.get(o, 0.0) - STANDING_BONUS
        buy_pen[i] = buy_pen.get(i, 0.0) - STANDING_BONUS
    # The manager's -2 on an owned player ("sell him") makes his sale easier by the eye gate's size.
    try:
        from fpl_agent.models.eye_journal import latest_reads

        for p, r in latest_reads(conn).items():
            if r["rating"] <= -2 and p in squad_ids:
                sell_pen[p] = sell_pen.get(p, 0.0) - EYE_PENALTY
    except Exception:
        _logger.exception("eye journal sell nudge failed")

    def solve(max_moves: int, fin, fout, scale=None, banned=frozenset(), gated=True):
        return plan_transfers_milp(
            conn, squad_ids, free_transfers, bank, start_event=event, horizon_gw=horizon,
            pool_per_position=POOL_PER_POSITION, bench_weight=_BENCH_WEIGHT, time_limit_seconds=SOLVE_SECONDS,
            **booked_chip_args(conn, event, horizon), xp_cache=cache, max_first_gw_transfers=max_moves,
            league_pool=[c for c in pool if c.player_id not in banned] if banned else pool,
            forced_in_first=frozenset(fin), forced_out_first=frozenset(fout), xp_scale=scale,
            evidence_matches=evidence, evidence_k=_evidence_k(conn), sell_prices_tenths=sell_prices,
            sideways_ok=_sideways_ok(conn, squad_ids), role_group=_role_groups(conn, squad_ids), sell_penalty=sell_pen if gated else None, buy_penalty=buy_pen if gated else None,
        )

    selection = select_moves(solve, event, min_move_gain)
    if selection is None:
        return None
    held_back = _eye_held_back(solve, event, min_move_gain, selection, eye_sell, eye_buy)
    accepted, declined, curve, final, proven, roll_total = (
        selection.accepted, selection.declined, selection.curve, selection.final, selection.proven,
        selection.roll_total,
    )
    first_moves = selection.first_moves

    chosen_pairs = first_moves(final) if accepted else []
    plan_total = final.sequence.total_net_ev if accepted else roll_total

    squad_after = set(squad_ids)
    for o, i in chosen_pairs:
        squad_after.discard(o)
        squad_after.add(i)

    ordered_pairs = {i: o for o, i in chosen_pairs}
    move_pairs = [(ordered_pairs[i], i) for _, i, _ in accepted if i in ordered_pairs]
    found_alternatives = find_alternatives(solve, move_pairs, event) if move_pairs else []

    involved = {p for pair in chosen_pairs for p in pair} | {o for o, _, _ in declined} | {i for _, i, _ in declined}
    involved |= {p for alts in found_alternatives for o, i, _ in alts for p in (o, i)}
    starts = _start_percents(conn, set(squad_ids) | squad_after | involved)
    trends = _price_trends(conn, involved)
    price_probs = _price_probabilities(conn, involved)
    solio = _solio_next(conn, set(squad_ids) | involved)
    duties = _set_piece_duties(conn, involved)
    next_xp_cache: dict = {}
    match_xp: dict[int, float] = {}

    from fpl_agent.models.expected_points import expected_points, expected_points_window

    def next_xp(pid: int) -> float:
        if pid not in next_xp_cache:
            projection = expected_points(conn, pid, n_gw=1, from_event=event)
            next_xp_cache[pid] = projection.median
            match_xp[pid] = projection.qualitative_adjustment
        return next_xp_cache[pid]

    def candidate(pid: int) -> PlayerCandidate:
        c = by_id.get(pid)
        if c is not None:
            return c
        from fpl_agent.optimization.squad import build_player_pool_for_ids

        return build_player_pool_for_ids(conn, {pid}, event)[0]

    def by_gw(pid: int) -> list[float]:
        return [round(expected_points_window(conn, pid, 1, from_event=e).total_median, 2) for e in range(event, event + horizon)]

    def make_move(o: int, i: int, gain: float) -> PlannedMove:
        out_c, in_c = candidate(o), candidate(i)
        next_xp(o), next_xp(i)
        out_ref = _ref(out_c, next_xp(o), starts, trends, solio, duties, match_xp, price_probs)
        in_ref = _ref(in_c, next_xp(i), starts, trends, solio, duties, match_xp, price_probs)
        out_gw, in_gw = by_gw(o), by_gw(i)
        out_ref = replace(out_ref, xp_by_gw=out_gw, xp_horizon=round(sum(out_gw), 2))
        in_ref = replace(in_ref, xp_by_gw=in_gw, xp_horizon=round(sum(in_gw), 2))
        timing, note = move_timing(out_ref, in_ref)
        return PlannedMove(
            out=out_ref, into=in_ref, gain=gain, cost_tenths=in_c.price_tenths - out_c.price_tenths,
            timing=timing, timing_note=note,
        )

    moves = [make_move(ordered_pairs[i], i, g) for _, i, g in accepted if i in ordered_pairs]
    if moves:
        try:
            from fpl_agent.models.move_confidence import move_confidence

            conf = move_confidence(conn, [(m.out.player_id, m.into.player_id) for m in moves], event, horizon)
            moves = [replace(m, confidence=conf.get((m.out.player_id, m.into.player_id))) for m in moves]
        except Exception:
            _logger.exception("move confidence failed - the plan itself is unaffected")
    if moves:
        try:
            stresses = stress_moves(solve, [(m.out.player_id, m.into.player_id) for m in moves], min_move_gain, event)
            moves = [replace(m, stress=st) for m, st in zip(moves, stresses, strict=True)]
        except Exception:
            _logger.exception("move stress test failed - the plan itself is unaffected")
    if moves:
        for idx, alts in enumerate(found_alternatives):
            slot = moves[idx]
            built = []
            for o, i, g in alts:
                a = make_move(o, i, g)
                # Same-position moves are interchangeable to the solver, so it pairs
                # them arbitrarily; an alternative into this slot sells this slot's player.
                if a.into.position == slot.into.position:
                    built.append(Alternative(
                        out=slot.out, into=a.into, gain=g, cost_tenths=a.into.price_tenths - slot.out.price_tenths,
                    ))
                else:
                    built.append(Alternative(out=a.out, into=a.into, gain=g, cost_tenths=a.cost_tenths))
            moves[idx] = replace(slot, alternatives=built)
    declined_moves = [make_move(o, i, g) for o, i, g in declined]

    xp_by_id = {pid: next_xp(pid) for pid in squad_ids}
    lineup_cache: dict = {}
    current_xi_ids = {c.player_id for c in locked.xi.starting}
    lineup_now = _lineup(conn, set(squad_ids), event, lineup_cache, starts, current_xi_ids)
    lineup_after = _lineup(conn, squad_after, event, lineup_cache, starts, current_xi_ids)
    as_set = _lineup_as_set(locked, xp_by_id, starts)

    rank = None
    try:
        rank, lineup_after, lineup_now = _apply_rank_review(
            conn, event, curve, moves, set(squad_ids), lineup_now, lineup_after, lineup_cache, starts, current_xi_ids,
            plan_total - roll_total,
        )
    except Exception:
        _logger.exception("rank review failed - the plan keeps its points-based armband")

    out_ids = [m.out.player_id for m in moves]
    spent = sum(m.cost_tenths for m in moves)
    bank_after = bank - spent
    shortfall = _strict_sell_shortfall_tenths(conn, out_ids)
    if bank_after < 0:
        affordability = "Over budget at current prices."
    elif bank_after - shortfall >= 0:
        affordability = "Affordable, even at worst-case selling prices."
    else:
        affordability = (
            f"Affordable at current prices; if purchase prices are as recorded, sales raise up to "
            f"£{shortfall / 10:.1f}m less - check the FPL transfer screen before confirming."
        )

    road_ahead = None
    try:
        road_ahead = build_road_ahead(
            conn, squad_ids, free_transfers, bank, event, pool, cache, chosen_pairs, min_move_gain,
        )
    except Exception:
        _logger.exception("road-ahead solve failed - the plan for this week is unaffected")

    captain_ladder: list[dict] = []
    try:
        captain_ladder = build_captain_ladder(conn, squad_after, event, horizon, {})
    except Exception:
        _logger.exception("captain ladder failed - the plan itself is unaffected")

    team_outlook: dict = {}
    try:
        team_outlook = compact_team_outlook(conn, event)
    except Exception:
        _logger.exception("team outlook failed - the plan itself is unaffected")

    chip_outlook = build_chip_outlook(conn, event, sum(p.xp for p in lineup_after.bench))
    squads_by_event = {w["event"]: w["squad_ids"] for w in road_ahead["weeks"]} if road_ahead else {event: sorted(squad_after)}
    try:
        chip_outlook["plan"] = build_chip_plan(conn, event, squads_by_event, chip_outlook["available"])
    except Exception:
        _logger.exception("chip plan failed - the plan itself is unaffected")
        chip_outlook["plan"] = []
    ft_after = min(free_transfers - min(len(moves), free_transfers) + 1, FREE_TRANSFER_CAP)
    notes: list[str] = []
    if not ft_known:
        notes.append("Free transfers could not be derived from synced history; one is assumed.")
    excluded = excluded_team_ids(conn)
    if excluded:
        names = [r["short_name"] for r in conn.execute(
            f"SELECT short_name FROM teams WHERE id IN ({','.join('?' * len(excluded))}) ORDER BY short_name", sorted(excluded),
        )]
        notes.append(f"Not buying from {', '.join(names)} (your setting).")
    if free_transfers >= 5 and not moves:
        notes.append("Rolling at the cap discards a free transfer: next week you hold five either way.")
    from fpl_agent.models.pundit_views import active as active_views

    views, view_trust = active_views(conn)
    in_force = [(pid, s, e, f) for pid, rows in views.items() for s, e, f in rows if s <= event + horizon - 1 and e >= event]
    if in_force:
        names_v = {r["id"]: r["web_name"] for r in conn.execute(
            f"SELECT id, web_name FROM players WHERE id IN ({','.join('?' * len(in_force))})", [v[0] for v in in_force])}
        notes.append("Our tweaks: " + "; ".join(f"{names_v.get(pid, pid)} x{f:g} GW{s}-{e}" for pid, s, e, f in in_force)
                     + ("" if view_trust == 1.0 else f" (halved: past views have not helped)") + ".")
    try:
        from fpl_agent.models.pundit_engine import judge, squad_reads

        def _read(pid: int) -> str:
            j = judge(conn, pid)
            return f"{j['name']} ({j['label']}: {'; '.join(j['reasons'])})" if j else str(pid)

        road_pairs = [(w["event"], m["out_id"], m["in_id"]) for w in (road_ahead or {}).get("weeks", [])
                      for m in w.get("moves", []) if w["event"] != event and m.get("out_id") and m.get("in_id")]
        for ev, o, i in [(event, o, i) for o, i in chosen_pairs] + road_pairs:
            notes.append(f"GW{ev} form check: in {_read(i)}; out {_read(o)}.")
        keep_p, release_p = squad_reads(conn, squad_ids)
        if release_p:
            notes.append("Could sell on form: " + ", ".join(_read(p) for p in sorted(release_p)) + ".")
    except Exception:
        _logger.exception("pundit notes failed - the plan itself is unaffected")
    for joint in selection.joints:
        names = {r["id"]: r["web_name"] for r in conn.execute(
            f"SELECT id, web_name FROM players WHERE id IN ({','.join('?' * (2 * len(joint['moves'])))})",
            [p for pair in joint["moves"] for p in pair],
        )}
        listed = " and ".join(f"{names.get(o, o)} -> {names.get(i, i)}" for o, i in joint["moves"])
        notes.append(
            f"Made together: {listed} add {joint['gain']:+.1f} over {horizon} gameweeks; the first alone adds "
            f"{joint['first_alone']:+.1f}, under the {min_move_gain} bar, so they are kept as a set."
        )

    captain_now = lineup_after.captain_id
    keep = set(squad_ids) | squad_after | {p for pair in chosen_pairs for p in pair} | {o for o, _ in standing} | {i for _, i in standing}
    xp_index = {str(c.player_id): round(c.median, 2) for c in sorted(pool, key=lambda c: -c.median)[:XP_INDEX_SIZE]}
    xp_index.update({str(c.player_id): round(c.median, 2) for c in pool if c.player_id in keep})

    return WeekPlan(
        event=event, horizon=horizon, free_transfers=free_transfers, free_transfers_known=ft_known,
        bank_tenths=bank, roll_total=round(roll_total, 2), plan_total=round(plan_total, 2),
        gain_vs_roll=round(plan_total - roll_total, 2), moves=moves, declined=declined_moves, curve=curve,
        ft_after=ft_after, bank_after_tenths=bank_after, affordability=affordability,
        lineup_now=lineup_now, lineup_after=lineup_after, lineup_set_by_you=as_set, road_ahead=road_ahead, chip_outlook=chip_outlook,
        solver={
            "proven_optimal": proven, "horizon": horizon, "pool_size": final.pool_size,
            "seconds": round(final.solve_seconds, 1), "min_move_gain": min_move_gain,
        },
        proven_optimal=proven, min_move_gain=min_move_gain, squad_ids=sorted(squad_ids),
        computed_at=datetime.now(timezone.utc).isoformat(), notes=notes, captain_ladder=captain_ladder,
        team_outlook=team_outlook, calibration=calibration_id(conn), matches_finished=finished_match_count(conn),
        eye={
            "penalty": EYE_PENALTY,
            "protected": sorted(eye_sell), "blocked": sorted(eye_buy),
            "labels": {str(p): eye_labels[p] for p in set(squad_ids) if p in eye_labels},
            "held_back": held_back,
        },
        xp_index=xp_index,
        changes=plan_changes(conn, previous, event, chosen_pairs, captain_now, xp_index, standing),
        rank=rank,
    )


@scoped
def plan_with_view(
    conn: sqlite3.Connection, scales: dict[int, float], horizon: int = HORIZON_GW, min_move_gain: float = MIN_MOVE_GAIN,
) -> dict | None:
    """The transfers the planner would make if every projection of the named players were multiplied by his scale in every gameweek:
    a manager's own view applied to the same solver. Only the move selection runs (no alternatives, stress tests, road ahead or
    lineup), so it answers "what changes if I think Saka is 25% worse" in a fraction of a full build."""
    locked = get_locked_squad(conn)
    if locked is None or locked.source != "synced_real":
        return None
    squad_ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(squad_ids) != 15:
        return None
    event = locked.event + 1
    bank = int(round(locked.bank_tenths or 0))
    free_transfers = locked.free_transfers if locked.free_transfers is not None else 1
    pool = _buyable_pool(conn, horizon, squad_ids)
    cache: dict = {}
    clean = {int(k): float(v) for k, v in scales.items() if v is not None and abs(float(v) - 1.0) > 1e-9}

    evidence = evidence_matches(conn)
    eye_sell, eye_buy, eye_labels = eye_gates(conn, squad_ids, pool)

    def solve(max_moves: int, fin, fout, scale=None, banned=frozenset()):
        merged = {**clean, **(scale or {})}
        return plan_transfers_milp(
            conn, squad_ids, free_transfers, bank, start_event=event, horizon_gw=horizon,
            pool_per_position=POOL_PER_POSITION, bench_weight=_BENCH_WEIGHT, time_limit_seconds=SOLVE_SECONDS,
            **booked_chip_args(conn, event, horizon), xp_cache=cache, max_first_gw_transfers=max_moves,
            league_pool=[c for c in pool if c.player_id not in banned] if banned else pool,
            forced_in_first=frozenset(fin), forced_out_first=frozenset(fout), xp_scale=merged or None,
            evidence_matches=evidence, evidence_k=_evidence_k(conn), sideways_ok=_sideways_ok(conn, squad_ids), role_group=_role_groups(conn, squad_ids), sell_penalty=eye_sell, buy_penalty=eye_buy,
            sell_prices_tenths=squad_sell_prices(conn, squad_ids),
        )

    selection = select_moves(solve, event, min_move_gain)
    if selection is None:
        return None
    pairs = selection.first_moves(selection.final) if selection.accepted else []
    order = {i: o for o, i in pairs}
    by_id = {c.player_id: c for c in pool}
    wanted = set(squad_ids) | {p for pair in pairs for p in pair} | {p for o, i, _ in selection.declined for p in (o, i)}
    names = {r["id"]: r["web_name"] for r in conn.execute("SELECT id, web_name FROM players WHERE id IN (%s)" % ",".join("?" * len(wanted)), tuple(wanted))}
    moves = [
        {"out": {"player_id": order[i], "name": names.get(order[i], str(order[i]))}, "into": {"player_id": i, "name": names.get(i, str(i))}, "gain": g}
        for _, i, g in selection.accepted if i in order
    ]
    declined = [
        {"out": {"player_id": o, "name": names.get(o, str(o))}, "into": {"player_id": i, "name": names.get(i, str(i))}, "gain": g}
        for o, i, g in selection.declined
    ]
    total = selection.final.sequence.total_net_ev if selection.accepted else selection.roll_total
    return {
        "event": event, "horizon": horizon, "scales": clean, "moves": moves, "declined": declined,
        "plan_total": round(total, 2), "roll_total": round(selection.roll_total, 2), "gain_vs_roll": round(total - selection.roll_total, 2),
        "proven_optimal": selection.proven, "free_transfers": free_transfers,
    }


def week_plan_to_dict(plan: WeekPlan) -> dict:
    return asdict(plan)


def headline(plan: WeekPlan) -> str:
    if not plan.moves:
        return f"ROLL: no move worth {plan.min_move_gain:g}+ pts over {plan.horizon} gameweeks"
    return "; ".join(f"{m.out.name} -> {m.into.name}" for m in plan.moves)


def persist_week_plan(conn: sqlite3.Connection, plan: WeekPlan) -> int:
    return log_decision(
        conn, DECISION_TYPE, f"GW{plan.event}: {headline(plan)} ({plan.gain_vs_roll:+.1f} over {plan.horizon} GW)",
        week_plan_to_dict(plan), model_version="week-plan-v1",
        confidence="proven_optimal" if plan.proven_optimal else "best_found",
    )


def latest_week_plan(conn: sqlite3.Connection) -> tuple[dict, str, int] | None:
    decision = latest_decision_of_type(conn, DECISION_TYPE)
    if decision is None:
        return None
    return decision.detail, decision.created_at, decision.id


def plan_target_ids(conn: sqlite3.Connection) -> set[int]:
    """Players the stored plan wants to buy, or weighed and declined: a team sheet that leaves one of them out changes the
    plan as much as one that leaves out a player the manager owns."""
    stored = latest_week_plan(conn)
    if stored is None:
        return set()
    detail = stored[0]
    return {m["into"]["player_id"] for m in detail.get("moves", [])} | {
        m["into"]["player_id"] for m in detail.get("declined", [])
    }


def light_squad_state(conn: sqlite3.Connection) -> dict | None:
    """The same squad, bank, free-transfer count and gameweek `get_locked_squad`
    reports, from plain reads. `get_locked_squad` also projects all fifteen
    players, which refits the team-strength model - seconds per call on a fresh
    connection - and a staleness check that runs on every page load cannot
    afford that."""
    from fpl_agent.ingestion.my_team import apply_pending_transfers, get_latest_squad_detail, get_my_team_entry_id
    from fpl_agent.models.free_transfers import compute_current_free_transfers

    entry_id = get_my_team_entry_id(conn)
    if entry_id is None:
        return None
    latest = get_latest_squad_detail(conn, entry_id)
    if latest is None:
        return None
    event, picks = latest
    picks, bank_change, pending = apply_pending_transfers(conn, entry_id, event, picks)
    summary = conn.execute(
        "SELECT bank_tenths FROM my_team_gw_summary WHERE entry_id=? AND event=?", (entry_id, event),
    ).fetchone()
    free_transfers = compute_current_free_transfers(conn, entry_id, upto_event=event)
    return {
        "event": event,
        "squad_ids": sorted(r["player_id"] for r in picks),
        "bank_tenths": (int(round(summary["bank_tenths"] or 0)) if summary else 0) + bank_change,
        "free_transfers": free_transfers if free_transfers is not None else 1,
        "pending_transfers": pending,
    }


REFRESH_AFTER_HOURS = 12
FINAL_DAY_REFRESH_HOURS = 6
FINAL_HALF_DAY_REFRESH_HOURS = 3


def refresh_after_hours(conn: sqlite3.Connection) -> float:
    """How old a stored plan may be before it is rebuilt. Twelve hours in the
    quiet middle of the week, six inside the last day and three inside the last
    twelve hours: team news, odds and predicted lineups all land close to the
    deadline, and the plan the manager acts on should have read them."""
    from fpl_agent.ingestion.odds_live_source import _hours_to_next_deadline

    hours = _hours_to_next_deadline(conn)
    if hours is not None and 0 < hours <= 12:
        return FINAL_HALF_DAY_REFRESH_HOURS
    if hours is not None and 0 < hours <= 24:
        return FINAL_DAY_REFRESH_HOURS
    return REFRESH_AFTER_HOURS


def _odds_newer_than(conn: sqlite3.Connection, created_at: str) -> bool:
    """A fresh bookmaker pull since the plan was made, inside the final day. The
    market reprices on team news, so it is the quickest read of it."""
    from fpl_agent.ingestion.odds_live_source import _hours_to_next_deadline

    hours = _hours_to_next_deadline(conn)
    if hours is None or not 0 < hours <= 24:
        return False
    row = conn.execute("SELECT value FROM app_meta WHERE key='odds_api_last_synced_at'").fetchone()
    if row is None:
        return False
    try:
        pulled = datetime.fromisoformat(row["value"].replace("Z", "+00:00"))
        made = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    return pulled > made


def week_plan_staleness(conn: sqlite3.Connection, detail: dict, created_at: str) -> list[str]:
    """Why a stored plan no longer answers the question being asked; empty
    means it is current. A squad, bank, free-transfer count or target
    gameweek that differs from the plan's own inputs means the manager has
    moved since. A high-severity change to anyone the plan owns or targets
    means the world has."""
    from fpl_agent.models.decision_freshness import has_material_change_since

    reasons: list[str] = []
    state = light_squad_state(conn)
    if state is None:
        return ["no synced squad"]
    ids = state["squad_ids"]
    if ids != detail.get("squad_ids"):
        reasons.append("your squad has changed since this plan was made")
    if state["bank_tenths"] != detail.get("bank_tenths"):
        reasons.append("your bank has changed")
    if state["event"] + 1 != detail.get("event"):
        reasons.append("a new gameweek has started")
    if state["free_transfers"] != detail.get("free_transfers"):
        reasons.append("your free transfers have changed")
    stored_id = detail.get("calibration") or ""
    if stored_id != calibration_id(conn):
        if stored_id.split("|views=")[0] == calibration_id():
            reasons.append("the pundit's views have changed")
        else:
            reasons.append("the projection model's calibration has changed")
    watch = set(ids) | {m["into"]["player_id"] for m in detail.get("moves", [])} | {
        m["into"]["player_id"] for m in detail.get("declined", [])
    }
    change = has_material_change_since(conn, created_at, watch)
    if change is not None:
        name = conn.execute("SELECT web_name FROM players WHERE id=?", (change["entity_id"],)).fetchone()
        who = name["web_name"] if name and change["entity"] == "player" else f"{change['entity']} {change['entity_id']}"
        reasons.append(change_words(who, change["event_type"], change["old_value"], change["new_value"]))
    return reasons


def change_words(who: str, kind: str, old, new) -> str:
    """A change event in words: a confirmed lineup's old value is a fixture id, so it is never shown."""
    if kind == "lineup_confirmed":
        return f"{who} {str(new).replace('confirmed_', '').replace('_', ' ')}"
    if kind == "start_percent_change":
        return f"{who}'s start chance {old}% to {new}%"
    if kind == "predicted_lineup_change":
        return f"{who} {new} in the predicted eleven"
    if kind == "status_change":
        return f"{who} flagged by FPL" if new != "a" else f"{who} fit again"
    return f"{who}: {kind.replace('_', ' ')} ({old} to {new})"


def _headline_from_detail(detail: dict) -> str:
    moves = detail.get("moves", [])
    return "; ".join(f"{m['out']['name']} -> {m['into']['name']}" for m in moves) or "ROLL"


def announce_plan_change(conn: sqlite3.Connection, previous: dict | None, plan: WeekPlan, reason: str) -> bool:
    """A new plan that makes different transfers from the last one for the same
    gameweek is worth a notification: it means something changed that the
    manager would want to know before the deadline. A rebuild that lands on the
    same moves is silent, as is the first plan of a gameweek. Recorded as a
    change event, so the alert engine's existing toast and the football wire
    carry it, and excluded from the staleness check so it can never make the
    plan it announces look out of date."""
    if previous is None or previous.get("event") != plan.event:
        return False
    old_moves = {(m["out"]["player_id"], m["into"]["player_id"]) for m in previous.get("moves", [])}
    new_moves = {(m.out.player_id, m.into.player_id) for m in plan.moves}
    if old_moves == new_moves:
        return False
    from fpl_agent.ingestion.change_detection import record_event

    record_event(
        conn, "week_plan_change", "plan", plan.event, _headline_from_detail(previous), headline(plan),
        datetime.now(timezone.utc).isoformat(), "week_plan", "model", "HIGH",
        fpl_impact=f"GW{plan.event} plan changed: {reason}",
    )
    conn.commit()
    return True


def refresh_reason(conn: sqlite3.Connection) -> str | None:
    """Why the stored plan should be rebuilt now, or None. A missing or stale plan, a timer, a fresh bookmaker pull, and
    (new) a match that has finished since: results land all through a gameweek and each one moves the inputs."""
    stored = latest_week_plan(conn)
    if stored is None:
        return "no week plan has been made yet"
    detail, created_at, _ = stored
    reasons = week_plan_staleness(conn, detail, created_at)
    if reasons:
        return reasons[0]
    age = datetime.now(timezone.utc) - datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    limit = refresh_after_hours(conn)
    if age.total_seconds() > limit * 3600:
        return f"the stored plan is {age.total_seconds() / 3600:.0f}h old"
    if age.total_seconds() > 1800 and _odds_newer_than(conn, created_at):
        return "bookmaker odds were pulled after this plan was made"
    k = new_results_since(conn, detail)
    if k > 0 and age.total_seconds() > SOFT_REFRESH_MINUTES * 60:
        return f"{k} more match{'es have' if k > 1 else ' has'} finished since this plan was made"
    return None


def _deadline_passed_for_synced_squad(conn: sqlite3.Connection) -> bool:
    """The plan is for the gameweek after the last synced picks. Until FPL serves the picks locked at a deadline, that
    gameweek's deadline has already passed and a rebuild would plan, and announce changes to, a gameweek nobody can
    act on (2026-12-12: "GW15 plan changed: Virgil benched" 23 minutes after GW15's deadline)."""
    last = conn.execute("SELECT MAX(event) FROM my_team_picks").fetchone()[0]
    if last is None:
        return False
    row = conn.execute("SELECT deadline_time FROM events WHERE id = ?", (last + 1,)).fetchone()
    if row is None or not row[0]:
        return False
    try:
        return datetime.fromisoformat(str(row[0]).replace("Z", "+00:00")) <= datetime.now(timezone.utc)
    except ValueError:
        return False


def refresh_week_plan_if_needed(conn: sqlite3.Connection) -> str | None:
    """Rebuilds and stores the plan when `refresh_reason` says so. Returns why it ran, or None when it did not. About
    thirty seconds of solver time: inline in the scheduled cycle, detached when a live event asks for it
    (`fpl week-plan-refresh`)."""
    stored = latest_week_plan(conn)
    reason = refresh_reason(conn)
    if reason is None:
        return None
    if _deadline_passed_for_synced_squad(conn):
        return None
    plan = build_week_plan(conn)
    if plan is None:
        return None
    # A minutes-long solve must not be lost to another process holding the write lock past the connection's 30s wait
    # (2026-12-02: one rebuild died at this line with "database is locked"). Three more tries, 20s apart.
    for attempt in range(4):
        try:
            persist_week_plan(conn, plan)
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == 3:
                raise
            conn.rollback()
            time.sleep(20)
    try:
        announce_plan_change(conn, stored[0] if stored else None, plan, reason)
    except Exception:
        _logger.exception("could not record the plan change - the plan itself is saved")
    return reason


def dumps(plan: WeekPlan) -> str:
    return json.dumps(week_plan_to_dict(plan), default=str)


@scoped
def route_to(conn: sqlite3.Connection, target: int, horizon: int = HORIZON_GW, max_moves: int = 3) -> dict | None:
    """GET ME X: the best way to have `target` in the squad this gameweek. For one, two and three moves this week (the
    target's purchase included, hits charged past the free transfers) the solver finds the best plan with him forced in
    and the best plan without that constraint; the difference is what insisting on him costs over the horizon, and the
    gap to the stored plan of record is shown beside it. Same projections, evidence shrink and eye gate as the plan."""
    locked = get_locked_squad(conn)
    if locked is None or locked.source != "synced_real":
        return None
    squad_ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(squad_ids) != 15:
        return None
    names = {r["id"]: (r["web_name"], r["code"], r["team_code"], r["short_name"]) for r in conn.execute(
        "SELECT p.id, p.web_name, p.code, t.code AS team_code, t.short_name FROM players p JOIN teams t ON t.id = p.team_id")}
    if target not in names:
        return {"status": "unknown_player"}
    who = {"player_id": target, "name": names[target][0], "photo_code": names[target][1], "team_code": names[target][2], "team_short": names[target][3]}
    if target in squad_ids:
        return {"status": "owned", "target": who}
    event = locked.event + 1
    bank = int(round(locked.bank_tenths or 0))
    free_transfers = locked.free_transfers if locked.free_transfers is not None else 1
    pool = _buyable_pool(conn, horizon, squad_ids)
    if target not in {c.player_id for c in pool}:
        return {"status": "not_in_pool", "target": who}
    cache: dict = {}
    evidence = evidence_matches(conn)
    eye_sell, eye_buy, _ = eye_gates(conn, squad_ids, pool)
    sell_prices = squad_sell_prices(conn, squad_ids)
    buy_pen = {k: v for k, v in eye_buy.items() if k != target}

    def solve(k: int, forced: frozenset):
        return plan_transfers_milp(
            conn, squad_ids, free_transfers, bank, start_event=event, horizon_gw=horizon,
            pool_per_position=POOL_PER_POSITION, bench_weight=_BENCH_WEIGHT, time_limit_seconds=SOLVE_SECONDS,
            **booked_chip_args(conn, event, horizon), xp_cache=cache, max_first_gw_transfers=k, league_pool=pool,
            forced_in_first=forced, forced_out_first=frozenset(), evidence_matches=evidence, evidence_k=_evidence_k(conn),
            sell_prices_tenths=sell_prices,
            sideways_ok=_sideways_ok(conn, squad_ids), role_group=_role_groups(conn, squad_ids), sell_penalty=eye_sell, buy_penalty=buy_pen,
        )

    stored = latest_week_plan(conn)
    plan_total = stored[0].get("plan_total") if stored and stored[0].get("event") == event else None
    routes = []
    for k in range(1, max_moves + 1):
        with_him = solve(k, frozenset({target}))
        if with_him.sequence is None:
            routes.append({"moves": k, "feasible": False, "reason": with_him.status})
            continue
        free = solve(k, frozenset())
        steps = [s for s in with_him.sequence.steps if s.event == event and s.player_in_id is not None]
        pairs = [(s.player_out_id, s.player_in_id) for s in steps]
        total = with_him.sequence.total_net_ev
        free_total = free.sequence.total_net_ev if free.sequence is not None else None
        routes.append({
            "moves": k, "feasible": True,
            "pairs": [{"out": {"player_id": o, "name": names.get(o, ("?",))[0], "photo_code": names.get(o, (None, None))[1],
                               "team_code": names.get(o, (None, None, None))[2]},
                       "into": {"player_id": i, "name": names.get(i, ("?",))[0], "photo_code": names.get(i, (None, None))[1],
                                "team_code": names.get(i, (None, None, None))[2]}} for o, i in pairs],
            "hits": max(0, len(pairs) - free_transfers) * 4,
            "total": round(total, 2),
            "cost_of_insisting": round(free_total - total, 2) if free_total is not None else None,
            "vs_plan": round(total - plan_total, 2) if plan_total is not None else None,
            "proven": with_him.proven_optimal,
        })
    feasible = [r for r in routes if r["feasible"]]
    best = max(feasible, key=lambda r: r["total"]) if feasible else None
    return {
        "status": "ok" if feasible else "unaffordable", "target": who, "event": event, "horizon": horizon,
        "free_transfers": free_transfers, "bank_tenths": bank, "plan_total": plan_total, "routes": routes,
        "best": best["moves"] if best else None,
    }
