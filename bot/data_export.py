"""Static JSON data export (site/data/*.json) and full-season statistics computation."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot.extras import extract_penalty_points_from_pdf
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    _extract_stewards_fields,
    enrich_car_numbers,
    extract_deleted_lap_rows,
    extract_pdf_text,
    what_it_means_from_decision,
)
from bot.formatter import (
    EAT_TZ,
    SESSION_FULL_LABELS,
    _as_normalized_calendar,
    _event_end_utc,
    _format_driver_code,
    _format_driver_full_name,
    _full_team_name,
    _parse_iso_utc,
)
from bot.formatter_base import classify_dnf, is_classified_finish, is_dnf_result
from bot.names import normalize_driver_name

DEFAULT_SITE_DATA_DIR = Path(__file__).resolve().parent.parent / "site" / "data"


def compute_payload_version(payload: dict[str, Any]) -> str:
    """Compute a deterministic 16-char SHA-256 content hash excluding metadata keys."""
    stripped = {k: v for k, v in payload.items() if k not in ("version", "updated_at")}
    raw = json.dumps(stripped, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _write_json_atomic(
    path: Path,
    payload: dict[str, Any],
    *,
    force_write: bool = False,
) -> bool:
    """Stamp payload with content-hash 'version' + 'updated_at' and write atomically.

    Returns True if the file was written/updated, False if skipped because version was unchanged.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    stamped = dict(payload)
    if not stamped.get("updated_at"):
        stamped["updated_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    version = compute_payload_version(stamped)
    stamped["version"] = version

    if not force_write and path.exists():
        with contextlib.suppress(Exception):
            existing = json.loads(path.read_text(encoding="utf-8"))
            if (
                isinstance(existing, dict)
                and existing.get("version") == version
                and existing.get("updated_at")
            ):
                return False

    content = json.dumps(stamped, indent=2, ensure_ascii=False) + "\n"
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
    return True


def rebuild_site_manifest(
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    *,
    updated_at: str | None = None,
    stamp_missing: bool = False,
) -> dict[str, Any]:
    """Build site/data/manifest.json listing every exported JSON file and its content version."""
    now_iso = updated_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    files_map: dict[str, str] = {}
    if output_dir.exists():
        for json_path in sorted(output_dir.rglob("*.json")):
            rel = json_path.relative_to(output_dir).as_posix()
            if rel == "manifest.json":
                continue
            try:
                loaded = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(loaded, dict):
                continue
            ver = loaded.get("version")
            if not ver:
                ver = compute_payload_version(loaded)
                if stamp_missing:
                    _write_json_atomic(json_path, loaded, force_write=True)
            files_map[rel] = str(ver)

    manifest_payload: dict[str, Any] = {
        "files": files_map,
        "updated_at": now_iso,
    }
    manifest_payload["version"] = compute_payload_version(manifest_payload)
    _write_json_atomic(output_dir / "manifest.json", manifest_payload)
    return manifest_payload


def _is_dnf_result(item: dict[str, Any]) -> bool:
    return is_dnf_result(item)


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
                "starts": 0,
                "wins": 0,
                "poles": 0,
                "podiums": 0,
                "dnfs": 0,
                "classified_retirements": 0,
                "points": pts_by_drv.get(did, 0.0),
                "_grids": [],
                "_finishes": [],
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
                "starts": 0,
                "wins": 0,
                "podiums": 0,
                "poles": 0,
                "dnfs": 0,
                "classified_retirements": 0,
                "points": pts_by_team.get(cid, 0.0),
                "_grids": [],
                "_finishes": [],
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
            status_low = str(item.get("status") or "").strip().lower()
            pos_text = str(item.get("positionText") or "").strip().upper()
            did_start = pos_text != "W" and status_low not in {
                "did not start",
                "withdrew",
                "illness",
            }
            if did_start:
                drec["starts"] += 1
                if trec is not None:
                    trec["starts"] += 1

            grid_s = str(item.get("grid") or "").strip()
            if grid_s.isdigit() and int(grid_s) > 0:
                g_i = int(grid_s)
                drec["_grids"].append(g_i)
                if trec is not None:
                    trec["_grids"].append(g_i)

            pos_s = str(item.get("position") or "").strip()
            if pos_s == "1":
                drec["wins"] += 1
                if trec is not None:
                    trec["wins"] += 1
            if pos_s in ("1", "2", "3"):
                drec["podiums"] += 1
                if trec is not None:
                    trec["podiums"] += 1

            if is_classified_finish(item) and pos_s.isdigit() and int(pos_s) > 0:
                p_i = int(pos_s)
                drec["_finishes"].append(p_i)
                if trec is not None:
                    trec["_finishes"].append(p_i)

            is_dnf, is_class_ret = classify_dnf(item)
            if is_dnf:
                drec["dnfs"] += 1
                if trec is not None:
                    trec["dnfs"] += 1
                if is_class_ret:
                    drec["classified_retirements"] += 1
                    if trec is not None:
                        trec["classified_retirements"] += 1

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

    def _finalize(rec: dict[str, Any]) -> dict[str, Any]:
        grids = rec.pop("_grids", [])
        finishes = rec.pop("_finishes", [])
        rec["avg_grid"] = round(sum(grids) / len(grids), 2) if grids else None
        rec["avg_finish"] = round(sum(finishes) / len(finishes), 2) if finishes else None
        rec["best_finish"] = min(finishes) if finishes else None
        return rec

    drivers_list = sorted(
        [_finalize(d) for d in drv_stats.values()],
        key=lambda d: (-d["wins"], -d["podiums"], -d["poles"], -d["points"], d["code"]),
    )
    teams_list = sorted(
        [_finalize(t) for t in team_stats.values()],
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


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".chart_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def _infer_fia_session(title: str, fields: dict[str, str]) -> str:
    raw = (fields.get("session") or title or "").lower()
    if "sprint qualifying" in raw or "sprint shootout" in raw or "sq" in raw.split():
        return "Sprint Qualifying"
    if "sprint" in raw:
        return "Sprint"
    if "qualifying" in raw or "quali" in raw:
        return "Qualifying"
    if "practice 3" in raw or "fp3" in raw or "p3" in raw.split():
        return "FP3"
    if "practice 2" in raw or "fp2" in raw or "p2" in raw.split():
        return "FP2"
    if "practice 1" in raw or "fp1" in raw or "p1" in raw.split():
        return "FP1"
    if "race" in raw or "starting grid" in raw or "championship points" in raw:
        return "Race"
    return "Weekend"


def _classify_fia_category(title: str) -> str:
    tl = title.lower()
    if "summons" in tl:
        return "summons"
    if any(k in tl for k in ("infringement", "decision", "penalty", "penalties", "deleted lap")):
        return "penalties"
    if any(k in tl for k in ("classification", "starting grid", "championship points")):
        return "classifications"
    return "notes"


def _review_summary_for_export(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
    docs: list[FIADocument],
    season: str | None,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] | None,
    constructors_by_season: Callable[[str], list[dict[str, Any]] | None] | None,
) -> dict[str, Any] | None:
    """review_decision_summary plus context: reviewed doc's Decision, same-season standings."""
    from bot.fia_documents import build_review_context, review_decision_summary, reviewed_doc_number

    if not extract_rulings_present(text):
        return None
    reviewed_text = None
    num = reviewed_doc_number(doc)
    if num and download_pdf_fn is not None:
        ref = next(
            (x for x in docs if x.doc_number == num and x.grand_prix == doc.grand_prix), None
        )
        if ref is not None:
            with contextlib.suppress(Exception):
                reviewed_text = extract_pdf_text(download_pdf_fn(ref.pdf_url)[0])
    constructors = constructors_by_season(season) if (constructors_by_season and season) else None
    ctx = build_review_context(reviewed_text, constructors)
    return review_decision_summary(
        doc,
        text,
        car_map,
        reviewed_decision=str(ctx.get("reviewed_decision") or ""),
        constructors=constructors,
    )


def extract_rulings_present(text: str) -> bool:
    from bot.fia_documents import extract_rulings

    return bool(extract_rulings(text))


def load_season_constructors(
    season: str | None, output_dir: Path = DEFAULT_SITE_DATA_DIR
) -> list[dict[str, Any]] | None:
    """Constructors' standings of exactly this season from site/data (never another season)."""
    if not season or not str(season).isdigit():
        return None
    path = output_dir / "standings" / f"{season}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if str(data.get("season") or "") != str(season):
        return None
    rows = data.get("constructors")
    return rows if isinstance(rows, list) and rows else None


def build_fia_export(
    fia_docs: list[FIADocument] | None,
    updated_at: str,
    *,
    limit: int = 25,
    car_map: dict[str, str] | None = None,
    car_map_season: str | None = None,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] | None = None,
    constructors_by_season: Callable[[str], list[dict[str, Any]] | None] | None = None,
) -> dict[str, Any] | None:
    """Build site/data/fia.json with rich PDF summary fields for the latest weekend."""
    if not fia_docs:
        return None
    from bot.fia_documents import infer_fia_doc_season, infer_fia_docs_season

    latest_gp = fia_docs[0].grand_prix
    filtered = [d for d in fia_docs if d.grand_prix == latest_gp][:limit]
    fia_season = infer_fia_docs_season(filtered) or ""
    if not fia_season:
        m_yr = re.search(r"\b(20\d{2})\b", latest_gp)
        if m_yr:
            fia_season = m_yr.group(1)
        elif updated_at and len(updated_at) >= 4 and updated_at[:4].isdigit():
            fia_season = updated_at[:4]

    items: list[dict[str, Any]] = []

    for d in filtered:
        cat = _classify_fia_category(d.title)
        doc_season = infer_fia_doc_season(d) or fia_season
        effective_car_map = (
            car_map
            if (
                car_map
                and (not car_map_season or not doc_season or str(car_map_season) == str(doc_season))
            )
            else None
        )
        enriched_title = enrich_car_numbers(d.title, effective_car_map)
        fields_out: dict[str, Any] = {}
        what_it_means: str | None = None
        one_line = ""
        driver_rows: list[list[str]] = []
        raw_fields: dict[str, str] = {}

        if download_pdf_fn is not None:
            try:
                pdf_bytes, _ = download_pdf_fn(d.pdf_url)
                text = extract_pdf_text(pdf_bytes)
                raw_fields = _extract_stewards_fields(text) if text else {}
                no_drv = raw_fields.get("no_driver", "")
                if no_drv:
                    m = re.match(r"^(\d+)\s*[-–]\s*(.+)$", no_drv)
                    if m:
                        fields_out["car"] = f"#{m.group(1)}"
                        fields_out["driver"] = normalize_driver_name(m.group(2).strip())
                    else:
                        fields_out["driver"] = normalize_driver_name(no_drv)
                if raw_fields.get("competitor"):
                    fields_out["team"] = raw_fields["competitor"]
                if raw_fields.get("session"):
                    fields_out["session"] = raw_fields["session"]
                if raw_fields.get("fact"):
                    fields_out["fact"] = raw_fields["fact"][:260]
                if raw_fields.get("infringement"):
                    fields_out["infringement"] = raw_fields["infringement"][:220]
                rulings = (
                    _review_summary_for_export(
                        d,
                        text,
                        effective_car_map,
                        filtered,
                        doc_season,
                        download_pdf_fn,
                        constructors_by_season,
                    )
                    if text
                    else None
                )
                if rulings:
                    # Decisions with several rulings: every ruling, and the END result.
                    fields_out["rulings"] = [f"{k}: {v}" for k, v in rulings["rulings"]]
                    final_text = str(rulings["rulings"][-1][1])
                    fields_out["decision"] = final_text[:280]
                    for key in ("subject", "petitioner", "opponent"):
                        if rulings.get(key):
                            fields_out[key] = str(rulings[key])
                    if rulings.get("driver"):
                        fields_out["driver"] = normalize_driver_name(str(rulings["driver"]))
                    what_it_means = str(rulings.get("meaning") or "") or None
                    one_line = (what_it_means or final_text)[:140]
                elif raw_fields.get("decision"):
                    fields_out["decision"] = raw_fields["decision"][:280]
                    what_it_means = what_it_means_from_decision(raw_fields["decision"])
                    one_line = raw_fields["decision"][:140]
                elif raw_fields.get("fact"):
                    one_line = raw_fields["fact"][:140]

                if text:
                    pp = extract_penalty_points_from_pdf(text)
                    if pp and pp.get("added"):
                        tot_s = f" (12m total: {pp['total_12m']})" if pp.get("total_12m") else ""
                        fields_out["penalty_points"] = f"+{pp['added']}{tot_s}"

                if "deleted lap" in d.title.lower():
                    driver_rows = extract_deleted_lap_rows(pdf_bytes, car_map=effective_car_map)[
                        :30
                    ]
                    if driver_rows and not one_line:
                        one_line = f"{len(driver_rows)} deleted lap time(s) recorded."
            except (FIADocumentsError, Exception):
                pass

        session_lbl = _infer_fia_session(d.title, raw_fields)
        if not one_line:
            cat_labels = {
                "penalties": "Stewards' decision / infringement",
                "summons": "Stewards' summons",
                "classifications": "Official session classification",
                "notes": "Official Race Director / FIA note",
            }
            one_line = cat_labels.get(cat, "Official FIA document")

        items.append(
            {
                "title": enriched_title,
                "grand_prix": d.grand_prix,
                "doc_number": d.doc_number,
                "published": d.published,
                "pdf_url": d.pdf_url,
                "category": cat,
                "session": session_lbl,
                "one_line_decision": one_line,
                "fields": fields_out,
                "what_it_means": what_it_means,
                "driver_rows": driver_rows,
            }
        )
    return {
        "season": fia_season,
        "grand_prix": latest_gp,
        "documents": items,
        "updated_at": updated_at,
    }


def build_live_export(
    calendar_data: dict[str, Any] | None,
    now_utc: datetime,
    updated_at: str,
    *,
    session_durations: dict[str, int] | None = None,
    est_lap: int | None = None,
    total_laps: int | None = None,
) -> dict[str, Any]:
    """Build site/data/live.json reflecting current session weekend status."""
    durations = session_durations or {
        "fp1": 60,
        "fp2": 60,
        "fp3": 60,
        "sprintQualifying": 45,
        "sprint": 45,
        "qualifying": 60,
        "gp": 120,
    }
    base: dict[str, Any] = {
        "active": False,
        "weekend_active": False,
        "gp_name": None,
        "session_key": None,
        "session_label": None,
        "status": "idle",
        "start_utc": None,
        "countdown_seconds": None,
        "minutes_in": None,
        "minutes_left": None,
        "est_lap": None,
        "total_laps": None,
        "updated_at": updated_at,
    }
    if not calendar_data:
        return base

    cal = _as_normalized_calendar(calendar_data)
    today_d = now_utc.date()
    for ev in cal.get("events", []):
        if ev.get("tbc"):
            continue
        sd_str = ev.get("start_date")
        ed_str = ev.get("end_date") or sd_str
        if not sd_str or not ed_str:
            continue
        try:
            sd = datetime.strptime(sd_str, "%Y-%m-%d").date()
            ed = datetime.strptime(ed_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if (
            not (sd <= today_d <= ed)
            and abs((sd - today_d).days) > 1
            and abs((ed - today_d).days) > 1
        ):
            continue

        base["weekend_active"] = True
        base["gp_name"] = str(ev.get("name") or "")
        sessions = ev.get("sessions") or {}
        best_upcoming: tuple[float, str, datetime] | None = None

        for sk, iso_val in sessions.items():
            start_dt, has_t = _parse_iso_utc(str(iso_val))
            if not start_dt or not has_t:
                continue
            dur = durations.get(sk, 60)
            delta_sec = (start_dt - now_utc).total_seconds()
            if -dur * 60 <= delta_sec <= 0:
                mins_in = max(0, int(round(-delta_sec / 60)))
                mins_left = max(0, dur - mins_in)
                base.update(
                    {
                        "active": True,
                        "session_key": sk,
                        "session_label": SESSION_FULL_LABELS.get(sk, sk),
                        "status": "live",
                        "start_utc": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "countdown_seconds": 0,
                        "minutes_in": mins_in,
                        "minutes_left": mins_left,
                        "est_lap": est_lap if sk in ("gp", "sprint") else None,
                        "total_laps": total_laps if sk in ("gp", "sprint") else None,
                    }
                )
                return base
            if delta_sec > 0 and (best_upcoming is None or delta_sec < best_upcoming[0]):
                best_upcoming = (delta_sec, sk, start_dt)

        if best_upcoming is not None:
            delta_sec, sk, start_dt = best_upcoming
            base.update(
                {
                    "active": delta_sec <= 3600,
                    "session_key": sk,
                    "session_label": SESSION_FULL_LABELS.get(sk, sk),
                    "status": "upcoming",
                    "start_utc": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "countdown_seconds": int(delta_sec),
                }
            )
            return base
    return base


def _infer_chart_season(chart_id: str, title: str, explicit_season: str | int | None = None) -> str:
    if explicit_season is not None and str(explicit_season).isdigit():
        return str(explicit_season)
    m_id = re.match(r"^(20\d{2})_", chart_id)
    if m_id:
        return m_id.group(1)
    m_title = re.search(r"\b(20\d{2})\b", title)
    if m_title:
        return m_title.group(1)
    return ""


def rebuild_charts_season_manifests(
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    *,
    updated_at: str | None = None,
) -> list[str]:
    """Build per-season site/data/charts/<season>/index.json and charts/seasons.json."""
    charts_dir = output_dir / "charts"
    if not charts_dir.exists():
        return []
    now_iso = updated_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    by_season: dict[str, dict[str, dict[str, Any]]] = {}

    # 1. Include entries from root charts/index.json (e.g. championship progression charts)
    root_idx_path = charts_dir / "index.json"
    if root_idx_path.exists():
        with contextlib.suppress(Exception):
            loaded = json.loads(root_idx_path.read_text(encoding="utf-8"))
            for item in loaded.get("charts") or []:
                cid = str(item.get("id") or "")
                title = str(item.get("title") or "")
                yr = _infer_chart_season(cid, title, item.get("season"))
                if yr:
                    by_season.setdefault(yr, {})[cid] = {
                        "id": cid,
                        "season": yr,
                        "title": title,
                        "file": str(item.get("file") or ""),
                        "updated_at": str(item.get("updated_at") or now_iso),
                    }

    # 2. Include per-round archived charts from results/<season>/index.json
    results_dir = output_dir / "results"
    if results_dir.exists():
        for s_dir in sorted(results_dir.iterdir()):
            if not s_dir.is_dir() or not s_dir.name.isdigit():
                continue
            yr = s_dir.name
            idx_p = s_dir / "index.json"
            if not idx_p.exists():
                continue
            with contextlib.suppress(Exception):
                s_idx = json.loads(idx_p.read_text(encoding="utf-8"))
                for r in s_idx.get("rounds") or []:
                    if not r.get("has_charts"):
                        continue
                    rnd = int(r["round"])
                    pad = f"{rnd:02d}"
                    rname = str(r.get("race_name") or f"Round {rnd}")
                    for suffix, label in (
                        ("race_positions", "Race Position Chart"),
                        ("tyre_strategy", "Tyre Strategy"),
                        ("quali_trace", "Qualifying Speed Trace (P1 vs P2)"),
                    ):
                        cid = f"{yr}_r{pad}_{suffix}"
                        png_p = charts_dir / f"{cid}.png"
                        if png_p.exists() and cid not in by_season.get(yr, {}):
                            by_season.setdefault(yr, {})[cid] = {
                                "id": cid,
                                "season": yr,
                                "title": f"{yr} R{rnd} {rname} — {label}",
                                "file": f"data/charts/{cid}.png",
                                "updated_at": now_iso,
                            }

    # 3. Also include any existing charts/<season>/index.json entries
    for sub in sorted(charts_dir.iterdir()):
        if not sub.is_dir() or not sub.name.isdigit():
            continue
        yr = sub.name
        sub_idx = sub / "index.json"
        if sub_idx.exists():
            with contextlib.suppress(Exception):
                loaded = json.loads(sub_idx.read_text(encoding="utf-8"))
                for item in loaded.get("charts") or []:
                    cid = str(item.get("id") or "")
                    if cid and cid not in by_season.get(yr, {}):
                        by_season.setdefault(yr, {})[cid] = dict(item, season=yr)

    seasons_sorted = sorted(by_season.keys(), reverse=True)
    for yr in seasons_sorted:
        items = sorted(by_season[yr].values(), key=lambda c: c["id"], reverse=True)
        _write_json_atomic(
            charts_dir / yr / "index.json",
            {"season": yr, "charts": items, "updated_at": now_iso},
        )

    _write_json_atomic(
        charts_dir / "seasons.json",
        {
            "seasons": seasons_sorted,
            "latest": seasons_sorted[0] if seasons_sorted else "",
            "updated_at": now_iso,
        },
    )
    return seasons_sorted


def export_chart_png(
    chart_id: str,
    title: str,
    png_bytes: bytes,
    *,
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    updated_at: str | None = None,
    season: str | int | None = None,
) -> Path:
    """Save a chart PNG to site/data/charts/<chart_id>.png and update per-season & root indexes."""
    charts_dir = output_dir / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{chart_id}.png"
    target = charts_dir / filename
    _write_bytes_atomic(target, png_bytes)

    now_iso = updated_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    inferred_season = _infer_chart_season(chart_id, title, season)
    entry: dict[str, Any] = {
        "id": chart_id,
        "title": title,
        "file": f"data/charts/{filename}",
        "updated_at": now_iso,
    }
    if inferred_season:
        entry["season"] = inferred_season

    index_path = charts_dir / "index.json"
    existing_items: list[dict[str, Any]] = []
    if index_path.exists():
        with contextlib.suppress(Exception):
            loaded = json.loads(index_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("charts"), list):
                existing_items = [c for c in loaded["charts"] if c.get("id") != chart_id]

    existing_items.insert(0, entry)
    _write_json_atomic(
        index_path,
        {"charts": existing_items[:12], "updated_at": now_iso},
    )

    if inferred_season:
        season_idx_path = charts_dir / inferred_season / "index.json"
        season_items: list[dict[str, Any]] = []
        if season_idx_path.exists():
            with contextlib.suppress(Exception):
                loaded_s = json.loads(season_idx_path.read_text(encoding="utf-8"))
                if isinstance(loaded_s, dict) and isinstance(loaded_s.get("charts"), list):
                    season_items = [c for c in loaded_s["charts"] if c.get("id") != chart_id]
        season_items.insert(0, entry)
        _write_json_atomic(
            season_idx_path,
            {"season": inferred_season, "charts": season_items, "updated_at": now_iso},
        )
        seasons_list = sorted(
            [p.name for p in charts_dir.iterdir() if p.is_dir() and p.name.isdigit()],
            reverse=True,
        )
        _write_json_atomic(
            charts_dir / "seasons.json",
            {
                "seasons": seasons_list,
                "latest": seasons_list[0] if seasons_list else "",
                "updated_at": now_iso,
            },
        )
    return target


def export_round_archive(
    *,
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    race_data: dict[str, Any] | None,
    quali_data: dict[str, Any] | None = None,
    sprint_data: dict[str, Any] | None = None,
    updated_at: str,
    has_fia: bool = False,
) -> str | None:
    """(Re)write site/data/results/<season>/<round>.json for one race; return its relative path.

    Qualifying/sprint payloads are only merged in when they belong to the same round. Existing
    chart links in the round file are preserved.
    """
    race_list = (race_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not race_list:
        return None
    from .archive import (
        build_round_archive_payload,
        rebuild_season_index,
        rebuild_seasons_manifest,
    )

    r_obj = race_list[0]
    r_season = str(r_obj.get("season") or "")
    r_round_s = str(r_obj.get("round") or "")
    if not (r_season.isdigit() and r_round_s.isdigit()):
        return None
    q_list = (quali_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    s_list = (sprint_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])

    def _same_round(lst: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not lst:
            return None
        cand = lst[0]
        if str(cand.get("round") or "") != r_round_s:
            return None
        if str(cand.get("season") or r_season) != r_season:
            return None
        return cand

    round_path = output_dir / "results" / r_season / f"{r_round_s}.json"
    existing_charts: list[dict[str, str]] = []
    if round_path.exists():
        with contextlib.suppress(Exception):
            old_rd = json.loads(round_path.read_text(encoding="utf-8"))
            if isinstance(old_rd.get("charts"), list):
                existing_charts = old_rd["charts"]
            has_fia = has_fia or bool(old_rd.get("has_fia"))
    rd_payload = build_round_archive_payload(
        r_season,
        int(r_round_s),
        r_obj,
        _same_round(q_list),
        _same_round(s_list),
        updated_at=updated_at,
        existing_charts=existing_charts,
        has_fia=has_fia,
    )
    _write_json_atomic(round_path, rd_payload)
    rebuild_season_index(r_season, output_dir)
    rebuild_seasons_manifest(output_dir)
    return f"results/{r_season}/{r_round_s}.json"


def _load_existing_json(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    with contextlib.suppress(Exception):
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    return None


def _has_nonempty_standings(
    driver_standings_data: dict[str, Any] | None,
    constructor_standings_data: dict[str, Any] | None,
) -> bool:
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
    return bool(
        d_lists
        and d_lists[0].get("DriverStandings")
        and c_lists
        and c_lists[0].get("ConstructorStandings")
    )


def _guard_standings(
    path: Path, payload: dict[str, Any], *, allow_amendment: bool = False
) -> str | None:
    drivers = payload.get("drivers") or []
    constructors = payload.get("constructors") or []
    if not drivers or not constructors:
        return "empty standings"
    existing = _load_existing_json(path)
    if existing and str(existing.get("season") or "") == str(payload.get("season") or ""):
        old_rnd = existing.get("round")
        new_rnd = payload.get("round")
        if (
            old_rnd is not None
            and new_rnd is not None
            and int(new_rnd) < int(old_rnd)
            and not allow_amendment
        ):
            return f"round regressed ({old_rnd} -> {new_rnd})"
        old_d_pts = sum(float(d.get("points") or 0) for d in existing.get("drivers") or [])
        new_d_pts = sum(float(d.get("points") or 0) for d in drivers)
        if old_d_pts > 0 and new_d_pts <= 0:
            return "driver points dropped to 0"
        if not allow_amendment and old_d_pts > 0 and new_d_pts < old_d_pts * 0.85:
            return f"driver points plunged ({old_d_pts:.0f} -> {new_d_pts:.0f})"
        old_c_pts = sum(float(c.get("points") or 0) for c in existing.get("constructors") or [])
        new_c_pts = sum(float(c.get("points") or 0) for c in constructors)
        if old_c_pts > 0 and new_c_pts <= 0:
            return "constructor points dropped to 0"
        if not allow_amendment and old_c_pts > 0 and new_c_pts < old_c_pts * 0.85:
            return f"constructor points plunged ({old_c_pts:.0f} -> {new_c_pts:.0f})"
    return None


def _guard_last_race(
    path: Path, payload: dict[str, Any], *, allow_amendment: bool = False
) -> str | None:
    if not (payload.get("results") or []):
        return "empty race results"
    existing = _load_existing_json(path)
    if existing and str(existing.get("season") or "") == str(payload.get("season") or ""):
        old_rnd = existing.get("round")
        new_rnd = payload.get("round")
        if (
            old_rnd is not None
            and new_rnd is not None
            and int(new_rnd) < int(old_rnd)
            and not allow_amendment
        ):
            return f"round regressed ({old_rnd} -> {new_rnd})"
    return None


def _guard_calendar(path: Path, payload: dict[str, Any]) -> str | None:
    events = payload.get("events") or []
    if not events:
        return "empty calendar"
    existing = _load_existing_json(path)
    if existing and str(existing.get("season") or "") == str(payload.get("season") or ""):
        old_len = len(existing.get("events") or [])
        if old_len >= 5 and len(events) < old_len // 2:
            return f"calendar truncated ({old_len} -> {len(events)} events)"
    return None


def _guard_season_stats(
    path: Path,
    payload: dict[str, Any],
    *,
    has_standings: bool,
    allow_amendment: bool = False,
) -> str | None:
    drivers = payload.get("drivers") or []
    teams = payload.get("teams") or []
    new_rounds = int(payload.get("rounds_completed") or 0)
    if new_rounds <= 0 or not drivers or not teams:
        return "empty season stats"
    if not has_standings:
        return "missing standings input"

    existing = _load_existing_json(path)
    if existing and str(existing.get("season") or "") == str(payload.get("season") or ""):
        old_rounds = int(existing.get("rounds_completed") or 0)
        if new_rounds < old_rounds:
            return f"rounds_completed regressed ({old_rounds} -> {new_rounds})"

        old_drivers = existing.get("drivers") or []
        old_pts = sum(float(d.get("points") or 0) for d in old_drivers)
        new_pts = sum(float(d.get("points") or 0) for d in drivers)
        if old_pts > 0 and new_pts <= 0:
            return "total points dropped to 0"
        if not allow_amendment and old_pts > 0 and new_pts < old_pts * 0.85:
            return f"total points plunged ({old_pts:.0f} -> {new_pts:.0f})"

        old_poles_map = {
            str(d.get("driver_id") or d.get("code") or ""): int(d.get("poles") or 0)
            for d in old_drivers
            if d.get("driver_id") or d.get("code")
        }
        new_poles_map = {
            str(d.get("driver_id") or d.get("code") or ""): int(d.get("poles") or 0)
            for d in drivers
            if d.get("driver_id") or d.get("code")
        }
        if sum(old_poles_map.values()) > 0 and sum(new_poles_map.values()) == 0:
            return "poles dropped to 0"
        if not allow_amendment:
            for drv_k, old_p in old_poles_map.items():
                if old_p > 0 and new_poles_map.get(drv_k, 0) == 0:
                    return f"driver poles dropped to 0 ({drv_k})"

        old_wins_map = {
            str(d.get("driver_id") or d.get("code") or ""): int(d.get("wins") or 0)
            for d in old_drivers
            if d.get("driver_id") or d.get("code")
        }
        new_wins_map = {
            str(d.get("driver_id") or d.get("code") or ""): int(d.get("wins") or 0)
            for d in drivers
            if d.get("driver_id") or d.get("code")
        }
        if sum(old_wins_map.values()) > 0 and sum(new_wins_map.values()) == 0:
            return "wins dropped to 0"
        if not allow_amendment:
            for drv_k, old_w in old_wins_map.items():
                if old_w > 0 and new_wins_map.get(drv_k, 0) == 0:
                    return f"driver wins dropped to 0 ({drv_k})"
    return None


def _guard_fia(payload: dict[str, Any]) -> str | None:
    if not (payload.get("documents") or []):
        return "empty fia documents"
    return None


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
    fia_docs: list[FIADocument] | None = None,
    fia_car_map: dict[str, str] | None = None,
    fia_car_map_season: str | None = None,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] | None = None,
    charts: dict[str, tuple[str, bytes]] | None = None,
    failed_inputs: set[str] | None = None,
    allow_amendment: bool = False,
    skipped_out: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Write updated site/data/*.json files atomically with per-file write-guards.

    Any file whose required inputs failed or whose sanity checks fail is skipped while
    keeping the existing file intact. Returns list of filenames written.
    """
    now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    updated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    written: list[str] = []
    failed = set(failed_inputs or ())

    def _record_skip(filename: str, reason: str) -> None:
        if skipped_out is not None:
            skipped_out.append((filename, reason))

    standings_payload = build_standings_export(
        driver_standings_data, constructor_standings_data, updated_at
    )
    if "standings" in failed:
        _record_skip("standings.json", "standings fetch failed")
    elif standings_payload is not None:
        st_path = output_dir / "standings.json"
        err = _guard_standings(st_path, standings_payload, allow_amendment=allow_amendment)
        if err:
            _record_skip("standings.json", err)
        else:
            _write_json_atomic(st_path, standings_payload)
            written.append("standings.json")
            st_season = str(standings_payload.get("season") or "")
            if st_season.isdigit():
                from .archive import rebuild_dir_manifest

                season_st_path = output_dir / "standings" / f"{st_season}.json"
                s_err = _guard_standings(
                    season_st_path, standings_payload, allow_amendment=allow_amendment
                )
                if s_err:
                    _record_skip(f"standings/{st_season}.json", s_err)
                else:
                    _write_json_atomic(season_st_path, standings_payload)
                    rebuild_dir_manifest("standings", output_dir)

    last_race_payload = build_last_race_export(
        last_race_data, last_quali_data, last_sprint_data, updated_at
    )
    if "last_race" in failed:
        _record_skip("last_race.json", "last race fetch failed")
    elif last_race_payload is not None:
        lr_path = output_dir / "last_race.json"
        err = _guard_last_race(lr_path, last_race_payload, allow_amendment=allow_amendment)
        if err:
            _record_skip("last_race.json", err)
        else:
            _write_json_atomic(lr_path, last_race_payload)
            written.append("last_race.json")
            # Incrementally update the race archive for this round
            rd_written = export_round_archive(
                output_dir=output_dir,
                race_data=last_race_data,
                quali_data=last_quali_data,
                sprint_data=last_sprint_data,
                updated_at=updated_at,
                has_fia=bool(fia_docs),
            )
            if rd_written:
                written.append(rd_written)

    if "calendar" in failed:
        _record_skip("calendar.json", "calendar fetch failed")
    else:
        cal_payload, next_payload = build_calendar_and_next_exports(
            calendar_data, now, updated_at, season_races=season_races
        )
        if cal_payload is not None:
            cal_path = output_dir / "calendar.json"
            err = _guard_calendar(cal_path, cal_payload)
            if err:
                _record_skip("calendar.json", err)
            else:
                _write_json_atomic(cal_path, cal_payload)
                written.append("calendar.json")
        if next_payload is not None:
            _write_json_atomic(output_dir / "next.json", next_payload)
            written.append("next.json")

    stats_input_failed = bool(failed & {"season_races", "season_qualis", "standings"})
    if stats_input_failed:
        reasons = sorted(failed & {"season_races", "season_qualis", "standings"})
        _record_skip("season_stats.json", f"upstream failed ({', '.join(reasons)})")
    elif season_races:
        has_standings = _has_nonempty_standings(driver_standings_data, constructor_standings_data)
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
        ss_path = output_dir / "season_stats.json"
        ss_err = _guard_season_stats(
            ss_path,
            stats_payload,
            has_standings=has_standings,
            allow_amendment=allow_amendment,
        )
        if ss_err:
            _record_skip("season_stats.json", ss_err)
        else:
            _write_json_atomic(ss_path, stats_payload)
            written.append("season_stats.json")
        if s_str.isdigit():
            from .archive import rebuild_dir_manifest

            s_stats_path = output_dir / "stats" / f"{s_str}.json"
            s_err = _guard_season_stats(
                s_stats_path,
                stats_payload,
                has_standings=has_standings,
                allow_amendment=allow_amendment,
            )
            if s_err:
                if s_err != ss_err:
                    _record_skip(f"stats/{s_str}.json", s_err)
            else:
                _write_json_atomic(s_stats_path, stats_payload)
                rebuild_dir_manifest("stats", output_dir)

    if "fia" in failed:
        _record_skip("fia.json", "fia fetch failed")
    else:
        fia_payload = build_fia_export(
            fia_docs,
            updated_at,
            car_map=fia_car_map,
            car_map_season=fia_car_map_season,
            download_pdf_fn=download_pdf_fn,
            constructors_by_season=lambda season: load_season_constructors(season, output_dir),
        )
        if fia_payload is not None:
            fia_err = _guard_fia(fia_payload)
            if fia_err:
                _record_skip("fia.json", fia_err)
            else:
                _write_json_atomic(output_dir / "fia.json", fia_payload)
                written.append("fia.json")

    if "calendar" not in failed:
        live_payload = build_live_export(calendar_data, now, updated_at)
        _write_json_atomic(output_dir / "live.json", live_payload)
        written.append("live.json")

    if charts:
        for cid, (ctitle, cbytes) in charts.items():
            export_chart_png(cid, ctitle, cbytes, output_dir=output_dir, updated_at=updated_at)
            written.append(f"charts/{cid}.png")

    rebuild_site_manifest(output_dir, updated_at=updated_at)
    written.append("manifest.json")

    return written
