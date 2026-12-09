"""OpenF1 post-session polling hook for Practice Results, Session Recaps, and Tyre Strategy."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any, Callable

from bot.formatter import (
    SESSION_FULL_LABELS,
    TelegramPost,
    _parse_iso_utc,
    apply_quiet_hours,
    format_practice_results_post,
    format_session_recap_post,
    format_strategy_and_pit_post,
)
from bot.openf1 import (
    OpenF1Error,
    compute_practice_classification,
    extract_notable_race_control_events,
    fetch_drivers,
    fetch_laps,
    fetch_pit_stops,
    fetch_race_control,
    fetch_sessions,
    fetch_stints,
    match_openf1_session,
    summarize_stints_and_pits,
)
from bot.runner import RunReport, _prefix_post, _record_msg_id
from bot.state import BotState
from bot.telegram import SendResult, send_message, send_rich_message

logger = logging.getLogger(__name__)

# Typical session durations (minutes) before polling OpenF1 for finished data
SESSION_DURATION_MIN: dict[str, int] = {
    "fp1": 65,
    "fp2": 65,
    "fp3": 65,
    "sprintQualifying": 55,
    "sprint": 50,
    "qualifying": 70,
    "gp": 120,
}

# Give up polling OpenF1 for a session after 6 hours
OPENF1_GIVE_UP_HOURS = 6


def make_openf1_hook(
    *,
    send_rich_fn: Callable[..., SendResult] = send_rich_message,
    send_plain_fn: Callable[..., SendResult] = send_message,
    sessions_cache: list[dict[str, Any]] | None = None,
    session_data_cache: dict[int, dict[str, Any]] | None = None,
    finishing_order_by_round: dict[int, list[int]] | None = None,
) -> Callable[[BotState, RunReport, datetime, dict[str, Any] | None, bool, str], bool]:
    """Build an OpenF1 hook compatible with run_poll(..., openf1_hook_fn=...)."""
    cached_sessions: dict[int, list[dict[str, Any]]] = {}

    def _get_sessions(year: int) -> list[dict[str, Any]]:
        if sessions_cache is not None:
            return sessions_cache
        if year not in cached_sessions:
            cached_sessions[year] = fetch_sessions(year)
        return cached_sessions[year]

    def _get_session_bundle(session_key: int, need_laps: bool, need_strategy: bool) -> dict[str, Any]:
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

    def _emit_silent(
        post: TelegramPost,
        state: BotState,
        report: RunReport,
        now_utc: datetime,
        dry_run: bool,
        prefix: str,
    ) -> bool:
        prepared = apply_quiet_hours(_prefix_post(post, prefix), now_utc)
        if dry_run:
            report.posts_sent.append(f"[DRY-RUN] {prepared.post_type} [SILENT] ({len(prepared.text)} chars)")
            report.planned_posts.append(prepared)
            return True
        if prepared.rich_html:
            res = send_rich_fn(prepared.rich_html, prepared.text, disable_notification=True)
        else:
            res = send_plain_fn(prepared.text, disable_notification=True)
        mode = "RICH" if res.used_rich else "FALLBACK"
        if res.ok:
            _record_msg_id(state, res.message_id)
            report.posts_sent.append(f"{prepared.post_type} [{mode}/SILENT] (message_id={res.message_id})")
            return True
        if res.delivery_uncertain:
            report.posts_sent.append(f"{prepared.post_type} [DELIVERY UNCERTAIN]")
            return True
        report.errors.append(f"Failed sending {prepared.post_type}: {res.error}")
        return False

    def hook(
        state: BotState,
        report: RunReport,
        now_utc: datetime,
        active_cal: dict[str, Any] | None,
        dry_run: bool,
        message_prefix: str,
    ) -> bool:
        if not active_cal:
            return False
        season_str = str(active_cal.get("season") or now_utc.year)
        if not season_str.isdigit():
            return False
        year = int(season_str)
        changed = False

        for ev in active_cal.get("events", []):
            if ev.get("tbc"):
                continue
            ev_round = int(ev.get("round") or 0)
            gp_name = str(ev.get("name") or "Grand Prix")

            for sess_key, iso_val in (ev.get("sessions") or {}).items():
                start_utc, has_time = _parse_iso_utc(iso_val)
                if not start_utc or not has_time:
                    continue
                dur_min = SESSION_DURATION_MIN.get(sess_key, 65)
                ready_after = start_utc + timedelta(minutes=dur_min)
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

                try:
                    sessions = _get_sessions(year)
                    matched = match_openf1_session(sessions, start_utc, sess_key)
                    if not matched or not matched.get("session_key"):
                        continue
                    s_key = int(matched["session_key"])
                    bundle = _get_session_bundle(s_key, need_practice, need_strategy)
                except OpenF1Error as exc:
                    logger.warning("OpenF1 unavailable for %s %s: %s", gp_name, sess_key, exc)
                    continue

                sess_label = SESSION_FULL_LABELS.get(sess_key, sess_key)

                # 9. Practice results (FP1/FP2/FP3)
                if need_practice:
                    rows = compute_practice_classification(bundle.get("drivers", []), bundle.get("laps", []))
                    prac_post = format_practice_results_post(gp_name, sess_label, rows)
                    if prac_post and _emit_silent(prac_post, state, report, now_utc, dry_run, message_prefix):
                        state.posted_practices.append(prac_key)
                        changed = True

                # 10. Session Recap from /race_control (skip if nothing notable happened)
                if need_recap:
                    notable = extract_notable_race_control_events(bundle.get("race_control", []))
                    if notable:
                        rc_post = format_session_recap_post(gp_name, sess_label, notable)
                        if rc_post and _emit_silent(rc_post, state, report, now_utc, dry_run, message_prefix):
                            state.posted_session_recaps.append(recap_key)
                            changed = True
                    else:
                        # Nothing notable happened -> mark checked so we don't re-poll
                        state.posted_session_recaps.append(recap_key)
                        if not dry_run:
                            changed = True

                # 11. Race/Sprint tyre strategy + fastest pit stop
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
                    if strat_post and _emit_silent(strat_post, state, report, now_utc, dry_run, message_prefix):
                        state.posted_strategies.append(strat_key)
                        changed = True

        return changed

    return hook
