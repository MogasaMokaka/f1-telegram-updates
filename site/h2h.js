/**
 * Pure client-side helpers for Driver vs Driver H2H, DNF classification,
 * and season rollover defaults (shared between site/app.js and unit tests).
 */

const FINISHED_LAP_RE = /^\+\d+\s+laps?$/i;
const NON_START_STATUSES = new Set(["did not start", "withdrew", "illness"]);
const DNF_POS_CODES = new Set(["R", "D", "E", "W", "F", "N"]);

export function isFinishedStatus(status) {
  const s = String(status || "").trim();
  if (!s) return false;
  const sl = s.toLowerCase();
  if (sl === "finished" || sl === "lapped") return true;
  return FINISHED_LAP_RE.test(s);
}

export function classifyDnfRow(row) {
  if (!row) return { isDnf: false, classifiedRetirement: false };
  if (typeof row.is_dnf === "boolean") {
    return {
      isDnf: row.is_dnf,
      classifiedRetirement: Boolean(row.classified_retirement),
    };
  }
  const posText = String(row.position_text || row.positionText || "")
    .trim()
    .toUpperCase();
  const status = String(row.status || "").trim();
  const sl = status.toLowerCase();
  if (
    posText === "W" ||
    posText === "D" ||
    posText === "E" ||
    posText === "F" ||
    NON_START_STATUSES.has(sl) ||
    sl === "disqualified"
  ) {
    return { isDnf: false, classifiedRetirement: false };
  }
  if (status) {
    if (isFinishedStatus(status)) return { isDnf: false, classifiedRetirement: false };
    return { isDnf: true, classifiedRetirement: /^\d+$/.test(posText) };
  }
  return { isDnf: DNF_POS_CODES.has(posText), classifiedRetirement: false };
}

export function isFinishedRow(row) {
  if (!row) return false;
  const posText = String(row.position_text || row.positionText || "")
    .trim()
    .toUpperCase();
  const status = String(row.status || "").trim();
  const sl = status.toLowerCase();
  if (DNF_POS_CODES.has(posText) || NON_START_STATUSES.has(sl) || sl === "disqualified") {
    return false;
  }
  if (status) return isFinishedStatus(status);
  return /^\d+$/.test(posText);
}

export function didStartRow(row) {
  if (!row) return false;
  const posText = String(row.position_text || row.positionText || "")
    .trim()
    .toUpperCase();
  const sl = String(row.status || "")
    .trim()
    .toLowerCase();
  return posText !== "W" && !NON_START_STATUSES.has(sl);
}

/**
 * Compute Driver vs Driver H2H across a list of archived round objects.
 * Only counts rounds where BOTH drivers took part.
 */
export function computeDriverH2H(rounds, codeA, codeB) {
  const mkSide = (code) => ({
    code,
    name: code,
    team: "",
    points: 0,
    wins: 0,
    poles: 0,
    podiums: 0,
    dnfs: 0,
    classifiedRetirements: 0,
    _grids: [],
    _finishes: [],
  });

  const a = mkSide(codeA);
  const b = mkSide(codeB);
  let sharedRounds = 0;
  let qualiA = 0;
  let qualiB = 0;
  let raceA = 0;
  let raceB = 0;
  let sprintA = 0;
  let sprintB = 0;

  for (const rd of rounds || []) {
    const resList = rd.results || [];
    const qList = rd.qualifying || [];
    const spList = rd.sprint || [];

    const ra = resList.find((r) => r.code === codeA);
    const rb = resList.find((r) => r.code === codeB);
    const qa = qList.find((q) => q.code === codeA);
    const qb = qList.find((q) => q.code === codeB);
    const sa = spList.find((s) => s.code === codeA);
    const sb = spList.find((s) => s.code === codeB);

    const aPresent = Boolean((ra && didStartRow(ra)) || qa);
    const bPresent = Boolean((rb && didStartRow(rb)) || qb);
    if (!aPresent || !bPresent) continue;

    sharedRounds += 1;

    if (ra) {
      a.name = ra.name || a.name;
      a.team = ra.team || a.team;
    } else if (qa) {
      a.name = qa.name || a.name;
      a.team = qa.team || a.team;
    }
    if (rb) {
      b.name = rb.name || b.name;
      b.team = rb.team || b.team;
    } else if (qb) {
      b.name = qb.name || b.name;
      b.team = qb.team || b.team;
    }

    // Qualifying H2H + poles
    if (qa && qb && qa.position > 0 && qb.position > 0) {
      if (qa.position < qb.position) qualiA += 1;
      else if (qb.position < qa.position) qualiB += 1;
    }
    if (qa && qa.position === 1) a.poles += 1;
    if (qb && qb.position === 1) b.poles += 1;

    // Race H2H (both finished) + per-driver race stats in shared rounds
    if (ra && rb && isFinishedRow(ra) && isFinishedRow(rb) && ra.position > 0 && rb.position > 0) {
      if (ra.position < rb.position) raceA += 1;
      else if (rb.position < ra.position) raceB += 1;
    }

    for (const [row, side] of [
      [ra, a],
      [rb, b],
    ]) {
      if (!row || !didStartRow(row)) continue;
      side.points += Number(row.points || 0);
      if (row.position === 1) side.wins += 1;
      if (row.position >= 1 && row.position <= 3) side.podiums += 1;
      if (row.grid > 0) side._grids.push(Number(row.grid));
      if (isFinishedRow(row) && row.position > 0) side._finishes.push(Number(row.position));
      const { isDnf, classifiedRetirement } = classifyDnfRow(row);
      if (isDnf) {
        side.dnfs += 1;
        if (classifiedRetirement) side.classifiedRetirements += 1;
      }
    }

    // Sprint H2H + sprint points in shared rounds
    if (sa && sb) {
      a.points += Number(sa.points || 0);
      b.points += Number(sb.points || 0);
      if (isFinishedRow(sa) && isFinishedRow(sb) && sa.position > 0 && sb.position > 0) {
        if (sa.position < sb.position) sprintA += 1;
        else if (sb.position < sa.position) sprintB += 1;
      }
    }
  }

  const finalize = (side) => {
    const avg = (arr) =>
      arr.length ? Number((arr.reduce((x, y) => x + y, 0) / arr.length).toFixed(2)) : null;
    return {
      code: side.code,
      name: side.name,
      team: side.team,
      points: Number(side.points.toFixed(1)),
      wins: side.wins,
      poles: side.poles,
      podiums: side.podiums,
      dnfs: side.dnfs,
      classifiedRetirements: side.classifiedRetirements,
      avgGrid: avg(side._grids),
      avgFinish: avg(side._finishes),
      bestFinish: side._finishes.length ? Math.min(...side._finishes) : null,
    };
  };

  return {
    sharedRounds,
    quali: { a: qualiA, b: qualiB, total: qualiA + qualiB },
    race: { a: raceA, b: raceB, total: raceA + raceB },
    sprint: { a: sprintA, b: sprintB, total: sprintA + sprintB },
    a: finalize(a),
    b: finalize(b),
  };
}

/**
 * Determine the current active/upcoming season and rollover state for the Mini App.
 */
export function resolveRolloverState(data = {}) {
  const calSeason = String(data.calendar?.season || "").trim();
  const nextSeason = String(data.next?.season || "").trim();
  const stSeason = String(data.standings?.season || "").trim();
  const candidates = [calSeason, nextSeason, stSeason].filter((s) => /^\d{4}$/.test(s));
  const currentSeason = candidates.length
    ? String(Math.max(...candidates.map(Number)))
    : "2026";

  const hasCurrentStandings =
    stSeason === currentSeason && (data.standings?.drivers?.length || 0) > 0;
  const isPreRound1 = !hasCurrentStandings;

  const firstEvent =
    (data.calendar?.season === currentSeason && data.calendar?.events?.[0]) ||
    (data.next?.season === currentSeason && data.next?.event) ||
    null;
  const seasonStartDate = firstEvent?.start_date || null;
  const firstEventName = firstEvent?.name || null;

  return {
    currentSeason,
    previousSeason: stSeason && stSeason !== currentSeason ? stSeason : String(Number(currentSeason) - 1),
    isPreRound1,
    seasonStartDate,
    firstEventName,
  };
}

export function buildAvailableSeasons(currentSeason, manifestSeasons = [], minSeason = 2021) {
  const set = new Set();
  if (/^\d{4}$/.test(String(currentSeason))) set.add(String(currentSeason));
  for (const s of manifestSeasons || []) {
    if (/^\d{4}$/.test(String(s)) && Number(s) >= minSeason) set.add(String(s));
  }
  return Array.from(set).sort((a, b) => Number(b) - Number(a));
}

/**
 * Determine the default landing tab: "next" before Round 1 of the current season,
 * otherwise "standings".
 */
export function defaultTabForState(data = {}) {
  const rollover = resolveRolloverState(data);
  return rollover.isPreRound1 ? "next" : "standings";
}

/**
 * Pick the newest numeric season that actually has data.
 * Falls back to currentSeason if none are available.
 */
export function newestSeasonWithData(currentSeason, seasonsWithData = []) {
  const valid = (seasonsWithData || [])
    .map((s) => String(s || "").trim())
    .filter((s) => /^\d{4}$/.test(s));
  if (!valid.length) return String(currentSeason || "");
  return String(Math.max(...valid.map(Number)));
}

const TZ_ABBR_OVERRIDES = {
  "Africa/Dar_es_Salaam": "EAT",
  "Africa/Nairobi": "EAT",
  "Africa/Kampala": "EAT",
  "Africa/Addis_Ababa": "EAT",
  "Africa/Mogadishu": "EAT",
  "Africa/Kigali": "CAT",
  "Africa/Johannesburg": "SAST",
  "Asia/Dubai": "GST",
  "Asia/Kolkata": "IST",
  "Asia/Tokyo": "JST",
  UTC: "UTC",
  "Etc/UTC": "UTC",
};

/**
 * Format an IANA time zone into a friendly label like "Your time (EAT)".
 */
export function formatTimeZoneLabel(tz) {
  const raw = String(tz || "").trim();
  if (!raw) return "Your time";
  if (TZ_ABBR_OVERRIDES[raw]) return `Your time (${TZ_ABBR_OVERRIDES[raw]})`;
  try {
    const parts = new Intl.DateTimeFormat(undefined, {
      timeZone: raw,
      timeZoneName: "short",
    }).formatToParts(new Date());
    const abbr = parts.find((p) => p.type === "timeZoneName")?.value || "";
    if (abbr) return `Your time (${abbr})`;
  } catch {
    // Fallback below
  }
  const city = raw.split("/").pop()?.replaceAll("_", " ") || raw;
  return `Your time (${city})`;
}

/**
 * Strictly resolve data for a specific season — NEVER falls back to another season's payload.
 */
export function selectSeasonData(requestedSeason, currentPayload = null, archiveCache = {}) {
  const target = String(requestedSeason || "").trim();
  if (!target) return null;
  if (currentPayload && String(currentPayload.season || "") === target) {
    return currentPayload;
  }
  const cached = archiveCache?.[target] || null;
  if (cached && String(cached.season || "") === target) {
    return cached;
  }
  return null;
}

/**
 * Return the subset of file paths whose manifest version changed (or are missing locally).
 */
export function diffManifestVersions(
  prevVersions = {},
  manifestFiles = {},
  trackedPaths = [],
  loadedMap = {}
) {
  const toFetch = [];
  for (const filePath of trackedPaths) {
    const remoteVer = manifestFiles?.[filePath];
    const localVer = prevVersions?.[filePath];
    const hasLoaded = Boolean(loadedMap?.[filePath]);
    if (!hasLoaded || (remoteVer && remoteVer !== localVer)) {
      toFetch.push(filePath);
    }
  }
  return toFetch;
}

/**
 * Parse a CSS hex (#rrggbb / #rgb) or rgb(r, g, b) string into [r, g, b] ints.
 */
export function parseSolidColor(colorStr) {
  const s = String(colorStr || "").trim();
  const hex6 = s.match(/^#([0-9a-f]{6})$/i);
  if (hex6) {
    const n = parseInt(hex6[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }
  const hex3 = s.match(/^#([0-9a-f]{3})$/i);
  if (hex3) {
    return [
      parseInt(hex3[1][0] + hex3[1][0], 16),
      parseInt(hex3[1][1] + hex3[1][1], 16),
      parseInt(hex3[1][2] + hex3[1][2], 16),
    ];
  }
  const rgb = s.match(/^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
  if (rgb) {
    return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])];
  }
  return null;
}

/**
 * Blend two solid colors into a 100% opaque #RRGGBB hex string (no alpha/transparency).
 * Example: mixSolidHex("#E8002D", "#0d1117", 0.15) -> 15% team + 85% bg.
 */
export function mixSolidHex(fgColor, bgColor, fgRatio = 0.15) {
  const fg = parseSolidColor(fgColor);
  const bg = parseSolidColor(bgColor);
  if (!fg || !bg) return bg ? `#${bg.map((v) => v.toString(16).padStart(2, "0")).join("")}` : "#0d1117";
  const r = Math.min(1, Math.max(0, Number(fgRatio)));
  const mix = (a, b) => Math.round(a * r + b * (1 - r));
  const out = [mix(fg[0], bg[0]), mix(fg[1], bg[1]), mix(fg[2], bg[2])];
  return `#${out.map((v) => Math.min(255, Math.max(0, v)).toString(16).padStart(2, "0")).join("")}`;
}
