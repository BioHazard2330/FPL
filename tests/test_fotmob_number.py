from fpl_agent.ingestion import live_ticker as lt


def _setup(conn):
    for tid, fm in ((1, 9902), (2, 10261), (3, 8650)):
        conn.execute("INSERT INTO teams (id, code, name, short_name, fotmob_id, updated_at) VALUES (?, ?, ?, ?, ?, 't')", (tid, tid, f"T{tid}", f"T{tid}", fm))
    conn.execute("INSERT INTO events (id, name, deadline_time, deadline_time_epoch, finished, is_previous, is_current, is_next, updated_at) "
                 "VALUES (15, 'GW15', '2026-12-12T13:30:00Z', 0, 0, 0, 1, 0, 't')")
    for fx, h, a in ((140, 3, 1), (147, 1, 2)):
        conn.execute("INSERT INTO fixtures (id, code, event, kickoff_time, team_h, team_a, team_h_difficulty, team_a_difficulty, finished, started, "
                     "updated_at) VALUES (?, ?, 15, '2026-12-12T15:00:00Z', ?, ?, 3, 3, 0, 1, 't')", (fx, fx, h, a))
    conn.execute("INSERT INTO match_intelligence (fotmob_match_id, fpl_fixture_id, competition, kickoff_utc, home_team_id, away_team_id, status, "
                 "source, retrieved_at) VALUES ('5795554', 140, 'Premier League', '2026-12-06', 3, 1, 'FULL_TIME', 'fotmob', 't')")
    conn.execute("INSERT INTO match_intelligence (fotmob_match_id, fpl_fixture_id, competition, kickoff_utc, home_team_id, away_team_id, status, "
                 "source, retrieved_at) VALUES ('bsd:209681', 147, 'Premier League', '2026-12-12', 1, 2, 'LIVE', 'bsd', 't')")


def test_a_stand_in_match_gets_fotmobs_number_only_when_the_ticker_names_both_clubs(db_conn):
    _setup(db_conn)
    lt._NUMBER_MISS.clear()
    assert lt.fotmob_number("bsd:209681", db_conn, probe=lambda n: {"HometeamId": 9902, "AwayteamId": 8650}) is None
    lt._NUMBER_MISS.clear()
    seen = []
    assert lt.fotmob_number("bsd:209681", db_conn, probe=lambda n: seen.append(n) or {"HometeamId": 9902, "AwayteamId": 10261}) == "5795561"
    assert seen == ["5795561"]
    assert lt.fotmob_number("bsd:209681", db_conn, probe=lambda n: 1 / 0) == "5795561"


def test_live_cards_show_each_fixture_once(db_conn):
    from fpl_agent.monitoring.live_snapshot import _active_matches_block

    _setup(db_conn)
    db_conn.execute("INSERT INTO match_intelligence (fotmob_match_id, fpl_fixture_id, competition, kickoff_utc, home_team_id, away_team_id, status, "
                    "source, retrieved_at) VALUES ('5795561', 147, 'Premier League', '2026-12-12', 1, 2, 'LIVE', 'fotmob', 'u')")
    import inspect
    params = inspect.signature(_active_matches_block).parameters
    out = _active_matches_block(db_conn, *([set()] * (len(params) - 1)))
    assert [m["home_team_id"] if "home_team_id" in m else m.get("home_short") for m in out].__len__() == 1
