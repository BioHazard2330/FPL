import logging
import subprocess
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import click
import numpy as np

# Windows consoles default to a legacy codepage that can't encode player
# names/news text pulled straight from the FPL API — force UTF-8 output.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from fpl_agent.alerts.engine import Alert, TerminalNotifier, configured_notifiers, deliver_pending_alerts, pending_alerts
from fpl_agent.backtesting.harness import run_backtest, save_backtest_run, score_bonus_regression, score_differentials
from fpl_agent.config import DATA_DIR, LOGS_DIR, PROJECT_ROOT, load_dotenv, load_power_config, load_storage_budget
from fpl_agent.database.backup import BACKUP_DIR, create_backup, list_backups, restore_backup, verify_backup
from fpl_agent.database.connection import get_connection
from fpl_agent.database.decisions import get_decision, latest_decision_of_type, list_decisions, log_decision
from fpl_agent.database.migrate import run_migrations
from fpl_agent.ingestion.eo_sample import _DEFAULT_SAMPLE_SIZE, sample_effective_ownership
from fpl_agent.ingestion.change_detection import (
    detect_predicted_lineup_status_changes,
    detect_start_percent_changes,
    detect_upcoming_kickoffs,
)
from fpl_agent.ingestion.cross_league_source import backfill_cross_league_priors
from fpl_agent.ingestion.football_data_source import backfill_football_data
from fpl_agent.ingestion.fotmob_results_backfill import backfill_match_results_from_fotmob
from fpl_agent.ingestion.fpl_api import FPLApiAdapter, SourceFetchError
from fpl_agent.ingestion.history_sync import sync_player_season_history
from fpl_agent.ingestion.live_rank_sample import get_live_rank_reference, sample_live_rank_reference
from fpl_agent.ingestion.livefpl_source import LiveFPLFetchError, fetch_livefpl_snapshot
from fpl_agent.ingestion.livefpl_source import SOURCE_NAME as _LIVEFPL_SOURCE_NAME
from fpl_agent.ingestion.my_team import (
    get_latest_squad,
    get_my_team_entry_id,
    get_used_chips,
    resolve_tracked_squad_ids,
    set_my_team_entry_id,
    set_tracked_squad_ids,
    sync_my_team,
)
from fpl_agent.ingestion.raw_store import prune_raw
from fpl_agent.ingestion.news_source import list_recent_news, sync_all_news_sources
from fpl_agent.ingestion.predicted_lineups_source import (
    PredictedLineupFetchError,
    get_predicted_lineup_for_squad,
    sync_predicted_lineups,
)
from fpl_agent.ingestion.lineup_probability_source import (
    LineupProbabilityFetchError,
    get_start_percent,
    sync_lineup_probabilities,
)
from fpl_agent.models.team_outlook import squad_team_outlooks
from fpl_agent.ingestion.fotmob_source import (
    FotMobFetchError,
    refresh_in_progress_matches,
    sync_match,
)
from fpl_agent.ingestion.qualitative_analysis import (
    QualitativeAnalysisError,
    apply_match_analysis,
    record_user_observation,
)
from fpl_agent.ingestion.analysis_queue import list_pending_jobs, mark_job_done_for_match_phase
from fpl_agent.models.match_discovery import discover_and_register_matches, resync_unsettled_full_time_matches
from fpl_agent.optimization.post_gw_pipeline import maybe_run_post_gw_pipeline
from fpl_agent.ingestion.odds_live_source import OddsLiveFetchError, sync_live_odds
from fpl_agent.ingestion.sync import ValidationError, run_sync, update_source_health
from fpl_agent.ingestion.understat_source import backfill_understat
from fpl_agent.logging_setup import setup_logging
from fpl_agent.scheduler.adaptive import maybe_retighten_scheduler
from fpl_agent.scheduler.cadence import recommended_cadence
from fpl_agent.scheduler.resources import check_resources
from fpl_agent.scheduler.status import assess_task_health, check_scheduler_registered
from fpl_agent.models.availability import list_availability
from fpl_agent.models.expected_points import MODEL_VERSION, expected_points, expected_points_window
from fpl_agent.models.fixtures import _reference_event, detect_blank_double_gws, live_or_reference_event
from fpl_agent.models.live_bonus import LiveBonusRow, compute_live_bonus, diff_live_rows
from fpl_agent.models.live_rank import estimate_live_rank, estimate_squad_live_points
from fpl_agent.models.scenario_engine import sample_season_scenarios
from fpl_agent.monitoring.cleanup import run_cleanup
from fpl_agent.monitoring.dashboard import generate_dashboard_html
from fpl_agent.monitoring.dashboard.context import maybe_fetch_live_payload
from fpl_agent.monitoring.doctor import run_checks
from fpl_agent.monitoring.readiness import run_readiness_checks
from fpl_agent.monitoring.source_status import get_source_health
from fpl_agent.monitoring.storage import measure_storage
from fpl_agent.optimization.build_team import (
    LockedDecisionIncomplete,
    generate_build_team_report,
    resolve_locked_constraints,
)
from fpl_agent.optimization.captaincy import captaincy_report
from fpl_agent.optimization.chips import (
    _cached_optimise_squad,
    _squad_ids_by_event,
    bench_boost_value,
    eligible_chips,
    freehit_value,
    schedule_chips,
    triple_captain_value,
    wildcard_value,
)
from fpl_agent.optimization.squad import build_player_pool, optimise_squad, pick_starting_xi
from fpl_agent.optimization.transfers import (
    best_transfer_for_player,
    build_diverse_paths,
    path_detail as _path_detail,
    recommend as recommend_transfer,
    search_transfer_sequences,
)
from fpl_agent.optimization.rate_team import rate_team


def _lower_process_priority() -> None:
    """Every `fpl` process runs at below-normal CPU priority (2026-10-13,
    direct user request: background work must not be felt while gaming).
    Child processes inherit it on Windows, so the detached `strategic-plan`
    job the sync spawns is covered too. Set FPL_NORMAL_PRIORITY=1 to opt out.
    Best-effort: a failure here must never stop a command."""
    if os.environ.get("FPL_NORMAL_PRIORITY"):
        return
    try:
        import psutil

        proc = psutil.Process()
        if sys.platform == "win32":
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            proc.nice(10)
    except Exception:
        pass


@click.group()
def cli():
    _lower_process_priority()
    load_dotenv()
    setup_logging()
    conn = get_connection()
    run_migrations(conn)
    conn.close()


@cli.command()
def doctor():
    """Run health checks: database, migrations, disk, config."""
    results = run_checks()
    for r in results:
        mark = "OK" if r.ok else "FAIL"
        click.echo(f"{r.name:<12} {mark:<5} {r.detail}")
    if not all(r.ok for r in results):
        raise SystemExit(1)


@cli.command()
def readiness():
    """Section 108 readiness gate - every check reflects live system state."""
    conn = get_connection()
    checks = run_readiness_checks(conn)
    conn.close()
    for c in checks:
        mark = "✓" if c.status == "OK" else c.status
        click.echo(f"{c.name:<24} {mark:<10} {c.detail}")


@cli.command()
def status():
    """Quick dashboard: last sync, next deadline, pending alerts, decision history."""
    conn = get_connection()

    sources = get_source_health(conn)
    last_sync = next((s.last_success for s in sources if s.source_name == "fpl_api_bootstrap"), None)

    event = conn.execute(
        "SELECT name, deadline_time_epoch FROM events WHERE deadline_time_epoch > strftime('%s','now') "
        "ORDER BY deadline_time_epoch LIMIT 1"
    ).fetchone()

    pending = len(pending_alerts(conn))
    doctor_results = run_checks()
    doctor_ok = all(c.ok for c in doctor_results)

    latest_decision = list_decisions(conn, limit=1)
    conn.close()

    click.echo(f"last sync:        {last_sync or 'never'}")
    if event:
        deadline = datetime.fromtimestamp(event["deadline_time_epoch"], timezone.utc)
        hours = (deadline - datetime.now(timezone.utc)).total_seconds() / 3600
        remaining = f"{hours:.0f}h" if hours < 48 else f"{hours / 24:.1f}d"
        click.echo(f"next deadline:    {event['name']}, {deadline.strftime('%a %d %b %H:%M')} UTC (in {remaining})")
    else:
        click.echo("next deadline:    none found")
    click.echo(f"pending alerts:   {pending}")
    click.echo(f"system health:    {'OK' if doctor_ok else 'ISSUES - run `fpl doctor`'}")
    if latest_decision:
        d = latest_decision[0]
        click.echo(f"latest decision:  #{d.id} ({d.decision_type}) {d.summary}")
    else:
        click.echo("latest decision:  none yet - run `fpl build-team`")


@cli.command()
def storage():
    """Show DB/cache/log/temp footprint vs configured budget."""
    report = measure_storage()
    click.echo(f"database   {report.db_mb:>8.2f} MB")
    click.echo(f"cache      {report.cache_mb:>8.2f} MB")
    click.echo(f"logs       {report.logs_mb:>8.2f} MB")
    click.echo(f"temp       {report.temp_mb:>8.2f} MB")
    click.echo(f"backups    {report.backups_mb:>8.2f} MB")
    click.echo("-" * 30)
    click.echo(f"total      {report.total_mb:>8.2f} MB")
    click.echo(f"target     {report.target_mb:>8.2f} MB")
    click.echo(f"max        {report.max_mb:>8.2f} MB")
    click.echo(f"status     {report.status}")


@cli.command()
def sync():
    """Fetch current FPL data (Tier 1 official API only) and persist it."""
    try:
        summary = run_sync()
    except (SourceFetchError, ValidationError) as e:
        click.echo(f"sync failed: {e}", err=True)
        raise SystemExit(1) from e
    click.echo(f"season          {summary['season']}")
    click.echo(f"teams           {summary['teams']}")
    click.echo(f"players         {summary['players']}")
    click.echo(f"fixtures        {summary['fixtures']}")
    click.echo(f"events          {summary['events']}")
    click.echo(f"price changes   {summary['price_changes']}")
    click.echo(f"ownership chg   {summary['ownership_changes']}")
    click.echo(f"stats snapshots {summary['stats_snapshots_inserted']}")
    click.echo(f"setpiece chg    {summary['setpiece_changes']}")
    click.echo(f"strength chg    {summary['strength_changes']}")
    click.echo(f"lifecycle evts  {summary['lifecycle_events']}")
    click.echo(f"setpiece evts   {summary['setpiece_events']}")
    click.echo(f"rules changed   {summary['rules_changed']}")
    click.echo(f"raw pruned      {summary['raw_files_pruned']}")
    click.echo(f"retrieved_at    {summary['retrieved_at']}")


@cli.command("sync-history")
@click.option("--limit", default=None, type=int, help="max players to fetch this run (omit for all)")
@click.option("--force", is_flag=True, help="refetch even players who already have season history")
def sync_history(limit: int | None, force: bool):
    """Fetch per-player career history (element-summary). Slow (~1 req/0.15-0.4s per
    player) and heavy on the API - separate from `fpl sync`, safe to interrupt/resume."""
    result = sync_player_season_history(limit=limit, force=force)
    click.echo(f"fetched              {result['fetched']}")
    click.echo(f"already had history  {result['already_had_history']}")
    click.echo(f"skipped (limit)      {result['limit_skipped']}")
    click.echo(f"failed               {len(result['failed'])}")
    if result["failed"]:
        click.echo(f"failed player ids: {result['failed']}")


@cli.command("sync-eo")
@click.option("--event", required=True, type=int, help="gameweek to sample (must have already locked)")
@click.option("--sample-size", default=_DEFAULT_SAMPLE_SIZE, type=int, help="target number of managers to sample")
@click.option("--force", is_flag=True, help="re-sample even if this event already has EO data")
def sync_eo(event: int, sample_size: int, force: bool):
    """Sample effective ownership (captain/triple-captain-weighted) from a bounded,
    rank-stratified slice of the top-10k Overall league for one locked gameweek.
    Heaviest network pattern in this project - separate from `fpl sync`, throttled."""
    conn = get_connection()
    try:
        result = sample_effective_ownership(conn, event=event, target_sample_size=sample_size, force=force)
    except ValueError as e:
        click.echo(f"sync-eo failed: {e}", err=True)
        raise SystemExit(1) from e
    finally:
        conn.close()

    if result["skipped"]:
        click.echo(f"event {event} already sampled - use --force to re-sample")
        return
    click.echo(f"event            {result['event']}")
    click.echo(f"sample size      {result['sample_size']}")
    click.echo(f"players sampled  {result['players_sampled']}")
    click.echo(f"managers failed  {result['managers_failed']}")


@cli.command("sync-crests")
@click.option("--force", is_flag=True, help="re-fetch every team's crest even if already cached")
def sync_crests_cmd(force: bool):
    """Real, one-time-per-team crest fetch (2026-08-29 forensic product
    redesign) - caches each real official PL badge to data/crests/ via a
    plain server-side request (no browser Referer, no 403 - see
    ingestion/crest_assets.py's own docstring for why the earlier
    text-monogram substitute existed and why this is the real fix).
    Dashboard rendering only ever reads this cache - re-run this after a
    club rebrand, not on any normal schedule."""
    from fpl_agent.ingestion.crest_assets import sync_team_crests

    conn = get_connection()
    try:
        result = sync_team_crests(conn, force=force)
    finally:
        conn.close()
    click.echo(f"fetched  {result['fetched']}")
    click.echo(f"skipped  {result['skipped']} (already cached)")
    click.echo(f"failed   {result['failed']}")
    click.echo(f"total    {result['total']} real teams")


@cli.command("sync-elite-panel")
@click.option("--season", required=True, help="e.g. 2026-27 - the season whose CURRENT standings to snapshot")
@click.option("--target-size", default=1000, type=int, help="real top-N finishers to capture")
@click.option("--force", is_flag=True, help="re-snapshot even if this season already has a panel")
def sync_elite_panel(season: str, target_size: int, force: bool):
    """Historical, skill-selected Elite-manager panel (2026-08-26,
    GW1-postmortem audit P1). Real, confirmed constraint: FPL's own
    standings endpoint is season-scoped to whatever is CURRENTLY live -
    there is no way to fetch a PAST season's final standings once a new one
    has started. Only genuinely meaningful as a real skill signal when run
    near a season's real END (a full season of performance), for use as
    the FOLLOWING season's panel - running it mid-season captures a
    live-standings cross-section, not yet a historically-earned one. See
    ingestion/elite_panel.py's own module docstring for the full account."""
    from fpl_agent.ingestion.elite_panel import snapshot_elite_panel

    conn = get_connection()
    try:
        result = snapshot_elite_panel(conn, season=season, target_size=target_size, force=force)
    finally:
        conn.close()

    if result["skipped"]:
        click.echo(f"season {season} already has a panel - use --force to re-snapshot")
        return
    click.echo(f"season       {result['season']}")
    click.echo(f"panel size   {result['panel_size']}")


@cli.command("sync-news")
@click.option("--limit", default=None, type=int, help="max new items to process this run (omit for all)")
def sync_news_cmd(limit: int | None):
    """Ingest BBC Sport + Sky Sports Premier League RSS (strong-reporter tier
    journalism, two independent sources) - real articles matched to
    players/teams by name, never auto-classified into a status change.
    Separate from `fpl sync`, opt-in."""
    conn = get_connection()
    try:
        result = sync_all_news_sources(conn, limit=limit)
    finally:
        conn.close()
    click.echo(f"fetched         {result['fetched']}")
    click.echo(f"new items       {result['new_items']}")
    click.echo(f"players linked  {result['players_linked']}")
    click.echo(f"teams linked    {result['teams_linked']}")
    for source, error in result["errors"].items():
        click.echo(f"WARNING: {source} failed: {error}", err=True)
    if result["errors"] and result["fetched"] == 0:
        raise SystemExit(1)


@cli.command("sync-leagues")
@click.option("--force", is_flag=True, help="bypass the 3-hour throttle")
def sync_leagues_cmd(force: bool):
    """Your classic mini-leagues: standings and rivals' latest locked picks (public FPL endpoints, no login)."""
    from fpl_agent.ingestion.leagues import sync_leagues

    conn = get_connection()
    try:
        result = sync_leagues(conn, force=force)
    finally:
        conn.close()
    click.echo(", ".join(f"{k} {v}" for k, v in result.items()))
    if result.get("status") == "failed":
        raise SystemExit(1)


@cli.command("sync-media")
@click.option("--force", is_flag=True, help="bypass the 30-minute throttle and fetch now")
def sync_media_cmd(force: bool):
    """Ingest the video channels (Premier League, Sky Sports PL, FPL Harry,
    Let's Talk FPL) and r/FantasyPL for the news desk. Free public Atom feeds,
    no key; each feed fails independently."""
    from fpl_agent.ingestion.media_source import sync_media

    conn = get_connection()
    try:
        result = sync_media(conn, force=force)
    finally:
        conn.close()
    if result.get("skipped"):
        click.echo("skipped: synced under 30 minutes ago (use --force)")
        return
    for source, detail in result["sources"].items():
        if "error" in detail:
            click.echo(f"{source:<26} FAILED  {detail['error']}", err=True)
        else:
            click.echo(f"{source:<26} {detail['fetched']:>3} fetched  {detail['new']:>3} new  {detail['players_linked']:>3} player links")


@cli.command("sync-live-odds")
@click.option("--force", is_flag=True, help="bypass the real app_meta freshness gate and sync now")
def sync_live_odds_cmd(force: bool):
    """Fetch live pre-match odds for upcoming fixtures (the-odds-api.com, free
    tier, requires ODDS_API_KEY - see .env.example) and match them to FPL
    fixtures. Real global cadence gate (`config/freshness.yaml`'s `odds_api`
    key) - already wired into `fpl run-scheduled` automatically; this command
    is for manual/debug use, or `--force` to bypass the gate."""
    conn = get_connection()
    try:
        result = sync_live_odds(conn, force=force)
    except OddsLiveFetchError as e:
        click.echo(f"sync-live-odds failed: {e}", err=True)
        raise SystemExit(1) from e
    finally:
        conn.close()
    if result["skipped"]:
        click.echo(f"skipped          {result['reason']}")
        return
    click.echo(f"fetched          {result['fetched']}")
    click.echo(f"matched          {result['matched']}")
    click.echo(f"unmatched        {result['unmatched']}")
    click.echo(f"failed           {result['failed']}")


@cli.command("solio-sync")
@click.option("--force", is_flag=True, help="bypass the ~4h cadence gate and fetch now")
def solio_sync_cmd(force: bool):
    """Fetch the public Solio Analytics projections snapshot
    (fpl.solioanalytics.com, no key) - an independent external-model
    benchmark, not a data dependency for our own projections. Respects
    Solio's own stated ~4h refresh cadence (`config/freshness.yaml`'s
    `solio` key) unless --force. Already wired into `fpl run-scheduled`."""
    from fpl_agent.ingestion.solio_source import sync_solio

    conn = get_connection()
    try:
        result = sync_solio(conn, force=force)
    finally:
        conn.close()
    if result.get("skipped"):
        click.echo(f"skipped: {result['reason']}")
        return
    if "error" in result:
        click.echo(f"solio-sync failed: {result['error']}", err=True)
        raise SystemExit(1)
    click.echo(f"gameweek         {result['gameweek']}")
    click.echo(f"generated_at     {result['generated_at']}")
    click.echo(f"players matched  {result['players_matched']}/{result['players_total']}")
    click.echo(f"teams            {result['teams_total']}")


@cli.command("sync-cross-competition")
@click.option("--force", is_flag=True, help="bypass the ~6h cadence gate and fetch now")
def sync_cross_competition_cmd(force: bool):
    """Fetch every real PL team's real non-PL fixtures (Champions League/
    EFL Cup/FA Cup/internationals/friendlies) from FotMob's own public
    `teams` endpoint (2026-09-12, direct user report: "champions league,
    efl cup, fa cup... pl teams play there too and they can rotate or
    injuries can happen" - confirmed this project tracked zero non-PL
    matches before this, since discovery was keyed entirely off FPL's own
    PL-only fixtures table). Respects the real ~6h cadence (`config/
    freshness.yaml`'s `cross_competition_fixtures` key) unless --force.
    Already wired into `fpl run-scheduled`. A team with no real fotmob_id
    known yet (no PL match synced for it this season) is skipped honestly,
    not guessed at - see `ingestion/fotmob_source.py::sync_match`, which
    persists that crosswalk as a free byproduct of every real PL sync."""
    from fpl_agent.ingestion.cross_competition_fixtures import sync_all_teams_other_competition_fixtures

    conn = get_connection()
    try:
        result = sync_all_teams_other_competition_fixtures(conn, force=force)
    finally:
        conn.close()
    if result.get("skipped"):
        click.echo(f"skipped: {result['reason']}")
        return
    click.echo(f"teams synced         {result['synced']}")
    click.echo(f"teams failed         {result['failed']}")
    click.echo(f"teams with no fotmob_id yet  {result['no_fotmob_id']}")


@cli.command("team-fixtures")
@click.argument("team_id", type=int)
@click.option("--upcoming-only", is_flag=True, help="hide already-finished real fixtures")
def team_fixtures_cmd(team_id: int, upcoming_only: bool):
    """Print a real team's own tracked non-PL fixtures (Champions League/
    EFL Cup/FA Cup/internationals/friendlies) - `fpl sync-cross-competition`
    populates this. Read-only, does not fetch."""
    conn = get_connection()
    try:
        team = conn.execute("SELECT id, name, fotmob_id FROM teams WHERE id=?", (team_id,)).fetchone()
        if team is None:
            click.echo(f"no team with id={team_id}", err=True)
            raise SystemExit(1)
        click.echo(f"{team['name']} (team_id={team['id']}, fotmob_id={team['fotmob_id']})")
        clause = "AND finished=0" if upcoming_only else ""
        rows = conn.execute(
            f"SELECT competition, opponent_name, is_home, kickoff_utc, finished, home_score, away_score "
            f"FROM team_other_competition_fixtures WHERE team_id=? {clause} ORDER BY kickoff_utc",
            (team_id,),
        ).fetchall()
        if not rows:
            click.echo("  (no real non-PL fixtures tracked yet - run `fpl sync-cross-competition`)")
        for r in rows:
            venue = "vs" if r["is_home"] else "at" if r["is_home"] is not None else "v"
            status = "FT" if r["finished"] else "upcoming"
            # `home_score`/`away_score` are real FotMob fields that read 0
            # even before kickoff (a real placeholder, not yet a score) -
            # only ever display them once the match has genuinely finished.
            score = f" {r['home_score']}-{r['away_score']}" if r["finished"] and r["home_score"] is not None else ""
            click.echo(f"  [{r['competition']}] {venue} {r['opponent_name']}  {r['kickoff_utc']}  {status}{score}")
    finally:
        conn.close()


@cli.command("model-benchmark")
@click.option("--top", default=10, type=int, help="how many top divergences to show")
@click.option("--min-classification", default="MATERIAL_DIVERGENCE",
              type=click.Choice(["MINOR_DIVERGENCE", "MATERIAL_DIVERGENCE", "MAJOR_OUTLIER"]))
def model_benchmark_cmd(top: int, min_classification: str):
    """Independent-model benchmark report against Solio Analytics: top
    player-projection divergences (with the component driving each),
    team-level clean-sheet/goals cross-check, and a captain/transfer-target
    cross-check against the real current decision (`analyze_transfer_decision`/
    `evaluate_captaincy` - never re-derived here, only cross-referenced). A
    divergence is reported for investigation; it never changes the decision
    layer's own verdict (see `models/external_benchmark.py`'s module
    docstring). Run `fpl solio-sync` first if no snapshot exists yet."""
    from fpl_agent.models.external_benchmark import (
        compare_captain_pick, compare_team_outlooks, compare_transfer_target,
        latest_solio_snapshot, top_divergences,
    )
    from fpl_agent.optimization.decision_analysis import analyze_transfer_decision
    from fpl_agent.optimization.locked_squad import get_locked_squad

    conn = get_connection()
    try:
        snapshot = latest_solio_snapshot(conn)
        if snapshot is None:
            click.echo("no Solio snapshot yet - run `fpl solio-sync` first", err=True)
            raise SystemExit(1)
        click.echo(f"Solio snapshot: GW{snapshot.gameweek}, generated {snapshot.generated_at}, "
                    f"retrieved {snapshot.age_hours:.1f}h ago")
        click.echo("")

        click.echo(f"--- top {top} divergences (>= {min_classification}) ---")
        for c in top_divergences(conn, n=top, min_classification=min_classification, snapshot=snapshot):
            click.echo(
                f"{c.web_name:20s} our={c.our_median:6.2f}  solio={c.solio_pr_points:6.2f}  "
                f"diff={c.absolute_diff:+6.2f} ({c.relative_diff:+.0%})  {c.classification:20s}  "
                f"driver={c.largest_driver or 'n/a'}  rank_diff={c.rank_diff}"
            )
        click.echo("")

        click.echo("--- team clean-sheet/goals cross-check ---")
        for t in compare_team_outlooks(conn, snapshot):
            if t.classification == "AGREEMENT":
                continue
            click.echo(
                f"{t.team_name:15s} our_cs={t.our_cs_prob:.0%}  solio_cs={t.solio_cs_prob:.0%}  {t.classification}"
            )
        click.echo("")

        locked = get_locked_squad(conn)
        if locked is not None:
            cap = compare_captain_pick(conn, list(locked.squad_ids), snapshot)
            solio_cap_pts = f"{cap.solio_captain_points:.2f}" if cap.solio_captain_points is not None else "n/a"
            click.echo(f"CAPTAIN   ours={cap.our_pick_name} ({cap.our_captain_points})  "
                       f"solio={cap.solio_pick_name} ({solio_cap_pts})  {cap.verdict}")
            click.echo(f"          why: {cap.why}")

            ta = analyze_transfer_decision(conn, locked)
            target_id = target_name = None
            if ta.chosen is not None:
                target_id, target_name = ta.chosen.candidate.player_in_id, ta.chosen.candidate.player_in_name
            xfer = compare_transfer_target(conn, target_id, target_name, snapshot)
            click.echo(f"TRANSFER  our decision: {ta.decision_kind} ({ta.reason[:80]})")
            click.echo(f"          vs solio: {xfer.verdict} - {xfer.why}")
    finally:
        conn.close()


@cli.command("team-news")
@click.option("--limit", default=20, type=int, help="max articles to show")
def team_news_cmd(limit: int):
    """Recent Tier 2-4 journalism (strong-reporter tier), matched to players/teams by
    name. Filter with grep for a specific player/team - matching is a best-effort
    heuristic, not a confirmed identification."""
    conn = get_connection()
    try:
        items = list_recent_news(conn, limit=limit)
    finally:
        conn.close()
    if not items:
        click.echo("no news items synced yet - run `fpl sync-news` first")
        return
    for item in items:
        players = item["players"] or "-"
        teams = item["teams"] or "-"
        published = item["published_at"] or "unknown date"
        click.echo(f"{published:25} [{item['source_tier']}] players={players} teams={teams}")
        click.echo(f"  {item['title']}")
        click.echo(f"  {item['link']}")


@cli.command("sync-predicted-lineups")
def sync_predicted_lineups_cmd():
    """Ingest fantasyfootballscout.co.uk/team-news/ (strong-reporter tier,
    free, no login, robots.txt-permitted, verified live 2026-08-21) - real
    predicted starting XIs + out/doubt/banned status per team, matched to
    players by name within their own team, never auto-classified into a
    status change. Separate from `fpl sync`, opt-in."""
    conn = get_connection()
    try:
        result = sync_predicted_lineups(conn)
    except PredictedLineupFetchError as e:
        click.echo(f"sync-predicted-lineups failed: {e}", err=True)
        raise SystemExit(1) from e
    finally:
        conn.close()
    click.echo(f"teams            {result['teams']}")
    click.echo(f"players          {result['players']}")
    click.echo(f"players matched  {result['players_matched']}")
    if result["unknown_team_codes"]:
        click.echo(f"WARNING: unrecognized team codes: {result['unknown_team_codes']}", err=True)


@cli.command("sync-lineup-probability")
def sync_lineup_probability_cmd():
    """Ingest fantasyfootballpundit.com's real per-player start-PERCENTAGE
    predicted lineups (strong-reporter tier, free, no login, robots.txt-
    permitted, verified live 2026-08-21) - a richer signal than
    `sync-predicted-lineups`'s binary starting/bench flag. Feeds
    `models/expected_minutes.py` directly where it covers a player.
    Separate from `fpl sync`, opt-in."""
    conn = get_connection()
    try:
        result = sync_lineup_probabilities(conn)
    except LineupProbabilityFetchError as e:
        click.echo(f"sync-lineup-probability failed: {e}", err=True)
        raise SystemExit(1) from e
    finally:
        conn.close()
    click.echo(f"teams            {result['teams']}")
    click.echo(f"players          {result['players']}")
    click.echo(f"players matched  {result['players_matched']}")
    if result["unknown_teams"]:
        click.echo(f"WARNING: unrecognized team names: {result['unknown_teams']}", err=True)


@cli.command("sync-match")
@click.option("--date", "date_str", default=None, help="YYYY-MM-DD, default today (UTC)")
@click.argument("home_team")
@click.argument("away_team")
def sync_match_cmd(home_team: str, away_team: str, date_str: str | None):
    """Match Intelligence Core (Pillar 4 Slice A): resolve a real FotMob match
    id for HOME_TEAM vs AWAY_TEAM (never hardcoded - looked up via FotMob's
    date-scoped fixture list), fetch its full match payload, normalize, and
    upsert Match/PlayerMatchState/TeamMatchState. Safe to re-run - the
    intended way to refresh a LIVE match's state."""
    day = datetime.strptime(date_str, "%Y-%m-%d").date() if date_str else datetime.now(timezone.utc).date()
    conn = get_connection()
    try:
        result = sync_match(conn, home_team, away_team, day)
    except FotMobFetchError as e:
        click.echo(f"sync-match failed: {e}", err=True)
        raise SystemExit(1) from e
    finally:
        conn.close()
    click.echo(f"fotmob match id   {result['fotmob_match_id']}")
    click.echo(f"status            {result['status']}")
    click.echo(f"kickoff (UTC)     {result['kickoff_utc']}")
    click.echo(f"fixture           {result['home_team']} vs {result['away_team']}")
    click.echo(f"players ingested  {result['players_ingested']} ({result['players_resolved']} resolved to FPL ids)")
    click.echo(f"team states       {result['team_states_ingested']}")


@cli.command("match-report")
@click.argument("fotmob_match_id")
def match_report_cmd(fotmob_match_id: str):
    """Print the currently-persisted structured Match Intelligence state for a
    match already synced via `fpl sync-match`. Read-only - does not fetch or
    invoke the qualitative-analysis skill (see .claude/skills/
    match-intelligence-analysis/) itself."""
    conn = get_connection()
    match = conn.execute(
        "SELECT * FROM match_intelligence WHERE fotmob_match_id=?", (fotmob_match_id,)
    ).fetchone()
    if match is None:
        click.echo(f"no match intelligence found for fotmob match id {fotmob_match_id} - run `fpl sync-match` first", err=True)
        conn.close()
        raise SystemExit(1)

    click.echo(f"MATCH  {match['competition']}  status={match['status']}  kickoff={match['kickoff_utc']}")
    click.echo(f"       home_team_id={match['home_team_id']} away_team_id={match['away_team_id']}  "
               f"score={match['home_score']}-{match['away_score']}")
    click.echo(f"       source={match['source']} retrieved_at={match['retrieved_at']}")

    team_states = conn.execute("SELECT * FROM team_match_state WHERE match_id=?", (match["id"],)).fetchall()
    click.echo(f"\nTEAM STATES ({len(team_states)})")
    for t in team_states:
        click.echo(f"  team_id={t['team_id']} formation={t['formation']} possession={t['possession_pct']} "
                   f"shots={t['shots']} xg={t['xg']}")

    if match["status"] == "FULL_TIME":
        try:
            from fpl_agent.models.match_analyst import analyse_match

            story = analyse_match(conn, match["id"])
        except Exception:
            story = None
        if story is not None:
            click.echo(f"\nMATCH ANALYST ({story['version']}) - measured from the shots below; `fpl match-story {fotmob_match_id} --draft FILE` writes these as a payload")
            click.echo(f"  {story['headline']}")
            for f in story["findings"][:10]:
                click.echo(f"  [{f['subject_type']}:{f['name']} {f['observation_type']} {f['confidence']}] {f['observed']}")
            for sub in story["subs"]:
                if sub["kind"] in ("INJURY_LINKED", "EARLY_UNEXPLAINED"):
                    click.echo(f"  SUB {sub['minute']}' {sub['off']} off: {sub['kind']} - {sub['note']}")

    player_states = conn.execute(
        "SELECT * FROM player_match_state WHERE match_id=? ORDER BY started DESC, team_id", (match["id"],)
    ).fetchall()
    click.echo(f"\nPLAYER STATES ({len(player_states)})")
    for p in player_states:
        resolved = f"player_id={p['player_id']}" if p["player_id"] else "UNRESOLVED"
        click.echo(f"  {resolved:<18} fotmob_id={p['fotmob_player_id']:<10} team_id={p['team_id']} "
                   f"started={bool(p['started'])} goals={p['goals']} shots={p['shots']} xg={p['xg']}")

    # Real gap found 2026-09-12 (direct user report: "qualitative analysis
    # after matches is fucking weak" - traced to this command never having
    # printed the one thing that makes a match reading genuinely tactical
    # rather than a box-score paraphrase: WHERE/HOW/WHEN each shot happened.
    # `match_shots.situation`/`shot_type`/`x`/`y`/`period` and `match_events`'
    # real goal/card/substitution timeline were both already synced by
    # `sync-match` and sitting unused in the DB - this is the fix, not a new
    # source. See `.claude/skills/match-intelligence-analysis/SKILL.md`'s own
    # "Shot & event detail" section, which now requires reading this.
    shots = conn.execute(
        "SELECT * FROM match_shots WHERE match_id=? ORDER BY minute", (match["id"],)
    ).fetchall()
    click.echo(f"\nSHOTS ({len(shots)}) - minute, team, player, type, situation, (x,y), xg, outcome")
    for s in shots:
        loc = f"({s['x']:.0f},{s['y']:.0f})" if s["x"] is not None and s["y"] is not None else "(?,?)"
        xg = f"{s['xg']:.2f}" if s["xg"] is not None else "?"
        click.echo(
            f"  {s['minute']:>3}' team={s['team_id']} {s['player_name']:<22} {s['shot_type'] or '?':<9} "
            f"{s['situation'] or '?':<11} {loc:<9} xg={xg} {s['outcome']}"
        )

    events = conn.execute(
        "SELECT * FROM match_events WHERE match_id=? AND event_type IN "
        "('Goal','Card','Substitution','VAR') ORDER BY minute", (match["id"],)
    ).fetchall()
    click.echo(f"\nEVENTS ({len(events)}) - real goal/card/substitution/VAR timeline")
    for e in events:
        click.echo(f"  {e['minute']:>3}' team={e['team_id']} [{e['event_type']}] {e['description']}")

    observations = conn.execute("SELECT * FROM match_observations WHERE match_id=?", (match["id"],)).fetchall()
    click.echo(f"\nOBSERVATIONS ({len(observations)})")
    for o in observations:
        click.echo(f"  [{o['observation_type']}] OBSERVED: {o['observed']}")
        if o["inferred"]:
            click.echo(f"    INFERRED: {o['inferred']}")
        if o["fpl_direction"]:
            click.echo(f"    FPL: {o['fpl_direction']} / {o['fpl_signal']} - {o['fpl_reason']}")
    if not observations:
        click.echo("  (none yet - run the match-intelligence-analysis skill)")

    implications = conn.execute("SELECT * FROM player_fpl_implications WHERE match_id=?", (match["id"],)).fetchall()
    click.echo(f"\nFPL IMPLICATIONS ({len(implications)})")
    for i in implications:
        click.echo(f"  player_id={i['player_id']} {i['direction']}/{i['signal']} - {i['reason']} [{i['phase']}]")

    summaries = conn.execute(
        "SELECT * FROM match_analysis_summary WHERE match_id=? ORDER BY phase", (match["id"],)
    ).fetchall()
    click.echo(f"\nANALYSIS SUMMARY ({len(summaries)})")
    for s in summaries:
        tag = "" if s["phase"] == "FULL_TIME" else "  [PROVISIONAL]"
        click.echo(f"  [{s['phase']}]{tag} {s['headline']}")
        if s["uncertainties"]:
            click.echo(f"    uncertain: {s['uncertainties']}")

    player_states = conn.execute(
        "SELECT * FROM player_qualitative_state WHERE match_id=?", (match["id"],)
    ).fetchall()
    click.echo(f"\nPLAYER QUALITATIVE STATE ({len(player_states)})")
    for p in player_states:
        click.echo(f"  player_id={p['player_id']} role={p['role']} signal={p['tactical_signal']} outlook={p['fpl_outlook']} confidence={p['confidence']}")

    team_states = conn.execute(
        "SELECT * FROM team_qualitative_state WHERE match_id=?", (match["id"],)
    ).fetchall()
    click.echo(f"\nTEAM QUALITATIVE STATE ({len(team_states)})")
    for t in team_states:
        click.echo(f"  team_id={t['team_id']} tactical={t['tactical_signal']} attack={t['attacking_signal']} defence={t['defensive_signal']}")
        if t["key_observation"]:
            click.echo(f"    key observation: {t['key_observation']}")

    user_obs = conn.execute(
        "SELECT * FROM user_observations WHERE match_id=? ORDER BY created_at", (match["id"],)
    ).fetchall()
    click.echo(f"\nUSER OBSERVATIONS ({len(user_obs)})")
    for u in user_obs:
        click.echo(f"  [{u['subject_type']}:{u['subject_id']}] {u['sentiment'] or ''} {u['note']}")

    conn.close()


@cli.command("match-story")
@click.argument("fotmob_match_id")
@click.option("--json", "as_json", is_flag=True, help="print the whole story as JSON")
@click.option("--draft", "draft_path", type=click.Path(), default=None, help="write the findings as a match-analyze payload to this file")
def match_story_cmd(fotmob_match_id: str, as_json: bool, draft_path: str | None):
    """The Match Analyst's reading of a finished match (models/match_analyst.py):
    score timeline, deserved result, chances by situation and game state,
    classified substitutions, and ranked findings, all from stored rows. Use it
    as the scaffold for the match-intelligence-analysis skill: what it cannot
    see (why a manager did something) is what the skill adds."""
    import json

    from fpl_agent.models.match_analyst import analyse_match, draft_payload, store_story

    conn = get_connection()
    try:
        row = conn.execute("SELECT id FROM match_intelligence WHERE fotmob_match_id = ?", (fotmob_match_id,)).fetchone()
        if row is None:
            click.echo(f"no match intelligence found for fotmob match id {fotmob_match_id}", err=True)
            raise SystemExit(1)
        story = analyse_match(conn, row["id"])
        if story is None:
            click.echo("match is not FULL_TIME or has no score yet", err=True)
            raise SystemExit(1)
        store_story(conn, story)
        conn.commit()
    finally:
        conn.close()
    if draft_path:
        with open(draft_path, "w", encoding="utf-8") as f:
            json.dump(draft_payload(story), f, ensure_ascii=False, indent=2)
        click.echo(f"draft written to {draft_path}")
    if as_json:
        click.echo(json.dumps(story, ensure_ascii=False, indent=2))
        return
    click.echo(story["headline"])
    d = story["deserved"]
    if d:
        click.echo(f"deserved: home {d['home_win']:.0%} / draw {d['draw']:.0%} / away {d['away_win']:.0%}  (xPts {d['home_points']:.1f} - {d['away_points']:.1f}, actual {d['actual_home_points']} - {d['actual_away_points']})")
    for g in story["timeline"]:
        tag = " (own goal)" if g["own_goal"] else " (penalty)" if g["penalty"] else ""
        click.echo(f"  {g['minute']:>3}' {g['side']:<4} {g['score'][0]}-{g['score'][1]}{tag}")
    click.echo("substitutions")
    for s in story["subs"]:
        click.echo(f"  {s['minute']:>3}' {s['side']:<4} {s['on']} for {s['off']}  [{s['kind']}] {s['note']}")
    click.echo("findings")
    for f in story["findings"]:
        click.echo(f"  [{f['subject_type']}:{f['subject_id']} {f['observation_type']} {f['confidence']}] {f['observed']}")
        if f["inferred"]:
            click.echo(f"      -> {f['inferred']}")
    click.echo(f"uncertain: {story['uncertainties']}")


@cli.command("backfill-stories")
@click.option("--force", is_flag=True, help="rebuild every story, not only missing or stale ones")
def backfill_stories_cmd(force: bool):
    """Build the Match Analyst story for every finished match that lacks a current one."""
    from fpl_agent.models.match_analyst import refresh_stories

    conn = get_connection()
    try:
        click.echo(f"stories built: {refresh_stories(conn, force=force)}")
    finally:
        conn.close()


@cli.command("streak-study")
def streak_study_cmd():
    """How much a two-match streak moves the next match, from the Understat history.
    The qualitative adjustment fractions in models/qualitative_feed.py come from this."""
    from fpl_agent.backtesting.streak_calibration import streak_table, suggested_fraction

    conn = get_connection()
    try:
        table = streak_table(conn)
    finally:
        conn.close()
    click.echo(f"player-match pairs: {table['pairs']}; shrink m: {table['shrink']}")
    for r in table["rows"]:
        if r["ratio"] is None:
            click.echo(f"  {r['signal']:<12} {r['direction']:<9} n={r['n']:<5} too few  ({r['streak']})")
            continue
        click.echo(
            f"  {r['signal']:<12} {r['direction']:<9} n={r['n']:<5} realised/baseline {r['ratio']:.3f}  90% [{r['ci'][0]:.3f}, {r['ci'][1]:.3f}]  "
            f"data-supported adjustment {suggested_fraction(r):.2f}  ({r['streak']})"
        )


@cli.command("signal-reliability")
def signal_reliability_cmd():
    """Which football signals persist from one match to the next (models/signal_reliability.py)."""
    from fpl_agent.models.signal_reliability import reliability

    conn = get_connection()
    try:
        rel = reliability(conn)
    finally:
        conn.close()
    for name, m in sorted(rel["metrics"].items(), key=lambda kv: -(kv[1]["r"] or -9)):
        r = "   n/a" if m["r"] is None else f"{m['r']:+.3f}"
        ci = "" if m["ci"] is None else f"[{m['ci'][0]:+.2f}, {m['ci'][1]:+.2f}]"
        click.echo(f"  {m['label']:<42} r={r} {ci:<16} n={m['n']:<6} {m['verdict']:<10} {m['source']}")


@cli.command("pundit-board")
@click.option("--position", type=click.Choice(["GKP", "DEF", "MID", "FWD"]), default=None)
@click.option("--player", "player_name", default=None, help="one player's read by web name")
@click.option("--top", default=12, show_default=True)
def pundit_board_cmd(position, player_name, top):
    """The pundit's first look: how each player is doing and how his team is functioning, and who he would sign."""
    from fpl_agent.models.pundit_engine import build_board

    conn = get_connection()
    try:
        board = build_board(conn)
    finally:
        conn.close()
    players = list(board["players"].values())
    click.echo(f"last {len(board['events'])} gameweeks: GW{board['events'][0]}-{board['events'][-1]}, newest weighted most")
    if player_name:
        for j in (p for p in players if p["name"].lower() == player_name.lower()):
            verdict = "would sign" if j["approved"] else "would not sign"
            click.echo(f"{j['name']} {j['position']} £{j['price']}m  {j['label']} ({j['score']})  {verdict}")
            for r in j["reasons"]:
                click.echo(f"  - {r}")
        return
    for pos in [position] if position else ["GKP", "DEF", "MID", "FWD"]:
        group = sorted((p for p in players if p["position"] == pos and p["score"] is not None), key=lambda p: -p["score"])
        click.echo(f"\n{pos}")
        for j in group[:top]:
            mark = "sign" if j["approved"] else "no  "
            click.echo(f"  {mark} {j['name']:<16} £{j['price'] or 0:<5} {j['label']:<13} {j['score']:5.1f}  "
                       f"form {j['player']:5.1f}  unit {j['unit']:5.1f}  starts {j['starts']}/{j['team_matches']}")


@cli.command("pundit-ledger")
def pundit_ledger_cmd():
    """The pundit's signings and refusals each gameweek against what they then scored."""
    from fpl_agent.models.pundit_engine import backfill_ledger, freeze_for_next, ledger

    conn = get_connection()
    try:
        freeze_for_next(conn)
        backfill_ledger(conn)
        out = ledger(conn)
    finally:
        conn.close()
    for w in out["weeks"]:
        parts = "  ".join(f"{g} {w[g]['vs_projection']:+.2f} (n {w[g]['n']})" for g in ("signed", "refused", "not playing") if w[g]["n"])
        click.echo(f"GW{w['event']:>2} [{w['source']}]  {parts}")
    t = out["total"]
    click.echo(f"total vs frozen projection: signed {t['signed']['vs_projection']}, refused {t['refused']['vs_projection']}, "
               f"not playing {t['not playing']['vs_projection']}; signed ahead of refused in {t['weeks_signed_ahead']} of {t['weeks']} weeks")


@cli.command("gate-ledger")
def gate_ledger_cmd():
    """Each buy gate's held-back players against their frozen projections, beside the candidates no gate touched."""
    from fpl_agent.models.gate_ledger import freeze_for_next, score

    conn = get_connection()
    try:
        freeze_for_next(conn)
        out = score(conn)
    finally:
        conn.close()
    for name, g in sorted(out["gates"].items(), key=lambda kv: kv[1]["vs_projection"]):
        click.echo(f"{name:<26} {g['vs_projection']:+.2f} vs projection  (n {g['n']}, {g['weeks']} weeks)")


@cli.command("week-plan-refresh")
def week_plan_refresh_cmd():
    """Rebuild the stored week plan if anything (a result, a squad change, news, the clock) says it is out of date."""
    from fpl_agent.optimization.week_plan import refresh_week_plan_if_needed

    conn = get_connection()
    try:
        reason = refresh_week_plan_if_needed(conn)
    finally:
        conn.close()
        (DATA_DIR / "week_plan_refresh.started").unlink(missing_ok=True)
    click.echo(f"rebuilt: {reason}" if reason else "plan is current")


@cli.command("start-calibration")
def start_calibration_cmd():
    """Whether the start-percentage feed's readings match who then started (models/start_calibration.py)."""
    from fpl_agent.models.start_calibration import calibration

    conn = get_connection()
    try:
        out = calibration(conn)
    finally:
        conn.close()
    click.echo(f"{out['pairs']} readings paired with a finished match")
    for b in out["bands"]:
        rate = "   n/a" if b["rate"] is None else f"{b['rate'] * 100:5.1f}%"
        click.echo(f"  reading {b['band']:<8} n={b['n']:<5} started {rate}")
    rules = out.get("rules")
    if rules:
        click.echo(f"60+ minutes, Brier on {rules['n']} pairs (realised {rules['played_60'] * 100:.0f}%): record {rules['record']}, reading {rules['reading']}, blend in use {rules['blend']}, old discount {rules['old_discount']}")


@cli.command("gw-skill")
@click.option("--event", type=int, default=None, help="gameweek (default: the latest one with settled predictions)")
def gw_skill_cmd(event):
    """How good the projections were for one finished gameweek (models/gw_skill.py)."""
    from fpl_agent.models.gw_skill import gameweek_skill

    conn = get_connection()
    try:
        if event is None:
            row = conn.execute(
                "SELECT MAX(event) AS e FROM prediction_outcomes WHERE actual_points IS NOT NULL AND model_version IS NOT NULL "
                "GROUP BY model_version ORDER BY COUNT(*) DESC LIMIT 1"
            ).fetchone()
            event = row["e"] if row else None
        out = gameweek_skill(conn, event) if event is not None else None
    finally:
        conn.close()
    if out is None:
        click.echo("no settled gameweek with enough predictions")
        return
    for k, v in out.items():
        click.echo(f"  {k:<30} {v}")


@cli.command("component-skill")
@click.option("--event", type=int, default=None, help="one gameweek (default: every settled one)")
@click.option("--contenders", is_flag=True, help="only the 150 highest projections of each gameweek")
def component_skill_cmd(event, contenders):
    """Predicted against realised points for each part of the projection, by position (models/component_skill.py)."""
    from fpl_agent.models.component_skill import component_report

    conn = get_connection()
    try:
        out = component_report(conn, event)
    finally:
        conn.close()
    rows = out["contenders" if contenders else "all"]
    if not rows:
        click.echo("no settled prediction with its parts recorded yet (parts are frozen at each deadline from 2026-10-29)")
        return
    click.echo(f"gameweeks {out['events']}  player-gameweeks {out['players']}")
    for r in rows:
        click.echo(f"  {r['position']:<4} {r['part']:<12} n={r['n']:<4} predicted {r['predicted']:>6.2f}  actual {r['actual']:>6.2f}  gap {r['gap']:+.2f}")


@cli.command("sheet-study")
def sheet_study_cmd():
    """Whether a bench seat or an omission from the squad carries to the next match (models/sheet_study.py)."""
    from fpl_agent.models.sheet_study import sheet_study

    conn = get_connection()
    try:
        out = sheet_study(conn)
    finally:
        conn.close()
    click.echo("regulars, by role last match -> next match")
    for g in out["groups"]:
        click.echo(
            f"  {g['role']:<18} n={g['n']:<4} started {g['started'] * 100:4.0f}%  60+ {g['played_60'] * 100:4.0f}%  "
            f"model {g['model_60'] * 100:4.0f}%  shrunk ratio {g['shrunk_ratio']}"
        )
    click.echo(f"factor in use: {out['factor_in_use']}")


@cli.command("price-model")
@click.option("--refit", is_flag=True, help="refit on the stored history now instead of reading the stored fit")
@click.option("--top", default=8, help="players shown for tonight's likeliest rises and falls")
def price_model_cmd(refit: bool, top: int):
    """Tonight's price-change probabilities (models/price_model.py), fitted on this database's own transfer and price history."""
    from fpl_agent.models import price_model

    conn = get_connection()
    try:
        if refit or price_model.model(conn) is None:
            price_model.fit_and_store(conn)
        summary = price_model.summary(conn)
        if summary is None:
            click.echo("not enough stored history to fit a price model")
            return
        click.echo(f"fitted {summary['fitted_at']} on {summary['rows']} player-nights; features {', '.join(summary['features'])}")
        for name, m in summary["models"].items():
            if m is None:
                click.echo(f"  {name}: too few events to fit")
                continue
            auc = f"{m['auc']:.3f}" if m["auc"] is not None else "n/a"
            skill = f"{m['skill']:+.3f}" if m["skill"] is not None else "n/a"
            click.echo(f"  {name}: {m['events']} nights with a move in the history; held out {m['nights']} player-nights with {m['holdout_events']} moves: AUC {auc}, Brier skill {skill} -> {'used' if m['usable'] else 'not used'}")
        names = {r["id"]: r["web_name"] for r in conn.execute("SELECT id, web_name FROM players")}
        tonight = price_model.tonight(conn)
        for key in ("p_rise", "p_fall"):
            ranked = sorted(((pid, v[key]) for pid, v in tonight.items() if v.get(key) is not None), key=lambda kv: -kv[1])[:top]
            if ranked:
                click.echo(f"  {key}: " + ", ".join(f"{names.get(pid, pid)} {p:.0%}" for pid, p in ranked))
    finally:
        conn.close()


@cli.command("analysis-queue")
@click.option("--pending/--all", default=True, help="show only pending/processing jobs (default) or every job ever created")
def analysis_queue_cmd(pending: bool):
    """List qualitative-analysis jobs (matchday-autonomy pass, 2026-08-22) -
    the zero-cost queue FULL_TIME/HALFTIME detection writes to automatically
    (see `fpl live-match-poll`/`fpl run-scheduled`). No LLM call happens
    here or anywhere in this project's own Python runtime - this command
    only surfaces what's waiting for the next real Claude Code session's
    qualitative-analysis skill + `fpl match-analyze` to actually process.
    Also run automatically at the start of every Claude Code session for
    this project (`.claude/hooks/queue_check.py`) so a pending job is never
    silently missed."""
    conn = get_connection()
    from fpl_agent.ingestion.analysis_queue import supersede_stale_halftime_jobs
    supersede_stale_halftime_jobs(conn)
    if pending:
        jobs = list_pending_jobs(conn)
    else:
        rows = conn.execute(
            "SELECT j.id, j.match_id, j.phase, j.status, j.evidence_summary, j.created_at, "
            "mi.fotmob_match_id, mi.kickoff_utc, ht.name AS home_name, at.name AS away_name "
            "FROM qualitative_analysis_jobs j "
            "JOIN match_intelligence mi ON mi.id = j.match_id "
            "JOIN teams ht ON ht.id = mi.home_team_id JOIN teams at ON at.id = mi.away_team_id "
            "ORDER BY j.created_at"
        ).fetchall()
        from fpl_agent.ingestion.analysis_queue import AnalysisJob
        jobs = [
            AnalysisJob(
                id=r["id"], match_id=r["match_id"], fotmob_match_id=r["fotmob_match_id"], phase=r["phase"],
                status=r["status"], evidence_summary=r["evidence_summary"], created_at=r["created_at"],
                home_name=r["home_name"], away_name=r["away_name"], kickoff_utc=r["kickoff_utc"],
            )
            for r in rows
        ]
    conn.close()
    if not jobs:
        click.echo("no pending qualitative-analysis jobs" if pending else "no qualitative-analysis jobs recorded yet")
        return
    for j in jobs:
        click.echo(
            f"job={j.id:<4} [{j.status:<10}] {j.phase:<10} {j.home_name} v {j.away_name} "
            f"(fotmob={j.fotmob_match_id})  {j.evidence_summary or ''}"
        )
        click.echo(
            f"           -> fpl match-report {j.fotmob_match_id}   "
            + (f"(full time: `fpl match-story {j.fotmob_match_id} --draft <path.json>` writes the analyst's findings as the payload to review)   " if j.phase.upper() == "FULL_TIME" else "")
            + f"then write the skill's JSON and run: fpl match-analyze {j.fotmob_match_id} "
            f"--phase {j.phase.lower()} --file <path.json>"
        )


@cli.command("post-gw-pipeline")
def post_gw_pipeline_cmd():
    """Manually trigger the deterministic post-GW pipeline check
    (automation-lifecycle pass, 2026-08-22) - the exact same
    `maybe_run_post_gw_pipeline` call `fpl run-scheduled`/`fpl
    live-match-poll` already fire automatically once a real gameweek
    finishes (see `models/gw_lifecycle.py` for the real guard against
    declaring one finished on incomplete/degraded data). No network sync
    happens here - this is a real, network-free entry point into the
    pipeline itself, useful for manual/scripted invocation and for testing
    the pipeline in isolation from the regular sync cycle."""
    conn = get_connection()
    try:
        result = maybe_run_post_gw_pipeline(conn)
    finally:
        conn.close()
    if result is None:
        click.echo("no-op - the real lifecycle state doesn't currently need the post-GW pipeline")
        return
    click.echo(f"ran={result.ran} event={result.event} reason={result.reason} decision_id={result.decision_id}")
    if result.ran:
        try:
            _write_dashboard()
            click.echo("dashboard regenerated")
        except Exception as e:
            click.echo(f"dashboard regen failed: {e}", err=True)


@cli.command("match-analyze")
@click.argument("fotmob_match_id")
@click.option("--phase", required=True, type=click.Choice(["pre_match", "live", "halftime", "full_time"], case_sensitive=False))
@click.option("--file", "payload_path", required=True, type=click.Path(exists=True), help="JSON payload written by the match-intelligence-analysis skill")
def match_analyze_cmd(fotmob_match_id: str, phase: str, payload_path: str):
    """Persist a qualitative analysis payload (Pillar 4 Slice A2). The single
    validated write path the LLM skill uses - never raw SQL from the skill
    itself. Idempotent per (match, phase); a full_time write is refused
    unless the match has genuinely finished. Marks the matching
    analysis-queue job (if one exists - matchday-autonomy pass, 2026-08-22)
    'done', closing the loop that job's automatic creation started.

    Real automation-chain closer (2026-08-28, direct user requirement:
    "when Claude later completes the queued analysis... automatic
    invalidation -> decision recomputation if material -> strategic plan
    recomputation if material -> snapshot update -> browser update" - this
    is the ONLY intentionally manual step in the whole pipeline, so
    everything downstream of it firing must be automatic the instant it
    does). `apply_match_analysis` now emits a real `change_events` row for
    each material (medium+ confidence, non-neutral) finding -
    `_maybe_trigger_strategic_plan_recompute` (the SAME function
    `run-scheduled` already uses, unchanged) reads exactly that, so a
    genuinely material qualitative finding fires the real detached
    background strategic-plan recompute right now rather than waiting for
    the next unrelated scheduled tick. The dashboard (which already
    re-evaluates `analyze_transfer_decision`/`analyze_captain_decision`
    live on every regen, no beam search needed) and `live_snapshot.json`
    regenerate right after, so the open browser tab picks up the change on
    its own next poll/reload - no `fpl dashboard` required by hand. Only
    runs this extra (real, ~1min) work when at least one material event
    was actually written - a PRE_MATCH/LIVE/HALFTIME write, or a FULL_TIME
    write with no material implications, stays cheap exactly as before."""
    import json

    with open(payload_path, encoding="utf-8") as f:
        payload = json.load(f)

    conn = get_connection()
    match = conn.execute("SELECT id FROM match_intelligence WHERE fotmob_match_id=?", (fotmob_match_id,)).fetchone()
    if match is None:
        click.echo(f"match-analyze failed: no match intelligence found for fotmob match id {fotmob_match_id}", err=True)
        conn.close()
        raise SystemExit(1)
    try:
        result = apply_match_analysis(conn, match["id"], phase.upper(), payload)
    except QualitativeAnalysisError as e:
        click.echo(f"match-analyze failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e
    mark_job_done_for_match_phase(conn, match["id"], phase.upper())
    click.echo(f"phase                  {result['phase']}")
    click.echo(f"observations written   {result['observations_written']}")
    click.echo(f"implications written   {result['implications_written']}")
    click.echo(f"player states written  {result['player_states_written']}")
    click.echo(f"team states written    {result['team_states_written']}")
    click.echo(f"material change events {result['change_events_written']}")

    if result["change_events_written"] > 0:
        try:
            auto_reason = _maybe_trigger_strategic_plan_recompute(conn)
            if auto_reason:
                click.echo(f"strategic-plan recompute triggered: {auto_reason}")
        except Exception as e:
            click.echo(f"strategic-plan auto-trigger failed (not fatal): {e}", err=True)
        conn.close()
        try:
            _write_dashboard()
            click.echo("dashboard + live snapshot regenerated")
        except Exception as e:
            click.echo(f"dashboard regen failed (not fatal): {e}", err=True)
    else:
        conn.close()


@cli.command("match-note")
@click.option("--player", "player_id", type=int, default=None, help="player id (mutually exclusive with --team)")
@click.option("--team", "team_id", type=int, default=None, help="team id (mutually exclusive with --player)")
@click.option("--sentiment", type=click.Choice(["positive", "negative", "neutral"]), default=None)
@click.option("--note", required=True, help="free-text observation")
@click.option("--match", "fotmob_match_id", default=None, help="fotmob match id, if this note is about a specific match")
@click.option("--phase", "phase_label", default=None, help="free-text phase label, e.g. 'second half'")
def match_note_cmd(player_id: int | None, team_id: int | None, sentiment: str | None, note: str, fotmob_match_id: str | None, phase_label: str | None):
    """Record a real USER_OBSERVATION - never merged into AI-authored
    analysis (Pillar 4 Slice A2, the seed of the future My Football View)."""
    if (player_id is None) == (team_id is None):
        click.echo("match-note failed: pass exactly one of --player or --team", err=True)
        raise SystemExit(1)
    subject_type, subject_id = ("player", player_id) if player_id is not None else ("team", team_id)

    conn = get_connection()
    match_id = None
    if fotmob_match_id is not None:
        match = conn.execute("SELECT id FROM match_intelligence WHERE fotmob_match_id=?", (fotmob_match_id,)).fetchone()
        if match is None:
            click.echo(f"match-note failed: no match intelligence found for fotmob match id {fotmob_match_id}", err=True)
            conn.close()
            raise SystemExit(1)
        match_id = match["id"]

    try:
        obs_id = record_user_observation(conn, subject_type, subject_id, note, sentiment=sentiment, match_id=match_id, phase=phase_label)
    except QualitativeAnalysisError as e:
        click.echo(f"match-note failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e
    conn.close()
    click.echo(f"recorded USER_OBSERVATION #{obs_id}")


@cli.command("predicted-lineups")
@click.option("--squad", required=True, help="comma-separated player ids (from fpl build-squad)")
def predicted_lineups_cmd(squad: str):
    """Latest predicted-XI/injury-doubt read for a specific squad, from
    `fpl sync-predicted-lineups`'s last run. A player id absent below means
    no signal, not confirmed anything - see the module docstring."""
    player_ids = [int(x) for x in squad.split(",")]
    conn = get_connection()
    try:
        lineup = get_predicted_lineup_for_squad(conn, player_ids)
        names = {
            row["id"]: row["web_name"]
            for row in conn.execute(
                f"SELECT id, web_name FROM players WHERE id IN ({','.join('?' * len(player_ids))})", player_ids
            ).fetchall()
        }
    finally:
        conn.close()
    if not lineup:
        click.echo("no predicted-lineup data synced yet - run `fpl sync-predicted-lineups` first")
        return
    for pid in player_ids:
        name = names.get(pid, f"id={pid}")
        info = lineup.get(pid)
        if info is None:
            click.echo(f"{name:20} no signal (not matched in latest sync)")
            continue
        doubt = f" ({info['doubt_percent']}%)" if info["doubt_percent"] is not None else ""
        click.echo(f"{name:20} {info['team_short']:4} {info['status']}{doubt}")


@cli.command("team-outlook")
@click.option("--squad", required=True, help="comma-separated player ids (from fpl build-squad)")
def team_outlook_cmd(squad: str):
    """Real per-team qualitative read for every club your squad touches - real
    squad-turnover ratio (who actually left, minutes-weighted), recent Tier 2-4
    news, and the predicted-lineup source's own latest team-news paragraph.
    "Be an automatic football pundit" (2026-08-21) - every field here traces to
    a DB row already synced, nothing generated."""
    player_ids = [int(x) for x in squad.split(",")]
    conn = get_connection()
    try:
        outlooks = squad_team_outlooks(conn, player_ids)
    finally:
        conn.close()
    for o in outlooks:
        click.echo(f"{o.team_name}")
        click.echo(f"  squad churn: {o.churn_label}")
        if o.formation:
            click.echo(f"  predicted formation: {o.formation}")
        if o.manager_change:
            click.echo(f"  {o.manager_change}")
        if o.lineup_news:
            click.echo(f"  latest: {o.lineup_news}")
        for n in o.recent_news:
            click.echo(f"  news [{n['source_tier']}] {n['title']}")
        if o.tactics.note:
            click.echo(f"  tactical pattern: {o.tactics.note}")
        else:
            click.echo(
                f"  tactical pattern: {o.tactics.matches_observed} real matches, "
                f"formation {o.tactics.most_common_formation or '?'}, "
                f"rotation rate {o.tactics.starting_xi_rotation_rate}, "
                f"avg first sub {o.tactics.avg_first_substitution_minute}'"
            )
        if o.qualitative:
            if o.qualitative.current_tactical_signal:
                click.echo(f"  post-match read: {o.qualitative.current_tactical_signal}")
            for t in o.qualitative.trends:
                click.echo(f"    [{t.signal}] {t.label} (currently {t.current_direction}, n={t.sample_size})")
        click.echo()


@cli.command("player-intelligence")
@click.argument("player_id", type=int)
def player_intelligence_cmd(player_id: int):
    """Persistent Player Intelligence (2026-08-22) - the current post-match
    qualitative snapshot (Slice A2) plus a real per-signal trend
    (NEW_SIGNAL/PERSISTENT_TREND/REVERSAL/NOISE) computed over that
    player's own match_observations history. Empty output means no
    qualitative analysis has been run for this player yet - run
    `fpl match-analyze` for a real finished match first."""
    from fpl_agent.models.player_intelligence import player_intelligence

    conn = get_connection()
    try:
        pi = player_intelligence(conn, player_id)
    except ValueError as e:
        click.echo(f"player-intelligence failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e
    conn.close()

    click.echo(f"{pi.web_name} (player_id={pi.player_id})")
    if pi.current_role:
        click.echo(f"  role: {pi.current_role}")
        click.echo(f"  tactical signal: {pi.current_tactical_signal}")
        click.echo(f"  FPL outlook: {pi.current_fpl_outlook} (confidence={pi.current_confidence})")
        click.echo(f"  as of match_id={pi.last_match_id}, generated {pi.generated_at}")
    else:
        click.echo("  no qualitative analysis recorded yet")
    if pi.trends:
        click.echo("  trends:")
        for t in pi.trends:
            click.echo(f"    [{t.signal}] {t.label} - currently {t.current_direction} (n={t.sample_size}, history={t.history})")


@cli.command("manager-intelligence")
@click.argument("team_id", type=int)
def manager_intelligence_cmd(team_id: int):
    """Real, evidence-based team-level tactical-pattern profile (2026-08-22) -
    formation frequency, starting-XI rotation rate, average first-substitution
    minute, aggregated across that team's own real match history. Not a named
    manager profile (no source gives manager identity separate from the team) -
    see the module docstring for why. A real manager change (`fpl
    manager-changes`) invalidates this profile's historical continuity."""
    from fpl_agent.models.manager_intelligence import manager_intelligence

    conn = get_connection()
    try:
        mi = manager_intelligence(conn, team_id)
    except ValueError as e:
        click.echo(f"manager-intelligence failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e
    conn.close()

    click.echo(f"{mi.team_name} (team_id={mi.team_id}) - {mi.matches_observed} real FULL_TIME match(es) observed")
    if mi.note:
        click.echo(f"  {mi.note}")
        return
    click.echo(f"  most common formation: {mi.most_common_formation}")
    for formation, count in sorted(mi.formation_frequency.items(), key=lambda kv: -kv[1]):
        click.echo(f"    {formation}: {count}")
    click.echo(f"  starting XI rotation rate: {mi.starting_xi_rotation_rate} (0.0=never changes, 1.0=fully different every match)")
    click.echo(f"  avg first substitution minute: {mi.avg_first_substitution_minute}")


@cli.command("decision-fusion")
@click.option("--squad", required=True, help="comma-separated player ids (from fpl build-squad)")
@click.option("--bank", default=None, type=int, help="bank in tenths of a million (for transfer fusion; omitted = transfer fusion skipped)")
def decision_fusion_cmd(squad: str, bank: int | None):
    """Model vs Football Intelligence vs My View - captain AND transfer
    decisions (2026-08-22 captain, 2026-08-26 transfer). Rule-based, never
    an arbitrary score: shows the quant model's pick, the qualitative read's
    pick (only when a real PERSISTENT trend exists, not a one-match blip),
    and your own recorded observation (`fpl match-note`), then a verdict -
    MODEL_WINS / QUALITATIVE_WINS / UNDECIDED / INSUFFICIENT_EVIDENCE - with
    a real, disclosed reason. Never auto-resolves a genuine disagreement with
    your own recorded view (recommend only, per this project's standing rule)."""
    from fpl_agent.models.decision_fusion import compare_captain_views, compare_transfer_views

    player_ids = [int(x) for x in squad.split(",")]
    conn = get_connection()
    try:
        comparison = compare_captain_views(conn, player_ids)
        transfer_comparison = compare_transfer_views(conn, player_ids, bank) if bank is not None else None
    finally:
        conn.close()

    click.echo("CAPTAIN - Model vs Football Intelligence vs My View")
    if comparison.model_pick:
        click.echo(f"  Model:       {comparison.model_pick.web_name} - {comparison.model_reason}")
    else:
        click.echo(f"  Model:       (none) - {comparison.model_reason}")
    click.echo(f"  Football:    {comparison.qualitative_pick_name or '(no qualitative signal)'}"
               + (f" - {comparison.qualitative_reason}" if comparison.qualitative_reason else ""))
    click.echo(f"  My view:     {comparison.user_pick_name or '(no recorded observation)'}"
               + (f" - {comparison.user_reason}" if comparison.user_reason else ""))
    click.echo(f"  Verdict:     {comparison.verdict}")
    click.echo(f"  Why:         {comparison.explanation}")

    click.echo()
    click.echo("TRANSFER - Model vs Football Intelligence vs My View")
    if transfer_comparison is None:
        click.echo("  (pass --bank <tenths> to evaluate transfer fusion)")
        return
    if transfer_comparison.model_candidate:
        click.echo(f"  Model:       {transfer_comparison.model_reason}")
    else:
        click.echo(f"  Model:       (none) - {transfer_comparison.model_reason}")
    click.echo(f"  Football:    {transfer_comparison.qualitative_direction or '(no qualitative signal)'}"
               + (f" - {transfer_comparison.qualitative_reason}" if transfer_comparison.qualitative_reason else ""))
    click.echo(f"  My view:     {transfer_comparison.user_sentiment or '(no recorded observation)'}"
               + (f" - {transfer_comparison.user_reason}" if transfer_comparison.user_reason else ""))
    click.echo(f"  Verdict:     {transfer_comparison.verdict}")
    click.echo(f"  Why:         {transfer_comparison.explanation}")


@cli.command("manager-changes")
@click.option("--days", default=7, type=int, help="lookback window in days")
def manager_changes_cmd(days: int):
    """Heuristic manager-change signal: teams with a manager-change-keyword
    article from 2+ INDEPENDENT journalism sources within the lookback
    window (requires `fpl sync-news` to have run first). A real, computed
    corroboration signal for a human/Claude to read and judge - never an
    asserted fact, never written to `teams`/`players.status`."""
    from fpl_agent.models.manager_change import detect_manager_change_signals

    conn = get_connection()
    try:
        signals = detect_manager_change_signals(conn, days_lookback=days)
    finally:
        conn.close()
    if not signals:
        click.echo(f"no corroborated manager-change signals in the last {days} day(s)")
        return
    for s in signals:
        click.echo(f"{s.team_name} - corroborated by: {', '.join(s.sources)}")
        for title in s.matched_titles:
            click.echo(f"  {title}")


@cli.command("backfill-odds")
@click.option("--season", required=True, help="e.g. 2024-25")
def backfill_odds(season: str):
    """One-time historical (or current-season refresh) match results + odds
    backfill from football-data.co.uk - safe to re-run, upserts idempotently."""
    conn = get_connection()
    try:
        summary = backfill_football_data(conn, season)
    finally:
        conn.close()
    click.echo(f"matches inserted/updated  {summary['matches_inserted']}")
    click.echo(f"odds rows inserted/updated {summary['odds_inserted']}")


@cli.command("backfill-xg")
@click.option("--season", required=True, help="e.g. 2024-25")
def backfill_xg(season: str):
    """One-time historical (or current-season refresh) shot-level xG/xA
    backfill from Understat - polite per-match delay, safe to re-run."""
    conn = get_connection()
    try:
        summary = backfill_understat(conn, season)
    finally:
        conn.close()
    click.echo(f"matches processed   {summary['matches_processed']}")
    click.echo(f"player rows upserted {summary['player_rows_inserted']}")


@cli.command("repair-understat-players")
@click.option("--season", default=None, help="scope to one real season, e.g. 2025-26 (recommended - see the command's own docstring)")
@click.option("--limit", default=None, type=int, help="cap how many distinct unresolved matches to re-fetch this call")
@click.option("--delay", default=0.3, type=float, help="politeness delay between real match-page requests, seconds")
def repair_understat_players_cmd(season: str | None, limit: int | None, delay: float):
    """Real re-resolution pass for historical player_match_stats_history rows
    with player_id IS NULL (2026-08-28, direct user P2 ask) - re-fetches each
    real unresolved match's own Understat page (the only safe way to recover
    a name, since none is stored) and re-runs the same team-scoped
    resolve_player_id() fallback every other real Understat caller trusts.
    Never guesses/fabricates a mapping. --season is recommended: unscoped
    runs repair oldest-season-first by default match-id ordering, but only
    the most recent 1-2 seasons actually feed the live model's hierarchical-
    prior fix - see repair_unresolved_player_ids's own docstring."""
    from fpl_agent.ingestion.understat_source import repair_unresolved_player_ids

    conn = get_connection()
    try:
        result = repair_unresolved_player_ids(conn, limit=limit, delay=delay, season=season)
    finally:
        conn.close()
    click.echo(f"matches processed      {result['matches_processed']}")
    click.echo(f"rows resolved          {result['rows_resolved']}")
    click.echo(f"rows still unresolved  {result['rows_still_unresolved']}")
    click.echo(f"fetch/parse errors     {result['errors']}")


@cli.command("backfill-cross-league")
@click.option("--season", default=None, help="defaults to the current season - the players checked are always this season's genuinely-new-to-the-English-top-flight signings")
def backfill_cross_league(season: str | None):
    """One-time (or refresh) cross-league prior for players with zero PL
    history at all - searches Understat's other 5 top-league player lists
    for a name match, real per-90 rates scaled by a real league-quality
    factor. See docs/superpowers/specs/2026-08-20-preseason-calibration-
    design.md. Safe to re-run, upserts idempotently."""
    from fpl_agent.models.rules import current_season as _current_season

    conn = get_connection()
    try:
        resolved_season = season or _current_season(conn)
        if resolved_season is None:
            raise click.ClickException("no season available - run `fpl sync` first or pass --season explicitly")
        summary = backfill_cross_league_priors(conn, resolved_season)
    finally:
        conn.close()
    click.echo(f"candidates checked (zero PL history)  {summary['candidates_checked']}")
    click.echo(f"cross-league matches found            {summary['matched']}")


@cli.command("backtest")
@click.option("--season", required=True, help="e.g. 2024-25 - must already be backfilled via backfill-odds/backfill-xg")
@click.option("--model-version", default=None, help="defaults to the current MODEL_VERSION")
@click.option("--differentials", is_flag=True, default=False, help="also score the differential heuristic vs template pick")
@click.option("--bonus", is_flag=True, default=False, help="also score the bonus-regression shrinkage vs naive baseline")
def backtest(season: str, model_version: str | None, differentials: bool, bonus: bool):
    """Walk-forward backtest of the calibrated model against a historical
    season - no future leakage, scores against Understat-reconstructed
    actual points (core components only; bonus/BPS unavailable in that source)."""
    conn = get_connection()
    try:
        result = run_backtest(conn, season, model_version or MODEL_VERSION)
        run_id = save_backtest_run(conn, result)
        diff_result = None
        if differentials:
            diff_result = score_differentials(conn, season, model_version or MODEL_VERSION)
            log_decision(
                conn, "differential_backtest",
                summary=f"{diff_result.differentials_scored} differentials scored, season {season}",
                detail={
                    "season": diff_result.season, "rounds_evaluated": diff_result.rounds_evaluated,
                    "rounds_scored": diff_result.rounds_scored, "differentials_scored": diff_result.differentials_scored,
                    "mean_delta_vs_template": diff_result.mean_delta_vs_template,
                    "insufficient_ownership_data": diff_result.insufficient_ownership_data,
                },
                confidence="low",
            )
        bonus_result = None
        if bonus:
            bonus_result = score_bonus_regression(conn)
            log_decision(
                conn, "bonus_regression_backtest",
                summary=f"{bonus_result.players_evaluated} players evaluated (season-independent holdout)",
                detail={
                    "players_evaluated": bonus_result.players_evaluated,
                    "shrunk_mae": bonus_result.shrunk_mae, "naive_mae": bonus_result.naive_mae,
                    "shrunk_win_rate": bonus_result.shrunk_win_rate,
                    "insufficient_data": bonus_result.insufficient_data,
                },
                confidence="low",
            )
    finally:
        conn.close()

    click.echo(f"model version       {result.model_version}")
    click.echo(f"season               {result.season}")
    click.echo(f"rounds evaluated     {result.rounds_evaluated}")
    click.echo(f"predictions scored   {result.predictions_scored}")
    click.echo(f"MAE                  {result.mae}")
    click.echo(f"RMSE                 {result.rmse}")
    click.echo(f"baseline MAE         {result.baseline_mae}")
    click.echo(f"{'beats' if result.mae < result.baseline_mae else 'DOES NOT beat'} naive baseline")
    click.echo(f"saved as run #{run_id}")
    if diff_result is not None:
        if diff_result.insufficient_ownership_data:
            click.echo("differentials: insufficient historical ownership data to score")
        else:
            click.echo(f"differentials scored {diff_result.differentials_scored}, mean delta vs template {diff_result.mean_delta_vs_template}")
    if bonus_result is not None:
        if bonus_result.insufficient_data:
            click.echo("bonus regression: insufficient season-history data to score (need >=2 seasons per player)")
        else:
            click.echo(
                f"bonus regression: {bonus_result.players_evaluated} players, "
                f"shrunk MAE {bonus_result.shrunk_mae} vs naive MAE {bonus_result.naive_mae}, "
                f"shrunk wins {bonus_result.shrunk_win_rate * 100:.1f}%"
            )


@cli.command("season-backtest")
@click.option("--season", required=True, help="e.g. 2025-26 - needs real seeded scoring rules + player_season_history prices (2021-22 through 2025-26 currently qualify)")
def season_backtest_cmd(season: str):
    """Real season-level DECISION backtest (2026-09-07) - the biggest
    previously-disclosed validation gap this project had: `fpl backtest`
    only ever scored per-player point-prediction MAE, never the actual
    squad-build + week-to-week transfer/captain decision LOOP as a whole.
    Replays a real historical season: builds a squad from scratch (real
    historical prices), then each round either takes the single best
    available transfer (if it clears a real materiality bar) or rolls,
    captains the round's own top predicted starter, and sums REAL
    reconstructed actual points - compared against a real "same starting
    squad, never transferred, but still repicks XI/captain every round"
    baseline. See `backtesting/season_backtest.py`'s own module docstring
    for the full, disclosed scope (single-swap-or-roll only, core points
    only, current-club-only for the club-limit constraint) - absolute
    totals run well below a real full-rules FPL season (no bonus/clean-
    sheets/DefCon, matching `fpl backtest`'s own established scope), so
    read the DELTA between the two columns as the real signal, not either
    total in isolation."""
    from fpl_agent.backtesting.season_backtest import run_season_backtest

    conn = get_connection()
    try:
        result = run_season_backtest(conn, season)
    finally:
        conn.close()

    click.echo(f"season                  {result.season}")
    click.echo(f"rounds evaluated        {result.rounds_evaluated}")
    click.echo(f"transfers made          {result.transfers_made}")
    click.echo(f"decision-layer total    {result.decision_total_points}")
    click.echo(f"static (no-transfer)    {result.static_total_points}")
    click.echo(f"delta (decision-static) {result.delta_vs_static}")
    click.echo(f"{'decision layer beats' if result.delta_vs_static > 0 else 'static hold beats'} the alternative this season")
    click.echo("round-by-round (round, decision, static):")
    for i, decision_pts, static_pts in result.round_scores:
        click.echo(f"  {i:>2}  {decision_pts:>6}  {static_pts:>6}")


@cli.command("team-strength-backtest")
@click.option("--season", required=True, help="e.g. 2025-26 - a real completed (or in-progress) season with match_results_history rows")
@click.option("--half-life-days", default=365.0, type=float, help="candidate half_life_days to test - defaults to the live team_strength_dc.py value")
@click.option("--ridge-lambda", default=None, type=float, help="candidate ridge_lambda to test - defaults to the live _RIDGE_LAMBDA value")
def team_strength_backtest_cmd(season: str, half_life_days: float, ridge_lambda: float | None):
    """Real walk-forward MAE of team_strength_dc.py's Dixon-Coles fit
    against real historical match goals - lets a candidate half_life_days/
    ridge_lambda be checked against real seasons before ever changing the
    live default. Built 2026-09-12 to test a direct user hypothesis (team
    ratings react too slowly to a real in-season form collapse) - running
    it against 2022-23 through 2025-26 found the OPPOSITE: shortening
    half_life_days from 365 measurably worsened real accuracy at every
    step down, in every season tested. See CLAUDE.md's known-blockers entry
    for the full finding; this command is what produced it and is the tool
    to rerun if a future candidate value is ever proposed again."""
    from fpl_agent.backtesting.team_strength_backtest import score_team_strength
    from fpl_agent.models.team_strength_dc import _RIDGE_LAMBDA

    conn = get_connection()
    try:
        result = score_team_strength(
            conn, season, half_life_days=half_life_days, ridge_lambda=ridge_lambda if ridge_lambda is not None else _RIDGE_LAMBDA,
        )
    finally:
        conn.close()

    click.echo(f"season             {result.season}")
    click.echo(f"half_life_days     {result.half_life_days}")
    click.echo(f"ridge_lambda       {result.ridge_lambda}")
    click.echo(f"rounds evaluated   {result.rounds_evaluated}")
    click.echo(f"goals scored       {result.goals_scored}")
    click.echo(f"goals MAE          {result.goals_mae}")


@cli.command("calibration-report")
@click.option("--season", default=None, help="defaults to the live season")
@click.option("--min-samples", default=3, type=int, help="omit a cohort with fewer real rows than this")
def calibration_report(season: str | None, min_samples: int):
    """Real, automatic segmented accuracy over real in-season
    prediction_outcomes rows (2026-08-26, GW1-postmortem audit P0 item 4) -
    distinct from `fpl backtest` (historical, Understat-reconstructed
    seasons): this measures the live model against real GW-by-GW outcomes as
    they accumulate. Position/nailed-vs-rotation/new-transfer-cold-start/
    returning-injury cohorts, each only reported once it has real evidence
    behind it - never a misleadingly precise number off 1-2 rows."""
    from fpl_agent.models.calibration import segmented_accuracy

    conn = get_connection()
    try:
        rows = segmented_accuracy(conn, season=season, min_samples=min_samples)
    finally:
        conn.close()

    if not rows:
        click.echo(
            "no cohort has enough real prediction-vs-outcome data yet "
            f"(need >= {min_samples} rows per cohort) - this is expected until multiple real "
            "gameweeks have both a captured prediction and a real outcome; see CLAUDE.md"
        )
        return
    click.echo(f"{'cohort':<38} {'n':>5} {'mae':>8}")
    for r in rows:
        click.echo(f"{r.cohort:<38} {r.n:>5} {r.mae:>8}")


@cli.command("decision-backtest")
@click.option("--season", default=None, help="defaults to the live season")
def decision_backtest_cmd(season: str | None):
    """Real decision-outcome backtest (2026-08-28, direct user P1 ask: "was
    the optimizer actually useful?") - reads the real `decision_outcomes`
    rows `run-scheduled`/the post-GW pipeline already capture/reveal
    automatically (real deadline-freeze snapshot -> real GW outcome, never
    hindsight-derived). ROLL-vs-best-available-transfer and recommended-
    transfer-vs-best-rejected are the same stored comparison shape (see
    `models/decision_calibration.py`'s own module docstring); captain
    compares the recommended pick against the next-best real alternative.
    Never claims significance from a small n - read the n column before the
    win_rate/mean_advantage ones."""
    from fpl_agent.models.decision_calibration import decision_backtest_summary, decision_outcome_rows

    conn = get_connection()
    try:
        summaries = decision_backtest_summary(conn, season=season)
        rows = decision_outcome_rows(conn, season=season)
    finally:
        conn.close()

    if not summaries:
        click.echo(
            "no real decision-outcome rows revealed yet - captured at each real deadline freeze, "
            "revealed once that gameweek finishes; this is expected until at least one full real "
            "gameweek cycle has completed since this feature shipped"
        )
        return

    click.echo(f"{'decision_kind':<16}{'n':>5}{'win_rate':>12}{'mean_advantage':>18}")
    for s in summaries:
        click.echo(f"{s.decision_kind:<16}{s.n:>5}{s.win_rate:>12.1%}{s.mean_advantage:>+18.2f}")
        if s.n < 5:
            click.echo(f"  (n={s.n} - not enough real samples to claim statistical significance)")

    click.echo("\nper-event detail:")
    for r in rows:
        beat = "chosen>=alt" if r.chosen_beat_alt else "chosen<alt"
        click.echo(
            f"  GW{r.event} {r.decision_kind:<10} {r.chosen_action:<10} "
            f"chosen={r.chosen_delta:+.2f} alt={r.alt_delta:+.2f} ({beat})"
        )


@cli.command("run-scheduled")
@click.option(
    "--gated", is_flag=True,
    help="Power-gated launch (what Task Scheduler uses): inside the pre-deadline window run every cycle, "
    "outside it run once per day and skip while a fullscreen app is in the foreground. "
    "Without the flag the cycle always runs, as before.",
)
def run_scheduled(gated: bool):
    """One background cycle, recorded step by step in the run ledger (scheduler/run_ledger.py)."""
    from fpl_agent.scheduler.run_ledger import is_a_run, record_run

    with record_run(gated, DATA_DIR, get_connection) as ledger:
        _run_scheduled_cycle(gated)
    if is_a_run(ledger.rows):
        _record_self_check()


def _record_self_check() -> None:
    """After every cycle, whatever it did: does the stored state hold together (models/self_check.py)? Non-fatal."""
    try:
        from fpl_agent.models.self_check import store_checks

        conn = get_connection()
        try:
            store_checks(conn)
        finally:
            conn.close()
    except Exception:
        logging.getLogger("fpl_agent.scheduler").exception("run-scheduled self-check failed - not fatal")
    try:
        from fpl_agent.models.decider import raise_tripped

        conn = get_connection()
        try:
            raise_tripped(conn)
        finally:
            conn.close()
    except Exception:
        logging.getLogger("fpl_agent.scheduler").exception("run-scheduled locked-call check failed - not fatal")
    try:
        from fpl_agent.models.deadline_watch import raise_alerts

        conn = get_connection()
        try:
            raise_alerts(conn)
        finally:
            conn.close()
    except Exception:
        logging.getLogger("fpl_agent.scheduler").exception("run-scheduled deadline watch failed - not fatal")


def _run_scheduled_cycle(gated: bool):
    """The actual entrypoint the OS scheduler invokes (section 19) - not `fpl sync`
    directly. Checks resources first (defers if constrained), syncs, then delivers
    any newly-pending HIGH+ alerts. Logs to the rotating log file, not just stdout,
    since this runs unattended.

    Alert delivery moved to the END of this function (2026-08-21, live-
    gameweek layer) - it used to fire right after run_sync(), before the
    news/predicted-lineup/lineup-probability/kickoff steps below had a
    chance to write anything, so any change_events those steps produced sat
    undelivered until the NEXT scheduled cycle. One delivery pass at the end
    now covers everything this single cycle detected.

    Real single-instance lock (2026-08-28, direct user audit: "verify the
    process-lock fix against BOTH FPLAgentLivePoll and FPLAgentSync" -
    `live-match-poll` already got this 2026-08-29, `run-scheduled` never
    did). A real, confirmed-possible condition this closes: Task
    Scheduler's own `FPLAgentSync` trigger can fire again before a slow
    prior tick (a real network stall, a large backfill) has finished -
    both processes would then hit the same real `data/fpl.db` concurrently,
    real wasted duplicate calls against every free third-party source this
    project polls. Own lock file (`run_scheduled.lock`, distinct from
    `live_poll.lock`) - the two commands are legitimately allowed to run
    at the same time as EACH OTHER, only two instances of the SAME command
    must never overlap. Explicit release on both real early-exit paths
    below (deferred / sync failed) - even if one were missed, the module's
    own stale-lock recovery (`scheduler/process_lock.py`) reclaims it
    automatically on the next tick once this process's own PID has died,
    so this can never wedge permanently."""
    from fpl_agent.scheduler.process_lock import acquire_singleton_lock, release_singleton_lock

    logger = logging.getLogger("fpl_agent.scheduler")
    # Computed fresh per call from the module-level DATA_DIR, never a frozen
    # constant - the same DATA_DIR-captured-at-import-time trap this
    # project already fixed once for `_dashboard_path()`/`write_live_
    # snapshot` (a test patching `main_mod.DATA_DIR` must actually redirect
    # this too, or it silently writes a real lock file into the real
    # project `data/` dir during a test run).
    run_scheduled_lock_path = DATA_DIR / "run_scheduled.lock"

    lock = acquire_singleton_lock(run_scheduled_lock_path)
    if not lock.acquired:
        logger.info("run-scheduled: %s - exiting cleanly", lock.reason)
        click.echo(f"run-scheduled: {lock.reason} - exiting cleanly")
        return

    if gated:
        from fpl_agent.scheduler import power_window

        gate_conn = get_connection()
        try:
            decision = power_window.decide_gated_run(
                gate_conn, recommended_cadence(gate_conn).interval_minutes,
                fullscreen=power_window.fullscreen_app_running(),
            )
        finally:
            gate_conn.close()
        if not decision.run:
            logger.info("run-scheduled (gated) skipped: %s", decision.reason)
            click.echo(f"skipped: {decision.reason}")
            release_singleton_lock(run_scheduled_lock_path)
            return
        logger.info("run-scheduled (gated) running: %s", decision.reason)

    resources = check_resources()
    if resources.defer:
        logger.info("run-scheduled deferred: %s", resources.defer_reason)
        click.echo(f"deferred: {resources.defer_reason}")
        release_singleton_lock(run_scheduled_lock_path)
        return

    # Real materiality-engine wiring (2026-08-29, "live architecture
    # rebuild" milestone 3) - registered BEFORE `run_sync()` below, which is
    # where the real FPL-side change_detection calls (price/status/lineup)
    # actually publish onto the event bus. Makes the already-real, already-
    # tested `_maybe_trigger_strategic_plan_recompute` gate reactive (fires
    # the instant a real material event lands) instead of only being
    # checked once at the bottom of this function - see
    # `live/materiality_engine.py`'s own docstring for the real routing
    # table and why it never touches the recompute logic itself.
    from fpl_agent.events.bus import bus as _event_bus
    from fpl_agent.live import materiality_engine as _materiality_engine

    _materiality_engine.register(_event_bus)

    # Real, cheap squad scoping for every live-alert step below - see
    # ingestion/my_team.py::resolve_tracked_squad_ids' own docstring for why
    # this project's push notifications are deliberately narrowed to a real
    # tracked squad rather than firing on every one of the ~380-390 players
    # this project's Tier 2-4 sources cover. A short-lived connection, closed
    # immediately - run_sync() opens its own.
    scope_conn = get_connection()
    tracked_squad_ids = resolve_tracked_squad_ids(scope_conn)
    scope_conn.close()

    # Suspended for the duration of run_sync (2026-09-19): run_sync holds its
    # own write transaction while synchronously emitting the very events this
    # engine subscribes to, and the gate writes on a second connection - a
    # real self-deadlock against SQLite's single-writer rule, see
    # `materiality_engine.suspended`'s own docstring. The burst is coalesced
    # into one check when the block exits, before the steps below run.
    try:
        with _materiality_engine.suspended():
            summary = run_sync(tracked_squad_ids=tracked_squad_ids)
    except (SourceFetchError, ValidationError) as e:
        logger.error("run-scheduled sync failed: %s", e)
        click.echo(f"sync failed: {e}", err=True)
        release_singleton_lock(run_scheduled_lock_path)
        raise SystemExit(1) from e

    logger.info(
        "run-scheduled sync ok: %d lifecycle events, %d setpiece events, %d price events, retrieved_at=%s",
        summary["lifecycle_events"], summary["setpiece_events"], summary.get("price_events", 0),
        summary["retrieved_at"],
    )

    conn = get_connection()
    cadence = recommended_cadence(conn)
    retighten_msg = maybe_retighten_scheduler(conn)

    # Wired into the regular cycle 2026-08-20 (was opt-in-only, same mold as
    # sync-history/sync-eo) - direct user finding: a real, notable BBC-covered
    # story (a new signing's Community Shield debut) had already aged out of
    # the RSS feeds' limited retention window by the time it was checked,
    # because nothing had been polling news on a live cadence. Non-fatal on
    # any failure - sync_all_news_sources already isolates per-source
    # failures internally (NewsFetchError never escapes it), this is just the
    # same defensive posture as the dashboard regen below for anything else.
    news_result = None
    try:
        news_result = sync_all_news_sources(conn)
    except Exception:
        logger.exception("run-scheduled news sync failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.change_detection import detect_injury_headlines
        from fpl_agent.optimization.week_plan import plan_target_ids

        squad_now = set(tracked_squad_ids or set())
        fired = detect_injury_headlines(conn, squad_now | plan_target_ids(conn), squad_now, datetime.now(timezone.utc).isoformat())
        conn.commit()
        if fired:
            logger.info("run-scheduled injury headlines: %d", fired)
    except Exception:
        logger.exception("run-scheduled injury-headline detection failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.change_detection import detect_manager_changes

        fired = detect_manager_changes(conn, set(tracked_squad_ids or set()), datetime.now(timezone.utc).isoformat())
        conn.commit()
        if fired:
            logger.info("run-scheduled manager changes: %d", fired)
    except Exception:
        logger.exception("run-scheduled manager-change detection failed - not fatal to the sync itself")

    try:
        from fpl_agent.models.situation_scan import raise_alerts

        fired = raise_alerts(conn)
        if fired:
            logger.info("run-scheduled suggested pundit views: %d", fired)
    except Exception:
        logger.exception("run-scheduled situation scan failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.gw_stats import sync_gw_stats

        gw_result = sync_gw_stats(conn)
        if gw_result["events"]:
            logger.info("run-scheduled gameweek stats: events %s, %d rows", gw_result["events"], gw_result["rows"])
    except Exception:
        logger.exception("run-scheduled gameweek stats failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.media_source import sync_media

        media_result = sync_media(conn)
        if not media_result.get("skipped"):
            logger.info(
                "run-scheduled media sync: %s",
                ", ".join(f"{k}: {v.get('new', 'error')}" for k, v in media_result["sources"].items()),
            )
    except Exception:
        logger.exception("run-scheduled media sync failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.leagues import sync_leagues

        league_result = sync_leagues(conn)
        if league_result.get("status") == "ok":
            logger.info("run-scheduled mini-leagues: %s", league_result)
    except Exception:
        logger.exception("run-scheduled mini-league sync failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.leagues import backfill_rival_history

        race = backfill_rival_history(conn)
        if race.get("fetched"):
            logger.info("run-scheduled league race history: %s", race)
    except Exception:
        logger.exception("run-scheduled league race history failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.watcher_ratings import sync_watcher_ratings

        watcher_result = sync_watcher_ratings(conn)
        if watcher_result.get("articles"):
            logger.info("run-scheduled watcher ratings: %s", watcher_result)
    except Exception:
        logger.exception("run-scheduled watcher-ratings sync failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.rank_threshold import sync_rank_thresholds

        threshold_result = sync_rank_thresholds(conn)
        if threshold_result.get("status") == "synced":
            logger.info("run-scheduled rank thresholds: %s", threshold_result)
    except Exception:
        logger.exception("run-scheduled rank-threshold sync failed - not fatal to the sync itself")

    # Real gap found 2026-08-26 (GW1-postmortem audit): backfill-odds/
    # backfill-xg were built and proven for historical seasons, but NEVER
    # wired into the regular cycle for the LIVE season - confirmed live,
    # zero 2026-27 rows existed in either match_results_history or
    # player_match_stats_history five real days after GW1 finished. That
    # means the Dixon-Coles team-strength fit never incorporated a single
    # real 2026-27 result, and every player's goals/assists rate ran through
    # the season-fallback path instead of the richer shot-level primary one,
    # for the entire live season so far. Understat needed a real fix first
    # (see backfill_understat's own docstring) - it had no skip-already-
    # backfilled guard at all, unsafe to call on a cadence without it; now
    # idempotent, so a normal cycle only ever fetches genuinely NEW finished
    # matches. Both keyed off the live current_season() - never a hardcoded
    # year.
    #
    # REPLACED 2026-09-07: this originally called
    # football_data_source.py::backfill_football_data (football-data.co.uk's
    # CSV) every cycle. Confirmed live that day that football-data.co.uk was
    # returning a real 503 on its CSV endpoint AND its own site root (an
    # external outage, not a scraper bug) - `fpl doctor` correctly flagged
    # `sources FAIL` because this was the only writer keeping the live-season
    # Dixon-Coles fit current. Replaced with
    # `fotmob_results_backfill.py::backfill_match_results_from_fotmob`, which
    # derives the identical result rows from `match_intelligence` -
    # already populated by `fpl sync-match`/match discovery every cycle
    # anyway, source="fotmob", already the trusted always-OK status in `fpl
    # source-status` - so the live-season top-up no longer depends on a
    # second external site at all. `football_data_source.py` is kept for its
    # own real remaining jobs (multi-season historical backfill, odds,
    # Championship data for promoted-team calibration via `fpl backfill-
    # odds`) but is no longer part of this automatic cycle.
    season_for_backfill = None
    try:
        from fpl_agent.models.rules import current_season as _current_season_for_backfill

        season_for_backfill = _current_season_for_backfill(conn)
    except Exception:
        logger.exception("run-scheduled could not resolve the live season - skipping match/xg backfill this cycle")
    if season_for_backfill is not None:
        try:
            results_backfill = backfill_match_results_from_fotmob(conn, season_for_backfill)
            logger.info(
                "run-scheduled fotmob results backfill: %d match(es) upserted",
                results_backfill["matches_inserted"],
            )
        except Exception:
            logger.exception("run-scheduled fotmob results backfill failed - not fatal to the sync itself")
        try:
            xg_backfill = backfill_understat(conn, season_for_backfill)
            logger.info(
                "run-scheduled xg backfill: %d new match(es) processed, %d player row(s)",
                xg_backfill["matches_processed"], xg_backfill["player_rows_inserted"],
            )
            from fpl_agent.ingestion.xg_fallback import clear_provisional

            cleared = clear_provisional(conn, season_for_backfill)
            if cleared:
                logger.info("run-scheduled xg: Understat is back, %d provisional FotMob row(s) removed", cleared)
        except Exception as exc:
            import requests

            from fpl_agent.ingestion.understat_source import UnderstatParseError

            if (isinstance(exc, UnderstatParseError) and "offline" in str(exc)) or isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                logger.warning("run-scheduled xg: Understat is offline, provisional FotMob figures stand in (the self-check tracks it)")
            else:
                logger.exception("run-scheduled xg backfill failed - not fatal to the sync itself")
            try:
                from fpl_agent.ingestion.xg_fallback import fill_from_fotmob

                logger.info("run-scheduled xg fallback from FotMob: %s", fill_from_fotmob(conn, season_for_backfill))
            except Exception:
                logger.exception("run-scheduled xg fallback failed - not fatal to the sync itself")

    # Predicted-lineup + start-percent CHANGE detection (2026-08-21, live-
    # gameweek layer) - both sources were already synced by this project
    # (2026-08-21, same day, earlier) but only as current-state snapshots,
    # never diffed against their own prior sync to detect a real change and
    # alert on it. Snapshot BEFORE each sync call (both tables are
    # delete+insert current-state, no history underneath to diff after the
    # fact - see each detector's own docstring), then diff after. Non-fatal
    # on any failure, same posture as news/my-team below - a scrape failing
    # must never abort the whole scheduled cycle.
    try:
        prev_lineup_state = {
            r["player_id"]: r["predicted_status"]
            for r in conn.execute(
                "SELECT player_id, predicted_status FROM predicted_lineup_players WHERE player_id IS NOT NULL"
            ).fetchall()
        }
        sync_predicted_lineups(conn)
        lineup_events = detect_predicted_lineup_status_changes(
            conn, prev_lineup_state, tracked_squad_ids, datetime.now(timezone.utc).isoformat(),
            "fantasyfootballscout_team_news",
        )
        conn.commit()
        logger.info("run-scheduled predicted-lineup sync: %d change event(s)", lineup_events)
    except Exception:
        logger.exception("run-scheduled predicted-lineup sync failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.change_detection import snapshot_start_percent_state

        prev_start_percent_state = snapshot_start_percent_state(conn, tracked_squad_ids)
        sync_lineup_probabilities(conn)
        start_percent_events = detect_start_percent_changes(
            conn, prev_start_percent_state, tracked_squad_ids, datetime.now(timezone.utc).isoformat(),
            "fantasyfootballpundit_start_percent",
        )
        conn.commit()
        logger.info("run-scheduled lineup-probability sync: %d change event(s)", start_percent_events)
    except Exception:
        logger.exception("run-scheduled lineup-probability sync failed - not fatal to the sync itself")

    # Kickoff reminders (2026-08-21) - no network call, pure DB read/write,
    # so failure here would only ever be a real local bug, not a flaky
    # external source - still non-fatal, matching every other step's
    # posture in this function.
    try:
        kickoff_events = detect_upcoming_kickoffs(conn, tracked_squad_ids, datetime.now(timezone.utc))
        conn.commit()
        if kickoff_events:
            logger.info("run-scheduled kickoff reminders: %d fixture(s)", kickoff_events)
    except Exception:
        logger.exception("run-scheduled kickoff reminder detection failed - not fatal to the sync itself")

    # Live pre-match odds (dashboard-overhaul pass, 2026-08-22). Real, twice-
    # corrected history (2026-09-13, see `ingestion/odds_live_source.py`'s own
    # module docstring for the full account): the-odds-api.com was removed
    # once for api-football.com after burning its real free budget - a
    # missing throttle at this exact call site, not the vendor itself - then
    # api-football.com was ALSO removed the same day after a real live-
    # verified dead end (its free plan hard-restricts all data to seasons
    # 2022-2024). the-odds-api.com is real, restored, and NOW actually
    # throttled (`should_sync`'s `app_meta`-backed cadence gate,
    # `config/freshness.yaml`'s `odds_api` key) - safe to call on every tick,
    # most ticks are a real no-op. Non-fatal (no key configured, or a real
    # network failure, must never abort the sync). The real anytime-
    # goalscorer PLAYER-PROP sync that used to run here has no safe-budget
    # replacement (disclosed gap, see the module docstring) and stays removed.
    try:
        odds_result = sync_live_odds(conn)
        if not odds_result["skipped"]:
            logger.info(
                "run-scheduled live-odds sync: %d matched, %d unmatched, %d failed",
                odds_result["matched"], odds_result["unmatched"], odds_result["failed"],
            )
    except Exception as e:
        # Deliberately NOT logger.exception (2026-09-19): the traceback embeds
        # the chained requests.HTTPError, whose own __str__ carries the full
        # request URL including `apiKey=<the live key>` in cleartext - the
        # exact leak `odds_live_source.fetch_live_odds_payload` already takes
        # care to avoid in the message it raises. Logging the traceback here
        # re-introduced it into logs/fpl_agent.log on every failure. The
        # OddsLiveFetchError message is already built from known-safe fields.
        logger.error("run-scheduled live-odds sync failed - not fatal to the sync itself: %s", e)

    # Solio Analytics independent-model benchmark (2026-08-27, external-
    # model-comparison pass) - self-throttled to Solio's own ~4h cadence via
    # `should_sync`'s own app_meta gate, so calling this every scheduled
    # cycle is a real no-op most ticks, same posture player-odds above uses.
    try:
        from fpl_agent.ingestion.solio_source import sync_solio

        solio_result = sync_solio(conn)
        if not solio_result.get("skipped") and "error" not in solio_result:
            logger.info(
                "run-scheduled solio sync: GW%s, %d/%d player(s) matched",
                solio_result["gameweek"], solio_result["players_matched"], solio_result["players_total"],
            )
        elif "error" in solio_result:
            logger.warning("run-scheduled solio sync failed: %s", solio_result["error"])
    except Exception:
        logger.exception("run-scheduled solio sync failed - not fatal to the sync itself")

    # Real cross-competition fixture tracking (2026-09-12, direct user
    # report: "this automation shit needs to happen always... champions
    # league, efl cup, fa cup... pl teams play there too and they can
    # rotate or injuries can happen"). Every match this project tracked
    # before this was Premier League only - self-throttled to a real ~6h
    # cadence (config/freshness.yaml's own cross_competition_fixtures key)
    # via the same should_sync/app_meta gate pattern solio_source.py
    # already established, so this is a real no-op most ticks.
    try:
        from fpl_agent.ingestion.cross_competition_fixtures import sync_all_teams_other_competition_fixtures

        cc_result = sync_all_teams_other_competition_fixtures(conn)
        if not cc_result.get("skipped"):
            logger.info(
                "run-scheduled cross-competition fixtures sync: %d team(s) synced, %d failed, %d with no real fotmob_id yet",
                cc_result["synced"], cc_result["failed"], cc_result["no_fotmob_id"],
            )
    except Exception:
        logger.exception("run-scheduled cross-competition fixtures sync failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.cohort import cohort_due, sync_cohort

        if cohort_due(conn):
            logger.info("run-scheduled cohort: %s", sync_cohort(conn))
        from fpl_agent.ingestion.cohort import locked_picks_due, sync_locked_picks

        locked = locked_picks_due(conn)
        if locked is not None:
            logger.info("run-scheduled cohort locked picks: %s", sync_locked_picks(conn, locked))
    except Exception:
        logger.exception("run-scheduled cohort sample failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.matchday_conditions import sync_conditions

        cond = sync_conditions(conn)
        if cond.get("status") == "ok":
            logger.info("run-scheduled matchday conditions: %s", cond)
    except Exception:
        logger.exception("run-scheduled matchday conditions failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.midweek_watch import sync_midweek
        from fpl_agent.optimization.week_plan import plan_target_ids

        squad_now = set(tracked_squad_ids or set())
        mw = sync_midweek(conn, squad_now | plan_target_ids(conn), squad_now)
        if mw["matches"] or mw["events"]:
            logger.info("run-scheduled midweek watch: %s", mw)
    except Exception:
        logger.exception("run-scheduled midweek watch failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.midweek_watch import backfill_cups
        from fpl_agent.ingestion.workload import sync_workload

        cups = backfill_cups(conn, limit=20)
        load = sync_workload(conn)
        if cups["matches"] or load["matches"]:
            logger.info("run-scheduled workload: cups %s, matches %s", cups, load)
    except Exception:
        logger.exception("run-scheduled workload sync failed - not fatal to the sync itself")

    # Match Intelligence Core auto-refresh (Slice A2, spec section 4) - the
    # real PRE_MATCH -> LIVE -> HALFTIME -> FULL_TIME detection hook. No new
    # "tracked match" registry: re-syncs any not-yet-FULL_TIME match_intelligence
    # row within a bounded recent window, using the team names already
    # stored. Non-fatal on failure, same posture as every other step here.
    try:
        mi_result = refresh_in_progress_matches(conn, tracked_squad_ids)
        if mi_result["refreshed"]:
            logger.info(
                "run-scheduled match-intelligence refresh: %d refreshed, %d skipped, %d failed",
                mi_result["refreshed"], mi_result["skipped"], mi_result["failed"],
            )
        from fpl_agent.ingestion.analysis_queue import supersede_stale_halftime_jobs
        supersede_stale_halftime_jobs(conn)
    except Exception:
        logger.exception("run-scheduled match-intelligence refresh failed - not fatal to the sync itself")

    # Auto-discovery (matchday-autonomy pass, 2026-08-22) - the real,
    # always-on backbone for section 3/40's "no manual fpl sync-match"
    # requirement. This step runs on the ALREADY-REGISTERED Windows Task
    # Scheduler cadence (survives reboots, no manual restart needed, unlike
    # `fpl live-match-poll` which is an optional fast-cadence booster a user
    # starts by hand for a snappier live view - see that command's own
    # docstring). Cheap once a fixture is already registered (pure local DB
    # read), only a real network call for a genuinely new fixture.
    try:
        discovery_result = discover_and_register_matches(conn)
        if discovery_result["registered"]:
            logger.info(
                "run-scheduled match discovery: %d newly registered, %d already tracked, %d failed",
                discovery_result["registered"], discovery_result["skipped"], discovery_result["failed"],
            )
    except Exception:
        logger.exception("run-scheduled match discovery failed - not fatal to the sync itself")

    try:
        settle_result = resync_unsettled_full_time_matches(conn)
        if settle_result["refreshed"] or settle_result["failed"]:
            logger.info(
                "run-scheduled FULL_TIME settle re-sync: %d refreshed, %d failed",
                settle_result["refreshed"], settle_result["failed"],
            )
    except Exception:
        logger.exception("run-scheduled FULL_TIME settle re-sync failed - not fatal to the sync itself")

    # Every finished match against FPL's own score: own-goal and VAR-ruled-out goal shots fixed, short shot lists read
    # once more, early 'official' sheets back to predicted (models/data_truth.py, 2026-12-19).
    try:
        from fpl_agent.models.data_truth import repair as repair_match_data

        truth = repair_match_data(conn, since=(datetime.now(timezone.utc) - timedelta(days=30)).isoformat())
        if truth["own_goal_shots_dropped"] or truth["disallowed_marked"] or truth["sheets_to_predicted"] or truth["reread"] or truth["remaining"]:
            logger.info("run-scheduled match data check: %d own-goal shots dropped, %d disallowed, %d sheets to predicted, "
                        "%d re-read, %d still disagree with FPL", truth["own_goal_shots_dropped"], truth["disallowed_marked"],
                        truth["sheets_to_predicted"], truth["reread"], len(truth["remaining"]))
    except Exception:
        logger.exception("run-scheduled match data check failed - not fatal to the sync itself")

    try:
        from fpl_agent.models.price_model import refresh_if_stale

        if refresh_if_stale(conn):
            logger.info("run-scheduled price model refitted")
    except Exception:
        logger.exception("run-scheduled price model refit failed - not fatal to the sync itself")

    try:
        from fpl_agent.models.match_analyst import refresh_stories

        built = refresh_stories(conn)
        if built:
            logger.info("run-scheduled match analyst: %d stories built", built)
        from fpl_agent.models.match_analyst import auto_analyse_unreviewed

        auto = auto_analyse_unreviewed(conn)
        if auto:
            logger.info("run-scheduled match analyst: %d unreviewed full-time analyses written", auto)
    except Exception:
        logger.exception("run-scheduled match analyst failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.fpl_live_fixtures import recover_after_outage

        recovered = recover_after_outage(conn)
        if recovered["due"]:
            logger.info("run-scheduled FotMob recovery: %s", recovered)
    except Exception:
        logger.exception("run-scheduled FotMob recovery failed - not fatal to the sync itself")

    try:
        from fpl_agent.models.pundit_engine import backfill_ledger, freeze_for_next

        freeze_for_next(conn)
        backfill_ledger(conn)
    except Exception:
        logger.exception("run-scheduled pundit board freeze failed - not fatal to the sync itself")

    try:
        from fpl_agent.models.gate_ledger import freeze_for_next as freeze_gates

        freeze_gates(conn)
    except Exception:
        logger.exception("run-scheduled gate ledger freeze failed - not fatal to the sync itself")

    try:
        from fpl_agent.ingestion.match_detail import sync_details

        detail = sync_details(conn, limit=12)
        if detail["matches"] or detail["remapped"]:
            logger.info("run-scheduled match details: %s", detail)
    except Exception:
        logger.exception("run-scheduled match details failed - not fatal to the sync itself")

    # Post-GW pipeline (automation-lifecycle pass, 2026-08-22) - a cheap,
    # idempotent no-op unless the real lifecycle state says a gameweek has
    # genuinely finished (all real fixtures resolved AND the fixtures source
    # itself is healthy - see models/gw_lifecycle.py's own guard) and the
    # pipeline hasn't already completed for it. Never fatal to the sync.
    try:
        pipeline_result = maybe_run_post_gw_pipeline(conn)
        if pipeline_result is not None and pipeline_result.ran:
            logger.info(
                "run-scheduled post-GW pipeline: event=%s decision_id=%s",
                pipeline_result.event, pipeline_result.decision_id,
            )
    except Exception:
        logger.exception("run-scheduled post-GW pipeline failed - not fatal to the sync itself")

    # Ordering is load-bearing (2026-09-19, direct user report: "command
    # still shows my old squad"). This block used to sit AFTER the
    # strategic-plan auto-trigger below, which meant every scheduled tick
    # recomputed the plan against the PREVIOUS squad and only then learned
    # what the squad actually is. With a real wildcard played that is not a
    # cosmetic lag but a self-perpetuating loop: the gate fires on "locked
    # squad has changed", spawns a ~10min beam search over the stale squad,
    # and the squad still looks changed on the next tick, so it re-triggers
    # forever and COMMAND keeps serving a plan built from players the user
    # no longer owns (confirmed live: the recompute fired at 12:58:20.666
    # and the picks landed at 12:58:20.691, 25ms later).
    #
    # Real gap found 2026-08-21 - the user asked directly for "my real team"
    # to auto-update once their real gameweek deadline passes, and
    # sync_my_team() was never actually wired into the regular unattended
    # cycle (it was a standalone opt-in command, same mold as sync-history/
    # sync-eo before the news sync above got wired in). Only runs when a
    # real entry id has been saved (`fpl my-team --entry-id` at least once);
    # non-fatal on failure - the most common failure mode this session is
    # entirely expected (event hasn't locked yet), sync_my_team() already
    # handles that internally rather than raising, but a real network
    # failure on the entry-info fetch itself is still caught here rather
    # than aborting the whole scheduled run over one opt-in extra.
    try:
        conn2 = get_connection()
        my_team_entry_id = get_my_team_entry_id(conn2)
        if my_team_entry_id is not None:
            my_team_result = sync_my_team(conn2, my_team_entry_id)
            logger.info(
                "run-scheduled my-team sync: entry=%s picks_fetched=%s",
                my_team_entry_id, my_team_result["picks"]["fetched"],
            )
        conn2.close()
    except Exception as exc:
        from fpl_agent.ingestion.fpl_api import SourceFetchError

        if isinstance(exc, SourceFetchError) and any(code in str(exc) for code in ("503", "502", "504")):
            logger.warning("run-scheduled my-team sync: FPL is unavailable (%s) - retried next cycle", exc)
        else:
            logger.exception("run-scheduled my-team sync failed - not fatal to the sync itself")

    # Real "optimizer must run automatically" fix (2026-08-29, master
    # automation pass) - see _maybe_trigger_strategic_plan_recompute's own
    # docstring. Fires a real ~2-10min `fpl strategic-plan` as a detached
    # background subprocess (never blocks this cycle) only when a real
    # material change has happened since the last cached decision.
    try:
        auto_reason = _maybe_trigger_strategic_plan_recompute(conn)
        if auto_reason:
            logger.info("run-scheduled auto-triggered strategic-plan recompute: %s", auto_reason)
    except Exception:
        logger.exception("run-scheduled strategic-plan auto-trigger failed - not fatal to the sync itself")

    try:
        eo_reason = _maybe_trigger_eo_sample(conn)
        if eo_reason:
            logger.info("run-scheduled auto-triggered effective-ownership sample: %s", eo_reason)
    except Exception:
        logger.exception("run-scheduled effective-ownership trigger failed - not fatal to the sync itself")

    try:
        maintenance_reason = _maybe_trigger_daily_maintenance()
        if maintenance_reason:
            logger.info("run-scheduled daily maintenance started: %s", maintenance_reason)
    except Exception:
        logger.exception("run-scheduled daily maintenance trigger failed - not fatal to the sync itself")

    try:
        ladder_reason = _maybe_trigger_chip_ladder(conn)
        if ladder_reason:
            logger.info("run-scheduled auto-triggered chip ladder: %s", ladder_reason)
    except Exception:
        logger.exception("run-scheduled chip ladder trigger failed - not fatal to the sync itself")

    # Off the cycle: a rebuild took seven of the task's ten minutes by 2026-11-04, and a killed cycle loses its alerts and gate file.
    try:
        plan_reason = _maybe_trigger_week_plan_refresh(conn, include_missing=True)
        if plan_reason:
            logger.info("run-scheduled week plan rebuild started: %s", plan_reason)
    except Exception:
        logger.exception("run-scheduled week plan refresh failed - not fatal to the sync itself")

    conn.close()

    if retighten_msg:
        logger.info("run-scheduled: %s", retighten_msg)
        click.echo(retighten_msg)
    if news_result is not None:
        logger.info("run-scheduled news sync: %d fetched, %d new item(s)", news_result["fetched"], news_result["new_items"])
        click.echo(f"news: {news_result['new_items']} new item(s) synced")

    # Real gap found 2026-08-26 (section R of a GW1-postmortem ask): no
    # persistent record of "what did the model predict" existed anywhere -
    # once a gameweek's real results land, that prediction can never be
    # honestly reconstructed again. Captures the locked squad's real
    # expected_points() once, right when the lifecycle genuinely reaches
    # LOCKED (deadline passed, kickoff not yet) - idempotent per (player,
    # event), so a real prediction is written exactly once, never
    # overwritten with a later, hindsight-influenced number. Non-fatal.
    try:
        from fpl_agent.models.calibration import record_predictions_for_locked_squad
        from fpl_agent.models.gw_lifecycle import compute_gw_lifecycle_state as _gw_state
        from fpl_agent.optimization.locked_squad import get_locked_squad as _get_locked

        conn6 = get_connection()
        lifecycle = _gw_state(conn6)
        if lifecycle is not None and lifecycle.state == "LOCKED":
            locked_for_pred = _get_locked(conn6)
            if locked_for_pred is not None:
                from fpl_agent.models.calibration import ledger_player_ids

                n_written = record_predictions_for_locked_squad(
                    conn6, lifecycle.event, ledger_player_ids(conn6, locked_for_pred.squad_ids)
                )
                if n_written:
                    logger.info("run-scheduled prediction capture: %d player(s) recorded for event %s",
                                n_written, lifecycle.event)

                # Real decision-outcome backtest capture (2026-08-28, direct
                # user P1 ask: "was the optimizer actually useful?") - same
                # real deadline-freeze moment as the player-prediction
                # capture above, reusing the SAME already-computed ta/ca
                # (`_analyze_locked_decisions`, the exact pair
                # `evaluate_locked_squad`/the dashboard already compute -
                # never a second, independently-derived scan).
                try:
                    from fpl_agent.models.decision_calibration import record_decision_snapshot
                    from fpl_agent.monitoring.dashboard.legacy import _analyze_locked_decisions

                    ta, ca = _analyze_locked_decisions(conn6, locked_for_pred)
                    n_decisions = record_decision_snapshot(conn6, lifecycle.event, ta, ca)
                    if n_decisions:
                        logger.info("run-scheduled decision-outcome capture: %d decision(s) recorded for event %s",
                                    n_decisions, lifecycle.event)
                except Exception:
                    logger.exception("run-scheduled decision-outcome capture failed - not fatal to the sync itself")
        conn6.close()
    except Exception:
        logger.exception("run-scheduled prediction capture failed - not fatal to the sync itself")

    # Real gap found 2026-08-26 (section K of a GW1-postmortem ask): `fpl
    # live-rank` was opt-in only, so it never refreshed unless a human
    # remembered to run it by hand - confirmed live, the last real sample
    # was 4 days stale by the time this was checked. Auto-refreshes here,
    # but ONLY while a squad fixture is genuinely live-or-just-finished
    # (the same cheap started=1 gate `maybe_fetch_live_payload` already
    # uses - zero network cost the rest of the time, which is most of a
    # season) AND at most once per _LIVE_RANK_MIN_REFRESH_MINUTES, so a
    # short scheduler interval can't turn this into the heaviest network
    # pattern in the project running every single cycle. Non-fatal on
    # failure, same posture as every other step here.
    # Real, always-on LiveFPL refresh (2026-08-27, direct user instruction:
    # "uses livefpl as the main source to track my live rank always") -
    # tried first, every real cycle (cheap - a single GET, throttled to
    # once per _LIVEFPL_MIN_REFRESH_MINUTES), on or off a live matchday.
    # The self-built estimator below stays as the live-window-only
    # fallback for when this real third-party endpoint is unreachable.
    try:
        conn5b = get_connection()
        livefpl_refreshed = _maybe_refresh_livefpl_rank(conn5b)
        if livefpl_refreshed is not None:
            logger.info("run-scheduled LiveFPL live-rank refresh: decision_id=%s rank=~%s",
                        livefpl_refreshed["decision_id"], livefpl_refreshed["estimated_rank"])
        conn5b.close()
    except Exception:
        logger.exception("run-scheduled LiveFPL live-rank refresh failed - not fatal to the sync itself")

    try:
        conn5 = get_connection()
        refreshed = _maybe_refresh_live_rank(conn5)
        if refreshed is not None:
            logger.info("run-scheduled live-rank refresh: decision_id=%s rank=~%s",
                        refreshed["decision_id"], refreshed["estimated_rank"])
        conn5.close()
    except Exception:
        logger.exception("run-scheduled live-rank refresh failed - not fatal to the sync itself")

    # Delivered last, after every detection step above has had a chance to
    # write a real change_events row this cycle - see this function's own
    # docstring for why this moved from right after run_sync().
    conn3 = get_connection()
    alerts = deliver_pending_alerts(conn3, configured_notifiers(conn3))
    conn3.close()
    logger.info("run-scheduled delivered %d alert(s); next cadence: %s", len(alerts), cadence.reason)
    click.echo(f"sync ok - {len(alerts)} alert(s) delivered")
    click.echo(f"next recommended interval: {cadence.interval_minutes}min ({cadence.reason})")

    try:
        dashboard_path = _write_dashboard()
        logger.info("dashboard regenerated at %s", dashboard_path)
    except Exception:
        logger.exception("dashboard regeneration failed - not fatal to the sync itself")

    # Record the cycle and refresh the gate file the VBS launcher reads. Done
    # for every run, gated or not, so a manual `fpl run-scheduled` also counts
    # as today's gather and keeps the window current.
    try:
        from datetime import date as _date
        from fpl_agent.scheduler import power_window

        power_conn = get_connection()
        try:
            power_window.record_successful_cycle(power_conn)
            power_window.write_gate(power_window.compute_window(power_conn), _date.today())
        finally:
            power_conn.close()
    except Exception:
        logger.exception("run-scheduled power-gate refresh failed - not fatal to the sync itself")

    release_singleton_lock(run_scheduled_lock_path)


def _dashboard_path():
    # Computed fresh per call, not as a module-level constant - the exact
    # same DATA_DIR-captured-at-import-time bug already caught once in this
    # project (monitoring/cleanup.py/storage.py) would otherwise silently
    # write to the real project data dir even when a test monkeypatches
    # DATA_DIR for isolation.
    return DATA_DIR / "dashboard.html"


def _log_livefpl_rank_decision(conn, snapshot) -> int:
    """Logs a real LiveFPL snapshot into the SAME `live_rank` decision
    journal type the self-built estimator already uses (2026-08-27, direct
    user instruction to make LiveFPL the main live-rank source) - the
    dashboard's existing live-rank tile already reads `latest_decision_of_
    type(conn, "live_rank")` and displays whatever real `estimated_rank`/
    `precision` it finds, so routing LiveFPL's own real number through the
    same journal type means the dashboard picks it up with no separate code
    path. `precision="exact"` is a real, new value (never used by the
    self-built estimator, which only ever logs "approximate"/"degenerate")
    - this is LiveFPL's own real point estimate, not an interval this
    project derived and hedged itself; `source="livefpl"` is the real
    provenance marker the dashboard uses to decide whether to show the
    self-estimator's own uncertainty language or not."""
    rank = snapshot.post_subs_rank
    summary = (
        f"LiveFPL: rank ~{rank:,} (GW{snapshot.curgw}, {snapshot.gw_points} pts)" if rank is not None
        else f"LiveFPL: GW{snapshot.curgw} snapshot fetched, no rank field returned"
    )
    return log_decision(
        conn, "live_rank", summary=summary,
        detail={
            "source": "livefpl", "team_id": snapshot.team_id, "name": snapshot.name,
            "event": snapshot.curgw, "estimated_rank": rank,
            "pre_subs_rank": snapshot.pre_subs_rank, "gw_rank": snapshot.gw_rank,
            "old_rank": snapshot.old_rank, "rank_gain": snapshot.rank_gain,
            "change_pct": snapshot.change_pct, "safety_score": snapshot.safety_score,
            "template_pct": snapshot.template_pct, "chip_played": snapshot.chip_played,
            "gw_points": snapshot.gw_points, "precision": "exact",
            "source_time": snapshot.source_time,
        },
        confidence="high" if rank is not None else "low",
    )


_LIVEFPL_MIN_REFRESH_MINUTES = 1  # cheap single GET - lowered 5->1 (2026-09-12, direct user request: "live rank needs to update faster") - still throttled (never zero) so a tight scheduler interval can't hammer a free third-party endpoint on every single tick


def _maybe_refresh_livefpl_rank(conn) -> dict | None:
    """Real, cheap, always-on live-rank refresh (2026-08-27, direct user
    instruction: "uses livefpl as the main source to track my live rank
    always" - not just during a live match, unlike the self-built
    estimator's own `_maybe_refresh_live_rank` below, which stays correctly
    gated to live windows only because ITS cost (a real multi-manager
    sample) genuinely justifies that gate. This is a single small GET to a
    free public JSON endpoint - cheap enough to run every real `fpl
    run-scheduled` cycle, on or off a live matchday, so the dashboard's own
    live-rank tile always reflects LiveFPL's latest real number rather than
    only updating mid-match. Returns None on any real reason not to refresh
    (no entry id, too soon since the last refresh, the real fetch failed) -
    every one of those is an expected, non-fatal state."""
    entry_id = get_my_team_entry_id(conn)
    if entry_id is None:
        return None

    # Real, simple throttle - checks the latest `live_rank` decision of
    # EITHER source rather than filtering by source in SQL (no dependency
    # on the SQLite build having the JSON1 extension enabled). Slightly
    # under-refreshes on the rare cycle where the self-built estimator just
    # logged one during a live match - harmless, that path already has a
    # real, current number logged either way.
    last = conn.execute(
        "SELECT created_at FROM decisions WHERE decision_type='live_rank' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if last is not None and last["created_at"]:
        try:
            last_ts = datetime.fromisoformat(last["created_at"].replace("Z", "+00:00"))
            if last_ts.tzinfo is None:
                last_ts = last_ts.replace(tzinfo=timezone.utc)
            age_minutes = (datetime.now(timezone.utc) - last_ts).total_seconds() / 60
            if age_minutes < _LIVEFPL_MIN_REFRESH_MINUTES:
                return None
        except ValueError:
            pass

    try:
        snapshot = fetch_livefpl_snapshot(entry_id)
    except LiveFPLFetchError as e:
        update_source_health(conn, _LIVEFPL_SOURCE_NAME, success=False, error=str(e))
        return None
    update_source_health(conn, _LIVEFPL_SOURCE_NAME, success=True)

    decision_id = _log_livefpl_rank_decision(conn, snapshot)
    conn.commit()
    return {"decision_id": decision_id, "estimated_rank": snapshot.post_subs_rank}


_LIVE_RANK_MIN_REFRESH_MINUTES = 20
_LIVE_RANK_AUTO_SAMPLE_SIZE = 200  # smaller than the manual CLI default (300) - this path can fire repeatedly across a live day


def _maybe_refresh_live_rank(conn) -> dict | None:
    """The automatic half of `fpl live-rank` (section K's real gap: it was
    opt-in only, so it never refreshed unless a human ran it by hand - see
    the call site in run_scheduled for the full real story). Deliberately
    inlines the CLI command's own core logic rather than importing/calling
    `live_rank_cmd` directly - that command's error paths are `click.echo`
    + `SystemExit`, appropriate for an interactive command, wrong for a
    scheduled background step that must stay non-fatal. Returns None on any
    real reason not to run (no entry id, not genuinely live, too soon since
    the last refresh, no real picks/points yet, sample came back empty) -
    every one of those is a legitimate, expected state, not an error."""
    entry_id = get_my_team_entry_id(conn)
    if entry_id is None:
        return None
    event_num = live_or_reference_event(conn)
    if event_num is None:
        return None
    from fpl_agent.models.fixtures import KICKED_OFF_SQL

    started_row = conn.execute(
        "SELECT COUNT(*) AS n FROM fixtures f WHERE f.event=? AND " + KICKED_OFF_SQL, (event_num,)
    ).fetchone()
    if not started_row or not started_row["n"]:
        return None

    last = conn.execute(
        "SELECT created_at FROM decisions WHERE decision_type='live_rank' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if last is not None and last["created_at"]:
        from datetime import datetime, timezone
        try:
            last_ts = datetime.fromisoformat(last["created_at"].replace("Z", "+00:00"))
            if last_ts.tzinfo is None:
                last_ts = last_ts.replace(tzinfo=timezone.utc)
            age_minutes = (datetime.now(timezone.utc) - last_ts).total_seconds() / 60
            if age_minutes < _LIVE_RANK_MIN_REFRESH_MINUTES:
                return None
        except ValueError:
            pass

    try:
        sync_my_team(conn, entry_id, event=event_num)
    except SourceFetchError:
        return None

    my_picks = [
        (r["player_id"], r["multiplier"])
        for r in conn.execute(
            "SELECT player_id, multiplier FROM my_team_picks WHERE entry_id=? AND event=?",
            (entry_id, event_num),
        ).fetchall()
    ]
    gw_summary = conn.execute(
        "SELECT total_points, points FROM my_team_gw_summary WHERE entry_id=? AND event=?",
        (entry_id, event_num),
    ).fetchone()
    if not my_picks or gw_summary is None or gw_summary["total_points"] is None:
        return None

    try:
        live_payload = FPLApiAdapter().fetch_event_live(event_num).data
    except SourceFetchError as e:
        update_source_health(conn, f"fpl_api_event_live_{event_num}", success=False, error=str(e))
        return None
    update_source_health(conn, f"fpl_api_event_live_{event_num}", success=True)

    pre_gw_total = gw_summary["total_points"] - (gw_summary["points"] or 0)
    my_live_points = estimate_squad_live_points(my_picks, live_payload)
    my_current_total = pre_gw_total + my_live_points

    try:
        sample_live_rank_reference(
            conn, event_num, live_payload, target_sample_size=_LIVE_RANK_AUTO_SAMPLE_SIZE, force=True,
        )
    except ValueError:
        return None
    reference = get_live_rank_reference(conn, event_num)
    if not reference:
        return None

    total_players_row = conn.execute("SELECT value FROM app_meta WHERE key='total_players'").fetchone()
    total_players = int(total_players_row["value"]) if total_players_row else 11_000_000
    estimate = estimate_live_rank(reference, my_current_total, total_players)

    decision_id = log_decision(
        conn, "live_rank",
        summary=f"estimated live rank ~{estimate.estimated_rank:,} (event {event_num}, {my_current_total:.0f} pts)",
        detail={
            "entry_id": entry_id, "event": event_num, "pre_gw_total": pre_gw_total,
            "live_points": my_live_points, "current_total": my_current_total,
            "estimated_rank": estimate.estimated_rank, "rank_lower_bound": estimate.rank_lower_bound,
            "rank_upper_bound": estimate.rank_upper_bound, "sample_size": estimate.sample_size,
            "bracketed": estimate.bracketed, "precision": estimate.precision,
        },
        confidence="low",
    )
    return {"decision_id": decision_id, "estimated_rank": estimate.estimated_rank}


# Real "the optimizer must run automatically" fix (2026-08-29, master
# automation pass, direct spec: "NO 'open Claude Code', NO 'run fpl
# strategic-plan'... the daemon must do this"). Everything upstream of this
# already fires unattended (`run_scheduled`'s own real change-detection
# steps write real `change_events` rows; `models/decision_freshness.py`,
# 2026-08-29 same day earlier, already makes the dashboard DISCLOSE staleness
# when one postdates the cached `strategic_plan` decision) - the one real gap
# left was that nothing ever ACTED on that disclosure by re-running the real
# ~2-10min beam search. `optimization/post_gw_pipeline.py::
# _has_material_change_since_last_plan` already established the exact right
# pattern for a DIFFERENT decision type (`post_gw_plan`/`chip`) - this reuses
# the SAME real materiality bar (`models.decision_freshness.
# has_material_change_since`, itself built on the identical HIGH-severity
# `change_events` signal) for `strategic_plan` specifically.

_STRATEGIC_PLAN_AUTO_STALE_MINUTES = 15  # generous upper bound above the documented 2-10min real cost - a lock older than this is treated as an abandoned/crashed run, never a permanent deadlock


def _strategic_plan_running() -> bool:
    """Is an `fpl strategic-plan` process alive on this machine?"""
    try:
        import psutil
    except ImportError:
        return False
    for p in psutil.process_iter(["cmdline"]):
        try:
            cmd = p.info.get("cmdline") or []
        except (psutil.Error, OSError):
            continue
        if any("strategic-plan" == part for part in cmd) and p.pid != os.getpid():
            return True
    return False


def _maybe_trigger_strategic_plan_recompute(conn) -> str | None:
    """Fires the real `fpl strategic-plan` command as a DETACHED background
    subprocess (never awaited) when a real material change has happened
    since the last cached decision, or none has ever been logged. Detached,
    not synchronous, for a real, load-bearing reason: Task Scheduler's own
    `FPLAgentSync` registration caps `run_scheduled` at a 10-minute
    `ExecutionTimeLimit` (`scripts/setup_scheduler.ps1`) - blocking on a
    real 2-10min beam search here could push the WHOLE sync cycle past that
    limit and get it killed mid-run by the OS scheduler itself. The
    background process keeps running (and logging its own real
    `strategic_plan` decision) independently of whether `run_scheduled`
    itself has already finished and exited.

    The dashboard's own RECOMPUTING banner (`decision_freshness.py`) already
    correctly describes this exact window (real change detected, no fresh
    decision yet) - this function is what makes that state self-heal within
    minutes instead of staying stuck until a human remembers to run the CLI
    command by hand.

    Real, disclosed limitation: the freshly-registered background process
    isn't tracked to completion here (no PID stored, no result surfaced to
    THIS cycle's own dashboard regen) - the NEXT `run_scheduled` cycle (or a
    manual dashboard reload once the ~2-10min real search finishes) is what
    actually shows the new decision. This is the same "cheap regen now,
    expensive recompute happens on its own schedule" split this project's
    own CLAUDE.md already establishes for the manual path."""
    from fpl_agent.models.decision_freshness import has_material_change_since
    from fpl_agent.optimization.locked_squad import get_locked_squad

    locked = get_locked_squad(conn)
    if locked is None or not locked.squad_ids:
        return None

    now = datetime.now(timezone.utc)

    # Overlap guard - a real prior auto-trigger might still be genuinely
    # running (the real search can take up to ~10min); a lock older than
    # _STRATEGIC_PLAN_AUTO_STALE_MINUTES is treated as abandoned (a crashed
    # process, a killed Task Scheduler run) rather than a permanent block,
    # same self-healing posture as this project's other app_meta markers
    # (post_gw_pipeline_started_event etc).
    lock_row = conn.execute(
        "SELECT value FROM app_meta WHERE key='strategic_plan_auto_started_at'"
    ).fetchone()
    if lock_row is not None:
        try:
            lock_ts = datetime.fromisoformat(lock_row["value"].replace("Z", "+00:00"))
            if lock_ts.tzinfo is None:
                lock_ts = lock_ts.replace(tzinfo=timezone.utc)
            if (now - lock_ts).total_seconds() / 60 < _STRATEGIC_PLAN_AUTO_STALE_MINUTES:
                return None  # a real prior auto-run is plausibly still in flight
        except ValueError:
            pass

    last = latest_decision_of_type(conn, "strategic_plan")
    if last is None:
        reason = "no strategic_plan decision has ever been logged"
    elif "current_recommendation" in last.detail and last.detail["current_recommendation"] is None:
        # Real self-healing fix (2026-08-29, "master live + strategic-plan
        # correction pass") - confirmed live: a `fpl strategic-plan --no-
        # current-action` search-diagnostic run (real, useful for inspecting
        # raw beam paths - see the search-width experiment in CLAUDE.md) can
        # become the latest `strategic_plan` row without ever computing
        # `current_recommendation`, leaving the dashboard's authoritative
        # decision null until a human remembers to re-run the CLI with the
        # flag on. This subprocess always runs plain `fpl strategic-plan`
        # (no flags below), which computes it by default - so treating "the
        # latest decision is incomplete" as its own trigger reason makes this
        # self-heal on the next scheduled cycle instead of staying stuck.
        # Checked via real KEY PRESENCE (not `.get(...) is None`) - an older
        # decision logged before this field existed at all has no key, and
        # must degrade to the squad_ids/change_events checks below, same
        # "missing field is not a signal" posture this function already
        # applies to `squad_ids` a few lines down - never a false trigger
        # just because a real historical row predates a schema addition.
        reason = "the last strategic_plan decision has no current_recommendation (a --no-current-action diagnostic run)"
    else:
        # Real "squad changed outside the model" check (2026-08-29) - a
        # transfer made directly in the official FPL app or a chip played by
        # hand changes `locked.squad_ids` with no corresponding player-level
        # `change_events` row (those only cover injury/price/lineup signals),
        # so the has_material_change_since check below would otherwise miss
        # it entirely. Only checked when the last decision actually recorded
        # its own squad (an older decision logged before this field existed
        # has `logged_squad_ids=None` - degrades to the change_events-only
        # check below, never a false trigger from a field that doesn't exist).
        logged_squad_ids = last.detail.get("squad_ids")
        if logged_squad_ids is not None and set(logged_squad_ids) != set(locked.squad_ids):
            reason = "locked squad has changed since the last strategic plan (real transfer/chip made outside the model)"
        else:
            change = has_material_change_since(conn, last.created_at, set(locked.squad_ids))
            if change is None:
                return None
            if change["entity"] == "player":
                row = conn.execute("SELECT web_name FROM players WHERE id=?", (change["entity_id"],)).fetchone()
                name = row["web_name"] if row is not None else f"player {change['entity_id']}"
                reason = f"{name}: {change['event_type']} ({change['old_value']} -> {change['new_value']})"
            else:
                reason = f"{change['entity']} {change['entity_id']}: {change['event_type']}"

    fpl_exe = Path(sys.executable).parent / ("fpl.exe" if sys.platform == "win32" else "fpl")
    if not fpl_exe.exists():
        return None  # real dev/test environment without an installed console script - a genuine no-op, not an error
    # A run still alive is never doubled, however long it has taken: the search grew past the 15-minute lock above and
    # each cycle started another (2026-12-02: four running at once, about 1.6GB of memory each).
    if _strategic_plan_running():
        return None

    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES ('strategic_plan_auto_started_at', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (now.isoformat(), now.isoformat()),
    )
    conn.commit()

    log_path = LOGS_DIR / "strategic_plan_auto.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_file:
        log_file.write(f"\n--- auto-triggered {now.isoformat()} ({reason}) ---\n")
        log_file.flush()
        # Idle priority: this job is ~20 minutes of one or more cores and is
        # the single largest CPU burst the system causes. It yields to
        # anything the user is running.
        creationflags = (
            subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS if sys.platform == "win32" else 0
        )
        subprocess.Popen(
            [str(fpl_exe), "strategic-plan"],
            stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            cwd=str(PROJECT_ROOT), creationflags=creationflags,
        )
    return reason


_EO_SAMPLE_AUTO_STALE_MINUTES = 120


_WEEK_PLAN_AUTO_STALE_MINUTES = 15


def _maybe_trigger_week_plan_refresh(conn, include_missing: bool = False) -> str | None:
    """Starts `fpl week-plan-refresh` as a detached, idle-priority process when the stored plan is out of date (a match
    finished, news landed, the squad moved). Called from the live engine the moment such an event arrives, so a gameweek's
    plan follows its results instead of waiting for the next 15-minute cycle, and at the end of every cycle. An in-flight
    start blocks a second until it finishes (15 minutes at most); the refresh itself decides again whether anything is owed."""
    from fpl_agent.optimization.week_plan import refresh_reason

    reason = refresh_reason(conn)
    if reason is None or (reason.startswith("no week plan") and not include_missing):
        return None
    now = datetime.now(timezone.utc)
    # A file, not an app_meta row: this runs inside the live engine's event handler while the emitting sync still holds its own
    # write transaction, and a second connection writing here would block for the full busy timeout (see materiality_engine).
    lock = DATA_DIR / "week_plan_refresh.started"
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < _WEEK_PLAN_AUTO_STALE_MINUTES * 60:
            return None
    except OSError:
        pass
    fpl_exe = Path(sys.executable).parent / ("fpl.exe" if sys.platform == "win32" else "fpl")
    if not fpl_exe.exists():
        return None
    try:
        lock.write_text(now.isoformat())
    except OSError:
        return None
    log_path = LOGS_DIR / "week_plan_auto.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_file:
        log_file.write(f"\n--- auto-triggered {now.isoformat()}: {reason} ---\n")
        log_file.flush()
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS if sys.platform == "win32" else 0
        subprocess.Popen(
            [str(fpl_exe), "week-plan-refresh"],
            stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(PROJECT_ROOT), creationflags=creationflags,
        )
    return reason


MAINTENANCE_EVERY_HOURS = 20


def _maybe_trigger_daily_maintenance() -> str | None:
    """A detached backup-and-tidy once a day, never beside a match in play. It needs seconds of exclusive database time at
    most, which a sync waits out; a file lock, because a backup that was never taken is the failure this exists to stop."""
    from fpl_agent.database.backup import latest_backup_age_hours

    age = latest_backup_age_hours()
    if age is not None and age < MAINTENANCE_EVERY_HOURS:
        return None
    lock = DATA_DIR / "daily_maintenance.started"
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 3600:
            return None
    except OSError:
        pass
    fpl_exe = Path(sys.executable).parent / ("fpl.exe" if sys.platform == "win32" else "fpl")
    if not fpl_exe.exists():
        return None
    lock.write_text(datetime.now(timezone.utc).isoformat())
    log_path = LOGS_DIR / "daily_maintenance.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_file:
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS if sys.platform == "win32" else 0
        subprocess.Popen([str(fpl_exe), "daily-maintenance"], stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         cwd=str(PROJECT_ROOT), creationflags=creationflags)
    return f"last backup {age:.0f}h ago" if age is not None else "no backup on record"


def _maybe_trigger_eo_sample(conn) -> str | None:
    """Starts `fpl sync-eo --event N` as a detached, idle-priority background
    process for the latest gameweek whose deadline has passed and which has no
    effective-ownership sample yet. The sample (750 managers, politely paced) takes
    around 25 minutes, far beyond Task Scheduler's 10-minute limit on this cycle,
    so it is never awaited. It feeds the Field screen and the live forecast with
    the field's real picks; a gameweek is sampled once, and an in-flight start
    blocks a second for two hours."""
    from fpl_agent.models.effective_ownership import sample_season

    now = datetime.now(timezone.utc)
    row = conn.execute(
        "SELECT MAX(id) AS event FROM events WHERE deadline_time IS NOT NULL AND deadline_time <= ?", (now.isoformat(),),
    ).fetchone()
    event = row["event"] if row else None
    if event is None:
        return None
    have = conn.execute(
        "SELECT 1 FROM player_sample_ownership_history WHERE event=? AND season=? LIMIT 1", (event, sample_season(conn)),
    ).fetchone()
    if have is not None:
        return None
    lock_row = conn.execute("SELECT value FROM app_meta WHERE key='eo_sample_auto_started_at'").fetchone()
    if lock_row is not None:
        try:
            lock_ts = datetime.fromisoformat(lock_row["value"].replace("Z", "+00:00"))
            if lock_ts.tzinfo is None:
                lock_ts = lock_ts.replace(tzinfo=timezone.utc)
            if (now - lock_ts).total_seconds() / 60 < _EO_SAMPLE_AUTO_STALE_MINUTES:
                return None
        except ValueError:
            pass
    fpl_exe = Path(sys.executable).parent / ("fpl.exe" if sys.platform == "win32" else "fpl")
    if not fpl_exe.exists():
        return None
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES ('eo_sample_auto_started_at', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (now.isoformat(), now.isoformat()),
    )
    conn.commit()
    log_path = LOGS_DIR / "eo_sample_auto.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_file:
        log_file.write(f"\n--- auto-triggered {now.isoformat()} (GW{event} locked, no sample) ---\n")
        log_file.flush()
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS if sys.platform == "win32" else 0
        subprocess.Popen(
            [str(fpl_exe), "sync-eo", "--event", str(event)],
            stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(PROJECT_ROOT), creationflags=creationflags,
        )
    return f"GW{event} has no effective-ownership sample"


def _maybe_trigger_chip_ladder(conn) -> str | None:
    """Starts `fpl chip-ladder` detached at idle priority when the stored wildcard ladder is missing or a day old: one
    wildcard draft per week of the window still ahead (about a minute each), far past this cycle's time budget."""
    from fpl_agent.optimization.chip_draft import LADDER_MAX_AGE_HOURS, ladder_events, stored_ladder

    if not ladder_events(conn):
        return None
    from fpl_agent.optimization.week_plan import refresh_reason

    if refresh_reason(conn) is not None:
        return None  # a plan rebuild comes first; the ladder is read from the plan's own state and can wait a cycle
    now = datetime.now(timezone.utc)
    have = stored_ladder(conn)
    if have:
        try:
            age = (now - datetime.fromisoformat(have["computed_at"])).total_seconds() / 3600
        except (KeyError, ValueError):
            age = 999
        if age < LADDER_MAX_AGE_HOURS:
            return None
    lock = conn.execute("SELECT value FROM app_meta WHERE key='chip_ladder_started_at'").fetchone()
    if lock is not None:
        try:
            if (now - datetime.fromisoformat(lock["value"])).total_seconds() < 3 * 3600:
                return None
        except ValueError:
            pass
    fpl_exe = Path(sys.executable).parent / ("fpl.exe" if sys.platform == "win32" else "fpl")
    if not fpl_exe.exists():
        return None
    conn.execute(
        "INSERT INTO app_meta (key, value, updated_at) VALUES ('chip_ladder_started_at', ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (now.isoformat(), now.isoformat()),
    )
    conn.commit()
    log_path = LOGS_DIR / "chip_ladder_auto.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as log_file:
        log_file.write(f"\n--- auto-triggered {now.isoformat()} ---\n")
        log_file.flush()
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS if sys.platform == "win32" else 0
        subprocess.Popen([str(fpl_exe), "chip-ladder"], stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         cwd=str(PROJECT_ROOT), creationflags=creationflags)
    return "wildcard ladder missing or a day old"


@cli.command("chip-ladder")
def chip_ladder_cmd():
    """Draft a wildcard for every week of its window still ahead and store what each is worth (the Plan page's ladder)."""
    from fpl_agent.models.projection_memo import projection_memo
    from fpl_agent.optimization.chip_draft import store_ladder

    conn = get_connection()
    try:
        with projection_memo(conn):
            out = store_ladder(conn)
        for r in out["ladder"]:
            click.echo(f"GW{r['event']}: +{r['gain']:.1f} over the horizon ({r['moves']} moves){'' if r['proven'] else ' (unproven)'}")
    finally:
        conn.close()


def _write_dashboard(
    gw_window: int = 1, must_include_ids: set[int] | None = None, must_start_ids: set[int] | None = None,
    exclude_ids: set[int] | None = None, force: bool = False,
) -> None:
    """Regenerates the legacy HTML dashboard and the live snapshot. Without `force`
    the HTML is only rebuilt when `legacy_dashboard_html` is on in config/power.yaml:
    the React app reads the APIs and the snapshot, and the rebuild cost about a
    minute of CPU on every 15-minute cycle. The snapshot is written either way."""
    conn = get_connection()
    try:
        if not force and not load_power_config().legacy_dashboard_html:
            from fpl_agent.monitoring.live_snapshot import write_live_snapshot

            write_live_snapshot(conn, maybe_fetch_live_payload(conn), path=DATA_DIR / "live_snapshot.json")
            return _dashboard_path()
        # Real fix, 2026-08-21 (superseded same day by the locked-squad
        # product architecture pass - see generate_dashboard_html's own
        # docstring): this function used to pre-resolve the locked
        # `build_team` decision itself and pass it down as explicit
        # override args. That now DOUBLE-resolves against
        # generate_dashboard_html's own, strictly better lock check
        # (optimization.locked_squad.get_locked_squad, which also checks
        # the real synced FPL squad first) - passing pre-resolved args down
        # made generate_dashboard_html treat a genuine bare call as if it
        # were a deliberate Mode-A override, which is exactly backwards
        # (confirmed live: it rendered "Optimizer Recommendation" instead
        # of "My Locked Squad" for an already-locked, already-synced real
        # squad). generate_dashboard_html is now the single place that
        # decides "bare call -> check the lock" - this function just passes
        # whatever the caller gave it straight through, unchanged.
        live_payload = maybe_fetch_live_payload(conn)
        # Real torn-read fix (2026-08-29, "live command centre" pass, direct
        # spec requirement: "ONE DASHBOARD RENDER = ONE COHERENT STATE").
        # `generate_dashboard_html` is a genuinely pure function of DB state
        # (no writes anywhere in its own call tree, checked directly) but
        # issues dozens of separate SELECTs on this one connection with no
        # explicit transaction - Python's sqlite3 module does NOT hold an
        # implicit transaction open across bare SELECTs, so a real
        # concurrently-running writer (this project's own scheduled
        # `run-scheduled`/`live-match-poll`, independent of this process)
        # committing BETWEEN two of those SELECTs could make one render
        # combine a new value for one field with an old value for another -
        # the exact class of bug already found once in `my_team.py`'s own
        # torn read. An explicit `BEGIN` here gives this connection a real,
        # consistent point-in-time snapshot for the WAL-mode DB (concurrent
        # writers keep committing new WAL frames undisturbed; this
        # transaction's own reads keep seeing the state as of this BEGIN,
        # SQLite's standard MVCC guarantee) - rolled back, never committed,
        # since nothing here is meant to persist.
        conn.execute("BEGIN")
        try:
            html_content = generate_dashboard_html(
                conn, live_payload=live_payload, gw_window=gw_window,
                must_include_ids=must_include_ids, must_start_ids=must_start_ids, exclude_ids=exclude_ids,
            )
        finally:
            conn.rollback()
        # Keeps the cheap live_snapshot.json channel in sync with every real
        # dashboard regen too (not just live-match-poll's own faster
        # cadence) - reuses the SAME already-fetched live_payload, no second
        # network call. See monitoring/live_snapshot.py's own docstring.
        try:
            from fpl_agent.monitoring.live_snapshot import write_live_snapshot

            write_live_snapshot(conn, live_payload, path=DATA_DIR / "live_snapshot.json")
        except Exception:
            logging.getLogger("fpl_agent.dashboard").exception(
                "write_live_snapshot failed during dashboard regen - not fatal to the regen itself"
            )
    finally:
        conn.close()
    path = _dashboard_path()
    path.write_text(html_content, encoding="utf-8")
    return path


@cli.command()
@click.option("--gw-window", default=1, type=int, help="fixtures to sum for the Recommended Squad panel, same as `fpl build-team --gw-window`")
@click.option("--must-include", default=None, help="comma-separated player ids to force into the Recommended Squad panel")
@click.option("--must-start", default=None, help="comma-separated player ids to force into the starting XI specifically")
@click.option("--exclude", default=None, help="comma-separated player ids to bar from selection entirely")
def dashboard(gw_window: int, must_include: str | None, must_start: str | None, exclude: str | None):
    """Generate (or regenerate) the local HTML dashboard - the same one
    `fpl run-scheduled` regenerates every cycle (which always uses the
    defaults - GW1, no forced picks - `--gw-window`/`--must-include` are
    for an explicit manual regen only). Open data/dashboard.html in a
    browser and leave the tab open; it live-updates via the
    live_snapshot.json poll (2026-08-28, "remove the two competing live/
    refresh concepts" fix - no more periodic full-page reload as the
    user-facing freshness mechanism, only a silent multi-minute safety net
    if the poll itself never once succeeds). A published, always-fresh,
    no-Claude-open public WEBSITE isn't reachable with this project's
    local, free-resources-only architecture (a published Artifact page
    can't read this local database or fetch external data on its own) -
    this is the honest, real equivalent: local, genuinely automatic once
    the scheduler is running, zero extra cost."""
    parsed_must_include = _parse_squad_option(must_include)
    must_include_ids = set(parsed_must_include) if parsed_must_include else None
    parsed_must_start = _parse_squad_option(must_start)
    must_start_ids = set(parsed_must_start) if parsed_must_start else None
    if must_start_ids:
        must_include_ids = (must_include_ids or set()) | must_start_ids
    parsed_exclude = _parse_squad_option(exclude)
    exclude_ids = set(parsed_exclude) if parsed_exclude else None
    path = _write_dashboard(
        gw_window=gw_window, must_include_ids=must_include_ids, must_start_ids=must_start_ids,
        exclude_ids=exclude_ids, force=True,
    )
    click.echo(f"wrote {path}")
    click.echo("open it in a browser and leave the tab open - it live-updates via the snapshot poll, no periodic reload")


@cli.command()
@click.option("--limit", default=20, help="max players to show")
@click.option("--position", default=None, help="filter by GKP/DEF/MID/FWD")
@click.option("--gw-window", default=1, help="fixtures averaged into the per-match estimate")
def projections(limit: int, position: str | None, gw_window: int):
    """Top players by expected points. Calibrated model (Dixon-Coles + devigged
    odds + shrinkage-regressed player rates) - see models/expected_points.py's
    docstring for what each component is and is not."""
    conn = get_connection()
    results = []
    for r in conn.execute("SELECT id, web_name FROM players WHERE removed=0").fetchall():
        ep = expected_points(conn, r["id"], n_gw=gw_window)
        if position and ep.position != position.upper():
            continue
        results.append((r["web_name"], ep))
    conn.close()

    results.sort(key=lambda x: x[1].median, reverse=True)
    click.echo(f"model_version={MODEL_VERSION} (see models/expected_points.py for component caveats)")
    for name, ep in results[:limit]:
        click.echo(
            f"{name:<20} {ep.position:<4} floor={ep.floor:>5} median={ep.median:>5} "
            f"ceiling={ep.ceiling:>5} conf={ep.confidence:<6} exp_min={ep.expected_minutes:>4}"
        )


@cli.command("source-status")
def source_status():
    """Show last success/failure per data source."""
    conn = get_connection()
    statuses = get_source_health(conn)
    conn.close()
    if not statuses:
        click.echo("no sources synced yet — run `fpl sync`")
        return
    for s in statuses:
        state = "OK" if s.failure_count == 0 and s.last_success else "DEGRADED"
        click.echo(f"{s.source_name:<20} {state:<9} last_success={s.last_success} failures={s.failure_count} latency={s.latency_ms}ms")


_SCHEDULER_TASK_NAME = "FPLAgentSync"  # must match scripts/setup_scheduler.ps1's default
_LIVE_POLL_TASK_NAME = "FPLAgentLivePoll"  # must match scripts/setup_live_poll_scheduler.ps1's default
_LIVE_SERVER_TASK_NAME = "FPLAgentLiveServer"  # must match scripts/setup_live_server_scheduler.ps1's default


@cli.command("scheduler-status")
def scheduler_status():
    """Check whether the Windows Task Scheduler entries exist, when they
    last/next ran, and whether that's actually healthy against each task's
    own real registered cadence.

    Real gap fixed 2026-08-29 (master automation pass, restart-recovery
    audit): this only ever checked `FPLAgentSync` (the slow-cadence data
    sync) - `FPLAgentLivePoll` (the fast live-match poller,
    `setup_live_poll_scheduler.ps1`) is a REAL, separately-registered daemon
    task this project's own CLAUDE.md documents as required for live-GW
    behavior, but this command silently said nothing about it either way -
    a real gap in the one command whose whole job is "prove the daemon is
    actually running unattended". Now reports all three real tasks, never
    claiming the daemon is healthy while only checking part of it.

    Real gap fixed 2026-09-02 (autonomous-runtime audit, direct user report:
    real optimizer runs silently stopped for ~40h while this command and
    `fpl readiness` both kept reporting a registered task as fine): raw
    State/NextRunTime fields alone don't say whether `LastRunTime` has
    actually fallen behind the task's own registered cadence - added a real
    OK/STALE/CRITICAL verdict per task (`scheduler.status.assess_task_health`)
    alongside the raw fields, same logic `fpl readiness`'s Scheduler row now
    uses."""
    if sys.platform != "win32":
        click.echo("scheduler-status only supports Windows Task Scheduler currently")
        return

    for task_name, setup_script in (
        (_SCHEDULER_TASK_NAME, "scripts\\setup_scheduler.ps1"),
        (_LIVE_POLL_TASK_NAME, "scripts\\setup_live_poll_scheduler.ps1"),
        (_LIVE_SERVER_TASK_NAME, "scripts\\setup_live_server_scheduler.ps1"),
    ):
        info = check_scheduler_registered(task_name)
        if info is None:
            click.echo(f"task '{task_name}' not registered")
            click.echo(f"  register with: powershell -ExecutionPolicy Bypass -File {setup_script}")
            continue
        click.echo(f"task '{task_name}':")
        for key, value in info.items():
            click.echo(f"  {key}={value}")
        health = assess_task_health(task_name, info=info)
        click.echo(f"  health={health.status} ({health.detail})")


@cli.command("live-bonus")
@click.option("--event", "event_num", default=None, type=int, help="gameweek number (default: current/next event)")
def live_bonus_cmd(event_num: int | None):
    """Real-time provisional bonus points from FPL's own official live-event
    endpoint (Tier 1, not a model) - the top 3 BPS scorers in each currently
    in-progress or just-finished fixture, real official 3-2-1 tie handling.
    Empty before kickoff and for any gameweek that hasn't started - that's
    the honest state, not a failure. Single-shot like every other command
    here; for a live-updating terminal view during an actual match, run this
    in your own shell loop (e.g. `while true; do fpl live-bonus; sleep 30; done`
    on bash, or the PowerShell equivalent)."""
    conn = get_connection()
    if event_num is None:
        # live_or_reference_event(), not _reference_event() - during the
        # entire real GW1 match window is_next has already flipped to GW2
        # (it tracks the deadline, not kickoff/full-time), which would make
        # the default here silently check the wrong, not-yet-started event.
        event_num = live_or_reference_event(conn)
        if event_num is None:
            click.echo("no reference gameweek found (no upcoming fixtures)", err=True)
            conn.close()
            raise SystemExit(1)

    adapter = FPLApiAdapter()
    try:
        payload = adapter.fetch_event_live(event_num).data
    except SourceFetchError as e:
        update_source_health(conn, f"fpl_api_event_live_{event_num}", success=False, error=str(e))
        click.echo(f"live-bonus failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e
    update_source_health(conn, f"fpl_api_event_live_{event_num}", success=True)

    rows = compute_live_bonus(conn, payload)
    conn.close()

    if not rows:
        click.echo(f"no live data for event {event_num} yet - not kicked off, or the gameweek has no minutes played")
        return

    click.echo(f"{'Fixture':>7} {'Player':<20} {'BPS':>4} {'Bonus':>5} {'Confirmed':>9}  Min  G  A  DefCon")
    current_fixture = None
    for r in rows:
        if r.fixture_id != current_fixture:
            if current_fixture is not None:
                click.echo()
            current_fixture = r.fixture_id
        confirmed = str(r.confirmed_bonus) if r.confirmed_bonus is not None else "-"
        # DEFCON (2026-08-21) - "-" for a position the rule doesn't apply to
        # (GKP), never a fabricated "0/None".
        if r.defcon_threshold is None:
            defcon_col = "-"
        else:
            defcon_col = f"{r.defensive_contribution}/{r.defcon_threshold}" + (" (+2)" if r.defcon_reached else "")
        click.echo(
            f"{r.fixture_id:>7} {r.web_name:<20} {r.bps:>4} {r.provisional_bonus:>5} {confirmed:>9}  "
            f"{r.minutes:>3}  {r.goals_scored}  {r.assists}  {defcon_col}"
        )


@cli.command("live-rank")
@click.option("--entry-id", "entry_id_opt", default=None, type=int, help="FPL entry id (default: the saved my-team entry id)")
@click.option("--event", "event_num", default=None, type=int, help="gameweek number (default: current/next event) - only used by the self-built-estimator fallback path")
@click.option("--sample-size", default=300, type=int, help="reference managers to sample (heaviest network call in this project - see the command's own warning) - only used by the self-built-estimator fallback path")
@click.option("--force", is_flag=True, help="resample even if a reference sample already exists for this event - only used by the self-built-estimator fallback path")
@click.option("--no-livefpl", is_flag=True, help="skip LiveFPL and go straight to this project's own self-built stratified-sample estimator")
def live_rank_cmd(entry_id_opt: int | None, event_num: int | None, sample_size: int, force: bool, no_livefpl: bool):
    """Your real live overall rank. PRIMARY source (2026-08-27, direct user
    instruction): LiveFPL's own real, free, public JSON endpoint for this
    exact entry id - live-verified this session (see ingestion/livefpl_
    source.py's own docstring for the real network-capture evidence). Falls
    back to this project's own self-built stratified-sample estimator
    (models/live_rank.py) only if LiveFPL is unreachable, or with
    --no-livefpl. The self-built path's own real, disclosed limitations
    (uncalibrated, no autosub modeling, heaviest network call in this
    project) are unchanged - see its own docstring."""
    conn = get_connection()
    entry_id = entry_id_opt if entry_id_opt is not None else get_my_team_entry_id(conn)
    if entry_id is None:
        click.echo("no entry id - pass --entry-id or run `fpl my-team --entry-id <id>` first", err=True)
        conn.close()
        raise SystemExit(1)

    if not no_livefpl:
        try:
            snapshot = fetch_livefpl_snapshot(entry_id)
        except LiveFPLFetchError as e:
            update_source_health(conn, _LIVEFPL_SOURCE_NAME, success=False, error=str(e))
            click.echo(f"LiveFPL unreachable ({e}) - falling back to the self-built estimator", err=True)
        else:
            update_source_health(conn, _LIVEFPL_SOURCE_NAME, success=True)
            decision_id = _log_livefpl_rank_decision(conn, snapshot)
            conn.close()
            click.echo(f"decision_id={decision_id}  source=livefpl")
            click.echo(f"manager: {snapshot.name}   GW{snapshot.curgw}: {snapshot.gw_points} pts")
            if snapshot.post_subs_rank is not None:
                click.echo(
                    f"live rank: {snapshot.post_subs_rank:,}"
                    + (f"  ({snapshot.rank_gain:+,} vs pre-GW)" if snapshot.rank_gain is not None else "")
                )
            else:
                click.echo("LiveFPL returned a snapshot with no rank field yet")
            return

    if event_num is None:
        event_num = live_or_reference_event(conn)
        if event_num is None:
            click.echo("no reference gameweek found (no upcoming fixtures)", err=True)
            conn.close()
            raise SystemExit(1)

    try:
        sync_my_team(conn, entry_id, event=event_num)
    except SourceFetchError as e:
        click.echo(f"my-team sync failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e

    my_picks = [
        (r["player_id"], r["multiplier"])
        for r in conn.execute(
            "SELECT player_id, multiplier FROM my_team_picks WHERE entry_id=? AND event=?",
            (entry_id, event_num),
        ).fetchall()
    ]
    gw_summary = conn.execute(
        "SELECT total_points, points FROM my_team_gw_summary WHERE entry_id=? AND event=?",
        (entry_id, event_num),
    ).fetchone()
    if not my_picks or gw_summary is None or gw_summary["total_points"] is None:
        click.echo(
            f"no real picks/points synced for entry {entry_id} event {event_num} yet - "
            "event may not have locked, or `fpl my-team` hasn't been run against it", err=True,
        )
        conn.close()
        raise SystemExit(1)

    adapter = FPLApiAdapter()
    try:
        live_payload = adapter.fetch_event_live(event_num).data
    except SourceFetchError as e:
        update_source_health(conn, f"fpl_api_event_live_{event_num}", success=False, error=str(e))
        click.echo(f"live-rank failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e
    update_source_health(conn, f"fpl_api_event_live_{event_num}", success=True)

    pre_gw_total = gw_summary["total_points"] - (gw_summary["points"] or 0)
    my_live_points = estimate_squad_live_points(my_picks, live_payload)
    my_current_total = pre_gw_total + my_live_points

    reference = get_live_rank_reference(conn, event_num)
    if not reference or force:
        click.echo(f"sampling {sample_size} reference managers across the full rank range - this can take a while...")
        try:
            sample_result = sample_live_rank_reference(
                conn, event_num, live_payload, target_sample_size=sample_size, force=force,
            )
        except ValueError as e:
            click.echo(f"live-rank failed: {e}", err=True)
            conn.close()
            raise SystemExit(1) from e
        click.echo(
            f"reference sample: {sample_result['sample_size']} managers "
            f"({sample_result['managers_failed']} failed" +
            (", aborted early)" if sample_result["aborted_early"] else ")")
        )
        reference = get_live_rank_reference(conn, event_num)

    if not reference:
        click.echo("reference sample produced zero usable managers - cannot estimate a rank this cycle", err=True)
        conn.close()
        raise SystemExit(1)

    total_players_row = conn.execute("SELECT value FROM app_meta WHERE key='total_players'").fetchone()
    total_players = int(total_players_row["value"]) if total_players_row else 11_000_000
    estimate = estimate_live_rank(reference, my_current_total, total_players)

    decision_id = log_decision(
        conn, "live_rank",
        summary=f"estimated live rank ~{estimate.estimated_rank:,} (event {event_num}, {my_current_total:.0f} pts)",
        detail={
            "entry_id": entry_id, "event": event_num, "pre_gw_total": pre_gw_total,
            "live_points": my_live_points, "current_total": my_current_total,
            "estimated_rank": estimate.estimated_rank, "rank_lower_bound": estimate.rank_lower_bound,
            "rank_upper_bound": estimate.rank_upper_bound, "sample_size": estimate.sample_size,
            "bracketed": estimate.bracketed, "precision": estimate.precision,
        },
        confidence="low",
    )
    conn.close()

    click.echo(f"decision_id={decision_id}")
    click.echo(f"pre-GW total: {pre_gw_total}   live points this GW: {my_live_points:.0f}   current total: {my_current_total:.0f}")
    if estimate.precision == "degenerate":
        # Real, honest gate (2026-08-27, direct user directive: "never
        # display the fake ~37 as if it were my actual rank" / "do NOT
        # attempt another approximation that produces a convincing-looking
        # fake number"). The estimate is still logged above (a real record
        # of what the sample produced, for history/debugging) but never
        # printed as a rank - see monitoring/dashboard.py's identical gate
        # for the same reasoning.
        click.echo(
            f"Live rank unavailable: the real sample of {estimate.sample_size} managers returned mostly "
            "identical page-level ranks (not enough real distinct data to estimate honestly) - "
            f"only {len({r for r, _ in reference})} distinct real rank values were observed"
        )
        return
    click.echo(f"estimated live rank: ~{estimate.estimated_rank:,}  (real bracket {estimate.rank_lower_bound:,}-{estimate.rank_upper_bound:,}, {estimate.sample_size} sampled managers)")
    if estimate.precision == "approximate":
        click.echo(
            "  NOTE: real FPL standings data for this sample was mostly page-level, not per-entry, rank "
            "granularity - treat this figure as approximate, not precise"
        )
    if not estimate.bracketed:
        click.echo("NOTE: your total fell outside the sampled range - this is a much cruder bound, not a precise interpolation.")
    click.echo(
        "Uncalibrated estimate (real research-backed method, no fitted results yet - see "
        "models/live_rank.py) - does not model autosubs, a non-appearing starter counts as 0."
    )


@cli.command("live-watch")
@click.option("--squad", "squad_arg", default=None,
              help="comma-separated player ids to track (default: the current recommended squad)")
@click.option("--interval", default=75, type=int, help="poll interval in seconds (default 75)")
@click.option("--max-hours", default=3.0, type=float, help="safety cap on total watch duration")
@click.option("--deliver/--no-deliver", default=True,
              help="push through configured notifiers (terminal always; Telegram/Discord if configured) - "
                   "--no-deliver prints to terminal only, bypassing config")
def live_watch_cmd(squad_arg: str | None, interval: int, max_hours: float, deliver: bool):
    """Fast-polling live-match watch: pushes a notification the moment a
    tracked squad player scores, assists, gains provisional bonus, or is
    sent off - diffed against FPL's own official live-event feed, real
    Tier 1 data, never fabricated. A deliberate, narrow exception to this
    project's 'single-shot command, no permanent background loop'
    convention (see `fpl live-bonus`'s own docstring): detecting a NEW
    goal needs a diff against the previous poll, and that diff state is
    far simpler to keep in one running process's memory across a ~75s
    cadence than to persist and reconcile across ~80 separate single-shot
    invocations over a ~2-hour match window. Run this yourself during a
    live gameweek (e.g. in its own terminal) - it is NOT registered with
    the Windows Task Scheduler, matching the same explicit-opt-in bar this
    project already applied to the regular sync scheduler. Stops
    automatically once every fixture in the reference gameweek is
    finished, hits --max-hours, or is interrupted with Ctrl+C."""
    conn = get_connection()

    if squad_arg:
        try:
            squad_ids = {int(x) for x in squad_arg.split(",") if x.strip()}
        except ValueError as e:
            click.echo("--squad must be a comma-separated list of player ids", err=True)
            conn.close()
            raise SystemExit(1) from e
    else:
        # Same real gap as the scheduled-dashboard squad mismatch (see
        # optimization/build_team.py::resolve_locked_constraints) - a bare
        # unconstrained generate_build_team_report() call here would watch a
        # fresh, different squad from whatever the user actually locked via
        # `fpl build-team --must-include ...`, exactly the failure caught
        # live 2026-08-21: live-watch started tracking 15 different players
        # for the wrong reasons minutes before a real kickoff.
        try:
            locked = resolve_locked_constraints(conn)
        except LockedDecisionIncomplete as exc:
            logging.getLogger("fpl_agent.cli").warning(
                "live-watch: %s - falling back to the unconstrained default", exc
            )
            locked = None
        if locked is not None:
            report = generate_build_team_report(
                conn, gw_window=locked.gw_window, must_include_ids=set(locked.must_include_ids) or None,
                must_start_ids=set(locked.must_start_ids) or None, exclude_ids=set(locked.exclude_ids) or None,
            )
        else:
            report = generate_build_team_report(conn)
        if not report.structures or not report.structures[0].result.squad:
            click.echo("no squad available - pass --squad explicitly or run fpl build-team first", err=True)
            conn.close()
            raise SystemExit(1)
        squad_ids = {c.player_id for c in report.structures[0].result.squad}
        click.echo(f"no --squad given - tracking the current recommended squad ({len(squad_ids)} players)")

    # live_or_reference_event(), not _reference_event() - is_next flips to
    # the FOLLOWING gameweek the moment a deadline passes, well before that
    # gameweek's own matches kick off (and it stays flipped through the
    # whole live weekend, since events.finished only flips once bonus is
    # confirmed days later) - defaulting to _reference_event() here would
    # make live-watch silently watch the wrong, not-yet-started gameweek
    # for the entire real GW1 window.
    event_num = live_or_reference_event(conn)
    if event_num is None:
        click.echo("no reference gameweek found (no upcoming fixtures)", err=True)
        conn.close()
        raise SystemExit(1)

    notifier = configured_notifiers(conn) if deliver else TerminalNotifier()
    adapter = FPLApiAdapter()
    poll_state: dict[int, LiveBonusRow] = {}
    stop_at = time.monotonic() + max_hours * 3600
    # Each poll's fetch_event_live() call writes a fresh timestamped raw file
    # (save_raw() never overwrites, same pattern every adapter call uses for
    # its audit trail) - fine for a single fpl live-bonus call, but at a 75s
    # default interval over up to --max-hours this loop can poll ~150 times,
    # and the regular scheduler's own prune_raw() cycle (15-60min, see
    # scheduler/adaptive.py) isn't guaranteed to run inside a single watch
    # session. Pruning here too keeps this session self-contained rather than
    # silently relying on a concurrent process to clean up after it.
    next_prune_at = time.monotonic()
    _PRUNE_INTERVAL_SECONDS = 900
    click.echo(
        f"watching event {event_num}, squad {sorted(squad_ids)}, every {interval}s "
        f"(max {max_hours}h) - Ctrl+C to stop"
    )

    try:
        while time.monotonic() < stop_at:
            totals = conn.execute(
                "SELECT COUNT(*) AS total, SUM(finished) AS done FROM fixtures WHERE event=?", (event_num,)
            ).fetchone()
            if totals and totals["total"] and totals["done"] == totals["total"]:
                click.echo("all fixtures finished for this gameweek - stopping")
                break

            try:
                payload = adapter.fetch_event_live(event_num).data
            except SourceFetchError as e:
                update_source_health(conn, f"fpl_api_event_live_{event_num}", success=False, error=str(e))
                click.echo(f"poll failed: {e} - retrying next cycle", err=True)
                time.sleep(interval)
                continue
            update_source_health(conn, f"fpl_api_event_live_{event_num}", success=True)

            if time.monotonic() >= next_prune_at:
                try:
                    prune_raw(load_storage_budget().raw_retention_hours)
                except Exception:
                    pass  # storage housekeeping must never interrupt live tracking
                next_prune_at = time.monotonic() + _PRUNE_INTERVAL_SECONDS

            rows = [r for r in compute_live_bonus(conn, payload) if r.player_id in squad_ids]
            events, poll_state = diff_live_rows(poll_state, rows)
            for ev in events:
                alert = Alert(
                    change_event_id=0, event_type=ev.kind, entity="player", entity_id=ev.player_id,
                    severity="HIGH", old_value=ev.web_name, new_value=ev.detail,
                    detected_at=datetime.now(timezone.utc).isoformat(),
                )
                notifier.send(alert)

            time.sleep(interval)
    except KeyboardInterrupt:
        click.echo("\nstopped")
    finally:
        conn.close()


@cli.command("live-match-poll")
@click.option("--interval", default=15, type=int,
              help="poll interval in seconds while a match is genuinely LIVE/HALFTIME (default 15, "
              "2026-08-29 tightened from 25 - direct spec target 'ULTRA-LIVE ~10-15s', no rate-limit "
              "evidence found against FotMob's public endpoint this session)")
@click.option("--max-hours", default=3.0, type=float, help="safety cap on total watch duration")
@click.option(
    "--gated", is_flag=True,
    help="Power-gated: stop as soon as the active window (deadline run-up and the gameweek's matches) closes.",
)
def live_match_poll_cmd(interval: int, max_hours: float, gated: bool):
    """Fast, real live-match polling for Match Intelligence Core (2026-08-21,
    live-match-feed pass) - a deliberate, narrow exception to this project's
    single-shot-command convention, same shape as `fpl live-watch` (which
    this is NOT a duplicate of - see ownership split below). Separate from:
    - the regular `fpl run-scheduled` cadence (15min-6h, deadline-aware) -
      unchanged, still handles FPL sync/lineups/news/my-team/alerts;
    - `fpl live-watch` (~75s) - FPL FANTASY events (goals/assists/bonus/
      DEFCON for YOUR squad specifically, pushed as notifications).
    This command owns RAW FOOTBALL EVENTS (real match incidents/commentary
    evidence - goals/cards/subs/shots, straight from FotMob, never LLM-
    authored) - refreshing match_intelligence/player_match_state/
    team_match_state/match_events, the real data the dashboard's Match
    Centre reads. Only polls fast while a tracked match is genuinely LIVE/
    HALFTIME - backs off to a slow pre-kickoff cadence (never hammers
    FotMob for a match that hasn't started) and stops entirely once nothing
    tracked remains not-FULL_TIME (a real FULL_TIME triggers one final sync
    - the qualitative Slice A2 analysis itself stays a separate, deliberate
    skill invocation once `fpl match-report` shows FULL_TIME, unchanged).

    Real single-instance lock (2026-08-29, "final runtime reliability pass"
    P0 ask) - a real confirmed production condition this closes: restarting
    the `FPLAgentLivePoll` Task Scheduler registration can leave an OLD,
    already-running instance alive alongside a NEW one (a long-lived
    process holds its own imports in memory; Task Scheduler's own Stop
    action doesn't guarantee the process tree actually dies). A second
    instance exits cleanly (exit code 0, not an error) rather than running
    alongside the first and racing it for the same `live_snapshot.json`
    file. See `scheduler/process_lock.py` for the real stale-lock recovery
    logic (a lock left by a genuinely dead PID - a crash, a kill - is
    reclaimed automatically on the next start, never needs a human to
    delete the file by hand)."""
    from fpl_agent.scheduler.process_lock import acquire_singleton_lock, release_singleton_lock

    lock = acquire_singleton_lock()
    if not lock.acquired:
        click.echo(f"live-match-poll: {lock.reason} - exiting cleanly")
        return
    conn = get_connection()
    # Real fast-engine wiring (2026-08-29, "live architecture rebuild" pass) -
    # registers real event-bus subscribers against this connection before
    # any real `sync_match` call below can publish an event for them to
    # react to (this loop calls `sync_match` directly, not through
    # `refresh_in_progress_matches`, so it needs its own registration).
    from fpl_agent.events.bus import bus as _event_bus
    from fpl_agent.live import fast_engine as _fast_engine
    from fpl_agent.live import materiality_engine as _materiality_engine

    _fast_engine.register(conn, _event_bus)
    _materiality_engine.register(_event_bus)
    # Resolved once, not re-resolved every tick - matches run_scheduled's own
    # pattern (2026-08-22, automation-lifecycle pass). Threaded into every
    # sync_match call below so a real lineup-confirmation transition fires
    # its change_events row within this loop's own fast cadence, not only on
    # the slower run-scheduled tick.
    tracked_squad_ids = resolve_tracked_squad_ids(conn)
    stop_at = time.monotonic() + max_hours * 3600
    consecutive_failures = 0
    fotmob_retry_at = 0.0
    pre_kickoff_interval = max(interval * 4, 60)
    max_backoff_seconds = 120

    click.echo(
        f"live-match-poll: {interval}s while LIVE/HALFTIME, {pre_kickoff_interval}s pre-kickoff - Ctrl+C to stop"
    )

    from fpl_agent.config import load_power_config
    from fpl_agent.scheduler.power_window import gate_says_active

    stop_outside_window = gated and load_power_config().enabled

    try:
        while time.monotonic() < stop_at:
            if stop_outside_window and gate_says_active() is False:
                click.echo("live-match-poll: the active window has closed - stopping")
                break
            # Auto-discovery (matchday-autonomy pass, 2026-08-22) - closes
            # the real remaining manual step: this used to require a human
            # to have already run `fpl sync-match <home> <away>` by hand for
            # every fixture before this loop would ever see it. Cheap once
            # today's fixtures are already registered (a local DB read, no
            # network) - only issues a real request for a genuinely new,
            # not-yet-tracked fixture. Non-fatal: a discovery hiccup must
            # never stop an otherwise-healthy poll of already-tracked matches.
            try:
                discover_and_register_matches(conn)
            except Exception as e:
                click.echo(f"live-match-poll: auto-discovery failed this tick ({e}) - continuing", err=True)

            rows = conn.execute(
                "SELECT mi.id, mi.fotmob_match_id, mi.status AS prior_status, mi.kickoff_utc, "
                "ht.name AS home_name, at.name AS away_name "
                "FROM match_intelligence mi "
                "JOIN teams ht ON ht.id = mi.home_team_id JOIN teams at ON at.id = mi.away_team_id "
                "WHERE mi.status != 'FULL_TIME'"
            ).fetchall()
            if not rows:
                click.echo("no tracked match left to poll (none active, or all finished) - stopping")
                break

            any_live = False
            any_failure = False
            any_full_time_transition = False
            # Real gap found + fixed 2026-08-29 (direct user report: "games
            # online but i dont see it on dashboard") - `_write_dashboard()`
            # below only ever fired on a real FULL_TIME transition (a
            # deliberate 2026-08-28 perf fix so this loop's fast tick never
            # re-triggers the ~1-minute full regen). But a match's FIRST
            # transition into LIVE/HALFTIME needs a real full regen too - a
            # brand-new match has no existing DOM card yet for the browser's
            # own ~10s snapshot poll to patch (that poll can only update an
            # ALREADY-rendered match card's score/stats, confirmed by its own
            # docstring: "a brand-new match transitioning to LIVE with no
            # existing card yet is a real, disclosed gap this fragment-swap
            # alone can't close"). Without this, a genuinely live match could
            # sit invisible on the dashboard for however long until the next
            # regular `run_scheduled` regen - a real violation of the user's
            # own "no delays, everything must update automatically" standing
            # directive. Gated to a genuine not-live -> live/halftime
            # transition specifically (never every tick a match stays live),
            # so this stays exactly as rare/cheap as the FULL_TIME case.
            any_new_live_transition = False
            # A refusing FotMob is backed off on its own (2026-12-05): the loop, and with it the live snapshot of FPL's
            # points, bonus and rank, keeps its pace; only the FotMob calls wait.
            fotmob_skipped = time.monotonic() < fotmob_retry_at
            if fotmob_skipped:
                any_failure = True
            # A match already in play keeps the live pace whether or not FotMob answers this tick.
            if any(r["prior_status"] in ("LIVE", "HALFTIME") for r in rows):
                any_live = True
            from fpl_agent.providers.bsd import stand_in_providers
            from fpl_agent.providers.espn import fill_xg_from_fpl

            stand_ins = stand_in_providers(conn)

            def _from_espn(row, kickoff):
                # While FotMob refuses (2026-12-05): BSD (shots, ratings), the Premier League's own feed (Opta), then
                # ESPN, from 90 minutes before kickoff.
                if datetime.now(timezone.utc) < kickoff - timedelta(minutes=90):
                    return None
                res = None
                for prov in stand_ins:
                    try:
                        res = sync_match(conn, row["home_name"], row["away_name"], kickoff.date(), tracked_squad_ids, provider=prov)
                        break
                    except FotMobFetchError as e:
                        click.echo(f"live-match-poll: {row['home_name']} v {row['away_name']} - {prov.source_name} failed ({e})", err=True)
                if res is None:
                    return None
                try:
                    from fpl_agent.ingestion.live_ticker import apply_ticker_overlay

                    apply_ticker_overlay(conn, res["match_id"])
                except Exception as e:
                    click.echo(f"live-match-poll: commentary overlay failed ({e}) - continuing", err=True)
                try:
                    fill_xg_from_fpl(conn, res["match_id"], maybe_fetch_live_payload(conn))
                except Exception as e:
                    click.echo(f"live-match-poll: FPL xG fill failed ({e}) - continuing", err=True)
                return res

            for row in rows:
                if not row["kickoff_utc"]:
                    continue
                try:
                    kickoff = datetime.fromisoformat(row["kickoff_utc"].replace("Z", "+00:00"))
                except ValueError:
                    continue
                fotmob_error = None
                try:
                    if fotmob_skipped:
                        result = _from_espn(row, kickoff)
                        if result is None:
                            continue
                    else:
                        result = sync_match(conn, row["home_name"], row["away_name"], kickoff.date(), tracked_squad_ids)
                except FotMobFetchError as e:
                    any_failure = True
                    fotmob_error = str(e)
                    result = _from_espn(row, kickoff)
                    if result is not None:
                        click.echo(f"live-match-poll: {row['home_name']} v {row['away_name']} - FotMob refused, read from a stand-in")
                if result is None and not fotmob_skipped:
                    last_success_row = conn.execute(
                        "SELECT last_success FROM source_health WHERE source_name='fotmob'"
                    ).fetchone()
                    last_success = last_success_row["last_success"] if last_success_row else None
                    click.echo(
                        f"live-match-poll: {row['home_name']} v {row['away_name']} - Live data delayed "
                        f"({fotmob_error}) - last known state kept, last real update {last_success or 'unknown'}", err=True,
                    )
                    continue
                if result["status"] in ("LIVE", "HALFTIME"):
                    any_live = True
                    if row["prior_status"] not in ("LIVE", "HALFTIME"):
                        any_new_live_transition = True
                        click.echo(
                            f"live-match-poll: {row['home_name']} v {row['away_name']} just went "
                            f"{result['status']} - triggering an immediate dashboard regen so its card appears"
                        )
                elif result["status"] == "FULL_TIME" and row["prior_status"] != "FULL_TIME":
                    any_full_time_transition = True
                    from fpl_agent.ingestion.analysis_queue import supersede_stale_halftime_jobs
                    supersede_stale_halftime_jobs(conn)
                    click.echo(
                        f"{row['home_name']} v {row['away_name']}: FULL_TIME - final sync done, "
                        "stopping fast polling for this match. Qualitative analysis job queued "
                        "(async enhancement only, does not block recommendations) - "
                        "run `fpl analysis-queue` in a Claude Code session to process it."
                    )

            # FotMob refusing (2026-12-05, HTTP 401): status, score and minute from FPL's own fixtures for any match whose
            # FotMob read has gone stale, so live views still know what is in play.
            if any_failure:
                try:
                    from fpl_agent.ingestion.fpl_live_fixtures import apply_fpl_fixture_state

                    if apply_fpl_fixture_state(conn):
                        any_live = any_live or conn.execute(
                            "SELECT 1 FROM match_intelligence WHERE status IN ('LIVE','HALFTIME')").fetchone() is not None
                except Exception as e:
                    click.echo(f"live-match-poll: FPL fixture fallback failed this tick ({e}) - continuing", err=True)

            # Real gap found + fixed 2026-08-22, tonight's-matches pass: this
            # loop already re-syncs live match data every `interval` seconds,
            # but the actual `dashboard.html` file the user has open only got
            # regenerated by the separate 30-min `run-scheduled` cadence -
            # the browser's own 60s auto-refresh was reloading the SAME stale
            # Post-GW pipeline (automation-lifecycle pass, 2026-08-22) - only
            # worth checking right after a real FULL_TIME transition (the one
            # moment the real lifecycle state could have just become eligible
            # for it); a cheap, idempotent no-op otherwise (e.g. this match
            # finished but others in the same gameweek haven't yet). Runs
            # BEFORE the dashboard regen below so a completed post-GW plan
            # shows up in the very same regen, not one tick later.
            if any_full_time_transition:
                try:
                    pipeline_result = maybe_run_post_gw_pipeline(conn)
                    if pipeline_result is not None and pipeline_result.ran:
                        click.echo(
                            f"live-match-poll: post-GW pipeline complete for event {pipeline_result.event} "
                            f"(decision_id={pipeline_result.decision_id})"
                        )
                except Exception as e:
                    click.echo(f"live-match-poll: post-GW pipeline failed this tick ({e}) - continuing", err=True)

            # Real live-rank cadence fix (2026-08-29, direct user spec:
            # "LIVE FPL / rank: ~5 min during active GW"). Before this,
            # LiveFPL rank only ever refreshed on the slow `run_scheduled`
            # cadence (best case every 15min, the live-window `freshness.yaml`
            # interval) - this loop already runs every `interval` seconds
            # (default 25s) while a tracked match is genuinely LIVE/HALFTIME,
            # so calling the SAME real `_maybe_refresh_livefpl_rank` here too
            # (its own internal `_LIVEFPL_MIN_REFRESH_MINUTES` throttle -
            # lowered 10->5 alongside this change - makes every other call a
            # cheap no-op) gets rank refreshed on a genuine ~5min cadence
            # during a live match, not just whenever run_scheduled next fires.
            # Gated to `any_live` only, matching the dashboard-regen check
            # below - never worth a network call on a quiet pre-kickoff tick.
            if any_live:
                try:
                    _maybe_refresh_livefpl_rank(conn)
                except Exception as e:
                    click.echo(f"live-match-poll: live-rank refresh failed this tick ({e}) - continuing", err=True)

            # Real perf fix (2026-08-28, direct user P0: "do not rebuild the
            # entire static dashboard every 15-30 seconds"). This used to
            # call `_write_dashboard()` - the SAME ~1-minute
            # `generate_dashboard_html()` pipeline `fpl dashboard` uses -
            # every tick a match was live, which starves this loop's own
            # configured `interval` (default 25s) back down to however long
            # the full rebuild actually takes, real and confirmed. The cheap
            # live_snapshot.json channel (below) now carries the fields that
            # genuinely change every tick (live rank, live points, played/
            # live/to-play); the full dashboard only needs to regenerate on
            # a real FULL_TIME transition, or (2026-08-29 fix) a match's own
            # first LIVE/HALFTIME transition (`any_new_live_transition`, see
            # above - a meaningful, infrequent event each, never every live
            # tick) - unchanged cadence otherwise (run_scheduled's own
            # regular regen).
            if any_full_time_transition or any_new_live_transition:
                try:
                    _write_dashboard()
                except Exception as e:
                    click.echo(f"live-match-poll: dashboard regen failed this tick ({e}) - continuing", err=True)

            # Real bug found live 2026-09-12: this used to be gated the same
            # `if any_live:` as the network-bound livefpl-rank refresh above,
            # but `write_live_snapshot` is pure local DB reads (its own
            # module docstring: "never runs Dixon-Coles, Monte Carlo, or the
            # strategic beam search") - not a network call, nothing to save
            # by skipping it pre-kickoff. Gating it to `any_live` meant the
            # ENTIRE fast channel (recent_changes/gw lifecycle state/
            # deadline countdown - everything `LiveScreen`/the header strip
            # read) only ever refreshed on the slow 15min `run_scheduled`
            # cadence during the whole pre-kickoff window - confirmed live:
            # a real deadline-lock transition and several real lineup
            # confirmations sat unreflected in `live_snapshot.json` for
            # 20+ minutes with no live match yet to trigger a write. Now
            # runs every tick regardless of `any_live` (still only as often
            # as the loop's own already-adaptive interval - `interval`
            # while live, `pre_kickoff_interval` otherwise).
            try:
                from fpl_agent.monitoring.live_snapshot import write_live_snapshot

                # Every tick, not only while a match is in play: between matches (and after the last whistle) the
                # points already scored still have to show. `maybe_fetch_live_payload` fetches only once a fixture
                # of the gameweek has kicked off (2026-11-21: Haaland's points vanished at full time until 15:00).
                live_payload = maybe_fetch_live_payload(conn)
                write_live_snapshot(conn, live_payload, path=DATA_DIR / "live_snapshot.json")
            except Exception as e:
                click.echo(f"live-match-poll: live snapshot write failed this tick ({e}) - continuing", err=True)

            if not fotmob_skipped:
                consecutive_failures = consecutive_failures + 1 if any_failure else 0
                if consecutive_failures:
                    fotmob_retry_at = time.monotonic() + min(interval * (2 ** min(consecutive_failures, 4)), max_backoff_seconds)
            if any_live:
                sleep_for = interval
            else:
                sleep_for = pre_kickoff_interval
            time.sleep(sleep_for)
    except KeyboardInterrupt:
        click.echo("\nstopped")
    finally:
        conn.close()
        release_singleton_lock()


@cli.command("live-server")
@click.option("--port", default=8877, type=int, help="local HTTP/SSE port (default 8877)")
@click.option(
    "--always-on", is_flag=True,
    help="Ignore power gating: keep refreshing caches and never exit when idle (the old behaviour).",
)
def live_server_cmd(port: int, always_on: bool):
    """Real-time client transport (2026-08-29, "live architecture rebuild"
    milestone 2, spec section 8: "replace the browser-as-primary-poller
    model with SSE"). A separate, real, persistent process from
    `live-match-poll` (that one owns FotMob ingestion; this one owns
    serving the dashboard + a real `/events` SSE stream to the browser) -
    deliberately separated per the spec's own "keep the worker persistent
    runtime and the dashboard/API separate" allowance. Tails the same
    real, already-persisted `match_events`/`change_events` tables and
    `live_snapshot.json` (see `live/sse_server.py`'s own docstring for why
    a DB-tailing bridge, not the in-process event bus, is the correct
    cross-process mechanism here) - never a second ingestion path, never
    touches the optimizer. The browser's existing ~10s snapshot poll is
    UNCHANGED and keeps working as the real reconciliation fallback
    whether or not this server is running."""
    from fpl_agent.live.sse_server import run_forever
    from fpl_agent.scheduler.process_lock import acquire_singleton_lock, release_singleton_lock as _release_lock

    lock_path = DATA_DIR / "live_server.lock"
    lock = acquire_singleton_lock(lock_path=lock_path)
    if not lock.acquired:
        click.echo(f"live-server: {lock.reason} - exiting cleanly")
        return
    click.echo(f"live-server: listening on http://127.0.0.1:{port} (SSE at /events) - Ctrl+C to stop")
    from fpl_agent.config import load_power_config

    power = load_power_config()
    gating = power.enabled and not always_on
    try:
        run_forever(
            DATA_DIR, port, power_gating=gating, idle_exit_minutes=power.idle_exit_minutes if gating else None,
        )
    finally:
        _release_lock(lock_path=lock_path)


@cli.command()
def injuries():
    """List players not fully available (status/chance-of-playing derived, official source)."""
    conn = get_connection()
    players = list_availability(conn, unavailable_only=True)
    conn.close()
    if not players:
        click.echo("no availability concerns")
        return
    for p in players:
        # Real fix (2026-09-13) - same next-round-first priority classify()
        # itself now uses, so the displayed percentage never contradicts
        # the classification text next to it (e.g. "LIKELY UNAVAILABLE"
        # next to a stale, already-cleared this-round 100%).
        chance = p.chance_of_playing_next_round if p.chance_of_playing_next_round is not None else p.chance_of_playing_this_round
        chance_str = f"{chance}%" if chance is not None else "?"
        click.echo(f"{p.web_name:<20} {p.team:<4} {p.classification:<22} chance={chance_str:<5} {p.news or ''}")


@cli.command()
@click.option("--limit", default=20, help="max events to show")
@click.option("--type", "event_type", default=None, help="filter to one event_type, e.g. new_player")
def changes(limit: int, event_type: str | None):
    """Show recent change events (new/removed players, club changes, status changes, set pieces)."""
    conn = get_connection()
    if event_type:
        rows = conn.execute(
            "SELECT event_type, entity, entity_id, old_value, new_value, detected_at, severity "
            "FROM change_events WHERE event_type=? ORDER BY detected_at DESC, id DESC LIMIT ?",
            (event_type, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT event_type, entity, entity_id, old_value, new_value, detected_at, severity "
            "FROM change_events ORDER BY detected_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    conn.close()
    if not rows:
        click.echo("no changes recorded yet — run `fpl sync`")
        return
    for r in rows:
        click.echo(
            f"{r['detected_at']}  {r['severity']:<8} {r['event_type']:<16} "
            f"{r['entity']}#{r['entity_id']}  {r['old_value']} -> {r['new_value']}"
        )


@cli.command()
@click.option("--deliver", is_flag=True, help="mark alerts as delivered so they won't show again")
def alerts(deliver: bool):
    """Show pending HIGH+ severity alerts (section 84-86). Terminal channel
    always fires; Telegram/Discord also fire if configured (.env.example)."""
    conn = get_connection()

    if deliver:
        sent = deliver_pending_alerts(conn, configured_notifiers(conn))  # notifier.send() does the printing
        if not sent:
            click.echo("no pending alerts")
    else:
        pending = pending_alerts(conn)
        if not pending:
            click.echo("no pending alerts")
        for a in pending:
            click.echo(
                f"[{a.severity}] {a.event_type} {a.entity}#{a.entity_id}: "
                f"{a.old_value} -> {a.new_value}  ({a.detected_at})"
            )

    conn.close()


def _parse_squad_option(squad: str | None) -> list[int] | None:
    # `None` (option genuinely omitted) is a real, legitimate "use the
    # locked squad" signal every optional-squad caller already checks for
    # explicitly (`if squad is not None:`) - kept as-is. An empty/whitespace
    # STRING (`--squad ""`, or `--squad` on a required option that Click
    # itself doesn't reject as long as the value is present) is different -
    # real bug found 2026-09-07 via mypy: it silently fell through the same
    # `not squad` check and returned `None` too, which every one of this
    # helper's 8 real call sites (captain/transfers/season-sim/final-check/
    # rate-team all REQUIRE a squad) then passed straight into `len()`/
    # `frozenset()`/`in` - a confusing `TypeError: 'NoneType' object is not
    # iterable` instead of a clear message naming the actual problem.
    if squad is None:
        return None
    if not squad.strip():
        raise SystemExit("--squad must be a non-empty comma-separated list of player ids")
    return [int(x) for x in squad.split(",")]


@cli.command("build-team")
@click.option("--sync/--no-sync", default=True, help="refresh data before building (default: yes)")
@click.option("--gw-window", default=1, type=int, help="fixtures to sum for structures A/B (real user ask 2026-08-21: build with a multi-GW fixture window in mind, e.g. 5)")
@click.option("--must-include", default=None, help="comma-separated player ids to force into the squad regardless of cost-efficiency or the start-confidence gate")
@click.option("--must-start", default=None, help="comma-separated player ids to force into the STARTING XI specifically (must-include only guarantees the 15-man squad, not a starting spot)")
@click.option("--exclude", default=None, help="comma-separated player ids to bar from selection entirely - real use: \"downgrade X to Y\" needs both must-include Y and exclude X, must-include alone can add Y without removing X")
def build_team(sync: bool, gw_window: int, must_include: str | None, must_start: str | None, exclude: str | None):
    """Section 92-94: full first-team workflow. Three structures (best EV / best
    flexibility / best upside), captain/vice, risks, narrowly-missed players,
    pre-GW1 watchlist. This is section 61's optimiser plus context - not a
    separate model, so it inherits every caveat of the calibrated-v2 xP model."""
    if sync:
        try:
            run_sync()
        except (SourceFetchError, ValidationError) as e:
            click.echo(f"sync failed: {e}", err=True)
            raise SystemExit(1) from e

    conn = get_connection()
    checks = run_checks()
    if not all(c.ok for c in checks):
        click.echo("WARNING: doctor checks not all OK - results may be degraded:", err=True)
        for c in checks:
            if not c.ok:
                click.echo(f"  {c.name}: {c.detail}", err=True)

    parsed_must_include = _parse_squad_option(must_include)
    must_include_ids = set(parsed_must_include) if parsed_must_include else None
    parsed_must_start = _parse_squad_option(must_start)
    must_start_ids = set(parsed_must_start) if parsed_must_start else None
    if must_start_ids:
        must_include_ids = (must_include_ids or set()) | must_start_ids  # a forced starter must also be in the squad
    parsed_exclude = _parse_squad_option(exclude)
    exclude_ids = set(parsed_exclude) if parsed_exclude else None
    report = generate_build_team_report(
        conn, gw_window=gw_window, must_include_ids=must_include_ids, must_start_ids=must_start_ids,
        exclude_ids=exclude_ids,
    )
    primary = report.structures[0]

    if not primary.result.squad:
        click.echo(f"could not build a squad: {primary.result.status}", err=True)
        conn.close()
        raise SystemExit(1)

    # NOT primary.result.total_xp - that sums the full 15-man squad at equal
    # weight (bench included, captain not doubled), which understates the real
    # projected GW score. The honest figure is the 11 starters plus one extra
    # copy of the captain's median (real FPL scoring doubles the armband).
    gw1_xp = round(
        sum(c.median for c in primary.xi.starting)
        + (primary.xi.captain.median if primary.xi.captain else 0.0),
        2,
    )
    five_gw_xp = sum(
        expected_points_window(conn, c.player_id, n_gw=5).total_median for c in primary.xi.starting
    )

    detail = {
        "structures": {
            s.label: {
                "cost": s.result.total_cost_tenths / 10, "total_xp": s.result.total_xp,
                "squad": [c.web_name for c in s.result.squad],
            }
            for s in report.structures
        },
        "captain": report.captain.web_name if report.captain else None,
        "vice": report.vice.web_name if report.vice else None,
        "risks": report.risks,
        "narrowly_missed": [c.web_name for c in report.narrowly_missed],
        "watchlist": report.watchlist,
        # Real ids, not just the web_names above - the actual persistence
        # gap behind the scheduled-dashboard squad mismatch (2026-08-21):
        # without these, a later scheduled dashboard regen has no reliable
        # way to reconstruct which real squad this decision locked in, and
        # a web_name is not a safe substitute (this project has hit real
        # name collisions before - Gabriel/Martinelli, Raya/Martin).
        "must_include_ids": sorted(must_include_ids) if must_include_ids else [],
        "must_start_ids": sorted(must_start_ids) if must_start_ids else [],
        "exclude_ids": sorted(exclude_ids) if exclude_ids else [],
        "gw_window": gw_window,
    }
    decision_id = log_decision(
        conn, "build_team", f"first team: {primary.label}, total_xp={gw1_xp}",
        detail, model_version=MODEL_VERSION,
        confidence=report.captain.confidence if report.captain else None,
    )
    # Real, cheap fallback for the live-alert layer's squad scoping
    # (ingestion/my_team.py::resolve_tracked_squad_ids, 2026-08-21) - the
    # "build_team" decision detail above stores web_names only, not ids
    # (see that dict's own "squad": [c.web_name for c in ...] line), so this
    # is the one place real ids from this exact build get persisted anywhere
    # cheap to read back.
    set_tracked_squad_ids(conn, [c.player_id for c in primary.result.squad])
    # Real synced start percentages (ingestion/lineup_probability_source.py),
    # where they exist, straight from the same source `optimise_squad` used
    # to decide who's even eligible - fetched before conn.close() so the
    # printed "Start%" column matches the real number that decided squad
    # membership, not only the older expected_minutes-derived proxy (real
    # gap found 2026-08-21: a synced 50% real percentage vs a derived 42%
    # for the same player was genuinely confusing shown side by side).
    real_start_percents = {
        c.player_id: get_start_percent(conn, c.player_id)
        for c in primary.xi.starting + primary.xi.bench
    }
    conn.close()

    click.echo(f"model_version={MODEL_VERSION} (see models/expected_points.py for component caveats)  decision_id={decision_id}")
    click.echo()
    xp_col = "xP" if gw_window == 1 else f"{gw_window}gw-xP"
    click.echo(f"{'Pos':<4} {'Player':<20} {'Price':>7} {'Start%':>7} {xp_col:>6}  Risk")
    for c in primary.xi.starting:
        start_pct = real_start_percents.get(c.player_id)
        if start_pct is None:
            start_pct = min(c.expected_minutes / 90 * 100, 100)
        tag = " (C)" if c is primary.xi.captain else " (VC)" if c is primary.xi.vice_captain else ""
        click.echo(f"{c.position:<4} {c.web_name:<20} £{c.price_tenths/10:>5.1f}m {start_pct:>6.0f}% {c.median:>6.2f}  {c.confidence}{tag}")
    click.echo("-- bench --")
    for c in primary.xi.bench:
        start_pct = real_start_percents.get(c.player_id)
        if start_pct is None:
            start_pct = min(c.expected_minutes / 90 * 100, 100)
        click.echo(f"{c.position:<4} {c.web_name:<20} £{c.price_tenths/10:>5.1f}m {start_pct:>6.0f}% {c.median:>6.2f}  {c.confidence}")

    # Real bug caught 2026-08-21 while wiring --gw-window through: this label
    # used to always say "GW1" - once gw_window>1, `gw1_xp` is a real summed
    # multi-GW total (via optimise_squad's own n_gw), not a single match, and
    # the old fixed label would have silently lied about what the number
    # means. Dynamic now - "GW1" only when the window genuinely is 1.
    xp_label = "GW1 expected points" if gw_window == 1 else f"{gw_window}-GW expected points"
    click.echo()
    click.echo(f"Total Cost:            £{primary.result.total_cost_tenths/10:.1f}m")
    click.echo(f"{xp_label}:   {gw1_xp}")
    click.echo(f"First 5-GW xP (XI):    {round(five_gw_xp, 2)}")
    click.echo(f"Captain:               {report.captain.web_name if report.captain else 'n/a'}")
    click.echo(f"Vice:                  {report.vice.web_name if report.vice else 'n/a'}")
    click.echo(f"Bench order:           {', '.join(c.web_name for c in primary.xi.bench)}")

    click.echo()
    for s in report.structures[1:]:
        click.echo(f"Alternative [{s.label}]: cost=£{s.result.total_cost_tenths/10:.1f}m total_xp={s.result.total_xp}")

    click.echo()
    click.echo("Major risks:" if report.risks else "Major risks: none flagged")
    for r in report.risks:
        click.echo(f"  - {r}")

    click.echo("Players narrowly missed:")
    for c in report.narrowly_missed:
        click.echo(f"  {c.position} {c.web_name} (xP={c.median})")

    click.echo("Pre-GW1 watchlist:" if report.watchlist else "Pre-GW1 watchlist: none")
    for w in report.watchlist:
        click.echo(f"  - {w}")

    click.echo()
    click.echo(f"Last verified: {report.retrieved_at}")


@cli.command("build-squad")
@click.option("--gw-window", default=1, help="xP window used to pick the squad")
def build_squad(gw_window: int):
    """Optimise a 15-man squad under budget/position/club-limit constraints (ILP)."""
    conn = get_connection()
    result = optimise_squad(conn, n_gw=gw_window)
    if result.status != "Optimal":
        click.echo(f"solver status: {result.status}", err=True)
        raise SystemExit(1)

    xi = pick_starting_xi(conn, result.squad)

    decision_id = log_decision(
        conn, "squad",
        summary=f"squad built: total_xp={result.total_xp}, cost=£{result.total_cost_tenths/10:.1f}m",
        detail={
            "squad": [{"player_id": c.player_id, "web_name": c.web_name, "position": c.position, "xp": c.xp} for c in result.squad],
            "captain": xi.captain.web_name if xi.captain else None,
            "vice_captain": xi.vice_captain.web_name if xi.vice_captain else None,
            "gw_window": gw_window,
        },
        model_version=MODEL_VERSION,
    )
    set_tracked_squad_ids(conn, [c.player_id for c in result.squad])
    conn.close()

    click.echo(f"model_version={MODEL_VERSION} (see models/expected_points.py for component caveats)  decision_id={decision_id}")
    click.echo(f"total cost: £{result.total_cost_tenths / 10:.1f}m   total xP: {result.total_xp}")
    click.echo()
    click.echo("STARTING XI")
    for c in xi.starting:
        tag = " (C)" if c is xi.captain else " (VC)" if c is xi.vice_captain else ""
        click.echo(f"  {c.position:<4} {c.web_name:<20} {c.team_short:<4} £{c.price_tenths/10:>4.1f} xp={c.xp:>5.2f}{tag}")
    click.echo("BENCH")
    for c in xi.bench:
        click.echo(f"  {c.position:<4} {c.web_name:<20} {c.team_short:<4} £{c.price_tenths/10:>4.1f} xp={c.xp:>5.2f}")
    click.echo()
    click.echo(f"player ids for fpl captain/fpl chips: {','.join(str(c.player_id) for c in result.squad)}")


@cli.command()
@click.option("--squad", required=True, help="comma-separated player ids (from fpl build-squad)")
def captain(squad: str):
    """Rank a squad's captaincy options for the next fixture."""
    conn = get_connection()
    report = captaincy_report(conn, _parse_squad_option(squad))

    if report.best is None:
        conn.close()
        click.echo("no valid squad")
        return

    decision_id = log_decision(
        conn, "captain",
        summary=f"best={report.best.web_name} (median={report.best.median})",
        detail={
            "best": report.best.web_name, "second": report.second.web_name if report.second else None,
            "safe": report.safe.web_name if report.safe else None,
            "high_upside": report.high_upside.web_name if report.high_upside else None,
            "risks": report.risks,
        },
        confidence=report.best.confidence,
    )
    conn.close()
    click.echo(f"decision_id={decision_id}")

    def _line(label, o):
        if o is None:
            click.echo(f"{label:<12} none")
            return
        vs = f"vs {o.opponent_short}" if o.opponent_short else "no fixture"
        home = "(H)" if o.is_home else "(A)" if o.is_home is not None else ""
        click.echo(f"{label:<12} {o.web_name:<18} median={o.median:>5} ceiling={o.ceiling:>5} {vs}{home} conf={o.confidence}")

    _line("best", report.best)
    _line("second", report.second)
    _line("safe", report.safe)
    _line("high_upside", report.high_upside)
    if report.risks:
        click.echo("risks:")
        for r in report.risks:
            click.echo(f"  - {r}")


@cli.command()
@click.option("--squad", default=None, help="comma-separated player ids - omit to only show window eligibility")
def chips(squad: str | None):
    """Chip window eligibility + single-decision-point heuristic value. Not season-long
    chip scheduling - see optimization/chips.py docstring for why."""
    conn = get_connection()
    for w in eligible_chips(conn):
        mark = "USED" if w.used else ("ELIGIBLE" if w.eligible_now else "-")
        click.echo(f"{w.name:<10} #{w.number} GW{w.start_event}-{w.stop_event} {mark}")

    squad_ids = _parse_squad_option(squad)
    if squad_ids:
        bb = bench_boost_value(conn, squad_ids)
        tc = triple_captain_value(conn, squad_ids)
        wc = wildcard_value(conn, squad_ids, n_gw=5)
        fh = freehit_value(conn, squad_ids)
        click.echo()
        click.echo(f"bench boost value:    {bb} xP")
        click.echo(f"triple captain value: {tc} xP")
        click.echo(f"wildcard value (5gw): {wc} xP")
        click.echo(f"free hit value:       {fh} xP")
        decision_id = log_decision(
            conn, "chip",
            summary=f"bboost={bb} tc={tc} wildcard={wc} freehit={fh}",
            detail={"bench_boost": bb, "triple_captain": tc, "wildcard_5gw": wc, "free_hit": fh},
        )
        click.echo(f"decision_id={decision_id}")
    conn.close()


@cli.command()
@click.option("--squad", required=True, help="comma-separated player ids (from fpl build-squad)")
@click.option("--bank", default=0.0, help="bank in £m, e.g. 0.5")
@click.option("--free-transfers", default=1, type=int)
@click.option("--gw-window", default=3, type=int, help="EV window for the comparison")
@click.option("--search", is_flag=True, default=False, help="run the multi-GW beam search instead of the single-swap comparison")
@click.option("--horizon", default=5, type=int, help="beam search horizon in GWs (only with --search)")
@click.option("--beam-width", default=8, type=int, help="beam search width (only with --search)")
def transfers(squad: str, bank: float, free_transfers: int, gw_window: int, search: bool, horizon: int, beam_width: int):
    """Roll vs best transfer, compared on windowed net EV (not single-GW xP) - section 62.
    --search runs a multi-GW beam search instead (Pillar 1 Plan 1a)."""
    conn = get_connection()
    squad_ids = _parse_squad_option(squad)

    if search:
        sequences = search_transfer_sequences(
            conn, squad_ids, free_transfers=free_transfers, bank_tenths=round(bank * 10),
            horizon_gw=horizon, beam_width=beam_width,
        )
        best = sequences[0] if sequences else None
        detail = {
            "horizon_gw": horizon, "beam_width": beam_width,
            "sequences": [
                {
                    "total_net_ev": s.total_net_ev,
                    "tiebreak_adjustment": s.tiebreak_adjustment,
                    "steps": [
                        {"event": st.event, "out": st.player_out_name, "in": st.player_in_name, "uses_hit": st.uses_hit}
                        for st in s.steps
                    ],
                }
                for s in sequences
            ],
        }
        summary = f"best sequence net_ev={best.total_net_ev}" if best else "no sequence found"
        decision_id = log_decision(conn, "transfer_search", summary=summary, detail=detail, confidence="low")
        conn.close()

        click.echo(f"decision_id={decision_id}")
        if best is None:
            click.echo("no sequence found")
            return
        click.echo(f"best sequence total net EV: {best.total_net_ev} (tiebreak adjustment: {best.tiebreak_adjustment}, not included above)")
        for st in best.steps:
            if st.chip_played is not None:
                click.echo(f"  GW{st.event}: play {st.chip_played}")
            elif st.player_out_id is None:
                click.echo(f"  GW{st.event}: roll")
            else:
                hit = " (HIT)" if st.uses_hit else ""
                click.echo(f"  GW{st.event}: {st.player_out_name} -> {st.player_in_name}{hit}")
        return

    rec = recommend_transfer(conn, squad_ids, bank_tenths=round(bank * 10), free_transfers=free_transfers, n_gw=gw_window)

    detail = {"action": rec.action, "reason": rec.reason, "gw_window": gw_window}
    if rec.best_candidate:
        c = rec.best_candidate
        detail["candidate"] = {
            "out": c.player_out_name, "in": c.player_in_name,
            "net_ev_1gw": c.net_ev_1gw, "net_ev_3gw": c.net_ev_3gw, "net_ev_5gw": c.net_ev_5gw,
            "uses_hit": c.uses_hit,
        }
    decision_id = log_decision(conn, "transfer", summary=rec.reason, detail=detail)
    conn.close()

    click.echo(f"action: {rec.action}  decision_id={decision_id}")
    click.echo(f"reason: {rec.reason}")
    if rec.best_candidate:
        c = rec.best_candidate
        click.echo(
            f"{c.player_out_name} -> {c.player_in_name}  "
            f"1gw={c.net_ev_1gw:+.2f} 3gw={c.net_ev_3gw:+.2f} 5gw={c.net_ev_5gw:+.2f}  "
            f"price_delta=£{c.price_delta_tenths/10:+.1f}m  hit={c.uses_hit}"
        )


def _echo_week_plan_header(conn) -> None:
    """The week plan is the decision of record. This command's own analysis
    prices one swap against rolling, so with several free transfers it can
    only ever describe part of the choice; say so before it speaks."""
    from fpl_agent.optimization.week_plan import latest_week_plan, week_plan_staleness

    stored = latest_week_plan(conn)
    if stored is None:
        click.echo("WEEK PLAN: none stored yet - run `fpl week-plan`. The analysis below prices a single swap only.")
        click.echo()
        return
    detail, created_at, decision_id = stored
    reasons = week_plan_staleness(conn, detail, created_at)
    moves = detail["moves"]
    headline = "; ".join(f"{m['out']['name']} -> {m['into']['name']}" for m in moves) or "ROLL"
    click.echo(f"WEEK PLAN (decision #{decision_id}, the decision of record): {headline}")
    click.echo(f"  {detail['gain_vs_roll']:+.1f} over {detail['horizon']} GW against rolling; {detail['free_transfers']} free transfers now, {detail['ft_after']} after")
    if reasons:
        click.echo(f"  OUT OF DATE: {reasons[0]} - run `fpl week-plan`")
    click.echo("  The single-swap analysis below prices one transfer against rolling and cannot see multi-transfer moves.")
    click.echo()


@cli.command("transfer-analysis")
@click.option("--squad", default=None, help="comma-separated player ids (default: the real locked squad, if one exists)")
@click.option("--bank", default=None, type=float, help="bank in £m - required when --squad is given explicitly")
def transfer_analysis_cmd(squad: str | None, bank: float | None):
    """Real ROLL vs TRANSFER counterfactual, plus the captaincy equivalent
    (2026-08-26, optimizer-precision + auditability pass) - real GW1/3/5
    squad totals for rolling, ranked real alternative candidates with
    rejection reasons, robustness (ROBUST/MODERATE/FRAGILE from shared
    Monte Carlo trials), and a qualitative-evidence note when one genuinely
    applies. Defaults to the real locked squad if no --squad is given."""
    from fpl_agent.optimization.decision_analysis import analyze_captain_decision, analyze_transfer_decision
    from fpl_agent.optimization.decision_sensitivity import stress_test_transfer
    from fpl_agent.optimization.locked_squad import LockedSquadState, get_locked_squad

    conn = get_connection()
    try:
        if squad is not None:
            if bank is None:
                click.echo("--bank is required when --squad is given explicitly", err=True)
                raise SystemExit(1)
            squad_ids = _parse_squad_option(squad)
            locked = LockedSquadState(
                source="manual", event=0, squad_ids=frozenset(squad_ids), xi=None,
                bank_tenths=round(bank * 10), squad_value_tenths=0, decision_id=None,
            )
        else:
            locked = get_locked_squad(conn)
            if locked is None:
                click.echo("no real locked squad found - pass --squad and --bank explicitly", err=True)
                raise SystemExit(1)

        if squad is None:
            _echo_week_plan_header(conn)

        a = analyze_transfer_decision(conn, locked)
        c = analyze_captain_decision(conn, locked)
        stress_report = None
        minutes_dist = None
        if a.chosen is not None:
            stress_report = stress_test_transfer(
                conn, a.chosen.candidate.player_out_id, a.chosen.candidate.player_in_id,
                from_event=a.event, is_hit=a.chosen.candidate.uses_hit,
            )
            from fpl_agent.models.minutes_distribution import minutes_bucket_probabilities
            from fpl_agent.models.rules import current_season

            season = current_season(conn)
            minutes_dist = {
                "out": minutes_bucket_probabilities(conn, a.chosen.candidate.player_out_id, season),
                "in": minutes_bucket_probabilities(conn, a.chosen.candidate.player_in_id, season),
            }
    finally:
        conn.close()

    click.echo(f"DECISION: {a.decision_kind.upper()}")
    click.echo(f"reason: {a.reason}")
    if a.robustness:
        click.echo(f"robustness (Monte Carlo stability): {a.robustness}")
    if a.evidence_confidence:
        click.echo(f"evidence confidence (real data sufficiency): {a.evidence_confidence}")
    if a.decision_confidence:
        click.echo(
            f"DATA_CONFIDENCE={a.data_confidence}  MODEL_CONFIDENCE={a.model_confidence}  "
            f"DECISION_CONFIDENCE={a.decision_confidence}  (margin={a.margin_ratio}x the real materiality bar)"
        )
    if a.qualitative_note:
        click.echo(f"football intelligence: {a.qualitative_note}")
    click.echo()
    if a.roll is not None:
        click.echo(f"ROLL  GW{a.event}: {a.roll.per_gw.get(a.event)}  "
                    f"1gw={a.roll.horizon_totals[1]}  3gw={a.roll.horizon_totals[3]}  5gw={a.roll.horizon_totals[5]}")
    for opt in a.candidates:
        cand = opt.candidate
        marker = " <- CHOSEN" if a.chosen is not None and opt.rank == a.chosen.rank else ""
        click.echo(
            f"#{opt.rank}  {cand.player_out_name} -> {cand.player_in_name}  "
            f"1gw={opt.horizon_advantage[1]:+.2f}  3gw={opt.horizon_advantage[3]:+.2f}  5gw={opt.horizon_advantage[5]:+.2f}{marker}  "
            f"[OUT={opt.player_out_confidence} IN={opt.player_in_confidence}]"
        )
        if opt.rejected_reason:
            click.echo(f"     rejected: {opt.rejected_reason}")
    if a.evidence_reasons:
        click.echo()
        click.echo("evidence trail:")
        for r in a.evidence_reasons:
            click.echo(f"  - {r}")
    click.echo()
    click.echo(a.future_ft_note)

    if minutes_dist is not None:
        click.echo()
        click.echo("MINUTES DISTRIBUTION (real, empirical where enough current-season matches exist):")
        mo, mi = minutes_dist["out"], minutes_dist["in"]
        click.echo(
            f"  OUT {a.chosen.candidate.player_out_name:15s} p(0min)={mo.p_zero:.2f}  p(1-59min)={mo.p_partial:.2f}  "
            f"p(60+min)={mo.p_full:.2f}  source={mo.source}"
        )
        click.echo(
            f"  IN  {a.chosen.candidate.player_in_name:15s} p(0min)={mi.p_zero:.2f}  p(1-59min)={mi.p_partial:.2f}  "
            f"p(60+min)={mi.p_full:.2f}  source={mi.source}"
        )

    if stress_report is not None:
        click.echo()
        click.echo(f"STRESS TEST ({a.chosen.candidate.player_out_name} -> {a.chosen.candidate.player_in_name}):")
        click.echo(f"  baseline: net_3gw={stress_report.baseline_net_ev_3gw:+.2f}  decision={stress_report.baseline_decision.upper()}")
        any_flip = False
        for s in stress_report.scenarios:
            flip = s.decision_under_scenario != stress_report.baseline_decision
            any_flip = any_flip or flip
            marker = "  <-- FLIPS" if flip else ""
            click.echo(f"  {s.name:32s} net_3gw={s.net_ev_3gw:+.2f}  {s.decision_under_scenario.upper()}{marker}   ({s.description})")
        if not any_flip:
            click.echo("  no tested scenario (+/-15-30% minutes assumptions) flips the decision")

    if a.chosen is not None:
        click.echo()
        click.echo("FULL DECISION REPORT:")
        click.echo(f"  ACTION: {a.decision_kind.upper()} ({a.chosen.candidate.player_out_name} -> {a.chosen.candidate.player_in_name})")
        click.echo(f"  WHY: {a.reason}")
        click.echo(f"  MODEL EV: +{a.chosen.candidate.net_ev_3gw} over 3 GW (hit-cost aware, real ROLL baseline {a.roll.horizon_totals[3] if a.roll else '?'})")
        if a.qualitative_note:
            click.echo(f"  FOOTBALL/QUALITATIVE EVIDENCE: {a.qualitative_note}")
        else:
            click.echo("  FOOTBALL/QUALITATIVE EVIDENCE: no real disagreement between the model and the qualitative read")
        click.echo(
            "  EXPERT/COMMUNITY EVIDENCE (real, general FPL principle - not squad-specific): "
            "conventional wisdom advises against early-season transfers/wildcards on <=1 GW of evidence, "
            "reassessing around GW5-6 once minutes/roles/new-signing form are clearer"
        )
        if a.information_value_note:
            click.echo(f"  VALUE OF WAITING: {a.information_value_note}")
        second = a.candidates[1] if len(a.candidates) > 1 else None
        opp_cost = f"next-best alternative ({second.candidate.player_out_name}->{second.candidate.player_in_name}) is {second.rejected_reason}" if second else "no real runner-up candidate exists"
        click.echo(f"  OPPORTUNITY COST: {opp_cost}")
        click.echo(
            f"  UNCERTAINTY: evidence_confidence={a.evidence_confidence}  robustness={a.robustness}  "
            f"decision_confidence={a.decision_confidence}  margin={a.margin_ratio}x threshold"
        )
        what_would_change = []
        if a.margin_ratio is not None and a.margin_ratio < 3.0:
            what_would_change.append("the margin over the materiality bar is already modest - a small evidence swing could flip it")
        if second is not None:
            what_would_change.append(
                f"if the {second.candidate.player_out_name}->{second.candidate.player_in_name} swap's own 3-GW net "
                f"EV rose by more than the stated gap, it would overtake the current pick"
            )
        if a.evidence_confidence and a.evidence_confidence in ("MEDIUM",):
            what_would_change.append("a real drop to LOW evidence confidence on either side would downgrade this to REVIEW")
        click.echo(f"  WHAT WOULD CHANGE THE DECISION: {'; '.join(what_would_change) if what_would_change else 'no single real factor identified this run'}")

    click.echo()
    click.echo(f"CAPTAIN: {c.decision_kind.upper()}")
    click.echo(f"reason: {c.reason}")
    if c.robustness:
        click.echo(f"robustness (Monte Carlo stability): {c.robustness}")
    if c.evidence_confidence:
        click.echo(f"evidence confidence (real data sufficiency): {c.evidence_confidence}")
    if c.qualitative_note:
        click.echo(f"football intelligence: {c.qualitative_note}")
    for ranked in c.options:
        o = ranked.option
        marker = " <- CURRENT/SUGGESTED" if c.suggested is not None and o.player_id == c.suggested.player_id else ""
        click.echo(
            f"#{ranked.rank}  {o.web_name}  median={o.median}  floor={o.floor}  ceiling={o.ceiling}  "
            f"model_confidence={o.confidence}  evidence_confidence={ranked.confidence}{marker}"
        )
        if ranked.rejected_reason:
            click.echo(f"     rejected: {ranked.rejected_reason}")


# `path_detail` moved to `optimization/transfers.py` 2026-08-29 (P0 "strategic
# paths must be meaningfully different" fix) so `build_diverse_paths` there -
# a real optimization-layer function, never `cli` -> `optimization` in reverse
# - can share it. Imported below as `_path_detail` (unchanged local name, so
# every existing call site in this file is untouched).


@cli.command("milp-plan")
@click.option("--horizon", default=5, type=int, help="planning horizon in GWs (default 5)")
@click.option("--pool-per-position", default=20, type=int, help="transfer candidates per position on top of the current squad (default 20 - raising this strictly widens the search but costs solve time)")
@click.option("--time-limit", default=180, type=int, help="CBC wall-clock ceiling in seconds (default 180)")
@click.option("--compare/--no-compare", default=False, help="also run the production beam search over the same horizon and report the gap (real extra cost - the beam is the slower of the two)")
@click.option("--chips/--no-chips", "model_chips", default=True, help="model wildcard/bench boost/triple captain inside the MILP (default on). Free hit is never modelled - see the module docstring.")
def milp_plan_cmd(horizon: int, pool_per_position: int, time_limit: int, compare: bool, model_chips: bool):
    """Solve the multi-GW transfer problem exactly, as one MILP.

    The counterpart to `strategic-plan`'s beam search - same per-player
    per-gameweek projection, different search. Reports whether CBC actually
    PROVED optimality rather than just returning its best incumbent, because
    a time-limited solve is a heuristic too and must not be presented as an
    exact answer. `--compare` additionally runs the beam over the same
    horizon so the gap between them is a measured number, not an assumption.

    Chips are not modelled here (see milp_planner's module docstring) - chip
    timing stays with `strategic-plan`/`chips.py`.
    """
    from fpl_agent.ingestion.my_team import get_my_team_entry_id, get_used_chips
    from fpl_agent.optimization.locked_squad import get_locked_squad
    from fpl_agent.optimization.milp_planner import plan_transfers_milp
    from fpl_agent.optimization.squad import _BENCH_WEIGHT

    conn = get_connection()
    try:
        locked = get_locked_squad(conn)
        if locked is None:
            click.echo("no locked squad - run `fpl my-team --entry-id <id>` first", err=True)
            raise SystemExit(1)
        ids = [c.player_id for c in locked.xi.starting] + [c.player_id for c in locked.xi.bench]
        bank_tenths = int(round(getattr(locked, "bank_tenths", 0) or 0))
        start_event = locked.event + 1

        click.echo(f"MILP plan  GW{start_event}..GW{start_event + horizon - 1}  "
                   f"ft={locked.free_transfers}  bank=£{bank_tenths / 10:.1f}m")
        # Chips already spent this season must not be offered again. An
        # unknown entry id means we genuinely do not know what has been
        # used, so nothing is excluded and the plan is labelled by
        # `chips_modelled` for what it actually considered.
        entry_id = get_my_team_entry_id(conn)
        used = set(get_used_chips(conn, entry_id) or []) if entry_id is not None else set()
        res = plan_transfers_milp(
            conn, ids, locked.free_transfers, bank_tenths, start_event=start_event,
            horizon_gw=horizon, pool_per_position=pool_per_position,
            bench_weight=_BENCH_WEIGHT, time_limit_seconds=time_limit,
            model_chips=model_chips, used_chip_names=frozenset(used),
        )
        if res.sequence is None:
            click.echo(f"no plan: {res.status}", err=True)
            raise SystemExit(1)

        proven = "PROVEN OPTIMAL" if res.proven_optimal else f"NOT PROVEN ({res.status}) - best incumbent only"
        click.echo(f"  {proven}   pool={res.pool_size}   solved in {res.solve_seconds}s")
        click.echo(f"  total_net_ev={res.sequence.total_net_ev}  "
                   f"final_ft={res.sequence.final_free_transfers}  "
                   f"final_bank=£{res.sequence.final_bank_tenths / 10:.1f}m")
        if res.chips_modelled:
            click.echo(f"  chips modelled: {', '.join(res.chips_modelled)}  (free hit never modelled)")
        else:
            click.echo("  chips: not modelled - transfer-only plan")
        for st in res.sequence.steps:
            chip_tag = f"  [{st.chip_played.upper()}]" if st.chip_played else ""
            if st.player_in_id is None:
                click.echo(f"    GW{st.event}: ROLL{chip_tag}")
            else:
                hit = "  (HIT)" if st.uses_hit else ""
                click.echo(f"    GW{st.event}: {st.player_out_name} -> {st.player_in_name}{hit}{chip_tag}")

        if compare:
            from fpl_agent.optimization.transfers import search_transfer_sequences
            click.echo("")
            click.echo("  running the beam search over the same horizon for comparison...")
            # Chips are marked used so the beam solves the SAME problem the
            # MILP does - otherwise the two totals are not comparable.
            no_chips = frozenset({"wildcard", "freehit", "bboost", "3xc"})
            beam = search_transfer_sequences(
                conn, ids, locked.free_transfers, bank_tenths, horizon_gw=horizon,
                beam_width=5, used_chip_names=no_chips, start_event=start_event,
            )
            if not beam:
                click.echo("  beam returned no sequences")
            else:
                best = max(beam, key=lambda q: q.total_net_ev)
                gap = res.sequence.total_net_ev - best.total_net_ev
                click.echo(f"  beam best total_net_ev={best.total_net_ev}")
                click.echo(f"  GAP (MILP - beam) = {gap:+.2f} pts over {horizon} GW")
                if gap < -0.01:
                    click.echo("  NOTE: the beam beat the MILP - that should be impossible on an "
                               "identical problem, so the two are NOT solving the same instance "
                               "(most likely a different candidate pool). Investigate before trusting either.")
    finally:
        conn.close()


@cli.command("plan-replay")
@click.option("--season", "seasons", multiple=True, help="season to replay (repeatable; default 2021-22 to 2025-26)")
def plan_replay_cmd(seasons: tuple[str, ...]):
    """The week plan's transfer policy replayed over past seasons against a single swap a week and never transferring
    (leakage-free core projections; see backtesting/plan_replay.py). Writes data/plan_replay.json for the dashboard."""
    import json

    from fpl_agent.backtesting.plan_replay import run_plan_replay

    conn = get_connection()
    out = []
    try:
        for season in seasons or ("2021-22", "2022-23", "2023-24", "2024-25", "2025-26"):
            r = run_plan_replay(conn, season)
            out.append({"season": r.season, "rounds": r.rounds, "totals": r.totals, "transfers": r.transfers, "hits": r.hits,
                        "unproven_solves": r.unproven_solves, "per_round": r.per_round})
            click.echo(f"{season}: plan {r.totals['plan']:.0f}  +match count {r.totals['plan_count']:.0f}  "
                       f"+fixtures {r.totals['plan_fixture']:.0f}  single swap {r.totals['swap']:.0f}  hold {r.totals['hold']:.0f}  "
                       f"(transfers {r.transfers['plan']}/{r.transfers['plan_count']}/{r.transfers['plan_fixture']}/{r.transfers['swap']}, "
                       f"hits {r.hits['plan']}/{r.hits['plan_count']}/{r.hits['plan_fixture']})")
    finally:
        conn.close()
    (DATA_DIR / "plan_replay.json").write_text(json.dumps({"seasons": out}, indent=1), encoding="utf-8")


@cli.command("pundit-dossier")
@click.option("--file", "path", default=None, help="write here instead of printing")
def pundit_dossier_cmd(path: str | None):
    """The week's evidence for the pundit's call (`.claude/skills/fpl-pundit`)."""
    from fpl_agent.models.pundit_call import dossier
    from fpl_agent.models.projection_memo import projection_memo

    conn = get_connection()
    try:
        with projection_memo(conn):
            text = dossier(conn)
    finally:
        conn.close()
    if path:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        click.echo(text)


@cli.command("pundit-call")
@click.option("--file", "path", required=True, help="the call as JSON")
def pundit_call_cmd(path: str):
    """Check a pundit's call is legal and store it."""
    import json

    from fpl_agent.models.pundit_call import store_call

    conn = get_connection()
    try:
        with open(path, encoding="utf-8") as f:
            click.echo(f"stored call {store_call(conn, json.load(f))}")
    finally:
        conn.close()


@cli.command("pundit-view")
@click.argument("player_id", type=int, required=False)
@click.argument("factor", type=float, required=False)
@click.option("--through", "through_event", type=int, help="last gameweek it applies to (default: the next one)")
@click.option("--reason", default="", help="the change of situation behind it")
@click.option("--revoke", "revoke_id", type=int, default=None, help="withdraw a view by id")
@click.option("--list", "show", is_flag=True, help="views in force and how past ones scored")
def pundit_view_cmd(player_id, factor, through_event, reason, revoke_id, show):
    """Scale one player's projection for a run of gameweeks, for a change of situation the numbers cannot see. Every
    decision reads it; it is scored afterwards (`models/pundit_views.py`)."""
    from fpl_agent.cli.main import _maybe_trigger_week_plan_refresh
    from fpl_agent.models import pundit_views as pv
    from fpl_agent.models.fixtures import _reference_event

    conn = get_connection()
    try:
        if revoke_id is not None:
            pv.revoke(conn, revoke_id)
            click.echo(f"revoked view {revoke_id}")
        elif show or player_id is None:
            for r in conn.execute("SELECT v.id, p.web_name, v.factor, v.from_event, v.through_event, v.reason FROM pundit_view v JOIN players p ON p.id = v.player_id WHERE v.revoked_at IS NULL ORDER BY v.id"):
                click.echo(f"{r[0]:>3} {r[1]:<16} x{r[2]:<5g} GW{r[3]}-{r[4]}  {r[5]}")
            board = pv.ledger(conn)
            click.echo(f"scored player-weeks {board['scored']}, helped {board['helped']}, net {board['net']:+}, trust {board['trust']}")
            return
        else:
            event = _reference_event(conn)
            view_id = pv.add_view(conn, player_id, factor, event, through_event or event, reason)
            click.echo(f"view {view_id} stored")
        click.echo(f"plan refresh: {_maybe_trigger_week_plan_refresh(conn)}")
    finally:
        conn.close()


@cli.command("situation-scan")
@click.option("--accept", "key", default=None, help="write the suggestion with this key as a view")
@click.option("--all", "everyone", is_flag=True, help="scan every player, not only the squad and the plan's targets")
def situation_scan_cmd(key, everyone):
    """Changes of situation the projections lag (a starter back pushing out his cover, an injury the press has first),
    each as a suggested pundit view (`models/situation_scan.py`)."""
    from fpl_agent.cli.main import _maybe_trigger_week_plan_refresh
    from fpl_agent.models import situation_scan as ss

    conn = get_connection()
    try:
        if key:
            result = ss.accept(conn, key)
            click.echo(result)
            if result["status"] == "accepted":
                click.echo(f"plan refresh: {_maybe_trigger_week_plan_refresh(conn)}")
            return
        watch = {r[0] for r in conn.execute("SELECT id FROM players")} if everyone else ss.watched(conn)
        found = ss.suggestions(conn, watch)
        for s in found:
            click.echo(f"{s['name']:<16} x{s['factor']:<5g} {s['weeks']} GW  {s['reason']}")
            click.echo(f"    --accept {s['key']}")
        if not found:
            click.echo("no suggestions")
    finally:
        conn.close()


@cli.command("pundit-due")
def pundit_due_cmd():
    """Says when a gameweek's deadline is close with no pundit's call."""
    from fpl_agent.models.pundit_call import due

    conn = get_connection()
    try:
        event = due(conn)
    finally:
        conn.close()
    if event is not None:
        click.echo(f"GW{event} has no pundit's call and its deadline is under 48 hours away: run the fpl-pundit skill.")


@cli.command("made-transfer")
@click.argument("out_player", required=False)
@click.argument("in_player", required=False)
@click.option("--undo", is_flag=True, help="forget every transfer recorded this way")
def made_transfer_cmd(out_player: str | None, in_player: str | None, undo: bool):
    """Tell the app about a transfer you made in FPL for the coming gameweek (names or ids). FPL's public log only
    shows it after the deadline; until then the squad, bank and free transfers come from this. FPL's own row replaces
    it when it arrives."""
    from fpl_agent.ingestion.my_team import record_manual_transfer, remove_manual_transfers

    conn = get_connection()
    try:
        if undo:
            click.echo(f"removed {remove_manual_transfers(conn)} recorded transfer(s)")
            return
        if not out_player or not in_player:
            raise click.UsageError("give the player out and the player in, or --undo")

        def resolve(text: str) -> int:
            if text.isdigit():
                return int(text)
            rows = conn.execute(
                "SELECT id FROM players WHERE removed=0 AND (LOWER(web_name)=LOWER(?) OR LOWER(second_name)=LOWER(?))", (text, text),
            ).fetchall()
            if len(rows) != 1:
                raise click.UsageError(f"'{text}' matches {len(rows)} players; use the id")
            return rows[0]["id"]

        try:
            r = record_manual_transfer(conn, resolve(out_player), resolve(in_player))
        except ValueError as e:
            raise click.UsageError(str(e))
        names = {row["id"]: row["web_name"] for row in conn.execute("SELECT id, web_name FROM players WHERE id IN (?, ?)", (r["out"], r["in"]))}
        click.echo(f"GW{r['event']}: {names[r['out']]} out at £{r['sale_tenths'] / 10:.1f}m, {names[r['in']]} in at "
                   f"£{r['cost_tenths'] / 10:.1f}m; bank £{r['bank_tenths'] / 10:.1f}m")
    finally:
        conn.close()


@cli.command("book-chip")
@click.argument("chip", required=False, type=click.Choice(["bboost", "3xc"]))
@click.argument("event", required=False, type=int)
@click.option("--clear", is_flag=True, help="forget every booked chip")
def book_chip_cmd(chip: str | None, event: int | None, clear: bool):
    """Tell the plan you will play a bench boost or triple captain in a gameweek; every transfer before it is then
    chosen with the chip in mind (the plan rebuilds on its next refresh)."""
    from fpl_agent.optimization.week_plan import chip_booking, set_chip_booking

    conn = get_connection()
    try:
        booking = {} if clear else chip_booking(conn)
        if chip and event:
            booking[chip] = event
        elif not clear:
            click.echo(f"booked: {booking or 'nothing'}")
            return
        set_chip_booking(conn, booking)
        click.echo(f"booked: {booking or 'nothing'} (rebuild with `fpl week-plan`)")
    finally:
        conn.close()


@cli.command("exclude-club")
@click.argument("clubs", nargs=-1)
@click.option("--clear", is_flag=True, help="buy from every club again")
def exclude_club_cmd(clubs: tuple[str, ...], clear: bool):
    """Clubs the week plan will not buy from (short names, e.g. MUN). Owned players stay sellable."""
    from fpl_agent.optimization.week_plan import excluded_team_ids, set_excluded_team_ids

    conn = get_connection()
    try:
        current = set() if clear else excluded_team_ids(conn)
        by_short = {r["short_name"].upper(): r["id"] for r in conn.execute("SELECT id, short_name FROM teams")}
        unknown = [c for c in clubs if c.upper() not in by_short]
        if unknown:
            click.echo(f"unknown club(s): {', '.join(unknown)}; use short names like {', '.join(sorted(by_short)[:4])}", err=True)
            raise SystemExit(1)
        current |= {by_short[c.upper()] for c in clubs}
        set_excluded_team_ids(conn, current)
        names = sorted(s for s, t in by_short.items() if t in current)
        click.echo(f"not buying from: {', '.join(names) if names else 'nobody'} (rebuild with `fpl week-plan`)")
    finally:
        conn.close()


@cli.command("week-plan")
@click.option("--horizon", default=5, type=int, help="gameweeks the moves are judged over (default 5)")
@click.option("--min-gain", default=1.5, type=float, help="least a move must add over the horizon to be recommended (default 1.5)")
@click.option("--save/--no-save", default=True, help="record the plan in the decision journal so the dashboard can show it")
def week_plan_cmd(horizon: int, min_gain: float, save: bool):
    """This gameweek's transfers, planned as a set.

    Rolls and each added move are priced with the exact multi-gameweek
    solver, so five banked free transfers are treated as five transfers
    rather than as one swap and a roll.
    """
    from fpl_agent.optimization.week_plan import build_week_plan, headline, persist_week_plan

    conn = get_connection()
    try:
        plan = build_week_plan(conn, horizon=horizon, min_move_gain=min_gain)
        if plan is None:
            click.echo("no synced squad to plan from - run `fpl my-team` first", err=True)
            raise SystemExit(1)
        click.echo(f"GW{plan.event}  free transfers {plan.free_transfers}  bank £{plan.bank_tenths / 10:.1f}m  "
                   f"horizon {plan.horizon} GW  {'proven optimal' if plan.proven_optimal else 'best found, not proven'}")
        click.echo(f"DECISION: {headline(plan)}")
        click.echo(f"  rolling and re-planning from next week: {plan.roll_total}")
        click.echo(f"  this plan:                              {plan.plan_total}  ({plan.gain_vs_roll:+.2f})")
        for i, m in enumerate(plan.moves, 1):
            click.echo(
                f"  {i}. {m.out.name} ({m.out.team_short}, £{m.out.price_tenths / 10:.1f}m) -> "
                f"{m.into.name} ({m.into.team_short}, £{m.into.price_tenths / 10:.1f}m)  {m.gain:+.2f} over {plan.horizon} GW"
                f"  next GW {m.out.xp_next:.1f} -> {m.into.xp_next:.1f}"
                + (f"  [Solio {m.into.solio_next:.1f}]" if m.into.solio_next is not None else "")
            )
        for m in plan.declined:
            click.echo(f"  not recommended: {m.out.name} -> {m.into.name} adds {m.gain:+.2f}, under the {plan.min_move_gain:g} bar")
        click.echo("  moves by count: " + ", ".join(f"{c.moves}: {c.gain_vs_roll:+.2f}" for c in plan.curve))
        click.echo(f"  after: {plan.ft_after} free transfer(s), bank £{plan.bank_after_tenths / 10:.1f}m. {plan.affordability}")
        la, ln = plan.lineup_after, plan.lineup_now
        cap = next((p.name for p in la.starting if p.player_id == la.captain_id), "-")
        vice = next((p.name for p in la.starting if p.player_id == la.vice_id), "-")
        click.echo(f"  XI after moves: {', '.join(p.name for p in la.starting)}")
        click.echo(f"  bench: {', '.join(p.name for p in la.bench)}   captain {cap}  vice {vice}")
        if plan.lineup_set_by_you is not None:
            set_cap = next((p.name for p in plan.lineup_set_by_you.starting if p.player_id == plan.lineup_set_by_you.captain_id), "-")
            click.echo(f"  lineup as you set it is worth {plan.lineup_set_by_you.xp_total}; best from the same squad "
                       f"{ln.xp_total} (captain {set_cap} now)")
        if plan.road_ahead:
            ra = plan.road_ahead
            click.echo(f"  road ahead ({ra['horizon']} GW, each move must earn {plan.min_move_gain:g}): "
                       f"{ra['gain_vs_roll']:+.1f} vs rolling now")
            for week in ra["weeks"][1:]:
                moves = ", ".join(f"{m['out']} -> {m['into']}" + (" (HIT)" if m["hit"] else "") for m in week["moves"])
                click.echo(f"    GW{week['event']}: {moves or 'roll'}")
        for chip in (plan.chip_outlook or {}).get("plan", []):
            label = {"bboost": "bench boost", "3xc": "triple captain"}.get(chip["chip"], chip["chip"])
            who = ", ".join(f"{p['name']} {p['xp']:.1f}" for p in chip["players"])
            ladder = " ".join(f"{w['event']}:{w['worth']:.1f}" for w in chip["ladder"])
            click.echo(f"  {label}: best GW{chip['event']} ({chip['worth']:.1f}: {who}); this week {chip['this_week']:.1f}; "
                       f"expires after GW{chip['window_ends']}")
            click.echo(f"    by gameweek {ladder}")
        for note in plan.notes:
            click.echo(f"  note: {note}")
        if save:
            decision_id = persist_week_plan(conn, plan)
            click.echo(f"  saved as decision #{decision_id}")
    finally:
        conn.close()


@cli.command("strategic-plan")
@click.option("--squad", default=None, help="comma-separated player ids (default: the real locked squad)")
@click.option("--bank", default=None, type=float, help="bank in £m - required when --squad is given explicitly")
@click.option("--free-transfers", default=None, type=int, help="free transfers available (default: real state from your synced entry when using the locked squad; 1 for an explicit --squad)")
@click.option("--horizon", default=8, type=int, help="planning horizon in GWs (default 8)")
@click.option("--beam-width", default=5, type=int, help="how many top real paths to keep (default 5)")
@click.option("--trials", default=300, type=int, help="Monte Carlo trials for the chip overlay (default 300)")
@click.option("--with-chips/--no-chips", default=True, help="also overlay an independent chip-only DP cross-check onto the winning path (default on - adds real Monte Carlo sampling cost)")
@click.option("--current-action/--no-current-action", default=True, help="also compute the single authoritative CURRENT RECOMMENDED ACTION by comparing every real starting action's own best future (default on)")
@click.option("--continuation-beam-width", default=3, type=int, help="beam width for each starting-action's continuation search (default 3 - kept narrower than --beam-width, see --current-action cost note)")
def strategic_plan_cmd(
    squad: str | None, bank: float | None, free_transfers: int | None, horizon: int, beam_width: int,
    trials: int, with_chips: bool, current_action: bool, continuation_beam_width: int,
):
    """Real multi-gameweek strategic path search (2026-08-27) - composes the
    existing, already-tested `search_transfer_sequences` beam search into a
    genuine GW-by-GW plan across the real horizon, plus a real 1/3/5/8-GW
    opening-action comparison showing whether the immediate-optimum transfer
    differs from the strategic-optimum one. `search_transfer_sequences` is
    itself now chip-aware (2026-08-27, "final high-value pass" P0 joint
    optimization) - chip actions compete directly against ROLL/TRANSFER
    inside the same beam, not via a separate post-hoc search dimension.

    `--current-action` (on by default) is the other real P0 gap this pass
    closed: runs `compare_starting_actions`/`synthesize_current_
    recommendation` to compare EVERY meaningful starting action (roll, each
    current squad player's best replacement, each legal chip) against its
    own real best future, and prints the single authoritative CURRENT
    RECOMMENDED ACTION - never leaving the immediate-vs-strategic synthesis
    to the user, never hard-coding roll or transfer. Adds real extra search
    cost (roughly squad-size-many extra continuation searches, each kept
    narrow via `--continuation-beam-width`); disable it for a faster,
    path-search-only run.

    `--with-chips` overlays an INDEPENDENT chip-only Monte Carlo DP
    (`schedule_chips`, the same one `fpl season-sim` uses) as a real
    cross-check/opportunity-cost narrative - not the mechanism that chooses
    the path (that's the joint beam search above). All `beam_width` paths
    (not just the winner) are logged in full, so a dashboard/consumer can
    read the complete top-N without re-running this ~1-minute search."""
    from fpl_agent.optimization.authoritative_decision import serialize_authoritative_decision
    from fpl_agent.optimization.decision_analysis import analyze_transfer_decision
    from fpl_agent.optimization.locked_squad import get_locked_squad
    from fpl_agent.optimization.strategic_planner import build_strategic_plan, synthesize_current_recommendation

    # Real "no stale recommendation overrides" guard (2026-08-28, direct
    # user requirement, marked CRITICAL: "a late-arriving old background
    # process must not overwrite newer state"). Captured before any real
    # search work starts - the honest "as-of" moment this run's own input
    # (squad/DB state) was actually read, checked again right before
    # publish below.
    computation_started_at = datetime.now(timezone.utc).isoformat()

    conn = get_connection()
    try:
        immediate_optimum_label = None
        if squad is not None:
            if bank is None:
                click.echo("--bank is required when --squad is given explicitly", err=True)
                raise SystemExit(1)
            squad_ids = _parse_squad_option(squad)
            bank_tenths = round(bank * 10)
            if free_transfers is None:
                free_transfers = 1  # no real entry implied by an explicit --squad - documented default
        else:
            locked = get_locked_squad(conn)
            if locked is None:
                click.echo("no real locked squad found - pass --squad and --bank explicitly", err=True)
                raise SystemExit(1)
            from fpl_agent.optimization.locked_squad import resolve_planning_squad

            # Free Hit reversion (2026-09-12, direct user question: "does
            # the system know my team reverts to my gw3 team after a
            # freehit" - it did not). `locked.squad_ids` is correctly the
            # temporary Free Hit XI while that gameweek is still being
            # played - a plan looking PAST it must build from the real
            # permanent squad it reverts to instead.
            planning_squad_ids, planning_bank_tenths = resolve_planning_squad(conn, locked)
            squad_ids = sorted(planning_squad_ids)
            bank_tenths = planning_bank_tenths if planning_bank_tenths is not None else 0
            if free_transfers is None:
                # Real FT state (2026-08-27, Part 3) - replayed from official
                # FPL history (models/free_transfers.py) rather than assumed.
                # Falls back to 1 (the old default) only when genuinely
                # undeterminable, with an honest printed note - never silent.
                real_ft = locked.free_transfers
                if real_ft is not None:
                    free_transfers = real_ft
                    click.echo(f"using real free-transfer state from your synced entry: {real_ft}")
                else:
                    free_transfers = 1
                    click.echo("real free-transfer state not derivable yet (no/gapped synced history) - assuming 1")

            # Real IMMEDIATE optimum - the SAME single-swap pairwise analysis
            # the dashboard's Primary Decision panel already shows, so
            # CURRENT RECOMMENDED ACTION below is reconciled against the real
            # thing, never a cheaper proxy that could quietly disagree with it.
            immediate = analyze_transfer_decision(conn, locked)
            if immediate.decision_kind == "roll" or immediate.chosen is None:
                immediate_optimum_label = "ROLL"
            else:
                hit_bit = " (HIT)" if immediate.chosen.candidate.uses_hit else ""
                immediate_optimum_label = f"{immediate.chosen.candidate.player_out_name} -> {immediate.chosen.candidate.player_in_name}{hit_bit}"

        # Real chips already burned this season (2026-08-27) - computed once,
        # up front, so both the joint beam search's own chip branches AND the
        # independent cross-check DP below share the exact same exclusion set.
        my_team_entry_id = get_my_team_entry_id(conn)
        used_chip_names = get_used_chips(conn, my_team_entry_id) if my_team_entry_id is not None else set()

        click.echo(f"searching real {horizon}-GW paths (beam width {beam_width}) - this can take under a minute...")
        plan = build_strategic_plan(
            conn, squad_ids, free_transfers, bank_tenths, horizon_gw=horizon, beam_width=beam_width,
            used_chip_names=frozenset(used_chip_names),
        )
        best = plan.best

        # Real "PATH TOTAL is not the same concept as DELTA VS ROLL" fix
        # (2026-08-27, "final product-level dashboard" pass, P0 "strategic
        # path score semantics" - direct user audit: a real ~518 total
        # squad-points-over-8-GWs figure was being called "Net EV," reading
        # as though it were an incremental advantage over doing nothing).
        # `total_net_ev` is genuinely the SUM of the whole squad's real
        # per-GW EV across the horizon (transfers.py's own documented
        # contract) - a real, useful, but different number from "how much
        # better is this than just rolling." Computed here, once, using the
        # exact same real `_squad_gw_ev` primitive `search_transfer_sequences`
        # itself already uses for its own roll branch - same real events
        # (`start_event = _reference_event(conn)`, `horizon` real GWs), the
        # STARTING squad, zero transfers.
        from fpl_agent.optimization.transfers import _squad_gw_ev

        roll_cache: dict = {}
        roll_start_event = _reference_event(conn)
        roll_total = round(
            sum(_squad_gw_ev(conn, tuple(squad_ids), e, roll_cache) for e in range(roll_start_event, roll_start_event + horizon)),
            2,
        ) if roll_start_event is not None else None

        chip_schedule_detail = None
        if with_chips and best is not None:
            click.echo(f"cross-checking with an independent chip-only DP ({trials} trials)...")
            from_event = best.steps[0].event if best.steps else _reference_event(conn)
            squad_by_event = _squad_ids_by_event(squad_ids, best)
            superset_ids = set(squad_ids)
            for ids in squad_by_event.values():
                superset_ids.update(ids)
            for rebuild_n_gw in (horizon, 1):
                superset_ids.update(c.player_id for c in _cached_optimise_squad(conn, rebuild_n_gw).squad)
            ev_cache: dict[tuple, float] = {}
            for event, ids in squad_by_event.items():
                for player_out_id in ids:
                    for candidate in best_transfer_for_player(
                        conn, player_out_id, list(ids), bank_tenths=0, is_hit=True, n_gw=1, top_n=1,
                        from_event=event, cache=ev_cache,
                    ):
                        superset_ids.add(candidate.player_in_id)
            scenario_draw = sample_season_scenarios(conn, list(superset_ids), from_event, horizon, n_trials=trials)
            windows = eligible_chips(conn, event=from_event)
            schedule = schedule_chips(conn, squad_ids, best, windows, scenario_draw, used_chip_names=used_chip_names)
            explanations_by_key = {(e.event, e.chip_name): e for e in schedule.explanations}
            chip_schedule_detail = {
                "entries": [
                    {
                        "event": e.event, "chip_name": e.chip_name, "expected_marginal_value": e.expected_marginal_value,
                        "why_now": (
                            (f"beats next-best GW{explanations_by_key[(e.event, e.chip_name)].best_alternative_event} "
                             f"(+{explanations_by_key[(e.event, e.chip_name)].best_alternative_value:.1f}) by "
                             f"{explanations_by_key[(e.event, e.chip_name)].opportunity_cost:.1f}")
                            if (e.event, e.chip_name) in explanations_by_key and explanations_by_key[(e.event, e.chip_name)].best_alternative_event is not None
                            else "only real eligible GW in this horizon"
                        ),
                    }
                    for e in schedule.baseline_schedule
                ],
                "advisory_hit_recommendations": [
                    {"event": r.event, "chip_name": r.chip_name, "player_out_name": r.player_out_name, "player_in_name": r.player_in_name, "delta": r.delta}
                    for r in schedule.advisory_hit_recommendations
                ],
            }
            for entry in chip_schedule_detail["entries"]:
                click.echo(f"GW{entry['event']}  {entry['chip_name']}  median +{entry['expected_marginal_value']:.1f}  ({entry['why_now']})")

        best_summary = (
            f"{plan.horizon_comparison[-1].opening_action if plan.horizon_comparison else 'no path'} "
            f"(strategic {horizon}GW path total={best.total_net_ev if best else None}, "
            f"delta vs roll={round(best.total_net_ev - roll_total, 2) if best is not None and roll_total is not None else None})"
        )
        leader_total = plan.paths[0].total_net_ev if plan.paths else None
        second_best_total = plan.paths[1].total_net_ev if len(plan.paths) > 1 else None

        current_rec = None
        if current_action:
            click.echo(f"comparing every real starting action against its own best future (continuation beam width {continuation_beam_width})...")
            current_rec = synthesize_current_recommendation(
                conn, squad_ids, free_transfers, bank_tenths, horizon_gw=horizon,
                continuation_beam_width=continuation_beam_width, used_chip_names=frozenset(used_chip_names),
                immediate_optimum_label=immediate_optimum_label, known_paths=plan.paths,
            )
        # Real per-checkpoint delta-vs-roll (same fix, applied to the 1/3/5/8-GW
        # comparison row too - each checkpoint is its own real, independent
        # beam-search call sharing the same real start_event, so the SAME roll
        # baseline machinery/cache applies per checkpoint's own horizon_gw.
        horizon_comparison_detail = []
        for c in plan.horizon_comparison:
            checkpoint_roll_total = (
                round(sum(_squad_gw_ev(conn, tuple(squad_ids), e, roll_cache) for e in range(roll_start_event, roll_start_event + c.horizon_gw)), 2)
                if roll_start_event is not None else None
            )
            horizon_comparison_detail.append({
                "horizon_gw": c.horizon_gw, "opening_action": c.opening_action,
                "path_total": c.total_net_ev, "total_net_ev": c.total_net_ev,
                "delta_vs_roll": round(c.total_net_ev - checkpoint_roll_total, 2) if checkpoint_roll_total is not None else None,
            })
        # Real per-checkpoint roll baseline (2026-08-29, P0 "3/5/8GW
        # breakdown per path" fix) - same real formula/cache the
        # horizon_comparison loop above already uses, just for the fixed
        # (3,5,8) checkpoints `build_diverse_paths` reports per path, capped
        # to this run's own real horizon (no 8GW checkpoint on a --horizon 3
        # run).
        _CHECKPOINTS = tuple(h for h in (3, 5, 8) if h <= horizon)
        roll_totals_by_horizon = {
            h: round(sum(_squad_gw_ev(conn, tuple(squad_ids), e, roll_cache) for e in range(roll_start_event, roll_start_event + h)), 2)
            for h in _CHECKPOINTS
        } if roll_start_event is not None else {}

        # Real "no stale recommendation overrides" check (2026-08-28, direct
        # user requirement, marked CRITICAL) - right before publishing,
        # check whether a NEWER `strategic_plan` decision was already
        # logged while THIS run was still computing (a second real search -
        # auto-triggered by a fresher change, or a manual invocation -
        # that started later but finished first). If so, this result is
        # real, honest work, just based on staler input than what's already
        # published - marked `superseded` (never silently deleted, this
        # project's own established "skipped, not discarded" posture) and
        # excluded from ever being read as "the current" plan
        # (`strategic_plan_decisions_with_recommendation`'s own filter).
        # Planner cross-check (2026-09-19). The beam search this command runs
        # is a heuristic with no optimality guarantee. The MILP in
        # `optimization/milp_planner.py` solves the same transfer problem
        # exactly, so running BOTH over the same horizon with chips excluded
        # from each turns "how much is the heuristic leaving on the table"
        # into a measured number instead of an assumption.
        #
        # Chips must be disabled on BOTH sides or the totals are not
        # comparable - the MILP does not model chips at all, so a
        # chip-inclusive beam total would flatter the beam for a reason that
        # has nothing to do with search quality. Computed here rather than in
        # the dashboard payload because this command already runs for
        # minutes as a detached process, where ~40s more is noise; a
        # dashboard regen is where it would actually hurt.
        #
        # Entirely non-fatal: a failed cross-check must never cost the user
        # the real plan this command just spent minutes computing.
        planner_cross_check = None
        try:
            from fpl_agent.optimization.milp_planner import plan_transfers_milp
            from fpl_agent.optimization.squad import _BENCH_WEIGHT as _BW

            if roll_start_event is not None and len(squad_ids) == 15:
                _xhorizon = min(horizon, 5)
                _no_chips = frozenset({"wildcard", "freehit", "bboost", "3xc"})
                _milp = plan_transfers_milp(
                    conn, list(squad_ids), free_transfers, bank_tenths,
                    start_event=roll_start_event, horizon_gw=_xhorizon,
                    pool_per_position=20, bench_weight=_BW, time_limit_seconds=120,
                )
                _beam_seqs = search_transfer_sequences(
                    conn, list(squad_ids), free_transfers, bank_tenths,
                    horizon_gw=_xhorizon, beam_width=beam_width,
                    used_chip_names=_no_chips, start_event=roll_start_event,
                )
                _beam_best = max(_beam_seqs, key=lambda q: q.total_net_ev) if _beam_seqs else None
                if _milp.sequence is not None and _beam_best is not None:
                    planner_cross_check = {
                        "horizon_gw": _xhorizon,
                        "start_event": roll_start_event,
                        "chips_excluded": True,
                        "milp_total": _milp.sequence.total_net_ev,
                        "milp_proven_optimal": _milp.proven_optimal,
                        "milp_status": _milp.status,
                        "milp_solve_seconds": _milp.solve_seconds,
                        "milp_pool_size": _milp.pool_size,
                        "beam_total": _beam_best.total_net_ev,
                        "beam_width": beam_width,
                        "gap": round(_milp.sequence.total_net_ev - _beam_best.total_net_ev, 2),
                    }
                    click.echo(
                        f"planner cross-check ({_xhorizon}GW, chips excluded): "
                        f"MILP {_milp.sequence.total_net_ev} "
                        f"({'proven optimal' if _milp.proven_optimal else _milp.status}) vs "
                        f"beam {_beam_best.total_net_ev} -> gap {planner_cross_check['gap']:+.2f} pts"
                    )
        except Exception:
            logging.getLogger("fpl_agent.scheduler").exception(
                "planner cross-check failed - not fatal, the real plan above is unaffected"
            )

        # Superseded only by a valid run that STARTED later (any newer row used to count, even one itself superseded,
        # so overlapping runs marked each other superseded while a run on the pre-deadline squad that finished last
        # stayed "current"), or when the squad changed while this run was computing (2026-11-21: Command kept selling
        # Konsa three hours after he had gone).
        from fpl_agent.database.decisions import list_decisions_of_type

        existing_latest = next(
            (d for d in list_decisions_of_type(conn, "strategic_plan", limit=20)
             if not d.detail.get("superseded") and (d.detail.get("computation_started_at") or d.created_at) > computation_started_at),
            None,
        )
        try:
            from fpl_agent.optimization.locked_squad import get_locked_squad as _now_locked

            _now = _now_locked(conn)
            squad_moved = _now is not None and set(_now.squad_ids) != set(squad_ids)
        except Exception:
            squad_moved = False
        superseded = existing_latest is not None or squad_moved
        if squad_moved and existing_latest is None:
            click.echo("WARNING: the squad changed while this run was computing - publishing this result as superseded", err=True)
        elif superseded:
            click.echo(
                f"WARNING: a newer strategic_plan decision (#{existing_latest.id}, "
                f"{existing_latest.created_at}) was already logged while this run was computing "
                f"(started {computation_started_at}) - publishing this result as superseded, not current",
                err=True,
            )

        strategic_decision_id = log_decision(
            conn, "strategic_plan", summary=best_summary,
            detail={
                "computation_started_at": computation_started_at,
                "superseded": superseded,
                # Real "was this computed against MY CURRENT squad" field
                # (2026-08-29, master automation pass) - lets
                # _maybe_trigger_strategic_plan_recompute detect a real
                # squad change made OUTSIDE this project (a transfer made
                # directly in the official FPL app, a chip played by hand)
                # as material even though no `change_events` row exists for
                # "the squad itself changed" specifically - those only cover
                # player-level signals (injury/price/lineup), not this.
                "squad_ids": sorted(squad_ids),
                "horizon_gw": horizon, "note": plan.note, "immediate_vs_strategic_differ": plan.immediate_vs_strategic_differ,
                "horizon_comparison": horizon_comparison_detail,
                "roll_total": roll_total,
                "planner_cross_check": planner_cross_check,
                "best_path": _path_detail(best, roll_total=roll_total, leader_total=leader_total, second_best_total=second_best_total) if best is not None else None,
                # Real "generate all of it" addition (2026-08-27): the FULL top-N
                # paths, not just the winner - the dashboard's Strategic Plan
                # section and `fpl strategic-plan` itself both read this same
                # list, so a real Path 2/3/4/5 comparison never needs a second
                # search run.
                #
                # Real "strategic paths must be meaningfully different" fix
                # (2026-08-29, P0 audit): the raw unconstrained beam's own
                # top-N (`plan.paths`) provably converges to near-duplicate
                # variants of the SAME dominant opening move once one option
                # clearly wins (confirmed live: 5 paths, all "Wildcard GW2 +
                # 5 transfers", differing ~0.02% in total) - a real beam-
                # search property, not useful as "5 strategy options" to
                # choose between. When `current_rec` is available (default),
                # `build_diverse_paths` instead ranks `compare_starting_actions`'
                # own real per-starting-action options - each already commits
                # to a DIFFERENT real action by construction - giving genuine
                # diversity with zero extra search cost. Falls back to the
                # raw beam's `plan.paths` only when `--no-current-action` was
                # passed (starting_action_options were never computed).
                "paths": (
                    build_diverse_paths(
                        current_rec.starting_action_options, roll_start_event, roll_total=roll_total,
                        conn=conn, full_horizon_gw=horizon, checkpoints=_CHECKPOINTS,
                        roll_totals_by_horizon=roll_totals_by_horizon,
                        continuation_beam_width=continuation_beam_width, cache=roll_cache,
                    )
                    if current_rec is not None
                    else [_path_detail(p, roll_total=roll_total, leader_total=leader_total) for p in plan.paths]
                ),
                "chip_schedule": chip_schedule_detail,
                "immediate_optimum_label": immediate_optimum_label,
                "current_recommendation": (
                    {
                        "verdict": current_rec.verdict, "action_kind": current_rec.action_kind, "label": current_rec.label,
                        "path_total": current_rec.path_total, "immediate_optimum_label": current_rec.immediate_optimum_label,
                        "strategic_optimum_label": current_rec.strategic_optimum_label,
                        "immediate_vs_strategic_differ": current_rec.immediate_vs_strategic_differ,
                        "evidence_confidence": current_rec.evidence_confidence, "reason": current_rec.reason,
                        "starting_action_options": [
                            {
                                "label": o.label, "kind": o.kind, "path_total": o.path_total, "chip_name": o.chip_name,
                                # Real (2026-09-02, Phase 5E) - real player
                                # identity for THIS option, so a reader that
                                # matches on `label` (e.g. `decision_snapshot.py`
                                # resolving the authoritative pick) never has
                                # to fall back to a DIFFERENT cached path
                                # (`best_path`) for the actual out/in/chip -
                                # the exact competing-source bug this phase
                                # closes.
                                "player_out_id": o.player_out_id, "player_out_name": o.player_out_name,
                                "player_in_id": o.player_in_id, "player_in_name": o.player_in_name,
                                "uses_hit": o.uses_hit,
                            }
                            for o in current_rec.starting_action_options
                        ],
                        # Real (2026-09-02, Phase 5E) - the Phase 5D forensic
                        # authoritative decision this recommendation was
                        # actually selected from (`serialize_authoritative_
                        # decision`). `None` only in the honest edge case
                        # where no options existed to decide between.
                        "authoritative": (
                            serialize_authoritative_decision(current_rec.authoritative)
                            if current_rec.authoritative is not None else None
                        ),
                        # Real (2026-09-02, Phase 5E) - the CHOSEN candidate's
                        # own raw credibility/robustness/optionality numbers,
                        # the exact same real assessment `select_authoritative_
                        # candidate` used to make its decision - carried here
                        # so `decision_snapshot.py` reads these, rather than
                        # re-deriving a second, possibly-disagreeing set from
                        # `best_path`.
                        "authoritative_diagnostics": (
                            {
                                "path_robustness_verdict": current_rec.chosen_assessment.path_robustness_verdict,
                                "reachable_successor_count": current_rec.chosen_assessment.reachable_successor_count,
                                "optionality_delta_vs_baseline": current_rec.chosen_assessment.optionality_delta_vs_baseline,
                            } if current_rec.chosen_assessment is not None else None
                        ),
                        # Real (2026-09-02, Phase 6A COMMAND redesign) - the
                        # real ALTERNATIVE's own diagnostics, same shape as
                        # above - lets the dashboard say what the runner-up
                        # genuinely does better/worse, never invented text.
                        "runner_up_diagnostics": (
                            {
                                "path_robustness_verdict": current_rec.runner_up_assessment.path_robustness_verdict,
                                "price_robust": current_rec.runner_up_assessment.price_robust,
                                "credibility_label": current_rec.runner_up_assessment.credibility_label,
                            } if current_rec.runner_up_assessment is not None else None
                        ),
                    } if current_rec is not None else None
                ),
            },
            model_version=MODEL_VERSION,
            confidence="low",
        )
    finally:
        conn.close()

    click.echo(f"model_version={MODEL_VERSION}  decision_id={strategic_decision_id}")

    if current_rec is not None:
        click.echo()
        click.echo(f"CURRENT RECOMMENDED ACTION: {current_rec.label}  [{current_rec.verdict}]")
        click.echo(f"  {current_rec.reason}")
        click.echo("  real alternatives considered, ranked by full-horizon path_total:")
        for o in current_rec.starting_action_options[:5]:
            click.echo(f"    {o.label}  path_total={o.path_total}")

    click.echo()
    click.echo("HORIZON COMPARISON (immediate vs strategic optimum):")
    for c in horizon_comparison_detail:
        roll_bit = f", delta vs roll={c['delta_vs_roll']:+.1f}" if c["delta_vs_roll"] is not None else ""
        click.echo(f"  {c['horizon_gw']}GW-horizon opening action: {c['opening_action']}  (path total={c['path_total']}{roll_bit})")
    click.echo(f"  {plan.note}")
    if roll_total is not None:
        click.echo(f"  real {horizon}-GW ROLL baseline (zero transfers): path total={roll_total}")

    click.echo()
    click.echo(f"TOP {len(plan.paths)} REAL {horizon}-GW PATHS:")
    for i, p in enumerate(plan.paths, 1):
        marker = " <- BEST" if i == 1 else ""
        delta_roll_bit = f"  delta_vs_roll={round(p.total_net_ev - roll_total, 2):+.1f}" if roll_total is not None else ""
        delta_leader_bit = f"  delta_vs_leader={round(p.total_net_ev - leader_total, 2):+.1f}" if i > 1 and leader_total is not None else ""
        click.echo(f"Path {i}: path_total={p.total_net_ev}{delta_roll_bit}{delta_leader_bit}  final_FT={p.final_free_transfers}  final_bank=£{p.final_bank_tenths/10:.1f}m{marker}")
        for st in p.steps:
            action = (
                f"PLAY {st.chip_played.upper()}" if st.chip_played is not None
                else "ROLL" if st.player_out_id is None
                else f"{st.player_out_name} -> {st.player_in_name}" + (" (HIT)" if st.uses_hit else "")
            )
            click.echo(f"    GW{st.event}: {action}")


@cli.command("decision-audit")
@click.option("--horizons", default="3,5,8", help="comma-separated horizons (GWs) to compare every starting action at (default 3,5,8)")
@click.option("--continuation-beam-width", default=3, type=int, help="beam width for each starting-action's continuation search (default 3 - matches `fpl strategic-plan`'s own default; a narrower value can disagree with that cached result because a chip's per-step value comes from a full ILP rebuild while ROLL/TRANSFER's is beam-bounded - see the real, disclosed methodology cross-check this command runs against the cached strategic_plan decision)")
@click.option("--players", default=None, help="comma-separated player ids to force into the per-player adversarial trace, in addition to the ones the audit already picks (squad + top transfer candidates)")
def decision_audit_cmd(horizons: str, continuation_beam_width: int, players: str | None):
    """Adversarial Decision Audit (2026-08-27) - tries to DISPROVE the
    current winning recommendation rather than restate it: the real causal
    chain behind it, a named-player MODEL-vs-FOOTBALL trace, counterfactual
    stress tests with analytic falsifiers, every legal starting action's own
    real 3/5/8-GW future, a league-wide breakout/differential/trap check,
    cold-start coverage, the qualitative evidence chain, and a final
    scorecard - never a second, independently-reasoned recommendation (see
    `optimization/adversarial_audit.py`'s own module docstring for what's
    genuinely new here vs what's reused).

    EXPENSIVE - one real `compare_starting_actions` continuation search per
    horizon (same cost class as `fpl strategic-plan --current-action`,
    roughly 2-10+ minutes PER horizon depending on squad size/beam width).
    Never run automatically - this is a manual command, cached in the real
    decisions journal (`decision_type="decision_audit"`) so the dashboard's
    "View decision audit" link never re-runs it live."""
    from fpl_agent.optimization.adversarial_audit import run_adversarial_audit
    from fpl_agent.optimization.decision_analysis import analyze_captain_decision, analyze_transfer_decision
    from fpl_agent.optimization.locked_squad import get_locked_squad

    conn = get_connection()
    try:
        locked = get_locked_squad(conn)
        if locked is None:
            click.echo("no real locked squad found - lock a squad first (`fpl my-team`)", err=True)
            raise SystemExit(1)

        horizon_tuple = tuple(sorted({int(h.strip()) for h in horizons.split(",") if h.strip()}))
        extra_ids = tuple(_parse_squad_option(players)) if players else ()

        click.echo(f"real causal-chain + per-player + stress-test analysis, then {len(horizon_tuple)} real alternative-action searches (beam width {continuation_beam_width}) - this can take several minutes per horizon...")
        ta = analyze_transfer_decision(conn, locked)
        ca = analyze_captain_decision(conn, locked)
        audit = run_adversarial_audit(
            conn, locked, ta, ca, extra_player_ids=extra_ids,
            horizons=horizon_tuple, continuation_beam_width=continuation_beam_width,
        )

        # Real fix (2026-09-07, Phase 7.1) - the persisted summary headline
        # must name the same row `build_scorecard`'s own `final_decision`
        # was computed from (the authoritative reference row, marked by its
        # own `main_reason_rejected is None`), never blindly `action_audit
        # [0]` - this audit's own narrower search can rank a DIFFERENT row
        # #1, which would otherwise log a summary line naming one action
        # next to a `final_decision` badge for a different one.
        winner = next((r for r in audit.action_audit if r.main_reason_rejected is None), None) or (
            audit.action_audit[0] if audit.action_audit else None
        )
        summary = f"{winner.label if winner else 'REVIEW'}  [{audit.scorecard.final_decision}/{audit.scorecard.confidence}]  robustness={audit.scorecard.decision_robustness}"
        log_decision(
            conn, "decision_audit", summary=summary,
            detail={
                "event": audit.event,
                "causal_chain": [{"label": s.label, "detail": s.detail} for s in audit.causal_chain],
                "cross_check_note": audit.cross_check_note,
                "player_audits": [
                    {
                        "player_id": p.player_id, "web_name": p.web_name, "expected_minutes": p.expected_minutes,
                        "p_zero": p.p_zero, "p_partial": p.p_partial, "p_full": p.p_full,
                        "total_xp_1gw": p.total_xp_1gw, "components": p.components,
                        "data_confidence": p.data_confidence, "minutes_confidence": p.minutes_confidence,
                        "overall_confidence": p.overall_confidence, "understat_matches_played": p.understat_matches_played,
                        "minutes_basis": p.minutes_basis, "rotation_risk": p.rotation_risk,
                        "cross_league_prior_used": p.cross_league_prior_used, "evidence_reasons": list(p.evidence_reasons),
                        "current_role": p.current_role, "current_tactical_signal": p.current_tactical_signal,
                        "current_fpl_outlook": p.current_fpl_outlook, "persistent_trends": p.persistent_trends,
                        "ownership_percent": p.ownership_percent, "ownership_source": p.ownership_source,
                        "price_direction": p.price_direction, "decision_contribution": p.decision_contribution,
                    }
                    for p in audit.player_audits
                ],
                "model_football": [
                    {"player_id": m.player_id, "web_name": m.web_name, "model_view": m.model_view,
                     "football_view": m.football_view, "agreement": m.agreement, "decision_impact": m.decision_impact}
                    for m in audit.model_football
                ],
                "stress_tests": [
                    {"dimension": s.dimension, "magnitude": s.magnitude, "baseline_delta": s.baseline_delta,
                     "stressed_delta": s.stressed_delta, "decision_flips": s.decision_flips, "note": s.note}
                    for s in audit.stress_tests
                ],
                "falsifiers": [{"description": f.description, "threshold_note": f.threshold_note} for f in audit.falsifiers],
                "action_audit": [
                    {"label": a.label, "kind": a.kind, "horizon_results": a.horizon_results,
                     "opportunity_cost": a.opportunity_cost, "confidence": a.confidence, "robustness": a.robustness,
                     "main_reason_rejected": a.main_reason_rejected}
                    for a in audit.action_audit
                ],
                "league_wide": {
                    "candidate_pool_scope": audit.league_wide.candidate_pool_scope,
                    "breakout_count": audit.league_wide.breakout_count, "differential_count": audit.league_wide.differential_count,
                    "trap_count": audit.league_wide.trap_count, "chosen_in_is_trap": audit.league_wide.chosen_in_is_trap,
                    "top_breakouts": audit.league_wide.top_breakouts, "top_differentials": audit.league_wide.top_differentials,
                },
                "cold_start": [
                    {"player_id": c.player_id, "web_name": c.web_name, "understat_matches_played": c.understat_matches_played,
                     "data_confidence": c.data_confidence, "minutes_basis": c.minutes_basis,
                     "cross_league_prior_used": c.cross_league_prior_used, "prior_is_stale": c.prior_is_stale, "note": c.note}
                    for c in audit.cold_start
                ],
                "qualitative_chain": [
                    {"player_id": q.player_id, "web_name": q.web_name, "observed": q.observed, "inferred": q.inferred,
                     "fpl_implication": q.fpl_implication, "projection_component_affected": q.projection_component_affected,
                     "decision_impact": q.decision_impact}
                    for q in audit.qualitative_chain
                ],
                "external_context_notes": audit.external_context_notes,
                "scorecard": {
                    "data_quality": audit.scorecard.data_quality, "model_quality": audit.scorecard.model_quality,
                    "football_evidence": audit.scorecard.football_evidence, "market_evidence": audit.scorecard.market_evidence,
                    "decision_robustness": audit.scorecard.decision_robustness,
                    "counterfactual_stability": audit.scorecard.counterfactual_stability,
                    "information_sufficiency": audit.scorecard.information_sufficiency,
                    "final_decision": audit.scorecard.final_decision, "confidence": audit.scorecard.confidence,
                    "why_trust": audit.scorecard.why_trust, "why_might_not_trust": audit.scorecard.why_might_not_trust,
                    "what_would_change_my_mind": audit.scorecard.what_would_change_my_mind,
                },
            },
            confidence=audit.scorecard.confidence.lower(),
        )
    finally:
        conn.close()

    click.echo()
    click.echo("CAUSAL CHAIN:")
    for s in audit.causal_chain:
        click.echo(f"  {s.label}: {s.detail}")
    if audit.cross_check_note is not None:
        click.echo()
        click.echo("*** METHODOLOGY CROSS-CHECK WARNING ***")
        click.echo(f"  {audit.cross_check_note}")

    click.echo()
    click.echo("ALTERNATIVE ACTION AUDIT (ranked by full-horizon path_total):")
    for a in audit.action_audit[:8]:
        click.echo(f"  {a.label}  {a.horizon_results}  {a.opportunity_cost}")
    click.echo()
    click.echo("STRESS TESTS:")
    for s in audit.stress_tests:
        flip = " *** FLIPS ***" if s.decision_flips else ""
        click.echo(f"  {s.note}{flip}")
    click.echo()
    click.echo("FALSIFIERS (what would make me wrong):")
    for f in audit.falsifiers:
        click.echo(f"  {f.description}")
        click.echo(f"    ({f.threshold_note})")
    click.echo()
    sc = audit.scorecard
    click.echo(f"FINAL DECISION: {sc.final_decision}  CONFIDENCE: {sc.confidence}")
    click.echo("WHY I TRUST THIS:")
    for w in sc.why_trust:
        click.echo(f"  - {w}")
    click.echo("WHY I MIGHT NOT TRUST THIS:")
    for w in sc.why_might_not_trust:
        click.echo(f"  - {w}")
    click.echo("WHAT WOULD CHANGE MY MIND:")
    for w in sc.what_would_change_my_mind:
        click.echo(f"  - {w}")


@cli.command("season-sim")
@click.option("--squad", required=True, help="comma-separated player ids")
@click.option("--trials", default=1000, type=int, help="number of Monte Carlo scenario trials")
@click.option("--horizon", default=5, type=int, help="horizon in GWs")
@click.option("--used-chips", default=None, help="comma-separated chip names already used this season (e.g. wildcard,bboost) - excluded from scheduling. Omit to auto-detect from a synced `fpl my-team` entry, if one exists.")
def season_sim(squad: str, trials: int, horizon: int, used_chips: str | None):
    """Season-long risk bands (P10/P50/P90) and chip timing from real sampled
    scenarios, not a single point estimate (Pillar 1 Plan 1b)."""
    conn = get_connection()
    try:
        squad_ids = _parse_squad_option(squad)
        if not squad_ids:
            click.echo("no squad provided")
            return

        from_event = _reference_event(conn)
        sequences = search_transfer_sequences(conn, squad_ids, free_transfers=1, bank_tenths=0, horizon_gw=horizon)
        if not sequences:
            click.echo("no transfer sequence found")
            return
        trajectory = sequences[0]

        # The scenario draw must cover every player any downstream evaluation might
        # score, not just the starting squad - schedule_chips's wildcard/freehit
        # comparison scores a rebuilt squad from the full player pool, its
        # post-transfer squads (from the trajectory) can differ from squad_ids, and
        # advisory hit-candidates are players outside the squad by definition. A
        # player missing from the draw silently scores 0.0 on every trial via the
        # dict .get(..., 0.0) fallback used throughout - undercounting real value,
        # not just being conservative. Gather the full superset before sampling once.
        squad_by_event = _squad_ids_by_event(squad_ids, trajectory)
        superset_ids = set(squad_ids)
        for ids in squad_by_event.values():
            superset_ids.update(ids)
        # Both rebuild horizons: wildcard rebuilds over the full horizon, freehit
        # over a single GW, and they generally pick different players. Routed
        # through chips.py's memo so schedule_chips reuses these exact solves
        # instead of re-running the ILP.
        for rebuild_n_gw in (horizon, 1):
            superset_ids.update(c.player_id for c in _cached_optimise_squad(conn, rebuild_n_gw).squad)
        # Shared expected_points_window memo across all of these probes - keyed by
        # (player_id, n, from_event) inside evaluate_transfer, so it's safe to reuse
        # across events and keeps this scan from re-deriving the same player's window
        # EV once per candidate comparison.
        ev_cache: dict[tuple, float] = {}
        for event, ids in squad_by_event.items():
            for player_out_id in ids:
                for candidate in best_transfer_for_player(
                    conn, player_out_id, list(ids), bank_tenths=0, is_hit=True, n_gw=1, top_n=1,
                    from_event=event, cache=ev_cache,
                ):
                    superset_ids.add(candidate.player_in_id)

        scenario_draw = sample_season_scenarios(conn, list(superset_ids), from_event, horizon, n_trials=trials)
        events = range(from_event, from_event + horizon)
        season_totals = np.array([
            sum(o.points_by_event_player.get((e, pid), 0.0) for e in events for pid in squad_ids)
            for o in scenario_draw
        ])
        p10, p50, p90 = np.percentile(season_totals, [10, 50, 90])
        if season_totals.max() == 0.0:
            click.echo(
                "WARNING: every sampled trial scored exactly zero - the scenario draw likely has no usable "
                "player data for this squad/horizon (e.g. missing sync-history or backfill data), not a real "
                "zero-point forecast"
            )
        click.echo(f"P10={p10:.1f}  P50={p50:.1f}  P90={p90:.1f}  ({trials} trials, GW{from_event}-{from_event + horizon - 1})")

        squad_team_ids = {conn.execute("SELECT team_id FROM players WHERE id=?", (pid,)).fetchone()["team_id"] for pid in squad_ids}
        for a in detect_blank_double_gws(conn, from_event, horizon):
            if a.team_id in squad_team_ids:
                click.echo(f"GW{a.event}  {a.kind.upper()}  {a.team_short_name} (affects your squad)")

        windows = eligible_chips(conn, event=from_event)
        horizon_end = from_event + horizon - 1
        # Real display bug fixed 2026-08-27 (flagged, not fixed, in the "audit
        # against real GW2 expert reasoning" session above): eligible_chips
        # returns EVERY chip window for the season, both halves - a horizon
        # that ends before the second half's own start_event (e.g. horizon=19
        # from GW1, second-half windows starting GW20) still had its
        # max_window_event computed across all of them, so the warning named
        # "GW38" as the nearest open window even though the DP's own event
        # range (range(from_event, from_event+horizon)) never includes GW20+
        # at all - a window the DP genuinely cannot see shouldn't be named as
        # the reason its output is horizon-limited. Scoped to windows whose
        # start_event actually falls within the DP's visible range - a window
        # starting AFTER horizon_end is invisible to the DP, not partially
        # seen, so it's excluded from this comparison entirely (not warned
        # about at all - there's nothing incomplete to disclose about a window
        # the DP was never asked to look at).
        visible_windows = [w for w in windows if w.start_event <= horizon_end]
        max_window_event = max((w.stop_event for w in visible_windows), default=0)
        if horizon_end > max_window_event:
            click.echo(
                f"WARNING: horizon extends to GW{horizon_end}, beyond the last known chip "
                f"window (GW{max_window_event}) - chip scheduling for GWs beyond that is not considered"
            )
        elif horizon_end < max_window_event:
            # Real gap found 2026-08-20 (the user caught this live, not this project's
            # own review): a short horizon starves schedule_chips' DP of visibility
            # into most of a real chip window (e.g. bboost/3xc/wildcard eligible
            # through GW19, horizon=5 only shows it GW1-5) - it still finds the best
            # placement WITHIN what it can see, but that's an artifact of the
            # simulated window, not genuine season-long chip timing (it can't know
            # whether a real double gameweek exists later, the actual reason bench
            # boost/triple captain have value). The chip schedule below should not
            # be treated as trustworthy season-long advice when this fires.
            click.echo(
                f"WARNING: horizon only covers GW{from_event}-{horizon_end}, but the "
                f"nearest chip window stays open through GW{max_window_event} - any chip placement "
                f"below is only optimal within this short window, not a genuine season-long "
                f"recommendation (it has no visibility into later fixture swings or double gameweeks, "
                f"the real reason bench boost/triple captain have value). Standard real FPL strategy - "
                f"hold chips barring an obvious, visible reason - is usually the safer read this early."
            )

        if used_chips is not None:
            used_chip_names = {c.strip() for c in used_chips.split(",") if c.strip()}
        else:
            # Real gap closed 2026-08-21: previously always had to be typed in
            # by hand (no live FPL account integration existed). Now reads
            # real played chips off a synced `fpl my-team` entry when one is
            # saved - explicit --used-chips always wins over this, never
            # silently overridden.
            my_team_entry_id = get_my_team_entry_id(conn)
            used_chip_names = get_used_chips(conn, my_team_entry_id) if my_team_entry_id is not None else set()
            if used_chip_names:
                click.echo(f"(auto-detected used chips from your real team: {', '.join(sorted(used_chip_names))})")
        schedule = schedule_chips(conn, squad_ids, trajectory, windows, scenario_draw, used_chip_names=used_chip_names)
        explanations_by_key = {(e.event, e.chip_name): e for e in schedule.explanations}
        for entry in schedule.baseline_schedule:
            click.echo(f"GW{entry.event}  {entry.chip_name}  median +{entry.expected_marginal_value:.1f}")
            # Real "why now / why not later" narrative (2026-08-26,
            # GW1-postmortem audit P1) - built from the DP's own real
            # per-event trial medians, never a new heuristic.
            exp = explanations_by_key.get((entry.event, entry.chip_name))
            if exp is not None:
                if exp.best_alternative_event is not None:
                    click.echo(
                        f"  why now: GW{entry.event} (+{exp.expected_value:.1f}) beats the next-best real "
                        f"eligible GW{exp.best_alternative_event} (+{exp.best_alternative_value:.1f}) by "
                        f"{exp.opportunity_cost:.1f} - {exp.confidence} confidence"
                    )
                else:
                    click.echo(f"  why now: only real eligible GW for this chip in the sampled horizon - {exp.confidence} confidence")
        for rec in schedule.advisory_hit_recommendations:
            click.echo(
                f"advisory: hit {rec.player_out_name}->{rec.player_in_name} before GW{rec.event} "
                f"{rec.chip_name} (+{rec.delta:.1f} over baseline)"
            )

        detail = {
            "squad_ids": squad_ids, "from_event": from_event, "horizon_gw": horizon, "trials": trials,
            "p10": float(p10), "p50": float(p50), "p90": float(p90),
            "chip_schedule": [
                {"event": e.event, "chip_name": e.chip_name, "expected_marginal_value": e.expected_marginal_value}
                for e in schedule.baseline_schedule
            ],
            "advisory_hit_recommendations": [
                {"event": r.event, "chip_name": r.chip_name, "player_out_id": r.player_out_id, "player_in_id": r.player_in_id, "delta": r.delta}
                for r in schedule.advisory_hit_recommendations
            ],
            "chip_explanations": [
                {
                    "event": e.event, "chip_name": e.chip_name, "expected_value": e.expected_value,
                    "best_alternative_event": e.best_alternative_event, "best_alternative_value": e.best_alternative_value,
                    "opportunity_cost": e.opportunity_cost, "confidence": e.confidence,
                }
                for e in schedule.explanations
            ],
        }
        decision_id = log_decision(
            conn, "season_sim", summary=f"P50={p50:.1f} over GW{from_event}-{from_event + horizon - 1}",
            detail=detail, confidence="low",
        )
        click.echo(f"decision_id={decision_id}")
    finally:
        conn.close()


@cli.command()
@click.option("--limit", default=20, help="max changes to show")
def prices(limit: int):
    """Recent player price changes (transitions only, not each player's baseline)."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT h.player_id, p.web_name, h.value_tenths AS new_value, h.valid_from, "
        "(SELECT value_tenths FROM player_price_history h2 "
        " WHERE h2.player_id = h.player_id AND h2.valid_until = h.valid_from) AS old_value "
        "FROM player_price_history h JOIN players p ON p.id = h.player_id "
        "WHERE EXISTS (SELECT 1 FROM player_price_history h3 "
        "              WHERE h3.player_id = h.player_id AND h3.valid_until = h.valid_from) "
        "ORDER BY h.valid_from DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    if not rows:
        click.echo("no price changes recorded yet")
        return
    for r in rows:
        direction = "up" if r["new_value"] > r["old_value"] else "down"
        click.echo(f"{r['valid_from']}  {r['web_name']:<20} £{r['old_value']/10:.1f}m -> £{r['new_value']/10:.1f}m ({direction})")


@cli.command("fixture-watch")
@click.option("--n-gw", default=5, help="window size to scan for blanks/doubles")
def fixture_watch(n_gw: int):
    """Blank/double gameweek detection per team over the next N gameweeks (sections 67-68)."""
    conn = get_connection()
    start = _reference_event(conn)
    for a in detect_blank_double_gws(conn, start, n_gw):
        if a.kind == "blank":
            click.echo(f"GW{a.event}  BLANK   {a.team_short_name}")
        else:
            click.echo(f"GW{a.event}  DOUBLE  {a.team_short_name} ({a.fixture_count} fixtures)")
    conn.close()


@cli.command()
def backup():
    """Snapshot the DB via sqlite3's backup API. Keeps a rolling set of at most
    5 backups - not hundreds of local copies (section 112)."""
    path = create_backup()
    result = verify_backup(path)
    click.echo(f"backup created: {path.name}")
    click.echo(f"verify: {'OK' if result.ok else 'FAILED'} - {result.detail}")


@cli.command("daily-maintenance")
def daily_maintenance_cmd():
    """Backup, thin old rows, reclaim space. Started once a day by run-scheduled."""
    from fpl_agent.monitoring.cleanup import daily_maintenance

    conn = get_connection()
    try:
        click.echo(daily_maintenance(conn))
    finally:
        conn.close()
        (DATA_DIR / "daily_maintenance.started").unlink(missing_ok=True)


@cli.command("backups")
def list_backups_cmd():
    """List available backups."""
    paths = list_backups()
    if not paths:
        click.echo("no backups yet - run `fpl backup`")
        return
    for p in paths:
        size_mb = p.stat().st_size / (1024 * 1024)
        click.echo(f"{p.name}  {size_mb:.2f}MB")


@cli.command("verify-backup")
@click.argument("name")
def verify_backup_cmd(name: str):
    """Check a backup's integrity (PRAGMA integrity_check + migration count)."""
    result = verify_backup(BACKUP_DIR / name)
    click.echo(f"{'OK' if result.ok else 'FAILED'} - {result.detail}")
    if not result.ok:
        raise SystemExit(1)


@cli.command()
@click.argument("name")
@click.option("--yes", is_flag=True, help="required to actually perform the restore")
def restore(name: str, yes: bool):
    """Overwrite the live DB with a backup. Destructive - takes a safety backup of
    the pre-restore state first, but still requires --yes to actually run."""
    path = BACKUP_DIR / name
    if not yes:
        result = verify_backup(path)
        click.echo(f"would restore from {name} (verify: {'OK' if result.ok else 'FAILED'} - {result.detail})")
        click.echo("re-run with --yes to actually perform the restore")
        return

    safety_backup = restore_backup(path)
    click.echo(f"restored from {name}")
    click.echo(f"pre-restore state saved as {safety_backup.name}")


@cli.command()
def cleanup():
    """Prune expired raw payloads, clear temp files, reclaim DB free space (VACUUM).
    Never touches players/decisions/rules/user state (sections 15/111)."""
    conn = get_connection()
    report = run_cleanup(conn)
    conn.close()
    click.echo(f"raw files pruned:  {report.raw_files_pruned}")
    click.echo(f"temp files cleared: {report.temp_files_cleared}")
    click.echo(f"news items pruned: {report.news_items_pruned}")
    click.echo(f"DB space reclaimed: {report.vacuum_freed_mb}MB")


@cli.command()
@click.option("--limit", default=20, help="max decisions to show")
@click.option("--type", "decision_type", default=None, help="filter by decision_type: squad/captain/transfer/chip/transfer_search")
def decisions(limit: int, decision_type: str | None):
    """List the decision journal (section 71) - every recommendation ever generated."""
    conn = get_connection()
    all_decisions = list_decisions(conn, limit=limit * 3 if decision_type else limit)
    conn.close()
    if decision_type:
        all_decisions = [d for d in all_decisions if d.decision_type == decision_type][:limit]
    if not all_decisions:
        click.echo("no decisions recorded yet")
        return
    for d in all_decisions:
        click.echo(f"#{d.id:<4} {d.created_at}  {d.decision_type:<16} {d.summary}")


@cli.command("decision-changes")
def decision_changes_cmd():
    """Real "why did the recommendation change" explanation (2026-08-28,
    direct user P4 ask) - diffs the two most recent real `strategic_plan`
    decisions' own CURRENT RECOMMENDED ACTION label and, when it changed,
    attributes it to the real triggering `change_events` row (the same
    change log the dashboard's own staleness banner already reads). Never
    re-derives a decision, only explains a real change that already
    happened."""
    from fpl_agent.models.decision_change import latest_recommendation_change
    from fpl_agent.optimization.locked_squad import get_locked_squad

    conn = get_connection()
    try:
        locked = get_locked_squad(conn)
        squad_ids = set(locked.squad_ids) if locked is not None else None
        change = latest_recommendation_change(conn, squad_ids)
    finally:
        conn.close()

    if change is None:
        click.echo("no real recommendation change to explain (fewer than two strategic-plan runs logged, or unchanged)")
        return
    click.echo(f"OLD      {change.old_verdict}: {change.old_label}")
    click.echo(f"NEW      {change.new_verdict}: {change.new_label}")
    click.echo(f"TRIGGER  {change.trigger or 'no single HIGH-severity event recorded'}")
    click.echo(f"IMPACT   {'+' if change.impact is not None and change.impact >= 0 else ''}{change.impact} pts (full-horizon path total)" if change.impact is not None else "IMPACT   unknown (one of the two path totals wasn't recorded)")
    click.echo(f"TIME     {change.changed_at}")
    click.echo(f"WHY      {change.explanation}")


@cli.command("points-changes")
@click.option("--event", type=int, default=None, help="defaults to the latest finished gameweek")
def points_changes_cmd(event: int | None):
    """Post-match Bonus/DefCon revisions (fpl.page-parity item) - real
    snapshot diff, never in-play bonus churn. See models/points_changes.py."""
    from fpl_agent.models.points_changes import detect_points_revisions

    conn = get_connection()
    try:
        revisions = detect_points_revisions(conn, event=event)
    finally:
        conn.close()

    if not revisions:
        click.echo("no real post-match revisions observed")
        return
    for r in revisions:
        impact = r.new_points - r.old_points
        click.echo(
            f"{r.category.upper():<7} {r.web_name:<20} {r.team_short:<4} {r.old_value} -> {r.new_value}"
            f"  ({'+' if impact >= 0 else ''}{impact} pts, {r.detected_gap_hours}h apart)"
        )


@cli.command()
@click.argument("decision_id", type=int)
def why(decision_id: int):
    """Section 72 decision trace, as far as stored data allows: Decision + Evidence
    + confidence. Full Alternatives/Risks/Trigger synthesis needs the transfer-analyst
    or decision-auditor subagent - this command surfaces facts, not fresh reasoning."""
    conn = get_connection()
    d = get_decision(conn, decision_id)
    conn.close()
    if d is None:
        click.echo(f"no decision #{decision_id}", err=True)
        raise SystemExit(1)

    click.echo(f"Decision   #{d.id} ({d.decision_type}) - {d.created_at}")
    click.echo(f"Summary    {d.summary}")
    click.echo(f"Model      {d.model_version or 'n/a'}")
    click.echo(f"Confidence {d.confidence or 'n/a'}")
    click.echo("Evidence:")
    for key, value in d.detail.items():
        click.echo(f"  {key}: {value}")
    click.echo()
    click.echo("(Alternatives/Risks/Trigger not stored - ask the transfer-analyst or")
    click.echo(" decision-auditor subagent for a full section-72 trace on this decision.)")


@cli.command("final-check")
@click.option("--squad", required=True, help="comma-separated player ids")
@click.option("--bank", default=0.0, help="bank in £m")
@click.option("--free-transfers", default=1, type=int)
@click.option("--sync/--no-sync", default=True, help="refresh data before checking (default: yes)")
def final_check(squad: str, bank: float, free_transfers: int, sync: bool):
    """Section 91's deadline-critical workflow: sync, injuries, changes, captain,
    transfers, chips - all against one squad, in one FINAL VERDICT."""
    if sync:
        try:
            run_sync()
        except (SourceFetchError, ValidationError) as e:
            click.echo(f"sync failed: {e}", err=True)
            raise SystemExit(1) from e

    squad_ids = _parse_squad_option(squad)
    conn = get_connection()

    pool = build_player_pool(conn, n_gw=1)
    squad_candidates = [c for c in pool if c.player_id in squad_ids]
    xi = pick_starting_xi(conn, squad_candidates) if squad_candidates else None

    squad_availability = [a for a in list_availability(conn, unavailable_only=True) if a.player_id in squad_ids]

    recent_changes = conn.execute(
        "SELECT event_type, entity, entity_id, old_value, new_value, detected_at, severity "
        "FROM change_events WHERE entity='player' AND entity_id IN ({}) "
        "ORDER BY detected_at DESC LIMIT 10".format(",".join("?" * len(squad_ids))),
        squad_ids,
    ).fetchall()

    cap_report = captaincy_report(conn, squad_ids)
    transfer_rec = recommend_transfer(conn, squad_ids, bank_tenths=round(bank * 10), free_transfers=free_transfers, n_gw=3)
    chip_windows = eligible_chips(conn)
    eligible_now = [w for w in chip_windows if w.eligible_now]
    bb_value = bench_boost_value(conn, squad_ids) if squad_ids else 0.0

    confidences = [c.confidence for c in squad_candidates]
    overall_confidence = "LOW" if "LOW" in confidences else ("MEDIUM" if "MEDIUM" in confidences else "HIGH")

    sources = get_source_health(conn)
    data_status = "OK" if all(s.failure_count == 0 for s in sources) else "DEGRADED"

    detail = {
        "squad_ids": squad_ids, "transfer_action": transfer_rec.action,
        "captain": cap_report.best.web_name if cap_report.best else None,
        "vice": cap_report.second.web_name if cap_report.second else None,
        "availability_flags": [a.web_name for a in squad_availability],
        "changes_count": len(recent_changes),
    }
    decision_id = log_decision(
        conn, "final_check", f"final check: {len(squad_ids)}-player squad, transfer={transfer_rec.action}",
        detail, confidence=overall_confidence,
    )
    conn.close()

    if squad_availability or recent_changes:
        click.echo("SQUAD-RELEVANT CHANGES (review before trusting the verdict below):")
        for a in squad_availability:
            click.echo(f"  - {a.web_name}: {a.classification} - {a.news or 'no detail'}")
        for r in recent_changes:
            click.echo(f"  - {r['detected_at']} {r['severity']} {r['event_type']} player#{r['entity_id']}: {r['old_value']} -> {r['new_value']}")
        click.echo()

    click.echo("FINAL VERDICT")
    click.echo()
    click.echo(f"Transfer:      {transfer_rec.action} - {transfer_rec.reason}")
    click.echo(f"Captain:       {cap_report.best.web_name if cap_report.best else 'n/a'}")
    click.echo(f"Vice:          {cap_report.second.web_name if cap_report.second else 'n/a'}")
    if xi:
        click.echo(f"Starting XI:   {', '.join(c.web_name for c in xi.starting)}")
        click.echo(f"Bench:         {', '.join(c.web_name for c in xi.bench)}")
    else:
        click.echo("Starting XI:   could not be determined (squad ids not found in current pool)")
    click.echo(f"Chip:          {', '.join(w.name for w in eligible_now) or 'none eligible'} "
               f"(bench boost value if used: {bb_value} xP)")
    click.echo(f"Confidence:    {overall_confidence}")
    click.echo(f"Data status:   {data_status}")
    click.echo(f"decision_id={decision_id}")


@cli.command("rate-team")
@click.option("--squad", required=True, help="comma-separated player ids (any 15, not necessarily one this project built)")
@click.option("--sync/--no-sync", default=True, help="refresh data before rating (default: yes)")
def rate_team_cmd(squad: str, sync: bool):
    """Rate My Team (section-adjacent, competitor-scope closure): score an
    EXISTING squad - your own real team, or one drafted anywhere else - the
    same way FPL Copilot/Fantasy Football Hub's "Rate My Team" tools do.
    efficiency_percent is real, not fabricated: this squad's GW1 xP as a
    percentage of the best achievable squad's xP under the same budget."""
    if sync:
        try:
            run_sync()
        except (SourceFetchError, ValidationError) as e:
            click.echo(f"sync failed: {e}", err=True)
            raise SystemExit(1) from e

    squad_ids = _parse_squad_option(squad)
    conn = get_connection()
    rating = rate_team(conn, squad_ids)

    if rating.duplicate_ids:
        click.echo(f"WARNING: duplicate id(s) in squad, a real squad can't own the same player twice - deduplicated: {rating.duplicate_ids}", err=True)
    if rating.invalid_ids:
        click.echo(f"WARNING: {len(rating.invalid_ids)} id(s) not found in the current player pool: {rating.invalid_ids}", err=True)
    if rating.rule_violations:
        click.echo("WARNING: this squad does not satisfy real FPL squad-construction rules:", err=True)
        for v in rating.rule_violations:
            click.echo(f"  - {v}", err=True)

    detail = {
        "squad_ids": rating.squad_ids, "gw1_xp": rating.gw1_xp, "optimal_gw1_xp": rating.optimal_gw1_xp,
        "efficiency_percent": rating.efficiency_percent, "template_count": rating.template_count,
        "differential_ids": rating.differential_ids, "trap_ids": rating.trap_ids,
        "rule_violations": rating.rule_violations,
    }
    decision_id = log_decision(
        conn, "rate_team", f"rate team: {rating.gw1_xp} xP, {rating.efficiency_percent}% of optimal",
        detail, model_version=MODEL_VERSION, confidence=rating.captain.confidence if rating.captain else None,
    )
    conn.close()

    click.echo(f"decision_id={decision_id}")
    click.echo()
    if rating.xi.starting:
        click.echo(f"{'Pos':<4} {'Player':<20} {'Price':>7} {'xP':>6}  Risk")
        for c in rating.xi.starting:
            tag = " (C)" if rating.captain and c.player_id == rating.captain.player_id else \
                  " (VC)" if rating.vice and c.player_id == rating.vice.player_id else ""
            click.echo(f"{c.position:<4} {c.web_name:<20} £{c.price_tenths/10:>5.1f}m {c.median:>6.2f}  {c.confidence}{tag}")
        click.echo("-- bench --")
        for c in rating.xi.bench:
            click.echo(f"{c.position:<4} {c.web_name:<20} £{c.price_tenths/10:>5.1f}m {c.median:>6.2f}  {c.confidence}")
    click.echo()
    click.echo(f"Cost / Bank:          £{rating.total_cost_tenths/10:.1f}m / £{rating.bank_tenths/10:.1f}m")
    click.echo(f"GW1 expected points:  {rating.gw1_xp}")
    click.echo(f"First 5-GW xP (XI):   {rating.five_gw_xp}")
    click.echo(f"Best possible (same budget): {rating.optimal_gw1_xp} xP")
    click.echo(f"Efficiency:           {rating.efficiency_percent}% of the best achievable squad this GW")
    click.echo(f"Captain:              {rating.captain.web_name if rating.captain else 'n/a'}")
    click.echo(f"Vice:                 {rating.vice.web_name if rating.vice else 'n/a'}")
    click.echo(f"Template picks:       {rating.template_count}/15")
    click.echo(f"Real differentials:   {rating.differential_ids or 'none flagged'}")
    click.echo(f"Trap risks:           {rating.trap_ids or 'none flagged'}")
    click.echo(f"Breakout picks owned: {rating.breakout_ids or 'none'}")
    click.echo("Availability risks:" if rating.risks else "Availability risks: none flagged")
    for r in rating.risks:
        click.echo(f"  - {r}")


@cli.command("my-team")
@click.option("--entry-id", default=None, type=int, help="real FPL entry id (saved for future runs)")
@click.option("--event", default=None, type=int, help="gameweek to fetch picks for (default: latest locked)")
@click.option("--force", is_flag=True, help="re-fetch picks even if already synced for this event")
def my_team_cmd(entry_id: int | None, event: int | None, force: bool):
    """Sync and show your REAL FPL team - entry info, real past-season rank
    history, and (once a gameweek has locked) your real squad, rated the same
    way `fpl rate-team` rates any squad. Public FPL API, no login needed."""
    conn = get_connection()
    resolved_id = entry_id if entry_id is not None else get_my_team_entry_id(conn)
    if resolved_id is None:
        click.echo("no entry id saved yet - pass --entry-id <your real FPL team id> once", err=True)
        conn.close()
        raise SystemExit(1)
    if entry_id is not None:
        set_my_team_entry_id(conn, entry_id)

    try:
        result = sync_my_team(conn, resolved_id, event=event, force=force)
    except SourceFetchError as e:
        click.echo(f"my-team failed: {e}", err=True)
        conn.close()
        raise SystemExit(1) from e

    click.echo(f"entry_id       {resolved_id}")
    click.echo(f"manager        {result['manager_name']}")
    if result["history_error"]:
        click.echo(f"WARNING: season history fetch failed: {result['history_error']}", err=True)

    for row in conn.execute(
        "SELECT season_name, total_points, rank, rank_percentage FROM my_team_season_history "
        "WHERE entry_id=? ORDER BY season_name", (resolved_id,),
    ).fetchall():
        click.echo(f"  {row['season_name']}: {row['total_points']} pts, rank {row['rank']:,} (top {row['rank_percentage']}%)")

    picks = result["picks"]
    if not picks["fetched"]:
        click.echo(f"real squad: not available yet - {picks['reason']}")
        conn.close()
        return

    click.echo(f"\nreal squad, GW{picks['event']} ({picks['picks_count']} players):")
    latest = get_latest_squad(conn, resolved_id)
    if latest is None:
        conn.close()
        return
    real_event, real_ids = latest
    rating = rate_team(conn, real_ids)
    conn.close()

    if rating.xi.starting:
        click.echo(f"{'Pos':<4} {'Player':<20} {'Price':>7} {'xP':>6}  Risk")
        for c in rating.xi.starting:
            tag = " (C)" if rating.captain and c.player_id == rating.captain.player_id else \
                  " (VC)" if rating.vice and c.player_id == rating.vice.player_id else ""
            click.echo(f"{c.position:<4} {c.web_name:<20} £{c.price_tenths/10:>5.1f}m {c.median:>6.2f}  {c.confidence}{tag}")
        click.echo("-- bench --")
        for c in rating.xi.bench:
            click.echo(f"{c.position:<4} {c.web_name:<20} £{c.price_tenths/10:>5.1f}m {c.median:>6.2f}  {c.confidence}")
    click.echo()
    click.echo(f"GW{real_event} expected points:  {rating.gw1_xp}")
    click.echo(f"Best possible (same budget): {rating.optimal_gw1_xp} xP")
    click.echo(f"Efficiency:                  {rating.efficiency_percent}% of the best achievable squad this GW")
    if rating.rule_violations:
        click.echo("WARNING: real squad does not satisfy real FPL rules (mid-GW transfer state?):", err=True)
        for v in rating.rule_violations:
            click.echo(f"  - {v}", err=True)


if __name__ == "__main__":
    cli()
