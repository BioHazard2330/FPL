from datetime import datetime

from fpl_agent.ingestion import referee_stats as rs


def _row(ref, hy, ay, hr=0, ar=0, hf=10, af=12):
    return {"Referee": ref, "HY": str(hy), "AY": str(ay), "HR": str(hr), "AR": str(ar), "HF": str(hf), "AF": str(af)}


def test_full_and_initial_names_meet():
    assert rs.referee_key("Paul Tierney") == rs.referee_key("P Tierney") == "p tierney"
    assert rs.referee_key("Thomas Bramall") == "t bramall"
    assert rs.referee_key(None) is None


def test_figures_per_match_against_the_league():
    agg = rs.aggregate([_row("S Hooper", 3, 3, hr=1), _row("S Hooper", 2, 0), _row("P Tierney", 1, 1), _row("", 0, 2)])
    f = rs.figures(agg, "Simon Hooper")
    assert f == {"ref_matches": 2, "ref_yellows_pm": 4.0, "ref_yellows_avg": 3.0, "ref_reds": 1, "ref_fouls_pm": 22.0}
    assert rs.figures(agg, "Unknown Person") == {}


def test_bad_rows_are_skipped():
    agg = rs.aggregate([_row("S Hooper", 1, 1), {"Referee": "S Hooper", "HY": "", "AY": "1"}])
    assert agg["refs"]["s hooper"]["matches"] == 1


def test_refresh_stores_and_reuses(db_conn):
    calls = []

    def fetch():
        calls.append(1)
        return [_row("A Taylor", 2, 2)]

    first = rs.refresh(db_conn, fetch=fetch)
    second = rs.refresh(db_conn, fetch=fetch)
    assert first["refs"]["a taylor"]["matches"] == 1 and second == first and len(calls) == 1


def test_season_codes_roll_in_july():
    assert rs._season_codes(datetime(2026, 12, 6))[-1] == "2627"
    assert rs._season_codes(datetime(2027, 3, 1))[-1] == "2627"
    assert rs._season_codes(datetime(2027, 8, 1))[-1] == "2728"
    assert len(rs._season_codes(datetime(2026, 12, 6))) == rs.SEASONS
