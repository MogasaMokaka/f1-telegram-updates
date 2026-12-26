# Investigation: Why the Telegram Webhook Was Cleared — 2026-12-26

Phase 0 read-only investigation into why `getWebhookInfo` for `@jaqcusf1bot` returned `"url": ""` with `pending_update_count: 5` on 26 Dec 2026.

## 1. Repo & Code Audit

Searched `bot/`, `worker/src/`, `worker/scripts/`, `worker/test/`, `scripts/`, `tests/`, and `.github/workflows/`:

| Endpoint | Matches in Repo | Risk |
| :--- | :--- | :--- |
| `deleteWebhook` | **0** code matches (docs/reports only) | None |
| `getUpdates` | **0** code matches | None |
| `logOut` | **0** code matches | None |
| `drop_pending_updates` | `worker/scripts/setup_bot.mjs:49` (`false`) | None |
| `setWebhook` | `worker/scripts/setup_bot.mjs:49` (manual `--live --webhook` only) | Low — manual CLI only |

All `api.telegram.org` calls audited:
- `bot/telegram.py`: only `sendMessage`, `sendRichMessage`, `editMessageText`, `pinChatMessage`, `unpinChatMessage`, `sendDocument`, `sendMediaGroup`, `sendSticker`, `deleteMessage`, `sendPhoto`, `sendPoll`, `stopPoll`, `setChatDescription`, `getChat`.
- `bot/heartbeat_check.py`: `sendMessage` only.
- `worker/src/telegram.js`, `menu.js`, `delivery.js`: `sendRichMessage`, `sendMessage`, `editMessageText`, `answerCallbackQuery` only.
- `worker/src/index.js`: `savePreparedInlineMessage` only.
- `worker/src/scheduler.js`: `getWebhookInfo`, `sendMessage` only (Phase 1 adds auto-repair `setWebhook`).
- `.github/workflows/f1_bot.yml`: `sendMessage` only.

## 2. Other Local Projects Scan

Scanned for the first 10 characters of `TELEGRAM_BOT_TOKEN` (never printed):
- `C:\Users\mokaka\football-live` — 0 matches
- `C:\Users\mokaka\football-model` — 0 matches
- `C:\Users\mokaka\daily-motivation-bot` — 0 matches
- `C:\Users\mokaka\media-grab` — 0 matches
- `C:\Users\mokaka\Desktop` — 0 matches
- `C:\Users\mokaka\Downloads` — 0 matches

## 3. Most Likely Cause (Evidence)

No committed code in this repo, no GitHub Actions workflow (`f1_bot.yml`, `tests.yml`, `heartbeat.yml`, `pages.yml`), and no other project scanned on this PC contains `deleteWebhook`, `getUpdates`, or `logOut` with this bot token.

The webhook state returned on 26 Dec (`"url": ""`, `"allowed_updates": ["message", "callback_query"]`, `"pending_update_count": 5`) shows the webhook **had** previously been registered with `["message", "callback_query"]` (matching `setup_bot.mjs` prior to Phase 1) and was later cleared by an **external / uncommitted** call (e.g. an ad-hoc terminal command, `deleteWebhook`, `getUpdates`, or BotFather/manual test outside the repo).

## 4. Defense in Depth (Phase 1)

1. CI guard in `.github/workflows/tests.yml`: fail if any code outside `worker/scripts/setup_bot.mjs` and the `checkWebhookHealth` auto-repair in `worker/src/scheduler.js` contains `deleteWebhook`, `getUpdates`, `logOut`, or `setWebhook`.
2. Pytest safety guard in `tests/conftest.py`: strip `TELEGRAM_BOT_TOKEN` from `os.environ` during non-live pytest runs so tests can never hit the real bot token.
3. Auto-repair in `worker/src/scheduler.js` (`checkWebhookHealth`): if the webhook URL is empty or wrong, automatically call `setWebhook` once (same `TELEGRAM_WEBHOOK_SECRET`, all 4 `allowed_updates`), then post ONE silent `🛠 Bot status: webhook was cleared and has been restored` (max once per 6 h); alert on repair failure.

## 5. Verification & Closeout

*(Pending Phases 1–3)*
