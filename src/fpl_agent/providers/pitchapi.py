"""PitchAPI (pitchapi.dev): finished matches' full per-player records in FotMob's own shape (xG, xA, shots, touches in the
box, defensive work, distance and top speed), every shot with xG and xGOT, momentum and advanced team metrics, for the
Premier League this season and last. Free key `PITCHAPI_KEY`, 15,000 requests a day (`X-Quota-Remaining` on every reply).

Checked 2026-12-13: all 144 finished league matches up to the day before were listed; matches in play were not, so this is a
post-match source. Its xG is FotMob's model, the one `xg_fallback`'s measured scale to Understat was fitted on, unlike BSD's."""
import logging
import sqlite3
import time
from datetime import date as date_cls

import requests

from fpl_agent.config import load_dotenv

_logger = logging.getLogger(__name__)

BASE = "https://api.pitchapi.dev/v1"
PREMIER_LEAGUE = "l_4WFCIZ"
RESERVE = 500
_TIMEOUT = 25
_CACHE: dict[str, tuple[float, object]] = {}
_budget = {"left": None}


class PitchApiError(Exception):
    pass


def key() -> str | None:
    import os

    load_dotenv()
    return os.environ.get("PITCHAPI_KEY")


def available() -> bool:
    return bool(key())


def _get(path: str, ttl: float = 3600.0, **params):
    cache_key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    hit = _CACHE.get(cache_key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    token = key()
    if not token:
        raise PitchApiError("PITCHAPI_KEY not set")
    if _budget["left"] is not None and _budget["left"] < RESERVE:
        raise PitchApiError(f"daily allowance nearly spent ({_budget['left']} left)")
    try:
        r = requests.get(BASE + path, params=params, headers={"X-API-KEY": token}, timeout=_TIMEOUT)
        if r.headers.get("X-Quota-Remaining", "").isdigit():
            _budget["left"] = int(r.headers["X-Quota-Remaining"])
        r.raise_for_status()
        data = r.json().get("data")
    except (requests.RequestException, ValueError) as exc:
        raise PitchApiError(f"pitchapi {path}: {exc}") from exc
    _CACHE[cache_key] = (time.time(), data)
    return data


def season_label(day: date_cls) -> str:
    start = day.year if day.month >= 7 else day.year - 1
    return f"{start}/{start + 1}"


def find_match(day: date_cls, home: str, away: str) -> str | None:
    from fpl_agent.ingestion.market_identity import normalize_common_team_name as norm

    want = (norm(home), norm(away))
    for m in (_get(f"/leagues/{PREMIER_LEAGUE}/matches", ttl=1800.0, season=season_label(day)) or {}).get("matches") or []:
        if (m.get("date") or m.get("time_utc", ""))[:10] == day.isoformat() and \
                (norm(m["home_team"]["name"]), norm(m["away_team"]["name"])) == want and m.get("status") == "finished":
            return m["id"]
    return None


def _flat(groups: list[dict]) -> dict:
    out = {}
    for g in groups or []:
        for s in (g.get("stats") or {}).values():
            stat = s.get("stat") or {}
            if s.get("key"):
                out[s["key"]] = stat.get("value")
    return out


def player_records(match_id: str) -> list[dict]:
    """[{name, team_id (PitchAPI's), stats: {FotMob stat key: value}}] for everyone who played."""
    return [{"name": (p.get("player") or {}).get("name"), "team_id": p.get("team_id"), "stats": _flat(p.get("stats"))}
            for p in _get(f"/matches/{match_id}/players", ttl=86400.0) or []]


def match_xg(conn: sqlite3.Connection, day: date_cls, home_team_id: int, away_team_id: int) -> dict[int, dict] | None:
    """FPL player id -> {minutes, goals, assists, shots, key_passes, xg, xa} for one finished league match, or None when
    PitchAPI does not carry it. Players matched by name within their FPL club; one that cannot be matched is left out."""
    from fpl_agent.ingestion.predicted_lineups_source import match_player_in_team

    names = dict(conn.execute("SELECT id, name FROM teams WHERE id IN (?, ?)", (home_team_id, away_team_id)).fetchall())
    mid = find_match(day, names.get(home_team_id, ""), names.get(away_team_id, ""))
    if mid is None:
        return None
    detail = _get(f"/matches/{mid}", ttl=86400.0) or {}
    side_team = {}
    for side, fpl_team in (("home_team", home_team_id), ("away_team", away_team_id)):
        tid = (detail.get(side) or {}).get("id")
        if tid:
            side_team[tid] = fpl_team
    out: dict[int, dict] = {}
    for rec in player_records(mid):
        team = side_team.get(rec["team_id"])
        s = rec["stats"]
        if team is None or not rec["name"] or not s.get("minutes_played"):
            continue
        pid = match_player_in_team(conn, team, rec["name"])
        if pid is None or pid in out:
            continue
        out[pid] = {"team_id": team, "minutes": int(s.get("minutes_played") or 0), "goals": int(s.get("goals") or 0),
                    "assists": int(s.get("assists") or 0), "shots": int(s.get("total_shots") or 0),
                    "key_passes": int(s.get("chances_created") or 0), "xg": float(s.get("expected_goals") or 0.0),
                    "xa": float(s.get("expected_assists") or 0.0)}
    return out or None
