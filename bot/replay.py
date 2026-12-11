"""Historical race-week replay engine (--replay START_DATE END_DATE) and --cleanup-replay."""

from __future__ import annotations

import contextlib
import logging
import re
import time
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bot.extras import (
    fetch_per_round_driver_standings,
    fetch_season_all_races_and_qualis,
)
from bot.f1_data import (
    F1DataError,
    fetch_circuit_lap_stats,
    fetch_circuit_last_year_history,
    fetch_open_meteo_weather,
    fetch_round_constructor_standings,
    fetch_round_driver_standings,
    fetch_round_qualifying,
    fetch_round_results,
    fetch_round_sprint,
    fetch_season_calendar,
    fetch_season_drivers,
    fetch_season_schedule,
    normalize_jolpica_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    download_pdf,
    fetch_f1_documents,
    group_incident_fia_docs,
    is_deleted_lap_times_doc,
    is_notable_fia_document,
    record_summons_thread,
)
from bot.formatter import (
    EAT_TZ,
    _parse_iso_utc,
    format_standings_post,
)
from bot.openf1 import (
    OpenF1Error,
    compute_practice_classification,
    match_openf1_session,
)
from bot.openf1 import (
    fetch_car_data as openf1_fetch_car_data,
)
from bot.openf1 import (
    fetch_drivers as openf1_fetch_drivers,
)
from bot.openf1 import (
    fetch_laps as openf1_fetch_laps,
)
from bot.openf1 import (
    fetch_location as openf1_fetch_location,
)
from bot.openf1 import (
    fetch_pit_stops as openf1_fetch_pit_stops,
)
from bot.openf1 import (
    fetch_position as openf1_fetch_position,
)
from bot.openf1 import (
    fetch_race_control as openf1_fetch_race_control,
)
from bot.openf1 import (
    fetch_sessions as openf1_fetch_sessions,
)
from bot.openf1 import (
    fetch_stints as openf1_fetch_stints,
)
from bot.openf1_hook import (
    SESSION_DURATION_MIN,
    _fastest_valid_laps_by_driver,
    _lap_time_window,
    build_quali_speed_trace_png,
    build_race_position_chart_png,
    build_track_map_png,
    make_openf1_hook,
)
from bot.runner import _prefix_post, _record_msg_id, run_poll
from bot.state import (
    BotState,
    compute_calendar_hashes,
    load_state,
    make_round_ref,
    save_state,
)
from bot.telegram import (
    SendResult,
    delete_message,
    edit_message_text,
    edit_rich_message,
    get_chat_description,
    pin_chat_message,
    send_document,
    send_media_group,
    send_message,
    send_photo,
    send_poll,
    send_rich_message,
    send_sticker,
    set_chat_description,
    stop_poll,
    unpin_chat_message,
)
from bot.youtube import YouTubeError, YouTubeVideo, fetch_f1_youtube_videos

REPLAY_STATE_PATH = Path(__file__).resolve().parent.parent / "state_replay.json"
REPLAY_PREFIX = "🔁 REPLAY · "
MAX_REPLAY_FIA_DOCS = 15
SEND_DELAY_SECONDS = 3.0

logger = logging.getLogger(__name__)

_FIA_PUB_RE = re.compile(
    r"(\d{2})\.(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})\s*(CET|CEST|UTC)?", re.IGNORECASE
)


@dataclass
class ReplayLogEntry:
    """One post emitted (or planned in dry-run) during the replay."""

    sim_time_eat: str
    post_type: str
    notification: str
    first_line: str
    delivery: str = ""


@dataclass
class ReplaySummary:
    """Complete result of a --replay run."""

    dry_run: bool
    entries: list[ReplayLogEntry] = field(default_factory=list)
    pinned_standings_id: int | None = None
    unpinned_ok: bool | None = None
    description_restored_ok: bool | None = None
    errors: list[str] = field(default_factory=list)


def parse_fia_published_utc(published: str) -> datetime | None:
    """Parse FIA '06.12.26 19:55 CET' into a UTC datetime."""
    m = _FIA_PUB_RE.search(published or "")
    if not m:
        return None
    day, month, yr2, hour, minute = (int(m.group(i)) for i in range(1, 6))
    tz_label = (m.group(6) or "CET").upper()
    offset_hours = 2 if tz_label == "CEST" else (1 if tz_label == "CET" else 0)
    dt_local = datetime(
        2000 + yr2, month, day, hour, minute, tzinfo=timezone(timedelta(hours=offset_hours))
    )
    return dt_local.astimezone(UTC)


def _strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()


def _first_line_preview(html_text: str) -> str:
    first = (html_text.splitlines() or [""])[0]
    return _strip_html_tags(first)


def cleanup_replay(
    *,
    state_path: Path = REPLAY_STATE_PATH,
    extra_ids: list[int] | None = None,
    delay: float = 0.4,
) -> tuple[int, list[str]]:
    """Delete every message ID recorded in state_replay.json, then clear it."""
    state = load_state(state_path)
    ids: list[int] = []
    if state is not None:
        ids.extend(state.sent_message_ids)
        if state.pinned_standings_message_id is not None:
            ids.append(state.pinned_standings_message_id)
    if extra_ids:
        ids.extend(extra_ids)

    unique_ids = sorted(set(int(i) for i in ids if int(i) > 0))
    deleted = 0
    errors: list[str] = []

    for idx, mid in enumerate(unique_ids):
        if idx > 0 and delay > 0:
            time.sleep(delay)
        res = delete_message(mid)
        if res.ok:
            deleted += 1
        else:
            errors.append(f"msg {mid}: {res.error}")

    if state_path.exists():
        save_state(BotState(), state_path)

    return deleted, errors


def _prefetch_openf1_for_event(
    season: int,
    target_event: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Fetch OpenF1 sessions, bundles, and circuit location once upfront for the replay."""
    try:
        sessions = openf1_fetch_sessions(season)
    except OpenF1Error as exc:
        logger.warning("Could not fetch OpenF1 sessions for %s: %s", season, exc)
        return [], {}, []

    bundles: dict[int, dict[str, Any]] = {}
    track_location_pts: list[dict[str, Any]] = []
    for sess_key, iso_val in (target_event.get("sessions") or {}).items():
        start_utc, has_t = _parse_iso_utc(iso_val)
        if not start_utc or not has_t:
            continue
        matched = match_openf1_session(sessions, start_utc, sess_key)
        if not matched or not matched.get("session_key"):
            continue
        sk = int(matched["session_key"])
        try:
            bundle: dict[str, Any] = {
                "drivers": openf1_fetch_drivers(sk),
                "race_control": openf1_fetch_race_control(sk),
            }
            if sess_key in ("fp1", "fp2", "fp3", "sprintQualifying"):
                bundle["laps"] = openf1_fetch_laps(sk)
            if sess_key == "qualifying":
                q_laps = openf1_fetch_laps(sk)
                bundle["laps"] = q_laps
                ranked = _fastest_valid_laps_by_driver(q_laps)
                car_data_map: dict[int, list[dict[str, Any]]] = {}
                for lap in ranked[:2]:
                    win = _lap_time_window(lap)
                    if win:
                        dnum = int(lap["driver_number"])
                        with contextlib.suppress(OpenF1Error):
                            car_data_map[dnum] = openf1_fetch_car_data(sk, dnum, win[0], win[1])
                bundle["car_data"] = car_data_map
                if ranked and not track_location_pts:
                    win0 = _lap_time_window(ranked[0], pad_seconds=1.5)
                    if win0:
                        with contextlib.suppress(OpenF1Error):
                            track_location_pts = openf1_fetch_location(
                                sk, int(ranked[0]["driver_number"]), win0[0], win0[1]
                            )
            if sess_key in ("gp", "sprint"):
                bundle["laps"] = openf1_fetch_laps(sk)
                bundle["position"] = openf1_fetch_position(sk)
                bundle["stints"] = openf1_fetch_stints(sk)
                bundle["pit"] = openf1_fetch_pit_stops(sk)
            bundles[sk] = bundle
        except OpenF1Error as exc:
            logger.warning("OpenF1 partial fetch failed for %s (key=%s): %s", sess_key, sk, exc)

    return sessions, bundles, track_location_pts


def _build_post_sprint_standings(
    d_stand_before: dict[str, Any],
    c_stand_before: dict[str, Any],
    sprint_data: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply Sprint points onto previous-round standings for accurate post-sprint standings."""
    s_races = sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not s_races:
        return d_stand_before, c_stand_before
    s_results = s_races[0].get("SprintResults") or []
    if not s_results:
        return d_stand_before, c_stand_before

    drv_add: dict[str, float] = {}
    con_add: dict[str, float] = {}
    for item in s_results:
        try:
            pts = float(item.get("points") or 0)
        except ValueError:
            pts = 0.0
        if pts <= 0:
            continue
        did = str((item.get("Driver") or {}).get("driverId") or "")
        cid = str((item.get("Constructor") or {}).get("constructorId") or "")
        if did:
            drv_add[did] = drv_add.get(did, 0.0) + pts
        if cid:
            con_add[cid] = con_add.get(cid, 0.0) + pts

    def _fmt_pts(val: float) -> str:
        return str(int(val)) if val == int(val) else f"{val:.1f}"

    d_mid = deepcopy(d_stand_before)
    d_lists = d_mid.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    if d_lists:
        d_lists[0]["round"] = str(s_races[0].get("round") or d_lists[0].get("round", ""))
        entries = d_lists[0].get("DriverStandings") or []
        for e in entries:
            did = str((e.get("Driver") or {}).get("driverId") or "")
            if did in drv_add:
                e["points"] = _fmt_pts(float(e.get("points") or 0) + drv_add[did])
        entries.sort(key=lambda x: (-float(x.get("points") or 0), -int(x.get("wins") or 0)))
        for idx, e in enumerate(entries, start=1):
            e["position"] = str(idx)
            e["positionText"] = str(idx)

    c_mid = deepcopy(c_stand_before)
    c_lists = c_mid.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    if c_lists:
        c_lists[0]["round"] = str(s_races[0].get("round") or c_lists[0].get("round", ""))
        entries = c_lists[0].get("ConstructorStandings") or []
        for e in entries:
            cid = str((e.get("Constructor") or {}).get("constructorId") or "")
            if cid in con_add:
                e["points"] = _fmt_pts(float(e.get("points") or 0) + con_add[cid])
        entries.sort(key=lambda x: (-float(x.get("points") or 0), -int(x.get("wins") or 0)))
        for idx, e in enumerate(entries, start=1):
            e["position"] = str(idx)
            e["positionText"] = str(idx)

    return d_mid, c_mid


def _build_sprint_qualifying_data(
    target_race: dict[str, Any],
    sprint_data: dict[str, Any],
    openf1_sessions: list[dict[str, Any]],
    openf1_bundles: dict[int, dict[str, Any]],
    sq_start_utc: datetime | None,
) -> dict[str, Any] | None:
    """Build a Jolpica-shaped Sprint Qualifying payload from Sprint grid + OpenF1 SQ best laps."""
    s_races = sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not s_races or not s_races[0].get("SprintResults"):
        return None
    s_results = s_races[0]["SprintResults"]

    # Map driver_number -> best lap string from OpenF1 Sprint Qualifying session (if available)
    best_by_num: dict[str, str] = {}
    if sq_start_utc is not None:
        matched = match_openf1_session(openf1_sessions, sq_start_utc, "sprintQualifying")
        if matched and matched.get("session_key"):
            b = openf1_bundles.get(int(matched["session_key"])) or {}
            rows = compute_practice_classification(b.get("drivers", []), b.get("laps", []))
            for r in rows:
                num_s = str(r.get("driver_number") or "")
                bl = str(r.get("best_lap") or "")
                if num_s and bl:
                    best_by_num[num_s] = bl

    # Order by Sprint grid position (fallback to finishing position)
    ordered = sorted(
        s_results,
        key=lambda x: (
            int(x.get("grid") or 99)
            if str(x.get("grid") or "0").isdigit() and int(x.get("grid") or 0) > 0
            else 99
        ),
    )
    q_rows: list[dict[str, Any]] = []
    for idx, item in enumerate(ordered, start=1):
        num_s = str(item.get("number") or "")
        t_str = best_by_num.get(num_s, "—")
        row: dict[str, Any] = {
            "number": num_s,
            "position": str(idx),
            "Driver": item.get("Driver") or {},
            "Constructor": item.get("Constructor") or {},
            "Q1": t_str,
        }
        if idx <= 15:
            row["Q2"] = t_str
        if idx <= 10:
            row["Q3"] = t_str
        q_rows.append(row)

    return {
        "MRData": {
            "RaceTable": {
                "season": str(target_race.get("season") or ""),
                "round": str(target_race.get("round") or ""),
                "Races": [
                    {
                        "season": str(target_race.get("season") or ""),
                        "round": str(target_race.get("round") or ""),
                        "raceName": str(target_race.get("raceName") or "Grand Prix"),
                        "date": str(target_race.get("date") or ""),
                        "QualifyingResults": q_rows,
                    }
                ],
            }
        }
    }


def run_replay(
    start_date_str: str,
    end_date_str: str,
    *,
    dry_run: bool = False,
    state_path: Path = REPLAY_STATE_PATH,
    send_delay: float = SEND_DELAY_SECONDS,
) -> ReplaySummary:
    """Replay a historical race week in time order using state_replay.json."""
    start_d = datetime.strptime(start_date_str[:10], "%Y-%m-%d").date()
    end_d = datetime.strptime(end_date_str[:10], "%Y-%m-%d").date()
    season = start_d.year

    summary = ReplaySummary(dry_run=dry_run)

    # 1. Fetch historical data once upfront
    schedule_raw = fetch_season_schedule(season)
    next_cal = None
    try:
        next_cal = fetch_season_calendar(season + 1)
    except F1DataError:
        next_cal = None

    try:
        car_map = fetch_season_drivers(season)
    except F1DataError:
        car_map = {}

    races = schedule_raw.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    target_race: dict[str, Any] | None = None
    for r in races:
        r_date_str = r.get("date")
        if r_date_str:
            rd = datetime.strptime(r_date_str[:10], "%Y-%m-%d").date()
            if start_d <= rd <= end_d:
                target_race = r
                break

    if target_race is None:
        raise F1DataError(f"No {season} race found between {start_date_str} and {end_date_str}.")

    target_round = int(target_race["round"])
    prev_round = max(1, target_round - 1)
    gp_name = str(target_race.get("raceName") or "Grand Prix")
    circuit = target_race.get("Circuit") or {}
    circuit_id = str(circuit.get("circuitId") or "")
    loc = circuit.get("Location") or {}
    lat = float(loc["lat"]) if loc.get("lat") else None
    lon = float(loc["long"]) if loc.get("long") else None

    d_stand_before = fetch_round_driver_standings(season, prev_round)
    c_stand_before = fetch_round_constructor_standings(season, prev_round)
    d_stand_after = fetch_round_driver_standings(season, target_round)
    c_stand_after = fetch_round_constructor_standings(season, target_round)

    quali_data = fetch_round_qualifying(season, target_round)
    race_data = fetch_round_results(season, target_round)
    try:
        sprint_data = fetch_round_sprint(season, target_round)
    except F1DataError:
        sprint_data = {"MRData": {"RaceTable": {"Races": []}}}

    # Intermediate post-sprint standings (prev_round + sprint points) for Sprint weekends
    d_stand_after_sprint, c_stand_after_sprint = _build_post_sprint_standings(
        d_stand_before, c_stand_before, sprint_data
    )

    # Historical circuit lap stats for estimated laps during LIVE Race & Sprint
    race_lap_stats = (
        fetch_circuit_lap_stats(circuit_id, season, is_sprint=False) if circuit_id else None
    )
    sprint_lap_stats = (
        fetch_circuit_lap_stats(circuit_id, season, is_sprint=True) if circuit_id else None
    )

    # Finishing order car numbers for tyre strategy top-10 ordering
    finish_order: list[int] = []
    r_list = race_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if r_list:
        for item in r_list[0].get("Results", []):
            num_s = str(item.get("number") or "")
            if num_s.isdigit():
                finish_order.append(int(num_s))

    history_data = fetch_circuit_last_year_history(circuit_id, season - 1) if circuit_id else None

    active_cal = normalize_jolpica_schedule(schedule_raw)
    target_event = next(
        (ev for ev in active_cal["events"] if ev.get("round") == target_round),
        None,
    )
    weather_data: dict[str, Any] | None = None
    if lat is not None and lon is not None and target_event:
        w_start = str(target_event.get("start_date") or start_date_str)
        w_end = str(target_event.get("end_date") or end_date_str)
        try:
            weather_data = fetch_open_meteo_weather(lat, lon, w_start, w_end, historical=True)
        except F1DataError:
            try:
                weather_data = fetch_open_meteo_weather(lat, lon, w_start, w_end, historical=False)
            except F1DataError:
                weather_data = None

    # Pre-fetch OpenF1 data for all sessions of this GP (+ track map location)
    openf1_sessions, openf1_bundles, track_location_pts = (
        _prefetch_openf1_for_event(season, target_event) if target_event else ([], {}, [])
    )

    # Pre-fetch Jolpica per-round standings & full season races/qualis for charts/battles
    per_round_standings = fetch_per_round_driver_standings(season, target_round)
    time.sleep(1.0)
    try:
        season_races_all, season_qualis_all = fetch_season_all_races_and_qualis(
            season, target_round
        )
    except F1DataError:
        season_races_all, season_qualis_all = [], []

    # Save current real channel description so we restore it at the end of a live replay
    original_channel_desc: str | None = None
    if not dry_run:
        original_channel_desc = get_chat_description()

    all_fia_docs: list[tuple[datetime, FIADocument]] = []
    try:
        raw_docs = fetch_f1_documents(limit=None)
        gp_key = gp_name.lower().replace(" grand prix", "").strip()
        for doc in raw_docs:
            if gp_key in doc.grand_prix.lower():
                pub_dt = parse_fia_published_utc(doc.published)
                if pub_dt is not None:
                    all_fia_docs.append((pub_dt, doc))
    except FIADocumentsError as exc:
        logger.warning("Could not fetch FIA docs for replay: %s", exc)
        summary.errors.append(str(exc))

    # Fetch official F1 YouTube RSS videos only if replay window is within the last 14 days
    all_yt_videos: list[YouTubeVideo] = []
    if end_d >= datetime.now(UTC).date() - timedelta(days=14):
        try:
            for v in fetch_f1_youtube_videos():
                if v.published_utc is not None and start_d <= v.published_utc.date() <= end_d:
                    all_yt_videos.append(v)
        except YouTubeError as exc:
            logger.warning("Could not fetch YouTube RSS for replay: %s", exc)

    sq_sess = target_race.get("SprintQualifying") or {}
    sq_start_utc, _ = _parse_iso_utc(
        f"{sq_sess.get('date')}T{sq_sess.get('time', '12:30:00Z')}" if sq_sess.get("date") else None
    )
    sq_avail_utc = (sq_start_utc + timedelta(minutes=50)) if sq_start_utc else None
    sq_data = _build_sprint_qualifying_data(
        target_race, sprint_data, openf1_sessions, openf1_bundles, sq_start_utc
    )

    sprint_sess = target_race.get("Sprint") or {}
    sprint_start_utc, _ = _parse_iso_utc(
        f"{sprint_sess.get('date')}T{sprint_sess.get('time', '09:00:00Z')}"
        if sprint_sess.get("date")
        else None
    )
    sprint_avail_utc = (sprint_start_utc + timedelta(minutes=50)) if sprint_start_utc else None

    quali_sess = target_race.get("Qualifying") or {}
    quali_start_utc, _ = _parse_iso_utc(
        f"{quali_sess.get('date')}T{quali_sess.get('time', '14:00:00Z')}"
        if quali_sess.get("date")
        else None
    )
    quali_avail_utc = (quali_start_utc + timedelta(minutes=75)) if quali_start_utc else None

    race_start_utc, _ = _parse_iso_utc(
        f"{target_race.get('date')}T{target_race.get('time', '13:00:00Z')}"
    )
    race_avail_utc = (race_start_utc + timedelta(hours=2)) if race_start_utc else None

    # 2. Initialize separate replay state (NEVER touch real state.json)
    cal_hash, cal_struct_hash = compute_calendar_hashes(active_cal)
    replay_state = BotState(
        posted_fia_docs=[],
        last_race=make_round_ref(season, prev_round),
        last_qualifying=make_round_ref(season, prev_round),
        last_sprint_qualifying=None,
        last_sprint=None,
        calendar_hash=cal_hash,
        calendar_structure_hash=cal_struct_hash,
        pinned_standings_message_id=None,
        last_run=f"{start_d.strftime('%Y-%m-%d')}T00:00:00Z",
    )
    if not dry_run:
        save_state(replay_state, state_path)

    send_count = 0

    def _pace() -> None:
        nonlocal send_count
        if send_count > 0 and send_delay > 0:
            time.sleep(send_delay)
        send_count += 1

    def _paced_send_rich(rich_html: str, fallback_html: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_rich_message(rich_html, fallback_html, **kwargs)

    def _paced_send_plain(html: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_message(html, **kwargs)

    def _paced_edit_rich(
        message_id: int, rich_html: str, fallback_html: str, **kwargs: Any
    ) -> SendResult:
        _pace()
        return edit_rich_message(message_id, rich_html, fallback_html, **kwargs)

    def _paced_edit_plain(message_id: int, html: str, **kwargs: Any) -> SendResult:
        _pace()
        return edit_message_text(message_id, html, **kwargs)

    def _paced_pin(message_id: int, **kwargs: Any) -> SendResult:
        _pace()
        return pin_chat_message(message_id, **kwargs)

    def _paced_unpin(message_id: int, **kwargs: Any) -> SendResult:
        _pace()
        return unpin_chat_message(message_id, **kwargs)

    def _paced_delete_msg(message_id: int, **kwargs: Any) -> SendResult:
        return delete_message(message_id, **kwargs)

    def _paced_send_doc(pdf_bytes: bytes, filename: str, caption: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_document(pdf_bytes, filename, caption, **kwargs)

    def _paced_send_media_group(
        documents: list[tuple[bytes, str, str]], **kwargs: Any
    ) -> SendResult:
        _pace()
        return send_media_group(documents, **kwargs)

    def _paced_send_sticker(file_id: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_sticker(file_id, **kwargs)

    def _paced_send_photo(photo_bytes: bytes, **kwargs: Any) -> SendResult:
        _pace()
        return send_photo(photo_bytes, **kwargs)

    def _paced_send_poll(question: str, options: list[str], **kwargs: Any) -> SendResult:
        _pace()
        return send_poll(question, options, **kwargs)

    def _paced_stop_poll(message_id: int) -> SendResult:
        _pace()
        return stop_poll(message_id)

    def _paced_set_desc(description: str) -> SendResult:
        _pace()
        return set_chat_description(description)

    pdf_cache: dict[str, tuple[bytes, str]] = {}

    def _cached_download(url: str) -> tuple[bytes, str]:
        if url not in pdf_cache:
            pdf_cache[url] = download_pdf(url)
        return pdf_cache[url]

    openf1_hook = make_openf1_hook(
        send_rich_fn=_paced_send_rich,
        send_plain_fn=_paced_send_plain,
        send_media_group_fn=_paced_send_media_group,
        send_photo_fn=_paced_send_photo,
        download_pdf_fn=_cached_download,
        sessions_cache=openf1_sessions,
        session_data_cache=openf1_bundles,
        finishing_order_by_round={target_round: finish_order},
    )

    # 3. Post & pin initial Round 22 replay standings at 09:00 EAT on start_d
    init_standings_time = datetime(start_d.year, start_d.month, start_d.day, 6, 0, tzinfo=UTC)
    init_standings_posts = format_standings_post(
        d_stand_before, c_stand_before, as_of_date=start_d.strftime("%Y-%m-%d")
    )
    if init_standings_posts:
        st_post = _prefix_post(init_standings_posts[0], REPLAY_PREFIX)
        eat_lbl = init_standings_time.astimezone(EAT_TZ).strftime("%a %d %b %H:%M EAT")
        if dry_run:
            replay_state.pinned_standings_message_id = -1
            summary.entries.append(
                ReplayLogEntry(
                    sim_time_eat=eat_lbl,
                    post_type="standings (initial R22, SEND+PIN)",
                    notification="SILENT",
                    first_line=_first_line_preview(st_post.text),
                    delivery="DRY-RUN",
                )
            )
        else:
            res = _paced_send_rich(
                st_post.rich_html or st_post.text, st_post.text, disable_notification=True
            )
            if res.ok and res.message_id is not None:
                replay_state.pinned_standings_message_id = res.message_id
                _record_msg_id(replay_state, res.message_id)
                summary.pinned_standings_id = res.message_id
                _paced_pin(res.message_id, disable_notification=True)
                save_state(replay_state, state_path)
                mode = "RICH" if res.used_rich else "FALLBACK"
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type=f"standings (initial R{prev_round}, SEND+PIN)",
                        notification="SILENT",
                        first_line=_first_line_preview(st_post.text),
                        delivery=f"SENT [{mode}] message_id={res.message_id} (pinned)",
                    )
                )
            else:
                err = res.error or "unknown error"
                summary.errors.append(f"Initial R{prev_round} standings failed: {err}")

    # 4. Step through the week (15-min steps Mon-Thu, 5-min steps Fri-Sun)
    cur_utc = datetime(start_d.year, start_d.month, start_d.day, 0, 0, tzinfo=UTC)
    end_utc = datetime(end_d.year, end_d.month, end_d.day, 23, 59, tzinfo=UTC)
    total_fia_sent = 0

    while cur_utc <= end_utc:
        sim_now = cur_utc
        eat_lbl = sim_now.astimezone(EAT_TZ).strftime("%a %d %b %H:%M EAT")

        sq_ready = sq_avail_utc is not None and sim_now >= sq_avail_utc
        sprint_ready = sprint_avail_utc is not None and sim_now >= sprint_avail_utc
        quali_ready = quali_avail_utc is not None and sim_now >= quali_avail_utc
        race_ready = race_avail_utc is not None and sim_now >= race_avail_utc

        visible_fia = [doc for pub_dt, doc in all_fia_docs if pub_dt <= sim_now]
        visible_yt = [
            v for v in all_yt_videos if v.published_utc is not None and v.published_utc <= sim_now
        ]
        fia_remaining = max(0, MAX_REPLAY_FIA_DOCS - total_fia_sent)

        step_state_override = replay_state if dry_run else None

        def _d_stand_now(r: bool = race_ready, sp: bool = sprint_ready) -> dict[str, Any]:
            if r:
                return d_stand_after
            if sp:
                return d_stand_after_sprint
            return d_stand_before

        def _c_stand_now(r: bool = race_ready, sp: bool = sprint_ready) -> dict[str, Any]:
            if r:
                return c_stand_after
            if sp:
                return c_stand_after_sprint
            return c_stand_before

        def _race_now(ready: bool = race_ready) -> dict[str, Any]:
            return race_data if ready else {"MRData": {"RaceTable": {"Races": []}}}

        def _quali_now(ready: bool = quali_ready) -> dict[str, Any]:
            return quali_data if ready else {"MRData": {"RaceTable": {"Races": []}}}

        def _sq_now(ready: bool = sq_ready) -> dict[str, Any] | None:
            return sq_data if ready else None

        def _sprint_now(ready: bool = sprint_ready) -> dict[str, Any]:
            return sprint_data if ready else {"MRData": {"RaceTable": {"Races": []}}}

        def _fia_now(docs: list[FIADocument] = visible_fia, **_: Any) -> list[FIADocument]:
            return docs

        def _yt_now(vids: list[YouTubeVideo] = visible_yt) -> list[YouTubeVideo]:
            return vids

        report = run_poll(
            state_path=state_path,
            force_baseline=False,
            dry_run=dry_run,
            now=sim_now,
            initial_state_override=step_state_override,
            message_prefix=REPLAY_PREFIX,
            recorded_weather=True,
            allow_preview_on_date=start_d,
            fia_max_remaining=fia_remaining,
            quali_split_delay=0.0 if dry_run else 5.0,
            skip_calendar_change_check=True,
            skip_intermediate_countdown_edits=False,
            countdown_edit_interval_min=15,
            respect_source_gates=False,
            max_runtime_seconds=None,
            fetch_schedule_fn=lambda _: schedule_raw,
            fetch_calendar_fn=lambda _: next_cal or active_cal,
            fetch_drivers_fn=lambda _: car_map,
            fetch_openf1_car_map_fn=lambda _: car_map,
            fetch_race_fn=_race_now,
            fetch_qualifying_fn=_quali_now,
            fetch_sprint_qualifying_fn=_sq_now,
            fetch_sprint_fn=_sprint_now,
            fetch_driver_standings_fn=_d_stand_now,
            fetch_constructor_standings_fn=_c_stand_now,
            fetch_history_fn=lambda cid, yr: history_data,
            fetch_lap_stats_fn=lambda cid, yr, is_sprint=False: (
                sprint_lap_stats if is_sprint else race_lap_stats
            ),
            fetch_weather_fn=lambda la, lo, sd, ed: weather_data or {"daily": {}},
            fetch_fia_docs_fn=_fia_now,
            fetch_youtube_fn=_yt_now,
            download_pdf_fn=_cached_download,
            send_rich_fn=_paced_send_rich,
            send_plain_fn=_paced_send_plain,
            edit_plain_fn=_paced_edit_plain,
            edit_rich_fn=_paced_edit_rich,
            pin_fn=_paced_pin,
            unpin_fn=_paced_unpin,
            delete_msg_fn=_paced_delete_msg,
            send_doc_fn=_paced_send_doc,
            send_media_group_fn=_paced_send_media_group,
            send_sticker_fn=_paced_send_sticker,
            send_photo_fn=_paced_send_photo,
            send_poll_fn=_paced_send_poll,
            stop_poll_fn=_paced_stop_poll,
            set_chat_description_fn=_paced_set_desc,
            build_position_chart_fn=lambda yr, st, gn, is_sprint=False: (
                build_race_position_chart_png(
                    yr,
                    st,
                    gn,
                    is_sprint=is_sprint,
                    sessions_cache=openf1_sessions,
                    session_data_cache=openf1_bundles,
                )
            ),
            build_quali_speed_chart_fn=lambda yr, st, gn: build_quali_speed_trace_png(
                yr,
                st,
                gn,
                sessions_cache=openf1_sessions,
                session_data_cache=openf1_bundles,
            ),
            build_track_map_fn=lambda gn, cid, yr: build_track_map_png(
                gn,
                cid,
                yr,
                sessions_cache=openf1_sessions,
                location_cache=track_location_pts or None,
            ),
            fetch_per_round_standings_fn=lambda yr, rnd: per_round_standings,
            fetch_season_races_qualis_fn=lambda yr, rnd: (season_races_all, season_qualis_all),
            openf1_hook_fn=openf1_hook,
        )

        if dry_run:
            for post in report.planned_posts:
                notif = "SILENT" if post.disable_notification else "LOUD"
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type=post.post_type,
                        notification=notif,
                        first_line=_first_line_preview(post.text),
                        delivery="DRY-RUN",
                    )
                )
            _advance_dry_run_state(
                replay_state,
                report,
                sim_now,
                active_cal,
                next_cal,
                season,
                target_round,
                visible_fia,
                visible_yt,
                fia_remaining,
            )
            total_fia_sent += len(report.fia_docs_sent)
        else:
            for item in report.posts_sent:
                notif = "SILENT" if "SILENT" in item else "LOUD"
                ptype = item.split(" ")[0]
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type=ptype,
                        notification=notif,
                        first_line=f"{REPLAY_PREFIX}{ptype}",
                        delivery=item,
                    )
                )
            for item in report.fia_docs_sent:
                notif = "SILENT" if "[SILENT]" in item else "LOUD"
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type="fia_document + rich reply",
                        notification=notif,
                        first_line=f"{REPLAY_PREFIX}{item.split(' [')[0]}",
                        delivery=item,
                    )
                )
            total_fia_sent += len(report.fia_docs_sent)
            summary.errors.extend(report.errors)

            loaded = load_state(state_path)
            if loaded and loaded.pinned_standings_message_id:
                summary.pinned_standings_id = loaded.pinned_standings_message_id

        step_minutes = 5 if cur_utc.weekday() in (4, 5, 6) else 15
        cur_utc += timedelta(minutes=step_minutes)

    # 5. Unpin replay standings & restore channel description at the end of a live replay
    if not dry_run and summary.pinned_standings_id is not None:
        _pace()
        unpin_res = unpin_chat_message(summary.pinned_standings_id)
        summary.unpinned_ok = unpin_res.ok
        if not unpin_res.ok:
            summary.errors.append(
                f"Failed to unpin replay standings #{summary.pinned_standings_id}: "
                f"{unpin_res.error}"
            )

    if not dry_run and original_channel_desc is not None:
        _pace()
        rest_res = set_chat_description(original_channel_desc)
        summary.description_restored_ok = rest_res.ok
        if not rest_res.ok:
            summary.errors.append(
                f"Failed to restore original channel description: {rest_res.error}"
            )

    return summary


def _advance_dry_run_state(
    state: BotState,
    report: Any,
    sim_now: datetime,
    active_cal: dict[str, Any],
    next_cal: dict[str, Any] | None,
    season: int,
    target_round: int,
    visible_fia: list[FIADocument],
    visible_yt: list[YouTubeVideo],
    fia_remaining: int,
) -> None:
    """Update in-memory BotState during --replay --dry-run so each post fires once."""
    now_eat = sim_now.astimezone(EAT_TZ)
    types = {p.post_type for p in report.planned_posts}

    if "race_week_preview" in types:
        state.posted_previews.append(f"{season}-R{target_round}")
    if "weather" in types:
        state.posted_weather.append(f"{season}-R{target_round}")
    if any(t.startswith("sprint_qualifying_sq") for t in types):
        state.last_sprint_qualifying = make_round_ref(season, target_round)
    if any(t.startswith("qualifying_q") for t in types):
        state.last_qualifying = make_round_ref(season, target_round)
    if "sprint_result" in types:
        state.last_sprint = make_round_ref(season, target_round)
    if "race_result" in types:
        state.last_race = make_round_ref(season, target_round)
    if "standings_update_reply" in types:
        state.posted_title_fights.append(f"{season}-R{target_round}-race")
    if "monday_recap_countdown" in types or "weekend_recap" in types:
        state.posted_recaps.append(f"{season}-R{target_round}")
        state.last_health_post_date = now_eat.strftime("%Y-%m-%d")
    if "monday_recap_countdown" in types or "countdown" in types:
        state.last_countdown_date = now_eat.strftime("%Y-%m-%d")
    if "weekly_health" in types:
        state.last_health_post_date = now_eat.strftime("%Y-%m-%d")
    if "starting_grid" in types:
        for p in report.planned_posts:
            if p.post_type == "starting_grid":
                gk = (
                    f"{season}-R{target_round}-{'sprint' if 'sprint' in p.text.lower() else 'race'}"
                )
                if gk not in state.posted_grids:
                    state.posted_grids.append(gk)
    if "teammate_battles" in types:
        tb_k = f"{season}-R{target_round}"
        if tb_k not in state.posted_teammate_battles:
            state.posted_teammate_battles.append(tb_k)
    if "quali_speed_chart" in types:
        ck = f"{season}-R{target_round}-quali-speed-chart"
        if ck not in state.posted_charts:
            state.posted_charts.append(ck)
    if "sprint_position_chart" in types:
        ck = f"{season}-R{target_round}-sprint-pos-chart"
        if ck not in state.posted_charts:
            state.posted_charts.append(ck)
    if "race_position_chart" in types:
        ck = f"{season}-R{target_round}-gp-pos-chart"
        if ck not in state.posted_charts:
            state.posted_charts.append(ck)
    if "championship_progression_chart" in types:
        ck = f"{season}-R{target_round}-points-chart"
        if ck not in state.posted_charts:
            state.posted_charts.append(ck)
    if "tyre_strategy_chart" in types:
        for p in report.planned_posts:
            if p.post_type == "tyre_strategy_chart":
                kind = "sprint" if "sprint" in p.text.lower() else "gp"
                ck = f"{season}-R{target_round}-{kind}-strat-chart"
                if ck not in state.posted_charts:
                    state.posted_charts.append(ck)

    for p in report.planned_posts:
        if p.post_type == "channel_description":
            state.last_channel_description = p.text
        elif p.post_type == "poll_winner":
            race_dt = None
            for ev in active_cal.get("events", []):
                if ev.get("round") == target_round:
                    race_dt, _ = _parse_iso_utc((ev.get("sessions") or {}).get("gp"))
            close_iso = (race_dt or (sim_now + timedelta(hours=24))).strftime("%Y-%m-%dT%H:%M:%SZ")
            state.active_polls[f"{season}-R{target_round}-winner"] = {
                "message_id": 950,
                "close_at_utc": close_iso,
                "kind": "winner",
                "closed": False,
            }
        elif p.post_type == "poll_dotd":
            days_to_mon = (7 - now_eat.date().weekday()) % 7 or 7
            nxt_mon = now_eat.date() + timedelta(days=days_to_mon)
            close_iso = datetime(
                nxt_mon.year, nxt_mon.month, nxt_mon.day, 6, 0, tzinfo=UTC
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            state.active_polls[f"{season}-R{target_round}-dotd"] = {
                "message_id": 951,
                "close_at_utc": close_iso,
                "kind": "dotd",
                "closed": False,
                "announced": False,
            }
        elif p.post_type == "stop_poll_winner":
            pk = f"{season}-R{target_round}-winner"
            if pk in state.active_polls:
                state.active_polls[pk]["closed"] = True
        elif p.post_type == "stop_poll_dotd":
            pk = f"{season}-R{target_round}-dotd"
            if pk in state.active_polls:
                state.active_polls[pk]["closed"] = True

    for v in visible_yt:
        if v.video_id not in state.posted_youtube_videos:
            state.posted_youtube_videos.append(v.video_id)

    for ev in active_cal.get("events", []):
        if ev.get("round") != target_round:
            continue
        for sess_key, iso_val in (ev.get("sessions") or {}).items():
            start_utc, has_time = _parse_iso_utc(iso_val)
            if not start_utc or not has_time:
                continue
            delta_min = (start_utc - sim_now).total_seconds() / 60.0
            dur_min = SESSION_DURATION_MIN.get(sess_key, 60)
            s_key = f"{season}-R{target_round}-{sess_key}"
            if 0 < delta_min <= 65 and "session_reminder" in types:
                rem_p = next(
                    (p for p in report.planned_posts if p.post_type == "session_reminder"), None
                )
                state.session_status_messages[s_key] = {
                    "message_id": 900,
                    "stage": "reminder",
                    "last_text": rem_p.text if rem_p else "",
                    "last_edit_min": int(round(delta_min)),
                    "pinned": True,
                }
            elif -dur_min < delta_min <= 0 and "session_live" in types:
                live_p = next(
                    (p for p in report.planned_posts if p.post_type == "session_live"), None
                )
                state.session_status_messages[s_key] = {
                    "message_id": 900,
                    "stage": "live",
                    "last_text": live_p.text if live_p else "",
                    "last_edit_min": max(0, int(round(-delta_min))),
                    "pinned": True,
                }
            elif (
                delta_min <= -dur_min
                and "session_finished" in types
                and s_key in state.session_status_messages
            ):
                state.session_status_messages[s_key]["stage"] = "finished"
                state.session_status_messages[s_key]["pinned"] = False

            ready_after = start_utc + timedelta(minutes=dur_min + 5)
            if sim_now >= ready_after:
                if "practice_result" in types and sess_key in ("fp1", "fp2", "fp3"):
                    pk = f"{season}-R{target_round}-{sess_key}"
                    if pk not in state.posted_practices:
                        state.posted_practices.append(pk)
                if "session_recap" in types:
                    rk = f"{season}-R{target_round}-{sess_key}-rc"
                    if rk not in state.posted_session_recaps:
                        state.posted_session_recaps.append(rk)
                if "tyre_strategy" in types and sess_key in ("gp", "sprint"):
                    sk = f"{season}-R{target_round}-{sess_key}-strat"
                    if sk not in state.posted_strategies:
                        state.posted_strategies.append(sk)

    # Mirror grouped FIA summons threads & seen docs in dry-run
    from bot.fia_documents import fia_doc_identity_key, normalize_fia_pdf_url

    seen = set(state.posted_fia_docs)
    seen_keys = set(state.posted_fia_doc_keys)
    unseen_raw = [
        d
        for d in reversed(visible_fia)
        if d.pdf_url not in seen
        and fia_doc_identity_key(d) not in seen_keys
        and f"url:{normalize_fia_pdf_url(d.pdf_url)}" not in seen_keys
    ]
    notable = []
    for doc in unseen_raw:
        dk = fia_doc_identity_key(doc)
        if is_deleted_lap_times_doc(doc):
            if "deleted_laps_media_group" in types:
                state.posted_fia_docs.append(doc.pdf_url)
                seen.add(doc.pdf_url)
                if dk not in seen_keys:
                    state.posted_fia_doc_keys.append(dk)
                    seen_keys.add(dk)
            continue
        if not is_notable_fia_document(doc):
            state.posted_fia_docs.append(doc.pdf_url)
            seen.add(doc.pdf_url)
            if dk not in seen_keys:
                state.posted_fia_doc_keys.append(dk)
                seen_keys.add(dk)
        else:
            notable.append(doc)
    groups = group_incident_fia_docs(notable)
    posted_here = 0
    step_cap = min(5, max(0, fia_remaining))
    for grp in groups:
        if posted_here >= step_cap:
            break
        gid = 1000 + len(state.posted_fia_docs)
        for doc in grp:
            dk = fia_doc_identity_key(doc)
            state.posted_fia_docs.append(doc.pdf_url)
            seen.add(doc.pdf_url)
            if dk not in seen_keys:
                state.posted_fia_doc_keys.append(dk)
                seen_keys.add(dk)
            record_summons_thread(doc, gid, state.fia_summons_threads)
            posted_here += 1
