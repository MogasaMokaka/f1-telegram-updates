// Phase 4: owner-only /status, /pause, /resume, /run.
import assert from "node:assert/strict";
import test from "node:test";
import { handleWebhookRequest } from "../src/index.js";
import { runLiveWatcherTick } from "../src/live_watcher.js";
import { PAUSE_KV_KEY, runScheduledTick, SKIP_RUN_KV_KEY } from "../src/scheduler.js";

const OWNER = 7001;
const NOW = Date.parse("2027-03-12T10:00:00Z");

function kv(initial = {}) {
  const m = new Map(Object.entries(initial));
  return { get: async (k) => (m.has(k) ? m.get(k) : null), put: async (k, v) => m.set(k, String(v)), delete: async (k) => m.delete(k), map: m };
}

function env(extra = {}) {
  return {
    TELEGRAM_BOT_TOKEN: "tg",
    TELEGRAM_CHANNEL_ID: "-100",
    TELEGRAM_WEBHOOK_SECRET: "hook",
    GITHUB_TOKEN: "gh",
    OWNER_ID: String(OWNER),
    ALERTS_KV: kv(),
    ...extra,
  };
}

function recorder({ runs = [], stateJson = null } = {}) {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    const u = String(url);
    calls.push({ url: u, body: init.body ? JSON.parse(init.body) : null });
    if (u.includes("api.telegram.org")) return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }));
    if (u.includes("/dispatches")) return new Response(null, { status: 204 });
    if (u.includes("/runs?")) return new Response(JSON.stringify({ workflow_runs: runs }));
    if (u.includes("raw.githubusercontent.com")) return stateJson ? new Response(JSON.stringify(stateJson)) : new Response("nf", { status: 404 });
    if (u.includes("/calendar.json")) return new Response(JSON.stringify({ season: "2027", events: [{ round: 1, name: "Bahrain Grand Prix", tbc: false, sessions: { fp1: { utc: "2027-03-12T11:30:00Z" } } }] }));
    return new Response("[]");
  };
  const tg = () => calls.filter((c) => c.url.includes("api.telegram.org"));
  return { calls, fetchImpl, tg };
}

function update(text, { from = OWNER, chatType = "private" } = {}) {
  return new Request("https://w/", {
    method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": "hook", "Content-Type": "application/json" },
    body: JSON.stringify({ message: { message_id: 5, text, from: { id: from }, chat: { id: from, type: chatType } } }),
  });
}

const reply = (rec) => {
  const t = rec.tg().at(-1)?.body;
  return t ? `${t.text || ""}${t.rich_message?.html || ""}` : null;
};

test("non-owners get nothing at all for owner commands", async () => {
  for (const cmd of ["/status", "/pause", "/resume", "/run"]) {
    const rec = recorder();
    const e = env();
    await handleWebhookRequest(update(cmd, { from: 999 }), e, { fetchImpl: rec.fetchImpl, nowMs: NOW });
    assert.equal(rec.calls.length, 0, `${cmd}: no reply, no GitHub call`);
    assert.equal(e.ALERTS_KV.map.size, 0);
  }
  // The owner, but in a group: also nothing.
  const rec = recorder();
  await handleWebhookRequest(update("/pause", { chatType: "group" }), env(), { fetchImpl: rec.fetchImpl, nowMs: NOW });
  assert.equal(rec.calls.length, 0);
  // No OWNER_ID configured: nobody is the owner.
  const rec2 = recorder();
  await handleWebhookRequest(update("/status"), env({ OWNER_ID: "" }), { fetchImpl: rec2.fetchImpl, nowMs: NOW });
  assert.equal(rec2.calls.length, 0);
});

test("/pause and /resume: KV flag, idempotent, resume asks for one skip run", async () => {
  const e = env();
  let rec = recorder();
  await handleWebhookRequest(update("/pause"), e, { fetchImpl: rec.fetchImpl, nowMs: NOW });
  assert.ok(e.ALERTS_KV.map.has(PAUSE_KV_KEY));
  assert.match(reply(rec), /Paused/);
  rec = recorder();
  await handleWebhookRequest(update("/pause"), e, { fetchImpl: rec.fetchImpl, nowMs: NOW + 1000 });
  assert.match(reply(rec), /Already paused/);
  rec = recorder();
  await handleWebhookRequest(update("/resume"), e, { fetchImpl: rec.fetchImpl, nowMs: NOW + 3600_000 });
  assert.ok(!e.ALERTS_KV.map.has(PAUSE_KV_KEY));
  assert.ok(e.ALERTS_KV.map.has(SKIP_RUN_KV_KEY));
  assert.match(reply(rec), /Resumed/);
  rec = recorder();
  await handleWebhookRequest(update("/resume"), e, { fetchImpl: rec.fetchImpl, nowMs: NOW + 3601_000 });
  assert.match(reply(rec), /Not paused/);
});

test("scheduler: no dispatch while paused; the first dispatch after resume is a skip run", async () => {
  const e = env({ ALERTS_KV: kv({ [PAUSE_KV_KEY]: JSON.stringify({ at: "2027-03-12T09:00:00Z" }) }) });
  let rec = recorder();
  const paused = await runScheduledTick(e, { fetchImpl: rec.fetchImpl, nowMs: NOW });
  assert.equal(paused.dispatched, false);
  assert.equal(rec.calls.filter((c) => c.url.includes("github")).length, 0);
  await e.ALERTS_KV.delete(PAUSE_KV_KEY);
  await e.ALERTS_KV.put(SKIP_RUN_KV_KEY, "{}");
  rec = recorder({ runs: [{ status: "completed", conclusion: "success", updated_at: new Date(NOW).toISOString() }] });
  const res = await runScheduledTick(e, { fetchImpl: rec.fetchImpl, nowMs: NOW, sleepImpl: async () => {} });
  assert.equal(res.dispatched, true);
  const d = rec.calls.find((c) => c.url.includes("/dispatches"));
  assert.deepEqual(d.body, { ref: "master", inputs: { skip_posts: "true" } });
  assert.ok(!e.ALERTS_KV.map.has(SKIP_RUN_KV_KEY));
  rec = recorder({ runs: [{ status: "completed", conclusion: "success", updated_at: new Date(NOW).toISOString() }] });
  await runScheduledTick(e, { fetchImpl: rec.fetchImpl, nowMs: NOW + 300_000, sleepImpl: async () => {} });
  assert.deepEqual(rec.calls.find((c) => c.url.includes("/dispatches")).body, { ref: "master" });
});

function memStorage() {
  const m = new Map();
  return { get: async (k) => structuredClone(m.get(k)), put: async (k, v) => m.set(k, structuredClone(v)), setAlarm: async () => {}, getAlarm: async () => null, m };
}

test("live watcher posts nothing while paused, and the skipped reminder never comes later", async () => {
  const e = env({ DATA_BASE_URL: "https://x/data" });
  await e.ALERTS_KV.put(PAUSE_KV_KEY, "{}");
  const storage = memStorage();
  const start = Date.parse("2027-03-12T11:30:00Z");
  let rec = recorder();
  const r = await runLiveWatcherTick(storage, e, { fetchImpl: rec.fetchImpl, nowMs: start - 30 * 60_000 });
  assert.ok(r.actions.includes("paused"));
  assert.ok(r.actions.includes("reminder_skipped_paused"));
  assert.equal(rec.tg().length, 0);
  await e.ALERTS_KV.delete(PAUSE_KV_KEY);
  rec = recorder();
  await runLiveWatcherTick(storage, e, { fetchImpl: rec.fetchImpl, nowMs: start - 20 * 60_000 });
  assert.equal(rec.tg().filter((c) => c.url.endsWith("/sendMessage")).length, 0, "skipped for good");
});

test("/run dispatches once and answers with the run link; refused while paused", async () => {
  const e = env();
  const rec = recorder({ runs: [{ status: "queued", created_at: new Date(NOW + 1000).toISOString(), html_url: "https://github.com/MogasaMokaka/f1-telegram-updates/actions/runs/123" }] });
  await handleWebhookRequest(update("/run"), e, { fetchImpl: rec.fetchImpl, nowMs: NOW, sleepImpl: async () => {} });
  assert.equal(rec.calls.filter((c) => c.url.includes("/dispatches")).length, 1);
  assert.match(reply(rec), /actions\/runs\/123/);
  await e.ALERTS_KV.put(PAUSE_KV_KEY, "{}");
  const rec2 = recorder();
  await handleWebhookRequest(update("/run"), e, { fetchImpl: rec2.fetchImpl, nowMs: NOW, sleepImpl: async () => {} });
  assert.equal(rec2.calls.filter((c) => c.url.includes("/dispatches")).length, 0);
  assert.match(reply(rec2), /paused/);
});

test("/status shows runs, sources, tick, live watcher, next session (EAT), paused, unconfirmed posts", async () => {
  const e = env({
    LIVE_WATCHER: {
      idFromName: () => "id",
      get: () => ({
        fetch: async () =>
          new Response(JSON.stringify({ ok: true, mode: "sleeping", nextAlarmMs: Date.parse("2027-02-24T05:45:00Z"), nextSession: { gpName: "Pre-Season Testing Day 1 (Sakhir)", sessionKey: "fp1", startIso: "2027-02-24T07:00:00.000Z" }, delivery: { checking: 0, unclear: 1, queued: 0 } })),
      }),
    },
  });
  await e.ALERTS_KV.put("health:tick", JSON.stringify({ lastTickAt: new Date(NOW - 120_000).toISOString(), lastDispatchOkAt: new Date(NOW - 120_000).toISOString() }));
  const rec = recorder({
    runs: [{ status: "completed", conclusion: "success", updated_at: new Date(NOW - 600_000).toISOString() }],
    stateJson: { source_status: { jolpica: { ok: true }, fia: { ok: false } }, pending_posts: [{ status: "checking" }, { status: "found" }] },
  });
  await handleWebhookRequest(update("/status"), e, { fetchImpl: rec.fetchImpl, nowMs: NOW });
  const html = reply(rec);
  for (const want of ["Bot status", "Paused", "no", "✅ success, 10 min ago", "fia ❌", "jolpica ✅", "Worker last tick", "2 min ago", "sleeping, next wake Wed 24 Feb 08:45 EAT", "Pre-Season Testing Day 1 (Sakhir) fp1 — Wed 24 Feb 10:00 EAT", "bot: 1 checking, 0 unclear", "live: 0 waiting, 1 unclear"]) {
    assert.ok(html.includes(want), `missing: ${want}`);
  }
  assert.ok(!html.includes("-100") && !html.includes(String(OWNER)), "no IDs in the reply");
});
