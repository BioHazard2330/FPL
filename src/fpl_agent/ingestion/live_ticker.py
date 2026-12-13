"""PLAY BY PLAY - FotMob's live ticker for a match: the same file its own site reads (`data.fotmob.com/webcl/ltc/gsm/`,
public, no key, cached 5s at their edge), about 80 lines a match from team news to the full-time report, with goals,
assists, cards, substitutions, VAR and missed penalties tagged with FotMob player ids.

`parse_ticker` turns it into oldest-first rows with a kind, a minute, the running score and the players; `cached_ticker`
keeps the parsed copy in memory (15 seconds while a match can still change, an hour after). Read on request and never
stored. A match the file does not cover falls back to the Premier League's commentary (`ingestion/commentary.py`) in
`monitoring/api/playbyplay_payload.py`.

`match_live` reads one match's live state from FotMob's match details: the score, the clock and the Live Pitch - FotMob's
animated tracker (ball, attack state, Sportradar's feed inside FotMob's own public page), which the app shows by embedding
that page in a frame. The feed behind the page is licensed and is not read or redrawn here; `showSuperLive` is True only
while a covered match is in play.

Assumptions, checked on GW9's ten matches: rows arrive newest first; `Elapsed` 0 is a row with no minute of its own
(pre-match notes, or an analyst's aside during play, which takes the minute before it); `HometeamEvent` on a goal or own
goal is the side the goal counts for (Suzuki's own goal for Villa reads False); on a substitution the first player is
the one coming on."""
import logging
import re
import time

import requests

_logger = logging.getLogger(__name__)
URL = "https://data.fotmob.com/webcl/ltc/gsm/{match_id}_en.json.gz"
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_TIMEOUT_SECONDS = 15
LIVE_TTL_SECONDS = 8.0
NO_FILE_TTL_SECONDS = 60.0
FINISHED_TTL_SECONDS = 3600.0
_CACHE: dict[str, tuple[float, dict | None]] = {}

KINDS = {
    "G": "goal", "PSG": "goal", "OG": "own_goal", "AS": "assist", "PM": "penalty_missed", "PS": "penalty_saved", "YC": "yellow",
    "Y2C": "red", "RC": "red", "SI": "sub", "var": "var", "injury": "injury", "highlight": "chance",
}
SCORING = {"G", "PSG", "OG"}
SUMMARIES = {"post_match summary": "full_time", "half_time summary": "half_time"}


class TickerUnavailable(Exception):
    pass


FIXTURE_KEY = "fotmob_fixture_{}"
_NUMBER_MISS: dict[str, float] = {}
NUMBER_RETRY_SECONDS = 600.0


def fotmob_number(match_id: str, conn=None, probe=None) -> str | None:
    """FotMob's own match number for a stored match: the id itself when it is one, else the one kept for its FPL fixture,
    else the fixture's number at the offset FotMob's numbers have kept from FPL's fixture ids this season, accepted only
    when FotMob's public ticker file for it names the same two clubs (2026-12-12: matches stored under BSD ids lost their
    ticker and pitch because both are addressed by FotMob's number)."""
    match_id = str(match_id)
    if match_id.isdigit():
        return match_id
    own = conn is None
    if own:
        from fpl_agent.database.connection import get_connection

        conn = get_connection()
    try:
        row = conn.execute("SELECT fpl_fixture_id, home_team_id, away_team_id FROM match_intelligence WHERE fotmob_match_id = ?",
                           (match_id,)).fetchone()
        if row is None or row[0] is None:
            return None
        fx = row[0]
        kept = conn.execute("SELECT value FROM app_meta WHERE key = ?", (FIXTURE_KEY.format(fx),)).fetchone()
        if kept:
            return kept[0]
        if time.monotonic() - _NUMBER_MISS.get(match_id, -1e9) < NUMBER_RETRY_SECONDS:
            return None
        offsets = [r[0] for r in conn.execute(
            "SELECT CAST(fotmob_match_id AS INTEGER) - fpl_fixture_id FROM match_intelligence WHERE fpl_fixture_id IS NOT NULL "
            "AND fotmob_match_id GLOB '[0-9]*' AND competition = 'Premier League' ORDER BY kickoff_utc DESC LIMIT 40")]
        for v in conn.execute("SELECT key, value FROM app_meta WHERE key LIKE 'fotmob_fixture_%'"):
            if v[1].isdigit() and v[0][len("fotmob_fixture_"):].isdigit():
                offsets.append(int(v[1]) - int(v[0][len("fotmob_fixture_"):]))
        if not offsets:
            _NUMBER_MISS[match_id] = time.monotonic()
            return None
        offset = max(set(offsets), key=offsets.count)
        candidate = str(fx + offset)
        clubs = {r[0] for r in conn.execute("SELECT fotmob_id FROM teams WHERE id IN (?, ?) AND fotmob_id IS NOT NULL", (row[1], row[2]))}
        try:
            payload = (probe or fetch_ticker)(candidate)
        except TickerUnavailable:
            _NUMBER_MISS[match_id] = time.monotonic()
            return None
        named = {payload.get("HometeamId"), payload.get("AwayteamId")}
        if len(clubs) != 2 or named != clubs:
            _NUMBER_MISS[match_id] = time.monotonic()
            return None
        remember_number(conn, fx, candidate)
        return candidate
    finally:
        if own:
            conn.close()


def remember_number(conn, fixture_id: int, number: str) -> None:
    conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, datetime('now')) ON CONFLICT(key) DO UPDATE SET "
                 "value = excluded.value, updated_at = excluded.updated_at", (FIXTURE_KEY.format(fixture_id), str(number)))
    conn.commit()


def fetch_ticker(match_id: str) -> dict:
    if not str(match_id).isdigit():
        number = fotmob_number(match_id)
        if number is None:
            raise TickerUnavailable(f"no FotMob number known for {match_id}")
        match_id = number
    try:
        r = requests.get(URL.format(match_id=match_id), headers=_HEADERS, timeout=_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        raise TickerUnavailable(f"ticker request failed for {match_id}") from exc
    if r.status_code in (403, 404):
        raise TickerUnavailable(f"no ticker file for {match_id}")
    try:
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as exc:
        raise TickerUnavailable(f"bad ticker response for {match_id}") from exc


def _row(e: dict, kind: str, minute: int | None, stoppage: int | None) -> dict:
    home = e.get("HometeamEvent")
    return {
        "id": e.get("MessageId") or str(e.get("OptaEventId")), "kind": kind, "minute": minute, "stoppage": stoppage,
        "side": None if home is None else ("home" if home else "away"), "text": (e.get("Description") or "").strip(),
        "key": bool(e.get("IncludeInHighlight")) or kind != "comment",
        "players": [{"fotmob_id": str(p.get("Id")), "name": p.get("Name")} for p in e.get("Players") or []],
    }


def parse_ticker(payload: dict) -> dict:
    rows: list[dict] = []
    team_news: list[str] = []
    reports: dict[str, str] = {}
    home_goals = away_goals = 0
    last_minute: int | None = None
    last_stoppage: int | None = None
    for e in reversed(payload.get("Events") or []):
        code = e.get("IncidentCode") or "comment"
        text = (e.get("Description") or "").strip()
        if code in SUMMARIES:
            reports[SUMMARIES[code]] = text
            continue
        if code == "team news":
            team_news.append(text)
            continue
        if not text and code not in KINDS:
            continue
        elapsed = e.get("Elapsed") or 0
        plus = e.get("ElapsedPlus") if (e.get("ElapsedPlus") or -1) > 0 else None
        minute, stoppage = (elapsed, plus) if elapsed > 0 else (last_minute, last_stoppage)
        if elapsed > 0:
            last_minute, last_stoppage = elapsed, plus
        row = _row(e, KINDS.get(code, "comment"), minute, stoppage)
        if code in SCORING:
            if e.get("HometeamEvent"):
                home_goals += 1
            else:
                away_goals += 1
            row["score"] = [home_goals, away_goals]
        rows.append(row)
    return {
        "events": rows, "team_news": team_news, "reports": reports, "last_updated": payload.get("LastUpdated"),
        "finished": "full_time" in reports,
    }


def cached_ticker(match_id: str, now: float | None = None, fetch=fetch_ticker) -> dict | None:
    """The parsed ticker, None when FotMob has no file for the match. A failed refresh keeps serving the last good copy."""
    now = time.monotonic() if now is None else now
    hit = _CACHE.get(match_id)
    if hit is not None:
        ttl = NO_FILE_TTL_SECONDS if hit[1] is None else FINISHED_TTL_SECONDS if hit[1].get("finished") else LIVE_TTL_SECONDS
        if now - hit[0] < ttl:
            return hit[1]
    try:
        parsed = parse_ticker(fetch(match_id))
    except TickerUnavailable as exc:
        _logger.info("live ticker: %s", exc)
        if hit is not None and hit[1] is not None:
            return hit[1]
        parsed = None
    _CACHE[match_id] = (now, parsed)
    return parsed


PITCH_HOST = "https://pub.fotmob.com/"
LIVE_STATE_TTL_SECONDS = 20.0
_LIVE_STATE: dict[str, tuple[float, dict | None]] = {}


def parse_live_state(details: dict) -> dict:
    sl = (details.get("content") or {}).get("superlive") or {}
    url = sl.get("superLiveUrl") or ""
    header = details.get("header") or {}
    teams = header.get("teams") or []
    status = header.get("status") or {}
    return {
        "pitch_url": url if url.startswith(PITCH_HOST) and sl.get("showSuperLive") else None,
        "score": [t.get("score") for t in teams[:2]] if len(teams) >= 2 else None,
        "names": [t.get("name") for t in teams[:2]],
        "minute": re.sub(r"[^0-9+]", "", (status.get("liveTime") or {}).get("short") or "") or None,
        "started": bool(status.get("started")), "finished": bool(status.get("finished")),
    }


def match_live(match_id: str, now: float | None = None, fetch=None) -> dict | None:
    from fpl_agent.ingestion.fotmob_source import FotMobFetchError, fetch_match_details

    now = time.monotonic() if now is None else now
    hit = _LIVE_STATE.get(match_id)
    if hit is not None and now - hit[0] < (FINISHED_TTL_SECONDS if hit[1] and hit[1]["finished"] else LIVE_STATE_TTL_SECONDS):
        return hit[1]
    try:
        number = match_id if fetch is not None else fotmob_number(match_id)
        if number is None:
            raise FotMobFetchError(f"no FotMob number known for {match_id}")
        state = parse_live_state((fetch or fetch_match_details)(number))
        if state.get("pitch_url"):
            _remember_pitch(match_id, state["pitch_url"])
    except (FotMobFetchError, AttributeError, TypeError, KeyError) as exc:
        _logger.info("live state for %s unavailable: %s", match_id, exc)
        state = hit[1] if hit is not None and hit[1] else None
    if state is None or not state.get("pitch_url"):
        # FotMob's match API refuses unsigned requests since 2026-12-02 and an in-memory copy dies with the server: the
        # pitch URL is kept in the database (from FotMob when it answered, or built from the Premier League feed's Opta
        # ids) and the match state read from the stored match.
        state = _stored_live_state(match_id) or state
    _LIVE_STATE[match_id] = (now, state)
    return state


PAGE_URL = "https://www.fotmob.com/match/{number}"
_PAGE_TRIED: dict[str, float] = {}
PAGE_RETRY_SECONDS = 600.0
_SUPERLIVE = re.compile(r'superLiveUrl":"(https://pub\.fotmob\.com/[^"]+)"')


def page_pitch_url(number: str, fetch=None) -> str | None:
    """The Live Pitch link from FotMob's public match page, the one a browser loads (2026-12-13: its match API refuses
    unsigned requests, so links built from the Premier League's Opta ids lacked Sportradar's id and never played). Read at
    most once per match every ten minutes; kept only when it carries Sportradar's id."""
    now = time.monotonic()
    if now - _PAGE_TRIED.get(number, -1e9) < PAGE_RETRY_SECONDS:
        return None
    _PAGE_TRIED[number] = now
    try:
        html = (fetch or _fetch_page)(PAGE_URL.format(number=number))
    except requests.RequestException as exc:
        _logger.info("match page for %s unavailable: %s", number, exc)
        return None
    m = _SUPERLIVE.search(html or "")
    if not m:
        return None
    url = m.group(1).replace("\\u0026", "&").replace("\\/", "/")
    return url if url.startswith(PITCH_HOST) and "srmatchid=" in url else None


def _fetch_page(url: str) -> str:
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                                 "Chrome/124 Safari/537.36"}, timeout=_TIMEOUT_SECONDS)
    r.raise_for_status()
    return r.text


def _remember_pitch(match_id: str, url: str) -> None:
    try:
        from fpl_agent.database.connection import get_connection
        from fpl_agent.providers.premier_league import store_pitch_url

        conn = get_connection()
        try:
            store_pitch_url(conn, match_id, url)
        finally:
            conn.close()
    except Exception:
        _logger.exception("could not store the pitch url for %s", match_id)


def _stored_live_state(match_id: str) -> dict | None:
    from fpl_agent.database.connection import get_connection
    from fpl_agent.providers.premier_league import PITCH_KEY

    conn = get_connection()
    try:
        url = conn.execute("SELECT value FROM app_meta WHERE key = ?", (PITCH_KEY.format(match_id),)).fetchone()
        mi = conn.execute(
            "SELECT mi.status, mi.home_score, mi.away_score, mi.live_minute, th.name, ta.name FROM match_intelligence mi "
            "JOIN teams th ON th.id = mi.home_team_id JOIN teams ta ON ta.id = mi.away_team_id WHERE mi.fotmob_match_id = ?",
            (match_id,),
        ).fetchone()
    finally:
        conn.close()
    if mi is None:
        return None
    status = mi[0]
    started = status in ("LIVE", "HALFTIME", "FULL_TIME")
    finished = status == "FULL_TIME"
    if url is None or "srmatchid=" not in url[0]:
        # the same fixture's pitch stored under another id (FotMob's number, before a stand-in took the row)
        number = fotmob_number(match_id)
        if number:
            conn = get_connection()
            try:
                url = conn.execute("SELECT value FROM app_meta WHERE key = ?", (PITCH_KEY.format(number),)).fetchone() or url
            finally:
                conn.close()
    if (url is None or "srmatchid=" not in url[0]) and started and not finished:
        number = fotmob_number(match_id)
        found = page_pitch_url(number) if number else None
        if found:
            _remember_pitch(match_id, found)
            url = (found,)
    # FotMob's pitch page only plays with Sportradar's match id; a link built without it hangs on "Loading widget"
    playable = url is not None and "srmatchid=" in url[0]
    return {
        "pitch_url": url[0] if playable and started and not finished else None,
        "score": [mi[1], mi[2]], "names": [mi[4], mi[5]],
        "minute": re.sub(r"[^0-9+]", "", mi[3] or "") or None,
        "started": started, "finished": finished,
    }


def apply_ticker_overlay(conn, match_row_id: int, now: float | None = None) -> bool:
    """FotMob's public commentary carries a goal within seconds; BSD and FPL a minute or more later. A live match's
    score is raised to the commentary's running score, and its minute to the commentary's when that is later. Never
    lowers either: a disallowed goal waits for the slower sources. Returns True when the row changed."""
    row = conn.execute("SELECT fotmob_match_id, status, home_score, away_score, live_minute FROM match_intelligence WHERE id = ?",
                       (match_row_id,)).fetchone()
    if row is None or row[1] not in ("LIVE", "HALFTIME"):
        return False
    number = fotmob_number(str(row[0]), conn)
    if number is None:
        return False
    ticker = cached_ticker(number, now=now)
    if not ticker or not ticker.get("events"):
        return False
    goals = [e for e in ticker["events"] if e.get("score")]
    hs, as_ = (goals[-1]["score"] if goals else [0, 0])
    minutes = [e["minute"] for e in ticker["events"] if isinstance(e.get("minute"), int)]
    stored_min = int(re.sub(r"[^0-9]", "", row[4] or "") or 0)
    new_h, new_a = max(row[2] or 0, hs or 0), max(row[3] or 0, as_ or 0)
    new_min = max(stored_min, max(minutes) if minutes else 0)
    if (new_h, new_a) == (row[2] or 0, row[3] or 0) and new_min == stored_min:
        return False
    conn.execute("UPDATE match_intelligence SET home_score = ?, away_score = ?, live_minute = ? WHERE id = ?",
                 (new_h, new_a, f"{new_min}’" if row[1] == "LIVE" else row[4], match_row_id))
    conn.commit()
    return True
