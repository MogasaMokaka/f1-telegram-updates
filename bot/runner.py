"""Polling and baseline automation engine for F1 Telegram updates."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Callable

from bot.f1_data import (
    F1DataError,
    fetch_constructor_standings,
    fetch_driver_standings,
    fetch_last_qualifying_results,
    fetch_last_race_results,
    fetch_last_sprint_results,
    fetch_season_calendar,
    fetch_season_schedule,
    normalize_jolpica_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    download_pdf,
    fetch_f1_documents,
    format_document_caption,
    is_notable_fia_document,
    summarize_fia_pdf,
)
from bot.formatter import (
    TelegramPost,
    format_calendar_post,
    format_next_race_post,
    format_qualifying_result_post,
    format_race_result_post,
    format_sprint_result_post,
    format_standings_post,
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
from bot.telegram import SendResult, send_document, send_message, send_rich_message

MAX_FIA_POSTS_PER_RUN = 5

logger = logging.getLogger(__name__)


@dataclass
class RunReport:
    """Summary of actions taken (or planned in dry-run) during a polling pass."""

    is_baseline: bool = False
    dry_run: bool = False
    posts_sent: list[str] = field(default_factory=list)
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


def _send_telegram_posts(
    posts: list[TelegramPost],
    *,
    rich_sender: Callable[[str, str], SendResult],
    plain_sender: Callable[[str], SendResult],
) -> tuple[bool, bool, list[str]]:
    """Send a list of TelegramPost objects.

    Returns (should_mark_posted, had_hard_error, log_entries).
    On timeout (delivery_uncertain), marks posted to prevent duplicates.
    """
    logs: list[str] = []
    any_hard_error = False
    for post in posts:
        if post.rich_html:
            res = rich_sender(post.rich_html, post.text)
        else:
            res = plain_sender(post.text)

        mode = "RICH" if res.used_rich else "FALLBACK"
        if res.ok:
            logs.append(f"{post.post_type} [{mode}] (message_id={res.message_id})")
        elif res.delivery_uncertain:
            logger.warning("Delivery uncertain for %s: %s", post.post_type, res.error)
            logs.append(f"{post.post_type} [DELIVERY UNCERTAIN]")
        else:
            logger.error("Failed to send %s: %s", post.post_type, res.error)
            any_hard_error = True
            return False, True, logs
    return True, any_hard_error, logs


def run_poll(
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    force_baseline: bool = False,
    dry_run: bool = False,
    now: datetime | None = None,
    # Injectable hooks for clean unit testing
    fetch_schedule_fn: Callable[[str | int], dict[str, Any]] = fetch_season_schedule,
    fetch_calendar_fn: Callable[[int], dict[str, Any]] = fetch_season_calendar,
    fetch_race_fn: Callable[[], dict[str, Any]] = fetch_last_race_results,
    fetch_qualifying_fn: Callable[[], dict[str, Any]] = fetch_last_qualifying_results,
    fetch_sprint_fn: Callable[[], dict[str, Any]] = fetch_last_sprint_results,
    fetch_driver_standings_fn: Callable[[], dict[str, Any]] = fetch_driver_standings,
    fetch_constructor_standings_fn: Callable[[], dict[str, Any]] = fetch_constructor_standings,
    fetch_fia_docs_fn: Callable[..., list[FIADocument]] = fetch_f1_documents,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] = download_pdf,
    send_rich_fn: Callable[[str, str], SendResult] = send_rich_message,
    send_plain_fn: Callable[..., SendResult] = send_message,
    send_doc_fn: Callable[[bytes, str, str], SendResult] = send_document,
) -> RunReport:
    """Execute one polling pass (or baseline initialization if state.json is missing)."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    report = RunReport(dry_run=dry_run)

    existing_state = None if force_baseline else load_state(state_path)
    is_baseline = force_baseline or existing_state is None
    report.is_baseline = is_baseline

    # Fetch live data (gracefully handling optional/unavailable endpoints)
    current_schedule = None
    next_season_calendar = None
    last_race_data = None
    last_quali_data = None
    last_sprint_data = None
    fia_docs: list[FIADocument] = []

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
            last_sprint=sprint_ref,
            calendar_hash=cal_hash,
            calendar_structure_hash=cal_struct_hash,
            last_weekly_post_date=None,
            last_run=now_iso,
        )
        print("=== BASELINE RECORDED (posted NOTHING) ===")
        print(f"  last_race:       {baseline_state.last_race}")
        print(f"  last_qualifying: {baseline_state.last_qualifying}")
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

    # 2a) New race result -> race result post, then standings post
    if is_newer_round(race_ref, state.last_race) and last_race_data:
        race_posts = format_race_result_post(last_race_data)
        standings_posts: list[TelegramPost] = []
        try:
            d_standings = fetch_driver_standings_fn()
            c_standings = fetch_constructor_standings_fn()
            standings_posts = format_standings_post(d_standings, c_standings)
        except F1DataError as exc:
            logger.warning("Could not fetch standings after new race: %s", exc)
            report.errors.append(str(exc))

        combined_posts = [*race_posts, *standings_posts]
        if dry_run:
            for p in combined_posts:
                report.posts_sent.append(f"[DRY-RUN] {p.post_type} ({len(p.text)} chars)")
        else:
            ok_to_mark, had_err, logs = _send_telegram_posts(
                combined_posts, rich_sender=send_rich_fn, plain_sender=send_plain_fn
            )
            report.posts_sent.extend(logs)
            if ok_to_mark:
                state.last_race = race_ref
                state_changed = True
            if had_err:
                report.errors.append("Failed to send new race/standings post.")

    # 2b) New qualifying result -> qualifying table post
    if is_newer_round(quali_ref, state.last_qualifying) and last_quali_data:
        quali_posts = format_qualifying_result_post(last_quali_data)
        if quali_posts:
            if dry_run:
                for p in quali_posts:
                    report.posts_sent.append(f"[DRY-RUN] {p.post_type} ({len(p.text)} chars)")
            else:
                ok_to_mark, had_err, logs = _send_telegram_posts(
                    quali_posts, rich_sender=send_rich_fn, plain_sender=send_plain_fn
                )
                report.posts_sent.extend(logs)
                if ok_to_mark:
                    state.last_qualifying = quali_ref
                    state_changed = True
                if had_err:
                    report.errors.append("Failed to send qualifying post.")

    # 2b) New sprint result -> sprint table post
    if is_newer_round(sprint_ref, state.last_sprint) and last_sprint_data:
        sprint_posts = format_sprint_result_post(last_sprint_data)
        if sprint_posts:
            if dry_run:
                for p in sprint_posts:
                    report.posts_sent.append(f"[DRY-RUN] {p.post_type} ({len(p.text)} chars)")
            else:
                ok_to_mark, had_err, logs = _send_telegram_posts(
                    sprint_posts, rich_sender=send_rich_fn, plain_sender=send_plain_fn
                )
                report.posts_sent.extend(logs)
                if ok_to_mark:
                    state.last_sprint = sprint_ref
                    state_changed = True
                if had_err:
                    report.errors.append("Failed to send sprint post.")

    # 2c) Calendar hash changed -> next race post (+ calendar post if rounds added/removed/moved)
    if cal_hash and cal_hash != state.calendar_hash and active_cal:
        cal_posts: list[TelegramPost] = []
        cal_posts.extend(
            format_next_race_post(current_schedule or active_cal, next_season_calendar, now=now_utc)
        )
        if cal_struct_hash != state.calendar_structure_hash:
            cal_posts.extend(format_calendar_post(active_cal))

        if dry_run:
            for p in cal_posts:
                report.posts_sent.append(f"[DRY-RUN] {p.post_type} ({len(p.text)} chars)")
        else:
            ok_to_mark, had_err, logs = _send_telegram_posts(
                cal_posts, rich_sender=send_rich_fn, plain_sender=send_plain_fn
            )
            report.posts_sent.extend(logs)
            if ok_to_mark:
                state.calendar_hash = cal_hash
                state.calendar_structure_hash = cal_struct_hash
                state_changed = True
            if had_err:
                report.errors.append("Failed to send calendar update post.")

    # 2d) New FIA documents -> PDF + summary reply (filtered, max 5 per run)
    seen_set = set(state.posted_fia_docs)
    unseen_docs = [doc for doc in reversed(fia_docs) if doc.pdf_url not in seen_set]
    fia_posted_count = 0

    for idx, doc in enumerate(unseen_docs):
        if not is_notable_fia_document(doc):
            report.fia_docs_skipped.append(doc.title)
            if not dry_run:
                state.posted_fia_docs.append(doc.pdf_url)
                seen_set.add(doc.pdf_url)
                state_changed = True
            continue

        if fia_posted_count >= MAX_FIA_POSTS_PER_RUN:
            # Leave remaining notable docs unmarked so the next run picks them up
            remaining_notable = sum(1 for d in unseen_docs[idx:] if is_notable_fia_document(d))
            report.fia_docs_deferred = remaining_notable
            break

        if dry_run:
            report.fia_docs_sent.append(f"[DRY-RUN] {doc.title} ({doc.grand_prix})")
            fia_posted_count += 1
            continue

        try:
            pdf_bytes, filename = download_pdf_fn(doc.pdf_url)
        except FIADocumentsError as exc:
            logger.error("Failed downloading FIA PDF %s: %s", doc.title, exc)
            report.errors.append(str(exc))
            continue

        caption = format_document_caption(doc)
        summary = summarize_fia_pdf(doc, pdf_bytes)
        doc_res = send_doc_fn(pdf_bytes, filename, caption)

        if doc_res.ok:
            reply_res = send_plain_fn(summary, reply_to_message_id=doc_res.message_id)
            if reply_res.ok:
                report.fia_docs_sent.append(
                    f"{doc.title} (doc_msg={doc_res.message_id}, reply_msg={reply_res.message_id})"
                )
            elif reply_res.delivery_uncertain:
                logger.warning("Delivery uncertain for FIA summary reply to %s", doc_res.message_id)
                report.fia_docs_sent.append(
                    f"{doc.title} (doc_msg={doc_res.message_id}, reply=DELIVERY UNCERTAIN)"
                )
            else:
                logger.error("FIA summary reply failed for %s: %s", doc.title, reply_res.error)
                report.fia_docs_sent.append(
                    f"{doc.title} (doc_msg={doc_res.message_id}, reply=ERROR)"
                )
            state.posted_fia_docs.append(doc.pdf_url)
            seen_set.add(doc.pdf_url)
            state_changed = True
            fia_posted_count += 1
        elif doc_res.delivery_uncertain:
            logger.warning("Delivery uncertain for FIA doc %s: %s", doc.title, doc_res.error)
            report.fia_docs_sent.append(f"{doc.title} [DELIVERY UNCERTAIN]")
            state.posted_fia_docs.append(doc.pdf_url)
            seen_set.add(doc.pdf_url)
            state_changed = True
            fia_posted_count += 1
        else:
            logger.error("Failed sending FIA doc %s: %s", doc.title, doc_res.error)
            report.errors.append(f"FIA doc '{doc.title}' failed: {doc_res.error}")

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
