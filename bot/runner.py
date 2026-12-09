"""Polling, race-weekend automation, season rollover, highlights, and hardening engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable

from bot.charts import render_championship_progression_chart
from bot.extras import (
    build_channel_description,
    build_dotd_poll,
    build_winner_poll,
    compute_teammate_battles,
    extract_penalty_points_from_pdf,
    fetch_per_round_driver_standings,
    fetch_season_all_races_and_qualis,
    format_dotd_poll_result,
    format_monthly_penalty_points_summary,
    format_penalty_points_update_post,
    format_teammate_battles_post,
    update_penalty_points_tracker,
)
from bot.f1_data import (
    F1DataError,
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
    fetch_season_calendar,
    fetch_season_drivers,
    fetch_season_schedule,
    normalize_jolpica_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    build_grouped_fia_reply,
    download_pdf,
    extract_pdf_text,
    fetch_f1_documents,
    find_starting_grid_doc,
    find_summons_thread_id,
    format_document_caption,
    group_incident_fia_docs,
    is_deleted_lap_times_doc,
    is_loud_fia_document,
    is_notable_fia_document,
    parse_starting_grid_pdf,
    record_summons_thread,
)
from bot.formatter import (
    EAT_TZ,
    STICKER_CHECKERED_FLAG,
    STICKER_TROPHY,
    TelegramPost,
    _format_driver_code,
    _format_driver_full_name,
    _parse_iso_utc,
    apply_quiet_hours,
    format_bot_status_alert,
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
from bot.state import (
    DEFAULT_STATE_PATH,
    BotState,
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

MAX_FIA_POSTS_PER_RUN = 5
SCHEDULED_POST_MIN_HOUR_EAT = 9

logger = logging.getLogger(__name__)


@dataclass
class RunReport:
    """Summary of actions taken (or planned in dry-run/simulation) during a polling pass."""

    is_baseline: bool = False
    dry_run: bool = False
    posts_sent: list[str] = field(default_factory=list)
    planned_posts: list[TelegramPost] = field(default_factory=list)
    fia_docs_sent: list[str] = field(default_factory=list)
    fia_docs_skipped: list[str] = field(default_factory=list)
    fia_docs_deferred: int = 0
    keepalive_updated: bool = False
    state_written: bool = False
    timed_out: bool = False
    step_timings: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _github_run_url() -> str | None:
    server = os.getenv("GITHUB_SERVER_URL", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    run_id = os.getenv("GITHUB_RUN_ID", "").strip()
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return None


def send_rate_limited_bot_status(
    error_type: str,
    step: str,
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    now: datetime | None = None,
    send_plain_fn: Callable[..., SendResult] = send_message,
    force: bool = False,
) -> SendResult | None:
    """Post a SILENT '🛠 Bot status' alert (at most 1/hour for the same error key)."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    err_key = f"{error_type}:{step}"

    state = load_state(state_path) or BotState()
    if not force:
        last_iso = state.error_alert_timestamps.get(err_key)
        if last_iso:
            try:
                last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
                if (now_utc - last_dt).total_seconds() < 3600:
                    return None
            except ValueError:
                pass

    alert_post = format_bot_status_alert(error_type, step, run_url=_github_run_url())
    res = send_plain_fn(alert_post.text, disable_notification=True)
    if res.ok or res.delivery_uncertain:
        state.error_alert_timestamps[err_key] = now_iso
        if state_path.exists():
            save_state(state, state_path)
    return res


def _extract_race_ref(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not data:
        return None
    races = data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return None
    race = races[0]
    return make_round_ref(race.get("season"), race.get("round"))


def _parse_ymd(val: str | None) -> date | None:
    if not val:
        return None
    try:
        return datetime.strptime(val[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _resolve_active_calendar(
    current_schedule_raw: dict[str, Any] | None,
    next_season_calendar: dict[str, Any] | None,
    now_utc: datetime,
) -> dict[str, Any] | None:
    if current_schedule_raw:
        current_cal = normalize_jolpica_schedule(current_schedule_raw)
        for ev in current_cal.get("events", []):
            end_str = ev.get("end_date") or ev.get("start_date") or ""
            if end_str >= now_utc.strftime("%Y-%m-%d"):
                return current_cal
    if next_season_calendar and next_season_calendar.get("events"):
        return next_season_calendar
    if current_schedule_raw:
        return normalize_jolpica_schedule(current_schedule_raw)
    return None


def _apply_prefix_to_html(html_text: str, prefix: str) -> str:
    if not prefix:
        return html_text
    for tag in ("<h1>", "<p>"):
        if html_text.startswith(tag):
            return f"{tag}{prefix}{html_text[len(tag):]}"
    return f"{prefix}{html_text}"


def _prefix_post(post: TelegramPost, prefix: str) -> TelegramPost:
    if not prefix:
        return post
    return TelegramPost(
        post_type=post.post_type,
        text=_apply_prefix_to_html(post.text, prefix),
        rich_html=_apply_prefix_to_html(post.rich_html, prefix) if post.rich_html else None,
        disable_notification=post.disable_notification,
    )


def _record_msg_ids(state: BotState, res: SendResult) -> None:
    ids = list(res.message_ids) if res.message_ids else ([res.message_id] if res.message_id is not None else [])
    for mid in ids:
        if mid is not None and mid not in state.sent_message_ids:
            state.sent_message_ids.append(int(mid))


def _record_msg_id(state: BotState, msg_id: int | None) -> None:
    if msg_id is not None and msg_id not in state.sent_message_ids:
        state.sent_message_ids.append(int(msg_id))


def _bump_health_post(state: BotState, *, silent: bool) -> None:
    stats = state.health_stats
    if silent:
        stats["posts_silent"] = int(stats.get("posts_silent") or 0) + 1
    else:
        stats["posts_loud"] = int(stats.get("posts_loud") or 0) + 1


def _send_telegram_posts(
    posts: list[TelegramPost],
    state: BotState,
    now_iso: str,
    *,
    rich_sender: Callable[..., SendResult],
    plain_sender: Callable[..., SendResult],
    delay_between_posts: float = 0.0,
    reply_to_message_id: int | None = None,
) -> tuple[bool, bool, list[str], int | None]:
    logs: list[str] = []
    last_msg_id: int | None = None
    for idx, post in enumerate(posts):
        if idx > 0 and delay_between_posts > 0:
            time.sleep(delay_between_posts)
        extra_kw: dict[str, Any] = {"disable_notification": post.disable_notification}
        if idx == 0 and reply_to_message_id is not None:
            extra_kw["reply_to_message_id"] = reply_to_message_id
        if post.rich_html:
            res = rich_sender(post.rich_html, post.text, **extra_kw)
        else:
            res = plain_sender(post.text, **extra_kw)

        mode = "RICH" if res.used_rich else "FALLBACK"
        notif = "SILENT" if post.disable_notification else "LOUD"
        if res.ok:
            record_source_health(state, "telegram", True, now_iso)
            _record_msg_ids(state, res)
            _bump_health_post(state, silent=post.disable_notification)
            last_msg_id = res.message_id
            logs.append(f"{post.post_type} [{mode}/{notif}] (message_id={res.message_id})")
        elif res.delivery_uncertain:
            record_source_health(state, "telegram", False, now_iso)
            logger.warning("Delivery uncertain for %s: %s", post.post_type, res.error)
            logs.append(f"{post.post_type} [DELIVERY UNCERTAIN]")
        else:
            record_source_health(state, "telegram", False, now_iso)
            logger.error("Failed to send %s: %s", post.post_type, res.error)
            return False, True, logs, last_msg_id
    return True, False, logs, last_msg_id


def _update_pinned_standings_with_title(
    standings_post: TelegramPost,
    reply_post: TelegramPost,
    is_champion_decided: bool,
    state: BotState,
    report: RunReport,
    now_utc: datetime,
    *,
    dry_run: bool,
    message_prefix: str = "",
    enable_stickers: bool = False,
    send_rich_fn: Callable[..., SendResult],
    send_plain_fn: Callable[..., SendResult],
    edit_rich_fn: Callable[..., SendResult],
    pin_fn: Callable[..., SendResult],
    unpin_fn: Callable[..., SendResult],
    send_sticker_fn: Callable[..., SendResult],
) -> tuple[bool, int | None]:
    """Edit pinned standings in place (or send+pin + unpin previous season) + merged loud reply."""
    standings_post = apply_quiet_hours(_prefix_post(standings_post, message_prefix), now_utc)
    reply_post = apply_quiet_hours(_prefix_post(reply_post, message_prefix), now_utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    if dry_run:
        unpin_note = (
            f" + UNPIN prev #{state.previous_season_pinned_standings_id}"
            if state.pinned_standings_message_id is None and state.previous_season_pinned_standings_id is not None
            else ""
        )
        action = (
            f"EDIT pinned #{state.pinned_standings_message_id}"
            if state.pinned_standings_message_id
            else f"SEND+PIN{unpin_note}"
        )
        notif = "SILENT" if reply_post.disable_notification else "LOUD"
        report.posts_sent.append(f"[DRY-RUN] standings [{action}] ({len(standings_post.text)} chars)")
        report.planned_posts.append(standings_post)
        if enable_stickers and is_champion_decided:
            report.posts_sent.append("[DRY-RUN] sticker_champion [SILENT]")
            report.planned_posts.append(
                TelegramPost(post_type="sticker_champion", text="🏆 [Animated Trophy Sticker]", disable_notification=True)
            )
        report.posts_sent.append(f"[DRY-RUN] {reply_post.post_type} [{notif}] ({len(reply_post.text)} chars)")
        report.planned_posts.append(reply_post)
        return True, None

    pinned_id = state.pinned_standings_message_id
    state_changed = False

    if pinned_id is not None:
        edit_res = edit_rich_fn(pinned_id, standings_post.rich_html or standings_post.text, standings_post.text)
        if edit_res.ok:
            record_source_health(state, "telegram", True, now_iso)
            mode = "RICH" if edit_res.used_rich else "FALLBACK"
            report.posts_sent.append(f"standings [EDITED/{mode}] (message_id={pinned_id})")
        elif edit_res.delivery_uncertain:
            report.posts_sent.append(f"standings [EDIT DELIVERY UNCERTAIN] (message_id={pinned_id})")
        else:
            logger.warning("Editing pinned standings #%s failed (%s); sending a new one.", pinned_id, edit_res.error)
            pinned_id = None

    if pinned_id is None:
        send_res = (
            send_rich_fn(
                standings_post.rich_html,
                standings_post.text,
                disable_notification=standings_post.disable_notification,
            )
            if standings_post.rich_html
            else send_plain_fn(standings_post.text, disable_notification=standings_post.disable_notification)
        )
        if send_res.ok and send_res.message_id is not None:
            pinned_id = send_res.message_id
            state.pinned_standings_message_id = pinned_id
            _record_msg_id(state, pinned_id)
            _bump_health_post(state, silent=standings_post.disable_notification)
            state_changed = True
            pin_fn(pinned_id, disable_notification=True)
            # Season rollover: unpin previous season's final standings once new season Round 1 is pinned
            if state.previous_season_pinned_standings_id is not None:
                unpin_fn(state.previous_season_pinned_standings_id)
                state.previous_season_pinned_standings_id = None
            mode = "RICH" if send_res.used_rich else "FALLBACK"
            report.posts_sent.append(f"standings [SENT+PINNED/{mode}] (message_id={pinned_id})")
        elif send_res.delivery_uncertain:
            report.posts_sent.append("standings [DELIVERY UNCERTAIN]")
            return state_changed, None
        else:
            report.errors.append(f"Failed sending standings: {send_res.error}")
            return state_changed, None

    if enable_stickers and is_champion_decided:
        # All stickers SILENT
        st_res = send_sticker_fn(STICKER_TROPHY, disable_notification=True)
        if st_res.ok:
            _record_msg_id(state, st_res.message_id)
            _bump_health_post(state, silent=True)
            report.posts_sent.append(f"sticker_champion [SILENT] (message_id={st_res.message_id})")

    reply_res = send_plain_fn(
        reply_post.text,
        reply_to_message_id=pinned_id,
        disable_notification=reply_post.disable_notification,
    )
    notif = "SILENT" if reply_post.disable_notification else "LOUD"
    reply_msg_id: int | None = None
    if reply_res.ok:
        reply_msg_id = reply_res.message_id
        _record_msg_id(state, reply_res.message_id)
        _bump_health_post(state, silent=reply_post.disable_notification)
        report.posts_sent.append(
            f"standings_update_reply [{notif}] (message_id={reply_res.message_id}, reply_to={pinned_id})"
        )
    elif reply_res.delivery_uncertain:
        report.posts_sent.append("standings_update_reply [DELIVERY UNCERTAIN]")
    else:
        report.errors.append(f"Failed sending standings reply: {reply_res.error}")

    return state_changed, reply_msg_id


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
    fetch_sprint_qualifying_fn: Callable[[], dict[str, Any] | None] = fetch_last_sprint_qualifying_results,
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
    fetch_per_round_standings_fn: Callable[[int | str, int], list[dict[str, Any]]] | None = None,
    fetch_season_races_qualis_fn: Callable[[int | str, int], tuple[list[dict[str, Any]], list[dict[str, Any]]]] | None = None,
    openf1_hook_fn: Callable[..., bool] | None = None,
) -> RunReport:
    """Execute one polling pass (or baseline initialization if state.json is missing)."""
    run_started_mono = time.monotonic()
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_eat = now_utc.astimezone(EAT_TZ)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    use_stickers = stickers_enabled() if enable_stickers_override is None else enable_stickers_override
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
    _fetch_lap_stats = fetch_lap_stats_fn or (fetch_circuit_lap_stats if use_phase5 else (lambda *a, **kw: None))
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
                logger.warning("Reached hard runtime limit (%.0fs); stopping remaining steps.", max_runtime_seconds)
            return True
        return False

    # Load optional local fast-run cache (.run_cache.json) for real runs so off-season runs stay < 15s
    run_cache_path = state_path.parent / ".run_cache.json"
    local_cache: dict[str, Any] = {}
    if not is_baseline and respect_source_gates and initial_state_override is None and state_path == DEFAULT_STATE_PATH:
        if run_cache_path.exists():
            try:
                import json as _json

                local_cache = _json.loads(run_cache_path.read_text(encoding="utf-8"))
            except Exception:
                local_cache = {}

    gate_state = BotState.from_dict(existing_state.to_dict()) if existing_state is not None else BotState()
    if local_cache:
        for k, v in (local_cache.get("source_last_checked") or {}).items():
            if k not in gate_state.source_last_checked:
                gate_state.source_last_checked[k] = str(v)
        if gate_state.cached_active_calendar is None and local_cache.get("cached_active_calendar"):
            gate_state.cached_active_calendar = local_cache["cached_active_calendar"]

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

    # 1. Calendar (once every 6h; always on baseline or if no cached calendar)
    t0 = time.monotonic()
    cal_due = (
        is_baseline
        or not respect_source_gates
        or gate_state.cached_active_calendar is None
        or is_source_due(gate_state, "calendar", now_utc, 360)
    )
    if cal_due and not _budget_exceeded():
        try:
            current_schedule = fetch_schedule_fn("current")
        except F1DataError as exc:
            jolpica_ok = False
            logger.warning("Could not fetch current schedule: %s", exc)
            report.errors.append(str(exc))

        season_str = str(
            (current_schedule or {}).get("MRData", {}).get("RaceTable", {}).get("season") or ""
        )
        next_season = int(season_str) + 1 if season_str.isdigit() else now_utc.year + 1

        try:
            next_season_calendar = fetch_calendar_fn(next_season)
        except F1DataError as exc:
            logger.warning("Could not fetch %s calendar: %s", next_season, exc)

        active_cal = _resolve_active_calendar(current_schedule, next_season_calendar, now_utc)
        if active_cal:
            checked_sources_now.append("calendar")
        report.step_timings["calendar"] = f"{time.monotonic() - t0:.2f}s"
    else:
        active_cal = gate_state.cached_active_calendar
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
    is_thu_mon = now_utc.weekday() in (3, 4, 5, 6, 0)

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
        except F1DataError as exc:
            jolpica_ok = False
            logger.warning("Could not fetch last race results: %s", exc)
            report.errors.append(str(exc))

        try:
            last_quali_data = fetch_qualifying_fn()
        except F1DataError as exc:
            logger.warning("Could not fetch last qualifying results: %s", exc)

        try:
            last_sq_data = fetch_sprint_qualifying_fn()
        except F1DataError as exc:
            logger.warning("Could not fetch last sprint qualifying results: %s", exc)

        try:
            last_sprint_data = fetch_sprint_fn()
        except F1DataError as exc:
            logger.warning("Could not fetch last sprint results: %s", exc)

        if jolpica_ok:
            checked_sources_now.append("jolpica")
        report.step_timings["jolpica"] = f"{time.monotonic() - t0:.2f}s"
    else:
        report.step_timings["jolpica"] = "0.00s(gated)"

    # 3. FIA documents (every run Thu-Mon on race weekends, else every 30 min)
    t0 = time.monotonic()
    fia_interval = 0 if (has_nearby_event and is_thu_mon) else 30
    fia_due = (
        is_baseline
        or not respect_source_gates
        or is_source_due(gate_state, "fia", now_utc, fia_interval)
    )
    if fia_due and not _budget_exceeded():
        try:
            fia_docs = fetch_fia_docs_fn(limit=None)
            checked_sources_now.append("fia")
        except FIADocumentsError as exc:
            fia_ok = False
            logger.warning("Could not fetch FIA documents: %s", exc)
            report.errors.append(str(exc))
        report.step_timings["fia"] = f"{time.monotonic() - t0:.2f}s"
    else:
        report.step_timings["fia"] = "0.00s(gated)"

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
        seen_vids = list(dict.fromkeys(v.video_id for v in yt_videos))
        baseline_state = BotState(
            active_season=active_season,
            posted_fia_docs=seen_urls,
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
        if first_start and now_utc.date() >= first_start:
            if rollover_season(state, active_season):
                logger.info("Season rolled over to %s.", active_season)
                state_changed = True

    # Part B #7: Car number -> driver mapping (only fetch if we actually have unseen FIA docs to process!)
    car_map: dict[str, str] = {}
    has_unseen_fia = any(d.pdf_url not in set(state.posted_fia_docs) for d in fia_docs)
    if has_unseen_fia and not _budget_exceeded():
        try:
            car_map = fetch_drivers_fn(active_season)
        except F1DataError:
            car_map = {}
        if not car_map and active_season.isdigit():
            car_map = fetch_openf1_car_map_fn(int(active_season))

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

    def _emit_posts_with_id(
        posts: list[TelegramPost],
        *,
        delay_between: float = 0.0,
        reply_to_message_id: int | None = None,
    ) -> tuple[bool, int | None]:
        if not posts:
            return False, None
        prepared = [apply_quiet_hours(_prefix_post(p, message_prefix), now_utc) for p in posts]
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
                close_dt = datetime.fromisoformat(close_raw.replace("Z", "+00:00")).astimezone(timezone.utc)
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
                    elif s_res.delivery_uncertain or "already been closed" in (s_res.error or "").lower():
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

    # Part A #2: ONE Session Status Message per session (⏰ -> edit to 🟢 LIVE -> edit to 🏁 finished)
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

            # Stage 1: T-65 min -> send ONE status message (SILENT) & PIN it, then edit on countdown ticks
            if 0 < delta_min <= 65:
                mins_rem_int = int(round(delta_min))
                rem_post = _prefix_post(
                    format_session_reminder_post(gp_name, sess_key, start_utc, mins_rem_int),
                    message_prefix,
                )
                if status_entry is None:
                    if dry_run:
                        report.posts_sent.append(f"[DRY-RUN] session_status(reminder+PIN) [SILENT] ({len(rem_post.text)} chars)")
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
                            report.posts_sent.append(f"session_status(reminder{pin_tag}) [SILENT] (message_id={res.message_id})")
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
                        or abs(int(status_entry.get("last_edit_min", 999)) - mins_rem_int) >= countdown_edit_interval_min
                    )
                ):
                    msg_id = status_entry.get("message_id")
                    if dry_run:
                        report.posts_sent.append(f"[DRY-RUN] session_status(countdown/EDIT #{msg_id}) [SILENT]")
                        report.planned_posts.append(rem_post)
                    elif msg_id is not None:
                        edit_res = edit_plain_fn(msg_id, rem_post.text)
                        if edit_res.ok or edit_res.delivery_uncertain:
                            status_entry["last_text"] = rem_post.text
                            status_entry["last_edit_min"] = mins_rem_int
                            state_changed = True
                            report.posts_sent.append(f"session_status(countdown/EDITED) [SILENT] (message_id={msg_id})")

            # Stage 2: During session (0 to dur_min) -> EDIT status message with live elapsed (+ est. laps for race/sprint)
            elif -dur_min < delta_min <= 0:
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
                            report.posts_sent.append("[DRY-RUN] session_status(live/SEND+PIN) [SILENT]")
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
                                report.posts_sent.append(f"session_status(live) [SILENT] (message_id={res.message_id})")
                elif (
                    status_entry.get("stage") != "live"
                    or (
                        not skip_intermediate_countdown_edits
                        and status_entry.get("last_text") != live_post.text
                        and (
                            countdown_edit_interval_min <= 1
                            or abs(mins_in - int(status_entry.get("last_edit_min", -999))) >= countdown_edit_interval_min
                        )
                    )
                ):
                    if dry_run:
                        report.posts_sent.append(f"[DRY-RUN] session_status(live/EDIT #{msg_id}) [SILENT]")
                        report.planned_posts.append(live_post)
                    elif msg_id is not None:
                        edit_res = edit_plain_fn(msg_id, live_post.text)
                        if edit_res.ok or edit_res.delivery_uncertain:
                            status_entry["stage"] = "live"
                            status_entry["last_text"] = live_post.text
                            status_entry["last_edit_min"] = mins_in
                            state_changed = True
                            report.posts_sent.append(f"session_status(live/EDITED) [SILENT] (message_id={msg_id})")

            # Stage 3: At session end (start + duration) -> EDIT to "🏁 <Session> finished" & UNPIN status msg
            elif delta_min <= -dur_min and status_entry is not None and status_entry.get("stage") != "finished":
                msg_id = status_entry.get("message_id")
                fin_post = _prefix_post(format_session_finished_post(gp_name, sess_key), message_prefix)
                if dry_run:
                    report.posts_sent.append(f"[DRY-RUN] session_status(finished/EDIT+UNPIN #{msg_id}) [SILENT]")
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
                        report.posts_sent.append(f"session_status(finished/EDITED+UNPINNED) [SILENT] (message_id={msg_id})")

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
    if is_preview_day and now_eat.hour >= SCHEDULED_POST_MIN_HOUR_EAT and this_week_event is not None:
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
                            winner = _format_driver_full_name(results[0].get("Driver", {})) if results else "Unknown"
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
                                q_races = last_quali_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                                if q_races and q_races[0].get("QualifyingResults"):
                                    pole = _format_driver_full_name(q_races[0]["QualifyingResults"][0].get("Driver", {}))
                            sprint_winner = None
                            if sprint_ref == race_ref and last_sprint_data:
                                s_races = last_sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                                if s_races and s_races[0].get("SprintResults"):
                                    sprint_winner = _format_driver_full_name(s_races[0]["SprintResults"][0].get("Driver", {}))
                            standings_leader = None
                            try:
                                ds = fetch_driver_standings_fn()
                                d_lists = ds.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
                                if d_lists and d_lists[0].get("DriverStandings"):
                                    top = d_lists[0]["DriverStandings"][0]
                                    standings_leader = f"{_format_driver_full_name(top.get('Driver', {}))} ({top.get('points')} pts)"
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
                    ev for ev in gp_events if (_parse_ymd(ev.get("start_date")) or date.min) > today_eat
                ]
                testing_ev = next(
                    (
                        ev
                        for ev in active_events
                        if "testing" in str(ev.get("name", "")).lower()
                        and (_parse_ymd(ev.get("end_date") or ev.get("start_date")) or date.min) >= today_eat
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
                        if pr.get("kind") == "dotd" and pr.get("closed") and not pr.get("announced") and pr.get("result_line"):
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
                        state.health_stats = {"runs": 0, "posts_loud": 0, "posts_silent": 0, "errors": 0}
                    state_changed = True
        elif state.last_health_post_date != today_str:
            # Race week Monday: send standalone SILENT weekly health post (+ monthly penalty summary if 1st Monday)
            health_p = format_weekly_health_post(state.health_stats, state.source_status)
            if use_phase5 and today_eat.day <= 7 and state.last_penalty_summary_month != today_eat.strftime("%Y-%m"):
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
    if now_eat.weekday() == 3 and now_eat.hour >= SCHEDULED_POST_MIN_HOUR_EAT and this_week_event is not None:
        ev_round = this_week_event.get("round") or 0
        weather_key = f"{active_season}-R{ev_round}"
        lat = this_week_event.get("lat")
        lon = this_week_event.get("long")
        sd = this_week_event.get("start_date")
        ed = this_week_event.get("end_date") or sd
        if weather_key not in state.posted_weather and lat is not None and lon is not None and sd and ed:
            try:
                w_data = fetch_weather_fn(float(lat), float(lon), str(sd), str(ed))
                w_post = format_weather_post(this_week_event, w_data, recorded=recorded_weather)
                if _emit_posts([w_post]):
                    state.posted_weather.append(weather_key)
                    state_changed = True
            except F1DataError as exc:
                logger.warning("Could not fetch Open-Meteo weather: %s", exc)

    # New Sprint Qualifying result -> 3 split rich posts (SQ1/SQ2 SILENT, SQ3 LOUD + silent sticker)
    if is_newer_round(sq_ref, state.last_sprint_qualifying) and last_sq_data:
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
    if is_newer_round(quali_ref, state.last_qualifying) and last_quali_data:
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

                if use_phase5:
                    q_races = last_quali_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                    q_gp = str(q_races[0].get("raceName") or "Grand Prix") if q_races else "Grand Prix"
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
                            race_dt = _find_event_session_utc(q_round, "gp") or (now_utc + timedelta(hours=24))
                            close_iso = race_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                            if dry_run:
                                report.posts_sent.append(f"[DRY-RUN] poll_winner [SILENT] ({len(popts)} options)")
                                report.planned_posts.append(
                                    TelegramPost(post_type="poll_winner", text=pq_pref, disable_notification=True)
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
                                    report.posts_sent.append(f"poll_winner [SILENT] (message_id={p_res.message_id})")

    def _post_standings_and_title(gp_name: str, round_ref: dict[str, Any], after_sprint: bool) -> int | None:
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
        tf_key = f"{round_ref['season']}-R{round_ref['round']}-{'sprint' if after_sprint else 'race'}"
        if tf_key not in state.posted_title_fights:
            state.posted_title_fights.append(tf_key)
            state_changed = True
        if changed:
            state_changed = True
        return reply_msg_id

    # New Sprint result
    if is_newer_round(sprint_ref, state.last_sprint) and last_sprint_data:
        sprint_posts = format_sprint_result_post(last_sprint_data)
        ok_sp, sp_msg_id = _emit_posts_with_id(sprint_posts) if sprint_posts else (False, None)
        if ok_sp:
            state.last_sprint = sprint_ref
            state_changed = True
            s_races = last_sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
            gp_name = f"{s_races[0].get('raceName', 'Grand Prix')} Sprint" if s_races else "Sprint"
            assert sprint_ref is not None
            if use_phase5:
                s_season = int(sprint_ref["season"])
                s_round = int(sprint_ref["round"])
                s_chart_key = f"{s_season}-R{s_round}-sprint-pos-chart"
                if s_chart_key not in state.posted_charts:
                    s_start = _find_event_session_utc(s_round, "sprint")
                    s_png = _build_pos_chart(s_season, s_start, gp_name.replace(" Sprint", ""), is_sprint=True)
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

    # New Race result (+ Phase 5: position chart, championship progression chart, DOTD poll, teammate battles)
    if is_newer_round(race_ref, state.last_race) and last_race_data:
        race_posts = format_race_result_post(last_race_data)
        if race_posts:
            _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_race_result")
            ok_rc, rc_msg_id = _emit_posts_with_id(race_posts)
            if ok_rc:
                state.last_race = race_ref
                state_changed = True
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

                standings_reply_id = _post_standings_and_title(gp_name, race_ref, after_sprint=False)

                if use_phase5:
                    # 1c: Championship points progression chart (reply to standings update reply)
                    # Cached in state.cached_per_round_standings so we only fetch per-round standings once per new race!
                    pts_key = f"{r_season}-R{r_round}-points-chart"
                    if pts_key not in state.posted_charts:
                        season_cache = state.cached_per_round_standings.setdefault(str(r_season), {})
                        per_round: list[tuple[int, list[dict[str, Any]]]] = []
                        if len(season_cache) >= r_round:
                            per_round = sorted((int(k), v) for k, v in season_cache.items() if int(k) <= r_round)
                        else:
                            try:
                                per_round = _fetch_per_round_st(r_season, r_round)
                                for rn_i, d_list in per_round:
                                    season_cache[str(rn_i)] = d_list
                                if per_round:
                                    state_changed = True
                            except F1DataError:
                                per_round = []
                        pts_png = render_championship_progression_chart(r_season, per_round) if per_round else None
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
                                next_mon.year, next_mon.month, next_mon.day, 6, 0, tzinfo=timezone.utc
                            )
                            close_iso = close_mon_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                            if dry_run:
                                report.posts_sent.append(f"[DRY-RUN] poll_dotd [SILENT] ({len(dopts)} options)")
                                report.planned_posts.append(
                                    TelegramPost(post_type="poll_dotd", text=dq_pref, disable_notification=True)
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
                                    report.posts_sent.append(f"poll_dotd [SILENT] (message_id={d_res.message_id})")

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

    # Calendar hash changed (skip if replay baseline locks calendar)
    if not skip_calendar_change_check and cal_hash and cal_hash != state.calendar_hash and active_cal:
        cal_posts: list[TelegramPost] = []
        cal_posts.extend(
            format_next_race_post(current_schedule or active_cal, next_season_calendar, now=now_utc)
        )
        if cal_struct_hash != state.calendar_structure_hash:
            cal_posts.extend(format_calendar_post(active_cal))
        if _emit_posts(cal_posts):
            state.calendar_hash = cal_hash
            state.calendar_structure_hash = cal_struct_hash
            state_changed = True

    # Part A #3 & #4: FIA documents (skip deleted lap times from standalone; group same-incident docs!)
    seen_set = set(state.posted_fia_docs)
    unseen_raw = [doc for doc in reversed(fia_docs) if doc.pdf_url not in seen_set]
    notable_for_posting: list[FIADocument] = []
    for doc in unseen_raw:
        if is_deleted_lap_times_doc(doc):
            # Never a standalone post; handled inside session recap + media group reply!
            continue
        if not is_notable_fia_document(doc):
            report.fia_docs_skipped.append(doc.title)
            if not dry_run:
                state.posted_fia_docs.append(doc.pdf_url)
                seen_set.add(doc.pdf_url)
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
            loud = any(is_loud_fia_document(d) for d in doc_group) and not is_quiet_hours_eat(now_utc)
            notif = "LOUD" if loud else "SILENT"
            thread_note = f" [THREAD reply_to={thread_reply_id}]" if thread_reply_id else ""
            if len(doc_group) > 1:
                grp_title = f"Grouped FIA ({len(doc_group)} docs): " + " + ".join(d.title for d in doc_group)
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
                report.fia_docs_sent.append(f"[DRY-RUN] [{notif}] {d.title} ({d.grand_prix}){thread_note}")
                cap_prev = _apply_prefix_to_html(format_document_caption(d, car_map=car_map), message_prefix)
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
            cap = _apply_prefix_to_html(format_document_caption(d, car_map=car_map), message_prefix)
            if len(cap) >= 1024:
                cap = cap[:1023] + "…"
            downloaded.append((d, pdf_b, fname, cap))
            downloaded_texts.append(pdf_t)

        if not downloaded:
            continue

        loud = any_loud and not is_quiet_hours_eat(now_utc)
        rich_reply, plain_reply = build_grouped_fia_reply(
            [(d, b) for d, b, _, _ in downloaded], car_map=car_map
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
                    f"{lbl} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, reply_msg={reply_res.message_id}/{rmode})"
                )
            else:
                report.fia_docs_sent.append(
                    f"{lbl} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, reply=ERROR)"
                )
            for d, _, _, _ in downloaded:
                state.posted_fia_docs.append(d.pdf_url)
                state.fia_doc_timestamps[d.pdf_url] = now_iso
                seen_set.add(d.pdf_url)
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
                        pp_post = format_penalty_points_update_post(parsed_pp["driver"], added_pp, tot_pp)
                        _emit_posts([pp_post])
        elif doc_res.delivery_uncertain:
            for d, _, _, _ in downloaded:
                state.posted_fia_docs.append(d.pdf_url)
                state.fia_doc_timestamps[d.pdf_url] = now_iso
                seen_set.add(d.pdf_url)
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
                        pp_post = format_penalty_points_update_post(parsed_pp["driver"], added_pp, tot_pp)
                        _emit_posts([pp_post])
        else:
            report.errors.append(f"FIA doc group failed: {doc_res.error}")

    # Part A (Polish 4): Official F1 Session Highlights ONLY (Race/Quali LOUD, Sprint/SQ SILENT)
    seen_vids = set(state.posted_youtube_videos)
    yt_posted_count = 0
    for vid in reversed(yt_videos):
        if vid.video_id in seen_vids:
            continue
        if not is_f1_highlight_video(vid):
            if not dry_run:
                state.posted_youtube_videos.append(vid.video_id)
                state.youtube_video_timestamps[vid.video_id] = now_iso
                seen_vids.add(vid.video_id)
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
            seen_vids.add(vid.video_id)
            state_changed = True
            yt_posted_count += 1
            report.posts_sent.append(f"{post_type} [{notif}] (message_id={res.message_id}, {vid.title})")
        elif res.delivery_uncertain:
            state.posted_youtube_videos.append(vid.video_id)
            seen_vids.add(vid.video_id)
            state_changed = True
            yt_posted_count += 1
            report.posts_sent.append(f"{post_type} [DELIVERY UNCERTAIN] ({vid.title})")
        else:
            report.errors.append(f"Failed sending YouTube video {vid.video_id}: {res.error}")

    # Phase 3c OpenF1 hook (Practice, Session Recaps + Deleted Laps, Tyre Strategy, Pre-Season Testing)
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
            car_map=car_map,
        ):
            state_changed = True
        report.step_timings["openf1"] = f"{time.monotonic() - t0_of1:.2f}s"
    else:
        report.step_timings["openf1"] = "0.00s(skipped)"

    # Phase 5 #5: Live Channel Description (setChatDescription, max 255 chars)
    # Only hit Jolpica for leader if jolpica_due (or a new race/sprint just posted)
    if use_phase5 and not state.description_permission_missing and not _budget_exceeded() and (jolpica_due or state_changed):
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
                ev for ev in gp_events if (_parse_ymd(ev.get("end_date") or ev.get("start_date")) or date.min) >= today_eat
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
        try:
            ds_desc = fetch_driver_standings_fn()
            d_lists = ds_desc.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
            if d_lists and d_lists[0].get("DriverStandings"):
                top_d = d_lists[0]["DriverStandings"][0]
                leader_code = _format_driver_code(top_d.get("Driver", {}))
                leader_pts = str(top_d.get("points") or "")
        except F1DataError:
            pass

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
                    TelegramPost(post_type="channel_description", text=new_desc, disable_notification=True)
                )
            else:
                desc_res = _set_desc(new_desc)
                if desc_res.ok:
                    state.last_channel_description = new_desc
                    state_changed = True
                    report.posts_sent.append(f"channel_description [SILENT] ({new_desc})")
                elif desc_res.error and any(
                    tok in desc_res.error.lower() for tok in ("not enough rights", "right", "403", "forbidden")
                ):
                    logger.warning("Missing Change Channel Info permission; disabling description updates: %s", desc_res.error)
                    state.description_permission_missing = True
                    state_changed = True

    if report.errors:
        state.health_stats["errors"] = int(state.health_stats.get("errors") or 0) + len(report.errors)

    # Update local fast-run cache (.run_cache.json) for real runs (never touches state.json on dry-run)
    if checked_sources_now:
        for src in checked_sources_now:
            state.source_last_checked[src] = now_iso
        if active_cal and "calendar" in checked_sources_now:
            state.cached_active_calendar = active_cal
        if initial_state_override is None and state_path == DEFAULT_STATE_PATH:
            try:
                import json as _json

                merged_lc = dict(local_cache)
                slc = dict(merged_lc.get("source_last_checked") or {})
                for src in checked_sources_now:
                    slc[src] = now_iso
                merged_lc["source_last_checked"] = slc
                if active_cal and "calendar" in checked_sources_now:
                    merged_lc["cached_active_calendar"] = active_cal
                run_cache_path.write_text(_json.dumps(merged_lc, indent=2), encoding="utf-8")
            except Exception:
                pass

    # Persist state ONLY when something changed OR on Monday weekly keepalive
    if not dry_run:
        pruned = prune_old_state(state, now_utc)
        if pruned > 0:
            state_changed = True
        if state_changed:
            state.last_run = now_iso
            save_state(state, state_path)
            report.state_written = True
        elif should_run_weekly_keepalive(state, now_utc):
            state.last_run = now_iso
            save_state(state, state_path)
            report.keepalive_updated = True
            report.state_written = True
            logger.info("Weekly Monday keepalive: updated last_run in state.json.")

    report.step_timings["total"] = f"{time.monotonic() - run_started_mono:.2f}s"
    if not message_prefix:
        logger.info("Run timings: %s", " | ".join(f"{k}={v}" for k, v in report.step_timings.items()))
    return report
