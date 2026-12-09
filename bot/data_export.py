"""Static JSON data export (site/data/*.json) and full-season statistics computation."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot.formatter import (
    DNF_POSITION_CODES,
    EAT_TZ,
    _as_normalized_calendar,
    _event_end_utc,
    _format_driver_code,
    _format_driver_full_name,
    _full_team_name,
    _parse_iso_utc,
)

DEFAULT_SITE_DATA_DIR = Path(__file__).resolve().parent.parent / "site" / "data"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".export_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _is_dnf_result(item: dict[str, Any]) -> bool:
    pos_text = str(item.get("positionText") or "").strip().upper()
    if pos_text in DNF_POSITION_CODES:
        return True
    if pos_text.isdigit():
        return False
    status = str(item.get("status") or "").strip().lower()
    if status == "finished" or status.startswith("+") or "lap" in status:
        return False
    return bool(pos_text or status)


def _format_sessions_utc_eat(sessions: dict[str, str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for key, iso_val in sessions.items():
        dt_utc, has_time = _parse_iso_utc(iso_val)
        if dt_utc is None:
            continue
        if has_time:
            out[key] = {
                "utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "eat": dt_utc.astimezone(EAT_TZ).strftime("%Y-%m-%dT%H:%M:%S+03:00"),
            }
        else:
            date_s = dt_utc.strftime("%Y-%m-%d")
            out[key] = {"utc": date_s, "eat": date_s}
    return out


def compute_season_stats(
    season_races: list[dict[str, Any]],
    season_qualis: list[dict[str, Any]],
    driver_standings_data: dict[str, Any] | None = None,
    constructor_standings_data: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Compute wins, poles, podiums, DNFs per driver and wins/podiums/poles per team."""
    drv_stats: dict[str, dict[str, Any]] = {}
    team_stats: dict[str, dict[str, Any]] = {}

    pts_by_drv: dict[str, float] = {}
    if driver_standings_data:
        d_lists = (
            driver_standings_data.get("MRData", {})
            .get("StandingsTable", {})
            .get("StandingsLists", [])
        )
        if d_lists:
            for e in d_lists[0].get("DriverStandings", []):
                did = str((e.get("Driver") or {}).get("driverId") or "")
                if did:
                    pts_by_drv[did] = float(e.get("points") or 0)

    pts_by_team: dict[str, float] = {}
    if constructor_standings_data:
        c_lists = (
            constructor_standings_data.get("MRData", {})
            .get("StandingsTable", {})
            .get("StandingsLists", [])
        )
        if c_lists:
            for e in c_lists[0].get("ConstructorStandings", []):
                cid = str((e.get("Constructor") or {}).get("constructorId") or "")
                if cid:
                    pts_by_team[cid] = float(e.get("points") or 0)

    def _ensure_drv(drv: dict[str, Any], team_name: str) -> dict[str, Any]:
        did = str(drv.get("driverId") or "")
        if did not in drv_stats:
            drv_stats[did] = {
                "driver_id": did,
                "code": _format_driver_code(drv),
                "name": _format_driver_full_name(drv),
                "team": _full_team_name(team_name),
                "wins": 0,
                "poles": 0,
                "podiums": 0,
                "dnfs": 0,
                "points": pts_by_drv.get(did, 0.0),
            }
        else:
            drv_stats[did]["team"] = _full_team_name(team_name)
        return drv_stats[did]

    def _ensure_team(con: dict[str, Any]) -> dict[str, Any]:
        cid = str(con.get("constructorId") or "")
        cname = _full_team_name(str(con.get("name") or cid or "Unknown"))
        if cid not in team_stats:
            team_stats[cid] = {
                "constructor_id": cid,
                "name": cname,
                "wins": 0,
                "podiums": 0,
                "poles": 0,
                "dnfs": 0,
                "points": pts_by_team.get(cid, 0.0),
            }
        return team_stats[cid]

    for race in season_races:
        for item in race.get("Results", []):
            drv = item.get("Driver") or {}
            con = item.get("Constructor") or {}
            did = str(drv.get("driverId") or "")
            cid = str(con.get("constructorId") or "")
            if not did:
                continue
            drec = _ensure_drv(drv, str(con.get("name") or "Unknown"))
            trec = _ensure_team(con) if cid else None
            pos_s = str(item.get("position") or "")
            if pos_s == "1":
                drec["wins"] += 1
                if trec is not None:
                    trec["wins"] += 1
            if pos_s in ("1", "2", "3"):
                drec["podiums"] += 1
                if trec is not None:
                    trec["podiums"] += 1
            if _is_dnf_result(item):
                drec["dnfs"] += 1
                if trec is not None:
                    trec["dnfs"] += 1

    for quali in season_qualis:
        for item in quali.get("QualifyingResults", []):
            if str(item.get("position") or "") != "1":
                continue
            drv = item.get("Driver") or {}
            con = item.get("Constructor") or {}
            did = str(drv.get("driverId") or "")
            cid = str(con.get("constructorId") or "")
            if did:
                drec = _ensure_drv(drv, str(con.get("name") or "Unknown"))
                drec["poles"] += 1
            if cid:
                trec = _ensure_team(con)
                trec["poles"] += 1

    drivers_list = sorted(
        drv_stats.values(),
        key=lambda d: (-d["wins"], -d["podiums"], -d["poles"], -d["points"], d["code"]),
    )
    teams_list = sorted(
        team_stats.values(),
        key=lambda t: (-t["wins"], -t["podiums"], -t["poles"], -t["points"], t["name"]),
    )
    return {"drivers": drivers_list, "teams": teams_list}


def build_standings_export(
    driver_standings_data: dict[str, Any] | None,
    constructor_standings_data: dict[str, Any] | None,
    updated_at: str,
) -> dict[str, Any] | None:
    """Build compact standings.json payload."""
    d_lists = (
        (driver_standings_data or {})
        .get("MRData", {})
        .get("StandingsTable", {})
        .get("StandingsLists", [])
    )
    c_lists = (
        (constructor_standings_data or {})
        .get("MRData", {})
        .get("StandingsTable", {})
        .get("StandingsLists", [])
    )
    if not d_lists and not c_lists:
        return None

    meta = d_lists[0] if d_lists else c_lists[0]
    drivers_out: list[dict[str, Any]] = []
    if d_lists:
        for e in d_lists[0].get("DriverStandings", []):
            drv = e.get("Driver") or {}
            cons = e.get("Constructors") or []
            team = _full_team_name(str(cons[-1].get("name") or "Unknown")) if cons else "Unknown"
            drivers_out.append(
                {
                    "position": int(e["position"]) if str(e.get("position", "")).isdigit() else 0,
                    "driver_id": str(drv.get("driverId") or ""),
                    "code": _format_driver_code(drv),
                    "name": _format_driver_full_name(drv),
                    "team": team,
                    "points": float(e.get("points") or 0),
                    "wins": int(e.get("wins") or 0),
                }
            )

    constructors_out: list[dict[str, Any]] = []
    if c_lists:
        for e in c_lists[0].get("ConstructorStandings", []):
            con = e.get("Constructor") or {}
            constructors_out.append(
                {
                    "position": int(e["position"]) if str(e.get("position", "")).isdigit() else 0,
                    "constructor_id": str(con.get("constructorId") or ""),
                    "name": _full_team_name(str(con.get("name") or "Unknown")),
                    "points": float(e.get("points") or 0),
                    "wins": int(e.get("wins") or 0),
                }
            )

    return {
        "season": str(meta.get("season") or ""),
        "round": int(meta["round"]) if str(meta.get("round", "")).isdigit() else None,
        "drivers": drivers_out,
        "constructors": constructors_out,
        "updated_at": updated_at,
    }


def build_last_race_export(
    last_race_data: dict[str, Any] | None,
    last_quali_data: dict[str, Any] | None,
    last_sprint_data: dict[str, Any] | None,
    updated_at: str,
) -> dict[str, Any] | None:
    """Build compact last_race.json payload (results, quali, sprint if same round)."""
    races = (last_race_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return None
    race = races[0]
    season = str(race.get("season") or "")
    rnd = str(race.get("round") or "")
    circuit = race.get("Circuit") or {}
    loc = circuit.get("Location") or {}

    results_out: list[dict[str, Any]] = []
    for item in race.get("Results", []):
        drv = item.get("Driver") or {}
        con = item.get("Constructor") or {}
        fl = item.get("FastestLap")
        is_fl = isinstance(fl, dict) and str(fl.get("rank")) == "1"
        results_out.append(
            {
                "position": int(item["position"]) if str(item.get("position", "")).isdigit() else 0,
                "position_text": str(item.get("positionText") or ""),
                "code": _format_driver_code(drv),
                "name": _format_driver_full_name(drv),
                "team": _full_team_name(str(con.get("name") or "Unknown")),
                "grid": int(item["grid"]) if str(item.get("grid", "")).isdigit() else 0,
                "laps": int(item["laps"]) if str(item.get("laps", "")).isdigit() else 0,
                "status": str(item.get("status") or ""),
                "time": str((item.get("Time") or {}).get("time") or ""),
                "points": float(item.get("points") or 0),
                "fastest_lap": is_fl,
            }
        )

    quali_out: list[dict[str, Any]] | None = None
    q_races = (last_quali_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if (
        q_races
        and str(q_races[0].get("season") or "") == season
        and str(q_races[0].get("round") or "") == rnd
    ):
        quali_out = [
            {
                "position": int(q["position"]) if str(q.get("position", "")).isdigit() else 0,
                "code": _format_driver_code(q.get("Driver") or {}),
                "name": _format_driver_full_name(q.get("Driver") or {}),
                "team": _full_team_name(str((q.get("Constructor") or {}).get("name") or "")),
                "q1": str(q.get("Q1") or ""),
                "q2": str(q.get("Q2") or ""),
                "q3": str(q.get("Q3") or ""),
            }
            for q in q_races[0].get("QualifyingResults", [])
        ]

    sprint_out: list[dict[str, Any]] | None = None
    sp_races = (last_sprint_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if (
        sp_races
        and str(sp_races[0].get("season") or "") == season
        and str(sp_races[0].get("round") or "") == rnd
    ):
        sprint_out = [
            {
                "position": int(s["position"]) if str(s.get("position", "")).isdigit() else 0,
                "code": _format_driver_code(s.get("Driver") or {}),
                "name": _format_driver_full_name(s.get("Driver") or {}),
                "team": _full_team_name(str((s.get("Constructor") or {}).get("name") or "")),
                "status": str(s.get("status") or ""),
                "time": str((s.get("Time") or {}).get("time") or ""),
                "points": float(s.get("points") or 0),
            }
            for s in sp_races[0].get("SprintResults", [])
        ]

    return {
        "season": season,
        "round": int(rnd) if rnd.isdigit() else None,
        "race_name": str(race.get("raceName") or ""),
        "date": str(race.get("date") or ""),
        "circuit": {
            "id": str(circuit.get("circuitId") or ""),
            "name": str(circuit.get("circuitName") or ""),
            "locality": str(loc.get("locality") or ""),
            "country": str(loc.get("country") or ""),
        },
        "results": results_out,
        "qualifying": quali_out,
        "sprint": sprint_out,
        "updated_at": updated_at,
    }


def build_calendar_and_next_exports(
    calendar_data: dict[str, Any] | None,
    now_utc: datetime,
    updated_at: str,
    *,
    season_races: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Build calendar.json and next.json (sessions in UTC and EAT, plus winners on past rounds)."""
    if not calendar_data:
        return None, None
    cal = _as_normalized_calendar(calendar_data)
    events_raw = cal.get("events") or []
    if not events_raw:
        return None, None

    season_str = str(cal.get("season") or "")
    winners_by_round: dict[int, tuple[str, str]] = {}
    for r in season_races or []:
        if str(r.get("season") or "") != season_str:
            continue
        rn_s = str(r.get("round") or "")
        results = r.get("Results") or []
        if rn_s.isdigit() and results:
            w = results[0]
            w_name = _format_driver_full_name(w.get("Driver") or {})
            w_team = _full_team_name(str((w.get("Constructor") or {}).get("name") or ""))
            winners_by_round[int(rn_s)] = (w_name, w_team)

    events_out: list[dict[str, Any]] = []
    next_event_out: dict[str, Any] | None = None
    for ev in events_raw:
        rnd_val = ev.get("round")
        winner_info = winners_by_round.get(int(rnd_val)) if rnd_val is not None else None
        ev_item: dict[str, Any] = {
            "round": rnd_val,
            "name": str(ev.get("name") or ""),
            "venue": str(ev.get("venue") or ""),
            "circuit": str(ev.get("circuit") or ""),
            "start_date": ev.get("start_date"),
            "end_date": ev.get("end_date"),
            "is_sprint": bool(ev.get("is_sprint")),
            "tbc": bool(ev.get("tbc")),
            "sessions": _format_sessions_utc_eat(ev.get("sessions") or {}),
        }
        if winner_info is not None:
            ev_item["winner"] = winner_info[0]
            ev_item["winner_team"] = winner_info[1]
        events_out.append(ev_item)
        if next_event_out is None:
            end_dt = _event_end_utc(ev)
            if end_dt is not None and end_dt >= now_utc:
                next_event_out = ev_item

    cal_payload = {
        "season": season_str,
        "events": events_out,
        "updated_at": updated_at,
    }
    next_payload = {
        "season": season_str,
        "event": next_event_out,
        "updated_at": updated_at,
    }
    return cal_payload, next_payload


def export_site_data(
    *,
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    now_utc: datetime | None = None,
    driver_standings_data: dict[str, Any] | None = None,
    constructor_standings_data: dict[str, Any] | None = None,
    last_race_data: dict[str, Any] | None = None,
    last_quali_data: dict[str, Any] | None = None,
    last_sprint_data: dict[str, Any] | None = None,
    calendar_data: dict[str, Any] | None = None,
    season_races: list[dict[str, Any]] | None = None,
    season_qualis: list[dict[str, Any]] | None = None,
    season_label: str | int | None = None,
) -> list[str]:
    """Write updated site/data/*.json files atomically; return list of filenames written."""
    now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    updated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    written: list[str] = []

    standings_payload = build_standings_export(
        driver_standings_data, constructor_standings_data, updated_at
    )
    if standings_payload is not None:
        _write_json_atomic(output_dir / "standings.json", standings_payload)
        written.append("standings.json")

    last_race_payload = build_last_race_export(
        last_race_data, last_quali_data, last_sprint_data, updated_at
    )
    if last_race_payload is not None:
        _write_json_atomic(output_dir / "last_race.json", last_race_payload)
        written.append("last_race.json")

    cal_payload, next_payload = build_calendar_and_next_exports(
        calendar_data, now, updated_at, season_races=season_races
    )
    if cal_payload is not None:
        _write_json_atomic(output_dir / "calendar.json", cal_payload)
        written.append("calendar.json")
    if next_payload is not None:
        _write_json_atomic(output_dir / "next.json", next_payload)
        written.append("next.json")

    if season_races:
        stats = compute_season_stats(
            season_races,
            season_qualis or [],
            driver_standings_data,
            constructor_standings_data,
        )
        s_str = str(season_label or (standings_payload or {}).get("season") or "")
        stats_payload = {
            "season": s_str,
            "rounds_completed": len(season_races),
            "drivers": stats["drivers"],
            "teams": stats["teams"],
            "updated_at": updated_at,
        }
        _write_json_atomic(output_dir / "season_stats.json", stats_payload)
        written.append("season_stats.json")

    return written
