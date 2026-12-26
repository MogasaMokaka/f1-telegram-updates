"""Helper functions and report types extracted from bot.runner."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from bot.f1_data import normalize_jolpica_schedule
from bot.formatter import (
    STICKER_TROPHY,
    TelegramPost,
    apply_quiet_hours,
    format_bot_status_alert,
)
from bot.state import (
    DEFAULT_STATE_PATH,
    BotState,
    RoundRef,
    load_state,
    make_round_ref,
    record_source_health,
    save_state,
)
from bot.telegram import (
    SendResult,
    send_message,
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
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    err_key = f"{error_type}:{step}"

    state = load_state(state_path) or BotState()
    if not force:
        last_iso = state.error_alert_timestamps.get(err_key)
        if last_iso:
            try:
                last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00")).astimezone(UTC)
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


def _extract_race_ref(data: dict[str, Any] | None) -> RoundRef | None:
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


def _calendar_has_upcoming_event(cal: dict[str, Any] | None, now_utc: datetime) -> bool:
    if not cal:
        return False
    today_ymd = now_utc.strftime("%Y-%m-%d")
    for ev in cal.get("events", []):
        end_str = ev.get("end_date") or ev.get("start_date") or ""
        if end_str >= today_ymd:
            return True
    return False


def _calendar_season_int(cal: dict[str, Any] | None) -> int:
    if not cal:
        return 0
    s = str(cal.get("season") or "")
    return int(s) if s.isdigit() else 0


def resolve_active_calendar_with_source(
    current_schedule_raw: dict[str, Any] | None,
    next_season_calendar: dict[str, Any] | None,
    now_utc: datetime,
    *,
    cached_active_calendar: dict[str, Any] | None = None,
    cached_season_calendars: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Resolve the active calendar without ever falling back to an older finished season.

    Returns (calendar, is_fresh) where is_fresh is True only when the returned calendar
    came from a fresh fetch in this run (not a cache fallback).
    """
    current_cal: dict[str, Any] | None = (
        normalize_jolpica_schedule(current_schedule_raw) if current_schedule_raw else None
    )
    if current_cal and _calendar_has_upcoming_event(current_cal, now_utc):
        return current_cal, True

    if next_season_calendar and next_season_calendar.get("events"):
        return next_season_calendar, True

    # Current season is finished and fresh next-season fetch failed or was empty.
    # Reuse cached calendar for a newer season; NEVER fall back to the finished older season.
    cur_season_int = _calendar_season_int(current_cal)
    per_season = cached_season_calendars or {}
    next_key = str(cur_season_int + 1) if cur_season_int else str(now_utc.year + 1)
    cached_next = per_season.get(next_key)
    if cached_next and cached_next.get("events"):
        return cached_next, False

    if (
        cached_active_calendar
        and cached_active_calendar.get("events")
        and _calendar_season_int(cached_active_calendar) > cur_season_int
    ):
        return cached_active_calendar, False

    # Check any cached season newer than the finished current season
    newer_candidates = [
        cal
        for cal in per_season.values()
        if isinstance(cal, dict)
        and cal.get("events")
        and _calendar_season_int(cal) > cur_season_int
    ]
    if newer_candidates:
        newer_candidates.sort(key=_calendar_season_int, reverse=True)
        return newer_candidates[0], False

    if current_cal and current_cal.get("events"):
        return current_cal, True
    if cached_active_calendar and cached_active_calendar.get("events"):
        return cached_active_calendar, False
    return None, False


def _resolve_active_calendar(
    current_schedule_raw: dict[str, Any] | None,
    next_season_calendar: dict[str, Any] | None,
    now_utc: datetime,
    *,
    cached_active_calendar: dict[str, Any] | None = None,
    cached_season_calendars: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    cal, _ = resolve_active_calendar_with_source(
        current_schedule_raw,
        next_season_calendar,
        now_utc,
        cached_active_calendar=cached_active_calendar,
        cached_season_calendars=cached_season_calendars,
    )
    return cal


def _apply_prefix_to_html(html_text: str, prefix: str) -> str:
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
        text=_apply_prefix_to_html(post.text, prefix),
        rich_html=_apply_prefix_to_html(post.rich_html, prefix) if post.rich_html else None,
        disable_notification=post.disable_notification,
    )


def _record_msg_ids(state: BotState, res: SendResult) -> None:
    ids = (
        list(res.message_ids)
        if res.message_ids
        else ([res.message_id] if res.message_id is not None else [])
    )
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


def notify_rich_fallback(
    post_type: str,
    reason: str | None,
    state: BotState,
    now_iso: str,
    *,
    send_plain_fn: Callable[..., SendResult],
) -> None:
    """Log rich-message fallback and send a silent status alert (max 1/hr per post type)."""
    logger.warning("Rich message fallback used for %s: %s", post_type, reason or "unknown error")
    err_key = f"rich_fallback:{post_type}"
    try:
        now_dt = datetime.fromisoformat(now_iso.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        now_dt = datetime.now(UTC)

    last_iso = state.error_alert_timestamps.get(err_key)
    if last_iso:
        try:
            last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00")).astimezone(UTC)
            if (now_dt - last_dt).total_seconds() < 3600:
                return
        except ValueError:
            pass

    run_url = _github_run_url()
    text = f"🛠 <b>Bot status:</b> rich message fallback used for <code>{post_type}</code>"
    if run_url:
        text += f"\n🔗 {run_url}"
    alert_res = send_plain_fn(text, disable_notification=True)
    if alert_res.ok or alert_res.delivery_uncertain:
        state.error_alert_timestamps[err_key] = now_iso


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
            if post.rich_html and not res.used_rich and res.fallback_reason:
                notify_rich_fallback(
                    post.post_type,
                    res.fallback_reason,
                    state,
                    now_iso,
                    send_plain_fn=plain_sender,
                )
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
            if state.pinned_standings_message_id is None
            and state.previous_season_pinned_standings_id is not None
            else ""
        )
        action = (
            f"EDIT pinned #{state.pinned_standings_message_id}"
            if state.pinned_standings_message_id
            else f"SEND+PIN{unpin_note}"
        )
        notif = "SILENT" if reply_post.disable_notification else "LOUD"
        report.posts_sent.append(
            f"[DRY-RUN] standings [{action}] ({len(standings_post.text)} chars)"
        )
        report.planned_posts.append(standings_post)
        if enable_stickers and is_champion_decided:
            report.posts_sent.append("[DRY-RUN] sticker_champion [SILENT]")
            report.planned_posts.append(
                TelegramPost(
                    post_type="sticker_champion",
                    text="🏆 [Animated Trophy Sticker]",
                    disable_notification=True,
                )
            )
        report.posts_sent.append(
            f"[DRY-RUN] {reply_post.post_type} [{notif}] ({len(reply_post.text)} chars)"
        )
        report.planned_posts.append(reply_post)
        return True, None

    pinned_id = state.pinned_standings_message_id
    state_changed = False

    if pinned_id is not None:
        edit_res = edit_rich_fn(
            pinned_id, standings_post.rich_html or standings_post.text, standings_post.text
        )
        if edit_res.ok:
            record_source_health(state, "telegram", True, now_iso)
            mode = "RICH" if edit_res.used_rich else "FALLBACK"
            report.posts_sent.append(f"standings [EDITED/{mode}] (message_id={pinned_id})")
            if standings_post.rich_html and not edit_res.used_rich and edit_res.fallback_reason:
                notify_rich_fallback(
                    "standings",
                    edit_res.fallback_reason,
                    state,
                    now_iso,
                    send_plain_fn=send_plain_fn,
                )
        elif edit_res.delivery_uncertain:
            report.posts_sent.append(
                f"standings [EDIT DELIVERY UNCERTAIN] (message_id={pinned_id})"
            )
        else:
            logger.warning(
                "Editing pinned standings #%s failed (%s); sending a new one.",
                pinned_id,
                edit_res.error,
            )
            pinned_id = None

    if pinned_id is None:
        send_res = (
            send_rich_fn(
                standings_post.rich_html,
                standings_post.text,
                disable_notification=standings_post.disable_notification,
            )
            if standings_post.rich_html
            else send_plain_fn(
                standings_post.text, disable_notification=standings_post.disable_notification
            )
        )
        if send_res.ok and send_res.message_id is not None:
            pinned_id = send_res.message_id
            state.pinned_standings_message_id = pinned_id
            _record_msg_id(state, pinned_id)
            _bump_health_post(state, silent=standings_post.disable_notification)
            state_changed = True
            pin_fn(pinned_id, disable_notification=True)
            # Season rollover: unpin previous season's standings once new Round 1 is pinned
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
            f"standings_update_reply [{notif}] "
            f"(message_id={reply_res.message_id}, reply_to={pinned_id})"
        )
    elif reply_res.delivery_uncertain:
        report.posts_sent.append("standings_update_reply [DELIVERY UNCERTAIN]")
    else:
        report.errors.append(f"Failed sending standings reply: {reply_res.error}")

    return state_changed, reply_msg_id
