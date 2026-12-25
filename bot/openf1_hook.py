"""OpenF1 post-session hook: Practice, Session Recaps (+ Deleted Laps), Strategy, Testing."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bot.charts import (
    ASSETS_TRACKS_DIR,
    render_position_chart,
    render_quali_speed_trace_chart,
    render_track_map,
    render_tyre_strategy_chart,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    download_pdf,
    extract_deleted_lap_rows,
    format_document_caption,
    is_deleted_lap_times_doc,
    match_deleted_lap_session_key,
)
from bot.formatter import (
    SESSION_FULL_LABELS,
    TelegramPost,
    _parse_iso_utc,
    apply_quiet_hours,
    format_practice_results_post,
    format_session_recap_post,
    format_strategy_and_pit_post,
    format_testing_day_post,
)
from bot.openf1 import (
    OpenF1Error,
    compute_practice_classification,
    extract_notable_race_control_events,
    fetch_car_data,
    fetch_drivers,
    fetch_laps,
    fetch_location,
    fetch_pit_stops,
    fetch_position,
    fetch_race_control,
    fetch_sessions,
    fetch_stints,
    match_openf1_session,
    summarize_stints_and_pits,
)
from bot.state import BotState, record_source_health
from bot.telegram import SendResult, send_media_group, send_message, send_photo, send_rich_message

logger = logging.getLogger(__name__)

# Typical session durations (minutes) for status-finished edit & OpenF1 polling
SESSION_DURATION_MIN: dict[str, int] = {
    "fp1": 60,
    "fp2": 60,
    "fp3": 60,
    "sprintQualifying": 45,
    "sprint": 45,
    "qualifying": 60,
    "gp": 120,
}

OPENF1_GIVE_UP_HOURS = 6


def fetch_openf1_car_map_for_season(year: int) -> dict[str, str]:
    """Fallback car_number -> driver name map from OpenF1 for a specific season only."""
    try:
        sessions = fetch_sessions(year)
        if not sessions:
            return {}
        latest = sessions[-1]
        sk = latest.get("session_key")
        if not sk:
            return {}
        drivers = fetch_drivers(int(sk))
    except OpenF1Error:
        return {}

    from bot.names import normalize_driver_name

    mapping: dict[str, str] = {}
    for d in drivers:
        num = d.get("driver_number")
        full = normalize_driver_name(str(d.get("full_name") or "").strip())
        if num is not None and full:
            mapping[str(num)] = full
    return mapping


def _apply_prefix(html_text: str, prefix: str) -> str:
    if not prefix:
        return html_text
    for tag in ("<h1>", "<p>"):
        if html_text.startswith(tag):
            return f"{tag}{prefix}{html_text[len(tag) :]}"
    return f"{prefix}{html_text}"


def _prefix_post(post: TelegramPost, prefix: str) -> TelegramPost:
    if not prefix:
        return post
    return TelegramPost(
        post_type=post.post_type,
        text=_apply_prefix(post.text, prefix),
        rich_html=_apply_prefix(post.rich_html, prefix) if post.rich_html else None,
        disable_notification=post.disable_notification,
    )


def _record_ids(state: BotState, res: SendResult) -> None:
    ids = (
        list(res.message_ids)
        if res.message_ids
        else ([res.message_id] if res.message_id is not None else [])
    )
    for mid in ids:
        if mid is not None and mid not in state.sent_message_ids:
            state.sent_message_ids.append(int(mid))


def _fastest_valid_laps_by_driver(laps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return each driver's fastest lap (lap_duration > 0, date_start), fastest first."""
    best: dict[int, dict[str, Any]] = {}
    for lap in laps:
        num = lap.get("driver_number")
        dur = lap.get("lap_duration")
        ds = lap.get("date_start")
        if num is None or dur is None or not ds:
            continue
        try:
            dur_f = float(dur)
            num_i = int(num)
        except (TypeError, ValueError):
            continue
        if dur_f <= 0:
            continue
        prev = best.get(num_i)
        if prev is None or dur_f < float(prev["lap_duration"]):
            best[num_i] = lap
    return sorted(best.values(), key=lambda x: float(x["lap_duration"]))


def _lap_time_window(lap: dict[str, Any], pad_seconds: float = 2.0) -> tuple[str, str] | None:
    ds_raw = str(lap.get("date_start") or "")
    dur = lap.get("lap_duration")
    if not ds_raw or dur is None:
        return None
    try:
        dt_start = datetime.fromisoformat(ds_raw.replace("Z", "+00:00")).astimezone(UTC)
        dt_end = dt_start + timedelta(seconds=float(dur) + pad_seconds)
    except (ValueError, TypeError):
        return None
    return (
        dt_start.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        dt_end.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
    )


def build_race_position_chart_png(
    season: int,
    start_utc: datetime | None,
    gp_name: str,
    *,
    is_sprint: bool = False,
    sessions_cache: list[dict[str, Any]] | None = None,
    session_data_cache: dict[int, dict[str, Any]] | None = None,
) -> bytes | None:
    """Build Race/Sprint lap-by-lap position chart PNG from OpenF1 /laps + /position."""
    if start_utc is None:
        return None
    try:
        sessions = sessions_cache if sessions_cache is not None else fetch_sessions(season)
        sess_key = "sprint" if is_sprint else "gp"
        matched = match_openf1_session(sessions, start_utc, sess_key)
        if not matched or not matched.get("session_key"):
            return None
        sk = int(matched["session_key"])
        cached = (session_data_cache or {}).get(sk) or {}
        drivers: list[dict[str, Any]] = (
            (cached.get("drivers") or []) if "drivers" in cached else fetch_drivers(sk)
        )
        laps: list[dict[str, Any]] = (
            (cached.get("laps") or []) if "laps" in cached else fetch_laps(sk)
        )
        positions: list[dict[str, Any]] = (
            (cached.get("position") or []) if "position" in cached else fetch_position(sk)
        )
        return render_position_chart(gp_name, drivers, laps, positions, is_sprint=is_sprint)
    except OpenF1Error:
        return None


def build_quali_speed_trace_png(
    season: int,
    start_utc: datetime | None,
    gp_name: str,
    *,
    sessions_cache: list[dict[str, Any]] | None = None,
    session_data_cache: dict[int, dict[str, Any]] | None = None,
) -> bytes | None:
    """Build Qualifying P1 vs P2 speed trace PNG from OpenF1 /laps + /car_data."""
    if start_utc is None:
        return None
    try:
        sessions = sessions_cache if sessions_cache is not None else fetch_sessions(season)
        matched = match_openf1_session(sessions, start_utc, "qualifying")
        if not matched or not matched.get("session_key"):
            return None
        sk = int(matched["session_key"])
        cached = (session_data_cache or {}).get(sk) or {}
        drivers: list[dict[str, Any]] = (
            (cached.get("drivers") or []) if "drivers" in cached else fetch_drivers(sk)
        )
        laps: list[dict[str, Any]] = (
            (cached.get("laps") or []) if "laps" in cached else fetch_laps(sk)
        )
        ranked = _fastest_valid_laps_by_driver(laps)
        if len(ranked) < 2:
            return None

        p1_lap, p2_lap = ranked[0], ranked[1]
        p1_num, p2_num = int(p1_lap["driver_number"]), int(p2_lap["driver_number"])
        w1 = _lap_time_window(p1_lap)
        w2 = _lap_time_window(p2_lap)
        if not w1 or not w2:
            return None

        car_cache = cached.get("car_data") or {}
        p1_cd: list[dict[str, Any]] = (
            (car_cache.get(p1_num) or [])
            if p1_num in car_cache
            else fetch_car_data(sk, p1_num, w1[0], w1[1])
        )
        p2_cd: list[dict[str, Any]] = (
            (car_cache.get(p2_num) or [])
            if p2_num in car_cache
            else fetch_car_data(sk, p2_num, w2[0], w2[1])
        )

        drv_by_num = {
            int(d["driver_number"]): d for d in drivers if d.get("driver_number") is not None
        }
        d1 = drv_by_num.get(p1_num, {})
        d2 = drv_by_num.get(p2_num, {})
        p1_code = str(d1.get("name_acronym") or f"#{p1_num}")
        p2_code = str(d2.get("name_acronym") or f"#{p2_num}")
        p1_lbl = f"P1 {p1_code} ({float(p1_lap['lap_duration']):.3f}s)"
        p2_lbl = f"P2 {p2_code} ({float(p2_lap['lap_duration']):.3f}s)"
        return render_quali_speed_trace_chart(
            gp_name,
            p1_lbl,
            str(d1.get("team_colour") or ""),
            p2_lbl,
            str(d2.get("team_colour") or ""),
            p1_cd,
            p2_cd,
        )
    except OpenF1Error:
        return None


def build_track_map_png(
    gp_name: str,
    circuit_id: str,
    season_hint: int,
    *,
    sessions_cache: list[dict[str, Any]] | None = None,
    location_cache: list[dict[str, Any]] | None = None,
    save_dir: Path = ASSETS_TRACKS_DIR,
) -> bytes | None:
    """Return cached assets/tracks/<circuit_id>.png or generate from OpenF1 /location."""
    safe_id = "".join(
        c for c in (circuit_id or gp_name.lower().replace(" ", "_")) if c.isalnum() or c in "_-"
    )
    existing = save_dir / f"{safe_id}.png"
    if existing.exists():
        return existing.read_bytes()

    if location_cache:
        return render_track_map(gp_name, circuit_id, location_cache, save_dir=save_dir)

    gp_key = gp_name.lower().replace(" grand prix", "").strip()
    cid_key = (circuit_id or "").lower().replace("_", " ").strip()
    for yr in (season_hint, season_hint - 1):
        try:
            sessions = (
                sessions_cache
                if (sessions_cache is not None and yr == season_hint)
                else fetch_sessions(yr)
            )
        except OpenF1Error:
            continue
        candidates = [
            s
            for s in sessions
            if gp_key in str(s.get("country_name") or "").lower()
            or gp_key in str(s.get("location") or "").lower()
            or gp_key in str(s.get("circuit_short_name") or "").lower()
            or (cid_key and cid_key in str(s.get("circuit_short_name") or "").lower())
        ]
        # Prefer Qualifying or Race (most recent)
        preferred = [
            s
            for s in candidates
            if str(s.get("session_name") or "").lower() in ("qualifying", "race")
        ] or candidates
        if not preferred:
            continue
        sk = int(preferred[-1]["session_key"])
        try:
            laps = fetch_laps(sk)
            ranked = _fastest_valid_laps_by_driver(laps)
            if not ranked:
                continue
            fast = ranked[0]
            win = _lap_time_window(fast, pad_seconds=1.5)
            if not win:
                continue
            pts = fetch_location(sk, int(fast["driver_number"]), win[0], win[1])
            png = render_track_map(gp_name, circuit_id, pts, save_dir=save_dir)
            if png:
                return png
        except OpenF1Error:
            continue
    return None


def has_openf1_window_active(
    active_cal: dict[str, Any] | None,
    now_utc: datetime,
) -> bool:
    """Return True ONLY if a GP session or testing day ended within the last 6 hours."""
    if not active_cal:
        return False
    for ev in active_cal.get("events", []):
        if ev.get("tbc"):
            continue
        # Testing events (date-only range)
        if "testing" in str(ev.get("name") or "").lower():
            sd_raw = str(ev.get("start_date") or "")
            ed_raw = str(ev.get("end_date") or sd_raw)
            try:
                sd = datetime.strptime(sd_raw[:10], "%Y-%m-%d").date()
                ed = datetime.strptime(ed_raw[:10], "%Y-%m-%d").date()
                if sd <= now_utc.date() <= ed + timedelta(days=1):
                    return True
            except ValueError:
                pass
        for sess_key, iso_val in (ev.get("sessions") or {}).items():
            start_utc, has_time = _parse_iso_utc(iso_val)
            if not start_utc or not has_time:
                continue
            dur_min = SESSION_DURATION_MIN.get(sess_key, 60)
            ready_after = start_utc + timedelta(minutes=dur_min + 5)
            give_up_after = ready_after + timedelta(hours=OPENF1_GIVE_UP_HOURS)
            if ready_after <= now_utc <= give_up_after:
                return True
    return False


def _effective_ready_after(
    start_utc: datetime, dur_min: int, matched: dict[str, Any] | None = None
) -> datetime:
    """Use OpenF1 session date_end when available (handles red flags / rain delays)."""
    if matched and matched.get("date_end"):
        end_utc, has_t = _parse_iso_utc(str(matched["date_end"]))
        if end_utc and has_t and end_utc > start_utc:
            return end_utc + timedelta(minutes=5)
    return start_utc + timedelta(minutes=dur_min + 5)


def make_openf1_hook(
    *,
    send_rich_fn: Callable[..., SendResult] = send_rich_message,
    send_plain_fn: Callable[..., SendResult] = send_message,
    send_media_group_fn: Callable[..., SendResult] = send_media_group,
    send_photo_fn: Callable[..., SendResult] = send_photo,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] = download_pdf,
    sessions_cache: list[dict[str, Any]] | None = None,
    session_data_cache: dict[int, dict[str, Any]] | None = None,
    finishing_order_by_round: dict[int, list[int]] | None = None,
) -> Callable[..., bool]:
    """Build an OpenF1 hook compatible with run_poll(..., openf1_hook_fn=...)."""
    cached_sessions: dict[int, list[dict[str, Any]]] = {}

    def _get_sessions(year: int) -> list[dict[str, Any]]:
        if sessions_cache is not None:
            return sessions_cache
        if year not in cached_sessions:
            cached_sessions[year] = fetch_sessions(year)
        return cached_sessions[year]

    def _get_session_bundle(
        session_key: int, need_laps: bool, need_strategy: bool
    ) -> dict[str, Any]:
        if session_data_cache is not None and session_key in session_data_cache:
            return session_data_cache[session_key]
        bundle: dict[str, Any] = {
            "drivers": fetch_drivers(session_key),
            "race_control": fetch_race_control(session_key),
        }
        if need_laps:
            bundle["laps"] = fetch_laps(session_key)
        if need_strategy:
            bundle["stints"] = fetch_stints(session_key)
            bundle["pit"] = fetch_pit_stops(session_key)
        return bundle

    def _emit_post(
        post: TelegramPost,
        state: BotState,
        report: Any,
        now_utc: datetime,
        dry_run: bool,
        prefix: str,
    ) -> tuple[bool, int | None]:
        prepared = apply_quiet_hours(_prefix_post(post, prefix), now_utc)
        notif = "SILENT" if prepared.disable_notification else "LOUD"
        if dry_run:
            report.posts_sent.append(
                f"[DRY-RUN] {prepared.post_type} [{notif}] ({len(prepared.text)} chars)"
            )
            report.planned_posts.append(prepared)
            return True, None
        if prepared.rich_html:
            res = send_rich_fn(
                prepared.rich_html,
                prepared.text,
                disable_notification=prepared.disable_notification,
            )
        else:
            res = send_plain_fn(prepared.text, disable_notification=prepared.disable_notification)
        mode = "RICH" if res.used_rich else "FALLBACK"
        if res.ok:
            _record_ids(state, res)
            report.posts_sent.append(
                f"{prepared.post_type} [{mode}/{notif}] (message_id={res.message_id})"
            )
            return True, res.message_id
        if res.delivery_uncertain:
            report.posts_sent.append(f"{prepared.post_type} [DELIVERY UNCERTAIN]")
            return True, None
        report.errors.append(f"Failed sending {prepared.post_type}: {res.error}")
        return False, None

    def hook(
        state: BotState,
        report: Any,
        now_utc: datetime,
        active_cal: dict[str, Any] | None,
        dry_run: bool,
        message_prefix: str,
        fia_docs: list[FIADocument] | None = None,
        car_map: dict[str, str] | None = None,
    ) -> bool:
        if not active_cal:
            return False
        # Part B #5: OpenF1 ONLY runs within 6 hours after a session's scheduled end
        if not has_openf1_window_active(active_cal, now_utc):
            return False
        season_str = str(active_cal.get("season") or now_utc.year)
        if not season_str.isdigit():
            return False
        year = int(season_str)
        now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        changed = False

        # --- Part B #9: Pre-Season Testing detection from OpenF1 ---
        try:
            all_sessions = _get_sessions(year)
            record_source_health(state, "openf1", True, now_iso)
        except OpenF1Error as exc:
            record_source_health(state, "openf1", False, now_iso)
            logger.warning("OpenF1 unavailable: %s", exc)
            return False

        testing_sessions = [
            s
            for s in all_sessions
            if "test" in str(s.get("session_type") or "").lower()
            or "test" in str(s.get("session_name") or "").lower()
            or re.search(r"\bday\s+\d+\b", str(s.get("session_name") or ""), re.IGNORECASE)
        ]
        if testing_sessions:
            for idx_t, ts in enumerate(testing_sessions, start=1):
                sk = ts.get("session_key")
                end_raw = str(ts.get("date_end") or ts.get("date_start") or "")
                if not sk or not end_raw:
                    continue
                try:
                    end_dt = datetime.fromisoformat(end_raw.replace("Z", "+00:00")).astimezone(UTC)
                except ValueError:
                    continue
                t_key = f"{year}-testing-day{idx_t}"
                if t_key in state.posted_testing_days:
                    continue
                if end_dt <= now_utc <= end_dt + timedelta(hours=OPENF1_GIVE_UP_HOURS):
                    try:
                        b = _get_session_bundle(int(sk), need_laps=True, need_strategy=False)
                        rows = compute_practice_classification(
                            b.get("drivers", []), b.get("laps", [])
                        )
                        is_final = idx_t == len(testing_sessions)
                        t_post = format_testing_day_post(
                            idx_t,
                            rows,
                            season=season_str,
                            is_final_day=is_final,
                            overall_rows=rows if is_final else None,
                        )
                        if t_post:
                            ok_t, _ = _emit_post(
                                t_post, state, report, now_utc, dry_run, message_prefix
                            )
                            if ok_t:
                                state.posted_testing_days.append(t_key)
                                changed = True
                    except OpenF1Error:
                        pass

        # --- GP sessions: Practice Results, Session Recaps (+ Deleted Laps), Tyre Strategy ---
        from bot.fia_documents import fia_doc_identity_key, normalize_fia_pdf_url

        seen_fia = set(state.posted_fia_docs)
        seen_fia_keys = set(state.posted_fia_doc_keys)
        deleted_docs_all = [
            d
            for d in (fia_docs or [])
            if is_deleted_lap_times_doc(d)
            and d.pdf_url not in seen_fia
            and fia_doc_identity_key(d) not in seen_fia_keys
            and f"url:{normalize_fia_pdf_url(d.pdf_url)}" not in seen_fia_keys
        ]

        for ev in active_cal.get("events", []):
            if ev.get("tbc"):
                continue
            ev_round = int(ev.get("round") or 0)
            gp_name = str(ev.get("name") or "Grand Prix")
            gp_short = gp_name.lower().replace(" grand prix", "").strip()

            for sess_key, iso_val in (ev.get("sessions") or {}).items():
                start_utc, has_time = _parse_iso_utc(iso_val)
                if not start_utc or not has_time:
                    continue
                dur_min = SESSION_DURATION_MIN.get(sess_key, 60)
                ready_after = start_utc + timedelta(minutes=dur_min + 5)
                give_up_after = ready_after + timedelta(hours=OPENF1_GIVE_UP_HOURS)
                if not (ready_after <= now_utc <= give_up_after):
                    continue

                is_practice = sess_key in ("fp1", "fp2", "fp3")
                is_race_or_sprint = sess_key in ("gp", "sprint")
                prac_key = f"{year}-R{ev_round}-{sess_key}"
                recap_key = f"{year}-R{ev_round}-{sess_key}-rc"
                strat_key = f"{year}-R{ev_round}-{sess_key}-strat"

                need_practice = is_practice and prac_key not in state.posted_practices
                need_recap = recap_key not in state.posted_session_recaps
                need_strategy = is_race_or_sprint and strat_key not in state.posted_strategies

                if not (need_practice or need_recap or need_strategy):
                    continue

                matched = match_openf1_session(all_sessions, start_utc, sess_key)
                if not matched or not matched.get("session_key"):
                    continue
                if now_utc < _effective_ready_after(start_utc, dur_min, matched):
                    continue
                s_key = int(matched["session_key"])
                try:
                    bundle = _get_session_bundle(s_key, need_practice, need_strategy)
                except OpenF1Error as exc:
                    record_source_health(state, "openf1", False, now_iso)
                    logger.warning("OpenF1 unavailable for %s %s: %s", gp_name, sess_key, exc)
                    continue

                sess_label = SESSION_FULL_LABELS.get(sess_key, sess_key)

                # Practice results (FP1/FP2/FP3)
                if need_practice:
                    rows = compute_practice_classification(
                        bundle.get("drivers", []), bundle.get("laps", [])
                    )
                    prac_post = format_practice_results_post(gp_name, sess_label, rows)
                    if prac_post:
                        ok_p, _ = _emit_post(
                            prac_post, state, report, now_utc, dry_run, message_prefix
                        )
                        if ok_p:
                            state.posted_practices.append(prac_key)
                            changed = True

                # Session Recap from /race_control + Deleted Lap Times table & PDF reply
                if need_recap:
                    notable = extract_notable_race_control_events(bundle.get("race_control", []))
                    sess_del_docs = [
                        d
                        for d in deleted_docs_all
                        if gp_short in d.grand_prix.lower()
                        and match_deleted_lap_session_key(d) == sess_key
                        and d.pdf_url not in seen_fia
                    ]
                    del_rows: list[list[str]] = []
                    del_pdfs: list[tuple[bytes, str, str]] = []
                    if not dry_run:
                        for ddoc in sess_del_docs:
                            try:
                                pdf_b, fname = download_pdf_fn(ddoc.pdf_url)
                                del_rows.extend(extract_deleted_lap_rows(pdf_b, car_map=car_map))
                                cap = _apply_prefix(
                                    format_document_caption(ddoc, car_map=car_map), message_prefix
                                )
                                del_pdfs.append((pdf_b, fname, cap))
                            except FIADocumentsError:
                                pass
                    elif sess_del_docs:
                        del_rows = [
                            ["#—", f"{len(sess_del_docs)} deleted-lap PDF(s)", "—", "—", "attached"]
                        ]

                    if notable or del_rows:
                        rc_post = format_session_recap_post(
                            gp_name, sess_label, notable, deleted_lap_rows=del_rows or None
                        )
                        if rc_post:
                            ok_r, recap_msg_id = _emit_post(
                                rc_post, state, report, now_utc, dry_run, message_prefix
                            )
                            if ok_r:
                                state.posted_session_recaps.append(recap_key)
                                changed = True
                                if sess_del_docs:
                                    if dry_run:
                                        report.posts_sent.append(
                                            "[DRY-RUN] deleted_laps_media_group [SILENT] "
                                            f"({len(sess_del_docs)} PDF(s))"
                                        )
                                        report.planned_posts.append(
                                            TelegramPost(
                                                post_type="deleted_laps_media_group",
                                                text=_apply_prefix(
                                                    f"📎 Deleted laps PDFs ({len(sess_del_docs)}) "
                                                    f"replying to {sess_label} recap",
                                                    message_prefix,
                                                ),
                                                disable_notification=True,
                                            )
                                        )
                                    elif del_pdfs and recap_msg_id is not None:
                                        mg_res = send_media_group_fn(
                                            del_pdfs,
                                            reply_to_message_id=recap_msg_id,
                                            disable_notification=True,
                                        )
                                        if mg_res.ok:
                                            _record_ids(state, mg_res)
                                            report.posts_sent.append(
                                                "deleted_laps_media_group [SILENT] "
                                                f"(reply_to={recap_msg_id}, "
                                                f"ids={list(mg_res.message_ids)})"
                                            )
                                    for ddoc in sess_del_docs:
                                        state.posted_fia_docs.append(ddoc.pdf_url)
                                        seen_fia.add(ddoc.pdf_url)
                                        dk = fia_doc_identity_key(ddoc)
                                        if dk not in seen_fia_keys:
                                            state.posted_fia_doc_keys.append(dk)
                                            seen_fia_keys.add(dk)
                    else:
                        state.posted_session_recaps.append(recap_key)
                        if not dry_run:
                            changed = True

                # Race/Sprint tyre strategy + fastest pit stop (+ Phase 5 tyre strategy chart reply)
                if need_strategy:
                    finish_order = (finishing_order_by_round or {}).get(ev_round)
                    strat_summary = summarize_stints_and_pits(
                        bundle.get("drivers", []),
                        bundle.get("stints", []),
                        bundle.get("pit", []),
                        finishing_order_numbers=finish_order,
                    )
                    strat_post = format_strategy_and_pit_post(
                        gp_name,
                        is_sprint=(sess_key == "sprint"),
                        strategy_summary=strat_summary,
                    )
                    if strat_post:
                        ok_s, strat_msg_id = _emit_post(
                            strat_post, state, report, now_utc, dry_run, message_prefix
                        )
                        if ok_s:
                            state.posted_strategies.append(strat_key)
                            changed = True
                            chart_key = f"{year}-R{ev_round}-{sess_key}-strat-chart"
                            if chart_key not in state.posted_charts:
                                sprint_tag = "Sprint " if sess_key == "sprint" else ""
                                cap = _apply_prefix(
                                    f"🛞 {gp_name} — {sprint_tag}Tyre Strategy Chart",
                                    message_prefix,
                                )
                                if dry_run:
                                    if bundle.get("stints"):
                                        report.posts_sent.append(
                                            "[DRY-RUN] tyre_strategy_chart [SILENT]"
                                        )
                                        report.planned_posts.append(
                                            TelegramPost(
                                                post_type="tyre_strategy_chart",
                                                text=cap,
                                                disable_notification=True,
                                            )
                                        )
                                else:
                                    png = render_tyre_strategy_chart(
                                        gp_name,
                                        bundle.get("drivers", []),
                                        bundle.get("stints", []),
                                        finishing_order=finish_order,
                                        is_sprint=(sess_key == "sprint"),
                                    )
                                    if png:
                                        p_res = send_photo_fn(
                                            png,
                                            filename=f"{chart_key}.png",
                                            caption=cap,
                                            reply_to_message_id=strat_msg_id,
                                            disable_notification=True,
                                        )
                                        if p_res.ok or p_res.delivery_uncertain:
                                            if p_res.ok:
                                                _record_ids(state, p_res)
                                                report.posts_sent.append(
                                                    "tyre_strategy_chart [SILENT] "
                                                    f"(message_id={p_res.message_id}, "
                                                    f"reply_to={strat_msg_id})"
                                                )
                                            state.posted_charts.append(chart_key)
                                            changed = True

        return changed

    return hook
