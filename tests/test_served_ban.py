from fpl_agent.models.expected_points import _left_out_for_a_ban
from fpl_agent.models.matchday_status import banned_for_match


def _seed(conn, kind="suspension", status="a"):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Alpha','AAA','t0'), (2,2,'Beta','BBB','t0')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (2,'Defender','DEF','Defenders','t0')")
    conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, removed, updated_at) VALUES (7,7,'Bogle',1,2,?,0,'t0')", (status,))
    cols = {r[1]: r for r in conn.execute("PRAGMA table_info(match_intelligence)")}
    values = {"id": 50, "fotmob_match_id": "1", "status": "FULL_TIME", "home_team_id": 1, "away_team_id": 2, "home_score": 0,
              "away_score": 2, "kickoff_utc": "2026-12-02T19:30:00.000Z", "retrieved_at": "t"}
    for c, r in cols.items():
        if c not in values and r[3] and r[4] is None:
            values[c] = "x" if "TEXT" in (r[2] or "").upper() else 0
    conn.execute(f"INSERT INTO match_intelligence ({','.join(values)}) VALUES ({','.join('?' * len(values))})", list(values.values()))
    conn.execute("INSERT INTO match_unavailable (match_id, fotmob_player_id, player_id, team_id, name_raw, kind, expected_return, retrieved_at) "
                 "VALUES (50, 'f7', 7, 1, 'Bogle', ?, 'Early December', 't')", (kind,))
    conn.commit()


def test_a_served_ban_is_recognised(db_conn):
    _seed(db_conn)
    assert banned_for_match(db_conn, 50) == {7}
    assert _left_out_for_a_ban(db_conn, 7, "2026-12-02T19:30:00.000Z")


def test_an_injury_absence_is_not_a_ban(db_conn):
    _seed(db_conn, kind="injury")
    assert banned_for_match(db_conn, 50) == set()
    assert not _left_out_for_a_ban(db_conn, 7, "2026-12-02T19:30:00.000Z")


def test_a_ban_still_being_served_is_not_cleared(db_conn):
    _seed(db_conn, status="s")
    assert banned_for_match(db_conn, 50) == set()
