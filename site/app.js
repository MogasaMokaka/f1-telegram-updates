const tg = window.Telegram?.WebApp;
if (tg) {
  tg.ready();
  tg.expand();
}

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

const state = {
  tab: "standings",
  standingsView: "drivers",
  resultsView: "race",
  statsView: "drivers",
  statsSort: { col: "wins", dir: "desc" },
  data: {},
  countdownTimer: null,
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

function localTimeZoneName() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Local";
  } catch {
    return "Local";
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
      hour12: false,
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

async function loadJson(name) {
  const res = await fetch(`./data/${name}?t=${Math.floor(Date.now() / 60000)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function setTab(tabName) {
  state.tab = tabName;
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  if (tg?.BackButton) {
    if (tabName === "standings") {
      tg.BackButton.hide();
    } else {
      tg.BackButton.show();
    }
  }
  render();
}

if (tg?.BackButton) {
  tg.BackButton.onClick(() => setTab("standings"));
}

function renderStandings() {
  const d = state.data.standings;
  if (!d) return `<div class="card">Standings data unavailable.</div>`;
  const isDrivers = state.standingsView === "drivers";

  const rowsHtml = isDrivers
    ? (d.drivers || [])
        .map(
          (r) => `
        <tr>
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
        <tr>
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
          <thead>
            <tr>
              <th class="num">#</th>
              <th>${isDrivers ? "Driver / Team" : "Constructor"}</th>
              <th class="num">Pts</th>
              <th class="num">Wins</th>
            </tr>
          </thead>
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

  const tz = localTimeZoneName();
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
      <div class="card-meta" id="cd-label">Countdown to ${esc(nextTargetLabel)}</div>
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
    const d = Math.floor(diff / 86400);
    const h = Math.floor((diff % 86400) / 3600);
    const m = Math.floor((diff % 3600) / 60);
    const s = diff % 60;
    const set = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = String(v).padStart(2, "0");
    };
    set("cd-d", d);
    set("cd-h", h);
    set("cd-m", m);
    set("cd-s", s);
  };
  update();
  state.countdownTimer = setInterval(update, 1000);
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
      <tr>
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
      <tr>
        <td class="num">${esc(q.position)}</td>
        <td>
          <div class="driver-cell">
            <span class="driver-name"><span class="team-dot" style="background:${teamColor(q.team)}"></span>${esc(q.name)}</span>
            <span class="driver-sub">${esc(q.team)}</span>
          </div>
        </td>
        <td class="num">${esc(q.q3 || q.q2 || q.q1 || "—")}</td>
      </tr>`
      )
      .join("");
    tableHtml = rows
      ? `<table><thead><tr><th class="num">#</th><th>Driver / Team</th><th class="num">Best</th></tr></thead><tbody>${rows}</tbody></table>`
      : `<div class="card-meta">No qualifying results recorded for this round.</div>`;
  } else {
    const rows = (d.sprint || [])
      .map(
        (s) => `
      <tr>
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
    const av = Number(a[col] ?? 0);
    const bv = Number(b[col] ?? 0);
    return (av - bv) * mult;
  });

  const rows = list
    .map((r) =>
      isDrivers
        ? `
        <tr>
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
        <tr>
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
      <div class="card-meta">${esc(d.rounds_completed)} rounds completed • Tap a column to sort</div>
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

function render() {
  const root = document.getElementById("app-content");
  if (!root) return;

  if (state.tab === "standings") root.innerHTML = renderStandings();
  else if (state.tab === "next") root.innerHTML = renderNext();
  else if (state.tab === "results") root.innerHTML = renderResults();
  else if (state.tab === "calendar") root.innerHTML = renderCalendar();
  else if (state.tab === "stats") root.innerHTML = renderStats();

  if (state.tab === "next") {
    startCountdownTick();
  } else if (state.countdownTimer) {
    clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }

  root.querySelectorAll("[data-standings-view]").forEach((b) =>
    b.addEventListener("click", () => {
      state.standingsView = b.dataset.standingsView;
      render();
    })
  );
  root.querySelectorAll("[data-results-view]").forEach((b) =>
    b.addEventListener("click", () => {
      state.resultsView = b.dataset.resultsView;
      render();
    })
  );
  root.querySelectorAll("[data-stats-view]").forEach((b) =>
    b.addEventListener("click", () => {
      state.statsView = b.dataset.statsView;
      render();
    })
  );
  root.querySelectorAll("[data-sort]").forEach((th) =>
    th.addEventListener("click", () => {
      const c = th.dataset.sort;
      if (state.statsSort.col === c) {
        state.statsSort.dir = state.statsSort.dir === "desc" ? "asc" : "desc";
      } else {
        state.statsSort = { col: c, dir: "desc" };
      }
      render();
    })
  );
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});

async function init() {
  try {
    const [standings, next, last_race, calendar, season_stats] = await Promise.all([
      loadJson("standings.json"),
      loadJson("next.json"),
      loadJson("last_race.json"),
      loadJson("calendar.json"),
      loadJson("season_stats.json"),
    ]);
    state.data = { standings, next, last_race, calendar, season_stats };
    const updated = standings?.updated_at || next?.updated_at || "";
    const lbl = document.getElementById("updated-label");
    if (lbl && updated) {
      lbl.textContent = `Updated ${formatLocalSession(updated)}`;
    }
    render();
  } catch (err) {
    const root = document.getElementById("app-content");
    if (root) {
      root.innerHTML = `<div class="card">Could not load F1 data: ${esc(err.message)}</div>`;
    }
  }
}

init();
