"""The Premier League's own match feed (2026-12-05): the public API behind premierleague.com
(`sdp-prem-prod.premier-league-prod.pulselive.com`, no key), Opta's data. First stand-in while FotMob refuses.

Per match it carries the period and clock, the score, both line-ups with formation places, goals with the assister,
cards, substitutions, Opta's team statistics (279 of them, including expected goals and assists, xG on target, big chances
created and missed, touches in the opposition box, shots inside and outside the box) and Opta's minute-by-minute momentum.
Per-player shot counts come from ESPN's line-ups when it answers; per-player xG/xA from FPL's live feed after the sync
(`providers.espn.fill_xg_from_fpl`). Not in any open feed: shot locations and player ratings, so the shot map and ratings
stay empty rather than invented. Momentum is Opta's combined probability rescaled so the match's largest swing is 100."""
from __future__ import annotations

import json
import sqlite3
import time
import unicodedata
import urllib.request
from datetime import date as date_cls

BASE = "https://sdp-prem-prod.premier-league-prod.pulselive.com/api"
COMPETITION = 8
_TIMEOUT = 15
_CACHE: dict[str, tuple[float, object]] = {}
_TTL = 10.0


def _get(path: str):
    url = BASE + path
    hit = _CACHE.get(url)
    if hit and time.time() - hit[0] < _TTL:
        return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "fpl-agent/0.1"})
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            data = json.loads(r.read())
    except Exception as exc:
        from fpl_agent.ingestion.fotmob_source import FotMobFetchError

        raise FotMobFetchError(f"premier league request failed: {exc}") from exc
    _CACHE[url] = (time.time(), data)
    return data


def _fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().strip()


def _season(day: date_cls) -> int:
    return day.year if day.month >= 7 else day.year - 1


def _name(p: dict) -> str:
    return p.get("knownName") or f"{p.get('firstName', '')} {p.get('lastName', '')}".strip()


def _int(v, default=None):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


TEAM_STATS = (
    ("Ball possession", "possessionPercentage", lambda v: f"{v}%"), ("Total shots", "totalScoringAtt", None),
    ("Shots on target", "ontargetScoringAtt", None), ("Expected goals (xG)", "expectedGoals", lambda v: round(float(v), 2)),
    ("Corners", "wonCorners", None), ("Big chances", "bigChanceCreated", None), ("Big chances missed", "bigChanceMissed", None),
    ("Touches in opposition box", "touchesInOppBox", None), ("Tackles", "totalTackle", None), ("Interceptions", "interception", None),
    ("Blocks", "outfielderBlock", None), ("Clearances", "totalClearance", None), ("Duels won", "duelWon", None),
    ("Yellow cards", "totalYellowCard", None), ("Red cards", "totalRedCard", None),
)


def translate(match: dict, stats: list, momentum: dict, events: dict, lineups: dict, match_id: str,
              home_name: str, away_name: str, shots_by_name: dict | None = None) -> dict:
    """The Premier League's payloads -> the subset of FotMob's matchDetails shape the parsers read."""
    period = match.get("period") or ""
    details = ((momentum or {}).get("liveData") or {}).get("matchDetails") or {}
    started = period not in ("", "PreMatch") or bool(details.get("matchTime"))
    finished = period == "FullTime" or details.get("matchStatus") == "Played"
    minute = _int(details.get("matchTime")) or _int(match.get("clock"))
    short = "HT" if period == "HalfTime" else (f"{minute}’" if started and not finished and minute is not None else None)
    now_minute = 90 if finished else (45 if period == "HalfTime" else (minute or 0))
    side_ids = {"home": str((match.get("homeTeam") or {}).get("id")), "away": str((match.get("awayTeam") or {}).get("id"))}
    names = {"home": home_name, "away": away_name}

    person = {str(p.get("id")): _name(p) for key in ("home_team", "away_team")
              for p in ((lineups or {}).get(key) or {}).get("players") or []}
    sub_on: dict[str, int] = {}
    sub_off: dict[str, int] = {}
    facts = []
    goals_by: dict[str, int] = {}
    assists_by: dict[str, int] = {}
    for side, key in (("home", "homeTeam"), ("away", "awayTeam")):
        block = (events or {}).get(key) or {}
        for g in block.get("goals") or []:
            pid = str(g.get("playerId"))
            own = "own" in (g.get("goalType") or "").lower()
            assist = str(g["assistPlayerId"]) if g.get("assistPlayerId") else None
            facts.append({"eventId": f"pl-g-{pid}-{g.get('time')}", "type": "Goal", "time": _int(g.get("time")),
                          "isHome": side == "home", "player": {"id": f"pl:{pid}", "name": person.get(pid)},
                          "fullName": person.get(pid), "ownGoal": own,
                          **({"assistPlayerId": f"pl:{assist}", "assistStr": f"assist by {person.get(assist, '?')}"} if assist else {})})
            if not own:
                goals_by[pid] = goals_by.get(pid, 0) + 1
            if g.get("assistPlayerId"):
                assists_by[str(g["assistPlayerId"])] = assists_by.get(str(g["assistPlayerId"]), 0) + 1
        for c in block.get("cards") or []:
            facts.append({"eventId": f"pl-c-{c.get('playerId')}-{c.get('time')}", "type": "Card",
                          "card": "Red" if "red" in (c.get("type") or "").lower() else "Yellow",
                          "time": _int(c.get("time")), "isHome": side == "home",
                          "player": {"id": f"pl:{c.get('playerId')}", "name": person.get(str(c.get("playerId")))},
                          "fullName": person.get(str(c.get("playerId")))})
        for s in block.get("subs") or []:
            on = s.get("playerOnId") or s.get("playerInId") or s.get("onPlayerId")
            off = s.get("playerOffId") or s.get("playerOutId") or s.get("offPlayerId")
            t = _int(s.get("time"))
            if on:
                sub_on[str(on)] = t
            if off:
                sub_off[str(off)] = t
            facts.append({"eventId": f"pl-s-{on}-{off}-{t}", "type": "Substitution", "time": t, "isHome": side == "home",
                          "swap": [{"id": f"pl:{on}", "name": person.get(str(on))}, {"id": f"pl:{off}", "name": person.get(str(off))}]})
    if period in ("HalfTime", "SecondHalf", "FullTime"):
        facts.append({"eventId": "pl-ht", "type": "Half", "halfStrShort": "HT", "time": 45})

    lineup: dict = {"lineupType": "standard"}
    player_stats: dict = {}
    for side, key in (("home", "home_team"), ("away", "away_team")):
        team = (lineups or {}).get(key) or {}
        form = team.get("formation") or {}
        starter_ids = {str(x) for row in form.get("lineup") or [] for x in row}
        people = {str(p.get("id")): p for p in team.get("players") or []}
        starters, subs = [], []
        for pid, p in people.items():
            name = _name(p)
            fid = f"pl:{pid}"
            on, off = sub_on.get(pid), sub_off.get(pid)
            evs = ([{"type": "subIn", "time": on}] if on is not None else []) + ([{"type": "subOut", "time": off}] if off is not None else [])
            entry = {"id": fid, "name": name, "performance": {"substitutionEvents": evs}}
            is_starter = pid in starter_ids
            if started:
                played = (off if off is not None else now_minute) if is_starter else (
                    max(0, (off if off is not None else now_minute) - on) if on is not None else 0)
            else:
                played = None
            top = {"Goals": {"stat": {"value": goals_by.get(pid, 0)}}, "Assists": {"stat": {"value": assists_by.get(pid, 0)}}}
            shots = (shots_by_name or {}).get(_fold(name))
            if shots is not None:
                top["Total shots"] = {"stat": {"value": shots}}
            if played is not None:
                top["Minutes played"] = {"stat": {"value": played}}
            player_stats[fid] = {"stats": [{"key": "top_stats", "stats": top}]}
            (starters if is_starter else subs).append(entry)
        lineup["homeTeam" if side == "home" else "awayTeam"] = {
            "name": names[side], "formation": form.get("formation"), "starters": starters, "subs": subs,
        }

    by_side = {}
    for s in stats or []:
        side = "home" if str(s.get("teamId")) == side_ids["home"] else "away" if str(s.get("teamId")) == side_ids["away"] else None
        if side:
            by_side[side] = s.get("stats") or {}
    rows = []
    if by_side.get("home") and by_side.get("away"):
        for title, key, fmt in TEAM_STATS:
            h, a = by_side["home"].get(key), by_side["away"].get(key)
            if h is None and a is None:
                continue
            h, a = h or 0, a or 0
            rows.append({"title": title, "stats": [fmt(h) if fmt else _int(h, 0), fmt(a) if fmt else _int(a, 0)]})
        hp, ht = by_side["home"].get("accuratePass"), by_side["home"].get("totalPass")
        ap, at = by_side["away"].get("accuratePass"), by_side["away"].get("totalPass")
        if hp is not None and ht and ap is not None and at:
            rows.append({"title": "Accurate passes", "stats": [f"{_int(hp)} ({round(100 * hp / ht)}%)", f"{_int(ap)} ({round(100 * ap / at)}%)"]})

    momentum_points = []
    preds = [p for p in ((momentum or {}).get("liveData") or {}).get("predictions") or [] if p.get("type") == "Momentum"]
    combined = {}
    for p in preds:
        val = next((float(x.get("probability")) for x in p.get("prediction") or [] if x.get("type") == "Combined"), None)
        if val is not None and p.get("timeMin") is not None:
            combined[int(p["timeMin"])] = val  # Opta's combined is home minus away, the same sign as FotMob's
    peak = max((abs(v) for v in combined.values()), default=0)
    if peak > 0:
        momentum_points = [{"minute": m, "value": round(100 * v / peak)} for m, v in sorted(combined.items())]

    home_t, away_t = match.get("homeTeam") or {}, match.get("awayTeam") or {}
    return {
        "general": {
            "matchId": match_id, "leagueName": "Premier League",
            "matchTimeUTCDate": (match.get("kickoff") or "").replace(" ", "T") + "Z" if match.get("kickoff") else None,
            "homeTeam": {"name": home_name, "id": f"pl:{home_t.get('id')}"},
            "awayTeam": {"name": away_name, "id": f"pl:{away_t.get('id')}"},
            "started": started, "finished": finished,
        },
        "header": {"status": {"liveTime": {"short": short}} if short else {},
                   "teams": [{"score": _int(home_t.get("score"), 0)}, {"score": _int(away_t.get("score"), 0)}]},
        "content": {
            "lineup": lineup if (lineups or {}).get("home_team") else {},
            "playerStats": player_stats,
            "matchFacts": {"events": {"events": facts}},
            "stats": {"Periods": {"All": {"stats": [{"stats": rows}]}}} if rows else None,
            "momentum": {"main": {"data": momentum_points}} if momentum_points else False,
        },
    }


class PremierLeagueProvider:
    """`sync_match`'s provider interface over the Premier League's feed; returns the match's stored FotMob id when one
    exists so rows stay on the same match."""
    source_name = "premierleague"

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._events: dict[str, tuple[str, str, str, date_cls]] = {}

    def find_match(self, day: date_cls, home_team_name: str, away_team_name: str) -> str | None:
        from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

        want = (norm(home_team_name), norm(away_team_name))
        ev = self._conn.execute(
            "SELECT f.event FROM fixtures f JOIN teams h ON h.id = f.team_h JOIN teams a ON a.id = f.team_a "
            "WHERE h.name = ? AND a.name = ? AND substr(f.kickoff_time, 1, 10) = ?",
            (home_team_name, away_team_name, day.isoformat()),
        ).fetchone()
        if ev is None or ev[0] is None:
            return None
        data = _get(f"/v2/matches?competition={COMPETITION}&season={_season(day)}&matchweek={ev[0]}&_limit=100")
        items = data.get("data") if isinstance(data, dict) else data
        found = None
        for m in items or []:
            if (norm((m.get("homeTeam") or {}).get("name", "")), norm((m.get("awayTeam") or {}).get("name", ""))) == want:
                found = str(m.get("matchId"))
                break
        if found is None:
            return None
        row = self._conn.execute(
            "SELECT mi.fotmob_match_id FROM match_intelligence mi JOIN teams h ON h.id = mi.home_team_id "
            "JOIN teams a ON a.id = mi.away_team_id WHERE h.name = ? AND a.name = ? AND substr(mi.kickoff_utc, 1, 10) = ?",
            (home_team_name, away_team_name, day.isoformat()),
        ).fetchone()
        match_id = row[0] if row else f"pl:{found}"
        self._events[match_id] = (found, home_team_name, away_team_name, day)
        return match_id

    def fetch_match_details(self, match_id: str) -> dict:
        pl_id, home, away, day = self._events[match_id]
        match = _get(f"/v2/matches/{pl_id}")
        stats = _get(f"/v3/matches/{pl_id}/stats")
        events = _get(f"/v1/matches/{pl_id}/events")
        lineups = _get(f"/v3/matches/{pl_id}/lineups")
        try:
            momentum = _get(f"/v1/matches/{pl_id}/momentum")
        except Exception:
            momentum = {}
        url = pitch_url(momentum)
        if url:
            store_pitch_url(self._conn, match_id, url)
        return translate(match, stats, momentum, events, lineups, match_id, home, away, _espn_shots(day, home, away))


SIDE_Y = {"left": 0.12, "left/centre": 0.32, "centre/left": 0.32, "centre": 0.5, "centre/right": 0.68, "right/centre": 0.68, "right": 0.88}


def store_role_details(conn: sqlite3.Connection, match_row_id: int) -> int:
    """Role-engine rows (`player_match_detail`) for a finished match read from this feed: each starter on the formation
    grid (depth from his formation row, width from Opta's position side), with the minutes, goals, assists, shots and FPL
    xG/xA the sync stored. FotMob's passing and defensive counts are not in it; `roles.player_roles` reads each rate only
    over matches that carry it. Player ids are stored negative so they never meet FotMob's."""
    import json as _json
    from datetime import datetime, timezone

    from fpl_agent.ingestion.match_detail import role_for

    mi = conn.execute(
        "SELECT mi.kickoff_utc, h.name, a.name FROM match_intelligence mi JOIN teams h ON h.id = mi.home_team_id "
        "JOIN teams a ON a.id = mi.away_team_id WHERE mi.id = ?", (match_row_id,),
    ).fetchone()
    if mi is None or not mi[0]:
        return 0
    prov = PremierLeagueProvider(conn)
    fid = prov.find_match(date_cls.fromisoformat(mi[0][:10]), mi[1], mi[2])
    if fid is None:
        return 0
    pl_id = prov._events[fid][0]
    lineups = _get(f"/v3/matches/{pl_id}/lineups")
    try:
        momentum = _get(f"/v1/matches/{pl_id}/momentum")
    except Exception:
        momentum = {}
    side_of = {str(p.get("opPlayerId")): (p.get("positionSide") or "").lower()
               for t in ((momentum.get("liveData") or {}).get("lineUp") or []) for p in t.get("player") or []}
    now = datetime.now(timezone.utc).isoformat()
    n = 0
    for key in ("home_team", "away_team"):
        team = lineups.get(key) or {}
        form = team.get("formation") or {}
        rows = form.get("lineup") or []
        back_line = len(rows[1]) if len(rows) > 1 else 4
        grid = {}
        for depth, row in enumerate(rows):
            x = 0.1 if depth == 0 else 0.25 + 0.62 * (depth - 1) / max(1, len(rows) - 2)
            for i, pid in enumerate(row):
                y = SIDE_Y.get(side_of.get(str(pid), ""), (i + 1) / (len(row) + 1))
                grid[str(pid)] = (round(x, 3), round(y, 3))
        for p in team.get("players") or []:
            pid = str(p.get("id"))
            st = conn.execute(
                "SELECT player_id, team_id, minutes, goals, assists, shots, xg, xa FROM player_match_state "
                "WHERE match_id = ? AND fotmob_player_id = ?", (match_row_id, f"pl:{pid}"),
            ).fetchone()
            if st is None:
                continue
            x, y = grid.get(pid, (None, None))
            stats = {k: v for k, v in (("minutes_played", st[2]), ("goals", st[3]), ("assists", st[4]), ("total_shots", st[5]),
                                       ("expected_goals", st[6]), ("expected_assists", st[7])) if v is not None}
            conn.execute(
                "INSERT INTO player_match_detail (match_id, fotmob_player_id, player_id, team_id, started, role, line_x, line_y, formation, "
                "stats_json, retrieved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id, fotmob_player_id) DO UPDATE SET "
                "player_id=excluded.player_id, team_id=excluded.team_id, started=excluded.started, role=excluded.role, line_x=excluded.line_x, "
                "line_y=excluded.line_y, formation=excluded.formation, stats_json=excluded.stats_json, retrieved_at=excluded.retrieved_at",
                (match_row_id, -int(pid), st[0], st[1], int(pid in grid), role_for(x, y, back_line) if pid in grid else None, x, y,
                 form.get("formation"), _json.dumps(stats), now),
            )
            n += 1
    conn.commit()
    return n


def referee_for(conn: sqlite3.Connection, day: date_cls, home: str, away: str) -> str | None:
    """The appointed main referee from the Premier League's officials list for the match, once named."""
    prov = PremierLeagueProvider(conn)
    fid = prov.find_match(day, home, away)
    if fid is None:
        return None
    data = _get(f"/v1/matches/{prov._events[fid][0]}/officials")
    items = data if isinstance(data, list) else (data.get("matchOfficials") or data.get("officials") or data.get("data") or [])
    for o in items or []:
        role = (o.get("type") or o.get("role") or "").lower()
        if role != "referee":
            continue
        person = o.get("official") or o
        name = person.get("name") or " ".join(x for x in (person.get("firstName"), person.get("lastName")) if x)
        if name:
            return name.strip()
    return None


PITCH_KEY = "pitch_url_{}"


def pitch_url(momentum: dict) -> str | None:
    """FotMob's public animated pitch (the same page Live and Matchday TV embed) addressed by Opta's match, competition
    and season ids, which the Premier League's feed carries; FotMob's own match API is no longer needed to find it."""
    info = (momentum or {}).get("matchInfo") or {}
    mid = info.get("id")
    comp = (info.get("competition") or {}).get("id")
    season = (info.get("tournamentCalendar") or {}).get("id")
    if not (mid and comp and season):
        return None
    return f"https://pub.fotmob.com/prod/news/api/law?matchid={mid}&competition={comp}&season={season}&version=v4w"


def store_pitch_url(conn: sqlite3.Connection, match_id: str, url: str) -> None:
    """A link FotMob gave with Sportradar's id is never replaced by one built without it (that one never plays)."""
    old = conn.execute("SELECT value FROM app_meta WHERE key = ?", (PITCH_KEY.format(match_id),)).fetchone()
    if old and "srmatchid=" in old[0] and "srmatchid=" not in url:
        return
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (PITCH_KEY.format(match_id), url),
    )
    conn.commit()


def _espn_shots(day: date_cls, home: str, away: str) -> dict:
    """{folded player name: shots} from ESPN's line-ups for the same match; {} when ESPN does not answer."""
    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    try:
        from fpl_agent.providers import espn

        sb = espn._get(f"{espn.BASE}/scoreboard?dates={day.strftime('%Y%m%d')}")
        want = (norm(home), norm(away))
        event = None
        for e in sb.get("events") or []:
            comp = (e.get("competitions") or [{}])[0]
            sides = {c.get("homeAway"): norm(((c.get("team") or {}).get("displayName")) or "") for c in comp.get("competitors") or []}
            if (sides.get("home"), sides.get("away")) == want:
                event = e.get("id")
                break
        if event is None:
            return {}
        summary = espn._get(f"{espn.BASE}/summary?event={event}")
    except Exception:
        return {}
    out = {}
    for roster in summary.get("rosters") or []:
        for p in roster.get("roster") or []:
            for s in p.get("stats") or []:
                if s.get("name") == "totalShots" and s.get("value") is not None:
                    out[_fold((p.get("athlete") or {}).get("displayName", ""))] = _int(s["value"], 0)
    return out
