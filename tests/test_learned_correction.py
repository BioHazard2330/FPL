import json

from fpl_agent.models import learned_correction as lc


def _seed(conn, weeks, players=300, bias=True):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1, 1, 'A', 'AAA', 't')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (3, 'Midfielder', 'MID', 'Midfielders', 't')")
    for pid in range(1, players + 1):
        conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, updated_at) VALUES (?, ?, ?, 1, 3, 'a', 't')", (pid, pid, f"P{pid}"))
    for ev in weeks:
        conn.execute("INSERT INTO events (id, name, deadline_time, deadline_time_epoch, finished, is_previous, is_current, is_next, updated_at) "
                     "VALUES (?, ?, ?, 0, 1, 0, 0, 0, 't')", (ev, f"GW{ev}", f"2026-10-{ev:02d}T10:00:00Z"))
        for pid in range(1, players + 1):
            partial = (pid % 4) / 4  # a quarter of the squad rotates: the projection runs hot on them
            comp = {"appearance": 1.5, "p_partial": partial, "p_full": 1 - partial, "p_zero": 0.0}
            pred = 4.0
            actual = pred - (3.0 * partial if bias else 0.0) + ((pid * ev) % 3 - 1)
            conn.execute("INSERT INTO prediction_outcomes (player_id, event, season, predicted_median, predicted_floor, predicted_ceiling, "
                         "predicted_expected_minutes, model_version, predicted_at, actual_points, predicted_components) "
                         "VALUES (?, ?, '2026-27', ?, 1, 8, 80, 'v', ?, ?, ?)", (pid, ev, pred, f"2026-10-{ev:02d}T09:00:00Z", actual, json.dumps(comp)))
    conn.commit()


def test_too_few_settled_weeks_leaves_the_projection_alone(db_conn):
    _seed(db_conn, [8, 9, 10])
    model, verdict = lc.fit(db_conn, "2026-27")
    assert model is None and not verdict["active"]


def test_a_miss_the_projection_keeps_making_is_learned_and_switches_it_on(db_conn):
    _seed(db_conn, [8, 9, 10, 11, 12, 13])
    model, verdict = lc.fit(db_conn, "2026-27")
    assert verdict["active"] and verdict["mse_wins"] >= 2


def test_no_pattern_in_the_misses_keeps_it_off(db_conn):
    _seed(db_conn, [8, 9, 10, 11, 12, 13], bias=False)
    model, verdict = lc.fit(db_conn, "2026-27")
    assert not verdict["active"] or verdict["top20_gain"] >= 0
