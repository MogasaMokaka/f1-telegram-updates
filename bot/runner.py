"""Polling, race-weekend automation, and simulation engine for F1 Telegram updates."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import logging
from pathlib import Path
import time
from typing import Any, Callable

from bot.f1_data import (
    F1DataError,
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
    build_fia_reply,
    download_pdf,
    extract_pdf_text,
    fetch_f1_documents,
    find_starting_grid_doc,
    find_summons_thread_id,
    format_document_caption,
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
    _format_date_range,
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
    format_session_live_post,
    format_session_reminder_post,
    format_sprint_result_post,
    format_standings_and_title_reply,
    format_standings_post,
    format_starting_grid_post,
    format_weather_post,
    format_weekend_recap_post,
    is_quiet_hours_eat,
)
from bot.state import (
    DEFAULT_STATE_PATH,
    BotState,
    compute_calendar_hashes,
    is_newer_round,
    load_state,
    make_round_ref,
    save_state,
    should_run_weekly_keepalive,
)
from bot.telegram import (
    SendResult,
    edit_rich_message,
    pin_chat_message,
    send_document,
    send_message,
    send_rich_message,
    send_sticker,
    stickers_enabled,
)

MAX_FIA_POSTS_PER_RUN = 5
SCHEDULED_POST_MIN_HOUR_EAT = 9  # Scheduled daily/weekly posts go out at 09:00 EAT or later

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
    errors: list[str] = field(default_factory=list)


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
    """Return the active upcoming calendar (current season if races remain, else next season)."""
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


def _record_msg_id(state: BotState, msg_id: int | None) -> None:
    if msg_id is not None and msg_id not in state.sent_message_ids:
        state.sent_message_ids.append(int(msg_id))


def _send_telegram_posts(
    posts: list[TelegramPost],
    state: BotState,
    *,
    rich_sender: Callable[..., SendResult],
    plain_sender: Callable[..., SendResult],
    delay_between_posts: float = 0.0,
) -> tuple[bool, bool, list[str]]:
    """Send a list of TelegramPost objects respecting disable_notification."""
    logs: list[str] = []
    for idx, post in enumerate(posts):
        if idx > 0 and delay_between_posts > 0:
            time.sleep(delay_between_posts)
        if post.rich_html:
            res = rich_sender(post.rich_html, post.text, disable_notification=post.disable_notification)
        else:
            res = plain_sender(post.text, disable_notification=post.disable_notification)

        mode = "RICH" if res.used_rich else "FALLBACK"
        notif = "SILENT" if post.disable_notification else "LOUD"
        if res.ok:
            _record_msg_id(state, res.message_id)
            logs.append(f"{post.post_type} [{mode}/{notif}] (message_id={res.message_id})")
        elif res.delivery_uncertain:
            logger.warning("Delivery uncertain for %s: %s", post.post_type, res.error)
            logs.append(f"{post.post_type} [DELIVERY UNCERTAIN]")
        else:
            logger.error("Failed to send %s: %s", post.post_type, res.error)
            return False, True, logs
    return True, False, logs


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
    send_sticker_fn: Callable[..., SendResult],
) -> bool:
    """Edit pinned standings in place (or send+pin) + send ONE merged loud standings+title reply."""
    standings_post = apply_quiet_hours(_prefix_post(standings_post, message_prefix), now_utc)
    reply_post = apply_quiet_hours(_prefix_post(reply_post, message_prefix), now_utc)

    if dry_run:
        action = (
            f"EDIT pinned #{state.pinned_standings_message_id}"
            if state.pinned_standings_message_id
            else "SEND+PIN"
        )
        notif = "SILENT" if reply_post.disable_notification else "LOUD"
        report.posts_sent.append(f"[DRY-RUN] standings [{action}] ({len(standings_post.text)} chars)")
        report.planned_posts.append(standings_post)
        if enable_stickers and is_champion_decided:
            report.posts_sent.append(f"[DRY-RUN] sticker [TROPHY/{notif}]")
            report.planned_posts.append(
                TelegramPost(post_type="sticker_champion", text="🏆 [Animated Trophy Sticker]", disable_notification=reply_post.disable_notification)
            )
        report.posts_sent.append(f"[DRY-RUN] {reply_post.post_type} [{notif}] ({len(reply_post.text)} chars)")
        report.planned_posts.append(reply_post)
        return True

    pinned_id = state.pinned_standings_message_id
    state_changed = False

    if pinned_id is not None:
        edit_res = edit_rich_fn(pinned_id, standings_post.rich_html or standings_post.text, standings_post.text)
        if edit_res.ok:
            mode = "RICH" if edit_res.used_rich else "FALLBACK"
            report.posts_sent.append(f"standings [EDITED/{mode}] (message_id={pinned_id})")
        elif edit_res.delivery_uncertain:
            logger.warning("Delivery uncertain editing pinned standings #%s", pinned_id)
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
            state_changed = True
            pin_fn(pinned_id, disable_notification=True)
            mode = "RICH" if send_res.used_rich else "FALLBACK"
            report.posts_sent.append(f"standings [SENT+PINNED/{mode}] (message_id={pinned_id})")
        elif send_res.delivery_uncertain:
            report.posts_sent.append("standings [DELIVERY UNCERTAIN]")
            return state_changed
        else:
            report.errors.append(f"Failed sending standings: {send_res.error}")
            return state_changed

    if enable_stickers and is_champion_decided:
        st_res = send_sticker_fn(STICKER_TROPHY, disable_notification=reply_post.disable_notification)
        if st_res.ok:
            _record_msg_id(state, st_res.message_id)
            report.posts_sent.append(f"sticker_champion (message_id={st_res.message_id})")

    # Send ONE merged reply pointing to the pinned standings message
    reply_res = send_plain_fn(
        reply_post.text,
        reply_to_message_id=pinned_id,
        disable_notification=reply_post.disable_notification,
    )
    notif = "SILENT" if reply_post.disable_notification else "LOUD"
    if reply_res.ok:
        _record_msg_id(state, reply_res.message_id)
        report.posts_sent.append(
            f"standings_update_reply [{notif}] (message_id={reply_res.message_id}, reply_to={pinned_id})"
        )
    elif reply_res.delivery_uncertain:
        report.posts_sent.append("standings_update_reply [DELIVERY UNCERTAIN]")
    else:
        report.errors.append(f"Failed sending standings reply: {reply_res.error}")

    return state_changed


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
    # Injectable hooks for clean unit testing, simulation, and replay
    fetch_schedule_fn: Callable[[str | int], dict[str, Any]] = fetch_season_schedule,
    fetch_calendar_fn: Callable[[int], dict[str, Any]] = fetch_season_calendar,
    fetch_drivers_fn: Callable[[str | int], dict[str, str]] = fetch_season_drivers,
    fetch_race_fn: Callable[[], dict[str, Any]] = fetch_last_race_results,
    fetch_qualifying_fn: Callable[[], dict[str, Any]] = fetch_last_qualifying_results,
    fetch_sprint_qualifying_fn: Callable[[], dict[str, Any] | None] = fetch_last_sprint_qualifying_results,
    fetch_sprint_fn: Callable[[], dict[str, Any]] = fetch_last_sprint_results,
    fetch_driver_standings_fn: Callable[[], dict[str, Any]] = fetch_driver_standings,
    fetch_constructor_standings_fn: Callable[[], dict[str, Any]] = fetch_constructor_standings,
    fetch_history_fn: Callable[[str, int], dict[str, Any] | None] = fetch_circuit_last_year_history,
    fetch_weather_fn: Callable[[float, float, str, str], dict[str, Any]] = fetch_open_meteo_weather,
    fetch_fia_docs_fn: Callable[..., list[FIADocument]] = fetch_f1_documents,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] = download_pdf,
    send_rich_fn: Callable[..., SendResult] = send_rich_message,
    send_plain_fn: Callable[..., SendResult] = send_message,
    edit_rich_fn: Callable[..., SendResult] = edit_rich_message,
    pin_fn: Callable[..., SendResult] = pin_chat_message,
    send_doc_fn: Callable[..., SendResult] = send_document,
    send_sticker_fn: Callable[..., SendResult] = send_sticker,
    # Optional Phase 3c OpenF1 hook (called at end of poll if provided)
    openf1_hook_fn: Callable[[BotState, RunReport, datetime, dict[str, Any] | None, bool, str], bool] | None = None,
) -> RunReport:
    """Execute one polling pass (or baseline initialization if state.json is missing)."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_eat = now_utc.astimezone(EAT_TZ)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    use_stickers = stickers_enabled() if enable_stickers_override is None else enable_stickers_override
    report = RunReport(dry_run=dry_run)

    if initial_state_override is not None:
        existing_state: BotState | None = initial_state_override
    else:
        existing_state = None if force_baseline else load_state(state_path)
    is_baseline = force_baseline or existing_state is None
    report.is_baseline = is_baseline

    # Fetch data gracefully
    current_schedule = None
    next_season_calendar = None
    last_race_data = None
    last_quali_data = None
    last_sq_data = None
    last_sprint_data = None
    fia_docs: list[FIADocument] = []
    car_map: dict[str, str] = {}

    try:
        current_schedule = fetch_schedule_fn("current")
    except F1DataError as exc:
        logger.warning("Could not fetch current schedule: %s", exc)
        report.errors.append(str(exc))

    season_str = str(
        (current_schedule or {}).get("MRData", {}).get("RaceTable", {}).get("season") or ""
    )
    next_season = int(season_str) + 1 if season_str.isdigit() else now_utc.year + 1

    try:
        car_map = fetch_drivers_fn(season_str or "current")
    except F1DataError:
        car_map = {}

    try:
        next_season_calendar = fetch_calendar_fn(next_season)
    except F1DataError as exc:
        logger.warning("Could not fetch %s calendar: %s", next_season, exc)

    try:
        last_race_data = fetch_race_fn()
    except F1DataError as exc:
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

    try:
        fia_docs = fetch_fia_docs_fn(limit=None)
    except FIADocumentsError as exc:
        logger.warning("Could not fetch FIA documents: %s", exc)
        report.errors.append(str(exc))

    race_ref = _extract_race_ref(last_race_data)
    quali_ref = _extract_race_ref(last_quali_data)
    sq_ref = _extract_race_ref(last_sq_data)
    sprint_ref = _extract_race_ref(last_sprint_data)

    active_cal = _resolve_active_calendar(current_schedule, next_season_calendar, now_utc)
    cal_hash, cal_struct_hash = compute_calendar_hashes(active_cal) if active_cal else (None, None)

    # --- BASELINE MODE ---
    if is_baseline:
        seen_urls = list(dict.fromkeys(doc.pdf_url for doc in fia_docs))
        baseline_state = BotState(
            posted_fia_docs=seen_urls,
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

    def _emit_sticker(sticker_id: str, label: str, *, disable_notification: bool) -> None:
        if not use_stickers:
            return
        if dry_run:
            notif = "SILENT" if disable_notification else "LOUD"
            report.posts_sent.append(f"[DRY-RUN] {label} [{notif}]")
            report.planned_posts.append(
                TelegramPost(post_type=label, text=f"🏁 [{label}]", disable_notification=disable_notification)
            )
            return
        res = send_sticker_fn(sticker_id, disable_notification=disable_notification)
        if res.ok:
            _record_msg_id(state, res.message_id)
            report.posts_sent.append(f"{label} (message_id={res.message_id})")

    def _emit_posts(posts: list[TelegramPost], *, delay_between: float = 0.0) -> bool:
        """Send posts (applying prefix + quiet hours). Returns True if safe to mark posted."""
        if not posts:
            return False
        prepared = [apply_quiet_hours(_prefix_post(p, message_prefix), now_utc) for p in posts]
        if dry_run:
            for p in prepared:
                notif = "SILENT" if p.disable_notification else "LOUD"
                report.posts_sent.append(f"[DRY-RUN] {p.post_type} [{notif}] ({len(p.text)} chars)")
                report.planned_posts.append(p)
            return True
        ok_to_mark, had_err, logs = _send_telegram_posts(
            prepared,
            state,
            rich_sender=send_rich_fn,
            plain_sender=send_plain_fn,
            delay_between_posts=delay_between,
        )
        report.posts_sent.extend(logs)
        if had_err:
            report.errors.append(f"Failed to send {prepared[0].post_type}.")
        return ok_to_mark

    active_events = (active_cal or {}).get("events") or []
    active_season = str((active_cal or {}).get("season") or season_str or now_utc.year)
    gp_events = [ev for ev in active_events if ev.get("round") is not None]
    total_rounds = len(gp_events)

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

    # 1 & 2. SESSION REMINDERS (next 60 min), SESSION LIVE (0..15 min), STARTING GRID (next 120 min)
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

            if 0 < delta_min <= 60:
                rem_key = f"{active_season}-R{ev_round}-{sess_key}-reminder"
                if rem_key not in state.posted_reminders:
                    post = format_session_reminder_post(gp_name, sess_key, start_utc, int(round(delta_min)))
                    if _emit_posts([post]):
                        state.posted_reminders.append(rem_key)
                        state_changed = True

            elif -15 <= delta_min <= 0:
                live_key = f"{active_season}-R{ev_round}-{sess_key}-live"
                if live_key not in state.posted_live:
                    post = format_session_live_post(gp_name, sess_key)
                    if _emit_posts([post]):
                        state.posted_live.append(live_key)
                        state_changed = True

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

    # 3. RACE WEEK PREVIEW (Monday >= 09:00 EAT, or replay opening day >= 09:00 EAT)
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
            if _emit_posts([preview_post]):
                state.posted_previews.append(preview_key)
                state_changed = True

    # 5. MONDAY MERGED POST (>= 09:00 EAT): Weekend Recap + Next Race Countdown (or just Countdown)
    if now_eat.weekday() == 0 and now_eat.hour >= SCHEDULED_POST_MIN_HOUR_EAT and this_week_event is None:
        today_str = today_eat.strftime("%Y-%m-%d")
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
        if merged_monday and _emit_posts([merged_monday]):
            if recap_key_to_mark:
                state.posted_recaps.append(recap_key_to_mark)
            if countdown_post:
                state.last_countdown_date = today_str
            state_changed = True

    # 4. WEATHER (Thursday >= 09:00 EAT, never at night)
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

    # 7a. New Sprint Qualifying result -> 3 split rich posts (SQ1, SQ2, SQ3) + sticker before SQ3
    if is_newer_round(sq_ref, state.last_sprint_qualifying) and last_sq_data:
        sq_posts = format_qualifying_split_posts(last_sq_data, is_sprint_quali=True)
        if sq_posts:
            ok_all = True
            for idx, sp in enumerate(sq_posts):
                if idx > 0 and not dry_run and quali_split_delay > 0:
                    time.sleep(quali_split_delay)
                if sp.post_type.endswith("_sq3"):
                    _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_pole", disable_notification=False)
                if not _emit_posts([sp]):
                    ok_all = False
                    break
            if ok_all:
                state.last_sprint_qualifying = sq_ref
                state_changed = True

    # 7b. New Qualifying result -> 3 split rich posts (Q1, Q2, Q3) + sticker before Q3 Pole
    if is_newer_round(quali_ref, state.last_qualifying) and last_quali_data:
        q_posts = format_qualifying_split_posts(last_quali_data, is_sprint_quali=False)
        if q_posts:
            ok_all = True
            for idx, qp in enumerate(q_posts):
                if idx > 0 and not dry_run and quali_split_delay > 0:
                    time.sleep(quali_split_delay)
                if qp.post_type.endswith("_q3"):
                    _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_pole", disable_notification=False)
                if not _emit_posts([qp]):
                    ok_all = False
                    break
            if ok_all:
                state.last_qualifying = quali_ref
                state_changed = True

    # 6. Helper for Pinned Standings + ONE merged loud Standings+Title reply after Race or Sprint
    def _post_standings_and_title(gp_name: str, round_ref: dict[str, Any], after_sprint: bool) -> None:
        nonlocal state_changed
        try:
            d_standings = fetch_driver_standings_fn()
            c_standings = fetch_constructor_standings_fn()
        except F1DataError as exc:
            logger.warning("Could not fetch standings: %s", exc)
            report.errors.append(str(exc))
            return

        standings_posts = format_standings_post(d_standings, c_standings)
        if not standings_posts:
            return

        reply_post, is_decided = format_standings_and_title_reply(
            gp_name,
            d_standings,
            active_cal or {},
            current_round=int(round_ref["round"]),
            after_sprint=after_sprint,
        )
        changed = _update_pinned_standings_with_title(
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
            send_sticker_fn=send_sticker_fn,
        )
        tf_key = f"{round_ref['season']}-R{round_ref['round']}-{'sprint' if after_sprint else 'race'}"
        if tf_key not in state.posted_title_fights:
            state.posted_title_fights.append(tf_key)
            state_changed = True
        if changed:
            state_changed = True

    # New Sprint result -> sprint table (with Movers) + pinned standings & merged title reply
    if is_newer_round(sprint_ref, state.last_sprint) and last_sprint_data:
        sprint_posts = format_sprint_result_post(last_sprint_data)
        if sprint_posts and _emit_posts(sprint_posts):
            state.last_sprint = sprint_ref
            state_changed = True
            s_races = last_sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
            gp_name = f"{s_races[0].get('raceName', 'Grand Prix')} Sprint" if s_races else "Sprint"
            assert sprint_ref is not None
            _post_standings_and_title(gp_name, sprint_ref, after_sprint=True)

    # New Race result -> checkered flag sticker + race table (with Movers) + pinned standings & merged title reply
    if is_newer_round(race_ref, state.last_race) and last_race_data:
        race_posts = format_race_result_post(last_race_data)
        if race_posts:
            _emit_sticker(STICKER_CHECKERED_FLAG, "sticker_race_result", disable_notification=False)
            if _emit_posts(race_posts):
                state.last_race = race_ref
                state_changed = True
                r_races = last_race_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
                gp_name = str(r_races[0].get("raceName", "Grand Prix")) if r_races else "Grand Prix"
                assert race_ref is not None
                _post_standings_and_title(gp_name, race_ref, after_sprint=False)

    # Calendar hash changed -> next race post (+ calendar post ONLY when calendar structure hash changes)
    if cal_hash and cal_hash != state.calendar_hash and active_cal:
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

    # 1, 2, 3. New FIA documents -> PDF (threaded to summons if matching) + Rich reply (with plain fallback)
    seen_set = set(state.posted_fia_docs)
    unseen_docs = [doc for doc in reversed(fia_docs) if doc.pdf_url not in seen_set]
    fia_posted_count = 0
    step_cap = MAX_FIA_POSTS_PER_RUN
    if fia_max_remaining is not None:
        step_cap = min(step_cap, max(0, fia_max_remaining))

    for idx, doc in enumerate(unseen_docs):
        if not is_notable_fia_document(doc):
            report.fia_docs_skipped.append(doc.title)
            if not dry_run:
                state.posted_fia_docs.append(doc.pdf_url)
                seen_set.add(doc.pdf_url)
                state_changed = True
            continue

        if fia_posted_count >= step_cap:
            remaining_notable = sum(1 for d in unseen_docs[idx:] if is_notable_fia_document(d))
            report.fia_docs_deferred = remaining_notable
            break

        thread_reply_id = find_summons_thread_id(doc, state.fia_summons_threads)

        if dry_run:
            loud = is_loud_fia_document(doc) and not is_quiet_hours_eat(now_utc)
            notif = "LOUD" if loud else "SILENT"
            thread_note = f" [THREAD reply_to={thread_reply_id}]" if thread_reply_id else ""
            report.fia_docs_sent.append(f"[DRY-RUN] [{notif}] {doc.title} ({doc.grand_prix}){thread_note}")
            caption_preview = _apply_prefix_to_html(
                format_document_caption(doc, car_map=car_map), message_prefix
            )
            report.planned_posts.append(
                TelegramPost(
                    post_type="fia_document",
                    text=caption_preview + thread_note,
                    disable_notification=not loud,
                )
            )
            report.planned_posts.append(
                TelegramPost(
                    post_type="fia_summary_reply",
                    text=_apply_prefix_to_html(f"Rich summary reply for: {doc.title}", message_prefix),
                    disable_notification=not loud,
                )
            )
            fia_posted_count += 1
            continue

        try:
            pdf_bytes, filename = download_pdf_fn(doc.pdf_url)
        except FIADocumentsError as exc:
            logger.error("Failed downloading FIA PDF %s: %s", doc.title, exc)
            report.errors.append(str(exc))
            continue

        pdf_text = ""
        try:
            pdf_text = extract_pdf_text(pdf_bytes)
        except Exception:
            pdf_text = ""

        loud = is_loud_fia_document(doc, pdf_text=pdf_text) and not is_quiet_hours_eat(now_utc)
        caption = _apply_prefix_to_html(format_document_caption(doc, car_map=car_map), message_prefix)
        if len(caption) >= 1024:
            caption = caption[:1023] + "…"
        rich_reply, plain_reply = build_fia_reply(doc, pdf_bytes, car_map=car_map)
        rich_reply = _apply_prefix_to_html(rich_reply, message_prefix)
        plain_reply = _apply_prefix_to_html(plain_reply, message_prefix)

        doc_res = send_doc_fn(
            pdf_bytes,
            filename,
            caption,
            reply_to_message_id=thread_reply_id,
            disable_notification=not loud,
        )

        if doc_res.ok and doc_res.message_id is not None:
            _record_msg_id(state, doc_res.message_id)
            record_summons_thread(doc, doc_res.message_id, state.fia_summons_threads)

            reply_res = send_rich_fn(
                rich_reply,
                plain_reply,
                reply_to_message_id=doc_res.message_id,
                disable_notification=not loud,
            )
            notif_lbl = "LOUD" if loud else "SILENT"
            thread_tag = f", threaded_to={thread_reply_id}" if thread_reply_id else ""
            if reply_res.ok:
                _record_msg_id(state, reply_res.message_id)
                rmode = "RICH" if reply_res.used_rich else "FALLBACK"
                report.fia_docs_sent.append(
                    f"{doc.title} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, reply_msg={reply_res.message_id}/{rmode})"
                )
            elif reply_res.delivery_uncertain:
                report.fia_docs_sent.append(
                    f"{doc.title} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, reply=DELIVERY UNCERTAIN)"
                )
            else:
                report.fia_docs_sent.append(
                    f"{doc.title} [{notif_lbl}] (doc_msg={doc_res.message_id}{thread_tag}, reply=ERROR)"
                )
            state.posted_fia_docs.append(doc.pdf_url)
            seen_set.add(doc.pdf_url)
            state_changed = True
            fia_posted_count += 1
        elif doc_res.delivery_uncertain:
            report.fia_docs_sent.append(f"{doc.title} [DELIVERY UNCERTAIN]")
            state.posted_fia_docs.append(doc.pdf_url)
            seen_set.add(doc.pdf_url)
            state_changed = True
            fia_posted_count += 1
        else:
            logger.error("Failed sending FIA doc %s: %s", doc.title, doc_res.error)
            report.errors.append(f"FIA doc '{doc.title}' failed: {doc_res.error}")

    # Phase 3c OpenF1 hook (practice results, race control session recaps, tyre strategy & pit stops)
    if openf1_hook_fn is not None:
        if openf1_hook_fn(state, report, now_utc, active_cal, dry_run, message_prefix):
            state_changed = True

    # Persist state ONLY when something changed OR on Monday weekly keepalive
    if not dry_run:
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

    return report
