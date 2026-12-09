"""Fixture-backed simulation harness for --simulate '<ISO datetime>'."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot.f1_data import normalize_jolpica_schedule, normalize_sportstimes_calendar
from bot.fia_documents import FIADocument
from bot.formatter import _parse_iso_utc
from bot.openf1_hook import make_openf1_hook
from bot.runner import RunReport, run_poll
from bot.state import BotState, compute_calendar_hashes, make_round_ref

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def _load_fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))
    return data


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
        sim_now = sim_now.replace(tzinfo=UTC)
    sim_now_utc = sim_now.astimezone(UTC)

    schedule = _load_fixture("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)
    base_race_results = _load_fixture("last_race_results.json")
    d_standings = _load_fixture("driver_standings.json")
    c_standings = _load_fixture("constructor_standings.json")
    base_results_list = base_race_results["MRData"]["RaceTable"]["Races"][0]["Results"]

    # --- 2027 Season Rollover Simulation Branch ---
    if sim_now_utc.year >= 2027:
        return _run_2027_rollover_simulation(
            sim_now_utc, schedule, cal_2027, base_race_results, d_standings, c_standings
        )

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
            dt, _ = _parse_iso_utc(
                f"{target_race.get('date')}T{target_race.get('time', '12:00:00Z')}"
            )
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
        last_qualifying=make_round_ref(
            target_season, target_round if (race_finished or not quali_finished) else prev_round
        ),
        last_sprint_qualifying=make_round_ref(
            target_season, target_round if (sprint_finished or not sq_finished) else prev_round
        ),
        last_sprint=make_round_ref(
            target_season, target_round if (race_finished or not sprint_finished) else prev_round
        ),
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
        _build_synthetic_qualifying_from_results(
            target_race, base_results_list, is_sprint_quali=False
        )
        if quali_finished
        else _build_synthetic_qualifying_from_results(
            races[max(0, prev_round - 1)], base_results_list, is_sprint_quali=False
        )
    )
    sim_sq_payload = (
        _build_synthetic_qualifying_from_results(
            target_race, base_results_list, is_sprint_quali=True
        )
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
                "time": [
                    start_date,
                    target_race.get("Qualifying", {}).get("date", start_date),
                    end_date,
                ],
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

    # If simulating the day after the final round at >= 09:00 EAT, seed pending_season_review
    is_post_finale_review = False
    if target_round >= len(races) and race_finished:
        race_dt, _ = _parse_iso_utc(
            f"{target_race.get('date')}T{target_race.get('time', '13:00:00Z')}"
        )
        if race_dt is not None and (sim_now_utc - race_dt).total_seconds() >= 15 * 3600:
            is_post_finale_review = True
            sim_state.last_race = make_round_ref(target_season, target_round)
            sim_state.last_qualifying = make_round_ref(target_season, target_round)
            sim_state.pending_season_review = {
                "season": target_season,
                "trigger_after_utc": sim_now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "total_rounds": len(races),
            }

    def _mock_prev_standings(_year: int | str) -> dict[str, Any]:
        prev = copy.deepcopy(d_standings)
        s_lists = prev.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
        if s_lists:
            for idx, entry in enumerate(s_lists[0].get("DriverStandings", [])):
                pts = float(entry.get("points") or 0)
                delta = -80 if idx == 0 else (45 if idx == 1 else -10)
                entry["points"] = str(max(0, int(pts + delta)))
        return prev

    def _mock_per_round_d(_yr: int | str, _max_r: int) -> list[tuple[int, list[dict[str, Any]]]]:
        s_lists = d_standings.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
        entries = list(s_lists[0].get("DriverStandings", [])) if s_lists else []
        if not entries:
            return []
        half = copy.deepcopy(entries)
        for e in half:
            e["points"] = str(int(float(e.get("points") or 0) * 0.5))
        return [(1, half), (len(races), entries)]

    def _mock_per_round_c(_yr: int | str, _max_r: int) -> list[tuple[int, list[dict[str, Any]]]]:
        c_lists = c_standings.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
        entries = list(c_lists[0].get("ConstructorStandings", [])) if c_lists else []
        if not entries:
            return []
        half = copy.deepcopy(entries)
        for e in half:
            e["points"] = str(int(float(e.get("points") or 0) * 0.5))
        return [(1, half), (len(races), entries)]

    return run_poll(
        force_baseline=False,
        dry_run=True,  # ALWAYS forced True in --simulate
        now=sim_now_utc,
        initial_state_override=sim_state,
        quali_split_delay=0.0,
        enable_stickers_override=is_post_finale_review,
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
        fetch_season_races_qualis_fn=(
            (
                lambda _s, _r: (
                    sim_race_payload["MRData"]["RaceTable"]["Races"],
                    sim_quali_payload["MRData"]["RaceTable"]["Races"],
                )
            )
            if is_post_finale_review
            else None
        ),
        fetch_per_round_standings_fn=_mock_per_round_d if is_post_finale_review else None,
        fetch_per_round_constructor_standings_fn=(
            _mock_per_round_c if is_post_finale_review else None
        ),
        fetch_prev_driver_standings_fn=_mock_prev_standings if is_post_finale_review else None,
    )


def _run_2027_rollover_simulation(
    sim_now_utc: datetime,
    schedule_2026: dict[str, Any],
    cal_2027_raw: dict[str, Any],
    base_race_results: dict[str, Any],
    d_standings_2026: dict[str, Any],
    c_standings_2026: dict[str, Any],
) -> RunReport:
    """Simulate 2027 pre-season testing, Bahrain sprint weekend, and 2026->2027 rollover."""
    cal_2027 = copy.deepcopy(cal_2027_raw)
    for ev in cal_2027.get("events", []):
        ev["tbc"] = False  # Confirmed 2027 schedule for simulation

    # Ensure 2027 Pre-Season Testing event is present (24–26 Feb 2027)
    has_testing = any(
        "testing" in str(ev.get("name", "")).lower() for ev in cal_2027.get("events", [])
    )
    if not has_testing:
        cal_2027["events"].insert(
            0,
            {
                "round": None,
                "name": "Pre-Season Testing",
                "venue": "Sakhir",
                "circuit": "Bahrain International Circuit",
                "circuit_id": "bahrain",
                "start_date": "2027-02-24",
                "end_date": "2027-02-26",
                "is_sprint": False,
                "tbc": False,
                "sessions": {},
            },
        )

    bahrain_ev = next(
        (ev for ev in cal_2027["events"] if ev.get("round") == 1),
        cal_2027["events"][-1],
    )
    gp_start_utc, _ = _parse_iso_utc((bahrain_ev.get("sessions") or {}).get("gp"))
    race_finished = bool(gp_start_utc and (sim_now_utc - gp_start_utc).total_seconds() >= 2 * 3600)

    # Seed end-of-2026 state so 2026->2027 rollover runs cleanly
    cal_hash, cal_struct_hash = compute_calendar_hashes(cal_2027)
    sim_state = BotState(
        active_season="2026",
        posted_fia_docs=[],
        last_race=make_round_ref("2026", 23),
        last_qualifying=make_round_ref("2026", 23),
        calendar_hash=cal_hash,
        calendar_structure_hash=cal_struct_hash,
        pinned_standings_message_id=36,
        last_run=sim_now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )

    # Mock OpenF1 testing Day 1 (24 Feb 2027) + Bahrain FP1 (12 Mar 2027)
    mock_openf1_sessions = [
        {
            "session_key": 202701,
            "session_type": "Testing",
            "session_name": "Day 1",
            "date_start": "2027-02-24T07:00:00+00:00",
            "date_end": "2027-02-24T13:55:00+00:00",
        },
        {
            "session_key": 202702,
            "session_type": "Practice",
            "session_name": "Practice 1",
            "date_start": "2027-03-12T11:30:00+00:00",
            "date_end": "2027-03-12T12:30:00+00:00",
        },
    ]
    mock_drivers = [
        {
            "driver_number": 12,
            "name_acronym": "ANT",
            "full_name": "Kimi ANTONELLI",
            "team_name": "Mercedes",
            "team_colour": "27F4D2",
        },
        {
            "driver_number": 1,
            "name_acronym": "VER",
            "full_name": "Max VERSTAPPEN",
            "team_name": "Red Bull Racing",
            "team_colour": "3671C6",
        },
        {
            "driver_number": 81,
            "name_acronym": "PIA",
            "full_name": "Oscar PIASTRI",
            "team_name": "McLaren",
            "team_colour": "FF8000",
        },
    ]
    mock_laps = [
        {
            "driver_number": 12,
            "lap_number": 1,
            "lap_duration": 90.412,
            "date_start": "2027-02-24T10:00:00+00:00",
        },
        {
            "driver_number": 1,
            "lap_number": 1,
            "lap_duration": 90.588,
            "date_start": "2027-02-24T10:05:00+00:00",
        },
        {
            "driver_number": 81,
            "lap_number": 1,
            "lap_duration": 90.731,
            "date_start": "2027-02-24T10:10:00+00:00",
        },
    ]
    mock_bundles = {
        202701: {"drivers": mock_drivers, "laps": mock_laps, "race_control": []},
        202702: {"drivers": mock_drivers, "laps": mock_laps, "race_control": []},
    }
    openf1_hook = make_openf1_hook(
        sessions_cache=mock_openf1_sessions,
        session_data_cache=mock_bundles,
    )

    # 2027 Bahrain Round 1 race result + 2027 Round 1 standings (only after race finishes)
    bahrain_meta = {
        "season": "2027",
        "round": "1",
        "raceName": "Bahrain Grand Prix",
        "date": "2027-03-14",
        "Circuit": {
            "circuitId": "bahrain",
            "circuitName": "Bahrain International Circuit",
            "Location": {"locality": "Sakhir", "country": "Bahrain"},
        },
    }
    sim_race_2027 = (
        _build_simulated_race_results(bahrain_meta, base_race_results)
        if race_finished
        else {"MRData": {"RaceTable": {"season": "2027", "Races": []}}}
    )
    d_stand_2027 = copy.deepcopy(d_standings_2026)
    d_stand_2027["MRData"]["StandingsTable"]["season"] = "2027"
    d_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["season"] = "2027"
    d_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["round"] = "1"

    c_stand_2027 = copy.deepcopy(c_standings_2026)
    c_stand_2027["MRData"]["StandingsTable"]["season"] = "2027"
    c_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["season"] = "2027"
    c_stand_2027["MRData"]["StandingsTable"]["StandingsLists"][0]["round"] = "1"

    # 2027 car map: Car 12 known, Car 99 unknown -> must display "Car 99" (never 2026!)
    car_map_2027 = {"12": "Kimi Antonelli", "1": "Max Verstappen"}
    mock_fia_docs = (
        [
            FIADocument(
                title="Infringement - Car 12 & Car 99 - Track Limits",
                grand_prix="2027 Bahrain Grand Prix",
                doc_number="42",
                published="14.03.27 19:30 CET",
                pdf_url="https://www.fia.com/mock/2027_bahrain_doc42.pdf",
            )
        ]
        if race_finished
        else []
    )

    return run_poll(
        force_baseline=False,
        dry_run=True,
        now=sim_now_utc,
        initial_state_override=sim_state,
        quali_split_delay=0.0,
        enable_stickers_override=False,
        skip_calendar_change_check=True,
        respect_source_gates=False,
        fetch_schedule_fn=lambda _: schedule_2026,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: car_map_2027,
        fetch_openf1_car_map_fn=lambda _: car_map_2027,
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: sim_race_2027,
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: d_stand_2027 if race_finished else d_standings_2026,
        fetch_constructor_standings_fn=lambda: c_stand_2027 if race_finished else c_standings_2026,
        fetch_fia_docs_fn=lambda **_: mock_fia_docs,
        build_position_chart_fn=lambda *a, **kw: None,
        build_quali_speed_chart_fn=lambda *a, **kw: None,
        build_track_map_fn=lambda *a, **kw: None,
        fetch_per_round_standings_fn=lambda *a, **kw: [],
        fetch_season_races_qualis_fn=lambda *a, **kw: ([], []),
        openf1_hook_fn=openf1_hook,
    )
