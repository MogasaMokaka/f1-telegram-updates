/**
 * Cloudflare Worker entrypoint for @jaqcusf1bot Telegram webhook commands.
 */

import { handleCommand, parseCommand } from "./commands.js";
import { sendRichOrHtml } from "./telegram.js";

export const RATE_LIMIT_MAX_REQUESTS = 20;
export const RATE_LIMIT_WINDOW_MS = 60_000;

/** @type {Map<string, number[]>} */
const userTimestamps = new Map();

export function resetRateLimiter() {
  userTimestamps.clear();
}

/**
 * Constant-time string equality check for webhook secret validation.
 */
export function timingSafeEqualStr(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const enc = new TextEncoder();
  const ba = enc.encode(a);
  const bb = enc.encode(b);
  if (ba.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < ba.length; i += 1) {
    diff |= ba[i] ^ bb[i];
  }
  return diff === 0;
}

/**
 * Allow up to RATE_LIMIT_MAX_REQUESTS commands per user per 60s window.
 */
export function checkRateLimit(userId, nowMs = Date.now()) {
  const key = String(userId);
  const cutoff = nowMs - RATE_LIMIT_WINDOW_MS;
  const prev = (userTimestamps.get(key) || []).filter((ts) => ts > cutoff);
  if (prev.length >= RATE_LIMIT_MAX_REQUESTS) {
    userTimestamps.set(key, prev);
    return false;
  }
  prev.push(nowMs);
  userTimestamps.set(key, prev);

  // Prevent unbounded isolate memory growth
  if (userTimestamps.size > 2000) {
    for (const [k, list] of userTimestamps.entries()) {
      const fresh = list.filter((ts) => ts > cutoff);
      if (fresh.length === 0) userTimestamps.delete(k);
    }
  }
  return true;
}

/**
 * Core request handler (injectable fetchImpl & nowMs for unit tests).
 */
export async function handleWebhookRequest(
  request,
  env,
  { fetchImpl = fetch, nowMs = Date.now() } = {}
) {
  if (request.method !== "POST") {
    return new Response("Method Not Allowed", { status: 405 });
  }

  const expectedSecret = env?.TELEGRAM_WEBHOOK_SECRET;
  const providedSecret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
  if (!expectedSecret || !providedSecret || !timingSafeEqualStr(providedSecret, expectedSecret)) {
    return new Response("Unauthorized", { status: 401 });
  }

  let update;
  try {
    update = await request.json();
  } catch {
    return new Response("Bad Request", { status: 400 });
  }

  const message = update?.message;
  if (!message || typeof message.text !== "string") {
    return new Response("OK", { status: 200 });
  }

  const chatType = message.chat?.type;
  if (chatType !== "private" && chatType !== "group" && chatType !== "supergroup") {
    return new Response("OK", { status: 200 });
  }

  const parsed = parseCommand(message.text, env?.BOT_USERNAME || "jaqcusf1bot");
  if (!parsed) {
    return new Response("OK", { status: 200 });
  }

  const userId = message.from?.id ?? message.chat?.id;
  if (userId != null && !checkRateLimit(userId, nowMs)) {
    return new Response("OK", { status: 200 });
  }

  try {
    const reply = await handleCommand(parsed.command, parsed.args, env, {
      fetchImpl,
      nowMs,
      chatType,
    });
    if (!reply) {
      return new Response("OK", { status: 200 });
    }
    const replyTo = chatType === "private" ? null : message.message_id;
    await sendRichOrHtml(
      env,
      message.chat.id,
      {
        text: reply.text,
        richHtml: reply.richHtml,
        replyToMessageId: replyTo,
        replyMarkup: reply.replyMarkup || null,
        command: parsed.command,
      },
      fetchImpl
    );
  } catch (err) {
    console.error("Command error:", err);
  }

  return new Response("OK", { status: 200 });
}

export default {
  async fetch(request, env) {
    return handleWebhookRequest(request, env);
  },
};
