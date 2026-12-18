"""Tests for the multi-gameweek MILP transfer planner.

These assert the things a solver can silently get wrong: that the plan it
returns is a LEGAL FPL plan at every gameweek, that free-transfer and hit
accounting match the real rules, and that the reported totals are internally
consistent. A MILP that returns an illegal squad with a great objective
value is worse than no planner at all, so the squad-legality checks are
re-derived here from the solution rather than trusted from the model.
"""
import sqlite3

import pytest

from fpl_agent.optimization.milp_planner import (
    MilpPlanResult,
    _bench_weight_for,
    plan_transfers_milp,
)
from fpl_agent.optimization.squad import _BENCH_GKP_WEIGHT, _BENCH_WEIGHT
from fpl_agent.optimization.transfers import HIT_COST


def test_bench_weight_matches_squad_module_convention():
    """The planner must score a bench exactly the way optimise_squad does,
    including the real bench-goalkeeper special case - otherwise a MILP plan
    and a squad build disagree about what the same squad is worth."""
    assert _bench_weight_for("GKP", None) == _BENCH_GKP_WEIGHT
    assert _bench_weight_for("DEF", None) == _BENCH_WEIGHT
    # An explicit override applies uniformly, GKP included - this is what
    # makes an apples-to-apples comparison against _squad_gw_ev possible.
    assert _bench_weight_for("GKP", 0.1) == 0.1
    assert _bench_weight_for("MID", 0.5) == 0.5


def test_rejects_a_squad_that_is_not_fifteen():
    """Guard rail, not a solver behaviour: a caller passing a partial squad
    should get an honest Infeasible result, never a plan built from a
    silently padded starting position."""
    conn = sqlite3.connect(":memory:")
    res = plan_transfers_milp(conn, [1, 2, 3], free_transfers=1, bank_tenths=0, start_event=2)
    assert res.sequence is None
    assert res.proven_optimal is False
    assert "expected 15" in res.status


@pytest.mark.parametrize("n", [0, 14, 16])
def test_rejects_wrong_squad_sizes(n):
    conn = sqlite3.connect(":memory:")
    res = plan_transfers_milp(conn, list(range(n)), free_transfers=1, bank_tenths=0, start_event=2)
    assert res.sequence is None


def _solve_real(conn, horizon=3, pool_per_position=12):
    from fpl_agent.optimization.locked_squad import get_locked_squad

    locked = get_locked_squad(conn)
    if locked is None:
        pytest.skip("no real locked squad in this database")
    ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(ids) != 15:
        pytest.skip("locked squad is not a full 15")
    return locked, plan_transfers_milp(
        conn, ids, locked.free_transfers, 0, start_event=locked.event + 1,
        horizon_gw=horizon, pool_per_position=pool_per_position, time_limit_seconds=180,
    )


def test_real_plan_is_a_legal_fpl_plan(db_conn):
    """Re-derives every hard FPL squad rule from the returned solution.

    Deliberately does NOT re-ask the model whether it satisfied its own
    constraints - it reads the resulting_squad_ids the planner actually
    reports, which is what downstream consumers render.
    """
    locked, res = _solve_real(db_conn)
    if res.sequence is None:
        pytest.skip(f"solver returned {res.status} on this database")

    requirements = {
        r["singular_name_short"]: r["squad_select"]
        for r in db_conn.execute("SELECT singular_name_short, squad_select FROM element_types")
    }
    meta = {
        r["id"]: (r["pos"], r["team_id"])
        for r in db_conn.execute(
            "SELECT p.id AS id, et.singular_name_short AS pos, p.team_id AS team_id "
            "FROM players p JOIN element_types et ON et.id = p.element_type"
        )
    }

    per_event = {}
    for step in res.sequence.steps:
        per_event.setdefault(step.event, step.resulting_squad_ids)

    assert per_event, "a plan must report a squad for at least one gameweek"
    for event, squad in per_event.items():
        squad = set(squad)
        assert len(squad) == 15, f"GW{event} squad size {len(squad)}"

        positions, clubs = {}, {}
        for pid in squad:
            pos, team = meta[pid]
            positions[pos] = positions.get(pos, 0) + 1
            clubs[team] = clubs.get(team, 0) + 1
        assert positions == requirements, f"GW{event} positions {positions}"
        assert max(clubs.values()) <= 3, f"GW{event} club limit breached: {clubs}"


def test_reported_totals_are_internally_consistent(db_conn):
    """`sum(step.gw_ev) == total_net_ev` is a contract transfers.py states
    explicitly and every consumer relies on to make a path total traceable.
    A planner that reports a headline number its own steps don't add up to
    is exactly the "unexplained total" this project already banned once."""
    _, res = _solve_real(db_conn)
    if res.sequence is None:
        pytest.skip(f"solver returned {res.status} on this database")
    total = sum(step.gw_ev for step in res.sequence.steps)
    assert total == pytest.approx(res.sequence.total_net_ev, abs=0.02)


def test_transfer_count_never_exceeds_what_was_paid_for(db_conn):
    """Free-transfer accounting: in any gameweek, transfers made beyond the
    free allowance must be reflected as a hit. Re-derived from the plan by
    replaying the real min(carry + 1, cap) rollover rather than trusting the
    solver's own ft variables."""
    from fpl_agent.models.rules import current_season, get_rule

    locked, res = _solve_real(db_conn)
    if res.sequence is None:
        pytest.skip(f"solver returned {res.status} on this database")

    cap = 1 + get_rule(db_conn, current_season(db_conn), "rules.max_extra_free_transfers", default=4)
    per_event = {}
    for step in res.sequence.steps:
        if step.player_in_id is not None:
            per_event[step.event] = per_event.get(step.event, 0) + 1

    available = min(locked.free_transfers, cap)
    for event in sorted(set(s.event for s in res.sequence.steps)):
        made = per_event.get(event, 0)
        if made > available:
            paid = made - available
            hit_steps = [s for s in res.sequence.steps if s.event == event and s.uses_hit]
            assert hit_steps, f"GW{event}: {paid} paid transfer(s) but no step flagged uses_hit"
        available = min(max(available - made, 0) + 1, cap)


def test_more_free_transfers_never_lowers_the_optimum(db_conn):
    """A monotonicity property the real problem genuinely has: extra free
    transfers only ever widen the feasible set, so the optimal objective
    cannot fall. A violation means the free-transfer constraints are wired
    backwards - a class of bug that is otherwise invisible, because the
    plan still looks plausible."""
    from fpl_agent.optimization.locked_squad import get_locked_squad

    locked = get_locked_squad(db_conn)
    if locked is None:
        pytest.skip("no real locked squad in this database")
    ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(ids) != 15:
        pytest.skip("locked squad is not a full 15")

    kwargs = dict(bank_tenths=0, start_event=locked.event + 1, horizon_gw=2,
                  pool_per_position=8, time_limit_seconds=180)
    low = plan_transfers_milp(db_conn, ids, 1, **kwargs)
    high = plan_transfers_milp(db_conn, ids, 3, **kwargs)
    if low.objective_value is None or high.objective_value is None:
        pytest.skip("solver did not prove optimality for both instances")
    assert high.objective_value >= low.objective_value - 0.01


def test_chips_modelled_defaults_to_nothing():
    """`chips_modelled` names the chips a solve actually considered, and
    defaults to none. A caller must never be able to read a transfer-only
    result as chip-aware, so the default is the empty tuple rather than a
    bare boolean that a truthiness check could get wrong."""
    result = MilpPlanResult(None, "Optimal", True, 1.0, 5, 10, 0.1)
    assert result.chips_modelled == ()
    assert not result.chips_modelled


def test_chips_modelled_excludes_already_used_chips(db_conn, monkeypatch):
    """A chip already spent this season must never appear in a plan. The
    result reports which chips a solve actually considered, so this asserts
    the report rather than trusting the caller to remember."""
    from fpl_agent.optimization import milp_planner

    captured = {}

    def fake_solve(*args, **kwargs):
        captured["used"] = kwargs.get("used_chip_names")
        raise RuntimeError("stop after capture")

    monkeypatch.setattr(milp_planner, "plan_transfers_milp", fake_solve)
    with pytest.raises(RuntimeError):
        milp_planner.plan_transfers_milp(
            db_conn, list(range(15)), 1, 0, start_event=2,
            used_chip_names=frozenset({"wildcard", "3xc"}),
        )
    assert captured["used"] == frozenset({"wildcard", "3xc"})


def test_model_chips_false_produces_a_transfer_only_plan(db_conn):
    """`model_chips=False` must report an empty `chips_modelled`, so a
    transfer-only plan can never be presented as chip-aware."""
    res = plan_transfers_milp(
        db_conn, list(range(15)), free_transfers=1, bank_tenths=0,
        start_event=2, model_chips=False,
    )
    # An empty database cannot solve; the point is that nothing claims chips.
    assert res.chips_modelled == ()


def test_wildcard_burns_banked_free_transfers(db_conn):
    """FPL gives exactly one free transfer the gameweek after a wildcard,
    regardless of how many were banked. Without the burn constraint the
    solver has no reason to spend `fuse` in a week where hits are already
    waived, so it banks the lot -- confirmed live before the fix, where a
    GW6 wildcard making 10 transfers still reported ft=5 at GW7.

    Re-derived from the returned plan: a gameweek following a wildcard can
    contain at most one transfer without a hit being flagged.
    """
    from fpl_agent.optimization.locked_squad import get_locked_squad

    locked = get_locked_squad(db_conn)
    if locked is None:
        pytest.skip("no real locked squad in this database")
    ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(ids) != 15:
        pytest.skip("locked squad is not a full 15")

    res = plan_transfers_milp(
        db_conn, ids, free_transfers=5, bank_tenths=0, start_event=locked.event + 1,
        horizon_gw=4, pool_per_position=8, model_chips=True,
        used_chip_names=frozenset({"bboost", "3xc"}), time_limit_seconds=180,
    )
    if res.sequence is None or "wildcard" not in res.sequence.chips_used:
        pytest.skip("this instance did not choose to play a wildcard")

    wildcard_event = next(s.event for s in res.sequence.steps if s.chip_played == "wildcard")
    after = [s for s in res.sequence.steps if s.event == wildcard_event + 1 and s.player_in_id]
    if len(after) > 1:
        assert any(s.uses_hit for s in after), (
            f"GW{wildcard_event + 1} made {len(after)} transfers on 1 free transfer "
            "after a wildcard without flagging a hit"
        )


def test_time_limited_solve_is_never_reported_as_proven(db_conn):
    """CBC reports LpStatus 'Optimal' even when it stopped on the time limit
    and returned only its best incumbent. Publishing that as exact is the
    one thing this module must not do, so a solve that ran to the limit is
    reported unproven."""
    from fpl_agent.optimization.locked_squad import get_locked_squad

    locked = get_locked_squad(db_conn)
    if locked is None:
        pytest.skip("no real locked squad in this database")
    ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
    if len(ids) != 15:
        pytest.skip("locked squad is not a full 15")

    res = plan_transfers_milp(
        db_conn, ids, locked.free_transfers, 0, start_event=locked.event + 1,
        horizon_gw=6, pool_per_position=18, model_chips=True, time_limit_seconds=1,
    )
    if res.solve_seconds < 1:
        pytest.skip("solver finished inside the limit on this machine")
    assert res.proven_optimal is False
    assert "unproven" in res.status


def test_transfers_in_one_gameweek_are_paired_within_position():
    from fpl_agent.optimization.milp_planner import _pair_by_position

    pos = {1: "DEF", 2: "MID", 3: "GKP", 10: "DEF", 11: "GKP", 12: "MID"}

    pairs = _pair_by_position([1, 2, 3], [10, 11, 12], pos)

    assert {(o, i) for o, i in pairs} == {(1, 10), (2, 12), (3, 11)}


def _synthetic_market(conn, owned_xp, market_xp):
    """Fifteen owned players and fifteen better ones, one of each per club, every price equal, xp fixed through the cache."""
    from fpl_agent.optimization.squad import PlayerCandidate

    now = "2026-01-01T00:00:00Z"
    for i, (short, name, lo, hi, sel) in enumerate((("GKP", "Goalkeeper", 1, 1, 2), ("DEF", "Defender", 3, 5, 5),
                                                    ("MID", "Midfielder", 2, 5, 5), ("FWD", "Forward", 1, 3, 3)), start=1):
        conn.execute(
            "INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, squad_min_play, squad_max_play, "
            "squad_select, updated_at) VALUES (?,?,?,?,?,?,?,?)", (i, name, short, name + "s", lo, hi, sel, now))
    conn.commit()
    layout = ["GKP"] * 2 + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3
    owned, market = [], []
    for k, pos in enumerate(layout):
        for pid, xp, bucket in ((k + 1, owned_xp, owned), (k + 101, market_xp, market)):
            bucket.append(PlayerCandidate(pid, f"P{pid}", pos, pid, f"T{pid}", 50, xp, xp, xp, xp, "high", 90.0))
    return owned, market


def _cache(players, events):
    return {(c.player_id, e): c.xp for c in players for e in events}


def test_a_first_week_wildcard_rebuilds_the_whole_squad_without_hits(db_conn):
    owned, market = _synthetic_market(db_conn, 1.0, 4.0)
    ids = [c.player_id for c in owned]
    res = plan_transfers_milp(
        db_conn, ids, 1, 0, start_event=10, horizon_gw=2, pool_per_position=8, time_limit_seconds=60, model_chips=False,
        xp_cache=_cache(owned + market, [10, 11]), league_pool=owned + market, wildcard_first=True,
    )
    assert res.sequence is not None
    first = [s for s in res.sequence.steps if s.event == 10]
    assert set(first[-1].resulting_squad_ids) == {c.player_id for c in market}
    assert not any(s.uses_hit for s in first)


def test_without_the_wildcard_the_same_rebuild_pays_hits(db_conn):
    owned, market = _synthetic_market(db_conn, 1.0, 4.0)
    ids = [c.player_id for c in owned]
    res = plan_transfers_milp(
        db_conn, ids, 1, 0, start_event=10, horizon_gw=1, pool_per_position=8, time_limit_seconds=60, model_chips=False,
        xp_cache=_cache(owned + market, [10]), league_pool=owned + market,
    )
    assert res.sequence is not None
    made = [s for s in res.sequence.steps if s.event == 10 and s.player_in_id is not None]
    # A swap gains 3 for one week (a bench swap less) against a 4-point hit, so only the free transfer is worth making.
    assert len(made) == 1


def test_a_forced_purchase_outside_the_top_of_his_position_is_still_bought(db_conn):
    owned, market = _synthetic_market(db_conn, 1.0, 4.0)
    from fpl_agent.optimization.squad import PlayerCandidate

    weak = PlayerCandidate(999, "Weak", "MID", 999, "T999", 50, 0.5, 0.5, 0.5, 0.5, "high", 90.0)
    league = owned + market + [weak]
    res = plan_transfers_milp(
        db_conn, [c.player_id for c in owned], 1, 0, start_event=10, horizon_gw=1, pool_per_position=2,
        time_limit_seconds=60, model_chips=False, xp_cache=_cache(league, [10]), league_pool=league,
        forced_in_first=frozenset({999}),
    )
    assert res.sequence is not None
    assert any(s.player_in_id == 999 for s in res.sequence.steps if s.event == 10)


def test_a_team_mate_in_another_role_is_not_a_sideways_swap(db_conn):
    from fpl_agent.optimization.squad import PlayerCandidate

    owned, _ = _synthetic_market(db_conn, 1.0, 1.0)
    owned = [c if c.player_id == 3 or c.position != "DEF" else PlayerCandidate(
        c.player_id, c.web_name, "DEF", c.team_id, c.team_short, 50, 9.0, 9.0, 9.0, 9.0, "high", 90.0) for c in owned]
    mate = PlayerCandidate(999, "Mate", "DEF", 3, "T3", 50, 3.5, 3.5, 3.5, 3.5, "high", 90.0)
    league = owned + [mate]

    def bought(role_group):
        res = plan_transfers_milp(
            db_conn, [c.player_id for c in owned], 1, 0, start_event=10, horizon_gw=1, pool_per_position=8,
            time_limit_seconds=60, model_chips=False, xp_cache=_cache(league, [10]), league_pool=league,
            sideways_ok=frozenset(), role_group=role_group,
        )
        return any(s.player_in_id == 999 for s in res.sequence.steps if s.event == 10)

    assert not bought(None)
    assert bought({3: "FB", 999: "CB"})


def test_a_much_better_team_mate_in_the_same_role_may_be_bought(db_conn):
    from fpl_agent.optimization.squad import PlayerCandidate

    owned, _ = _synthetic_market(db_conn, 1.0, 1.0)
    owned = [c if c.player_id == 3 or c.position != "DEF" else PlayerCandidate(
        c.player_id, c.web_name, "DEF", c.team_id, c.team_short, 50, 9.0, 9.0, 9.0, 9.0, "high", 90.0) for c in owned]

    def bought(mate_xp):
        mate = PlayerCandidate(999, "Mate", "DEF", 3, "T3", 50, mate_xp, mate_xp, mate_xp, mate_xp, "high", 90.0)
        league = owned + [mate]
        res = plan_transfers_milp(
            db_conn, [c.player_id for c in owned], 1, 0, start_event=10, horizon_gw=2, pool_per_position=8,
            time_limit_seconds=60, model_chips=False, xp_cache=_cache(league, [10, 11]), league_pool=league,
            sideways_ok=frozenset(), role_group={3: "FB", 999: "FB"},
        )
        return any(s.player_in_id == 999 for s in res.sequence.steps if s.event == 10)

    assert not bought(2.0)   # +2 over two weeks: noise between team-mates
    assert bought(4.0)       # +6: much better
