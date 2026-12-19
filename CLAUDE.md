# FPL Agent

Persistent, resource-bounded FPL 2026/27 personal decision-support system. Full original spec: `../FPL 2026-27 — Claude Code Ultimate Autonomous FPL System — Optimized Master Bootstrap Prompt.md` (parent dir) — do not copy that spec's content back into this file.

## Repository

Real GitHub remote (added 2026-09-08, direct user request — lets external tools like ChatGPT inspect the actual implementation without needing a localhost tunnel, which proved unreliable): **https://github.com/BioHazard2330/FPL** (public — `.gitignore` already excludes `data/*.db`/`.env`/crests/logs, confirmed safe before the first push). Origin already configured (`git remote -v`); `git push` uses the OS's own Git Credential Manager (a real browser OAuth popup on first use per session, never a token handled by Claude).

**Documentation map.** Four live documents, everything else is history. This
file used to be ~6300 lines of session narrative (2026-08-27 cleanup) and had
drifted back to 431 lines, half of them a backlog of finished work
(2026-09-10 cleanup). History is always *moved*, never deleted.

- **This file** — operating manual: constraints, architecture, conventions, commands, and blockers that are still live.
- `DESIGN.md` — the authority for the React frontend. Palette, type registers, the football language, motion, charts, tables, screen identities, honesty rules. Read before any visual change.
- `PRODUCT.md` — what the product is for and who uses it.
- `docs/PROJECT_STATE.md` — current capabilities, known gaps, production state, next recommended work, verification procedure. Read this first when resuming work.
- `docs/history/` — everything finished: dated session narrative, resolved blockers, superseded research and plans. Reference when you need the *why* behind a past decision; never required to understand the current state.
- `docs/UI_REDESIGN_DECISIONS.md` — the running frontend decision log (why each redesign stage did what it did).

## Mission

Take the user from preseason → GW1 → GW38 → season audit, answering one question well: **what should I do now, and why**. Recommend only; never auto-submit transfers/captain/chips.

## Non-negotiable constraints

- **No fabrication.** Never invent prices, injuries, transfers, fixtures, lineups, rules, stats, deadlines, confidence, or a "live" data point that isn't real. If unverifiable: say so. A degraded/absent signal is reported as absent, never approximated into something that reads as more certain than it is (see the live-rank precision handling below for the canonical example).
- **Recommend, never act.** No auto-submission of transfers/captain/chips anywhere in this system.
- **One authoritative recommendation.** Every dashboard panel must agree with `optimization.decision_analysis` (`analyze_transfer_decision`/`analyze_captain_decision`). No panel computes a second, independently-reasoned recommendation that could contradict it — panels that show a *different* question (e.g. "what if I rebuilt from scratch") must label it as such, not as an alternative recommendation.
- **Free resources only.** No paid APIs/services for new data connectors.
- **No subagent/Agent-tool dispatch for this project.** Standing user instruction: do implementation, investigation, and fixes directly with Read/Edit/Bash/Grep in the main thread, even for large multi-file work. This is a durable rule, not a one-off. **Also applies to any installed skill's own suggestion to delegate.** `critique` (installed 2026-09-03, see Skills section below) explicitly suggests spawning a sub-agent per assessment — its own text names a fallback ("If sub-agents are not available in the current environment, complete each assessment sequentially") — always take that fallback here, never the sub-agent path, regardless of what the skill's own instructions say.
- **Autonomous authorization.** Proceed through a pillar/plan/audit's full cycle without stopping for confirmation at each step; report at natural completion points. Still applies the project's own review discipline (tests, live verification) as the substitute for a human checkpoint.
- **Standing rule: commit and push real, meaningful work to GitHub** (2026-09-08, direct user request — "this should be a standing rule"). After a real, coherent unit of work lands (not every intermediate edit) — tests green, build clean, live-verified where applicable — `git add`/`commit`/`push` to the real remote (see Repository above) without waiting to be asked each time. Keeps the repo genuinely inspectable by external tools (ChatGPT reading the real component tree/payload shapes) rather than stale. Same discipline as everywhere else in this file: never push something that hasn't actually been verified, never bundle unrelated junk (scratch/profiling files) into the commit.

## Skills / tooling ecosystem (installed 2026-09-03)

Project-local skills live in `.claude/skills/`. Alongside the pre-existing
domain skills (`squad-optimizer`, `transfer-optimizer`, `captaincy-analysis`,
`chip-optimizer`, `match-intelligence-analysis`, `player-analysis`,
`fpl-scan`, `full-audit`, `final-check`, `data-health`, `storage-health`,
`fixture-watch`, `injury-monitor`, `new-player-monitor`, `preseason-monitor`,
`price-monitor`, `team-news-monitor`), four categories were added:

- **Frontend/product design**: `impeccable` (vendored from tyfarrago-hub/taste,
  Apache 2.0, itself based on Anthropic's official `frontend-design` — also
  installed standalone) plus its named sub-skills `critique`/`audit`/`bolder`/
  `colorize`/`clarify`/`harden`/`optimize`/`polish`/`distill`/`adapt`.
  **One-time setup not yet done**: these gate on a real `PRODUCT.md` (and
  optionally `DESIGN.md`) at the project root — run `/impeccable teach`
  (a real, confirmed interview, never auto-inferred) before first real use.
  Requires `npx` (Node 22 confirmed present) to fetch the `impeccable` CLI on
  first invocation.
- **Visual QA**: `frontend-visual-qa` (vendored from daymade/claude-code-skills,
  MIT). Real evidence-tier discipline (A = live browser/CDP — this project's
  own `mcp__Claude_Browser__*` tools satisfy this tier directly, already the
  primary verification method used all session; B = DevTools/E2E; C = its own
  bundled Playwright sweep, `scripts/visual_layout_audit.mjs`; D = source/DOM
  reasoning only, never sufficient alone). Level C needs a `playwright`/
  `playwright-core`/`@playwright/test` package resolvable from the project or
  the skill's own directory — **not installed** (this project has no
  `package.json`; do not add one just to unlock Level C without asking, per
  the skill's own explicit "do not mutate the audited project" caution).
  Levels A/B/D work today with zero setup.
- **Architecture review**: `software-architecture` (vendored from
  keez97/claude-architecture-skills). General, substantive, cross-language —
  matches this project's own "a working monolith beats a broken refactor"
  ethos. (`python-architecture-review` from the same repo was deliberately
  *not* installed — it's FastAPI/async-web-specific, a real mismatch for this
  project's sync SQLite/CLI architecture.)
- **Football intelligence** (project-local, custom-written, no external skill
  met the bar): `fpl-football-intelligence` — the AI-filler-language rule
  (never "genuine"/"real"/"sustained"/"trusted" as unsupported intensifiers;
  concrete numbers only) and the EVENT→EVIDENCE→FPL-EFFECT structure, tied to
  this project's own real detector modules (`role_signal_detectors.py`,
  `statistical_evidence.py`, `football_signal.py`). Read this before touching
  any football-evidence copy anywhere in the dashboard.
- **Chart/visualization discipline** (project-local, custom-written):
  `fpl-visualization` — the real chart-type↔analytical-question mapping tied
  to this project's own ApexCharts infra (`live_charts.py`, `match_centre.py`,
  `assemble.py`'s `window.fplInitCharts`), plus the real color-role table
  (`--accent`/`#04f5ff`/`#9d5cff`/`#f0c419`/`#ff5c5c`/`#ff2882`).

**Deliberately not installed**: a generic "senior-data-scientist" skill —
every candidate checked (davila7/claude-code-templates,
borghei/Claude-Skills, VoltAgent/awesome-claude-code-subagents) was templated
buzzword filler with zero real content on leakage/calibration/walk-forward
validation/distribution-shift — exactly the "generic data scientist skill"
this project was told to avoid. No project-local replacement was written
either (only football/visualization were in scope for that fallback) —
**recommended next step, not yet done**: a `fpl-model-validation` skill
mirroring `fpl-football-intelligence`'s structure, grounded in this project's
own real validation modules (`models/decision_calibration.py`,
`models/projection_confidence.py`, `backtesting/harness.py`,
`models/robustness.py`, `models/value_of_information.py`). `qa-expert`
(daymade) was also skipped — team-process/QA-handoff scaffolding, a mismatch
for a solo project that already has 1523 real pytest tests and its own
conventions. `webapp-testing` (Anthropic, Python+Playwright) was skipped as
redundant with `frontend-visual-qa`'s own bundled Playwright sweep.

## Architecture

```
CLI (fpl ...) / Claude Skills
  -> Ingestion (Tier 1 official FPL API; Tier 2-4 news/lineups/odds connectors)
  -> Models (team strength, xP, minutes, qualitative evidence, confidence)
  -> Optimizers (squad, transfer, captaincy, chip, strategic path search)
  -> Decision layer (optimization/decision_analysis.py, decision_engine.py) <- single source of truth
  -> SQLite (data/fpl.db) + scheduler + change detection + alerts
  -> Dashboard (monitoring/dashboard.py) — reads the decision layer, never recomputes its own verdict
```

Claude is the reasoning/orchestration layer for qualitative work (match analysis, ambiguous judgment calls) — not the database, not the permanent poller. Deterministic work (arithmetic, sorting, filtering, DB, scoring) is plain Python; three layers, never mixed: FACTS (DB) / DERIVED (code-calculated) / REASONING (Claude-generated).

### Critical modules

The full module map (every feature, its module, its numbers) is in `docs/architecture/MODULES.md`. Start with: `optimization/week_plan.py` (the decision of record), `optimization/milp_planner.py`, `models/expected_points.py`, `optimization/locked_squad.py`, `models/free_transfers.py`, `live/sse_server.py`, `cli/main.py` (`run-scheduled`). Paths are under `src/fpl_agent/`.

## Conventions

- Python 3.12, src-layout: package is `fpl_agent` under `src/`.
- Migrations: numbered `.sql` files in `migrations/`, applied in order, tracked in `schema_migrations`. Never edit an applied migration — add a new one.
- Never label data "live" outside its configured freshness window (`config/freshness.yaml`).
- Source conflicts: never overwrite, store both observations with source/timestamp/confidence. Precedence: official > direct manager/club > strong reporter > weaker reporting > community.

## Resource limits

- App data target <250MB, hard max <500MB (`config/storage.yaml`). Logs <25MB rotating. Cache target <100MB/max 200MB with TTL+eviction. Raw source payloads retained 24-72h then discarded after normalizing.

## Security

- No secrets committed. `.env` for tokens (`ODDS_API_KEY`, real and live; `API_FOOTBALL_KEY`, real but not wired into any live sync - see known-blockers entry). FPL account login is optional; the system works without it (no write-back to any account, ever).

## Decision-engine rules

- **Every plan solve prices sales at FPL's own sale price (fixed 2026-11-20, user: "even with this I'm £0.1m short").** The MILP took `sell_prices_tenths` but no caller passed it, so sales were priced at today's price and the plan only warned that "sales may raise up to £0.2m less"; the GW11 plan's four moves were £0.1m short in FPL (Konsa sells for £4.7m, bought £4.5m and now £4.9m). `week_plan.squad_sell_prices` (current price less the half of a rise FPL keeps) now goes into the plan, the move check, My view, Get me X and chip drafts. The rebuilt GW11 plan is two moves with £0.4m left.
- **The week plan is the decision of record for transfers (2026-10-16).** `optimization/week_plan.py` plans the transfers as a set with the exact MILP; the single-swap `analyze_transfer_decision` and the beam-search `strategic_plan` cannot express more than one transfer a gameweek and remain only as a labelled cross-check and for the legacy fallback. Any new surface that shows a transfer recommendation reads the stored `week_plan`, never a second derivation. The 1.5-point bar per move is a judgement, not a fitted value; change it in one place (`MIN_MOVE_GAIN`) and say so. Moves are added one at a time, but when the next move fails the bar alone, up to two more are tried as a set and kept together if the set clears the bar for every move in it (`select_moves`, `JOINT_LOOKAHEAD`, 2026-10-28): a sale that only pays by funding the next purchase was invisible to the one-at-a-time rule. A joint set is reported in the plan's notes with what the first move adds alone. A plan rebuilt for the same gameweek keeps its standing call: the previous plan's open moves get `STANDING_BONUS` (half the bar) off each side of the swap in the objective, so a different move must beat a standing one by the bar to replace it (each move still clears the bar on pure expected points); the plan records what changed since the last build and why (`changes`: moves dropped/added with both players' horizon projections before and after from the stored `xp_index`, news logged since, results in, model revision; `week_plan.plan_changes`, Command's "Since the last plan"). Measured churn that prompted it: the GW9 recommendation changed six times in a week. Every road-ahead move after this week carries `why_later` (`week_plan._why_later`): what it adds this gameweek and in its own gameweek (players' points in that gameweek alone) and how far short the bank is to make it now on its own at strict sale prices - the reasons the solver waits, shown under each move on Beyond this week.
- `analyze_transfer_decision`/`analyze_captain_decision` are the real ground truth for the legacy decision stack. Any other code path that wants "should I transfer/who should captain" either calls these directly or is passed their already-computed result (`ta`/`ca`) — never re-derives its own competing scan. (`evaluate_locked_squad` takes optional `ta=`/`ca=` for exactly this reason — see Part 25 perf note below.)
- A candidate clearing the EV materiality bar is not the same claim as "well-evidenced enough to act on" — `evidence_confidence` (LOW/VERY_LOW on either side of a swap) downgrades an otherwise-actionable verdict to `REVIEW`, never silently overridden.
- Hit cost must reflect the real free-transfer count (`locked.free_transfers`, from `models/free_transfers.py`) whenever it's known; the historical "assume a free transfer" fallback is only used when genuinely undeterminable (never for a squad with real synced history).
- Robustness (Monte Carlo stability) and evidence confidence (is the data trustworthy) are separate axes — report both, never collapse into one number.
- Model/football/market/user-view disagreement is surfaced (`decision_fusion.py`), never hard-coded toward a specific player or outcome — the rule engine decides based on evidence tiers (persistent trend vs single-match signal), not on which player is involved.

## Dashboard development rules

**`DESIGN.md` is the authority for the React frontend (`frontend/`)** (rewritten 2026-09-09). Read it before any visual change. It carries the palette, the four type registers (including the one real job monospace has), the flat/no-shadow elevation model, the football language (pitch geometry, formation rule, fixture chips, opposed bars, shot map), the three-motion system, the chart contract (`lib/chartTheme.ts`), table and loading/error/empty rules, the seven screen identities, and a set of honesty rules that outrank aesthetics. Where that document and the code disagree, the code is the bug. The rules below remain in force and are the decision-layer half of the same contract.

- Deploy the frontend with `scripts/deploy_frontend.ps1` (build, copy into `data/`, prune hashed bundles older than a day; 2,097 stale files had piled up). Live data on the client comes from one shared stream (`frontend/src/lib/liveStore.ts` on `/events`, slow poll as fallback); never add another poll of `/live_snapshot.json`. Polling panels (`useFetch` with `pollMs`) refetch on stream change events and skip polls while the tab is hidden. The live server listens on 127.0.0.1 and ::1 (by name, `localhost` cost 2s a request on IPv4 alone) with a listen backlog of 256 (the default 5 dropped the stylesheet on cold loads).
- Organize around the decision workflow (what should I do → why → alternatives → what happens if I wait → what does my squad become → football evidence → confidence), never around one panel per dataset.
- No panel may show a recommendation that could contradict the Primary Decision panel. A different *question* (e.g. Optimizer Delta's from-scratch rebuild) is fine — but it must be visually secondary (collapsed/"Advanced") and explicitly labeled as answering something else.
- Visual hierarchy comes from scale/spacing/typography/position, not borders/glows/pills on every element.
- **Never guess a screenshot is fine from DOM text alone for a visual-design pass** — serve `data/dashboard.html` over a real localhost HTTP server (not `file://`, which renders as a static, non-interactive, non-compositing snapshot in this environment's browser tool) and take real screenshots at the required widths before declaring a visual pass done.
- Terminology is strict: ACTUAL vs LIVE vs NEXT-GW xP vs MULTI-GW PATH TOTAL vs DELTA VS ROLL — never call a full path total "Net EV", never call a stale number "live", never call an overlay "jointly optimized" if it isn't, never call an uncalibrated heuristic "calibrated".
- Cheap dashboard refresh vs expensive strategic recomputation are different operations. `fpl strategic-plan`'s beam search (~1 minute) plus its `--current-action` starting-action comparison (default on, real extra cost — one continuation search per meaningful starting action, roughly 2-10+ minutes depending on horizon/beam-width) run on `fpl strategic-plan` invocation only (manual, or wired into a real materiality trigger) — it is read from the decision journal on every dashboard regen, never re-run live. `analyze_transfer_decision`/`analyze_captain_decision` DO run live every regen (real, current data) but must never re-scan the same candidate pool more than once per regen — see `evaluate_locked_squad(ta=, ca=)`.
- **Desktop-first, permanently — not just a Phase 6 preference.** Design and verify at 1440px primary, 1080px secondary. Do not spend engineering effort on mobile-specific layout, and do not run mobile-viewport visual QA (`resize_window` preset "mobile" or width <768) unless the user explicitly asks — a real, repeated standing instruction (Phase 6 master brief: "again no more mobile shit"; repeated again 2026-09-03). A page merely "must remain usable" at narrow widths, never optimized for them.

## Data-source rules

- Tier 1 = official FPL API (no key). Tier 2-4 = journalism/lineups/odds connectors, real but lower-precedence and never trusted alone for a status change.
- A new external connector needs one real live-verification run (not just mocked tests) before being trusted — this project's own repeated lesson (Understat scraper break, live-odds bookmaker-index bug, FotMob name-matching) is that mocked payloads pass while the real integration silently no-ops.
- **While FotMob refuses (since 2026-12-02) match data comes from BSD** (`providers/bsd.py`, free token `BSD_API_KEY` in `.env`, 7,500 requests a day, a 400 reserve hands over to the Premier League's feed then ESPN; `stand_in_providers`): every shot with position, xG and xGOT (converted to FotMob's metres), player ratings and xG/xA, line-ups with the injured and suspended, incidents, team stats with distance and sprints, momentum, and the role engine's per-player record (`bsd.store_role_details`). Referee figures come from football-data.co.uk (`ingestion/referee_stats.py`). Not in any free feed: per-player running data.
- **Every finished league match is checked against FPL's own score each cycle** (`models/data_truth.py`, 2026-12-19; self-check "Match data agrees with FPL"): goal shots plus FPL's own goals must equal the score. Own goals filed as shots (FotMob and BSD both do it) are dropped, a goal followed within 4 minutes by a VAR event on the same player is marked `Disallowed`, a short shot list is read once more through the stand-ins, and a team sheet stored as official more than 90 minutes before kickoff goes back to predicted. First run: 26 of 150 matches wrong, all 150 right after. BSD's pre-match elevens are `lineup_status: predicted` and are stored as such.
- Team-name/player-name crosswalks go through `market_identity.py`'s shared normalizer — never a second, duplicated alias table per connector.
- **Independent-model benchmarks (Solio Analytics) are a comparison layer, never a projection input.** `solio-sync`/`external_benchmark.py` compare our own `expected_points()`/`decision_analysis` output against Solio's public projections and surface AGREEMENT/MINOR/MATERIAL/MAJOR_OUTLIER divergences with a component-level driver — a divergence is investigated, never auto-applied to correct our own model or auto-flip a decision (see the 2026-08-27 Bruno Fernandes finding below).

## Runtime / automation

Normal operation needs only: laptop on + the Windows Task Scheduler entries running (`FPLAgentSync` every ~15-360min, deadline/live-window-adaptive via `fpl run-scheduled`, `FPLAgentLivePoll` during a live matchday via `fpl live-match-poll`). No manual CLI invocation should be required for sync, dashboard regen, match analysis discovery, chip analysis, rank refresh, OR the multi-GW strategic plan itself — `fpl run-scheduled` chains: sync → odds/xg backfill → predicted-lineup/start-percent change detection → live-odds sync (the-odds-api.com, real global freshness throttle) → news sync → my-team sync → match discovery + analysis-queue enqueue → post-GW pipeline (materiality-gated) → **strategic-plan auto-trigger (materiality-gated, 2026-08-29)** → alert delivery → dashboard regen. The ONE thing that still needs a human-in-the-loop Claude Code session: the actual qualitative match-analysis reasoning step (`fpl match-analyze`, prompted automatically via `.claude/hooks/queue_check.py` on session start) — by design, this project's standing free-resources-only rule means no LLM API call happens from the unattended daemon itself.

**Power gating (2026-10-13, direct user request: the 24/7 Python processes used CPU and RAM while gaming).** Nothing stays resident outside the *active window* = the run-up to a deadline (`window_lead_hours` 24 before it until `post_deadline_grace_hours` 3 after) merged with the gameweek's matches (every fixture from `pre_kickoff_minutes` 60 before kickoff to `post_match_hours` 3 after, fixtures under `matchday_bridge_hours` 36 apart joined, so a Friday-to-Monday gameweek is one stretch; `config/power.yaml`, `scheduler/power_window.py`). The first version (2026-10-13) used the deadline run-up only and closed the window hours into a Saturday that was still being played (user, 2026-10-18: live poll and servers off with matches live); the matches were added the same day. Outside it: one full `run-scheduled` gather per day - the first launch after the machine wakes or logs in - then everything exits; the dashboard server and live poll do not run. Inside it: sync (adaptive cadence), live poll and dashboard server run continuously. Mechanism: all three scheduled tasks now launch through `scripts/gated_launch.vbs <sync|window> <exe> <args>`, which reads `data/power_gate.txt` (written after every cycle) and starts Python only when the window is open or - mode `sync` only - today's daily run is owed; a launch that decides "not now" never starts Python. It fails open (no gate file, or a window that has already passed means run). `run-scheduled --gated` re-checks in Python, throttles in-window cycles to the cadence, and defers the daily run while a Direct3D-fullscreen/presentation app is up (or a fullscreen window with CPU >= 50%) unless the last good run is over 36h old. The dashboard server is on demand outside the window: the **"FPL Dashboard"** desktop shortcut (`scripts/start_dashboard.vbs`, created by `scripts/setup_dashboard_shortcut.ps1`) starts it and opens the browser; it stops its background cache refreshes 20 minutes after the last request/open tab and exits after `idle_exit_minutes` (30) idle (`live-server --always-on` restores the old behaviour). Every `fpl` process runs at below-normal CPU priority (`FPL_NORMAL_PRIORITY=1` opts out) and the detached `strategic-plan` job at idle priority. `maybe_retighten_scheduler` no longer re-registers the sync task while gating is on (the trigger interval is fixed at 15 min; the gate decides). A match the live feed itself reports LIVE or HALFTIME in the last four hours also keeps the window open whatever the stored kickoff times say. Outside the window (midweek, after the last match of a gameweek) nothing tracks live matches; finished matches are caught up by the daily run. The gate file is rewritten at the end of every `run-scheduled` cycle, so a fixture moved by FPL or a postponement is picked up within one cycle (the VBS launcher fails open once the recorded window has passed). Also fixed alongside: `fixtures.finished` stays 0 for days after the whistle, which had pinned the cadence and `current_live_event` at "live" - both now also require not-FULL_TIME and a kickoff within 5 hours. Re-register the tasks after any change to the setup scripts (`setup_scheduler.ps1`, `setup_live_poll_scheduler.ps1`, `setup_live_server_scheduler.ps1`).

**Speed (2026-10-18).** A cold dashboard build fell from about 100 profiled seconds to about 15 and a cold LIVE forecast from 85s to 6s, from three changes: the Dixon-Coles fit is vectorised with an exact gradient (`team_strength_dc._objective_and_gradient`, 5-15s to 0.01s, same optimum to 1e-4, the plain loop kept as `_neg_log_likelihood_reference` and tested against it); the fitted model is cached process-wide per database file, cutoff and fingerprint of the two tables it reads (`expected_points._shared_dc_key`, in-memory test databases bypass it); and per-player rates, minutes and projections are computed once inside `with projection_memo(conn):` (`models/projection_memo.py`, opt-in, opened by `build_dashboard_context`, `build_week_plan`, the previews and live-cone builders, never around code that writes and then projects again). `run-scheduled` and `live-match-poll` no longer rebuild the legacy HTML dashboard each cycle (`legacy_dashboard_html: false` in `config/power.yaml`; the live snapshot is still written; `fpl dashboard` still builds the HTML).

**Week plan (2026-10-16)**: `run-scheduled` starts a detached `fpl week-plan-refresh` (since 2026-11-04; the rebuild had grown to seven of the cycle's ten minutes) whenever the plan is missing, stale, or older than 12h (`optimization/week_plan.py::refresh_week_plan_if_needed`). The decision journal's latest `week_plan` is what COMMAND, PLAN, MY TEAM, LIVE and ADVANCED show, via `/api/weekplan` (reads plain state, never the dashboard context). **Sync now** in the header runs one `fpl run-scheduled` on demand (a cycle this server did not start counts as running through `run_scheduled.lock`, and the open-page sync has a 15-minute cooldown: without them every open page reloaded every few seconds while a cycle ran, 2026-11-04) (`POST /api/refresh` with `X-FPL-Refresh: 1`, `GET /api/refresh-status`; `live/sse_server.py::RefreshJob`), for the stretch outside the pre-deadline window when nothing runs on a schedule. Opening the dashboard outside the window on data more than 6h old starts that same sync by itself (`GET /api/open` with `X-FPL-Refresh: 1`, `sse_server.refresh_if_stale_on_open`, 2026-10-29); the header shows it running and the page reloads when it finishes.

**Optimizer auto-recompute (2026-08-29)**: `cli/main.py::_maybe_trigger_strategic_plan_recompute` fires a real `fpl strategic-plan` as a DETACHED background subprocess (never blocks `run_scheduled`, which Task Scheduler kills at a 10min `ExecutionTimeLimit`) whenever a real HIGH-severity `change_events` row has landed for a squad player since the last cached `strategic_plan` decision, the locked squad's own `squad_ids` no longer match what that decision was computed against (a real transfer/chip made outside the model), or no decision has ever been logged. Reuses `models/decision_freshness.py`'s own materiality bar - the same one the dashboard's RECOMPUTING banner already uses to disclose staleness - so that banner now self-heals within minutes instead of staying stuck until a human runs the CLI by hand. Overlap-guarded via `app_meta['strategic_plan_auto_started_at']` (self-healing after 15min, never a permanent lock).

Check `fpl scheduler-status` / `Get-ScheduledTask` to confirm both tasks are registered; `scripts/setup_scheduler.ps1` / `setup_live_poll_scheduler.ps1` (re-)register them. `FPLAgentLiveServer` (real-time SSE + dashboard serving) is the third real persistent task - `scripts/setup_live_server_scheduler.ps1` registers it.

**Reboot survival (2026-08-29, direct user requirement: "even if i shut down my laptop and the next day i turn it on, everything starts automatically")**: all 3 real scheduled tasks run with `LogonType=Interactive` (never a stored password/S4U - this project's own standing rule never handles credentials), so none of them can start before a human actually logs into Windows - a real, disclosed limit. A confirmed platform gap ruled out the cleaner fix (registering an `AtLogOn` scheduled-task trigger needs Administrator rights even for a task you already own - isolated live via a throwaway test task). The actual fix: `scripts/setup_startup_shortcut.ps1` places a real Windows Shortcut in the user's own Startup folder (`shell:startup`, no admin rights ever needed to write there) pointing at `scripts/startup_trigger_hidden.vbs` → `startup_trigger.ps1`, which fires `Start-ScheduledTask` for all 3 real tasks at every login - a safe no-op for any task already running (`-MultipleInstances IgnoreNew` + the real PID-based singleton lock, `scheduler/process_lock.py`). Verify with `Get-ScheduledTask` (all 3 should show `Running`/`Ready`, never `Disabled`) and confirm the shortcut exists at `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\fpl-agent startup.lnk`.

**Solio Analytics benchmark sync (2026-08-27)**: `ingestion/solio_source.py::sync_solio` is wired into `run_scheduled`, self-throttled to Solio's own stated ~4h cadence via an `app_meta['solio_last_synced_at']` gate (`config/freshness.yaml`'s `solio` key), so most scheduled ticks are a real no-op. Non-fatal on any fetch failure, same posture as every other opt-in source in this cycle.

## Commands (CLI, via `fpl`)

Run `fpl --help` for the full, current, real list (curated groups below — do not let this list drift from `fpl --help`, it is the ground truth):

- **Sync**: `sync`, `sync-history`, `sync-news`, `sync-media`, `sync-live-odds`, `sync-eo`, `sync-predicted-lineups`, `sync-lineup-probability`, `sync-match`, `sync-crests`, `sync-elite-panel`, `solio-sync`, `backfill-odds`, `backfill-xg`, `backfill-cross-league`, `repair-understat-players`, `my-team`.
- **Decision**: `week-plan` (the decision of record), `made-transfer` (a transfer made in FPL before the deadline), `milp-plan`, `transfer-analysis`, `decision-fusion`, `model-benchmark`, `strategic-plan`, `decision-audit`, `season-sim`, `chips`, `captain`, `transfers`, `rate-team`, `build-team`, `build-squad`.
- **Intelligence**: `team-outlook`, `team-news`, `manager-changes`, `manager-intelligence`, `player-intelligence`, `match-report`, `match-analyze`, `match-note`, `analysis-queue`, `calibration-report`, `decision-backtest`, `decision-changes`, `points-changes`, `team-strength-backtest`.
- **Live**: `live-bonus`, `live-rank`, `live-watch`, `live-match-poll`, `post-gw-pipeline`.
- **Ops**: `run-scheduled`, `scheduler-status`, `doctor`, `readiness`, `status`, `source-status`, `storage`, `cleanup`, `backup`/`backups`/`verify-backup`/`restore`, `decisions`, `why`.
- **Dashboard**: `dashboard [--gw-window N] [--must-include ids] [--must-start ids] [--exclude ids]`.

## Tests

```
./.venv/Scripts/python.exe -m pytest tests/ -q
```

Full suite in parallel: `./.venv/Scripts/python.exe -m pytest tests/ -q -n 4` (2,488 tests, 7m18s on 2026-12-19; serial was ~30 minutes). **Never more than `-n 4`**: the laptop has 16GB and 16 workers ran it out of memory and crashed the app. Each test copies one migrated template database (`tests/conftest.py`). Run targeted files first when iterating (`pytest tests/test_decision_analysis.py tests/test_dashboard.py -q`), full suite before declaring anything done. `data/fpl.db` is the real production DB — tests never touch it (each test gets a fresh migrated in-memory-equivalent DB via the `db_conn` fixture); manual CLI runs against `data/fpl.db` are real and persist.

## Measured decisions and live limits

Every tested, adopted or refused modelling idea with its numbers, and the limits that still constrain the output, is in `docs/decisions/MEASURED_DECISIONS.md`. Read it before re-testing an idea (a refused idea needs new evidence) or trusting output in that area. Most load-bearing today: FotMob refuses unsigned calls (BSD stands in); Understat is down (provisional xG from FotMob/PitchAPI); predicted lineups have one source; sampled ownership is a 750-manager sample.

