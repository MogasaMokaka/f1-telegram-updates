import { cloudGet, cloudSet, deviceGet, deviceSet } from "./storage.js";

const tg = window.Telegram?.WebApp;
const WORKER_API_BASE = "https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev";
const MINI_APP_LINK = "https://t.me/jaqcusf1bot/dashboard?mode=fullscreen";
const SETTINGS_KEY = "f1_settings_v1";
const CACHE_KEY = "f1_data_cache_v1";
const VISITS_KEY = "f1_visits_v1";
const HOME_DISMISSED_KEY = "f1_home_dismissed_v1";

const TEAM_COLORS = {
  Mercedes: "#27F4D2",
  "Red Bull Racing": "#3671C6",
  "Red Bull": "#3671C6",
  Ferrari: "#E8002D",
  McLaren: "#FF8000",
  "Aston Martin": "#229971",
  Alpine: "#FF87BC",
  Williams: "#64C4FF",
  "Racing Bulls": "#6692FF",
  Haas: "#B6BABD",
  Audi: "#F50537",
  "Kick Sauber": "#52E252",
  Cadillac: "#D4AF37",
};

const SESSION_ORDER = [
  ["fp1", "FP1"],
  ["fp2", "FP2"],
  ["fp3", "FP3"],
  ["sprintQualifying", "Sprint Qualifying"],
  ["sprint", "Sprint"],
  ["qualifying", "Qualifying"],
  ["gp", "Grand Prix"],
];

const VALID_TABS = new Set([
  "standings",
  "next",
  "results",
  "calendar",
  "stats",
  "fia",
  "charts",
  "live",
  "settings",
]);

const state = {
  tab: "standings",
  standingsView: "drivers",
  resultsView: "race",
  statsView: "drivers",
  statsSort: { col: "wins", dir: "desc" },
  selectedChartIdx: 0,
  data: {},
  fetchedAtMs: 0,
  isFullscreen: false,
  alertsEnabled: false,
  settings: {
    favDriver: "",
    favTeam: "",
    timeFormat: "24h",
    timezone: "device",
  },
  countdownTimer: null,
  livePollTimer: null,
};

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function fmtPts(val) {
  const n = Number(val || 0);
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}

function teamColor(name) {
  return TEAM_COLORS[name] || "#58A6FF";
}

function showToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 2400);
}

// --- HapticFeedback helpers ---
function hapticSelect() {
  if (tg?.HapticFeedback && tg.isVersionAtLeast?.("6.1")) {
    tg.HapticFeedback.selectionChanged();
  }
}
function hapticImpact(style = "light") {
  if (tg?.HapticFeedback && tg.isVersionAtLeast?.("6.1")) {
    tg.HapticFeedback.impactOccurred(style);
  }
}
function hapticSuccess() {
  if (tg?.HapticFeedback && tg.isVersionAtLeast?.("6.1")) {
    tg.HapticFeedback.notificationOccurred("success");
  }
}

// --- Safe Area Insets & Fullscreen ---
function applySafeAreas() {
  const sa = tg?.safeAreaInset || { top: 0, bottom: 0, left: 0, right: 0 };
  const csa = tg?.contentSafeAreaInset || { top: 0, bottom: 0, left: 0, right: 0 };
  const top = (sa.top || 0) + (csa.top || 0);
  const bottom = (sa.bottom || 0) + (csa.bottom || 0);
  const left = (sa.left || 0) + (csa.left || 0);
  const right = (sa.right || 0) + (csa.right || 0);
  const root = document.documentElement.style;
  root.setProperty("--safe-top", `${top}px`);
  root.setProperty("--safe-bottom", `${bottom}px`);
  root.setProperty("--safe-left", `${left}px`);
  root.setProperty("--safe-right", `${right}px`);
}

function updateFullscreenButton() {
  const btn = document.getElementById("btn-fullscreen");
  if (!btn) return;
  if (!tg || !tg.isVersionAtLeast?.("8.0")) {
    btn.classList.add("hidden");
    return;
  }
  state.isFullscreen = Boolean(tg.isFullscreen);
  btn.textContent = state.isFullscreen ? "↙" : "⛶";
  btn.title = state.isFullscreen ? "Exit fullscreen" : "Enter fullscreen";
}

function applyThemeHeaderAndBottomBar() {
  if (!tg) return;
  if (tg.isVersionAtLeast?.("6.1")) {
    const favTeamHex = TEAM_COLORS[state.settings.favTeam];
    try {
      tg.setHeaderColor(favTeamHex || "bg_color");
    } catch {
      // ignore unsupported custom color on older clients
    }
  }
  if (tg.isVersionAtLeast?.("7.10") && typeof tg.setBottomBarColor === "function") {
    try {
      tg.setBottomBarColor(tg.themeParams?.secondary_bg_color || "secondary_bg_color");
    } catch {
      // ignore
    }
  }
}

function initTelegramSdk() {
  if (!tg) {
    updateFullscreenButton();
    return;
  }
  tg.ready();
  tg.expand();

  if (tg.isVersionAtLeast?.("7.7") && typeof tg.disableVerticalSwipes === "function") {
    tg.disableVerticalSwipes();
  }
  if (tg.isVersionAtLeast?.("8.0")) {
    if (typeof tg.unlockOrientation === "function") {
      tg.unlockOrientation();
    }
    if (typeof tg.requestFullscreen === "function" && !tg.isFullscreen) {
      try {
        tg.requestFullscreen();
      } catch {
        // stay expanded
      }
    }
    tg.onEvent?.("fullscreenChanged", () => {
      updateFullscreenButton();
      applySafeAreas();
    });
    tg.onEvent?.("fullscreenFailed", () => {
      tg.expand();
      updateFullscreenButton();
    });
    tg.onEvent?.("safeAreaChanged", applySafeAreas);
    tg.onEvent?.("contentSafeAreaChanged", applySafeAreas);
  }
  if (tg.isVersionAtLeast?.("7.0") && tg.SettingsButton) {
    tg.SettingsButton.show();
    tg.SettingsButton.onClick(() => setTab("settings"));
  }
  if (tg.BackButton) {
    tg.BackButton.onClick(() => setTab("standings"));
  }

  applySafeAreas();
  updateFullscreenButton();
  applyThemeHeaderAndBottomBar();
}

// --- Timezone & Time formatting ---
function activeTimeZone() {
  if (state.settings.timezone && state.settings.timezone !== "device") {
    return state.settings.timezone;
  }
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function formatLocalSession(utcIso) {
  if (!utcIso || utcIso.length <= 10) return "TBC";
  const dt = new Date(utcIso);
  if (Number.isNaN(dt.getTime())) return "TBC";
  try {
    return new Intl.DateTimeFormat(undefined, {
      weekday: "short",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: state.settings.timeFormat === "12h",
      timeZone: activeTimeZone(),
    }).format(dt);
  } catch {
    return dt.toLocaleString();
  }
}

function formatDateRange(startYmd, endYmd) {
  if (!startYmd) return "TBD";
  const fmt = (ymd) => {
    const dt = new Date(`${ymd}T12:00:00Z`);
    return new Intl.DateTimeFormat(undefined, {
      day: "2-digit",
      month: "short",
      timeZone: "UTC",
    }).format(dt);
  };
  if (!endYmd || endYmd === startYmd) return fmt(startYmd);
  return `${fmt(startYmd)} – ${fmt(endYmd)}`;
}

function formatAgeLabel() {
  const lbl = document.getElementById("updated-label");
  if (!lbl) return;
  const iso = state.data.standings?.updated_at || state.data.next?.updated_at;
  if (!iso) return;
  const mins = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000));
  if (mins < 1) lbl.textContent = "Updated just now";
  else if (mins < 60) lbl.textContent = `Updated ${mins} min ago`;
  else if (mins < 1440) lbl.textContent = `Updated ${Math.floor(mins / 60)}h ago`;
  else lbl.textContent = `Updated ${formatLocalSession(iso)}`;
}

// --- Sharing & Downloads ---
async function shareCurrentTab(kind) {
  if (!tg?.initData) {
    showToast("Open inside Telegram to share.");
    return;
  }
  const btn = tg.MainButton;
  btn?.showProgress?.();
  try {
    const res = await fetch(`${WORKER_API_BASE}/api/share`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": tg.initData,
      },
      body: JSON.stringify({ kind }),
    });
    const json = await res.json();
    if (!res.ok || !json.ok || !json.id) {
      showToast(json.error || "Could not prepare share.");
      return;
    }
    if (tg.isVersionAtLeast?.("8.0") && typeof tg.shareMessage === "function") {
      tg.shareMessage(json.id, (sent) => {
        if (sent) hapticSuccess();
      });
    } else {
      showToast("Update Telegram to share prepared cards.");
    }
  } catch {
    showToast("Network error preparing share.");
  } finally {
    btn?.hideProgress?.();
  }
}

function downloadResource(url, fileName) {
  const absUrl = new URL(url, window.location.href).href;
  if (tg?.isVersionAtLeast?.("8.0") && typeof tg.downloadFile === "function") {
    tg.downloadFile({ url: absUrl, file_name: fileName }, (accepted) => {
      if (accepted) hapticSuccess();
    });
    return;
  }
  if (tg?.openLink) {
    tg.openLink(absUrl);
  } else {
    window.open(absUrl, "_blank", "noopener");
  }
}

function shareChartToStory(chart) {
  if (!chart) return;
  const absUrl = new URL(`./${chart.file}`, window.location.href).href;
  if (tg?.isVersionAtLeast?.("7.8") && typeof tg.shareToStory === "function") {
    const params = { text: `🏎 ${chart.title}` };
    if (tg.initDataUnsafe?.user?.is_premium) {
      params.widget_link = { url: MINI_APP_LINK, name: "F1 Dashboard" };
    }
    tg.shareToStory(absUrl, params);
    hapticSuccess();
  } else {
    showToast("Story sharing requires Telegram 7.8+.");
  }
}

// --- BottomButton / SecondaryButton wiring ---
let mainBtnHandler = null;
let secBtnHandler = null;

function updateBottomButtons() {
  if (!tg?.MainButton) return;
  if (mainBtnHandler) {
    tg.MainButton.offClick(mainBtnHandler);
    mainBtnHandler = null;
  }
  if (secBtnHandler && tg.SecondaryButton) {
    tg.SecondaryButton.offClick(secBtnHandler);
    secBtnHandler = null;
  }

  tg.MainButton.hide();
  tg.SecondaryButton?.hide();

  if (state.tab === "standings") {
    const kind = state.standingsView === "drivers" ? "standings" : "constructors";
    mainBtnHandler = () => shareCurrentTab(kind);
    tg.MainButton.setText(kind === "standings" ? "📤 Share Standings" : "📤 Share Constructors");
    tg.MainButton.onClick(mainBtnHandler);
    tg.MainButton.show();
  } else if (state.tab === "results") {
    mainBtnHandler = () => shareCurrentTab("results");
    tg.MainButton.setText("📤 Share Race Results");
    tg.MainButton.onClick(mainBtnHandler);
    tg.MainButton.show();
  } else if (state.tab === "charts") {
    const charts = state.data.charts?.charts || [];
    const current = charts[state.selectedChartIdx] || charts[0];
    if (current) {
      mainBtnHandler = () => downloadResource(`./${current.file}`, `${current.id}.png`);
      tg.MainButton.setText("⬇️ Download Chart");
      tg.MainButton.onClick(mainBtnHandler);
      tg.MainButton.show();

      if (tg.isVersionAtLeast?.("7.10") && tg.SecondaryButton) {
        secBtnHandler = () => shareChartToStory(current);
        tg.SecondaryButton.setText("📖 Share to Story");
        tg.SecondaryButton.onClick(secBtnHandler);
        tg.SecondaryButton.show();
      }
    }
  }
}

// --- Home Screen prompt (2nd visit, once) ---
async function maybePromptHomeScreen() {
  if (!tg?.isVersionAtLeast?.("8.0") || typeof tg.checkHomeScreenStatus !== "function") return;
  const dismissed = await deviceGet(HOME_DISMISSED_KEY);
  if (dismissed === "1") return;
  const visits = Number((await deviceGet(VISITS_KEY)) || "0") + 1;
  deviceSet(VISITS_KEY, String(visits));
  if (visits !== 2) return;

  tg.checkHomeScreenStatus((status) => {
    if (status === "missed" || status === "unknown") {
      document.getElementById("homescreen-banner")?.classList.remove("hidden");
    }
  });
}

// --- Favourite highlight helper ---
function isFavRow(driverCodeOrName, teamName) {
  const fd = state.settings.favDriver;
  const ft = state.settings.favTeam;
  if (fd && driverCodeOrName && (driverCodeOrName === fd || driverCodeOrName.includes(fd))) {
    return true;
  }
  if (ft && teamName && teamName === ft) {
    return true;
  }
  return false;
}

// --- Tab renderers ---
function renderStandings() {
  const d = state.data.standings;
  if (!d) return `<div class="card">Standings data unavailable.</div>`;
  const isDrivers = state.standingsView === "drivers";

  const rowsHtml = isDrivers
    ? (d.drivers || [])
        .map(
          (r) => `
        <tr class="${isFavRow(r.code, r.team) ? "fav-row" : ""}">
          <td class="num">${esc(r.position)}</td>
          <td>
            <div class="driver-cell">
              <span class="driver-name">
                <span class="team-dot" style="background:${teamColor(r.team)}"></span>${esc(r.name)}
              </span>
              <span class="driver-sub">${esc(r.team)}</span>
            </div>
          </td>
          <td class="num"><strong>${fmtPts(r.points)}</strong></td>
          <td class="num">${esc(r.wins)}</td>
        </tr>`
        )
        .join("")
    : (d.constructors || [])
        .map(
          (r) => `
        <tr class="${isFavRow("", r.name) ? "fav-row" : ""}">
          <td class="num">${esc(r.position)}</td>
          <td>
            <span class="team-dot" style="background:${teamColor(r.name)}"></span><strong>${esc(r.name)}</strong>
          </td>
          <td class="num"><strong>${fmtPts(r.points)}</strong></td>
          <td class="num">${esc(r.wins)}</td>
        </tr>`
        )
        .join("");

  return `
    <section class="card">
      <div class="card-title">🏆 ${esc(d.season)} Championship Standings</div>
      <div class="card-meta">After Round ${esc(d.round ?? "—")}</div>
      <div class="sub-tabs">
        <button class="sub-tab-btn ${isDrivers ? "active" : ""}" data-standings-view="drivers">Drivers</button>
        <button class="sub-tab-btn ${!isDrivers ? "active" : ""}" data-standings-view="constructors">Constructors</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th class="num">#</th><th>${isDrivers ? "Driver / Team" : "Constructor"}</th><th class="num">Pts</th><th class="num">Wins</th></tr></thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </section>
  `;
}

function renderNext() {
  const d = state.data.next;
  const ev = d?.event;
  if (!ev) return `<div class="card">No upcoming event scheduled yet.</div>`;

  const tz = activeTimeZone();
  const sprintBadge = ev.is_sprint ? `<span class="badge badge-sprint">⚡ Sprint</span>` : "";
  const tbcBadge = ev.tbc ? `<span class="badge badge-tbc">Times TBC</span>` : "";

  const sessions = ev.sessions || {};
  const nowMs = Date.now();
  let nextTargetUtc = null;
  let nextTargetLabel = "Event Start";

  const sessRows = SESSION_ORDER.filter(([k]) => Boolean(sessions[k])).map(([k, lbl]) => {
    const s = sessions[k];
    const hasRealTime = !ev.tbc && s.utc && s.utc.includes("T");
    if (!nextTargetUtc && hasRealTime && Date.parse(s.utc) > nowMs) {
      nextTargetUtc = s.utc;
      nextTargetLabel = lbl;
    }
    const timeHtml = hasRealTime
      ? `<span>${esc(formatLocalSession(s.utc))}</span>`
      : `<span class="badge badge-tbc">TBC</span>`;
    return `<div class="session-row"><strong>${esc(lbl)}</strong>${timeHtml}</div>`;
  });

  if (!nextTargetUtc && ev.start_date) {
    nextTargetUtc = `${ev.start_date}T12:00:00Z`;
  }

  return `
    <section class="card">
      <div class="card-title">🗓 ${esc(d.season)} ${esc(ev.name)} ${ev.round ? `(R${esc(ev.round)})` : ""}</div>
      <div class="card-meta">
        ${esc(formatDateRange(ev.start_date, ev.end_date))}${ev.venue ? ` • ${esc(ev.venue)}` : ""}
        ${sprintBadge} ${tbcBadge}
      </div>
      <div class="card-meta">Countdown to ${esc(nextTargetLabel)}</div>
      <div class="countdown-box" data-target="${esc(nextTargetUtc || "")}">
        <div class="cd-cell"><div class="cd-val" id="cd-d">--</div><div class="cd-lbl">Days</div></div>
        <div class="cd-cell"><div class="cd-val" id="cd-h">--</div><div class="cd-lbl">Hrs</div></div>
        <div class="cd-cell"><div class="cd-val" id="cd-m">--</div><div class="cd-lbl">Min</div></div>
        <div class="cd-cell"><div class="cd-val" id="cd-s">--</div><div class="cd-lbl">Sec</div></div>
      </div>
      <div class="card-title" style="margin-top:12px;">Schedule (${esc(tz)})</div>
      <div>${sessRows.length ? sessRows.join("") : `<div class="card-meta">Session times TBC.</div>`}</div>
    </section>
  `;
}

function renderResults() {
  const d = state.data.last_race;
  if (!d) return `<div class="card">Last race results unavailable.</div>`;
  const hasSprint = Array.isArray(d.sprint) && d.sprint.length > 0;
  const view = state.resultsView === "sprint" && !hasSprint ? "race" : state.resultsView;

  let tableHtml = "";
  if (view === "race") {
    const rows = (d.results || [])
      .map(
        (r) => `
      <tr class="${isFavRow(r.code, r.team) ? "fav-row" : ""}">
        <td class="num">${esc(r.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name">
              <span class="team-dot" style="background:${teamColor(r.team)}"></span>${esc(r.name)}
              ${r.fastest_lap ? `<span class="badge badge-fl">⚡ FL</span>` : ""}
            </span>
            <span class="driver-sub">${esc(r.team)}</span>
          </div>
        </td>
        <td class="num">${esc(r.time || r.status)}</td>
        <td class="num">${fmtPts(r.points)}</td>
      </tr>`
      )
      .join("");
    tableHtml = `<table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Time/Status</th><th class="num">Pts</th></tr></thead><tbody>${rows}</tbody></table>`;
  } else if (view === "quali") {
    const rows = (d.qualifying || [])
      .map(
        (q) => `
      <tr class="${isFavRow(q.code, q.team) ? "fav-row" : ""}">
        <td class="num">${esc(q.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name"><span class="team-dot" style="background:${teamColor(q.team)}"></span>${esc(q.name)}</span>
            <span class="driver-sub">${esc(q.team)}</span>
          </div>
        </td>
        <td class="num">${esc(q.q1 || "—")}</td>
        <td class="num">${esc(q.q2 || "—")}</td>
        <td class="num">${esc(q.q3 || "—")}</td>
      </tr>`
      )
      .join("");
    tableHtml = rows
      ? `<table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Q1</th><th class="num">Q2</th><th class="num">Q3</th></tr></thead><tbody>${rows}</tbody></table>`
      : `<div class="card-meta">No qualifying results recorded for this round.</div>`;
  } else {
    const rows = (d.sprint || [])
      .map(
        (s) => `
      <tr class="${isFavRow(s.code, s.team) ? "fav-row" : ""}">
        <td class="num">${esc(s.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name"><span class="team-dot" style="background:${teamColor(s.team)}"></span>${esc(s.name)}</span>
            <span class="driver-sub">${esc(s.team)}</span>
          </div>
        </td>
        <td class="num">${esc(s.time || s.status)}</td>
        <td class="num">${fmtPts(s.points)}</td>
      </tr>`
      )
      .join("");
    tableHtml = `<table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Time/Status</th><th class="num">Pts</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  return `
    <section class="card">
      <div class="card-title">🏁 ${esc(d.season)} ${esc(d.race_name)}</div>
      <div class="card-meta">Round ${esc(d.round)} • ${esc(d.date)} • ${esc(d.circuit?.name || "")}</div>
      <div class="sub-tabs">
        <button class="sub-tab-btn ${view === "race" ? "active" : ""}" data-results-view="race">Race</button>
        <button class="sub-tab-btn ${view === "quali" ? "active" : ""}" data-results-view="quali">Qualifying</button>
        ${hasSprint ? `<button class="sub-tab-btn ${view === "sprint" ? "active" : ""}" data-results-view="sprint">Sprint</button>` : ""}
      </div>
      <div class="table-wrap">${tableHtml}</div>
    </section>
  `;
}

function renderCalendar() {
  const d = state.data.calendar;
  if (!d || !(d.events || []).length) return `<div class="card">Calendar unavailable.</div>`;
  const nowMs = Date.now();

  const items = d.events
    .map((ev) => {
      const endMs = Date.parse(`${ev.end_date || ev.start_date}T23:59:59Z`);
      const isPast = !Number.isNaN(endMs) && endMs < nowMs;
      let statusBadge = `<span class="badge">Upcoming</span>`;
      if (ev.winner) {
        statusBadge = `<span class="badge badge-winner">🏆 ${esc(ev.winner)}</span>`;
      } else if (isPast) {
        statusBadge = `<span class="badge">Completed</span>`;
      } else if (ev.tbc) {
        statusBadge = `<span class="badge badge-tbc">TBC</span>`;
      }
      return `
        <div class="cal-item">
          <div>
            <div><strong>${ev.round != null ? `R${esc(ev.round)} · ` : ""}${esc(ev.name)}</strong> ${ev.is_sprint ? `<span class="badge badge-sprint">Sprint</span>` : ""}</div>
            <div class="driver-sub">${esc(formatDateRange(ev.start_date, ev.end_date))}${ev.venue ? ` • ${esc(ev.venue)}` : ""}</div>
          </div>
          <div>${statusBadge}</div>
        </div>`;
    })
    .join("");

  return `
    <section class="card">
      <div class="card-title">📅 ${esc(d.season)} Formula 1 Calendar</div>
      <div class="card-meta">${d.events.length} rounds</div>
      <div>${items}</div>
    </section>
  `;
}

function renderStats() {
  const d = state.data.season_stats;
  if (!d) return `<div class="card">Season stats unavailable.</div>`;
  const isDrivers = state.statsView === "drivers";
  const { col, dir } = state.statsSort;
  const mult = dir === "asc" ? 1 : -1;

  const list = [...(isDrivers ? d.drivers || [] : d.teams || [])].sort((a, b) => {
    return (Number(a[col] ?? 0) - Number(b[col] ?? 0)) * mult;
  });

  const rows = list
    .map((r) =>
      isDrivers
        ? `
        <tr class="${isFavRow(r.code, r.team) ? "fav-row" : ""}">
          <td>
            <div class="driver-cell">
              <span class="driver-name"><span class="team-dot" style="background:${teamColor(r.team)}"></span>${esc(r.name)}</span>
              <span class="driver-sub">${esc(r.team)}</span>
            </div>
          </td>
          <td class="num">${esc(r.wins)}</td>
          <td class="num">${esc(r.poles)}</td>
          <td class="num">${esc(r.podiums)}</td>
          <td class="num">${esc(r.dnfs)}</td>
        </tr>`
        : `
        <tr class="${isFavRow("", r.name) ? "fav-row" : ""}">
          <td><span class="team-dot" style="background:${teamColor(r.name)}"></span><strong>${esc(r.name)}</strong></td>
          <td class="num">${esc(r.wins)}</td>
          <td class="num">${esc(r.podiums)}</td>
          <td class="num">${esc(r.poles)}</td>
          <td class="num">${esc(r.dnfs)}</td>
        </tr>`
    )
    .join("");

  return `
    <section class="card">
      <div class="card-title">📊 ${esc(d.season)} Season Stats</div>
      <div class="card-meta">${esc(d.rounds_completed)} rounds • Tap column headers to sort</div>
      <div class="sub-tabs">
        <button class="sub-tab-btn ${isDrivers ? "active" : ""}" data-stats-view="drivers">Drivers</button>
        <button class="sub-tab-btn ${!isDrivers ? "active" : ""}" data-stats-view="teams">Teams</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>${isDrivers ? "Driver" : "Constructor"}</th>
              <th class="num sortable" data-sort="wins">Wins</th>
              <th class="num sortable" data-sort="${isDrivers ? "poles" : "podiums"}">${isDrivers ? "Poles" : "Podiums"}</th>
              <th class="num sortable" data-sort="${isDrivers ? "podiums" : "poles"}">${isDrivers ? "Podiums" : "Poles"}</th>
              <th class="num sortable" data-sort="dnfs">DNFs</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </section>
  `;
}

function renderFia() {
  const d = state.data.fia;
  const docs = d?.documents || [];
  if (!docs.length) {
    return `<section class="card"><div class="card-title">📄 FIA Documents</div><div class="card-meta">No recent FIA documents exported yet.</div></section>`;
  }
  const items = docs
    .map(
      (doc, idx) => `
    <div class="fia-item">
      <div style="min-width:0;">
        <div><span class="badge">${esc(doc.category || "FIA")}</span> ${doc.doc_number ? `<span class="driver-sub">Doc ${esc(doc.doc_number)}</span>` : ""}</div>
        <div class="driver-name" style="margin-top:4px;white-space:normal;">${esc(doc.title)}</div>
        <div class="driver-sub">${esc(doc.published || "")}</div>
      </div>
      <button class="btn-small" data-download-fia="${idx}">PDF</button>
    </div>`
    )
    .join("");

  return `
    <section class="card">
      <div class="card-title">📄 FIA Documents — ${esc(d.grand_prix)}</div>
      <div class="card-meta">${docs.length} official documents</div>
      <div>${items}</div>
    </section>
  `;
}

function renderCharts() {
  const charts = state.data.charts?.charts || [];
  if (!charts.length) {
    return `<section class="card"><div class="card-title">📈 Charts</div><div class="card-meta">No charts exported yet.</div></section>`;
  }
  const cards = charts
    .map(
      (c, idx) => `
    <div class="chart-card ${idx === state.selectedChartIdx ? "selected" : ""}" data-select-chart="${idx}">
      <img src="./${esc(c.file)}" alt="${esc(c.title)}" loading="lazy" data-open-lightbox="${idx}" />
      <div class="chart-footer">
        <span class="chart-title">${esc(c.title)}</span>
        <div style="display:flex;gap:6px;">
          <button class="btn-ghost" data-dl-chart="${idx}">⬇️</button>
          <button class="btn-ghost" data-story-chart="${idx}">📖</button>
        </div>
      </div>
    </div>`
    )
    .join("");

  return `
    <section class="card">
      <div class="card-title">📈 Season &amp; Race Charts</div>
      <div class="card-meta">Tap any chart to view fullscreen • Use bottom bar to download or share to story</div>
      <div class="charts-grid">${cards}</div>
    </section>
  `;
}

function renderLive() {
  const lv = state.data.live;
  if (!lv || (!lv.weekend_active && lv.status === "idle")) {
    return `<section class="card"><div class="card-title">🟢 Live Session</div><div class="card-meta">No active race weekend right now. Check the Next tab for the upcoming schedule.</div></section>`;
  }
  const badge =
    lv.status === "live"
      ? `<span class="badge badge-live">🟢 LIVE</span>`
      : `<span class="badge">${esc(lv.status || "Upcoming")}</span>`;
  const lapRow =
    lv.est_lap && lv.total_laps
      ? `<div class="session-row"><strong>Estimated Lap</strong><span>~Lap ${esc(lv.est_lap)} / ${esc(lv.total_laps)}</span></div>`
      : "";
  const timeRow =
    lv.status === "live"
      ? `<div class="session-row"><strong>Elapsed / Remaining</strong><span>${esc(lv.minutes_in ?? 0)} min in • ~${esc(lv.minutes_left ?? 0)} min left</span></div>`
      : lv.start_utc
        ? `<div class="session-row"><strong>Starts</strong><span>${esc(formatLocalSession(lv.start_utc))}</span></div>`
        : "";

  return `
    <section class="card">
      <div class="card-title">🏁 ${esc(lv.gp_name || "Race Weekend")} — ${esc(lv.session_label || "Session")} ${badge}</div>
      <div class="card-meta">Auto-refreshes every 30 seconds</div>
      ${timeRow}
      ${lapRow}
    </section>
  `;
}

function renderSettings() {
  const drivers = state.data.standings?.drivers || [];
  const teams = state.data.standings?.constructors || [];
  const tzOptions = [
    ["device", `Device (${Intl.DateTimeFormat().resolvedOptions().timeZone || "Local"})`],
    ["Africa/Dar_es_Salaam", "EAT (Africa/Dar_es_Salaam)"],
    ["UTC", "UTC"],
    ["Europe/London", "Europe/London"],
    ["Europe/Berlin", "Europe/Berlin"],
    ["America/New_York", "America/New_York"],
    ["Asia/Tokyo", "Asia/Tokyo"],
  ];

  return `
    <section class="card">
      <div class="card-title">⚙️ Dashboard Settings</div>
      <div class="card-meta">Synced across your Telegram devices via CloudStorage</div>

      <div class="form-group">
        <label for="set-driver">Favourite Driver</label>
        <select id="set-driver">
          <option value="">None</option>
          ${drivers.map((d) => `<option value="${esc(d.code)}" ${state.settings.favDriver === d.code ? "selected" : ""}>${esc(d.name)} (${esc(d.code)})</option>`).join("")}
        </select>
      </div>

      <div class="form-group">
        <label for="set-team">Favourite Team (sets header accent)</label>
        <select id="set-team">
          <option value="">None (Telegram theme)</option>
          ${teams.map((t) => `<option value="${esc(t.name)}" ${state.settings.favTeam === t.name ? "selected" : ""}>${esc(t.name)}</option>`).join("")}
        </select>
      </div>

      <div class="form-group">
        <label for="set-timefmt">Time Format</label>
        <select id="set-timefmt">
          <option value="24h" ${state.settings.timeFormat === "24h" ? "selected" : ""}>24-hour (18:00)</option>
          <option value="12h" ${state.settings.timeFormat === "12h" ? "selected" : ""}>12-hour (6:00 PM)</option>
        </select>
      </div>

      <div class="form-group">
        <label for="set-tz">Timezone</label>
        <select id="set-tz">
          ${tzOptions.map(([v, l]) => `<option value="${esc(v)}" ${state.settings.timezone === v ? "selected" : ""}>${esc(l)}</option>`).join("")}
        </select>
      </div>

      <div class="toggle-row">
        <div>
          <div class="driver-name">🔔 Get alerts for my driver</div>
          <div class="driver-sub" id="alerts-status-text">${state.alertsEnabled ? `Alerts: on (${esc(state.settings.favDriver || "any")})` : "Alerts: off (stores preference for future alerts)"}</div>
        </div>
        <button id="btn-toggle-alerts" class="${state.alertsEnabled ? "btn-ghost" : "btn-small"}">${state.alertsEnabled ? "Turn Off" : "Enable"}</button>
      </div>
    </section>
  `;
}

// --- Countdown & Live polling ---
function startCountdownTick() {
  if (state.countdownTimer) {
    clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
  const box = document.querySelector(".countdown-box");
  if (!box) return;
  const targetMs = Date.parse(box.dataset.target || "");
  if (Number.isNaN(targetMs)) return;

  const update = () => {
    const diff = Math.max(0, Math.floor((targetMs - Date.now()) / 1000));
    const vals = [
      ["cd-d", Math.floor(diff / 86400)],
      ["cd-h", Math.floor((diff % 86400) / 3600)],
      ["cd-m", Math.floor((diff % 3600) / 60)],
      ["cd-s", diff % 60],
    ];
    for (const [id, v] of vals) {
      const el = document.getElementById(id);
      if (el) el.textContent = String(v).padStart(2, "0");
    }
  };
  update();
  state.countdownTimer = setInterval(update, 1000);
}

function manageLivePolling() {
  if (state.livePollTimer) {
    clearInterval(state.livePollTimer);
    state.livePollTimer = null;
  }
  if (state.tab === "live") {
    state.livePollTimer = setInterval(async () => {
      try {
        const res = await fetch(`./data/live.json?t=${Date.now()}`);
        if (res.ok) {
          state.data.live = await res.json();
          if (state.tab === "live") render();
        }
      } catch {
        // ignore transient offline poll
      }
    }, 30_000);
  }
}

// --- Alerts toggle (requestWriteAccess + Worker KV) ---
async function toggleDriverAlerts() {
  if (!tg?.initData) {
    showToast("Open inside Telegram to configure alerts.");
    return;
  }
  const wantEnable = !state.alertsEnabled;
  const saveToWorker = async (enabled) => {
    try {
      const res = await fetch(`${WORKER_API_BASE}/api/alerts`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Telegram-Init-Data": tg.initData,
        },
        body: JSON.stringify({
          enabled,
          favourite_driver: state.settings.favDriver || null,
        }),
      });
      const json = await res.json();
      if (res.ok && json.ok) {
        state.alertsEnabled = Boolean(json.enabled);
        hapticSuccess();
        showToast(state.alertsEnabled ? "Alerts: on" : "Alerts: off");
        render();
      } else {
        showToast(json.error || "Could not update alerts.");
      }
    } catch {
      showToast("Network error saving alerts.");
    }
  };

  if (wantEnable && tg.isVersionAtLeast?.("6.9") && typeof tg.requestWriteAccess === "function") {
    tg.requestWriteAccess((granted) => {
      if (granted) saveToWorker(true);
      else showToast("Write access declined.");
    });
  } else {
    await saveToWorker(wantEnable);
  }
}

// --- Main render & navigation ---
function setTab(tabName) {
  if (!VALID_TABS.has(tabName)) tabName = "standings";
  if (state.tab !== tabName) hapticSelect();
  state.tab = tabName;

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });

  if (tg?.BackButton) {
    if (tabName === "standings") tg.BackButton.hide();
    else tg.BackButton.show();
  }
  manageLivePolling();
  render();
}

function render() {
  const root = document.getElementById("app-content");
  if (!root) return;

  const liveBtn = document.getElementById("tab-live-btn");
  if (liveBtn) {
    const showLive = Boolean(state.data.live?.weekend_active || state.tab === "live");
    liveBtn.classList.toggle("hidden", !showLive);
  }

  const renderers = {
    standings: renderStandings,
    next: renderNext,
    results: renderResults,
    calendar: renderCalendar,
    stats: renderStats,
    fia: renderFia,
    charts: renderCharts,
    live: renderLive,
    settings: renderSettings,
  };
  root.innerHTML = (renderers[state.tab] || renderStandings)();

  if (state.tab === "next") startCountdownTick();
  else if (state.countdownTimer) {
    clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }

  updateBottomButtons();

  root.querySelectorAll("[data-standings-view]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.standingsView = b.dataset.standingsView;
      render();
    })
  );
  root.querySelectorAll("[data-results-view]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.resultsView = b.dataset.resultsView;
      render();
    })
  );
  root.querySelectorAll("[data-stats-view]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.statsView = b.dataset.statsView;
      render();
    })
  );
  root.querySelectorAll("[data-sort]").forEach((th) =>
    th.addEventListener("click", () => {
      hapticSelect();
      const c = th.dataset.sort;
      state.statsSort =
        state.statsSort.col === c
          ? { col: c, dir: state.statsSort.dir === "desc" ? "asc" : "desc" }
          : { col: c, dir: "desc" };
      render();
    })
  );
  root.querySelectorAll("[data-download-fia]").forEach((b) =>
    b.addEventListener("click", () => {
      const doc = state.data.fia?.documents?.[Number(b.dataset.downloadFia)];
      if (doc?.pdf_url) {
        const fname = `FIA_Doc_${doc.doc_number || "file"}.pdf`;
        downloadResource(doc.pdf_url, fname);
      }
    })
  );
  root.querySelectorAll("[data-select-chart]").forEach((el) =>
    el.addEventListener("click", () => {
      state.selectedChartIdx = Number(el.dataset.selectChart);
      render();
    })
  );
  root.querySelectorAll("[data-open-lightbox]").forEach((img) =>
    img.addEventListener("click", (e) => {
      e.stopPropagation();
      const c = state.data.charts?.charts?.[Number(img.dataset.openLightbox)];
      if (!c) return;
      document.getElementById("lightbox-img").src = `./${c.file}`;
      document.getElementById("lightbox-caption").textContent = c.title;
      document.getElementById("lightbox").classList.remove("hidden");
    })
  );
  root.querySelectorAll("[data-dl-chart]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const c = state.data.charts?.charts?.[Number(b.dataset.dlChart)];
      if (c) downloadResource(`./${c.file}`, `${c.id}.png`);
    })
  );
  root.querySelectorAll("[data-story-chart]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const c = state.data.charts?.charts?.[Number(b.dataset.storyChart)];
      if (c) shareChartToStory(c);
    })
  );

  // Settings form bindings
  const saveSettings = () => {
    cloudSet(SETTINGS_KEY, JSON.stringify(state.settings));
    applyThemeHeaderAndBottomBar();
    hapticSuccess();
    showToast("Settings saved");
  };
  document.getElementById("set-driver")?.addEventListener("change", (e) => {
    state.settings.favDriver = e.target.value;
    saveSettings();
  });
  document.getElementById("set-team")?.addEventListener("change", (e) => {
    state.settings.favTeam = e.target.value;
    saveSettings();
  });
  document.getElementById("set-timefmt")?.addEventListener("change", (e) => {
    state.settings.timeFormat = e.target.value;
    saveSettings();
  });
  document.getElementById("set-tz")?.addEventListener("change", (e) => {
    state.settings.timezone = e.target.value;
    saveSettings();
  });
  document.getElementById("btn-toggle-alerts")?.addEventListener("click", toggleDriverAlerts);
}

// --- Data loading with instant offline cache ---
async function fetchJsonOptional(path) {
  try {
    const res = await fetch(`./data/${path}?t=${Math.floor(Date.now() / 60000)}`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

async function refreshAllData(isManual = false) {
  if (isManual) hapticImpact("light");
  const [standings, next, last_race, calendar, season_stats, fia, charts, live] = await Promise.all([
    fetchJsonOptional("standings.json"),
    fetchJsonOptional("next.json"),
    fetchJsonOptional("last_race.json"),
    fetchJsonOptional("calendar.json"),
    fetchJsonOptional("season_stats.json"),
    fetchJsonOptional("fia.json"),
    fetchJsonOptional("charts/index.json"),
    fetchJsonOptional("live.json"),
  ]);

  const fresh = { standings, next, last_race, calendar, season_stats, fia, charts, live };
  if (standings || next || last_race) {
    state.data = { ...state.data, ...Object.fromEntries(Object.entries(fresh).filter(([, v]) => v)) };
    state.fetchedAtMs = Date.now();
    deviceSet(CACHE_KEY, JSON.stringify(state.data));
    formatAgeLabel();
    render();
    if (isManual) {
      hapticSuccess();
      showToast("Data refreshed");
    }
  }
}

async function loadInitialAlertsStatus() {
  if (!tg?.initData) return;
  try {
    const res = await fetch(`${WORKER_API_BASE}/api/alerts`, {
      headers: { "X-Telegram-Init-Data": tg.initData },
    });
    const json = await res.json();
    if (res.ok && json.ok) {
      state.alertsEnabled = Boolean(json.enabled);
    }
  } catch {
    // ignore
  }
}

function resolveStartTab() {
  const sp = tg?.initDataUnsafe?.start_param || new URLSearchParams(location.search).get("startapp");
  if (sp && VALID_TABS.has(sp.toLowerCase())) {
    return sp.toLowerCase();
  }
  return "standings";
}

// --- Wire static chrome listeners ---
document.querySelectorAll(".tab-btn").forEach((btn) =>
  btn.addEventListener("click", () => setTab(btn.dataset.tab))
);
document.getElementById("btn-refresh")?.addEventListener("click", () => refreshAllData(true));
document.getElementById("btn-settings")?.addEventListener("click", () => setTab("settings"));
document.getElementById("btn-fullscreen")?.addEventListener("click", () => {
  if (!tg?.isVersionAtLeast?.("8.0")) return;
  hapticImpact("light");
  if (tg.isFullscreen) tg.exitFullscreen?.();
  else tg.requestFullscreen?.();
});
document.getElementById("lightbox-close")?.addEventListener("click", () =>
  document.getElementById("lightbox")?.classList.add("hidden")
);
document.getElementById("lightbox")?.addEventListener("click", (e) => {
  if (e.target.id === "lightbox") e.target.classList.add("hidden");
});
document.getElementById("btn-add-home")?.addEventListener("click", () => {
  tg?.addToHomeScreen?.();
  deviceSet(HOME_DISMISSED_KEY, "1");
  document.getElementById("homescreen-banner")?.classList.add("hidden");
});
document.getElementById("btn-dismiss-home")?.addEventListener("click", () => {
  deviceSet(HOME_DISMISSED_KEY, "1");
  document.getElementById("homescreen-banner")?.classList.add("hidden");
});

async function init() {
  initTelegramSdk();

  // 1. Load synced settings
  const savedSettings = await cloudGet(SETTINGS_KEY);
  if (savedSettings) {
    try {
      state.settings = { ...state.settings, ...JSON.parse(savedSettings) };
      applyThemeHeaderAndBottomBar();
    } catch {
      // ignore corrupt settings
    }
  }

  // 2. Render cached JSON immediately (instant launch + offline support)
  const cachedRaw = await deviceGet(CACHE_KEY);
  if (cachedRaw) {
    try {
      state.data = JSON.parse(cachedRaw);
      formatAgeLabel();
    } catch {
      // ignore
    }
  }

  setTab(resolveStartTab());
  await Promise.all([refreshAllData(false), loadInitialAlertsStatus(), maybePromptHomeScreen()]);
}

init();
