/**
 * Cloudflare Worker Durable Object live watcher (Free-tier SQLite-backed DO).
 *
 * Replaces the long-running 60s GitHub Actions watcher loop:
 * - Alarm runs every 60s ONLY from 75 min before a session until session_end + 15 min tail.
 * - Sleeps otherwise (single alarm set to next session_start - 75 min, capped at 7 days
 *   and reconciled by the existing 5-min cron tick).
 * - Handles light live updates: pinned countdown/LIVE/finished status, channel description,
 *   incremental OpenF1 race_control / pit / position (lead change) alerts.
 * - Dispatches the short GitHub Actions workflow (`f1_bot.yml`) once at session end for
 *   heavy work (charts, telemetry, strategy, results/standings, FIA PDFs, YouTube highlights).
 */

import { dispatchWithSkipRun, PAUSE_KV_KEY } from "./scheduler.js";
import { normalizeDelivery, outboxBusy, outboxCounts, post, processOutbox, tgSend } from "./delivery.js";
import { normalizeDriverName } from "./names.js";

export const WATCH_LEAD_MINUTES = 75;
export const WATCH_TAIL_MINUTES = 15;
export const RED_FLAG_EXTENSION_MIN = 120; // Safety cap when waiting for date_end / CHEQUERED FLAG
export const MAX_WATCHER_SESSION_KEYS = 20;
export const TICK_INTERVAL_MS = 60 * 1000;
export const MAX_SLEEP_MS = 7 * 24 * 60 * 60 * 1000; // 7 days (reconciled by */5 cron)
export const CALENDAR_REFRESH_MS = 6 * 60 * 60 * 1000; // 6 hours
export const MAX_SUBREQUESTS_PER_TICK = 40; // Safety margin under Workers Free 50 limit
export const EAT_OFFSET_MS = 3 * 60 * 60 * 1000; // Africa/Dar_es_Salaam (UTC+3, no DST)

export const OPENF1_BASE_URL = "https://api.openf1.org/v1";
export const JOLPICA_BASE_URL = "https://api.jolpi.ca/ergast/f1";

export const SESSION_DURATION_MIN = {
  fp1: 60,
  fp2: 60,
  fp3: 60,
  sprintQualifying: 45,
  sprint: 45,
  qualifying: 60,
  gp: 120,
};

export const SESSION_FULL_LABELS = {
  fp1: "FP1",
  fp2: "FP2",
  fp3: "FP3",
  sprintQualifying: "Sprint Qualifying",
  sprint: "Sprint",
  qualifying: "Qualifying",
  gp: "Race",
};

const OPENF1_SESSION_NAMES = {
  fp1: ["practice 1"],
  fp2: ["practice 2"],
  fp3: ["practice 3"],
  sprintQualifying: ["sprint qualifying", "sprint shootout"],
  sprint: ["sprint"],
  qualifying: ["qualifying"],
  gp: ["race"],
};

// Known 2027 pre-season testing start (used as sleep anchor if not present in calendar.json)
const FALLBACK_UPCOMING_EVENTS = [
  {
    season: "2027",
    round: 0,
    name: "Pre-Season Testing Day 1 (Sakhir)",
    tbc: false,
    sessions: {
      fp1: "2027-02-24T07:00:00Z",
    },
    isTestingPlaceholder: true,
  },
];

function escHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function formatEatHHMM(utcMs) {
  const eat = new Date(utcMs + EAT_OFFSET_MS);
  const hh = String(eat.getUTCHours()).padStart(2, "0");
  const mm = String(eat.getUTCMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function isQuietHoursEat(nowMs) {
  const eat = new Date(nowMs + EAT_OFFSET_MS);
  const hour = eat.getUTCHours();
  return hour >= 23 || hour < 7;
}

export function applyQuietHours(disableNotification, nowMs) {
  if (disableNotification) return true;
  return isQuietHoursEat(nowMs);
}

export function estimateCurrentLap(elapsedSeconds, totalLaps, avgLapSeconds) {
  if (!totalLaps || totalLaps <= 0 || !avgLapSeconds || avgLapSeconds <= 0 || elapsedSeconds <= 0) {
    return 1;
  }
  const est = Math.floor(elapsedSeconds / avgLapSeconds) + 1;
  return Math.max(1, Math.min(totalLaps, est));
}

export function formatSessionReminderText(gpName, sessionKey, startMs, minutesUntil) {
  const label = SESSION_FULL_LABELS[sessionKey] || sessionKey;
  const eatTime = formatEatHHMM(startMs);
  const mins = Math.max(1, Math.round(minutesUntil));
  const prefix = gpName ? `${escHtml(gpName)} ` : "";
  return `⏰ <b>${prefix}${escHtml(label)}</b> starts in ${mins} min (${escHtml(eatTime)} EAT)`;
}

export function formatSessionLiveText(
  gpName,
  sessionKey,
  { minutesIn = null, minutesLeft = null, estLap = null, totalLaps = null } = {}
) {
  const label = SESSION_FULL_LABELS[sessionKey] || sessionKey;
  let line1;
  if (estLap != null && totalLaps != null && minutesIn != null) {
    const mIn = Math.max(0, Math.round(minutesIn));
    line1 = `🟢 <b>${escHtml(label)} LIVE</b> · ~Lap ${Math.round(estLap)}/${Math.round(totalLaps)} (est.) · ${mIn} min in`;
  } else if (minutesIn != null && minutesLeft != null) {
    const mIn = Math.max(0, Math.round(minutesIn));
    const mLeft = Math.max(0, Math.round(minutesLeft));
    line1 = `🟢 <b>${escHtml(label)} LIVE</b> · ${mIn} min in · ~${mLeft} min left`;
  } else {
    line1 = `🟢 <b>${escHtml(label)} is LIVE</b>`;
  }
  return gpName ? `${line1}\n${escHtml(gpName)}` : line1;
}

export function formatSessionFinishedText(gpName, sessionKey) {
  const label = SESSION_FULL_LABELS[sessionKey] || sessionKey;
  const line1 = `🏁 <b>${escHtml(label)} finished</b>`;
  return gpName ? `${line1}\n${escHtml(gpName)}` : line1;
}

export function buildLiveChannelDescription({ liveGp, liveSession, nextGp, daysUntil }) {
  const parts = ["🏎 F1 Updates"];
  if (liveGp && liveSession) {
    const gpShort = String(liveGp).replace(" Grand Prix", " GP");
    const sessLabel = SESSION_FULL_LABELS[liveSession] || liveSession;
    parts.push(`🟢 LIVE: ${gpShort} ${sessLabel}`);
  } else if (nextGp) {
    const gpShort = String(nextGp).replace(" Grand Prix", " GP");
    parts.push(daysUntil != null ? `Next: ${gpShort} in ${daysUntil}d` : `Next: ${gpShort}`);
  }
  return parts.join(" · ").slice(0, 255);
}

function parseSessionStartMs(raw) {
  if (!raw) return null;
  const iso = typeof raw === "string" ? raw : raw.utc || raw.eat || null;
  if (!iso || !String(iso).includes("T")) return null;
  const ms = Date.parse(String(iso));
  return Number.isNaN(ms) ? null : ms;
}

/**
 * Flatten calendar events into sorted session objects with windowStartMs/endMs/tailEndMs.
 */
export function extractSessionsFromCalendar(calendar, { includeFallbackTesting = true } = {}) {
  const sessions = [];
  const season = String(calendar?.season || "2027");
  const events = Array.isArray(calendar?.events) ? [...calendar.events] : [];

  if (includeFallbackTesting) {
    for (const fb of FALLBACK_UPCOMING_EVENTS) {
      events.push(fb);
    }
  }

  for (const ev of events) {
    if (!ev || ev.tbc) continue;
    const evSeason = String(ev.season || season);
    const round = ev.round ?? 0;
    const gpName = String(ev.name || "Grand Prix");
    const sessMap = ev.sessions || {};
    for (const [sessKey, rawVal] of Object.entries(sessMap)) {
      const startMs = parseSessionStartMs(rawVal);
      if (startMs == null) continue;
      const durMin = SESSION_DURATION_MIN[sessKey] || 60;
      const endMs = startMs + durMin * 60_000;
      const windowStartMs = startMs - WATCH_LEAD_MINUTES * 60_000;
      const windowEndMs = endMs + WATCH_TAIL_MINUTES * 60_000;
      sessions.push({
        statusKey: `${evSeason}-R${round}-${sessKey}`,
        season: evSeason,
        round,
        gpName,
        circuitId: String(ev.circuit_id || ev.circuitId || ""),
        sessionKey: sessKey,
        startMs,
        durMin,
        endMs,
        windowStartMs,
        windowEndMs,
        isTestingPlaceholder: Boolean(ev.isTestingPlaceholder),
      });
    }
  }

  sessions.sort((a, b) => a.startMs - b.startMs);
  return sessions;
}

/**
 * Find the currently active watch session and the next upcoming session.
 */
export function findSessionWindow(calendar, nowMs, opts = {}) {
  const sessions = extractSessionsFromCalendar(calendar, opts);
  let active = null;
  let next = null;

  for (const s of sessions) {
    if (s.windowStartMs <= nowMs && nowMs <= s.windowEndMs) {
      // Prefer the session whose start is closest to now (handles overlapping tails)
      if (!active || (s.startMs <= nowMs && active.startMs > nowMs) || Math.abs(s.startMs - nowMs) < Math.abs(active.startMs - nowMs)) {
        active = s;
      }
    } else if (s.windowStartMs > nowMs && !next) {
      next = s;
    }
  }

  return { active, next, sessions };
}

/**
 * Classify an OpenF1 race_control event as notable for live alerts.
 * Returns null if ignorable, or { category, icon, loud, dedupKey, text }.
 */
export function classifyLiveRaceControl(ev) {
  if (!ev || typeof ev !== "object") return null;
  const msg = String(ev.message || "").trim();
  if (!msg) return null;
  const up = msg.toUpperCase();
  const flag = String(ev.flag || "").toUpperCase();
  const cat = String(ev.category || "").toUpperCase();

  let kind = null;
  let icon = "🏁";
  let loud = false;

  if (flag === "RED" || up.includes("RED FLAG")) {
    kind = "red_flag";
    icon = "🔴";
    loud = true;
  } else if (up.includes("VIRTUAL SAFETY CAR") || up.includes("VSC")) {
    kind = "vsc";
    icon = "🟡";
    loud = true;
  } else if (up.includes("SAFETY CAR") || cat === "SAFETYCAR") {
    kind = "safety_car";
    icon = "🚗";
    loud = true;
  } else if (up.includes("PENALTY")) {
    kind = "penalty";
    icon = "⚖️";
    loud = true;
  } else if (up.includes("UNDER INVESTIGATION") || up.includes("WILL BE INVESTIGATED")) {
    kind = "investigation";
    icon = "🔎";
    loud = false;
  } else if (flag === "CHEQUERED" || up.includes("CHEQUERED FLAG")) {
    kind = "chequered";
    icon = "🏁";
    loud = false;
  } else if (flag === "GREEN" && (up.includes("TRACK CLEAR") || up.includes("GREEN LIGHT"))) {
    kind = "green";
    icon = "🟢";
    loud = false;
  } else {
    return null;
  }

  const lap = ev.lap_number != null ? `L${ev.lap_number}` : "";
  const dedupKey = `${ev.lap_number ?? ""}|${up}`;
  const lapPrefix = lap ? `[${lap}] ` : "";
  return {
    kind,
    icon,
    loud,
    dedupKey,
    date: String(ev.date || ""),
    text: `${icon} <b>Race Control:</b> ${lapPrefix}${escHtml(msg)}`,
  };
}

/**
 * Format new pit stops observed in a single tick as one compact silent message.
 */
export function formatLivePitStops(newPits, driverMap) {
  if (!Array.isArray(newPits) || newPits.length === 0) return null;
  const lines = newPits.map((p) => {
    const num = String(p.driver_number ?? "");
    const drv = driverMap?.[num];
    const label = drv?.code || `#${num}`;
    const lap = p.lap_number != null ? `L${p.lap_number}` : "Pit";
    const dur = p.stop_duration ?? p.pit_duration ?? null;
    const durStr = typeof dur === "number" && dur > 0 ? ` (${dur.toFixed(1)}s)` : "";
    return `• ${lap}: <b>${escHtml(label)}</b>${durStr}`;
  });
  return `🔧 <b>Pit Stops</b>\n${lines.join("\n")}`;
}

function makeBoundedSet(list, maxLen) {
  const arr = Array.isArray(list) ? list : [];
  return arr.length > maxLen ? arr.slice(arr.length - maxLen) : arr;
}

function createSubrequestTracker(fetchImpl) {
  let count = 0;
  const trackedFetch = async (url, init) => {
    if (count >= MAX_SUBREQUESTS_PER_TICK) {
      throw new Error(`Subrequest budget reached (${MAX_SUBREQUESTS_PER_TICK})`);
    }
    count += 1;
    return fetchImpl(url, init);
  };
  return { trackedFetch, getCount: () => count };
}

// Edits, pins and descriptions: safe to repeat, so a failed one is simply tried again next tick.
// New channel posts never use this directly: they go through post() (delivery.js).
async function tgCall(env, method, payload, fetchImpl) {
  return tgSend(env, method, payload, fetchImpl);
}

async function fetchJson(url, fetchImpl) {
  const res = await fetchImpl(url, {
    headers: {
      Accept: "application/json",
      "User-Agent": "f1-telegram-bot-worker/1.0",
    },
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} for ${url}`);
  }
  return res.json();
}

function matchOpenF1Session(sessions, sessionObj) {
  const targets = OPENF1_SESSION_NAMES[sessionObj.sessionKey] || [];
  if (!targets.length || !Array.isArray(sessions)) return null;
  for (const s of sessions) {
    const name = String(s?.session_name || "").trim().toLowerCase();
    if (!targets.includes(name)) continue;
    const ds = Date.parse(String(s?.date_start || ""));
    if (Number.isNaN(ds)) continue;
    if (Math.abs(ds - sessionObj.startMs) <= 6 * 3600_000) {
      return s;
    }
  }
  return null;
}

/**
 * Normalize a raw Jolpica schedule response to the calendar.json shape.
 */
function normalizeJolpicaSchedule(raw) {
  const races = raw?.MRData?.RaceTable?.Races || [];
  const season = String(raw?.MRData?.RaceTable?.season || "");
  const events = races.map((r) => {
    const sessions = {};
    const add = (key, obj) => {
      if (obj?.date && obj?.time) {
        sessions[key] = { utc: `${obj.date}T${obj.time}` };
      }
    };
    add("fp1", r.FirstPractice);
    add("fp2", r.SecondPractice);
    add("fp3", r.ThirdPractice);
    add("sprintQualifying", r.SprintQualifying);
    add("sprint", r.Sprint);
    add("qualifying", r.Qualifying);
    if (r.date && r.time) sessions.gp = { utc: `${r.date}T${r.time}` };
    return {
      round: Number(r.round || 0),
      name: String(r.raceName || "Grand Prix"),
      circuit_id: String(r.Circuit?.circuitId || ""),
      tbc: false,
      sessions,
    };
  });
  return { season, events };
}

/**
 * Prune old seasons and excess per-session history from watcherState so DO storage stays bounded.
 */
export function pruneWatcherState(state, currentSeason, keepKey = null) {
  const curSeasonNum = Number(currentSeason) || 0;
  const mapNames = [
    "sessionStatus",
    "openf1SessionMap",
    "lastRcDate",
    "seenRcKeys",
    "lastPitDate",
    "seenPitKeys",
    "lastPosDate",
    "lastLeadDriver",
    "dispatchedEnds",
    "sessionEndDetected",
  ];
  let pruned = false;
  for (const name of mapNames) {
    const map = state[name];
    if (!map || typeof map !== "object") continue;
    const keys = Object.keys(map);
    const keep = [];
    for (const k of keys) {
      if (k === keepKey) {
        keep.push(k);
        continue;
      }
      const m = /^(\d{4})-R\d+-/.exec(k);
      if (m && curSeasonNum > 0 && Number(m[1]) < curSeasonNum) {
        delete map[k];
        pruned = true;
      } else {
        keep.push(k);
      }
    }
    if (keep.length > MAX_WATCHER_SESSION_KEYS) {
      // Drop oldest keys first while keeping keepKey
      const removable = keep.filter((k) => k !== keepKey);
      const dropCount = keep.length - MAX_WATCHER_SESSION_KEYS;
      for (const k of removable.slice(0, dropCount)) {
        delete map[k];
        pruned = true;
      }
    }
  }
  return pruned;
}

/**
 * Core LiveWatcher tick logic (injectable storage/fetch/clock for replay tests).
 */
export async function runLiveWatcherTick(
  storage,
  env,
  { fetchImpl = fetch, nowMs = Date.now(), dispatchFn = dispatchWithSkipRun } = {}
) {
  const startWallMs = Date.now();
  const { trackedFetch, getCount } = createSubrequestTracker(fetchImpl);
  const channelId = env?.TELEGRAM_CHANNEL_ID || null;

  // 1. Load persisted DO state
  const stored = (await storage.get("watcherState")) || {};
  const state = {
    calendar: stored.calendar || null,
    calendarFetchedAt: stored.calendarFetchedAt || 0,
    sessionStatus: stored.sessionStatus || {},
    openf1SessionMap: stored.openf1SessionMap || {}, // statusKey -> { sessionKey, drivers }
    lastRcDate: stored.lastRcDate || {},
    seenRcKeys: stored.seenRcKeys || {},
    lastPitDate: stored.lastPitDate || {},
    seenPitKeys: stored.seenPitKeys || {},
    lastPosDate: stored.lastPosDate || {},
    lastLeadDriver: stored.lastLeadDriver || {},
    dispatchedEnds: stored.dispatchedEnds || {},
    sessionEndDetected: stored.sessionEndDetected || {},
    lastChannelDesc: stored.lastChannelDesc || "",
    descPermissionMissing: Boolean(stored.descPermissionMissing),
    delivery: normalizeDelivery(stored.delivery),
  };

  let stateDirty = false;
  const actions = [];

  // Phase 2: safe delivery. Posts that wait (429) or may have arrived (5xx/timeout) are kept in
  // state.delivery and handled here first, before anything new is posted.
  // Owner /pause: nothing is sent to the channel; what happens meanwhile is skipped for good.
  let paused = false;
  if (env?.ALERTS_KV) {
    try {
      paused = Boolean(await env.ALERTS_KV.get(PAUSE_KV_KEY));
    } catch {
      paused = false;
    }
  }
  const tgc = (...args) => (paused ? Promise.resolve({ ok: false, paused: true }) : tgCall(...args));
  const dctx = { env, fetchImpl: trackedFetch, channelId, nowMs, d: state.delivery, changed: false, paused };
  const onPosted = async (item, messageId) => {
    const slot = item.slot;
    if (!slot?.statusKey || messageId == null) return;
    const cur = state.sessionStatus[slot.statusKey];
    if (cur && cur.messageId != null) return;
    const pinRes = await tgc(
      env,
      "pinChatMessage",
      { chat_id: channelId, message_id: messageId, disable_notification: true },
      trackedFetch
    );
    state.sessionStatus[slot.statusKey] = {
      ...(cur || {}),
      messageId,
      stage: cur?.stage || slot.stage,
      lastText: item.text,
      pinned: Boolean(pinRes.ok),
      lastEditMin: cur?.lastEditMin ?? slot.lastEditMin ?? null,
      pendingId: undefined,
    };
    stateDirty = true;
    actions.push(`delivered_late:${slot.stage}`);
  };
  if (paused) actions.push("paused");
  if (channelId && !paused) {
    await processOutbox(dctx, onPosted);
    if (dctx.changed) stateDirty = true;
  }

  // 2. Refresh calendar every 6h (prefer static site/data/calendar.json, fallback to Jolpica)
  if (!state.calendar || nowMs - state.calendarFetchedAt >= CALENDAR_REFRESH_MS) {
    try {
      const base = (env?.DATA_BASE_URL || "https://mogasamokaka.github.io/f1-telegram-updates/data").replace(/\/+$/, "");
      state.calendar = await fetchJson(`${base}/calendar.json`, trackedFetch);
      state.calendarFetchedAt = nowMs;
      stateDirty = true;
    } catch {
      try {
        const jol = await fetchJson(`${JOLPICA_BASE_URL}/current.json`, trackedFetch);
        state.calendar = normalizeJolpicaSchedule(jol);
        state.calendarFetchedAt = nowMs;
        stateDirty = true;
      } catch (err) {
        actions.push(`calendar_fetch_error:${err.message}`);
      }
    }
  }

  // 3. Determine active or next session
  const { active, next } = findSessionWindow(state.calendar, nowMs);
  if (pruneWatcherState(state, state.calendar?.season || active?.season, active?.statusKey || null)) {
    stateDirty = true;
  }

  // If no session is active, sleep until next_session.windowStartMs (capped at 7 days)
  if (!active) {
    let nextAlarmMs;
    if (next) {
      nextAlarmMs = Math.min(next.windowStartMs, nowMs + MAX_SLEEP_MS);
    } else {
      nextAlarmMs = nowMs + CALENDAR_REFRESH_MS;
    }
    if (outboxBusy(state.delivery)) nextAlarmMs = Math.min(nextAlarmMs, nowMs + TICK_INTERVAL_MS);
    const sleepInfo = {
      mode: "sleeping",
      activeSession: null,
      nextSession: next
        ? {
            statusKey: next.statusKey,
            gpName: next.gpName,
            sessionKey: next.sessionKey,
            startIso: new Date(next.startMs).toISOString(),
            wakeIso: new Date(next.windowStartMs).toISOString(),
          }
        : null,
      nextAlarmMs,
      nextAlarmIso: new Date(nextAlarmMs).toISOString(),
      subrequests: getCount(),
      lastTickAt: new Date(nowMs).toISOString(),
      actions,
      delivery: outboxCounts(state.delivery),
    };
    if (stateDirty) {
      await storage.put("watcherState", state);
    }
    await storage.put("lastStatus", sleepInfo);
    if (typeof storage.setAlarm === "function") {
      await storage.setAlarm(nextAlarmMs);
    }
    return sleepInfo;
  }

  // Active watch window: schedule next alarm in 60s
  const statusKey = active.statusKey;
  const deltaMin = (active.startMs - nowMs) / 60_000;
  const isPlaceholder = active.isTestingPlaceholder;
  const entry = state.sessionStatus[statusKey] || null;
  // Respect OpenF1 date_end / CHEQUERED FLAG: stay live past scheduled endMs while OpenF1 date_end is still in the future (up to RED_FLAG_EXTENSION_MIN).
  const endDetectedAt = state.sessionEndDetected[statusKey] ? Date.parse(state.sessionEndDetected[statusKey]) : null;
  const of1DateEndRaw = state.openf1SessionMap[statusKey]?.dateEnd;
  const of1DateEnd = of1DateEndRaw ? Date.parse(of1DateEndRaw) : null;
  const maxDelayedEndMs = active.endMs + RED_FLAG_EXTENSION_MIN * 60_000;
  const hasEndedBySignal = Boolean(
    (endDetectedAt && Number.isFinite(endDetectedAt) && nowMs >= endDetectedAt) ||
    (of1DateEnd && Number.isFinite(of1DateEnd) && nowMs >= of1DateEnd)
  );
  const hasExplicitFutureDateEnd = Boolean(
    of1DateEnd && Number.isFinite(of1DateEnd) && of1DateEnd > nowMs && nowMs < maxDelayedEndMs
  );
  const sessionEnded = hasEndedBySignal || (nowMs >= active.endMs && !hasExplicitFutureDateEnd);

  // Helper to update channel description once per transition
  async function maybeUpdateDesc(desc) {
    if (!channelId || state.descPermissionMissing || !desc || desc === state.lastChannelDesc) {
      return;
    }
    const res = await tgc(env, "setChatDescription", { chat_id: channelId, description: desc }, trackedFetch);
    if (res.ok) {
      state.lastChannelDesc = desc;
      stateDirty = true;
      actions.push("desc_updated");
    } else if (String(res.error || "").toLowerCase().includes("not enough rights")) {
      state.descPermissionMissing = true;
      stateDirty = true;
      actions.push("desc_permission_missing");
    }
  }

  // Stage 1: T-65 min .. start -> pinned silent countdown reminder
  if (deltaMin > 0 && deltaMin <= 65 && !isPlaceholder) {
    const minsRem = Math.max(1, Math.round(deltaMin));
    const text = formatSessionReminderText(active.gpName, active.sessionKey, active.startMs, minsRem);
    if (!entry && channelId) {
      const sendRes = await post(dctx, text, {
        silent: true,
        tag: "reminder",
        slot: { statusKey, stage: "reminder", lastEditMin: minsRem },
      });
      if (sendRes.skipped) {
        state.sessionStatus[statusKey] = { messageId: null, stage: "reminder", lastText: text, pinned: false, skipped: true };
        stateDirty = true;
        actions.push("reminder_skipped_paused");
      } else if (sendRes.pending) {
        // Waiting or being checked: never post a second one; delivery fills in messageId.
        state.sessionStatus[statusKey] = { messageId: null, stage: "reminder", lastText: text, pinned: false, lastEditMin: minsRem, pendingId: sendRes.id };
        stateDirty = true;
        actions.push("reminder_pending");
      } else if (sendRes.ok && sendRes.messageId != null) {
        const pinRes = await tgc(
          env,
          "pinChatMessage",
          { chat_id: channelId, message_id: sendRes.messageId, disable_notification: true },
          trackedFetch
        );
        state.sessionStatus[statusKey] = {
          messageId: sendRes.messageId,
          stage: "reminder",
          lastText: text,
          pinned: Boolean(pinRes.ok),
          lastEditMin: minsRem,
        };
        stateDirty = true;
        actions.push("reminder_sent_pinned");
      }
    } else if (entry && entry.stage === "reminder" && entry.lastText !== text && entry.messageId != null) {
      const editRes = await tgc(
        env,
        "editMessageText",
        {
          chat_id: channelId,
          message_id: entry.messageId,
          text,
          parse_mode: "HTML",
          link_preview_options: { is_disabled: true },
        },
        trackedFetch
      );
      if (editRes.ok) {
        entry.lastText = text;
        entry.lastEditMin = minsRem;
        stateDirty = true;
        actions.push("reminder_edited");
      }
    }
  }

  // Stage 2: During session -> LIVE pinned status + description + OpenF1 light live alerts
  else if (deltaMin <= 0 && !sessionEnded && !isPlaceholder) {
    const elapsedSec = Math.max(0, (nowMs - active.startMs) / 1000);
    const minsIn = Math.max(0, Math.round(-deltaMin));
    const minsLeft = Math.max(0, active.durMin - minsIn);

    let estLap = null;
    let totalLaps = null;
    if ((active.sessionKey === "gp" || active.sessionKey === "sprint") && entry?.lapStats) {
      totalLaps = entry.lapStats[0];
      estLap = estimateCurrentLap(elapsedSec, totalLaps, entry.lapStats[1]);
    }

    const text = formatSessionLiveText(active.gpName, active.sessionKey, {
      minutesIn: minsIn,
      minutesLeft: minsLeft,
      estLap,
      totalLaps,
    });

    if (!entry && deltaMin >= -15 && channelId) {
      const sendRes = await post(dctx, text, {
        silent: true,
        tag: "live",
        slot: { statusKey, stage: "live", lastEditMin: minsIn },
      });
      if (sendRes.skipped) {
        state.sessionStatus[statusKey] = { messageId: null, stage: "live", lastText: text, pinned: false, skipped: true };
        stateDirty = true;
        actions.push("live_skipped_paused");
      } else if (sendRes.pending) {
        state.sessionStatus[statusKey] = { messageId: null, stage: "live", lastText: text, pinned: false, lastEditMin: minsIn, pendingId: sendRes.id };
        stateDirty = true;
        actions.push("live_pending");
      } else if (sendRes.ok && sendRes.messageId != null) {
        const pinRes = await tgc(
          env,
          "pinChatMessage",
          { chat_id: channelId, message_id: sendRes.messageId, disable_notification: true },
          trackedFetch
        );
        state.sessionStatus[statusKey] = {
          messageId: sendRes.messageId,
          stage: "live",
          lastText: text,
          pinned: Boolean(pinRes.ok),
          lastEditMin: minsIn,
        };
        stateDirty = true;
        actions.push("live_sent_pinned");
      }
    } else if (entry && (entry.stage !== "live" || entry.lastText !== text) && entry.messageId != null) {
      const editRes = await tgc(
        env,
        "editMessageText",
        {
          chat_id: channelId,
          message_id: entry.messageId,
          text,
          parse_mode: "HTML",
          link_preview_options: { is_disabled: true },
        },
        trackedFetch
      );
      if (editRes.ok) {
        entry.stage = "live";
        entry.lastText = text;
        entry.lastEditMin = minsIn;
        stateDirty = true;
        actions.push("live_edited");
      }
    }

    // Update channel description to LIVE
    await maybeUpdateDesc(
      buildLiveChannelDescription({ liveGp: active.gpName, liveSession: active.sessionKey })
    );

    // Incremental OpenF1 live polling (race_control + pit + position for Race/Sprint)
    let of1Info = state.openf1SessionMap[statusKey];
    if (!of1Info) {
      try {
        const sessions = await fetchJson(
          `${OPENF1_BASE_URL}/sessions?year=${encodeURIComponent(active.season)}`,
          trackedFetch
        );
        const matched = matchOpenF1Session(sessions, active);
        if (matched?.session_key != null) {
          const sk = Number(matched.session_key);
          const drvList = await fetchJson(`${OPENF1_BASE_URL}/drivers?session_key=${sk}`, trackedFetch).catch(() => []);
          const drivers = {};
          for (const d of Array.isArray(drvList) ? drvList : []) {
            if (d?.driver_number != null) {
              const rawFull = String(d.full_name || `#${d.driver_number}`).trim();
              const full = normalizeDriverName(rawFull) || rawFull;
              drivers[String(d.driver_number)] = {
                code: String(d.name_acronym || full.slice(0, 3)).toUpperCase().slice(0, 3),
                name: full,
              };
            }
          }
          of1Info = { sessionKey: sk, drivers, dateEnd: matched.date_end || null };
          state.openf1SessionMap[statusKey] = of1Info;
          if (matched.date_end) {
            const parsedEnd = Date.parse(matched.date_end);
            if (Number.isFinite(parsedEnd) && parsedEnd <= nowMs && !state.sessionEndDetected[statusKey]) {
              state.sessionEndDetected[statusKey] = new Date(parsedEnd).toISOString();
              actions.push("openf1_date_end_detected");
            }
          }
          stateDirty = true;
          actions.push("openf1_session_matched");
        }
      } catch (err) {
        actions.push(`openf1_session_error:${err.message}`);
      }
    }

    if (of1Info?.sessionKey && channelId) {
      const sk = of1Info.sessionKey;
      const isRaceOrSprint = active.sessionKey === "gp" || active.sessionKey === "sprint";

      // (a) Race control with incremental date> filter
      try {
        const lastRc = state.lastRcDate[statusKey] || new Date(active.startMs - 5 * 60_000).toISOString();
        const rcUrl = `${OPENF1_BASE_URL}/race_control?session_key=${sk}&date>${encodeURIComponent(lastRc)}`;
        const rcRows = await fetchJson(rcUrl, trackedFetch);
        const seenRc = new Set(state.seenRcKeys[statusKey] || []);
        let maxRcDate = lastRc;
        for (const ev of Array.isArray(rcRows) ? rcRows : []) {
          const dt = String(ev?.date || "");
          if (dt && state.lastRcDate[statusKey] && dt <= state.lastRcDate[statusKey]) continue;
          if (dt && dt > maxRcDate) maxRcDate = dt;
          const classified = classifyLiveRaceControl(ev);
          if (!classified || seenRc.has(classified.dedupKey)) continue;
          if (classified.kind === "chequered" || /CHEQUERED\s+FLAG/i.test(String(ev?.message || ev?.flag || ""))) {
            if (!state.sessionEndDetected[statusKey]) {
              state.sessionEndDetected[statusKey] = dt || new Date(nowMs).toISOString();
              stateDirty = true;
              actions.push("openf1_chequered_flag_detected");
            }
          }
          seenRc.add(classified.dedupKey);
          const disableNotif = applyQuietHours(!classified.loud, nowMs);
          const sr = await post(dctx, classified.text, { silent: disableNotif, tag: `rc_${classified.kind}` });
          if (sr.ok) actions.push(`rc_${classified.kind}`);
          else if (sr.pending) actions.push(`rc_${classified.kind}_pending`);
        }
        if (maxRcDate !== lastRc || seenRc.size !== (state.seenRcKeys[statusKey] || []).length) {
          state.lastRcDate[statusKey] = maxRcDate;
          state.seenRcKeys[statusKey] = makeBoundedSet([...seenRc], 200);
          stateDirty = true;
        }
      } catch (err) {
        actions.push(`openf1_rc_error:${err.message}`);
      }

      // (b) Pit stops (Race & Sprint) with incremental date> filter
      if (isRaceOrSprint) {
        try {
          const lastPit = state.lastPitDate[statusKey] || new Date(active.startMs).toISOString();
          const pitUrl = `${OPENF1_BASE_URL}/pit?session_key=${sk}&date>${encodeURIComponent(lastPit)}`;
          const pitRows = await fetchJson(pitUrl, trackedFetch);
          const seenPit = new Set(state.seenPitKeys[statusKey] || []);
          let maxPitDate = lastPit;
          const freshPits = [];
          for (const p of Array.isArray(pitRows) ? pitRows : []) {
            const dt = String(p?.date || "");
            if (dt && state.lastPitDate[statusKey] && dt <= state.lastPitDate[statusKey]) continue;
            if (dt && dt > maxPitDate) maxPitDate = dt;
            const key = `${p.driver_number}|${p.lap_number ?? ""}|${dt}`;
            if (seenPit.has(key)) continue;
            seenPit.add(key);
            freshPits.push(p);
          }
          if (freshPits.length > 0) {
            const pitMsg = formatLivePitStops(freshPits, of1Info.drivers);
            if (pitMsg) {
              const sr = await post(dctx, pitMsg, { silent: true, tag: "pits" });
              if (sr.ok) actions.push(`pits_sent:${freshPits.length}`);
              else if (sr.pending) actions.push("pits_pending");
            }
          }
          if (maxPitDate !== lastPit || seenPit.size !== (state.seenPitKeys[statusKey] || []).length) {
            state.lastPitDate[statusKey] = maxPitDate;
            state.seenPitKeys[statusKey] = makeBoundedSet([...seenPit], 300);
            stateDirty = true;
          }
        } catch (err) {
          actions.push(`openf1_pit_error:${err.message}`);
        }

        // (c) Lead change (P1) with incremental date> filter
        try {
          const lastPos = state.lastPosDate[statusKey] || new Date(active.startMs).toISOString();
          const posUrl = `${OPENF1_BASE_URL}/position?session_key=${sk}&position=1&date>${encodeURIComponent(lastPos)}`;
          const posRows = await fetchJson(posUrl, trackedFetch);
          let maxPosDate = lastPos;
          let latestLead = state.lastLeadDriver[statusKey] ?? null;
          let changedTo = null;
          for (const p of Array.isArray(posRows) ? posRows : []) {
            const dt = String(p?.date || "");
            if (dt && state.lastPosDate[statusKey] && dt <= state.lastPosDate[statusKey]) continue;
            if (dt && dt > maxPosDate) maxPosDate = dt;
            const drvNum = p?.driver_number != null ? String(p.driver_number) : null;
            if (!drvNum) continue;
            if (latestLead !== null && drvNum !== latestLead) {
              changedTo = { from: latestLead, to: drvNum };
            }
            latestLead = drvNum;
          }
          if (changedTo) {
            const fromLbl = of1Info.drivers?.[changedTo.from]?.code || `#${changedTo.from}`;
            const toLbl = of1Info.drivers?.[changedTo.to]?.code || `#${changedTo.to}`;
            const leadText = `🏎 <b>Lead Change:</b> ${escHtml(toLbl)} takes P1 from ${escHtml(fromLbl)}`;
            const sr = await post(dctx, leadText, { silent: true, tag: "lead" });
            if (sr.ok) actions.push(`lead_change:${toLbl}`);
            else if (sr.pending) actions.push("lead_change_pending");
          }
          if (maxPosDate !== lastPos || latestLead !== (state.lastLeadDriver[statusKey] ?? null)) {
            state.lastPosDate[statusKey] = maxPosDate;
            state.lastLeadDriver[statusKey] = latestLead;
            stateDirty = true;
          }
        } catch (err) {
          actions.push(`openf1_pos_error:${err.message}`);
        }
      }
    }
  }

  // Stage 3: Session ended -> edit to finished + unpin + dispatch short GitHub Actions job once
  else if (sessionEnded && !isPlaceholder) {
    if (entry && entry.stage !== "finished" && entry.messageId != null && channelId) {
      const finText = formatSessionFinishedText(active.gpName, active.sessionKey);
      const editRes = await tgc(
        env,
        "editMessageText",
        {
          chat_id: channelId,
          message_id: entry.messageId,
          text: finText,
          parse_mode: "HTML",
          link_preview_options: { is_disabled: true },
        },
        trackedFetch
      );
      if (editRes.ok) {
        entry.stage = "finished";
        entry.lastText = finText;
        if (entry.pinned) {
          await tgc(env, "unpinChatMessage", { chat_id: channelId, message_id: entry.messageId }, trackedFetch);
          entry.pinned = false;
        }
        stateDirty = true;
        actions.push("finished_edited_unpinned");
      }
    }

    if (next) {
      const daysUntil = Math.max(0, Math.ceil((next.startMs - nowMs) / (24 * 3600_000)));
      await maybeUpdateDesc(buildLiveChannelDescription({ nextGp: next.gpName, daysUntil }));
    }

    if (!state.dispatchedEnds[statusKey] && paused) {
      state.dispatchedEnds[statusKey] = `skipped_paused:${new Date(nowMs).toISOString()}`;
      stateDirty = true;
      actions.push("gha_dispatch_skipped_paused");
    } else if (!state.dispatchedEnds[statusKey] && env?.GITHUB_TOKEN) {
      try {
        await dispatchFn(env, { source: `session_end:${statusKey}`, fetchImpl: trackedFetch, nowMs });
        state.dispatchedEnds[statusKey] = new Date(nowMs).toISOString();
        stateDirty = true;
        actions.push("gha_dispatched_session_end");
      } catch (err) {
        actions.push(`gha_dispatch_error:${err.message}`);
      }
    }
  }

  const nextAlarmMs = nowMs + TICK_INTERVAL_MS;
  const statusInfo = {
    mode: "active",
    activeSession: {
      statusKey,
      gpName: active.gpName,
      sessionKey: active.sessionKey,
      startIso: new Date(active.startMs).toISOString(),
      endIso: new Date(active.endMs).toISOString(),
      windowEndIso: new Date(active.windowEndMs).toISOString(),
    },
    nextSession: next
      ? {
          statusKey: next.statusKey,
          gpName: next.gpName,
          sessionKey: next.sessionKey,
          startIso: new Date(next.startMs).toISOString(),
        }
      : null,
    nextAlarmMs,
    nextAlarmIso: new Date(nextAlarmMs).toISOString(),
    subrequests: getCount(),
    wallMs: Date.now() - startWallMs,
    lastTickAt: new Date(nowMs).toISOString(),
    actions,
    delivery: outboxCounts(state.delivery),
  };

  if (dctx.changed) stateDirty = true;
  if (stateDirty) {
    await storage.put("watcherState", state);
  }
  await storage.put("lastStatus", statusInfo);
  if (typeof storage.setAlarm === "function") {
    await storage.setAlarm(nextAlarmMs);
  }
  return statusInfo;
}

/**
 * SQLite-backed Durable Object class for Cloudflare Workers Free tier.
 */
const TICK_LOCK_STALE_MS = 2 * 60_000;

export class LiveWatcherDO {
  constructor(state, env) {
    this.state = state;
    this.env = env;
    this._tickInFlight = false;
  }

  async _isTickLocked(nowMs = Date.now()) {
    if (this._tickInFlight) return true;
    const marker = await this.state.storage.get("tickRunningAt");
    return Boolean(marker && Number(marker) > 0 && nowMs - Number(marker) < TICK_LOCK_STALE_MS);
  }

  async _runLockedTick(nowMs = Date.now()) {
    if (await this._isTickLocked(nowMs)) {
      return { skipped: true, reason: "tick_in_progress" };
    }
    this._tickInFlight = true;
    await this.state.storage.put("tickRunningAt", nowMs);
    try {
      return await runLiveWatcherTick(this.state.storage, this.env);
    } finally {
      this._tickInFlight = false;
      await this.state.storage.delete("tickRunningAt").catch(() => {});
    }
  }

  async alarm() {
    try {
      await this._runLockedTick();
    } catch (err) {
      console.error(`[live-do] alarm error: ${err instanceof Error ? err.message : err}`);
      await this.state.storage.setAlarm(Date.now() + 5 * 60_000);
    }
  }

  async fetch(request) {
    const url = new URL(request.url);
    if (url.pathname === "/alarm") {
      // Read-only (GET /health, /status command): never runs a tick.
      const alarmMs = await this.state.storage.getAlarm();
      const last = (await this.state.storage.get("lastStatus")) || {};
      const ws = (await this.state.storage.get("watcherState")) || {};
      return new Response(
        JSON.stringify({
          ok: true,
          nextAlarmMs: alarmMs ?? null,
          mode: last.mode || null,
          lastTickAt: last.lastTickAt || null,
          activeSession: last.activeSession || null,
          nextSession: last.nextSession || null,
          delivery: outboxCounts(ws.delivery),
        }),
        { status: 200, headers: { "Content-Type": "application/json; charset=utf-8" } }
      );
    }
    if (url.pathname === "/status") {
      let status = await this.state.storage.get("lastStatus");
      if (!status || !status.nextAlarmMs || status.nextAlarmMs < Date.now() - 5 * 60_000) {
        status = await this._runLockedTick();
      }
      return new Response(JSON.stringify({ ok: true, ...status }), {
        status: 200,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      });
    }
    if (url.pathname === "/tick" && request.method === "POST") {
      const status = await this._runLockedTick();
      return new Response(JSON.stringify({ ok: true, ...status }), {
        status: 200,
        headers: { "Content-Type": "application/json; charset=utf-8" },
      });
    }
    if (url.pathname === "/ensure" && request.method === "POST") {
      const nowMs = Date.now();
      if (await this._isTickLocked(nowMs)) {
        const lastStatus = await this.state.storage.get("lastStatus");
        return new Response(
          JSON.stringify({ ok: true, armed: true, skipped: true, reason: "tick_in_progress", ...(lastStatus || {}) }),
          { status: 200, headers: { "Content-Type": "application/json; charset=utf-8" } }
        );
      }
      const existingAlarm = await this.state.storage.getAlarm();
      if (!existingAlarm || existingAlarm < nowMs) {
        // Re-arm alarm without running a concurrent tick from /ensure.
        const nextMs = nowMs + 15_000;
        if (typeof this.state.storage.setAlarm === "function") {
          await this.state.storage.setAlarm(nextMs);
        }
        const lastStatus = await this.state.storage.get("lastStatus");
        return new Response(
          JSON.stringify({ ok: true, armed: true, nextAlarmMs: nextMs, ...(lastStatus || {}) }),
          { status: 200, headers: { "Content-Type": "application/json; charset=utf-8" } }
        );
      }
      const lastStatus = await this.state.storage.get("lastStatus");
      return new Response(
        JSON.stringify({
          ok: true,
          armed: false,
          existingAlarmIso: new Date(existingAlarm).toISOString(),
          ...(lastStatus || {}),
        }),
        { status: 200, headers: { "Content-Type": "application/json; charset=utf-8" } }
      );
    }
    return new Response("Not Found", { status: 404 });
  }
}

/**
 * Helper used by the existing 5-min cron tick to ensure the DO alarm is armed.
 */
export async function ensureLiveWatcherArmed(env) {
  if (!env?.LIVE_WATCHER) return { ok: false, reason: "LIVE_WATCHER binding missing" };
  try {
    const id = env.LIVE_WATCHER.idFromName("global");
    const stub = env.LIVE_WATCHER.get(id);
    const res = await stub.fetch("https://live-watcher/ensure", { method: "POST" });
    return await res.json();
  } catch (err) {
    console.error(`[live-do] ensure failed: ${err instanceof Error ? err.message : err}`);
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}
