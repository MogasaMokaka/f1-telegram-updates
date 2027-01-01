# F1 Telegram Updates Bot — Handover Guide

## 1. Architecture & File Map

```text
f1-telegram-updates/
├── .github/
│   ├── dependabot.yml          # Weekly pip & github-actions dependency updates (max 3 PRs)
│   └── workflows/
│       ├── f1_bot.yml          # workflow_dispatch short polling pass (+ skip_posts input) + state.json auto-commit + Pages deploy
│       ├── heartbeat.yml       # second watchdog every 30 min (+ manual dry run): Worker ticking, /health, dispatch
│       └── tests.yml           # CI: ruff, mypy, pytest, node --test "worker/test/*.test.js"
├── assets/tracks/              # Cached dark-mode circuit maps (<circuit_id>.png)
├── bot/
│   ├── main.py                 # CLI entrypoint (--run, --watch, --dry-run, --simulate, --replay, etc.)
│   ├── runner.py               # Core polling pass, source gating, quiet hours, step timings, 90s budget
│   ├── watcher.py              # 60s live session watcher loop + --demo-countdown
│   ├── f1_data.py              # Jolpica Ergast API, sportstimes/f1 calendar fallback, Open-Meteo weather, circuit lap stats
│   ├── amendments.py           # Amended-results detection (post-race penalties / Right of Review) for 7 days after each race
│   ├── fia_documents.py        # fia.com scraper, incident grouping, summons threading, Rich PDF summarizer
│   ├── openf1.py               # OpenF1 REST client (<= 30 req/min rate limiter)
│   ├── openf1_hook.py          # Practice results, session recaps + deleted laps, tyre strategy, testing, chart/map builders
│   ├── charts.py               # Matplotlib 1280x720 dark-mode PNG charts + circuit track maps
│   ├── extras.py               # Polls (12-option max), teammate battles, live channel description, penalty points tracker
│   ├── formatter.py            # Telegram Rich Messages HTML + 34-char mobile <pre> fallback + quiet hours
│   ├── youtube.py              # Official F1 YouTube RSS fetcher & 4-session F1 highlights filter
│   ├── telegram.py             # Telegram Bot API client (Rich Messages, fallback, documents, media groups, polls, pins + service-msg guard, probe_channel_message)
│   ├── delivery.py             # Never lose/double a post: ok/retry/unknown/refused, "checking" posts, message-number check, outage alerts, --skip-posts
│   ├── heartbeat_check.py      # Second watchdog script run by heartbeat.yml
│   ├── state.py                # Atomic state.json persistence, season rollover, 13-month pruning, source health
│   ├── simulator.py            # Fixture-backed --simulate harness (2026 & 2027 rollover)
│   └── replay.py               # Historical race-week --replay engine (uses gitignored state_replay.json) + --cleanup-replay
├── site/                       # Telegram Mini App dashboard (GitHub Pages: https://mogasamokaka.github.io/f1-telegram-updates/)
│   ├── index.html, styles.css, app.js
│   └── data/                   # Auto-exported static JSON feeds (standings, last_race, next, calendar, season_stats)
├── worker/                     # Cloudflare Worker for @jaqcusf1bot commands, 5-min scheduler, heartbeat & 60s LiveWatcherDO
│   ├── wrangler.toml           # Worker config, */5 cron trigger, ALERTS_KV, SQLite LiveWatcherDO migration, public vars
│   ├── src/                    # index.js (router, /health), commands.js, menu.js (private-chat buttons), owner.js (/status /pause /resume /run),
│   │                           # scheduler.js (cron, dispatch, health record), live_watcher.js, delivery.js (outbox), data.js, telegram.js
│   ├── scripts/setup_bot.mjs   # setMyCommands (+ owner list) and setWebhook (message + callback_query); rehearsal unless --live
│   └── test/                   # Node tests, ALL run by `npm test`: commands, h2h, scheduler, live_watcher, outage, health, owner, menu
├── tests/                      # Pytest suite (135 tests: unit + golden snapshots + amended results + delivery + heartbeat + UI) + fixtures
├── AGENTS.md / GEMINI.md       # Working rules for AI agents (GEMINI.md points to AGENTS.md)
├── pyproject.toml              # Ruff & Mypy configuration
├── requirements.txt            # Exact pinned runtime Python packages
├── requirements-dev.txt        # Exact pinned dev tools (ruff, mypy, types-requests)
└── state.json                  # Persistent bot state (committed by GitHub Actions on change)
```

## 2. Data Sources & Limits

| Source | Purpose | Auth / Key | Rate Limit / Notes |
|---|---|---|---|
| **Jolpica** (`api.jolpi.ca/ergast/f1`) | Schedules, race/quali/sprint results, standings, drivers, history | None | Burst ~4 req/s; paginated fetches paced at 0.35s. 10s timeout, 2 retries. |
| **sportstimes/f1** (GitHub raw, MIT) | Next-season calendar fallback when Jolpica is incomplete | None | Checked once every 6 hours. |
| **OpenF1** (`api.openf1.org/v1`) | Practice laps, race control, stints, pit stops, positions, car data, location | None (free historical) | **Max 30 req/min** (enforced at 2.1s interval). Only queried within 6h after a session end. |
| **Open-Meteo** (`api.open-meteo.com`) | Race-weekend weather forecast (+ archive API for replays) | None | Queried once on Thursday 09:00 EAT per race week. |
| **FIA** (`www.fia.com`) | Official F1 stewards' decisions, summons, classifications, notes | None | Rolling index of latest GP. 10s scrape / 30s PDF timeout; max 5 docs per run. |
| **YouTube RSS** (`youtube.com/feeds/videos.xml`) | Official Formula 1 channel (`UCB_qr75-ydFVKSF9Dmo6izg`) | None | Last 15 videos; max 4 posts per run. |
| **Telegram Bot API** | Rich Messages, HTML, PDFs, Media Groups, Photos, Polls, Pins, Description | Bot token | 10s timeout (30s docs). Every answer is ok / retry (429, never connected: waits and retries) / unknown (5xx, timeout: kept as "checking", looked for next run) / refused. See section 7. |

## 3. `state.json` Fields & Maintenance

- **Season & Results:** `active_season`, `last_race`, `last_qualifying`, `last_sprint_qualifying`, `last_sprint`, `calendar_hash`, `calendar_structure_hash`.
- **Deduplication Lists:** `posted_fia_docs`, `posted_fia_doc_keys`, `posted_youtube_videos`, `posted_previews`, `posted_weather`, `posted_grids`, `posted_recaps`, `posted_title_fights`, `posted_practices`, `posted_session_recaps`, `posted_strategies`, `posted_testing_days`, `posted_charts`, `posted_teammate_battles`.
- **FIA Identity Dedup Rule:** Every FIA document is deduplicated by canonical identity key `(season, grand_prix_slug, doc_number)` (e.g. `2026|abu-dhabi|doc:65`), falling back to a normalized URL (lowercased, stripping trailing `_` and version suffixes before `.pdf`) when `doc_number` is absent. Seen keys are stored in `posted_fia_doc_keys` (auto-migrated from `posted_fia_docs`) and per-key metadata (`url`, `message_id`, `text_hash`, `updated_at`) in `fia_doc_records`. If a known document reappears under a renamed URL, the new URL is recorded silently; only if the normalized PDF text hash changed does the bot post one silent `🔄 Updated: <title>` reply under the original message instead of re-posting.
- **Amended Results Rule:** Every posted race, sprint and qualifying classification is snapshotted in `result_watch` (`<season>-R<round>-<kind>` → result `message_id`, `watch_until` = race start + 7 days, per-driver position/points/time) and the pinned standings in `standings_watch`. On every Jolpica-due run within that window the bot compares them with Jolpica's current data (reusing `current/last/*`, per-round endpoints only for older rounds). If anything changed it posts ONE loud `📝 Results amended: <GP>` rich message (only the changed drivers/teams, old → new position/points/time) as a reply to the original result post, edits the pinned standings in place, and re-exports `site/data` (results, standings, stats, round archive). Standings that catch up within 24h are folded into the same message by a silent edit (`posted_amendments`). Results posted before this existed are seeded silently on the first run inside the window.
- **Live UI State:** `pinned_standings_message_id`, `previous_season_pinned_standings_id`, `session_status_messages`, `fia_summons_threads`, `active_polls`, `last_channel_description`, `description_permission_missing`.
- **Trackers & Caches:** `penalty_points`, `last_penalty_summary_month`, `cached_per_round_standings`, `cached_active_calendar`, `cached_season_calendars`, `last_calendar_post_at`, `recent_post_hashes`, `source_last_checked`, `fia_doc_timestamps`, `fia_doc_records`, `youtube_video_timestamps`.
- **Calendar Stability & Dedup Safety Net:** Calendar fetches choose one source per season by fixed priority (full Jolpica if >=18 events, else sportstimes). Once a newer season is cached, a failed/partial fetch reuses the cached calendar and never falls back to an older finished season or triggers a calendar change post. Source switches with identical events are ignored silently (`calendar_events_signature`). Real calendar/next-race posts are rate-limited to max 1 per 24 h (`last_calendar_post_at`) and off-season updates are silent. A 7-day content-hash safety net (`recent_post_hashes`) suppresses any accidental duplicate `post_type` + text within 7 days. Transient standings fetch failures never strip `· Leader:` from the channel description.
- **Health & Keepalive:** `last_run`, `last_weekly_post_date`, `last_countdown_date`, `last_health_post_date`, `health_stats`, `source_status`, `error_alert_timestamps`.
- **Delivery:** `pending_posts` (posts with an unclear Telegram answer: `checking` → `found` / `resent` / `unclear` / `dropped`, with full text, kept 3 days) and `telegram_outage` (`since`, `last`, `alerted`).
- **Automatic Pruning:** Every write drops seen FIA doc IDs, YouTube video IDs, and penalty point records older than **13 months (395 days)**.
- **Local-Only Files (gitignored):** `.env`, `state_replay.json`, `.run_cache.json`.

## 4. Secrets & Repository Variables (Names Only)

- **GitHub Secrets / `.env`:**
  - `TELEGRAM_BOT_TOKEN` — Telegram Bot API token
  - `TELEGRAM_CHANNEL_ID` — Target channel ID
  - `OWNER_ID` — The owner's Telegram user ID (message-number check forwards to this private chat and deletes the copy)
- **GitHub Repository Variables / `.env`:**
  - `ENABLE_STICKERS` — `"true"` to send silent animated stickers before Q3/SQ3 pole, race result, and champion posts.
- **Cloudflare Worker Secrets (`worker/`, set via `npx wrangler secret put <NAME>`):**
  - `TELEGRAM_BOT_TOKEN` — Telegram Bot API token
  - `TELEGRAM_WEBHOOK_SECRET` — Random secret token matching `setWebhook`'s `secret_token` (`X-Telegram-Bot-Api-Secret-Token` header)
  - `TELEGRAM_CHANNEL_ID` — Target Telegram channel ID (used by the Worker heartbeat monitor)
  - `GITHUB_TOKEN` — Fine-grained GitHub PAT with **Actions: Read and write** permission on `MogasaMokaka/f1-telegram-updates` (used by the Worker cron to list runs and dispatch `f1_bot.yml`)
  - `DISPATCH_SECRET` — Random secret header (`X-Dispatch-Secret`) protecting the manual `POST /dispatch` test/trigger endpoint
  - `OWNER_ID` — The owner's Telegram user ID: owner commands and the live watcher's message-number check
- **Cloudflare KV Namespace:** `ALERTS_KV`: alert opt-ins via `/api/alerts`; `heartbeat:last_alert_at` (Worker watchdog cooldown); `health:tick` (one write per cron tick: last tick, last dispatch ok/error, paused); `control:paused` (owner /pause); `control:skip_next_run` (set by /resume).
- **`GET /health`** (public, no secrets, cached 60 s): `ok`, `paused`, `cron` (last tick, age), `dispatch` (last ok, last error), `liveWatcher` (mode, next alarm, unconfirmed posts), `workerWatchdogAlertAt`. 503 when not ok.
- **Heartbeat cooldown:** `heartbeat.yml` keeps its last alert time in the GitHub Actions cache (`heartbeat-alert-*`), not in `state.json`.
- **Mini App Deep Links (`startapp`):**
  - `https://t.me/jaqcusf1bot/dashboard?mode=fullscreen`
  - `https://t.me/jaqcusf1bot/dashboard?startapp=<tab>&mode=fullscreen` where `<tab>` is `standings`, `next`, `results`, `calendar`, `stats`, `fia`, `charts`, or `live`.

## 5. Common CLI Commands

Run from `C:\Users\mokaka\f1-telegram-updates` using `.venv\Scripts\python.exe`:

```powershell
# Safe dry-run of one polling pass (no Telegram sends, no state.json write)
.venv\Scripts\python.exe -m bot.main --run --dry-run

# Initialize/reset baseline without posting anything
.venv\Scripts\python.exe -m bot.main --baseline

# Fixture-backed time simulation (always dry-run)
.venv\Scripts\python.exe -m bot.main --simulate "2027-02-24T17:00+03:00"
.venv\Scripts\python.exe -m bot.main --simulate "2027-03-12T13:00"
.venv\Scripts\python.exe -m bot.main --simulate "2027-03-14T20:00+03:00"

# Historical race-week replay (uses separate state_replay.json)
.venv\Scripts\python.exe -m bot.main --replay 2026-10-05 2026-10-12 --dry-run
.venv\Scripts\python.exe -m bot.main --replay 2026-10-05 2026-10-12
.venv\Scripts\python.exe -m bot.main --cleanup-replay

# Live 10-minute countdown demo (pin, ticking countdown, est. laps, unpin)
.venv\Scripts\python.exe -m bot.main --demo-countdown

# Run full test suite (includes offline golden-output tests)
.venv\Scripts\python.exe -m pytest -v

# Run golden-output tests INCLUDING the ~2-minute live Singapore replay check
$env:RUN_LIVE_GOLDEN="1"; .venv\Scripts\python.exe -m pytest tests/test_golden.py -v

# First run after /resume (what the Worker dispatches with skip_posts=true): record new items as seen, post nothing
.venv\Scripts\python.exe -m bot.main --run --skip-posts

# Second watchdog check, decide only (same as heartbeat.yml manual dry run)
.venv\Scripts\python.exe -m bot.heartbeat_check --dry-run
gh workflow run heartbeat.yml -f dry_run=true

# Command menus + webhook (rehearsal; add --live to apply, --webhook to also re-set the webhook)
cd worker; node scripts/setup_bot.mjs

# Code quality checks (ruff lint, ruff format, mypy)
.venv\Scripts\ruff.exe check bot tests
.venv\Scripts\ruff.exe format --check bot tests
.venv\Scripts\mypy.exe bot

# Backfill race archive JSONs (2021+) and per-round OpenF1 charts (2023+) — resumable
.venv\Scripts\python.exe -m bot.main --backfill-archive 2021
.venv\Scripts\python.exe -m bot.main --backfill-archive 2021 --no-charts

# Deep-link a specific archived race in the Mini App:
# https://t.me/jaqcusf1bot/dashboard?startapp=race-2026-23&mode=fullscreen

# Cloudflare Worker (@jaqcusf1bot commands + 5-min scheduler + LiveWatcherDO) — tests, deploy, secrets, live logs
cd worker; npm test          # ALL worker/test/*.test.js
cd worker; npm run deploy    # tests first; refuses to deploy if any test fails. Never run `wrangler deploy` directly.
cd worker; npx wrangler secret put TELEGRAM_BOT_TOKEN
cd worker; npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
cd worker; npx wrangler secret put TELEGRAM_CHANNEL_ID
cd worker; npx wrangler secret put GITHUB_TOKEN
cd worker; npx wrangler secret put DISPATCH_SECRET
cd worker; npx wrangler tail
```

## 6. Scheduling, Token Renewal, Pausing & Resuming Automation

Scheduling is driven by the **Cloudflare Worker cron** (`f1-telegram-bot-worker`, `*/5 * * * *`), which replaces GitHub's unreliable `on.schedule` cron:
- Every 5 minutes, `scheduled()` in `worker/src/scheduler.js` checks active `f1_bot.yml` runs (`in_progress`/`queued`). If one is active, it skips; otherwise it dispatches `f1_bot.yml` on `master` (expecting HTTP `204`, up to 3 retries with exponential backoff). It also calls `ensureLiveWatcherArmed()` so the `LiveWatcherDO` alarm stays armed without adding any extra cron slot.
- **60s Live Watcher (Durable Object):** `LiveWatcherDO` (`worker/src/live_watcher.js`, SQLite-backed free tier) runs an alarm every 60 s ONLY from 75 min before a session until end + 15 min tail, and sleeps otherwise (up to 7 days, reconciled by the 5-min cron). It is the **exclusive owner** of pinned countdown/LIVE/finished edits and live channel description (Python `runner.py` only falls back when `LIVE_WATCHER_HEALTH_URL` is unreachable or unhealthy), and handles incremental OpenF1 `race_control`, `pit`, and `position` (lead change) alerts with `date>` filtering, persistent dedup, `date_end`/`CHEQUERED FLAG` end detection (up to +120 min red-flag extension), and automatic `pruneWatcherState()` cleanup. All dispatch paths (cron, owner `/run`, and session-end) share `dispatchWithSkipRun()` for `SKIP_RUN_KV_KEY`. At session end it dispatches the short `f1_bot.yml` job (`timeout-minutes: 15`, no `--watch`) for heavy post-session work (charts, telemetry, strategy, results/standings, FIA PDFs, YouTube highlights).
- **API & Mini App hardening:** `/api/share` renders strictly server-side from exported JSON via an allow-listed `SHARE_KINDS` map (ignoring caller HTML/title/startapp); `/api/alerts` enforces per-user in-memory rate limiting (20/min), validates `favourite_driver`, skips unchanged KV writes, and syncs on `#set-driver` changes in `site/app.js`; `ensureH2HRoundsLoaded()` only caches complete round sets.
- **Inspecting Live Watcher status:** `GET /live/status` with `X-Dispatch-Secret` header.
- **Heartbeat monitor:** If no `f1_bot.yml` run has succeeded in the last 20 minutes (and none is active), the Worker posts a silent `🛠 Bot status: no successful run for N min` alert to the channel, rate-limited to max once per hour via `ALERTS_KV` (`heartbeat:last_alert_at`). Only the cron tick runs it automatically; `POST /dispatch` runs it only with `?force_heartbeat=1`, and the 1-hour cooldown applies to forced tests too — call `?reset_heartbeat=1` first to re-test (and never test within a minute of a cron tick, since KV writes take up to ~60 s to reach other locations). The cooldown slot is claimed in KV before sending and released if the send fails.
- **Command menus + webhook (safe re-set):** `cd worker && node scripts/setup_bot.mjs --live --webhook` (rehearsal without `--live`). Registers `allowed_updates: ["message", "callback_query", "inline_query", "chosen_inline_result"]` with `.env`'s `TELEGRAM_WEBHOOK_SECRET`. Never call `deleteWebhook` or `getUpdates` with the live bot token.
- **Webhook self-check & auto-repair:** Once an hour the Worker cron calls `getWebhookInfo` and saves the result (no secrets) in `ALERTS_KV` under `webhook:health`. If the URL is empty or wrong, it automatically re-sets it once (`setWebhook` with the Worker's `TELEGRAM_WEBHOOK_SECRET` and all 4 `allowed_updates`) and posts ONE silent `🛠 Bot status: webhook was cleared and has been restored` (max once per 6 h); if repair fails, or an error happened in the last 2 h, or `pending_update_count` keeps growing, it alerts silently. Visible in `GET /health` (`webhook`) and owner `/status` (`Webhook`). Non-live pytest runs strip real Telegram credentials via `tests/conftest.py`, and CI (`tests.yml`) blocks `deleteWebhook`/`getUpdates`/`logOut`/`setWebhook` outside `setup_bot.mjs` and `scheduler.js`.
- **Renewing `GITHUB_TOKEN`:** Create a new fine-grained PAT on GitHub scoped to `MogasaMokaka/f1-telegram-updates` with **Actions: Read and write**, then run:
  ```powershell
  cd worker; npx wrangler secret put GITHUB_TOKEN
  ```
- **Owner controls (private chat with @jaqcusf1bot, owner only, everyone else gets no answer):** `/status` (runs, sources, heartbeat, Worker tick, live watcher + next wake, next session EAT, paused, unconfirmed posts), `/pause` (no dispatch, live watcher silent, no heartbeat alerts; items skipped for good), `/resume` (next dispatch is a `--skip-posts` run), `/run` (one f1_bot.yml run, replies with the link).
- **Private-chat menu:** `/start`, `/help`, `/menu` and plain text open buttons (Next race, Standings, Results, Calendar, FIA, Open Dashboard, Help, owner Status); every tap edits the same message. Typed commands open the same screens as a new message. Rate limits in memory: typed 10/min, data taps 30/min, owner exempt.
- **Two watchdogs:** the Worker cron alerts when bot runs fail (no successful run for 20 min), but stays quiet while dispatch itself fails; `heartbeat.yml` (every 30 min) alerts when the Worker has not ticked for 20 min, `/health` does not answer, or dispatch fails, at most once per 6 h, and not when the Worker watchdog already reported it. Neither alerts while paused.
- **Pausing & resuming (preferred):** `/pause` and `/resume` in the bot's private chat. Older options: disable the GitHub workflow (fast, zero deploy) **or** disable the Worker cron trigger:

```powershell
# Option A: Pause via GitHub Actions (Worker dispatches will fail cleanly until re-enabled)
gh workflow disable f1_bot.yml
gh workflow enable f1_bot.yml

# Option B: Pause via Cloudflare Worker cron (comment out [triggers] crons in worker/wrangler.toml and redeploy)
cd worker; npm run deploy

# Trigger a single manual run and watch it
gh workflow run f1_bot.yml
gh run watch
```

## 7. Common Failures & Fixes

- **Telegram `429 Too Many Requests`:** the delivery guard waits `retry_after` (or 2/5/10 s back-off when never connected) and sends again, up to 45 s per run; after that the post is left for the next run (it was certainly not posted).
- **Telegram 5xx / timeout / lost answer:** never resent blindly. The post is saved as `checking` (state `pending_posts`, live watcher outbox) with its full text. The next run looks at the channel message numbers after the newest known one (forward to the owner's chat, copy deleted at once): found = recorded; certainly absent = sent again with ⏪; unclear = never resent, one silent alert. Posts older than 30 min are listed in one silent alert instead. One silent `🛠 Telegram not answering` after 5 min of failures, one `✅` when it works again.
- **Telegram `message is not modified`:** Treated as a successful edit (content already up to date), never as a failure or a reason to downgrade a rich message.
- **Reply target deleted:** All replies send `allow_sending_without_reply`, so a reply (e.g. `📝 Results amended`) still posts if the original message was removed.
- **Telegram Rich Message rejected:** Automatically logs the error and falls back to the 34-char `<pre>` HTML post, only when Telegram clearly refused (never after a 5xx/429/timeout, which could double the post).
- **`setChatDescription` permission error:** Logs once, sets `description_permission_missing: true` in `state.json`, and skips future description updates. To re-enable after granting *Change Channel Info*, set `description_permission_missing` to `false` in `state.json`.
- **FIA index timeout:** Automatically falls back to the direct F1 championship documents URL; if FIA is completely down, that source is skipped for the run and other sources continue.
- **OpenF1 data delayed:** Polls for up to 6 hours after a session ends before giving up cleanly.
- **Unhandled error in GitHub Actions:** Posts a silent `🛠 Bot status: <ErrorType> in <step>` alert (max 1/hour per error type) with the GitHub Actions run URL and zero secrets/tracebacks.

## 8. Next Live Checkpoints

**FROZEN from 1 Jan 2027 until the March 2027 review. Emergency fixes only. F1: pre-season check around 15 Feb 2027, before testing on 24 Feb.**
- Live Worker version: `a7767dff-f050-409d-b790-503fe261d2df` (deployed 26 Dec 2026; includes hourly webhook self-check + auto-repair + `inline_query`/`chosen_inline_result` webhook updates).

1. **24 February 2027 — Pre-Season Testing Day 1 (Sakhir):**
   - Season rollover automatically triggers from `2026` → `2027` (resets per-season round pointers, preserves 2026 pinned standings until Round 1 finishes).
   - End of each testing day posts `🧪 Testing day N complete (2027)` from OpenF1.
2. **12–14 March 2027 — 2027 Bahrain Grand Prix (Round 1, Sprint Weekend):**
   - Monday 8 Mar 09:00 EAT: Bahrain track map + Race Week Preview.
   - Thursday 11 Mar 09:00 EAT: Bahrain weather forecast.
   - Fri–Sun 12–14 Mar: Live pinned countdowns, FP1, SQ1/SQ2/SQ3, Sprint, Q1/Q2/Q3 + Winner Poll, Race (with estimated laps), **new 2027 Standings pinned & 2026 Standings unpinned**, charts, Teammate Battles, DOTD Poll, and 2027 car-number mapping (falls back to `Car N` if a rookie number isn't published yet).

## Freeze notice (2026-12-25)

All audit fixes done on 2026-12-25.

- Merged PR: #9 (`7b6bfea`, `audit-fixes-2026-12-25`).
- Verified live: `f1_bot.yml` run `51769368325` succeeded, `season_stats.json` / `stats/2026.json` intact (2539.0 pts, 23 poles), `fia.json` has 0 all-caps surnames, live Pages `manifest.json` matches (`93e55ac6b7acbb33`), Worker `/health` is `ok: true` (sleeping until 2027-02-24).
- Pending manual Cloudflare step (no `CLOUDFLARE_API_TOKEN` in remote VM): `cd worker && npm run deploy`.
- Deferred follow-ups: exclusive `LiveWatcherDO` ownership of pinned status/description with Python fallback, `/api/alerts` in-memory rate limit & favourite-driver sync, server-side `/api/share` rendering, OpenF1 `date_end`/`CHEQUERED FLAG` end detection, unified `SKIP_RUN_KV_KEY` across all dispatch paths, `watcherState` pruning, and H2H partial-fetch cache guard.

## Freeze notice (2027-01-01)

FROZEN from 1 Jan 2027 until the March 2027 review. Emergency fixes only. F1: pre-season check around 15 Feb 2027, before testing on 24 Feb.
