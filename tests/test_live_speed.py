from datetime import datetime, timezone

from fpl_agent.ingestion import live_ticker as lt
from fpl_agent.providers import bsd


def test_clock_runs_from_the_half_kick_off_not_bsds_lagging_minute():
    now = datetime(2026, 12, 13, 14, 7, 10, tzinfo=timezone.utc)
    first = {"status": "1st_half", "period_started_at": "2026-12-13T14:00:20Z", "current_minute": 3}
    assert bsd.live_clock(first, now) == 7
    second = {"status": "2nd_half", "period_started_at": "2026-12-13T14:48:00Z"}
    assert bsd.live_clock(second, datetime(2026, 12, 13, 15, 40, tzinfo=timezone.utc)) == 90
    assert bsd.live_clock({"status": "halftime"}, now) is None


def test_the_public_match_page_gives_a_pitch_link_with_sportradars_id():
    lt._PAGE_TRIED.clear()
    html = 'x "superLiveUrl":"https://pub.fotmob.com/prod/news/api/law?matchid=a\\u0026srmatchid=sr:match:72221476\\u0026version=v4w" y'
    assert lt.page_pitch_url("1", fetch=lambda u: html) == "https://pub.fotmob.com/prod/news/api/law?matchid=a&srmatchid=sr:match:72221476&version=v4w"
    lt._PAGE_TRIED.clear()
    assert lt.page_pitch_url("2", fetch=lambda u: '"superLiveUrl":"https://pub.fotmob.com/x?matchid=a"') is None


def test_commentary_raises_a_lagging_score_and_minute_never_lowers_them(db_conn, monkeypatch):
    db_conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1, 1, 'A', 'AAA', 't'), (2, 2, 'B', 'BBB', 't')")
    db_conn.execute("INSERT INTO match_intelligence (fotmob_match_id, home_team_id, away_team_id, kickoff_utc, status, home_score, away_score, "
                    "live_minute, source, retrieved_at) VALUES ('5795555', 1, 2, '2026-12-13T14:00:00Z', 'LIVE', 0, 0, '3’', 'bsd', 't')")
    mid = db_conn.execute("SELECT id FROM match_intelligence").fetchone()[0]
    ticker = {"events": [{"minute": 5, "kind": "goal", "score": [0, 1]}, {"minute": 8, "kind": "comment"}]}
    monkeypatch.setattr(lt, "cached_ticker", lambda n, now=None: ticker)
    assert lt.apply_ticker_overlay(db_conn, mid)
    assert tuple(db_conn.execute("SELECT home_score, away_score, live_minute FROM match_intelligence").fetchone()) == (0, 1, "8’")
    db_conn.execute("UPDATE match_intelligence SET home_score = 1, away_score = 1, live_minute = '12’'")
    assert not lt.apply_ticker_overlay(db_conn, mid)
