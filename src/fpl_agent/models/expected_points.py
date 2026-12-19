"""Calibrated expected-points model (Pillar 0, spec 2026-08-15-market-
rivaling-architecture-design.md). Replaces preseason-prior-v1's linear
heuristics component by component:

- Appearance points: real 0/1/2 step function driven by an empirical
  minutes-bucket distribution (models/minutes_distribution.py), not a
  linear proxy on a single expected-minutes number.
- Goals/assists: shrinkage-regressed per-90 rates from shot-level Understat
  data (models/player_regression.py), not last-season xG scaled by current
  minutes fraction. Goals are further scaled by the player's share of a
  fixture-level team-goals estimate that blends a fitted Dixon-Coles model
  with devigged bookmaker odds (models/team_strength_dc.py, models/blend.py)
  - when no odds exist for a fixture (common for future fixtures; the odds
    source is mainly historical/closing lines, not a live pre-match feed),
    the blend degrades gracefully to Dixon-Coles-only rather than crashing.
  player_share_of_team_xg returns an ACCUMULATED volume ratio (season xG over
  team season xG), which already embeds the player's own historical minutes
  fraction. It is therefore divided by that historical fraction here to
  recover a per-90-equivalent share before this fixture's minutes fraction is
  applied - otherwise minutes would be discounted twice, which under-projects
  rotation-risk players by exactly their historical minutes fraction.
  Assists (2026-09-13, "make the optimizer smarter" pass) now get the
  IDENTICAL real treatment - player_share_of_team_assists (an xA-based
  share, the assists counterpart to player_share_of_team_xg) times the
  SAME fixture-level team-goals estimate times real_assisted_goal_rate
  (the empirical fraction of a team's real goals that carry a credited
  assist at all - penalties/own-goals/solo efforts don't) - closing a
  real, disclosed asymmetry where assists previously used a flat personal
  xA rate blind to fixture difficulty, unlike goals.
- Clean-sheet and goals-conceded-band probabilities: read directly off the
  blended Poisson distribution, not a linear heuristic on fixture difficulty.
- Bonus: shrinkage-regressed per-90 rate (models/bonus_regression.py), same
  empirical-Bayes treatment as goals/assists/cards but over player_season_history
  (season TOTALS) rather than per-match Understat rows - no source this project
  has carries bonus/BPS at match granularity (BPS is FPL-proprietary; Understat
  doesn't have it). Still not a real BPS event model and still excluded from
  core_expected_points()/the walk-forward backtest (Understat's "actual" side
  has no bonus field to compare against - adding one to the predicted side only
  would corrupt that metric), but no longer a naive unshrunk single-season
  carryover with zero positional prior.
- Cards: historical per-90 yellow-card rate (shrinkage-regressed the same
  way as goals/assists, models/player_regression.py), applied flat across
  positions per FPL's own scoring rule. Red cards aren't separately modelled
  (rare enough, and already partially reflected via reduced minutes) - a
  known, documented scope limit, not a silent gap.
- Goals-conceded penalty (DEF/GKP, -1 per 2 conceded): read off the blended
  team defence Poisson distribution via models/blend.py's
  goals_conceded_band_probability, replacing v1's "not modelled at all".
- Floor/ceiling bands: unchanged multiplicative bands around the new
  (calibrated) median - the spec's Pillar 0 scope didn't require rebuilding
  these, only the components feeding the median.

Three interface notes, all deliberate:

- expected_points()'s `n_gw` keeps v1's semantics: it still returns a
  single-match estimate, but the fixture-level goals inputs are AVERAGED
  across the player's next `n_gw` unfinished fixtures rather than read off
  the very next one only. v1 did the same thing with fixture difficulty.
  This is what lets optimization/chips.py tell a wildcard (n_gw=5) apart
  from a free hit (n_gw=1). Use expected_points_window() for genuine
  multi-gameweek totals.
- Every number here is still a per-match estimate. Nothing in this module
  multiplies by fixture count except expected_points_window().
- expected_points()/expected_points_window() have locked public signatures
  and always run in "live" mode (all available data). Code that needs an
  as-of-a-past-date estimate - the walk-forward backtest harness - calls
  core_expected_points(conn, player_id, as_of_date=..., season=...), which
  takes the same player-layer components (appearance/goals/assists/cards) and
  omits the team blend (clean sheet / goals conceded) the harness doesn't
  reconstruct per historical match anyway. That path is leakage-free for the
  rates and for the empirical minutes distribution, but NOT on the
  minutes fallback path, which inherits expected_minutes()'s live-data reads;
  the returned `minutes_source` flags which path ran. See
  core_expected_points()'s own docstring - it states the boundary exactly.
"""

import math
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np

from fpl_agent.ingestion.cross_league_source import get_cross_league_prior
from fpl_agent.ingestion.market_identity import get_or_create_market_team
from fpl_agent.models.blend import (
    blend_fixture_goals,
    clean_sheet_probability,
    goals_conceded_band_probability,
    market_implied_fixture_goals,
)
from fpl_agent.models.bonus_regression import expected_bonus_per90
from fpl_agent.models.defensive_contribution import defcon_points_probability, expected_defcon_actions_per90
from fpl_agent.models.projection_memo import memoised_in_scope
from fpl_agent.models.saves import expected_saves
from fpl_agent.models.expected_minutes import expected_minutes
from fpl_agent.models.fixtures import _reference_event
from fpl_agent.models.minutes_distribution import (
    MinutesBucketProbabilities,
    apply_start_probability,
    expected_appearance_points,
    minutes_bucket_probabilities,
)
from fpl_agent.models.odds_devig import devig_match_odds, devig_totals_odds
from fpl_agent.models.player_regression import (
    PRIOR_STRENGTH_MATCHES,
    live_season_shrunk_rate,
    player_share_of_team_assists,
    player_share_of_team_xg,
    player_shrunk_rates,
    fpl_assisted_goal_rate,
    fpl_assist_position_factors,
    real_assisted_goal_rate,
    season_shrunk_rate,
    shrink_rate,
)
from fpl_agent.models.promoted_team_calibration import augment_model_with_promoted_teams
from fpl_agent.models.rules import current_season, get_rule
from fpl_agent.models.scenario_sampling import bonus_fixture_factor, sample_fixture_scorelines, sample_player_trial_points
from fpl_agent.models.squad_churn import prior_season, team_churn_ratio
from fpl_agent.models.team_strength_dc import expected_goals as dc_expected_goals
from fpl_agent.models.team_strength_dc import fit_dixon_coles, load_matches_for_fitting

MODEL_VERSION = "calibrated-v3"
# Bumped when a projection input changes without a new model version, so stored plans are rebuilt (week_plan.calibration_id).
PROJECTION_REVISION = "start-blend-0.8"

_CEILING_GOAL_UPSIDE = 4.0
_ROTATION_DAMPING_PER_EXTRA_MATCH = 0.9
_LEAGUE_AVERAGE_GOALS = 1.3  # used when there isn't enough history to fit Dixon-Coles yet
_MIN_MATCHES_TO_FIT_DC = 10
# Never discount more than this fraction of the fitted Dixon-Coles signal
# toward flat league-average, even for total squad turnover - an
# uncalibrated heuristic ceiling (see docs/superpowers/specs/2026-08-20-
# preseason-calibration-design.md), not fit to real data. A team with heavy
# squad churn still has real fixture context worth more than zero signal.
_CHURN_SHRINK_CAP = 0.4

# Real, disclosed, uncalibrated single-match override (2026-09-12, direct
# user complaint: bought Foden in, Maresca benched him, "this type of
# intelligence, gamble... the human side of fpl" was completely absent).
# Root cause: expected_minutes()/expected_points() have no per-fixture
# concept of a real CONFIRMED_BENCHED teamsheet at all, and the qualitative
# ROLE/MINUTES adjustment elsewhere in this file only fires on a real 2+
# occurrence PERSISTENT_TREND - so a single, genuinely high-confidence,
# NON-predicted confirmed lineup (models/lineup_state.py - a real official
# teamsheet, never a FotMob "predicted" guess) moved nothing until a second
# benching happened. There's no principled reason to wait: a real confirmed
# teamsheet for THIS match is stronger, more current evidence than a
# season-long average about the one match it actually covers.
# Discount-only by construction (see _confirmed_bench_probs below - an
# elementwise min against the player's own empirical distribution, so a
# player who was already this pessimistic is genuinely unaffected) and
# bounded to a small non-zero substitute-cameo possibility rather than a
# hard zero (a benched player can still be brought on). Not backtest-
# calibrated - no historical CONFIRMED_BENCHED-vs-actual-minutes dataset
# exists yet to fit against - a documented approximation, same honesty
# posture as _NEW_SIGNING_MINUTES_DISCOUNT in models/expected_minutes.py.
_CONFIRMED_BENCHED_FULL_CAP = 0.03
_CONFIRMED_BENCHED_PARTIAL_CAP = 0.12
# Real official teamsheets don't exist until close to kickoff (lineup_
# state.py's own docstring) - querying resolve_lineup_state for a fixture
# days/weeks out can never return CONFIRMED_BENCHED, only a real, wasted
# DB round-trip repeated per player per fixture across the strategic-plan
# beam search's own large candidate pool. Skipping the check outside this
# window is a pure performance guard, not a behavior change.
_CONFIRMED_LINEUP_LOOKAHEAD_HOURS = 48


def _confirmed_bench_probs(
    conn: sqlite3.Connection, player_id: int, fixture_row, probs: MinutesBucketProbabilities,
) -> MinutesBucketProbabilities:
    """Returns `probs` unchanged unless a real, non-predicted confirmed
    lineup (lineup_state.py) says this player is CONFIRMED_BENCHED for this
    fixture's own event specifically - never fires for a merely predicted
    lineup, and never raises a fraction the player's own empirical read
    already had lower. See the module-level comment above this function for
    the full real-world case this closes."""
    event = fixture_row["event"] if fixture_row is not None else None
    if event is None:
        return probs
    kickoff = fixture_row["kickoff_time"] if "kickoff_time" in fixture_row.keys() else None
    if kickoff:
        try:
            kickoff_dt = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
            hours_away = (kickoff_dt - datetime.now(timezone.utc)).total_seconds() / 3600
            if hours_away > _CONFIRMED_LINEUP_LOOKAHEAD_HOURS:
                return probs
        except ValueError:
            pass

    from fpl_agent.models.lineup_state import resolve_lineup_state

    try:
        fixture_id = fixture_row["id"] if "id" in fixture_row.keys() else None
        lineup = resolve_lineup_state(conn, player_id, event, fixture_id)
    except Exception:
        return probs
    if lineup.state == "CONFIRMED_NOT_IN_SQUAD":
        return MinutesBucketProbabilities(1.0, 0.0, 0.0, "confirmed_not_in_squad")
    if lineup.state != "CONFIRMED_BENCHED":
        return probs
    full = min(probs.p_full, _CONFIRMED_BENCHED_FULL_CAP)
    partial = min(probs.p_partial, _CONFIRMED_BENCHED_PARTIAL_CAP)
    zero = max(0.0, 1.0 - full - partial)
    return MinutesBucketProbabilities(zero, partial, full, "confirmed_benched_override")


# A predicted start percentage describes the next match. Each gameweek further
# out keeps this fraction of the discount - a one-week rotation call is not
# evidence about the whole horizon.
_START_PERCENT_DECAY_PER_EVENT = 0.5


def _returning_probs(
    conn: sqlite3.Connection, player_id: int, fixture_row, healthy: MinutesBucketProbabilities,
) -> MinutesBucketProbabilities | None:
    """An injured or suspended player's minutes for one fixture: his fit distribution scaled by the chance he is back by
    that kickoff (`models/return_forecast.py`). None when nothing can be said, which leaves the flat discount in place."""
    from datetime import datetime, timezone

    from fpl_agent.models.return_forecast import return_forecast

    kickoff = fixture_row["kickoff_time"] if fixture_row is not None and "kickoff_time" in fixture_row.keys() else None
    if not kickoff:
        return None
    try:
        when = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
    except ValueError:
        return None
    forecast = return_forecast(conn, player_id, when, datetime.now(timezone.utc))
    if forecast is None:
        return None
    partial = healthy.p_partial * forecast.probability
    full = healthy.p_full * forecast.probability
    return MinutesBucketProbabilities(max(0.0, 1.0 - partial - full), partial, full, f"return_forecast_{forecast.basis}")


# A regular flagged doubtful (50% or 75%) before a deadline played 60+ minutes 0.44x as often as fit regulars that gameweek
# (44 cases) and 0.65x over the three after (72 cases, 2026-27 GW4-8): the flag's discount applies in full to the next
# gameweek and eases to this for the ones after, rather than holding for the whole horizon.
DOUBTFUL_LATER_FACTOR = 0.65


def _doubtful_later_probs(
    flagged: MinutesBucketProbabilities, healthy: MinutesBucketProbabilities,
) -> MinutesBucketProbabilities | None:
    if healthy.p_full + healthy.p_partial <= 0:
        return None
    factor = max(DOUBTFUL_LATER_FACTOR, (flagged.p_full + flagged.p_partial) / (healthy.p_full + healthy.p_partial))
    partial, full = healthy.p_partial * factor, healthy.p_full * factor
    return MinutesBucketProbabilities(max(0.0, 1.0 - partial - full), partial, full, "doubtful_later")


def _fixture_minutes_probs(
    conn: sqlite3.Connection, player_id: int, fixture_row, probs: MinutesBucketProbabilities, first_event: int | None,
    healthy: MinutesBucketProbabilities | None = None, yellow90: float | None = None,
    later: MinutesBucketProbabilities | None = None,
) -> MinutesBucketProbabilities:
    """Per-fixture minutes distribution: a real confirmed bench wins outright,
    otherwise the player's own record is discounted by the predicted start
    percentage, decaying with distance from the next gameweek. An injured or
    suspended player (`healthy` given) is scaled by the chance he is back for
    this fixture instead of staying at zero for the whole window; the start
    percentage is not applied on top, since it already prices the injury.
    Then the chance of serving a yellow-card ban in this fixture
    (`models/suspension_risk.py`) moves that share of his minutes to zero."""
    returning = _returning_probs(conn, player_id, fixture_row, healthy) if healthy is not None else None
    base = returning if returning is not None else probs
    confirmed = _confirmed_bench_probs(conn, player_id, fixture_row, base)
    if confirmed is not base or fixture_row is None:
        return confirmed
    if returning is not None:
        return _after_yellow_bans(conn, player_id, fixture_row, returning, probs, yellow90)
    event = fixture_row["event"]
    if event is None or first_event is None:
        return probs
    if later is not None and event > first_event:
        probs = later
    weight = _START_PERCENT_DECAY_PER_EVENT ** max(event - first_event, 0)
    result = apply_start_probability(conn, player_id, probs, weight)
    if event == first_event:
        result = _after_last_sheet(conn, player_id, fixture_row, probs, result)
    return _after_yellow_bans(conn, player_id, fixture_row, result, probs, yellow90)


def _after_yellow_bans(
    conn: sqlite3.Connection, player_id: int, fixture_row, result: MinutesBucketProbabilities,
    probs: MinutesBucketProbabilities, yellow90: float | None,
) -> MinutesBucketProbabilities:
    from fpl_agent.models.suspension_risk import suspension_probability

    banned = suspension_probability(
        conn, player_id, fixture_row["id"] if "id" in fixture_row.keys() else None, yellow90,
        probs.p_partial / 3 + probs.p_full,
    )
    if banned <= 0:
        return result
    keep = 1 - banned
    partial, full = result.p_partial * keep, result.p_full * keep
    return MinutesBucketProbabilities(max(0.0, 1.0 - partial - full), partial, full, f"{result.source}+yellow_ban")


def _left_out_for_a_ban(conn: sqlite3.Connection, player_id: int, kickoff: str) -> bool:
    """Missed that match through suspension and is available now: the ban is served, so the omission says nothing about
    his place (2026-12-05: Bogle, banned for GW13, was projected 15% to miss GW14 and benched by the plan)."""
    row = conn.execute(
        "SELECT 1 FROM match_unavailable u JOIN match_intelligence mi ON mi.id = u.match_id "
        "JOIN players p ON p.id = u.player_id "
        "WHERE u.player_id = ? AND mi.kickoff_utc = ? AND LOWER(COALESCE(u.kind, '')) LIKE '%suspen%' AND p.status = 'a'",
        (player_id, kickoff),
    ).fetchone()
    return row is not None


def _after_last_sheet(
    conn: sqlite3.Connection, player_id: int, fixture_row, probs: MinutesBucketProbabilities,
    result: MinutesBucketProbabilities,
) -> MinutesBucketProbabilities:
    """A regular left out of the matchday squad last match is less likely to play 60 minutes next (models/sheet_study.py,
    measured: 25% realised against a model 64%, 16 cases). A bench seat is not capped: once the start percentage is blended
    in, players who were on the bench last match are already predicted at 30% against 32% realised (74 cases, 2026-10-27),
    and the cap made them worse. Discount-only; the lower chance of 60+ minutes is kept."""
    from datetime import datetime, timedelta

    from fpl_agent.models.matchday_status import NOT_IN_SQUAD, latest_sheet_roles
    from fpl_agent.models.sheet_study import SHEET_FACTOR

    last = latest_sheet_roles(conn).get(player_id)
    if last is None or last[0] != NOT_IN_SQUAD:
        return result
    kickoff = fixture_row["kickoff_time"] if "kickoff_time" in fixture_row.keys() else None
    if not kickoff:
        return result
    try:
        gap = datetime.fromisoformat(kickoff.replace("Z", "+00:00")) - datetime.fromisoformat(last[1].replace("Z", "+00:00"))
    except ValueError:
        return result
    if gap > timedelta(days=10) or gap < timedelta(0):
        return result
    if _left_out_for_a_ban(conn, player_id, last[1]):
        return result
    capped_full = min(result.p_full, probs.p_full * SHEET_FACTOR)
    if capped_full >= result.p_full:
        return result
    return MinutesBucketProbabilities(
        max(0.0, 1.0 - result.p_partial - capped_full), result.p_partial, capped_full, "after_last_sheet",
    )


# Real, disclosed weight (2026-09-13, "make the optimizer smarter" research
# pass) on the model's own player_share_per90; (1 - weight) on the real
# devigged anytime-goalscorer market probability for that SAME specific
# fixture, when one exists. Mirrors models/blend.py::DEFAULT_BLEND_WEIGHT's
# own real reasoning ("the market reacts to team news faster than a goals-
# history model can") at player level instead of team level, and its own
# disclosed status: a real, sensible default, not yet backtest-tuned (no
# multi-season archive of real anytime-scorer odds exists to tune it
# against - the-odds-api.com-based ingestion started 2026-08-22; that
# connector was removed 2026-09-13 with no free player-prop replacement
# found (see ingestion/odds_live_source.py's own docstring for the team-
# level odds vendor history), so this table is real but currently
# unpopulated - this blend degrades to the
# unchanged model share, exactly as designed, until a real source exists).
_PLAYER_ODDS_BLEND_WEIGHT = 0.5


def _market_blended_share(
    conn: sqlite3.Connection, player_id: int, fixture_row, team_goals: float, model_share_per90: float,
) -> float:
    """Real per-fixture blend of the model's own player_share_per90 (this
    player's share of their team's own projected goals) with a real,
    devigged anytime-goalscorer market probability for THIS SPECIFIC
    player+fixture - the market reacts to real-time team news/role/form
    information (an explicit new-signing debut, a rumoured rest, a
    confirmed penalty-taker change) far faster than a season-cumulative
    historical share can. Falls back to the model's own share, completely
    UNCHANGED, whenever no real odds row exists for this exact player and
    fixture (the common case right now - no free anytime-goalscorer source
    exists after the-odds-api.com was removed 2026-09-13, see CLAUDE.md's
    known-blockers entry - this function stays ready for whatever real
    source eventually populates `player_odds_live` again).

    Converts the real devigged P(scores 1+) into an implied expected-goals
    figure via the same real Poisson inversion `models/blend.py::
    market_implied_total_goals` already uses at team level (P(X>=1) =
    1 - exp(-lambda) => lambda = -ln(1-p)), divides by this fixture's own
    team_goals to recover an implied SHARE (dimensionally consistent with
    `model_share_per90`), then blends via `_PLAYER_ODDS_BLEND_WEIGHT`.
    `implied_probability_devigged` is preferred when available (a real,
    proper per-player Yes/No devig - see
    `models/odds_devig.py::devig_two_outcome_prop`); falls back to the raw
    vigged `implied_probability_raw` only when no real "No" price was ever
    returned for this player - honestly less reliable, but still real
    market signal rather than nothing."""
    fixture_id = fixture_row["id"] if fixture_row is not None else None
    if fixture_id is None or team_goals <= 0:
        return model_share_per90
    row = conn.execute(
        "SELECT implied_probability_devigged, implied_probability_raw FROM player_odds_live "
        "WHERE fixture_id=? AND player_id=? ORDER BY retrieved_at DESC LIMIT 1",
        (fixture_id, player_id),
    ).fetchone()
    if row is None:
        return model_share_per90
    probability = row["implied_probability_devigged"]
    if probability is None:
        probability = row["implied_probability_raw"]
    if probability is None or not (0.0 < probability < 1.0):
        return model_share_per90
    market_expected_goals = -math.log(1.0 - probability)
    market_share = min(market_expected_goals / team_goals, 1.0)
    return _PLAYER_ODDS_BLEND_WEIGHT * model_share_per90 + (1 - _PLAYER_ODDS_BLEND_WEIGHT) * market_share


# Keyed by (id(conn), as_of_date); the connection itself is stored alongside the
# model so its id() can't be recycled into a false cache hit after it's closed.
_dc_model_cache: dict[tuple[int, str], tuple[sqlite3.Connection, object]] = {}
_last_match_date_cache: dict[int, tuple[sqlite3.Connection, str | None]] = {}


def _fpl_team_name(conn: sqlite3.Connection, team_id: int) -> str:
    return conn.execute("SELECT name FROM teams WHERE id=?", (team_id,)).fetchone()["name"]


def _last_real_match_date(conn: sqlite3.Connection) -> str | None:
    """Cached per connection, same `(id(conn), ...)`-keyed, identity-checked
    pattern as `models/rules.py`/`position_average_per90` - a real, cheap
    aggregate (`MAX(match_date)`) that doesn't depend on which fixture is
    asking, called once per distinct as_of_date candidate by
    `_dc_fit_as_of_date` below. Invalidated by
    `invalidate_last_match_date_cache` whenever `match_results_history`
    actually gains a new row (wired into
    `ingestion/football_data_source.py::backfill_football_data`, the table's
    only writer)."""
    key = id(conn)
    cached = _last_match_date_cache.get(key)
    if cached is not None and cached[0] is conn:
        return cached[1]
    row = conn.execute("SELECT MAX(match_date) AS d FROM match_results_history").fetchone()
    result = row["d"] if row else None
    _last_match_date_cache[key] = (conn, result)
    return result


def invalidate_last_match_date_cache(conn: sqlite3.Connection) -> None:
    _last_match_date_cache.pop(id(conn), None)


def invalidate_dc_model_cache(conn: sqlite3.Connection) -> None:
    """Real pre-existing gap closed while adding the two caches above
    (`_last_match_date_cache`/`_dc_model_cache`'s own coarsening): neither
    cache had an invalidation hook before this - `_get_or_fit_dc_model`'s own
    docstring already disclosed that gap for `_dc_model_cache` alone
    ("not invalidated by new match ingestion"). Wired into
    `ingestion/football_data_source.py::backfill_football_data`, the sole
    writer of `match_results_history` (the table both caches key off)."""
    key = id(conn)
    _last_match_date_cache.pop(key, None)
    for cache_key in [k for k in _dc_model_cache if k[0] == key]:
        del _dc_model_cache[cache_key]


def _dc_fit_as_of_date(conn: sqlite3.Connection, as_of_date: str) -> str:
    """Coarsens the Dixon-Coles fit cutoff for a genuinely FUTURE (unplayed
    as of `as_of_date`) fixture to one shared boundary - the day after the
    last real result in `match_results_history` - instead of that fixture's
    own exact date. Real perf gap this closes (2026-08-21, "Dashboard regen
    performance" continuation item): profiled `fpl dashboard` at 19 separate
    real Dixon-Coles refits (~4.9s each, ~92s of a ~124s profiled total) for
    a 5-gameweek fixture ticker, one per distinct real calendar date the
    ticker's ~100 fixtures happened to fall on - all of them genuinely
    future/unplayed, so every one of those 19 fits is mathematically
    provable to be IDENTICAL, not merely close, to the others: shifting
    `as_of_date` shifts every candidate match's `days_since`
    (`team_strength_dc.py`'s time-decay input) by the SAME number of days,
    which rescales every match's decay weight by the same positive constant
    - a uniform positive rescaling of a weighted log-likelihood sum never
    changes its argmax (`sum(c*w_i*loglik_i)` and `sum(w_i*loglik_i)` share
    the same maximizer for any `c>0`). That proof only holds when the set of
    matches included in the fit is unchanged between the two candidate
    dates, which "genuinely future" guarantees directly: no real match can
    exist between the coarsened boundary and the fixture's own date if the
    fixture itself hasn't been played yet. Falls back to `as_of_date`
    untouched whenever it is NOT strictly after the last real result
    (already-played/same-day fixtures, or no results synced at all) -
    correctness over speed there, and this is exactly why it lives inside
    `_get_or_fit_dc_model` as a cache-key transform rather than changing what
    any caller passes in: every caller (this module's own two call sites,
    plus `scenario_engine.py`) gets the collapsed cache key for free, and a
    caller genuinely asking about an already-played date is never affected.
    Deliberately does NOT touch `_fixture_odds_row`'s own date parameter
    anywhere - that lookup needs the fixture's real exact date to find its
    real odds row, an entirely separate concern from the DC-fit cutoff, and
    conflating the two would silently break odds matching for any fixture
    whose date differs from the coarsened boundary. Structurally unreachable
    from `backtesting/harness.py` (confirmed by grep, same as
    `_get_or_fit_dc_model` itself - that module never imports
    `expected_points.py` at all), so this has zero walk-forward leakage
    surface to guard against."""
    last_match_date = _last_real_match_date(conn)
    if last_match_date is None or as_of_date <= last_match_date:
        return as_of_date
    from datetime import date, timedelta
    y, m, d = (int(p) for p in last_match_date[:10].split("-"))
    coarse = (date(y, m, d) + timedelta(days=1)).isoformat()
    return min(coarse, as_of_date)


def _get_or_fit_dc_model(conn: sqlite3.Connection, as_of_date: str):
    """Cached per (connection, coarsened as_of_date) - refitting Dixon-Coles
    (a numerical optimization over every team) on every single player lookup
    would be needlessly slow; callers within the same backtest round or the
    same live prediction pass share one fit. `_dc_fit_as_of_date` collapses
    every genuinely-future `as_of_date` to one shared boundary before this
    cache is even consulted (see its own docstring for the correctness proof)
    - a live pass asking about several different future fixture dates in the
    same gameweek window now shares a single real fit instead of one each.
    The cache is not invalidated by new match ingestion, so a long-lived
    process that syncs mid-run would keep the older fit for an already-seen
    as_of_date.

    Only ever called from the live path (_blended_fixture_goals, in turn
    called by expected_points()/expected_points_window()/scenario_engine.py -
    never by core_expected_points()'s backtest path, which doesn't reconstruct
    the team blend at all, see this module's own docstring), so augmenting
    with current_season(conn)'s promoted-team calibration here is always
    correct - there is no historical-replay leakage risk to guard against."""
    as_of_date = _dc_fit_as_of_date(conn, as_of_date)
    key = (id(conn), as_of_date)
    cached = _dc_model_cache.get(key)
    if cached is not None:
        return cached[1]

    shared_key = _shared_dc_key(conn, as_of_date)
    if shared_key is None:
        model = _fit_dc_model(conn, as_of_date)
    else:
        with _shared_dc_lock:
            hit = _shared_dc_cache.get(shared_key)
            if hit is None:
                model = _fit_dc_model(conn, as_of_date)
                _shared_dc_cache[shared_key] = (model,)
                while len(_shared_dc_cache) > _SHARED_DC_MAX:
                    _shared_dc_cache.pop(next(iter(_shared_dc_cache)))
            else:
                model = hit[0]
    _dc_model_cache[key] = (conn, model)
    return model


_shared_dc_cache: dict = {}
_shared_dc_lock = threading.Lock()
_SHARED_DC_MAX = 6


def _shared_dc_key(conn: sqlite3.Connection, as_of_date: str):
    """Key for the process-wide Dixon-Coles cache, or None when there is no
    file behind the connection (an in-memory test database). A fit is a pure
    function of the stored matches, so the key is the database file, the
    cutoff and a fingerprint of the two tables the fit reads. The per-
    connection cache alone meant every request of the live server, each with a
    fresh connection, paid the 5-15 second fit again (LIVE took 85 seconds
    cold, three fits per build)."""
    try:
        files = [r[2] for r in conn.execute("PRAGMA database_list").fetchall() if r[1] == "main"]
        if not files or not files[0]:
            return None
        results = conn.execute("SELECT COUNT(*), MAX(match_date) FROM match_results_history").fetchone()
        stats = conn.execute("SELECT COUNT(*), MAX(match_date) FROM player_match_stats_history").fetchone()
        secondary = conn.execute("SELECT COUNT(*) FROM secondary_division_match_results").fetchone()
        return (files[0], as_of_date, current_season(conn), tuple(results), tuple(stats), tuple(secondary))
    except sqlite3.Error:
        return None


def _fit_dc_model(conn: sqlite3.Connection, as_of_date: str):
    matches, team_ids = load_matches_for_fitting(conn, as_of_date)
    if len(matches) < _MIN_MATCHES_TO_FIT_DC or len(team_ids) < 2:
        return None
    model = fit_dixon_coles(matches, team_ids)
    season = current_season(conn)
    if season is not None:
        model = augment_model_with_promoted_teams(conn, model, season)
    return model


# Every odds column is nullable in the schema, so require the full 1X2 +
# over/under set before devigging rather than trusting the ingester's
# current guarantee that 1X2 is always populated.
_ODDS_KEYS = ("home_win_odds", "draw_odds", "away_win_odds", "over_2_5_odds", "under_2_5_odds")


def _fixture_odds_row(
    conn: sqlite3.Connection, home_market_id: int, away_market_id: int, fixture_date: str, fixture_id: int
):
    """Odds for THIS fixture only - matched on the fixture's own date, never on
    "the most recent prior meeting". match_results_history holds played matches
    only, so a genuinely future fixture correctly finds nothing here and falls
    back to a live pre-match quote for this exact fixture (fixture_odds_live,
    populated by `fpl sync-live-odds`), rather than silently blending in a
    completely different match's closing line (e.g. last season's meeting
    between the same two clubs). If neither source has a row, the caller
    degrades to Dixon-Coles-only."""
    match_row = conn.execute(
        "SELECT id FROM match_results_history WHERE home_team_id=? AND away_team_id=? AND match_date=? "
        "ORDER BY id DESC LIMIT 1",
        (home_market_id, away_market_id, fixture_date),
    ).fetchone()
    if match_row is not None:
        row = conn.execute(
            "SELECT * FROM team_match_odds_history WHERE match_id=? ORDER BY retrieved_at DESC LIMIT 1",
            (match_row["id"],),
        ).fetchone()
        if row is not None:
            return row
    # No historical (played-match) odds row - fall back to a live pre-match quote
    # for this exact fixture, if one has been synced (fpl sync-live-odds).
    return conn.execute(
        "SELECT * FROM fixture_odds_live WHERE fixture_id=? ORDER BY retrieved_at DESC LIMIT 1",
        (fixture_id,),
    ).fetchone()


def _shrink_for_squad_churn(conn: sqlite3.Connection, dc_home: float, dc_away: float, home_row) -> tuple[float, float]:
    """Discount the fitted Dixon-Coles goals estimate toward flat league-
    average, proportional to how much of each side's contributing squad has
    turned over since last season - a real, computable signal
    (models/squad_churn.py) for how much to trust a stale historical fit
    before real matches this season re-earn that trust. A no-op when there's
    no churn data for either side (e.g. mid-season, when churn stops being
    the dominant source of team-strength uncertainty and match results
    speak for themselves)."""
    if home_row is None:
        return dc_home, dc_away
    season = current_season(conn)
    ratios = [
        r for r in (
            team_churn_ratio(conn, home_row["team_h"], season),
            team_churn_ratio(conn, home_row["team_a"], season),
        ) if r is not None
    ]
    if not ratios:
        return dc_home, dc_away
    shrink = min(sum(ratios) / len(ratios), _CHURN_SHRINK_CAP)
    if not shrink:
        return dc_home, dc_away
    return (
        dc_home * (1 - shrink) + _LEAGUE_AVERAGE_GOALS * shrink,
        dc_away * (1 - shrink) + _LEAGUE_AVERAGE_GOALS * shrink,
    )


def _blended_fixture_goals(
    conn: sqlite3.Connection, fixture_id: int, team_id: int, opponent_team_id: int, fixture_date: str
) -> tuple[float, float]:
    """(team expected goals, opponent expected goals) for one fixture.

    `fixture_date` is a plain YYYY-MM-DD date (not a kickoff timestamp): it is
    both the as-of cutoff for the Dixon-Coles fit (strictly-before, so a match
    played on the same day can't leak into its own prediction) and the exact
    key the fixture's own odds row is looked up by."""
    home_row = conn.execute("SELECT team_h, team_a FROM fixtures WHERE id=?", (fixture_id,)).fetchone()
    is_home = home_row is not None and home_row["team_h"] == team_id

    team_market_id = get_or_create_market_team(conn, "fpl", _fpl_team_name(conn, team_id))
    opp_market_id = get_or_create_market_team(conn, "fpl", _fpl_team_name(conn, opponent_team_id))

    home_id, away_id = (team_market_id, opp_market_id) if is_home else (opp_market_id, team_market_id)

    dc_model = _get_or_fit_dc_model(conn, fixture_date)
    if dc_model is not None and team_market_id in dc_model.teams and opp_market_id in dc_model.teams:
        dc_home, dc_away = dc_expected_goals(dc_model, home_id, away_id)
        dc_home, dc_away = _shrink_for_squad_churn(conn, dc_home, dc_away, home_row)
    else:
        dc_home = dc_away = _LEAGUE_AVERAGE_GOALS

    odds_row = _fixture_odds_row(conn, home_id, away_id, fixture_date, fixture_id)

    blended = None
    if odds_row is not None and all(odds_row[k] for k in _ODDS_KEYS):
        try:
            outcome = devig_match_odds(odds_row["home_win_odds"], odds_row["draw_odds"], odds_row["away_win_odds"])
            totals = devig_totals_odds(odds_row["over_2_5_odds"], odds_row["under_2_5_odds"])
            market = market_implied_fixture_goals(outcome, totals)
            blended = blend_fixture_goals(dc_home, dc_away, market.home_expected_goals, market.away_expected_goals)
        except ValueError:
            # One malformed CSV row (odds <= 1.0, or a totals line too lopsided
            # to invert) must not abort a whole projections run - the DC-only
            # fallback below is the honest answer for that fixture. Note the
            # Dixon-Coles RuntimeError is deliberately NOT caught anywhere:
            # that fit is one joint optimization over the entire league, so
            # non-convergence means the league model failed and must fail loud.
            blended = None
    if blended is None:
        blended = blend_fixture_goals(dc_home, dc_away, dc_home, dc_away, weight=1.0)  # no odds -> DC only

    if is_home:
        return blended.home_expected_goals, blended.away_expected_goals
    return blended.away_expected_goals, blended.home_expected_goals


def _goals_conceded_penalty(
    conn: sqlite3.Connection, season: str, position: str, expected_goals_against: float
) -> float:
    """Expected value of the -N-per-2-conceded penalty (DEF/GKP only), summed
    over goals-conceded bands via the blended Poisson distribution - not a
    single clean-sheet-vs-not binary. sum_k P(GC >= 2k) is exactly
    E[floor(GC/2)]; k is truncated at 5 because P(GC >= 12) is negligible."""
    if position not in ("DEF", "GKP"):
        return 0.0
    rate = get_rule(conn, season, f"scoring.goals_conceded.{position}", 0) or 0
    if not rate:
        return 0.0
    return sum(
        rate * goals_conceded_band_probability(expected_goals_against, min_goals=2 * k)
        for k in range(1, 6)
    )


def _historical_minutes_fraction(
    conn: sqlite3.Connection, player_id: int, market_team_id: int, season: str, as_of_date: str | None
) -> float:
    """The player's own minutes / (their team's matches x 90) over the season so
    far. This is the factor already baked into player_share_of_team_xg's
    accumulated ratio, so dividing that share by this recovers a per-90-
    equivalent share."""
    clause, extra = ("AND match_date < ?", (as_of_date,)) if as_of_date else ("", ())
    player_minutes = conn.execute(
        f"SELECT SUM(minutes) AS total FROM player_match_stats_history "
        f"WHERE player_id=? AND season=? {clause}",
        (player_id, season) + extra,
    ).fetchone()["total"] or 0
    team_matches = conn.execute(
        f"SELECT COUNT(DISTINCT understat_match_id) AS n FROM player_match_stats_history "
        f"WHERE market_team_id=? AND season=? {clause}",
        (market_team_id, season) + extra,
    ).fetchone()["n"] or 0
    if not team_matches:
        return 0.0
    return player_minutes / (team_matches * 90)


def _scoring_season(conn: sqlite3.Connection, season: str | None) -> str | None:
    """Which season's `rules` rows to price a match with. Normally the same
    season the stats come from, but a backtest replaying e.g. 2024-25 against a
    DB that only ever ingested the live season's rules would otherwise get
    `get_rule` defaults for every scoring key - i.e. goals/assists/cards all
    worth 0, silently collapsing the estimate to appearance points. When the
    requested season has no rules at all, price with the live season instead
    (FPL's core scoring values are stable across these seasons) rather than
    returning a plausible-looking zero."""
    if season is None:
        return current_season(conn)
    exists = conn.execute("SELECT 1 FROM rules WHERE season=? LIMIT 1", (season,)).fetchone()
    return season if exists else current_season(conn)


_HIERARCHICAL_PRIOR_STAT_COLUMNS = {"goals": "goals_scored", "xa": "expected_assists"}

# Real, backtest-informed threshold (2026-08-28) - the hierarchical-prior
# blend only applies below this many real current-season matches. A real
# segmented walk-forward backtest (2025-26) found the blend net-harmful
# (~1% MAE regression, consistent across every round it could measure) once
# a player already has this many real current-season matches - matches
# `minutes_distribution.py::_MIN_MATCHES_FOR_EMPIRICAL`'s own threshold,
# not coincidentally: that's the exact real sample size this project
# already treats as "enough to trust the current season on its own" for
# minutes, and the backtest now confirms the same bar for goals/xa/share
# too. See `_player_match_rates`'s own call sites for the full account.
_MIN_MATCHES_FOR_HIERARCHICAL_PRIOR = 4
CARDS_OWN_PRIOR_STRENGTH = 60

# Past four matches the share of the team's xG / xA used to be this season's alone. Walk-forward on Understat
# 2022-23 to 2026-27 (2,272 player-cuts after a club's 5th/8th/11th/14th/20th/26th match, players with 900+ minutes
# at the same club last season, target his xG/xA over the club's next five), blending last season's per-90 share at
# k matches against this season's n: goals share, this season alone 0.3085, k 3 0.2692, k 10 0.2855; defenders alone
# best at k 10 (0.1474 -> 0.1126), midfielders and forwards at 3. xA share best at 5 everywhere (0.2068 -> 0.1688).
# Better than this season alone in 2026-27 too (goals 0.2393 -> 0.1880 at k 5). Found when Gabriel's 13-match share
# (0.113) doubled five seasons of 0.047-0.059 and drove repeated buy calls (2026-12-04).
SHARE_PRIOR_MATCHES_GOALS = {"GKP": 10.0, "DEF": 10.0, "MID": 3.0, "FWD": 3.0}
SHARE_PRIOR_MATCHES_ASSISTS = 5.0
_SHARE_PRIOR_MIN_MINUTES = 900


def _same_club_share_per90(
    conn: sqlite3.Connection, player_id: int, market_team_id: int, season: str, share_fn,
) -> float | None:
    before = prior_season(season) if season else None
    if not before:
        return None
    rows = conn.execute(
        "SELECT market_team_id, SUM(minutes) AS m FROM player_match_stats_history WHERE player_id=? AND season=? "
        "GROUP BY market_team_id", (player_id, before),
    ).fetchall()
    if len(rows) != 1 or rows[0]["market_team_id"] != market_team_id or (rows[0]["m"] or 0) < _SHARE_PRIOR_MIN_MINUTES:
        return None
    fraction = _historical_minutes_fraction(conn, player_id, market_team_id, before, None)
    if fraction <= 0:
        return None
    return min(share_fn(conn, player_id, market_team_id, before, as_of_date=None) / fraction, 1.0)


def _cards_toward_own_record(conn: sqlite3.Connection, player_id: int, season: str | None, current):
    """Booking rate: this season's yellows shrunk toward his own last-season rate (itself shrunk toward the position
    average), weighted as `CARDS_OWN_PRIOR_STRENGTH` matches, instead of toward the position average. Walk-forward over
    2022-23 to 2025-26 (1,948 player cut-points at 20, 40 and 60 match dates, yellows over the rest of the season):
    Poisson deviance 1.473 toward the position average at strength 10 (the old rule), 1.216 toward his own record at
    60, flat from 40 to 100. Both forecast about 6% more yellows than were shown. Unchanged when he has no last season."""
    previous = prior_season(season) if season else None
    if not previous:
        return current
    own = player_shrunk_rates(conn, player_id, previous, as_of_date=None)["cards"]
    if own.matches_played <= 0:
        return current
    return shrink_rate(
        current.raw_per90 * current.matches_played, current.matches_played * 90, own.shrunk_per90,
        prior_strength=CARDS_OWN_PRIOR_STRENGTH,
    )


def _hierarchical_prior_rates(
    conn: sqlite3.Connection, player_id: int, season: str, as_of_date: str | None
) -> dict[str, float]:
    """Real modeling-flaw fix (2026-08-28, direct user audit request: "trace
    exactly why our Haaland/Bruno projections diverge so far from an
    independent benchmark"). `_player_match_rates`' current-season branch
    used to shrink a player's raw current-season goals/xa rate toward the
    bare CURRENT-SEASON position average (`position_average_per90`) the
    moment `player_shrunk_rates` saw even one current-season match - discarding
    the player's own, far more informative prior-season record entirely.
    Confirmed live against the real production DB: Haaland's real 2025-26
    Understat record (32.8 match-equivalents, shrunk goals90=0.73, a
    realistic elite-striker rate) was completely discarded after his single
    real 2026-27 match (a blank), collapsing his shrunk rate to 0.22 - barely
    above the FWD position average and roughly a third of his own real,
    much larger sample's rate. One blank match is real evidence, but it
    should DILUTE a strong prior, not replace it with a much weaker,
    unrelated one (the current-season position pool, itself thin this early
    in the season for every position, not just this player).

    Returns per-stat ('goals'/'xa') override priors to shrink the CURRENT
    season's raw rate toward instead - the player's own last-season rate
    when real PL history exists for them, else the same cross-league prior
    the zero-current-season-data branch below already uses for genuinely
    new-to-the-PL signings, else omitted entirely (falls through to
    `player_shrunk_rates`' own bare position-average default - byte-identical
    to today's behavior for a real rookie with no informative prior anywhere).
    `season_shrunk_rate`'s own `before_season` semantics (see its docstring
    and `_player_match_rates`' existing season-fallback branch, which this
    mirrors exactly) is "the latest `player_season_history` row strictly
    before this boundary" - the boundary must be the CURRENT season itself
    (slash-converted, e.g. "2026/27"), not `prior_season(season)`
    ("2025/26"), which would incorrectly exclude last season's own row too
    (not strictly before itself) and silently fall back one season further
    than intended. A real bug of exactly this shape was caught live while
    building this function (season-format mismatch pulled Haaland's 2024/25
    record instead of his real, more recent 2025/26 one) - fixed before
    this shipped, not left in. Leakage-safe for a walk-forward backtest the
    same way the existing cards-prior fallback already is: real
    `player_season_history` rows are only ever written for FULLY COMPLETED
    seasons, so "strictly before the season being predicted" can never
    include same-season data regardless of `as_of_date`'s in-season cutoff.
    Cross-league lookup is unguarded by as_of_date, matching this same
    function's existing else-branch precedent (real cross-league prior data
    is a static preseason snapshot, not date-indexed)."""
    season_boundary = season.replace("-", "/") if season else None
    priors: dict[str, float] = {}

    for key, column in _HIERARCHICAL_PRIOR_STAT_COLUMNS.items():
        if not season_boundary:
            continue
        last_season = season_shrunk_rate(conn, player_id, column, season_boundary)
        if last_season.matches_played > 0:
            priors[key] = last_season.shrunk_per90

    if len(priors) < len(_HIERARCHICAL_PRIOR_STAT_COLUMNS):
        cross_league = get_cross_league_prior(conn, player_id)
        if cross_league is not None:
            priors.setdefault("goals", cross_league["goals_per90"])
            priors.setdefault("xa", cross_league["xa_per90"])

    return priors


def _hierarchical_share_prior(
    conn: sqlite3.Connection, player_id: int, current_team_market_id: int, season: str, as_of_date: str | None,
    rate_derived_fallback: float | None = None,
    share_fn=player_share_of_team_xg,
) -> float | None:
    """Real second half of the same modeling-flaw fix `_hierarchical_prior_rates`
    closes for goals/xa rates - `player_share_of_team_xg` (this player's
    accumulated share of their TEAM's total xG) is accumulated from
    CURRENT-season Understat rows only, with no shrinkage toward the
    player's own established share at all. Confirmed live as the actual
    dominant cause of Bruno Fernandes' still-low goals projection even after
    the rate-prior fix above: his one real 2026-27 match happened to be a
    genuinely quiet one (3 shots, 0.041 xG) - 2.3% of Man Utd's real match
    xG that day, versus a real, much larger last-season share his own
    extensive history would support. `player_share_per90` (the primary-
    branch goals formula's real driver, not `shrunk_goals90` - see the
    docstring above) inherits that single-match noise entirely unshrunk.

    Guards against the real trap this project has hit before (a real
    transfer changing which team's xG a player's own share is even
    meaningful against, e.g. a player who changed PL clubs since last
    season) - only uses a real last-season SHARE when the player's own
    last-season rows show them at the SAME market team as
    `current_team_market_id`.

    `rate_derived_fallback` (2026-08-28, real second finding from tracing
    Isak's own real remaining divergence: a genuine same-league transfer
    with a full real last-season record - just at a DIFFERENT club - was
    falling all the way through to the unshrunk single-match share with no
    prior at all, since a cross-team share is meaningless but the guard
    above correctly refused to use it). When given (the caller's own
    `min(shrunk_goals90 / _LEAGUE_AVERAGE_GOALS, 1.0)` - the exact same
    rate-to-share approximation the zero-current-season-data branch below
    already uses), this becomes the fallback prior for exactly that case:
    a team-relative signal doesn't transfer, but the player's own PERSONAL
    scoring rate (from `_hierarchical_prior_rates`, real and club-agnostic)
    still does. `None` only when genuinely nothing at all is available.

    `share_fn` (2026-09-13) generalizes this from goals-only to any real
    accumulated-share primitive with the identical signature - added so
    the assists-correlation fix (see `player_share_of_team_assists`) can
    reuse this exact same real, carefully-reasoned team-transfer guard
    and fallback logic rather than duplicating it. Defaults to the
    original goals share fn, so the one pre-existing call site is
    unaffected."""
    before_season = prior_season(season) if season else None
    if before_season:
        clause, extra = ("AND match_date < ?", (as_of_date,)) if as_of_date else ("", ())
        team_rows = conn.execute(
            f"SELECT DISTINCT market_team_id FROM player_match_stats_history WHERE player_id=? AND season=? {clause}",
            (player_id, before_season) + extra,
        ).fetchall()
        team_ids = {r["market_team_id"] for r in team_rows if r["market_team_id"] is not None}
        if team_ids == {current_team_market_id}:
            minutes = conn.execute(
                f"SELECT SUM(minutes) AS m FROM player_match_stats_history WHERE player_id=? AND season=? {clause}",
                (player_id, before_season) + extra,
            ).fetchone()["m"] or 0
            if minutes > 0:
                return share_fn(conn, player_id, current_team_market_id, before_season, as_of_date=None)

    return rate_derived_fallback


@memoised_in_scope
def _player_match_rates(
    conn: sqlite3.Connection, player_id: int, as_of_date: str | None = None, season: str | None = None
) -> dict:
    """`season` defaults to the LIVE season (rules' newest row). A backtest
    replaying a historical season must pass it explicitly: every query below
    filters `season = ?`, so leaving it live against a DB that also holds the
    current season's rules silently returns zero rows for the replayed season
    rather than erroring."""
    player = conn.execute(
        "SELECT p.team_id, p.status, et.singular_name_short AS position FROM players p "
        "JOIN element_types et ON et.id = p.element_type WHERE p.id=?",
        (player_id,),
    ).fetchone()
    if player is None:
        raise ValueError(f"unknown player_id: {player_id}")
    position = player["position"]

    season = season if season is not None else current_season(conn)
    rules_season = _scoring_season(conn, season)
    goals_rate = get_rule(conn, rules_season, f"scoring.goals_scored.{position}", 0) or 0
    assists_rate = get_rule(conn, rules_season, "scoring.assists", 0) or 0
    clean_sheet_pts = get_rule(conn, rules_season, f"scoring.clean_sheets.{position}", 0) or 0

    # Real, data-informed refinement (2026-08-28, direct user walk-forward
    # backtest request) - the hierarchical-prior override above was
    # originally applied unconditionally. A real segmented backtest run
    # against 2025-26 found it net-HARMFUL once a player's current-season
    # sample is already >= _MIN_MATCHES_FOR_HIERARCHICAL_PRIOR real matches
    # (every measurable round showed a small but consistent MAE regression,
    # ~1%) - once the current sample is that substantial, it's already a
    # more relevant, trustworthy signal than blending in a possibly-stale
    # prior-season rate. The backtest harness's own minutes-empirical gate
    # (`_MIN_MATCHES_FOR_EMPIRICAL=4` in minutes_distribution.py) structurally
    # excludes anything thinner than 4 matches from being scored at all, so
    # this exact real regression finding says nothing about the sub-4-match
    # window the fix actually targets (Haaland's real 1-match 2026-27
    # collapse) - only that the fix should NOT also apply once a player
    # already has a real, substantial current-season sample of their own.
    # A cheap first pass (unshrunk, matching pre-fix behavior) decides
    # whether the current sample is thin enough to warrant the override at
    # all; only re-computed with it when it genuinely is.
    shrunk = player_shrunk_rates(conn, player_id, season, as_of_date)
    if 0 < shrunk["goals"].matches_played < _MIN_MATCHES_FOR_HIERARCHICAL_PRIOR:
        hierarchical_priors = _hierarchical_prior_rates(conn, player_id, season, as_of_date)
        shrunk = player_shrunk_rates(conn, player_id, season, as_of_date, prior_overrides=hierarchical_priors)
    shrunk["cards"] = _cards_toward_own_record(conn, player_id, season, shrunk["cards"])
    minutes_probs = minutes_bucket_probabilities(conn, player_id, season, as_of_date)
    minutes_probs_healthy = None
    minutes_probs_later = None
    if as_of_date is None and player["status"] in ("i", "s"):
        minutes_probs_healthy = minutes_bucket_probabilities(conn, player_id, season, as_of_date, healthy=True)
    elif as_of_date is None and player["status"] == "d":
        minutes_probs_later = _doubtful_later_probs(
            minutes_probs, minutes_bucket_probabilities(conn, player_id, season, as_of_date, healthy=True),
        )

    team_market_id = get_or_create_market_team(conn, "fpl", _fpl_team_name(conn, player["team_id"]))
    # Real, empirical fraction of a team's own goals that carry a credited
    # assist at all (2026-09-13, "make the optimizer smarter" pass) - see
    # real_assisted_goal_rate's own docstring. Computed once here (cached
    # per-connection inside that function) and reused below for both the
    # assist-share fallback and the Monte Carlo joint-attribution wiring.
    assisted_goal_rate = real_assisted_goal_rate(conn)

    if shrunk["goals"].matches_played > 0:
        # Understat match-level data exists for this player+season - primary path.
        shrunk_goals90 = shrunk["goals"].shrunk_per90
        shrunk_xa90 = shrunk["xa"].shrunk_per90
        player_share = player_share_of_team_xg(conn, player_id, team_market_id, season, as_of_date)
        minutes_fraction = _historical_minutes_fraction(conn, player_id, team_market_id, season, as_of_date)
        # Accumulated share -> per-90-equivalent share. Capped at 1.0: a player
        # cannot own more than all of their team's xG per 90, and a tiny sample
        # (one start out of ten team matches) can otherwise blow the ratio up.
        share_per90 = min(player_share / minutes_fraction, 1.0) if minutes_fraction > 0 else 0.0

        # Real modeling-flaw fix (2026-08-28) - see _hierarchical_share_prior's
        # own docstring. share_per90 above is accumulated from CURRENT-season
        # matches only, unshrunk - a real single quiet match (Bruno's own real
        # GW1: 3 shots, 0.041 xG, 2.3% of Man Utd's match xG that day) fully
        # determines it otherwise, discarding the player's own much larger,
        # more informative last-season share entirely. Same empirical-Bayes
        # weighting shrink_rate() already uses elsewhere in this module,
        # weighted by the real current-season sample size just computed above
        # (shrunk["goals"].matches_played) - more current-season evidence
        # earns proportionally more trust, never a step-function cutover.
        # Same real, backtest-informed threshold as the goals/xa rate prior
        # above (see that comment) - the identical weighted-blend shape
        # (PRIOR_STRENGTH_MATCHES vs current_matches) is what the backtest
        # showed net-harmful past ~4 real current-season matches; gated the
        # same way here as a consistent, evidence-informed precaution
        # (the backtest harness doesn't exercise share_per90 at all, so
        # there's no direct measurement for this specific blend - but no
        # reason to trust its weighting shape more than the one that WAS
        # measured and found wanting at the same sample size).
        current_matches = shrunk["goals"].matches_played
        if current_matches < _MIN_MATCHES_FOR_HIERARCHICAL_PRIOR:
            rate_derived_share_fallback = min(shrunk_goals90 / _LEAGUE_AVERAGE_GOALS, 1.0)
            share_prior = _hierarchical_share_prior(
                conn, player_id, team_market_id, season, as_of_date,
                rate_derived_fallback=rate_derived_share_fallback,
            )
        else:
            share_prior = None
        if share_prior is not None:
            share_per90 = min(
                (current_matches * share_per90 + PRIOR_STRENGTH_MATCHES * share_prior)
                / (current_matches + PRIOR_STRENGTH_MATCHES),
                1.0,
            )
        else:
            own = _same_club_share_per90(conn, player_id, team_market_id, season, player_share_of_team_xg)
            if own is not None:
                k = SHARE_PRIOR_MATCHES_GOALS.get(position, PRIOR_STRENGTH_MATCHES)
                share_per90 = min((current_matches * share_per90 + k * own) / (current_matches + k), 1.0)

        # Real counterpart to the goals-share block above (2026-09-13, "make
        # the optimizer smarter" pass) - identical real hierarchical-share
        # treatment (accumulated current-season share, blended with a real
        # last-season-at-the-same-club prior via `_hierarchical_share_prior`,
        # itself generalized via `share_fn` rather than duplicated), over
        # `player_share_of_team_assists` instead of goals. Closes a real,
        # disclosed asymmetry: assists previously had NO team/fixture-
        # relative share at all (models/expected_points.py's own
        # `_match_components` used a flat personal xA rate, blind to
        # whether this fixture's own team is scoring more or fewer goals
        # than usual) - `assist_share_per90` now lets assists respond to
        # fixture difficulty the same real way goals already do, and gives
        # scenario_sampling.py a real per-player weight to jointly attribute
        # a trial's own ASSISTED goals across the squad-tracked group,
        # capped by that trial's own team_goals (see
        # `real_assisted_goal_rate`) - closing the real, disclosed
        # "independent assist draws violate the real team-goals ceiling in
        # ~7% of trials" correlation gap from the 2026-08-28 audit.
        assist_share = player_share_of_team_assists(conn, player_id, team_market_id, season, as_of_date)
        assist_share_per90 = min(assist_share / minutes_fraction, 1.0) if minutes_fraction > 0 else 0.0
        if current_matches < _MIN_MATCHES_FOR_HIERARCHICAL_PRIOR:
            rate_derived_assist_share_fallback = (
                min(shrunk_xa90 / (_LEAGUE_AVERAGE_GOALS * assisted_goal_rate), 1.0) if assisted_goal_rate else 0.0
            )
            assist_share_prior = _hierarchical_share_prior(
                conn, player_id, team_market_id, season, as_of_date,
                rate_derived_fallback=rate_derived_assist_share_fallback,
                share_fn=player_share_of_team_assists,
            )
        else:
            assist_share_prior = None
        if assist_share_prior is not None:
            assist_share_per90 = min(
                (current_matches * assist_share_per90 + PRIOR_STRENGTH_MATCHES * assist_share_prior)
                / (current_matches + PRIOR_STRENGTH_MATCHES),
                1.0,
            )
        else:
            own = _same_club_share_per90(conn, player_id, team_market_id, season, player_share_of_team_assists)
            if own is not None:
                k = SHARE_PRIOR_MATCHES_ASSISTS
                assist_share_per90 = min((current_matches * assist_share_per90 + k * own) / (current_matches + k), 1.0)
        goals_source = "understat"
    else:
        # player_match_stats_history has zero rows for this player+season - a real,
        # current condition (fpl backfill-xg is broken, see CLAUDE.md). Without this
        # branch, both the player's own rate AND the shrinkage prior come from the
        # same empty table, so shrink_rate(0, 0, 0) = 0 for every single player -
        # not a conservative estimate, a complete silent loss of the goals/assists
        # component. Falls back to season_shrunk_rate() over player_season_history
        # (official FPL data, always populated by `fpl sync-history`) - same
        # empirical-Bayes machinery bonus_regression.py already established.
        # Column choice matches the primary path's own asymmetry: goals uses actual
        # goals_scored, assists uses official expected_assists (xA), same reasoning
        # Pillar 0 already applied when both came from Understat.
        # season_shrunk_rate's before_season is player_season_history's own
        # "YYYY/YY" convention, not rules.season's "YYYY-YY" - see
        # player_regression.py's module docstring. Converting `season` (e.g.
        # "2024-25" -> "2024/25") and passing it as a strict upper bound keeps a
        # walk-forward backtest of a historical season leakage-free the same way
        # every other query in this function already is: without this, a
        # backtest replaying 2024-25 with Understat data unavailable would fall
        # back to the MOST RECENT season_history row available - which could be
        # a later, real season - leaking future data into an "as of" estimate.
        # In live mode `season` is the current (in-progress or not-yet-started)
        # season, which has no player_season_history rows yet either way, so
        # this is a no-op there and changes nothing about live behavior.
        before_season = season.replace("-", "/") if season else None
        shrunk_goals90 = season_shrunk_rate(conn, player_id, "goals_scored", before_season).shrunk_per90
        shrunk_xa90 = season_shrunk_rate(conn, player_id, "expected_assists", before_season).shrunk_per90
        goals_source = "season_fallback"

        # season_shrunk_rate falls through to a pure positional average when
        # player_season_history is also empty (a player genuinely new to the
        # English top flight this season - no PL history to shrink at all).
        # Before accepting that positional-average guess, check whether this
        # is a real transfer-window signing with a real cross-league record
        # (models/squad_churn.py's sibling, ingestion/cross_league_source.py -
        # see docs/superpowers/specs/2026-08-20-preseason-calibration-design.md).
        # Both rates are taken from the same cross-league row together, not
        # mixed component-by-component with the positional-average fallback -
        # a real signal about this specific player beats a population guess.
        cross_league = get_cross_league_prior(conn, player_id)
        if cross_league is not None:
            shrunk_goals90 = cross_league["goals_per90"]
            shrunk_xa90 = cross_league["xa_per90"]
            goals_source = "cross_league"

        # Real gap found 2026-08-26 (Tzolis: a real GW1 assist/0.19xG/0.14xA
        # already sitting in player_stats_snapshot, official Tier 1 data,
        # never read here - his own real current-season output never fed his
        # own rate, only a stale prior-season/cross-league guess did). Once a
        # real current-season snapshot with real minutes exists, it beats
        # both season_shrunk_rate (an old/foreign-league prior) and
        # cross_league (a different player pool entirely) - it's the freshest
        # real evidence about THIS player in THE PL right now. LIVE ONLY:
        # as_of_date is not None during a walk-forward backtest replay, and
        # player_stats_snapshot has no historical index to replay against -
        # same leakage boundary expected_minutes()'s live-only overrides use.
        if as_of_date is None:
            live_row = conn.execute(
                "SELECT minutes FROM player_stats_snapshot WHERE player_id=? "
                "ORDER BY retrieved_at DESC LIMIT 1",
                (player_id,),
            ).fetchone()
            if live_row is not None and (live_row["minutes"] or 0) > 0:
                shrunk_goals90 = live_season_shrunk_rate(
                    conn, player_id, "goals_scored", position, before_season
                ).shrunk_per90
                shrunk_xa90 = live_season_shrunk_rate(
                    conn, player_id, "expected_assists", position, before_season
                ).shrunk_per90
                goals_source = "current_season_live_snapshot"

        # Cards has no season-grain fallback via season_shrunk_rate: FPL's own
        # season-totals endpoint (player_season_history, history_past) carries
        # no cards field at all - a real source limitation, not an oversight
        # (confirmed against the schema). Without this, cards silently falls
        # all the way to the pure positional average for every player whenever
        # current-season Understat is empty - which is every player right now,
        # preseason. The closest real personal signal available is the
        # player's own PRIOR season's Understat match-level discipline rate
        # (richer than a season total anyway - real per-match minutes/cards,
        # not FPL's aggregate). Using an entirely earlier season's full data
        # (as_of_date=None) is leakage-free for a walk-forward backtest of
        # `season` by construction, same reasoning season_shrunk_rate's own
        # before_season already relies on. Falls through to shrink_rate's own
        # zero-matches behavior (pure positional average) if the player has
        # no Understat rows last season either - never fabricated.
        prior_season_str = prior_season(season) if season else None
        if prior_season_str:
            prior_cards = player_shrunk_rates(conn, player_id, prior_season_str, as_of_date=None)["cards"]
            if prior_cards.matches_played > 0:
                shrunk["cards"] = prior_cards

        player_share = 0.0
        minutes_fraction = 0.0
        # No shot-level data to derive a real team-xG share from, so this
        # approximates it: the player's own shrunk per-90 goal rate against a
        # league-average team goals rate, rather than this specific team's rate
        # (team-level goal aggregation isn't available without Understat either).
        # A real, documented simplification, not a fabricated precise share -
        # still lets the existing team_goals * share_per90 formula respond to
        # fixture difficulty via team_goals, just with a coarser baseline.
        share_per90 = min(shrunk_goals90 / _LEAGUE_AVERAGE_GOALS, 1.0)
        # Real counterpart for assists (2026-09-13) - same coarse, documented
        # simplification as the goals line above, using the real, empirical
        # assisted-goal rate to convert "league-average team goals" into an
        # implied "league-average team assists" denominator, rather than a
        # second, independently-invented constant.
        assist_share_per90 = (
            min(shrunk_xa90 / (_LEAGUE_AVERAGE_GOALS * assisted_goal_rate), 1.0) if assisted_goal_rate else 0.0
        )

    bonus90 = expected_bonus_per90(conn, player_id).shrunk_per90

    # Defensive contribution ("DefCon") - a real FPL scoring rule (10 CBIT for
    # DEF, 12 CBIRT for MID/FWD, 2 points, capped) completely unmodeled before
    # 2026-08-20 despite player_season_history already carrying the raw action
    # count. Always season-grain, same reason bonus is (no source this project
    # has carries match-level CBIT/CBIRT counts) - see
    # models/defensive_contribution.py's module docstring.
    defcon_actions90 = expected_defcon_actions_per90(conn, player_id).shrunk_per90
    defcon_pts_rule = get_rule(conn, rules_season, f"scoring.defensive_contribution.{position}", 0) or 0

    yellow_card_rate = get_rule(conn, rules_season, "scoring.yellow_cards", -1) or -1

    return {
        "position": position, "team_id": player["team_id"],
        "goals_rate": goals_rate, "assists_rate": assists_rate, "clean_sheet_pts": clean_sheet_pts,
        "shrunk_goals90": shrunk_goals90,
        "shrunk_xa90": shrunk_xa90, "shrunk_cards90": shrunk["cards"].shrunk_per90,
        "yellow_card_rate": yellow_card_rate,
        "player_share": player_share, "player_share_per90": share_per90,
        "assist_share_per90": min(assist_share_per90 * fpl_assist_position_factors(conn).get(position, 1.0), 1.0),
        "assisted_goal_rate": fpl_assisted_goal_rate(conn),
        "saves_pts_rule": (get_rule(conn, rules_season, "scoring.saves", 0) or 0) if position == "GKP" else 0,
        "historical_minutes_fraction": minutes_fraction,
        "bonus90": bonus90, "minutes_probs": minutes_probs, "minutes_probs_healthy": minutes_probs_healthy,
        "minutes_probs_later": minutes_probs_later,
        "defcon_actions90": defcon_actions90, "defcon_pts_rule": defcon_pts_rule,
        "season": season, "rules_season": rules_season, "goals_source": goals_source,
    }


@dataclass(frozen=True)
class ComponentBreakdown:
    """The real per-component decomposition `_match_components` always
    computed internally and, until 2026-08-26 (GW1-postmortem gap audit,
    P0 item 1), discarded after summing - nothing downstream of it could
    ever answer "why is this player's xP 5.8". Field order matches
    `_match_components`'s own original `return` statement exactly, so
    `.total` sums in the identical order - zero float-rounding drift versus
    the pre-existing behavior, verified by a regression test asserting
    byte-identical medians before/after this refactor."""
    appearance: float
    goals: float
    assists: float
    bonus: float
    clean_sheet: float
    cards: float
    conceded: float
    defcon: float
    saves: float = 0.0

    @property
    def total(self) -> float:
        return (
            self.appearance + self.goals + self.assists + self.bonus
            + self.clean_sheet + self.cards + self.conceded + self.defcon + self.saves
        )


def _sum_breakdowns(breakdowns: list["ComponentBreakdown"]) -> "ComponentBreakdown":
    """Elementwise sum across fixtures (a double gameweek, or a multi-GW
    window) - each field already carries whatever per-fixture damping
    `_match_components` applied, so this is a plain sum, not a re-weighted
    one."""
    return ComponentBreakdown(
        appearance=sum(b.appearance for b in breakdowns),
        goals=sum(b.goals for b in breakdowns),
        assists=sum(b.assists for b in breakdowns),
        bonus=sum(b.bonus for b in breakdowns),
        clean_sheet=sum(b.clean_sheet for b in breakdowns),
        cards=sum(b.cards for b in breakdowns),
        conceded=sum(b.conceded for b in breakdowns),
        defcon=sum(b.defcon for b in breakdowns),
        saves=sum(b.saves for b in breakdowns),
    )


def _match_components(
    conn: sqlite3.Connection, rates: dict, team_goals: float, opp_goals: float, damping: float = 1.0
) -> ComponentBreakdown:
    """One fixture's expected points for a player, as a real component
    breakdown (not just the summed total) - `damping` is the flat
    rotation-risk discount applied per extra match in a multi-fixture window.
    Use `.total` for the plain float every existing caller used to get."""
    probs = rates["minutes_probs"]
    effective_minutes_fraction = (probs.p_partial / 3 + probs.p_full) * damping

    appearance = expected_appearance_points(probs) * damping
    # player_share_per90 (not the accumulated player_share) - see module docstring.
    goals = team_goals * rates["player_share_per90"] * effective_minutes_fraction * rates["goals_rate"]
    # Real fix (2026-09-13, "make the optimizer smarter" pass) - assists used
    # to be a flat personal xA rate, blind to whether THIS fixture's team is
    # actually scoring more or fewer goals than a typical one (a real,
    # disclosed asymmetry vs goals, which always did respond to team_goals).
    # Mirrors the goals formula exactly: only `assisted_goal_rate` of a
    # team's real goals carry a credited assist at all (see
    # real_assisted_goal_rate), and `assist_share_per90` is this player's
    # own real share of those, the assists counterpart to
    # `player_share_per90` (see `_player_match_rates`'s own docstring for
    # both).
    assists = (
        team_goals * rates["assisted_goal_rate"] * rates["assist_share_per90"]
        * effective_minutes_fraction * rates["assists_rate"]
    )
    bonus = rates["bonus90"] * effective_minutes_fraction * bonus_fixture_factor(rates["position"], team_goals, opp_goals)
    cards = rates["shrunk_cards90"] * rates["yellow_card_rate"] * effective_minutes_fraction

    # A clean sheet is a hard 60-minute threshold, not something a partial
    # appearance earns a fraction of, so it uses p_full rather than the blended
    # minutes fraction. The goals-conceded penalty genuinely does scale with
    # time on the pitch, so that one keeps the blended fraction.
    p_sixty_plus = min(probs.p_full * damping, 1.0)
    clean_sheet = clean_sheet_probability(opp_goals) * rates["clean_sheet_pts"] * p_sixty_plus
    conceded = _goals_conceded_penalty(conn, rates["rules_season"], rates["position"], opp_goals) * min(
        effective_minutes_fraction, 1.0
    )
    # Same p_full-based weight as clean_sheet, not the blended partial fraction -
    # a threshold stat (10-12 actions in one match) needs a full match to
    # plausibly reach, same reasoning already established there.
    defcon = defcon_points_probability(rates["defcon_actions90"], rates["position"]) * rates["defcon_pts_rule"] * p_sixty_plus

    saves = float(expected_saves(opp_goals)) / 3 * rates.get("saves_pts_rule", 0) * min(effective_minutes_fraction, 1.0)

    return ComponentBreakdown(
        appearance=appearance, goals=goals, assists=assists, bonus=bonus,
        clean_sheet=clean_sheet, cards=cards, conceded=conceded, defcon=defcon, saves=saves,
    )


def _fixture_date(fixture_row) -> str:
    """Plain YYYY-MM-DD. Truncating the kickoff timestamp matters: match_date in
    match_results_history is date-only, and '2026-08-21' < '2026-08-21T19:00Z'
    compares True as a string, so an untruncated cutoff would let a match played
    the same day leak into its own prediction."""
    return (fixture_row["kickoff_time"] or "2099-01-01")[:10]


def _fixture_goals_for(conn: sqlite3.Connection, fixture_row, team_id: int) -> tuple[float, float]:
    opponent_id = fixture_row["team_a"] if fixture_row["team_h"] == team_id else fixture_row["team_h"]
    return _blended_fixture_goals(conn, fixture_row["id"], team_id, opponent_id, _fixture_date(fixture_row))


@dataclass(frozen=True)
class TeamFixtureProjection:
    team_id: int
    fixture_id: int
    event: int | None
    goals_for: float
    goals_against: float
    cs_prob: float


def team_next_fixture_projection(conn: sqlite3.Connection, team_id: int) -> TeamFixtureProjection | None:
    """Team-level slice of the real per-player pipeline (odds-blended
    Dixon-Coles via `_blended_fixture_goals`) - added so a caller comparing
    team-level clean-sheet/goals projections against an external source
    (`models/external_benchmark.py`) reads the identical numbers a player's
    own `expected_points()` would have used, rather than a second,
    independently-computed team-strength read. `None` when the team has no
    unfinished fixture on record (season over, or not yet synced)."""
    fixture_row = conn.execute(
        "SELECT id, team_h, team_a, kickoff_time, event FROM fixtures "
        "WHERE (team_h=? OR team_a=?) AND finished=0 ORDER BY event LIMIT 1",
        (team_id, team_id),
    ).fetchone()
    if fixture_row is None:
        return None
    goals_for, goals_against = _fixture_goals_for(conn, fixture_row, team_id)
    return TeamFixtureProjection(
        team_id=team_id, fixture_id=fixture_row["id"], event=fixture_row["event"],
        goals_for=goals_for, goals_against=goals_against,
        cs_prob=clean_sheet_probability(goals_against),
    )


_FLOOR_CEILING_TRIALS = 500
_FLOOR_PERCENTILE = 10
_CEILING_PERCENTILE = 90


@dataclass(frozen=True)
class OutcomeProbabilities:
    """Real threshold-crossing probabilities (2026-09-07, Phase 7.3 Part 1 -
    "better separation between BASELINE EXPECTATION and UPSIDE PROBABILITY").
    Read directly off the SAME Monte-Carlo trial array `_sampled_floor_
    ceiling` already generates for floor/ceiling (Poisson-correlated Dixon-
    Coles scorelines, `scenario_engine.py`'s own per-trial minutes-bucket/
    goals/assists/cards/bonus draws) - zero new simulation cost, these are
    just additional percentile-style reads of an array already computed.
    `prob_blank` is P(this player's real total FPL points this window <= 0)
    - a genuine "returned nothing" outcome (didn't play, or played and
    contributed no scoring/bonus/CS event), not merely "scored 0 goals".
    `prob_Nplus` is P(total >= N). These are real frequencies over
    `_FLOOR_CEILING_TRIALS` trials of the SAME already-validated simulation
    this project's season-long Monte Carlo (`scenario_engine.py`) and
    floor/ceiling already trust - not a separately-fit distribution, so
    there is no second, potentially-disagreeing probability model to keep
    in sync with the point estimate."""
    prob_blank: float
    prob_2plus: float
    prob_5plus: float
    prob_10plus: float


def _sampled_floor_ceiling(
    conn: sqlite3.Connection, rates: dict, fixtures_with_goals: list[tuple], median: float,
    effective_minutes_fraction: float, ceiling_matches: int,
) -> tuple[float, float, OutcomeProbabilities | None]:
    """Real P10/P90 from the same Monte-Carlo per-trial point model
    scenario_engine.py already uses for season-long simulation (Poisson-
    correlated Dixon-Coles scorelines, per-trial minutes-bucket/goals/
    assists/cards/bonus draws) - replaces the old flat multiplicative
    heuristic (median*0.5 floor, median*1.8+goal-upside ceiling), which this
    project's own CLAUDE.md had disclosed as "not fit to real tail-outcome
    data" since Pillar 1 Plan 1b. Falls back to that same heuristic only when
    there's no real fixture to sample from (a genuine blank gameweek) -
    fabricating a Dixon-Coles rho with no fixture to fit it from would be
    less honest than the disclosed heuristic it replaces - the third return
    value (`OutcomeProbabilities`, Phase 7.3 Part 1) is honestly `None` in
    that same fallback branch, never a fabricated probability read off a
    heuristic that was never actually simulated.

    Home/away orientation matters here and is easy to get backwards:
    `_fixture_goals_for` returns (team, opponent) goals, but
    sample_fixture_scorelines' Dixon-Coles tau correlation is asymmetric
    between the true home/away sides, not team/opponent - re-orients to
    (home, away) before sampling and back to (team, opponent) after, exactly
    like scenario_engine.py's own `_draw_fixture_for_team` does, rather than
    naively feeding team/opponent goals in as if they were home/away. Takes
    (fixture_row, (team_goals, opp_goals), fixture_rates) triples - the
    caller's own already-computed goals_pairs, reused rather than calling
    _fixture_goals_for again (each call can trigger a real Dixon-Coles refit
    on a cache miss, and this function is called once per player per squad
    build - a second redundant call site here was a real, measured perf
    regression, caught before shipping this). `fixture_rates` carries THAT
    fixture's own possibly-overridden `minutes_probs` (see
    _confirmed_bench_probs) so a confirmed-benched fixture's sampled trials
    stay consistent with the median computed for it, rather than sampling
    from the player's un-overridden season-average distribution."""
    if not fixtures_with_goals:
        floor = round(median * 0.5, 2)
        ceiling = round(median * 1.8 + _CEILING_GOAL_UPSIDE * effective_minutes_fraction * ceiling_matches, 2)
        return floor, ceiling, None

    conceded_rate = get_rule(conn, rates["rules_season"], f"scoring.goals_conceded.{rates['position']}", 0) or 0
    if rates["position"] not in ("DEF", "GKP"):
        conceded_rate = 0

    rng = np.random.default_rng()
    total = np.zeros(_FLOOR_CEILING_TRIALS)
    for f, (team_goals, opp_goals), f_rates in fixtures_with_goals:
        is_home = f["team_h"] == rates["team_id"]
        lam, mu = (team_goals, opp_goals) if is_home else (opp_goals, team_goals)

        dc_model = _get_or_fit_dc_model(conn, _fixture_date(f))
        rho = dc_model.rho if dc_model is not None else 0.0

        home_goals, away_goals = sample_fixture_scorelines(rng, lam, mu, rho, _FLOOR_CEILING_TRIALS)
        trial_team_goals, trial_opp_goals = (home_goals, away_goals) if is_home else (away_goals, home_goals)
        total = total + sample_player_trial_points(rng, f_rates, conceded_rate, trial_team_goals, trial_opp_goals)

    floor = round(float(np.percentile(total, _FLOOR_PERCENTILE)), 2)
    ceiling = round(float(np.percentile(total, _CEILING_PERCENTILE)), 2)
    n = total.shape[0]
    outcome_probs = OutcomeProbabilities(
        prob_blank=round(float(np.count_nonzero(total <= 0)) / n, 4),
        prob_2plus=round(float(np.count_nonzero(total >= 2)) / n, 4),
        prob_5plus=round(float(np.count_nonzero(total >= 5)) / n, 4),
        prob_10plus=round(float(np.count_nonzero(total >= 10)) / n, 4),
    )
    return floor, ceiling, outcome_probs


@dataclass(frozen=True)
class ExpectedPoints:
    player_id: int
    position: str
    floor: float
    median: float
    ceiling: float
    confidence: str
    expected_minutes: float
    model_version: str
    # Real component breakdown (2026-08-26, GW1-postmortem audit P0 item 1) -
    # sums to `median` MINUS `qualitative_adjustment` (before its own
    # independent rounding) by construction, see ComponentBreakdown.total -
    # `components` itself is always the pure quant read, never including the
    # qualitative bump, so a caller can still isolate "what did the quant
    # model alone say" from "what did we actually project." Every existing
    # caller that only reads the fields above is completely unaffected -
    # this is purely additive.
    components: "ComponentBreakdown | None" = None
    # Real, bounded, evidence-gated qualitative adjustment (P0 item 3, folded
    # into `median`/`floor`/`ceiling` above 2026-09-12 - see models/
    # qualitative_feed.py's own module docstring for why). Kept as its own
    # field purely for disclosure - every caller can still see how much of
    # `median` came from qualitative evidence and why, even though the
    # number itself already includes it. 0.0/None is the honest, common
    # state for almost every player - only a real PERSISTENT_TREND signal
    # ever sets these.
    qualitative_adjustment: float = 0.0
    qualitative_note: str | None = None
    # Real threshold-crossing probabilities (2026-09-07, Phase 7.3 Part 1) -
    # see OutcomeProbabilities' own docstring. `None` (never fabricated) in
    # the disclosed blank-gameweek fallback branch, where no real Monte
    # Carlo trial ever ran to read a probability off.
    outcome_probs: "OutcomeProbabilities | None" = None


@memoised_in_scope
def expected_points(
    conn: sqlite3.Connection, player_id: int, n_gw: int = 1, from_event: int | None = None
) -> ExpectedPoints:
    """Single-match expected points, with the fixture-level goals inputs averaged
    over `n_gw` unfinished fixtures (v1's `n_gw` semantics - a window of context,
    not a multi-match total). Use expected_points_window() for a genuine
    cumulative total across a window.

    `from_event` optionally targets a SPECIFIC future gameweek's fixture(s)
    instead of the default "next n_gw unfinished fixtures from right now" -
    lets a caller evaluate a candidate GAMEWEEK rather than always "today".
    Added for chip-window scheduling (optimization/chips.py) and captaincy
    evaluation (optimization/captaincy.py), both of which used to always
    evaluate "today's" squad/captain and assume it for every event under
    comparison - see CLAUDE.md's "chip selection is event-invariant"
    limitation, closed by this. Existing callers that don't pass it get the
    exact same code path as before (the `else` branch below is byte-for-byte
    unchanged), zero behavior change for them."""
    rates = _player_match_rates(conn, player_id)
    em = expected_minutes(conn, player_id)
    probs = rates["minutes_probs"]
    effective_minutes_fraction = probs.p_partial / 3 + probs.p_full

    # `fixtures.finished` stays 0 for days after the whistle, so a match already played counted as the "next" one (a
    # substitute's projection was cut for a match he had finished); FotMob's own full-time status closes that gap.
    upcoming = conn.execute(
        "SELECT id, team_h, team_a, kickoff_time, event FROM fixtures "
        "WHERE (team_h=? OR team_a=?) AND finished=0 "
        "AND NOT EXISTS (SELECT 1 FROM match_intelligence mi WHERE mi.fpl_fixture_id = fixtures.id AND mi.status = 'FULL_TIME') "
        "ORDER BY event",
        (rates["team_id"], rates["team_id"]),
    ).fetchall()
    if from_event is not None:
        fixtures = [
            f for f in upcoming
            if f["event"] is not None and from_event <= f["event"] < from_event + max(n_gw, 1)
        ]
    else:
        # Window by gameweek, not by row count, so a double gameweek contributes
        # both of its fixtures to the average rather than eating the whole n_gw budget.
        first_event = next((f["event"] for f in upcoming if f["event"] is not None), None)
        fixtures = [
            f for f in upcoming
            if first_event is None or f["event"] is None or f["event"] < first_event + max(n_gw, 1)
        ]

    if fixtures:
        goals_pairs = [_fixture_goals_for(conn, f, rates["team_id"]) for f in fixtures]
    else:
        goals_pairs = [(_LEAGUE_AVERAGE_GOALS, _LEAGUE_AVERAGE_GOALS)]

    # Per-fixture rates, overridden only when THAT SPECIFIC fixture's own
    # event has a real confirmed-benched teamsheet - see
    # _confirmed_bench_probs's own docstring - and/or a real devigged
    # anytime-goalscorer market probability exists for THAT SPECIFIC
    # player+fixture - see _market_blended_share's own docstring. Falls
    # back to the shared `rates` for the blank-gameweek case (no real
    # fixture to check).
    next_event = next((f["event"] for f in upcoming if f["event"] is not None), None)
    fixture_rates = [
        {
            **rates, "minutes_probs": _fixture_minutes_probs(
                conn, player_id, f, probs, next_event, rates.get("minutes_probs_healthy"), rates.get("shrunk_cards90"),
                rates.get("minutes_probs_later"),
            ),
            "player_share_per90": _market_blended_share(conn, player_id, f, goals_pairs[i][0], rates["player_share_per90"]),
        }
        for i, f in enumerate(fixtures)
    ] or [rates]

    if from_event is not None and len(goals_pairs) > 1:
        # from_event always targets exactly one specific gameweek in every real
        # caller (captaincy.py/chips.py's per-candidate-GW evaluation, always
        # n_gw=1) - a double gameweek's two fixtures must SUM into that
        # gameweek's real total (real FPL scoring sums both matches' points
        # before any captain multiplier applies), not collapse into one
        # averaged match-equivalent snapshot. The averaging path below is
        # correct and untouched for the from_event=None "next n_gw fixtures
        # from now" rolling context-window case (squad-building/wildcard-value
        # callers), which is deliberately a smoothed single-match-equivalent
        # signal, not a specific gameweek's total - see the module docstring.
        # len(goals_pairs)==1 (the overwhelming common case, and the blank-
        # gameweek league-average fallback) always falls through to the
        # average branch below, which is identical to summing for one item -
        # zero behavior change for every non-double-gameweek caller.
        breakdowns = [
            _match_components(conn, fixture_rates[i], tg, og) for i, (tg, og) in enumerate(goals_pairs)
        ]
        combined = _sum_breakdowns(breakdowns)
        median = combined.total
        ceiling_matches = len(goals_pairs)
    else:
        team_goals = sum(g[0] for g in goals_pairs) / len(goals_pairs)
        opp_goals = sum(g[1] for g in goals_pairs) / len(goals_pairs)
        # A rare averaged multi-fixture window (from_event=None, n_gw>1) only
        # ever has a real teamsheet for its NEAREST fixture this early - using
        # fixture_rates[0] here is exact for the overwhelmingly common
        # single-fixture case and a safe approximation for that rarer one.
        combined = _match_components(conn, fixture_rates[0], team_goals, opp_goals)
        median = combined.total
        ceiling_matches = 1

    # Deliberately not strict=True (2026-09-07 lint pass): the blank-fixture
    # fallback above sets goals_pairs to a single league-average pair while
    # fixtures stays empty ([]) - a genuine, intentional length mismatch
    # (zip's own truncate-to-shortest silently produces an empty list here,
    # which _sampled_floor_ceiling already handles). strict=True would turn
    # that legitimate blank-GW case into a crash.
    floor, ceiling, outcome_probs = _sampled_floor_ceiling(
        conn, rates, list(zip(fixtures, goals_pairs, fixture_rates)), median, effective_minutes_fraction, ceiling_matches,  # noqa: B905
    )

    # Real, bounded, evidence-gated qualitative signal (2026-08-26, P0 item 3;
    # folded into median/floor/ceiling 2026-09-12, direct and repeated user
    # instruction - see qualitative_feed.py's own module docstring for why
    # the original "never touches median" design was reversed). A real
    # failure (e.g. no player_fpl_implications rows at all, the common case)
    # must never break a live projection call; caught and left as the honest
    # zero/None default rather than raised.
    qual_adjustment = 0.0
    qual_note = None
    try:
        from fpl_agent.models.qualitative_feed import compute_qualitative_adjustment

        adjustment = compute_qualitative_adjustment(conn, player_id, combined)
        if adjustment is not None:
            qual_adjustment = adjustment.delta
            qual_note = f"{adjustment.signal} ({adjustment.direction}): {adjustment.reason}"
    except Exception:
        pass

    # The whole distribution shifts by the same real delta, not just the
    # point estimate - a positive qualitative signal that only moved
    # `median` while leaving `floor`/`ceiling` anchored to the old center
    # would be internally inconsistent (a real, evidence-earned upward
    # signal should raise the floor and ceiling too, not just the middle).
    median = median + qual_adjustment
    floor = round(floor + qual_adjustment, 2)
    ceiling = round(ceiling + qual_adjustment, 2)

    return ExpectedPoints(
        player_id=player_id, position=rates["position"], floor=floor, median=round(median, 2),
        ceiling=ceiling, confidence=em.confidence, expected_minutes=em.expected_minutes,
        model_version=MODEL_VERSION, components=combined,
        qualitative_adjustment=qual_adjustment, qualitative_note=qual_note,
        outcome_probs=outcome_probs,
    )


@dataclass(frozen=True)
class WindowExpectedPoints:
    player_id: int
    n_gw: int
    fixture_count: int
    total_median: float
    model_version: str
    # Real component breakdown across the whole window (2026-08-26, P0 item
    # 1) - additive, defaults to None so any direct-construction caller
    # (tests) that doesn't pass it is unaffected. Sums to `total_median`
    # MINUS `qualitative_adjustment`, same convention as `ExpectedPoints`.
    components: "ComponentBreakdown | None" = None
    # Real, bounded, evidence-gated qualitative adjustment - same mechanism
    # and same real fold-in as `ExpectedPoints` (2026-09-12, direct and
    # repeated user instruction: "qualitative analysis has to be the biggest
    # mover for the optimizer"). This is the field that matters most for
    # that instruction: `optimization/transfers.py`'s whole beam search
    # (every transfer/chip/strategic-plan candidate this project ranks)
    # reads `total_median` exclusively, never single-match `expected_
    # points()` - qualitative signal folded in there alone would never have
    # reached the actual optimizer at all.
    qualitative_adjustment: float = 0.0
    qualitative_note: str | None = None


@memoised_in_scope
def expected_points_window(
    conn: sqlite3.Connection, player_id: int, n_gw: int, from_event: int | None = None
) -> WindowExpectedPoints:
    """Cumulative EV across a window - correctly sums doubles, correctly zeroes blanks."""
    rates = _player_match_rates(conn, player_id)
    start = from_event if from_event is not None else _reference_event(conn)
    fixtures = conn.execute(
        "SELECT id, team_h, team_a, kickoff_time, event FROM fixtures "
        "WHERE (team_h=? OR team_a=?) AND event >= ? AND event < ? ORDER BY event",
        (rates["team_id"], rates["team_id"], start, start + n_gw),
    ).fetchall()

    breakdowns = []
    next_event = _reference_event(conn)
    seen_in_event: dict[int, int] = {}
    for fixture in fixtures:
        # Rotation damping is for the second match of a double gameweek. It used to be indexed by position in the whole
        # window, so a five-gameweek window of single fixtures damped its fifth gameweek by 0.9^4 = 34% (appearance, minutes
        # and every per-minute component), and the horizon totals shown beside moves ran about 18% under their weekly numbers.
        i = seen_in_event.get(fixture["event"], 0)
        seen_in_event[fixture["event"]] = i + 1
        team_goals, opp_goals = _fixture_goals_for(conn, fixture, rates["team_id"])
        # Only the nearest fixture(s) in a multi-GW window could plausibly
        # have a real confirmed teamsheet, or real anytime-scorer odds,
        # yet - see _confirmed_bench_probs/_market_blended_share.
        fixture_rates = {
            **rates, "minutes_probs": _fixture_minutes_probs(
                conn, player_id, fixture, rates["minutes_probs"], next_event, rates.get("minutes_probs_healthy"),
                rates.get("shrunk_cards90"), rates.get("minutes_probs_later"),
            ),
            "player_share_per90": _market_blended_share(conn, player_id, fixture, team_goals, rates["player_share_per90"]),
        }
        breakdowns.append(_match_components(
            conn, fixture_rates, team_goals, opp_goals, damping=_ROTATION_DAMPING_PER_EXTRA_MATCH ** i
        ))
    combined = _sum_breakdowns(breakdowns) if breakdowns else ComponentBreakdown(0, 0, 0, 0, 0, 0, 0, 0)
    total = combined.total

    qual_adjustment = 0.0
    qual_note = None
    try:
        from fpl_agent.models.qualitative_feed import compute_qualitative_adjustment

        adjustment = compute_qualitative_adjustment(conn, player_id, combined)
        if adjustment is not None:
            qual_adjustment = adjustment.delta
            qual_note = f"{adjustment.signal} ({adjustment.direction}): {adjustment.reason}"
    except Exception:
        pass
    total = total + qual_adjustment

    return WindowExpectedPoints(
        player_id=player_id, n_gw=n_gw, fixture_count=len(fixtures),
        total_median=round(total, 2), model_version=MODEL_VERSION, components=combined,
        qualitative_adjustment=qual_adjustment, qualitative_note=qual_note,
    )


@dataclass(frozen=True)
class CoreExpectedPoints:
    player_id: int
    position: str
    appearance: float
    goals: float
    assists: float
    cards: float
    total: float
    model_version: str
    season: str | None
    minutes_source: str


def core_expected_points(
    conn: sqlite3.Connection, player_id: int, as_of_date: str | None = None, season: str | None = None
) -> CoreExpectedPoints:
    """Team-blend-free "core" per-match points - appearance + goals + assists +
    cards - for one player, as of `as_of_date` (None = live, all data) within
    `season` (None = the live season from the `rules` table).

    Real doc-drift fix (2026-08-28, found while wiring the hierarchical-prior
    fix into the backtest harness): this docstring used to claim it's "the
    entry point the walk-forward backtest harness scores against" - it never
    actually was. `backtesting/harness.py::run_backtest` has always had its
    own separate, duplicated inline rate computation (`player_shrunk_rates`
    called directly), which is exactly why the 2026-08-28 hierarchical-prior
    fix (below, and in `player_regression.py`) had zero effect on that
    harness's own MAE until it was wired in there too, separately. The real
    caller of THIS function is `models/differentials.py`'s differential-
    heuristic scorer - unrelated to backtesting. `expected_points()`'s public
    signature is locked to (conn, player_id, n_gw), so `as_of_date` cannot be
    threaded through it; this function exists so an as-of-a-past-date path is
    reachable from outside the module without a caller having to reimplement
    the player layer.

    PASS `season` WHEN BACKTESTING. Every underlying query filters
    `season = ?`; defaulting to the live season against a real DB (which holds
    the current season's rules) would match zero rows for a replayed historical
    season - all-zero shrunk rates and a fallback minutes prior - producing a
    plausible-looking but meaningless number rather than an error.

    LEAKAGE, precisely:
    - The goals/assists/cards rates and the EMPIRICAL minutes-bucket path are
      leakage-free: every query is bounded to strictly before `as_of_date`.
    - The FALLBACK minutes path is NOT. When a player has fewer than
      _MIN_MATCHES_FOR_EMPIRICAL pre-cutoff Understat matches,
      minutes_bucket_probabilities() falls through to expected_minutes(),
      which is a LIVE-prediction function built before backtesting existed: it
      reads current `players.status`, the newest `player_stats_snapshot` row,
      and a live count of finished events, none of them date-scoped. In a
      walk-forward backtest that means early-season rounds and low-minutes
      players can leak end-of-season information into an "as of" estimate.
      `minutes_source` on the result says which path ran ("empirical" vs
      "fallback_prior") so the caller can exclude or discount those rows
      rather than silently trusting them. Making expected_minutes() itself
      date-aware was ruled out of scope - it is a pre-existing live module and
      changing it would move the live prediction path too.

    Deliberately excluded, matching what the harness can actually reconstruct
    from historical rows: bonus (Understat carries no BPS), clean sheets and
    the goals-conceded penalty (both need the opponent's blended goals
    distribution for that specific historical fixture). The goals term here
    uses the shrunk per-90 goal rate directly rather than the team-goals x
    xG-share route the live model takes, for the same reason."""
    rates = _player_match_rates(conn, player_id, as_of_date, season)
    probs = rates["minutes_probs"]
    effective_minutes_fraction = probs.p_partial / 3 + probs.p_full

    appearance = expected_appearance_points(probs)
    goals = rates["shrunk_goals90"] * effective_minutes_fraction * rates["goals_rate"]
    assists = rates["shrunk_xa90"] * effective_minutes_fraction * rates["assists_rate"]
    cards = rates["shrunk_cards90"] * effective_minutes_fraction * rates["yellow_card_rate"]

    return CoreExpectedPoints(
        player_id=player_id, position=rates["position"],
        appearance=round(appearance, 4), goals=round(goals, 4),
        assists=round(assists, 4), cards=round(cards, 4),
        total=round(appearance + goals + assists + cards, 4),
        model_version=MODEL_VERSION,
        season=rates["season"], minutes_source=probs.source,
    )
