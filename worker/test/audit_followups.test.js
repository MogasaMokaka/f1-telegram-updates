import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { handleWebhookRequest, resetRateLimiter } from "../src/index.js";
import { handleOwnerCommand } from "../src/owner.js";
import { SKIP_RUN_KV_KEY } from "../src/scheduler.js";
import {
  MAX_WATCHER_SESSION_KEYS,
  pruneWatcherState,
  runLiveWatcherTick,
} from "../src/live_watcher.js";

const BOT_TOKEN = "123456:TEST_TOKEN_FOR_AUDIT";

function signInitData(fields, botToken = BOT_TOKEN) {
  const entries = Object.entries(fields).sort(([a], [b]) => a.localeCompare(b));
  const dataCheckString = entries.map(([k, v]) => `${k}=${v}`).join("\n");
  const secretKey = crypto.createHmac("sha256", "WebAppData").update(botToken).digest();
  const hash = crypto.createHmac("sha256", secretKey).update(dataCheckString).digest("hex");
  const params = new URLSearchParams(fields);
  params.set("hash", hash);
  return params.toString();
}

function makeMockKv() {
  const store = new Map();
  let puts = 0;
  let deletes = 0;
  return {
    store,
    get puts() { return puts; },
    get deletes() { return deletes; },
    async get(k) { return store.get(k) ?? null; },
    async put(k, v) { puts += 1; store.set(k, v); },
    async delete(k) { deletes += 1; store.delete(k); },
  };
}

function makeMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    async get(k) { return map.get(k); },
    async put(k, v) { map.set(k, v); },
    async delete(k) { map.delete(k); },
    async getAlarm() { return map.get("__alarm") ?? null; },
    async setAlarm(ms) { map.set("__alarm", ms); },
  };
}

test("/api/alerts validates favourite_driver, skips unchanged KV writes, and enforces rate limit", async () => {
  resetRateLimiter();
  const kv = makeMockKv();
  const env = { TELEGRAM_BOT_TOKEN: BOT_TOKEN, ALERTS_KV: kv };
  const nowSec = 1_700_000_500;
  const initData = signInitData({ auth_date: String(nowSec - 2), user: JSON.stringify({ id: 901, first_name: "Max" }) });

  // Invalid driver rejected with 400
  const badRes = await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({ enabled: true, favourite_driver: "<script>alert(1)</script>" }),
    }),
    env,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(badRes.status, 400);
  assert.equal(kv.puts, 0);

  // First write persists
  const r1 = await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({ enabled: true, favourite_driver: "NOR" }),
    }),
    env,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(r1.status, 200);
  assert.equal(kv.puts, 1);

  // Identical repeat skips KV write
  const r2 = await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({ enabled: true, favourite_driver: "NOR" }),
    }),
    env,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(r2.status, 200);
  assert.equal((await r2.json()).unchanged, true);
  assert.equal(kv.puts, 1);

  // Disable deletes once; repeat disable skips delete
  await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({ enabled: false }),
    }),
    env,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(kv.deletes, 1);
  await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({ enabled: false }),
    }),
    env,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(kv.deletes, 1);

  // Rate limit triggers 429 after 20 requests in a minute
  let saw429 = false;
  for (let i = 0; i < 20; i++) {
    const res = await handleWebhookRequest(
      new Request("https://worker.test/api/alerts", {
        method: "GET",
        headers: { "X-Telegram-Init-Data": initData },
      }),
      env,
      { nowMs: nowSec * 1000 }
    );
    if (res.status === 429) { saw429 = true; break; }
  }
  assert.equal(saw429, true);
});

test("/api/share ignores caller-supplied richHtml, title, and startapp", async () => {
  const nowSec = 1_700_000_600;
  const initData = signInitData({ auth_date: String(nowSec - 2), user: JSON.stringify({ id: 902, first_name: "Oscar" }) });
  let captured = null;
  const mockFetch = async (url, init) => {
    const s = String(url);
    if (s.includes("savePreparedInlineMessage")) {
      captured = JSON.parse(init.body);
      return new Response(JSON.stringify({ ok: true, result: { id: "prep_safe" } }), { status: 200 });
    }
    if (s.includes("standings.json")) {
      return new Response(JSON.stringify({
        season: "2026",
        round: 23,
        drivers: [{ pos: 1, driver: "Lando Norris", code: "NOR", team: "McLaren", points: 390, wins: 7 }],
      }), { status: 200 });
    }
    return new Response("not found", { status: 404 });
  };
  const res = await handleWebhookRequest(
    new Request("https://worker.test/api/share", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({
        kind: "standings",
        richHtml: "<p>EVIL SPOOFED HTML</p>",
        title: "EVIL TITLE",
        startapp: "evil_tab&foo=bar",
      }),
    }),
    { TELEGRAM_BOT_TOKEN: BOT_TOKEN, DATA_BASE_URL: "https://data.test" },
    { fetchImpl: mockFetch, nowMs: nowSec * 1000 }
  );
  assert.equal(res.status, 200);
  assert.ok(captured);
  assert.doesNotMatch(captured.result.input_message_content.rich_message.html, /EVIL SPOOFED/);
  assert.equal(captured.result.title, "F1 Driver Standings");
  assert.match(captured.result.reply_markup.inline_keyboard[0][0].url, /startapp=standings&mode=fullscreen/);
});

test("owner /run honors unified SKIP_RUN_KV_KEY and clears it only on 204", async () => {
  const kv = makeMockKv();
  await kv.put(SKIP_RUN_KV_KEY, JSON.stringify({ resumedAt: "2027-03-12T10:00:00Z" }));
  const env = { GITHUB_TOKEN: "gh_tok", ALERTS_KV: kv, GITHUB_OWNER: "o", GITHUB_REPO: "r", WORKFLOW_FILE: "f1_bot.yml", GITHUB_REF: "master" };

  // Fail once -> key must remain set
  const failRes = await handleOwnerCommand("run", env, {
    sleepImpl: async () => {},
    fetchImpl: async (url) => {
      if (String(url).includes("/dispatches")) return new Response("err", { status: 500 });
      return new Response(JSON.stringify({ workflow_runs: [] }), { status: 200 });
    },
  });
  assert.match(failRes.text, /Could not start/);
  assert.ok(await kv.get(SKIP_RUN_KV_KEY));

  // Succeed -> sends skip_posts=true and deletes key
  let sentBody = null;
  const okRes = await handleOwnerCommand("run", env, {
    sleepImpl: async () => {},
    fetchImpl: async (url, init) => {
      if (String(url).includes("/dispatches")) {
        sentBody = JSON.parse(init.body);
        return new Response(null, { status: 204 });
      }
      return new Response(JSON.stringify({ workflow_runs: [] }), { status: 200 });
    },
  });
  assert.match(okRes.text, /Run started/);
  assert.deepEqual(sentBody.inputs, { skip_posts: "true" });
  assert.equal(await kv.get(SKIP_RUN_KV_KEY), null);
});

test("pruneWatcherState removes older seasons and caps keys", () => {
  const state = { sessionStatus: {}, seenRcKeys: {} };
  state.sessionStatus["2025-R1-gp"] = { stage: "finished" };
  for (let i = 1; i <= MAX_WATCHER_SESSION_KEYS + 5; i++) {
    state.sessionStatus[`2026-R${i}-gp`] = { stage: "finished" };
  }
  const changed = pruneWatcherState(state, "2026", "2026-R25-gp");
  assert.equal(changed, true);
  assert.equal(state.sessionStatus["2025-R1-gp"], undefined);
  assert.equal(Object.keys(state.sessionStatus).length, MAX_WATCHER_SESSION_KEYS);
  assert.ok(state.sessionStatus["2026-R25-gp"]);
});

test("LiveWatcherDO defers finished until CHEQUERED FLAG on red-flagged session", async () => {
  const startIso = "2027-03-14T15:00:00Z";
  const startMs = Date.parse(startIso);
  const calendar = {
    season: "2027",
    events: [{ round: 1, name: "Bahrain Grand Prix", circuit_id: "bahrain", tbc: false, sessions: { gp: startIso } }],
  };
  const storage = makeMemoryStorage({
    watcherState: {
      calendar,
      calendarFetchedAt: startMs,
      sessionStatus: {
        "2027-R1-gp": { messageId: 100, stage: "live", lastText: "live", pinned: true, lastEditMin: 120 },
      },
      openf1SessionMap: {
        "2027-R1-gp": { sessionKey: 9999, drivers: {}, dateEnd: new Date(startMs + 150 * 60_000).toISOString() },
      },
    },
  });
  const env = { TELEGRAM_BOT_TOKEN: BOT_TOKEN, TELEGRAM_CHANNEL_ID: "-1001", GITHUB_TOKEN: "tok" };
  let dispatched = 0;

  // At start + 125 min (5 min past scheduled 120 min) with NO chequered flag -> still live, no dispatch
  const t1 = await runLiveWatcherTick(storage, env, {
    nowMs: startMs + 125 * 60_000,
    dispatchFn: async () => { dispatched += 1; return { ok: true }; },
    fetchImpl: async (url) => {
      const s = String(url);
      if (s.includes("/race_control")) return new Response(JSON.stringify([]), { status: 200 });
      if (s.includes("/pit") || s.includes("/position")) return new Response(JSON.stringify([]), { status: 200 });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 100 } }), { status: 200 });
    },
  });
  assert.equal(dispatched, 0);
  assert.ok(!t1.actions.includes("finished_edited_unpinned"));

  // Next tick emits CHEQUERED FLAG -> finishes and dispatches
  const t2 = await runLiveWatcherTick(storage, env, {
    nowMs: startMs + 126 * 60_000,
    dispatchFn: async () => { dispatched += 1; return { ok: true }; },
    fetchImpl: async (url) => {
      const s = String(url);
      if (s.includes("/race_control")) {
        return new Response(
          JSON.stringify([{ date: new Date(startMs + 126 * 60_000).toISOString(), flag: "CHEQUERED", message: "CHEQUERED FLAG" }]),
          { status: 200 }
        );
      }
      if (s.includes("/pit") || s.includes("/position")) return new Response(JSON.stringify([]), { status: 200 });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 100 } }), { status: 200 });
    },
  });
  assert.ok(t2.actions.includes("openf1_chequered_flag_detected"));

  // Following tick sees sessionEndDetected -> marks finished & dispatches once
  const t3 = await runLiveWatcherTick(storage, env, {
    nowMs: startMs + 127 * 60_000,
    dispatchFn: async () => { dispatched += 1; return { ok: true }; },
    fetchImpl: async () => new Response(JSON.stringify({ ok: true, result: { message_id: 100 } }), { status: 200 }),
  });
  assert.equal(dispatched, 1);
  assert.ok(t3.actions.includes("finished_edited_unpinned"));
});
