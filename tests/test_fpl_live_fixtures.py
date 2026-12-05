from datetime import datetime, timezone

from fpl_agent.ingestion import fpl_live_fixtures as flf


class _Fetch:
    def __init__(self, data):
        self.data = data


class _Adapter:
    def __init__(self, fixtures):
        self.fixtures = fixtures

    def fetch_event_fixtures(self, event):
        return _Fetch(self.fixtures)


def _seed(conn, retrieved_at, status="PRE_MATCH"):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Alpha','AAA','t0'), (2,2,'Beta','BBB','t0')")
    conn.execute("INSERT INTO events (id,name,deadline_time,deadline_time_epoch,finished,is_previous,is_current,is_next,updated_at) "
                 "VALUES (14,'GW14','2026-12-05T11:00:00Z',1,0,0,1,0,'t')")
    cols = {r[1]: r for r in conn.execute("PRAGMA table_info(match_intelligence)")}
    values = {"fotmob_match_id": "1", "status": status, "home_team_id": 1, "away_team_id": 2, "home_score": 0, "away_score": 0,
              "kickoff_utc": "2026-12-05T12:30:00.000Z", "retrieved_at": retrieved_at}
    for c, r in cols.items():
        if c not in values and c != "id" and r[3] and r[4] is None:
            values[c] = "x" if "TEXT" in (r[2] or "").upper() else 0
    conn.execute(f"INSERT INTO match_intelligence ({','.join(values)}) VALUES ({','.join('?' * len(values))})", list(values.values()))
    conn.commit()
    flf._CACHE.clear()


NOW = datetime(2026, 12, 5, 12, 50, tzinfo=timezone.utc)
LIVE = [{"team_h": 1, "team_a": 2, "kickoff_time": "2026-12-05T12:30:00Z", "started": True, "finished": False,
         "finished_provisional": False, "minutes": 21, "team_h_score": 1, "team_a_score": 0}]


def test_a_stale_match_takes_status_score_and_minute_from_fpl(db_conn):
    _seed(db_conn, "2026-12-05T12:27:00+00:00")
    assert flf.apply_fpl_fixture_state(db_conn, _Adapter(LIVE), NOW) == 1
    row = db_conn.execute("SELECT status, home_score, away_score, live_minute FROM match_intelligence").fetchone()
    assert tuple(row) == ("LIVE", 1, 0, "21’")


def test_a_fresh_fotmob_read_is_left_alone(db_conn):
    _seed(db_conn, "2026-12-05T12:49:30+00:00", status="LIVE")
    assert flf.apply_fpl_fixture_state(db_conn, _Adapter(LIVE), NOW) == 0


def test_recovery_retries_a_match_finished_without_a_full_time_read(db_conn, monkeypatch):
    from fpl_agent.ingestion.fotmob_source import FotMobFetchError

    _seed(db_conn, "2026-12-05T12:27:00+00:00", status="FULL_TIME")
    calls = []

    def refuse(conn, home, away, day, squad=None, provider=None):
        calls.append((home, away, day))
        raise FotMobFetchError("401")

    monkeypatch.setattr("fpl_agent.ingestion.fotmob_source.sync_match", refuse)
    monkeypatch.setattr("fpl_agent.ingestion.my_team.resolve_tracked_squad_ids", lambda conn: set())
    out = flf.recover_after_outage(db_conn, now=NOW)
    assert out["due"] == 1 and out["recovered"] == 0 and out["refused"] is True and calls[0][:2] == ("Alpha", "Beta")
    assert len(calls) == 3  # FotMob refused, then the Premier League's feed and ESPN (both refused here)


def test_recovery_skips_a_match_read_after_full_time(db_conn):
    _seed(db_conn, "2026-12-05T14:30:00+00:00", status="FULL_TIME")
    assert flf.recover_after_outage(db_conn, now=NOW)["due"] == 0


def test_finished_provisional_is_full_time(db_conn):
    _seed(db_conn, "2026-12-05T12:27:00+00:00", status="LIVE")
    done = [{**LIVE[0], "finished_provisional": True, "minutes": 90, "team_h_score": 2, "team_a_score": 1}]
    flf.apply_fpl_fixture_state(db_conn, _Adapter(done), NOW)
    row = db_conn.execute("SELECT status, home_score, away_score, live_minute FROM match_intelligence").fetchone()
    assert tuple(row) == ("FULL_TIME", 2, 1, None)
