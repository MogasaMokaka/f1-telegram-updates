/**
 * Cloudflare Worker entrypoint for @jaqcusf1bot:
 * - POST /             -> Telegram webhook commands (secret_token validated)
 * - POST /api/share    -> savePreparedInlineMessage (initData HMAC validated)
 * - GET/POST /api/alerts -> user favourite driver alert prefs in KV (initData HMAC validated)
 * - POST /dispatch     -> Protected manual trigger/test endpoint for f1_bot.yml (X-Dispatch-Secret)
 * - scheduled()        -> Every-5-min cron trigger + 20-min heartbeat monitor for f1_bot.yml
 */

import { validateTelegramInitData } from "./auth.js";
import { handleCommand, parseCommand } from "./commands.js";
import { ensureLiveWatcherArmed, LiveWatcherDO } from "./live_watcher.js";
import {
  checkWebhookHealth,
  DISPATCH_STALE_MINUTES,
  dispatchFailing,
  HEARTBEAT_KV_KEY,
  readHealth,
  readWebhookHealth,
  resetHeartbeatCooldown,
  runScheduledTick,
  TICK_STALE_MINUTES,
} from "./scheduler.js";
import { sendRichOrHtml } from "./telegram.js";
import { buildStatus, handleOwnerCommand, isOwner, OWNER_COMMANDS } from "./owner.js";
import { handleMenuCallback, handleMenuMessage } from "./menu.js";

export { LiveWatcherDO };

export const RATE_LIMIT_MAX_REQUESTS = 20;
export const RATE_LIMIT_WINDOW_MS = 60_000;

/** @type {Map<string, number[]>} */
const userTimestamps = new Map();
/** @type {Map<string, number[]>} */
const alertsUserTimestamps = new Map();

export function resetRateLimiter() {
  userTimestamps.clear();
  alertsUserTimestamps.clear();
}

export function checkAlertsRateLimit(userId, nowMs = Date.now()) {
  const key = String(userId);
  const cutoff = nowMs - RATE_LIMIT_WINDOW_MS;
  const prev = (alertsUserTimestamps.get(key) || []).filter((ts) => ts > cutoff);
  if (prev.length >= RATE_LIMIT_MAX_REQUESTS) {
    alertsUserTimestamps.set(key, prev);
    return false;
  }
  prev.push(nowMs);
  alertsUserTimestamps.set(key, prev);
  if (alertsUserTimestamps.size > 2000) {
    for (const [k, list] of alertsUserTimestamps.entries()) {
      const fresh = list.filter((ts) => ts > cutoff);
      if (fresh.length === 0) alertsUserTimestamps.delete(k);
    }
  }
  return true;
}

const VALID_FAV_DRIVER_RE = /^[A-Za-z0-9 .'\-]{1,40}$/;
export function normalizeFavDriver(raw) {
  if (raw == null || raw === "") return null;
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (!VALID_FAV_DRIVER_RE.test(trimmed)) return undefined;
  return trimmed;
}

const SHARE_KINDS = Object.freeze({
  standings: { cmd: "standings", title: "F1 Driver Standings", startapp: "standings" },
  constructors: { cmd: "constructors", title: "F1 Constructor Standings", startapp: "standings" },
  results: { cmd: "results", title: "F1 Latest Race Results", startapp: "results" },
  quali: { cmd: "quali", title: "F1 Qualifying Results", startapp: "results" },
  next: { cmd: "next", title: "F1 Next Race", startapp: "next" },
  calendar: { cmd: "calendar", title: "F1 Calendar", startapp: "calendar" },
});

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

  if (userTimestamps.size > 2000) {
    for (const [k, list] of userTimestamps.entries()) {
      const fresh = list.filter((ts) => ts > cutoff);
      if (fresh.length === 0) userTimestamps.delete(k);
    }
  }
  return true;
}

function corsHeaders(env, request) {
  const allowed = env?.ALLOWED_ORIGIN || "https://mogasamokaka.github.io";
  const reqOrigin = request.headers.get("Origin") || "";
  const origin = reqOrigin === allowed || reqOrigin.startsWith("http://localhost")
    ? reqOrigin
    : allowed;
  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Telegram-Init-Data",
    "Access-Control-Max-Age": "86400",
    Vary: "Origin",
  };
}

function jsonResponse(payload, status, headers = {}) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...headers },
  });
}

async function handleApiShare(request, env, { fetchImpl = fetch, nowMs = Date.now() } = {}) {
  const cors = corsHeaders(env, request);
  if (request.method === "OPTIONS") {
    return new Response(null, { status: 204, headers: cors });
  }
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method Not Allowed" }, 405, cors);
  }

  try {
    let body;
    try {
      body = await request.json();
    } catch {
      return jsonResponse({ ok: false, error: "Invalid JSON" }, 400, cors);
    }

    const initData = request.headers.get("X-Telegram-Init-Data") || body?.initData || "";
    const auth = await validateTelegramInitData(initData, env?.TELEGRAM_BOT_TOKEN || "", {
      nowSeconds: Math.floor(nowMs / 1000),
    });
    if (!auth.valid || !auth.user?.id) {
      return jsonResponse({ ok: false, error: auth.error || "Unauthorized" }, 401, cors);
    }

    const kind = String(body?.kind || "standings").toLowerCase();
    const spec = SHARE_KINDS[kind] || SHARE_KINDS.standings;
    const cmd = spec.cmd;
    // Always render server-side from exported JSON; ignore caller-supplied richHtml, title, and startapp.
    const rendered = await handleCommand(cmd, "", env, { fetchImpl, nowMs, chatType: "group" });
    const richHtml = rendered?.richHtml || "<p>🏎 F1 Updates</p>";
    const title = spec.title;
    const startapp = spec.startapp;
    const directLink = `${(env?.MINI_APP_DIRECT_LINK || "https://t.me/jaqcusf1bot/dashboard").replace(/\?.*$/, "")}?startapp=${encodeURIComponent(startapp)}&mode=fullscreen`;
    const preparedPayload = {
      user_id: auth.user.id,
      result: {
        type: "article",
        id: `f1-${cmd}-${nowMs}-${Math.floor(Math.random() * 10000)}`,
        title: title || "F1 Updates",
        input_message_content: {
          rich_message: {
            html: richHtml,
          },
        },
        reply_markup: {
          inline_keyboard: [[{ text: "📊 Open F1 Dashboard", url: directLink }]],
        },
      },
      allow_user_chats: true,
      allow_bot_chats: false,
      allow_group_chats: true,
      allow_channel_chats: true,
    };

    const res = await fetchImpl(
      `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/savePreparedInlineMessage`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(preparedPayload),
      }
    );
    const tgJson = await res.json().catch(() => ({}));
    if (!res.ok || !tgJson.ok || !tgJson.result?.id) {
      console.error("savePreparedInlineMessage failed:", res.status, tgJson);
      return jsonResponse(
        { ok: false, error: tgJson.description || `Telegram HTTP ${res.status}` },
        502,
        cors
      );
    }
    return jsonResponse(
      { ok: true, id: tgJson.result.id },
      200,
      { ...cors, "Cache-Control": "no-store" }
    );
  } catch (err) {
    console.error("handleApiShare error:", err);
    return jsonResponse(
      { ok: false, error: err instanceof Error ? err.message : "Share failed" },
      500,
      cors
    );
  }
}

async function handleApiAlerts(request, env, { nowMs = Date.now() } = {}) {
  const cors = corsHeaders(env, request);
  if (request.method === "OPTIONS") {
    return new Response(null, { status: 204, headers: cors });
  }

  let body = null;
  if (request.method === "POST") {
    try {
      body = await request.json();
    } catch {
      return jsonResponse({ ok: false, error: "Invalid JSON" }, 400, cors);
    }
  } else if (request.method !== "GET") {
    return jsonResponse({ ok: false, error: "Method Not Allowed" }, 405, cors);
  }

  const initData = request.headers.get("X-Telegram-Init-Data") || body?.initData || "";
  const auth = await validateTelegramInitData(initData, env?.TELEGRAM_BOT_TOKEN || "", {
    nowSeconds: Math.floor(nowMs / 1000),
  });
  if (!auth.valid || !auth.user?.id) {
    return jsonResponse({ ok: false, error: auth.error || "Unauthorized" }, 401, cors);
  }

  if (!checkAlertsRateLimit(auth.user.id, nowMs)) {
    return jsonResponse({ ok: false, error: "Too many requests" }, 429, cors);
  }

  const kv = env?.ALERTS_KV;
  if (!kv) {
    return jsonResponse({ ok: false, error: "Alerts storage not configured" }, 503, cors);
  }

  const kvKey = `user:${auth.user.id}`;
  const existingRaw = await kv.get(kvKey);
  const existing = existingRaw ? JSON.parse(existingRaw) : { enabled: false, favourite_driver: null };
  if (request.method === "GET") {
    return jsonResponse(
      {
        ok: true,
        enabled: Boolean(existing.enabled),
        favourite_driver: existing.favourite_driver || null,
      },
      200,
      cors
    );
  }

  const enabled = Boolean(body?.enabled);
  const favDriver = normalizeFavDriver(body?.favourite_driver);
  if (favDriver === undefined) {
    return jsonResponse({ ok: false, error: "Invalid favourite_driver" }, 400, cors);
  }
  if (!enabled) {
    if (existingRaw !== null) {
      await kv.delete(kvKey);
    }
    return jsonResponse({ ok: true, enabled: false, favourite_driver: favDriver }, 200, cors);
  }

  // Skip unchanged KV writes to protect the 1,000 writes/day Free tier quota.
  if (Boolean(existing.enabled) === true && (existing.favourite_driver || null) === favDriver) {
    return jsonResponse({ ok: true, enabled: true, favourite_driver: favDriver, unchanged: true }, 200, cors);
  }

  const record = {
    user_id: auth.user.id,
    enabled: true,
    favourite_driver: favDriver,
    updated_at: new Date(nowMs).toISOString(),
  };
  await kv.put(kvKey, JSON.stringify(record));
  return jsonResponse({ ok: true, enabled: true, favourite_driver: favDriver }, 200, cors);
}

async function handleManualDispatch(
  request,
  env,
  { fetchImpl = fetch, sleepImpl, nowMs = Date.now() } = {}
) {
  if (request.method !== "POST") {
    return jsonResponse({ ok: false, error: "Method Not Allowed" }, 405);
  }
  const expectedSecret = env?.DISPATCH_SECRET;
  if (!expectedSecret) {
    console.error("[dispatch] DISPATCH_SECRET is not configured");
    return jsonResponse({ ok: false, error: "Server misconfigured" }, 500);
  }
  const providedSecret = request.headers.get("X-Dispatch-Secret") || "";
  if (!providedSecret || !timingSafeEqualStr(providedSecret, expectedSecret)) {
    console.warn("[dispatch] Unauthorized /dispatch attempt");
    return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
  }

  const url = new URL(request.url);
  if (url.searchParams.get("reset_heartbeat") === "1") {
    const resetRes = await resetHeartbeatCooldown(env);
    return jsonResponse(resetRes, resetRes.ok ? 200 : 503);
  }

  const dryRun = url.searchParams.get("dry_run") === "1";
  const forceHeartbeat = url.searchParams.get("force_heartbeat") === "1";
  const skipDispatch = url.searchParams.get("skip_dispatch") === "1";

  try {
    const result = await runScheduledTick(env, {
      source: "manual",
      dryRun,
      forceHeartbeat,
      skipDispatch,
      fetchImpl,
      ...(sleepImpl ? { sleepImpl } : {}),
      nowMs,
    });
    return jsonResponse(result, 200);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    console.error(`[dispatch] Manual dispatch failed: ${message}`);
    return jsonResponse({ ok: false, error: message }, 502);
  }
}

async function handleLiveStatus(request, env) {
  const expectedSecret = env?.DISPATCH_SECRET;
  if (!expectedSecret) {
    return jsonResponse({ ok: false, error: "Server misconfigured" }, 500);
  }
  const providedSecret = request.headers.get("X-Dispatch-Secret") || "";
  if (!providedSecret || !timingSafeEqualStr(providedSecret, expectedSecret)) {
    return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
  }
  if (!env?.LIVE_WATCHER) {
    return jsonResponse({ ok: false, error: "LIVE_WATCHER binding not configured" }, 503);
  }
  const id = env.LIVE_WATCHER.idFromName("global");
  const stub = env.LIVE_WATCHER.get(id);
  const url = new URL(request.url);
  const isTick = request.method === "POST" && url.searchParams.get("tick") === "1";
  const res = await stub.fetch(
    isTick ? "https://live-watcher/tick" : "https://live-watcher/status",
    { method: isTick ? "POST" : "GET" }
  );
  const data = await res.json().catch(() => ({ ok: false, error: "Invalid DO response" }));
  return jsonResponse(data, res.status);
}

/** Live watcher alarm/mode, read without running a tick. */
export async function liveWatcherInfo(env) {
  if (!env?.LIVE_WATCHER) return null;
  try {
    const stub = env.LIVE_WATCHER.get(env.LIVE_WATCHER.idFromName("global"));
    const res = await stub.fetch("https://live-watcher/alarm", { method: "GET" });
    return await res.json();
  } catch {
    return null;
  }
}

/**
 * Build the public health report: times and ok/false only, never secrets or IDs.
 */
export async function buildHealth(env, nowMs = Date.now()) {
  const h = await readHealth(env);
  const wh = await readWebhookHealth(env);
  const ageMin = (iso) => (iso ? Math.floor((nowMs - Date.parse(iso)) / 60_000) : null);
  const tickAge = ageMin(h.lastTickAt);
  const okAge = ageMin(h.lastDispatchOkAt);
  const live = await liveWatcherInfo(env);
  let workerAlertAt = null;
  try {
    const raw = env?.ALERTS_KV ? await env.ALERTS_KV.get(HEARTBEAT_KV_KEY) : null;
    workerAlertAt = raw && Number.isFinite(Number(raw)) ? new Date(Number(raw)).toISOString() : null;
  } catch {
    workerAlertAt = null;
  }
  const tickOk = tickAge !== null && tickAge < TICK_STALE_MINUTES;
  const dispatchOk = Boolean(h.paused) || (!dispatchFailing(h) && okAge !== null && okAge < DISPATCH_STALE_MINUTES);
  const liveOk = Boolean(live?.ok) && live.nextAlarmMs != null && live.nextAlarmMs > nowMs - 5 * 60_000;
  return {
    ok: tickOk && dispatchOk && liveOk,
    now: new Date(nowMs).toISOString(),
    paused: Boolean(h.paused),
    cron: { ok: tickOk, lastTickAt: h.lastTickAt || null, ageMin: tickAge },
    dispatch: {
      ok: dispatchOk,
      lastOkAt: h.lastDispatchOkAt || null,
      ageMin: okAge,
      lastErrorAt: h.lastDispatchErrorAt || null,
      lastError: dispatchFailing(h) ? h.lastDispatchError || "error" : null,
    },
    liveWatcher: {
      ok: liveOk,
      mode: live?.mode || null,
      nextAlarmAt: live?.nextAlarmMs != null ? new Date(live.nextAlarmMs).toISOString() : null,
      lastTickAt: live?.lastTickAt || null,
      nextSession: live?.nextSession ? { name: `${live.nextSession.gpName} ${live.nextSession.sessionKey}`, startAt: live.nextSession.startIso } : null,
      delivery: live?.delivery || null,
    },
    webhook: {
      ok: wh.ok === undefined ? null : Boolean(wh.ok),
      checkedAt: wh.checkedAt || null,
      urlSet: wh.urlSet ?? null,
      urlMatches: wh.urlMatches ?? null,
      pendingCount: wh.pendingCount ?? null,
      lastErrorAt: wh.lastErrorAt || null,
      issue: wh.issue || null,
    },
    workerWatchdogAlertAt: workerAlertAt,
  };
}

let _healthCache = null;

async function handleHealth(request, env, nowMs) {
  if (request.method !== "GET") return new Response("Method Not Allowed", { status: 405 });
  // In-memory 60s cache (caches.default is a no-op on *.workers.dev).
  if (_healthCache && nowMs - _healthCache.at < 60_000 && _healthCache.env === env) {
    return _healthCache.res.clone();
  }
  const cache = typeof caches !== "undefined" ? caches.default : null;
  const cacheKey = new Request("https://health.cache/f1-health");
  if (cache) {
    const hit = await cache.match(cacheKey).catch(() => null);
    if (hit) return hit;
  }
  const body = await buildHealth(env, nowMs);
  const res = new Response(JSON.stringify(body), {
    status: body.ok ? 200 : 503,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "max-age=60" },
  });
  _healthCache = { at: nowMs, env, res: res.clone() };
  if (cache) await cache.put(cacheKey, res.clone()).catch(() => {});
  return res;
}

/**
 * Core request router (injectable fetchImpl & nowMs for unit tests).
 */
export async function handleWebhookRequest(
  request,
  env,
  { fetchImpl = fetch, sleepImpl, nowMs = Date.now() } = {}
) {
  const url = new URL(request.url);
  if (url.pathname === "/health") {
    return handleHealth(request, env, nowMs);
  }
  if (url.pathname === "/dispatch") {
    return handleManualDispatch(request, env, { fetchImpl, sleepImpl, nowMs });
  }
  if (url.pathname === "/live/status") {
    return handleLiveStatus(request, env);
  }
  if (url.pathname === "/api/share") {
    return handleApiShare(request, env, { fetchImpl, nowMs });
  }
  if (url.pathname === "/api/alerts") {
    return handleApiAlerts(request, env, { nowMs });
  }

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

  // Button taps in the private-chat menu.
  const cq = update?.callback_query;
  if (cq) {
    try {
      const owner = String(cq.from?.id ?? "") === String(env?.OWNER_ID || "-") && cq.message?.chat?.type === "private";
      await handleMenuCallback(cq, env, {
        fetchImpl,
        nowMs,
        owner,
        ownerStatus: owner ? () => buildStatus(env, { fetchImpl, nowMs, liveInfo: liveWatcherInfo }) : null,
      });
    } catch (err) {
      console.error("Menu callback error:", err instanceof Error ? err.message : err);
    }
    return new Response("OK", { status: 200 });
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
  const isPrivate = chatType === "private";
  if (!parsed && !isPrivate) {
    return new Response("OK", { status: 200 });
  }

  // Owner controls: anyone else gets no answer at all (nothing reveals that they exist).
  if (parsed && OWNER_COMMANDS.has(parsed.command)) {
    if (!isOwner(env, message)) return new Response("OK", { status: 200 });
    try {
      const reply = await handleOwnerCommand(parsed.command, env, { fetchImpl, nowMs, sleepImpl, liveInfo: liveWatcherInfo });
      if (reply) {
        await sendRichOrHtml(env, message.chat.id, { text: reply.text, richHtml: reply.richHtml || null, command: parsed.command }, fetchImpl);
      }
    } catch (err) {
      console.error("Owner command error:", err instanceof Error ? err.message : err);
    }
    return new Response("OK", { status: 200 });
  }

  // Private chat: the button menu (typed commands open the same screens as a new message).
  if (isPrivate) {
    const owner = isOwner(env, message);
    try {
      const handled = await handleMenuMessage(message, parsed, env, {
        fetchImpl,
        nowMs,
        owner,
        ownerStatus: owner ? () => buildStatus(env, { fetchImpl, nowMs, liveInfo: liveWatcherInfo }) : null,
      });
      if (handled || !parsed) return new Response("OK", { status: 200 });
    } catch (err) {
      console.error("Menu error:", err instanceof Error ? err.message : err);
      return new Response("OK", { status: 200 });
    }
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
  async scheduled(controller, env, ctx) {
    const scheduledAt = new Date(controller.scheduledTime || Date.now()).toISOString();
    console.log(`[cron] Fired cron="${controller.cron}" scheduledTime=${scheduledAt}`);
    ctx.waitUntil(
      Promise.all([
        runScheduledTick(env, { source: "cron" }),
        ensureLiveWatcherArmed(env),
        checkWebhookHealth(env).catch((err) => {
          console.error(`[webhook] Self-check failed: ${err instanceof Error ? err.message : err}`);
        }),
      ]).catch((err) => {
        console.error(`[cron] Scheduled tick failed: ${err instanceof Error ? err.message : err}`);
        throw err;
      })
    );
  },
};
