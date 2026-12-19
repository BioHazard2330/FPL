from datetime import datetime, timedelta, timezone

from fpl_agent.models import data_truth as dt


def _seed(conn, home_score=2, away_score=0):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Hull','HUL','t'), (2,2,'Spurs','TOT','t')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (3,'Midfielder','MID','Midfielders','t')")
    for pid, team in ((10, 1), (11, 1), (20, 2)):
        conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, updated_at) VALUES (?,?,?,?,3,'a','t')",
                     (pid, pid, f"P{pid}", team))
    conn.execute("INSERT INTO events (id, name, deadline_time, deadline_time_epoch, finished, is_previous, is_current, is_next, updated_at) "
                 "VALUES (15, 'GW15', '2026-12-12T11:00:00Z', 1, 1, 0, 0, 0, 't')")
    conn.execute("INSERT INTO fixtures (id, code, event, kickoff_time, team_h, team_a, team_h_score, team_a_score, finished, started, updated_at) "
                 "VALUES (500, 500, 15, '2026-12-14T20:00:00Z', 1, 2, ?, ?, 1, 1, 't')", (home_score, away_score))
    conn.execute("INSERT INTO match_intelligence (id, fotmob_match_id, fpl_fixture_id, competition, kickoff_utc, home_team_id, away_team_id, "
                 "status, source, retrieved_at) VALUES (7, 'bsd:1', 500, 'Premier League', '2026-12-14T20:00:00Z', 1, 2, 'FULL_TIME', 'bsd', 't')")
    conn.commit()


def _shot(conn, sid, team, pid, minute, outcome="Goal"):
    conn.execute("INSERT INTO match_shots (match_id, fotmob_shot_id, team_id, player_id, minute, outcome, xg, retrieved_at) "
                 "VALUES (7, ?, ?, ?, ?, ?, 0.3, 't')", (sid, team, pid, minute, outcome))


def _gw(conn, pid, goals=0, own_goals=0):
    conn.execute("INSERT INTO player_gw_stats (player_id, event, season, minutes, goals, assists, clean_sheets, goals_conceded, own_goals, "
                 "penalties_missed, penalties_saved, yellow_cards, red_cards, saves, bonus, total_points, retrieved_at) "
                 "VALUES (?, 15, '2026-27', 90, ?, 0, 0, 0, ?, 0, 0, 0, 0, 0, 0, 2, 't')", (pid, goals, own_goals))


def test_an_own_goal_listed_as_a_shot_is_dropped(db_conn):
    _seed(db_conn)
    _shot(db_conn, "a", 1, 10, 30)
    _shot(db_conn, "og", 2, 20, 10)   # Spurs' keeper's own goal, filed as a Spurs goal
    _gw(db_conn, 10, goals=1)
    _gw(db_conn, 20, own_goals=1)
    db_conn.commit()
    assert dt.audit(db_conn)[0]["stored"] == (2, 1)
    out = dt.repair(db_conn, reread=False)
    assert out["own_goal_shots_dropped"] == 1 and out["remaining"] == []


def test_a_goal_ruled_out_by_var_is_marked_disallowed(db_conn):
    _seed(db_conn, home_score=1, away_score=0)
    _shot(db_conn, "a", 1, 10, 11)
    _shot(db_conn, "b", 1, 11, 58)
    db_conn.execute("INSERT INTO match_events (match_id, source, source_event_id, minute, event_type, player_id, description, retrieved_at) "
                    "VALUES (7, 'fotmob', 'v1', 59, 'VAR', 11, 'VAR - P11', 't')")
    db_conn.commit()
    out = dt.repair(db_conn, reread=False)
    assert out["disallowed_marked"] == 1 and out["remaining"] == []
    assert db_conn.execute("SELECT outcome FROM match_shots WHERE fotmob_shot_id = 'b'").fetchone()[0] == "Disallowed"


def test_a_short_shot_list_is_reported_not_invented(db_conn):
    _seed(db_conn, home_score=3, away_score=0)
    _shot(db_conn, "a", 1, 10, 13)
    db_conn.commit()
    out = dt.repair(db_conn, reread=False)
    assert out["remaining"][0]["stored"] == (1, 0)


def test_an_official_sheet_a_day_before_kickoff_goes_back_to_predicted(db_conn):
    _seed(db_conn)
    kickoff = (datetime.now(timezone.utc) + timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db_conn.execute("INSERT INTO match_intelligence (id, fotmob_match_id, kickoff_utc, home_team_id, away_team_id, status, lineup_type, "
                    "retrieved_at) VALUES (8, 'bsd:2', ?, 1, 2, 'PRE_MATCH', 'standard', 't')", (kickoff,))
    db_conn.execute("INSERT INTO player_match_state (match_id, player_id, started, retrieved_at) VALUES (8, 10, 0, 't')")
    db_conn.commit()
    assert dt.repair(db_conn, reread=False)["sheets_to_predicted"] == 1
    assert db_conn.execute("SELECT lineup_type FROM match_intelligence WHERE id = 8").fetchone()[0] == "predicted"
