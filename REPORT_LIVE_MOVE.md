# Report: Moving the 60s Live Watcher to Cloudflare Worker

**Status:** Phase 0 audit complete; moving into Phase 1 implementation.

## 1. What the Current Live Watcher Does (`bot/watcher.py` + `bot/runner.py`)

When `f1_bot.yml` runs `python -m bot.main --run --watch --auto-git-push`, it executes one normal poll and then checks `find_active_watch_window_end()`:
- **Active window:** `session_start - 70 min` through `session_start + duration + 90 min` (typical durations: FP1/FP2/FP3/Quali = 60 min, Sprint Q/Sprint = 45 min, Race = 120 min).
- **Loop:** Sleeps **60 s** between iterations, up to **5.5 hours** inside GitHub Actions' 6h job limit. Every even iteration (every 2 min) it also scrapes `fia.com`.
- **State persistence:** Commits and pushes `state.json` (plus `site/data/`) after every post batch.

### Every Action / Message Type During the Live Window

| Message / Action | Data Source | Frequency | State Used | Light / Heavy |
|---|---|---|---|---|
| **Pinned countdown reminder** (`⏰ <GP> <Session> starts in N min`) | Schedule (Jolpica / `site/data/calendar.json`) | Every 60 s from T-65 min to T-0 (send + pin once, then edit) | `session_status_messages` | **Light** (Worker DO) |
| **Pinned LIVE status** (`🟢 <Session> LIVE · ~Lap N/T (est.)` or `M min in · ~L min left`) | Schedule + cached circuit lap stats (Jolpica, fetched once) | Every 60 s during session (edit in place) | `session_status_messages` (`lap_stats`, `last_edit_min`) | **Light** (Worker DO) |
| **Pinned finished status + unpin** (`🏁 <Session> finished`) | Schedule | Once at session end | `session_status_messages` | **Light** (Worker DO) |
| **Live channel description** (`🟢 LIVE: <GP> <Session>`) | Schedule | On session start/end transition | `last_channel_description`, `description_permission_missing` | **Light** (Worker DO) |
| **Live OpenF1 race control** (flags, SC/VSC, red flags, investigations, penalties) | OpenF1 `/race_control` (`date>` incremental filter) | Every 60 s during live session (only new events) | DO SQLite dedup keys + `last_rc_date` | **Light** (Worker DO — new feature ported from post-session recap) |
| **Live OpenF1 pit stops** | OpenF1 `/pit` (`date>` incremental filter) | Every 60 s during Race/Sprint | DO SQLite dedup keys + `last_pit_date` | **Light** (Worker DO) |
| **Live OpenF1 lead / P1–P3 changes** | OpenF1 `/position` (`date>` incremental filter) | Every 60 s during Race/Sprint | DO SQLite `last_lead_driver` / `last_pos_date` | **Light** (Worker DO) |
| **Starting Grid** (T-2h before Sprint/Race) | Jolpica + optional FIA PDF | Once | `posted_grids`, `fia_docs` | **Heavy** (GitHub Actions) |
| **Practice classification, Session Recap, Deleted Laps, Tyre Strategy** | OpenF1 full session datasets + FIA PDFs | Once post-session | `posted_practices`, `posted_session_recaps`, `posted_strategies` | **Heavy** (GitHub Actions) |
| **Quali split (Q1/Q2/Q3), Sprint/Race results, Standings, Title Fight, Teammate Battles, Polls** | Jolpica | Once post-session | `last_race`, `last_qualifying`, `last_sprint`, `pinned_standings_message_id`, `result_watch` | **Heavy** (GitHub Actions) |
| **Amended results watch** (7 days post-race) | Jolpica | Every 6h / poll | `result_watch`, `standings_watch`, `posted_amendments` | **Heavy** (GitHub Actions) |
| **Charts** (position, tyre strategy, quali speed trace, championship progression, track maps) | OpenF1 `/car_data`, `/location`, `/laps` + Matplotlib | Once post-session | `posted_charts`, `site/data/charts/` | **Heavy** (GitHub Actions) |
| **FIA documents & PDF summaries** | `www.fia.com` HTML scrape + PDF download + `pypdf` | Every 2 min in old watcher; now short GHA job | `posted_fia_doc_keys`, `fia_doc_records`, `penalty_points` | **Heavy** (GitHub Actions) |
| **YouTube session highlights** | YouTube RSS | Every 60 min (or post-session) | `posted_youtube_videos` | **Heavy** (GitHub Actions) |
| **Archive & Mini App JSON export** | Jolpica + OpenF1 + Matplotlib | Post-session | `site/data/*` + Pages deploy | **Heavy** (GitHub Actions) |

## 2. Why This Split Fits Workers Free Tier

- **No extra cron slots:** The existing `*/5 * * * *` cron trigger in `worker/wrangler.toml` stays untouched (account's 5 cron slots remain unchanged).
- **SQLite-backed Durable Object (`LiveWatcherDO`):** Available on Workers Free tier (`new_sqlite_classes` migration). Uses `state.storage.setAlarm()` for the 60 s live loop.
- **CPU & subrequests per 60 s alarm tick:**
  - Pre-session countdown tick: **1 subrequest** (Telegram `editMessageText`), < 2 ms CPU.
  - Live FP/Quali tick: **2 subrequests** (OpenF1 `race_control` with `date>` + optional Telegram send/edit), < 4 ms CPU.
  - Live Race/Sprint tick: **3–4 subrequests** (OpenF1 `race_control`, `pit`, `position` with `date>` + optional Telegram send/edit), < 6 ms CPU.
  - Session-end tick: **2–3 subrequests** (Telegram `editMessageText` + `unpinChatMessage` + GitHub `workflow_dispatch`), < 4 ms CPU.
  - Sleeping between sessions: **0 ticks** (one alarm set for `next_session_start - 75 min`).
- **OpenF1 rate limit (30 req/min):** At most 3–4 requests per 60 s tick (**≤ 4 req/min**, < 15% of the limit).
- **Daily requests (100k/day limit):** Even on a busy Race Sunday (FP/Sprint/Quali/Race ≈ 6h active = 360 alarm ticks + 288 `*/5` crons ≈ **~650–1,000 invocations/day**), < 1% of the free daily quota.

## 3. Implementation Plan

- **Phase 1 — Worker Live Loop (`worker/src/live_watcher.js`, `worker/src/index.js`, `worker/wrangler.toml`):**
  - Add `LiveWatcherDO` Durable Object (SQLite-backed, free tier) with alarm scheduling: active every **60 s** from **75 min before** a session until **end + 15 min tail**, otherwise sleeps until `next_session_start - 75 min`.
  - Keep existing `*/5` cron tick as a wake-up/reconcile hook so the DO alarm stays armed even after deploys or off-season rollover.
  - Port light live messages with exact same text templates, loud/silent rules, and quiet hours (`23:00–07:00 EAT`):
    - Pinned session reminder countdown (`T-65` to `T-0`)
    - Pinned `LIVE` status with elapsed time (+ estimated laps for Race/Sprint)
    - Pinned `finished` edit + unpin
    - Live channel description update
    - Incremental OpenF1 `race_control`, `pit`, and `position` (lead change) alerts with `date>` filtering and persistent dedup in DO SQLite storage
  - At session end, dispatch `f1_bot.yml` via GitHub API `workflow_dispatch` for heavy post-session jobs.
  - Add protected `POST /live/status` / `GET /live/status` (under `X-Dispatch-Secret`) so we can inspect the alarm sleep time and state without exposing secrets.
- **Phase 2 — Short GitHub Actions Jobs (`.github/workflows/f1_bot.yml`):**
  - Remove `--watch` from `f1_bot.yml` so every GitHub Actions job is a single short poll (charts, telemetry, strategy, results/standings, FIA PDFs, YouTube highlights, `site/data` export).
  - Lower job timeout from `360` min to a safe short limit (e.g. `15` min).
  - Keep `tests.yml`, `pages.yml`, and `deploy_pages` working identically.
- **Phase 3 — Verify, Replay, Deploy, Document:**
  - Add comprehensive Node tests (`worker/test/live_watcher.test.js`) including a **full past race weekend replay** (practice, qualifying, sprint, race) through `LiveWatcherDO` with a fake Telegram and fake OpenF1, verifying exact messages, zero duplicates, quiet hours, loud/silent flags, session-end dispatch, CPU/subrequest/daily counts.
  - Run all checks: `ruff`, `mypy`, `pytest`, `node --test`.
  - Deploy Worker via `npx wrangler deploy`, verify alarm sleeps until next session (`2027-02-24` testing / `2027-03-12` Bahrain FP1) and heartbeat is healthy.
  - Update `HANDOVER.md`, `HANDOVER_FOR_GEMINI.md`, `REPORT_LIVE_MOVE.md`, and `tests/REGRESSIONS.md` if any bugs are fixed. Commit and push.

## 4. Verification & Deploy Results (Completed)

- **Worker Deployed:** `f1-telegram-bot-worker` version `067136a3-9653-4af0-b4ca-fecbe48273fb` (`https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev`).
  - Bindings: `env.LIVE_WATCHER (LiveWatcherDO)` (SQLite-backed free tier), `env.ALERTS_KV`, existing single `*/5 * * * *` cron trigger unchanged.
  - Upload size: `79.78 KiB` (`19.87 KiB` gzip).
- **Off-season sleep check:** Verified in `worker/test/live_watcher.test.js` — on `2026-12-19` the DO sleeps toward `2027-02-24T07:00:00Z` Pre-Season Testing Day 1 (alarm capped at 7 days, reconciled by the existing 5-min cron).
- **Full Sprint weekend replay (`worker/test/live_watcher.test.js`):** Replayed FP1, Sprint Qualifying, Sprint, Qualifying, and Race (21 ticks including repeat ticks) with fake Telegram & fake OpenF1:
  - 5/5 pinned reminders sent & edited, 5/5 unpinned on finish.
  - 5/5 `workflow_dispatch` triggers sent **exactly once** per ended session.
  - 4/4 race-control alerts (Red Flag, SC, Investigation, Penalty) with correct loud/silent flags; 1 batched silent Pit Stops message; 1 silent Lead Change message (`NOR takes P1 from VER`); 0 duplicates even when upstream replayed rows `<= lastSeenDate`.
  - Peak subrequests on worst-case burst tick: **12** (vs. **50** free limit). Normal live ticks: **1–4** subrequests.
  - Wall time per tick in local replay: **< 15 ms** total across all 21 ticks (< 1 ms/tick average vs. **10 ms** CPU free limit).
- **Bug caught & fixed during replay (logged as #25 in `tests/REGRESSIONS.md`):** OpenF1 rows with `date <= lastSeenDate` are now explicitly skipped on `/race_control`, `/pit`, and `/position` so a repeated upstream response can never re-announce an old lead change or alert.
- **Test & quality checks:**
  - `ruff check bot tests` — passed
  - `ruff format --check bot tests` — passed (51 files formatted)
  - `mypy bot` — passed (26 source files)
  - `pytest -q` — **108 passed, 2 skipped** (plus `test_regressions_ledger.py` passed with row #25)
  - `node --test` — **34/34 passed**
  - Python simulation dry-run (`--simulate "2027-02-24T17:00+03:00"`) — passed
- **Live heartbeat check:** `gh run list --workflow=f1_bot.yml --limit 5` shows 5 consecutive `success` runs at `04:10`, `04:15`, `04:20`, `04:25`, and `04:30 UTC`.
- **GitHub Actions update:** `.github/workflows/f1_bot.yml` now runs `python -m bot.main --run` (no `--watch`) with `timeout-minutes: 15` (down from `360`).
