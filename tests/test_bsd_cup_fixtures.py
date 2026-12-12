from fpl_agent.providers import bsd


def _teams(conn):
    for tid, name in ((1, "Liverpool"), (3, "Bournemouth"), (20, "Everton")):
        conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (?, ?, ?, ?, 't')", (tid, tid, name, name[:3].upper()))


def _ev(eid, home, away, when, status="notstarted", hs=None, as_=None, comp="EFL Cup", **extra):
    return {"id": eid, "home_team": home, "away_team": away, "event_date": when, "status": status,
            "home_score": hs, "away_score": as_, "competition": comp, **extra}


def _rows(conn):
    return [tuple(r) for r in conn.execute(
        "SELECT team_id, fotmob_match_id, competition, opponent_name, is_home, kickoff_utc, finished, home_score, away_score, source "
        "FROM team_other_competition_fixtures ORDER BY team_id")]


def test_new_ties_are_added_for_each_premier_league_side(db_conn):
    _teams(db_conn)
    events = [_ev(649359, "Liverpool FC", "Bournemouth", "2026-12-16T20:00:00+00:00"),
              _ev(649768, "Fleetwood Town", "Everton", "2026-12-17T20:00:00+00:00"),
              _ev(5, "PSV Eindhoven", "VfB Stuttgart", "2026-12-16T20:00:00+00:00", comp="Champions League")]
    out = bsd.sync_cup_fixtures(db_conn, events=events)
    assert out["added"] == 3
    assert _rows(db_conn) == [
        (1, "bsd:649359", "EFL Cup", "Bournemouth", 1, "2026-12-16T20:00:00Z", 0, None, None, "bsd"),
        (3, "bsd:649359", "EFL Cup", "Liverpool FC", 0, "2026-12-16T20:00:00Z", 0, None, None, "bsd"),
        (20, "bsd:649768", "EFL Cup", "Fleetwood Town", 0, "2026-12-17T20:00:00Z", 0, None, None, "bsd"),
    ]


def test_a_stored_tie_keeps_its_id_and_follows_a_move_and_the_result(db_conn):
    _teams(db_conn)
    db_conn.execute("INSERT INTO team_other_competition_fixtures (team_id, fotmob_match_id, competition, opponent_name, is_home, "
                    "kickoff_utc, finished, source, retrieved_at) VALUES (20, '6532337', 'EFL Cup', 'Fleetwood', 0, "
                    "'2026-12-17T20:00:00.000Z', 0, 'fotmob', 't')")
    bsd.sync_cup_fixtures(db_conn, events=[_ev(649768, "Fleetwood Town", "Everton", "2026-12-17T19:45:00+00:00")])
    assert bsd._cup_id(db_conn, "6532337") == 649768
    # moved a day later, then played
    out = bsd.sync_cup_fixtures(db_conn, events=[_ev(649768, "Fleetwood Town", "Everton", "2026-12-18T19:45:00+00:00", "finished", 0, 2)])
    assert out == {"added": 0, "updated": 1, "events": 1}
    assert _rows(db_conn) == [(20, "6532337", "EFL Cup", "Fleetwood Town", 0, "2026-12-18T19:45:00Z", 1, 0, 2, "fotmob")]


def test_a_replaced_event_is_ignored(db_conn):
    _teams(db_conn)
    out = bsd.sync_cup_fixtures(db_conn, events=[_ev(1, "Liverpool FC", "Bournemouth", "2026-12-16T20:00:00+00:00", replaced_by=2)])
    assert out["added"] == 0 and _rows(db_conn) == []


def test_midweek_watch_reads_a_tie_from_bsd_when_fotmob_refuses(db_conn, monkeypatch):
    from fpl_agent.ingestion import fotmob_source
    from fpl_agent.providers import espn

    def refuse(match_id):
        raise fotmob_source.FotMobFetchError("401")

    monkeypatch.setattr(fotmob_source, "fetch_match_details", refuse)
    monkeypatch.setattr(bsd, "available", lambda: True)
    monkeypatch.setattr(bsd, "cup_details", lambda conn, mid: {"from": "bsd", "id": mid})
    fetch = espn.cup_fetch(db_conn)
    assert fetch("6532337") == {"from": "bsd", "id": "6532337"}
    assert fetch("bsd:649768") == {"from": "bsd", "id": "bsd:649768"}


def test_a_tie_moved_a_day_by_tv_updates_the_stored_one_and_drops_a_duplicate(db_conn):
    _teams(db_conn)
    db_conn.execute("INSERT INTO team_other_competition_fixtures (team_id, fotmob_match_id, competition, opponent_name, is_home, "
                    "kickoff_utc, finished, source, retrieved_at) VALUES (1, '6861560', 'FA Cup', 'Barrow', 1, '2027-01-09T15:00:00.000Z', 0, 'fotmob', 't')")
    db_conn.execute("INSERT INTO team_other_competition_fixtures (team_id, fotmob_match_id, competition, opponent_name, is_home, "
                    "kickoff_utc, finished, source, retrieved_at) VALUES (1, 'bsd:656710', 'FA Cup', 'Barrow AFC', 1, '2027-01-10T12:00:00Z', 0, 'bsd', 't')")
    bsd.sync_cup_fixtures(db_conn, events=[_ev(656710, "Liverpool FC", "Barrow AFC", "2027-01-10T12:00:00+00:00", comp="FA Cup")])
    assert _rows(db_conn) == [(1, "6861560", "FA Cup", "Barrow AFC", 1, "2027-01-10T12:00:00Z", 0, None, None, "fotmob")]
