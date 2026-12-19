import assert from "node:assert/strict";
import test from "node:test";
import { handleWebhookRequest } from "../src/index.js";
import {
  applyQuietHours,
  classifyLiveRaceControl,
  estimateCurrentLap,
  findSessionWindow,
  formatSessionFinishedText,
  formatSessionLiveText,
  formatSessionReminderText,
  isQuietHoursEat,
  MAX_SLEEP_MS,
  runLiveWatcherTick,
} from "../src/live_watcher.js";

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  let alarmMs = null;
  return {
    async get(key) {
      const v = map.get(key);
      return v === undefined ? undefined : structuredClone(v);
    },
    async put(key, val) {
      map.set(key, structuredClone(val));
    },
    async delete(key) {
      map.delete(key);
    },
    async setAlarm(ms) {
      alarmMs = ms;
    },
    async getAlarm() {
      return alarmMs;
    },
  };
}

function makeEnv(extra = {}) {
  return {
    TELEGRAM_BOT_TOKEN: "test-token",
    TELEGRAM_CHANNEL_ID: "-100123456",
    GITHUB_TOKEN: "test-gh-token",
    DISPATCH_SECRET: "test-dispatch-secret",
    DATA_BASE_URL: "https://example.test/data",
    ...extra,
  };
}

test("off-season alarm sleeps until 2027-02-24 testing (capped at 7d)", async () => {
  const storage = createMemoryStorage();
  const nowMs = Date.parse("2026-12-19T05:00:00Z");
  const calendar = {
    season: "2027",
    events: [
      {
        round: 1,
        name: "Bahrain Grand Prix",
        tbc: false,
        sessions: {
          fp1: { utc: "2027-03-12T11:30:00Z" },
        },
      },
    ],
  };

  const fetchImpl = async (url) => {
    if (String(url).includes("/calendar.json")) {
      return new Response(JSON.stringify(calendar), { status: 200 });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  const res = await runLiveWatcherTick(storage, makeEnv(), { fetchImpl, nowMs });
  assert.equal(res.mode, "sleeping");
  assert.equal(res.activeSession, null);
  assert.equal(res.nextSession.gpName, "Pre-Season Testing Day 1 (Sakhir)");
  assert.equal(res.nextSession.startIso, "2027-02-24T07:00:00.000Z");
  assert.equal(res.nextAlarmMs, nowMs + MAX_SLEEP_MS);
  assert.equal(await storage.getAlarm(), nowMs + MAX_SLEEP_MS);
  assert.equal(res.subrequests, 1);
});

test("quiet hours cover 23:00-07:00 EAT and silence live alerts", () => {
  // 20:30 UTC = 23:30 EAT (quiet)
  const quietMs = Date.parse("2026-10-11T20:30:00Z");
  assert.equal(isQuietHoursEat(quietMs), true);
  assert.equal(applyQuietHours(false, quietMs), true);

  // 12:00 UTC = 15:00 EAT (daytime)
  const dayMs = Date.parse("2026-10-11T12:00:00Z");
  assert.equal(isQuietHoursEat(dayMs), false);
  assert.equal(applyQuietHours(false, dayMs), false);
  assert.equal(applyQuietHours(true, dayMs), true);
});

test("formatters match Python watcher templates and lap estimation", () => {
  const startMs = Date.parse("2027-03-14T15:00:00Z"); // 18:00 EAT
  assert.equal(
    formatSessionReminderText("Bahrain Grand Prix", "gp", startMs, 30),
    "⏰ <b>Bahrain Grand Prix Race</b> starts in 30 min (18:00 EAT)"
  );
  assert.equal(
    formatSessionLiveText("Bahrain Grand Prix", "gp", { minutesIn: 15, estLap: 10, totalLaps: 57 }),
    "🟢 <b>Race LIVE</b> · ~Lap 10/57 (est.) · 15 min in\nBahrain Grand Prix"
  );
  assert.equal(
    formatSessionFinishedText("Bahrain Grand Prix", "gp"),
    "🏁 <b>Race finished</b>\nBahrain Grand Prix"
  );
  assert.equal(estimateCurrentLap(900, 57, 92), 10);
});

test("classifyLiveRaceControl categorizes flags, SC, VSC, penalties, investigations", () => {
  assert.equal(classifyLiveRaceControl({ flag: "RED", message: "RED FLAG", lap_number: 5 }).loud, true);
  assert.equal(classifyLiveRaceControl({ message: "SAFETY CAR DEPLOYED", lap_number: 12 }).loud, true);
  assert.equal(classifyLiveRaceControl({ message: "VIRTUAL SAFETY CAR DEPLOYED", lap_number: 22 }).loud, true);
  assert.equal(classifyLiveRaceControl({ message: "5 SECOND TIME PENALTY FOR CAR 4", lap_number: 30 }).loud, true);
  assert.equal(classifyLiveRaceControl({ message: "INCIDENT INVOLVING CAR 1 UNDER INVESTIGATION", lap_number: 18 }).loud, false);
  assert.equal(classifyLiveRaceControl({ flag: "BLUE", message: "WAVED BLUE FLAG FOR CAR 20" }), null);
});

test("full sprint race weekend replay through Worker DO with fake Telegram & OpenF1", async () => {
  const calendar = {
    season: "2026",
    events: [
      {
        round: 1,
        name: "Bahrain Grand Prix",
        circuit_id: "bahrain",
        tbc: false,
        sessions: {
          fp1: { utc: "2026-03-13T11:30:00Z" },
          sprintQualifying: { utc: "2026-03-13T15:30:00Z" },
          sprint: { utc: "2026-03-14T12:00:00Z" },
          qualifying: { utc: "2026-03-14T16:00:00Z" },
          gp: { utc: "2026-03-15T15:00:00Z" },
        },
      },
    ],
  };

  const openf1Sessions = [
    { session_key: 1001, session_name: "Practice 1", date_start: "2026-03-13T11:30:00Z" },
    { session_key: 1002, session_name: "Sprint Qualifying", date_start: "2026-03-13T15:30:00Z" },
    { session_key: 1003, session_name: "Sprint", date_start: "2026-03-14T12:00:00Z" },
    { session_key: 1004, session_name: "Qualifying", date_start: "2026-03-14T16:00:00Z" },
    { session_key: 1005, session_name: "Race", date_start: "2026-03-15T15:00:00Z" },
  ];

  const drivers = [
    { driver_number: 1, name_acronym: "VER", full_name: "Max Verstappen" },
    { driver_number: 4, name_acronym: "NOR", full_name: "Lando Norris" },
    { driver_number: 16, name_acronym: "LEC", full_name: "Charles Leclerc" },
  ];

  const rcBySession = {
    1001: [
      { date: "2026-03-13T11:45:00Z", lap_number: 4, flag: "RED", message: "RED FLAG" },
    ],
    1005: [
      { date: "2026-03-15T15:20:00Z", lap_number: 12, category: "SafetyCar", message: "SAFETY CAR DEPLOYED" },
      { date: "2026-03-15T15:22:00Z", lap_number: 13, message: "INCIDENT INVOLVING CAR 4 UNDER INVESTIGATION" },
      { date: "2026-03-15T15:35:00Z", lap_number: 22, message: "5 SECOND TIME PENALTY FOR CAR 4" },
    ],
  };

  const pitsBySession = {
    1005: [
      { date: "2026-03-15T15:25:00Z", driver_number: 1, lap_number: 16, stop_duration: 2.3 },
      { date: "2026-03-15T15:25:30Z", driver_number: 4, lap_number: 16, stop_duration: 2.7 },
    ],
  };

  const posBySession = {
    1005: [
      { date: "2026-03-15T15:05:00Z", driver_number: 1, position: 1 },
      { date: "2026-03-15T15:26:00Z", driver_number: 4, position: 1 },
    ],
  };

  const sentMessages = [];
  const editedMessages = [];
  const pinnedIds = [];
  const unpinnedIds = [];
  const dispatches = [];
  const descUpdates = [];
  let nextMsgId = 100;
  let openf1Calls = 0;

  const fetchImpl = async (url, init = {}) => {
    const u = String(url);
    if (u.includes("/calendar.json")) {
      return new Response(JSON.stringify(calendar), { status: 200 });
    }
    if (u.includes("api.openf1.org/v1/sessions")) {
      openf1Calls += 1;
      return new Response(JSON.stringify(openf1Sessions), { status: 200 });
    }
    if (u.includes("api.openf1.org/v1/drivers")) {
      openf1Calls += 1;
      return new Response(JSON.stringify(drivers), { status: 200 });
    }
    if (u.includes("api.openf1.org/v1/race_control")) {
      openf1Calls += 1;
      const parsed = new URL(u);
      const sk = Number(parsed.searchParams.get("session_key"));
      // Intentionally return all rows to test DO dedup even if upstream ignores date>
      return new Response(JSON.stringify(rcBySession[sk] || []), { status: 200 });
    }
    if (u.includes("api.openf1.org/v1/pit")) {
      openf1Calls += 1;
      const parsed = new URL(u);
      const sk = Number(parsed.searchParams.get("session_key"));
      return new Response(JSON.stringify(pitsBySession[sk] || []), { status: 200 });
    }
    if (u.includes("api.openf1.org/v1/position")) {
      openf1Calls += 1;
      const parsed = new URL(u);
      const sk = Number(parsed.searchParams.get("session_key"));
      return new Response(JSON.stringify(posBySession[sk] || []), { status: 200 });
    }
    if (u.includes("/sendMessage")) {
      const body = JSON.parse(init.body);
      const id = nextMsgId++;
      sentMessages.push({ id, ...body });
      return new Response(JSON.stringify({ ok: true, result: { message_id: id } }), { status: 200 });
    }
    if (u.includes("/editMessageText")) {
      const body = JSON.parse(init.body);
      editedMessages.push(body);
      return new Response(JSON.stringify({ ok: true, result: { message_id: body.message_id } }), { status: 200 });
    }
    if (u.includes("/pinChatMessage")) {
      pinnedIds.push(JSON.parse(init.body).message_id);
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    if (u.includes("/unpinChatMessage")) {
      unpinnedIds.push(JSON.parse(init.body).message_id);
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    if (u.includes("/setChatDescription")) {
      descUpdates.push(JSON.parse(init.body).description);
      return new Response(JSON.stringify({ ok: true, result: true }), { status: 200 });
    }
    throw new Error(`Unexpected URL: ${u}`);
  };

  const dispatchFn = async (_env, { source }) => {
    dispatches.push(source);
    return { ok: true, status: 204 };
  };

  const storage = createMemoryStorage();
  const env = makeEnv();

  // Sample ticks across all 5 sessions (pre-session, live ticks, duplicate retry tick, session end)
  const tickTimes = [
    // FP1
    "2026-03-13T10:30:00Z", // T-60 reminder + pin
    "2026-03-13T11:00:00Z", // T-30 edit
    "2026-03-13T11:46:00Z", // LIVE + red flag
    "2026-03-13T11:47:00Z", // LIVE repeat (must NOT duplicate red flag)
    "2026-03-13T12:31:00Z", // FINISHED + unpin + dispatch
    "2026-03-13T12:32:00Z", // Repeat tail tick (must NOT dispatch twice)
    // Sprint Qualifying
    "2026-03-13T14:40:00Z",
    "2026-03-13T15:35:00Z",
    "2026-03-13T16:16:00Z",
    // Sprint
    "2026-03-14T11:00:00Z",
    "2026-03-14T12:10:00Z",
    "2026-03-14T12:46:00Z",
    // Qualifying
    "2026-03-14T15:00:00Z",
    "2026-03-14T16:10:00Z",
    "2026-03-14T17:01:00Z",
    // Race
    "2026-03-15T14:00:00Z", // T-60 reminder + pin
    "2026-03-15T15:21:00Z", // LIVE + SC
    "2026-03-15T15:26:00Z", // LIVE + investigation + pits + lead change
    "2026-03-15T15:36:00Z", // LIVE + penalty
    "2026-03-15T15:37:00Z", // Repeat tick (must NOT duplicate any event)
    "2026-03-15T17:01:00Z", // FINISHED + unpin + dispatch
  ];

  let maxSubrequests = 0;
  let maxWallMs = 0;
  for (const iso of tickTimes) {
    const res = await runLiveWatcherTick(storage, env, {
      fetchImpl,
      nowMs: Date.parse(iso),
      dispatchFn,
    });
    assert.equal(res.mode, "active", `Expected active at ${iso}`);
    if (res.subrequests > maxSubrequests) maxSubrequests = res.subrequests;
    if ((res.wallMs || 0) > maxWallMs) maxWallMs = res.wallMs || 0;
  }

  // Free-tier budget assertions (Workers Free limit is 50 subrequests/run)
  assert.ok(maxSubrequests <= 15, `Max subrequests too high: ${maxSubrequests}`);
  assert.ok(maxWallMs < 50, `Wall time too high in replay: ${maxWallMs}ms`);
  assert.ok(openf1Calls > 0);

  // Every session got exactly 1 pinned reminder and 1 unpin at finish
  assert.equal(pinnedIds.length, 5);
  assert.equal(unpinnedIds.length, 5);

  // Exactly 1 GHA workflow_dispatch per ended session (no duplicates!)
  assert.deepEqual(dispatches, [
    "session_end:2026-R1-fp1",
    "session_end:2026-R1-sprintQualifying",
    "session_end:2026-R1-sprint",
    "session_end:2026-R1-qualifying",
    "session_end:2026-R1-gp",
  ]);

  // Verify race-control, pit stop, and lead-change messages were sent ONCE each
  const rcMsgs = sentMessages.filter((m) => m.text.includes("Race Control:"));
  assert.equal(rcMsgs.length, 4, `Expected 4 RC messages, got ${rcMsgs.length}`);
  assert.equal(rcMsgs.find((m) => m.text.includes("RED FLAG")).disable_notification, false);
  assert.equal(rcMsgs.find((m) => m.text.includes("SAFETY CAR")).disable_notification, false);
  assert.equal(rcMsgs.find((m) => m.text.includes("UNDER INVESTIGATION")).disable_notification, true);
  assert.equal(rcMsgs.find((m) => m.text.includes("TIME PENALTY")).disable_notification, false);

  const pitMsgs = sentMessages.filter((m) => m.text.includes("Pit Stops"));
  assert.equal(pitMsgs.length, 1);
  assert.equal(pitMsgs[0].disable_notification, true);
  assert.ok(pitMsgs[0].text.includes("VER"));
  assert.ok(pitMsgs[0].text.includes("NOR"));

  const leadMsgs = sentMessages.filter((m) => m.text.includes("Lead Change:"));
  assert.equal(leadMsgs.length, 1);
  assert.equal(leadMsgs[0].disable_notification, true);
  assert.ok(leadMsgs[0].text.includes("NOR takes P1 from VER"));

  // Channel description transitioned cleanly
  assert.ok(descUpdates.some((d) => d.includes("LIVE: Bahrain GP Race")));
  assert.ok(editedMessages.some((m) => m.text.includes("Race finished")));
});

test("/live/status enforces X-Dispatch-Secret", async () => {
  const req = new Request("https://worker.test/live/status", { method: "GET" });
  const res = await handleWebhookRequest(req, makeEnv());
  assert.equal(res.status, 401);
});

test("findSessionWindow picks upcoming session accurately", () => {
  const cal = {
    season: "2027",
    events: [
      {
        round: 1,
        name: "Bahrain Grand Prix",
        tbc: false,
        sessions: { fp1: { utc: "2027-03-12T11:30:00Z" } },
      },
    ],
  };
  const { active, next } = findSessionWindow(cal, Date.parse("2027-03-12T10:20:00Z"));
  assert.equal(active.sessionKey, "fp1");
  assert.equal(next, null);
});
