import assert from "node:assert/strict";
import test from "node:test";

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
        team: "Red Bull",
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

test("all 9 commands render expected content and rich HTML", async () => {
  const fetchImpl = makeMockFetch();
  const nowMs = Date.parse("2027-03-10T11:30:00Z");

  const start = await handleCommand("start", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(start.text, /Welcome to F1 Updates Bot/);
  assert.match(start.text, /\/standings/);

  const help = await handleCommand("help", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(help.text, /\/constructors/);

  const standings = await handleCommand("standings", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(standings.text, /ANT/);
  assert.match(standings.richHtml, /<table bordered striped>/);

  const constructors = await handleCommand("constructors", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(constructors.text, /Mercedes/);
  assert.match(constructors.richHtml, /736/);

  const next = await handleCommand("next", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(next.text, /Bahrain Grand Prix/);
  assert.match(next.text, /EAT/);
  assert.match(next.text, /2d 0h 0m/);

  const results = await handleCommand("results", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(results.text, /Abu Dhabi Grand Prix/);
  assert.match(results.text, /Fastest Lap:.*Max Verstappen/);

  const quali = await handleCommand("quali", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(quali.text, /1:22\.100/);

  const cal = await handleCommand("calendar", "", TEST_ENV, { fetchImpl, nowMs });
  assert.match(cal.text, /2 remaining/);
  assert.match(cal.text, /Saudi Arabian/);

  const drv = await handleCommand("driver", "ANT", TEST_ENV, { fetchImpl, nowMs });
  assert.match(drv.text, /Andrea Kimi Antonelli/);
  assert.match(drv.text, /P1 \(442 pts\)/);
  assert.match(drv.text, /10/);

  const missingDrv = await handleCommand("driver", "NOBODY", TEST_ENV, { fetchImpl, nowMs });
  assert.match(missingDrv.text, /No driver found/);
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

test("rate limiter caps each user at 20 commands/min", async () => {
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
          chat: { id: 12345, type: "private" },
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
