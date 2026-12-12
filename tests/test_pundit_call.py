from datetime import datetime, timedelta, timezone

from fpl_agent.models import pundit_call as pc


def _call(**kw):
    base = {"starting": list(range(1, 12)), "bench": [12, 13, 14, 15], "captain": 4, "vice": 9, "moves": [], "free_transfers": 1}
    return {**base, **kw}


def _positions():
    return {1: "GKP", 12: "GKP"} | {i: "DEF" for i in (2, 3, 4, 5, 13)} | {i: "MID" for i in (6, 7, 8, 9, 14)} | {i: "FWD" for i in (10, 11, 15)}


def test_a_call_scores_its_eleven_doubled_captain_and_hits():
    pts = {i: 2 for i in range(1, 16)}
    mins = {i: 90 for i in range(1, 16)}
    assert pc.call_score(_call(), _positions(), pts, mins) == 24
    assert pc.call_score(_call(moves=[{}, {}, {}]), _positions(), pts, mins) == 24 - 8


def test_the_bench_covers_a_starter_who_did_not_play():
    pts = {i: 2 for i in range(1, 16)} | {6: 0, 13: 9}
    mins = {i: 90 for i in range(1, 16)} | {6: 0}
    assert pc.call_score(_call(), _positions(), pts, mins) == 20 + 9 + 2


def test_a_call_is_due_only_near_a_deadline_without_one(db_conn):
    now = datetime(2026, 11, 5, tzinfo=timezone.utc)
    for event, hours in ((10, 30), (11, 200)):
        columns = {r[1]: r for r in db_conn.execute("PRAGMA table_info(events)")}
        required = [c for c, r in columns.items() if r[3] and r[4] is None and c not in ("id", "deadline_time")]
        names = ["id", "deadline_time"] + required
        values = [event, (now + timedelta(hours=hours)).isoformat().replace("+00:00", "Z")] + [0 if columns[c][2].upper().startswith("INT") else "x" for c in required]
        db_conn.execute(f"INSERT INTO events ({','.join(names)}) VALUES ({','.join('?' * len(names))})", values)
    assert pc.due(db_conn, now) == 10
    db_conn.execute("INSERT INTO pundit_call (event, made_at, detail) VALUES (10, 't', '{}')")
    assert pc.due(db_conn, now) is None


def _t(pid, pos, xp, status="a", news=None):
    return {"player_id": pid, "name": f"P{pid}", "position": pos, "median": xp, "status": status, "news": news}


def test_flagged_starter_swapped_for_best_legal_bench_player():
    from fpl_agent.models.pundit_call import adjust_for_news

    starting = [_t(1, "GKP", 4), _t(2, "DEF", 5), _t(3, "DEF", 1.3, "d", "Knee injury - 50% chance of playing"), _t(4, "DEF", 4),
                _t(5, "MID", 6), _t(6, "MID", 5), _t(7, "MID", 5), _t(8, "MID", 4), _t(9, "FWD", 7), _t(10, "FWD", 4), _t(11, "FWD", 4)]
    bench = [_t(12, "GKP", 3.8), _t(13, "MID", 3.4), _t(14, "DEF", 3.9), _t(15, "DEF", 2.8)]
    out = adjust_for_news(starting, bench, 9, 5)
    ids = {p["player_id"] for p in out["starting"]}
    assert 3 not in ids and 14 in ids
    assert out["since_call"][0]["why"].startswith("Knee")
    assert [p["player_id"] for p in out["bench"]] == [12, 13, 15, 3]


def test_flagged_captain_hands_armband_to_vice_and_fit_eleven_unchanged():
    from fpl_agent.models.pundit_call import adjust_for_news

    starting = [_t(1, "GKP", 4), _t(2, "DEF", 5), _t(3, "DEF", 4), _t(4, "DEF", 4), _t(5, "MID", 6), _t(6, "MID", 5),
                _t(7, "MID", 5), _t(8, "MID", 4), _t(9, "FWD", 1.0, "d"), _t(10, "FWD", 4), _t(11, "FWD", 4)]
    bench = [_t(12, "GKP", 3.8), _t(13, "FWD", 3.4), _t(14, "DEF", 3.9), _t(15, "DEF", 2.8)]
    out = adjust_for_news(starting, bench, 9, 5)
    assert out["captain_id"] == 5 and out["vice_id"] != 5
    fit = adjust_for_news(starting[:8] + [_t(9, "FWD", 7)] + starting[9:], bench, 9, 5)
    assert fit["since_call"] == [] and fit["bench"] == bench
