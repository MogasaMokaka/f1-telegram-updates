"""Phase 6H tests: 2027 Bahrain simulation season isolation, per-season charts, and QA checks."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from bot.data_export import DEFAULT_SITE_DATA_DIR, export_chart_png, export_site_data
from bot.f1_data import normalize_sportstimes_calendar
from bot.simulator import (
    _build_simulated_race_results,
    _build_synthetic_qualifying_from_results,
    _load_fixture,
    run_simulation,
)


def test_2027_bahrain_simulation_lands_in_2027_only_and_keeps_2026_untouched(
    tmp_path: Path,
) -> None:
    """Prove --simulate after 2027 Bahrain puts data in 2027 files and leaves 2026 unchanged."""
    # 1. Run the official --simulate harness after 2027 Bahrain GP
    rep = run_simulation("2027-03-14T18:30:00Z")
    assert any("race_result" in p for p in rep.posts_sent)
    assert any("standings" in p for p in rep.posts_sent)

    # 2. Copy real 2026 site/data files into an isolated temp directory
    out_dir = tmp_path / "site_data"
    for rel in (
        "standings/2026.json",
        "standings/seasons.json",
        "stats/2026.json",
        "stats/seasons.json",
        "results/2026/23.json",
        "results/2026/index.json",
        "results/seasons.json",
        "charts/2026/index.json",
        "charts/seasons.json",
    ):
        src = DEFAULT_SITE_DATA_DIR / rel
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # Snapshot exact 2026 bytes before 2027 Bahrain export
    files_2026 = [
        out_dir / "standings/2026.json",
        out_dir / "stats/2026.json",
        out_dir / "results/2026/23.json",
        out_dir / "results/2026/index.json",
        out_dir / "charts/2026/index.json",
    ]
    before_2026 = {p: p.read_bytes() for p in files_2026}

    # 3. Export 2027 Bahrain Round 1 race + standings + stats + chart
    base_race = _load_fixture("last_race_results.json")
    bahrain_meta = {
        "season": "2027",
        "round": "1",
        "raceName": "Bahrain Grand Prix",
        "date": "2027-03-14",
    }
    race_2027 = _build_simulated_race_results(bahrain_meta, base_race)
    base_results = race_2027["MRData"]["RaceTable"]["Races"][0]["Results"]
    quali_2027 = _build_synthetic_qualifying_from_results(bahrain_meta, base_results)
    d_stand_2027 = _load_fixture("driver_standings.json")
    d_stand_2027["MRData"]["StandingsTable"]["season"] = "2027"
    d_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["season"] = "2027"
    d_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["round"] = "1"
    c_stand_2027 = _load_fixture("constructor_standings.json")
    c_stand_2027["MRData"]["StandingsTable"]["season"] = "2027"
    c_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["season"] = "2027"
    c_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["round"] = "1"
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)

    export_site_data(
        output_dir=out_dir,
        now_utc=datetime(2027, 3, 14, 18, 30, tzinfo=UTC),
        driver_standings_data=d_stand_2027,
        constructor_standings_data=c_stand_2027,
        last_race_data=race_2027,
        last_quali_data=quali_2027,
        last_sprint_data=None,
        calendar_data=cal_2027,
        season_races=race_2027["MRData"]["RaceTable"]["Races"],
        season_qualis=quali_2027["MRData"]["RaceTable"]["Races"],
        season_label="2027",
    )
    export_chart_png(
        "2027_r01_race_positions",
        "2027 R1 Bahrain Grand Prix — Race Position Chart",
        b"\x89PNG\r\n\x1a\nfake",
        output_dir=out_dir,
        updated_at="2027-03-14T18:30:00Z",
    )

    # 4. Assert 2027 files landed cleanly
    assert (out_dir / "standings/2027.json").exists()
    assert (out_dir / "stats/2027.json").exists()
    assert (out_dir / "results/2027/1.json").exists()
    assert (out_dir / "results/2027/index.json").exists()
    assert (out_dir / "charts/2027/index.json").exists()

    r2027 = json.loads((out_dir / "results/2027/1.json").read_text(encoding="utf-8"))
    assert r2027["season"] == "2027"
    assert r2027["race_name"] == "Bahrain Grand Prix"

    st2027 = json.loads((out_dir / "stats/2027.json").read_text(encoding="utf-8"))
    assert st2027["season"] == "2027"
    assert st2027["rounds_completed"] == 1

    ch2027 = json.loads((out_dir / "charts/2027/index.json").read_text(encoding="utf-8"))
    assert ch2027["season"] == "2027"
    assert len(ch2027["charts"]) == 1

    # 5. Assert EVERY 2026 file is byte-for-byte unchanged!
    for p, orig_bytes in before_2026.items():
        assert p.read_bytes() == orig_bytes, f"2026 file was mutated by 2027 export: {p}"


def test_per_season_charts_fia_season_and_antonelli_dnf() -> None:
    """Verify per-season chart manifests, FIA season tag, and Antonelli 2026 DNF >= 1."""
    charts_seasons = json.loads(
        (DEFAULT_SITE_DATA_DIR / "charts/seasons.json").read_text(encoding="utf-8")
    )
    assert "2027" not in charts_seasons["seasons"]
    for yr in ("2026", "2025", "2024", "2023"):
        assert yr in charts_seasons["seasons"]
        idx = json.loads(
            (DEFAULT_SITE_DATA_DIR / f"charts/{yr}/index.json").read_text(encoding="utf-8")
        )
        assert idx["season"] == yr
        assert len(idx["charts"]) > 0

    fia = json.loads((DEFAULT_SITE_DATA_DIR / "fia.json").read_text(encoding="utf-8"))
    assert fia["season"] == "2026"

    stats_2026 = json.loads((DEFAULT_SITE_DATA_DIR / "stats/2026.json").read_text(encoding="utf-8"))
    ant = next(d for d in stats_2026["drivers"] if d["code"] == "ANT")
    assert ant["dnfs"] >= 1
    assert ant["classified_retirements"] >= 1
