/**
 * Never lose or double a live-watcher post when Telegram fails (same rules as bot/delivery.py).
 *
 * Every Telegram answer is one of four kinds:
 * - ok
 * - retry:   certainly NOT posted (429): wait retry_after, then send.
 * - unknown: 5xx, timeout, network error or unreadable answer: it MAY be in the channel.
 * - refused: Telegram said no: dropped.
 *
 * Posts go through an outbox kept in the Durable Object state (`state.delivery`).
 * An unknown post becomes "checking" with its full text. About a minute later the watcher looks
 * for it: channel message numbers have no gaps, so it can only be one of the numbers after the
 * newest one known when it was sent. Each number is looked at by forwarding it silently to the
 * owner's private chat (OWNER_ID) and deleting the copy at once. Found = done. Certainly not there
 * = sent again with ⏪. Unclear = never sent again, one silent channel alert.
 * Posts older than 30 minutes are never sent again: they are listed in one silent alert.
 * Outages: one silent "🛠 Telegram not answering" after 5 minutes, one "✅ back" on recovery.
 */

const TELEGRAM_API_BASE = "https://api.telegram.org";

export const OUTAGE_ALERT_AFTER_MS = 5 * 60_000;
export const OUTAGE_NEW_AFTER_MS = 15 * 60_000;
export const CHECK_AFTER_MS = 60_000;
export const TOO_OLD_MS = 30 * 60_000;
export const RETRY_WAIT_MS = [15_000, 30_000, 60_000];
export const PROBES_PER_TICK = 6; // up to 2 subrequests each (forward + delete)
export const PROBE_MAX = 15;
export const PROBE_STOP_EMPTY = 3;
const KEEP_KNOWN = 60;
const KEEP_DONE_MS = 6 * 60 * 60_000;

/** One Telegram call, classified. Never throws. */
export async function tgSend(env, method, payload, fetchImpl) {
  const token = env?.TELEGRAM_BOT_TOKEN;
  if (!token) return { ok: false, kind: "refused", error: "TELEGRAM_BOT_TOKEN not configured" };
  let res;
  try {
    res = await fetchImpl(`${TELEGRAM_API_BASE}/bot${token}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    // Our own per-tick subrequest cap: the call never left the Worker.
    if (/Subrequest budget/i.test(msg)) return { ok: false, kind: "retry", local: true, retryAfterMs: 60_000, error: msg };
    // A Worker cannot tell "never connected" from "lost answer": treat as unknown.
    return { ok: false, kind: "unknown", error: msg };
  }
  const body = await res.json().catch(() => null);
  if (body && res.ok && body.ok) {
    return { ok: true, kind: "ok", messageId: body.result?.message_id ?? null, result: body.result };
  }
  const desc = String(body?.description || `HTTP ${res.status}`);
  if (desc.toLowerCase().includes("message is not modified")) {
    return { ok: true, kind: "ok", notModified: true };
  }
  if (res.status === 429) {
    const ra = Number(body?.parameters?.retry_after);
    return { ok: false, kind: "retry", retryAfterMs: Number.isFinite(ra) ? ra * 1000 : 30_000, error: desc };
  }
  if (res.status >= 500 || !body) return { ok: false, kind: "unknown", error: desc, status: res.status };
  return { ok: false, kind: "refused", error: desc, status: res.status };
}

export function emptyDelivery() {
  return { outbox: [], down: null, knownIds: [], seq: 0 };
}

export function normalizeDelivery(d) {
  const x = d && typeof d === "object" ? d : {};
  return {
    outbox: Array.isArray(x.outbox) ? x.outbox : [],
    down: x.down || null,
    knownIds: Array.isArray(x.knownIds) ? x.knownIds : [],
    seq: Number(x.seq || 0),
  };
}

/** Normalized first line (tags, entities, emoji, ⏪ removed) used to recognise a post. */
export function firstLineKey(text) {
  const s = String(text || "")
    .replace(/<br\s*\/?>|<\/(p|h[1-6]|tr|div|li)>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"');
  for (const line of s.split("\n")) {
    const norm = (line.toLowerCase().match(/[\p{L}\p{N}_]+/gu) || []).join(" ");
    if (norm.length >= 4) return norm.slice(0, 48);
  }
  return "";
}

function matches(item, body) {
  const key = firstLineKey(item.text);
  if (!key) return false;
  const hay = (String(body || "").replace(/<[^>]+>/g, "").toLowerCase().match(/[\p{L}\p{N}_]+/gu) || []).join(" ");
  return hay.includes(key);
}

export function markLate(text) {
  const t = String(text || "");
  if (t.trimStart().startsWith("⏪")) return t;
  return `⏪ ${t}`;
}

function eatHHMM(ms) {
  const d = new Date(ms + 3 * 3600_000);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
}

function remember(d, id) {
  if (id == null) return;
  d.knownIds.push(Number(id));
  if (d.knownIds.length > KEEP_KNOWN) d.knownIds = d.knownIds.slice(-KEEP_KNOWN);
}

function label(item) {
  const first = String(item.text || "")
    .replace(/<[^>]+>/g, "")
    .split("\n")
    .map((l) => l.trim())
    .find(Boolean);
  return (first || "post").slice(0, 80).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/**
 * ctx = { env, fetchImpl, channelId, nowMs, d (delivery state), actions, alerts: [] }
 * Alerts are collected in ctx.alerts and sent by flushAlerts() (one message per kind per tick).
 */
async function sendAlert(ctx, text) {
  const r = await tgSend(
    ctx.env,
    "sendMessage",
    { chat_id: ctx.channelId, text, parse_mode: "HTML", disable_notification: true, link_preview_options: { is_disabled: true } },
    ctx.fetchImpl
  );
  if (r.ok) remember(ctx.d, r.messageId);
  return r;
}

async function noteFailure(ctx, error) {
  const d = ctx.d;
  const now = ctx.nowMs;
  if (d.down && now - d.down.last > OUTAGE_NEW_AFTER_MS) d.down = null; // a new outage
  d.down = { since: now, alerted: false, ...(d.down || {}), last: now, error: String(error || "").slice(0, 160) };
  ctx.changed = true;
  if (!d.down.alerted && now - d.down.since >= OUTAGE_ALERT_AFTER_MS) {
    const r = await sendAlert(
      ctx,
      `🛠 <b>Bot status:</b> Telegram not answering the live watcher since ${eatHHMM(d.down.since)} EAT. Posts wait and are checked; nothing is doubled.`
    );
    if (r.ok) d.down.alerted = true;
  }
}

async function noteOk(ctx) {
  const d = ctx.d;
  if (!d.down) return;
  const down = d.down;
  d.down = null;
  ctx.changed = true;
  if (down.alerted || down.last - down.since >= OUTAGE_ALERT_AFTER_MS) {
    await sendAlert(
      ctx,
      `✅ <b>Bot status:</b> Telegram is answering the live watcher again (${eatHHMM(down.since)}–${eatHHMM(down.last)} EAT).`
    );
  }
}

async function attempt(ctx, item, text) {
  const r = await tgSend(
    ctx.env,
    "sendMessage",
    {
      chat_id: ctx.channelId,
      text,
      parse_mode: "HTML",
      disable_notification: Boolean(item.silent),
      link_preview_options: { is_disabled: true },
    },
    ctx.fetchImpl
  );
  if (r.ok) {
    remember(ctx.d, r.messageId);
    await noteOk(ctx);
  } else if (r.kind !== "refused" && !r.local) {
    await noteFailure(ctx, r.error);
  }
  return r;
}

/**
 * Post a message to the channel. Returns { ok, messageId } or { pending: true } (kept in the
 * outbox: waiting for retry or being checked) or { ok: false } (refused).
 * slot: optional { statusKey, stage, lastEditMin } for the pinned status message.
 */
export async function post(ctx, text, { silent = true, slot = null, tag = "post" } = {}) {
  if (ctx.paused) return { ok: false, skipped: true }; // owner /pause: skipped for good
  const d = ctx.d;
  const item = {
    id: `${ctx.nowMs.toString(36)}${(d.seq++).toString(36)}`,
    text,
    silent,
    slot,
    tag,
    at: ctx.nowMs,
    status: "queued",
    tries: 0,
    afterId: d.knownIds.length ? Math.max(...d.knownIds) : 0,
  };
  ctx.changed = true;
  // While Telegram is down, the post waits its turn behind the others (keeps the order).
  if (d.down && d.outbox.some((x) => x.status === "queued")) {
    d.outbox.push(item);
    return { pending: true, id: item.id };
  }
  const r = await attempt(ctx, item, text);
  if (r.ok) return { ok: true, messageId: r.messageId };
  if (r.kind === "refused") return { ok: false, error: r.error };
  if (r.kind === "retry") {
    item.next = ctx.nowMs + r.retryAfterMs;
  } else {
    item.status = "checking";
  }
  item.tries = 1;
  d.outbox.push(item);
  return { pending: true, id: item.id };
}

async function probe(ctx, id) {
  const owner = ctx.env?.OWNER_ID;
  if (!owner) return "unclear";
  const r = await tgSend(
    ctx.env,
    "forwardMessage",
    { chat_id: owner, from_chat_id: ctx.channelId, message_id: id, disable_notification: true },
    ctx.fetchImpl
  );
  if (r.ok) {
    if (r.messageId != null) {
      await tgSend(ctx.env, "deleteMessage", { chat_id: owner, message_id: r.messageId }, ctx.fetchImpl);
    }
    const m = r.result || {};
    return { found: m.text || m.caption || JSON.stringify(m.rich_message || m.poll || {}) };
  }
  if (/message to forward not found|MESSAGE_ID_INVALID/i.test(r.error || "")) return "absent";
  if (r.kind === "retry" || r.kind === "unknown") return "down";
  if (/can't be forwarded/i.test(r.error || "")) return { found: "" };
  return "unclear";
}

/**
 * Work through the outbox: send what waits, look for what is unclear.
 * onPosted(item, messageId) is called when a post is known to be in the channel.
 */
export async function processOutbox(ctx, onPosted = async () => {}) {
  const d = ctx.d;
  if (!d.outbox.length) return;
  let probes = PROBES_PER_TICK;
  // Numbers already looked at: found ones keep their first line (a message does not move),
  // empty ones only until this tick posts something (a new post takes the next free number).
  d.seen = d.seen && typeof d.seen === "object" ? d.seen : {};
  let emptyNow = new Set();
  const look = async (id) => {
    if (d.seen[id] !== undefined) return { found: d.seen[id] };
    if (emptyNow.has(id)) return "absent";
    if (probes <= 0) return null;
    probes -= 1;
    const p = await probe(ctx, id);
    if (p === "absent") emptyNow.add(id);
    else if (p && typeof p === "object") {
      d.seen[id] = String(p.found || "").replace(/<[^>]+>/g, "").split("\n")[0].slice(0, 200);
      const keys = Object.keys(d.seen);
      if (keys.length > 60) delete d.seen[keys[0]];
    }
    return p;
  };
  const tooOld = [];
  const unclear = [];
  for (const item of d.outbox) {
    if (["done", "dropped", "unclear"].includes(item.status)) continue;
    const age = ctx.nowMs - item.at;
    if (item.status === "queued") {
      if (item.next && item.next > ctx.nowMs) continue;
      if (age > TOO_OLD_MS) {
        item.status = "dropped";
        tooOld.push(label(item));
        ctx.changed = true;
        continue;
      }
      const late = item.tries > 0 && age > 120_000;
      const r = await attempt(ctx, item, late ? markLate(item.text) : item.text);
      if (r.ok) emptyNow = new Set();
      item.tries += 1;
      ctx.changed = true;
      if (r.ok) {
        item.status = "done";
        item.messageId = r.messageId;
        await onPosted(item, r.messageId);
      } else if (r.kind === "retry") {
        item.next = ctx.nowMs + r.retryAfterMs;
      } else if (r.kind === "unknown") {
        item.status = "checking";
        item.checkFrom = ctx.nowMs;
        item.afterId = item.afterId || (d.knownIds.length ? Math.max(...d.knownIds) : 0);
      } else {
        item.status = "dropped";
      }
      if (!r.ok) break; // keep the order: nothing else goes out while Telegram fails
      continue;
    }
    // checking
    if (ctx.nowMs - (item.checkFrom || item.at) < CHECK_AFTER_MS) continue;
    if (!item.afterId || !ctx.env?.OWNER_ID) {
      item.status = "unclear";
      unclear.push(label(item));
      ctx.changed = true;
      continue;
    }
    item.cursor = item.cursor || item.afterId;
    item.looked = item.looked || 0;
    item.empty = item.empty || 0;
    let verdict = null;
    while (item.looked < PROBE_MAX) {
      item.cursor += 1;
      if (d.knownIds.includes(item.cursor)) {
        item.empty = 0;
        continue;
      }
      const p = await look(item.cursor);
      if (p === null) {
        item.cursor -= 1; // out of lookups for this tick
        break;
      }
      item.looked += 1;
      ctx.changed = true;
      if (p === "down") {
        item.cursor -= 1;
        item.looked -= 1;
        verdict = "down";
        break;
      }
      if (p === "unclear") {
        verdict = "unclear";
        break;
      }
      if (p === "absent") {
        item.empty += 1;
        if (item.empty >= PROBE_STOP_EMPTY) {
          verdict = "absent";
          break;
        }
        continue;
      }
      item.empty = 0;
      if (matches(item, p.found)) {
        verdict = "found";
        break;
      }
    }
    if (verdict === "down") {
      await noteFailure(ctx, "the channel could not be checked");
      break;
    }
    if (!verdict && item.looked >= PROBE_MAX) verdict = "unclear";
    if (!verdict) break; // out of probes for this tick
    if (verdict === "found") {
      item.status = "done";
      item.messageId = item.cursor;
      remember(d, item.cursor);
      await onPosted(item, item.cursor);
    } else if (verdict === "absent") {
      if (age > TOO_OLD_MS) {
        item.status = "dropped";
        tooOld.push(label(item));
      } else {
        item.status = "queued";
        item.tries = Math.max(item.tries, 1);
        item.at = item.at; // keeps its age: ⏪ on resend
        item.next = 0;
        item.cursor = 0;
        item.looked = 0;
        item.empty = 0;
        const r = await attempt(ctx, item, markLate(item.text));
      if (r.ok) emptyNow = new Set();
        if (r.ok) {
          item.status = "done";
          item.messageId = r.messageId;
          await onPosted(item, r.messageId);
        } else if (r.kind === "unknown") {
          item.status = "checking";
          item.checkFrom = ctx.nowMs;
          item.afterId = d.knownIds.length ? Math.max(...d.knownIds) : item.afterId;
        } else if (r.kind === "retry") {
          item.next = ctx.nowMs + r.retryAfterMs;
        } else {
          item.status = "dropped";
        }
      }
    } else {
      item.status = "unclear";
      unclear.push(label(item));
    }
    ctx.changed = true;
  }
  if (tooOld.length || unclear.length) {
    const lines = ["🛠 <b>Bot status:</b> live watcher, after a Telegram problem"];
    if (unclear.length) lines.push("Could not confirm (not sent again, to avoid a double post):", ...unclear.map((x) => `• ${x}`));
    if (tooOld.length) lines.push("Not sent again (older than 30 min):", ...tooOld.map((x) => `• ${x}`));
    await sendAlert(ctx, lines.join("\n"));
  }
  // Forget finished items after a while.
  const before = d.outbox.length;
  d.outbox = d.outbox.filter((x) => !(["done", "dropped", "unclear"].includes(x.status) && ctx.nowMs - x.at > KEEP_DONE_MS));
  if (d.outbox.length !== before) ctx.changed = true;
}

/** True while something still waits or is being checked (the watcher then wakes every minute). */
export function outboxBusy(d) {
  return Boolean(d?.outbox?.some((x) => x.status === "queued" || x.status === "checking")) || Boolean(d?.down);
}

export function outboxCounts(d) {
  const c = { checking: 0, unclear: 0, queued: 0 };
  for (const x of d?.outbox || []) if (x.status in c) c[x.status] += 1;
  return c;
}
