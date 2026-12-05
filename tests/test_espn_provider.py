from fpl_agent.models.match_intelligence import (
    HALFTIME, LIVE, parse_match, parse_match_events, parse_player_states, parse_team_states,
)
from fpl_agent.providers.espn import translate


def _athlete(aid, name):
    return {"athlete": {"id": aid, "displayName": name}}


def _summary(status_name="STATUS_IN_PROGRESS", clock="62'", state="in"):
    return {
        "header": {"competitions": [{
            "date": "2026-12-05T12:30Z",
            "status": {"displayClock": clock, "type": {"name": status_name, "state": state, "completed": False}},
            "competitors": [
                {"id": "363", "homeAway": "home", "score": "1", "team": {"displayName": "Chelsea"}},
                {"id": "364", "homeAway": "away", "score": "0", "team": {"displayName": "Liverpool"}},
            ],
        }]},
        "keyEvents": [
            {"id": "1", "type": {"text": "Goal - Header"}, "clock": {"displayValue": "17'"}, "team": {"id": "363"},
             "participants": [_athlete("10", "Moises Caicedo"), _athlete("11", "Pedro Neto")]},
            {"id": "2", "type": {"text": "Yellow Card"}, "clock": {"displayValue": "33'"}, "team": {"id": "364"},
             "participants": [_athlete("20", "Alexis Mac Allister")]},
            {"id": "3", "type": {"text": "Substitution"}, "clock": {"displayValue": "55'"}, "team": {"id": "363"},
             "participants": [_athlete("12", "Liam Delap"), _athlete("11", "Pedro Neto")]},
        ],
        "rosters": [
            {"homeAway": "home", "team": {"id": "363"}, "formation": "4-2-3-1", "roster": [
                {"starter": True, "athlete": {"id": "10", "displayName": "Moises Caicedo"},
                 "stats": [{"name": "totalGoals", "value": 1}, {"name": "totalShots", "value": 2}]},
                {"starter": True, "subbedOut": True, "athlete": {"id": "11", "displayName": "Pedro Neto"},
                 "stats": [{"name": "goalAssists", "value": 1}]},
                {"starter": False, "subbedIn": True, "athlete": {"id": "12", "displayName": "Liam Delap"}, "stats": []},
                {"starter": False, "athlete": {"id": "13", "displayName": "Unused Sub"}, "stats": []},
            ]},
            {"homeAway": "away", "team": {"id": "364"}, "formation": "4-3-3", "roster": [
                {"starter": True, "athlete": {"id": "20", "displayName": "Alexis Mac Allister"}, "stats": []},
            ]},
        ],
        "boxscore": {"teams": [
            {"homeAway": "home", "team": {"id": "363"}, "statistics": [
                {"name": "possessionPct", "displayValue": "51.6"}, {"name": "totalShots", "displayValue": "13"},
                {"name": "shotsOnTarget", "displayValue": "3"}, {"name": "accuratePasses", "displayValue": "168"},
                {"name": "totalPasses", "displayValue": "206"}]},
            {"homeAway": "away", "team": {"id": "364"}, "statistics": [
                {"name": "possessionPct", "displayValue": "48.4"}, {"name": "totalShots", "displayValue": "6"},
                {"name": "shotsOnTarget", "displayValue": "1"}, {"name": "accuratePasses", "displayValue": "157"},
                {"name": "totalPasses", "displayValue": "198"}]},
        ]},
    }


def test_status_score_and_minute():
    m = parse_match(translate(_summary(), "5795548", "Chelsea", "Liverpool"))
    assert (m.fotmob_match_id, m.status, m.home_score, m.away_score, m.live_minute) == ("5795548", LIVE, 1, 0, "62’")
    assert m.home_team_name == "Chelsea" and m.lineup_type == "standard"


def test_halftime_is_read():
    m = parse_match(translate(_summary("STATUS_HALFTIME", "45'+5'"), "1", "Chelsea", "Liverpool"))
    assert m.status == HALFTIME and m.live_minute == "HT"


def test_goal_with_assist_card_and_no_invented_shots():
    events = parse_match_events(translate(_summary(), "1", "Chelsea", "Liverpool"))
    kinds = [(e.event_type, e.minute, e.is_home) for e in events]
    assert ("Goal", 17, True) in kinds and ("Card", 33, False) in kinds
    goal = next(e for e in events if e.event_type == "Goal")
    assert goal.fotmob_player_id == "espn:10" and goal.extra["assist_player_fotmob_id"] == "espn:11"
    assert not any(e.event_type == "Shot" for e in events)


def test_lineups_minutes_and_substitutions():
    states = {s.name_raw: s for s in parse_player_states(translate(_summary(), "1", "Chelsea", "Liverpool"))}
    assert states["Moises Caicedo"].started and states["Moises Caicedo"].minutes == 62 and states["Moises Caicedo"].goals == 1
    assert states["Pedro Neto"].substituted_off_minute == 55 and states["Pedro Neto"].minutes == 55
    assert states["Liam Delap"].substituted_on_minute == 55 and states["Liam Delap"].minutes == 7
    assert states["Unused Sub"].minutes == 0 and not states["Unused Sub"].started


def test_team_stats():
    home, away = parse_team_states(translate(_summary(), "1", "Chelsea", "Liverpool"))
    assert home.formation == "4-2-3-1" and home.possession_pct == 51.6 and home.shots == 13 and home.shots_on_target == 3
    assert home.accurate_passes == 168 and away.shots == 6 and home.xg is None
