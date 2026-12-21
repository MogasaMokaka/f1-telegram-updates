// Phase 3: Worker tick/dispatch health, GET /health, and the split between the two watchdogs.
import assert from "node:assert/strict";
import test from "node:test";
import { buildHealth, handleWebhookRequest } from "../src/index.js";
import {
  HEALTH_KV_KEY,
  HEARTBEAT_KV_KEY,
  PAUSE_KV_KEY,
  runScheduledTick,
  shortError,
} from "../src/scheduler.js";

function kv(initial = {}) {
  const m = new Map(Object.entries(initial));
  const kvo = {
    writes: 0,
    get: async (k) => (m.has(k) ? m.get(k) : null),
    put: async (k, v) => {
      kvo.writes += 1;
      m.set(k, String(v));
    },
    delete: async (k) => m.delete(k),
    map: m,
  };
  return kvo;
}

function liveStub(nextAlarmMs, mode = "sleeping") {
  return {
    idFromName: () => "id",
    get: () => ({
      fetch: async (url) => {
        assert.ok(String(url).endsWith("/alarm"), "health never runs a tick");
        return new Response(JSON.stringify({ ok: true, nextAlarmMs, mode, lastTickAt: null, nextSession: { gpName: "Pre-Season Testing Day 1 (Sakhir)", sessionKey: "fp1", startIso: "2027-02-24T07:00:00.000Z" }, delivery: { checking: 0, unclear: 0, queued: 0 } }));
      },
    }),
  };
}

const NOW = Date.parse("2027-03-14T12:00:00Z");
const baseEnv = (extra = {}) => ({ GITHUB_TOKEN: "gh-secret-token", TELEGRAM_BOT_TOKEN: "tg", TELEGRAM_CHANNEL_ID: "-100", ...extra });

function github({ runs = [], dispatchStatus = 204, listStatus = 200 } = {}) {
  return async (url, init) => {
    const u = String(url);
    if (u.includes("/runs?")) {
      if (listStatus !== 200) return new Response(JSON.stringify({ message: "Bad credentials", documentation_url: "x" }), { status: listStatus });
      return new Response(JSON.stringify({ workflow_runs: runs }), { status: 200 });
    }
    if (u.includes("/dispatches")) return new Response(dispatchStatus === 204 ? null : "{\"message\":\"nope\"}", { status: dispatchStatus });
    if (u.includes("api.telegram.org")) return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }));
    throw new Error(`unexpected ${u} ${init?.method}`);
  };
}

const okRun = (minAgo) => ({ status: "completed", conclusion: "success", updated_at: new Date(NOW - minAgo * 60_000).toISOString() });

test("a cron tick writes ONE health record (tick + dispatch time)", async () => {
  const store = kv();
  await runScheduledTick(baseEnv({ ALERTS_KV: store }), { fetchImpl: github({ runs: [okRun(3)] }), nowMs: NOW, sleepImpl: async () => {} });
  assert.equal(store.writes, 1);
  const h = JSON.parse(store.map.get(HEALTH_KV_KEY));
  assert.equal(h.lastTickAt, new Date(NOW).toISOString());
  assert.equal(h.lastDispatchOkAt, new Date(NOW).toISOString());
});

test("expired GitHub token: error recorded without secrets, /health says dispatch false", async () => {
  const store = kv();
  const env = baseEnv({ ALERTS_KV: store, LIVE_WATCHER: liveStub(NOW + 3600_000) });
  await assert.rejects(runScheduledTick(env, { fetchImpl: github({ listStatus: 401 }), nowMs: NOW }));
  const h = JSON.parse(store.map.get(HEALTH_KV_KEY));
  assert.equal(h.lastDispatchError, "HTTP 401 Bad credentials");
  assert.ok(!JSON.stringify(h).includes("gh-secret-token"));
  const health = await buildHealth(env, NOW + 60_000);
  assert.equal(health.ok, false);
  assert.equal(health.cron.ok, true);
  assert.equal(health.dispatch.ok, false);
  assert.equal(health.dispatch.lastError, "HTTP 401 Bad credentials");
});

test("Worker watchdog stays quiet while dispatch itself fails (heartbeat.yml owns that)", async () => {
  const store = kv({ [HEALTH_KV_KEY]: JSON.stringify({ lastDispatchErrorAt: new Date(NOW - 300_000).toISOString(), lastDispatchError: "HTTP 403" }) });
  const res = await runScheduledTick(baseEnv({ ALERTS_KV: store }), { fetchImpl: github({ runs: [okRun(90)] }), nowMs: NOW, sleepImpl: async () => {} });
  assert.equal(res.heartbeat.reason, "dispatch_failing_owned_by_heartbeat_yml");
  assert.equal(res.heartbeat.alerted, false);
  assert.equal(store.map.get(HEARTBEAT_KV_KEY), undefined);
});

test("paused: no dispatch, no heartbeat alert, tick still recorded", async () => {
  const store = kv({ [PAUSE_KV_KEY]: JSON.stringify({ at: "x" }) });
  const res = await runScheduledTick(baseEnv({ ALERTS_KV: store }), {
    fetchImpl: async () => {
      throw new Error("no GitHub call while paused");
    },
    nowMs: NOW,
  });
  assert.equal(res.reason, "paused");
  assert.equal(res.dispatched, false);
  assert.equal(JSON.parse(store.map.get(HEALTH_KV_KEY)).paused, true);
});

test("GET /health: times and ok flags only, no secrets; stale tick = 503", async () => {
  const store = kv({
    [HEALTH_KV_KEY]: JSON.stringify({ lastTickAt: new Date(NOW - 120_000).toISOString(), lastDispatchOkAt: new Date(NOW - 120_000).toISOString() }),
  });
  const env = baseEnv({ ALERTS_KV: store, LIVE_WATCHER: liveStub(Date.parse("2027-02-24T05:45:00Z") + 100 * 86400_000) });
  const res = await handleWebhookRequest(new Request("https://w/health"), env, { nowMs: NOW });
  assert.equal(res.status, 200);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.cron.ageMin, 2);
  assert.equal(body.liveWatcher.ok, true);
  assert.deepEqual(body.liveWatcher.nextSession, { name: "Pre-Season Testing Day 1 (Sakhir) fp1", startAt: "2027-02-24T07:00:00.000Z" });
  const raw = JSON.stringify(body);
  for (const secret of ["gh-secret-token", "-100", "tg"]) assert.ok(!raw.includes(`"${secret}"`), secret);

  const stale = await handleWebhookRequest(new Request("https://w/health"), env, { nowMs: NOW + 25 * 60_000 });
  assert.equal(stale.status, 503);
  assert.equal((await stale.json()).cron.ok, false);
  assert.equal((await handleWebhookRequest(new Request("https://w/health", { method: "POST" }), env, { nowMs: NOW })).status, 405);
});

test("shortError keeps only status + GitHub message", () => {
  assert.equal(shortError(new Error('GitHub dispatch returned HTTP 401: {"message":"Bad credentials","documentation_url":"https://docs"}')), "HTTP 401 Bad credentials");
  assert.equal(shortError(new Error("fetch failed Bearer abc123")), "fetch failed Bearer ***");
});
