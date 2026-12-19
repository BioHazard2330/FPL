"""Every buy gate the plan applies, frozen at each deadline and scored once the gameweek settles.

The plan holds a purchase back through six gates (`week_plan.eye_gates`): the football read, the verdict, the pundit's
first look, your own eye, the pre-flight checks and the managers' press. Their sizes are judgements and most were never
replayed, because their inputs were not kept. From GW17 each cycle stores, for the next deadline, which gates fired on
every candidate (`gate_ledger_gw{N}`); once FPL's points are in, each gate's held-back players are set against their
frozen projections beside the candidates no gate touched. A gate whose held-back players keep beating their
projections is costing points. The pundit's board was already frozen from GW7 (`pundit_board_gw{N}`), so that gate is
scored back to then.

Assumptions: candidates are the top `TOP` frozen projections that week among players not in your squad at the deadline;
"vs projection" is points minus the frozen projection (prediction_outcomes), so it reads luck as well as the gate; a
gate needs several weeks before its record means anything.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

KEY = "gate_ledger_gw{}"
TOP = 150
MIN_MINUTES = 270


def _candidates(conn: sqlite3.Connection, squad: set[int]) -> list[int]:
    season = conn.execute("SELECT MAX(season) FROM player_gw_stats").fetchone()[0]
    return [r[0] for r in conn.execute(
        "SELECT p.id FROM players p JOIN player_gw_stats g ON g.player_id = p.id AND g.season = ? "
        "WHERE p.status IN ('a', 'd') GROUP BY p.id HAVING SUM(g.minutes) >= ?", (season, MIN_MINUTES)) if r[0] not in squad]


def freeze_for_next(conn: sqlite3.Connection) -> int | None:
    """Store the gates for the next deadline, rewritten every cycle until that deadline passes, after which it stands."""
    from fpl_agent.optimization.locked_squad import get_locked_squad
    from fpl_agent.optimization.week_plan import eye_gates

    row = conn.execute("SELECT id FROM events WHERE is_next = 1").fetchone()
    locked = get_locked_squad(conn)
    if not row or locked is None:
        return None
    event = row[0]
    squad = set(locked.squad_ids)
    pool = [SimpleNamespace(player_id=p) for p in _candidates(conn, squad)]
    why: dict[int, list] = {}
    eye_gates(conn, squad, pool, why=why)
    value = {"at": datetime.now(timezone.utc).isoformat(), "squad": sorted(squad),
             "gates": {str(c.player_id): why.get(c.player_id, []) for c in pool}}
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (KEY.format(event), json.dumps(value, separators=(",", ":")), value["at"]),
    )
    conn.commit()
    return event


def _frozen_weeks(conn: sqlite3.Connection) -> dict[int, dict[str, list]]:
    """{event: {player: [gate names]}} from the gate ledger, and from the pundit's frozen boards before it."""
    weeks: dict[int, dict[str, list]] = {}
    for key, value in conn.execute("SELECT key, value FROM app_meta WHERE key LIKE 'pundit_board_gw%'"):
        event = int(key.rsplit("gw", 1)[1])
        board = json.loads(value)["players"]
        weeks[event] = {pid: ([] if row[1] else ["pundit would not sign"]) for pid, row in board.items()}
    for key, value in conn.execute("SELECT key, value FROM app_meta WHERE key LIKE 'gate_ledger_gw%'"):
        event = int(key.rsplit("gw", 1)[1])
        data = json.loads(value)
        weeks[event] = {pid: [g[0] for g in gates] for pid, gates in data["gates"].items()}
        weeks[event]["__squad__"] = data.get("squad", [])
    return weeks


def score(conn: sqlite3.Connection) -> dict:
    """Per gate: held-back players' points against their frozen projections, beside the ungated, over settled weeks."""
    season = conn.execute("SELECT MAX(season) FROM prediction_outcomes").fetchone()[0]
    totals: dict[str, list[float]] = {}
    per_week = []
    for event, gates in sorted(_frozen_weeks(conn).items()):
        squad = {str(p) for p in gates.pop("__squad__", [])}
        preds = conn.execute(
            "SELECT player_id, predicted_median, actual_points FROM prediction_outcomes WHERE season = ? AND event = ? "
            "AND predicted_median IS NOT NULL AND actual_points IS NOT NULL ORDER BY predicted_median DESC",
            (season, event),
        ).fetchall()
        rows = [(str(p), a - m) for p, m, a in preds if str(p) in gates and str(p) not in squad][:TOP]
        if not rows:
            continue
        week: dict[str, list[float]] = {}
        for pid, miss in rows:
            fired = gates[pid] or ["no gate"]
            for g in set(fired):
                week.setdefault(g, []).append(miss)
                totals.setdefault(g, []).append(miss)
        per_week.append({"event": event, "gates": {g: {"n": len(v), "vs_projection": round(sum(v) / len(v), 2)} for g, v in week.items()}})
    summary = {g: {"n": len(v), "vs_projection": round(sum(v) / len(v), 2), "weeks": sum(1 for w in per_week if g in w["gates"])}
               for g, v in totals.items()}
    return {"gates": summary, "weeks": per_week}
