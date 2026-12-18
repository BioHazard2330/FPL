"""The pundit's first look (2026-12-04, user: "look at how a player is actually doing + how the overall team is
functioning the most, only then the math"). Every player is judged on his last six gameweeks, newest weighted most,
against his position (points, chances, box presence, defensive work, bonus points), and his club's relevant unit over the
same matches against the other nineteen (the defence for keepers and defenders, the attack for midfielders and
forwards). A player is a buy only when he is playing, playing well, and his unit is working; the week plan's solver then
chooses among those players only (`week_plan.eye_gates`). A judgement, not a fitted model; `build_board(upto=N)`
replays it as of any finished gameweek so it can be checked against what approved and refused players then scored
(no stored weekly ledger yet).
"""
from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timezone

WINDOW = 6
DECAY = 0.65
MIN_MINUTES_SHARE = 0.4

PLAYER_WEIGHTS = {
    "GKP": {"pts90": 0.5, "saves90": 0.3, "bps90": 0.2},
    "DEF": {"pts90": 0.4, "xgi90": 0.2, "dc90": 0.2, "bps90": 0.2},
    "MID": {"pts90": 0.35, "xgi90": 0.35, "box90": 0.15, "bps90": 0.15},
    "FWD": {"pts90": 0.3, "xgi90": 0.4, "box90": 0.2, "bps90": 0.1},
}
UNIT_SHARE = {"GKP": 0.5, "DEF": 0.5, "MID": 0.35, "FWD": 0.3}

LABELS = ((75, "Flying"), (55, "Good"), (40, "Ticking over"), (25, "Quiet"), (0, "Out of it"))
BUY_SCORE = 55.0
BUY_PLAYER = 50.0
BUY_UNIT = 35.0
BUY_STARTS = 4
ENABLER_PRICE = 4.5

_CACHE: dict[tuple, tuple[float, sqlite3.Connection, dict]] = {}
_CACHE_SECONDS = 300


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _label(score: float | None) -> str:
    if score is None:
        return "Not playing"
    return next(lab for cut, lab in LABELS if score >= cut)


def _percentiles(values: dict[int, float]) -> dict[int, float]:
    if not values:
        return {}
    ordered = sorted(values.values())
    n = len(ordered)
    out = {}
    for k, v in values.items():
        below = sum(1 for x in ordered if x < v)
        equal = sum(1 for x in ordered if x == v)
        out[k] = 100.0 * (below + 0.5 * equal) / n
    return out


def _window_events(conn: sqlite3.Connection, season: str, upto: int | None = None) -> list[int]:
    rows = conn.execute(
        "SELECT DISTINCT event FROM player_gw_stats WHERE season = ? AND minutes > 0 AND event <= ? ORDER BY event DESC LIMIT ?",
        (season, upto if upto is not None else 99, WINDOW),
    ).fetchall()
    return sorted(r[0] for r in rows)


def _weights(events: list[int]) -> dict[int, float]:
    newest = max(events)
    return {e: DECAY ** (newest - e) for e in events}


def _team_units(conn: sqlite3.Connection, season: str, events: list[int], w: dict[int, float]) -> dict[int, dict]:
    team_of = {r[0]: r[1] for r in conn.execute("SELECT id, team_id FROM players")}
    xg = defaultdict(float)
    for pid, ev, x in conn.execute(
        f"SELECT player_id, event, xg FROM player_gw_stats WHERE season = ? AND event IN ({','.join('?' * len(events))})",
        (season, *events),
    ):
        t = team_of.get(pid)
        if t is not None and x:
            xg[(t, ev)] += x
    agg: dict[int, dict] = defaultdict(lambda: defaultdict(float))
    for ev, h, a, hs, as_ in conn.execute(
        f"SELECT event, team_h, team_a, team_h_score, team_a_score FROM fixtures "
        f"WHERE event IN ({','.join('?' * len(events))}) AND team_h_score IS NOT NULL",
        events,
    ):
        wt = w[ev]
        for team, opp, gf, ga in ((h, a, hs, as_), (a, h, as_, hs)):
            d = agg[team]
            d["m"] += wt
            d["n"] += 1
            d["gf"] += wt * gf
            d["ga"] += wt * ga
            d["xgf"] += wt * xg[(team, ev)]
            d["xga"] += wt * xg[(opp, ev)]
            d["cs"] += 1 if ga == 0 else 0
            d["pts"] += 3 if gf > ga else 1 if gf == ga else 0
    attack = {t: (d["gf"] + d["xgf"]) / (2 * d["m"]) for t, d in agg.items() if d["m"]}
    defence = {t: -(d["ga"] + d["xga"]) / (2 * d["m"]) for t, d in agg.items() if d["m"]}
    pa, pd = _percentiles(attack), _percentiles(defence)
    rank_a = {t: i + 1 for i, t in enumerate(sorted(attack, key=lambda t: -attack[t]))}
    rank_d = {t: i + 1 for i, t in enumerate(sorted(defence, key=lambda t: -defence[t]))}
    out = {}
    for t, d in agg.items():
        if not d["m"]:
            continue
        out[t] = {
            "attack": round(pa[t], 1), "defence": round(pd[t], 1), "matches": int(d["n"]),
            "attack_rank": rank_a[t], "defence_rank": rank_d[t], "teams": len(attack),
            "goals_for": round(d["gf"] / d["m"], 2), "goals_against": round(d["ga"] / d["m"], 2),
            "xg_for": round(d["xgf"] / d["m"], 2), "xg_against": round(d["xga"] / d["m"], 2),
            "clean_sheets": int(d["cs"]), "points": int(d["pts"]),
        }
    return out


def _box_touches(conn: sqlite3.Connection, since: str | None, until: str | None) -> dict[int, tuple[float, float]]:
    if not since:
        return {}
    out: dict[int, list] = defaultdict(lambda: [0.0, 0.0])
    for pid, mins, box in conn.execute(
        "SELECT player_id, minutes, touches_box FROM player_physical WHERE player_id IS NOT NULL "
        "AND competition LIKE '%Premier%' AND kickoff_utc >= ? AND kickoff_utc < ?", (since, until or "9999"),
    ):
        out[pid][0] += mins or 0
        out[pid][1] += box or 0
    return {p: (v[0], v[1]) for p, v in out.items()}


def _served_bans(conn: sqlite3.Connection, before: str | None) -> dict[int, set[int]]:
    """{team: players who missed the club's last finished league match through a ban and are available now}."""
    from fpl_agent.models.matchday_status import banned_for_match

    out: dict[int, set[int]] = {}
    rows = conn.execute(
        "SELECT id, home_team_id, away_team_id, kickoff_utc FROM match_intelligence WHERE status = 'FULL_TIME' "
        "AND kickoff_utc < ? ORDER BY kickoff_utc DESC", (before or "9999",),
    ).fetchall()
    for mid, h, a, _ in rows:
        for team in (h, a):
            if team not in out:
                out[team] = banned_for_match(conn, mid)
    return out


def _listed_out(conn: sqlite3.Connection, events: list[int]) -> dict[int, int]:
    """{player: club league matches in the window FotMob listed him out of (injury or ban) while FPL lists him available
    now}. Those were not his manager's choice (2026-12-18: Mateta started all three after a three-match ban and was
    refused as 'started 3 of 6')."""
    rows = conn.execute(
        f"SELECT u.player_id, COUNT(DISTINCT u.match_id) FROM match_unavailable u "
        f"JOIN match_intelligence mi ON mi.id = u.match_id JOIN fixtures f ON f.id = mi.fpl_fixture_id "
        f"JOIN players p ON p.id = u.player_id "
        f"WHERE f.event IN ({','.join('?' * len(events))}) AND p.status = 'a' GROUP BY u.player_id", tuple(events))
    return {r[0]: r[1] for r in rows if r[0] is not None}


def build_board(conn: sqlite3.Connection, upto: int | None = None) -> dict:
    """Every player's judgement: {"events": [...], "teams": {team: unit}, "players": {pid: judgement}}. `upto` replays
    the board as it stood after that gameweek (prices and flags are today's)."""
    key = (id(conn), upto)
    hit = _CACHE.get(key)
    if hit and hit[1] is conn and time.time() - hit[0] < _CACHE_SECONDS:
        return hit[2]
    season = conn.execute("SELECT MAX(season) FROM player_gw_stats").fetchone()[0]
    if not season:
        return {"events": [], "teams": {}, "players": {}}
    events = _window_events(conn, season, upto)
    if not events:
        return {"events": [], "teams": {}, "players": {}}
    w = _weights(events)
    teams = _team_units(conn, season, events, w)
    first_deadline = conn.execute("SELECT deadline_time FROM events WHERE id = ?", (min(events),)).fetchone()
    next_deadline = conn.execute("SELECT deadline_time FROM events WHERE id = ?", (max(events) + 1,)).fetchone()
    box = _box_touches(conn, first_deadline[0] if first_deadline else None, next_deadline[0] if next_deadline else None)
    served_ban = _served_bans(conn, next_deadline[0] if next_deadline else None)
    try:
        listed_out = _listed_out(conn, events)
    except sqlite3.OperationalError:
        listed_out = {}

    info = {}
    for r in conn.execute(
        "SELECT p.id, p.web_name, p.team_id, p.status, et.singular_name_short AS pos FROM players p "
        "JOIN element_types et ON et.id = p.element_type"
    ):
        info[r[0]] = {"name": r[1], "team_id": r[2], "status": r[3], "pos": r[4]}
    price = {r[0]: r[1] / 10 for r in conn.execute(
        "SELECT player_id, value_tenths FROM player_price_history WHERE valid_until IS NULL")}

    stats: dict[int, dict] = defaultdict(lambda: defaultdict(float))
    for r in conn.execute(
        f"SELECT player_id, event, minutes, starts, total_points, xg, xa, bps, defensive_contribution, saves "
        f"FROM player_gw_stats WHERE season = ? AND event IN ({','.join('?' * len(events))})",
        (season, *events),
    ):
        pid, ev = r[0], r[1]
        wt = w[ev]
        s = stats[pid]
        s["wmin"] += wt * (r[2] or 0)
        s["min"] += r[2] or 0
        s["starts"] += r[3] or 0
        s["pts"] += wt * (r[4] or 0)
        s["xgi"] += wt * ((r[5] or 0) + (r[6] or 0))
        s["bps"] += wt * (r[7] or 0)
        s["dc"] += wt * (r[8] or 0)
        s["saves"] += wt * (r[9] or 0)
        s["raw_pts"] += r[4] or 0
        if ev == max(events):
            s["started_last"] = float(r[3] or 0)

    min_wmin = MIN_MINUTES_SHARE * 90 * sum(w.values())
    per90: dict[str, dict[str, dict[int, float]]] = {pos: defaultdict(dict) for pos in PLAYER_WEIGHTS}
    for pid, s in stats.items():
        meta = info.get(pid)
        if not meta or s["wmin"] < min_wmin:
            continue
        n90 = s["wmin"] / 90
        pos = meta["pos"]
        m = {"pts90": s["pts"] / n90, "xgi90": s["xgi"] / n90, "bps90": s["bps"] / n90,
             "dc90": s["dc"] / n90, "saves90": s["saves"] / n90}
        bm, bt = box.get(pid, (0.0, 0.0))
        m["box90"] = bt / (bm / 90) if bm >= 90 else 0.0
        for key in PLAYER_WEIGHTS[pos]:
            per90[pos][key][pid] = m[key]

    player_score: dict[int, float] = {}
    for pos, metrics in per90.items():
        pct = {k: _percentiles(v) for k, v in metrics.items()}
        for pid in next(iter(metrics.values()), {}):
            player_score[pid] = sum(PLAYER_WEIGHTS[pos][k] * pct[k][pid] for k in PLAYER_WEIGHTS[pos])

    players = {}
    for pid, meta in info.items():
        pos = meta["pos"]
        s = stats.get(pid, {})
        unit_team = teams.get(meta["team_id"])
        unit = None
        if unit_team:
            unit = unit_team["defence"] if pos in ("GKP", "DEF") else unit_team["attack"]
        ps = player_score.get(pid)
        score = None if ps is None or unit is None else (1 - UNIT_SHARE[pos]) * ps + UNIT_SHARE[pos] * unit
        starts = int(s.get("starts", 0))
        team_matches = unit_team["matches"] if unit_team else len(events)
        out_for = min(listed_out.get(pid, 0), max(team_matches - starts, 0))
        eligible = team_matches - out_for
        reasons = []
        if ps is not None:
            reasons.append(f"{int(s.get('raw_pts', 0))} pts in his last {len(events)}, started {starts} of {team_matches}"
                           + (f" ({out_for} missed injured or banned)" if out_for else ""))
            reasons.append(f"form {ps:.0f}/100 for a {pos}")
        else:
            reasons.append(f"{int(s.get('min', 0))} minutes in his last {len(events)}")
        if unit_team:
            if pos in ("GKP", "DEF"):
                reasons.append(f"{unit_team['clean_sheets']} clean sheets in {team_matches}, conceding {unit_team['goals_against']:.1f} a game "
                               f"({unit_team['xg_against']:.2f} xG): {_ordinal(unit_team['defence_rank'])} best defence")
            else:
                reasons.append(f"team scoring {unit_team['goals_for']:.1f} a game ({unit_team['xg_for']:.2f} xG): "
                               f"{_ordinal(unit_team['attack_rank'])} best attack")
        available = meta["status"] == "a"
        p = price.get(pid)
        served = served_ban.get(meta["team_id"], set())
        # A match he was listed out of is not held against him, but he needs two starts since and the last one.
        playing = (starts + (1 if pid in served and not out_for else 0) >= min(BUY_STARTS, max(eligible, 2))
                   and (s.get("started_last", 0) >= 1 or pid in served))
        if not available or not playing:
            approved = False
        elif p is not None and p <= ENABLER_PRICE:
            approved = True
        else:
            approved = (score is not None and score >= BUY_SCORE and ps >= BUY_PLAYER and unit >= BUY_UNIT)
        players[pid] = {
            "player_id": pid, "name": meta["name"], "position": pos, "team_id": meta["team_id"], "price": p,
            "score": None if score is None else round(score, 1),
            "player": None if ps is None else round(ps, 1),
            "unit": unit, "label": _label(score), "starts": starts, "team_matches": team_matches,
            "playing": playing, "available": available, "approved": approved, "reasons": reasons,
        }
    _apply_value_rule(players)
    board = {"events": events, "teams": teams, "players": players}
    _CACHE[key] = (time.time(), conn, board)
    return board


VALUE_GAP_PRICE = 1.5
VALUE_GAP_SCORE = 10.0
VALUE_RIVALS = 2


def _apply_value_rule(players: dict[int, dict]) -> None:
    """A pundit does not pay a premium for a player others in his position are outplaying for much less: refused when
    VALUE_RIVALS approved players in his position cost VALUE_GAP_PRICE or more less and score VALUE_GAP_SCORE higher."""
    by_pos: dict[str, list[dict]] = defaultdict(list)
    for j in players.values():
        if j["approved"] and j["score"] is not None and j["price"] is not None:
            by_pos[j["position"]].append(j)
    for j in [x for group in by_pos.values() for x in group]:
        if j["price"] <= ENABLER_PRICE:
            continue
        rivals = sorted(
            (r for r in by_pos[j["position"]]
             if r["price"] <= j["price"] - VALUE_GAP_PRICE and r["score"] >= j["score"] + VALUE_GAP_SCORE),
            key=lambda r: -r["score"],
        )
        if len(rivals) >= VALUE_RIVALS:
            j["approved"] = False
            j["outplayed_by"] = [r["player_id"] for r in rivals[:3]]
            names = ", ".join(f"{r['name']} (£{r['price']}m)" for r in rivals[:3])
            j["reasons"].append(f"better value: {names}")


LEDGER_KEY = "pundit_board_gw{}"
LEDGER_TOP = 150


def _frozen(board: dict, source: str) -> str:
    rows = {str(p): [j["score"], int(j["approved"]), int(j["playing"]), j["label"]]
            for p, j in board["players"].items() if j["score"] is not None or j["approved"]}
    return json.dumps({"events": board["events"], "source": source, "at": datetime.now(timezone.utc).isoformat(), "players": rows})


def freeze_for_next(conn: sqlite3.Connection) -> int | None:
    """Store the board for the next deadline, rewritten every cycle until that deadline passes, after which it stands."""
    row = conn.execute("SELECT id FROM events WHERE is_next = 1").fetchone()
    if not row:
        return None
    event = row[0]
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (LEDGER_KEY.format(event), _frozen(build_board(conn), "deadline"), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    return event


def backfill_ledger(conn: sqlite3.Connection, first: int = 7) -> list[int]:
    """Replayed boards for finished gameweeks with none stored (marked source 'replay': prices and flags are today's)."""
    done = []
    last = conn.execute("SELECT MAX(event) FROM player_gw_stats").fetchone()[0] or 0
    for event in range(first, last + 1):
        key = LEDGER_KEY.format(event)
        if conn.execute("SELECT 1 FROM app_meta WHERE key = ?", (key,)).fetchone():
            continue
        conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?)",
                     (key, _frozen(build_board(conn, upto=event - 1), "replay"), datetime.now(timezone.utc).isoformat()))
        done.append(event)
    conn.commit()
    return done


def ledger(conn: sqlite3.Connection) -> dict:
    """Each frozen board against the settled gameweek: among the top projections that week (players above
    ENABLER_PRICE), what the pundit's signings and refusals scored against their frozen projections."""
    season = conn.execute("SELECT MAX(season) FROM prediction_outcomes").fetchone()[0]
    weeks = []
    for key, value in conn.execute("SELECT key, value FROM app_meta WHERE key LIKE 'pundit_board_gw%'"):
        event = int(key.rsplit("gw", 1)[1])
        frozen = json.loads(value)
        preds = conn.execute(
            "SELECT po.player_id, po.predicted_median, po.actual_points FROM prediction_outcomes po "
            "JOIN player_price_history pr ON pr.player_id = po.player_id AND pr.valid_until IS NULL "
            "WHERE po.season = ? AND po.event = ? AND po.predicted_median IS NOT NULL AND po.actual_points IS NOT NULL "
            "AND pr.value_tenths > ? ORDER BY po.predicted_median DESC LIMIT ?",
            (season, event, int(ENABLER_PRICE * 10), LEDGER_TOP),
        ).fetchall()
        if not preds:
            continue
        groups = {"signed": [], "refused": [], "not playing": []}
        for pid, pm, ap in preds:
            f = frozen["players"].get(str(pid))
            if not f:
                continue
            g = "signed" if f[1] else ("refused" if f[2] else "not playing")
            groups[g].append((pm, ap))
        row = {"event": event, "source": frozen.get("source")}
        for g, v in groups.items():
            row[g] = {"n": len(v), "points": round(sum(a for _, a in v) / len(v), 2) if v else None,
                      "vs_projection": round(sum(a - p for p, a in v) / len(v), 2) if v else None}
        weeks.append(row)
    weeks.sort(key=lambda r: r["event"])
    total = {}
    for g in ("signed", "refused", "not playing"):
        n = sum(w[g]["n"] for w in weeks)
        total[g] = {"n": n, "vs_projection": round(sum(w[g]["vs_projection"] * w[g]["n"] for w in weeks if w[g]["n"]) / n, 2) if n else None,
                    "points": round(sum(w[g]["points"] * w[g]["n"] for w in weeks if w[g]["n"]) / n, 2) if n else None}
    edge = [w for w in weeks if w["signed"]["n"] and w["refused"]["n"]]
    total["weeks_signed_ahead"] = sum(1 for w in edge if w["signed"]["vs_projection"] > w["refused"]["vs_projection"])
    total["weeks"] = len(edge)
    return {"weeks": weeks, "total": total}


def judge(conn: sqlite3.Connection, player_id: int) -> dict | None:
    return build_board(conn)["players"].get(player_id)


def buy_blocks(conn: sqlite3.Connection, candidate_ids, squad_ids) -> set[int]:
    """Candidates the pundit would not sign this week."""
    players = build_board(conn)["players"]
    squad = set(squad_ids)
    return {p for p in candidate_ids if p not in squad and not (players.get(p) or {}).get("approved", False)}


def squad_reads(conn: sqlite3.Connection, squad_ids) -> tuple[set[int], set[int]]:
    """(owned players to keep: Flying, owned players the pundit would let go: Quiet, Out of it or Not playing)."""
    players = build_board(conn)["players"]
    keep, release = set(), set()
    for p in squad_ids:
        j = players.get(p)
        if not j:
            continue
        if j["label"] == "Flying" and j["playing"]:
            keep.add(p)
        elif j["label"] in ("Quiet", "Out of it", "Not playing"):
            release.add(p)
    return keep, release
