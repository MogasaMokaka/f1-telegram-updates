// Sets the bot's command menus and (optionally) the webhook. Rehearsal unless --live.
//
//   node scripts/setup_bot.mjs              show what would be set
//   node scripts/setup_bot.mjs --live       setMyCommands (public list + owner-only list in the owner's chat)
//   node scripts/setup_bot.mjs --live --webhook
//                                           also setWebhook with allowed_updates message + callback_query
//
// Reads TELEGRAM_BOT_TOKEN, OWNER_ID and TELEGRAM_WEBHOOK_SECRET from ../.env. Never prints them.
import { readFileSync } from "node:fs";
import { BOT_COMMANDS_LIST } from "../src/commands.js";

const env = Object.fromEntries(
  readFileSync(new URL("../../.env", import.meta.url), "utf8")
    .split(/\r?\n/)
    .filter((l) => /^[A-Z_]+=/.test(l))
    .map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1).trim()])
);
const live = process.argv.includes("--live");
const withWebhook = process.argv.includes("--webhook");
const WORKER_URL = "https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev/";

export const OWNER_EXTRA = [
  { command: "status", description: "Owner: bot status" },
  { command: "pause", description: "Owner: pause all posting" },
  { command: "resume", description: "Owner: resume posting" },
  { command: "run", description: "Owner: start one bot run" },
];

async function call(method, payload) {
  const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await res.json().catch(() => ({}));
  console.log(`${method}: ${body.ok ? "ok" : `FAILED ${body.description || res.status}`}`);
  return body.ok;
}

const plan = [
  ["setMyCommands", { commands: BOT_COMMANDS_LIST }],
  ["setMyCommands", { commands: BOT_COMMANDS_LIST, scope: { type: "all_private_chats" } }],
];
if (env.OWNER_ID) {
  plan.push(["setMyCommands", { commands: [...BOT_COMMANDS_LIST, ...OWNER_EXTRA], scope: { type: "chat", chat_id: Number(env.OWNER_ID) } }]);
}
if (withWebhook) {
  if (!env.TELEGRAM_WEBHOOK_SECRET) throw new Error("TELEGRAM_WEBHOOK_SECRET missing in .env");
  plan.push(["setWebhook", { url: WORKER_URL, secret_token: env.TELEGRAM_WEBHOOK_SECRET, allowed_updates: ["message", "callback_query", "inline_query", "chosen_inline_result"], drop_pending_updates: false }]);
}

for (const [method, payload] of plan) {
  const shown = { ...payload, ...(payload.secret_token ? { secret_token: "***" } : {}), ...(payload.scope?.chat_id ? { scope: { type: "chat", chat_id: "<owner>" } } : {}) };
  if (!live) {
    console.log(`[rehearsal] ${method} ${JSON.stringify({ ...shown, commands: shown.commands?.map((c) => c.command) })}`);
    continue;
  }
  await call(method, payload);
}
