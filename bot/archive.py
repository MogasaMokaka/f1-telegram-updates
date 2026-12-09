"""Historical race archive (2021+) and per-round OpenF1 chart backfill."""

from __future__ import annotations

import contextlib
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot.charts import render_position_chart, render_tyre_strategy_chart
from bot.data_export import (
    DEFAULT_SITE_DATA_DIR,
    _write_bytes_atomic,
    _write_json_atomic,
    export_chart_png,
)
from bot.f1_data import F1DataError, _fetch_json, fetch_season_schedule, normalize_jolpica_schedule
from bot.formatter import (
    _compute_movers,
    _format_driver_code,
    _format_driver_full_name,
    _full_team_name,
    _parse_iso_utc,
)
from bot.openf1 import (
    OpenF1Error,
    fetch_drivers,
    fetch_laps,
    fetch_position,
    fetch_sessions,
    fetch_stints,
    match_openf1_session,
)
from bot.openf1_hook import build_quali_speed_trace_png

ARCHIVE_MAX_CHARTS_BYTES = 100 * 1024 * 1024  # 100 MB cap


def _fetch_paginated_season(
    season: int,
    endpoint: str,
    list_key: str,
    *,
    pace_seconds: float = 1.0,
) -> dict[int, dict[str, Any]]:
    """Fetch all rounds of a season from Jolpica with polite pacing & 429 backoff."""
    by_round: dict[int, dict[str, Any]] = {}
    offset = 0
    while True:
        if offset > 0:
            time.sleep(pace_seconds)
        data: dict[str, Any] | None = None
        for attempt in range(4):
            try:
                data = _fetch_json(
                    f"{season}/{endpoint}.json",
                    params={"limit": 100, "offset": offset},
                    timeout=15,
                    retries=2,
                )
                break
            except F1DataError as exc:
                if "429" in str(exc) and attempt < 3:
                    wait = 3.0 * (2**attempt)
                    print(f"  [429] backing off {wait:.0f}s on {season}/{endpoint} offset={offset}")
                    time.sleep(wait)
                    continue
                raise
        if not data:
            break
        mr = data.get("MRData", {})
        races = mr.get("RaceTable", {}).get("Races", [])
        if not races:
            break
        for r in races:
            rn_s = str(r.get("round") or "")
            if not rn_s.isdigit():
                continue
            rn = int(rn_s)
            if rn not in by_round:
                entry = dict(r)
                entry[list_key] = list(r.get(list_key) or [])
                by_round[rn] = entry
            else:
                by_round[rn][list_key].extend(r.get(list_key) or [])
        total = int(mr.get("total") or 0)
        offset += 100
        if offset >= total:
            break
    return by_round


def build_round_archive_payload(
    season: int | str,
    round_num: int,
    race_obj: dict[str, Any],
    quali_obj: dict[str, Any] | None,
    sprint_obj: dict[str, Any] | None,
    *,
    updated_at: str,
    existing_charts: list[dict[str, Any]] | None = None,
    has_fia: bool = False,
) -> dict[str, Any]:
    """Build compact per-round archive JSON using that season's own teams & car numbers."""
    season_str = str(season)
    circuit = race_obj.get("Circuit") or {}
    loc = circuit.get("Location") or {}
    raw_results: list[dict[str, Any]] = race_obj.get("Results") or []

    results_out: list[dict[str, Any]] = []
    fastest_lap_obj: dict[str, Any] | None = None
    for item in raw_results:
        drv = item.get("Driver") or {}
        con = item.get("Constructor") or {}
        fl = item.get("FastestLap")
        is_fl = isinstance(fl, dict) and str(fl.get("rank")) == "1"
        fl_time = str((fl.get("Time") or {}).get("time") or "") if isinstance(fl, dict) else ""
        fl_lap = str(fl.get("lap") or "") if isinstance(fl, dict) else ""
        team_name = _full_team_name(str(con.get("name") or "Unknown"))
        drv_name = _format_driver_full_name(drv)
        if is_fl and fl_time:
            fastest_lap_obj = {
                "driver": drv_name,
                "code": _format_driver_code(drv),
                "team": team_name,
                "time": fl_time,
                "lap": int(fl_lap) if fl_lap.isdigit() else None,
            }
        results_out.append(
            {
                "position": int(item["position"]) if str(item.get("position", "")).isdigit() else 0,
                "position_text": str(item.get("positionText") or ""),
                "number": str(item.get("number") or drv.get("permanentNumber") or ""),
                "code": _format_driver_code(drv),
                "name": drv_name,
                "team": team_name,
                "grid": int(item["grid"]) if str(item.get("grid", "")).isdigit() else 0,
                "laps": int(item["laps"]) if str(item.get("laps", "")).isdigit() else 0,
                "status": str(item.get("status") or ""),
                "time": str((item.get("Time") or {}).get("time") or ""),
                "points": float(item.get("points") or 0),
                "fastest_lap": is_fl,
            }
        )

    gainers, losers = _compute_movers(raw_results)
    movers_out = {
        "gainers": [{"code": c, "delta": d} for c, d in gainers],
        "losers": [{"code": c, "delta": d} for c, d in losers],
    }

    quali_out: list[dict[str, Any]] = []
    ko_q1: list[str] = []
    ko_q2: list[str] = []
    for q in (quali_obj or {}).get("QualifyingResults", []):
        drv = q.get("Driver") or {}
        con = q.get("Constructor") or {}
        pos_i = int(q["position"]) if str(q.get("position", "")).isdigit() else 0
        q1 = str(q.get("Q1") or "").strip()
        q2 = str(q.get("Q2") or "").strip()
        q3 = str(q.get("Q3") or "").strip()
        dname = _format_driver_full_name(drv)
        quali_out.append(
            {
                "position": pos_i,
                "number": str(q.get("number") or drv.get("permanentNumber") or ""),
                "code": _format_driver_code(drv),
                "name": dname,
                "team": _full_team_name(str(con.get("name") or "Unknown")),
                "q1": q1,
                "q2": q2,
                "q3": q3,
            }
        )
        if not q2 and pos_i > 15:
            ko_q1.append(dname)
        elif not q3 and 11 <= pos_i <= 15:
            ko_q2.append(dname)

    sprint_out: list[dict[str, Any]] = []
    for s in (sprint_obj or {}).get("SprintResults", []):
        drv = s.get("Driver") or {}
        con = s.get("Constructor") or {}
        sprint_out.append(
            {
                "position": int(s["position"]) if str(s.get("position", "")).isdigit() else 0,
                "number": str(s.get("number") or drv.get("permanentNumber") or ""),
                "code": _format_driver_code(drv),
                "name": _format_driver_full_name(drv),
                "team": _full_team_name(str(con.get("name") or "Unknown")),
                "grid": int(s["grid"]) if str(s.get("grid", "")).isdigit() else 0,
                "status": str(s.get("status") or ""),
                "time": str((s.get("Time") or {}).get("time") or ""),
                "points": float(s.get("points") or 0),
            }
        )

    is_sprint = len(sprint_out) > 0
    season_int = int(season_str) if season_str.isdigit() else 0
    sq_label = "Sprint Shootout" if season_int == 2023 else "Sprint Qualifying"

    return {
        "season": season_str,
        "round": round_num,
        "race_name": str(race_obj.get("raceName") or ""),
        "date": str(race_obj.get("date") or ""),
        "circuit": {
            "id": str(circuit.get("circuitId") or ""),
            "name": str(circuit.get("circuitName") or ""),
            "locality": str(loc.get("locality") or ""),
            "country": str(loc.get("country") or ""),
        },
        "is_sprint": is_sprint,
        "sprint_quali_label": sq_label if is_sprint else None,
        "results": results_out,
        "fastest_lap": fastest_lap_obj,
        "movers": movers_out,
        "qualifying": quali_out,
        "knocked_out_q1": ko_q1,
        "knocked_out_q2": ko_q2,
        "sprint": sprint_out or None,
        "charts": list(existing_charts or []),
        "has_fia": has_fia,
        "updated_at": updated_at,
    }


def rebuild_season_index(season: int | str, output_dir: Path = DEFAULT_SITE_DATA_DIR) -> None:
    """Rebuild site/data/results/<season>/index.json from exported round files."""
    season_dir = output_dir / "results" / str(season)
    if not season_dir.exists():
        return
    rounds_meta: list[dict[str, Any]] = []
    for fpath in sorted(season_dir.glob("*.json")):
        if fpath.name == "index.json" or not fpath.stem.isdigit():
            continue
        with contextlib.suppress(Exception):
            rd = json.loads(fpath.read_text(encoding="utf-8"))
            res_list = rd.get("results") or []
            q_list = rd.get("qualifying") or []
            winner = res_list[0]["name"] if res_list else ""
            winner_team = res_list[0]["team"] if res_list else ""
            pole = q_list[0]["name"] if q_list else ""
            rounds_meta.append(
                {
                    "round": int(rd["round"]),
                    "race_name": rd.get("race_name", ""),
                    "date": rd.get("date", ""),
                    "circuit": (rd.get("circuit") or {}).get("name", ""),
                    "winner": winner,
                    "winner_team": winner_team,
                    "pole": pole,
                    "is_sprint": bool(rd.get("is_sprint")),
                    "has_charts": bool(rd.get("charts")),
                    "has_fia": bool(rd.get("has_fia")),
                }
            )
    rounds_meta.sort(key=lambda x: x["round"], reverse=True)
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_json_atomic(
        season_dir / "index.json",
        {"season": str(season), "rounds": rounds_meta, "updated_at": now_iso},
    )


def rebuild_seasons_manifest(output_dir: Path = DEFAULT_SITE_DATA_DIR) -> None:
    """Rebuild site/data/results/seasons.json listing all archived seasons."""
    results_dir = output_dir / "results"
    if not results_dir.exists():
        return
    seasons = sorted(
        [d.name for d in results_dir.iterdir() if d.is_dir() and d.name.isdigit()],
        key=int,
        reverse=True,
    )
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_json_atomic(
        results_dir / "seasons.json",
        {
            "seasons": seasons,
            "latest": seasons[0] if seasons else "",
            "updated_at": now_iso,
        },
    )


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def export_latest_race_openf1_charts(
    season: int,
    round_num: int,
    gp_name: str,
    race_start_utc: datetime | None,
    quali_start_utc: datetime | None,
    *,
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    sessions_cache: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Export race position, tyre strategy, and quali speed-trace PNGs for the latest race."""
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    exported: list[dict[str, Any]] = []
    try:
        sessions = sessions_cache if sessions_cache is not None else fetch_sessions(season)
    except OpenF1Error:
        return exported

    if race_start_utc is not None:
        matched_gp = match_openf1_session(sessions, race_start_utc, "gp")
        if matched_gp and matched_gp.get("session_key"):
            sk = int(matched_gp["session_key"])
            try:
                drivers = fetch_drivers(sk)
                laps = fetch_laps(sk)
                positions = fetch_position(sk)
                stints = fetch_stints(sk)
                pos_png = render_position_chart(gp_name, drivers, laps, positions, is_sprint=False)
                if pos_png:
                    cid = f"{season}_r{round_num:02d}_race_positions"
                    title = f"{season} {gp_name} — Race Position Chart"
                    export_chart_png(cid, title, pos_png, output_dir=output_dir, updated_at=now_iso)
                    exported.append({"id": cid, "title": title, "file": f"data/charts/{cid}.png"})
                tyre_png = render_tyre_strategy_chart(gp_name, drivers, stints, is_sprint=False)
                if tyre_png:
                    cid = f"{season}_r{round_num:02d}_tyre_strategy"
                    title = f"{season} {gp_name} — Tyre Strategy"
                    export_chart_png(
                        cid, title, tyre_png, output_dir=output_dir, updated_at=now_iso
                    )
                    exported.append({"id": cid, "title": title, "file": f"data/charts/{cid}.png"})
            except OpenF1Error:
                pass

    if quali_start_utc is not None:
        q_png = build_quali_speed_trace_png(
            season, quali_start_utc, gp_name, sessions_cache=sessions
        )
        if q_png:
            cid = f"{season}_r{round_num:02d}_quali_trace"
            title = f"{season} {gp_name} — Qualifying Speed Trace (P1 vs P2)"
            export_chart_png(cid, title, q_png, output_dir=output_dir, updated_at=now_iso)
            exported.append({"id": cid, "title": title, "file": f"data/charts/{cid}.png"})

    return exported


def backfill_archive(
    start_season: int = 2021,
    end_season: int | None = None,
    *,
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    include_charts: bool = True,
    charts_start_season: int = 2023,
    pace_seconds: float = 1.0,
) -> dict[str, Any]:
    """Paced, resumable backfill of 2021..end_season archive JSONs (+ optional 2023+ charts)."""
    last_yr = end_season or datetime.now(UTC).year
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    exported_rounds = 0
    skipped_rounds = 0
    exported_charts = 0

    for season in range(last_yr, start_season - 1, -1):
        season_dir = output_dir / "results" / str(season)
        season_dir.mkdir(parents=True, exist_ok=True)
        print(f"=== Season {season} ===")

        try:
            sched_raw = fetch_season_schedule(season)
            cal = normalize_jolpica_schedule(sched_raw)
        except F1DataError as exc:
            print(f"  [WARN] Could not fetch schedule for {season}: {exc}")
            continue

        expected_rounds = [int(ev["round"]) for ev in cal.get("events", []) if ev.get("round")]
        missing_rounds = [r for r in expected_rounds if not (season_dir / f"{r}.json").exists()]

        if not missing_rounds:
            print(f"  All {len(expected_rounds)} rounds already exported; skipping Jolpica.")
            skipped_rounds += len(expected_rounds)
        else:
            time.sleep(pace_seconds)
            races_by_r = _fetch_paginated_season(
                season, "results", "Results", pace_seconds=pace_seconds
            )
            time.sleep(pace_seconds)
            qualis_by_r = _fetch_paginated_season(
                season, "qualifying", "QualifyingResults", pace_seconds=pace_seconds
            )
            time.sleep(pace_seconds)
            try:
                sprints_by_r = _fetch_paginated_season(
                    season, "sprint", "SprintResults", pace_seconds=pace_seconds
                )
            except F1DataError:
                sprints_by_r = {}

            max_done = max(races_by_r.keys()) if races_by_r else 0
            for rnd in sorted(races_by_r.keys()):
                target = season_dir / f"{rnd}.json"
                if target.exists():
                    skipped_rounds += 1
                    continue
                is_latest_2026 = season == 2026 and rnd == max_done
                payload = build_round_archive_payload(
                    season,
                    rnd,
                    races_by_r[rnd],
                    qualis_by_r.get(rnd),
                    sprints_by_r.get(rnd),
                    updated_at=now_iso,
                    has_fia=is_latest_2026,
                )
                _write_json_atomic(target, payload)
                exported_rounds += 1
                print(f"  Exported {season} R{rnd:02d} — {payload['race_name']}")

        # Per-round OpenF1 charts for 2023+ (resumable, <= 30 req/min via bot.openf1)
        if include_charts and season >= charts_start_season:
            charts_dir = output_dir / "charts"
            charts_dir.mkdir(parents=True, exist_ok=True)
            ev_by_r = {int(ev["round"]): ev for ev in cal.get("events", []) if ev.get("round")}
            try:
                of1_sessions = fetch_sessions(season)
            except OpenF1Error as exc:
                print(f"  [WARN] OpenF1 sessions unavailable for {season}: {exc}")
                of1_sessions = []

            for rnd in sorted(ev_by_r.keys(), reverse=True):
                r_file = season_dir / f"{rnd}.json"
                if not r_file.exists():
                    continue
                rd = json.loads(r_file.read_text(encoding="utf-8"))
                gp_name = rd.get("race_name") or ""
                pos_id = f"{season}_r{rnd:02d}_race_positions"
                tyre_id = f"{season}_r{rnd:02d}_tyre_strategy"
                pos_path = charts_dir / f"{pos_id}.png"
                tyre_path = charts_dir / f"{tyre_id}.png"

                if _dir_size_bytes(charts_dir) >= ARCHIVE_MAX_CHARTS_BYTES:
                    print("  [CAP] Charts reached 100 MB cap; skipping older rounds.")
                    break

                ev = ev_by_r[rnd]
                gp_dt, has_t = _parse_iso_utc((ev.get("sessions") or {}).get("gp"))
                if not gp_dt or not has_t:
                    continue

                round_charts: list[dict[str, Any]] = list(rd.get("charts") or [])
                existing_ids = {c["id"] for c in round_charts}
                if pos_path.exists() and tyre_path.exists():
                    continue

                matched_gp = match_openf1_session(of1_sessions, gp_dt, "gp")
                if not matched_gp or not matched_gp.get("session_key"):
                    continue
                sk = int(matched_gp["session_key"])
                try:
                    drivers = fetch_drivers(sk)
                    if not pos_path.exists():
                        laps = fetch_laps(sk)
                        positions = fetch_position(sk)
                        png = render_position_chart(gp_name, drivers, laps, positions)
                        if png:
                            _write_bytes_atomic(pos_path, png)
                            exported_charts += 1
                            if pos_id not in existing_ids:
                                round_charts.append(
                                    {
                                        "id": pos_id,
                                        "title": f"{season} {gp_name} — Race Position Chart",
                                        "file": f"data/charts/{pos_id}.png",
                                    }
                                )
                    if not tyre_path.exists():
                        stints = fetch_stints(sk)
                        t_png = render_tyre_strategy_chart(gp_name, drivers, stints)
                        if t_png:
                            _write_bytes_atomic(tyre_path, t_png)
                            exported_charts += 1
                            if tyre_id not in existing_ids:
                                round_charts.append(
                                    {
                                        "id": tyre_id,
                                        "title": f"{season} {gp_name} — Tyre Strategy",
                                        "file": f"data/charts/{tyre_id}.png",
                                    }
                                )
                    if round_charts != rd.get("charts"):
                        rd["charts"] = round_charts
                        _write_json_atomic(r_file, rd)
                        print(
                            f"  Charts exported for {season} R{rnd:02d} ({len(round_charts)} PNGs)"
                        )
                except OpenF1Error:
                    continue

        rebuild_season_index(season, output_dir)

    rebuild_seasons_manifest(output_dir)
    results_bytes = _dir_size_bytes(output_dir / "results")
    charts_bytes = _dir_size_bytes(output_dir / "charts")
    return {
        "exported_rounds": exported_rounds,
        "skipped_rounds": skipped_rounds,
        "exported_charts": exported_charts,
        "results_bytes": results_bytes,
        "charts_bytes": charts_bytes,
    }
