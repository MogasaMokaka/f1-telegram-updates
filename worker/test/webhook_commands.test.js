import test from "node:test";
import assert from "node:assert/strict";
import { handleWebhookRequest } from "../src/index.js";
import {
  checkWebhookHealth,
  EXPECTED_WEBHOOK_URL,
  WEBHOOK_ALERT_KV_KEY,
  WEBHOOK_HEALTH_KV_KEY,
} from "../src/scheduler.js";

function makeKv() {
  const store = new Map();
  return {
    store,
    async get(k) {
      return store.has(k) ? store.get(k) : null;
    },
    async put(k, v) {
      store.set(k, String(v));
    },
    async delete(k) {
      store.delete(k);
    },
  };
}

function makeEnv(kv = makeKv()) {
  return {
    TELEGRAM_BOT_TOKEN: "test-token",
    TELEGRAM_WEBHOOK_SECRET: "real-secret-xyz",
    TELEGRAM_CHANNEL_ID: "-1001234567890",
    OWNER_ID: "42",
    BOT_USERNAME: "jaqcusf1bot",
    DATA_BASE_URL: "https://example.test/data",
    DASHBOARD_URL: "https://example.test/",
    ALERTS_KV: kv,
  };
}

const SITE_FIXTURES = {
  "next.json": {
    season: "2027",
    event: {
      round: 1,
      name: "Bahrain Grand Prix",
      venue: "Sakhir",
      start_date: "2027-03-12",
      end_date: "2027-03-14",
      is_sprint: true,
      tbc: false,
      sessions: { gp: { utc: "2027-03-14T15:00:00Z", eat: "2027-03-14T18:00:00+03:00" } },
    },
  },
  "standings.json": {
    season: "2026",
    round: 23,
    drivers: [{ position: 1, code: "ANT", name: "Kimi Antonelli", team: "Mercedes", points: 442, wins: 10 }],
    constructors: [{ position: 1, name: "Mercedes", points: 736, wins: 13 }],
  },
  "last_race.json": {
    season: "2026",
    round: 23,
    race_name: "Abu Dhabi Grand Prix",
    results: [{ position: 1, code: "VER", name: "Max Verstappen", team: "Red Bull", time: "1:27:36" }],
    qualifying: [{ position: 1, code: "VER", name: "Max Verstappen", team: "Red Bull", q3: "1:22.2" }],
    sprint: [],
  },
  "calendar.json": {
    season: "2027",
    events: [
      {
        round: 1,
        name: "Bahrain Grand Prix",
        venue: "Sakhir",
        start_date: "2027-03-12",
        end_date: "2027-03-14",
        is_sprint: true,
        tbc: false,
        sessions: { gp: { utc: "2027-03-14T15:00:00Z" } },
      },
    ],
  },
  "fia.json": { season: "2026", grand_prix: "Abu Dhabi Grand Prix", documents: [] },
};

function makeFakeFetch(calls) {
  return async (url, init = {}) => {
    const s = String(url);
    if (s.includes("api.telegram.org")) {
      const method = s.split("/").pop();
      const body = init.body ? JSON.parse(init.body) : {};
      calls.push({ method, body });
      return new Response(
        JSON.stringify({ ok: true, result: { message_id: calls.length } }),
        { status: 200 }
      );
    }
    if (s.includes("api.github.com")) {
      return new Response(JSON.stringify({ workflow_runs: [] }), { status: 200 });
    }
    if (s.includes("raw.githubusercontent.com")) {
      return new Response(JSON.stringify({ source_status: {}, pending_posts: [] }), { status: 200 });
    }
    for (const [name, data] of Object.entries(SITE_FIXTURES)) {
      if (s.endsWith(`/${name}`)) {
        return new Response(JSON.stringify(data), { status: 200 });
      }
    }
    return new Response("Not Found", { status: 404 });
  };
}

test("webhook rejects wrong secret with 401 and answers every command with right secret", async () => {
  const env = makeEnv();
  const calls = [];
  const fetchImpl = makeFakeFetch(calls);

  const badReq = new Request("https://worker.test/", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Telegram-Bot-Api-Secret-Token": "wrong-secret",
    },
    body: JSON.stringify({
      update_id: 1,
      message: { message_id: 1, chat: { id: 42, type: "private" }, from: { id: 42 }, text: "/start" },
    }),
  });
  const badRes = await handleWebhookRequest(badReq, env, { fetchImpl });
  assert.equal(badRes.status, 401);
  assert.equal(calls.length, 0);

  const commands = [
    "/start",
    "/help",
    "/menu",
    "/next",
    "/standings",
    "/constructors",
    "/results",
    "/quali",
    "/calendar",
    "/driver ver",
    "/status",
  ];
  for (let i = 0; i < commands.length; i += 1) {
    const before = calls.length;
    const req = new Request("https://worker.test/", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Bot-Api-Secret-Token": env.TELEGRAM_WEBHOOK_SECRET,
      },
      body: JSON.stringify({
        update_id: 100 + i,
        message: {
          message_id: 10 + i,
          chat: { id: 42, type: "private" },
          from: { id: 42 },
          text: commands[i],
        },
      }),
    });
    const res = await handleWebhookRequest(req, env, { fetchImpl, nowMs: Date.UTC(2026, 11, 26, 10, 0) });
    assert.equal(res.status, 200, `${commands[i]} should return 200`);
    assert.ok(calls.length > before, `${commands[i]} should send a Telegram answer`);
  }
});

test("checkWebhookHealth stays quiet when healthy, auto-repairs empty URL, and rate-limits alerts", async () => {
  const kv = makeKv();
  const env = makeEnv(kv);
  const alerts = [];
  const repairs = [];

  const okFetch = async (url) => {
    const s = String(url);
    if (s.includes("getWebhookInfo")) {
      return new Response(
        JSON.stringify({
          ok: true,
          result: {
            url: EXPECTED_WEBHOOK_URL,
            pending_update_count: 0,
            allowed_updates: ["message", "callback_query", "inline_query", "chosen_inline_result"],
          },
        }),
        { status: 200 }
      );
    }
    if (s.includes("setWebhook")) repairs.push(url);
    else alerts.push(url);
    return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), { status: 200 });
  };

  const t0 = Date.UTC(2026, 11, 26, 10, 0);
  const resOk = await checkWebhookHealth(env, { fetchImpl: okFetch, nowMs: t0 });
  assert.equal(resOk.ok, true);
  assert.equal(resOk.repaired, false);
  assert.equal(resOk.alerted, false);
  assert.equal(repairs.length, 0);
  assert.equal(alerts.length, 0);

  // Within 1h interval -> skipped
  const resSkip = await checkWebhookHealth(env, { fetchImpl: okFetch, nowMs: t0 + 10 * 60_000 });
  assert.equal(resSkip.checked, false);

  // After 1h, webhook URL is empty -> auto-repairs once and sends silent restored alert
  const emptyRepairOkFetch = async (url, init = {}) => {
    const s = String(url);
    if (s.includes("getWebhookInfo")) {
      return new Response(
        JSON.stringify({ ok: true, result: { url: "", pending_update_count: 5 } }),
        { status: 200 }
      );
    }
    if (s.includes("setWebhook")) {
      repairs.push(JSON.parse(init.body));
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    alerts.push(JSON.parse(init.body));
    return new Response(JSON.stringify({ ok: true, result: { message_id: 2 } }), { status: 200 });
  };
  const resRepaired = await checkWebhookHealth(env, { fetchImpl: emptyRepairOkFetch, nowMs: t0 + 61 * 60_000 });
  assert.equal(resRepaired.ok, true);
  assert.equal(resRepaired.repaired, true);
  assert.equal(resRepaired.alerted, true);
  assert.equal(repairs.length, 1);
  assert.equal(repairs[0].url, EXPECTED_WEBHOOK_URL);
  assert.equal(repairs[0].secret_token, env.TELEGRAM_WEBHOOK_SECRET);
  assert.deepEqual(repairs[0].allowed_updates, ["message", "callback_query", "inline_query", "chosen_inline_result"]);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].disable_notification, true);
  assert.match(alerts[0].text, /webhook was cleared and has been restored/i);

  // 2h later still empty -> cooldown suppresses second alert
  const resCooldown = await checkWebhookHealth(env, { fetchImpl: emptyRepairOkFetch, nowMs: t0 + 180 * 60_000 });
  assert.equal(resCooldown.repaired, true);
  assert.equal(resCooldown.alerted, false);
  assert.equal(alerts.length, 1);
  assert.ok(kv.store.has(WEBHOOK_HEALTH_KV_KEY));
  assert.ok(kv.store.has(WEBHOOK_ALERT_KV_KEY));
});

test("checkWebhookHealth alerts silently when auto-repair fails", async () => {
  const kv = makeKv();
  const env = makeEnv(kv);
  const alerts = [];

  const failRepairFetch = async (url, init = {}) => {
    const s = String(url);
    if (s.includes("getWebhookInfo")) {
      return new Response(
        JSON.stringify({ ok: true, result: { url: "", pending_update_count: 3 } }),
        { status: 200 }
      );
    }
    if (s.includes("setWebhook")) {
      return new Response(JSON.stringify({ ok: false, description: "Bad Request" }), { status: 400 });
    }
    alerts.push(JSON.parse(init.body));
    return new Response(JSON.stringify({ ok: true, result: { message_id: 3 } }), { status: 200 });
  };

  const resFail = await checkWebhookHealth(env, { fetchImpl: failRepairFetch, nowMs: Date.UTC(2026, 11, 26, 12, 0) });
  assert.equal(resFail.ok, false);
  assert.equal(resFail.repaired, false);
  assert.equal(resFail.alerted, true);
  assert.equal(alerts.length, 1);
  assert.equal(alerts[0].disable_notification, true);
  assert.match(alerts[0].text, /commands not reaching the Worker/i);
  assert.match(alerts[0].text, /repair failed/i);
});
