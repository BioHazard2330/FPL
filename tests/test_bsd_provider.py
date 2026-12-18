from datetime import date

from fpl_agent.ingestion.fotmob_source import sync_match
from fpl_agent.models.match_intelligence import parse_player_states, parse_shot_map, parse_team_states
from fpl_agent.providers import bsd

EVENT = {"id": 9, "status": "finished", "home_team_id": 13, "away_team_id": 1, "home_team": "Chelsea",
         "away_team": "Liverpool FC", "home_score": 1, "away_score": 0, "current_minute": 95,
         "event_date": "2026-12-05T12:30:00+00:00", "home_coach": {"name": "Xabi Alonso"}, "away_coach": {"name": "Arne Slot"}}
LINEUPS = {"lineups": {
    "home": {"formation": "4-3-3", "players": [{"id": 395, "name": "Cole Palmer", "short_name": "C. Palmer"}],
             "substitutes": [{"id": 389, "name": "Estevao", "short_name": "Estevao"}]},
    "away": {"formation": "4-2-3-1", "players": [{"id": 330, "name": "Florian Wirtz", "short_name": "F. Wirtz"}],
             "substitutes": []}},
    "unavailable_players": {"home": [{"id": 400, "name": "Reece James", "status": "injured", "reason": "Knee Injury"}], "away": []}}
INCIDENTS = {"incidents": [
    {"type": "goal", "minute": 17, "player": "Estevao", "player_id": 389, "assist": "C. Palmer", "is_home": True, "goal_type": "regular"},
    {"type": "substitution", "minute": 60, "is_home": True, "player_in_id": 389, "player_out_id": 395},
    {"type": "card", "minute": 70, "player": "F. Wirtz", "player_id": 330, "is_home": False, "card_type": "yellowRed"},
]}
STATS = {"stats": {
    "home": {"ball_possession": 54, "total_shots": 2, "shots_on_target": 1, "xg": {"actual": 0.9}, "distance_covered": "119.1 km",
             "number_of_sprints": 138, "big_chances": 1, "accurate_passes": 416, "pass_accuracy_pct": 84.2,
             "ground_duels": {"value": 41}, "aerial_duels": {"value": 8}},
    "away": {"ball_possession": 46, "total_shots": 1, "shots_on_target": 0, "xg": {"actual": 0.1}, "distance_covered": "110.5 km",
             "number_of_sprints": 143, "big_chances": 0, "accurate_passes": 300, "pass_accuracy_pct": 80.0,
             "ground_duels": {"value": 50}, "aerial_duels": {"value": 8}}},
    "shotmap": [
        {"min": 17, "added": None, "player_id": 389, "home": True, "type": "goal", "xg": 0.6, "xgot": 0.8, "sit": "assisted",
         "body": "left-foot", "pos": {"x": 10, "y": 50}, "gm": {"y": 50, "z": 19}},
        {"min": 30, "added": None, "player_id": 395, "home": True, "type": "block", "xg": 0.3, "sit": "corner",
         "body": "head", "pos": {"x": 8, "y": 40}, "gm": {}},
        {"min": 80, "added": 2, "player_id": 330, "home": False, "type": "miss", "xg": 0.1, "sit": "regular",
         "body": "right-foot", "pos": {"x": 20, "y": 60}, "gm": {"y": 60, "z": 10}},
    ],
    "momentum": [{"m": 1, "v": 10}, {"m": 2, "v": -5}]}
PLAYER_STATS = {"player_stats": [
    {"player_id": 395, "minutes_played": 60, "rating": 7.4, "goals": 0, "goal_assist": 1, "total_shots": 1, "key_pass": 3,
     "expected_goals": 0.3, "expected_assists": 0.5},
    {"player_id": 389, "minutes_played": 30, "rating": 8.1, "goals": 1, "goal_assist": 0, "total_shots": 1, "key_pass": 0,
     "expected_goals": 0.6, "expected_assists": None},
    {"player_id": 330, "minutes_played": 70, "rating": 6.1, "goals": 0, "goal_assist": 0, "total_shots": 1, "key_pass": 1,
     "expected_goals": 0.1, "expected_assists": 0.05},
]}


def _payload():
    return bsd.translate(EVENT, STATS, PLAYER_STATS, LINEUPS, INCIDENTS, "bsd:9", "Chelsea", "Liverpool")


def test_coordinates_become_fotmob_metres():
    assert bsd.shot_metres({"x": 10, "y": 50}) == (94.5, 34.0)
    y, z = bsd.goal_mouth_metres({"y": bsd.POST_LOW, "z": bsd.BAR_Z})
    assert abs(y - (34 - 3.66)) < 1e-6 and abs(z - 2.44) < 1e-6
    assert bsd.goal_mouth_metres({}) == (None, None)


def test_shots_carry_outcome_situation_and_minute():
    shots = parse_shot_map(_payload())
    assert [s.outcome for s in shots] == ["Goal", "AttemptSaved", "Miss"]
    assert [s.is_on_target for s in shots] == [True, False, False]
    assert shots[1].situation == "FromCorner" and shots[1].shot_type == "Header"
    assert shots[2].minute == 82 and shots[2].period == "SecondHalf" and shots[2].situation == "IndividualPlay"
    assert shots[0].fotmob_player_id == "bsd:389" and shots[0].xgot == 0.8


def test_players_get_ratings_minutes_and_substitutions():
    states = {s.fotmob_player_id: s for s in parse_player_states(_payload())}
    palmer, estevao = states["bsd:395"], states["bsd:389"]
    assert palmer.started and palmer.rating == 7.4 and palmer.minutes == 60 and palmer.assists == 1 and palmer.key_passes == 3
    assert palmer.substituted_off_minute == 60 and estevao.substituted_on_minute == 60 and not estevao.started
    assert estevao.xa == 0.0 and estevao.xg == 0.6


def test_team_stats_distance_and_passes():
    home, away = parse_team_states(_payload())
    assert home.xg == 0.9 and home.distance_covered_m == 119100 and home.sprints == 138
    assert home.accurate_passes == 416 and home.pass_accuracy_pct == 84.0 and home.duels_won == 49
    assert away.possession_pct == 46.0 and home.formation == "4-3-3"


def test_second_yellow_is_a_red_and_assist_is_named():
    facts = _payload()["content"]["matchFacts"]["events"]["events"]
    goal = next(f for f in facts if f["type"] == "Goal")
    assert goal["assistPlayerId"] == "bsd:395" and goal["assistStr"] == "assist by C. Palmer"
    assert next(f for f in facts if f["type"] == "Card")["card"] == "Red"


def test_live_status_and_halftime():
    p = bsd.translate({**EVENT, "status": "2nd_half", "current_minute": 67}, {}, {}, LINEUPS, {}, "bsd:9", "Chelsea", "Liverpool")
    assert p["general"]["started"] and not p["general"]["finished"] and p["header"]["status"]["liveTime"]["short"] == "67’"
    ht = bsd.translate({**EVENT, "status": "halftime"}, {}, {}, LINEUPS, {}, "bsd:9", "Chelsea", "Liverpool")
    assert ht["header"]["status"]["liveTime"]["short"] == "HT"
    pre = bsd.translate({**EVENT, "status": "notstarted"}, {}, {}, LINEUPS, {}, "bsd:9", "Chelsea", "Liverpool")
    assert not pre["general"]["started"]


def test_budget_guard_stops_calls_near_the_limit(monkeypatch):
    import pytest

    from fpl_agent.ingestion.fotmob_source import FotMobFetchError

    monkeypatch.setattr(bsd, "get_bsd_key", lambda: "t")
    monkeypatch.setattr(bsd, "_budget", {"left": 10, "reset_at": 1e18})
    monkeypatch.setattr(bsd, "_CACHE", {})
    monkeypatch.setattr(bsd.requests, "get", lambda *a, **k: pytest.fail("no call past the reserve"))
    with pytest.raises(FotMobFetchError):
        bsd._get("/events/1/")
    bsd._note_budget('"football";r=7499;t=100')
    assert bsd._budget["left"] == 7499


def _seed_match(conn):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (6,6,'Chelsea','CHE','t0'), (14,14,'Liverpool','LIV','t0')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (3,'Midfielder','MID','Midfielders','t0')")
    for pid, team, web, first, second in ((1, 6, "Palmer", "Cole", "Palmer"), (2, 6, "Estevao", "Estevao", "Willian"), (3, 14, "Wirtz", "Florian", "Wirtz")):
        conn.execute("INSERT INTO players (id, code, web_name, first_name, second_name, team_id, element_type, status, removed, updated_at) "
                     "VALUES (?,?,?,?,?,?,3,'a',0,'t0')", (pid, pid, web, first, second, team))
    conn.commit()


def test_sync_stores_bsd_rows_and_replaces_another_sources_shots(db_conn, monkeypatch):
    _seed_match(db_conn)
    responses = {"/events/9/": EVENT, "/events/9/stats/": STATS, "/events/9/player-stats/": PLAYER_STATS,
                 "/events/9/lineups/": LINEUPS, "/events/9/incidents/": INCIDENTS}
    monkeypatch.setattr(bsd, "_get", lambda path, **p: {"results": [EVENT]} if path == "/events/" else responses[path])
    monkeypatch.setattr(bsd, "_remember_pitch", lambda *a, **k: None)
    db_conn.execute("INSERT INTO match_intelligence (fotmob_match_id, home_team_id, away_team_id, kickoff_utc, status, source, retrieved_at, confidence) "
                    "VALUES ('555', 6, 14, '2026-12-05T12:30:00Z', 'LIVE', 'fotmob', 't', 'high')")
    mid = db_conn.execute("SELECT id FROM match_intelligence").fetchone()[0]
    db_conn.execute("INSERT INTO match_shots (match_id, fotmob_shot_id, minute, xg, outcome, source, retrieved_at) VALUES (?, 'old', 5, 0.2, 'Miss', 'fotmob', 't')", (mid,))
    res = sync_match(db_conn, "Chelsea", "Liverpool", date(2026, 12, 5), provider=bsd.BsdProvider(db_conn))
    assert res["status"] == "FULL_TIME" and res["match_id"] == mid
    shots = db_conn.execute("SELECT source, player_id FROM match_shots WHERE match_id = ?", (mid,)).fetchall()
    assert len(shots) == 3 and {s[0] for s in shots} == {"bsd"}
    ratings = dict(db_conn.execute("SELECT player_id, rating FROM player_match_state WHERE match_id = ? AND player_id IS NOT NULL", (mid,)).fetchall())
    assert ratings[1] == 7.4 and ratings[3] == 6.1
    assert db_conn.execute("SELECT source FROM match_intelligence WHERE id = ?", (mid,)).fetchone()[0] == "bsd"
    assert db_conn.execute("SELECT kind FROM match_unavailable WHERE match_id = ?", (mid,)).fetchone()[0] == "injury: Knee Injury"


def test_grid_puts_lines_in_depth_and_wide_players_out_wide():
    team = {"formation": "4-2-3-1", "players": [{"id": i} for i in range(1, 12)]}
    # BSD lists each line right to left; average y grows to the left.
    avg = [{"player_id": 2, "y": 15}, {"player_id": 3, "y": 40}, {"player_id": 4, "y": 60}, {"player_id": 5, "y": 85},
           {"player_id": 6, "y": 40}, {"player_id": 7, "y": 60}, {"player_id": 8, "y": 30}, {"player_id": 9, "y": 52},
           {"player_id": 10, "y": 71}, {"player_id": 1, "y": 50}, {"player_id": 11, "y": 50}]
    g = bsd.grid(team, avg)
    from fpl_agent.ingestion.match_detail import role_for

    roles = {pid: role_for(*g[pid], 4) for pid in g}
    assert roles["1"] == "GK" and roles["11"] == "ST"
    assert [roles[p] for p in ("2", "3", "4", "5")] == ["FB", "CB", "CB", "FB"]
    assert g["2"][1] > 0.5 and g["5"][1] < 0.5
    assert roles["6"] == roles["7"] == "DM"
    assert roles["8"] == "W" and roles["10"] == "W" and roles["9"] == "AM"
    assert bsd.grid({"formation": "4-4-2", "players": [{"id": 1}]}, []) == {}


def test_detail_stats_use_fotmob_names_for_the_role_engine():
    s = bsd.detail_stats({"minutes_played": 90, "total_tackle": 3, "interception": 2, "total_clearance": 4, "outfielder_block": 1,
                          "ball_recovery": 5, "key_pass": 2, "won_contest": 1})
    from fpl_agent.models.roles import _cbit

    assert _cbit(s) == 10 and s["recoveries"] == 5 and s["chances_created"] == 2 and s["defensive_actions"] == 15


def test_stand_ins_put_bsd_first_only_with_a_token(db_conn, monkeypatch):
    assert [p.source_name for p in bsd.stand_in_providers(db_conn)] == ["premierleague", "espn"]
    monkeypatch.setattr(bsd, "available", lambda: True)
    assert [p.source_name for p in bsd.stand_in_providers(db_conn)] == ["bsd", "premierleague", "espn"]


def test_a_stored_row_under_another_spelling_is_reused_not_duplicated(db_conn, monkeypatch):
    _seed_match(db_conn)
    responses = {"/events/9/": EVENT, "/events/9/stats/": STATS, "/events/9/player-stats/": PLAYER_STATS,
                 "/events/9/lineups/": LINEUPS, "/events/9/incidents/": INCIDENTS}
    monkeypatch.setattr(bsd, "_get", lambda path, **p: {"results": [EVENT]} if path == "/events/" else responses[path])
    monkeypatch.setattr(bsd, "_remember_pitch", lambda *a, **k: None)
    db_conn.execute("INSERT INTO match_intelligence (fotmob_match_id, home_team_id, away_team_id, kickoff_utc, status, source, retrieved_at, confidence) "
                    "VALUES ('5795561', 6, 14, '2026-12-05T12:30:00Z', 'LIVE', 'fotmob', 't', 'high')")
    # BSD's own spelling of the clubs, as the live poller passes it
    sync_match(db_conn, "Chelsea", "Liverpool FC", date(2026, 12, 5), provider=bsd.BsdProvider(db_conn))
    assert [r[0] for r in db_conn.execute("SELECT fotmob_match_id FROM match_intelligence")] == ["5795561"]


def test_an_own_goal_in_the_shot_map_is_not_a_shot():
    own = {"min": 10, "player_id": 734, "home": True, "type": "goal", "xg": 0.805, "sit": "regular", "body": "other", "pos": {"x": 5, "y": 50}, "gm": {}}
    stats = {"stats": STATS["stats"], "shotmap": STATS["shotmap"] + [own], "momentum": []}
    incidents = {"incidents": INCIDENTS["incidents"] + [{"type": "goal", "minute": 10, "player_id": 734, "goal_type": "ownGoal", "is_home": True}]}
    payload = bsd.translate(EVENT, stats, PLAYER_STATS, LINEUPS, incidents, "bsd:9", "Chelsea", "Liverpool")
    assert all(s.get("xg") != 0.805 for s in payload["content"]["shotmap"]["shots"])


def test_a_predicted_eleven_before_kickoff_is_not_an_official_sheet():
    before = dict(EVENT, status="notstarted")
    predicted = dict(LINEUPS, lineup_status="predicted")
    assert bsd.translate(before, STATS, PLAYER_STATS, predicted, INCIDENTS, "bsd:9", "Chelsea", "Liverpool")["content"]["lineup"]["lineupType"] == "predicted"
    confirmed = dict(LINEUPS, lineup_status="confirmed")
    assert bsd.translate(before, STATS, PLAYER_STATS, confirmed, INCIDENTS, "bsd:9", "Chelsea", "Liverpool")["content"]["lineup"]["lineupType"] == "standard"
    assert bsd.translate(EVENT, STATS, PLAYER_STATS, predicted, INCIDENTS, "bsd:9", "Chelsea", "Liverpool")["content"]["lineup"]["lineupType"] == "standard"
