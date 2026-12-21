/**
 * Private-chat button menu (one router, every tap edits the same message).
 *
 * /start, /help, /menu and plain text open the main menu. Typed /next, /standings,
 * /constructors, /results, /quali, /calendar, /driver open the same screens as a new message.
 * Every screen but the main menu has ⬅️ Back (the screen it came from) + 🏠 Menu.
 *
 * Callback data (always < 64 bytes):
 *   m:menu | m:help | m:st           main menu, help, owner status
 *   nx                               next race
 *   sd:d | sd:c                      standings drivers / constructors
 *   rs:r | rs:q | rs:s               results race / qualifying / sprint
 *   cl:<page> | ce:<round>:<page>    calendar page, one round (Back = its page)
 *   fa:<page> | fd:<doc>:<page>      FIA documents page, one document (Back = its page)
 *
 * Data comes only from the exported GitHub Pages JSON (strict per season, already mapped:
 * car numbers are never mapped here), with a short in-memory cache. When a fetch fails a
 * stale copy is shown rather than an error; with no copy at all: "⚠️ Couldn't load right now".
 * Rate limits are in memory (no KV writes per tap): typed 10/min per chat, data taps 30/min,
 * owner exempt; over the limit one notice, then silence for that minute.
 */

import { esc, handleCommand } from "./commands.js";
import { fetchSiteJson } from "./data.js";

export const CACHE_FRESH_MS = 60_000;
export const CACHE_STALE_MS = 24 * 3600_000;
export const TYPED_PER_MIN = 10;
export const TAPS_PER_MIN = 30;
export const CAL_PAGE = 8;
export const FIA_PAGE = 6;

const DATA_PREFIXES = ["nx", "sd", "rs", "cl", "ce", "fa", "fd", "m:st"];

// ---- tiny in-memory cache (per isolate) ---------------------------------------------------
const cache = new Map();
export function resetMenuCache() {
  cache.clear();
  limits.clear();
}

/**
 * A fetch with a short in-memory cache by URL. When the network fails (or answers non-2xx)
 * and a copy younger than a day exists, that copy is served and ctx.stale is set.
 */
export function cachedFetch(fetchImpl, ctx) {
  return async (url, init) => {
    const key = String(url);
    const hit = cache.get(key);
    if (hit && ctx.nowMs - hit.at < CACHE_FRESH_MS) return new Response(hit.body, { status: 200 });
    let res = null;
    try {
      res = await fetchImpl(url, init);
    } catch (err) {
      if (hit && ctx.nowMs - hit.at < CACHE_STALE_MS) {
        ctx.stale = true;
        return new Response(hit.body, { status: 200 });
      }
      throw err;
    }
    if (!res.ok) {
      if (hit && ctx.nowMs - hit.at < CACHE_STALE_MS) {
        ctx.stale = true;
        return new Response(hit.body, { status: 200 });
      }
      return res;
    }
    const body = await res.text();
    cache.set(key, { body, at: ctx.nowMs });
    if (cache.size > 50) cache.delete(cache.keys().next().value);
    return new Response(body, { status: 200 });
  };
}

/** One site JSON file through ctx.fetchImpl (already cached). Returns { data, stale }. */
export async function loadJson(env, file, ctx) {
  const data = await fetchSiteJson(env, file, ctx.fetchImpl);
  return { data, stale: Boolean(ctx.stale) };
}

// ---- rate limits ---------------------------------------------------------------------------
const limits = new Map();
/** "ok" | "notice" (first time over the limit this minute) | "silent". */
export function rateCheck(key, max, nowMs) {
  const minute = Math.floor(nowMs / 60_000);
  let e = limits.get(key);
  if (!e || e.minute !== minute) e = { minute, n: 0, told: false };
  e.n += 1;
  limits.set(key, e);
  if (limits.size > 5000) {
    for (const [k, v] of limits) if (v.minute !== minute) limits.delete(k);
  }
  if (e.n <= max) return "ok";
  if (!e.told) {
    e.told = true;
    return "notice";
  }
  return "silent";
}

export function isDataRoute(data) {
  return DATA_PREFIXES.some((p) => data === p || data.startsWith(`${p}:`));
}

// ---- buttons ---------------------------------------------------------------------------------
const btn = (text, data) => ({ text, callback_data: data });
const nav = (back) => [btn("⬅️ Back", back), btn("🏠 Menu", "m:menu")];

function dashboardUrl(env, tab = null) {
  const base = String(env?.DASHBOARD_URL || "https://mogasamokaka.github.io/f1-telegram-updates/").replace(/\/?$/, "/");
  return tab ? `${base}#${tab}` : base;
}
const dashBtn = (env, tab = null, label = "📊 Open Dashboard") => ({ text: label, web_app: { url: dashboardUrl(env, tab) } });

function screen(title, bodyRich, bodyText, rows) {
  return {
    richHtml: `<h1>${esc(title)}</h1>\n${bodyRich}`,
    text: `<b>${esc(title)}</b>\n\n${bodyText}`,
    replyMarkup: { inline_keyboard: rows },
  };
}

function staleNote(stale) {
  return stale ? { rich: "\n<p><i>Showing the last saved copy; live data could not be loaded.</i></p>", text: "\n\n<i>Last saved copy.</i>" } : { rich: "", text: "" };
}

export function errorScreen(retryData) {
  return screen(
    "⚠️ Couldn't load right now",
    "<p>The data could not be loaded. Please try again in a moment.</p>",
    "The data could not be loaded. Please try again in a moment.",
    [[btn("🔁 Try again", retryData), btn("🏠 Menu", "m:menu")]]
  );
}

// ---- screens -----------------------------------------------------------------------------------
export function mainMenu(env, { owner = false } = {}) {
  const rows = [
    [btn("🏁 Next race", "nx"), btn("🏆 Standings", "sd:d")],
    [btn("📋 Results", "rs:r"), btn("📅 Calendar", "cl:0")],
    [btn("📄 FIA", "fa:0"), btn("ℹ️ Help", "m:help")],
    [dashBtn(env)],
  ];
  if (owner) rows.push([btn("⚙️ Status", "m:st")]);
  return {
    richHtml: "<h1>🏎 F1 Updates</h1>\n<p>Pick a screen. Every button updates this message.</p>",
    text: "🏎 <b>F1 Updates</b>\n\nPick a screen. Every button updates this message.",
    replyMarkup: { inline_keyboard: rows },
  };
}

function helpScreen(env) {
  const lines = [
    ["🏁 Next race", "schedule in EAT and countdown"],
    ["🏆 Standings", "drivers and constructors"],
    ["📋 Results", "last race, qualifying, sprint"],
    ["📅 Calendar", "every round, tap one for its sessions"],
    ["📄 FIA", "latest stewards' documents"],
    ["Typed", "/next /standings /constructors /results /quali /calendar /driver VER"],
  ];
  const rich = `<table bordered striped>\n${lines.map(([a, b]) => `<tr><th>${esc(a)}</th><td>${esc(b)}</td></tr>`).join("\n")}\n</table>\n<p>All times are East Africa Time (EAT).</p>`;
  const text = `${lines.map(([a, b]) => `<b>${esc(a)}</b> — ${esc(b)}`).join("\n")}\n\nAll times are East Africa Time (EAT).`;
  return screen("ℹ️ Help", rich, text, [[dashBtn(env)], nav("m:menu")]);
}

/** Reuse a typed-command renderer (same text) and give it the menu's buttons. */
async function fromCommand(cmd, args, env, ctx, tabsRow, back) {
  const r = await handleCommand(cmd, args, env, { fetchImpl: ctx.fetchImpl, nowMs: ctx.nowMs, chatType: "menu" });
  const note = staleNote(ctx.stale);
  return { richHtml: `${r.richHtml}${note.rich}`, text: `${r.text}${note.text}`, replyMarkup: { inline_keyboard: [...(tabsRow ? [tabsRow] : []), nav(back)] } };
}

const tab = (label, data, on) => btn(on ? `• ${label} •` : label, data);

async function resultsSprint(env, ctx) {
  const { data, stale } = await loadJson(env, "last_race.json", ctx);
  const sprint = Array.isArray(data?.sprint) ? data.sprint : [];
  const title = `⚡ ${data?.season || ""} ${data?.race_name || "Grand Prix"} — Sprint`;
  const tabs = [tab("Race", "rs:r", false), tab("Quali", "rs:q", false), tab("Sprint", "rs:s", true)];
  const note = staleNote(stale);
  if (!sprint.length) {
    return screen(title, `<p>The last Grand Prix had no sprint.</p>${note.rich}`, `The last Grand Prix had no sprint.${note.text}`, [tabs, nav("m:menu")]);
  }
  const rows = sprint.slice(0, 10).map((r) => [String(r.position), r.name || r.code || "", r.team || "", r.time || r.status || ""]);
  const rich = `<table bordered striped>\n<tr><th>Pos</th><th>Driver</th><th>Team</th><th>Time</th></tr>\n${rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("\n")}\n</table>${note.rich}`;
  const text = `${rows.map((r) => `${esc(r[0])}. ${esc(r[1])} — ${esc(r[3])}`).join("\n")}${note.text}`;
  return screen(title, rich, text, [tabs, nav("m:menu")]);
}

function fmtRange(a, b) {
  if (!a) return "TBD";
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const p = (s) => {
    const [y, m, d] = String(s).split("-").map(Number);
    return { m: mon[(m || 1) - 1], d };
  };
  const x = p(a);
  const y = b ? p(b) : null;
  if (!y || (x.m === y.m && x.d === y.d)) return `${x.d} ${x.m}`;
  return x.m === y.m ? `${x.d}–${y.d} ${x.m}` : `${x.d} ${x.m} – ${y.d} ${y.m}`;
}

function eatTime(iso) {
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "TBC";
  const d = new Date(ms + 3 * 3600_000);
  const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  return `${days[d.getUTCDay()]} ${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
}

const SESSION_LABELS = [
  ["fp1", "FP1"],
  ["fp2", "FP2"],
  ["fp3", "FP3"],
  ["sprintQualifying", "Sprint Quali"],
  ["sprint", "Sprint"],
  ["qualifying", "Qualifying"],
  ["gp", "Race"],
];

async function calendarPage(env, ctx, page) {
  const { data, stale } = await loadJson(env, "calendar.json", ctx);
  const events = Array.isArray(data?.events) ? data.events : [];
  const pages = Math.max(1, Math.ceil(events.length / CAL_PAGE));
  const p = Math.min(Math.max(0, page), pages - 1);
  const slice = events.slice(p * CAL_PAGE, (p + 1) * CAL_PAGE);
  const title = `📅 ${data?.season || ""} Calendar${pages > 1 ? ` (${p + 1}/${pages})` : ""}`;
  const note = staleNote(stale);
  if (!events.length) return screen(title, `<p>Calendar not available yet.</p>${note.rich}`, `Calendar not available yet.${note.text}`, [nav("m:menu")]);
  const done = (ev) => Date.parse(`${ev.end_date || ev.start_date}T23:59:59Z`) < ctx.nowMs;
  const rows = slice.map((ev) => [ev.round ?? "—", `${done(ev) ? "✓ " : ""}${ev.name || ""}`, fmtRange(ev.start_date, ev.end_date), ev.is_sprint ? "Sprint" : ""]);
  const rich = `<table bordered striped>\n<tr><th>Rd</th><th>Grand Prix</th><th>Dates</th><th></th></tr>\n${rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("\n")}\n</table>${note.rich}`;
  const text = `${rows.map((r) => `${esc(r[0])}. ${esc(r[1])} — ${esc(r[2])}${r[3] ? " ⚡" : ""}`).join("\n")}${note.text}`;
  const roundBtns = [];
  for (let i = 0; i < slice.length; i += 4) {
    roundBtns.push(slice.slice(i, i + 4).map((ev) => btn(`R${ev.round ?? "?"}`, `ce:${ev.round ?? 0}:${p}`)));
  }
  const pager = [];
  if (p > 0) pager.push(btn("◀️ Prev", `cl:${p - 1}`));
  if (p < pages - 1) pager.push(btn("Next ▶️", `cl:${p + 1}`));
  return screen(title, rich, text, [...roundBtns, ...(pager.length ? [pager] : []), nav("m:menu")]);
}

async function calendarRound(env, ctx, round, page) {
  const { data, stale } = await loadJson(env, "calendar.json", ctx);
  const ev = (data?.events || []).find((e) => String(e.round) === String(round));
  const note = staleNote(stale);
  if (!ev) return screen("📅 Round not found", `<p>That round is not on the calendar.</p>${note.rich}`, `That round is not on the calendar.${note.text}`, [nav(`cl:${page}`)]);
  const title = `📅 R${ev.round} ${ev.name}`;
  const meta = `${fmtRange(ev.start_date, ev.end_date)}${ev.venue ? ` • ${ev.venue}` : ""}${ev.is_sprint ? " • ⚡ Sprint weekend" : ""}`;
  const sess = ev.sessions || {};
  const rows = SESSION_LABELS.filter(([k]) => sess[k]).map(([k, label]) => {
    const s = sess[k];
    const utc = typeof s === "string" ? s : s.utc;
    return [label, ev.tbc ? "TBC" : eatTime(utc)];
  });
  const rich = `<p>${esc(meta)}</p>\n${rows.length ? `<table bordered striped>\n<tr><th>Session</th><th>EAT</th></tr>\n${rows.map(([a, b]) => `<tr><td>${esc(a)}</td><td>${esc(b)}</td></tr>`).join("\n")}\n</table>` : "<p>Session times not published yet.</p>"}${note.rich}`;
  const text = `${esc(meta)}\n\n${rows.length ? rows.map(([a, b]) => `<b>${esc(a)}:</b> ${esc(b)}`).join("\n") : "Session times not published yet."}${note.text}`;
  return screen(title, rich, text, [nav(`cl:${page}`)]);
}

async function fiaPage(env, ctx, page) {
  const { data, stale } = await loadJson(env, "fia.json", ctx);
  const docs = Array.isArray(data?.documents) ? data.documents : [];
  const pages = Math.max(1, Math.ceil(docs.length / FIA_PAGE));
  const p = Math.min(Math.max(0, page), pages - 1);
  const slice = docs.slice(p * FIA_PAGE, (p + 1) * FIA_PAGE);
  const season = data?.season ? `${data.season} ` : "";
  const title = `📄 FIA — ${season}${data?.grand_prix || "latest documents"}${pages > 1 ? ` (${p + 1}/${pages})` : ""}`;
  const note = staleNote(stale);
  if (!docs.length) return screen(title, `<p>No FIA documents yet this season.</p>${note.rich}`, `No FIA documents yet this season.${note.text}`, [nav("m:menu")]);
  const rows = slice.map((d) => [`Doc ${d.doc_number}`, d.title || "", d.one_line_decision || ""]);
  const rich = `<table bordered striped>\n<tr><th>Doc</th><th>Title</th><th>Outcome</th></tr>\n${rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("\n")}\n</table>${note.rich}`;
  const text = `${rows.map((r) => `<b>${esc(r[0])}</b> ${esc(r[1])}${r[2] ? `\n   ${esc(r[2])}` : ""}`).join("\n")}${note.text}`;
  const docBtns = [];
  for (let i = 0; i < slice.length; i += 3) {
    docBtns.push(slice.slice(i, i + 3).map((d) => btn(`Doc ${d.doc_number}`, `fd:${String(d.doc_number).slice(0, 8)}:${p}`)));
  }
  const pager = [];
  if (p > 0) pager.push(btn("◀️ Newer", `fa:${p - 1}`));
  if (p < pages - 1) pager.push(btn("Older ▶️", `fa:${p + 1}`));
  return screen(title, rich, text, [...docBtns, ...(pager.length ? [pager] : []), nav("m:menu")]);
}

async function fiaDoc(env, ctx, num, page) {
  const { data, stale } = await loadJson(env, "fia.json", ctx);
  const d = (data?.documents || []).find((x) => String(x.doc_number) === String(num));
  const note = staleNote(stale);
  if (!d) return screen("📄 Document not found", `<p>That document is no longer in the latest list.</p>${note.rich}`, `That document is no longer in the latest list.${note.text}`, [nav(`fa:${page}`)]);
  const f = d.fields || {};
  const rulings = Array.isArray(f.rulings) ? f.rulings.map((r) => {
    const m = /^(Ruling \d+):\s*(.*)$/.exec(String(r));
    return m ? [m[1], m[2]] : ["Ruling", String(r)];
  }) : [];
  // Fields exactly as exported (per-season car map already applied by the bot).
  const kv = [
    ["Subject", f.subject],
    ["Petitioner", f.petitioner],
    ["Opposing party", f.opponent],
    ["Driver", f.subject ? "" : f.driver],
    ["Car", f.car],
    ["Team", f.team],
    ["Session", f.session || d.session],
    ["Infringement", f.infringement],
    ...rulings,
    ["Decision", rulings.length ? "" : f.decision],
  ].filter(([, v]) => Boolean(v));
  const title = `📄 Doc ${d.doc_number} — ${d.title}`;
  const meta = `${d.grand_prix || ""}${d.published ? ` • ${d.published}` : ""}`;
  const wim = d.what_it_means ? `<p><b>What it means:</b> ${esc(d.what_it_means)}</p>` : "";
  const rich = `<p>${esc(meta)}</p>\n${kv.length ? `<table bordered striped>\n${kv.map(([a, b]) => `<tr><th>${esc(a)}</th><td>${esc(b)}</td></tr>`).join("\n")}\n</table>` : ""}\n${wim}${note.rich}`;
  const text = `${esc(meta)}\n\n${kv.map(([a, b]) => `<b>${esc(a)}:</b> ${esc(b)}`).join("\n")}${d.what_it_means ? `\n\n<b>What it means:</b> ${esc(d.what_it_means)}` : ""}${note.text}`;
  const rows = [];
  if (d.pdf_url && /^https:\/\//.test(d.pdf_url)) rows.push([{ text: "📎 Open PDF", url: d.pdf_url }]);
  rows.push(nav(`fa:${page}`));
  return screen(title, rich, text, rows);
}

/**
 * The one router. route = callback data. ctx = { fetchImpl, nowMs, owner, ownerStatus }.
 * Returns { richHtml, text, replyMarkup }.
 */
export async function render(route, env, ctxIn) {
  const r = String(route || "m:menu");
  const ctx = { ...ctxIn, stale: false };
  ctx.fetchImpl = cachedFetch(ctxIn.fetchImpl || fetch, ctx);
  try {
    if (r === "m:menu") return mainMenu(env, { owner: ctx.owner });
    if (r === "m:help") return helpScreen(env);
    if (r === "m:st") {
      if (!ctx.owner || !ctx.ownerStatus) return mainMenu(env, { owner: false });
      const s = await ctx.ownerStatus();
      return { richHtml: s.richHtml, text: s.text, replyMarkup: { inline_keyboard: [[btn("🔁 Refresh", "m:st")], nav("m:menu")] } };
    }
    if (r === "nx") return await fromCommand("next", "", env, ctx, null, "m:menu");
    if (r === "sd:d" || r === "sd:c") {
      const d = r === "sd:d";
      return await fromCommand(d ? "standings" : "constructors", "", env, ctx, [tab("🏎 Drivers", "sd:d", d), tab("🏗 Constructors", "sd:c", !d)], "m:menu");
    }
    if (r === "rs:r" || r === "rs:q") {
      const race = r === "rs:r";
      return await fromCommand(race ? "results" : "quali", "", env, ctx, [tab("Race", "rs:r", race), tab("Quali", "rs:q", !race), tab("Sprint", "rs:s", false)], "m:menu");
    }
    if (r === "rs:s") return await resultsSprint(env, ctx);
    let m = /^cl:(\d{1,3})$/.exec(r);
    if (m) return await calendarPage(env, ctx, Number(m[1]));
    m = /^ce:(\d{1,3}):(\d{1,3})$/.exec(r);
    if (m) return await calendarRound(env, ctx, m[1], Number(m[2]));
    m = /^fa:(\d{1,3})$/.exec(r);
    if (m) return await fiaPage(env, ctx, Number(m[1]));
    m = /^fd:([\w-]{1,8}):(\d{1,3})$/.exec(r);
    if (m) return await fiaDoc(env, ctx, m[1], Number(m[2]));
    return mainMenu(env, { owner: ctx.owner });
  } catch (err) {
    console.error(`[menu] ${r} failed: ${err instanceof Error ? err.message : err}`);
    return errorScreen(r);
  }
}

/** Typed command -> route (opens that screen as a new message). null = not a menu command. */
export function routeForCommand(command) {
  return (
    {
      start: "m:menu",
      menu: "m:menu",
      help: "m:help",
      next: "nx",
      standings: "sd:d",
      constructors: "sd:c",
      results: "rs:r",
      quali: "rs:q",
      calendar: "cl:0",
    }[command] || null
  );
}

/** /driver VER as a menu screen (Back = Standings). */
export async function driverScreen(args, env, ctxIn) {
  const ctx = { ...ctxIn, stale: false };
  ctx.fetchImpl = cachedFetch(ctxIn.fetchImpl || fetch, ctx);
  try {
    return await fromCommand("driver", args, env, ctx, null, "sd:d");
  } catch {
    return errorScreen("sd:d");
  }
}


// ---- Telegram I/O for the menu ----------------------------------------------------------------
const API = "https://api.telegram.org";

async function tg(env, method, payload, fetchImpl) {
  try {
    const res = await fetchImpl(`${API}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await res.json().catch(() => ({}));
    if (res.ok && body.ok) return { ok: true, result: body.result };
    const error = String(body.description || `HTTP ${res.status}`);
    if (/message is not modified/i.test(error)) return { ok: true, notModified: true };
    return { ok: false, error, status: res.status, unknown: res.status >= 500 || res.status === 0 };
  } catch (err) {
    return { ok: false, error: String(err?.message || err), unknown: true };
  }
}

/** Send a screen as a new message (rich, plain HTML fallback). */
export async function sendScreen(env, chatId, scr, fetchImpl) {
  const markup = scr.replyMarkup ? { reply_markup: scr.replyMarkup } : {};
  const r = await tg(env, "sendRichMessage", { chat_id: chatId, rich_message: { html: scr.richHtml }, ...markup }, fetchImpl);
  if (r.ok || r.unknown || r.status === 429) return r;
  return tg(env, "sendMessage", { chat_id: chatId, text: scr.text, parse_mode: "HTML", link_preview_options: { is_disabled: true }, ...markup }, fetchImpl);
}

const UNEDITABLE = /message can't be edited|message to edit not found|MESSAGE_ID_INVALID|there is no text in the message/i;

/**
 * Edit the menu message in place. "not modified" = done. A message that cannot be edited
 * (too old, deleted, plain vs rich) gets a fresh message. A 5xx/timeout gets nothing more:
 * the edit may have worked.
 */
export async function editScreen(env, chatId, messageId, scr, fetchImpl) {
  const markup = scr.replyMarkup ? { reply_markup: scr.replyMarkup } : {};
  const r = await tg(env, "editMessageText", { chat_id: chatId, message_id: messageId, rich_message: { html: scr.richHtml }, ...markup }, fetchImpl);
  if (r.ok || r.unknown || r.status === 429) return { ...r, how: "edit" };
  if (!UNEDITABLE.test(r.error)) {
    const p = await tg(env, "editMessageText", { chat_id: chatId, message_id: messageId, text: scr.text, parse_mode: "HTML", link_preview_options: { is_disabled: true }, ...markup }, fetchImpl);
    if (p.ok || p.unknown || p.status === 429) return { ...p, how: "edit_plain" };
  }
  const f = await sendScreen(env, chatId, scr, fetchImpl);
  return { ...f, how: "fresh" };
}

export async function answerCallback(env, id, text, fetchImpl) {
  return tg(env, "answerCallbackQuery", text ? { callback_query_id: id, text } : { callback_query_id: id }, fetchImpl);
}

const OVER_LIMIT = "⏳ Too many requests. Please wait a minute.";

/** A button tap. */
export async function handleMenuCallback(cq, env, { fetchImpl = fetch, nowMs = Date.now(), owner = false, ownerStatus = null } = {}) {
  const data = String(cq?.data || "");
  const chatId = cq?.message?.chat?.id;
  if (!chatId || cq.message.chat.type !== "private") {
    await answerCallback(env, cq.id, null, fetchImpl);
    return { handled: false };
  }
  if (!owner && isDataRoute(data)) {
    const verdict = rateCheck(`b:${chatId}`, TAPS_PER_MIN, nowMs);
    if (verdict !== "ok") {
      await answerCallback(env, cq.id, verdict === "notice" ? OVER_LIMIT : null, fetchImpl);
      return { handled: true, limited: verdict };
    }
  }
  const scr = await render(data, env, { fetchImpl, nowMs, owner, ownerStatus });
  await answerCallback(env, cq.id, null, fetchImpl);
  const res = await editScreen(env, chatId, cq.message.message_id, scr, fetchImpl);
  return { handled: true, how: res.how };
}

/** A private-chat message (typed command or plain text). Returns true when handled. */
export async function handleMenuMessage(message, parsed, env, { fetchImpl = fetch, nowMs = Date.now(), owner = false, ownerStatus = null } = {}) {
  const chatId = message.chat.id;
  let route = parsed ? routeForCommand(parsed.command) : "m:menu";
  const isDriver = parsed?.command === "driver";
  if (!route && !isDriver) return false;
  if (!owner) {
    const verdict = rateCheck(`t:${chatId}`, TYPED_PER_MIN, nowMs);
    if (verdict === "notice") {
      await tg(env, "sendMessage", { chat_id: chatId, text: OVER_LIMIT }, fetchImpl);
      return true;
    }
    if (verdict === "silent") return true;
  }
  const ctx = { fetchImpl, nowMs, owner, ownerStatus };
  const scr = isDriver ? await driverScreen(parsed.args, env, ctx) : await render(route, env, ctx);
  await sendScreen(env, chatId, scr, fetchImpl);
  return true;
}
