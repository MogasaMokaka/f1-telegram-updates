// Phase 5: private-chat button menu.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { handleWebhookRequest } from "../src/index.js";
import { editScreen, render, resetMenuCache, TAPS_PER_MIN, TYPED_PER_MIN } from "../src/menu.js";

const SITE = new URL("../../site/data/", import.meta.url);
const files = Object.fromEntries(
  ["next.json", "standings.json", "last_race.json", "calendar.json", "fia.json", "season_stats.json"].map((f) => [f, readFileSync(new URL(f, SITE), "utf8")])
);
const ENV = {
  TELEGRAM_BOT_TOKEN: "tg",
  TELEGRAM_WEBHOOK_SECRET: "hook",
  DATA_BASE_URL: "https://data.test/data",
  DASHBOARD_URL: "https://dash.test/",
  OWNER_ID: "7001",
};
const NOW = Date.parse("2026-12-21T09:00:00Z");

function world({ down = false, editError = null } = {}) {
  const calls = [];
  const state = { down };
  const fetchImpl = async (url, init = {}) => {
    const u = String(url);
    const body = init.body ? JSON.parse(init.body) : null;
    calls.push({ url: u, method: u.split("/").pop(), body });
    if (u.startsWith("https://data.test/")) {
      if (state.down) return new Response("bad gateway", { status: 502 });
      const f = u.split("/").pop();
      return files[f] ? new Response(files[f], { status: 200 }) : new Response("nf", { status: 404 });
    }
    if (u.includes("api.telegram.org")) {
      if (u.endsWith("/editMessageText") && editError) return new Response(JSON.stringify({ ok: false, description: editError }), { status: 400 });
      return new Response(JSON.stringify({ ok: true, result: { message_id: 77 } }));
    }
    return new Response(JSON.stringify({ workflow_runs: [] }));
  };
  return { calls, fetchImpl, state, tg: () => calls.filter((c) => c.url.includes("api.telegram.org")) };
}

function msg(text, { from = 555, type = "private" } = {}) {
  return new Request("https://w/", {
    method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": "hook", "Content-Type": "application/json" },
    body: JSON.stringify({ message: { message_id: 3, text, from: { id: from }, chat: { id: from, type } } }),
  });
}
function tap(data, { from = 555, messageId = 40 } = {}) {
  return new Request("https://w/", {
    method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": "hook", "Content-Type": "application/json" },
    body: JSON.stringify({ callback_query: { id: "cq1", data, from: { id: from }, message: { message_id: messageId, chat: { id: from, type: "private" } } } }),
  });
}
const buttons = (scr) => scr.replyMarkup.inline_keyboard.flat();
const datas = (scr) => buttons(scr).map((b) => b.callback_data).filter(Boolean);

const ALL_ROUTES = ["m:menu", "m:help", "nx", "sd:d", "sd:c", "rs:r", "rs:q", "rs:s", "cl:0", "cl:1", "cl:2", "ce:1:0", "ce:24:2", "fa:0", "fa:1", "fd:67:0", "fd:62:0"];

test("every screen renders with the right navigation, and all callback data < 64 bytes", async () => {
  resetMenuCache();
  const w = world();
  const seen = new Set();
  const queue = [...ALL_ROUTES];
  while (queue.length) {
    const r = queue.shift();
    if (seen.has(r)) continue;
    seen.add(r);
    const scr = await render(r, ENV, { fetchImpl: w.fetchImpl, nowMs: NOW, owner: false });
    assert.ok(scr.richHtml.startsWith("<h1>"), r);
    assert.ok(scr.text.length > 10, r);
    assert.ok(!scr.richHtml.includes("Couldn't load"), `${r} should load`);
    for (const d of datas(scr)) {
      assert.ok(Buffer.byteLength(d) < 64, `${d} too long`);
      if (!seen.has(d)) queue.push(d);
    }
    if (r === "m:menu") {
      assert.ok(!datas(scr).includes("m:st"), "no Status for non-owners");
      assert.ok(buttons(scr).some((b) => b.web_app?.url === "https://dash.test/"), "dashboard web_app button");
    } else {
      const labels = buttons(scr).map((b) => b.text);
      assert.ok(labels.includes("⬅️ Back") && labels.includes("🏠 Menu"), `${r} has Back + Menu`);
      assert.equal(buttons(scr).find((b) => b.text === "🏠 Menu").callback_data, "m:menu");
    }
  }
  assert.ok(seen.size >= 20, `visited ${seen.size} screens`);
});

test("Back goes to the screen it came from", async () => {
  resetMenuCache();
  const w = world();
  const back = async (r) => buttons(await render(r, ENV, { fetchImpl: w.fetchImpl, nowMs: NOW })).find((b) => b.text === "⬅️ Back").callback_data;
  assert.equal(await back("ce:5:1"), "cl:1");
  assert.equal(await back("fd:67:0"), "fa:0");
  assert.equal(await back("sd:c"), "m:menu");
  assert.equal(await back("rs:s"), "m:menu");
});

test("tabs and content: standings, results, calendar paging, FIA strict fields", async () => {
  resetMenuCache();
  const w = world();
  const r = (x) => render(x, ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  const sd = await r("sd:c");
  assert.ok(sd.richHtml.includes("Constructors"));
  assert.ok(buttons(sd).some((b) => b.text === "• 🏗 Constructors •"));
  const rs = await r("rs:s");
  assert.ok(rs.richHtml.includes("no sprint"));
  const cal = await r("cl:0");
  assert.ok(datas(cal).includes("cl:1") && !datas(cal).includes("cl:-1"));
  const ce = await r("ce:1:0");
  assert.ok(/EAT/.test(ce.richHtml));
  const fd = await r("fd:67:0");
  assert.ok(fd.richHtml.includes("<th>Ruling 2</th>"));
  assert.ok(fd.richHtml.includes("Car 1 (Lando Norris)"));
  assert.ok(fd.richHtml.includes("<b>What it means:</b> Petition rejected - Norris&#39;s") || fd.richHtml.includes("<b>What it means:</b> Petition rejected - Norris's"));
  assert.ok(buttons(fd).some((b) => b.url?.startsWith("https://www.fia.com/")));
});

test("typed commands open the same screen as a NEW message; plain text opens the menu", async () => {
  resetMenuCache();
  const w = world();
  await handleWebhookRequest(msg("/constructors"), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  const sent = w.tg().at(-1);
  assert.equal(sent.method, "sendRichMessage");
  assert.ok(sent.body.rich_message.html.includes("Constructors"));
  assert.ok(sent.body.reply_markup.inline_keyboard.flat().some((b) => b.callback_data === "sd:d"));
  for (const t of ["hello", "/start", "/menu"]) {
    await handleWebhookRequest(msg(t, { from: 556 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
    assert.ok(w.tg().at(-1).body.rich_message.html.includes("F1 Updates"), t);
  }
  await handleWebhookRequest(msg("/help", { from: 557 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  assert.ok(w.tg().at(-1).body.rich_message.html.includes("Help"));
  await handleWebhookRequest(msg("/driver NOR", { from: 558 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  const drv = w.tg().at(-1).body;
  assert.ok(drv.rich_message.html.includes("Norris"));
  assert.equal(drv.reply_markup.inline_keyboard.flat().find((b) => b.text === "⬅️ Back").callback_data, "sd:d");
});

test("a tap edits the same message; not modified is fine; an uneditable message gets a fresh one", async () => {
  resetMenuCache();
  let w = world();
  await handleWebhookRequest(tap("sd:d"), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  const methods = w.tg().map((c) => c.method);
  assert.deepEqual(methods, ["answerCallbackQuery", "editMessageText"]);
  assert.equal(w.tg()[1].body.message_id, 40);
  w = world({ editError: "Bad Request: message is not modified: specified new message content and reply markup are exactly the same" });
  await handleWebhookRequest(tap("sd:d", { from: 600 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  assert.equal(w.tg().filter((c) => c.method.startsWith("send")).length, 0);
  w = world({ editError: "Bad Request: message can't be edited" });
  const res = await editScreen(ENV, 1, 40, { richHtml: "<h1>x</h1>", text: "x", replyMarkup: { inline_keyboard: [] } }, w.fetchImpl);
  assert.equal(res.how, "fresh");
  assert.ok(w.tg().some((c) => c.method === "sendRichMessage"));
});

test("errors: ⚠️ screen with Try again (same callback) + Menu; stale cache shown instead when possible", async () => {
  resetMenuCache();
  const w = world({ down: true });
  const err = await render("sd:d", ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  assert.ok(err.richHtml.includes("Couldn't load right now"));
  assert.deepEqual(datas(err), ["sd:d", "m:menu"]);
  assert.equal(buttons(err)[0].text, "🔁 Try again");
  // Load once while up, then go down after the fresh window: the saved copy is shown.
  w.state.down = false;
  await render("fa:0", ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  w.state.down = true;
  const stale = await render("fa:0", ENV, { fetchImpl: w.fetchImpl, nowMs: NOW + 5 * 60_000 });
  assert.ok(stale.richHtml.includes("last saved copy"));
  assert.ok(!stale.richHtml.includes("Couldn't load"));
});

test("rate limits: typed 10/min, taps 30/min on data screens, one notice then silence, owner exempt", async () => {
  resetMenuCache();
  let w = world();
  for (let i = 0; i < TYPED_PER_MIN + 4; i++) await handleWebhookRequest(msg("/next", { from: 700 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW + i });
  const sends = w.tg().filter((c) => c.method === "sendRichMessage" || c.method === "sendMessage");
  assert.equal(sends.length, TYPED_PER_MIN + 1);
  assert.match(sends.at(-1).body.text, /Too many requests/);
  // Next minute: allowed again.
  await handleWebhookRequest(msg("/next", { from: 700 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW + 61_000 });
  assert.equal(w.tg().at(-1).method, "sendRichMessage");

  w = world();
  for (let i = 0; i < TAPS_PER_MIN + 3; i++) await handleWebhookRequest(tap("sd:d", { from: 701 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW + i });
  assert.equal(w.tg().filter((c) => c.method === "editMessageText").length, TAPS_PER_MIN);
  const answers = w.tg().filter((c) => c.method === "answerCallbackQuery");
  assert.equal(answers.filter((a) => a.body.text).length, 1, "one toast");
  // Menus and help are free.
  await handleWebhookRequest(tap("m:menu", { from: 701 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW + 50 });
  assert.equal(w.tg().at(-1).method, "editMessageText");

  w = world();
  for (let i = 0; i < 40; i++) await handleWebhookRequest(tap("sd:d", { from: 7001 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW + i });
  assert.equal(w.tg().filter((c) => c.method === "editMessageText").length, 40, "owner exempt");
});

test("owner sees ⚙️ Status; others tapping m:st just get the menu", async () => {
  resetMenuCache();
  const w = world();
  await handleWebhookRequest(msg("/menu", { from: 7001 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  assert.ok(w.tg().at(-1).body.reply_markup.inline_keyboard.flat().some((b) => b.callback_data === "m:st"));
  await handleWebhookRequest(tap("m:st", { from: 555 }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  const edited = w.tg().at(-1).body;
  assert.ok(edited.rich_message.html.includes("F1 Updates"));
  assert.ok(!edited.rich_message.html.includes("Bot status"));
});

test("group chats keep the plain command replies (no menu)", async () => {
  resetMenuCache();
  const w = world();
  await handleWebhookRequest(msg("/standings", { from: -100, type: "group" }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  const sent = w.tg().at(-1).body;
  assert.ok(!JSON.stringify(sent.reply_markup || {}).includes("m:menu"));
  await handleWebhookRequest(msg("hello", { from: -101, type: "group" }), ENV, { fetchImpl: w.fetchImpl, nowMs: NOW });
  assert.equal(w.tg().length, 1, "plain text in a group is ignored");
});
