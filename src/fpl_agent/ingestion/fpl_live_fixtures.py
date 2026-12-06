"""Match status, score and minute from FPL's own fixtures when FotMob will not answer (2026-12-05: FotMob's match API began
returning 401 to almost every request, so no match reached LIVE and Matchday TV showed nothing in play).

FPL's `fixtures/?event=N` is the official record the points come from: `started`, `finished_provisional`, `minutes` and the
score. A tracked match whose FotMob read is older than STALE_SECONDS takes its status, score and minute from it. FotMob
data, when it answers again, overwrites this on its next read. No shots, stats or half-time state come from FPL: a match at
45 minutes is shown as live."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone

STALE_SECONDS = 120
_CACHE: dict[int, tuple[float, list]] = {}
_TTL = 15.0


def _fixtures(event: int, adapter=None) -> list[dict]:
    hit = _CACHE.get(event)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    if adapter is None:
        from fpl_agent.ingestion.fpl_api import FPLApiAdapter

        adapter = FPLApiAdapter(timeout=8.0, max_retries=1)
    data = adapter.fetch_event_fixtures(event).data or []
    _CACHE[event] = (time.time(), data)
    return data


def fpl_state(f: dict) -> str | None:
    if f.get("finished") or f.get("finished_provisional"):
        return "FULL_TIME"
    if f.get("started"):
        return "LIVE"
    return None


FULL_READ_MINUTES = 110
RECOVER_DAYS = 7


def recover_after_outage(conn: sqlite3.Connection, limit: int = 4, now: datetime | None = None) -> dict:
    """Matches marked finished from FPL while FotMob refused have no full-time FotMob read (line-ups, shots, stats, stories).
    Each cycle retries up to `limit` of them, newest first, and stops at the first refusal."""
    from fpl_agent.ingestion.fotmob_source import FotMobFetchError, sync_match
    from fpl_agent.ingestion.my_team import resolve_tracked_squad_ids

    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=RECOVER_DAYS)).isoformat()
    rows = conn.execute(
        "SELECT mi.id, mi.kickoff_utc, mi.retrieved_at, mi.source, ht.name AS home_name, at.name AS away_name FROM match_intelligence mi "
        "JOIN teams ht ON ht.id = mi.home_team_id JOIN teams at ON at.id = mi.away_team_id "
        "WHERE mi.status = 'FULL_TIME' AND mi.kickoff_utc >= ? ORDER BY mi.kickoff_utc DESC", (since,),
    ).fetchall()
    from fpl_agent.providers.bsd import stand_in_providers

    providers = stand_in_providers(conn)
    rank = [p.source_name for p in providers]
    due = []
    for r in rows:
        try:
            kickoff = datetime.fromisoformat(r["kickoff_utc"].replace("Z", "+00:00"))
            read = datetime.fromisoformat(r["retrieved_at"].replace("Z", "+00:00")) if r["retrieved_at"] else None
        except ValueError:
            continue
        held = r["source"] or "fotmob"
        complete = read is not None and read >= kickoff + timedelta(minutes=FULL_READ_MINUTES)
        # A full read by FotMob or the best stand-in is final; a lesser stand-in's is upgraded when a better one answers.
        if not complete or (held != "fotmob" and held != rank[0]):
            due.append((r, kickoff))
    out = {"due": len(due), "recovered": 0, "refused": False, "espn": 0}
    squad = resolve_tracked_squad_ids(conn) if due else None
    fotmob_ok = True
    for r, kickoff in due[:limit]:
        if fotmob_ok:
            try:
                sync_match(conn, r["home_name"], r["away_name"], kickoff.date(), squad)
                out["recovered"] += 1
                continue
            except FotMobFetchError:
                out["refused"] = True
                fotmob_ok = False
        held = r["source"] or "fotmob"
        for prov in providers[:rank.index(held)] if held in rank[1:] else providers:
            try:
                sync_match(conn, r["home_name"], r["away_name"], kickoff.date(), squad, provider=prov)
                out["espn"] += 1
                break
            except FotMobFetchError:
                continue
    return out


def apply_fpl_fixture_state(conn: sqlite3.Connection, adapter=None, now: datetime | None = None) -> int:
    """Rows updated. Only tracked matches whose stored read is stale and whose FPL state says started or finished."""
    row = conn.execute("SELECT id FROM events WHERE is_current = 1").fetchone()
    if not row:
        return 0
    event = row[0]
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(seconds=STALE_SECONDS)).isoformat()
    updated = 0
    for f in _fixtures(event, adapter):
        state = fpl_state(f)
        if state is None or not f.get("kickoff_time"):
            continue
        day = f["kickoff_time"][:10]
        mi = conn.execute(
            "SELECT id, status, retrieved_at FROM match_intelligence WHERE home_team_id = ? AND away_team_id = ? "
            "AND substr(kickoff_utc, 1, 10) = ?", (f["team_h"], f["team_a"], day),
        ).fetchone()
        if mi is None or mi[1] == "FULL_TIME" or (mi[2] and mi[2] > cutoff):
            continue
        minute = None if state == "FULL_TIME" else f"{int(f.get('minutes') or 0)}’"
        conn.execute(
            "UPDATE match_intelligence SET status = ?, home_score = ?, away_score = ?, live_minute = ? WHERE id = ?",
            (state, f.get("team_h_score") or 0, f.get("team_a_score") or 0, minute, mi[0]),
        )
        updated += 1
    if updated:
        conn.commit()
    return updated
