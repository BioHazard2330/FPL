from fpl_agent.models.live_bonus import LiveBonusRow
from fpl_agent.monitoring.api import bonusrace_payload as br


def _seed(conn):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Alpha','AAA','t0'), (2,2,'Beta','BBB','t0')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) VALUES (2,'Defender','DEF','Defenders','t0')")
    conn.execute("INSERT INTO events (id,name,deadline_time,deadline_time_epoch,finished,is_previous,is_current,is_next,updated_at) "
                 "VALUES (14,'GW14','2026-12-05T11:00:00Z',1,0,0,1,0,'t')")
    for pid in (1, 2, 3, 4):
        conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, removed, updated_at) VALUES (?,?,?,1,2,'a',0,'t0')",
                     (pid, pid, f"P{pid}"))
    conn.execute("INSERT INTO fixtures (id, code, event, kickoff_time, team_h, team_a, team_h_score, team_a_score, "
                 "team_h_difficulty, team_a_difficulty, finished, started, updated_at) VALUES (9,9,14,'2026-12-05T15:00:00Z',1,2,1,0,3,3,0,1,'t')")
    for pid, slot in ((1, 3), (4, 13)):
        conn.execute("INSERT INTO my_team_picks (entry_id, event, player_id, squad_slot, multiplier, is_captain, is_vice_captain, retrieved_at) "
                     "VALUES (7, 14, ?, ?, 1, 0, 0, 't')", (pid, slot))
    conn.commit()


def _row(pid, bps, prov, dc=0, thr=None, pos="DEF"):
    return LiveBonusRow(player_id=pid, web_name=f"P{pid}", fixture_id=9, bps=bps, provisional_bonus=prov, confirmed_bonus=None,
                        minutes=70, goals_scored=0, assists=0, position=pos, defensive_contribution=dc, defcon_threshold=thr,
                        defcon_reached=bool(thr and dc >= thr))


def test_players_view_has_rank_gap_and_defcon(db_conn, monkeypatch):
    _seed(db_conn)
    rows = [_row(2, 30, 3), _row(1, 25, 2, dc=9, thr=10), _row(3, 20, 1), _row(4, 15, 0, pos="MID")]
    monkeypatch.setattr("fpl_agent.monitoring.dashboard.context.maybe_fetch_live_payload", lambda conn: {"ok": 1})
    monkeypatch.setattr("fpl_agent.models.live_bonus.compute_live_bonus", lambda conn, payload: rows)
    out = br._build(db_conn)
    me = out["players"]["1"]
    assert me["rank"] == 2 and me["bonus"] == 2 and me["to_next"] == 6 and me["lead"] == 5
    assert me["dc"] == 9 and me["dc_threshold"] == 10 and not me["dc_reached"]
    bench = out["players"]["4"]
    assert bench["rank"] == 4 and bench["bonus"] == 0 and bench["to_bonus"] == 6
