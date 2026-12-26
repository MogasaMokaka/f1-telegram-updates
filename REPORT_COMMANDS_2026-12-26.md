# Bot Commands Diagnosis Report — 2026-12-26

Phase 0 read-only diagnosis of why `@jaqcusf1bot` commands and button taps stopped working in private chat.

## 1. Exact Root Cause

1. **Primary cause — Telegram webhook URL is empty (`"url": ""`):**
   `getWebhookInfo` returned:
   ```json
   {
     "url": "",
     "has_custom_certificate": false,
     "pending_update_count": 5,
     "allowed_updates": ["message", "callback_query"]
   }
   ```
   Because Telegram has **no webhook URL set**, Telegram stopped forwarding all messages and button taps to the Worker (`5` updates queued pending).
2. **Webhook secret matches (not a 401 mismatch):**
   - `GET https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev/health` → `200 OK` (`ok: true`, cron ticking, dispatch ok, `liveWatcher` sleeping).
   - `POST /` with wrong `X-Telegram-Bot-Api-Secret-Token` → `401 Unauthorized`.
   - `POST /` with `.env`'s `TELEGRAM_WEBHOOK_SECRET` (noop update) → `200 OK`.
3. **All 6 Worker secrets are present** (`npx wrangler secret list`):
   `DISPATCH_SECRET`, `GITHUB_TOKEN`, `OWNER_ID`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`, `TELEGRAM_WEBHOOK_SECRET`.
4. **No monitoring for webhook health:**
   Neither the Worker cron nor `/health` nor `/status` checked `getWebhookInfo`, so a cleared/broken webhook went completely unnoticed while `/health` stayed `ok: true`.
5. **Missing `allowed_updates` entries in `worker/scripts/setup_bot.mjs`:**
   `setup_bot.mjs` line 49 passed `["message", "callback_query"]`, omitting `"inline_query"` and `"chosen_inline_result"`.

## 2. Checks Performed (All Healthy)

- **GitHub Pages JSON feeds (`DATA_BASE_URL`):** Verified live in Phase 0 (`calendar.json`, `next.json`, `standings.json`, `last_race.json`, `fia.json`).
- **`setMyCommands`:** Returns all 10 public commands (`menu`, `start`, `next`, `standings`, `constructors`, `results`, `quali`, `calendar`, `driver`, `help`).
- **`menu.js`:** `sendScreen()` and `editScreen()` already fall back from `sendRichMessage`/`editMessageText` to plain HTML on HTTP 400. All `callback_data` payloads are `< 64` bytes (`m:menu`, `m:help`, `m:st`, `nx`, `sd:d`, `sd:c`, `rs:r`, `rs:q`, `rs:s`, `cl:<p>`, `ce:<r>:<p>`, `fa:<p>`, `fd:<doc>:<p>`).
- **Worker commits since 21 Dec (`2e903e6`..`64aa95d`):** None broke command routing, `menu.js`, or `/health`. `telegram.js` intentionally skips plain fallback only on HTTP 429/5xx/network timeout to avoid duplicate posts; on 400 it falls back cleanly.
- **`BOT_USERNAME`:** `jaqcusf1bot` in `worker/wrangler.toml`.

## 3. Fixes Planned (Phase 1)

1. Add an hourly webhook self-check (`checkWebhookHealth`) in `worker/src/scheduler.js`:
   - Calls `getWebhookInfo` at most once per hour (stored in `ALERTS_KV` under `webhook:health`).
   - Alerts the channel silently (`🛠 Bot status: commands not reaching the Worker (<reason>)`) max once per 6 h if the URL is empty/wrong, a recent error (`last_error_date`) occurred, or `pending_update_count` keeps growing.
   - Exposed in `GET /health` and owner `/status` (no secrets).
2. Update `worker/scripts/setup_bot.mjs` to set `allowed_updates: ["message", "callback_query", "inline_query", "chosen_inline_result"]`.
3. Re-register the webhook with `setWebhook` using the matching `TELEGRAM_WEBHOOK_SECRET` and deploy via `cd worker && npm run deploy`.

## 4. Verification & Closeout

- **Phase 0 (diagnosis report):** commit `bc2192a`
- **Phase 1 (hourly webhook self-check, `/health` & `/status` webhook status, `inline_query`/`chosen_inline_result` allowed updates, Worker deployed, `setWebhook` re-run):** commit `b57ac29`
  - Live Worker Version ID: `b0e6570a-3d24-4ea5-9c63-5675bcf44fbf`
  - Live `getWebhookInfo`: `url` set to Worker URL, `pending_update_count: 0`, `allowed_updates: ["message", "inline_query", "chosen_inline_result", "callback_query"]`, no errors.
- **Phase 2 (E2E live test + regression test + `REGRESSIONS.md` row 50):** commit `192c43b`
  - Wrong secret → `HTTP 401`.
  - All 11 private-chat commands (`/start`, `/help`, `/menu`, `/next`, `/standings`, `/constructors`, `/results`, `/quali`, `/calendar`, `/driver ver`, `/status`) → `HTTP 200 OK` (created real messages `103–113`).
  - All 13 button taps (`nx`, `sd:d`, `sd:c`, `rs:r`, `rs:q`, `rs:s`, `cl:0`, `cl:1`, `ce:1:0`, `fa:0`, `m:help`, `m:st`, `m:menu`) → `HTTP 200 OK` (edited message `103` in place).
  - Cleanup: deleted all 13 messages (`102–114`, including start/end markers), `0` failures.
  - Permanent tests: `worker/test/webhook_commands.test.js` (`74 passed, 0 failed`), `pytest` (`151 passed, 2 skipped`).
- **Phase 3 (docs):** `AGENTS.md`, `HANDOVER.md`, and this report closed.
