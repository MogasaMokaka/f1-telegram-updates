/**
 * Command parser and handlers for @jaqcusf1bot.
 * All handlers return { text, richHtml } for Rich Message + plain HTML fallback delivery.
 */

import { fetchSiteJson } from "./data.js";
import { normalizeDriverName } from "./names.js";

const SESSION_ORDER = [
  ["fp1", "FP1"],
  ["fp2", "FP2"],
  ["fp3", "FP3"],
  ["sprintQualifying", "Sprint Qualifying"],
  ["sprint", "Sprint"],
  ["qualifying", "Qualifying"],
  ["gp", "Race"],
];

const MONTHS_SHORT = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

const DAYS_SHORT = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

export const BOT_COMMANDS_LIST = [
  { command: "menu", description: "Open the button menu" },
  { command: "start", description: "Intro and available commands" },
  { command: "next", description: "Next Grand Prix, EAT schedule & countdown" },
  { command: "standings", description: "Drivers' Championship standings" },
  { command: "constructors", description: "Constructors' Championship standings" },
  { command: "results", description: "Last race top 10 & fastest lap" },
  { command: "quali", description: "Last qualifying classification" },
  { command: "calendar", description: "Remaining rounds on the F1 calendar" },
  { command: "driver", description: "Driver season stats (e.g. /driver VER)" },
  { command: "help", description: "Show command list and usage" },
];

export function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function fmtPts(val) {
  const n = Number(val || 0);
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}

function formatPreTable(headers, rows, rightAlign = new Set()) {
  const widths = headers.map((h, i) =>
    Math.max(h.length, ...rows.map((r) => String(r[i] ?? "").length))
  );
  const fmtRow = (cells) =>
    cells
      .map((c, i) => {
        const s = String(c ?? "");
        return rightAlign.has(i) ? s.padStart(widths[i]) : s.padEnd(widths[i]);
      })
      .join("  ")
      .trimEnd();

  const headerLine = fmtRow(headers);
  const sepLine = widths.map((w) => "-".repeat(w)).join("  ");
  const bodyLines = rows.map(fmtRow);
  return `<pre>${esc([headerLine, sepLine, ...bodyLines].join("\n"))}</pre>`;
}

function renderRichTable(headers, rows) {
  const parts = ["<table bordered striped>"];
  parts.push(`<tr>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>`);
  for (const row of rows) {
    parts.push(`<tr>${row.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`);
  }
  parts.push("</table>");
  return parts.join("\n");
}

function formatDateRange(startYmd, endYmd) {
  if (!startYmd) return "TBD";
  const parse = (s) => {
    const [y, m, d] = String(s).split("-").map(Number);
    return { y, m, d };
  };
  const a = parse(startYmd);
  if (!endYmd || endYmd === startYmd) {
    return `${String(a.d).padStart(2, "0")} ${MONTHS_SHORT[a.m - 1] || ""}`;
  }
  const b = parse(endYmd);
  if (a.m === b.m) {
    return `${String(a.d).padStart(2, "0")}–${String(b.d).padStart(2, "0")} ${MONTHS_SHORT[a.m - 1] || ""}`;
  }
  return `${String(a.d).padStart(2, "0")} ${MONTHS_SHORT[a.m - 1] || ""}–${String(b.d).padStart(2, "0")} ${MONTHS_SHORT[b.m - 1] || ""}`;
}

function formatEatSessionTime(eatIso) {
  if (!eatIso) return "TBC";
  if (eatIso.length <= 10) return eatIso;
  // Format "2027-03-14T18:00:00+03:00" -> "Sun 14 Mar 18:00 EAT"
  const dt = new Date(eatIso);
  if (Number.isNaN(dt.getTime())) return eatIso;
  // Shift by +3h from UTC to read EAT fields reliably in any runtime timezone
  const eatMs = dt.getTime() + 3 * 3600 * 1000;
  const e = new Date(eatMs);
  const dow = DAYS_SHORT[e.getUTCDay()];
  const dd = String(e.getUTCDate()).padStart(2, "0");
  const mon = MONTHS_SHORT[e.getUTCMonth()];
  const hh = String(e.getUTCHours()).padStart(2, "0");
  const mm = String(e.getUTCMinutes()).padStart(2, "0");
  return `${dow} ${dd} ${mon} ${hh}:${mm} EAT`;
}

function formatCountdown(targetUtcIso, nowMs) {
  const targetMs = Date.parse(targetUtcIso);
  if (Number.isNaN(targetMs)) return null;
  const diffSec = Math.floor((targetMs - nowMs) / 1000);
  if (diffSec <= 0) return "Underway / Completed";
  const days = Math.floor(diffSec / 86400);
  const hours = Math.floor((diffSec % 86400) / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h ${mins}m`;
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${Math.max(1, mins)}m`;
}

/**
 * Parse a Telegram message into { command, args } or null if not a command for this bot.
 * Supports /cmd, /cmd args, /cmd@botname, /cmd@botname args.
 */
export function parseCommand(text, botUsername = "jaqcusf1bot") {
  if (!text || typeof text !== "string") return null;
  const trimmed = text.trim();
  if (!trimmed.startsWith("/")) return null;

  const match = trimmed.match(/^\/([a-zA-Z0-9_]+)(?:@([a-zA-Z0-9_]+))?(?:\s+([\s\S]*))?$/);
  if (!match) return null;

  const command = match[1].toLowerCase();
  const targetBot = match[2] ? match[2].toLowerCase() : null;
  const args = (match[3] || "").trim();

  if (targetBot && botUsername && targetBot !== botUsername.toLowerCase()) {
    return null;
  }

  return { command, args };
}

function buildDashboardUrl(env, tab = null) {
  const base = (env?.MINI_APP_DIRECT_LINK || "https://t.me/jaqcusf1bot/dashboard").replace(
    /\?.*$/,
    ""
  );
  if (tab) {
    return `${base}?startapp=${encodeURIComponent(tab)}&mode=fullscreen`;
  }
  return `${base}?mode=fullscreen`;
}

function dashboardButtonMarkup(env, tab = null, label = "📊 Open in dashboard") {
  return {
    inline_keyboard: [[{ text: label, url: buildDashboardUrl(env, tab) }]],
  };
}

function handleStartOrHelp(isStart, env) {
  const intro = isStart
    ? "🏎 <b>Welcome to F1 Updates Bot!</b>\nAsk me for live-updated standings, results, schedules, and driver stats.\n\n"
    : "🏎 <b>F1 Updates Bot — Commands</b>\n\n";
  const cmdRows = [
    ["/next", "Next Grand Prix, EAT schedule & countdown"],
    ["/standings", "Drivers' Championship standings"],
    ["/constructors", "Constructors' Championship standings"],
    ["/results", "Last race top 10 & fastest lap"],
    ["/quali", "Last qualifying classification"],
    ["/calendar", "Remaining rounds on the calendar"],
    ["/driver <code or name>", "Season stats (e.g. /driver ANT)"],
    ["/help", "Show this command list"],
  ];
  const lines = cmdRows.map(([cmd, desc]) => `• <code>${esc(cmd)}</code> — ${esc(desc)}`);
  const richTitle = isStart
    ? "<h1>🏎 Welcome to F1 Updates Bot!</h1>\n<p>Ask me for live-updated standings, results, schedules, and driver stats.</p>"
    : "<h1>🏎 F1 Updates Bot — Commands</h1>";

  return {
    text: `${intro}${lines.join("\n")}`,
    richHtml: `${richTitle}\n${renderRichTable(["Command", "Description"], cmdRows)}`,
    replyMarkup: isStart ? dashboardButtonMarkup(env, null, "📊 Open dashboard") : null,
  };
}

async function handleStandings(env, fetchImpl) {
  const data = await fetchSiteJson(env, "standings.json", fetchImpl);
  const drivers = data?.drivers || [];
  if (!drivers.length) {
    return {
      text: "🏆 <b>Drivers' Standings</b>\n\nNo standings available yet.",
      richHtml: "<h1>🏆 Drivers' Standings</h1>\n<p>No standings available yet.</p>",
    };
  }
  const title = `🏆 ${data.season || ""} Drivers' Championship${data.round ? ` — Round ${data.round}` : ""}`;
  const preRows = drivers.map((d) => [
    String(d.position),
    d.code,
    String(d.team || "").slice(0, 12),
    fmtPts(d.points),
    String(d.wins ?? 0),
  ]);
  const richRows = drivers.map((d) => [
    String(d.position),
    normalizeDriverName(d.name),
    d.team,
    fmtPts(d.points),
    String(d.wins ?? 0),
  ]);
  const updated = data.updated_at ? `\n\n<i>Updated: ${esc(data.updated_at.slice(0, 10))}</i>` : "";
  return {
    text: `<b>${esc(title)}</b>\n\n${formatPreTable(["#", "Drv", "Team", "Pts", "W"], preRows, new Set([0, 3, 4]))}${updated}`,
    richHtml: `<h1>${esc(title)}</h1>\n${renderRichTable(["Pos", "Driver", "Team", "Pts", "Wins"], richRows)}${updated ? `<p>${updated.trim()}</p>` : ""}`,
  };
}

async function handleConstructors(env, fetchImpl) {
  const data = await fetchSiteJson(env, "standings.json", fetchImpl);
  const cons = data?.constructors || [];
  if (!cons.length) {
    return {
      text: "🏗 <b>Constructors' Standings</b>\n\nNo standings available yet.",
      richHtml: "<h1>🏗 Constructors' Standings</h1>\n<p>No standings available yet.</p>",
    };
  }
  const title = `🏗 ${data.season || ""} Constructors' Championship${data.round ? ` — Round ${data.round}` : ""}`;
  const preRows = cons.map((c) => [
    String(c.position),
    String(c.name || "").slice(0, 14),
    fmtPts(c.points),
    String(c.wins ?? 0),
  ]);
  const richRows = cons.map((c) => [
    String(c.position),
    c.name,
    fmtPts(c.points),
    String(c.wins ?? 0),
  ]);
  const updated = data.updated_at ? `\n\n<i>Updated: ${esc(data.updated_at.slice(0, 10))}</i>` : "";
  return {
    text: `<b>${esc(title)}</b>\n\n${formatPreTable(["#", "Team", "Pts", "W"], preRows, new Set([0, 2, 3]))}${updated}`,
    richHtml: `<h1>${esc(title)}</h1>\n${renderRichTable(["Pos", "Constructor", "Pts", "Wins"], richRows)}${updated ? `<p>${updated.trim()}</p>` : ""}`,
  };
}

async function handleNext(env, fetchImpl, nowMs) {
  const data = await fetchSiteJson(env, "next.json", fetchImpl);
  const ev = data?.event;
  if (!ev) {
    return {
      text: "🏁 <b>Next Grand Prix</b>\n\nNo upcoming event on the calendar yet.",
      richHtml: "<h1>🏁 Next Grand Prix</h1>\n<p>No upcoming event on the calendar yet.</p>",
    };
  }
  const season = data.season ? `${data.season} ` : "";
  const roundTag = ev.round ? ` (Round ${ev.round})` : "";
  const sprintTag = ev.is_sprint ? " ⚡ Sprint Weekend" : "";
  const dateRange = formatDateRange(ev.start_date, ev.end_date);
  const loc = [ev.circuit, ev.venue].filter(Boolean).join(" • ");

  const sessions = ev.sessions || {};
  const sessionLines = [];
  const richRows = [];
  let nextCountdownLine = "";

  for (const [key, label] of SESSION_ORDER) {
    const s = sessions[key];
    if (!s) continue;
    const eatFmt = ev.tbc ? "TBC" : formatEatSessionTime(s.eat || s.utc);
    sessionLines.push(`• <b>${esc(label)}:</b> ${esc(eatFmt)}`);
    richRows.push([label, eatFmt]);
    if (!ev.tbc && !nextCountdownLine && s.utc && Date.parse(s.utc) > nowMs) {
      const cd = formatCountdown(s.utc, nowMs);
      if (cd) {
        nextCountdownLine = `⏳ <b>${esc(label)}</b> in <b>${esc(cd)}</b>`;
      }
    }
  }

  if (!nextCountdownLine && ev.start_date) {
    const cd = formatCountdown(`${ev.start_date}T12:00:00Z`, nowMs);
    if (cd) nextCountdownLine = `⏳ Starts in <b>${esc(cd)}</b>`;
  }

  const header = `🗓 <b>${esc(season)}${esc(ev.name)}${esc(roundTag)}</b>`;
  const meta = `📍 ${esc(dateRange)}${loc ? ` • ${esc(loc)}` : ""}${sprintTag}`;
  const tbcNote = ev.tbc ? "\n<i>Session times TBC</i>" : "";
  const bodyParts = [header, meta];
  if (nextCountdownLine) bodyParts.push("", nextCountdownLine);
  if (sessionLines.length) bodyParts.push("", "<b>Schedule (EAT)</b>", ...sessionLines);
  if (tbcNote) bodyParts.push(tbcNote.trim());

  const richParts = [
    `<h1>🗓 ${esc(season)}${esc(ev.name)}${esc(roundTag)}</h1>`,
    `<p>${meta}</p>`,
  ];
  if (nextCountdownLine) richParts.push(`<p>${nextCountdownLine}</p>`);
  if (richRows.length) richParts.push(renderRichTable(["Session", "Time (EAT)"], richRows));
  if (tbcNote) richParts.push(`<p>${tbcNote.trim()}</p>`);

  return {
    text: bodyParts.join("\n"),
    richHtml: richParts.join("\n"),
  };
}

async function handleResults(env, fetchImpl) {
  const data = await fetchSiteJson(env, "last_race.json", fetchImpl);
  const results = data?.results || [];
  if (!results.length) {
    return {
      text: "🏁 <b>Last Race Results</b>\n\nNo race results available yet.",
      richHtml: "<h1>🏁 Last Race Results</h1>\n<p>No race results available yet.</p>",
    };
  }
  const top10 = results.slice(0, 10);
  const title = `🏁 ${data.season || ""} ${data.race_name || "Grand Prix"} — Top 10`;
  const sub = `Round ${data.round || "?"} • ${data.date || ""}`;

  const preRows = top10.map((r) => [
    String(r.position),
    r.code,
    String(r.team || "").slice(0, 11),
    r.time || r.status || "",
  ]);
  const richRows = top10.map((r) => [
    String(r.position),
    normalizeDriverName(r.name),
    r.team,
    r.time || r.status || "",
    fmtPts(r.points),
  ]);

  const fl = results.find((r) => r.fastest_lap);
  const flLine = fl ? `\n\n⚡ <b>Fastest Lap:</b> ${esc(normalizeDriverName(fl.name))} (${esc(fl.team)})` : "";

  return {
    text: `<b>${esc(title)}</b>\n${esc(sub)}\n\n${formatPreTable(["#", "Drv", "Team", "Time/Status"], preRows, new Set([0]))}${flLine}`,
    richHtml: `<h1>${esc(title)}</h1>\n<p>${esc(sub)}</p>\n${renderRichTable(["Pos", "Driver", "Team", "Time/Status", "Pts"], richRows)}${flLine ? `<p>${flLine.trim()}</p>` : ""}`,
  };
}

async function handleQuali(env, fetchImpl) {
  const data = await fetchSiteJson(env, "last_race.json", fetchImpl);
  const quali = data?.qualifying || [];
  if (!quali.length) {
    return {
      text: "⏱ <b>Last Qualifying Results</b>\n\nNo qualifying results available yet.",
      richHtml: "<h1>⏱ Last Qualifying Results</h1>\n<p>No qualifying results available yet.</p>",
    };
  }
  const title = `⏱ ${data.season || ""} ${data.race_name || "Grand Prix"} — Qualifying`;
  const bestTime = (q) => q.q3 || q.q2 || q.q1 || "—";
  const preRows = quali.map((q) => [
    String(q.position),
    q.code,
    String(q.team || "").slice(0, 11),
    bestTime(q),
  ]);
  const richRows = quali.map((q) => [
    String(q.position),
    normalizeDriverName(q.name),
    q.team,
    q.q1 || "—",
    q.q2 || "—",
    q.q3 || "—",
  ]);
  return {
    text: `<b>${esc(title)}</b>\n\n${formatPreTable(["#", "Drv", "Team", "Best"], preRows, new Set([0]))}`,
    richHtml: `<h1>${esc(title)}</h1>\n${renderRichTable(["Pos", "Driver", "Team", "Q1", "Q2", "Q3"], richRows)}`,
  };
}

async function handleCalendar(env, fetchImpl, nowMs) {
  const data = await fetchSiteJson(env, "calendar.json", fetchImpl);
  const events = data?.events || [];
  if (!events.length) {
    return {
      text: "📅 <b>F1 Calendar</b>\n\nCalendar not available yet.",
      richHtml: "<h1>📅 F1 Calendar</h1>\n<p>Calendar not available yet.</p>",
    };
  }
  const remaining = events.filter((ev) => {
    const endStr = ev.end_date || ev.start_date;
    if (!endStr) return true;
    return Date.parse(`${endStr}T23:59:59Z`) >= nowMs;
  });
  const list = remaining.length ? remaining : events;
  const title = `📅 ${data.season || ""} F1 Calendar (${list.length} remaining)`;
  const preRows = list.map((ev) => [
    ev.round != null ? String(ev.round) : "—",
    String(ev.name || "")
      .replace(" Grand Prix", "")
      .slice(0, 13),
    formatDateRange(ev.start_date, ev.end_date),
    ev.is_sprint ? "✓" : "",
  ]);
  const richRows = list.map((ev) => [
    ev.round != null ? String(ev.round) : "—",
    ev.name || "",
    ev.venue || "",
    formatDateRange(ev.start_date, ev.end_date),
    ev.is_sprint ? "Sprint" : "Standard",
  ]);
  return {
    text: `<b>${esc(title)}</b>\n\n${formatPreTable(["Rd", "Grand Prix", "Dates", "S"], preRows, new Set([0]))}\n\n<i>S = Sprint Weekend</i>`,
    richHtml: `<h1>${esc(title)}</h1>\n${renderRichTable(["Rd", "Grand Prix", "Venue", "Dates", "Format"], richRows)}`,
  };
}

async function handleDriver(env, args, fetchImpl) {
  const query = (args || "").trim().toLowerCase();
  if (!query) {
    return {
      text: "Usage: <code>/driver &lt;code or name&gt;</code>\nExample: <code>/driver VER</code> or <code>/driver Antonelli</code>",
      richHtml:
        "<h1>🏎 Driver Lookup</h1>\n<p>Usage: <code>/driver &lt;code or name&gt;</code> (e.g. <code>/driver VER</code> or <code>/driver Antonelli</code>)</p>",
    };
  }
  const [stats, standings] = await Promise.all([
    fetchSiteJson(env, "season_stats.json", fetchImpl),
    fetchSiteJson(env, "standings.json", fetchImpl),
  ]);

  const drivers = stats?.drivers || [];
  const match =
    drivers.find((d) => String(d.code || "").toLowerCase() === query) ||
    drivers.find((d) => String(d.driver_id || "").toLowerCase() === query) ||
    drivers.find((d) => String(d.name || "").toLowerCase().includes(query));

  if (!match) {
    return {
      text: `❓ No driver found matching "<b>${esc(args)}</b>". Try a 3-letter code like <code>/driver ANT</code> or surname like <code>/driver Hamilton</code>.`,
      richHtml: `<h1>❓ Driver Not Found</h1>\n<p>No driver found matching <b>${esc(args)}</b>. Try <code>/driver ANT</code> or <code>/driver Hamilton</code>.</p>`,
    };
  }

  const standingRow = (standings?.drivers || []).find(
    (d) => d.driver_id === match.driver_id || d.code === match.code
  );
  const posStr = standingRow ? `P${standingRow.position}` : "—";
  const season = stats.season || standings?.season || "";
  const title = `🏎 ${normalizeDriverName(match.name)} (${match.code}) — ${season} Stats`;

  const rows = [
    ["Team", match.team || "—"],
    ["Championship", `${posStr} (${fmtPts(match.points)} pts)`],
    ["Wins", String(match.wins ?? 0)],
    ["Poles", String(match.poles ?? 0)],
    ["Podiums", String(match.podiums ?? 0)],
    ["DNFs", String(match.dnfs ?? 0)],
  ];

  const plainLines = rows.map(([k, v]) => `• <b>${esc(k)}:</b> ${esc(v)}`);
  return {
    text: `<b>${esc(title)}</b>\n\n${plainLines.join("\n")}`,
    richHtml: `<h1>${esc(title)}</h1>\n${renderRichTable(["Stat", "Value"], rows)}`,
  };
}

const COMMAND_TAB_MAP = {
  standings: "standings",
  constructors: "standings",
  next: "next",
  results: "results",
  quali: "results",
  calendar: "calendar",
  driver: "stats",
};

/**
 * Route a parsed command to its handler. Returns null for unknown commands.
 */
export async function handleCommand(
  command,
  args,
  env,
  { fetchImpl = fetch, nowMs = Date.now(), chatType = "private" } = {}
) {
  let reply = null;
  switch (command) {
    case "start":
      return handleStartOrHelp(true, env);
    case "help":
      reply = handleStartOrHelp(false, env);
      break;
    case "standings":
      reply = await handleStandings(env, fetchImpl);
      break;
    case "constructors":
      reply = await handleConstructors(env, fetchImpl);
      break;
    case "next":
      reply = await handleNext(env, fetchImpl, nowMs);
      break;
    case "results":
      reply = await handleResults(env, fetchImpl);
      break;
    case "quali":
      reply = await handleQuali(env, fetchImpl);
      break;
    case "calendar":
      reply = await handleCalendar(env, fetchImpl, nowMs);
      break;
    case "driver":
      reply = await handleDriver(env, args, fetchImpl);
      break;
    default:
      return null;
  }

  if (reply && chatType === "private" && !reply.replyMarkup) {
    const tab = COMMAND_TAB_MAP[command] || null;
    reply.replyMarkup = dashboardButtonMarkup(env, tab, "📊 Open in dashboard");
  }
  return reply;
}
