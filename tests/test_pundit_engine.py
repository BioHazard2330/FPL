import pytest

from fpl_agent.models import pundit_engine as pe


def _seed(conn):
    conn.execute("INSERT INTO teams (id, code, name, short_name, updated_at) VALUES (1,1,'Alpha','AAA','t0'), (2,2,'Beta','BBB','t0')")
    conn.execute("INSERT INTO element_types (id, singular_name, singular_name_short, plural_name, updated_at) "
                 "VALUES (2,'Defender','DEF','Defenders','t0')")
    for ev in range(1, 7):
        conn.execute("INSERT INTO events (id,name,deadline_time,deadline_time_epoch,finished,is_previous,is_current,is_next,updated_at) "
                     "VALUES (?,?,?,1,1,0,0,0,'t')", (ev, f"GW{ev}", f"2026-08-{ev + 10:02d}T10:00:00Z"))
        conn.execute("INSERT INTO fixtures (id, code, event, kickoff_time, team_h, team_a, team_h_score, team_a_score, "
                     "team_h_difficulty, team_a_difficulty, finished, started, updated_at) VALUES (?,?,?,?,1,2,2,0,3,3,1,1,'t')",
                     (ev, ev, ev, f"2026-08-{ev + 10:02d}T15:00:00Z"))
    for pid, team in ((1, 1), (2, 2), (3, 1)):
        conn.execute("INSERT INTO players (id, code, web_name, team_id, element_type, status, removed, updated_at) "
                     "VALUES (?,?,?,?,2,'a',0,'t0')", (pid, pid, f"P{pid}", team))
        conn.execute("INSERT INTO player_price_history (player_id, value_tenths, valid_from) VALUES (?, 50, 't0')", (pid,))
    for ev in range(1, 7):
        for pid, pts, starts in ((1, 8, 1), (2, 1, 1), (3, 6, 0 if ev == 6 else 1)):
            minutes = 90 if starts else 0
            conn.execute(
                "INSERT INTO player_gw_stats (player_id, event, season, minutes, starts, goals, assists, clean_sheets, goals_conceded, "
                "own_goals, penalties_missed, penalties_saved, yellow_cards, red_cards, saves, bonus, bps, defensive_contribution, "
                "xg, xa, xgc, total_points, fixtures, retrieved_at) VALUES (?,?,'2026-27',?,?,0,0,0,0,0,0,0,0,0,0,0,?,?,?,0,0,?,1,'t')",
                (pid, ev, minutes, starts, pts * 3, pts, 0.2 if pid == 1 else 0.05, pts if starts else 0),
            )
    conn.commit()
    pe._CACHE.clear()


def test_a_starter_in_form_in_a_working_defence_is_a_buy(db_conn):
    _seed(db_conn)
    board = pe.build_board(db_conn)["players"]
    assert board[1]["approved"] and board[1]["label"] in ("Flying", "Good")
    assert not board[2]["approved"]


def test_a_player_who_did_not_start_last_match_is_not_signed(db_conn):
    _seed(db_conn)
    j = pe.judge(db_conn, 3)
    assert not j["playing"] and not j["approved"]


def test_buy_blocks_and_squad_reads(db_conn):
    _seed(db_conn)
    assert pe.buy_blocks(db_conn, [1, 2, 3], []) == {2, 3}
    keep, release = pe.squad_reads(db_conn, [1, 2])
    assert 2 in release and 1 not in release


def test_legacy_transfer_search_only_offers_players_the_pundit_signs(db_conn, monkeypatch):
    from fpl_agent.optimization import transfers

    _seed(db_conn)
    seen = []
    monkeypatch.setattr(transfers, "evaluate_transfer", lambda conn, out, inn, *a, **k: seen.append(inn))
    monkeypatch.setattr(transfers, "get_rule", lambda *a, **k: 3)
    monkeypatch.setattr(transfers, "current_season", lambda conn: "2026-27")
    try:
        transfers.best_transfer_for_player(db_conn, 2, [2], 100, is_hit=False, top_n=0)
    except Exception:
        pass
    assert seen == [1]


def test_value_rule_refuses_a_premium_outplayed_for_less():
    def j(pid, price, score):
        return {"player_id": pid, "name": f"P{pid}", "position": "DEF", "price": price, "score": score,
                "approved": True, "reasons": []}

    players = {1: j(1, 8.1, 55), 2: j(2, 5.1, 87), 3: j(3, 5.8, 86), 4: j(4, 7.0, 60)}
    pe._apply_value_rule(players)
    assert not players[1]["approved"] and players[1]["outplayed_by"] == [2, 3]
    assert players[4]["approved"]
    assert players[2]["approved"] and players[3]["approved"]


def test_value_rule_needs_two_cheaper_rivals():
    players = {
        1: {"player_id": 1, "name": "A", "position": "FWD", "price": 15.7, "score": 67, "approved": True, "reasons": []},
        2: {"player_id": 2, "name": "B", "position": "FWD", "price": 9.5, "score": 78, "approved": True, "reasons": []},
    }
    pe._apply_value_rule(players)
    assert players[1]["approved"]


def test_freeze_stores_the_board_for_the_next_deadline(db_conn):
    import json

    _seed(db_conn)
    db_conn.execute("INSERT INTO events (id,name,deadline_time,deadline_time_epoch,finished,is_previous,is_current,is_next,updated_at) "
                    "VALUES (7,'GW7','2026-08-20T10:00:00Z',1,0,0,0,1,'t')")
    db_conn.commit()
    assert pe.freeze_for_next(db_conn) == 7
    stored = json.loads(db_conn.execute("SELECT value FROM app_meta WHERE key='pundit_board_gw7'").fetchone()[0])
    assert stored["source"] == "deadline" and stored["players"]["1"][1] == 1 and stored["players"]["2"][1] == 0


def test_ledger_scores_signed_against_refused(db_conn):
    import json

    _seed(db_conn)
    frozen = {"events": [1], "source": "deadline", "players": {"1": [80, 1, 1, "Flying"], "2": [20, 0, 1, "Out of it"]}}
    db_conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES ('pundit_board_gw6', ?, 't')", (json.dumps(frozen),))
    for pid, pm, ap in ((1, 4.0, 9), (2, 4.0, 1)):
        db_conn.execute("INSERT INTO prediction_outcomes (player_id, event, season, predicted_median, actual_points, predicted_at, model_version) "
                        "VALUES (?, 6, '2026-27', ?, ?, 't', 'v')", (pid, pm, ap))
    db_conn.commit()
    out = pe.ledger(db_conn)
    week = out["weeks"][0]
    assert week["signed"]["vs_projection"] == 5.0 and week["refused"]["vs_projection"] == -3.0
    assert out["total"]["weeks_signed_ahead"] == 1


@pytest.mark.parametrize("n,expected", [(1, "1st"), (2, "2nd"), (3, "3rd"), (11, "11th"), (12, "12th"), (21, "21st")])
def test_ordinal(n, expected):
    assert pe._ordinal(n) == expected


def test_matches_he_was_listed_out_of_are_not_held_against_him(db_conn, monkeypatch):
    _seed(db_conn)
    db_conn.execute("UPDATE player_gw_stats SET starts = 0, minutes = 0, total_points = 0 WHERE player_id = 1 AND event <= 3")
    db_conn.commit()
    pe._CACHE.clear()
    assert not pe.build_board(db_conn)["players"][1]["approved"]
    monkeypatch.setattr(pe, "_listed_out", lambda conn, events: {1: 3})
    pe._CACHE.clear()
    p = pe.build_board(db_conn)["players"][1]
    assert p["playing"] and "3 missed injured or banned" in p["reasons"][0]
