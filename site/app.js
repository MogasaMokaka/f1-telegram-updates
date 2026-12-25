import { cloudGet, cloudSet, deviceGet, deviceSet } from "./storage.js";
import {
  buildAvailableSeasons,
  classifyDnfRow,
  computeDriverH2H,
  defaultTabForState,
  diffManifestVersions,
  formatTimeZoneLabel,
  mixSolidHex,
  newestSeasonWithData,
  resolveRolloverState,
  selectSeasonData,
} from "./h2h.js";

const tg = window.Telegram?.WebApp;
const WORKER_API_BASE = "https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev";
const MINI_APP_LINK = "https://t.me/jaqcusf1bot/dashboard?mode=fullscreen";
const SETTINGS_KEY = "f1_settings_v1";
const CACHE_KEY = "f1_data_cache_v1";
const VISITS_KEY = "f1_visits_v1";
const HOME_DISMISSED_KEY = "f1_home_dismissed_v1";
const FULLSCREEN_PREF_KEY = "f1_fullscreen_pref_v1";

// Historical & current F1 constructor colors (2021-2026+)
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
  AlphaTauri: "#4E7C9B",
  "Alfa Romeo": "#C92D4B",
  Haas: "#B6BABD",
  Audi: "#F50537",
  "Kick Sauber": "#52E252",
  Sauber: "#52E252",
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

const FIA_SESSION_ORDER = [
  "Race",
  "Qualifying",
  "Sprint",
  "Sprint Qualifying",
  "FP3",
  "FP2",
  "FP1",
  "Weekend",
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
  userPickedTab: false,
  hasExplicitStartTab: false,
  standingsView: "drivers",
  standingsSeason: "",
  standingsCache: {},
  resultsSeason: "",
  selectedRace: null, // { season, round } or null (list view)
  selectedRaceData: null,
  raceSubTab: "race",
  archiveCache: {}, // season -> index.json, "season-round" -> round.json
  statsMode: "season", // "season" | "h2h"
  statsSeason: "",
  statsCache: {},
  statsView: "drivers",
  statsSort: { col: "points", dir: "desc" },
  h2hSeason: "",
  h2hDriverA: "",
  h2hDriverB: "",
  h2hRoundsCache: {},
  h2hLoading: false,
  fiaSeason: "",
  fiaFilter: "all",
  expandedFia: new Set(),
  chartsSeason: "",
  chartsSeasonCache: {},
  selectedChartIdx: 0,
  data: {},
  versions: {},
  manifestUpdatedAt: null,
  standingsMissing: new Set(),
  statsMissing: new Set(),
  chartsMissing: new Set(),
  shareInFlight: false,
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
  manifestPollTimer: null,
  ageLabelTimer: null,
};

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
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

// --- Haptics ---
function hapticSelect() {
  if (tg?.HapticFeedback && tg.isVersionAtLeast?.("6.1")) tg.HapticFeedback.selectionChanged();
}
function hapticImpact(style = "light") {
  if (tg?.HapticFeedback && tg.isVersionAtLeast?.("6.1")) tg.HapticFeedback.impactOccurred(style);
}
function hapticSuccess() {
  if (tg?.HapticFeedback && tg.isVersionAtLeast?.("6.1")) {
    tg.HapticFeedback.notificationOccurred("success");
  }
}

// --- Safe Areas, Opaque Chrome Height & Fullscreen ---
function syncChromeHeight() {
  const chrome = document.getElementById("top-chrome");
  if (chrome) {
    document.documentElement.style.setProperty("--chrome-height", `${chrome.offsetHeight}px`);
  }
}

function applySafeAreas() {
  const sa = tg?.safeAreaInset || { top: 0, bottom: 0, left: 0, right: 0 };
  const csa = tg?.contentSafeAreaInset || { top: 0, bottom: 0, left: 0, right: 0 };
  const root = document.documentElement.style;
  root.setProperty("--safe-top", `${(sa.top || 0) + (csa.top || 0)}px`);
  root.setProperty("--safe-bottom", `${(sa.bottom || 0) + (csa.bottom || 0)}px`);
  root.setProperty("--safe-left", `${(sa.left || 0) + (csa.left || 0)}px`);
  root.setProperty("--safe-right", `${(sa.right || 0) + (csa.right || 0)}px`);
  requestAnimationFrame(syncChromeHeight);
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

function hexToRgba(hex, alpha) {
  const m = String(hex || "").match(/^#?([0-9a-f]{6})$/i);
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function resolveSolidThemeBg() {
  if (tg?.themeParams?.bg_color && /^#[0-9a-f]{3,6}$/i.test(tg.themeParams.bg_color)) {
    return tg.themeParams.bg_color;
  }
  try {
    const computed = getComputedStyle(document.body).backgroundColor;
    if (computed && computed !== "transparent" && !computed.startsWith("rgba(0, 0, 0, 0)")) {
      return computed;
    }
  } catch {
    // ignore
  }
  const isLight =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-color-scheme: light)").matches;
  return isLight ? "#f4f6f8" : "#0d1117";
}

function applyThemeHeaderAndBottomBar() {
  const favTeamHex = TEAM_COLORS[state.settings.favTeam] || "";
  const baseBg = resolveSolidThemeBg();
  const root = document.documentElement.style;
  if (favTeamHex) {
    const solidHeaderHex = mixSolidHex(favTeamHex, baseBg, 0.15);
    root.setProperty("--team-accent", favTeamHex);
    root.setProperty("--accent", favTeamHex);
    root.setProperty("--fav-bg", hexToRgba(favTeamHex, 0.16) || "rgba(225, 6, 0, 0.14)");
    root.setProperty("--header-bg", solidHeaderHex);
  } else {
    const solidBaseHex = mixSolidHex(baseBg, baseBg, 0);
    root.removeProperty("--team-accent");
    root.removeProperty("--accent");
    root.removeProperty("--fav-bg");
    root.setProperty("--header-bg", solidBaseHex);
  }

  if (!tg) return;
  if (tg.isVersionAtLeast?.("6.1") && typeof tg.setHeaderColor === "function") {
    try {
      tg.setHeaderColor(favTeamHex || "bg_color");
    } catch {
      // ignore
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

async function initTelegramSdk() {
  if (typeof ResizeObserver !== "undefined") {
    const chrome = document.getElementById("top-chrome");
    if (chrome) new ResizeObserver(syncChromeHeight).observe(chrome);
  }
  window.addEventListener("resize", syncChromeHeight);

  if (typeof window.matchMedia === "function") {
    window
      .matchMedia("(prefers-color-scheme: light)")
      .addEventListener?.("change", applyThemeHeaderAndBottomBar);
  }

  if (!tg) {
    applyThemeHeaderAndBottomBar();
    updateFullscreenButton();
    syncChromeHeight();
    return;
  }
  tg.ready();
  tg.expand();
  tg.onEvent?.("themeChanged", applyThemeHeaderAndBottomBar);
  tg.onEvent?.("shareMessageSent", () => {
    settlePendingShare({ ok: true, cancelled: false, error: null });
  });
  tg.onEvent?.("shareMessageFailed", (ev) => {
    const errCode = String(ev?.error || "UNKNOWN_ERROR");
    const cancelled = /DECLINED|CANCEL/i.test(errCode);
    settlePendingShare({ ok: false, cancelled, error: errCode });
  });

  if (tg.isVersionAtLeast?.("7.7") && typeof tg.disableVerticalSwipes === "function") {
    tg.disableVerticalSwipes();
  }
  if (tg.isVersionAtLeast?.("8.0")) {
    if (typeof tg.unlockOrientation === "function") tg.unlockOrientation();
    const pref = await deviceGet(FULLSCREEN_PREF_KEY);
    const wantFs = pref !== "0"; // default ON unless user explicitly exited
    if (wantFs && typeof tg.requestFullscreen === "function" && !tg.isFullscreen) {
      try {
        tg.requestFullscreen();
      } catch {
        // stay expanded
      }
    }
    tg.onEvent?.("fullscreenChanged", () => {
      updateFullscreenButton();
      applySafeAreas();
      applyThemeHeaderAndBottomBar();
    });
    tg.onEvent?.("fullscreenFailed", () => {
      tg.expand();
      updateFullscreenButton();
      applySafeAreas();
    });
    tg.onEvent?.("safeAreaChanged", applySafeAreas);
    tg.onEvent?.("contentSafeAreaChanged", applySafeAreas);
  }
  if (tg.isVersionAtLeast?.("7.0") && tg.SettingsButton) {
    tg.SettingsButton.show();
    tg.SettingsButton.onClick(() => setTab("settings"));
  }
  if (tg.BackButton) {
    tg.BackButton.onClick(() => {
      if (state.tab === "results" && state.selectedRace) {
        state.selectedRace = null;
        state.selectedRaceData = null;
        updateBackButton();
        render();
        return;
      }
      setTab("standings");
    });
  }

  applySafeAreas();
  updateFullscreenButton();
  applyThemeHeaderAndBottomBar();
}

function updateBackButton() {
  if (!tg?.BackButton) return;
  if (state.tab === "standings" && !state.selectedRace) tg.BackButton.hide();
  else tg.BackButton.show();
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
  const iso =
    state.manifestUpdatedAt || state.data.next?.updated_at || state.data.standings?.updated_at;
  if (!iso) return;
  const mins = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000));
  if (mins < 1) lbl.textContent = "Updated just now";
  else if (mins < 60) lbl.textContent = `Updated ${mins} min ago`;
  else if (mins < 1440) lbl.textContent = `Updated ${Math.floor(mins / 60)}h ago`;
  else lbl.textContent = `Updated ${formatLocalSession(iso)}`;
}

// --- Share, Story, Download ---
let pendingShareResolver = null;
let pendingShareTimer = null;

function settlePendingShare(outcome) {
  if (pendingShareTimer) {
    clearTimeout(pendingShareTimer);
    pendingShareTimer = null;
  }
  const resolve = pendingShareResolver;
  pendingShareResolver = null;
  if (resolve) resolve(outcome);
}

async function requestFreshPreparedId(kind, extraPayload = {}) {
  const reqInit = {
    method: "POST",
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      "X-Telegram-Init-Data": tg.initData,
    },
    body: JSON.stringify({
      kind,
      ...extraPayload,
      nonce: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    }),
  };

  let res;
  try {
    res = await fetch(`${WORKER_API_BASE}/api/share`, reqInit);
  } catch {
    await new Promise((r) => setTimeout(r, 250));
    res = await fetch(`${WORKER_API_BASE}/api/share`, reqInit);
  }

  let json = {};
  try {
    json = await res.json();
  } catch {
    json = {};
  }
  if (!res.ok || !json.ok || !json.id) {
    return { ok: false, id: null, error: json.error || `HTTP ${res.status}` };
  }
  return { ok: true, id: String(json.id), error: null };
}

function openTelegramShareSheet(preparedId, timeoutMs = 15_000) {
  return new Promise((resolve) => {
    settlePendingShare({ ok: false, cancelled: true, error: "SUPERSEDED" });
    pendingShareResolver = resolve;
    pendingShareTimer = setTimeout(() => {
      settlePendingShare({ ok: false, cancelled: false, error: "SHARE_TIMEOUT" });
    }, timeoutMs);

    try {
      tg.shareMessage(preparedId, (sent) => {
        if (pendingShareResolver === resolve) {
          if (sent) {
            settlePendingShare({ ok: true, cancelled: false, error: null });
          } else {
            // Wait briefly for shareMessageFailed event to deliver the specific error code
            setTimeout(() => {
              if (pendingShareResolver === resolve) {
                settlePendingShare({ ok: false, cancelled: false, error: "SHARE_FAILED" });
              }
            }, 120);
          }
        }
      });
    } catch (err) {
      settlePendingShare({
        ok: false,
        cancelled: false,
        error: err instanceof Error ? err.message : String(err || "SHARE_THROW"),
      });
    }
  });
}

async function shareCurrentTab(kind, extraPayload = {}) {
  if (!tg?.initData) {
    showToast("Open inside Telegram to share.");
    return;
  }
  if (!tg.isVersionAtLeast?.("8.0") || typeof tg.shareMessage !== "function") {
    showToast("Update Telegram to share prepared cards.");
    return;
  }
  if (state.shareInFlight) return;
  state.shareInFlight = true;
  const btn = tg.MainButton;
  btn?.showProgress?.();
  try {
    let lastError = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      let prep;
      try {
        prep = await requestFreshPreparedId(kind, extraPayload);
      } catch {
        showToast("Network error preparing share.");
        return;
      }
      if (!prep.ok || !prep.id) {
        showToast(prep.error || "Could not prepare share.");
        return;
      }

      const outcome = await openTelegramShareSheet(prep.id);
      if (outcome.ok) {
        hapticSuccess();
        return;
      }
      if (outcome.cancelled) {
        return;
      }
      lastError = outcome.error || "UNKNOWN_ERROR";
      if (attempt === 0) {
        await new Promise((r) => setTimeout(r, 250));
      }
    }
    showToast(`Share failed: ${lastError}`);
  } finally {
    settlePendingShare({ ok: false, cancelled: true, error: "CLEANUP" });
    state.shareInFlight = false;
    btn?.hideProgress?.();
  }
}

function buildRichShareStandings(kind) {
  const d = selectSeasonData(state.standingsSeason, state.data.standings, state.standingsCache);
  if (!d) return null;
  const isDrivers = kind === "standings";
  const rows = isDrivers
    ? (d.drivers || []).map((r) => [
        String(r.position),
        r.name,
        r.team,
        fmtPts(r.points),
        String(r.wins ?? 0),
      ])
    : (d.constructors || []).map((r) => [
        String(r.position),
        r.name,
        fmtPts(r.points),
        String(r.wins ?? 0),
      ]);
  if (!rows.length) return null;
  const headers = isDrivers
    ? ["Pos", "Driver", "Team", "Pts", "Wins"]
    : ["Pos", "Constructor", "Pts", "Wins"];
  const title = isDrivers
    ? `🏆 ${d.season} Drivers' Championship${d.round ? ` — Round ${d.round}` : ""}`
    : `🏗 ${d.season} Constructors' Championship${d.round ? ` — Round ${d.round}` : ""}`;
  const trs = rows
    .map((cells) => `<tr>${cells.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`)
    .join("");
  const richHtml = `<h1>${esc(title)}</h1>\n<table bordered striped><tr>${headers.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>${trs}</table>`;
  return { title, richHtml, startapp: "standings" };
}

function buildRichShareH2H() {
  const h2h = getCurrentH2HResult();
  if (!h2h || !h2h.sharedRounds) return null;
  const label = state.h2hSeason === "all" ? "All 2021+" : state.h2hSeason;
  const rows = [
    ["Shared Rounds", `${h2h.sharedRounds}`, `${h2h.sharedRounds}`],
    ["Qualifying H2H", `${h2h.quali.a}`, `${h2h.quali.b}`],
    ["Race H2H (finished)", `${h2h.race.a}`, `${h2h.race.b}`],
    ...(h2h.sprint.total > 0 ? [["Sprint H2H", `${h2h.sprint.a}`, `${h2h.sprint.b}`]] : []),
    ["Points", fmtPts(h2h.a.points), fmtPts(h2h.b.points)],
    ["Wins", String(h2h.a.wins), String(h2h.b.wins)],
    ["Poles", String(h2h.a.poles), String(h2h.b.poles)],
    ["Podiums", String(h2h.a.podiums), String(h2h.b.podiums)],
    ["DNFs", String(h2h.a.dnfs), String(h2h.b.dnfs)],
  ];
  const trs = rows
    .map(([m, va, vb]) => `<tr><td>${esc(m)}</td><td>${esc(va)}</td><td>${esc(vb)}</td></tr>`)
    .join("");
  const richHtml = `<h3>⚔️ ${esc(h2h.a.name)} vs ${esc(h2h.b.name)} (${esc(label)})</h3><table bordered striped><tr><th>Metric</th><th>${esc(h2h.a.code)}</th><th>${esc(h2h.b.code)}</th></tr>${trs}</table>`;
  return {
    title: `${h2h.a.code} vs ${h2h.b.code} (${label})`,
    richHtml,
    startapp: `h2h-${h2h.a.code}-${h2h.b.code}-${state.h2hSeason}`,
  };
}

function buildRichShareRaceDetail(rd) {
  if (!rd) return null;
  const top10 = (rd.results || []).slice(0, 10);
  const trs = top10
    .map(
      (r) =>
        `<tr><td>${esc(r.position_text || r.position)}</td><td>${esc(r.name)}</td><td>${esc(r.team)}</td><td>${esc(r.time || r.status)}</td></tr>`
    )
    .join("");
  const fl = rd.fastest_lap
    ? `<p>⚡ <b>Fastest Lap:</b> ${esc(rd.fastest_lap.driver)} — ${esc(rd.fastest_lap.time)}</p>`
    : "";
  return {
    title: `${rd.season} ${rd.race_name}`,
    richHtml: `<h3>🏁 ${esc(rd.season)} ${esc(rd.race_name)} (R${esc(rd.round)})</h3><table bordered striped><tr><th>#</th><th>Driver</th><th>Team</th><th>Time/Status</th></tr>${trs}</table>${fl}`,
    startapp: `race-${rd.season}-${rd.round}`,
  };
}

function downloadResource(url, fileName) {
  const absUrl = new URL(url, window.location.href).href;
  if (tg?.isVersionAtLeast?.("8.0") && typeof tg.downloadFile === "function") {
    tg.downloadFile({ url: absUrl, file_name: fileName }, (accepted) => {
      if (accepted) hapticSuccess();
    });
    return;
  }
  if (tg?.openLink) tg.openLink(absUrl);
  else window.open(absUrl, "_blank", "noopener");
}

function shareChartToStory(chart) {
  if (!chart) return;
  if (state.shareInFlight) return;
  const absUrl = new URL(`./${chart.file}`, window.location.href).href;
  if (tg?.isVersionAtLeast?.("7.8") && typeof tg.shareToStory === "function") {
    state.shareInFlight = true;
    try {
      const params = { text: `🏎 ${chart.title}` };
      if (tg.initDataUnsafe?.user?.is_premium) {
        params.widget_link = { url: MINI_APP_LINK, name: "F1 Dashboard" };
      }
      tg.shareToStory(absUrl, params);
      hapticSuccess();
    } catch (err) {
      showToast(`Story share failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      state.shareInFlight = false;
    }
  } else {
    showToast("Story sharing requires Telegram 7.8+.");
  }
}

// --- BottomButton / SecondaryButton ---
let mainBtnHandler = null;
let secBtnHandler = null;

function updateBottomButtons() {
  const setBottomPad = (px) =>
    document.documentElement.style.setProperty("--bottom-bar-pad", `${px}px`);

  if (!tg?.MainButton) {
    setBottomPad(0);
    return;
  }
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

  let hasBottom = false;
  if (state.tab === "standings") {
    const kind = state.standingsView === "drivers" ? "standings" : "constructors";
    mainBtnHandler = () => {
      const custom = buildRichShareStandings(kind);
      shareCurrentTab(kind, custom || {});
    };
    tg.MainButton.setText(kind === "standings" ? "📤 Share Standings" : "📤 Share Constructors");
    tg.MainButton.onClick(mainBtnHandler);
    tg.MainButton.show();
    hasBottom = true;
  } else if (state.tab === "results") {
    mainBtnHandler = () => {
      const custom = state.selectedRaceData ? buildRichShareRaceDetail(state.selectedRaceData) : {};
      shareCurrentTab("results", custom || {});
    };
    tg.MainButton.setText("📤 Share Race Results");
    tg.MainButton.onClick(mainBtnHandler);
    tg.MainButton.show();
    hasBottom = true;
  } else if (state.tab === "stats" && state.statsMode === "h2h") {
    const h2hPayload = buildRichShareH2H();
    if (h2hPayload) {
      mainBtnHandler = () => shareCurrentTab("stats", h2hPayload);
      tg.MainButton.setText("📤 Share H2H");
      tg.MainButton.onClick(mainBtnHandler);
      tg.MainButton.show();
      hasBottom = true;
    }
  } else if (state.tab === "charts") {
    const charts = getActiveChartsList();
    const current = charts[state.selectedChartIdx] || charts[0];
    if (current) {
      mainBtnHandler = () => downloadResource(`./${current.file}`, `${current.id}.png`);
      tg.MainButton.setText("⬇️ Download Chart");
      tg.MainButton.onClick(mainBtnHandler);
      tg.MainButton.show();
      hasBottom = true;

      if (tg.isVersionAtLeast?.("7.10") && tg.SecondaryButton) {
        secBtnHandler = () => shareChartToStory(current);
        tg.SecondaryButton.setText("📖 Share to Story");
        tg.SecondaryButton.onClick(secBtnHandler);
        tg.SecondaryButton.show();
      }
    }
  }
  setBottomPad(hasBottom ? 84 : 0);
}

// --- Home Screen prompt ---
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

function isFavRow(codeOrName, teamName) {
  const fd = state.settings.favDriver;
  const ft = state.settings.favTeam;
  if (fd && codeOrName && (codeOrName === fd || codeOrName.includes(fd))) return true;
  if (ft && teamName && teamName === ft) return true;
  return false;
}

function renderRolloverBanner(rollover, note = "") {
  const startTxt = rollover.seasonStartDate
    ? `${rollover.firstEventName ? `${rollover.firstEventName} • ` : ""}${rollover.seasonStartDate}`
    : "schedule TBC";
  return `
    <div class="rollover-banner">
      <strong>🏁 ${esc(rollover.currentSeason)} season starts ${esc(startTxt)}</strong>
      <span class="driver-sub">${esc(note || `Showing ${rollover.previousSeason} final data below until Round 1 finishes.`)}</span>
    </div>`;
}

async function loadArchivedStandings(season) {
  if (state.standingsCache[season]) return state.standingsCache[season];
  const d = await fetchJsonOptional(`standings/${season}.json`);
  if (d && String(d.season) === String(season)) {
    state.standingsCache[season] = d;
    state.standingsMissing.delete(season);
    return d;
  }
  state.standingsMissing.add(season);
  return null;
}

function hasCoreSeasonData() {
  return Boolean(state.data.calendar || state.data.next || state.data.standings);
}

function renderEmptySeasonNotice(season, rollover, noun = "races") {
  const isUpcomingCurrent = String(season) === String(rollover?.currentSeason || "");
  if (isUpcomingCurrent && rollover?.seasonStartDate) {
    const startPart = rollover.firstEventName
      ? `${rollover.firstEventName} on ${rollover.seasonStartDate}`
      : rollover.seasonStartDate;
    return `<div class="card-meta" style="padding:14px 0;">No ${esc(noun)} yet in ${esc(season)} — first race: ${esc(startPart)}.</div>`;
  }
  return `<div class="card-meta" style="padding:14px 0;">No ${esc(noun)} yet in ${esc(season)}.</div>`;
}

function updateTabScrollHint() {
  const wrap = document.querySelector(".tab-bar-wrap");
  const bar = document.getElementById("tab-bar");
  if (!wrap || !bar) return;
  const hasMoreRight = bar.scrollWidth - bar.clientWidth - bar.scrollLeft > 4;
  wrap.classList.toggle("has-more-right", hasMoreRight);
}

// Bring the selected tab fully into view. Call it only when the tab changes or the Live button
// first appears: doing it on every refresh would fight the user's own scrolling.
function scrollActiveTabIntoView() {
  const activeBtn = document.querySelector("#tab-bar .tab-btn.active");
  activeBtn?.scrollIntoView?.({ inline: "center", block: "nearest", behavior: "auto" });
  updateTabScrollHint();
}

// --- Standings ---
function renderStandings() {
  if (!hasCoreSeasonData()) {
    return `<section class="card loading-card"><div class="spinner"></div><p>Loading standings…</p></section>`;
  }
  const rollover = resolveRolloverState(state.data);
  const archivedStandingsSeasons =
    state.data.standingsSeasons?.seasons || state.data.seasons?.seasons || [];
  const seasonsWithData = Array.from(
    new Set([
      ...archivedStandingsSeasons,
      ...(state.data.standings?.drivers?.length && state.data.standings?.season
        ? [String(state.data.standings.season)]
        : []),
    ])
  );
  const seasons = buildAvailableSeasons(rollover.currentSeason, archivedStandingsSeasons);
  if (!state.standingsSeason || !seasons.includes(state.standingsSeason)) {
    state.standingsSeason = newestSeasonWithData(rollover.currentSeason, seasonsWithData);
  }

  const seasonPills = seasons
    .map(
      (s) =>
        `<button class="pill-btn ${s === state.standingsSeason ? "active" : ""}" data-standings-season="${esc(s)}">${esc(s)}</button>`
    )
    .join("");

  const isHistorical = state.standingsSeason !== rollover.currentSeason;
  const titleLabel = isHistorical
    ? `🏆 ${esc(state.standingsSeason)} final standings`
    : `🏆 ${esc(state.standingsSeason)} Championship Standings`;
  const d = selectSeasonData(state.standingsSeason, state.data.standings, state.standingsCache);
  const hasArchivedFile = archivedStandingsSeasons.includes(state.standingsSeason);

  if (!d) {
    if (hasArchivedFile && !state.standingsMissing.has(state.standingsSeason)) {
      loadArchivedStandings(state.standingsSeason).then(() => {
        if (state.tab === "standings") render();
      });
      return `<section class="card"><div class="card-title">${titleLabel}</div><div class="pill-row">${seasonPills}</div><div class="loading-card"><div class="spinner"></div><p>Loading ${esc(state.standingsSeason)} standings…</p></div></section>`;
    }
    return `
      <section class="card">
        <div class="card-title">${titleLabel}</div>
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.standingsSeason, rollover, "races")}
      </section>`;
  }

  const metaLabel = isHistorical
    ? `Final • After Round ${esc(d.round ?? "—")}`
    : `After Round ${esc(d.round ?? "—")}`;
  const isDrivers = state.standingsView === "drivers";
  const rowsHtml = isDrivers
    ? (d.drivers || [])
        .map(
          (r) => `
        <tr class="${isFavRow(r.code, r.team) ? "fav-row" : ""}">
          <td class="num">${esc(r.position)}</td>
          <td>
            <div class="driver-cell">
              <span class="driver-name"><span class="team-dot" style="background:${teamColor(r.team)}"></span>${esc(r.name)}</span>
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
          <td><span class="team-dot" style="background:${teamColor(r.name)}"></span><strong>${esc(r.name)}</strong></td>
          <td class="num"><strong>${fmtPts(r.points)}</strong></td>
          <td class="num">${esc(r.wins)}</td>
        </tr>`
        )
        .join("");

  return `
    <section class="card">
      <div class="card-title">${titleLabel}</div>
      <div class="card-meta">${metaLabel}</div>
      <div class="pill-row">${seasonPills}</div>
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

// --- Next ---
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
  if (!nextTargetUtc && ev.start_date) nextTargetUtc = `${ev.start_date}T12:00:00Z`;

  return `
    <section class="card">
      <div class="card-title">🗓 ${esc(d.season)} ${esc(ev.name)} ${ev.round ? `(R${esc(ev.round)})` : ""}</div>
      <div class="card-meta">${esc(formatDateRange(ev.start_date, ev.end_date))}${ev.venue ? ` • ${esc(ev.venue)}` : ""} ${sprintBadge} ${tbcBadge}</div>
      <div class="card-meta">Countdown to ${esc(nextTargetLabel)}</div>
      <div class="countdown-box" data-target="${esc(nextTargetUtc || "")}">
        <div class="cd-cell"><div class="cd-val" id="cd-d">--</div><div class="cd-lbl">Days</div></div>
        <div class="cd-cell"><div class="cd-val" id="cd-h">--</div><div class="cd-lbl">Hrs</div></div>
        <div class="cd-cell"><div class="cd-val" id="cd-m">--</div><div class="cd-lbl">Min</div></div>
        <div class="cd-cell"><div class="cd-val" id="cd-s">--</div><div class="cd-lbl">Sec</div></div>
      </div>
      <div class="card-title" style="margin-top:12px;">Schedule · ${esc(formatTimeZoneLabel(tz))}</div>
      <div>${sessRows.length ? sessRows.join("") : `<div class="card-meta">Session times TBC.</div>`}</div>
    </section>
  `;
}

// --- Race Archive (Results tab) ---
async function loadSeasonIndex(season) {
  if (state.archiveCache[season]) return state.archiveCache[season];
  const data = await fetchJsonOptional(`results/${season}/index.json`);
  if (data) state.archiveCache[season] = data;
  return data;
}

async function openRaceDetail(season, round) {
  state.selectedRace = { season: String(season), round: Number(round) };
  state.raceSubTab = "race";
  state.selectedRaceData = null;
  updateBackButton();
  render();

  const key = `${season}-${round}`;
  let rd = state.archiveCache[key];
  if (!rd) {
    rd = await fetchJsonOptional(`results/${season}/${round}.json`);
    if (rd) state.archiveCache[key] = rd;
  }
  if (state.selectedRace?.season === String(season) && state.selectedRace?.round === Number(round)) {
    state.selectedRaceData = rd;
    render();
  }
}

function renderRaceDetail() {
  const rd = state.selectedRaceData;
  const sel = state.selectedRace;
  if (!rd) {
    return `<section class="card loading-card"><div class="spinner"></div><p>Loading ${esc(sel.season)} Round ${esc(sel.round)}…</p></section>`;
  }

  const hasSprint = Array.isArray(rd.sprint) && rd.sprint.length > 0;
  const sub = state.raceSubTab === "sprint" && !hasSprint ? "race" : state.raceSubTab;

  let bodyHtml = "";
  if (sub === "race") {
    const flBanner = rd.fastest_lap
      ? `<div class="wim-box">⚡ <strong>Fastest Lap:</strong> ${esc(rd.fastest_lap.driver)} (${esc(rd.fastest_lap.team)}) — ${esc(rd.fastest_lap.time)}${rd.fastest_lap.lap ? ` (Lap ${esc(rd.fastest_lap.lap)})` : ""}</div>`
      : "";
    const gainers = (rd.movers?.gainers || []).map((g) => `${esc(g.code)} (+${g.delta})`).join(", ");
    const losers = (rd.movers?.losers || []).map((l) => `${esc(l.code)} (${l.delta})`).join(", ");
    const moversHtml =
      gainers || losers
        ? `<div class="card-meta" style="margin-top:10px;">${gainers ? `📈 ${gainers}` : ""}${gainers && losers ? " • " : ""}${losers ? `📉 ${losers}` : ""}</div>`
        : "";
    const rows = (rd.results || [])
      .map((r) => {
        const { isDnf, classifiedRetirement } = classifyDnfRow(r);
        const statusCell = classifiedRetirement
          ? `${esc(r.status || "Retired")} <span class="badge badge-clret">DNF (cl.)</span>`
          : isDnf
            ? `DNF${r.status && r.status !== "Retired" ? ` (${esc(r.status)})` : ""}`
            : esc(r.time || r.status);
        return `
      <tr class="${isFavRow(r.code, r.team) ? "fav-row" : ""}">
        <td class="num">${esc(r.position_text || r.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name"><span class="team-dot" style="background:${teamColor(r.team)}"></span>${esc(r.name)} ${r.fastest_lap ? `<span class="badge badge-fl">⚡</span>` : ""}</span>
            <span class="driver-sub">${r.number ? `#${esc(r.number)} · ` : ""}${esc(r.team)}</span>
          </div>
        </td>
        <td class="num">${statusCell}</td>
        <td class="num">${fmtPts(r.points)}</td>
      </tr>`;
      })
      .join("");
    bodyHtml = `<div class="table-wrap"><table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Time/Status</th><th class="num">Pts</th></tr></thead><tbody>${rows}</tbody></table></div>${flBanner}${moversHtml}`;
  } else if (sub === "quali") {
    const rows = (rd.qualifying || [])
      .map(
        (q) => `
      <tr class="${isFavRow(q.code, q.team) ? "fav-row" : ""}">
        <td class="num">${esc(q.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name"><span class="team-dot" style="background:${teamColor(q.team)}"></span>${esc(q.name)}</span>
            <span class="driver-sub">${q.number ? `#${esc(q.number)} · ` : ""}${esc(q.team)}</span>
          </div>
        </td>
        <td class="num">${esc(q.q1 || "—")}</td>
        <td class="num">${esc(q.q2 || "—")}</td>
        <td class="num">${esc(q.q3 || "—")}</td>
      </tr>`
      )
      .join("");
    const ko1 = (rd.knocked_out_q1 || []).length
      ? `<div class="card-meta" style="margin-top:8px;"><strong>Out in Q1:</strong> ${esc(rd.knocked_out_q1.join(", "))}</div>`
      : "";
    const ko2 = (rd.knocked_out_q2 || []).length
      ? `<div class="card-meta"><strong>Out in Q2:</strong> ${esc(rd.knocked_out_q2.join(", "))}</div>`
      : "";
    bodyHtml = rows
      ? `<div class="table-wrap"><table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Q1</th><th class="num">Q2</th><th class="num">Q3</th></tr></thead><tbody>${rows}</tbody></table></div>${ko1}${ko2}`
      : `<div class="card-meta">No qualifying data for this round.</div>`;
  } else {
    const rows = (rd.sprint || [])
      .map(
        (s) => `
      <tr class="${isFavRow(s.code, s.team) ? "fav-row" : ""}">
        <td class="num">${esc(s.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name"><span class="team-dot" style="background:${teamColor(s.team)}"></span>${esc(s.name)}</span>
            <span class="driver-sub">${s.number ? `#${esc(s.number)} · ` : ""}${esc(s.team)}</span>
          </div>
        </td>
        <td class="num">${esc(s.time || s.status)}</td>
        <td class="num">${fmtPts(s.points)}</td>
      </tr>`
      )
      .join("");
    bodyHtml = `<div class="table-wrap"><table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Time/Status</th><th class="num">Pts</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  // Optional weekend charts section (2023+)
  const chartsSection =
    rd.charts && rd.charts.length
      ? `<section class="card">
          <div class="card-title">📈 Weekend Charts</div>
          <div class="charts-grid">${rd.charts
            .map(
              (c, i) => `
            <div class="chart-card">
              <img src="./${esc(c.file)}" alt="${esc(c.title)}" loading="lazy" data-archive-lightbox="${i}" />
              <div class="chart-footer">
                <span class="chart-title">${esc(c.title)}</span>
                <button class="btn-ghost" data-archive-dl="${i}">⬇️</button>
              </div>
            </div>`
            )
            .join("")}
          </div>
        </section>`
      : "";

  // Optional FIA docs section (Dec 2026+)
  const fiaSection =
    rd.has_fia && state.data.fia?.documents?.length
      ? `<section class="card">
          <div class="card-title">📄 FIA Stewards' Documents</div>
          <div class="card-meta">${state.data.fia.documents.length} documents available</div>
          <button class="btn-small" id="btn-jump-fia">Open FIA Tab</button>
        </section>`
      : "";

  return `
    <section class="card">
      <div style="margin-bottom:8px;"><button class="btn-ghost" id="btn-back-archive">← ${esc(rd.season)} Rounds</button></div>
      <div class="card-title">🏁 ${esc(rd.season)} ${esc(rd.race_name)} ${rd.is_sprint ? `<span class="badge badge-sprint">⚡ Sprint</span>` : ""}</div>
      <div class="card-meta">Round ${esc(rd.round)} • ${esc(rd.date)} • ${esc(rd.circuit?.name || "")}</div>
      <div class="sub-tabs">
        <button class="sub-tab-btn ${sub === "race" ? "active" : ""}" data-race-sub="race">Race</button>
        <button class="sub-tab-btn ${sub === "quali" ? "active" : ""}" data-race-sub="quali">Qualifying</button>
        ${hasSprint ? `<button class="sub-tab-btn ${sub === "sprint" ? "active" : ""}" data-race-sub="sprint">Sprint</button>` : ""}
      </div>
      ${bodyHtml}
    </section>
    ${chartsSection}
    ${fiaSection}
  `;
}

function renderResults() {
  if (state.selectedRace) return renderRaceDetail();
  if (!hasCoreSeasonData()) {
    return `<section class="card loading-card"><div class="spinner"></div><p>Loading results…</p></section>`;
  }

  const rollover = resolveRolloverState(state.data);
  const archivedSeasons = state.data.seasons?.seasons || [];
  const seasons = buildAvailableSeasons(rollover.currentSeason, archivedSeasons);

  if (!state.resultsSeason || !seasons.includes(state.resultsSeason)) {
    state.resultsSeason = newestSeasonWithData(rollover.currentSeason, archivedSeasons);
  }

  const isHistorical = state.resultsSeason !== rollover.currentSeason;
  const seasonPills = seasons
    .map(
      (s) =>
        `<button class="pill-btn ${s === state.resultsSeason ? "active" : ""}" data-archive-season="${esc(s)}">${esc(s)}</button>`
    )
    .join("");

  // No completed races yet for this season: never fall back to another season's results
  const hasArchivedForSeason = archivedSeasons.includes(state.resultsSeason);
  if (!hasArchivedForSeason) {
    return `
      <section class="card">
        <div class="card-title">🏁 ${esc(state.resultsSeason)} Results &amp; Archive</div>
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.resultsSeason, rollover, "races")}
      </section>
    `;
  }

  const idx = state.archiveCache[state.resultsSeason];
  if (!idx) {
    loadSeasonIndex(state.resultsSeason).then((loaded) => {
      if (loaded && state.tab === "results") render();
    });
    return `<section class="card"><div class="card-title">🏁 ${isHistorical ? `${esc(state.resultsSeason)} final results` : `Race Archive (${esc(state.resultsSeason)})`}</div><div class="pill-row">${seasonPills}</div><div class="loading-card"><div class="spinner"></div><p>Loading ${esc(state.resultsSeason)} rounds…</p></div></section>`;
  }

  const roundsHtml = (idx.rounds || [])
    .map(
      (r) => `
    <div class="round-row" data-open-round="${esc(state.resultsSeason)}:${esc(r.round)}">
      <div style="min-width:0;">
        <div><strong>R${esc(r.round)} · ${esc(r.race_name)}</strong> ${r.is_sprint ? `<span class="badge badge-sprint">Sprint</span>` : ""}</div>
        <div class="driver-sub">${esc(r.date)} • 🏆 <span class="team-dot" style="background:${teamColor(r.winner_team)};height:10px;width:3px;margin-right:4px;"></span>${esc(r.winner || "—")}${r.pole ? ` • ⏱ ${esc(r.pole)}` : ""}</div>
      </div>
      <span class="driver-sub">›</span>
    </div>`
    )
    .join("");

  return `
    <section class="card">
      <div class="card-title">🏁 ${isHistorical ? `${esc(state.resultsSeason)} final results` : `Race Archive (${esc(state.resultsSeason)})`}</div>
      <div class="card-meta">${isHistorical ? "Final season archive • " : ""}Tap any round for full race, qualifying, sprint &amp; charts</div>
      <div class="pill-row">${seasonPills}</div>
      <div>${roundsHtml || `<div class="card-meta">No rounds found.</div>`}</div>
    </section>
  `;
}

// --- Calendar ---
function renderCalendar() {
  const d = state.data.calendar;
  if (!d || !(d.events || []).length) return `<div class="card">Calendar unavailable.</div>`;
  const nowMs = Date.now();
  const items = d.events
    .map((ev) => {
      const endMs = Date.parse(`${ev.end_date || ev.start_date}T23:59:59Z`);
      const isPast = !Number.isNaN(endMs) && endMs < nowMs;
      let statusBadge = `<span class="badge">Upcoming</span>`;
      if (ev.winner) statusBadge = `<span class="badge badge-winner">🏆 ${esc(ev.winner)}</span>`;
      else if (isPast) statusBadge = `<span class="badge">Completed</span>`;
      else if (ev.tbc) statusBadge = `<span class="badge badge-tbc">TBC</span>`;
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

  return `<section class="card"><div class="card-title">📅 ${esc(d.season)} Formula 1 Calendar</div><div class="card-meta">${d.events.length} rounds</div><div>${items}</div></section>`;
}

// --- Stats & Driver vs Driver H2H ---
async function loadArchivedStats(season) {
  if (state.statsCache[season]) return state.statsCache[season];
  const d = await fetchJsonOptional(`stats/${season}.json`);
  if (d && String(d.season) === String(season)) {
    state.statsCache[season] = d;
    state.statsMissing.delete(season);
    return d;
  }
  state.statsMissing.add(season);
  return null;
}

async function ensureH2HRoundsLoaded(seasonScope) {
  const archivedSeasons = state.data.seasons?.seasons || [];
  const targetSeasons = seasonScope === "all" ? archivedSeasons : [seasonScope];
  const missing = targetSeasons.filter((s) => s && !state.h2hRoundsCache[s]);
  if (!missing.length) return;
  if (state.h2hLoading) return;
  state.h2hLoading = true;
  try {
    for (const s of missing) {
      const idx = await loadSeasonIndex(s);
      const roundsMeta = idx?.rounds || [];
      const loaded = await Promise.all(
        roundsMeta.map(async (rm) => {
          const key = `${s}-${rm.round}`;
          if (state.archiveCache[key]) return state.archiveCache[key];
          const rd = await fetchJsonOptional(`results/${s}/${rm.round}.json`);
          if (rd) state.archiveCache[key] = rd;
          return rd;
        })
      );
      const valid = loaded.filter(Boolean);
      // Only cache when every expected round loaded, so transient failures retry on next open.
      if (roundsMeta.length === 0 || valid.length === roundsMeta.length) {
        state.h2hRoundsCache[s] = valid;
      }
    }
  } finally {
    state.h2hLoading = false;
    if (state.tab === "stats" && state.statsMode === "h2h") render();
  }
}

function getH2HPool(seasonScope) {
  const archivedSeasons = state.data.seasons?.seasons || [];
  const targetSeasons = seasonScope === "all" ? archivedSeasons : [seasonScope];
  const rounds = [];
  for (const s of targetSeasons) {
    if (state.h2hRoundsCache[s]) rounds.push(...state.h2hRoundsCache[s]);
  }
  const driversMap = new Map();
  for (const rd of rounds) {
    for (const r of rd.results || []) {
      if (r.code) driversMap.set(r.code, { code: r.code, name: r.name || r.code, team: r.team || "" });
    }
  }
  const drivers = Array.from(driversMap.values()).sort((x, y) => x.name.localeCompare(y.name));
  return { rounds, drivers, ready: targetSeasons.every((s) => Boolean(state.h2hRoundsCache[s])) };
}

function getCurrentH2HResult() {
  const scope = state.h2hSeason || state.data.seasons?.latest || "2026";
  const { rounds, ready } = getH2HPool(scope);
  if (!ready || !state.h2hDriverA || !state.h2hDriverB) return null;
  return computeDriverH2H(rounds, state.h2hDriverA, state.h2hDriverB);
}

function renderH2HBar(label, valA, valB, colorA, colorB, lowerIsBetter = false, fmtA = null, fmtB = null) {
  const numA = valA == null ? 0 : Number(valA);
  const numB = valB == null ? 0 : Number(valB);
  let pctA = 50;
  let pctB = 50;
  if (valA != null && valB != null && numA + numB > 0) {
    if (lowerIsBetter) {
      // Smaller avg/best is better -> invert share visually
      pctA = Math.round((numB / (numA + numB)) * 100);
      pctB = 100 - pctA;
    } else {
      pctA = Math.round((numA / (numA + numB)) * 100);
      pctB = 100 - pctA;
    }
  }
  const txtA = fmtA != null ? fmtA : valA == null ? "—" : String(valA);
  const txtB = fmtB != null ? fmtB : valB == null ? "—" : String(valB);
  return `
    <div class="h2h-row">
      <div class="h2h-row-top">
        <span class="h2h-val-a">${esc(txtA)}</span>
        <span class="h2h-metric">${esc(label)}</span>
        <span class="h2h-val-b">${esc(txtB)}</span>
      </div>
      <div class="h2h-bar-track">
        <div class="h2h-bar-a" style="width:${pctA}%;background:${colorA};"></div>
        <div class="h2h-bar-b" style="width:${pctB}%;background:${colorB};"></div>
      </div>
    </div>`;
}

function renderDriverH2HSection(allSeasons, archivedSeasons) {
  const scopeOptions = ["all", ...allSeasons];
  if (!state.h2hSeason || !scopeOptions.includes(state.h2hSeason)) {
    state.h2hSeason = allSeasons[0] || "2026";
  }

  const scopePills = scopeOptions
    .map(
      (s) =>
        `<button class="pill-btn ${s === state.h2hSeason ? "active" : ""}" data-h2h-season="${esc(s)}">${s === "all" ? "All 2021+" : esc(s)}</button>`
    )
    .join("");

  // Strictly no fallback to another season if this season has no completed races yet
  if (state.h2hSeason !== "all" && !archivedSeasons.includes(state.h2hSeason)) {
    return `<div class="pill-row">${scopePills}</div><div class="card-meta" style="padding:14px 0;">No races yet in ${esc(state.h2hSeason)}.</div>`;
  }

  const { rounds, drivers, ready } = getH2HPool(state.h2hSeason);
  if (!ready) {
    ensureH2HRoundsLoaded(state.h2hSeason);
    return `<div class="pill-row">${scopePills}</div><div class="loading-card"><div class="spinner"></div><p>Loading ${state.h2hSeason === "all" ? "2021+ archive" : state.h2hSeason} rounds for H2H…</p></div>`;
  }
  if (!rounds.length) {
    return `<div class="pill-row">${scopePills}</div><div class="card-meta" style="padding:14px 0;">No races yet in ${esc(state.h2hSeason)}.</div>`;
  }

  const codes = drivers.map((d) => d.code);
  if (!state.h2hDriverA || !codes.includes(state.h2hDriverA)) {
    state.h2hDriverA = codes.includes("VER") ? "VER" : codes[0] || "";
  }
  if (!state.h2hDriverB || !codes.includes(state.h2hDriverB) || state.h2hDriverB === state.h2hDriverA) {
    state.h2hDriverB =
      codes.includes("NOR") && state.h2hDriverA !== "NOR"
        ? "NOR"
        : codes.find((c) => c !== state.h2hDriverA) || codes[0] || "";
  }

  const optsA = drivers
    .map(
      (d) =>
        `<option value="${esc(d.code)}" ${d.code === state.h2hDriverA ? "selected" : ""}>${esc(d.name)} (${esc(d.code)})</option>`
    )
    .join("");
  const optsB = drivers
    .map(
      (d) =>
        `<option value="${esc(d.code)}" ${d.code === state.h2hDriverB ? "selected" : ""}>${esc(d.name)} (${esc(d.code)})</option>`
    )
    .join("");

  const h2h = computeDriverH2H(rounds, state.h2hDriverA, state.h2hDriverB);
  const colA = teamColor(h2h.a.team);
  const colB = teamColor(h2h.b.team);
  const colBAdj = colA === colB ? "#9CA3AF" : colB;

  const body =
    h2h.sharedRounds === 0
      ? `<div class="card-meta" style="text-align:center;padding:16px 0;">These two drivers did not share any rounds in ${state.h2hSeason === "all" ? "2021+" : esc(state.h2hSeason)}.</div>`
      : `
        <div class="h2h-header">
          <div class="h2h-drv-box" style="border-top:3px solid ${colA};">
            <strong>${esc(h2h.a.name)}</strong>
            <span class="driver-sub">${esc(h2h.a.team)}</span>
          </div>
          <div class="h2h-vs">VS<br /><span style="font-weight:500;">${h2h.sharedRounds} rds</span></div>
          <div class="h2h-drv-box" style="border-top:3px solid ${colBAdj};">
            <strong>${esc(h2h.b.name)}</strong>
            <span class="driver-sub">${esc(h2h.b.team)}</span>
          </div>
        </div>
        ${renderH2HBar("Qualifying H2H", h2h.quali.a, h2h.quali.b, colA, colBAdj)}
        ${renderH2HBar("Race H2H (both finished)", h2h.race.a, h2h.race.b, colA, colBAdj)}
        ${h2h.sprint.total > 0 ? renderH2HBar("Sprint H2H", h2h.sprint.a, h2h.sprint.b, colA, colBAdj) : ""}
        ${renderH2HBar("Points (shared rounds)", h2h.a.points, h2h.b.points, colA, colBAdj, false, fmtPts(h2h.a.points), fmtPts(h2h.b.points))}
        ${renderH2HBar("Wins", h2h.a.wins, h2h.b.wins, colA, colBAdj)}
        ${renderH2HBar("Poles", h2h.a.poles, h2h.b.poles, colA, colBAdj)}
        ${renderH2HBar("Podiums", h2h.a.podiums, h2h.b.podiums, colA, colBAdj)}
        ${renderH2HBar(
          "DNFs (lower better)",
          h2h.a.dnfs,
          h2h.b.dnfs,
          colA,
          colBAdj,
          true,
          h2h.a.classifiedRetirements ? `${h2h.a.dnfs} (${h2h.a.classifiedRetirements} cl)` : String(h2h.a.dnfs),
          h2h.b.classifiedRetirements ? `${h2h.b.dnfs} (${h2h.b.classifiedRetirements} cl)` : String(h2h.b.dnfs)
        )}
        ${renderH2HBar("Avg Grid", h2h.a.avgGrid, h2h.b.avgGrid, colA, colBAdj, true)}
        ${renderH2HBar("Avg Finish", h2h.a.avgFinish, h2h.b.avgFinish, colA, colBAdj, true)}
        ${renderH2HBar("Best Finish", h2h.a.bestFinish, h2h.b.bestFinish, colA, colBAdj, true, h2h.a.bestFinish ? `P${h2h.a.bestFinish}` : "—", h2h.b.bestFinish ? `P${h2h.b.bestFinish}` : "—")}
      `;

  return `
    <div class="pill-row">${scopePills}</div>
    <div class="h2h-controls">
      <select id="h2h-driver-a" aria-label="Driver A">${optsA}</select>
      <select id="h2h-driver-b" aria-label="Driver B">${optsB}</select>
    </div>
    ${body}
  `;
}

function renderStats() {
  if (!hasCoreSeasonData()) {
    return `<section class="card loading-card"><div class="spinner"></div><p>Loading stats…</p></section>`;
  }
  const rollover = resolveRolloverState(state.data);
  const archivedSeasons = state.data.statsSeasons?.seasons || state.data.seasons?.seasons || [];
  const statsSeasonsWithData = Array.from(
    new Set([
      ...archivedSeasons,
      ...(state.data.season_stats?.drivers?.length && state.data.season_stats?.season
        ? [String(state.data.season_stats.season)]
        : []),
    ])
  );
  const seasons = buildAvailableSeasons(rollover.currentSeason, archivedSeasons);
  if (!state.statsSeason || !seasons.includes(state.statsSeason)) {
    state.statsSeason = newestSeasonWithData(rollover.currentSeason, statsSeasonsWithData);
  }

  const modeTabs = `
    <div class="sub-tabs">
      <button class="sub-tab-btn ${state.statsMode === "season" ? "active" : ""}" data-stats-mode="season">📊 Season Stats</button>
      <button class="sub-tab-btn ${state.statsMode === "h2h" ? "active" : ""}" data-stats-mode="h2h">⚔️ Driver H2H</button>
    </div>`;

  if (state.statsMode === "h2h") {
    const resArchivedSeasons = state.data.seasons?.seasons || archivedSeasons;
    return `
      <section class="card">
        <div class="card-title">⚔️ Driver vs Driver H2H</div>
        <div class="card-meta">Counts only rounds where both drivers took part</div>
        ${modeTabs}
        ${renderDriverH2HSection(seasons, resArchivedSeasons)}
      </section>`;
  }

  const seasonPills = seasons
    .map(
      (s) =>
        `<button class="pill-btn ${s === state.statsSeason ? "active" : ""}" data-stats-season="${esc(s)}">${esc(s)}</button>`
    )
    .join("");

  const isHistoricalStats = state.statsSeason !== rollover.currentSeason;
  const statsTitle = isHistoricalStats
    ? `📊 ${esc(state.statsSeason)} final stats`
    : `📊 ${esc(state.statsSeason)} Season Stats`;
  // Strictly match requested season — NEVER fall back to another season's stats
  const d = selectSeasonData(state.statsSeason, state.data.season_stats, state.statsCache);
  const hasArchivedStats = archivedSeasons.includes(state.statsSeason);
  if (!d) {
    if (hasArchivedStats && !state.statsMissing.has(state.statsSeason)) {
      loadArchivedStats(state.statsSeason).then(() => {
        if (state.tab === "stats") render();
      });
      return `<section class="card"><div class="card-title">${statsTitle}</div>${modeTabs}<div class="pill-row">${seasonPills}</div><div class="loading-card"><div class="spinner"></div><p>Loading ${esc(state.statsSeason)} stats…</p></div></section>`;
    }
    return `
      <section class="card">
        <div class="card-title">${statsTitle}</div>
        ${modeTabs}
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.statsSeason, rollover, "races")}
      </section>`;
  }
  if (!d.rounds_completed && !(d.drivers || []).length) {
    return `
      <section class="card">
        <div class="card-title">${statsTitle}</div>
        ${modeTabs}
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.statsSeason, rollover, "races")}
      </section>`;
  }
  const isDrivers = state.statsView === "drivers";
  const { col, dir } = state.statsSort;
  const mult = dir === "asc" ? 1 : -1;
  const list = [...(isDrivers ? d.drivers || [] : d.teams || [])].sort(
    (a, b) => (Number(a[col] ?? 999) - Number(b[col] ?? 999)) * mult
  );
  const fmtDnfCell = (r) =>
    r.classified_retirements
      ? `${esc(r.dnfs)} <span class="badge badge-clret">${esc(r.classified_retirements)} cl</span>`
      : esc(r.dnfs);
  const rows = list
    .map((r) =>
      isDrivers
        ? `<tr class="${isFavRow(r.code, r.team) ? "fav-row" : ""}"><td><div class="driver-cell"><span class="driver-name"><span class="team-dot" style="background:${teamColor(r.team)}"></span>${esc(r.name)}</span><span class="driver-sub">${esc(r.team)}</span></div></td><td class="num"><strong>${fmtPts(r.points)}</strong></td><td class="num">${esc(r.wins)}</td><td class="num">${esc(r.poles)}</td><td class="num">${esc(r.podiums)}</td><td class="num">${fmtDnfCell(r)}</td><td class="num">${r.avg_grid ?? "—"}</td><td class="num">${r.avg_finish ?? "—"}</td><td class="num">${r.best_finish ? `P${r.best_finish}` : "—"}</td></tr>`
        : `<tr class="${isFavRow("", r.name) ? "fav-row" : ""}"><td><span class="team-dot" style="background:${teamColor(r.name)}"></span><strong>${esc(r.name)}</strong></td><td class="num"><strong>${fmtPts(r.points)}</strong></td><td class="num">${esc(r.wins)}</td><td class="num">${esc(r.podiums)}</td><td class="num">${esc(r.poles)}</td><td class="num">${fmtDnfCell(r)}</td><td class="num">${r.avg_finish ?? "—"}</td></tr>`
    )
    .join("");

  const theadHtml = isDrivers
    ? `<tr><th>Driver</th><th class="num sortable" data-sort="points">Pts</th><th class="num sortable" data-sort="wins">W</th><th class="num sortable" data-sort="poles">Pol</th><th class="num sortable" data-sort="podiums">Pod</th><th class="num sortable" data-sort="dnfs">DNF</th><th class="num sortable" data-sort="avg_grid">Avg G</th><th class="num sortable" data-sort="avg_finish">Avg F</th><th class="num sortable" data-sort="best_finish">Best</th></tr>`
    : `<tr><th>Constructor</th><th class="num sortable" data-sort="points">Pts</th><th class="num sortable" data-sort="wins">W</th><th class="num sortable" data-sort="podiums">Pod</th><th class="num sortable" data-sort="poles">Pol</th><th class="num sortable" data-sort="dnfs">DNF</th><th class="num sortable" data-sort="avg_finish">Avg F</th></tr>`;

  return `
    <section class="card">
      <div class="card-title">${isHistoricalStats ? `📊 ${esc(d.season)} final stats` : `📊 ${esc(d.season)} Season Stats`}</div>
      <div class="card-meta">${isHistoricalStats ? "Final • " : ""}${esc(d.rounds_completed)} rounds • DNF includes classified retirements (cl) • Tap headers to sort</div>
      ${modeTabs}
      <div class="pill-row">${seasonPills}</div>
      <div class="sub-tabs">
        <button class="sub-tab-btn ${isDrivers ? "active" : ""}" data-stats-view="drivers">Drivers</button>
        <button class="sub-tab-btn ${!isDrivers ? "active" : ""}" data-stats-view="teams">Teams</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>${theadHtml}</thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </section>
  `;
}

// --- FIA Tab with Collapsible Summary Cards, Session Grouping, Filters & Season Switcher ---
function inferFiaSeason(fiaData) {
  if (!fiaData) return "";
  if (fiaData.season && /^\d{4}$/.test(String(fiaData.season))) return String(fiaData.season);
  const m = String(fiaData.grand_prix || "").match(/\b(20\d{2})\b/);
  if (m) return m[1];
  const firstUrl = String(fiaData.documents?.[0]?.pdf_url || "");
  const mUrl = firstUrl.match(/\/(20\d{2})_/);
  return mUrl ? mUrl[1] : "";
}

function renderFia() {
  if (!hasCoreSeasonData()) {
    return `<section class="card loading-card"><div class="spinner"></div><p>Loading FIA documents…</p></section>`;
  }
  const rollover = resolveRolloverState(state.data);
  const d = state.data.fia;
  const fiaDataSeason = inferFiaSeason(d);
  const fiaSeasonsWithData = fiaDataSeason && (d?.documents || []).length ? [fiaDataSeason] : [];
  const fiaSeasons = buildAvailableSeasons(
    rollover.currentSeason,
    fiaDataSeason ? [fiaDataSeason, "2026"] : ["2026"],
    2026
  );
  if (!state.fiaSeason || !fiaSeasons.includes(state.fiaSeason)) {
    state.fiaSeason = newestSeasonWithData(rollover.currentSeason, fiaSeasonsWithData);
  }
  const isHistoricalFia = state.fiaSeason !== rollover.currentSeason;
  const seasonPills = fiaSeasons
    .map(
      (s) =>
        `<button class="pill-btn ${s === state.fiaSeason ? "active" : ""}" data-fia-season="${esc(s)}">${esc(s)}</button>`
    )
    .join("");

  // Strict per-season isolation: never show another season's FIA documents
  if (!d || fiaDataSeason !== state.fiaSeason || !(d.documents || []).length) {
    return `
      <section class="card">
        <div class="card-title">📄 ${esc(state.fiaSeason)} FIA Documents</div>
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.fiaSeason, rollover, "FIA documents")}
      </section>`;
  }
  const allDocs = d.documents;

  const filters = [
    ["all", "All"],
    ["penalties", "Penalties"],
    ["summons", "Summons"],
    ["classifications", "Classifications"],
    ["notes", "Notes"],
  ];
  const filterPills = filters
    .map(
      ([k, lbl]) =>
        `<button class="pill-btn ${state.fiaFilter === k ? "active" : ""}" data-fia-filter="${k}">${lbl}</button>`
    )
    .join("");

  const visible = allDocs.filter((doc) => {
    if (state.fiaFilter === "all") return true;
    return String(doc.category || "").toLowerCase() === state.fiaFilter;
  });

  // Group by session, newest first
  const grouped = new Map();
  for (const doc of visible) {
    const sess = doc.session || "Weekend";
    if (!grouped.has(sess)) grouped.set(sess, []);
    grouped.get(sess).push(doc);
  }
  const orderedSessions = Array.from(grouped.keys()).sort((a, b) => {
    const ia = FIA_SESSION_ORDER.indexOf(a);
    const ib = FIA_SESSION_ORDER.indexOf(b);
    return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
  });

  const sectionsHtml = orderedSessions
    .map((sess) => {
      const cards = grouped
        .get(sess)
        .map((doc) => {
          const key = doc.pdf_url || `${doc.doc_number}-${doc.title}`;
          const expanded = state.expandedFia.has(key);
          const f = doc.fields || {};
          // Decisions with several rulings (e.g. Right of Review): one row per ruling, exported verbatim.
          const rulingRows = Array.isArray(f.rulings)
            ? f.rulings.map((r) => {
                const m = /^(Ruling \d+):\s*(.*)$/.exec(String(r));
                return m ? [m[1], m[2]] : ["Ruling", String(r)];
              })
            : [];
          const kvEntries = [
            ["Subject", f.subject],
            ["Petitioner", f.petitioner],
            ["Opposing party", f.opponent],
            ["Driver", f.subject ? "" : f.driver],
            ["Car", f.car],
            ["Team", f.team],
            ["Session", f.session],
            ["Fact", f.fact],
            ["Infringement", f.infringement],
            ...rulingRows,
            ["Decision", rulingRows.length ? "" : f.decision],
            ["Penalty pts", f.penalty_points],
          ].filter(([, v]) => Boolean(v));

          const kvHtml = kvEntries.length
            ? `<table class="fia-kv"><tbody>${kvEntries.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("")}</tbody></table>`
            : "";
          const wimHtml = doc.what_it_means
            ? `<div class="wim-box">💡 <strong>What it means:</strong> ${esc(doc.what_it_means)}</div>`
            : "";
          const drvTable =
            doc.driver_rows && doc.driver_rows.length
              ? `<div class="table-wrap" style="margin-top:8px;"><table><thead><tr><th>Car</th><th>Driver</th><th>Lap</th><th>Turn</th><th>Time</th></tr></thead><tbody>${doc.driver_rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`
              : "";

          const catBadgeCls =
            doc.category === "penalties"
              ? "badge-penalties"
              : doc.category === "summons"
                ? "badge-summons"
                : "";

          return `
            <div class="fia-card">
              <div class="fia-card-head" data-toggle-fia="${esc(key)}">
                <div style="min-width:0;">
                  <div><span class="badge ${catBadgeCls}">${esc(doc.category || "FIA")}</span> ${doc.doc_number ? `<span class="driver-sub">Doc ${esc(doc.doc_number)} • ${esc(doc.published || "")}</span>` : ""}</div>
                  <div class="driver-name" style="margin-top:4px;white-space:normal;">${esc(doc.title)}</div>
                  <div class="driver-sub" style="margin-top:2px;white-space:normal;">${esc(doc.one_line_decision || "")}</div>
                </div>
                <span class="driver-sub" style="font-size:16px;">${expanded ? "▾" : "▸"}</span>
              </div>
              ${
                expanded
                  ? `<div class="fia-card-body">
                      ${kvHtml}
                      ${wimHtml}
                      ${drvTable}
                      <div style="margin-top:10px;"><button class="btn-ghost" data-dl-fia-url="${esc(doc.pdf_url)}" data-dl-fia-doc="${esc(doc.doc_number || "doc")}">⬇️ Download PDF</button></div>
                    </div>`
                  : ""
              }
            </div>`;
        })
        .join("");

      return `<div style="margin-top:10px;"><div class="card-meta" style="font-weight:700;text-transform:uppercase;">${esc(sess)}</div>${cards}</div>`;
    })
    .join("");

  return `
    <section class="card">
      <div class="card-title">📄 ${isHistoricalFia ? `${esc(state.fiaSeason)} final FIA documents — ${esc(d.grand_prix)}` : `FIA Documents — ${esc(d.grand_prix)}`}</div>
      <div class="card-meta">Tap any card to read the full stewards' summary</div>
      <div class="pill-row">${seasonPills}</div>
      <div class="pill-row">${filterPills}</div>
      ${sectionsHtml || `<div class="card-meta">No documents match this filter.</div>`}
    </section>
  `;
}

// --- Charts with Strict Per-Season Switcher (2023+) ---
async function loadChartsForSeason(season) {
  if (state.chartsSeasonCache[season]) return state.chartsSeasonCache[season];
  const d = await fetchJsonOptional(`charts/${season}/index.json`);
  if (d && String(d.season) === String(season) && Array.isArray(d.charts)) {
    state.chartsSeasonCache[season] = d.charts;
    state.chartsMissing.delete(season);
    return d.charts;
  }
  state.chartsMissing.add(season);
  return [];
}

function getActiveChartsList() {
  const rollover = resolveRolloverState(state.data);
  const sel = state.chartsSeason || rollover.currentSeason;
  return state.chartsSeasonCache[sel] || [];
}

function renderCharts() {
  if (!hasCoreSeasonData()) {
    return `<section class="card loading-card"><div class="spinner"></div><p>Loading charts…</p></section>`;
  }
  const rollover = resolveRolloverState(state.data);
  const archivedChartSeasons =
    state.data.chartsSeasons?.seasons || state.data.seasons?.seasons || [];
  const chartSeasons = buildAvailableSeasons(rollover.currentSeason, archivedChartSeasons, 2023);
  if (!state.chartsSeason || !chartSeasons.includes(state.chartsSeason)) {
    state.chartsSeason = newestSeasonWithData(rollover.currentSeason, archivedChartSeasons);
  }
  const isHistoricalCharts = state.chartsSeason !== rollover.currentSeason;
  const seasonPills = chartSeasons
    .map(
      (s) =>
        `<button class="pill-btn ${s === state.chartsSeason ? "active" : ""}" data-charts-season="${esc(s)}">${esc(s)}</button>`
    )
    .join("");

  const hasSeasonCharts = archivedChartSeasons.includes(state.chartsSeason);
  if (!hasSeasonCharts) {
    return `
      <section class="card">
        <div class="card-title">📈 ${esc(state.chartsSeason)} Season &amp; Race Charts</div>
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.chartsSeason, rollover, "charts")}
      </section>`;
  }

  if (!state.chartsSeasonCache[state.chartsSeason] && !state.chartsMissing.has(state.chartsSeason)) {
    loadChartsForSeason(state.chartsSeason).then(() => {
      if (state.tab === "charts") render();
    });
    return `<section class="card"><div class="card-title">📈 ${isHistoricalCharts ? `${esc(state.chartsSeason)} final charts` : `${esc(state.chartsSeason)} Season &amp; Race Charts`}</div><div class="pill-row">${seasonPills}</div><div class="loading-card"><div class="spinner"></div><p>Loading ${esc(state.chartsSeason)} charts…</p></div></section>`;
  }

  const charts = getActiveChartsList();
  if (!charts.length) {
    return `
      <section class="card">
        <div class="card-title">📈 ${esc(state.chartsSeason)} Season &amp; Race Charts</div>
        <div class="pill-row">${seasonPills}</div>
        ${renderEmptySeasonNotice(state.chartsSeason, rollover, "charts")}
      </section>`;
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

  return `<section class="card"><div class="card-title">📈 ${isHistoricalCharts ? `${esc(state.chartsSeason)} final charts` : `Season &amp; Race Charts (${esc(state.chartsSeason)})`}</div><div class="card-meta">Tap any chart to view fullscreen • Use bottom bar to download or share to story</div><div class="pill-row">${seasonPills}</div><div class="charts-grid">${cards}</div></section>`;
}

// --- Live ---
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

  return `<section class="card"><div class="card-title">🏁 ${esc(lv.gp_name || "Race Weekend")} — ${esc(lv.session_label || "Session")} ${badge}</div><div class="card-meta">Auto-refreshes every 30 seconds</div>${timeRow}${lapRow}</section>`;
}

// --- Settings ---
function renderSettings() {
  const drivers = state.data.standings?.drivers || [];
  const teams = state.data.standings?.constructors || [];
  const deviceTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const tzOptions = [
    ["device", formatTimeZoneLabel(deviceTz)],
    ["Africa/Dar_es_Salaam", "East Africa Time (EAT)"],
    ["UTC", "UTC"],
    ["Europe/London", "London (GMT/BST)"],
    ["Europe/Berlin", "Central Europe (CET/CEST)"],
    ["America/New_York", "New York (EST/EDT)"],
    ["Asia/Tokyo", "Tokyo (JST)"],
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
          <div class="driver-sub">${state.alertsEnabled ? `Alerts: on (${esc(state.settings.favDriver || "any")})` : "Alerts: off (stores preference for future alerts)"}</div>
        </div>
        <button id="btn-toggle-alerts" class="${state.alertsEnabled ? "btn-ghost" : "btn-small"}">${state.alertsEnabled ? "Turn Off" : "Enable"}</button>
      </div>
    </section>
  `;
}

// --- Timers & Alerts ---
function startCountdownTick() {
  if (state.countdownTimer) clearInterval(state.countdownTimer);
  const box = document.querySelector(".countdown-box");
  if (!box) return;
  const targetMs = Date.parse(box.dataset.target || "");
  if (Number.isNaN(targetMs)) return;
  const update = () => {
    const diff = Math.max(0, Math.floor((targetMs - Date.now()) / 1000));
    for (const [id, v] of [
      ["cd-d", Math.floor(diff / 86400)],
      ["cd-h", Math.floor((diff % 86400) / 3600)],
      ["cd-m", Math.floor((diff % 3600) / 60)],
      ["cd-s", diff % 60],
    ]) {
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
        // ignore
      }
    }, 30_000);
  }
}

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
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": tg.initData },
        body: JSON.stringify({ enabled, favourite_driver: state.settings.favDriver || null }),
      });
      const json = await res.json();
      if (res.ok && json.ok) {
        state.alertsEnabled = Boolean(json.enabled);
        hapticSuccess();
        showToast(state.alertsEnabled ? "Alerts: on" : "Alerts: off");
        render();
      } else showToast(json.error || "Could not update alerts.");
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

// --- Navigation & Render ---
function setTab(tabName, opts = {}) {
  const fromUser = opts.fromUser !== false;
  if (!VALID_TABS.has(tabName)) tabName = "standings";
  if (fromUser) state.userPickedTab = true;
  if (state.tab !== tabName) hapticSelect();
  state.tab = tabName;
  if (tabName !== "results") {
    state.selectedRace = null;
    state.selectedRaceData = null;
  }
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  updateBackButton();
  manageLivePolling();
  render();
  // After render(): it may have just shown or hidden the Live button
  scrollActiveTabIntoView();
  window.scrollTo({ top: 0 });
}

function render() {
  const root = document.getElementById("tab-root");
  if (!root) return;

  const liveBtn = document.getElementById("tab-live-btn");
  if (liveBtn) {
    const wasHidden = liveBtn.classList.contains("hidden");
    const hide = !(state.data.live?.weekend_active || state.tab === "live");
    liveBtn.classList.toggle("hidden", hide);
    if (wasHidden && !hide) scrollActiveTabIntoView();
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
  syncChromeHeight();
  requestAnimationFrame(updateTabScrollHint);

  // Bind interactive controls
  root.querySelectorAll("[data-standings-view]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.standingsView = b.dataset.standingsView;
      render();
    })
  );
  root.querySelectorAll("[data-standings-season]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.standingsSeason = b.dataset.standingsSeason;
      render();
    })
  );
  root.querySelectorAll("[data-archive-season]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.resultsSeason = b.dataset.archiveSeason;
      render();
    })
  );
  root.querySelectorAll("[data-open-round]").forEach((row) =>
    row.addEventListener("click", () => {
      hapticSelect();
      const [s, r] = row.dataset.openRound.split(":");
      openRaceDetail(s, r);
    })
  );
  document.getElementById("btn-back-archive")?.addEventListener("click", () => {
    hapticSelect();
    state.selectedRace = null;
    state.selectedRaceData = null;
    updateBackButton();
    render();
  });
  root.querySelectorAll("[data-race-sub]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.raceSubTab = b.dataset.raceSub;
      render();
    })
  );
  document.getElementById("btn-jump-fia")?.addEventListener("click", () => setTab("fia"));
  root.querySelectorAll("[data-archive-lightbox]").forEach((img) =>
    img.addEventListener("click", () => {
      const c = state.selectedRaceData?.charts?.[Number(img.dataset.archiveLightbox)];
      if (!c) return;
      document.getElementById("lightbox-img").src = `./${c.file}`;
      document.getElementById("lightbox-caption").textContent = c.title;
      document.getElementById("lightbox").classList.remove("hidden");
    })
  );
  root.querySelectorAll("[data-archive-dl]").forEach((b) =>
    b.addEventListener("click", () => {
      const c = state.selectedRaceData?.charts?.[Number(b.dataset.archiveDl)];
      if (c) downloadResource(`./${c.file}`, `${c.id}.png`);
    })
  );
  root.querySelectorAll("[data-stats-mode]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.statsMode = b.dataset.statsMode;
      render();
    })
  );
  root.querySelectorAll("[data-stats-season]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.statsSeason = b.dataset.statsSeason;
      render();
    })
  );
  root.querySelectorAll("[data-h2h-season]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.h2hSeason = b.dataset.h2hSeason;
      render();
    })
  );
  document.getElementById("h2h-driver-a")?.addEventListener("change", (e) => {
    hapticSelect();
    state.h2hDriverA = e.target.value;
    render();
  });
  document.getElementById("h2h-driver-b")?.addEventListener("change", (e) => {
    hapticSelect();
    state.h2hDriverB = e.target.value;
    render();
  });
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
  root.querySelectorAll("[data-fia-season]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.fiaSeason = b.dataset.fiaSeason;
      render();
    })
  );
  root.querySelectorAll("[data-fia-filter]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.fiaFilter = b.dataset.fiaFilter;
      render();
    })
  );
  root.querySelectorAll("[data-toggle-fia]").forEach((el) =>
    el.addEventListener("click", () => {
      hapticSelect();
      const k = el.dataset.toggleFia;
      if (state.expandedFia.has(k)) state.expandedFia.delete(k);
      else state.expandedFia.add(k);
      render();
    })
  );
  root.querySelectorAll("[data-dl-fia-url]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      downloadResource(b.dataset.dlFiaUrl, `FIA_Doc_${b.dataset.dlFiaDoc}.pdf`);
    })
  );
  root.querySelectorAll("[data-charts-season]").forEach((b) =>
    b.addEventListener("click", () => {
      hapticSelect();
      state.chartsSeason = b.dataset.chartsSeason;
      state.selectedChartIdx = 0;
      render();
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
      const c = getActiveChartsList()[Number(img.dataset.openLightbox)];
      if (!c) return;
      document.getElementById("lightbox-img").src = `./${c.file}`;
      document.getElementById("lightbox-caption").textContent = c.title;
      document.getElementById("lightbox").classList.remove("hidden");
    })
  );
  root.querySelectorAll("[data-dl-chart]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const c = getActiveChartsList()[Number(b.dataset.dlChart)];
      if (c) downloadResource(`./${c.file}`, `${c.id}.png`);
    })
  );
  root.querySelectorAll("[data-story-chart]").forEach((b) =>
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const c = getActiveChartsList()[Number(b.dataset.storyChart)];
      if (c) shareChartToStory(c);
    })
  );

  const saveSettings = () => {
    cloudSet(SETTINGS_KEY, JSON.stringify(state.settings));
    applyThemeHeaderAndBottomBar();
    hapticSuccess();
    showToast("Settings saved");
  };
  document.getElementById("set-driver")?.addEventListener("change", (e) => {
    state.settings.favDriver = e.target.value;
    saveSettings();
    if (state.alertsEnabled && tg?.initData) {
      fetch(`${WORKER_API_BASE}/api/alerts`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Telegram-Init-Data": tg.initData },
        body: JSON.stringify({ enabled: true, favourite_driver: state.settings.favDriver || null }),
      }).catch(() => {});
    }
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

// --- Data loading & Manifest-driven sync ---
const CORE_DATA_FILES = [
  ["standings", "standings.json"],
  ["next", "next.json"],
  ["last_race", "last_race.json"],
  ["calendar", "calendar.json"],
  ["season_stats", "season_stats.json"],
  ["fia", "fia.json"],
  ["charts", "charts/index.json"],
  ["chartsSeasons", "charts/seasons.json"],
  ["live", "live.json"],
  ["seasons", "results/seasons.json"],
  ["standingsSeasons", "standings/seasons.json"],
  ["statsSeasons", "stats/seasons.json"],
];

async function fetchJsonOptional(path, versionHint = null) {
  try {
    const bust = versionHint ? `v=${encodeURIComponent(versionHint)}` : `t=${Date.now()}`;
    const res = await fetch(`./data/${path}?${bust}`, { cache: "no-store" });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

function invalidateChangedArchiveCaches(prevVersions, manifestFiles) {
  for (const [filePath, remoteVer] of Object.entries(manifestFiles || {})) {
    if (prevVersions[filePath] === remoteVer) continue;
    const mSt = filePath.match(/^standings\/(\d{4})\.json$/);
    if (mSt) {
      delete state.standingsCache[mSt[1]];
      state.standingsMissing.delete(mSt[1]);
    }
    const mStat = filePath.match(/^stats\/(\d{4})\.json$/);
    if (mStat) {
      delete state.statsCache[mStat[1]];
      state.statsMissing.delete(mStat[1]);
    }
    const mIdx = filePath.match(/^results\/(\d{4})\/index\.json$/);
    if (mIdx) {
      delete state.archiveCache[mIdx[1]];
      delete state.h2hRoundsCache[mIdx[1]];
      delete state.chartsSeasonCache[mIdx[1]];
    }
    const mRd = filePath.match(/^results\/(\d{4})\/(\d+)\.json$/);
    if (mRd) {
      delete state.archiveCache[`${mRd[1]}-${mRd[2]}`];
      delete state.h2hRoundsCache[mRd[1]];
    }
    const mCh = filePath.match(/^charts\/(\d{4})\/index\.json$/);
    if (mCh) {
      delete state.chartsSeasonCache[mCh[1]];
      state.chartsMissing.delete(mCh[1]);
    }
  }
}

async function refreshAllData(isManual = false) {
  if (isManual) hapticImpact("light");

  // Always fetch manifest.json with cache-busting (?t=now)
  let manifest = null;
  try {
    const res = await fetch(`./data/manifest.json?t=${Date.now()}`, { cache: "no-store" });
    if (res.ok) manifest = await res.json();
  } catch {
    // offline: keep cached data
  }

  const manifestFiles = manifest?.files || {};
  const loadedMap = Object.fromEntries(
    CORE_DATA_FILES.map(([key, filePath]) => [filePath, Boolean(state.data[key])])
  );
  const pathsToFetch = manifest
    ? diffManifestVersions(
        state.versions,
        manifestFiles,
        CORE_DATA_FILES.map(([, p]) => p),
        loadedMap
      )
    : CORE_DATA_FILES.map(([, p]) => p);

  if (manifest) {
    invalidateChangedArchiveCaches(state.versions, manifestFiles);
    if (manifest.updated_at) state.manifestUpdatedAt = manifest.updated_at;
  }

  let updatedAny = false;
  if (pathsToFetch.length > 0) {
    const pairsToFetch = CORE_DATA_FILES.filter(([, p]) => pathsToFetch.includes(p));
    const results = await Promise.all(
      pairsToFetch.map(([, p]) => fetchJsonOptional(p, manifestFiles[p] || null))
    );
    const freshEntries = {};
    pairsToFetch.forEach(([key, p], idx) => {
      const val = results[idx];
      if (val) {
        freshEntries[key] = val;
        state.versions[p] = manifestFiles[p] || val.version || "";
        updatedAny = true;
      }
    });
    if (updatedAny) {
      state.data = { ...state.data, ...freshEntries };
    }
  }

  if (manifest) {
    for (const [filePath, ver] of Object.entries(manifestFiles)) {
      if (!CORE_DATA_FILES.some(([, p]) => p === filePath)) {
        state.versions[filePath] = ver;
      }
    }
  }

  if (updatedAny || manifest) {
    deviceSet(
      CACHE_KEY,
      JSON.stringify({
        data: state.data,
        versions: state.versions,
        manifestUpdatedAt: state.manifestUpdatedAt,
      })
    );
    formatAgeLabel();
    if (updatedAny) {
      if (!state.userPickedTab && !state.hasExplicitStartTab) {
        const desired = defaultTabForState(state.data);
        if (desired !== state.tab) {
          setTab(desired, { fromUser: false });
          return;
        }
      }
      render();
    }
    if (isManual) {
      hapticSuccess();
      showToast(updatedAny ? "Data refreshed" : "Already up to date");
    }
  } else if (isManual) {
    showToast("Offline — showing cached data");
  }
}

async function loadInitialAlertsStatus() {
  if (!tg?.initData) return;
  try {
    const res = await fetch(`${WORKER_API_BASE}/api/alerts`, {
      headers: { "X-Telegram-Init-Data": tg.initData },
    });
    const json = await res.json();
    if (res.ok && json.ok) state.alertsEnabled = Boolean(json.enabled);
  } catch {
    // ignore
  }
}

function applyStartParam() {
  const sp =
    tg?.initDataUnsafe?.start_param || new URLSearchParams(location.search).get("startapp") || "";
  const mRace = sp.match(/^race-(\d{4})-(\d{1,2})$/i);
  if (mRace) {
    state.hasExplicitStartTab = true;
    state.tab = "results";
    state.resultsSeason = mRace[1];
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const active = btn.dataset.tab === "results";
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    scrollActiveTabIntoView();
    openRaceDetail(mRace[1], Number(mRace[2]));
    return;
  }
  const mH2h = sp.match(/^h2h-([A-Z0-9]{2,4})-([A-Z0-9]{2,4})-(\d{4}|all)$/i);
  if (mH2h) {
    state.hasExplicitStartTab = true;
    state.statsMode = "h2h";
    state.h2hDriverA = mH2h[1].toUpperCase();
    state.h2hDriverB = mH2h[2].toUpperCase();
    state.h2hSeason = mH2h[3].toLowerCase();
    setTab("stats", { fromUser: false });
    return;
  }
  if (sp && VALID_TABS.has(sp.toLowerCase())) {
    state.hasExplicitStartTab = true;
    setTab(sp.toLowerCase(), { fromUser: false });
    return;
  }
  setTab(defaultTabForState(state.data), { fromUser: false });
}

// --- Static chrome listeners ---
document.getElementById("tab-bar")?.addEventListener("scroll", updateTabScrollHint, { passive: true });
window.addEventListener("resize", updateTabScrollHint);
document.querySelectorAll(".tab-btn").forEach((btn) =>
  btn.addEventListener("click", () => setTab(btn.dataset.tab))
);
document.getElementById("btn-refresh")?.addEventListener("click", () => refreshAllData(true));
document.getElementById("btn-settings")?.addEventListener("click", () => setTab("settings"));
document.getElementById("btn-fullscreen")?.addEventListener("click", () => {
  if (!tg?.isVersionAtLeast?.("8.0")) return;
  hapticImpact("light");
  if (tg.isFullscreen) {
    deviceSet(FULLSCREEN_PREF_KEY, "0");
    tg.exitFullscreen?.();
  } else {
    deviceSet(FULLSCREEN_PREF_KEY, "1");
    tg.requestFullscreen?.();
  }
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
  await initTelegramSdk();

  const savedSettings = await cloudGet(SETTINGS_KEY);
  if (savedSettings) {
    try {
      state.settings = { ...state.settings, ...JSON.parse(savedSettings) };
      applyThemeHeaderAndBottomBar();
    } catch {
      // ignore
    }
  }

  const cachedRaw = await deviceGet(CACHE_KEY);
  if (cachedRaw) {
    try {
      const parsed = JSON.parse(cachedRaw);
      if (parsed && typeof parsed === "object" && parsed.data) {
        state.data = parsed.data || {};
        state.versions = parsed.versions || {};
        state.manifestUpdatedAt = parsed.manifestUpdatedAt || null;
      } else if (parsed && typeof parsed === "object") {
        // Legacy cache format (before manifest versions) — use until fresh manifest arrives
        state.data = parsed;
      }
      formatAgeLabel();
    } catch {
      // ignore
    }
  }

  applyStartParam();
  await Promise.all([refreshAllData(false), loadInitialAlertsStatus(), maybePromptHomeScreen()]);

  // Poll manifest.json every 60s while Mini App is open & refresh "Updated X min ago" every 30s
  state.manifestPollTimer = setInterval(() => {
    if (!document.hidden) refreshAllData(false);
  }, 60_000);
  state.ageLabelTimer = setInterval(formatAgeLabel, 30_000);
}

init();
