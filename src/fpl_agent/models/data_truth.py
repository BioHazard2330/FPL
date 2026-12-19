"""Every finished league match checked against FPL's own numbers, and repaired where the feeds are wrong.

A feed's shot list must add up to the score once own goals are counted (FPL's `own_goals` per player and gameweek): the
goals in it by each side plus the own goals the other side put in. Found on the season's 150 matches (2026-12-19):

- an own goal listed as a goal shot by the player who put it in, for his own side (FotMob and BSD alike; 15 matches);
- a goal VAR ruled out kept as a goal (Barry at Ipswich, 2026-11-xx; 8 matches);
- a shot list that trails the score (BSD at the whistle: Coventry 0-6 Villa stopped at 72', Jackson's hat-trick read as two).

`repair` drops the own-goal shots, marks a goal followed within four minutes by a VAR event on the same player as
`Disallowed` (the chance stays a shot), and reads a match still short once more through the stand-in feeds. A team sheet
stored as official more than 90 minutes before kickoff (BSD's predicted elevens, 2026-12-18) goes back to predicted.
What is still wrong after that is reported, never approximated.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

VAR_WINDOW_MINUTES = 4
SHEET_LEAD_MINUTES = 90
REREAD_KEY = "data_truth_reread"
MAX_REREADS_PER_RUN = 5


def _games_per_event(conn: sqlite3.Connection) -> Counter:
    games: Counter = Counter()
    for ev, h, a in conn.execute("SELECT event, team_h, team_a FROM fixtures WHERE event IS NOT NULL"):
        games[(ev, h)] += 1
        games[(ev, a)] += 1
    return games


def _matches(conn: sqlite3.Connection, since: str | None) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT mi.id, mi.source, mi.home_team_id AS h, mi.away_team_id AS a, mi.kickoff_utc, f.team_h_score AS hs, "
        "f.team_a_score AS as_, f.event AS ev FROM match_intelligence mi JOIN fixtures f ON f.id = mi.fpl_fixture_id "
        "WHERE mi.status = 'FULL_TIME' AND f.team_h_score IS NOT NULL AND f.team_a_score IS NOT NULL AND mi.kickoff_utc >= ?",
        (since or "",),
    ).fetchall()


def _own_goals(conn: sqlite3.Connection, m: sqlite3.Row, team_of: dict, games: Counter, season: str) -> dict[int, int]:
    """{player: own goals} for this match, from FPL's gameweek rows; only for clubs with one match that gameweek."""
    out = {}
    for pid, n in conn.execute(
        "SELECT player_id, own_goals FROM player_gw_stats WHERE season = ? AND event = ? AND own_goals > 0", (season, m["ev"]),
    ):
        team = team_of.get(pid)
        if team in (m["h"], m["a"]) and games[(m["ev"], team)] == 1:
            out[pid] = n
    return out


def _tally(conn: sqlite3.Connection, m: sqlite3.Row, team_of: dict, own: dict[int, int]) -> tuple[Counter, list[sqlite3.Row]]:
    goals = conn.execute(
        "SELECT rowid AS rid, team_id, player_id, minute FROM match_shots WHERE match_id = ? AND outcome = 'Goal'", (m["id"],),
    ).fetchall()
    tally: Counter = Counter()
    for g in goals:
        tally[g["team_id"] or team_of.get(g["player_id"])] += 1
    for pid, n in own.items():
        tally[m["a"] if team_of[pid] == m["h"] else m["h"]] += n
    return tally, goals


def _context(conn: sqlite3.Connection):
    season = conn.execute("SELECT MAX(season) FROM player_gw_stats").fetchone()[0] or ""
    team_of = dict(conn.execute("SELECT id, team_id FROM players").fetchall())
    return season, team_of, _games_per_event(conn)


def audit(conn: sqlite3.Connection, since: str | None = None) -> list[dict]:
    """Finished matches whose stored goals do not add up to FPL's score: {match_id, home, away, score, stored, gap}."""
    season, team_of, games = _context(conn)
    out = []
    for m in _matches(conn, since):
        own = _own_goals(conn, m, team_of, games, season)
        tally, _ = _tally(conn, m, team_of, own)
        stored = (tally[m["h"]], tally[m["a"]])
        if stored != (m["hs"], m["as_"]):
            out.append({"match_id": m["id"], "home": m["h"], "away": m["a"], "kickoff": m["kickoff_utc"],
                        "score": (m["hs"], m["as_"]), "stored": stored, "source": m["source"]})
    return out


def _drop_own_goal_shots(conn, m, team_of, own, tally) -> int:
    dropped = 0
    for pid, n in own.items():
        side = team_of[pid]
        score = m["hs"] if side == m["h"] else m["as_"]
        rows = conn.execute(
            "SELECT rowid FROM match_shots WHERE match_id = ? AND outcome = 'Goal' AND player_id = ? ORDER BY minute DESC",
            (m["id"], pid),
        ).fetchall()
        for (rid,) in rows[:n]:
            if tally[side] <= score:
                break
            conn.execute("DELETE FROM match_shots WHERE rowid = ?", (rid,))
            tally[side] -= 1
            dropped += 1
    return dropped


def _mark_disallowed(conn, m, team_of, tally, goals) -> int:
    marked = 0
    for g in goals:
        side = g["team_id"] or team_of.get(g["player_id"])
        score = m["hs"] if side == m["h"] else m["as_"]
        if side is None or tally[side] <= score or g["player_id"] is None or g["minute"] is None:
            continue
        var = conn.execute(
            "SELECT 1 FROM match_events WHERE match_id = ? AND event_type = 'VAR' AND player_id = ? AND minute BETWEEN ? AND ?",
            (m["id"], g["player_id"], g["minute"], g["minute"] + VAR_WINDOW_MINUTES),
        ).fetchone()
        if var is None:
            continue
        exists = conn.execute("SELECT 1 FROM match_shots WHERE rowid = ? AND outcome = 'Goal'", (g["rid"],)).fetchone()
        if exists is None:
            continue
        conn.execute("UPDATE match_shots SET outcome = 'Disallowed' WHERE rowid = ?", (g["rid"],))
        tally[side] -= 1
        marked += 1
    return marked


def _premature_sheets(conn: sqlite3.Connection, now: datetime) -> int:
    cutoff = (now + timedelta(minutes=SHEET_LEAD_MINUTES)).strftime("%Y-%m-%dT%H:%M:%S")
    return conn.execute(
        "UPDATE match_intelligence SET lineup_type = 'predicted' WHERE status = 'PRE_MATCH' AND COALESCE(lineup_type, '') != 'predicted' "
        "AND REPLACE(SUBSTR(kickoff_utc, 1, 19), ' ', 'T') > ? AND EXISTS (SELECT 1 FROM player_match_state p WHERE p.match_id = match_intelligence.id)",
        (cutoff,),
    ).rowcount


def _reread(conn: sqlite3.Connection, m: dict) -> bool:
    from fpl_agent.ingestion.fotmob_source import sync_match
    from fpl_agent.models.match_discovery import _register_from_stand_in

    names = dict(conn.execute("SELECT id, name FROM teams").fetchall())
    day = datetime.fromisoformat(m["kickoff"].replace("Z", "+00:00")).date()
    try:
        sync_match(conn, names[m["home"]], names[m["away"]], day)
        return True
    except Exception:
        return _register_from_stand_in(conn, names[m["home"]], names[m["away"]], day)


def repair(conn: sqlite3.Connection, now: datetime | None = None, since: str | None = None, reread: bool = True) -> dict:
    """Fix what can be fixed from FPL's own rows, read still-short matches once more, and report what remains."""
    now = now or datetime.now(timezone.utc)
    season, team_of, games = _context(conn)
    dropped = marked = 0
    touched: set[int] = set()
    for m in _matches(conn, since):
        own = _own_goals(conn, m, team_of, games, season)
        tally, goals = _tally(conn, m, team_of, own)
        if (tally[m["h"]], tally[m["a"]]) == (m["hs"], m["as_"]):
            continue
        d = _drop_own_goal_shots(conn, m, team_of, own, tally)
        k = _mark_disallowed(conn, m, team_of, tally, goals)
        if d or k:
            touched.add(m["id"])
        dropped += d
        marked += k
    for mid in touched:
        # Stories rebuild when their match's shots are newer than they are (match_analyst.refresh_stories).
        conn.execute("UPDATE match_shots SET retrieved_at = ? WHERE match_id = ?", (now.isoformat(), mid))
    sheets = _premature_sheets(conn, now)
    conn.commit()

    reread_ok = 0
    remaining = audit(conn, since)
    if reread and remaining:
        row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (REREAD_KEY,)).fetchone()
        tried = set(json.loads(row[0])) if row else set()
        for m in [r for r in remaining if r["match_id"] not in tried][:MAX_REREADS_PER_RUN]:
            tried.add(m["match_id"])
            if _reread(conn, m):
                reread_ok += 1
        conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                     (REREAD_KEY, json.dumps(sorted(tried)), now.isoformat()))
        conn.commit()
        if reread_ok:
            remaining = audit(conn, since)
    return {"own_goal_shots_dropped": dropped, "disallowed_marked": marked, "sheets_to_predicted": sheets,
            "reread": reread_ok, "remaining": remaining}
