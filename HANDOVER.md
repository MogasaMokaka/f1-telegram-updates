# F1 Telegram Updates Bot — Handover Guide

## 1. Architecture & File Map

```text
f1-telegram-updates/
├── .github/
│   ├── dependabot.yml          # Weekly pip & github-actions dependency updates (max 3 PRs)
│   └── workflows/f1_bot.yml    # workflow_dispatch short polling pass + state.json auto-commit + Pages deploy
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
│   ├── telegram.py             # Telegram Bot API client (Rich Messages, fallback, documents, media groups, polls, pins + service-msg guard)
│   ├── state.py                # Atomic state.json persistence, season rollover, 13-month pruning, source health
│   ├── simulator.py            # Fixture-backed --simulate harness (2026 & 2027 rollover)
│   └── replay.py               # Historical race-week --replay engine (uses gitignored state_replay.json) + --cleanup-replay
├── site/                       # Telegram Mini App dashboard (GitHub Pages: https://mogasamokaka.github.io/f1-telegram-updates/)
│   ├── index.html, styles.css, app.js
│   └── data/                   # Auto-exported static JSON feeds (standings, last_race, next, calendar, season_stats)
├── worker/                     # Cloudflare Worker for @jaqcusf1bot commands, 5-min scheduler, heartbeat & 60s LiveWatcherDO
│   ├── wrangler.toml           # Worker config, */5 cron trigger, ALERTS_KV, SQLite LiveWatcherDO migration, public vars
│   ├── src/                    # index.js, commands.js, scheduler.js, live_watcher.js, data.js, telegram.js
│   └── test/                   # Node built-in unit tests (commands.test.js, h2h.test.js, scheduler.test.js, live_watcher.test.js)
├── tests/                      # Pytest suite (110 tests: unit + golden snapshots + amended results + UI) + fixtures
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
| **Telegram Bot API** | Rich Messages, HTML, PDFs, Media Groups, Photos, Polls, Pins, Description | Bot token | 10s timeout (30s docs). Never retries on timeout (logs `"delivery uncertain"`). Handles `429 retry_after` on edits. |

## 3. `state.json` Fields & Maintenance

- **Season & Results:** `active_season`, `last_race`, `last_qualifying`, `last_sprint_qualifying`, `last_sprint`, `calendar_hash`, `calendar_structure_hash`.
- **Deduplication Lists:** `posted_fia_docs`, `posted_fia_doc_keys`, `posted_youtube_videos`, `posted_previews`, `posted_weather`, `posted_grids`, `posted_recaps`, `posted_title_fights`, `posted_practices`, `posted_session_recaps`, `posted_strategies`, `posted_testing_days`, `posted_charts`, `posted_teammate_battles`.
- **FIA Identity Dedup Rule:** Every FIA document is deduplicated by canonical identity key `(season, grand_prix_slug, doc_number)` (e.g. `2026|abu-dhabi|doc:65`), falling back to a normalized URL (lowercased, stripping trailing `_` and version suffixes before `.pdf`) when `doc_number` is absent. Seen keys are stored in `posted_fia_doc_keys` (auto-migrated from `posted_fia_docs`) and per-key metadata (`url`, `message_id`, `text_hash`, `updated_at`) in `fia_doc_records`. If a known document reappears under a renamed URL, the new URL is recorded silently; only if the normalized PDF text hash changed does the bot post one silent `🔄 Updated: <title>` reply under the original message instead of re-posting.
- **Amended Results Rule:** Every posted race, sprint and qualifying classification is snapshotted in `result_watch` (`<season>-R<round>-<kind>` → result `message_id`, `watch_until` = race start + 7 days, per-driver position/points/time) and the pinned standings in `standings_watch`. On every Jolpica-due run within that window the bot compares them with Jolpica's current data (reusing `current/last/*`, per-round endpoints only for older rounds). If anything changed it posts ONE loud `📝 Results amended: <GP>` rich message (only the changed drivers/teams, old → new position/points/time) as a reply to the original result post, edits the pinned standings in place, and re-exports `site/data` (results, standings, stats, round archive). Standings that catch up within 24h are folded into the same message by a silent edit (`posted_amendments`). Results posted before this existed are seeded silently on the first run inside the window.
- **Live UI State:** `pinned_standings_message_id`, `previous_season_pinned_standings_id`, `session_status_messages`, `fia_summons_threads`, `active_polls`, `last_channel_description`, `description_permission_missing`.
- **Trackers & Caches:** `penalty_points`, `last_penalty_summary_month`, `cached_per_round_standings`, `cached_active_calendar`, `source_last_checked`, `fia_doc_timestamps`, `fia_doc_records`, `youtube_video_timestamps`.
- **Health & Keepalive:** `last_run`, `last_weekly_post_date`, `last_countdown_date`, `last_health_post_date`, `health_stats`, `source_status`, `error_alert_timestamps`.
- **Automatic Pruning:** Every write drops seen FIA doc IDs, YouTube video IDs, and penalty point records older than **13 months (395 days)**.
- **Local-Only Files (gitignored):** `.env`, `state_replay.json`, `.run_cache.json`.

## 4. Secrets & Repository Variables (Names Only)

- **GitHub Secrets / `.env`:**
  - `TELEGRAM_BOT_TOKEN` — Telegram Bot API token
  - `TELEGRAM_CHANNEL_ID` — Target channel ID
- **GitHub Repository Variables / `.env`:**
  - `ENABLE_STICKERS` — `"true"` to send silent animated stickers before Q3/SQ3 pole, race result, and champion posts.
- **Cloudflare Worker Secrets (`worker/`, set via `npx wrangler secret put <NAME>`):**
  - `TELEGRAM_BOT_TOKEN` — Telegram Bot API token
  - `TELEGRAM_WEBHOOK_SECRET` — Random secret token matching `setWebhook`'s `secret_token` (`X-Telegram-Bot-Api-Secret-Token` header)
  - `TELEGRAM_CHANNEL_ID` — Target Telegram channel ID (used by the Worker heartbeat monitor)
  - `GITHUB_TOKEN` — Fine-grained GitHub PAT with **Actions: Read and write** permission on `MogasaMokaka/f1-telegram-updates` (used by the Worker cron to list runs and dispatch `f1_bot.yml`)
  - `DISPATCH_SECRET` — Random secret header (`X-Dispatch-Secret`) protecting the manual `POST /dispatch` test/trigger endpoint
- **Cloudflare KV Namespace:** `ALERTS_KV` (stores opted-in user IDs + favourite driver preferences via `/api/alerts`, and the heartbeat cooldown timestamp under `heartbeat:last_alert_at`).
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
- **60s Live Watcher (Durable Object):** `LiveWatcherDO` (`worker/src/live_watcher.js`, SQLite-backed free tier) runs an alarm every 60 s ONLY from 75 min before a session until end + 15 min tail, and sleeps otherwise (up to 7 days, reconciled by the 5-min cron). It handles pinned countdown/LIVE/finished edits, live channel description, and incremental OpenF1 `race_control`, `pit`, and `position` (lead change) alerts with `date>` filtering and persistent dedup. At session end it dispatches the short `f1_bot.yml` job (`timeout-minutes: 15`, no `--watch`) for heavy post-session work (charts, telemetry, strategy, results/standings, FIA PDFs, YouTube highlights).
- **Inspecting Live Watcher status:** `GET /live/status` with `X-Dispatch-Secret` header.
- **Heartbeat monitor:** If no `f1_bot.yml` run has succeeded in the last 20 minutes (and none is active), the Worker posts a silent `🛠 Bot status: no successful run for N min` alert to the channel, rate-limited to max once per hour via `ALERTS_KV` (`heartbeat:last_alert_at`). Only the cron tick runs it automatically; `POST /dispatch` runs it only with `?force_heartbeat=1`, and the 1-hour cooldown applies to forced tests too — call `?reset_heartbeat=1` first to re-test (and never test within a minute of a cron tick, since KV writes take up to ~60 s to reach other locations). The cooldown slot is claimed in KV before sending and released if the send fails.
- **Renewing `GITHUB_TOKEN`:** Create a new fine-grained PAT on GitHub scoped to `MogasaMokaka/f1-telegram-updates` with **Actions: Read and write**, then run:
  ```powershell
  cd worker; npx wrangler secret put GITHUB_TOKEN
  ```
- **Pausing & resuming:** Either disable the GitHub workflow (fast, zero deploy) **or** disable the Worker cron trigger:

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

- **Telegram `429 Too Many Requests`:** `edit_message_text` and `edit_rich_message` automatically sleep `retry_after` seconds and retry once (rich edits no longer drop to the `<pre>` fallback on a 429).
- **Telegram `message is not modified`:** Treated as a successful edit (content already up to date), never as a failure or a reason to downgrade a rich message.
- **Reply target deleted:** All replies send `allow_sending_without_reply`, so a reply (e.g. `📝 Results amended`) still posts if the original message was removed.
- **Telegram Rich Message rejected:** Automatically logs the error and falls back to the 34-char `<pre>` HTML post.
- **Telegram timeout (`delivery uncertain`):** Intentionally does **not** retry to avoid duplicate channel posts; marks the item seen and logs a warning.
- **`setChatDescription` permission error:** Logs once, sets `description_permission_missing: true` in `state.json`, and skips future description updates. To re-enable after granting *Change Channel Info*, set `description_permission_missing` to `false` in `state.json`.
- **FIA index timeout:** Automatically falls back to the direct F1 championship documents URL; if FIA is completely down, that source is skipped for the run and other sources continue.
- **OpenF1 data delayed:** Polls for up to 6 hours after a session ends before giving up cleanly.
- **Unhandled error in GitHub Actions:** Posts a silent `🛠 Bot status: <ErrorType> in <step>` alert (max 1/hour per error type) with the GitHub Actions run URL and zero secrets/tracebacks.

## 8. Next Live Checkpoints

1. **24 February 2027 — Pre-Season Testing Day 1 (Sakhir):**
   - Season rollover automatically triggers from `2026` → `2027` (resets per-season round pointers, preserves 2026 pinned standings until Round 1 finishes).
   - End of each testing day posts `🧪 Testing day N complete (2027)` from OpenF1.
2. **12–14 March 2027 — 2027 Bahrain Grand Prix (Round 1, Sprint Weekend):**
   - Monday 8 Mar 09:00 EAT: Bahrain track map + Race Week Preview.
   - Thursday 11 Mar 09:00 EAT: Bahrain weather forecast.
   - Fri–Sun 12–14 Mar: Live pinned countdowns, FP1, SQ1/SQ2/SQ3, Sprint, Q1/Q2/Q3 + Winner Poll, Race (with estimated laps), **new 2027 Standings pinned & 2026 Standings unpinned**, charts, Teammate Battles, DOTD Poll, and 2027 car-number mapping (falls back to `Car N` if a rookie number isn't published yet).
