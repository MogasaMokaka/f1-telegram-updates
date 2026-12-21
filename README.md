# F1 Telegram Updates Bot

Automated Formula 1 updates bot for Telegram channels, powered by Python 3.12 and GitHub Actions. Fetches official race data, telemetry charts, FIA stewards' documents, weather forecasts, and F1 session highlights with zero paid API keys.

## What It Posts & When

| Timing | Post Type | Format |
|---|---|---|
| **Monday 09:00 EAT (race week)** | Circuit Track Map + Race Week Preview (full session table in EAT + last year's winner & pole) + Weekly Bot Health | PNG Photo + Rich Message |
| **Monday 09:00 EAT (non-race week)** | Weekend Recap + Next Race Countdown (+ Driver of the Day poll winner, monthly Penalty Points summary on 1st Monday, Weekly Bot Health) | HTML |
| **Thursday 09:00 EAT (race week)** | Circuit Weather Forecast (Fri–Sun temps, rain %, wind via Open-Meteo) | Rich Table |
| **T-65 min → Session End** | Single **Pinned** Session Status message: live countdown every 60s → `🟢 LIVE` (with `~Lap N/Total (est.)` for Race & Sprint) → `🏁 finished` + auto-unpin | Plain HTML (edited in place) |
| **T-2h before Sprint / Race** | Starting Grid (adjusted by FIA Provisional/Final Starting Grid PDF if published) | Rich Table |
| **After FP1 / FP2 / FP3** | Practice Classification (OpenF1) + Session Recap (Red Flags, SC, VSC, investigations, Deleted Lap Times table + PDF media group reply) | Rich Table + Media Group |
| **After Sprint Qualifying / Qualifying** | Split posts: `SQ1`/`Q1` knocked out, `SQ2`/`Q2` knocked out, `SQ3`/`Q3` top 10 (+ animated pole sticker). Qualifying Q3 also gets a **P1 vs P2 Speed Trace chart** reply and a **"Who wins?"** poll (closed at race start) | Rich Tables + PNG + Poll |
| **After Sprint / Race** | Full Classification + Podium + Fastest Lap + Movers, **Lap-by-Lap Position Chart** reply, **Pinned Standings** edited in place + merged **Standings & Title Fight** reply, **Championship Progression Chart** reply (Race), **Tyre Strategy & Pit Stops** + **Tyre Strategy Chart** reply, **Teammate Battles** table (Race), and **"Driver of the Day?"** poll (Race, closed Monday 09:00 EAT) | Rich Tables + PNGs + Poll |
| **Pre-Season Testing (after each day)** | Testing Day N classification table + final testing summary on the last day | Rich Table |
| **Live during weekends** | Official **FIA Documents** (Stewards' decisions, penalties, summons, race director notes, classifications): PDFs grouped by incident, decisions threaded as replies to summons, Rich key-value summary replies + "What it means" rules + **Penalty Points Tracker** updates | PDF / Media Group + Rich Table |
| **After F1 sessions** | Official Formula 1 YouTube **Session Highlights** only (`Race`, `Qualifying`, `Sprint`, `Sprint Qualifying` — F2/F3/F1 Academy/Sim Racing/Shorts/Podcasts excluded) with thumbnail preview | HTML + Link Preview |
| **Continuous** | **Live Channel Description** (`🟢 LIVE: <GP> <Session>` during sessions, `Next: <GP> in Nd · Leader: <CODE> <PTS> pts` otherwise) | `setChatDescription` |

## Loud vs Silent Rules & Quiet Hours

- **LOUD (normal notification):**
  - Qualifying Q3 & Sprint Qualifying SQ3
  - Sprint & Race results
  - Starting Grid (Sprint & Race)
  - Standings & Title Fight update reply
  - FIA penalty/infringement decisions (non-reprimand, non-NFA)
  - Pre-season testing daily summaries
  - F1 Race & Qualifying YouTube highlights
- **SILENT (`disable_notification=True`):**
  - Session reminders, LIVE edits, finished status, all stickers
  - Race week preview, track map, weather, Monday recap/countdown, weekly health
  - Q1, Q2, SQ1, SQ2, practice results, session recaps, deleted laps
  - All charts (position, tyre strategy, championship progression, speed trace), polls, teammate battles, penalty points tables, live description updates
  - FIA summons, race director notes, classifications, reprimands, no-further-action decisions
  - F1 Sprint & Sprint Qualifying YouTube highlights
  - Bot status error alerts (rate-limited to 1/hour per error type)
- **Quiet Hours (`23:00–07:00 EAT`):** Everything is forced **SILENT** except Race results, Sprint results, and Qualifying Q3/SQ3. Scheduled daily/weekly posts wait until `09:00 EAT`.

## Private Chat with @jaqcusf1bot

- `/start`, `/help`, `/menu` or any text opens a button menu: 🏁 Next race · 🏆 Standings (Drivers/Constructors) · 📋 Results (Race/Quali/Sprint) · 📅 Calendar (pages, tap a round for its sessions in EAT) · 📄 FIA (latest documents of the season) · 📊 Open Dashboard · ℹ️ Help. Every tap updates the same message; every screen has ⬅️ Back and 🏠 Menu.
- Typed `/next`, `/standings`, `/constructors`, `/results`, `/quali`, `/calendar`, `/driver VER` open the same screens.
- Owner only: `/status`, `/pause`, `/resume`, `/run`.

## Schedule

- **Cloudflare Worker cron** (`*/5 * * * *`) dispatches the short GitHub Actions job `.github/workflows/f1_bot.yml` (also startable by hand, or with `/run` by the owner).
- **Live Session Watcher:** a Cloudflare Durable Object alarm runs every 60 s from 75 min before a session until 15 min after it (pinned countdown/LIVE/finished, race control, pit stops, lead changes) and sleeps in between; at session end it dispatches `f1_bot.yml` for results, charts and FIA documents.
- **Watchdogs:** the Worker reports failing bot runs; `.github/workflows/heartbeat.yml` (every 30 min) reports a Worker that stopped ticking or cannot start runs (`GET /health`). Silent channel alerts, at most once per 6 h.
- **Telegram failures:** a post is never lost or doubled. Unclear answers are checked by message number on the next run and only sent again (marked ⏪) when certainly missing; posts older than 30 minutes are listed in one silent alert instead.
- **Fast-Run Source Gating:** Off-season runs skip unnecessary API calls (Calendar & Jolpica every 6h, YouTube every 60m, FIA every 30m, OpenF1 only within 6h after a session end), completing in under 15 seconds (and < 1s when cached).
- **Weekly Keepalive:** Every Monday, `last_run` updates in `state.json` even if nothing else changed so GitHub Actions never disables the scheduled workflow.
