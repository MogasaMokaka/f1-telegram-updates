import assert from "node:assert/strict";
import test from "node:test";

import { handleWebhookRequest } from "../src/index.js";
import {
  HEARTBEAT_KV_KEY,
  dispatchWorkflow,
  runScheduledTick,
} from "../src/scheduler.js";

function makeMockKV(initial = {}) {
  const store = new Map(Object.entries(initial));
  return {
    store,
    async get(key) {
      return store.has(key) ? store.get(key) : null;
    },
    async put(key, value) {
      store.set(key, String(value));
    },
    async delete(key) {
      store.delete(key);
    },
  };
}

function baseEnv(kv = makeMockKV()) {
  return {
    GITHUB_OWNER: "MogasaMokaka",
    GITHUB_REPO: "f1-telegram-updates",
    WORKFLOW_FILE: "f1_bot.yml",
    GITHUB_REF: "master",
    GITHUB_TOKEN: "ghp_test_token",
    DISPATCH_SECRET: "super-secret-dispatch-token",
    TELEGRAM_BOT_TOKEN: "123456:TEST_TOKEN",
    TELEGRAM_CHANNEL_ID: "-1001234567890",
    ALERTS_KV: kv,
  };
}

test("runScheduledTick dispatches when no run is active and latest success is recent", async () => {
  const nowMs = Date.parse("2026-12-10T17:00:00Z");
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({ url, method: init.method || "GET", body: init.body });
    if (url.includes("/runs?")) {
      return new Response(
        JSON.stringify({
          workflow_runs: [
            {
              id: 101,
              status: "completed",
              conclusion: "success",
              updated_at: "2026-12-10T16:55:30Z",
            },
          ],
        }),
        { status: 200 }
      );
    }
    if (url.includes("/dispatches")) {
      return new Response(null, { status: 204 });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const res = await runScheduledTick(baseEnv(), {
    source: "cron",
    fetchImpl,
    sleepImpl: async () => {},
    nowMs,
  });

  assert.equal(res.ok, true);
  assert.equal(res.skipped, false);
  assert.equal(res.dispatched, true);
  assert.equal(res.dispatch.status, 204);
  assert.equal(res.heartbeat.stale, false);
  assert.equal(res.heartbeat.alerted, false);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].method, "POST");
  assert.deepEqual(JSON.parse(calls[1].body), { ref: "master" });
});

test("runScheduledTick skips dispatch and heartbeat when a run is in_progress or queued", async () => {
  const nowMs = Date.parse("2026-12-10T17:30:00Z");
  for (const activeStatus of ["in_progress", "queued"]) {
    const calls = [];
    const fetchImpl = async (url, init = {}) => {
      calls.push({ url, method: init.method || "GET" });
      if (url.includes("/runs?")) {
        return new Response(
          JSON.stringify({
            workflow_runs: [
              {
                id: 202,
                status: activeStatus,
                conclusion: null,
                created_at: "2026-12-10T17:00:00Z",
              },
              {
                id: 201,
                status: "completed",
                conclusion: "success",
                updated_at: "2026-12-10T16:00:00Z", // 90m ago, but watcher is active!
              },
            ],
          }),
          { status: 200 }
        );
      }
      throw new Error(`Should not call ${url}`);
    };

    const res = await runScheduledTick(baseEnv(), {
      source: "cron",
      fetchImpl,
      sleepImpl: async () => {},
      nowMs,
    });

    assert.equal(res.ok, true);
    assert.equal(res.skipped, true);
    assert.equal(res.reason, "active_run");
    assert.equal(res.activeRun.id, 202);
    assert.equal(res.activeRun.status, activeStatus);
    assert.equal(res.dispatched, false);
    assert.equal(res.heartbeat.checked, false);
    assert.equal(res.heartbeat.reason, "run_in_progress");
    assert.equal(calls.length, 1);
  }
});

test("dispatchWorkflow retries up to 3 times with exponential backoff and succeeds", async () => {
  const sleeps = [];
  let attempts = 0;
  const fetchImpl = async () => {
    attempts += 1;
    if (attempts < 4) {
      return new Response("upstream error", { status: 502 });
    }
    return new Response(null, { status: 204 });
  };

  const res = await dispatchWorkflow(baseEnv(), {
    source: "cron",
    fetchImpl,
    sleepImpl: async (ms) => {
      sleeps.push(ms);
    },
    nowMs: Date.parse("2026-12-10T17:00:00Z"),
  });

  assert.equal(res.ok, true);
  assert.equal(res.attempt, 4);
  assert.deepEqual(sleeps, [1000, 2000, 4000]);
});

test("dispatchWorkflow throws after 4 failed attempts", async () => {
  const sleeps = [];
  const fetchImpl = async () => new Response("server down", { status: 503 });

  await assert.rejects(
    () =>
      dispatchWorkflow(baseEnv(), {
        source: "cron",
        fetchImpl,
        sleepImpl: async (ms) => {
          sleeps.push(ms);
        },
      }),
    /HTTP 503/
  );
  assert.deepEqual(sleeps, [1000, 2000, 4000]);
});

test("heartbeat posts silent alert when no success for >= 20 min and respects 1h KV cooldown", async () => {
  const kv = makeMockKV();
  const env = baseEnv(kv);
  const tgPayloads = [];

  const makeFetch = (lastSuccessIso) => async (url, init = {}) => {
    if (url.includes("/runs?")) {
      return new Response(
        JSON.stringify({
          workflow_runs: [
            {
              id: 301,
              status: "completed",
              conclusion: "success",
              updated_at: lastSuccessIso,
            },
          ],
        }),
        { status: 200 }
      );
    }
    if (url.includes("/sendMessage")) {
      tgPayloads.push(JSON.parse(init.body));
      return new Response(JSON.stringify({ ok: true, result: { message_id: 999 } }), {
        status: 200,
      });
    }
    if (url.includes("/dispatches")) {
      return new Response(null, { status: 204 });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  // 25 minutes since last success -> should alert once (silent)
  const t1 = Date.parse("2026-12-10T17:25:00Z");
  const res1 = await runScheduledTick(env, {
    fetchImpl: makeFetch("2026-12-10T17:00:00Z"),
    sleepImpl: async () => {},
    nowMs: t1,
  });
  assert.equal(res1.heartbeat.stale, true);
  assert.equal(res1.heartbeat.alerted, true);
  assert.equal(res1.heartbeat.elapsedMin, 25);
  assert.equal(tgPayloads.length, 1);
  assert.equal(tgPayloads[0].disable_notification, true);
  assert.equal(tgPayloads[0].chat_id, "-1001234567890");
  assert.equal(tgPayloads[0].text, "🛠 Bot status: no successful run for 25 min");
  assert.equal(kv.store.get(HEARTBEAT_KV_KEY), String(t1));

  // 30 minutes later (within 1h cooldown) -> suppressed
  const t2 = t1 + 30 * 60_000;
  const res2 = await runScheduledTick(env, {
    fetchImpl: makeFetch("2026-12-10T17:00:00Z"),
    sleepImpl: async () => {},
    nowMs: t2,
  });
  assert.equal(res2.heartbeat.stale, true);
  assert.equal(res2.heartbeat.alerted, false);
  assert.equal(res2.heartbeat.suppressedByCooldown, true);
  assert.equal(tgPayloads.length, 1);

  // 61 minutes later (past 1h cooldown) -> alerts again
  const t3 = t1 + 61 * 60_000;
  const res3 = await runScheduledTick(env, {
    fetchImpl: makeFetch("2026-12-10T17:00:00Z"),
    sleepImpl: async () => {},
    nowMs: t3,
  });
  assert.equal(res3.heartbeat.alerted, true);
  assert.equal(tgPayloads.length, 2);
  assert.equal(tgPayloads[1].text, "🛠 Bot status: no successful run for 86 min");
});

test("POST /dispatch enforces auth, supports dry_run, force_heartbeat, and reset_heartbeat", async () => {
  const kv = makeMockKV();
  const env = baseEnv(kv);

  // GET -> 405
  const r405 = await handleWebhookRequest(
    new Request("https://worker.example/dispatch", { method: "GET" }),
    env
  );
  assert.equal(r405.status, 405);

  // Missing/wrong secret -> 401
  const r401 = await handleWebhookRequest(
    new Request("https://worker.example/dispatch", {
      method: "POST",
      headers: { "X-Dispatch-Secret": "wrong" },
    }),
    env
  );
  assert.equal(r401.status, 401);

  // Valid secret + dry_run=1 -> 200, no dispatch
  const nowMs = Date.parse("2026-12-10T17:00:00Z");
  const fetchImpl = async (url) => {
    if (url.includes("/runs?")) {
      return new Response(
        JSON.stringify({
          workflow_runs: [
            {
              id: 401,
              status: "completed",
              conclusion: "success",
              updated_at: "2026-12-10T16:58:00Z",
            },
          ],
        }),
        { status: 200 }
      );
    }
    if (url.includes("/sendMessage")) {
      return new Response(JSON.stringify({ ok: true, result: { message_id: 777 } }), {
        status: 200,
      });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const rDry = await handleWebhookRequest(
    new Request("https://worker.example/dispatch?dry_run=1", {
      method: "POST",
      headers: { "X-Dispatch-Secret": env.DISPATCH_SECRET },
    }),
    env,
    { fetchImpl, nowMs }
  );
  assert.equal(rDry.status, 200);
  const dryBody = await rDry.json();
  assert.equal(dryBody.skipped, true);
  assert.equal(dryBody.reason, "dry_run");

  // force_heartbeat=1&skip_dispatch=1 -> alerts & writes KV
  const rForce = await handleWebhookRequest(
    new Request("https://worker.example/dispatch?force_heartbeat=1&skip_dispatch=1", {
      method: "POST",
      headers: { "X-Dispatch-Secret": env.DISPATCH_SECRET },
    }),
    env,
    { fetchImpl, nowMs }
  );
  assert.equal(rForce.status, 200);
  const forceBody = await rForce.json();
  assert.equal(forceBody.heartbeat.alerted, true);
  assert.equal(kv.store.has(HEARTBEAT_KV_KEY), true);

  // reset_heartbeat=1 -> clears KV
  const rReset = await handleWebhookRequest(
    new Request("https://worker.example/dispatch?reset_heartbeat=1", {
      method: "POST",
      headers: { "X-Dispatch-Secret": env.DISPATCH_SECRET },
    }),
    env,
    { fetchImpl, nowMs }
  );
  assert.equal(rReset.status, 200);
  assert.equal(kv.store.has(HEARTBEAT_KV_KEY), false);
});
