/**
 * Owner-only controls in the bot's private chat: /status, /pause, /resume, /run.
 *
 * Owner = Worker secret OWNER_ID. Anyone else gets no answer at all (nothing reveals that
 * these commands exist). Only the private chat with the owner counts.
 *
 * /pause  -> KV flag: the cron does not dispatch f1_bot.yml, the live watcher posts nothing,
 *            heartbeats do not alert. Items during the pause are skipped for good.
 * /resume -> clears the flag and asks the next cron tick for ONE "skip" run of f1_bot.yml,
 *            which records everything that arrived during the pause as seen without posting.
 * /run    -> dispatches f1_bot.yml once and replies with the run link.
 */

import { esc } from "./commands.js";
import {
  dispatchWithSkipRun,
  fetchWorkflowRuns,
  HEARTBEAT_KV_KEY,
  PAUSE_KV_KEY,
  readHealth,
  readPaused,
  readWebhookHealth,
  SKIP_RUN_KV_KEY,
} from "./scheduler.js";

export const OWNER_COMMANDS = new Set(["status", "pause", "resume", "run"]);

export function isOwner(env, message) {
  const owner = String(env?.OWNER_ID || "").trim();
  if (!owner) return false;
  return message?.chat?.type === "private" && String(message?.from?.id ?? "") === owner;
}

function eat(iso) {
  if (!iso) return "—";
  const ms = typeof iso === "number" ? iso : Date.parse(iso);
  if (!Number.isFinite(ms)) return "—";
  const d = new Date(ms + 3 * 3600_000);
  const days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${days[d.getUTCDay()]} ${d.getUTCDate()} ${mon[d.getUTCMonth()]} ${hh}:${mm} EAT`;
}

function ago(iso, nowMs) {
  if (!iso) return "never";
  const min = Math.max(0, Math.round((nowMs - Date.parse(iso)) / 60_000));
  if (min < 60) return `${min} min ago`;
  if (min < 48 * 60) return `${Math.round(min / 60)} h ago`;
  return `${Math.round(min / 1440)} d ago`;
}

const yes = (b) => (b ? "✅" : "❌");

function repoUrl(env) {
  return `https://github.com/${env?.GITHUB_OWNER || "MogasaMokaka"}/${env?.GITHUB_REPO || "f1-telegram-updates"}`;
}

async function fetchBotState(env, fetchImpl) {
  const url = `https://raw.githubusercontent.com/${env?.GITHUB_OWNER || "MogasaMokaka"}/${env?.GITHUB_REPO || "f1-telegram-updates"}/${env?.GITHUB_REF || "master"}/state.json`;
  try {
    const res = await fetchImpl(url, { headers: { "User-Agent": "f1-telegram-bot-worker" } });
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

function render(title, rows, extra = "") {
  const rich = [
    `<h1>${esc(title)}</h1>`,
    "<table bordered striped>",
    ...rows.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`),
    "</table>",
    extra ? `<p>${extra}</p>` : "",
  ].join("\n");
  const text = [`<b>${esc(title)}</b>`, ...rows.map(([k, v]) => `<b>${esc(k)}:</b> ${esc(v)}`), extra].filter(Boolean).join("\n");
  return { text, richHtml: rich };
}

export async function buildStatus(env, { fetchImpl = fetch, nowMs = Date.now(), liveInfo = null } = {}) {
  const [health, paused, runs, botState, live, watchdogRaw, wh] = await Promise.all([
    readHealth(env),
    readPaused(env),
    fetchWorkflowRuns(env, { fetchImpl, query: "per_page=5" }).catch(() => null),
    fetchBotState(env, fetchImpl),
    liveInfo ? liveInfo(env).catch(() => null) : Promise.resolve(null),
    env?.ALERTS_KV ? env.ALERTS_KV.get(HEARTBEAT_KV_KEY).catch(() => null) : Promise.resolve(null),
    readWebhookHealth(env),
  ]);
  const rows = [];
  rows.push(["Paused", paused ? `yes, since ${eat(paused.at)}` : "no"]);
  const last = (runs || []).find((r) => r?.status === "completed") || null;
  const running = (runs || []).find((r) => r && r.status !== "completed") || null;
  if (runs === null) rows.push(["Last bot run", "❌ GitHub not answering"]);
  else if (last) {
    const ok = last.conclusion === "success";
    rows.push(["Last bot run", `${ok ? "✅" : "❌"} ${last.conclusion || "?"}, ${ago(last.updated_at, nowMs)}`]);
  } else rows.push(["Last bot run", "none found"]);
  if (running) rows.push(["Running now", `${running.status}, started ${ago(running.created_at, nowMs)}`]);
  const sources = botState?.source_status || {};
  const names = Object.keys(sources).sort();
  rows.push([
    "Sources",
    names.length ? names.map((n) => `${n} ${yes(sources[n]?.ok)}`).join(" · ") : "unknown",
  ]);
  const wd = watchdogRaw && Number.isFinite(Number(watchdogRaw)) ? new Date(Number(watchdogRaw)).toISOString() : null;
  rows.push(["Heartbeat", wd ? `last alert ${ago(wd, nowMs)}` : "no alerts"]);
  rows.push(["Worker last tick", health.lastTickAt ? ago(health.lastTickAt, nowMs) : "never"]);
  const dispatchBad = health.lastDispatchErrorAt && (!health.lastDispatchOkAt || health.lastDispatchErrorAt > health.lastDispatchOkAt);
  rows.push(["Dispatch", dispatchBad ? `❌ ${health.lastDispatchError || "failing"}` : `✅ ${ago(health.lastDispatchOkAt, nowMs)}`]);
  if (wh && wh.checkedAt) {
    rows.push(["Webhook", wh.ok ? `✅ ok (pending ${wh.pendingCount ?? 0}), ${ago(wh.checkedAt, nowMs)}` : `❌ ${wh.issue || "error"}`]);
  } else {
    rows.push(["Webhook", "not checked yet"]);
  }
  if (live?.ok) {
    rows.push(["Live watcher", `${live.mode || "?"}, next wake ${eat(live.nextAlarmMs)}`]);
    if (live.activeSession) rows.push(["Watching", `${live.activeSession.gpName} ${live.activeSession.sessionKey}`]);
  } else rows.push(["Live watcher", "❌ not answering"]);
  const nxt = live?.nextSession;
  rows.push(["Next session", nxt ? `${nxt.gpName} ${nxt.sessionKey} — ${eat(nxt.startIso)}` : "—"]);
  const pend = Array.isArray(botState?.pending_posts) ? botState.pending_posts : [];
  const py = { checking: 0, unclear: 0 };
  for (const p of pend) if (p?.status in py) py[p.status] += 1;
  const lw = live?.delivery || { checking: 0, unclear: 0, queued: 0 };
  rows.push([
    "Unconfirmed posts",
    `bot: ${py.checking} checking, ${py.unclear} unclear · live: ${lw.checking + (lw.queued || 0)} waiting, ${lw.unclear} unclear`,
  ]);
  return render("⚙️ Bot status", rows);
}

export async function handleOwnerCommand(cmd, env, { fetchImpl = fetch, nowMs = Date.now(), sleepImpl, liveInfo = null } = {}) {
  const kv = env?.ALERTS_KV;
  if (cmd === "status") return buildStatus(env, { fetchImpl, nowMs, liveInfo });
  if (cmd === "pause") {
    if (!kv) return { text: "⚠️ KV not configured." };
    const cur = await readPaused(env);
    if (cur) return { text: `⏸ Already paused since ${esc(eat(cur.at))}.` };
    await kv.put(PAUSE_KV_KEY, JSON.stringify({ at: new Date(nowMs).toISOString() }));
    return {
      text: "⏸ <b>Paused.</b> No bot runs, no live posts, no heartbeat alerts. Anything that happens now is skipped for good. /resume to continue.",
    };
  }
  if (cmd === "resume") {
    if (!kv) return { text: "⚠️ KV not configured." };
    const cur = await readPaused(env);
    if (!cur) return { text: "▶️ Not paused." };
    await kv.delete(PAUSE_KV_KEY);
    await kv.put(SKIP_RUN_KV_KEY, JSON.stringify({ pausedAt: cur.at, resumedAt: new Date(nowMs).toISOString() }));
    return {
      text: `▶️ <b>Resumed.</b> Paused ${esc(eat(cur.at))} – ${esc(eat(nowMs))}. The next run marks what happened meanwhile as seen (nothing from the pause is posted).`,
    };
  }
  if (cmd === "run") {
    if (await readPaused(env)) return { text: "⏸ The bot is paused. /resume first." };
    try {
      await dispatchWithSkipRun(env, { source: "owner", fetchImpl, nowMs, ...(sleepImpl ? { sleepImpl } : {}) });
    } catch (err) {
      return { text: `❌ Could not start the run: ${esc(String(err?.message || err).slice(0, 120).replace(/\{.*$/s, ""))}` };
    }
    const wf = env?.WORKFLOW_FILE || "f1_bot.yml";
    let link = `${repoUrl(env)}/actions/workflows/${wf}`;
    const wait = sleepImpl || ((ms) => new Promise((r) => setTimeout(r, ms)));
    for (let i = 0; i < 3; i++) {
      await wait(2000);
      const runs = await fetchWorkflowRuns(env, { fetchImpl, query: "per_page=3&event=workflow_dispatch" }).catch(() => []);
      const mine = runs.find((r) => r?.created_at && Date.parse(r.created_at) >= nowMs - 10_000);
      if (mine?.html_url) {
        link = mine.html_url;
        break;
      }
    }
    return { text: `▶️ <b>Run started.</b>\n${esc(link)}` };
  }
  return null;
}
