// Phase 2: Telegram outage simulation for the Worker live watcher. Zero duplicates, zero silent losses.
import assert from "node:assert/strict";
import test from "node:test";
import {
  emptyDelivery,
  firstLineKey,
  markLate,
  outboxBusy,
  post,
  processOutbox,
  tgSend,
} from "../src/delivery.js";
import { runLiveWatcherTick } from "../src/live_watcher.js";

const ENV = { TELEGRAM_BOT_TOKEN: "t", TELEGRAM_CHANNEL_ID: "-100", OWNER_ID: "42" };
const T0 = Date.parse("2027-03-14T12:00:00Z");

// A channel with gap-free numbers. sendMessage modes: ok | timeout_posted | timeout_lost | 429 | 502_posted | 502_lost.
function fakeTelegram(firstId = 500) {
  const tg = { messages: new Map(), nextId: firstId, script: [], mode: "ok", probeDown: false, owner: [], calls: [] };
  const json = (status, body) => new Response(body === null ? "<html>Bad Gateway</html>" : JSON.stringify(body), { status });
  tg.fetch = async (url, init) => {
    const method = String(url).split("/").pop();
    const p = JSON.parse(init.body);
    tg.calls.push(method);
    if (method === "sendMessage") {
      const mode = tg.script.length ? tg.script.shift() : tg.mode;
      if (mode === "429") return json(429, { ok: false, description: "Too Many Requests", parameters: { retry_after: 20 } });
      if (mode.endsWith("_posted")) tg.messages.set(tg.nextId++, p.text);
      if (mode.startsWith("timeout")) throw new Error("The operation timed out");
      if (mode.startsWith("502")) return json(502, null);
      const id = tg.nextId++;
      tg.messages.set(id, p.text);
      return json(200, { ok: true, result: { message_id: id, text: p.text } });
    }
    if (method === "forwardMessage") {
      if (tg.probeDown || tg.mode.startsWith("502")) return json(502, null);
      const t = tg.messages.get(p.message_id);
      if (t === undefined) return json(400, { ok: false, description: "Bad Request: message to forward not found" });
      const copy = 9000 + tg.owner.length;
      tg.owner.push(copy);
      return json(200, { ok: true, result: { message_id: copy, text: t.replace(/<[^>]+>/g, "") } });
    }
    if (method === "deleteMessage") {
      tg.owner = tg.owner.filter((x) => x !== p.message_id);
      return json(200, { ok: true, result: true });
    }
    if (tg.mode.startsWith("502")) return json(502, null);
    return json(200, { ok: true, result: true });
  };
  tg.copies = (needle) => [...tg.messages.values()].filter((t) => t.includes(needle)).length;
  tg.alerts = () => [...tg.messages.values()].filter((t) => t.includes("Bot status"));
  return tg;
}

function ctxAt(tg, d, nowMs, env = ENV) {
  return { env, fetchImpl: tg.fetch, channelId: env.TELEGRAM_CHANNEL_ID, nowMs, d, changed: false };
}

async function seed(tg, d) {
  const r = await post(ctxAt(tg, d, T0 - 600_000), "🏁 <b>Seed</b>");
  assert.equal(r.ok, true);
}

test("tgSend sorts answers into ok / retry / unknown / refused", async () => {
  const tg = fakeTelegram();
  tg.script = ["ok", "429", "502_lost", "timeout_lost"];
  const kinds = [];
  for (let i = 0; i < 4; i++) kinds.push((await tgSend(ENV, "sendMessage", { text: "x" }, tg.fetch)).kind);
  assert.deepEqual(kinds, ["ok", "retry", "unknown", "unknown"]);
  const refused = await tgSend(ENV, "forwardMessage", { message_id: 1 }, tg.fetch);
  assert.equal(refused.kind, "refused");
  const notMod = await tgSend(ENV, "editMessageText", {}, async () => new Response(JSON.stringify({ ok: false, description: "Bad Request: message is not modified" }), { status: 400 }));
  assert.equal(notMod.ok, true);
});

test("timeout that DID post: found by number check, never doubled", async () => {
  const tg = fakeTelegram();
  const d = emptyDelivery();
  await seed(tg, d);
  tg.script = ["timeout_posted"];
  const r = await post(ctxAt(tg, d, T0), "🚩 <b>RED FLAG</b>");
  assert.equal(r.pending, true);
  assert.equal(d.outbox[0].status, "checking");
  await processOutbox(ctxAt(tg, d, T0 + 30_000)); // too early: nothing
  assert.equal(d.outbox[0].status, "checking");
  await processOutbox(ctxAt(tg, d, T0 + 70_000));
  assert.equal(d.outbox[0].status, "done");
  assert.equal(tg.copies("RED FLAG"), 1);
  assert.deepEqual(tg.owner, [], "the owner-chat copy is deleted at once");
});

test("timeout that did NOT post: sent again once, with ⏪", async () => {
  const tg = fakeTelegram();
  const d = emptyDelivery();
  await seed(tg, d);
  tg.script = ["timeout_lost"];
  await post(ctxAt(tg, d, T0), "🚩 <b>RED FLAG</b>");
  await processOutbox(ctxAt(tg, d, T0 + 70_000));
  assert.equal(tg.copies("RED FLAG"), 1);
  assert.ok([...tg.messages.values()].some((t) => t.startsWith("⏪ 🚩")));
  await processOutbox(ctxAt(tg, d, T0 + 140_000));
  assert.equal(tg.copies("RED FLAG"), 1);
});

test("429: waits retry_after, keeps order, posts once", async () => {
  const tg = fakeTelegram();
  const d = emptyDelivery();
  tg.script = ["429"];
  const a = await post(ctxAt(tg, d, T0), "🟡 <b>Yellow</b> S1");
  assert.equal(a.pending, true);
  await processOutbox(ctxAt(tg, d, T0 + 10_000)); // before retry_after (20 s)
  assert.equal(tg.copies("Yellow"), 0);
  await processOutbox(ctxAt(tg, d, T0 + 21_000));
  assert.equal(tg.copies("Yellow"), 1);
  assert.equal(d.outbox[0].status, "done");
});

test("no owner id: the check is impossible, so it is unclear, never resent, one alert", async () => {
  const tg = fakeTelegram();
  const d = emptyDelivery();
  const env = { ...ENV, OWNER_ID: "" };
  await post(ctxAt(tg, d, T0 - 600_000, env), "🏁 <b>Seed</b>");
  tg.script = ["timeout_lost"];
  await post(ctxAt(tg, d, T0, env), "🚩 <b>RED FLAG</b>");
  await processOutbox(ctxAt(tg, d, T0 + 70_000, env));
  await processOutbox(ctxAt(tg, d, T0 + 140_000, env));
  assert.equal(d.outbox[0].status, "unclear");
  assert.equal(tg.alerts().filter((t) => t.includes("Could not confirm")).length, 1);
  assert.equal([...tg.messages.values()].filter((t) => t.startsWith("🚩") || t.startsWith("⏪")).length, 0);
});

test("1.5 hours of 502: zero duplicates, nothing lost silently, one alert each way", async () => {
  const tg = fakeTelegram();
  const d = emptyDelivery();
  await seed(tg, d);
  tg.mode = "502_lost";
  // One minute ticks for 90 minutes; a race-control message every 5 minutes; some 502s did post.
  for (let m = 0; m <= 90; m++) {
    const now = T0 + m * 60_000;
    const ctx = ctxAt(tg, d, now);
    await processOutbox(ctx);
    if (m % 5 === 0) {
      tg.script = m % 20 === 5 ? ["502_posted"] : [];
      await post(ctx, `🟡 <b>Flag number ${m}</b>`);
    }
  }
  assert.equal(tg.alerts().length, 0, "nothing gets through while Telegram answers 502");
  tg.mode = "ok";
  for (let m = 91; m <= 130; m++) await processOutbox(ctxAt(tg, d, T0 + m * 60_000));
  assert.equal(outboxBusy(d), false);
  for (let m = 0; m <= 90; m += 5) assert.ok(tg.copies(`Flag number ${m}</b>`) <= 1, `duplicate of ${m}`);
  const listed = tg.alerts().join("\n");
  for (const item of d.outbox.filter((x) => x.text.includes("Flag number"))) {
    const n = item.text.match(/Flag number (\d+)/)[1];
    if (item.status === "done") assert.equal(tg.copies(`Flag number ${n}</b>`), 1);
    else {
      assert.equal(item.status, "dropped", `flag ${n} is ${item.status}`);
      assert.ok(listed.includes(`Flag number ${n}`), `flag ${n} is listed`);
      assert.equal(tg.copies(`Flag number ${n}</b>`), 0);
    }
  }
  assert.ok(d.outbox.some((x) => x.status === "dropped"), "old ones are listed, not sent");
  assert.ok(d.outbox.some((x) => x.status === "done" && x.text.includes("Flag number 90")), "fresh ones go out");
  assert.equal(tg.alerts().filter((t) => t.includes("answering the live watcher again")).length, 1);
  assert.equal(tg.alerts().filter((t) => t.includes("older than 30 min")).length, 1);
});

test("outage alert once after 5 minutes when alerts can still get through", async () => {
  const tg = fakeTelegram();
  const d = emptyDelivery();
  await seed(tg, d);
  // Only the post itself fails (e.g. one method broken); alerts work.
  for (let m = 0; m <= 8; m++) {
    tg.script = ["502_lost"];
    await post(ctxAt(tg, d, T0 + m * 60_000), `x${m} <b>y</b>`);
  }
  assert.equal(tg.alerts().filter((t) => t.includes("not answering")).length, 1);
});

test("live watcher: a reminder with an unclear answer is never posted twice and gets pinned", async () => {
  const tg = fakeTelegram();
  const calendar = { season: "2027", events: [{ round: 1, name: "Bahrain Grand Prix", tbc: false, sessions: { fp1: { utc: "2027-03-12T11:30:00Z" } } }] };
  const fetchImpl = async (url, init) => {
    if (String(url).includes("/calendar.json")) return new Response(JSON.stringify(calendar), { status: 200 });
    if (String(url).includes("api.telegram.org")) return tg.fetch(url, init);
    return new Response("[]", { status: 200 });
  };
  const map = new Map();
  const storage = {
    get: async (k) => structuredClone(map.get(k)),
    put: async (k, v) => map.set(k, structuredClone(v)),
    setAlarm: async () => {},
    getAlarm: async () => null,
  };
  const env = { ...ENV, DATA_BASE_URL: "https://example.test/data" };
  // Seed a known message number.
  map.set("watcherState", { delivery: { outbox: [], down: null, knownIds: [499], seq: 0 } });
  tg.nextId = 500;
  tg.script = ["timeout_posted"];
  const start = Date.parse("2027-03-12T11:30:00Z");
  const r1 = await runLiveWatcherTick(storage, env, { fetchImpl, nowMs: start - 30 * 60_000 });
  assert.ok(r1.actions.includes("reminder_pending"));
  await runLiveWatcherTick(storage, env, { fetchImpl, nowMs: start - 29 * 60_000 });
  await runLiveWatcherTick(storage, env, { fetchImpl, nowMs: start - 28 * 60_000 });
  assert.equal(tg.copies("FP1"), 1, "one reminder in the channel");
  const st = map.get("watcherState");
  const entry = Object.values(st.sessionStatus)[0];
  assert.equal(entry.messageId, 500);
  assert.equal(entry.pinned, true);
});

test("firstLineKey and markLate", () => {
  assert.equal(firstLineKey("🚩 <b>RED FLAG</b> &amp; more\nnext"), "red flag more");
  assert.equal(markLate("🚩 x"), "⏪ 🚩 x");
  assert.equal(markLate("⏪ x"), "⏪ x");
});
