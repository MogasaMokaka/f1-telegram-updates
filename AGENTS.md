# AGENTS.md: working rules for any AI agent in this repo

These rules apply to every coding agent (Claude, Gemini, Codex, ...). `HANDOVER.md` is the technical map; `README.md` lists what is posted and when.

## Permission and way of working
- You have permission to run everything yourself: commands, installs, scripts, tests, `npm run deploy`, `wrangler secret put`, `gh` commands, git commit/push, and the channel edits a task asks for. Do not stop to ask for routine steps.
- **Dry-run, simulate or replay first; go live second.** `python -m bot.main --run --dry-run`, `--simulate "<time>"`, `--replay <from> <to> --dry-run`, `node scripts/setup_bot.mjs` (rehearsal), heartbeat `workflow_dispatch` with `dry_run=true`. Never post test noise in the channel.
- If you find something else broken, fix it directly and list **every** change in plain words in your final summary.
- Before every commit run all checks and fix every failure:
  `ruff check`, `ruff format --check`, `mypy bot`, `pytest`, `cd worker && npm test` (runs ALL `worker/test/*.test.js`).
- Commit each logical step separately with a clear message. Automated `state.json` commits stay `[skip ci]`.
  Never push a `[skip ci]` commit as the newest commit on top of code or `site/` changes: GitHub then skips every workflow for that push (tests AND the Pages deploy). Push the change first, or run `gh workflow run pages.yml`.
- Every bug fix gets a row in `tests/REGRESSIONS.md` naming its guarding test (CI fails if that test is renamed or removed).
- **Deploy the Worker only with `cd worker && npm run deploy`.** It runs every test first and refuses to deploy when one fails. Never run `wrangler deploy` directly. No deploys while a session is live.
- **Webhook & secret verification.** After any webhook or secret change, run the end-to-end command test (wrong secret must return 401; right secret must answer every command and button tap). Only `worker/scripts/setup_bot.mjs --live --webhook` (and the Worker's hourly `checkWebhookHealth` auto-repair) may call `setWebhook`. Never call `deleteWebhook`, `getUpdates`, or `logOut` with this bot's token.
- 100% free: no paid plans. Workers Free: 10 ms CPU, 50 subrequests per run (the live watcher keeps 40), KV 1,000 writes/day: never write KV per button tap or per live tick (the cron writes one health record per 5-min tick).

## Secrets and privacy
- Never print, log or commit a token, chat ID, user ID or secret. `.env` stays untracked. Check `git status` before every push; the repo is public.
- Secrets live only in GitHub Secrets, Cloudflare Worker secrets and the local `.env`. Docs name secrets, never their values.

## Data rules
- **Strict per season.** A season-X item only ever uses season-X data (standings, stats, charts, FIA car-number map). Never fall back to X-1. Clients (Worker, Mini App) never map car numbers themselves: they show the exported fields.
- **Failed fetches keep last good data.** A failed or partial fetch keeps the last good saved data and never causes a post or a state flip. Never fall back to an older, finished season once a newer season's calendar is known.
- **FIA identity dedup.** One FIA document = `season|gp-slug|doc:N`. A renamed URL is recorded silently; a changed PDF text posts one silent `🔄 Updated:` reply, never a re-post. Decisions with several rulings show every ruling, and "What it means" follows the final one (`rejected`, `not admissible`, `dismissed`, `no further action` are a "no").

## Posting rules
- **No duplicate posts, ever.** Every Telegram answer is ok / retry (429, never connected) / unknown (5xx, timeout, lost answer) / refused. Only "retry" is sent again blindly. An "unknown" post is kept as `checking` and looked for by message number (`bot/delivery.py`, `worker/src/delivery.js`); it is sent again (with ⏪) only when certainly not in the channel, never when unclear. Posts older than 30 minutes are listed, not resent.
- Edits are always safe to repeat; "message is not modified" is a success.
- **Loud vs silent** (see README): only the big moments notify. **Quiet hours 23:00–07:00 EAT**: everything silent except Race, Sprint and Q3/SQ3 results.
- **Alerts go to the channel, silent** (`🛠 Bot status: ...`), rate-limited. The two watchdogs never report the same problem: the Worker cron reports failing bot runs; `heartbeat.yml` reports a Worker that is not ticking, not answering `/health`, or cannot dispatch.
- While the owner has paused the bot (`/pause`), nothing is posted and nothing is alerted; what happened meanwhile is skipped for good (`/resume` triggers one `--skip-posts` run).

## AI agent rules

- Read this file first. Before changing code, read the files you will change and their tests, and say in one line what you found.
- Run `scripts/verify.ps1` (Windows) or `scripts/verify.sh` before every PR and paste its PASS/FAIL table, with the line `verify: PASS`, in the PR and in the final report. A PR without a full PASS is not ready. `-Quick` runs lint and tests only and is not enough for a PR.
- Full verify runs: ruff, format, mypy, pytest, the Worker tests and `python -m bot.main --run --dry-run`. It stops at the first failure and sends nothing.
- Never claim a check passed that you did not run.
- Never print, log or commit secrets. Dry-run before anything goes live.
- If you find something else broken, fix it and list every change in plain words.
