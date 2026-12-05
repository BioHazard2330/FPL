"""Stand-in feeds while FotMob refuses (2026-12-05): role rates, minutes-only workload, referee."""
import json
from datetime import date

from fpl_agent.models import roles
from fpl_agent.providers import premier_league as pl


def test_role_rates_ignore_matches_without_the_stat(monkeypatch):
    full = {"match_id": 1, "player_id": 7, "started": 1, "role": "CB", "y": 0.4,
            "stats": {"minutes_played": 90, "clearances": 6, "interceptions": 2, "matchstats.headers.tackles": 3, "chances_created": 1}}
    thin = {"match_id": 2, "player_id": 7, "started": 1, "role": "CB", "y": 0.4, "stats": {"minutes_played": 90, "goals": 0}}
    monkeypatch.setattr(roles, "stats_for", lambda conn, player_ids=None, team_id=None: [full, thin])
    monkeypatch.setattr(roles, "_positions", lambda conn: {7: "DEF"})
    out = roles.player_roles(None, [7])[7]
    assert out["per90"]["cbit"] == 11.0  # over the one match that carries it, not halved by the thin one
    assert out["defcon"] == {"hits": 1, "matches": 1}
    assert out["minutes"] == 180 and out["roles"] == {"CB": 2}


def test_referee_from_officials(monkeypatch, db_conn):
    class Prov:
        def __init__(self, conn):
            self._events = {}

        def find_match(self, day, home, away):
            self._events["x"] = ("99", home, away, day)
            return "x"

    monkeypatch.setattr(pl, "PremierLeagueProvider", Prov)
    monkeypatch.setattr(pl, "_get", lambda path: {"matchOfficials": [
        {"official": {"name": "Adrian Holmes"}, "type": "Assistant Referee#1"},
        {"official": {"name": "Simon Hooper"}, "type": "Referee"}]})
    assert pl.referee_for(db_conn, date(2026, 12, 5), "Chelsea", "Liverpool") == "Simon Hooper"


def test_workload_minutes_only_from_a_stand_in_match(db_conn):
    from fpl_agent.ingestion.workload import _minutes_only

    db_conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Alpha','AAA','t0'), (2,2,'Beta','BBB','t0')")
    db_conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (2,'Defender','DEF','Defenders','t0')")
    db_conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, removed, updated_at) VALUES (7,7,'P7',1,2,'a',0,'t0')")
    cols = {r[1]: r for r in db_conn.execute("PRAGMA table_info(match_intelligence)")}
    values = {"id": 5, "fotmob_match_id": "123", "status": "FULL_TIME", "home_team_id": 1, "away_team_id": 2, "home_score": 1,
              "away_score": 0, "kickoff_utc": "2026-12-05T12:30:00Z", "retrieved_at": "t", "source": "premierleague"}
    for c, r in cols.items():
        if c not in values and r[3] and r[4] is None:
            values[c] = "x" if "TEXT" in (r[2] or "").upper() else 0
    db_conn.execute(f"INSERT INTO match_intelligence ({','.join(values)}) VALUES ({','.join('?' * len(values))})", list(values.values()))
    pcols = {r[1]: r for r in db_conn.execute("PRAGMA table_info(player_match_state)")}
    pv = {"match_id": 5, "player_id": 7, "fotmob_player_id": "pl:1", "team_id": 1, "started": 1, "minutes": 88, "source": "premierleague",
          "retrieved_at": "t", "confidence": "medium"}
    for c, r in pcols.items():
        if c not in pv and c != "id" and r[3] and r[4] is None:
            pv[c] = "x" if "TEXT" in (r[2] or "").upper() else 0
    db_conn.execute(f"INSERT INTO player_match_state ({','.join(pv)}) VALUES ({','.join('?' * len(pv))})", list(pv.values()))
    assert _minutes_only(db_conn, "123", "Premier League", "2026-12-05T12:30:00Z", "t") == 1
    row = db_conn.execute("SELECT minutes, distance_m, top_speed FROM player_physical WHERE fotmob_match_id = '123'").fetchone()
    assert tuple(row) == (88, None, None)
