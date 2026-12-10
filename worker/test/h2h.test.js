import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  buildAvailableSeasons,
  classifyDnfRow,
  computeDriverH2H,
  diffManifestVersions,
  isFinishedRow,
  mixSolidHex,
  resolveRolloverState,
  selectSeasonData,
} from "../../site/h2h.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "..", "..");

test("site/h2h.js classifies Barcelona 2026 Antonelli as classified retirement DNF", () => {
  const barca = JSON.parse(
    fs.readFileSync(path.join(repoRoot, "site/data/results/2026/7.json"), "utf8")
  );
  const ant = barca.results.find((r) => r.code === "ANT");
  assert.ok(ant);
  assert.deepEqual(classifyDnfRow(ant), { isDnf: true, classifiedRetirement: true });
  assert.equal(isFinishedRow(ant), false);
});

test("computeDriverH2H counts only shared rounds and excludes DNFs from race H2H", () => {
  const rounds = [
    {
      round: 1,
      qualifying: [
        { code: "VER", name: "Max Verstappen", team: "Red Bull Racing", position: 1 },
        { code: "NOR", name: "Lando Norris", team: "McLaren", position: 2 },
      ],
      results: [
        {
          code: "VER",
          name: "Max Verstappen",
          team: "Red Bull Racing",
          position: 1,
          position_text: "1",
          grid: 1,
          status: "Finished",
          points: 25,
        },
        {
          code: "NOR",
          name: "Lando Norris",
          team: "McLaren",
          position: 2,
          position_text: "2",
          grid: 2,
          status: "Finished",
          points: 18,
        },
      ],
      sprint: [
        { code: "NOR", position: 1, status: "Finished", points: 8 },
        { code: "VER", position: 2, status: "Finished", points: 7 },
      ],
    },
    {
      // Classified retirement for NOR -> shared round, quali counts, race H2H does NOT count!
      round: 2,
      qualifying: [
        { code: "NOR", name: "Lando Norris", team: "McLaren", position: 1 },
        { code: "VER", name: "Max Verstappen", team: "Red Bull Racing", position: 3 },
      ],
      results: [
        {
          code: "VER",
          name: "Max Verstappen",
          team: "Red Bull Racing",
          position: 2,
          position_text: "2",
          grid: 3,
          status: "Finished",
          points: 18,
        },
        {
          code: "NOR",
          name: "Lando Norris",
          team: "McLaren",
          position: 16,
          position_text: "16",
          grid: 1,
          status: "Retired",
          points: 0,
        },
      ],
    },
    {
      // Only VER participated -> must NOT be counted as shared round
      round: 3,
      qualifying: [{ code: "VER", name: "Max Verstappen", team: "Red Bull Racing", position: 1 }],
      results: [
        {
          code: "VER",
          name: "Max Verstappen",
          team: "Red Bull Racing",
          position: 1,
          position_text: "1",
          grid: 1,
          status: "Finished",
          points: 25,
        },
      ],
    },
  ];

  const res = computeDriverH2H(rounds, "VER", "NOR");
  assert.equal(res.sharedRounds, 2);
  assert.deepEqual(res.quali, { a: 1, b: 1, total: 2 });
  assert.deepEqual(res.race, { a: 1, b: 0, total: 1 });
  assert.deepEqual(res.sprint, { a: 0, b: 1, total: 1 });
  assert.equal(res.a.points, 50); // 25 + 7 + 18 (round 3 excluded)
  assert.equal(res.b.points, 26); // 18 + 8 + 0
  assert.equal(res.b.dnfs, 1);
  assert.equal(res.b.classifiedRetirements, 1);
  assert.equal(res.a.bestFinish, 1);
  assert.equal(res.b.bestFinish, 2);
});

test("resolveRolloverState handles pre-Round-1 2027 and post-Round-1 2027", () => {
  const preR1 = resolveRolloverState({
    calendar: {
      season: "2027",
      events: [{ round: 1, name: "Bahrain Grand Prix", start_date: "2027-03-12" }],
    },
    standings: { season: "2026", drivers: [{ code: "ANT" }] },
  });
  assert.equal(preR1.currentSeason, "2027");
  assert.equal(preR1.previousSeason, "2026");
  assert.equal(preR1.isPreRound1, true);
  assert.equal(preR1.seasonStartDate, "2027-03-12");

  const postR1 = resolveRolloverState({
    calendar: {
      season: "2027",
      events: [{ round: 1, name: "Bahrain Grand Prix", start_date: "2027-03-12" }],
    },
    standings: { season: "2027", drivers: [{ code: "VER" }] },
  });
  assert.equal(postR1.currentSeason, "2027");
  assert.equal(postR1.isPreRound1, false);

  assert.deepEqual(buildAvailableSeasons("2027", ["2026", "2025", "2021"]), [
    "2027",
    "2026",
    "2025",
    "2021",
  ]);
});

test("selectSeasonData NEVER falls back to another season's data", () => {
  const stats2026 = { season: "2026", rounds_completed: 23, drivers: [{ code: "ANT" }] };
  const stats2024 = { season: "2024", rounds_completed: 24, drivers: [{ code: "VER" }] };
  const cache = { 2024: stats2024, 2026: stats2026 };

  // Requesting 2027 when only 2026/2024 exist MUST return null (never 2026!)
  assert.equal(selectSeasonData("2027", stats2026, cache), null);
  // Requesting 2026 returns 2026
  assert.equal(selectSeasonData("2026", stats2026, cache)?.season, "2026");
  // Requesting 2024 returns 2024
  assert.equal(selectSeasonData("2024", stats2026, cache)?.season, "2024");
  // Even if cache mistakenly holds a mismatched season object, reject it
  assert.equal(selectSeasonData("2027", stats2026, { 2027: stats2026 }), null);
});

test("diffManifestVersions only re-downloads files whose version changed or are missing", () => {
  const prev = { "next.json": "aaa111", "standings.json": "bbb222" };
  const manifest = { "next.json": "ccc333", "standings.json": "bbb222", "calendar.json": "ddd444" };
  const loaded = { "next.json": true, "standings.json": true, "calendar.json": false };

  const toFetch = diffManifestVersions(
    prev,
    manifest,
    ["next.json", "standings.json", "calendar.json"],
    loaded
  );
  assert.deepEqual(toFetch, ["next.json", "calendar.json"]);
});

test("mixSolidHex produces a 100% opaque 6-digit hex color", () => {
  const darkFerrari = mixSolidHex("#E8002D", "#0d1117", 0.15);
  assert.match(darkFerrari, /^#[0-9a-f]{6}$/i);
  assert.notEqual(darkFerrari.toLowerCase(), "#0d1117");

  const lightFerrari = mixSolidHex("#E8002D", "#f4f6f8", 0.15);
  assert.match(lightFerrari, /^#[0-9a-f]{6}$/i);
  assert.notEqual(lightFerrari.toLowerCase(), "#f4f6f8");
});
