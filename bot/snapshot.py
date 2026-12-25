"""Single normalized data snapshot per run and channel <-> site/data consistency checks."""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot.data_export import (
    DEFAULT_SITE_DATA_DIR,
    _format_sessions_utc_eat,
    build_live_export,
    export_site_data,
)
from bot.fia_documents import FIADocument, fia_doc_identity_key, normalize_fia_pdf_url
from bot.formatter import (
    _as_normalized_calendar,
    _event_end_utc,
    _format_driver_code,
    _format_driver_full_name,
)
from bot.state import BotState


@dataclass
class DataSnapshot:
    """Single normalized data snapshot used by BOTH channel posts and site/data exports."""

    now_utc: datetime
    updated_at: str
    active_season: str
    calendar: dict[str, Any] | None = None
    next_event: dict[str, Any] | None = None
    driver_standings_data: dict[str, Any] | None = None
    constructor_standings_data: dict[str, Any] | None = None
    last_race_data: dict[str, Any] | None = None
    last_quali_data: dict[str, Any] | None = None
    last_sprint_data: dict[str, Any] | None = None
    season_races: list[dict[str, Any]] | None = None
    season_qualis: list[dict[str, Any]] | None = None
    stats_season: str = ""
    fia_docs: list[FIADocument] | None = None
    fia_car_map: dict[str, str] | None = None
    fia_car_map_season: str | None = None
    live: dict[str, Any] = field(default_factory=dict)


def _resolve_next_event(
    calendar: dict[str, Any] | None,
    now_utc: datetime,
) -> dict[str, Any] | None:
    if not calendar:
        return None
    for ev in calendar.get("events") or []:
        end_dt = _event_end_utc(ev)
        if end_dt is not None and end_dt >= now_utc and isinstance(ev, dict):
            return ev
    return None


def build_run_snapshot(
    *,
    now_utc: datetime,
    calendar_data: dict[str, Any] | None = None,
    driver_standings_data: dict[str, Any] | None = None,
    constructor_standings_data: dict[str, Any] | None = None,
    last_race_data: dict[str, Any] | None = None,
    last_quali_data: dict[str, Any] | None = None,
    last_sprint_data: dict[str, Any] | None = None,
    season_races: list[dict[str, Any]] | None = None,
    season_qualis: list[dict[str, Any]] | None = None,
    stats_season: str = "",
    fia_docs: list[FIADocument] | None = None,
    fia_car_map: dict[str, str] | None = None,
    fia_car_map_season: str | None = None,
    active_season: str = "",
) -> DataSnapshot:
    """Build one normalized DataSnapshot for a single polling run."""
    now_norm = now_utc.astimezone(UTC)
    updated_at = now_norm.strftime("%Y-%m-%dT%H:%M:%SZ")
    norm_cal = _as_normalized_calendar(calendar_data) if calendar_data else None
    next_ev = _resolve_next_event(norm_cal, now_norm)
    resolved_season = str(
        active_season or (norm_cal or {}).get("season") or stats_season or now_norm.year
    )
    live_payload = build_live_export(norm_cal, now_norm, updated_at)

    return DataSnapshot(
        now_utc=now_norm,
        updated_at=updated_at,
        active_season=resolved_season,
        calendar=norm_cal,
        next_event=next_ev,
        driver_standings_data=driver_standings_data,
        constructor_standings_data=constructor_standings_data,
        last_race_data=last_race_data,
        last_quali_data=last_quali_data,
        last_sprint_data=last_sprint_data,
        season_races=season_races,
        season_qualis=season_qualis,
        stats_season=str(stats_season or ""),
        fia_docs=fia_docs,
        fia_car_map=fia_car_map,
        fia_car_map_season=fia_car_map_season,
        live=live_payload,
    )


def export_from_snapshot(
    snapshot: DataSnapshot,
    *,
    output_dir: Path = DEFAULT_SITE_DATA_DIR,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] | None = None,
    charts: dict[str, tuple[str, bytes]] | None = None,
    failed_inputs: set[str] | None = None,
    allow_amendment: bool = False,
    skipped_out: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Export all site/data JSON files + manifest.json from a single DataSnapshot."""
    return export_site_data(
        output_dir=output_dir,
        now_utc=snapshot.now_utc,
        driver_standings_data=snapshot.driver_standings_data,
        constructor_standings_data=snapshot.constructor_standings_data,
        last_race_data=snapshot.last_race_data,
        last_quali_data=snapshot.last_quali_data,
        last_sprint_data=snapshot.last_sprint_data,
        calendar_data=snapshot.calendar,
        season_races=snapshot.season_races,
        season_qualis=snapshot.season_qualis,
        season_label=snapshot.stats_season or None,
        fia_docs=snapshot.fia_docs,
        fia_car_map=snapshot.fia_car_map,
        fia_car_map_season=snapshot.fia_car_map_season,
        download_pdf_fn=download_pdf_fn,
        charts=charts,
        failed_inputs=failed_inputs,
        allow_amendment=allow_amendment,
        skipped_out=skipped_out,
    )


def _extract_last_race_winner(
    last_race_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
    races = (last_race_data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return None
    race = races[0]
    results = race.get("Results") or []
    if not results:
        return None
    drv = results[0].get("Driver") or {}
    rnd_s = str(race.get("round") or "")
    return {
        "season": str(race.get("season") or ""),
        "round": int(rnd_s) if rnd_s.isdigit() else None,
        "code": _format_driver_code(drv),
        "name": _format_driver_full_name(drv),
    }


def _extract_standings_leader(
    driver_standings_data: dict[str, Any] | None,
) -> dict[str, Any] | None:
    lists = (
        (driver_standings_data or {})
        .get("MRData", {})
        .get("StandingsTable", {})
        .get("StandingsLists", [])
    )
    if not lists:
        return None
    standings = lists[0].get("DriverStandings") or []
    if not standings:
        return None
    leader = standings[0]
    drv = leader.get("Driver") or {}
    rnd_s = str(lists[0].get("round") or "")
    return {
        "season": str(lists[0].get("season") or ""),
        "round": int(rnd_s) if rnd_s.isdigit() else None,
        "code": _format_driver_code(drv),
        "points": float(leader.get("points") or 0),
    }


def extract_snapshot_summary(snapshot: DataSnapshot) -> dict[str, Any]:
    """Extract canonical summary fields stored in state.json for consistency checking."""
    summary: dict[str, Any] = {}
    if snapshot.calendar and snapshot.next_event:
        ev = snapshot.next_event
        summary["next_event"] = {
            "season": str(snapshot.calendar.get("season") or ""),
            "round": ev.get("round"),
            "name": str(ev.get("name") or ""),
            "tbc": bool(ev.get("tbc")),
        }
        sess_formatted = _format_sessions_utc_eat(ev.get("sessions") or {})
        summary["session_times"] = {k: v.get("utc", "") for k, v in sess_formatted.items()}

    winner = _extract_last_race_winner(snapshot.last_race_data)
    if winner is not None:
        summary["last_race_winner"] = winner

    leader = _extract_standings_leader(snapshot.driver_standings_data)
    if leader is not None:
        summary["standings_leader"] = leader

    return summary


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    with contextlib.suppress(Exception):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return None


def check_channel_site_consistency(
    state: BotState,
    snapshot: DataSnapshot,
    site_data_dir: Path,
) -> list[str]:
    """Compare last-posted channel state/snapshot against exported site/data files.

    Checks: next_event, session_times, last_race_winner, standings_leader.
    Returns a list of mismatched field names (empty list if consistent).
    """
    mismatches: list[str] = []
    expected = extract_snapshot_summary(snapshot)

    # Fallback to cached_active_calendar in state.json if snapshot had no calendar
    if "next_event" not in expected and state.cached_active_calendar:
        norm_cal = _as_normalized_calendar(state.cached_active_calendar)
        next_ev = _resolve_next_event(norm_cal, snapshot.now_utc)
        if next_ev:
            expected["next_event"] = {
                "season": str(norm_cal.get("season") or ""),
                "round": next_ev.get("round"),
                "name": str(next_ev.get("name") or ""),
                "tbc": bool(next_ev.get("tbc")),
            }
            sess_fmt = _format_sessions_utc_eat(next_ev.get("sessions") or {})
            expected["session_times"] = {k: v.get("utc", "") for k, v in sess_fmt.items()}

    # Merge any recorded last_posted_summary fields from state.json if snapshot didn't fetch them
    saved_summary = getattr(state, "last_posted_summary", None) or {}
    for key in ("last_race_winner", "standings_leader"):
        if key not in expected and isinstance(saved_summary.get(key), dict):
            expected[key] = saved_summary[key]

    # 1 & 2. Check next_event and session_times against site/data/next.json
    if "next_event" in expected:
        next_json = _read_json_safe(site_data_dir / "next.json")
        if next_json is None or not isinstance(next_json.get("event"), dict):
            mismatches.append("next_event")
            mismatches.append("session_times")
        else:
            ev_j = next_json["event"]
            exp_ev = expected["next_event"]
            actual_ev = {
                "season": str(next_json.get("season") or ""),
                "round": ev_j.get("round"),
                "name": str(ev_j.get("name") or ""),
                "tbc": bool(ev_j.get("tbc")),
            }
            if actual_ev != exp_ev:
                mismatches.append("next_event")
            actual_sess = {
                k: str(v.get("utc") or "")
                for k, v in (ev_j.get("sessions") or {}).items()
                if isinstance(v, dict)
            }
            if actual_sess != expected.get("session_times", {}):
                mismatches.append("session_times")

    # 3. Check last_race_winner against site/data/last_race.json
    if "last_race_winner" in expected:
        lr_json = _read_json_safe(site_data_dir / "last_race.json")
        exp_w = expected["last_race_winner"]
        lr_results = (lr_json or {}).get("results") or []
        if not lr_json or not lr_results:
            mismatches.append("last_race_winner")
        else:
            w0 = lr_results[0]
            if (
                str(lr_json.get("season") or "") != str(exp_w.get("season") or "")
                or lr_json.get("round") != exp_w.get("round")
                or str(w0.get("code") or "") != str(exp_w.get("code") or "")
            ):
                mismatches.append("last_race_winner")

    # 4. Check standings_leader against site/data/standings.json
    if "standings_leader" in expected:
        st_json = _read_json_safe(site_data_dir / "standings.json")
        exp_l = expected["standings_leader"]
        st_drivers = (st_json or {}).get("drivers") or []
        if not st_json or not st_drivers:
            mismatches.append("standings_leader")
        else:
            l0 = st_drivers[0]
            if (
                str(st_json.get("season") or "") != str(exp_l.get("season") or "")
                or str(l0.get("code") or "") != str(exp_l.get("code") or "")
                or float(l0.get("points") or 0) != float(exp_l.get("points") or 0)
            ):
                mismatches.append("standings_leader")

    # 5. Check latest FIA docs (title / party / driver names) against site/data/fia.json
    fia_records = getattr(state, "fia_doc_records", None) or {}
    if fia_records:
        fia_json = _read_json_safe(site_data_dir / "fia.json")
        if fia_json is None:
            if snapshot.fia_docs:
                mismatches.append("fia")
        else:
            j_docs = fia_json.get("documents") or []
            j_gp = str(fia_json.get("grand_prix") or "")
            fia_mismatch = False
            for jdoc in j_docs:
                if not isinstance(jdoc, dict):
                    continue
                j_url = str(jdoc.get("pdf_url") or "")
                j_title = str(jdoc.get("title") or "").strip()
                probe = FIADocument(
                    title=j_title,
                    grand_prix=str(jdoc.get("grand_prix") or j_gp),
                    doc_number=str(jdoc.get("doc_number") or ""),
                    published=str(jdoc.get("published") or ""),
                    pdf_url=j_url,
                )
                id_key = fia_doc_identity_key(probe)
                norm_key = f"url:{normalize_fia_pdf_url(j_url)}" if j_url else ""
                rec = fia_records.get(id_key) or (fia_records.get(norm_key) if norm_key else None)
                if not isinstance(rec, dict):
                    continue
                rec_title = str(rec.get("title") or "").strip()
                if rec_title and j_title != rec_title:
                    fia_mismatch = True
                    break
                rec_driver = str(rec.get("driver") or "").strip()
                j_driver = str((jdoc.get("fields") or {}).get("driver") or "").strip()
                if rec_driver and j_driver and j_driver.lower() != rec_driver.lower():
                    fia_mismatch = True
                    break
                rec_party = str(rec.get("party") or "").strip()
                m_rec_car = re.search(r"\b(Car\s+\d+)\b", rec_party, re.IGNORECASE)
                # Only compare when the title itself names that car: a Right of Review decision
                # ("Decision - McLaren Right of Review (Document 62)") has the car only in the PDF.
                if m_rec_car and re.search(
                    rf"\b{re.escape(m_rec_car.group(1))}\b", j_title, re.IGNORECASE
                ):
                    if "(" in rec_party:
                        if rec_party.lower() not in j_title.lower():
                            fia_mismatch = True
                            break
                    else:
                        m_car = re.search(r"\b(Car\s+\d+)\b", rec_party, re.IGNORECASE)
                        if m_car and re.search(
                            rf"\b{re.escape(m_car.group(1))}\s*\(", j_title, re.IGNORECASE
                        ):
                            fia_mismatch = True
                            break
            if fia_mismatch:
                mismatches.append("fia")

    return mismatches


def format_data_mismatch_alert(field_name: str, run_url: str | None = None) -> str:
    """Format the silent Bot status alert for persistent channel <-> site/data mismatch."""
    link_part = f' · <a href="{run_url}">Run logs</a>' if run_url else ""
    return f"🛠 Bot status: data mismatch {field_name}{link_part}"
