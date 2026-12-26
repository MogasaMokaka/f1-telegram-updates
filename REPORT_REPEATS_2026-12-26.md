# Repeated Channel Posts Report — 2026-12-26

Phase 0 read-only diagnosis of repeated off-season posts between 2026-12-20 and 2026-12-26 (EAT = UTC+3).

## 1. Root Cause (Diagnosis Confirmed & Refined)

Your diagnosis is **confirmed**, with one specific refinement:
- The failing fetch was **`https://raw.githubusercontent.com/sportstimes/f1/main/_db/f1/2027.json` returning HTTP 503 (attempt 3/3)**, not Jolpica 429.
- The bug **predated** the 25 Dec audit commits: the first flip (`8290be2`, msgs `382–383`) occurred at `2026-12-25 09:46:15Z` (`12:46:15 EAT`), 20 minutes before `4a4d12f` (`10:06:41Z`).

Exact mechanism:
1. `bot/runner.py:435-456` fetches the calendar on **every 5-minute run**: `fetch_schedule_fn("current")` (2026) and `fetch_calendar_fn(2027)` (which calls Jolpica `2027.json` and `sportstimes` `2027.json`).
2. When `sportstimes` returns HTTP 503 (and Jolpica has no 2027 events yet), `fetch_calendar_fn(2027)` raises `F1DataError`. `runner.py:453-454` catches it and leaves `next_season_calendar = None`.
3. `bot/runner_helpers.py:121-136` `_resolve_active_calendar()` checks for any remaining event in the 2026 schedule (none — 2026 is over), sees `next_season_calendar` is `None`, and **falls back to `normalize_jolpica_schedule(current_schedule_raw)`** — returning the finished 2026 schedule.
4. `compute_calendar_hashes(active_cal)` (`bot/runner.py:555`) flips from the 2027 hash (`8e13b237...`) to the 2026 hash (`008c6084...`).
5. `bot/runner.py:2071-2087` (`# Calendar hash changed`) sees `cal_hash != state.calendar_hash` and `cal_struct_hash != state.calendar_structure_hash`, so it posts:
   - `format_next_race_post(current_schedule or active_cal, next_season_calendar, now=now_utc)` — because `next_season_calendar` is `None`, `bot/formatter.py:458-475` prints `"🏁 The 2026 F1 season is over."` + `"The 2027 F1 calendar is not yet published."`
   - `format_calendar_post(active_cal)` — prints the **2026** calendar table.
   - Then it overwrites `state.calendar_hash`, `state.calendar_structure_hash`, and `state.cached_active_calendar` with 2026.
6. 5 minutes later, `sportstimes` succeeds (HTTP 200), `active_cal` resolves back to 2027 (`8e13b237...`), and the exact same block fires again — posting the 2027 Bahrain `next_race` + 2027 `calendar` table (both **LOUD** outside quiet hours).
7. On every flip, `site/data/calendar.json`, `site/data/next.json`, and `site/data/manifest.json` also flipped between 2026 and 2027.

## 2. Every Channel Post Since 2026-12-20

| Msg ID | Time (EAT) | Commit | Run ID | Post Type | Mode / Notif | Why Sent | Action (Phase 1) |
| :---: | :--- | :---: | :---: | :--- | :---: | :--- | :--- |
| 381 | 2026-12-21 09:01:28 | `da556bf` | `50739482644` | `countdown` | FALLBACK/SILENT | Normal weekly Monday countdown | Keep |
| 382 | 2026-12-25 12:46:15 | `8290be2` | `51765189088` | `next_race` | RICH/LOUD | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong "2027 not yet published" | Delete |
| 383 | 2026-12-25 12:46:15 | `8290be2` | `51765189088` | `calendar` | RICH/LOUD | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong 2026 calendar | Delete |
| 384 | 2026-12-25 12:51:06 | `a3db600` | `51765809479` | `next_race` | RICH/LOUD | **Flip 2026→2027** (`sportstimes` recovered): first correct 2027 Bahrain post | **Keep** |
| 385 | 2026-12-25 12:51:06 | `a3db600` | `51765809479` | `calendar` | RICH/LOUD | **Flip 2026→2027** (`sportstimes` recovered): first correct 2027 calendar | **Keep** |
| 386 | 2026-12-25 15:01:15 | `03fbdf2` | `51781659192` | `next_race` | RICH/LOUD | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong repeat | Delete |
| 387 | 2026-12-25 15:01:15 | `03fbdf2` | `51781659192` | `calendar` | RICH/LOUD | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong repeat | Delete |
| 388 | 2026-12-25 15:05:58 | `db3f9b9` | `51782278152` | `next_race` | RICH/LOUD | **Flip 2026→2027** (`sportstimes` recovered): duplicate 2027 Bahrain | Delete |
| 389 | 2026-12-25 15:05:58 | `db3f9b9` | `51782278152` | `calendar` | RICH/LOUD | **Flip 2026→2027** (`sportstimes` recovered): duplicate 2027 calendar | Delete |
| 390 | 2026-12-25 19:26:12 | `1b075cc` | `51814218390` | `next_race` | RICH/LOUD | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong repeat | Delete |
| 391 | 2026-12-25 19:26:12 | `1b075cc` | `51814218390` | `calendar` | RICH/LOUD | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong repeat | Delete |
| 392 | 2026-12-25 19:30:58 | `20903b1` | `51814826226` | `next_race` | RICH/LOUD | **Flip 2026→2027** (`sportstimes` recovered): duplicate 2027 Bahrain | Delete |
| 393 | 2026-12-25 19:30:58 | `20903b1` | `51814826226` | `calendar` | RICH/LOUD | **Flip 2026→2027** (`sportstimes` recovered): duplicate 2027 calendar | Delete |
| 394 | 2026-12-25 23:21:11 | `f942044` | `51842639378` | `next_race` | RICH/SILENT | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong repeat (quiet hours) | Delete |
| 395 | 2026-12-25 23:21:11 | `f942044` | `51842639378` | `calendar` | RICH/SILENT | **Flip 2027→2026** (`sportstimes` HTTP 503): wrong repeat (quiet hours) | Delete |
| 396 | 2026-12-25 23:26:05 | `23546d7` | `51843234634` | `next_race` | RICH/SILENT | **Flip 2026→2027** (`sportstimes` recovered): duplicate 2027 Bahrain (quiet hours) | Delete |
| 397 | 2026-12-25 23:26:05 | `23546d7` | `51843234634` | `calendar` | RICH/SILENT | **Flip 2026→2027** (`sportstimes` recovered): duplicate 2027 calendar (quiet hours) | Delete |

No other post types were repeated in the channel since 2026-12-20. (`380` was sent prior to 2026-12-20.)

## 3. Other Flip-Flops Found

1. **Channel description (`bot/runner.py:2557-2590`)**:
   - On `b14b2c2` (`2026-12-24 09:15:21Z`, run `51553462935`), Jolpica returned HTTP 530 (Cloudflare Error 1033). `fetch_driver_standings_fn()` swallowed `F1DataError`, leaving `leader_code=None`, so `channel_description` dropped `· Leader: ANT 442 pts` and then added it back 5 minutes later (`0689301`).
   - On every 2027→2026 calendar flip (`8290be2`, `03fbdf2`, `1b075cc`, `f942044`), `channel_description` dropped `· Next: Bahrain GP (Sprint) in 77d` and then added it back 5 minutes later.
2. **Site exports (`site/data/calendar.json`, `site/data/next.json`)**:
   - Flipped back and forth between 2026 and 2027 on every calendar flip.
3. **Calendar source check cadence**:
   - `bot/runner.py:435` fetches `sportstimes` every 5 minutes instead of reusing cached calendar on failure (and `fetch_season_calendar` hits both Jolpica and `sportstimes` every run).

## 4. Audit of 25 Dec Commits (`4a4d12f`, `8e364c4`, `64aa95d`)

Places where a fetch that previously returned empty/partial data now raises `F1DataError`:

| Commit | Location | Change | Downstream Effect | Can Repeat / Flip-Flop? |
| :---: | :--- | :--- | :--- | :---: |
| `4a4d12f` | `bot/extras.py` `fetch_season_all_races_and_qualis()` | Raises `F1DataError` on failed page or empty/incomplete payload (previously returned `[], []` or partial `(races, [])`) | Caught in `bot/runner.py` export block; logs warning and skips export instead of wiping `season_stats.json` to zeros | No |
| `4a4d12f` | `bot/extras.py` `fetch_season_round_results_cached()` | New helper; raises `F1DataError` if any required round fails or is empty | Caught in `bot/runner.py` export block; rate-limited `export_skipped` alert | No |
| `4a4d12f` | `bot/extras.py` `fetch_per_round_driver_standings()` | Raises `F1DataError` on failed/empty round (previously returned `[]`) | Caught in `bot/runner.py` export block; preserves last good standings export | No |
| `4a4d12f` | `bot/extras.py` `fetch_per_round_constructor_standings()` | Raises `F1DataError` on failed/empty round (previously returned `[]`) | Caught in `bot/runner.py` export block; preserves last good standings export | No |
| `8e364c4` | `bot/state.py` `is_newer_round()` | Added `min_season` guard; does not raise | Prevents reposting 2026 finale after 2027 rollover | No (prevents repeats) |
| `64aa95d` | `bot/runner.py`, `bot/openf1_hook.py` | DO ownership yield & `date_end` respect | No new raises | No |

None of the 25 Dec audit error-raising changes caused the repeat posts; the calendar flip-flop was already present in `bot/runner.py` and `bot/runner_helpers.py`.

## 5. Phase 1 Channel Deletions

Deleted **14** repeated/wrong messages via `bot.telegram.delete_message` (all verified `ok=True`, `failed=0`):
- **Wrong 2027→2026 flips deleted (8):** `382`, `383`, `386`, `387`, `390`, `391`, `394`, `395`
- **Duplicate 2026→2027 flips deleted (6):** `388`, `389`, `392`, `393`, `396`, `397`
- **Kept (first correct copies):** `384` (`next_race` — 2027 Bahrain GP), `385` (`calendar` — 2027 calendar table)
- **Untouched:** `381` (weekly countdown), all earlier results, standings, FIA docs, season review, and pinned messages.

## 6. Fixes Applied

All items closed:
- **Phase 0 (diagnosis report):** commit `571b713`
- **Phase 1 (channel cleanup — 14 repeats deleted, kept `384` & `385`):** commit `f2d02de`
- **Phase 2 (root-cause fixes):** commit `b1b8c19`
  - Per-season cache `cached_season_calendars` + `resolve_active_calendar_with_source`: never falls back to an older finished season; failed/partial fetch is never treated as a calendar change.
  - Fixed source priority in `fetch_season_calendar` (full Jolpica >= 18 events, else `sportstimes`).
  - Source-agnostic `calendar_events_signature`: source switches with identical rounds/dates/sprint flags never post.
  - Off-season calendar/next-race updates are silent and rate-limited to max 1 per 24 h (`last_calendar_post_at`).
  - `format_next_race_post` receives the known next season calendar instead of `None` when active.
  - `channel_description` never drops `· Leader:` when Jolpica driver standings fail transiently.
  - General 7-day content-hash dedup safety net (`recent_post_hashes`, pruned after 14 days).
- **Phase 3 (tests, replay & `REGRESSIONS.md` rows 47–49):** commit `68cb1dd`
  - 48h (576 × 5-min runs) flaky 2027 fetch test: 0 posts, stable `calendar_hash`.
  - Real calendar change (round moved): 1 silent update + 24h cooldown enforced.
  - Source switch with identical events: 0 posts.
  - Rollover simulations (`2027-02-24`, `2027-03-12`, `2027-03-14`): all passed.
  - Dec 20–26 failure sequence replay: 0 repeat posts, leader description preserved.
- **Phase 4 (docs update):** `AGENTS.md`, `HANDOVER.md`, and this report closed.
