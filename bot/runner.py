"""Polling, race-weekend automation, season rollover, highlights, and hardening engine."""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from bot.amendments import (
    build_result_record,
    build_standings_record,
    deserialize_sections,
    detect_amendments,
    format_results_amended_post,
    is_watch_active,
    merge_sections,
    prune_result_watch,
    reply_target_for,
    result_watch_key,
    serialize_sections,
)
from bot.calendar_diff import (
    diff_calendars,
    format_schedule_change_post,
    format_session_times_confirmed_post,
)
from bot.charts import (
    render_championship_progression_chart,
    render_constructors_progression_chart,
)
from bot.data_export import DEFAULT_SITE_DATA_DIR, export_round_archive, load_season_constructors
from bot.delivery import DeliveryGuard, resolve_pending
from bot.extras import (
    build_channel_description,
    build_dotd_poll,
    build_winner_poll,
    compute_teammate_battles,
    extract_penalty_points_from_pdf,
    fetch_per_round_constructor_standings,
    fetch_per_round_driver_standings,
    fetch_season_all_races_and_qualis,
    fetch_season_rounds_incremental,
    format_dotd_poll_result,
    format_monthly_penalty_points_summary,
    format_penalty_points_update_post,
    format_teammate_battles_post,
    update_penalty_points_tracker,
)
from bot.f1_data import (
    F1DataError,
    NoRaceYetError,
    estimate_current_lap,
    fetch_circuit_lap_stats,
    fetch_circuit_last_year_history,
    fetch_constructor_standings,
    fetch_driver_standings,
    fetch_last_qualifying_results,
    fetch_last_race_results,
    fetch_last_sprint_qualifying_results,
    fetch_last_sprint_results,
    fetch_open_meteo_weather,
    fetch_round_session,
    fetch_season_calendar,
    fetch_season_drivers,
    fetch_season_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    _extract_stewards_fields,
    _extract_summons_fields,
    _format_party_label,
    build_grouped_fia_reply,
    build_review_context,
    download_pdf,
    enrich_car_numbers,
    extract_pdf_text,
    fetch_f1_documents,
    fia_doc_identity_key,
    fia_pdf_text_hash,
    find_starting_grid_doc,
    find_summons_thread_id,
    format_document_caption,
    group_incident_fia_docs,
    infer_fia_doc_season,
    infer_fia_docs_season,
    is_deleted_lap_times_doc,
    is_loud_fia_document,
    is_notable_fia_document,
    normalize_fia_pdf_url,
    parse_starting_grid_pdf,
    record_summons_thread,
    reviewed_doc_number,
)
from bot.formatter import (
    EAT_TZ,
    STICKER_CHECKERED_FLAG,
    TelegramPost,
    _format_driver_code,
    _format_driver_full_name,
    _parse_iso_utc,
    apply_quiet_hours,
    format_calendar_post,
    format_countdown_post,
    format_monday_post,
    format_next_race_post,
    format_qualifying_split_posts,
    format_race_result_post,
    format_race_week_preview_post,
    format_session_finished_post,
    format_session_live_post,
    format_session_reminder_post,
    format_sprint_result_post,
    format_standings_and_title_reply,
    format_standings_post,
    format_starting_grid_post,
    format_weather_post,
    format_weekend_recap_post,
    format_weekly_health_post,
    is_quiet_hours_eat,
)
from bot.openf1_hook import (
    SESSION_DURATION_MIN,
    build_quali_speed_trace_png,
    build_race_position_chart_png,
    build_track_map_png,
    fetch_openf1_car_map_for_season,
)
from bot.runner_helpers import (
    MAX_FIA_POSTS_PER_RUN as MAX_FIA_POSTS_PER_RUN,
)
from bot.runner_helpers import (
    SCHEDULED_POST_MIN_HOUR_EAT as SCHEDULED_POST_MIN_HOUR_EAT,
)
from bot.runner_helpers import (
    RunReport as RunReport,
)
from bot.runner_helpers import (
    _apply_prefix_to_html as _apply_prefix_to_html,
)
from bot.runner_helpers import (
    _bump_health_post as _bump_health_post,
)
from bot.runner_helpers import (
    _calendar_has_upcoming_event as _calendar_has_upcoming_event,
)
from bot.runner_helpers import (
    _calendar_season_int as _calendar_season_int,
)
from bot.runner_helpers import (
    _extract_race_ref as _extract_race_ref,
)
from bot.runner_helpers import (
    _github_run_url as _github_run_url,
)
from bot.runner_helpers import (
    _parse_ymd as _parse_ymd,
)
from bot.runner_helpers import (
    _prefix_post as _prefix_post,
)
from bot.runner_helpers import (
    _record_msg_id as _record_msg_id,
)
from bot.runner_helpers import (
    _record_msg_ids as _record_msg_ids,
)
from bot.runner_helpers import (
    _resolve_active_calendar as _resolve_active_calendar,
)
from bot.runner_helpers import (
    _send_telegram_posts as _send_telegram_posts,
)
from bot.runner_helpers import (
    _update_pinned_standings_with_title as _update_pinned_standings_with_title,
)
from bot.runner_helpers import (
    resolve_active_calendar_with_source as resolve_active_calendar_with_source,
)
from bot.runner_helpers import (
    send_rate_limited_bot_status as send_rate_limited_bot_status,
)
from bot.season_review import build_season_review_bundle, send_season_review_sequence
from bot.snapshot import (
    build_run_snapshot,
    check_channel_site_consistency,
    export_from_snapshot,
    extract_snapshot_summary,
    format_data_mismatch_alert,
)
from bot.state import (
    DEFAULT_STATE_PATH,
    BotState,
    RoundRef,
    calendar_events_signature,
    compute_calendar_hashes,
    is_newer_round,
    is_source_due,
    load_state,
    make_round_ref,
    prune_old_state,
    record_source_health,
    rollover_season,
    save_state,
    should_run_weekly_keepalive,
)
from bot.telegram import (
    SendResult,
    delete_message,
    edit_message_text,
    edit_rich_message,
    pin_and_try_delete_service_message,
    pin_chat_message,
    probe_channel_message,
    send_document,
    send_media_group,
    send_message,
    send_photo,
    send_poll,
    send_rich_message,
    send_sticker,
    set_chat_description,
    stickers_enabled,
    stop_poll,
    unpin_chat_message,
)
from bot.youtube import (
    MAX_YOUTUBE_POSTS_PER_RUN,
    YouTubeError,
    YouTubeVideo,
    fetch_f1_youtube_videos,
    format_highlight_html,
    is_f1_highlight_video,
    is_loud_youtube_video,
)

logger = logging.getLogger(__name__)


def run_poll(
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    force_baseline: bool = False,
    dry_run: bool = False,
    now: datetime | None = None,
    initial_state_override: BotState | None = None,
    message_prefix: str = "",
    recorded_weather: bool = False,
    allow_preview_on_date: date | None = None,
    fia_max_remaining: int | None = None,
    quali_split_delay: float = 5.0,
    enable_stickers_override: bool | None = None,
    skip_calendar_change_check: bool = False,
    skip_intermediate_countdown_edits: bool = False,
    countdown_edit_interval_min: int = 1,
    respect_source_gates: bool = True,
    max_runtime_seconds: float | None = 90.0,
    enable_phase5_extras: bool | None = None,
    # Injectable hooks for testing, simulation, and replay
    fetch_schedule_fn: Callable[[str | int], dict[str, Any]] = fetch_season_schedule,
    fetch_calendar_fn: Callable[[int], dict[str, Any]] = fetch_season_calendar,
    fetch_drivers_fn: Callable[[str | int], dict[str, str]] = fetch_season_drivers,
    fetch_openf1_car_map_fn: Callable[[int], dict[str, str]] = fetch_openf1_car_map_for_season,
    fetch_race_fn: Callable[[], dict[str, Any]] = fetch_last_race_results,
    fetch_qualifying_fn: Callable[[], dict[str, Any]] = fetch_last_qualifying_results,
    fetch_sprint_qualifying_fn: Callable[
        [], dict[str, Any] | None
    ] = fetch_last_sprint_qualifying_results,
    fetch_sprint_fn: Callable[[], dict[str, Any]] = fetch_last_sprint_results,
    fetch_driver_standings_fn: Callable[[], dict[str, Any]] = fetch_driver_standings,
    fetch_constructor_standings_fn: Callable[[], dict[str, Any]] = fetch_constructor_standings,
    fetch_history_fn: Callable[[str, int], dict[str, Any] | None] = fetch_circuit_last_year_history,
    fetch_lap_stats_fn: Callable[..., tuple[int, float] | None] | None = None,
    fetch_weather_fn: Callable[[float, float, str, str], dict[str, Any]] = fetch_open_meteo_weather,
    fetch_fia_docs_fn: Callable[..., list[FIADocument]] = fetch_f1_documents,
    fetch_youtube_fn: Callable[[], list[YouTubeVideo]] = fetch_f1_youtube_videos,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] = download_pdf,
    send_rich_fn: Callable[..., SendResult] = send_rich_message,
    send_plain_fn: Callable[..., SendResult] = send_message,
    edit_plain_fn: Callable[..., SendResult] = edit_message_text,
    edit_rich_fn: Callable[..., SendResult] = edit_rich_message,
    pin_fn: Callable[..., SendResult] = pin_chat_message,
    unpin_fn: Callable[..., SendResult] = unpin_chat_message,
    delete_msg_fn: Callable[..., SendResult] = delete_message,
    send_doc_fn: Callable[..., SendResult] = send_document,
    send_media_group_fn: Callable[..., SendResult] = send_media_group,
    send_sticker_fn: Callable[..., SendResult] = send_sticker,
    send_photo_fn: Callable[..., SendResult] | None = None,
    send_poll_fn: Callable[..., SendResult] | None = None,
    stop_poll_fn: Callable[..., SendResult] | None = None,
    set_chat_description_fn: Callable[..., SendResult] | None = None,
    build_position_chart_fn: Callable[..., bytes | None] | None = None,
    build_quali_speed_chart_fn: Callable[..., bytes | None] | None = None,
    build_track_map_fn: Callable[..., bytes | None] | None = None,
    fetch_per_round_standings_fn: (
        Callable[[int | str, int], list[tuple[int, list[dict[str, Any]]]]] | None
    ) = None,
    fetch_per_round_constructor_standings_fn: (
        Callable[[int | str, int], list[tuple[int, list[dict[str, Any]]]]] | None
    ) = None,
    fetch_prev_driver_standings_fn: Callable[[int | str], dict[str, Any]] | None = None,
    export_data_dir: Path | None = None,
    fetch_season_races_qualis_fn: Callable[
        [int | str, int], tuple[list[dict[str, Any]], list[dict[str, Any]]]
    ]
    | None = None,
    openf1_hook_fn: Callable[..., bool] | None = None,
    fetch_round_session_fn: Callable[[str, int, str], dict[str, Any] | None] = fetch_round_session,
    probe_fn: Callable[[int], tuple[str, str]] | None = probe_channel_message,
    delivery_sleep_fn: Callable[[float], None] = time.sleep,
    skip_posts: bool = False,
    check_live_watcher_ok_fn: Callable[[], bool] | None = None,
) -> RunReport:
    """Execute one polling pass (or baseline initialization if state.json is missing)."""
    run_started_mono = time.monotonic()
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    now_eat = now_utc.astimezone(EAT_TZ)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Exclusive LiveWatcherDO ownership of pinned session status & channel description:
    # Python only takes over as a fallback when the Worker /health check fails or reports down.
    do_owns_live_ui = False
    _health_url = os.environ.get("LIVE_WATCHER_HEALTH_URL", "").strip()
    if check_live_watcher_ok_fn is not None:
        try:
            do_owns_live_ui = bool(check_live_watcher_ok_fn())
        except Exception:
            do_owns_live_ui = False
    elif _health_url:
        try:
            _hres = requests.get(_health_url, timeout=5)
            _hjson = _hres.json() if _hres.ok else {}
            do_owns_live_ui = bool(
                _hres.ok
                and not _hjson.get("paused")
                and (_hjson.get("liveWatcher") or {}).get("ok")
            )
        except Exception:
            do_owns_live_ui = False
    use_stickers = (
        stickers_enabled() if enable_stickers_override is None else enable_stickers_override
    )
    use_phase5 = (
        enable_phase5_extras
        if enable_phase5_extras is not None
        else (
            openf1_hook_fn is not None
            or any(
                fn is not None
                for fn in (
                    send_photo_fn,
                    send_poll_fn,
                    stop_poll_fn,
                    set_chat_description_fn,
                    build_position_chart_fn,
                    build_quali_speed_chart_fn,
                    build_track_map_fn,
                    fetch_per_round_standings_fn,
                    fetch_season_races_qualis_fn,
                )
            )
        )
    )
    _send_photo = send_photo_fn or send_photo
    _send_poll = send_poll_fn or send_poll
    _stop_poll = stop_poll_fn or stop_poll
    _set_desc = set_chat_description_fn or set_chat_description
    _build_pos_chart = build_position_chart_fn or build_race_position_chart_png
    _build_quali_chart = build_quali_speed_chart_fn or build_quali_speed_trace_png
    _build_track_map = build_track_map_fn or build_track_map_png
    _fetch_per_round_st = fetch_per_round_standings_fn or fetch_per_round_driver_standings
    _fetch_season_rq = fetch_season_races_qualis_fn or fetch_season_all_races_and_qualis
    _fetch_lap_stats = fetch_lap_stats_fn or (
        fetch_circuit_lap_stats if use_phase5 else (lambda *a, **kw: None)
    )
    report = RunReport(dry_run=dry_run)

    if initial_state_override is not None:
        existing_state: BotState | None = initial_state_override
    else:
        existing_state = None if force_baseline else load_state(state_path)
    is_baseline = force_baseline or existing_state is None
    report.is_baseline = is_baseline

    def _budget_exceeded() -> bool:
        if max_runtime_seconds is None:
            return False
        if (time.monotonic() - run_started_mono) >= max_runtime_seconds:
            if not report.timed_out:
                report.timed_out = True
                logger.warning(
                    "Reached hard runtime limit (%.0fs); stopping remaining steps.",
                    max_runtime_seconds,
                )
            return True
        return False

    # Load optional local fast-run cache (.run_cache.json) so off-season runs stay < 15s
    run_cache_path = state_path.parent / ".run_cache.json"
    local_cache: dict[str, Any] = {}
    if (
        not is_baseline
        and respect_source_gates
        and initial_state_override is None
        and state_path == DEFAULT_STATE_PATH
        and run_cache_path.exists()
    ):
        try:
            import json as _json

            local_cache = _json.loads(run_cache_path.read_text(encoding="utf-8"))
        except Exception:
            local_cache = {}

    gate_state = (
        BotState.from_dict(existing_state.to_dict()) if existing_state is not None else BotState()
    )
    if local_cache:
        for k, v in (local_cache.get("source_last_checked") or {}).items():
            if k not in gate_state.source_last_checked:
                gate_state.source_last_checked[k] = str(v)
        if gate_state.cached_active_calendar is None and local_cache.get("cached_active_calendar"):
            gate_state.cached_active_calendar = local_cache["cached_active_calendar"]
        if not gate_state.cached_season_calendars and isinstance(
            local_cache.get("cached_season_calendars"), dict
        ):
            gate_state.cached_season_calendars = dict(local_cache["cached_season_calendars"])

    # Source-isolated fetches with Part B fast-run gating and per-step timing
    current_schedule = None
    next_season_calendar = None
    last_race_data = None
    last_quali_data = None
    last_sq_data = None
    last_sprint_data = None
    fia_docs: list[FIADocument] = []
    yt_videos: list[YouTubeVideo] = []
    jolpica_ok = True
    fia_ok = True
    youtube_ok = True
    checked_sources_now: list[str] = []

    # 1. Calendar (checked on EVERY run — every 5 min — so schedule/TBC changes sync immediately)
    t0 = time.monotonic()
    cal_due = not _budget_exceeded()
    cal_is_fresh = False
    cal_fetch_failed = False
    if cal_due:
        try:
            current_schedule = fetch_schedule_fn("current")
        except F1DataError as exc:
            jolpica_ok = False
            cal_fetch_failed = True
            logger.warning("Could not fetch current schedule: %s", exc)
            report.errors.append(str(exc))

        season_str = str(
            (current_schedule or {}).get("MRData", {}).get("RaceTable", {}).get("season") or ""
        )
        next_season = int(season_str) + 1 if season_str.isdigit() else now_utc.year + 1

        try:
            next_season_calendar = fetch_calendar_fn(next_season)
        except F1DataError as exc:
            cal_fetch_failed = True
            logger.warning("Could not fetch %s calendar: %s", next_season, exc)

        active_cal, cal_is_fresh = resolve_active_calendar_with_source(
            current_schedule,
            next_season_calendar,
            now_utc,
            cached_active_calendar=gate_state.cached_active_calendar,
            cached_season_calendars=gate_state.cached_season_calendars,
        )
        if active_cal and cal_is_fresh:
            checked_sources_now.append("calendar")
        elif active_cal is None and gate_state.cached_active_calendar:
            active_cal = gate_state.cached_active_calendar
            cal_is_fresh = False
        report.step_timings["calendar"] = f"{time.monotonic() - t0:.2f}s"
    else:
        active_cal = gate_state.cached_active_calendar
        cal_is_fresh = False
        season_str = str((active_cal or {}).get("season") or "")
        report.step_timings["calendar"] = "0.00s(cached)"

    # Determine if we are on a race weekend (event overlaps [today - 3d, today + 4d])
    today_d = now_eat.date()
    has_nearby_event = False
    for ev in (active_cal or {}).get("events", []):
        sd = _parse_ymd(ev.get("start_date"))
        ed = _parse_ymd(ev.get("end_date") or ev.get("start_date"))
        if sd and ed and sd <= today_d + timedelta(days=4) and ed >= today_d - timedelta(days=3):
            has_nearby_event = True
            break
    is_fri_mon = now_utc.weekday() in (4, 5, 6, 0)

    # 2. Jolpica results/standings (every run Fri-Mon on race weekends, else every 6h)
    t0 = time.monotonic()
    jolpica_interval = 0 if (has_nearby_event and is_fri_mon) else 360
    jolpica_due = (
        is_baseline
        or not respect_source_gates
        or is_source_due(gate_state, "jolpica", now_utc, jolpica_interval)
    )
    if jolpica_due and not _budget_exceeded():
        try:
            last_race_data = fetch_race_fn()
        except NoRaceYetError:
            logger.info("No race result yet this season")
        except F1DataError as exc:
            jolpica_ok = False
            logger.warning("Could not fetch last race results: %s", exc)
            report.errors.append(str(exc))

        try:
            last_quali_data = fetch_qualifying_fn()
        except NoRaceYetError:
            logger.info("No qualifying result yet this season")
        except F1DataError as exc:
            logger.warning("Could not fetch last qualifying results: %s", exc)

        try:
            last_sq_data = fetch_sprint_qualifying_fn()
        except NoRaceYetError:
            logger.info("No sprint qualifying result yet this season")
        except F1DataError as exc:
            logger.warning("Could not fetch last sprint qualifying results: %s", exc)

        try:
            last_sprint_data = fetch_sprint_fn()
        except NoRaceYetError:
            logger.info("No sprint result yet this season")
        except F1DataError as exc:
            logger.warning("Could not fetch last sprint results: %s", exc)

        if jolpica_ok:
            checked_sources_now.append("jolpica")
        report.step_timings["jolpica"] = f"{time.monotonic() - t0:.2f}s"
    else:
        report.step_timings["jolpica"] = "0.00s(gated)"

    # 3. FIA documents (checked on EVERY run — every 5 min — all year)
    t0 = time.monotonic()
    fia_due = not _budget_exceeded()
    if fia_due:
        try:
            fia_docs = fetch_fia_docs_fn(limit=None)
            checked_sources_now.append("fia")
        except FIADocumentsError as exc:
            fia_ok = False
            logger.warning("Could not fetch FIA documents: %s", exc)
            report.errors.append(str(exc))
        report.step_timings["fia"] = f"{time.monotonic() - t0:.2f}s"
    else:
        report.step_timings["fia"] = "0.00s(budget)"

    # 4. YouTube RSS (every run Fri-Mon on race weekends, else every 60 min)
    t0 = time.monotonic()
    yt_interval = 0 if (has_nearby_event and is_fri_mon) else 60
    yt_due = (
        is_baseline
        or not respect_source_gates
        or is_source_due(gate_state, "youtube", now_utc, yt_interval)
    )
    if yt_due and not _budget_exceeded():
        try:
            yt_videos = fetch_youtube_fn()
            checked_sources_now.append("youtube")
        except YouTubeError as exc:
            youtube_ok = False
            logger.warning("Could not fetch YouTube RSS: %s", exc)
            report.errors.append(str(exc))
        report.step_timings["youtube"] = f"{time.monotonic() - t0:.2f}s"
    else:
        report.step_timings["youtube"] = "0.00s(gated)"

    race_ref = _extract_race_ref(last_race_data)
    quali_ref = _extract_race_ref(last_quali_data)
    sq_ref = _extract_race_ref(last_sq_data)
    sprint_ref = _extract_race_ref(last_sprint_data)

    cal_hash, cal_struct_hash = compute_calendar_hashes(active_cal) if active_cal else (None, None)
    active_season = str((active_cal or {}).get("season") or season_str or now_utc.year)

    # --- BASELINE MODE ---
    if is_baseline:
        seen_urls = list(dict.fromkeys(doc.pdf_url for doc in fia_docs))
        seen_keys = list(dict.fromkeys(fia_doc_identity_key(doc) for doc in fia_docs))
        seen_vids = list(dict.fromkeys(v.video_id for v in yt_videos))
        baseline_state = BotState(
            active_season=active_season,
            posted_fia_docs=seen_urls,
            posted_fia_doc_keys=seen_keys,
            posted_youtube_videos=seen_vids,
            last_race=race_ref,
            last_qualifying=quali_ref,
            last_sprint_qualifying=sq_ref,
            last_sprint=sprint_ref,
            calendar_hash=cal_hash,
            calendar_structure_hash=cal_struct_hash,
            last_weekly_post_date=None,
            last_run=now_iso,
        )
        print("=== BASELINE RECORDED (posted NOTHING) ===")
        print(f"  active_season:   {baseline_state.active_season}")
        print(f"  last_race:       {baseline_state.last_race}")
        print(f"  last_qualifying: {baseline_state.last_qualifying}")
        print(f"  last_sprint_q:   {baseline_state.last_sprint_qualifying}")
        print(f"  last_sprint:     {baseline_state.last_sprint}")
        print(
            f"  calendar:        season={active_cal.get('season') if active_cal else None}, "
            f"events={len(active_cal.get('events', [])) if active_cal else 0}, "
            f"hash={cal_hash[:12] if cal_hash else None}"
        )
        print(f"  fia_docs_seen:   {len(seen_urls)}")
        print(f"  youtube_seen:    {len(seen_vids)}")
        print(f"  last_run:        {now_iso}")
        if not dry_run:
            save_state(baseline_state, state_path)
            report.state_written = True
            print(f"  Saved state to {state_path}")
        else:
            print("  (dry-run: state.json not written)")
        return report

    # --- INCREMENTAL POLLING MODE ---
    assert existing_state is not None
    state = BotState.from_dict(existing_state.to_dict())
    state_changed = False

    # Phase 2 delivery guard: every channel send is classified ok / retry / unknown / refused.
    # Unknown posts are kept as "checking" and looked for by the next run (bot/delivery.py).
    raw_plain_fn = send_plain_fn
    raw_rich_fn = send_rich_fn
    raw_doc_fn = send_doc_fn
    guard = DeliveryGuard(
        state,
        now_utc,
        alert_fn=None if dry_run else raw_plain_fn,
        sleep=delivery_sleep_fn,
        enabled=not dry_run,
        skip_posts=skip_posts and not dry_run,
    )
    send_rich_fn = guard.wrap("rich", send_rich_fn)
    send_plain_fn = guard.wrap("plain", send_plain_fn)
    send_doc_fn = guard.wrap("document", send_doc_fn)
    send_media_group_fn = guard.wrap("media_group", send_media_group_fn)
    send_sticker_fn = guard.wrap("sticker", send_sticker_fn)
    _send_photo = guard.wrap("photo", _send_photo)
    _send_poll = guard.wrap("poll", _send_poll)
    edit_plain_fn = guard.wrap("edit_plain", edit_plain_fn)
    edit_rich_fn = guard.wrap("edit_rich", edit_rich_fn)
    pin_fn = guard.wrap("pin", pin_fn)
    unpin_fn = guard.wrap("unpin", unpin_fn)
    delete_msg_fn = guard.wrap("delete", delete_msg_fn)
    _stop_poll = guard.wrap("delete", _stop_poll)
    _set_desc = guard.wrap("delete", _set_desc)
    if skip_posts and not dry_run:
        logger.info(
            "Skip run after /resume: items from the pause are recorded as seen, not posted."
        )
        state_changed = True
    if (
        not dry_run
        and not skip_posts
        and any(p.get("status") == "checking" for p in state.pending_posts)
    ):
        for line in resolve_pending(
            state,
            now_utc,
            probe=probe_fn,
            guard=guard,
            send_rich_fn=raw_rich_fn,
            send_plain_fn=raw_plain_fn,
            send_doc_fn=raw_doc_fn,
            download_pdf_fn=download_pdf_fn,
            alert_fn=raw_plain_fn,
        ):
            logger.info("Delivery check: %s", line)
            report.posts_sent.append(f"delivery_check: {line}")

    # Update health & source status in memory
    state.health_stats["runs"] = int(state.health_stats.get("runs") or 0) + 1
    record_source_health(state, "jolpica", jolpica_ok, now_iso)
    record_source_health(state, "fia", fia_ok, now_iso)
    record_source_health(state, "youtube", youtube_ok, now_iso)

    active_events = (active_cal or {}).get("events") or []
    gp_events = [ev for ev in active_events if ev.get("round") is not None]
    total_rounds = len(gp_events)

    # Part B #6: Season rollover detection (when the first event of a new season starts)
    if active_events and active_season.isdigit():
        first_start = _parse_ymd(active_events[0].get("start_date"))
        if first_start and now_utc.date() >= first_start and rollover_season(state, active_season):
            logger.info("Season rolled over to %s.", active_season)
            state_changed = True

    # Part B #7: Strict per-season car number -> driver mapping.
    # A document from season X must ONLY use season X's driver list (Jolpica X, then OpenF1 X).
    # If season X has no data yet, return {} so captions/replies/exports show "Car N" with no name.
    # Never fall back to season X-1 for a season X document.
    car_maps_by_season: dict[str, dict[str, str]] = {}

    def _car_map_for_season(season: str | None) -> dict[str, str]:
        if not season or not season.isdigit():
            return {}
        if season in car_maps_by_season:
            return car_maps_by_season[season]
        if _budget_exceeded():
            return {}
        resolved: dict[str, str] = {}
        try:
            resolved = fetch_drivers_fn(season) or {}
        except F1DataError:
            resolved = {}
        if not resolved:
            try:
                resolved = fetch_openf1_car_map_fn(int(season)) or {}
            except Exception:
                resolved = {}
        car_maps_by_season[season] = resolved
        return resolved

    def _car_map_for_doc(doc: FIADocument) -> dict[str, str]:
        doc_season = infer_fia_doc_season(doc)
        if not doc_season:
            doc_season = infer_fia_docs_season(fia_docs) or (
                active_season if active_season.isdigit() else None
            )
        return _car_map_for_season(doc_season)

    def _car_map_for_docs(docs: list[FIADocument]) -> dict[str, str]:
        if not docs:
            return {}
        season = infer_fia_docs_season(docs) or (active_season if active_season.isdigit() else None)
        return _car_map_for_season(season)

    def _fia_review_context(docs: list[FIADocument]) -> dict[str, object] | None:
        """For a Right of Review decision: the reviewed document's Decision (from its recorded
        PDF) and the same season's constructors' standings. None for every other document."""
        for d in docs:
            num = reviewed_doc_number(d)
            if not num:
                continue
            season = infer_fia_doc_season(d) or (active_season if active_season.isdigit() else None)
            key = fia_doc_identity_key(d).rsplit("|", 1)[0] + f"|doc:{num}"
            rec = state.fia_doc_records.get(key) or {}
            reviewed_text = None
            if rec.get("url"):
                try:
                    reviewed_text = extract_pdf_text(download_pdf_fn(str(rec["url"]))[0])
                except Exception:
                    reviewed_text = None
            return build_review_context(reviewed_text, load_season_constructors(season))
        return None

    def _emit_sticker(sticker_id: str, label: str) -> None:
        if not use_stickers:
            return
        # Part A #1: ALL stickers are SILENT
        if dry_run:
            report.posts_sent.append(f"[DRY-RUN] {label} [SILENT]")
            report.planned_posts.append(
                TelegramPost(post_type=label, text=f"🏁 [{label}]", disable_notification=True)
            )
            return
        res = send_sticker_fn(sticker_id, disable_notification=True)
        if res.ok:
            _record_msg_id(state, res.message_id)
            _bump_health_post(state, silent=True)
            report.posts_sent.append(f"{label} [SILENT] (message_id={res.message_id})")

    def _post_content_hash_key(post: TelegramPost) -> str:
        import hashlib as _hashlib

        digest = _hashlib.sha256(post.text.encode("utf-8")).hexdigest()[:16]
        return f"{post.post_type}:{digest}"

    def _is_recent_duplicate(post: TelegramPost) -> bool:
        hkey = _post_content_hash_key(post)
        prev_iso = state.recent_post_hashes.get(hkey)
        if not prev_iso:
            return False
        try:
            prev_dt = datetime.fromisoformat(str(prev_iso).replace("Z", "+00:00")).astimezone(UTC)
            return (now_utc - prev_dt).total_seconds() < 7 * 86400
        except ValueError:
            return False

    def _emit_posts_with_id(
        posts: list[TelegramPost],
        *,
        delay_between: float = 0.0,
        reply_to_message_id: int | None = None,
        skip_dedup: bool = False,
    ) -> tuple[bool, int | None]:
        if not posts:
            return False, None
        prepared = [apply_quiet_hours(_prefix_post(p, message_prefix), now_utc) for p in posts]
        if not skip_dedup:
            filtered: list[TelegramPost] = []
            for p in prepared:
                if _is_recent_duplicate(p):
                    logger.warning("Safety net suppressed duplicate %s within 7 days.", p.post_type)
                    continue
                filtered.append(p)
            if not filtered:
                return True, None
            prepared = filtered
        if dry_run:
            for p in prepared:
                notif = "SILENT" if p.disable_notification else "LOUD"
                report.posts_sent.append(f"[DRY-RUN] {p.post_type} [{notif}] ({len(p.text)} chars)")
                report.planned_posts.append(p)
            return True, None
        ok_to_mark, had_err, logs, last_id = _send_telegram_posts(
            prepared,
            state,
            now_iso,
            rich_sender=send_rich_fn,
            plain_sender=send_plain_fn,
            delay_between_posts=delay_between,
            reply_to_message_id=reply_to_message_id,
        )
        if ok_to_mark and not had_err and not skip_dedup:
            for p in prepared:
                state.recent_post_hashes[_post_content_hash_key(p)] = now_iso
        report.posts_sent.extend(logs)
        if had_err:
            report.errors.append(f"Failed to send {prepared[0].post_type}.")
        return ok_to_mark, last_id

    def _emit_posts(posts: list[TelegramPost], *, delay_between: float = 0.0) -> bool:
        ok, _ = _emit_posts_with_id(posts, delay_between=delay_between)
        return ok

    def _emit_photo(
        png_bytes: bytes | None,
        post_type: str,
        filename: str,
        caption: str,
        *,
        reply_to_message_id: int | None = None,
    ) -> tuple[bool, int | None]:
        prefixed_cap = _apply_prefix_to_html(caption, message_prefix)
        if dry_run:
            if png_bytes is None:
                return False, None
            report.posts_sent.append(f"[DRY-RUN] {post_type} [SILENT]")
            report.planned_posts.append(
                TelegramPost(post_type=post_type, text=prefixed_cap, disable_notification=True)
            )
            return True, None
        if not png_bytes:
            return False, None
        res = _send_photo(
            png_bytes,
            filename=filename,
            caption=prefixed_cap,
            reply_to_message_id=reply_to_message_id,
            disable_notification=True,
        )
        if res.ok:
            _record_msg_id(state, res.message_id)
            _bump_health_post(state, silent=True)
            r_tag = f", reply_to={reply_to_message_id}" if reply_to_message_id else ""
            report.posts_sent.append(f"{post_type} [SILENT] (message_id={res.message_id}{r_tag})")
            return True, res.message_id
        if res.delivery_uncertain:
            report.posts_sent.append(f"{post_type} [DELIVERY UNCERTAIN]")
            return True, None
        logger.warning("Failed sending photo %s: %s", post_type, res.error)
        return False, None

    def _find_event_session_utc(round_num: int, sess_key: str) -> datetime | None:
        for ev in active_events:
            if int(ev.get("round") or 0) == round_num:
                dt, has_t = _parse_iso_utc((ev.get("sessions") or {}).get(sess_key))
                if dt and has_t:
                    return dt
        return None

    # Phase 5 #3: Close any expired polls (even if a run was missed!)
    if use_phase5:
        for p_key, p_rec in list(state.active_polls.items()):
            if p_rec.get("closed"):
                continue
            close_raw = str(p_rec.get("close_at_utc") or "")
            if not close_raw:
                continue
            try:
                close_dt = datetime.fromisoformat(close_raw.replace("Z", "+00:00")).astimezone(UTC)
            except ValueError:
                continue
            if now_utc >= close_dt:
                mid = p_rec.get("message_id")
                if dry_run:
                    report.posts_sent.append(f"[DRY-RUN] stop_poll({p_key}) [SILENT]")
                    report.planned_posts.append(
                        TelegramPost(
                            post_type=f"stop_poll_{p_rec.get('kind', 'poll')}",
                            text=_apply_prefix_to_html(f"🔒 Closed poll: {p_key}", message_prefix),
                            disable_notification=True,
                        )
                    )
                elif mid is not None:
                    s_res = _stop_poll(int(mid))
                    if s_res.ok:
                        p_rec["closed"] = True
                        if p_rec.get("kind") == "dotd" and s_res.poll_options:
                            res_line = format_dotd_poll_result(s_res.poll_options)
                            if res_line:
                                p_rec["result_line"] = res_line
                        state_changed = True
                        report.posts_sent.append(f"stop_poll({p_key}) [SILENT] (message_id={mid})")
                    elif (
                        s_res.delivery_uncertain
                        or "already been closed" in (s_res.error or "").lower()
                    ):
                        p_rec["closed"] = True
                        state_changed = True
                else:
                    p_rec["closed"] = True
                    state_changed = True

    today_eat = now_eat.date()
    week_start = today_eat - timedelta(days=today_eat.weekday())
    week_end = week_start + timedelta(days=6)
    this_week_event: dict[str, Any] | None = None
    for ev in active_events:
        sd = _parse_ymd(ev.get("start_date"))
        ed = _parse_ymd(ev.get("end_date") or ev.get("start_date"))
        if sd and ed and sd <= week_end and ed >= week_start:
            this_week_event = ev
            break

    # Part A #2: ONE Session Status Message per session (⏰ -> 🟢 LIVE -> 🏁 finished)
    # Plus Starting Grid 2h before Sprint & Race
    for ev in active_events:
        if ev.get("tbc"):
            continue
        ev_round = ev.get("round") or 0
        gp_name = str(ev.get("name") or "Grand Prix")
        for sess_key, iso_val in (ev.get("sessions") or {}).items():
            start_utc, has_time = _parse_iso_utc(iso_val)
            if not start_utc or not has_time:
                continue
            delta_min = (start_utc - now_utc).total_seconds() / 60.0
            dur_min = SESSION_DURATION_MIN.get(sess_key, 60)
            status_key = f"{active_season}-R{ev_round}-{sess_key}"
            status_entry = state.session_status_messages.get(status_key)

            # Stage 1: T-65 min -> send ONE status message (SILENT) & PIN it, then edit ticks
            # Skipped when LiveWatcherDO is healthy (exclusive owner of pinned status).
            if not do_owns_live_ui and 0 < delta_min <= 65:
                mins_rem_int = int(round(delta_min))
                rem_post = _prefix_post(
                    format_session_reminder_post(gp_name, sess_key, start_utc, mins_rem_int),
                    message_prefix,
                )
                if status_entry is None:
                    if dry_run:
                        report.posts_sent.append(
                            "[DRY-RUN] session_status(reminder+PIN) [SILENT] "
                            f"({len(rem_post.text)} chars)"
                        )
                        report.planned_posts.append(rem_post)
                    else:
                        res = send_plain_fn(rem_post.text, disable_notification=True)
                        if res.ok and res.message_id is not None:
                            _record_msg_id(state, res.message_id)
                            _bump_health_post(state, silent=True)
                            pinned_ok = False
                            if use_phase5:
                                p_res, _ = pin_and_try_delete_service_message(
                                    res.message_id,
                                    disable_notification=True,
                                    pin_fn=pin_fn,
                                    delete_fn=delete_msg_fn,
                                )
                                pinned_ok = bool(p_res.ok)
                            state.session_status_messages[status_key] = {
                                "message_id": res.message_id,
                                "stage": "reminder",
                                "last_text": rem_post.text,
                                "pinned": pinned_ok,
                                "last_edit_min": mins_rem_int,
                            }
                            state_changed = True
                            pin_tag = "+PINNED" if pinned_ok else ""
                            report.posts_sent.append(
                                f"session_status(reminder{pin_tag}) [SILENT] "
                                f"(message_id={res.message_id})"
                            )
                        elif res.delivery_uncertain:
                            state.session_status_messages[status_key] = {
                                "message_id": None,
                                "stage": "reminder",
                                "last_text": rem_post.text,
                                "pinned": False,
                            }
                            state_changed = True
                elif (
                    not skip_intermediate_countdown_edits
                    and status_entry.get("stage") == "reminder"
                    and status_entry.get("last_text") != rem_post.text
                    and (
                        countdown_edit_interval_min <= 1
                        or abs(int(status_entry.get("last_edit_min", 999)) - mins_rem_int)
                        >= countdown_edit_interval_min
                    )
                ):
                    msg_id = status_entry.get("message_id")
                    if dry_run:
                        report.posts_sent.append(
                            f"[DRY-RUN] session_status(countdown/EDIT #{msg_id}) [SILENT]"
                        )
                        report.planned_posts.append(rem_post)
                    elif msg_id is not None:
                        edit_res = edit_plain_fn(msg_id, rem_post.text)
                        if edit_res.ok or edit_res.delivery_uncertain:
                            status_entry["last_text"] = rem_post.text
                            status_entry["last_edit_min"] = mins_rem_int
                            state_changed = True
                            report.posts_sent.append(
                                f"session_status(countdown/EDITED) [SILENT] (message_id={msg_id})"
                            )

            # Stage 2: During session -> EDIT status message with elapsed (+ est. laps)
            elif not do_owns_live_ui and -dur_min < delta_min <= 0:
                elapsed_sec = max(0.0, (now_utc - start_utc).total_seconds())
                mins_in = max(0, int(round(-delta_min)))
                mins_left = max(0, dur_min - mins_in)

                est_lap: int | None = None
                total_laps: int | None = None
                if sess_key in ("gp", "sprint"):
                    cached_ls = status_entry.get("lap_stats") if status_entry else None
                    if cached_ls is None:
                        cid_ev = str(ev.get("circuit_id") or "")
                        yr_ev = int(active_season) if active_season.isdigit() else now_utc.year
                        ls = _fetch_lap_stats(cid_ev, yr_ev, is_sprint=(sess_key == "sprint"))
                        if ls is not None:
                            cached_ls = [ls[0], ls[1]]
                            if status_entry is not None:
                                status_entry["lap_stats"] = cached_ls
                                state_changed = True
                    if cached_ls and len(cached_ls) == 2:
                        total_laps = int(cached_ls[0])
                        est_lap = estimate_current_lap(elapsed_sec, total_laps, float(cached_ls[1]))

                live_post = _prefix_post(
                    format_session_live_post(
                        gp_name,
                        sess_key,
                        minutes_in=mins_in,
                        minutes_left=mins_left,
                        est_lap=est_lap,
                        total_laps=total_laps,
                    ),
                    message_prefix,
                )
                msg_id = status_entry.get("message_id") if status_entry else None
                if status_entry is None:
                    # Only send fresh LIVE message if within 15 min of start
                    if delta_min >= -15:
                        if dry_run:
                            report.posts_sent.append(
                                "[DRY-RUN] session_status(live/SEND+PIN) [SILENT]"
                            )
                            report.planned_posts.append(live_post)
                        else:
                            res = send_plain_fn(live_post.text, disable_notification=True)
                            if res.ok and res.message_id is not None:
                                _record_msg_id(state, res.message_id)
                                _bump_health_post(state, silent=True)
                                pinned_ok = False
                                if use_phase5:
                                    p_res, _ = pin_and_try_delete_service_message(
                                        res.message_id,
                                        disable_notification=True,
                                        pin_fn=pin_fn,
                                        delete_fn=delete_msg_fn,
                                    )
                                    pinned_ok = bool(p_res.ok)
                                state.session_status_messages[status_key] = {
                                    "message_id": res.message_id,
                                    "stage": "live",
                                    "last_text": live_post.text,
                                    "pinned": pinned_ok,
                                    "last_edit_min": mins_in,
                                }
                                state_changed = True
                                report.posts_sent.append(
                                    f"session_status(live) [SILENT] (message_id={res.message_id})"
                                )
                elif status_entry.get("stage") != "live" or (
                    not skip_intermediate_countdown_edits
                    and status_entry.get("last_text") != live_post.text
                    and (
                        countdown_edit_interval_min <= 1
                        or abs(mins_in - int(status_entry.get("last_edit_min", -999)))
                        >= countdown_edit_interval_min
                    )
                ):
                    if dry_run:
                        report.posts_sent.append(
                            f"[DRY-RUN] session_status(live/EDIT #{msg_id}) [SILENT]"
                        )
                        report.planned_posts.append(live_post)
                    elif msg_id is not None:
                        edit_res = edit_plain_fn(msg_id, live_post.text)
                        if edit_res.ok or edit_res.delivery_uncertain:
                            status_entry["stage"] = "live"
                            status_entry["last_text"] = live_post.text
                            status_entry["last_edit_min"] = mins_in
                            state_changed = True
                            report.posts_sent.append(
                                f"session_status(live/EDITED) [SILENT] (message_id={msg_id})"
                            )

            # Stage 3: At session end -> EDIT to "🏁 <Session> finished" & UNPIN status msg
            elif (
                not do_owns_live_ui
                and delta_min <= -dur_min
                and status_entry is not None
                and status_entry.get("stage") != "finished"
            ):
                msg_id = status_entry.get("message_id")
                fin_post = _prefix_post(
                    format_session_finished_post(gp_name, sess_key), message_prefix
                )
                if dry_run:
                    report.posts_sent.append(
                        f"[DRY-RUN] session_status(finished/EDIT+UNPIN #{msg_id}) [SILENT]"
                    )
                    report.planned_posts.append(fin_post)
                elif msg_id is not None:
                    edit_res = edit_plain_fn(msg_id, fin_post.text)
                    if edit_res.ok or edit_res.delivery_uncertain:
                        status_entry["stage"] = "finished"
                        status_entry["last_text"] = fin_post.text
                        if status_entry.get("pinned"):
                            unpin_fn(msg_id)
                            status_entry["pinned"] = False
                        state_changed = True
                        report.posts_sent.append(
                            "session_status(finished/EDITED+UNPINNED) [SILENT] "
                            f"(message_id={msg_id})"
                        )

            # Starting Grid: 2 hours before Sprint and Race
            if sess_key in ("sprint", "gp") and 0 < delta_min <= 120:
                is_sprint_grid = sess_key == "sprint"
                grid_key = f"{active_season}-R{ev_round}-{'sprint' if is_sprint_grid else 'race'}"
                if grid_key not in state.posted_grids:
                    fia_grid_rows = None
                    fia_doc_title = None
                    grid_doc = find_starting_grid_doc(fia_docs, gp_name, is_sprint=is_sprint_grid)
                    if grid_doc is not None:
                        try:
                            pdf_bytes, _ = download_pdf_fn(grid_doc.pdf_url)
                            parsed_rows = parse_starting_grid_pdf(pdf_bytes)
                            if parsed_rows:
                                fia_grid_rows = parsed_rows
                                fia_doc_title = grid_doc.title
                        except FIADocumentsError:
                            pass

                    q_source = last_sq_data if is_sprint_grid else last_quali_data
                    q_source_ref = sq_ref if is_sprint_grid else quali_ref
                    if q_source_ref != make_round_ref(active_season, ev_round):
                        q_source = None

                    grid_post = format_starting_grid_post(
                        gp_name,
                        is_sprint=is_sprint_grid,
                        qualifying_data=q_source,
                        fia_grid_rows=fia_grid_rows,
                        fia_doc_title=fia_doc_title,
                    )
                    if grid_post and _emit_posts([grid_post]):
                        state.posted_grids.append(grid_key)
                        state_changed = True

    # Race Week Preview (Monday >= 09:00 EAT, or replay opening day >= 09:00 EAT)
    is_preview_day = (now_eat.weekday() == 0) or (
        allow_preview_on_date is not None and today_eat == allow_preview_on_date
    )
    if (
        is_preview_day
        and now_eat.hour >= SCHEDULED_POST_MIN_HOUR_EAT
        and this_week_event is not None
    ):
        ev_round = this_week_event.get("round") or 0
        preview_key = f"{active_season}-R{ev_round}"
        if preview_key not in state.posted_previews:
            history = None
            cid = str(this_week_event.get("circuit_id") or "")
            prev_season = int(active_season) - 1 if active_season.isdigit() else now_utc.year - 1
            if cid:
                try:
                    history = fetch_history_fn(cid, prev_season)
                except F1DataError:
                    history = None
            preview_post = format_race_week_preview_post(
                this_week_event,
                season=active_season,
                total_rounds=total_rounds,
                last_year_history=history,
            )
            track_msg_id: int | None = None
            if use_phase5:
                gp_n = str(this_week_event.get("name") or "Grand Prix")
                yr_hint = int(active_season) if active_season.isdigit() else now_utc.year
                t_png = _build_track_map(gp_n, cid, yr_hint)
                if t_png:
                    _, track_msg_id = _emit_photo(
                        t_png,
                        "track_map",
                        f"{cid or 'circuit'}.png",
                        f"🗺 {gp_n} — Circuit Map",
                    )
            ok_prev, _ = _emit_posts_with_id([preview_post], reply_to_message_id=track_msg_id)
            if ok_prev:
                state.posted_previews.append(preview_key)
                state_changed = True

    # Monday Merged Post (>= 09:00 EAT): Recap + Countdown + Weekly Health
    if now_eat.weekday() == 0 and now_eat.hour >= SCHEDULED_POST_MIN_HOUR_EAT:
        today_str = today_eat.strftime("%Y-%m-%d")
        if this_week_event is None:
            recap_post: TelegramPost | None = None
            recap_key_to_mark: str | None = None

            if last_race_data and race_ref:
                races_list = last_race_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                if races_list:
                    r_obj = races_list[0]
                    r_date = _parse_ymd(r_obj.get("date"))
                    if r_date and 0 < (today_eat - r_date).days <= 2:
                        r_key = f"{race_ref['season']}-R{race_ref['round']}"
                        if r_key not in state.posted_recaps:
                            results = r_obj.get("Results") or []
                            winner = (
                                _format_driver_full_name(results[0].get("Driver", {}))
                                if results
                                else "Unknown"
                            )
                            fastest_lap = None
                            for item in results:
                                fl = item.get("FastestLap")
                                if isinstance(fl, dict) and str(fl.get("rank")) == "1":
                                    fl_t = str((fl.get("Time") or {}).get("time") or "")
                                    fl_d = _format_driver_full_name(item.get("Driver", {}))
                                    fastest_lap = f"{fl_d} ({fl_t})" if fl_t else fl_d
                                    break
                            pole = None
                            if quali_ref == race_ref and last_quali_data:
                                q_races = (
                                    last_quali_data.get("MRData", {})
                                    .get("RaceTable", {})
                                    .get("Races", [])
                                )
                                if q_races and q_races[0].get("QualifyingResults"):
                                    pole = _format_driver_full_name(
                                        q_races[0]["QualifyingResults"][0].get("Driver", {})
                                    )
                            sprint_winner = None
                            if sprint_ref == race_ref and last_sprint_data:
                                s_races = (
                                    last_sprint_data.get("MRData", {})
                                    .get("RaceTable", {})
                                    .get("Races", [])
                                )
                                if s_races and s_races[0].get("SprintResults"):
                                    sprint_winner = _format_driver_full_name(
                                        s_races[0]["SprintResults"][0].get("Driver", {})
                                    )
                            standings_leader = None
                            try:
                                ds = fetch_driver_standings_fn()
                                d_lists = (
                                    ds.get("MRData", {})
                                    .get("StandingsTable", {})
                                    .get("StandingsLists", [])
                                )
                                if d_lists and d_lists[0].get("DriverStandings"):
                                    top = d_lists[0]["DriverStandings"][0]
                                    top_name = _format_driver_full_name(top.get("Driver", {}))
                                    standings_leader = f"{top_name} ({top.get('points')} pts)"
                            except F1DataError:
                                pass
                            recap_post = format_weekend_recap_post(
                                gp_name=str(r_obj.get("raceName") or "Grand Prix"),
                                winner=winner,
                                pole=pole,
                                fastest_lap=fastest_lap,
                                sprint_winner=sprint_winner,
                                standings_leader=standings_leader,
                            )
                            recap_key_to_mark = r_key

            countdown_post: TelegramPost | None = None
            if state.last_countdown_date != today_str:
                upcoming_gps = [
                    ev
                    for ev in gp_events
                    if (_parse_ymd(ev.get("start_date")) or date.min) > today_eat
                ]
                testing_ev = next(
                    (
                        ev
                        for ev in active_events
                        if "testing" in str(ev.get("name", "")).lower()
                        and (_parse_ymd(ev.get("end_date") or ev.get("start_date")) or date.min)
                        >= today_eat
                    ),
                    None,
                )
                if upcoming_gps:
                    nxt = upcoming_gps[0]
                    nxt_date = _parse_ymd(nxt.get("start_date"))
                    if nxt_date:
                        countdown_post = format_countdown_post(
                            nxt,
                            days_until=(nxt_date - today_eat).days,
                            preseason_testing=testing_ev,
                        )

            merged_monday = format_monday_post(recap_post=recap_post, countdown_post=countdown_post)
            if merged_monday:
                extra_blocks: list[str] = []
                dotd_keys_to_mark: list[str] = []
                if use_phase5:
                    for pk, pr in state.active_polls.items():
                        if (
                            pr.get("kind") == "dotd"
                            and pr.get("closed")
                            and not pr.get("announced")
                            and pr.get("result_line")
                        ):
                            extra_blocks.append(str(pr["result_line"]))
                            dotd_keys_to_mark.append(pk)
                    ym_now = today_eat.strftime("%Y-%m")
                    if today_eat.day <= 7 and state.last_penalty_summary_month != ym_now:
                        pp_sum = format_monthly_penalty_points_summary(state.penalty_points)
                        if pp_sum:
                            extra_blocks.append(pp_sum)
                if state.last_health_post_date != today_str:
                    health_p = format_weekly_health_post(state.health_stats, state.source_status)
                    extra_blocks.append(health_p.text)
                if extra_blocks:
                    merged_monday = TelegramPost(
                        post_type=merged_monday.post_type,
                        text=merged_monday.text + "\n\n" + "\n\n".join(extra_blocks),
                        rich_html=None,
                        disable_notification=True,
                    )
                if _emit_posts([merged_monday]):
                    if recap_key_to_mark:
                        state.posted_recaps.append(recap_key_to_mark)
                    if countdown_post:
                        state.last_countdown_date = today_str
                    for pk in dotd_keys_to_mark:
                        state.active_polls[pk]["announced"] = True
                    if use_phase5 and today_eat.day <= 7:
                        state.last_penalty_summary_month = today_eat.strftime("%Y-%m")
                    if state.last_health_post_date != today_str:
                        state.last_health_post_date = today_str
                        state.health_stats = {
                            "runs": 0,
                            "posts_loud": 0,
                            "posts_silent": 0,
                            "errors": 0,
                        }
                    state_changed = True
        elif state.last_health_post_date != today_str:
            # Race week Monday: standalone SILENT weekly health (+ monthly penalty summary)
            health_p = format_weekly_health_post(state.health_stats, state.source_status)
            if (
                use_phase5
                and today_eat.day <= 7
                and state.last_penalty_summary_month != today_eat.strftime("%Y-%m")
            ):
                pp_sum = format_monthly_penalty_points_summary(state.penalty_points)
                if pp_sum:
                    health_p = TelegramPost(
                        post_type=health_p.post_type,
                        text=f"{health_p.text}\n\n{pp_sum}",
                        rich_html=None,
                        disable_notification=True,
                    )
            if _emit_posts([health_p]):
                state.last_health_post_date = today_str
                state.health_stats = {"runs": 0, "posts_loud": 0, "posts_silent": 0, "errors": 0}
                if use_phase5 and today_eat.day <= 7:
                    state.last_penalty_summary_month = today_eat.strftime("%Y-%m")
                state_changed = True

    # Weather (Thursday >= 09:00 EAT)
    if (
        now_eat.weekday() == 3
        and now_eat.hour >= SCHEDULED_POST_MIN_HOUR_EAT
        and this_week_event is not None
    ):
        ev_round = this_week_event.get("round") or 0
        weather_key = f"{active_season}-R{ev_round}"
        lat = this_week_event.get("lat")
        lon = this_week_event.get("long")
        sd = this_week_event.get("start_date")
        ed = this_week_event.get("end_date") or sd
        if (
            weather_key not in state.posted_weather
            and lat is not None
            and lon is not None
            and sd
            and ed
        ):
            try:
                w_data = fetch_weather_fn(float(lat), float(lon), str(sd), str(ed))
                w_post = format_weather_post(this_week_event, w_data, recorded=recorded_weather)
                if _emit_posts([w_post]):
                    state.posted_weather.append(weather_key)
                    state_changed = True
            except F1DataError as exc:
                logger.warning("Could not fetch Open-Meteo weather: %s", exc)

    def _watch_result(data: dict[str, Any] | None, kind: str, message_id: int | None) -> None:
        """Snapshot a just-posted result so amended classifications are detected for 7 days."""
        nonlocal state_changed
        rec = build_result_record(data, kind, message_id=message_id, now_utc=now_utc)
        if rec is None:
            return
        state.result_watch[result_watch_key(rec["season"], rec["round"], kind)] = rec
        state_changed = True

    # New Sprint Qualifying result -> 3 split rich posts (SQ1/SQ2 SILENT, SQ3 LOUD + silent sticker)
    if (
        is_newer_round(sq_ref, state.last_sprint_qualifying, min_season=state.active_season)
        and last_sq_data
    ):
        sq_posts = format_qualifying_split_posts(last_sq_data, is_sprint_quali=True)
        if sq_posts:
            ok_all = True
            for idx, sp in enumerate(sq_posts):
                if idx > 0 and not dry_run and quali_split_delay > 0:
                    time.sleep(quali_split_delay)
                if sp.post_type.endswith("_sq3"):
                    _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_pole")
                if not _emit_posts([sp]):
                    ok_all = False
                    break
            if ok_all:
                state.last_sprint_qualifying = sq_ref
                state_changed = True

    # New Qualifying result -> 3 split rich posts (Q1/Q2 SILENT, Q3 LOUD + silent sticker)
    # + Phase 5: Q3 speed trace chart reply & Winner poll
    if (
        is_newer_round(quali_ref, state.last_qualifying, min_season=state.active_season)
        and last_quali_data
    ):
        q_posts = format_qualifying_split_posts(last_quali_data, is_sprint_quali=False)
        if q_posts:
            ok_all = True
            q3_msg_id: int | None = None
            for idx, qp in enumerate(q_posts):
                if idx > 0 and not dry_run and quali_split_delay > 0:
                    time.sleep(quali_split_delay)
                if qp.post_type.endswith("_q3"):
                    _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_pole")
                ok_one, sent_id = _emit_posts_with_id([qp])
                if not ok_one:
                    ok_all = False
                    break
                if qp.post_type.endswith("_q3"):
                    q3_msg_id = sent_id
            if ok_all and quali_ref is not None:
                state.last_qualifying = quali_ref
                state_changed = True
                _watch_result(last_quali_data, "qualifying", q3_msg_id)

                if use_phase5:
                    q_races = (
                        last_quali_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                    )
                    q_gp = (
                        str(q_races[0].get("raceName") or "Grand Prix") if q_races else "Grand Prix"
                    )
                    q_season = int(quali_ref["season"])
                    q_round = int(quali_ref["round"])

                    # 1d: Pole vs P2 Qualifying speed trace chart (reply to Q3)
                    q_chart_key = f"{q_season}-R{q_round}-quali-speed-chart"
                    if q_chart_key not in state.posted_charts:
                        q_start = _find_event_session_utc(q_round, "qualifying")
                        q_png = _build_quali_chart(q_season, q_start, q_gp)
                        ok_qc, _ = _emit_photo(
                            q_png,
                            "quali_speed_chart",
                            f"{q_chart_key}.png",
                            f"📈 {q_gp} — Qualifying Speed Trace (P1 vs P2)",
                            reply_to_message_id=q3_msg_id,
                        )
                        if ok_qc:
                            state.posted_charts.append(q_chart_key)
                            state_changed = True

                    # 3a: Winner Poll ("🏆 Who wins the <GP>?") closed at race start
                    w_poll_key = f"{q_season}-R{q_round}-winner"
                    if w_poll_key not in state.active_polls:
                        built_poll = build_winner_poll(q_gp, last_quali_data)
                        if built_poll:
                            pq, popts = built_poll
                            pq_pref = _apply_prefix_to_html(pq, message_prefix)
                            race_dt = _find_event_session_utc(q_round, "gp") or (
                                now_utc + timedelta(hours=24)
                            )
                            close_iso = race_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                            if dry_run:
                                report.posts_sent.append(
                                    f"[DRY-RUN] poll_winner [SILENT] ({len(popts)} options)"
                                )
                                report.planned_posts.append(
                                    TelegramPost(
                                        post_type="poll_winner",
                                        text=pq_pref,
                                        disable_notification=True,
                                    )
                                )
                            else:
                                p_res = _send_poll(pq_pref, popts, disable_notification=True)
                                if p_res.ok and p_res.message_id is not None:
                                    _record_msg_id(state, p_res.message_id)
                                    _bump_health_post(state, silent=True)
                                    state.active_polls[w_poll_key] = {
                                        "message_id": p_res.message_id,
                                        "close_at_utc": close_iso,
                                        "kind": "winner",
                                        "closed": False,
                                    }
                                    state_changed = True
                                    report.posts_sent.append(
                                        f"poll_winner [SILENT] (message_id={p_res.message_id})"
                                    )

    def _post_standings_and_title(
        gp_name: str, round_ref: RoundRef | dict[str, Any], after_sprint: bool
    ) -> int | None:
        nonlocal state_changed
        try:
            d_standings = fetch_driver_standings_fn()
            c_standings = fetch_constructor_standings_fn()
        except F1DataError as exc:
            logger.warning("Could not fetch standings: %s", exc)
            report.errors.append(str(exc))
            return None

        standings_posts = format_standings_post(d_standings, c_standings)
        if not standings_posts:
            return None

        reply_post, is_decided = format_standings_and_title_reply(
            gp_name,
            d_standings,
            active_cal or {},
            current_round=int(round_ref["round"]),
            after_sprint=after_sprint,
        )
        changed, reply_msg_id = _update_pinned_standings_with_title(
            standings_posts[0],
            reply_post,
            is_decided,
            state,
            report,
            now_utc,
            dry_run=dry_run,
            message_prefix=message_prefix,
            enable_stickers=use_stickers,
            send_rich_fn=send_rich_fn,
            send_plain_fn=send_plain_fn,
            edit_rich_fn=edit_rich_fn,
            pin_fn=pin_fn,
            unpin_fn=unpin_fn,
            send_sticker_fn=send_sticker_fn,
        )
        if state.pinned_standings_message_id is not None or dry_run:
            r_season_s = str(round_ref["season"])
            r_round_i = int(round_ref["round"])
            src_rec = (
                state.result_watch.get(
                    result_watch_key(r_season_s, r_round_i, "sprint" if after_sprint else "race")
                )
                or {}
            )
            st_rec = build_standings_record(
                d_standings,
                c_standings,
                target_season=r_season_s,
                target_round=r_round_i,
                gp_name=str(src_rec.get("gp_name") or gp_name.removesuffix(" Sprint")),
                watch_until=str(
                    src_rec.get("watch_until")
                    or (now_utc + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
                ),
            )
            if st_rec is not None:
                state.standings_watch = st_rec
                state_changed = True
        tf_key = (
            f"{round_ref['season']}-R{round_ref['round']}-{'sprint' if after_sprint else 'race'}"
        )
        if tf_key not in state.posted_title_fights:
            state.posted_title_fights.append(tf_key)
            state_changed = True
        if changed:
            state_changed = True
        return reply_msg_id

    # New Sprint result
    if (
        is_newer_round(sprint_ref, state.last_sprint, min_season=state.active_season)
        and last_sprint_data
    ):
        sprint_posts = format_sprint_result_post(last_sprint_data)
        ok_sp, sp_msg_id = _emit_posts_with_id(sprint_posts) if sprint_posts else (False, None)
        if ok_sp:
            state.last_sprint = sprint_ref
            state_changed = True
            _watch_result(last_sprint_data, "sprint", sp_msg_id)
            s_races = last_sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
            gp_name = f"{s_races[0].get('raceName', 'Grand Prix')} Sprint" if s_races else "Sprint"
            assert sprint_ref is not None
            if use_phase5:
                s_season = int(sprint_ref["season"])
                s_round = int(sprint_ref["round"])
                s_chart_key = f"{s_season}-R{s_round}-sprint-pos-chart"
                if s_chart_key not in state.posted_charts:
                    s_start = _find_event_session_utc(s_round, "sprint")
                    s_png = _build_pos_chart(
                        s_season, s_start, gp_name.replace(" Sprint", ""), is_sprint=True
                    )
                    ok_sc, _ = _emit_photo(
                        s_png,
                        "sprint_position_chart",
                        f"{s_chart_key}.png",
                        f"📊 {gp_name} — Lap-by-Lap Position Chart",
                        reply_to_message_id=sp_msg_id,
                    )
                    if ok_sc:
                        state.posted_charts.append(s_chart_key)
                        state_changed = True
            _post_standings_and_title(gp_name, sprint_ref, after_sprint=True)

    # New Race result (+ Phase 5: position/progression charts, DOTD poll, teammate battles)
    if is_newer_round(race_ref, state.last_race, min_season=state.active_season) and last_race_data:
        race_posts = format_race_result_post(last_race_data)
        if race_posts:
            _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_race_result")
            ok_rc, rc_msg_id = _emit_posts_with_id(race_posts)
            if ok_rc:
                state.last_race = race_ref
                state_changed = True
                _watch_result(last_race_data, "race", rc_msg_id)
                r_races = last_race_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                gp_name = str(r_races[0].get("raceName", "Grand Prix")) if r_races else "Grand Prix"
                assert race_ref is not None
                r_season = int(race_ref["season"])
                r_round = int(race_ref["round"])

                # 1a: Race position chart (reply to race result)
                if use_phase5:
                    pos_key = f"{r_season}-R{r_round}-gp-pos-chart"
                    if pos_key not in state.posted_charts:
                        r_start = _find_event_session_utc(r_round, "gp")
                        r_png = _build_pos_chart(r_season, r_start, gp_name, is_sprint=False)
                        ok_pc, _ = _emit_photo(
                            r_png,
                            "race_position_chart",
                            f"{pos_key}.png",
                            f"📊 {gp_name} — Lap-by-Lap Position Chart",
                            reply_to_message_id=rc_msg_id,
                        )
                        if ok_pc:
                            state.posted_charts.append(pos_key)
                            state_changed = True

                standings_reply_id = _post_standings_and_title(
                    gp_name, race_ref, after_sprint=False
                )

                if use_phase5:
                    # 1c: Championship points progression chart (reply to standings update reply)
                    # Cached in state.cached_per_round_standings (fetched once per new race)
                    pts_key = f"{r_season}-R{r_round}-points-chart"
                    if pts_key not in state.posted_charts:
                        season_cache = state.cached_per_round_standings.setdefault(
                            str(r_season), {}
                        )
                        per_round: list[tuple[int, list[dict[str, Any]]]] = []
                        if len(season_cache) >= r_round:
                            per_round = sorted(
                                (int(k), v) for k, v in season_cache.items() if int(k) <= r_round
                            )
                        else:
                            try:
                                per_round = _fetch_per_round_st(r_season, r_round)
                                for rn_i, d_list in per_round:
                                    season_cache[str(rn_i)] = d_list
                                if per_round:
                                    state_changed = True
                            except F1DataError:
                                per_round = []
                        pts_png = (
                            render_championship_progression_chart(r_season, per_round)
                            if per_round
                            else None
                        )
                        ok_ptc, _ = _emit_photo(
                            pts_png,
                            "championship_progression_chart",
                            f"{pts_key}.png",
                            f"📈 {r_season} Drivers' Championship Progression (Rounds 1–{r_round})",
                            reply_to_message_id=standings_reply_id or rc_msg_id,
                        )
                        if ok_ptc:
                            state.posted_charts.append(pts_key)
                            state_changed = True

                    # 3b: Driver of the Day Poll (closes next Monday 09:00 EAT = 06:00 UTC)
                    dotd_key = f"{r_season}-R{r_round}-dotd"
                    if dotd_key not in state.active_polls:
                        built_dotd = build_dotd_poll(gp_name, last_race_data)
                        if built_dotd:
                            dq, dopts = built_dotd
                            dq_pref = _apply_prefix_to_html(dq, message_prefix)
                            days_to_mon = (7 - today_eat.weekday()) % 7 or 7
                            next_mon = today_eat + timedelta(days=days_to_mon)
                            close_mon_utc = datetime(
                                next_mon.year, next_mon.month, next_mon.day, 6, 0, tzinfo=UTC
                            )
                            close_iso = close_mon_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                            if dry_run:
                                report.posts_sent.append(
                                    f"[DRY-RUN] poll_dotd [SILENT] ({len(dopts)} options)"
                                )
                                report.planned_posts.append(
                                    TelegramPost(
                                        post_type="poll_dotd",
                                        text=dq_pref,
                                        disable_notification=True,
                                    )
                                )
                            else:
                                d_res = _send_poll(dq_pref, dopts, disable_notification=True)
                                if d_res.ok and d_res.message_id is not None:
                                    _record_msg_id(state, d_res.message_id)
                                    _bump_health_post(state, silent=True)
                                    state.active_polls[dotd_key] = {
                                        "message_id": d_res.message_id,
                                        "close_at_utc": close_iso,
                                        "kind": "dotd",
                                        "closed": False,
                                        "announced": False,
                                    }
                                    state_changed = True
                                    report.posts_sent.append(
                                        f"poll_dotd [SILENT] (message_id={d_res.message_id})"
                                    )

                    # 4: Teammate Battles (SILENT rich table)
                    tb_key = f"{r_season}-R{r_round}"
                    if tb_key not in state.posted_teammate_battles:
                        try:
                            s_races_all, s_qualis_all = _fetch_season_rq(r_season, r_round)
                            ds_tb = fetch_driver_standings_fn()
                            battles = compute_teammate_battles(s_races_all, s_qualis_all, ds_tb)
                            tb_post = format_teammate_battles_post(r_season, r_round, battles)
                            if tb_post and _emit_posts([tb_post]):
                                state.posted_teammate_battles.append(tb_key)
                                state_changed = True
                        except F1DataError as exc:
                            logger.warning("Could not compute teammate battles: %s", exc)

                # Phase 6A: Schedule Season Review for next day 09:00 EAT after final round
                if (
                    total_rounds > 0
                    and r_round >= total_rounds
                    and str(r_season) not in state.posted_season_reviews
                    and state.pending_season_review is None
                ):
                    next_day = today_eat + timedelta(days=1)
                    trigger_utc = datetime(
                        next_day.year, next_day.month, next_day.day, 6, 0, tzinfo=UTC
                    )
                    state.pending_season_review = {
                        "season": str(r_season),
                        "trigger_after_utc": trigger_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "total_rounds": total_rounds,
                    }
                    state_changed = True

    # Amended results: compare posted race/sprint/qualifying results + standings with Jolpica's
    # current data for 7 days after each race (post-race penalties, Right of Review, DSQs, ...).
    amended_rounds: list[tuple[str, int]] = []
    last_by_kind: dict[str, dict[str, Any] | None] = {
        "race": last_race_data,
        "sprint": last_sprint_data,
        "qualifying": last_quali_data,
    }
    session_cache: dict[tuple[str, int, str], dict[str, Any] | None] = {}

    def _fetch_session_now(season: str, rnd: int, kind: str) -> dict[str, Any] | None:
        ck = (str(season), int(rnd), kind)
        if ck in session_cache:
            return session_cache[ck]
        data = last_by_kind.get(kind)
        if _extract_race_ref(data) != {"season": str(season), "round": int(rnd)}:
            data = None
            if not _budget_exceeded():
                try:
                    data = fetch_round_session_fn(str(season), int(rnd), kind)
                except F1DataError as exc:
                    logger.warning("Could not fetch %s R%s %s: %s", season, rnd, kind, exc)
        session_cache[ck] = data
        return data

    standings_now: list[tuple[dict[str, Any], dict[str, Any]] | None] = []

    def _current_standings_now() -> tuple[dict[str, Any], dict[str, Any]] | None:
        if not standings_now:
            try:
                standings_now.append(
                    (fetch_driver_standings_fn(), fetch_constructor_standings_fn())
                )
            except F1DataError as exc:
                logger.warning("Could not fetch standings for amendment check: %s", exc)
                standings_now.append(None)
        return standings_now[0]

    # Expired watch records are inert; drop them lazily (persisted with the next real save).
    prune_result_watch(state.result_watch, now_utc)
    prune_result_watch(state.posted_amendments, now_utc)
    if state.standings_watch is not None and prune_result_watch(
        {"standings": state.standings_watch}, now_utc
    ):
        state.standings_watch = None

    if "jolpica" in checked_sources_now and not is_baseline and not _budget_exceeded():
        # Seed watch records for results posted before amendment tracking existed (no post).
        seeded_latest: tuple[str, int] | None = None
        for s_kind, s_ref in (
            ("race", state.last_race),
            ("sprint", state.last_sprint),
            ("qualifying", state.last_qualifying),
        ):
            if not s_ref:
                continue
            s_data = last_by_kind.get(s_kind)
            cur_ref = _extract_race_ref(s_data)
            if cur_ref is None or cur_ref != s_ref:
                continue
            wk = result_watch_key(cur_ref["season"], cur_ref["round"], s_kind)
            if wk in state.result_watch:
                continue
            s_rec = build_result_record(s_data, s_kind, message_id=None, now_utc=now_utc)
            if s_rec is not None and is_watch_active(s_rec, now_utc):
                state.result_watch[wk] = s_rec
                state_changed = True
                if s_kind in ("race", "sprint"):
                    cand = (str(s_rec["season"]), int(s_rec["round"]))
                    if seeded_latest is None or cand[1] > seeded_latest[1]:
                        seeded_latest = cand
        if (
            seeded_latest is not None
            and state.standings_watch is None
            and state.pinned_standings_message_id is not None
        ):
            cur_st = _current_standings_now()
            seed_src = (
                state.result_watch.get(result_watch_key(seeded_latest[0], seeded_latest[1], "race"))
                or state.result_watch.get(
                    result_watch_key(seeded_latest[0], seeded_latest[1], "sprint")
                )
                or {}
            )
            if cur_st is not None:
                seeded_st = build_standings_record(
                    cur_st[0],
                    cur_st[1],
                    target_season=seeded_latest[0],
                    target_round=seeded_latest[1],
                    gp_name=str(seed_src.get("gp_name") or "Grand Prix"),
                    watch_until=str(seed_src.get("watch_until") or ""),
                )
                if seeded_st is not None:
                    state.standings_watch = seeded_st
                    state_changed = True

        scan = detect_amendments(
            result_watch=state.result_watch,
            standings_watch=state.standings_watch,
            now_utc=now_utc,
            fetch_session=_fetch_session_now,
            current_standings=_current_standings_now,
        )
        standings_announced = False
        for (a_season, a_round), ra in sorted(scan.rounds.items()):
            am_key = f"{a_season}-R{a_round}"
            prev_am = state.posted_amendments.get(am_key) or {}
            only_standings = all(sec.kind in ("drivers", "constructors") for sec in ra.sections)
            prev_mid: int | None = (
                int(prev_am["message_id"]) if prev_am.get("message_id") is not None else None
            )
            prev_at = _parse_iso_utc(str(prev_am.get("posted_at") or ""))[0]
            merge_into_prev = (
                only_standings
                and prev_mid is not None
                and prev_at is not None
                and (now_utc - prev_at) <= timedelta(hours=24)
            )
            if merge_into_prev:
                # Standings caught up after an already-announced results amendment: fold the
                # changes into that same message (silent edit) instead of a second loud post.
                merged = merge_sections(deserialize_sections(prev_am.get("sections")), ra.sections)
                m_posts = format_results_amended_post(ra.gp_name, a_season, merged)
                if not m_posts:
                    continue
                m_post = _prefix_post(m_posts[0], message_prefix)
                if dry_run:
                    report.posts_sent.append(
                        f"[DRY-RUN] results_amended [EDIT #{prev_mid}] ({len(m_post.text)} chars)"
                    )
                    report.planned_posts.append(m_post)
                    ok_am = True
                else:
                    e_res = edit_rich_fn(
                        int(prev_mid or 0), m_post.rich_html or m_post.text, m_post.text
                    )
                    ok_am = e_res.ok or e_res.delivery_uncertain
                    report.posts_sent.append(
                        f"results_amended [EDITED] (message_id={prev_mid})"
                        if e_res.ok
                        else f"results_amended [EDIT FAILED: {e_res.error}] (message_id={prev_mid})"
                    )
                if ok_am:
                    state.posted_amendments[am_key] = {
                        **prev_am,
                        "sections": serialize_sections(merged),
                    }
            else:
                am_posts = format_results_amended_post(ra.gp_name, a_season, ra.sections)
                if not am_posts:
                    continue
                reply_id = reply_target_for(state.result_watch, a_season, a_round)
                ok_am, am_mid = _emit_posts_with_id(am_posts, reply_to_message_id=reply_id)
                if ok_am:
                    first_rec = next(iter(ra.new_records.values()), None) or {}
                    state.posted_amendments[am_key] = {
                        "message_id": am_mid,
                        "posted_at": now_iso,
                        "watch_until": str(
                            first_rec.get("watch_until")
                            or (state.standings_watch or {}).get("watch_until")
                            or now_iso
                        ),
                        "sections": serialize_sections(ra.sections),
                    }
            if not ok_am:
                # Leave the watch records untouched so the next run retries the announcement.
                continue
            state.result_watch.update(ra.new_records)
            if any(sec.kind in ("drivers", "constructors") for sec in ra.sections):
                standings_announced = True
            amended_rounds.append((a_season, a_round))
            state_changed = True
            # Cached per-round standings (points progression chart) are stale from this round on
            season_cache = state.cached_per_round_standings.get(str(a_season))
            if isinstance(season_cache, dict):
                for rk in [k for k in season_cache if str(k).isdigit() and int(k) >= a_round]:
                    season_cache.pop(rk, None)

        if (
            (scan.standings_changed and standings_announced) or scan.standings_silent_refresh
        ) and scan.standings_data is not None:
            st_posts = format_standings_post(scan.standings_data[0], scan.standings_data[1])
            pinned_id = state.pinned_standings_message_id
            st_ok = True
            if st_posts and pinned_id is not None:
                st_post = apply_quiet_hours(_prefix_post(st_posts[0], message_prefix), now_utc)
                if dry_run:
                    report.posts_sent.append(
                        f"[DRY-RUN] standings [EDIT pinned #{pinned_id}] (amended)"
                    )
                    report.planned_posts.append(st_post)
                else:
                    st_res = edit_rich_fn(
                        pinned_id, st_post.rich_html or st_post.text, st_post.text
                    )
                    st_ok = st_res.ok or st_res.delivery_uncertain
                    if st_res.ok:
                        mode = "RICH" if st_res.used_rich else "FALLBACK"
                        report.posts_sent.append(
                            f"standings [EDITED/{mode}] (amended, message_id={pinned_id})"
                        )
                    elif st_res.delivery_uncertain:
                        report.posts_sent.append(
                            f"standings [EDIT DELIVERY UNCERTAIN] (amended, message_id={pinned_id})"
                        )
                    else:
                        report.errors.append(
                            f"Failed editing pinned standings after amendment: {st_res.error}"
                        )
            if st_ok:
                state.standings_watch = scan.new_standings_record
                state_changed = True
                if scan.standings_silent_refresh and state.last_race:
                    amended_rounds.append(
                        (str(state.last_race["season"]), int(state.last_race["round"]))
                    )

    # Phase 6A: Fire scheduled Season Review once next-day 09:00 EAT arrives (LOUD, once/season)
    if state.pending_season_review and not _budget_exceeded():
        sr_season = str(state.pending_season_review.get("season") or "")
        sr_trigger_iso = str(state.pending_season_review.get("trigger_after_utc") or "")
        sr_rounds = int(state.pending_season_review.get("total_rounds") or total_rounds or 23)
        sr_trigger_dt, _ = _parse_iso_utc(sr_trigger_iso)
        if (
            sr_season
            and sr_season not in state.posted_season_reviews
            and sr_trigger_dt is not None
            and now_utc >= sr_trigger_dt
        ):
            try:
                sr_ds = fetch_driver_standings_fn()
                sr_cs = fetch_constructor_standings_fn()
                sr_races, sr_qualis = _fetch_season_rq(sr_season, sr_rounds)
                sr_prev_ds: dict[str, Any] | None = None
                if sr_season.isdigit():
                    prev_yr = int(sr_season) - 1
                    try:
                        if fetch_prev_driver_standings_fn is not None:
                            sr_prev_ds = fetch_prev_driver_standings_fn(prev_yr)
                        else:
                            sr_prev_ds = fetch_driver_standings(prev_yr)
                    except F1DataError:
                        sr_prev_ds = None

                sr_bundle = build_season_review_bundle(
                    sr_season,
                    sr_ds,
                    sr_cs,
                    sr_races,
                    sr_qualis,
                    prev_driver_standings_data=sr_prev_ds,
                    penalty_points_tracker=state.penalty_points,
                )
                if sr_bundle is not None:
                    sr_per_d: list[tuple[int, list[dict[str, Any]]]] = []
                    try:
                        sr_per_d = _fetch_per_round_st(sr_season, sr_rounds)
                    except F1DataError:
                        sr_per_d = []
                    _fetch_per_round_c = (
                        fetch_per_round_constructor_standings_fn
                        or fetch_per_round_constructor_standings
                    )
                    sr_per_c: list[tuple[int, list[dict[str, Any]]]] = []
                    try:
                        sr_per_c = _fetch_per_round_c(sr_season, sr_rounds)
                    except F1DataError:
                        sr_per_c = []

                    d_png = (
                        render_championship_progression_chart(sr_season, sr_per_d)
                        if sr_per_d
                        else None
                    )
                    c_png = (
                        render_constructors_progression_chart(sr_season, sr_per_c)
                        if sr_per_c
                        else None
                    )
                    sr_res = send_season_review_sequence(
                        sr_bundle,
                        drivers_chart_png=d_png,
                        constructors_chart_png=c_png,
                        dry_run=dry_run,
                        use_stickers=use_stickers,
                        message_prefix=message_prefix,
                        send_sticker_fn=send_sticker_fn,
                        send_plain_fn=send_plain_fn,
                        send_rich_fn=send_rich_fn,
                        send_photo_fn=_send_photo,
                    )
                    for lbl, mid in sr_res.sent_items:
                        if dry_run:
                            report.posts_sent.append(f"[DRY-RUN] {lbl}")
                        else:
                            _record_msg_id(state, mid)
                            _bump_health_post(state, silent=(lbl != "season_review_headline"))
                            report.posts_sent.append(f"{lbl} (message_id={mid})")
                    report.planned_posts.extend(sr_res.planned_posts)
                    report.errors.extend(sr_res.errors)
                    if sr_res.ok and not dry_run:
                        state.posted_season_reviews.append(sr_season)
                        state.pending_season_review = None
                        state_changed = True
            except F1DataError as exc:
                logger.warning("Could not build season review for %s: %s", sr_season, exc)
                report.errors.append(str(exc))

    # Phase 6C: Detect TBC -> confirmed session times & confirmed time changes
    # Only compare fresh same-season calendars (never failed/partial fallbacks).
    if cal_due and cal_is_fresh and active_cal and state.cached_active_calendar:
        confirmed_evs, sched_changes = diff_calendars(state.cached_active_calendar, active_cal)
        if confirmed_evs:
            conf_post = format_session_times_confirmed_post(confirmed_evs)
            if conf_post and _emit_posts([conf_post]):
                state.cached_active_calendar = active_cal
                state_changed = True
        for ch_gp, ch_sk, old_i, new_i in sched_changes:
            ch_post = format_schedule_change_post(ch_gp, ch_sk, old_i, new_i)
            if _emit_posts([ch_post]):
                state.cached_active_calendar = active_cal
                state_changed = True

    # Calendar hash changed (skip if replay baseline locks calendar, fetch failed/cached,
    # season regressed backwards, pure source switch with identical events, or within 24h cooldown).
    prev_cal = state.cached_active_calendar
    prev_cal_season_int = _calendar_season_int(prev_cal)
    active_cal_season_int = _calendar_season_int(active_cal)
    same_events_sig = bool(
        prev_cal
        and active_cal
        and calendar_events_signature(prev_cal) is not None
        and calendar_events_signature(prev_cal) == calendar_events_signature(active_cal)
    )
    cal_season_regressed = bool(
        prev_cal_season_int
        and active_cal_season_int
        and active_cal_season_int < prev_cal_season_int
    )
    cal_post_cooldown_ok = True
    if state.last_calendar_post_at:
        try:
            last_cp_dt = datetime.fromisoformat(
                str(state.last_calendar_post_at).replace("Z", "+00:00")
            ).astimezone(UTC)
            if (now_utc - last_cp_dt).total_seconds() < 86400:
                cal_post_cooldown_ok = False
        except ValueError:
            pass
    if (
        not skip_calendar_change_check
        and cal_is_fresh
        and not cal_fetch_failed
        and not cal_season_regressed
        and cal_hash
        and cal_hash != state.calendar_hash
        and active_cal
    ):
        if same_events_sig:
            # Pure source switch or cosmetic diff with identical rounds/dates: update silently.
            state.calendar_hash = cal_hash
            state.calendar_structure_hash = cal_struct_hash
            state.cached_active_calendar = active_cal
            state_changed = True
        elif cal_post_cooldown_ok:
            # Never say "calendar not yet published" when active_cal or cached next season exists.
            effective_next_cal = next_season_calendar
            if effective_next_cal is None and active_cal:
                if prev_cal_season_int and active_cal_season_int > prev_cal_season_int:
                    effective_next_cal = active_cal
                else:
                    next_key = str(
                        _calendar_season_int(
                            {
                                "season": str(
                                    (current_schedule or {})
                                    .get("MRData", {})
                                    .get("RaceTable", {})
                                    .get("season")
                                    or ""
                                )
                            }
                        )
                        + 1
                    )
                    effective_next_cal = state.cached_season_calendars.get(next_key)
            current_has_upcoming = bool(
                active_cal
                and _calendar_has_upcoming_event(active_cal, now_utc)
                and (
                    not current_schedule
                    or _calendar_season_int(active_cal)
                    == _calendar_season_int(
                        {
                            "season": str(
                                current_schedule.get("MRData", {})
                                .get("RaceTable", {})
                                .get("season")
                                or ""
                            )
                        }
                    )
                )
            )
            # Pass (current_schedule, effective_next_cal) when we have both so off-season posts
            # keep the "season is over" header alongside the real next event; never pass
            # next_season_calendar=None with the finished season schedule.
            if (
                current_schedule
                and effective_next_cal
                and _calendar_season_int(effective_next_cal)
                > _calendar_season_int(
                    {
                        "season": str(
                            current_schedule.get("MRData", {}).get("RaceTable", {}).get("season")
                            or ""
                        )
                    }
                )
            ):
                schedule_for_next: dict[str, Any] = current_schedule
                next_for_post: dict[str, Any] | None = effective_next_cal
            else:
                schedule_for_next = active_cal
                next_for_post = None
            cal_posts: list[TelegramPost] = []
            cal_posts.extend(format_next_race_post(schedule_for_next, next_for_post, now=now_utc))
            if cal_struct_hash != state.calendar_structure_hash:
                cal_posts.extend(format_calendar_post(active_cal))
            # Off-season calendar updates are silent.
            if not current_has_upcoming:
                cal_posts = [
                    TelegramPost(
                        post_type=p.post_type,
                        text=p.text,
                        rich_html=p.rich_html,
                        disable_notification=True,
                    )
                    for p in cal_posts
                ]
            if _emit_posts(cal_posts):
                state.calendar_hash = cal_hash
                state.calendar_structure_hash = cal_struct_hash
                state.cached_active_calendar = active_cal
                state.last_calendar_post_at = now_iso
                state_changed = True

    # Part A #3 & #4: FIA documents (skip deleted laps; dedup by identity; group incidents)
    seen_set = set(state.posted_fia_docs)
    seen_key_set = set(state.posted_fia_doc_keys)
    unseen_raw = [doc for doc in reversed(fia_docs) if doc.pdf_url not in seen_set]
    notable_for_posting: list[FIADocument] = []
    for doc in unseen_raw:
        id_key = fia_doc_identity_key(doc)
        norm_url_key = f"url:{normalize_fia_pdf_url(doc.pdf_url)}"
        if id_key in seen_key_set or norm_url_key in seen_key_set:
            # Known FIA document reappeared under a new URL (e.g. FIA re-upload/rename).
            if not dry_run:
                state.posted_fia_docs.append(doc.pdf_url)
                state.fia_doc_timestamps[doc.pdf_url] = now_iso
                seen_set.add(doc.pdf_url)
                if id_key not in seen_key_set:
                    state.posted_fia_doc_keys.append(id_key)
                    seen_key_set.add(id_key)
                state_changed = True

                if is_notable_fia_document(doc) and not is_deleted_lap_times_doc(doc):
                    rec = state.fia_doc_records.get(id_key) or state.fia_doc_records.get(
                        norm_url_key
                    )
                    prev_hash = str((rec or {}).get("text_hash") or "")
                    prev_msg_id = (rec or {}).get("message_id")
                    try:
                        pdf_b, _ = download_pdf_fn(doc.pdf_url)
                        new_hash = fia_pdf_text_hash(extract_pdf_text(pdf_b))
                    except Exception:
                        new_hash = ""

                    if prev_hash and new_hash and new_hash != prev_hash:
                        import html as _html

                        upd_title = _html.escape(
                            enrich_car_numbers(doc.title, _car_map_for_doc(doc)), quote=False
                        )
                        upd_text = _apply_prefix_to_html(
                            f"🔄 <b>Updated:</b> {upd_title}", message_prefix
                        )
                        upd_reply_id = int(prev_msg_id) if prev_msg_id is not None else None
                        upd_res = send_plain_fn(
                            upd_text,
                            reply_to_message_id=upd_reply_id,
                            disable_notification=True,
                        )
                        if upd_res.ok:
                            _record_msg_id(state, upd_res.message_id)
                            _bump_health_post(state, silent=True)
                            report.fia_docs_sent.append(
                                f"Updated: {doc.title} [SILENT] (message_id={upd_res.message_id})"
                            )
                    doc_cm = _car_map_for_doc(doc)
                    state.fia_doc_records[id_key] = {
                        "url": doc.pdf_url,
                        "message_id": prev_msg_id,
                        "text_hash": new_hash or prev_hash,
                        "title": enrich_car_numbers(doc.title, doc_cm),
                        "party": str((rec or {}).get("party") or ""),
                        "driver": str((rec or {}).get("driver") or ""),
                        "updated_at": now_iso,
                    }
            else:
                report.fia_docs_skipped.append(f"{doc.title} (renamed URL)")
            continue

        if is_deleted_lap_times_doc(doc):
            # Never a standalone post; handled inside session recap + media group reply!
            continue
        if not is_notable_fia_document(doc):
            report.fia_docs_skipped.append(doc.title)
            if not dry_run:
                state.posted_fia_docs.append(doc.pdf_url)
                state.fia_doc_timestamps[doc.pdf_url] = now_iso
                seen_set.add(doc.pdf_url)
                if id_key not in seen_key_set:
                    state.posted_fia_doc_keys.append(id_key)
                    seen_key_set.add(id_key)
                state_changed = True
            continue
        notable_for_posting.append(doc)

    grouped_fia = group_incident_fia_docs(notable_for_posting)
    fia_posted_count = 0
    step_cap = MAX_FIA_POSTS_PER_RUN
    if fia_max_remaining is not None:
        step_cap = min(step_cap, max(0, fia_max_remaining))

    for g_idx, doc_group in enumerate(grouped_fia):
        if fia_posted_count >= step_cap:
            report.fia_docs_deferred = sum(len(g) for g in grouped_fia[g_idx:])
            break

        thread_reply_id = None
        for d in doc_group:
            tid = find_summons_thread_id(d, state.fia_summons_threads)
            if tid is not None:
                thread_reply_id = tid
                break

        if dry_run:
            loud = any(is_loud_fia_document(d) for d in doc_group) and not is_quiet_hours_eat(
                now_utc
            )
            notif = "LOUD" if loud else "SILENT"
            thread_note = f" [THREAD reply_to={thread_reply_id}]" if thread_reply_id else ""
            if len(doc_group) > 1:
                grp_title = f"Grouped FIA ({len(doc_group)} docs): " + " + ".join(
                    d.title for d in doc_group
                )
                report.fia_docs_sent.append(f"[DRY-RUN] [{notif}] {grp_title}{thread_note}")
                report.planned_posts.append(
                    TelegramPost(
                        post_type="fia_media_group",
                        text=_apply_prefix_to_html(f"📎 {grp_title}{thread_note}", message_prefix),
                        disable_notification=not loud,
                    )
                )
            else:
                d = doc_group[0]
                report.fia_docs_sent.append(
                    f"[DRY-RUN] [{notif}] {d.title} ({d.grand_prix}){thread_note}"
                )
                cap_prev = _apply_prefix_to_html(
                    format_document_caption(d, car_map=_car_map_for_doc(d)), message_prefix
                )
                report.planned_posts.append(
                    TelegramPost(
                        post_type="fia_document",
                        text=cap_prev + thread_note,
                        disable_notification=not loud,
                    )
                )
            report.planned_posts.append(
                TelegramPost(
                    post_type="fia_summary_reply",
                    text=_apply_prefix_to_html(
                        f"Rich summary reply for {len(doc_group)} doc(s): {doc_group[0].title}",
                        message_prefix,
                    ),
                    disable_notification=not loud,
                )
            )
            fia_posted_count += len(doc_group)
            continue

        # Download PDFs for the group
        downloaded: list[tuple[FIADocument, bytes, str, str]] = []
        downloaded_texts: list[str] = []
        any_loud = False
        for d in doc_group:
            try:
                pdf_b, fname = download_pdf_fn(d.pdf_url)
            except FIADocumentsError as exc:
                logger.error("Failed downloading FIA PDF %s: %s", d.title, exc)
                report.errors.append(str(exc))
                continue
            try:
                pdf_t = extract_pdf_text(pdf_b)
            except Exception:
                pdf_t = ""
            if is_loud_fia_document(d, pdf_text=pdf_t):
                any_loud = True
            cap = _apply_prefix_to_html(
                format_document_caption(d, car_map=_car_map_for_doc(d)), message_prefix
            )
            if len(cap) >= 1024:
                cap = cap[:1023] + "…"
            downloaded.append((d, pdf_b, fname, cap))
            downloaded_texts.append(pdf_t)

        if not downloaded:
            continue

        loud = any_loud and not is_quiet_hours_eat(now_utc)
        group_car_map = _car_map_for_docs([d for d, _, _, _ in downloaded])
        rich_reply, plain_reply = build_grouped_fia_reply(
            [(d, b) for d, b, _, _ in downloaded],
            car_map=group_car_map,
            context=_fia_review_context([d for d, _, _, _ in downloaded]),
        )
        rich_reply = _apply_prefix_to_html(rich_reply, message_prefix)
        plain_reply = _apply_prefix_to_html(plain_reply, message_prefix)

        if len(downloaded) > 1:
            doc_res = send_media_group_fn(
                [(b, fn, cap) for _, b, fn, cap in downloaded],
                reply_to_message_id=thread_reply_id,
                disable_notification=not loud,
            )
        else:
            _, b, fn, cap = downloaded[0]
            doc_res = send_doc_fn(
                b,
                fn,
                cap,
                reply_to_message_id=thread_reply_id,
                disable_notification=not loud,
            )

        if doc_res.ok and doc_res.message_id is not None:
            _record_msg_ids(state, doc_res)
            _bump_health_post(state, silent=not loud)
            for d, _, _, _ in downloaded:
                record_summons_thread(d, doc_res.message_id, state.fia_summons_threads)

            reply_res = send_rich_fn(
                rich_reply,
                plain_reply,
                reply_to_message_id=doc_res.message_id,
                disable_notification=not loud,
            )
            notif_lbl = "LOUD" if loud else "SILENT"
            thread_tag = f", threaded_to={thread_reply_id}" if thread_reply_id else ""
            lbl = (
                f"Grouped ({len(downloaded)}): {downloaded[0][0].title}"
                if len(downloaded) > 1
                else downloaded[0][0].title
            )
            if reply_res.ok:
                _record_msg_ids(state, reply_res)
                _bump_health_post(state, silent=not loud)
                rmode = "RICH" if reply_res.used_rich else "FALLBACK"
                report.fia_docs_sent.append(
                    f"{lbl} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, "
                    f"reply_msg={reply_res.message_id}/{rmode})"
                )
            else:
                report.fia_docs_sent.append(
                    f"{lbl} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, reply=ERROR)"
                )
            for (d, _, _, _), pdf_t in zip(downloaded, downloaded_texts, strict=False):
                id_key = fia_doc_identity_key(d)
                doc_cm = _car_map_for_doc(d)
                raw_f = _extract_stewards_fields(pdf_t) if pdf_t else {}
                summ_f = (
                    _extract_summons_fields(d, pdf_t, doc_cm)
                    if (pdf_t and "summons" in d.title.lower())
                    else {}
                )
                posted_party = _format_party_label(d, raw_f, summ_f, doc_cm, text=pdf_t)
                posted_driver = ""
                no_drv = raw_f.get("no_driver", "")
                if no_drv:
                    import re as _re

                    m_nd = _re.match(r"^(\d+)\s*[-–]\s*(.+)$", no_drv)
                    posted_driver = m_nd.group(2).strip() if m_nd else no_drv.strip()
                elif summ_f.get("driver"):
                    posted_driver = str(summ_f["driver"]).strip()
                elif reviewed_doc_number(d):
                    # Right of Review decision: the driver is the subject car's driver.
                    m_sub = _re.match(r"^Car\s+\d+\s+\((.+)\)$", posted_party)
                    posted_driver = m_sub.group(1).strip() if m_sub else ""
                state.posted_fia_docs.append(d.pdf_url)
                state.fia_doc_timestamps[d.pdf_url] = now_iso
                seen_set.add(d.pdf_url)
                if id_key not in seen_key_set:
                    state.posted_fia_doc_keys.append(id_key)
                    seen_key_set.add(id_key)
                state.fia_doc_records[id_key] = {
                    "url": d.pdf_url,
                    "message_id": doc_res.message_id,
                    "text_hash": fia_pdf_text_hash(pdf_t),
                    "title": enrich_car_numbers(d.title, doc_cm),
                    "party": posted_party,
                    "driver": posted_driver,
                    "updated_at": now_iso,
                }
            state_changed = True
            fia_posted_count += len(downloaded)

            # Phase 5 #6: Penalty Points Tracker (only from numbers stated in the PDF)
            if use_phase5:
                for pdf_t in downloaded_texts:
                    parsed_pp = extract_penalty_points_from_pdf(pdf_t)
                    if parsed_pp:
                        added_pp, tot_pp = update_penalty_points_tracker(
                            state.penalty_points, parsed_pp, today_eat.strftime("%Y-%m-%d")
                        )
                        pp_post = format_penalty_points_update_post(
                            parsed_pp["driver"], added_pp, tot_pp
                        )
                        _emit_posts([pp_post])
        elif doc_res.delivery_uncertain:
            for (d, _, _, _), pdf_t in zip(downloaded, downloaded_texts, strict=False):
                id_key = fia_doc_identity_key(d)
                doc_cm = _car_map_for_doc(d)
                raw_f = _extract_stewards_fields(pdf_t) if pdf_t else {}
                summ_f = (
                    _extract_summons_fields(d, pdf_t, doc_cm)
                    if (pdf_t and "summons" in d.title.lower())
                    else {}
                )
                posted_party = _format_party_label(d, raw_f, summ_f, doc_cm, text=pdf_t)
                posted_driver = ""
                no_drv = raw_f.get("no_driver", "")
                if no_drv:
                    import re as _re

                    m_nd = _re.match(r"^(\d+)\s*[-–]\s*(.+)$", no_drv)
                    posted_driver = m_nd.group(2).strip() if m_nd else no_drv.strip()
                elif summ_f.get("driver"):
                    posted_driver = str(summ_f["driver"]).strip()
                elif reviewed_doc_number(d):
                    # Right of Review decision: the driver is the subject car's driver.
                    m_sub = _re.match(r"^Car\s+\d+\s+\((.+)\)$", posted_party)
                    posted_driver = m_sub.group(1).strip() if m_sub else ""
                state.posted_fia_docs.append(d.pdf_url)
                state.fia_doc_timestamps[d.pdf_url] = now_iso
                seen_set.add(d.pdf_url)
                if id_key not in seen_key_set:
                    state.posted_fia_doc_keys.append(id_key)
                    seen_key_set.add(id_key)
                state.fia_doc_records[id_key] = {
                    "url": d.pdf_url,
                    "message_id": None,
                    "text_hash": fia_pdf_text_hash(pdf_t),
                    "title": enrich_car_numbers(d.title, doc_cm),
                    "party": posted_party,
                    "driver": posted_driver,
                    "updated_at": now_iso,
                }
            state_changed = True
            fia_posted_count += len(downloaded)

            # Phase 5 #6: Penalty Points Tracker (only from numbers stated in the PDF)
            if use_phase5:
                for pdf_t in downloaded_texts:
                    parsed_pp = extract_penalty_points_from_pdf(pdf_t)
                    if parsed_pp:
                        added_pp, tot_pp = update_penalty_points_tracker(
                            state.penalty_points, parsed_pp, today_eat.strftime("%Y-%m-%d")
                        )
                        pp_post = format_penalty_points_update_post(
                            parsed_pp["driver"], added_pp, tot_pp
                        )
                        _emit_posts([pp_post])
        else:
            report.errors.append(f"FIA doc group failed: {doc_res.error}")

    # Part A (Polish 4): Official F1 Session Highlights ONLY (Race/Quali LOUD, Sprint/SQ SILENT)
    seen_yt_ids = set(state.posted_youtube_videos)
    yt_posted_count = 0
    for vid in reversed(yt_videos):
        if vid.video_id in seen_yt_ids:
            continue
        if not is_f1_highlight_video(vid):
            if not dry_run:
                state.posted_youtube_videos.append(vid.video_id)
                state.youtube_video_timestamps[vid.video_id] = now_iso
                seen_yt_ids.add(vid.video_id)
                state_changed = True
            continue
        if yt_posted_count >= MAX_YOUTUBE_POSTS_PER_RUN:
            # Leave remaining highlight videos unmarked so the next run picks them up
            break

        is_loud_yt = is_loud_youtube_video(vid) and not is_quiet_hours_eat(now_utc)
        yt_html = _apply_prefix_to_html(format_highlight_html(vid), message_prefix)
        notif = "LOUD" if is_loud_yt else "SILENT"
        post_type = "youtube_highlight"

        if dry_run:
            report.posts_sent.append(f"[DRY-RUN] {post_type} [{notif}] ({vid.title})")
            report.planned_posts.append(
                TelegramPost(
                    post_type=post_type,
                    text=yt_html,
                    disable_notification=not is_loud_yt,
                )
            )
            yt_posted_count += 1
            continue

        res = send_plain_fn(
            yt_html,
            disable_notification=not is_loud_yt,
            enable_link_preview=True,
        )
        if res.ok:
            _record_msg_id(state, res.message_id)
            _bump_health_post(state, silent=not is_loud_yt)
            state.posted_youtube_videos.append(vid.video_id)
            state.youtube_video_timestamps[vid.video_id] = now_iso
            seen_yt_ids.add(vid.video_id)
            state_changed = True
            yt_posted_count += 1
            report.posts_sent.append(
                f"{post_type} [{notif}] (message_id={res.message_id}, {vid.title})"
            )
        elif res.delivery_uncertain:
            state.posted_youtube_videos.append(vid.video_id)
            seen_yt_ids.add(vid.video_id)
            state_changed = True
            yt_posted_count += 1
            report.posts_sent.append(f"{post_type} [DELIVERY UNCERTAIN] ({vid.title})")
        else:
            report.errors.append(f"Failed sending YouTube video {vid.video_id}: {res.error}")

    # Phase 3c OpenF1 hook (Practice, Recaps + Deleted Laps, Tyre Strategy, Testing)
    t0_of1 = time.monotonic()
    if openf1_hook_fn is not None and not _budget_exceeded():
        if openf1_hook_fn(
            state,
            report,
            now_utc,
            active_cal,
            dry_run,
            message_prefix,
            fia_docs=fia_docs,
            car_map=_car_map_for_docs(fia_docs),
        ):
            state_changed = True
        report.step_timings["openf1"] = f"{time.monotonic() - t0_of1:.2f}s"
    else:
        report.step_timings["openf1"] = "0.00s(skipped)"

    # Phase 5 #5: Live Channel Description (setChatDescription, max 255 chars)
    # Skipped when LiveWatcherDO is healthy (exclusive owner of channel description).
    # Only hit Jolpica for leader if jolpica_due (or a new race/sprint just posted)
    if (
        use_phase5
        and not do_owns_live_ui
        and not state.description_permission_missing
        and not _budget_exceeded()
        and (jolpica_due or state_changed)
    ):
        live_gp_name: str | None = None
        live_sess_lbl: str | None = None
        for ev in active_events:
            if ev.get("tbc"):
                continue
            for sess_key, iso_val in (ev.get("sessions") or {}).items():
                s_utc, has_t = _parse_iso_utc(iso_val)
                if not s_utc or not has_t:
                    continue
                d_min = (s_utc - now_utc).total_seconds() / 60.0
                dur_m = SESSION_DURATION_MIN.get(sess_key, 60)
                if -dur_m < d_min <= 0:
                    live_gp_name = str(ev.get("name") or "Grand Prix")
                    from bot.formatter import SESSION_FULL_LABELS

                    live_sess_lbl = SESSION_FULL_LABELS.get(sess_key, sess_key)
                    break
            if live_gp_name:
                break

        next_gp_name: str | None = None
        next_is_sprint = False
        days_until_next: int | None = None
        if not live_gp_name:
            upcoming = [
                ev
                for ev in gp_events
                if (_parse_ymd(ev.get("end_date") or ev.get("start_date")) or date.min) >= today_eat
            ]
            if upcoming:
                nxt_ev = upcoming[0]
                next_gp_name = str(nxt_ev.get("name") or "Grand Prix")
                next_is_sprint = bool(nxt_ev.get("is_sprint"))
                sd_nxt = _parse_ymd(nxt_ev.get("start_date"))
                if sd_nxt:
                    days_until_next = max(0, (sd_nxt - today_eat).days)

        leader_code: str | None = None
        leader_pts: str | None = None
        leader_fetch_ok = False
        try:
            ds_desc = fetch_driver_standings_fn()
            leader_fetch_ok = True
            d_lists = ds_desc.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
            if d_lists and d_lists[0].get("DriverStandings"):
                top_d = d_lists[0]["DriverStandings"][0]
                leader_code = _format_driver_code(top_d.get("Driver", {}))
                leader_pts = str(top_d.get("points") or "")
        except F1DataError:
            leader_fetch_ok = False

        # Never drop the leader from the channel description due to a transient fetch error.
        if (
            not leader_fetch_ok
            and state.last_channel_description
            and "Leader:" in state.last_channel_description
        ):
            new_desc = ""
        else:
            new_desc = build_channel_description(
                live_gp=live_gp_name,
                live_session=live_sess_lbl,
                next_gp=next_gp_name,
                next_is_sprint=next_is_sprint,
                days_until=days_until_next,
                leader_code=leader_code,
                leader_pts=leader_pts,
            )
        if new_desc and new_desc != state.last_channel_description:
            if dry_run:
                report.posts_sent.append(f"[DRY-RUN] channel_description [SILENT] ({new_desc})")
                report.planned_posts.append(
                    TelegramPost(
                        post_type="channel_description", text=new_desc, disable_notification=True
                    )
                )
            else:
                desc_res = _set_desc(new_desc)
                if desc_res.ok:
                    state.last_channel_description = new_desc
                    state_changed = True
                    report.posts_sent.append(f"channel_description [SILENT] ({new_desc})")
                elif desc_res.error and any(
                    tok in desc_res.error.lower()
                    for tok in ("not enough rights", "right", "403", "forbidden")
                ):
                    logger.warning(
                        "Missing Change Channel Info permission; disabling description updates: %s",
                        desc_res.error,
                    )
                    state.description_permission_missing = True
                    state_changed = True

    if report.errors:
        state.health_stats["errors"] = int(state.health_stats.get("errors") or 0) + len(
            report.errors
        )

    # Update local fast-run cache (.run_cache.json) for real runs (never on dry-run)
    if checked_sources_now:
        for src in checked_sources_now:
            state.source_last_checked[src] = now_iso
        if active_cal and cal_is_fresh and "calendar" in checked_sources_now:
            act_season_key = str(active_cal.get("season") or "")
            prev_season_int = _calendar_season_int(state.cached_active_calendar)
            act_season_int = _calendar_season_int(active_cal)
            if not (prev_season_int and act_season_int and act_season_int < prev_season_int):
                state.cached_active_calendar = active_cal
                if act_season_key and active_cal.get("events"):
                    state.cached_season_calendars[act_season_key] = active_cal
        if initial_state_override is None and state_path == DEFAULT_STATE_PATH:
            try:
                import json as _json

                merged_lc = dict(local_cache)
                slc = dict(merged_lc.get("source_last_checked") or {})
                for src in checked_sources_now:
                    slc[src] = now_iso
                merged_lc["source_last_checked"] = slc
                if active_cal and cal_is_fresh and "calendar" in checked_sources_now:
                    merged_lc["cached_active_calendar"] = active_cal
                    merged_lc["cached_season_calendars"] = dict(state.cached_season_calendars)
                run_cache_path.write_text(_json.dumps(merged_lc, indent=2), encoding="utf-8")
            except Exception:
                pass

    # Persist state ONLY when something changed OR on Monday weekly keepalive
    if not dry_run:
        pruned = prune_old_state(state, now_utc)
        if pruned > 0:
            state_changed = True
        target_export_dir = (
            export_data_dir
            if export_data_dir is not None
            else (DEFAULT_SITE_DATA_DIR if state_path == DEFAULT_STATE_PATH else None)
        )

        state_changed = state_changed or guard.changed

        # Phase 6G: Build ONE normalized DataSnapshot for site/data export + consistency check
        exp_ds: dict[str, Any] | None = None
        exp_cs: dict[str, Any] | None = None
        exp_races: list[dict[str, Any]] | None = None
        exp_qualis: list[dict[str, Any]] | None = None
        failed_export_inputs: set[str] = set()
        exp_season = str(
            (state.last_race or {}).get("season") or state.active_season or active_season or ""
        )
        results_changed = (
            state.last_race != existing_state.last_race
            or state.last_sprint != existing_state.last_sprint
            or state.last_qualifying != existing_state.last_qualifying
            or bool(amended_rounds)
        )
        if state_changed and target_export_dir is not None:
            import json as _json

            exp_round = int((state.last_race or {}).get("round") or 0)
            watched_rounds: set[int] = {int(r) for s, r in amended_rounds if str(s) == exp_season}
            for rec in state.result_watch.values():
                if str(rec.get("season") or "") == exp_season and is_watch_active(rec, now_utc):
                    rn_v = rec.get("round")
                    if rn_v is not None and str(rn_v).isdigit():
                        watched_rounds.add(int(rn_v))
            if results_changed and exp_round > 0:
                watched_rounds.add(exp_round)

            existing_standings_ok = False
            st_file = target_export_dir / "standings.json"
            if st_file.exists():
                with contextlib.suppress(Exception):
                    st_old = _json.loads(st_file.read_text(encoding="utf-8"))
                    if (
                        isinstance(st_old, dict)
                        and str(st_old.get("season") or "") == exp_season
                        and int(st_old.get("round") or 0) >= exp_round
                        and bool(st_old.get("drivers"))
                        and bool(st_old.get("constructors"))
                    ):
                        existing_standings_ok = True

            existing_stats_ok = False
            ss_file = target_export_dir / "season_stats.json"
            if ss_file.exists() and exp_round > 0:
                with contextlib.suppress(Exception):
                    ss_old = _json.loads(ss_file.read_text(encoding="utf-8"))
                    if (
                        isinstance(ss_old, dict)
                        and str(ss_old.get("season") or "") == exp_season
                        and int(ss_old.get("rounds_completed") or 0) >= exp_round
                        and bool(ss_old.get("drivers"))
                        and sum(float(d.get("points") or 0) for d in ss_old.get("drivers") or [])
                        > 0
                    ):
                        existing_stats_ok = True

            need_stats_export = bool(
                exp_season
                and exp_round > 0
                and (results_changed or not existing_stats_ok or watched_rounds)
            )
            need_standings_export = bool(
                results_changed or not existing_standings_ok or need_stats_export or watched_rounds
            )

            if need_standings_export:
                try:
                    exp_ds = fetch_driver_standings_fn()
                    exp_cs = fetch_constructor_standings_fn()
                except F1DataError as exc:
                    logger.warning("Could not fetch standings for export: %s", exc)
                    failed_export_inputs.add("standings")

            if need_stats_export and "standings" not in failed_export_inputs:
                try:
                    if fetch_season_races_qualis_fn is not None:
                        exp_races, exp_qualis = fetch_season_races_qualis_fn(exp_season, exp_round)
                    else:
                        exp_races, exp_qualis = fetch_season_rounds_incremental(
                            exp_season,
                            exp_round,
                            archive_dir=target_export_dir,
                            watched_rounds=watched_rounds,
                            driver_standings_data=exp_ds,
                            constructor_standings_data=exp_cs,
                        )
                    if not exp_races:
                        failed_export_inputs.add("season_races")
                    if not exp_qualis and exp_round > 0:
                        failed_export_inputs.add("season_qualis")
                except F1DataError as exc:
                    logger.warning("Could not fetch season rounds for export: %s", exc)
                    failed_export_inputs.add("season_races")

        fia_export_season: str | None = None
        fia_export_car_map: dict[str, str] | None = None
        if fia_docs:
            latest_gp_name = fia_docs[0].grand_prix
            latest_gp_docs = [d for d in fia_docs if d.grand_prix == latest_gp_name]
            fia_export_season = infer_fia_docs_season(latest_gp_docs)
            if state_changed and target_export_dir is not None:
                fia_export_car_map = _car_map_for_season(fia_export_season) or None
            elif fia_export_season and fia_export_season in car_maps_by_season:
                fia_export_car_map = car_maps_by_season[fia_export_season] or None

        run_snapshot = build_run_snapshot(
            now_utc=now_utc,
            calendar_data=active_cal,
            driver_standings_data=exp_ds,
            constructor_standings_data=exp_cs,
            last_race_data=last_race_data,
            last_quali_data=last_quali_data,
            last_sprint_data=last_sprint_data,
            season_races=exp_races,
            season_qualis=exp_qualis,
            stats_season=exp_season,
            fia_docs=fia_docs or None,
            fia_car_map=fia_export_car_map,
            fia_car_map_season=fia_export_season,
            active_season=active_season,
        )

        if state_changed:
            snap_summary = extract_snapshot_summary(run_snapshot)
            if snap_summary:
                merged_summary = dict(state.last_posted_summary)
                merged_summary.update(snap_summary)
                state.last_posted_summary = merged_summary
            if target_export_dir is not None:
                # Amended rounds that are not the latest race: rewrite their archive files too
                latest_ref = _extract_race_ref(last_race_data)
                for a_season, a_round in dict.fromkeys(amended_rounds):
                    if latest_ref == {"season": a_season, "round": a_round}:
                        continue
                    a_race = _fetch_session_now(a_season, a_round, "race")
                    if _extract_race_ref(a_race) != {"season": a_season, "round": a_round}:
                        continue
                    try:
                        export_round_archive(
                            output_dir=target_export_dir,
                            race_data=a_race,
                            quali_data=_fetch_session_now(a_season, a_round, "qualifying"),
                            sprint_data=_fetch_session_now(a_season, a_round, "sprint"),
                            updated_at=now_iso,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not re-export amended round %s R%s: %s", a_season, a_round, exc
                        )
                skipped_exports: list[tuple[str, str]] = []
                try:
                    export_from_snapshot(
                        run_snapshot,
                        output_dir=target_export_dir,
                        download_pdf_fn=download_pdf_fn,
                        failed_inputs=failed_export_inputs,
                        allow_amendment=bool(amended_rounds),
                        skipped_out=skipped_exports,
                    )
                except Exception as exc:
                    logger.warning("Could not export site/data JSON files: %s", exc)
                if skipped_exports:
                    import html as _html

                    for exp_file, exp_reason in skipped_exports:
                        logger.warning("Export skipped (%s): %s", exp_file, exp_reason)
                        err_key = f"export_skipped:{exp_file}"
                        last_iso = state.error_alert_timestamps.get(err_key)
                        too_soon = False
                        if last_iso:
                            with contextlib.suppress(ValueError):
                                last_dt = datetime.fromisoformat(
                                    last_iso.replace("Z", "+00:00")
                                ).astimezone(UTC)
                                if (now_utc - last_dt).total_seconds() < 6 * 3600:
                                    too_soon = True
                        if too_soon:
                            continue
                        alert_txt = (
                            f"🛠 Bot status: export skipped "
                            f"({_html.escape(exp_file)}, {_html.escape(exp_reason)})"
                        )
                        res = send_plain_fn(alert_txt, disable_notification=True)
                        if res.ok or res.delivery_uncertain:
                            state.error_alert_timestamps[err_key] = now_iso
            state.last_run = now_iso
            save_state(state, state_path)
            report.state_written = True
        elif should_run_weekly_keepalive(state, now_utc):
            state.last_run = now_iso
            save_state(state, state_path)
            report.keepalive_updated = True
            report.state_written = True
            logger.info("Weekly Monday keepalive: updated last_run in state.json.")

        # Phase 6G: Channel <-> site/data consistency check on EVERY run
        if target_export_dir is not None and target_export_dir.exists():
            mismatches = check_channel_site_consistency(state, run_snapshot, target_export_dir)
            if mismatches:
                logger.warning(
                    "Channel <-> site/data mismatch detected: %s; re-exporting.", mismatches
                )
                if run_snapshot.driver_standings_data is None:
                    with contextlib.suppress(F1DataError):
                        run_snapshot.driver_standings_data = fetch_driver_standings_fn()
                        run_snapshot.constructor_standings_data = fetch_constructor_standings_fn()
                if run_snapshot.fia_docs and run_snapshot.fia_car_map is None and fia_export_season:
                    run_snapshot.fia_car_map = _car_map_for_season(fia_export_season) or None
                    run_snapshot.fia_car_map_season = fia_export_season
                with contextlib.suppress(Exception):
                    export_from_snapshot(
                        run_snapshot,
                        output_dir=target_export_dir,
                        download_pdf_fn=download_pdf_fn,
                    )
                mismatches = check_channel_site_consistency(state, run_snapshot, target_export_dir)
                if mismatches:
                    alert_sent_any = False
                    for field_name in mismatches:
                        err_key = f"data_mismatch:{field_name}"
                        last_iso = state.error_alert_timestamps.get(err_key)
                        too_soon = False
                        if last_iso:
                            with contextlib.suppress(ValueError):
                                last_dt = datetime.fromisoformat(
                                    last_iso.replace("Z", "+00:00")
                                ).astimezone(UTC)
                                if (now_utc - last_dt).total_seconds() < 3600:
                                    too_soon = True
                        if too_soon:
                            continue
                        alert_txt = format_data_mismatch_alert(
                            field_name, run_url=_github_run_url()
                        )
                        res = send_plain_fn(alert_txt, disable_notification=True)
                        if res.ok or res.delivery_uncertain:
                            state.error_alert_timestamps[err_key] = now_iso
                            alert_sent_any = True
                    if alert_sent_any:
                        state.last_run = now_iso
                        save_state(state, state_path)
                        report.state_written = True

    report.step_timings["total"] = f"{time.monotonic() - run_started_mono:.2f}s"
    if not message_prefix:
        logger.info(
            "Run timings: %s", " | ".join(f"{k}={v}" for k, v in report.step_timings.items())
        )
    return report
