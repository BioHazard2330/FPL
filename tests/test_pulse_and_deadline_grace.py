from datetime import datetime, timedelta, timezone


def _event(conn, eid, deadline):
    conn.execute("INSERT INTO events (id, name, deadline_time, deadline_time_epoch, finished, is_previous, is_current, is_next, updated_at) "
                 "VALUES (?, ?, ?, 0, 0, 0, 0, 0, '')", (eid, f"GW{eid}", deadline.isoformat()))


def test_change_words_hide_fixture_ids_and_raw_states():
    from fpl_agent.optimization.week_plan import change_words

    assert change_words("Virgil", "lineup_confirmed", "122557", "confirmed_benched") == "Virgil benched"
    assert change_words("Virgil", "start_percent_change", "90", "60") == "Virgil's start chance 90% to 60%"


def test_stored_plan_change_lines_are_reworded():
    from fpl_agent.monitoring.api.pulse_payload import _plan_change_words

    assert _plan_change_words("GW15 plan changed: Virgil: lineup confirmed (122557 to confirmed_benched)", {}) == "GW15 plan changed: Virgil benched"


def test_womens_football_is_kept_out_of_the_pulse():
    from fpl_agent.monitoring.api.pulse_payload import _WOMEN

    assert _WOMEN.search("Chelsea vs London City Lionesses LIVE!")
    assert not _WOMEN.search("Liverpool vs Leeds team news LIVE!")


def test_plan_checks_wait_out_the_rebuild_after_a_deadline(db_conn):
    from fpl_agent.models.self_check import _just_past_deadline

    now = datetime.now(timezone.utc)
    _event(db_conn, 15, now - timedelta(minutes=20))
    _event(db_conn, 16, now + timedelta(days=7))
    assert _just_past_deadline(db_conn, now) == 15
    assert _just_past_deadline(db_conn, now + timedelta(hours=2)) is None


def test_no_plan_rebuild_for_a_gameweek_whose_deadline_has_passed(db_conn):
    from fpl_agent.optimization.week_plan import _deadline_passed_for_synced_squad

    now = datetime.now(timezone.utc)
    _event(db_conn, 15, now - timedelta(minutes=20))
    _event(db_conn, 16, now + timedelta(days=7))
    db_conn.execute("INSERT INTO my_team_picks (entry_id, event, player_id, retrieved_at) VALUES (1, 14, 1, '')")
    assert _deadline_passed_for_synced_squad(db_conn)
    db_conn.execute("INSERT INTO my_team_picks (entry_id, event, player_id, retrieved_at) VALUES (1, 15, 1, '')")
    assert not _deadline_passed_for_synced_squad(db_conn)
