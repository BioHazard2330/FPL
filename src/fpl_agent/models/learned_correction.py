"""A learned correction to the projection (2026-12-13): gradient-boosted trees fitted on the season's frozen projections
against the points that followed, predicting the miss from what was known at the deadline - the projection's parts and
minutes buckets, the start feed, recent minutes and points, points a 90 and Solio's number. Added at half strength.

Walk-forward over GW10-14 (2,420 player-weeks, trained only on earlier weeks): squared error lower in every week (5.97 to
5.84), Spearman among 2+ projections 0.288 to 0.316, the top 20 a week by the corrected number 4.65 to 5.01 points (ahead in
4 of 5 weeks; positive across depths, learning rates and seeds, but noisy, and about half of it rests on the form features).
So it guards itself: refitted whenever a gameweek settles, and active only while the refit, scored on the latest three
settled weeks with nothing from them in training, lowers squared error in at least two of them and does not pick worse.
xT, VAEP and the like were tested separately and add nothing (CLAUDE.md)."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

SHRINK = 0.5
HOLDOUT_WEEKS = 3
MIN_TRAIN_ROWS = 800
KEY = "learned_correction"
PARTS = ("appearance", "goals", "assists", "bonus", "clean_sheet", "cards", "conceded", "defcon", "saves", "p_zero", "p_partial", "p_full")
FEATURES = ("pred", "floor", "ceil", "xmin", "pos", *(f"c_{k}" for k in PARTS), "start_pct", "l3_min", "l3_pts", "l3_starts", "ppg90",
            "season_min", "solio")
PARAMS = dict(max_depth=3, n_estimators=250, learning_rate=0.03, min_child_weight=25, subsample=0.8, colsample_bytree=0.8, reg_lambda=5.0,
              random_state=0)

_LOCK = threading.Lock()
_MEMO: dict[str, tuple[str, object, dict]] = {}
_DELTA: dict[tuple, float] = {}


def _history(conn: sqlite3.Connection, season: str):
    gw: dict[int, dict[int, tuple]] = {}
    for pid, ev, pts, mins, starts in conn.execute(
            "SELECT player_id, event, total_points, minutes, starts FROM player_gw_stats WHERE season = ?", (season,)):
        gw.setdefault(pid, {})[ev] = (pts or 0, mins or 0, starts or 0)
    return gw


def _form(gw: dict, pid: int, before: int) -> dict:
    hist = [gw.get(pid, {})[e] for e in range(max(1, before - 3), before) if e in gw.get(pid, {})]
    allh = [v for e, v in gw.get(pid, {}).items() if e < before]
    mins = sum(h[1] for h in allh)
    return {"l3_min": sum(h[1] for h in hist), "l3_pts": sum(h[0] for h in hist), "l3_starts": sum(h[2] for h in hist),
            "ppg90": (sum(h[0] for h in allh) / mins * 90) if mins >= 180 else -1.0, "season_min": mins}


def _solio(conn: sqlite3.Connection) -> dict[tuple[int, int], float]:
    out = {}
    try:
        for snap_id, event in conn.execute("SELECT id, gameweek FROM solio_snapshot ORDER BY generated_at"):
            for pid, pts in conn.execute("SELECT player_id, pr_points FROM solio_player_projection WHERE snapshot_id = ?", (snap_id,)):
                if pid is not None and pts is not None:
                    out[(event, pid)] = pts
    except sqlite3.OperationalError:
        pass
    return out


def _start_at(conn: sqlite3.Connection, pid: int, before_iso: str | None) -> float:
    q = "SELECT start_percent FROM player_start_probability_history WHERE player_id = ?"
    args: tuple = (pid,)
    if before_iso:
        q += " AND fetched_at < ?"
        args = (pid, before_iso)
    row = conn.execute(q + " ORDER BY fetched_at DESC LIMIT 1", args).fetchone()
    return float(row[0]) if row else -1.0


def training_rows(conn: sqlite3.Connection, season: str) -> list[dict]:
    pos = dict(conn.execute("SELECT id, element_type FROM players"))
    gw = _history(conn, season)
    solio = _solio(conn)
    rows = []
    for r in conn.execute(
            "SELECT player_id, event, actual_points, predicted_median, predicted_floor, predicted_ceiling, predicted_expected_minutes, "
            "predicted_components, predicted_at FROM prediction_outcomes WHERE season = ? AND actual_points IS NOT NULL "
            "AND predicted_median IS NOT NULL AND predicted_components IS NOT NULL", (season,)):
        comp = json.loads(r[7] or "{}")
        rows.append({"event": r[1], "y": float(r[2]), "pred": r[3], "floor": r[4] or 0.0, "ceil": r[5] or 0.0, "xmin": r[6] or 0.0,
                     "pos": pos.get(r[0], 0), **{f"c_{k}": float(comp.get(k, 0.0)) for k in PARTS},
                     "start_pct": _start_at(conn, r[0], r[8]), **_form(gw, r[0], r[1]), "solio": solio.get((r[1], r[0]), -1.0)})
    return rows


def _matrix(rows: list[dict]):
    import numpy as np

    return np.array([[r[f] for f in FEATURES] for r in rows], float)


def fit(conn: sqlite3.Connection, season: str) -> tuple[object | None, dict]:
    """The model and its verdict. Inactive (model None) unless it wins on the held-out weeks."""
    import numpy as np
    import xgboost as xgb

    rows = training_rows(conn, season)
    weeks = sorted({r["event"] for r in rows if sum(1 for x in rows if x["event"] == r["event"]) >= 200})
    if len(weeks) < HOLDOUT_WEEKS + 2:
        return None, {"active": False, "reason": "too few settled weeks", "weeks": weeks}
    held = weeks[-HOLDOUT_WEEKS:]
    mse_wins, top_gain = 0, []
    for w in held:
        tr = [r for r in rows if r["event"] < w]
        te = [r for r in rows if r["event"] == w]
        if len(tr) < MIN_TRAIN_ROWS:
            return None, {"active": False, "reason": "too little training data", "weeks": weeks}
        y_tr = np.array([r["y"] - r["pred"] for r in tr])
        model = xgb.XGBRegressor(**PARAMS).fit(_matrix(tr), y_tr)
        pred = np.array([r["pred"] for r in te]); y = np.array([r["y"] for r in te])
        corrected = pred + SHRINK * model.predict(_matrix(te))
        mse_wins += int(np.mean((corrected - y) ** 2) < np.mean((pred - y) ** 2))
        top_gain.append(float(y[np.argsort(-corrected)[:20]].mean() - y[np.argsort(-pred)[:20]].mean()))
    active = mse_wins >= 2 and float(np.mean(top_gain)) >= 0
    verdict = {"active": active, "held_out_weeks": held, "mse_wins": mse_wins, "top20_gain": round(float(np.mean(top_gain)), 3),
               "rows": len(rows), "fitted_at": datetime.now(timezone.utc).isoformat()}
    if not active:
        return None, verdict
    model = xgb.XGBRegressor(**PARAMS).fit(_matrix(rows), np.array([r["y"] - r["pred"] for r in rows]))
    return model, verdict


_SIG: dict[str, tuple[float, str]] = {}


def _signature(conn: sqlite3.Connection) -> str:
    """Settled-outcome signature, re-read at most every 30 seconds (it was a third of each call's cost)."""
    import time

    from fpl_agent.models.track_record import signature

    key = str(conn.execute("PRAGMA database_list").fetchone()[2])
    hit = _SIG.get(key)
    if hit and time.monotonic() - hit[0] < 30:
        return hit[1]
    sig = signature(conn)
    _SIG[key] = (time.monotonic(), sig)
    return sig


def tag(conn: sqlite3.Connection) -> str:
    """Part of the plan's calibration id: a refit that turns the correction on or off, or changes it, rebuilds the plan."""
    try:
        _, verdict = state(conn)
    except Exception:
        return ""
    return f"lc={verdict.get('fitted_at', '')[:16]}" if verdict.get("active") else ""


def state(conn: sqlite3.Connection) -> tuple[object | None, dict]:
    """The fitted model (None when inactive) and its verdict; refitted when a gameweek settles, kept in app_meta."""
    sig = _signature(conn)
    key = str(conn.execute("PRAGMA database_list").fetchone()[2])
    with _LOCK:
        hit = _MEMO.get(key)
        if hit and hit[0] == sig:
            return hit[1], hit[2]
    model, verdict = None, None
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (KEY,)).fetchone()
    if row:
        try:
            stored = json.loads(row[0])
            if stored.get("signature") == sig:
                verdict = stored["verdict"]
                if verdict.get("active") and stored.get("booster"):
                    import xgboost as xgb

                    model = xgb.XGBRegressor()
                    booster = xgb.Booster()
                    booster.load_model(bytearray(stored["booster"].encode("latin-1")))
                    model._Booster = booster
        except (ValueError, KeyError):
            verdict = None
    if verdict is None:
        try:
            from fpl_agent.models.rules import current_season

            model, verdict = fit(conn, current_season(conn))
        except Exception as exc:
            model, verdict = None, {"active": False, "reason": f"fit failed: {type(exc).__name__}"}
        booster = model.get_booster().save_raw("json").decode("latin-1") if model is not None else None
        try:
            conn.execute("INSERT INTO app_meta (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                         "value = excluded.value, updated_at = excluded.updated_at",
                         (KEY, json.dumps({"signature": sig, "verdict": verdict, "booster": booster}), datetime.now(timezone.utc).isoformat()))
            conn.commit()
        except sqlite3.Error:
            pass
    with _LOCK:
        _MEMO[key] = (sig, model, verdict)
        _DELTA.clear()
    return model, verdict


def delta(conn: sqlite3.Connection, player_id: int, event: int) -> float:
    """Points to add to a player's projection for `event` (0 while the correction is inactive)."""
    model, _ = state(conn)
    if model is None:
        return 0.0
    # The miss it corrects belongs to the player (minutes, rotation, use), not the fixture: computed once, for the next
    # gameweek, and reused across the horizon (a per-week read doubled the plan rebuild, 3.5 to 8 minutes).
    nxt = conn.execute("SELECT MIN(id) FROM events WHERE finished = 0").fetchone()[0]
    event = nxt if nxt is not None and event >= nxt else event
    key = (str(conn.execute("PRAGMA database_list").fetchone()[2]), player_id, event)
    with _LOCK:
        if key in _DELTA:
            return _DELTA[key]
    value = 0.0
    try:
        value = SHRINK * float(model.predict(_matrix([features_now(conn, player_id, event)]))[0])
    except Exception:
        value = 0.0
    with _LOCK:
        _DELTA[key] = value
    return value


def features_now(conn: sqlite3.Connection, player_id: int, event: int) -> dict:
    from dataclasses import asdict

    from fpl_agent.models.expected_points import _player_match_rates, expected_points
    from fpl_agent.models.rules import current_season

    ep = expected_points(conn, player_id, n_gw=1, from_event=event)
    comp = asdict(ep.components) if getattr(ep, "components", None) is not None else {}
    try:
        probs = _player_match_rates(conn, player_id)["minutes_probs"]
        comp.update(p_zero=probs.p_zero, p_partial=probs.p_partial, p_full=probs.p_full)
    except Exception:
        pass
    season = current_season(conn)
    nxt = conn.execute("SELECT MIN(id) FROM events WHERE finished = 0").fetchone()[0] or event
    gw = {player_id: {r[0]: (r[1] or 0, r[2] or 0, r[3] or 0) for r in conn.execute(
        "SELECT event, total_points, minutes, starts FROM player_gw_stats WHERE season = ? AND player_id = ?", (season, player_id))}}
    solio = conn.execute(
        "SELECT p.pr_points FROM solio_player_projection p JOIN solio_snapshot s ON s.id = p.snapshot_id WHERE s.gameweek = ? "
        "AND p.player_id = ? ORDER BY s.generated_at DESC LIMIT 1", (event, player_id)).fetchone()
    pos = conn.execute("SELECT element_type FROM players WHERE id = ?", (player_id,)).fetchone()
    return {"pred": ep.median, "floor": ep.floor, "ceil": ep.ceiling, "xmin": ep.expected_minutes, "pos": pos[0] if pos else 0,
            **{f"c_{k}": float(comp.get(k, 0.0)) for k in PARTS}, "start_pct": _start_at(conn, player_id, None),
            **_form(gw, player_id, min(nxt, event)), "solio": float(solio[0]) if solio and solio[0] is not None else -1.0}
