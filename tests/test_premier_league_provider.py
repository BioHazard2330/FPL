from fpl_agent.models.match_intelligence import (
    HALFTIME, LIVE, parse_match, parse_match_events, parse_momentum, parse_player_states, parse_team_states,
)
from fpl_agent.providers.premier_league import translate

MATCH = {"period": "SecondHalf", "clock": "45", "kickoff": "2026-12-05 12:30:00",
         "homeTeam": {"id": "8", "name": "Chelsea", "score": 1}, "awayTeam": {"id": "14", "name": "Liverpool", "score": 0}}
STATS = [
    {"side": "Away", "teamId": "14", "stats": {"possessionPercentage": 48.4, "totalScoringAtt": 6.0, "ontargetScoringAtt": 1.0,
                                               "expectedGoals": 0.4543, "bigChanceCreated": 1.0, "touchesInOppBox": 9.0,
                                               "accuratePass": 157.0, "totalPass": 198.0, "wonCorners": 2.0}},
    {"side": "Home", "teamId": "8", "stats": {"possessionPercentage": 51.6, "totalScoringAtt": 13.0, "ontargetScoringAtt": 3.0,
                                              "expectedGoals": 0.8912, "bigChanceCreated": 0.0, "touchesInOppBox": 28.0,
                                              "accuratePass": 168.0, "totalPass": 206.0, "wonCorners": 5.0}},
]
MOMENTUM = {"liveData": {"matchDetails": {"matchTime": 62, "matchStatus": "Playing"}, "predictions": [
    {"type": "Momentum", "timeMin": 10, "prediction": [{"type": "Combined", "probability": "0.04"}]},
    {"type": "Momentum", "timeMin": 11, "prediction": [{"type": "Combined", "probability": "-0.02"}]},
]}}
EVENTS = {"homeTeam": {"goals": [{"goalType": "Goal", "time": "17", "playerId": "1", "assistPlayerId": "2"}],
                       "cards": [], "subs": [{"time": "55", "playerOnId": "3", "playerOffId": "2"}]},
          "awayTeam": {"goals": [], "cards": [{"time": "33", "type": "Yellow", "playerId": "20"}], "subs": []}}
LINEUPS = {
    "home_team": {"teamId": "8", "players": [
        {"id": "1", "firstName": "Moises", "lastName": "Caicedo"}, {"id": "2", "firstName": "Pedro", "lastName": "Neto", "knownName": "Pedro Neto"},
        {"id": "3", "firstName": "Liam", "lastName": "Delap"}, {"id": "4", "firstName": "Unused", "lastName": "Sub"}],
        "formation": {"formation": "4-2-3-1", "lineup": [["1"], ["2"]], "subs": ["3", "4"]}},
    "away_team": {"teamId": "14", "players": [{"id": "20", "firstName": "Alexis", "lastName": "Mac Allister"}],
                  "formation": {"formation": "4-3-3", "lineup": [["20"]], "subs": []}},
}


def _payload(match=MATCH, shots=None):
    return translate(match, STATS, MOMENTUM, EVENTS, LINEUPS, "5795548", "Chelsea", "Liverpool", shots)


def test_status_minute_score():
    m = parse_match(_payload())
    assert (m.status, m.live_minute, m.home_score, m.away_score, m.fotmob_match_id) == (LIVE, "62’", 1, 0, "5795548")
    assert parse_match(_payload({**MATCH, "period": "HalfTime"})).status == HALFTIME


def test_opta_team_stats_with_xg_and_box_touches():
    home, away = parse_team_states(_payload())
    assert home.xg == 0.89 and away.xg == 0.45 and home.touches_opp_box == 28 and home.possession_pct == 51.6
    assert home.shots == 13 and away.big_chances == 1 and home.accurate_passes == 168 and home.formation == "4-2-3-1"


def test_events_named_with_assist_card_and_sub():
    events = parse_match_events(_payload())
    goal = next(e for e in events if e.event_type == "Goal")
    assert goal.minute == 17 and goal.is_home and "Moises Caicedo" in goal.description and "Pedro Neto" in goal.description
    assert goal.extra["assist_player_fotmob_id"] == "pl:2"
    sub = next(e for e in events if e.event_type == "Substitution")
    assert sub.description == "Liam Delap on for Pedro Neto" and sub.minute == 55
    assert any(e.event_type == "Card" and e.is_home is False for e in events)


def test_lineups_minutes_goals_and_shots_from_espn_names():
    states = {s.name_raw: s for s in parse_player_states(_payload(shots={"moises caicedo": 3}))}
    assert states["Moises Caicedo"].started and states["Moises Caicedo"].goals == 1 and states["Moises Caicedo"].shots == 3
    assert states["Pedro Neto"].assists == 1 and states["Pedro Neto"].minutes == 55
    assert states["Liam Delap"].minutes == 7 and not states["Liam Delap"].started
    assert states["Unused Sub"].minutes == 0


def test_a_goal_the_feed_takes_back_is_removed(db_conn):
    """VAR (2026-12-05, Bournemouth v Hull): the feed listed a goal, then dropped it; the stored event must go too."""
    from datetime import date

    from fpl_agent.ingestion.fotmob_source import sync_match

    db_conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Chelsea','CHE','t0'), (2,2,'Liverpool','LIV','t0')")
    db_conn.commit()
    events = {"homeTeam": {"goals": [{"goalType": "Goal", "time": "17", "playerId": "1"}, {"goalType": "Goal", "time": "80", "playerId": "1"}],
                           "cards": [], "subs": []}, "awayTeam": {"goals": [], "cards": [], "subs": []}}

    class Fake:
        source_name = "premierleague"

        def __init__(self, ev):
            self.ev = ev

        def find_match(self, day, home, away):
            return "777"

        def fetch_match_details(self, mid):
            return translate(MATCH, STATS, MOMENTUM, self.ev, LINEUPS, "777", "Chelsea", "Liverpool")

    sync_match(db_conn, "Chelsea", "Liverpool", date(2026, 12, 5), provider=Fake(events))
    assert db_conn.execute("SELECT COUNT(*) FROM match_events WHERE event_type = 'Goal'").fetchone()[0] == 2
    taken_back = {**events, "homeTeam": {**events["homeTeam"], "goals": events["homeTeam"]["goals"][:1]}}
    sync_match(db_conn, "Chelsea", "Liverpool", date(2026, 12, 5), provider=Fake(taken_back))
    assert [r[0] for r in db_conn.execute("SELECT minute FROM match_events WHERE event_type = 'Goal'")] == [17]


def test_pitch_url_from_opta_ids():
    from fpl_agent.providers.premier_league import pitch_url

    info = {"matchInfo": {"id": "abc", "competition": {"id": "comp"}, "tournamentCalendar": {"id": "season"}}}
    assert pitch_url(info) == "https://pub.fotmob.com/prod/news/api/law?matchid=abc&competition=comp&season=season&version=v4w"
    assert pitch_url({"matchInfo": {"id": "abc"}}) is None


def test_momentum_rescaled_home_positive():
    points = parse_momentum(_payload())
    assert [(p.minute, p.value) for p in points] == [(10, 100), (11, -50)]
