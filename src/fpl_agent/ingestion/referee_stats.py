"""Referee figures from football-data.co.uk's free Premier League results files (one CSV a season, no key): each
referee's league matches, yellows and fouls a match and reds, over the stored seasons. Stands in for FotMob's
referee box, refused since 2026-12-02. No penalty counts in these files."""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone

import requests

_logger = logging.getLogger(__name__)

URL = "https://www.football-data.co.uk/mmz4281/{code}/E0.csv"
SEASONS = 6
_META_KEY = "referee_stats"
_REFRESH_HOURS = 24


def _season_codes(today: datetime) -> list[str]:
    start = today.year if today.month >= 7 else today.year - 1
    return [f"{(y % 100):02d}{((y + 1) % 100):02d}" for y in range(start - SEASONS + 1, start + 1)]


def referee_key(name: str | None) -> str | None:
    """'Paul Tierney' and 'P Tierney' -> 'p tierney'."""
    if not name:
        return None
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    parts = [p for p in re.split(r"[\s.]+", s) if p]
    if len(parts) < 2:
        return parts[0] if parts else None
    return f"{parts[0][0]} {' '.join(parts[1:])}"


def aggregate(rows: list[dict]) -> dict:
    refs: dict[str, dict] = {}
    league_y = league_n = 0
    for r in rows:
        key = referee_key(r.get("Referee"))
        try:
            y = int(r["HY"]) + int(r["AY"])
            red = int(r["HR"]) + int(r["AR"])
            fouls = int(r["HF"]) + int(r["AF"])
        except (KeyError, TypeError, ValueError):
            continue
        league_y += y
        league_n += 1
        if not key:
            continue
        a = refs.setdefault(key, {"name": r["Referee"].strip(), "matches": 0, "yellows": 0, "reds": 0, "fouls": 0})
        a["matches"] += 1
        a["yellows"] += y
        a["reds"] += red
        a["fouls"] += fouls
    return {"refs": refs, "league_yellows_pm": round(league_y / league_n, 2) if league_n else None, "matches": league_n}


def fetch_rows(session=None, today: datetime | None = None) -> list[dict]:
    http = session or requests
    rows: list[dict] = []
    for code in _season_codes(today or datetime.now(timezone.utc)):
        try:
            r = http.get(URL.format(code=code), headers={"User-Agent": "fpl-agent"}, timeout=30)
            r.raise_for_status()
            rows.extend(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig", "replace"))))
        except Exception as e:
            _logger.info("football-data season %s unavailable: %s", code, e)
    return rows


def refresh(conn: sqlite3.Connection, fetch=None, force: bool = False) -> dict:
    row = conn.execute("SELECT value, updated_at FROM app_meta WHERE key = ?", (_META_KEY,)).fetchone()
    if row and not force:
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(row[1])
            if age.total_seconds() < _REFRESH_HOURS * 3600:
                return json.loads(row[0])
        except (TypeError, ValueError):
            pass
    rows = (fetch or fetch_rows)()
    if not rows:
        return json.loads(row[0]) if row else {"refs": {}, "league_yellows_pm": None, "matches": 0}
    agg = aggregate(rows)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (_META_KEY, json.dumps(agg), now),
    )
    return agg


def figures(agg: dict, name: str | None) -> dict:
    """The fixture_conditions referee columns for one referee; None where unknown."""
    a = (agg.get("refs") or {}).get(referee_key(name) or "")
    if not a or not a["matches"]:
        return {}
    n = a["matches"]
    return {
        "ref_matches": n, "ref_yellows_pm": round(a["yellows"] / n, 2), "ref_yellows_avg": agg.get("league_yellows_pm"),
        "ref_reds": a["reds"], "ref_fouls_pm": round(a["fouls"] / n, 1),
    }
