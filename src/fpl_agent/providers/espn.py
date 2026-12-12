"""ESPN as the match feed when FotMob refuses (2026-12-05). FotMob made a signed token mandatory on its match API from
2 December 2026; ESPN's public site API (the JSON espn.com itself reads, no key) carries the status (half-time included),
clock, score, both line-ups with substitutions, goals with the assister, cards, and team stats.

The provider hands `sync_match` a payload in FotMob's shape, keyed by the match's stored FotMob id when one exists, so
every reader of the match tables works unchanged. What ESPN does not carry is left out, never filled with zeros: no xG, no
shot map, no momentum, no player ratings, no box touches, no absence reasons. Player xG and xA for the match are taken
from FPL's own live feed after the sync (`fill_xg_from_fpl`)."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.request
from datetime import date as date_cls

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1"
_TIMEOUT = 15
_CACHE: dict[str, tuple[float, dict]] = {}
_TTL = 10.0


class EspnFetchError(Exception):
    pass


def _get(url: str) -> dict:
    hit = _CACHE.get(url)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "fpl-agent/0.1"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            data = json.loads(r.read())
    except Exception as exc:  # network, HTTP, JSON
        from fpl_agent.ingestion.fotmob_source import FotMobFetchError

        raise FotMobFetchError(f"espn request failed: {exc}") from exc
    _CACHE[url] = (time.time(), data)
    return data


def _minute(display: str | None) -> str | None:
    """ESPN "45'+5'" -> "45+5’" (FotMob's style); "" -> None."""
    if not display:
        return None
    return display.replace("'", "").strip() + "’"


def _minute_int(display: str | None) -> int | None:
    m = re.match(r"\s*(\d+)", display or "")
    return int(m.group(1)) if m else None


def _status(comp: dict) -> tuple[bool, bool, str | None]:
    st = (comp.get("status") or {})
    kind = (st.get("type") or {})
    name = kind.get("name") or ""
    state = kind.get("state")
    finished = bool(kind.get("completed")) or state == "post"
    started = state in ("in", "post")
    short = "HT" if name == "STATUS_HALFTIME" else (_minute(st.get("displayClock")) if started and not finished else None)
    return started, finished, short


def translate(summary: dict, match_id: str, home_name: str, away_name: str) -> dict:
    """ESPN summary -> the subset of FotMob's matchDetails shape the parsers read."""
    comp = ((summary.get("header") or {}).get("competitions") or [{}])[0]
    competitors = comp.get("competitors") or []
    side_of = {c.get("id"): c.get("homeAway") for c in competitors}
    score = {c.get("homeAway"): int(c["score"]) if str(c.get("score", "")).isdigit() else 0 for c in competitors}
    started, finished, short = _status(comp)
    status = comp.get("status") or {}
    now_minute = 90 if finished else (45 if short == "HT" else (_minute_int(status.get("displayClock")) or 0))

    key_events = summary.get("keyEvents") or []
    sub_minute: dict[str, int] = {}
    facts = []
    for i, k in enumerate(key_events):
        kind = ((k.get("type") or {}).get("text") or "")
        clock = (k.get("clock") or {}).get("displayValue")
        minute = _minute_int(clock)
        team = (k.get("team") or {}).get("id")
        is_home = None if team is None else side_of.get(team) == "home"
        parts = [((p or {}).get("athlete") or {}) for p in (k.get("participants") or [])]
        base = {"eventId": f"espn-{k.get('id') or i}", "time": minute, "isHome": is_home}
        if kind.lower().startswith("goal") or kind.lower().startswith("penalty - scored") or kind.lower() == "own goal":
            if not parts:
                continue
            ev = {**base, "type": "Goal", "player": {"id": f"espn:{parts[0].get('id')}", "name": parts[0].get("displayName")},
                  "fullName": parts[0].get("displayName")}
            if kind.lower() == "own goal":
                ev["ownGoal"] = True
            if len(parts) > 1 and parts[1].get("id"):
                ev["assistPlayerId"] = f"espn:{parts[1]['id']}"
                ev["assistStr"] = f"assist by {parts[1].get('displayName')}"
            facts.append(ev)
        elif "card" in kind.lower() and parts:
            facts.append({**base, "type": "Card", "card": "Red" if "red" in kind.lower() else "Yellow",
                          "player": {"id": f"espn:{parts[0].get('id')}", "name": parts[0].get("displayName")},
                          "fullName": parts[0].get("displayName")})
        elif kind.lower().startswith("substitution") and parts:
            for p in parts:
                if p.get("id") and minute is not None:
                    sub_minute.setdefault(str(p["id"]), minute)
        elif kind == "Halftime":
            facts.append({**base, "type": "Half", "halfStrShort": "HT"})

    lineup: dict = {"lineupType": "standard"}
    player_stats: dict = {}
    names = {"home": home_name, "away": away_name}
    for roster in summary.get("rosters") or []:
        side = roster.get("homeAway") or side_of.get((roster.get("team") or {}).get("id"))
        if side not in ("home", "away"):
            continue
        starters, subs = [], []
        for p in roster.get("roster") or []:
            ath = p.get("athlete") or {}
            aid = str(ath.get("id"))
            pid = f"espn:{aid}"
            stats = {s.get("name"): s.get("value") if s.get("value") is not None else s.get("displayValue")
                     for s in (p.get("stats") or [])}
            events = []
            on_min = off_min = None
            if p.get("subbedIn"):
                on_min = sub_minute.get(aid)
                events.append({"type": "subIn", "time": on_min})
            if p.get("subbedOut"):
                off_min = sub_minute.get(aid)
                events.append({"type": "subOut", "time": off_min})
            entry = {"id": pid, "name": ath.get("displayName") or "", "performance": {"substitutionEvents": events}}
            played = None
            if started:
                if p.get("starter"):
                    played = (off_min if off_min is not None else now_minute)
                elif p.get("subbedIn") and on_min is not None:
                    played = max(0, (off_min if off_min is not None else now_minute) - on_min)
                else:
                    played = 0
            top = {}
            for title, key in (("Goals", "totalGoals"), ("Assists", "goalAssists"), ("Total shots", "totalShots")):
                if stats.get(key) is not None:
                    try:
                        top[title] = {"stat": {"value": int(float(stats[key]))}}
                    except (TypeError, ValueError):
                        pass
            if played is not None:
                top["Minutes played"] = {"stat": {"value": played}}
            if top:
                player_stats[pid] = {"stats": [{"key": "top_stats", "stats": top}]}
            (starters if p.get("starter") else subs).append(entry)
        lineup["homeTeam" if side == "home" else "awayTeam"] = {
            "name": names[side], "formation": roster.get("formation"), "starters": starters, "subs": subs,
        }

    team_stats = {"home": {}, "away": {}}
    for t in (summary.get("boxscore") or {}).get("teams") or []:
        side = t.get("homeAway") or side_of.get((t.get("team") or {}).get("id"))
        if side in team_stats:
            team_stats[side] = {s.get("name"): s.get("displayValue") for s in t.get("statistics") or []}

    def pair(key: str, fmt=lambda v: v):
        h, a = team_stats["home"].get(key), team_stats["away"].get(key)
        return None if h is None or a is None else [fmt(h), fmt(a)]

    def accurate(side: str):
        s = team_stats[side]
        if s.get("accuratePasses") is None or not s.get("totalPasses"):
            return None
        acc, tot = int(float(s["accuratePasses"])), int(float(s["totalPasses"]))
        return f"{acc} ({round(100 * acc / tot) if tot else 0}%)"

    rows = []
    for title, key, fmt in (
        ("Ball possession", "possessionPct", lambda v: f"{v}%"), ("Total shots", "totalShots", str),
        ("Shots on target", "shotsOnTarget", str), ("Corners", "wonCorners", str), ("Tackles", "totalTackles", str),
        ("Interceptions", "interceptions", str), ("Blocks", "blockedShots", str), ("Clearances", "totalClearance", str),
        ("Yellow cards", "yellowCards", str), ("Red cards", "redCards", str),
    ):
        v = pair(key, fmt)
        if v:
            rows.append({"title": title, "stats": v})
    if accurate("home") and accurate("away"):
        rows.append({"title": "Accurate passes", "stats": [accurate("home"), accurate("away")]})

    home_c = next((c for c in competitors if c.get("homeAway") == "home"), {})
    away_c = next((c for c in competitors if c.get("homeAway") == "away"), {})
    return {
        "general": {
            "matchId": match_id, "leagueName": "Premier League", "matchTimeUTCDate": comp.get("date"),
            "homeTeam": {"name": home_name, "id": f"espn:{home_c.get('id')}"},
            "awayTeam": {"name": away_name, "id": f"espn:{away_c.get('id')}"},
            "started": started, "finished": finished,
        },
        "header": {"status": {"liveTime": {"short": short}} if short else {},
                   "teams": [{"score": score.get("home", 0)}, {"score": score.get("away", 0)}]},
        "content": {
            "lineup": lineup if started or summary.get("rosters") else {},
            "playerStats": player_stats,
            "matchFacts": {"events": {"events": facts}},
            "stats": {"Periods": {"All": {"stats": [{"stats": rows}]}}} if rows else None,
        },
    }


class EspnProvider:
    """`sync_match`'s provider interface over ESPN. `find_match` returns the match's stored FotMob id when one exists
    (so rows stay on the same match), else "espn:<event id>"."""
    source_name = "espn"

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._events: dict[str, tuple[str, str, str]] = {}

    def fetch_matches_for_date(self, day: date_cls) -> dict:
        return _get(f"{BASE}/scoreboard?dates={day.strftime('%Y%m%d')}")

    def find_match(self, day: date_cls, home_team_name: str, away_team_name: str) -> str | None:
        from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

        want = (norm(home_team_name), norm(away_team_name))
        event_id = None
        for e in self.fetch_matches_for_date(day).get("events") or []:
            comp = (e.get("competitions") or [{}])[0]
            sides = {c.get("homeAway"): norm(((c.get("team") or {}).get("displayName")) or "") for c in comp.get("competitors") or []}
            if (sides.get("home"), sides.get("away")) == want:
                event_id = str(e.get("id"))
                break
        if event_id is None:
            return None
        row = self._conn.execute(
            "SELECT mi.fotmob_match_id FROM match_intelligence mi JOIN teams h ON h.id = mi.home_team_id "
            "JOIN teams a ON a.id = mi.away_team_id WHERE h.name = ? AND a.name = ? AND substr(mi.kickoff_utc, 1, 10) = ?",
            (home_team_name, away_team_name, day.isoformat()),
        ).fetchone()
        match_id = row[0] if row else f"espn:{event_id}"
        self._events[match_id] = (event_id, home_team_name, away_team_name)
        return match_id

    def fetch_match_details(self, match_id: str) -> dict:
        event_id, home, away = self._events[match_id]
        return translate(_get(f"{BASE}/summary?event={event_id}"), match_id, home, away)


CUP_LEAGUES = ("uefa.champions", "uefa.europa", "uefa.europa.conf", "eng.fa", "eng.league_cup")
CUP_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer/{league}"


def cup_fetch(conn: sqlite3.Connection):
    """`fetch(match_id)` for the midweek watch: FotMob first, then BSD, else the same tie on ESPN's cup and European scoreboards,
    in FotMob's shape (line-ups, substitution minutes, goals, assists). ESPN carries no absence list, so a player left
    out reads as not in the squad rather than as injured."""
    from fpl_agent.ingestion.fotmob_source import FotMobFetchError, fetch_match_details
    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    def fetch(match_id: str) -> dict:
        if not match_id.startswith(("bsd:", "espn:")):
            try:
                return fetch_match_details(match_id)
            except FotMobFetchError:
                pass
        # BSD before ESPN: it lists the injured and suspended, so a player left out reads as absent, not dropped.
        try:
            from fpl_agent.providers import bsd

            if bsd.available():
                return bsd.cup_details(conn, match_id)
        except Exception:
            pass
        fx = conn.execute(
            "SELECT f.*, t.name AS club FROM team_other_competition_fixtures f JOIN teams t ON t.id = f.team_id "
            "WHERE f.fotmob_match_id = ? LIMIT 1", (match_id,),
        ).fetchone()
        if fx is None or not fx["kickoff_utc"]:
            raise FotMobFetchError(f"no fixture row for {match_id}")
        day = fx["kickoff_utc"][:10].replace("-", "")
        club = norm(fx["club"])
        for league in CUP_LEAGUES:
            try:
                sb = _get(f"{CUP_BASE.format(league=league)}/scoreboard?dates={day}")
            except FotMobFetchError:
                continue
            for e in sb.get("events") or []:
                comp = (e.get("competitions") or [{}])[0]
                sides = {c.get("homeAway"): ((c.get("team") or {}).get("displayName") or "") for c in comp.get("competitors") or []}
                if club not in (norm(sides.get("home", "")), norm(sides.get("away", ""))):
                    continue
                summary = _get(f"{CUP_BASE.format(league=league)}/summary?event={e.get('id')}")
                home = fx["club"] if norm(sides.get("home", "")) == club else sides.get("home", "")
                away = fx["club"] if norm(sides.get("away", "")) == club else sides.get("away", "")
                return translate(summary, match_id, home, away)
        raise FotMobFetchError(f"tie {match_id} not found on ESPN")

    return fetch


COMPETITION_NAME = {"uefa.champions": "Champions League", "uefa.europa": "Europa League",
                    "uefa.europa.conf": "Conference League", "eng.fa": "FA Cup", "eng.league_cup": "EFL Cup"}


def sync_cup_fixtures(conn: sqlite3.Connection, days_back: int = 2, days_ahead: int = 21) -> int:
    """Premier League clubs' cup and European ties from ESPN's scoreboards into `team_other_competition_fixtures`
    (2026-12-05: FotMob's team fixture lists refuse). A tie already stored for that club on that day is left alone;
    new ones are keyed `espn:<event id>`."""
    from datetime import datetime, timedelta, timezone

    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    clubs = {norm(r[1]): r[0] for r in conn.execute("SELECT id, name FROM teams")}
    now = datetime.now(timezone.utc)
    written = 0
    # ESPN's football scoreboards take one date at a time, not a range.
    days = [(now + timedelta(days=d)).strftime("%Y%m%d") for d in range(-days_back, days_ahead + 1)]
    boards = []
    for league in CUP_LEAGUES:
        for day in days:
            try:
                boards.append((league, _get(f"{CUP_BASE.format(league=league)}/scoreboard?dates={day}")))
            except Exception:
                continue
    for league, sb in boards:
        for e in sb.get("events") or []:
            comp = (e.get("competitions") or [{}])[0]
            sides = {c.get("homeAway"): c for c in comp.get("competitors") or []}
            kind = ((e.get("status") or {}).get("type") or {})
            for side, c in sides.items():
                team_id = clubs.get(norm(((c.get("team") or {}).get("displayName")) or ""))
                if team_id is None:
                    continue
                other = sides.get("away" if side == "home" else "home") or {}
                day = (e.get("date") or "")[:10]
                if conn.execute("SELECT 1 FROM team_other_competition_fixtures WHERE team_id = ? AND substr(kickoff_utc, 1, 10) = ?",
                                (team_id, day)).fetchone():
                    continue
                score = {s: _int_or_none((sides.get(s) or {}).get("score")) for s in ("home", "away")}
                conn.execute(
                    "INSERT OR IGNORE INTO team_other_competition_fixtures (team_id, fotmob_match_id, competition, opponent_name, "
                    "is_home, kickoff_utc, finished, home_score, away_score, source, retrieved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (team_id, f"espn:{e.get('id')}", COMPETITION_NAME.get(league, league), (other.get("team") or {}).get("displayName"),
                     int(side == "home"), (e.get("date") or "").replace("Z", ":00.000Z") if len(e.get("date") or "") == 17 else e.get("date"),
                     int(bool(kind.get("completed"))), score["home"], score["away"], "espn", now.isoformat()),
                )
                written += 1
    conn.commit()
    return written


def _int_or_none(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def commentary_for(day: date_cls, home_team_name: str, away_team_name: str) -> list[dict]:
    """ESPN's written commentary for a Premier League match, oldest first: [{minute, type, text}]; [] when not found."""
    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    want = (norm(home_team_name), norm(away_team_name))
    for e in _get(f"{BASE}/scoreboard?dates={day.strftime('%Y%m%d')}").get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        sides = {c.get("homeAway"): norm(((c.get("team") or {}).get("displayName")) or "") for c in comp.get("competitors") or []}
        if (sides.get("home"), sides.get("away")) == want:
            summary = _get(f"{BASE}/summary?event={e.get('id')}")
            out = []
            for c in summary.get("commentary") or []:
                text = c.get("text")
                if not text:
                    continue
                out.append({"minute": _minute_int((c.get("time") or {}).get("displayValue")),
                            "type": ((c.get("play") or {}).get("type") or {}).get("text") or "", "text": text})
            return out
    return []


def fill_xg_from_fpl(conn: sqlite3.Connection, match_id: int, live_payload: dict | None) -> int:
    """Player xG/xA for an ESPN-read match from FPL's live feed for the gameweek (one match each outside a double)."""
    if not live_payload:
        return 0
    stats = {}
    for el in live_payload.get("elements") or []:
        s = el.get("stats") or {}
        try:
            stats[el["id"]] = (float(s.get("expected_goals") or 0), float(s.get("expected_assists") or 0))
        except (TypeError, ValueError, KeyError):
            continue
    n = 0
    for pid, in conn.execute("SELECT player_id FROM player_match_state WHERE match_id = ? AND player_id IS NOT NULL", (match_id,)).fetchall():
        if pid in stats:
            conn.execute("UPDATE player_match_state SET xg = ?, xa = ? WHERE match_id = ? AND player_id = ?",
                         (stats[pid][0], stats[pid][1], match_id, pid))
            n += 1
    team_xg = conn.execute(
        "SELECT team_id, SUM(xg) FROM player_match_state WHERE match_id = ? AND team_id IS NOT NULL GROUP BY team_id", (match_id,),
    ).fetchall()
    for team_id, xg in team_xg:
        # Only where the feed had no team xG of its own (the Premier League's Opta figure is kept).
        conn.execute("UPDATE team_match_state SET xg = ? WHERE match_id = ? AND team_id = ? AND xg IS NULL",
                     (round(xg or 0, 2), match_id, team_id))
    conn.commit()
    return n
