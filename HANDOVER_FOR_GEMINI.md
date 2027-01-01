# Handover for Gemini — F1 Telegram Updates

A plain-words brief for a new planner joining this project. For deep technical details (CLI flags, `state.json` schema, secret names), see `HANDOVER.md`.

## 1. What the Project Does

This project runs an automated Formula 1 updates service on Telegram with three parts:

1. **Channel poster (Python bot):** Posts race-week previews, track maps, weather forecasts, live pinned session countdowns (`~Lap N/Total (est.)` during races/sprints), starting grids, practice/qualifying/sprint/race results, telemetry charts, tyre strategy, teammate battles, polls, official FIA stewards' PDFs (grouped and summarized), amended-results alerts, penalty points, and official F1 YouTube session highlights. All times are in **EAT (UTC+3)**.
2. **Interactive bot (`@jaqcusf1bot`):** In the private chat, a button menu (Next race, Standings, Results, Calendar, FIA, Open Dashboard, Help) where every tap edits the same message; typed commands (`/next`, `/standings`, `/constructors`, `/results`, `/quali`, `/calendar`, `/driver`) open the same screens. The owner also has `/status`, `/pause`, `/resume`, `/run`. In groups it answers the commands as before, and it powers sharing from the Mini App.
3. **Telegram Mini App dashboard:** A static web app hosted on GitHub Pages showing standings, next race, results, calendar, stats, FIA docs, charts, and live info. Deep link: `https://t.me/jaqcusf1bot/dashboard?mode=fullscreen` (with optional `startapp=<tab>`).

Posts follow strict **loud vs. silent** rules: major competitive moments (Race, Sprint, Q3/SQ3, grids, standings updates, amended results, real penalties) send normal notifications; routine updates, charts, polls, summons, and error alerts stay silent. During **quiet hours (`23:00–07:00 EAT`)**, only Race, Sprint, and Q3/SQ3 notify loudly.

## 2. How It's Built and Where It Runs

There are no dedicated servers to manage — everything runs on free serverless/managed services:

| Piece | Tech & Location | Role |
|---|---|---|
| **Heavy jobs & post-session** | Python 3.12 (`bot/`), runs on **GitHub Actions** (`.github/workflows/f1_bot.yml`) | Short polling jobs (`timeout-minutes: 15`, no `--watch`): charts, telemetry, strategy, results/standings, FIA PDFs, YouTube highlights, `site/data/` export, and `state.json` commits back to `master`. |
| **Cron, live watcher & bot** | JavaScript **Cloudflare Worker** (`worker/`, named `f1-telegram-bot-worker`) | Keeps the single `*/5 * * * *` cron trigger (no extra cron slots) to dispatch `f1_bot.yml` and run the 20-min **heartbeat**. Also hosts **`LiveWatcherDO`** (free SQLite-backed Durable Object alarm): runs every 60 s from 75 min before a session until end + 15 min tail (countdowns, LIVE status, race control, pits, lead changes), sleeps between sessions, and dispatches `f1_bot.yml` at session end. Also serves `@jaqcusf1bot` webhook commands and Mini App APIs. |
| **Mini App dashboard** | Static HTML/CSS/JS (`site/`), hosted on **GitHub Pages** (`https://mogasamokaka.github.io/f1-telegram-updates/`) | Reads pre-exported JSON files and PNG charts from `site/data/`. Deployed by `pages.yml` on `site/**` pushes and by `f1_bot.yml` when `site/data/` changes. |
| **Persistent state** | `state.json` in repo + Cloudflare KV (`ALERTS_KV`) | `state.json` tracks posted items, dedup keys, result/standings watches, and health. `ALERTS_KV` stores alert opt-ins and heartbeat cooldown timestamps. |
| **Telegram** | Bot `@jaqcusf1bot` + target channel (ID kept in secrets only) | Delivers Rich Messages with automatic plain-HTML/`<pre>` fallback, PDFs, charts, polls, pins, and live channel description updates. |

**Data sources (all free, zero paid API keys):**
- **Jolpica** (`api.jolpi.ca/ergast/f1`) — schedules, results, standings, drivers, history (checked every 6h off-season).
- **sportstimes/f1** (GitHub raw, MIT) — next-season calendar fallback when Jolpica is incomplete (every 6h).
- **OpenF1** (`api.openf1.org/v1`) — practice laps, race control, stints, telemetry charts (rate-limited to <= 30 req/min; only queried within 6h after a session).
- **Open-Meteo** (`api.open-meteo.com`) — weekend weather forecasts (Thursday 09:00 EAT).
- **FIA** (`www.fia.com`) — official stewards' decisions, summons, classifications, notes (max 5 docs/run).
- **YouTube RSS** — official Formula 1 channel highlights only (excludes F2/F3/Academy/Shorts/podcasts; max 4 posts/run).

**Secrets** live only in GitHub Secrets, Cloudflare Worker secrets, and local gitignored `.env` (never in git).

## 3. Rules and Guides Already in This Repo

- **`README.md`** — Post schedule, loud/silent rules, quiet hours, and live watcher overview.
- **`AGENTS.md`** — The working rules every AI agent follows here (`GEMINI.md` just points to it).
- **`HANDOVER.md`** — Technical map: full file tree, API limits, `state.json` fields, CLI commands, Worker deploy/pause steps, and troubleshooting.
- **`tests/REGRESSIONS.md`** — Regression ledger mapping **32 fixed bugs** to exact automated tests. CI enforces it (`tests/test_regressions_ledger.py` fails if a guarding test is renamed or removed).
- **CI checks (`.github/workflows/tests.yml`)** — Runs on PRs and pushes to `master` (ignoring `state.json` commits): `ruff check`, `ruff format --check`, `mypy bot`, `pytest` (**135 tests**, including Playwright Mini App UI tests), and `node --test` on every `worker/test/*.test.js` (**64 tests**).
- **Worker deploys** only with `cd worker && npm run deploy`, which runs all Worker tests first and refuses on a failure.
- **Core data rules enforced in code/tests:**
  - *Strict per-season isolation:* Never fall back from season `X` to `X-1` for standings, stats, charts, or FIA `car_map` driver names.
  - *FIA identity dedup:* Deduplicate by `(season, gp_slug, doc_number)`; renamed URLs are ignored silently, content changes post one silent `Updated:` reply.
  - *Amended results:* Watch posted races, sprints, and qualifying for 7 days; if Jolpica changes, post one loud `Results amended` reply, edit pinned standings, and re-export `site/data/`.
  - *No lost or doubled posts:* every Telegram answer is ok / retry / unknown / refused; unknown posts are checked by message number on the next run and only resent (with ⏪) when certainly missing. Posts older than 30 minutes are listed instead of resent.
  - *FIA rulings:* a decision with several rulings shows each one, and "What it means" follows the final ruling (e.g. Doc 67, Abu Dhabi 2026: petition admissible, then rejected; Norris's 5s penalty stands).

## 4. What's Live Right Now

- **Repository:** `MogasaMokaka/f1-telegram-updates` on `master`.
- **Active season in `state.json`:** `2026` (last completed race: Round 23; last recorded poll: `2026-12-11T18:05:41Z`). All tracked sources (`jolpica`, `fia`, `youtube`, `telegram`) last reported healthy (`ok: true`).
- **Automation:** Cloudflare Worker cron (`*/5 * * * *`) triggers `f1_bot.yml` and monitors bot runs; `heartbeat.yml` (every 30 min) watches the Worker itself through `GET /health`. Dependabot handles weekly pip and GitHub Actions updates.
- **Next major live checkpoints:**
  1. **24 Feb 2027** — Pre-Season Testing Day 1 (Sakhir): auto-rollover `2026 -> 2027` and testing summaries.
  2. **12–14 Mar 2027** — Bahrain GP (Round 1, Sprint weekend): first full 2027 live weekend, new pinned standings, and 2027 car-number mapping.

## 5. Known Issues and Things to Watch

- **2027 rookie car numbers:** If a 2027 driver number is not yet published in season 2027 data, FIA posts intentionally fall back to `Car N` rather than guessing from 2026.
- **`GITHUB_TOKEN` PAT expiry:** The Worker's fine-grained GitHub PAT must be renewed periodically via `wrangler secret put GITHUB_TOKEN` or scheduled dispatches stop. `heartbeat.yml` reports this ("Worker cannot start bot runs") within about 30 minutes.
- **Cloudflare KV propagation:** KV writes take up to ~60s to propagate globally; avoid testing heartbeat endpoints right next to a 5-minute cron tick.
- **External API flakiness:** OpenF1 data can be delayed (bot retries up to 6h post-session); FIA occasionally times out (falls back to direct championship URL); Telegram rate-limits (`429`) are retried once automatically.

## 6. How I Work With You

- **Plan in plain words first:** Confirm scope and trade-offs before big changes, and ask rather than guess when intent is unclear.
- **Safe verification before live actions:** Prefer `--dry-run`, `--simulate`, or `--replay` (uses gitignored `state_replay.json`) instead of posting test noise to the live channel.
- **Keep CI green & update the ledger:** Run `ruff`, `mypy`, `pytest`, and `node --test` after code changes. Whenever fixing a bug, add a row to `tests/REGRESSIONS.md` with its guarding test.
- **Protect secrets & state:** Never commit `.env`, tokens, or secret IDs. Keep automated `state.json` commits separate (`[skip ci]`).
- **Pause cleanly when needed:** `/pause` in the bot's private chat (owner only); `/resume` continues without posting what happened meanwhile.
- **Deploy safely:** `cd worker && npm run deploy` only (tests first).

## Freeze notice (2027-01-01)

FROZEN from 1 Jan 2027 until the March 2027 review. Emergency fixes only. F1: pre-season check around 15 Feb 2027, before testing on 24 Feb.
