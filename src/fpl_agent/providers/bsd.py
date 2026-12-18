"""BSD (Bzzoiro Sports Data, `sports.bzzoiro.com/api/v2`, free football tier, token in `BSD_API_KEY`), 2026-12-06.
First stand-in while FotMob refuses, ahead of the Premier League's feed and ESPN: it is the only free feed found with
every shot's position, xG and xG on target, player ratings and per-player xG/xA, besides line-ups with the injured and
suspended, incidents, team statistics (with team distance covered and sprints), momentum and touch heatmaps.

Coordinates are converted to FotMob's: shot positions are percentages of the pitch from the goal line being attacked
(x) and across (y), stored as metres on 105 x 68 attacking towards x = 105; the goal-mouth point is percentages with the
posts at about 44.6 and 55.4 and the bar at about 38 (fitted on BSD's own placement labels over eight matches, 220
shots), stored as metres across the pitch and height. A blocked shot is stored the way FotMob stored it: AttemptSaved,
not on target. Player ids are stored as `bsd:{id}` so they never meet FotMob's."""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date as date_cls
from datetime import datetime, timezone

import requests

from fpl_agent.config import get_bsd_key, load_dotenv

_logger = logging.getLogger(__name__)

BASE = "https://sports.bzzoiro.com/api/v2"
LEAGUE_ID = 1
_TIMEOUT = 20
_TTL = 10.0
_CACHE: dict[tuple, tuple[float, object]] = {}

PITCH_X, PITCH_Y = 105.0, 68.0
POST_LOW, POST_HIGH, BAR_Z = 44.6, 55.4, 38.0
GOAL_WIDTH, GOAL_HEIGHT = 7.32, 2.44

LIVE_STATUSES = {"1st_half", "2nd_half", "halftime", "inprogress", "extratime", "penalties"}
FINISHED_STATUSES = {"finished", "aet"}

OUTCOME = {"goal": "Goal", "save": "AttemptSaved", "block": "AttemptSaved", "miss": "Miss", "post": "Post"}
SITUATION = {"assisted": "RegularPlay", "regular": "IndividualPlay", "corner": "FromCorner", "fast-break": "FastBreak",
             "set-piece": "SetPiece", "throw-in-set-piece": "ThrowInSetPiece", "free-kick": "FreeKick", "penalty": "Penalty"}
BODY = {"right-foot": "RightFoot", "left-foot": "LeftFoot", "head": "Header"}

TEAM_STATS = (
    ("Total shots", "total_shots"), ("Shots on target", "shots_on_target"), ("Corners", "corner_kicks"),
    ("Big chances", "big_chances"), ("Big chances missed", "big_chances_missed"),
    ("Touches in opposition box", "touches_in_penalty_area"), ("Tackles", "total_tackles"),
    ("Interceptions", "interceptions"), ("Clearances", "clearances"), ("Yellow cards", "yellow_cards"),
    ("Red cards", "red_cards"), ("Number of sprints", "number_of_sprints"),
)


class BsdError(Exception):
    pass


def available() -> bool:
    load_dotenv()
    return bool(get_bsd_key())


# Seconds each payload is reused: the free tier is 7,500 requests a day and the live poller ticks about every 20s, so
# a match in play costs about 4 requests a minute (six at once for two hours, about 3,000).
_TTL_BY_KIND = {"events": 300.0, "lineups": 300.0, "player-stats": 120.0, "stats": 60.0, "incidents": 45.0, "heatmaps": 3600.0}
RESERVE = 400
_budget = {"left": None, "reset_at": 0.0}


def _ttl(path: str) -> float:
    tail = path.rstrip("/").rsplit("/", 1)[-1]
    if tail.isdigit():
        return 45.0
    return _TTL_BY_KIND.get(tail, _TTL)


def _note_budget(header: str | None) -> None:
    # RateLimit: "football";r=7499;t=49049 - requests left today and seconds to the reset
    if not header:
        return
    parts = dict(p.split("=", 1) for p in header.split(";") if "=" in p)
    try:
        _budget["left"] = int(parts["r"])
        _budget["reset_at"] = time.time() + int(parts.get("t", 0))
    except (KeyError, ValueError):
        pass


def budget_left() -> int | None:
    if _budget["left"] is not None and time.time() > _budget["reset_at"]:
        _budget["left"] = None
    return _budget["left"]


def _get(path: str, **params):
    key = (path, tuple(sorted(params.items())))
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _ttl(path):
        return hit[1]
    load_dotenv()
    token = get_bsd_key()
    from fpl_agent.ingestion.fotmob_source import FotMobFetchError

    if not token:
        raise FotMobFetchError("BSD_API_KEY not set")
    left = budget_left()
    if left is not None and left < RESERVE:
        if hit:
            return hit[1]
        raise FotMobFetchError(f"bsd daily allowance nearly spent ({left} left)")
    try:
        r = requests.get(BASE + path, params=params, headers={"Authorization": f"Token {token}"}, timeout=_TIMEOUT)
        _note_budget(r.headers.get("RateLimit"))
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        if hit:
            return hit[1]
        raise FotMobFetchError(f"bsd request failed: {exc}") from exc
    _CACHE[key] = (time.time(), data)
    return data


def _num(v, default=None):
    if v is None:
        return default
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v, default=None):
    n = _num(v)
    return int(n) if n is not None else default


def shot_metres(pos: dict) -> tuple[float | None, float | None]:
    if not pos or pos.get("x") is None or pos.get("y") is None:
        return None, None
    return round(PITCH_X * (1 - float(pos["x"]) / 100), 3), round(PITCH_Y * float(pos["y"]) / 100, 3)


def goal_mouth_metres(gm: dict) -> tuple[float | None, float | None]:
    if not gm or gm.get("y") is None:
        return None, None
    y = PITCH_Y / 2 + (float(gm["y"]) - 50) * GOAL_WIDTH / (POST_HIGH - POST_LOW)
    z = float(gm["z"]) * GOAL_HEIGHT / BAR_Z if gm.get("z") is not None else None
    return round(y, 3), (round(z, 3) if z is not None else None)


def _minute(m: int | None, added: int | None) -> int | None:
    if m is None:
        return None
    return int(m) + int(added or 0)


def shot_id(s: dict) -> str:
    pos = s.get("pos") or {}
    return f"bsd-{s.get('min')}+{s.get('added') or 0}-{s.get('player_id')}-{pos.get('x')}-{pos.get('y')}"


def live_clock(event: dict, now: datetime | None = None) -> int | None:
    """The minute from when BSD says the half actually kicked off, not its `current_minute` (2026-12-13: minute 3 seven
    minutes in). 45 or 90 are held while the half runs into stoppage time."""
    status = (event.get("status") or "").lower()
    if status not in ("1st_half", "2nd_half"):
        return None
    try:
        start = datetime.fromisoformat(str(event.get("period_started_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    gone = ((now or datetime.now(timezone.utc)) - start).total_seconds() / 60
    if gone < 0 or gone > 70:
        return None
    base, cap = (0, 45) if status == "1st_half" else (45, 90)
    return min(cap, base + int(gone) + 1)


def translate(event: dict, stats: dict, player_stats: dict, lineups: dict, incidents: dict, match_id: str,
              home_name: str, away_name: str) -> dict:
    """BSD's event payloads -> the subset of FotMob's matchDetails shape the parsers read."""
    status = (event.get("status") or "").lower()
    finished = status in FINISHED_STATUSES
    started = finished or status in LIVE_STATUSES
    minute = live_clock(event) or _int(event.get("current_minute"))
    short = "HT" if status == "halftime" else (f"{minute}’" if started and not finished and minute is not None else None)
    home_tid, away_tid = f"bsd:{event.get('home_team_id')}", f"bsd:{event.get('away_team_id')}"
    lu = (lineups or {}).get("lineups") or {}

    people: dict[str, str] = {}
    short_names: dict[str, str] = {}
    for side in ("home", "away"):
        team = lu.get(side) or {}
        for p in (team.get("players") or []) + (team.get("substitutes") or []):
            people[str(p.get("id"))] = p.get("name") or p.get("short_name") or ""
            short_names[(p.get("short_name") or "").lower()] = str(p.get("id"))
    for row in (player_stats or {}).get("player_stats") or []:
        people.setdefault(str(row.get("player_id")), "")

    sub_on: dict[str, int] = {}
    sub_off: dict[str, int] = {}
    facts = []
    for inc in (incidents or {}).get("incidents") or []:
        kind = inc.get("type")
        t = _minute(inc.get("minute"), inc.get("added_time"))
        is_home = inc.get("is_home")
        if kind == "goal":
            pid = str(inc.get("player_id"))
            assist_id = short_names.get((inc.get("assist") or "").lower())
            own = "own" in (inc.get("goal_type") or "").lower()
            facts.append({"eventId": f"bsd-g-{pid}-{t}", "type": "Goal", "time": t, "isHome": is_home,
                          "player": {"id": f"bsd:{pid}", "name": people.get(pid) or inc.get("player")},
                          "fullName": people.get(pid) or inc.get("player"), "ownGoal": own,
                          **({"assistStr": f"assist by {inc['assist']}"} if inc.get("assist") else {}),
                          **({"assistPlayerId": f"bsd:{assist_id}"} if assist_id else {})})
        elif kind == "card":
            pid = str(inc.get("player_id"))
            card = "Red" if "red" in (inc.get("card_type") or "").lower() else "Yellow"
            facts.append({"eventId": f"bsd-c-{pid}-{t}-{card}", "type": "Card", "card": card, "time": t, "isHome": is_home,
                          "player": {"id": f"bsd:{pid}", "name": people.get(pid) or inc.get("player")},
                          "fullName": people.get(pid) or inc.get("player")})
        elif kind == "substitution":
            on, off = str(inc.get("player_in_id")), str(inc.get("player_out_id"))
            sub_on[on], sub_off[off] = t, t
            facts.append({"eventId": f"bsd-s-{on}-{off}-{t}", "type": "Substitution", "time": t, "isHome": is_home,
                          "swap": [{"id": f"bsd:{on}", "name": people.get(on) or inc.get("player_in")},
                                   {"id": f"bsd:{off}", "name": people.get(off) or inc.get("player_out")}]})
        elif kind == "period" and inc.get("text") == "HT":
            facts.append({"eventId": "bsd-ht", "type": "Half", "halfStrShort": "HT", "time": 45})

    pstats = {str(r.get("player_id")): r for r in (player_stats or {}).get("player_stats") or []}
    now_minute = 90 if finished else (45 if status == "halftime" else (minute or 0))
    # BSD publishes a predicted eleven the day before (2026-12-18: four GW16 sheets stored as official, Tavernier read as
    # benched for Bournemouth v Coventry and projected 0.5); only its confirmed sheet, or a match under way, is official.
    official = (str((lineups or {}).get("lineup_status") or "").lower() == "confirmed"
                or status not in ("notstarted", "", None))
    lineup: dict = {"lineupType": "standard" if official else "predicted"}
    player_stats_out: dict = {}
    for side in ("home", "away"):
        team = lu.get(side) or {}
        if not team:
            continue
        groups = []
        for is_starter, key in ((True, "players"), (False, "substitutes")):
            entries = []
            for p in team.get(key) or []:
                pid = str(p.get("id"))
                fid = f"bsd:{pid}"
                on, off = sub_on.get(pid), sub_off.get(pid)
                evs = ([{"type": "subIn", "time": on}] if on is not None else []) + ([{"type": "subOut", "time": off}] if off is not None else [])
                entries.append({"id": fid, "name": p.get("name") or p.get("short_name"), "performance": {"substitutionEvents": evs}})
                st = pstats.get(pid)
                if st is not None:
                    played = _int(st.get("minutes_played"))
                elif started:
                    played = (off if off is not None else now_minute) if is_starter else (
                        max(0, (off if off is not None else now_minute) - on) if on is not None else 0)
                else:
                    played = None
                top: dict = {}
                if played is not None:
                    top["Minutes played"] = {"stat": {"value": played}}
                if st is not None:
                    for title, k in (("Goals", "goals"), ("Assists", "goal_assist"), ("Total shots", "total_shots"),
                                     ("Chances created", "key_pass")):
                        if st.get(k) is not None:
                            top[title] = {"stat": {"value": _int(st[k], 0)}}
                    for title, k in (("Expected goals (xG)", "expected_goals"), ("Expected assists (xA)", "expected_assists")):
                        top[title] = {"stat": {"value": round(_num(st.get(k), 0.0), 4)}}
                    if st.get("rating") is not None:
                        top["FotMob rating"] = {"stat": {"value": _num(st["rating"])}}
                player_stats_out[fid] = {"stats": [{"key": "top_stats", "stats": top}]}
            groups.append(entries)
        unavailable = []
        for u in ((lineups or {}).get("unavailable_players") or {}).get(side) or []:
            kind = {"injured": "injury", "suspended": "suspension"}.get((u.get("status") or "").lower(), u.get("status"))
            unavailable.append({"id": f"bsd:{u.get('id')}", "name": u.get("name"),
                                "unavailability": {"type": f"{kind}: {u['reason']}" if u.get("reason") else kind, "expectedReturn": None}})
        coach = event.get(f"{side}_coach") or {}
        lineup["homeTeam" if side == "home" else "awayTeam"] = {
            "name": home_name if side == "home" else away_name, "formation": team.get("formation"),
            "starters": groups[0], "subs": groups[1], "unavailable": unavailable,
            "coach": {"name": coach.get("name")} if coach.get("name") else {},
        }

    # BSD lists an own goal in its shot map as a shot by the player who put it in, credited to the other side
    # (2026-12-14: Kinsky's own goal for Hull read as a 0.81 xG Spurs goal); its incidents mark it, so it is left out.
    own_goals = {(_int(i.get("minute")), str(i.get("player_id"))) for i in (incidents or {}).get("incidents") or []
                 if i.get("type") == "goal" and str(i.get("goal_type") or "").lower() in ("owngoal", "own_goal")}
    shots = []
    for s in (stats or {}).get("shotmap") or []:
        if s.get("type") == "goal" and (_int(s.get("min")), str(s.get("player_id"))) in own_goals:
            continue
        x, y = shot_metres(s.get("pos") or {})
        gy, gz = goal_mouth_metres(s.get("gm") or {})
        t = _minute(s.get("min"), s.get("added"))
        kind = s.get("type")
        pid = str(s.get("player_id"))
        shots.append({
            "id": shot_id(s), "teamId": home_tid if s.get("home") else away_tid, "playerId": f"bsd:{pid}",
            "fullName": people.get(pid) or None, "min": t, "x": x, "y": y, "expectedGoals": s.get("xg"),
            "expectedGoalsOnTarget": s.get("xgot"), "isOnTarget": kind in ("goal", "save"),
            "eventType": OUTCOME.get(kind, "Miss"), "shotType": BODY.get(s.get("body"), "OtherBodyParts"),
            "situation": SITUATION.get(s.get("sit"), "RegularPlay"),
            "period": "FirstHalf" if (s.get("min") or 0) <= 45 else "SecondHalf",
            "goalCrossedY": gy, "goalCrossedZ": gz,
        })

    rows = []
    sides = (stats or {}).get("stats") or {}
    h, a = sides.get("home") or {}, sides.get("away") or {}
    if h and a:
        rows.append({"title": "Ball possession", "stats": [f"{_int(h.get('ball_possession'), 0)}%", f"{_int(a.get('ball_possession'), 0)}%"]})
        hx, ax = _num((h.get("xg") or {}).get("actual")) or _num(h.get("expected_goals")), _num((a.get("xg") or {}).get("actual")) or _num(a.get("expected_goals"))
        if hx is not None and ax is not None:
            rows.append({"title": "Expected goals (xG)", "stats": [round(hx, 2), round(ax, 2)]})
        for title, k in TEAM_STATS:
            if h.get(k) is None and a.get(k) is None:
                continue
            rows.append({"title": title, "stats": [_int(h.get(k), 0), _int(a.get(k), 0)]})
        duels = [(_int(t.get("ground_duels"), 0) or 0) + (_int(t.get("aerial_duels"), 0) or 0) for t in (h, a)]
        if any(duels):
            rows.append({"title": "Duels won", "stats": duels})
        dist = [_distance_m(t.get("distance_covered")) for t in (h, a)]
        if all(d is not None for d in dist):
            rows.append({"title": "Distance covered", "stats": dist})
        if h.get("accurate_passes") is not None and h.get("pass_accuracy_pct") is not None:
            rows.append({"title": "Accurate passes", "stats": [
                f"{_int(t.get('accurate_passes'), 0)} ({round(_num(t.get('pass_accuracy_pct'), 0))}%)" for t in (h, a)]})

    momentum = [{"minute": int(m["m"]), "value": int(m["v"])} for m in (stats or {}).get("momentum") or []
                if m.get("m") is not None and m.get("v") is not None]

    kick = event.get("event_date") or ""
    return {
        "general": {
            "matchId": match_id, "leagueName": "Premier League",
            "matchTimeUTCDate": kick.replace("+00:00", "Z") if kick else None,
            "homeTeam": {"name": home_name, "id": home_tid}, "awayTeam": {"name": away_name, "id": away_tid},
            "started": started, "finished": finished,
        },
        "header": {"status": {"liveTime": {"short": short}} if short else {},
                   "teams": [{"score": _int(event.get("home_score"), 0)}, {"score": _int(event.get("away_score"), 0)}]},
        "content": {
            "lineup": lineup if lu.get("home") else {},
            "playerStats": player_stats_out,
            "matchFacts": {"events": {"events": facts}},
            "shotmap": {"shots": shots},
            "stats": {"Periods": {"All": {"stats": [{"stats": rows}]}}} if rows else None,
            "momentum": {"main": {"data": momentum}} if momentum else False,
        },
    }


def _distance_m(v) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).lower().replace(",", "").strip()
    try:
        if s.endswith("km"):
            return int(round(float(s[:-2]) * 1000))
        if s.endswith("m"):
            return int(round(float(s[:-1])))
        return int(float(s))
    except ValueError:
        return None


def find_event(day: date_cls, home_team_name: str, away_team_name: str, league_id: int = LEAGUE_ID) -> dict | None:
    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    want = (norm(home_team_name), norm(away_team_name))
    data = _get("/events/", league_id=league_id, date_from=day.isoformat(), date_to=day.isoformat(), limit=50)
    for e in data.get("results") or []:
        if (norm(e.get("home_team") or ""), norm(e.get("away_team") or "")) == want:
            return e
    return None


class BsdProvider:
    """`sync_match`'s provider interface over BSD; reuses the match's stored id when one exists so rows stay on the
    same match."""
    source_name = "bsd"

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self._events: dict[str, tuple[int, str, str, date_cls]] = {}

    def find_match(self, day: date_cls, home_team_name: str, away_team_name: str) -> str | None:
        found = find_event(day, home_team_name, away_team_name)
        if found is None:
            return None
        # The stored row for this match under any id (FotMob's number once FotMob has answered for it, else BSD's), names
        # compared through the shared normaliser: callers pass BSD's, the Premier League's or FPL's spelling
        # (2026-12-12: "Ipswich Town" missed the stored "Ipswich" after FotMob took the row, and a second row was made).
        from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

        want = (norm(home_team_name), norm(away_team_name))
        rows = self._conn.execute(
            "SELECT mi.fotmob_match_id, h.name, a.name FROM match_intelligence mi JOIN teams h ON h.id = mi.home_team_id "
            "JOIN teams a ON a.id = mi.away_team_id WHERE substr(mi.kickoff_utc, 1, 10) = ? ORDER BY mi.retrieved_at DESC",
            (day.isoformat(),),
        ).fetchall()
        row = next((r for r in rows if (norm(r[1]), norm(r[2])) == want), None)
        match_id = row[0] if row else f"bsd:{found['id']}"
        self._events[match_id] = (int(found["id"]), home_team_name, away_team_name, day)
        return match_id

    def fetch_match_details(self, match_id: str) -> dict:
        eid, home, away, day = self._events[match_id]
        event = _get(f"/events/{eid}/")
        stats = _optional(f"/events/{eid}/stats/")
        player_stats = _optional(f"/events/{eid}/player-stats/")
        lineups = _optional(f"/events/{eid}/lineups/")
        incidents = _optional(f"/events/{eid}/incidents/")
        _remember_pitch(self._conn, match_id, day, home, away)
        store_event_id(self._conn, match_id, eid)
        return translate(event, stats, player_stats, lineups, incidents, match_id, home, away)


def _optional(path: str) -> dict:
    try:
        return _get(path)
    except Exception as e:
        _logger.info("bsd %s unavailable: %s", path, e)
        return {}


def _remember_pitch(conn: sqlite3.Connection, match_id: str, day: date_cls, home: str, away: str) -> None:
    """The animated pitch is built from Opta's ids in the Premier League's momentum feed; keep it when BSD carries the
    match."""
    try:
        from fpl_agent.providers import premier_league as pl

        prov = pl.PremierLeagueProvider(conn)
        fid = prov.find_match(day, home, away)
        if fid is None:
            return
        url = pl.pitch_url(pl._get(f"/v1/matches/{prov._events[fid][0]}/momentum"))
        if url:
            pl.store_pitch_url(conn, match_id, url)
    except Exception as e:
        _logger.info("pitch for %s unavailable: %s", match_id, e)


def store_event_id(conn: sqlite3.Connection, match_id: str, event_id: int) -> None:
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (f"bsd_event_{match_id}", str(event_id)),
    )


# BSD's per-player fields under the names the role engine reads from FotMob's record (`models/roles.py`), plus the rest
# kept under their own names. FotMob's passes into the final third, line-breaking passes, box touches and corners taken
# have no BSD counterpart and are left out, so `roles.player_roles` reads those rates over FotMob's matches only.
DETAIL_KEYS = {
    "minutes_played": "minutes_played", "key_pass": "chances_created", "expected_assists": "expected_assists",
    "won_contest": "dribbles_succeeded", "ball_recovery": "recoveries", "total_clearance": "clearances",
    "outfielder_block": "shot_blocks", "interception": "interceptions", "total_tackle": "matchstats.headers.tackles",
    "accurate_cross": "accurate_crosses", "goals": "goals", "goal_assist": "assists", "total_shots": "total_shots",
    "expected_goals": "expected_goals", "expected_goals_on_target": "expected_goals_on_target", "rating": "rating",
    "touches": "touches", "accurate_pass": "accurate_passes", "total_pass": "total_passes", "big_chance_created": "big_chance_created",
    "big_chance_missed": "big_chance_missed", "duel_won": "duel_won", "duel_lost": "duel_lost", "aerial_won": "aerial_won",
    "aerial_lost": "aerial_lost", "was_fouled": "was_fouled", "fouls": "fouls", "dispossessed": "dispossessed",
    "possession_lost": "possession_lost", "saves": "saves", "goals_prevented": "goals_prevented", "total_cross": "total_crosses",
    "progressive_ball_carries_count": "progressive_carries", "total_progressive_ball_carries_distance": "progressive_carry_distance",
    "accurate_long_balls": "accurate_long_balls", "won_tackle": "tackles_won", "error_lead_to_a_shot": "error_lead_to_a_shot",
    "error_lead_to_a_goal": "error_lead_to_a_goal", "hit_woodwork": "hit_woodwork", "penalty_won": "penalty_won",
}
DETAIL_ID_OFFSET = 10_000_000  # stored ids: -(offset + BSD id), apart from FotMob's (positive) and the PL feed's (negative)


def detail_stats(row: dict) -> dict:
    out = {}
    for k, name in DETAIL_KEYS.items():
        v = row.get(k)
        if v is not None:
            out[name] = v
    out["defensive_actions"] = sum(float(row.get(k) or 0) for k in ("total_tackle", "interception", "total_clearance", "outfielder_block", "ball_recovery"))
    return out


def grid(team: dict, positions: list[dict]) -> dict[str, tuple[float, float]]:
    """Each starter's place on FotMob's formation grid. Depth from his line in the formation (BSD lists the eleven line by
    line, right to left). Width: the line's slots spread evenly, filled left to right by average position in the match
    (BSD's y grows to the left; FotMob's to the right); the outer two of a line of three or more ahead of the back line go
    out wide (0.1 / 0.9) when their average position is at least 12% of the pitch off centre, since averages pull wide
    players in."""
    starters = [str(p.get("id")) for p in team.get("players") or []]
    try:
        lines = [1] + [int(n) for n in (team.get("formation") or "").split("-")]
    except ValueError:
        return {}
    if sum(lines) != len(starters):
        return {}
    avg = {str(p.get("player_id")): 1 - float(p["y"]) / 100 for p in positions or [] if p.get("y") is not None}
    out, i = {}, 0
    for depth, n in enumerate(lines):
        row = list(reversed(starters[i:i + n]))
        i += n
        if all(pid in avg for pid in row):
            row.sort(key=lambda pid: avg[pid])
        x = 0.1 if depth == 0 else 0.25 + 0.62 * (depth - 1) / max(1, len(lines) - 2)
        for j, pid in enumerate(row):
            y = (j + 1) / (n + 1)
            if depth >= 2 and n >= 3 and j in (0, n - 1) and pid in avg and abs(avg[pid] - 0.5) >= 0.12:
                y = 0.1 if j == 0 else 0.9
            out[pid] = (round(x, 3), round(y, 3))
    return out


def store_role_details(conn: sqlite3.Connection, match_row_id: int) -> int:
    """Role-engine rows (`player_match_detail`) for a finished match from BSD: every listed player's record and each
    starter's slot."""
    import json as _json
    from datetime import datetime, timezone

    from fpl_agent.ingestion.match_detail import role_for

    mi = conn.execute(
        "SELECT mi.fotmob_match_id, mi.kickoff_utc, h.name, a.name FROM match_intelligence mi JOIN teams h ON h.id = mi.home_team_id "
        "JOIN teams a ON a.id = mi.away_team_id WHERE mi.id = ?", (match_row_id,),
    ).fetchone()
    if mi is None or not mi[1]:
        return 0
    stored = conn.execute("SELECT value FROM app_meta WHERE key = ?", (f"bsd_event_{mi[0]}",)).fetchone()
    eid = int(stored[0]) if stored else None
    if eid is None:
        found = find_event(date_cls.fromisoformat(mi[1][:10]), mi[2], mi[3])
        if found is None:
            return 0
        eid = int(found["id"])
    lineups = _get(f"/events/{eid}/lineups/")
    pstats = {str(r.get("player_id")): r for r in (_get(f"/events/{eid}/player-stats/").get("player_stats") or [])}
    stats = _optional(f"/events/{eid}/stats/")
    now = datetime.now(timezone.utc).isoformat()
    n = 0
    for side in ("home", "away"):
        team = ((lineups.get("lineups") or {}).get(side)) or {}
        places = grid(team, ((stats.get("average_positions") or {}).get(side)) or [])
        lines = [int(x) for x in (team.get("formation") or "4").split("-") if x.isdigit()]
        back_line = lines[0] if lines else 4
        for p in (team.get("players") or []) + (team.get("substitutes") or []):
            pid = str(p.get("id"))
            row = pstats.get(pid)
            if row is None or not row.get("minutes_played"):
                continue
            st = conn.execute("SELECT player_id, team_id FROM player_match_state WHERE match_id = ? AND fotmob_player_id = ?",
                              (match_row_id, f"bsd:{pid}")).fetchone()
            x, y = places.get(pid, (None, None))
            conn.execute(
                "INSERT INTO player_match_detail (match_id, fotmob_player_id, player_id, team_id, started, role, line_x, line_y, formation, "
                "stats_json, retrieved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id, fotmob_player_id) DO UPDATE SET "
                "player_id=excluded.player_id, team_id=excluded.team_id, started=excluded.started, role=excluded.role, line_x=excluded.line_x, "
                "line_y=excluded.line_y, formation=excluded.formation, stats_json=excluded.stats_json, retrieved_at=excluded.retrieved_at",
                (match_row_id, -(DETAIL_ID_OFFSET + int(pid)), st[0] if st else None, st[1] if st else None, int(pid in places),
                 role_for(x, y, back_line) if pid in places else None, x, y, team.get("formation"), _json.dumps(detail_stats(row)), now),
            )
            n += 1
    if n:
        # A stand-in's thinner rows for the same match (the Premier League feed's slots and minutes) give way.
        conn.execute("DELETE FROM player_match_detail WHERE match_id = ? AND fotmob_player_id < 0 AND fotmob_player_id > ?",
                     (match_row_id, -DETAIL_ID_OFFSET))
    conn.commit()
    return n


def stand_in_providers(conn: sqlite3.Connection) -> tuple:
    """The stand-ins while FotMob refuses, best first: BSD (when a token is set), the Premier League's feed, ESPN."""
    from fpl_agent.providers.espn import EspnProvider
    from fpl_agent.providers.premier_league import PremierLeagueProvider

    return ((BsdProvider(conn),) if available() else ()) + (PremierLeagueProvider(conn), EspnProvider(conn))


# Cup and European competitions Premier League clubs play in, by BSD league id (2026-12-12: FotMob's team fixture lists
# refuse, and ESPN's scoreboards only add ties and never move one; BSD carries all five with kickoff, round and score).
CUP_LEAGUES = {7: "Champions League", 8: "Europa League", 83: "Conference League", 40: "EFL Cup", 39: "FA Cup"}
CUP_KEY = "bsd_cup_"


def cup_events(date_from: str, date_to: str) -> list[dict]:
    out = []
    for lid, name in CUP_LEAGUES.items():
        offset = 0
        while True:
            page = _get("/events/", league_id=lid, date_from=date_from, date_to=date_to, limit=50, offset=offset)
            rows = page.get("results") or []
            out += [{**e, "competition": name} for e in rows]
            if not page.get("next") or not rows:
                break
            offset += len(rows)
    return out


def _cup_id(conn: sqlite3.Connection, match_id: str) -> int | None:
    if match_id.startswith("bsd:"):
        return int(match_id[4:])
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (CUP_KEY + match_id,)).fetchone()
    return int(row[0]) if row and str(row[0]).isdigit() else None


def _stored_tie(conn: sqlite3.Connection, team_id: int, e: dict, kickoff: str):
    """The same tie already stored under any id: its BSD id or the id it was linked to, else the club's tie in the same
    competition nearest in time within four days (TV picks move FA Cup ties a day), else any tie that day."""
    linked = conn.execute(
        "SELECT fotmob_match_id FROM team_other_competition_fixtures WHERE team_id = ? AND fotmob_match_id IN "
        "(SELECT substr(key, ?) FROM app_meta WHERE key LIKE ? AND value = ?) LIMIT 1",
        (team_id, len(CUP_KEY) + 1, CUP_KEY + "%", str(e["id"])),
    ).fetchone()
    if linked:
        return linked
    try:
        when = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
    except ValueError:
        return None
    best = None
    for r in conn.execute(
        "SELECT fotmob_match_id, competition, kickoff_utc FROM team_other_competition_fixtures WHERE team_id = ? AND fotmob_match_id != ?",
        (team_id, f"bsd:{e['id']}"),
    ):
        try:
            gap = abs((datetime.fromisoformat(str(r[2]).replace("Z", "+00:00")) - when).total_seconds()) / 86400
        except (TypeError, ValueError):
            continue
        if (r[1] == e["competition"] and gap <= 4) or gap < 0.75:
            if best is None or gap < best[1]:
                best = (r, gap)
    if best:
        return best[0]
    return conn.execute("SELECT fotmob_match_id FROM team_other_competition_fixtures WHERE team_id = ? AND fotmob_match_id = ?",
                        (team_id, f"bsd:{e['id']}")).fetchone()


def sync_cup_fixtures(conn: sqlite3.Connection, days_back: int = 3, days_ahead: int = 90, events: list[dict] | None = None) -> dict:
    """Premier League clubs' cup and European ties into `team_other_competition_fixtures`. A tie already stored for that
    club on that day (FotMob's or ESPN's) keeps its id and takes BSD's kickoff, score and finished flag; a new one is keyed
    `bsd:<event id>`. Each tie's BSD event id is kept for the midweek watch's line-up read (`cup_details`)."""
    from datetime import timedelta

    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    now = datetime.now(timezone.utc)
    if events is None:
        events = cup_events((now - timedelta(days=days_back)).date().isoformat(), (now + timedelta(days=days_ahead)).date().isoformat())
    clubs = {norm(r[1]): r[0] for r in conn.execute("SELECT id, name FROM teams")}
    added = updated = 0
    for e in events:
        if e.get("replaced_by"):
            continue
        kickoff = (e.get("event_date") or "").replace("+00:00", "Z")
        status = (e.get("status") or "").lower()
        finished = int(status in FINISHED_STATUSES)
        for side, other in (("home", "away"), ("away", "home")):
            team_id = clubs.get(norm(e.get(f"{side}_team") or ""))
            if team_id is None or not kickoff:
                continue
            row = _stored_tie(conn, team_id, e, kickoff)
            values = (e["competition"], e.get(f"{other}_team"), int(side == "home"), kickoff, finished,
                      _int(e.get("home_score")), _int(e.get("away_score")), now.isoformat())
            if row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO team_other_competition_fixtures (fotmob_match_id, team_id, competition, opponent_name, is_home, "
                    "kickoff_utc, finished, home_score, away_score, retrieved_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,'bsd')",
                    (f"bsd:{e['id']}", team_id, *values),
                )
                added += 1
                continue
            mid = row[0]
            if not mid.startswith("bsd:"):
                # an earlier sync may have added this tie under its BSD id before it was matched to the stored one
                conn.execute("DELETE FROM team_other_competition_fixtures WHERE team_id = ? AND fotmob_match_id = ?", (team_id, f"bsd:{e['id']}"))
            conn.execute(
                "UPDATE team_other_competition_fixtures SET competition = ?, opponent_name = ?, is_home = ?, kickoff_utc = ?, "
                "finished = ?, home_score = ?, away_score = ?, retrieved_at = ? WHERE team_id = ? AND fotmob_match_id = ?",
                (*values, team_id, mid),
            )
            if not mid.startswith("bsd:"):
                conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                             "value = excluded.value, updated_at = excluded.updated_at", (CUP_KEY + mid, str(e["id"]), now.isoformat()))
            updated += 1
    conn.commit()
    return {"added": added, "updated": updated, "events": len(events)}


def cup_details(conn: sqlite3.Connection, match_id: str) -> dict:
    """A cup or European tie in FotMob's shape for the midweek watch: line-ups with the injured and suspended,
    substitutions, goals and assists. Raises when BSD does not carry the tie."""
    from fpl_agent.ingestion.fotmob_source import FotMobFetchError

    eid = _cup_id(conn, match_id)
    fx = conn.execute(
        "SELECT f.is_home, f.opponent_name, t.name FROM team_other_competition_fixtures f JOIN teams t ON t.id = f.team_id "
        "WHERE f.fotmob_match_id = ? LIMIT 1", (match_id,),
    ).fetchone()
    if eid is None or fx is None:
        raise FotMobFetchError(f"no BSD event for tie {match_id}")
    event = _get(f"/events/{eid}/")
    home, away = (fx[2], fx[1] or event.get("away_team") or "") if fx[0] else (fx[1] or event.get("home_team") or "", fx[2])
    return translate(event, {}, _optional(f"/events/{eid}/player-stats/"), _optional(f"/events/{eid}/lineups/"),
                     _optional(f"/events/{eid}/incidents/"), match_id, home, away)
