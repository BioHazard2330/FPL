import json

from fpl_agent.models import gate_ledger as gl


def _seed(conn):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'A','AAA','t')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (3,'Midfielder','MID','Midfielders','t')")
    for pid in (1, 2, 9):
        conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, updated_at) VALUES (?,?,?,1,3,'a','t')", (pid, pid, f"P{pid}"))
    for ev in (12, 16):
        conn.execute("INSERT INTO events (id, name, deadline_time, deadline_time_epoch, finished, is_previous, is_current, is_next, updated_at) "
                     "VALUES (?, ?, '2026-12-01T11:00:00Z', 1, 1, 0, 0, 0, 't')", (ev, f"GW{ev}"))


def _pred(conn, pid, event, pred, actual):
    conn.execute("INSERT INTO prediction_outcomes (player_id, event, season, predicted_median, actual_points, model_version, predicted_at) "
                 "VALUES (?, ?, '2026-27', ?, ?, 'v', 't')", (pid, event, pred, actual))


def test_each_gate_is_scored_against_the_ungated(db_conn):
    _seed(db_conn)
    db_conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES ('gate_ledger_gw16', ?, 't')",
                    (json.dumps({"squad": [9], "gates": {"1": [], "2": [["pre-flight red", 50]], "9": []}}),))
    _pred(db_conn, 1, 16, 4.0, 5.0)
    _pred(db_conn, 2, 16, 4.0, 2.0)
    _pred(db_conn, 9, 16, 6.0, 0.0)   # owned at the deadline: no buy gate applies
    db_conn.commit()
    out = gl.score(db_conn)["gates"]
    assert out["no gate"] == {"n": 1, "vs_projection": 1.0, "weeks": 1}
    assert out["pre-flight red"]["vs_projection"] == -2.0


def test_the_pundits_frozen_boards_count_as_his_gate(db_conn):
    _seed(db_conn)
    db_conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES ('pundit_board_gw12', ?, 't')",
                    (json.dumps({"players": {"1": [70, 1, 1, "Good"], "2": [40, 0, 1, "Quiet"]}}),))
    _pred(db_conn, 1, 12, 4.0, 4.5)
    _pred(db_conn, 2, 12, 4.0, 3.0)
    db_conn.commit()
    out = gl.score(db_conn)["gates"]
    assert out["pundit would not sign"]["vs_projection"] == -1.0 and out["no gate"]["vs_projection"] == 0.5
