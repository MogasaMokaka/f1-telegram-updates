"""Fixture-backed simulation harness for --simulate '<ISO datetime>'."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from bot.f1_data import normalize_jolpica_schedule, normalize_sportstimes_calendar
from bot.formatter import _parse_iso_utc
from bot.runner import RunReport, run_poll
from bot.state import BotState, compute_calendar_hashes, make_round_ref

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _build_synthetic_qualifying_from_results(
    race_meta: dict[str, Any],
    base_results: list[dict[str, Any]],
    *,
    is_sprint_quali: bool = False,
) -> dict[str, Any]:
    """Build realistic 20-driver qualifying fixture data from real driver/team fixtures."""
    q_rows: list[dict[str, Any]] = []
    for idx, item in enumerate(base_results[:20], start=1):
        base_sec = 92.100 + idx * 0.145
        q1 = f"1:{base_sec - 60:.3f}"
        row: dict[str, Any] = {
            "position": str(idx),
            "Driver": copy.deepcopy(item["Driver"]),
            "Constructor": copy.deepcopy(item["Constructor"]),
            "Q1": q1,
        }
        if idx <= 15:
            row["Q2"] = f"1:{base_sec - 60 - 0.350:.3f}"
        if idx <= 10:
            row["Q3"] = f"1:{base_sec - 60 - 0.720:.3f}"
        q_rows.append(row)

    key = "SprintQualifyingResults" if is_sprint_quali else "QualifyingResults"
    return {
        "MRData": {
            "RaceTable": {
                "season": str(race_meta.get("season", "2026")),
                "round": str(race_meta.get("round", "2")),
                "Races": [
                    {
                        "season": str(race_meta.get("season", "2026")),
                        "round": str(race_meta.get("round", "2")),
                        "raceName": str(race_meta.get("raceName", "Chinese Grand Prix")),
                        "date": str(race_meta.get("date", "2026-03-14")),
                        key: q_rows,
                    }
                ],
            }
        }
    }


def _build_synthetic_sprint_from_results(
    race_meta: dict[str, Any],
    base_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build realistic Sprint results fixture with grid/position deltas for Movers."""
    sprint_rows: list[dict[str, Any]] = []
    points_map = {1: "8", 2: "7", 3: "6", 4: "5", 5: "4", 6: "3", 7: "2", 8: "1"}
    for idx, item in enumerate(base_results[:16], start=1):
        row = copy.deepcopy(item)
        row["position"] = str(idx)
        row["positionText"] = str(idx)
        row["points"] = points_map.get(idx, "0")
        row["laps"] = "19"
        row["status"] = "Finished"
        row["Time"] = {"time": "28:14.220" if idx == 1 else f"+{idx * 0.842:.3f}"}
        sprint_rows.append(row)

    return {
        "MRData": {
            "RaceTable": {
                "season": str(race_meta.get("season", "2026")),
                "round": str(race_meta.get("round", "2")),
                "Races": [
                    {
                        "season": str(race_meta.get("season", "2026")),
                        "round": str(race_meta.get("round", "2")),
                        "raceName": str(race_meta.get("raceName", "Chinese Grand Prix")),
                        "date": str(race_meta.get("date", "2026-03-14")),
                        "SprintResults": sprint_rows,
                    }
                ],
            }
        }
    }


def _build_simulated_race_results(
    race_meta: dict[str, Any],
    base_results_payload: dict[str, Any],
) -> dict[str, Any]:
    """Reuse real driver/team classification fixture stamped with the simulated GP metadata."""
    payload = copy.deepcopy(base_results_payload)
    race = payload["MRData"]["RaceTable"]["Races"][0]
    race["season"] = str(race_meta.get("season", race["season"]))
    race["round"] = str(race_meta.get("round", race["round"]))
    race["raceName"] = str(race_meta.get("raceName", race["raceName"]))
    race["date"] = str(race_meta.get("date", race["date"]))
    if "Circuit" in race_meta:
        race["Circuit"] = copy.deepcopy(race_meta["Circuit"])
    payload["MRData"]["RaceTable"]["season"] = race["season"]
    payload["MRData"]["RaceTable"]["round"] = race["round"]
    return payload


def run_simulation(iso_datetime: str) -> RunReport:
    """Run --run at a simulated ISO timestamp using saved fixtures, with dry_run forced True."""
    sim_now = datetime.fromisoformat(iso_datetime.strip().replace("Z", "+00:00"))
    if sim_now.tzinfo is None:
        sim_now = sim_now.replace(tzinfo=timezone.utc)
    sim_now_utc = sim_now.astimezone(timezone.utc)

    schedule = _load_fixture("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)
    base_race_results = _load_fixture("last_race_results.json")
    d_standings = _load_fixture("driver_standings.json")
    c_standings = _load_fixture("constructor_standings.json")
    base_results_list = base_race_results["MRData"]["RaceTable"]["Races"][0]["Results"]

    # Find the race weekend relevant to sim_now_utc
    races = schedule["MRData"]["RaceTable"]["Races"]
    target_race = races[1]  # default: Round 2 (Chinese GP, Sprint weekend)
    for r in races:
        r_date = r.get("date", "")
        if r_date:
            gp_dt, _ = _parse_iso_utc(f"{r_date}T{r.get('time', '12:00:00Z')}")
            if gp_dt and abs((gp_dt - sim_now_utc).days) <= 5:
                target_race = r
                break

    target_round = int(target_race["round"])
    target_season = str(target_race["season"])
    prev_round = max(1, target_round - 1)

    # Determine which sessions of target_race have already finished by sim_now_utc
    def _session_finished(key: str, duration_hours: float = 1.5) -> bool:
        if key == "gp":
            dt, _ = _parse_iso_utc(f"{target_race.get('date')}T{target_race.get('time', '12:00:00Z')}")
        else:
            sess = target_race.get(key)
            if not isinstance(sess, dict):
                return False
            dt, _ = _parse_iso_utc(f"{sess.get('date')}T{sess.get('time', '12:00:00Z')}")
        if not dt:
            return False
        return (sim_now_utc - dt).total_seconds() >= duration_hours * 3600

    quali_finished = _session_finished("Qualifying", 1.2)
    sq_finished = _session_finished("SprintQualifying", 1.0)
    sprint_finished = _session_finished("Sprint", 1.0)
    race_finished = _session_finished("gp", 2.0)

    # Seed state right before the simulated moment's newly completed sessions
    active_cal = normalize_jolpica_schedule(schedule)
    cal_hash, cal_struct_hash = compute_calendar_hashes(active_cal)

    sim_state = BotState(
        posted_fia_docs=[],
        last_race=make_round_ref(target_season, prev_round),
        last_qualifying=make_round_ref(target_season, target_round if (race_finished or not quali_finished) else prev_round),
        last_sprint_qualifying=make_round_ref(target_season, target_round if (sprint_finished or not sq_finished) else prev_round),
        last_sprint=make_round_ref(target_season, target_round if (race_finished or not sprint_finished) else prev_round),
        calendar_hash=cal_hash,
        calendar_structure_hash=cal_struct_hash,
        pinned_standings_message_id=36,
        last_run=sim_now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )

    sim_race_payload = (
        _build_simulated_race_results(target_race, base_race_results)
        if race_finished
        else _build_simulated_race_results(races[max(0, prev_round - 1)], base_race_results)
    )
    sim_quali_payload = (
        _build_synthetic_qualifying_from_results(target_race, base_results_list, is_sprint_quali=False)
        if quali_finished
        else _build_synthetic_qualifying_from_results(races[max(0, prev_round - 1)], base_results_list, is_sprint_quali=False)
    )
    sim_sq_payload = (
        _build_synthetic_qualifying_from_results(target_race, base_results_list, is_sprint_quali=True)
        if sq_finished
        else None
    )
    sim_sprint_payload = (
        _build_synthetic_sprint_from_results(target_race, base_results_list)
        if sprint_finished
        else {"MRData": {"RaceTable": {"Races": []}}}
    )

    # Sample Open-Meteo weather fixture for Thursday simulations
    def _mock_weather(lat: float, lon: float, start_date: str, end_date: str) -> dict[str, Any]:
        return {
            "daily": {
                "time": [start_date, target_race.get("Qualifying", {}).get("date", start_date), end_date],
                "temperature_2m_max": [19.4, 21.2, 22.8],
                "temperature_2m_min": [10.1, 11.5, 12.3],
                "precipitation_probability_max": [20, 45, 15],
                "wind_speed_10m_max": [18.5, 24.0, 16.2],
            }
        }

    def _mock_history(circuit_id: str, prev_season: int) -> dict[str, Any]:
        return {
            "season": prev_season,
            "winner": "Oscar Piastri (McLaren)",
            "pole": "Oscar Piastri (McLaren)",
        }

    return run_poll(
        force_baseline=False,
        dry_run=True,  # ALWAYS forced True in --simulate
        now=sim_now_utc,
        initial_state_override=sim_state,
        quali_split_delay=0.0,
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: sim_race_payload,
        fetch_qualifying_fn=lambda: sim_quali_payload,
        fetch_sprint_qualifying_fn=lambda: sim_sq_payload,
        fetch_sprint_fn=lambda: sim_sprint_payload,
        fetch_driver_standings_fn=lambda: d_standings,
        fetch_constructor_standings_fn=lambda: c_standings,
        fetch_history_fn=_mock_history,
        fetch_weather_fn=_mock_weather,
        fetch_fia_docs_fn=lambda **_: [],
    )
