from datetime import datetime, timedelta, timezone

from fpl_agent.models.press_reads import reads


def _setup(conn, status="a", kickoff_days=2):
    now = "2026-12-02T00:00:00Z"
    conn.execute("INSERT OR REPLACE INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) "
                 "VALUES (2, 'Defender', 'DEF', 'Defenders', ?)", (now,))
    conn.execute("INSERT OR REPLACE INTO teams (id, code, name, short_name, updated_at) VALUES (13, 2, 'Leeds', 'LEE', ?)", (now,))
    conn.execute("INSERT OR REPLACE INTO players (id, code, web_name, first_name, second_name, team_id, element_type, status, updated_at) "
                 "VALUES (330, 1, 'Bogle', 'Jayden', 'Bogle', 13, 2, ?, ?)", (status, now))
    fetched = datetime.now(timezone.utc) - timedelta(days=1)
    kickoff = fetched + timedelta(days=kickoff_days)
    conn.execute("INSERT OR REPLACE INTO fixtures (id, code, team_h, team_a, finished, started, kickoff_time, updated_at) "
                 "VALUES (9001, 1, 13, 13, 0, 0, ?, ?)", (kickoff.strftime("%Y-%m-%dT%H:%M:%SZ"), now))
    conn.execute("INSERT OR REPLACE INTO predicted_lineup_teams (team_id, source, source_tier, latest_news, fetched_at) "
                 "VALUES (13, 'ffs', 2, ?, ?)",
                 ("Joe Rodon and Nico Elvedi are the leading contenders to come in for Bogle.", fetched.isoformat()))


def test_replaced_player_reads_dropped(db_conn):
    _setup(db_conn)
    assert reads(db_conn)[330][0]["label"] == "dropped"


def test_suspended_player_is_not_read_as_dropped(db_conn):
    _setup(db_conn, status="s")
    assert 330 not in reads(db_conn)


def test_presser_expires_at_the_next_kickoff(db_conn):
    _setup(db_conn, kickoff_days=0.5)
    assert 330 not in reads(db_conn)


def test_a_rival_who_has_not_started_over_him_leaves_him_in_place(db_conn):
    _setup(db_conn)
    db_conn.execute("UPDATE predicted_lineup_teams SET latest_news = ?",
                    ("Ampadu hasn't started over Bogle since Gameweek 10, with his one start coming alongside him.",))
    assert all(e["label"] != "dropped" for e in reads(db_conn).get(330, []))
