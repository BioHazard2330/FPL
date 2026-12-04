"""THE PUNDIT'S FIRST LOOK - `models/pundit_engine`: your fifteen as he reads them, the plan's next signings with his
reasons, the armband options, the best signings by position, and his record against the frozen projections."""
import time

_TTL_SECONDS = 120
_cache: dict = {"at": 0.0, "payload": None}


def _card(j: dict, codes: dict, xp: dict | None = None) -> dict:
    photo, team_code, team_short = codes.get(j["player_id"], (None, None, None))
    return {
        "player_id": j["player_id"], "name": j["name"], "position": j["position"], "price": j["price"],
        "label": j["label"], "score": j["score"], "form": j["player"], "unit": j["unit"],
        "starts": j["starts"], "team_matches": j["team_matches"], "playing": j["playing"], "approved": j["approved"],
        "reasons": j["reasons"], "photo_code": photo, "team_code": team_code, "team_short": team_short,
        "xp": (xp or {}).get(j["player_id"]),
    }


def build_punditboard_payload(ctx=None, params: dict | None = None) -> dict:
    now = time.time()
    if _cache["payload"] is not None and now - _cache["at"] < _TTL_SECONDS:
        return _cache["payload"]
    from fpl_agent.database.connection import get_connection
    from fpl_agent.models.pundit_engine import build_board, ledger
    from fpl_agent.optimization.week_plan import latest_week_plan, light_squad_state

    conn = get_connection()
    try:
        board = build_board(conn)
        players = board["players"]
        codes = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(
            "SELECT p.id, p.code, t.code, t.short_name FROM players p JOIN teams t ON t.id = p.team_id")}
        state = light_squad_state(conn)
        squad_ids = list(state["squad_ids"]) if state else []
        plan = latest_week_plan(conn)
        record = ledger(conn)
    finally:
        conn.close()

    detail = plan[0] if plan else {}
    lineup = detail.get("lineup_after") or {}
    xp = {p["player_id"]: p.get("xp") for p in (lineup.get("starting") or []) + (lineup.get("bench") or [])}
    order = {"Flying": 0, "Good": 1, "Ticking over": 2, "Quiet": 3, "Out of it": 4, "Not playing": 5}
    squad = sorted((_card(players[p], codes, xp) for p in squad_ids if p in players),
                   key=lambda c: (order.get(c["label"], 9), -(c["score"] or 0)))

    moves = []
    for m in detail.get("moves") or []:
        o, i = (m.get("out") or {}).get("player_id"), (m.get("into") or {}).get("player_id")
        if o in players and i in players:
            moves.append({"event": detail.get("event"), "out": _card(players[o], codes), "into": _card(players[i], codes)})
    for w in (detail.get("road_ahead") or {}).get("weeks") or []:
        if w.get("event") == detail.get("event"):
            continue
        for m in w.get("moves") or []:
            if m.get("out_id") in players and m.get("in_id") in players:
                moves.append({"event": w["event"], "out": _card(players[m["out_id"]], codes), "into": _card(players[m["in_id"]], codes)})

    starters = sorted(lineup.get("starting") or [], key=lambda p: -(p.get("xp") or 0))[:3]
    armband = [{**_card(players[p["player_id"]], codes, xp), "is_captain": p["player_id"] == lineup.get("captain_id")}
               for p in starters if p["player_id"] in players]

    signings = {}
    owned = set(squad_ids)
    for pos in ("GKP", "DEF", "MID", "FWD"):
        group = sorted((j for j in players.values() if j["position"] == pos and j["approved"] and j["player_id"] not in owned
                        and (j["price"] or 0) > 4.5 and j["score"] is not None), key=lambda j: -j["score"])
        signings[pos] = [_card(j, codes) for j in group[:5]]

    payload = {
        "status": "ready" if players else "empty",
        "events": board["events"], "event": detail.get("event"),
        "squad": squad, "moves": moves, "armband": armband, "signings": signings, "ledger": record,
        "method": ("Last six gameweeks, the newest counting most (each week back 0.65 of the one after). The player against "
                   "his position (points, chances, box touches, defensive work, bonus points); his club's defence (keepers, "
                   "defenders) or attack (midfielders, forwards) against the other nineteen. A signing must have started four "
                   "of six and the last match, score 55+, form 50+, and not be outplayed by two cheaper players in his position. "
                   "The plan's solver only chooses among signings. The armband is not set by this read: on real elevens it won "
                   "3 of 6 weeks against the top projection."),
    }
    _cache["at"], _cache["payload"] = now, payload
    return payload


build_punditboard_payload.needs_context = False  # type: ignore[attr-defined]
