import assert from "node:assert/strict";
import crypto from "node:crypto";
import test from "node:test";

import { validateTelegramInitData } from "../src/auth.js";
import { handleCommand, parseCommand } from "../src/commands.js";
import {
  RATE_LIMIT_MAX_REQUESTS,
  handleWebhookRequest,
  resetRateLimiter,
} from "../src/index.js";

const MOCK_FILES = {
  "standings.json": {
    season: "2026",
    round: 23,
    drivers: [
      {
        position: 1,
        driver_id: "antonelli",
        code: "ANT",
        name: "Andrea Kimi Antonelli",
        team: "Mercedes",
        points: 442,
        wins: 10,
      },
      {
        position: 2,
        driver_id: "max_verstappen",
        code: "VER",
        name: "Max Verstappen",
        team: "Red Bull Racing",
        points: 341,
        wins: 5,
      },
    ],
    constructors: [
      { position: 1, constructor_id: "mercedes", name: "Mercedes", points: 736, wins: 13 },
      { position: 2, constructor_id: "ferrari", name: "Ferrari", points: 545, wins: 2 },
    ],
    updated_at: "2026-12-09T20:16:00Z",
  },
  "last_race.json": {
    season: "2026",
    round: 23,
    race_name: "Abu Dhabi Grand Prix",
    date: "2026-12-06",
    results: [
      {
        position: 1,
        code: "VER",
        name: "Max Verstappen",
        team: "Red Bull",
        status: "Finished",
        time: "1:27:36.635",
        points: 25,
        fastest_lap: true,
      },
      {
        position: 2,
        code: "PIA",
        name: "Oscar Piastri",
        team: "McLaren",
        status: "Finished",
        time: "+1.672",
        points: 18,
        fastest_lap: false,
      },
    ],
    qualifying: [
      {
        position: 1,
        code: "VER",
        name: "Max Verstappen",
        team: "Red Bull",
        q1: "1:23.000",
        q2: "1:22.500",
        q3: "1:22.100",
      },
    ],
    updated_at: "2026-12-09T20:16:00Z",
  },
  "next.json": {
    season: "2027",
    event: {
      round: 1,
      name: "Bahrain Grand Prix",
      venue: "Sakhir",
      circuit: "",
      start_date: "2027-03-12",
      end_date: "2027-03-14",
      is_sprint: true,
      tbc: false,
      sessions: {
        fp1: { utc: "2027-03-12T11:30:00Z", eat: "2027-03-12T14:30:00+03:00" },
        gp: { utc: "2027-03-14T15:00:00Z", eat: "2027-03-14T18:00:00+03:00" },
      },
    },
    updated_at: "2026-12-09T20:16:00Z",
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
      },
      {
        round: 2,
        name: "Saudi Arabian Grand Prix",
        venue: "Jeddah",
        start_date: "2027-03-19",
        end_date: "2027-03-21",
        is_sprint: false,
      },
    ],
    updated_at: "2026-12-09T20:16:00Z",
  },
  "season_stats.json": {
    season: "2026",
    rounds_completed: 23,
    drivers: [
      {
        driver_id: "antonelli",
        code: "ANT",
        name: "Andrea Kimi Antonelli",
        team: "Mercedes",
        wins: 10,
        poles: 8,
        podiums: 18,
        dnfs: 0,
        points: 442,
      },
    ],
    teams: [{ constructor_id: "mercedes", name: "Mercedes", wins: 13, podiums: 27, poles: 14 }],
    updated_at: "2026-12-09T20:16:00Z",
  },
};

function makeMockFetch(telegramCalls = [], richFails = false) {
  return async (url, init = {}) => {
    const s = String(url);
    if (s.includes("api.telegram.org")) {
      const body = init.body ? JSON.parse(init.body) : {};
      telegramCalls.push({ url: s, body });
      if (richFails && s.endsWith("/sendRichMessage")) {
        return new Response(JSON.stringify({ ok: false, description: "Bad Request" }), {
          status: 400,
        });
      }
      return new Response(JSON.stringify({ ok: true, result: { message_id: 99 } }), {
        status: 200,
      });
    }
    for (const [name, payload] of Object.entries(MOCK_FILES)) {
      if (s.endsWith(`/${name}`)) {
        return new Response(JSON.stringify(payload), { status: 200 });
      }
    }
    return new Response("Not Found", { status: 404 });
  };
}

const TEST_ENV = {
  TELEGRAM_BOT_TOKEN: "test-token",
  TELEGRAM_WEBHOOK_SECRET: "super-secret-token",
  BOT_USERNAME: "jaqcusf1bot",
  DATA_BASE_URL: "https://example.test/site/data",
};

test("parseCommand handles private, group @bot, args, and ignores other bots", () => {
  assert.deepEqual(parseCommand("/standings"), { command: "standings", args: "" });
  assert.deepEqual(parseCommand("/driver VER"), { command: "driver", args: "VER" });
  assert.deepEqual(parseCommand("/next@jaqcusf1bot"), { command: "next", args: "" });
  assert.equal(parseCommand("/next@someotherbot"), null);
  assert.equal(parseCommand("hello world"), null);
});

test("all 9 commands render valid rich HTML payloads without thead/tbody or truncation", async () => {
  const fetchImpl = makeMockFetch();
  const nowMs = Date.parse("2027-03-10T11:30:00Z");

  const cases = [
    ["start", ""],
    ["help", ""],
    ["standings", ""],
    ["constructors", ""],
    ["next", ""],
    ["results", ""],
    ["quali", ""],
    ["calendar", ""],
    ["driver", "ANT"],
  ];

  const outputs = {};
  for (const [cmd, args] of cases) {
    const out = await handleCommand(cmd, args, TEST_ENV, { fetchImpl, nowMs });
    assert.ok(out && typeof out.richHtml === "string" && out.richHtml.length > 0, `${cmd} missing richHtml`);
    assert.doesNotMatch(out.richHtml, /<thead>|<tbody>/i, `${cmd} should not use thead/tbody`);
    outputs[cmd] = out;
  }

  assert.match(outputs.start.richHtml, /Welcome to F1 Updates Bot/);
  assert.equal(outputs.start.replyMarkup.inline_keyboard[0][0].text, "📊 Open dashboard");
  assert.equal(
    outputs.start.replyMarkup.inline_keyboard[0][0].url,
    "https://t.me/jaqcusf1bot/dashboard?mode=fullscreen"
  );
  assert.equal(
    outputs.standings.replyMarkup.inline_keyboard[0][0].url,
    "https://t.me/jaqcusf1bot/dashboard?startapp=standings&mode=fullscreen"
  );
  assert.equal(
    outputs.next.replyMarkup.inline_keyboard[0][0].url,
    "https://t.me/jaqcusf1bot/dashboard?startapp=next&mode=fullscreen"
  );
  assert.match(outputs.help.richHtml, /\/constructors/);
  assert.match(outputs.standings.richHtml, /Red Bull Racing/);
  assert.match(outputs.standings.richHtml, /<table bordered striped>/);
  assert.match(outputs.constructors.richHtml, /736/);
  assert.match(outputs.next.richHtml, /Bahrain Grand Prix/);
  assert.match(outputs.next.richHtml, /EAT/);
  assert.match(outputs.next.richHtml, /2d 0h 0m/);
  assert.match(outputs.results.richHtml, /Abu Dhabi Grand Prix/);
  assert.match(outputs.results.richHtml, /Fastest Lap:.*Max Verstappen/);
  assert.match(outputs.quali.richHtml, /1:22\.100/);
  assert.match(outputs.calendar.richHtml, /2 remaining/);
  assert.match(outputs.calendar.richHtml, /Saudi Arabian Grand Prix/);
  assert.match(outputs.driver.richHtml, /Andrea Kimi Antonelli/);
  assert.match(outputs.driver.richHtml, /P1 \(442 pts\)/);

  const missingDrv = await handleCommand("driver", "NOBODY", TEST_ENV, { fetchImpl, nowMs });
  assert.match(missingDrv.richHtml, /Driver Not Found/);
});

test("webhook sends rich_message as { html } object and does not fall back on success", async () => {
  resetRateLimiter();
  const calls = [];
  const req = new Request("https://worker.test/", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Telegram-Bot-Api-Secret-Token": TEST_ENV.TELEGRAM_WEBHOOK_SECRET,
    },
    body: JSON.stringify({
      message: {
        message_id: 20,
        chat: { id: 12345, type: "private" },
        from: { id: 888 },
        text: "/calendar",
      },
    }),
  });

  const res = await handleWebhookRequest(req, TEST_ENV, {
    fetchImpl: makeMockFetch(calls, false),
    nowMs: Date.parse("2027-03-10T11:30:00Z"),
  });
  assert.equal(res.status, 200);
  assert.equal(calls.length, 1);
  assert.ok(calls[0].url.endsWith("/sendRichMessage"));
  assert.equal(typeof calls[0].body.rich_message, "object");
  assert.equal(typeof calls[0].body.rich_message.html, "string");
  assert.match(calls[0].body.rich_message.html, /<table bordered striped>/);
});

test("webhook rejects wrong method and invalid/missing secret token", async () => {
  const getReq = new Request("https://worker.test/", { method: "GET" });
  assert.equal((await handleWebhookRequest(getReq, TEST_ENV)).status, 405);

  const noSecretReq = new Request("https://worker.test/", {
    method: "POST",
    body: JSON.stringify({}),
  });
  assert.equal((await handleWebhookRequest(noSecretReq, TEST_ENV)).status, 401);

  const wrongSecretReq = new Request("https://worker.test/", {
    method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": "wrong" },
    body: JSON.stringify({}),
  });
  assert.equal((await handleWebhookRequest(wrongSecretReq, TEST_ENV)).status, 401);
});

test("webhook falls back from sendRichMessage to plain HTML sendMessage", async () => {
  resetRateLimiter();
  const calls = [];
  const req = new Request("https://worker.test/", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Telegram-Bot-Api-Secret-Token": TEST_ENV.TELEGRAM_WEBHOOK_SECRET,
    },
    body: JSON.stringify({
      message: {
        message_id: 10,
        chat: { id: 12345, type: "private" },
        from: { id: 777 },
        text: "/standings",
      },
    }),
  });

  const res = await handleWebhookRequest(req, TEST_ENV, {
    fetchImpl: makeMockFetch(calls, true),
    nowMs: 1_700_000_000_000,
  });
  assert.equal(res.status, 200);
  assert.equal(calls.length, 2);
  assert.ok(calls[0].url.endsWith("/sendRichMessage"));
  assert.ok(calls[1].url.endsWith("/sendMessage"));
  assert.equal(calls[1].body.parse_mode, "HTML");
});

test("rate limiter caps each user at 20 commands/min in groups (private chats: see menu.test.js)", async () => {
  resetRateLimiter();
  const calls = [];
  const fetchImpl = makeMockFetch(calls);
  const nowMs = 1_700_000_000_000;

  for (let i = 0; i < RATE_LIMIT_MAX_REQUESTS + 5; i += 1) {
    const req = new Request("https://worker.test/", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Bot-Api-Secret-Token": TEST_ENV.TELEGRAM_WEBHOOK_SECRET,
      },
      body: JSON.stringify({
        message: {
          message_id: i + 1,
          chat: { id: -12345, type: "group" },
          from: { id: 999 },
          text: "/help",
        },
      }),
    });
    const res = await handleWebhookRequest(req, TEST_ENV, { fetchImpl, nowMs: nowMs + i * 100 });
    assert.equal(res.status, 200);
  }
  assert.equal(calls.length, RATE_LIMIT_MAX_REQUESTS);
});

function signInitData(fields, botToken) {
  const params = new URLSearchParams(fields);
  const pairs = Array.from(params.entries()).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  const checkStr = pairs.map(([k, v]) => `${k}=${v}`).join("\n");
  const secretKey = crypto.createHmac("sha256", "WebAppData").update(botToken).digest();
  const hash = crypto.createHmac("sha256", secretKey).update(checkStr).digest("hex");
  params.set("hash", hash);
  return params.toString();
}

test("validateTelegramInitData verifies valid HMAC and rejects tampered/expired data", async () => {
  const nowSec = 1_700_000_100;
  const initData = signInitData(
    {
      auth_date: String(nowSec - 10),
      query_id: "AAEAAAE",
      user: JSON.stringify({ id: 4242, first_name: "Kimi" }),
    },
    TEST_ENV.TELEGRAM_BOT_TOKEN
  );
  const ok = await validateTelegramInitData(initData, TEST_ENV.TELEGRAM_BOT_TOKEN, {
    nowSeconds: nowSec,
  });
  assert.equal(ok.valid, true);
  assert.equal(ok.user.id, 4242);

  const tampered = await validateTelegramInitData(`${initData}x`, TEST_ENV.TELEGRAM_BOT_TOKEN, {
    nowSeconds: nowSec,
  });
  assert.equal(tampered.valid, false);

  const expired = await validateTelegramInitData(initData, TEST_ENV.TELEGRAM_BOT_TOKEN, {
    nowSeconds: nowSec + 100_000,
  });
  assert.equal(expired.valid, false);
});

test("/api/share validates initData and calls savePreparedInlineMessage", async () => {
  const nowSec = 1_700_000_100;
  const initData = signInitData(
    {
      auth_date: String(nowSec - 5),
      user: JSON.stringify({ id: 555, first_name: "Max" }),
    },
    TEST_ENV.TELEGRAM_BOT_TOKEN
  );

  // Unauthenticated -> 401
  const badRes = await handleWebhookRequest(
    new Request("https://worker.test/api/share", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: "standings" }),
    }),
    TEST_ENV,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(badRes.status, 401);

  // Valid -> calls savePreparedInlineMessage and returns id
  const calls = [];
  const mockFetch = async (url, init = {}) => {
    const s = String(url);
    if (s.endsWith("/savePreparedInlineMessage")) {
      calls.push(JSON.parse(init.body));
      return new Response(JSON.stringify({ ok: true, result: { id: "prep_123" } }), {
        status: 200,
      });
    }
    return makeMockFetch()(url, init);
  };
  const okRes = await handleWebhookRequest(
    new Request("https://worker.test/api/share", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
      },
      body: JSON.stringify({ kind: "standings" }),
    }),
    TEST_ENV,
    { fetchImpl: mockFetch, nowMs: nowSec * 1000 }
  );
  assert.equal(okRes.status, 200);
  const body = await okRes.json();
  assert.deepEqual(body, { ok: true, id: "prep_123" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].user_id, 555);
  const imc = calls[0].result.input_message_content;
  assert.equal(typeof imc.rich_message, "object");
  assert.equal(typeof imc.rich_message.html, "string");
  assert.match(imc.rich_message.html, /<table bordered striped>/);
  assert.doesNotMatch(imc.rich_message.html, /<pre>/);
  assert.equal(imc.message_text, undefined);
});

test("/api/alerts stores and reads user preference in KV after initData validation", async () => {
  const store = new Map();
  const mockKv = {
    async get(k) {
      return store.get(k) ?? null;
    },
    async put(k, v) {
      store.set(k, v);
    },
    async delete(k) {
      store.delete(k);
    },
  };
  const envWithKv = { ...TEST_ENV, ALERTS_KV: mockKv };
  const nowSec = 1_700_000_100;
  const initData = signInitData(
    {
      auth_date: String(nowSec - 5),
      user: JSON.stringify({ id: 777, first_name: "Lando" }),
    },
    TEST_ENV.TELEGRAM_BOT_TOKEN
  );

  const postRes = await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": initData },
      body: JSON.stringify({ enabled: true, favourite_driver: "ANT" }),
    }),
    envWithKv,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(postRes.status, 200);
  assert.deepEqual(await postRes.json(), { ok: true, enabled: true, favourite_driver: "ANT" });

  const getRes = await handleWebhookRequest(
    new Request("https://worker.test/api/alerts", {
      method: "GET",
      headers: { "X-Telegram-Init-Data": initData },
    }),
    envWithKv,
    { nowMs: nowSec * 1000 }
  );
  assert.equal(getRes.status, 200);
  assert.deepEqual(await getRes.json(), { ok: true, enabled: true, favourite_driver: "ANT" });
});

test("/api/share returns CORS headers even when upstream throws and sends rich_message (not <pre>)", async () => {
  const nowSec = 1_700_000_200;
  const initData = signInitData(
    { auth_date: String(nowSec - 5), user: JSON.stringify({ id: 888, first_name: "Charles" }) },
    TEST_ENV.TELEGRAM_BOT_TOKEN
  );

  // 1. Upstream failure -> still returns 500 JSON WITH CORS headers (never breaks browser CORS)
  const failingFetch = async () => {
    throw new Error("upstream down");
  };
  const errRes = await handleWebhookRequest(
    new Request("https://worker.test/api/share", {
      method: "POST",
      headers: {
        Origin: "https://mogasamokaka.github.io",
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
      },
      body: JSON.stringify({ kind: "standings" }),
    }),
    TEST_ENV,
    { fetchImpl: failingFetch, nowMs: nowSec * 1000 }
  );
  assert.equal(errRes.status, 500);
  assert.equal(errRes.headers.get("Access-Control-Allow-Origin"), "https://mogasamokaka.github.io");
  const errJson = await errRes.json();
  assert.equal(errJson.ok, false);

  // 2. Results share sends rich_message HTML table (not <pre> code)
  let capturedBody = null;
  const okFetch = async (url, init) => {
    const s = String(url);
    if (s.includes("savePreparedInlineMessage")) {
      capturedBody = JSON.parse(init.body);
      return new Response(JSON.stringify({ ok: true, result: { id: "prep-res-1" } }), {
        status: 200,
      });
    }
    const fname = s.split("/").pop();
    return new Response(JSON.stringify(MOCK_FILES[fname] || {}), { status: 200 });
  };
  const okRes = await handleWebhookRequest(
    new Request("https://worker.test/api/share", {
      method: "POST",
      headers: {
        Origin: "https://mogasamokaka.github.io",
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
      },
      body: JSON.stringify({ kind: "results" }),
    }),
    TEST_ENV,
    { fetchImpl: okFetch, nowMs: nowSec * 1000 }
  );
  assert.equal(okRes.status, 200);
  assert.ok(capturedBody.result.input_message_content.rich_message.html.includes("<table"));
  assert.ok(!capturedBody.result.input_message_content.rich_message.html.includes("<pre>"));
});

test("Worker commands never resolve car numbers client-side and only render exported JSON names", async () => {
  const customFiles = {
    "last_race.json": {
      season: "2027",
      round: 1,
      race_name: "Bahrain Grand Prix",
      date: "2027-03-14",
      results: [
        {
          position: 1,
          code: "C01",
          name: "Car 1",
          team: "TBD",
          time: "1:30:00.000",
          points: 25,
          fastest_lap: false,
        },
      ],
      qualifying: [
        {
          position: 1,
          code: "C01",
          name: "Car 1",
          team: "TBD",
          q1: "1:30.100",
          q2: "1:29.800",
          q3: "1:29.500",
        },
      ],
    },
    "season_stats.json": { season: "2027", drivers: [] },
    "standings.json": { season: "2027", drivers: [], constructors: [] },
  };
  const customFetch = async (url) => {
    const fname = String(url).split("/").pop();
    return new Response(JSON.stringify(customFiles[fname] || {}), { status: 200 });
  };

  // /results renders exported "Car 1" verbatim without injecting any 2026 driver name
  const resReply = await handleCommand("results", "", TEST_ENV, { fetchImpl: customFetch });
  assert.ok(resReply.richHtml.includes("Car 1"));
  assert.ok(!resReply.richHtml.includes("Lando Norris"));
  assert.ok(!resReply.text.includes("Lando Norris"));

  // /quali renders exported "Car 1" verbatim without injecting any 2026 driver name
  const qualiReply = await handleCommand("quali", "", TEST_ENV, { fetchImpl: customFetch });
  assert.ok(qualiReply.richHtml.includes("Car 1"));
  assert.ok(!qualiReply.richHtml.includes("Lando Norris"));

  // /driver 1 with empty 2027 stats does NOT map car number 1 to a previous-season driver
  const drvReply = await handleCommand("driver", "1", TEST_ENV, { fetchImpl: customFetch });
  assert.ok(drvReply.text.includes("No driver found"));
  assert.ok(!drvReply.text.includes("Lando Norris"));
});
