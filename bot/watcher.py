"""Session watcher loop for GitHub Actions (--run --watch)."""

from __future__ import annotations

import logging
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bot.f1_data import (
    F1DataError,
    estimate_current_lap,
    fetch_season_schedule,
    normalize_jolpica_schedule,
)
from bot.formatter import (
    _parse_iso_utc,
    format_session_finished_post,
    format_session_live_post,
    format_session_reminder_post,
)
from bot.openf1_hook import SESSION_DURATION_MIN, make_openf1_hook
from bot.runner import run_poll
from bot.state import DEFAULT_STATE_PATH
from bot.telegram import (
    edit_message_text,
    pin_and_try_delete_service_message,
    send_message,
    unpin_chat_message,
)

logger = logging.getLogger(__name__)

WATCH_LEAD_MINUTES = 70
WATCH_TRAIL_MINUTES = 90
WATCH_POLL_INTERVAL_SECONDS = 60
WATCH_MAX_RUNTIME_SECONDS = int(5.5 * 3600)  # Stay safely inside GitHub Actions 6h job limit


def find_active_watch_window_end(now_utc: datetime) -> datetime | None:
    """Return session_end + 90m UTC if a session starts within 10m or is active/post-session."""
    try:
        schedule = fetch_season_schedule("current")
    except F1DataError:
        return None
    cal = normalize_jolpica_schedule(schedule)
    latest_end: datetime | None = None
    for ev in cal.get("events", []):
        if ev.get("tbc"):
            continue
        for sess_key, iso_val in (ev.get("sessions") or {}).items():
            start_utc, has_time = _parse_iso_utc(iso_val)
            if not start_utc or not has_time:
                continue
            dur_min = SESSION_DURATION_MIN.get(sess_key, 65)
            window_start = start_utc - timedelta(minutes=WATCH_LEAD_MINUTES)
            window_end = start_utc + timedelta(minutes=dur_min + WATCH_TRAIL_MINUTES)
            if window_start <= now_utc <= window_end and (
                latest_end is None or window_end > latest_end
            ):
                latest_end = window_end
    return latest_end


def commit_and_push_state(state_path: Path = DEFAULT_STATE_PATH) -> None:
    """Commit and push state.json (+ site/data) immediately after a post batch."""
    repo_dir = str(state_path.parent)
    site_data_dir = state_path.parent / "site" / "data"
    paths_to_check = [state_path.name]
    if site_data_dir.exists():
        paths_to_check.append("site/data")
    try:
        diff = subprocess.run(
            ["git", "-C", repo_dir, "diff", "--quiet", "--", *paths_to_check],
            check=False,
        )
        untracked = subprocess.run(
            ["git", "-C", repo_dir, "ls-files", "--others", "--exclude-standard", *paths_to_check],
            capture_output=True,
            text=True,
            check=False,
        )
        if diff.returncode == 0 and not untracked.stdout.strip():
            return
        subprocess.run(["git", "-C", repo_dir, "add", *paths_to_check], check=True)
        subprocess.run(
            ["git", "-C", repo_dir, "commit", "-m", "Update state [skip ci]"],
            check=True,
        )
        subprocess.run(["git", "-C", repo_dir, "pull", "--rebase"], check=True)
        subprocess.run(["git", "-C", repo_dir, "push"], check=True)
        logger.info("Committed and pushed state.json and site/data after post batch.")
    except subprocess.SubprocessError as exc:
        logger.warning("Could not commit/push state.json during watcher loop: %s", exc)


def run_with_watcher(
    *,
    state_path: Path = DEFAULT_STATE_PATH,
    dry_run: bool = False,
    auto_git_push: bool = False,
) -> int:
    """Run one normal poll; if a session starts within 10 min, loop until end + 90 min."""
    started_mono = time.monotonic()
    openf1_hook = make_openf1_hook()

    # Initial pass
    report = run_poll(state_path=state_path, dry_run=dry_run, openf1_hook_fn=openf1_hook)
    if auto_git_push and not dry_run and report.state_written:
        commit_and_push_state(state_path)

    now_utc = datetime.now(UTC)
    watch_until = find_active_watch_window_end(now_utc)
    if watch_until is None or dry_run:
        return 0

    logger.info("Session watcher active until %s UTC.", watch_until.strftime("%Y-%m-%d %H:%M"))
    iteration = 0
    while datetime.now(UTC) < watch_until:
        if (time.monotonic() - started_mono) >= WATCH_MAX_RUNTIME_SECONDS:
            logger.info("Reached 5.5h watcher safety limit; exiting cleanly.")
            break
        time.sleep(WATCH_POLL_INTERVAL_SECONDS)
        iteration += 1
        # Check FIA every 2 minutes (even iterations) to stay polite on fia.com
        if iteration % 2 == 0:
            rep = run_poll(
                state_path=state_path,
                dry_run=False,
                max_runtime_seconds=None,
                openf1_hook_fn=openf1_hook,
            )
        else:
            rep = run_poll(
                state_path=state_path,
                dry_run=False,
                max_runtime_seconds=None,
                openf1_hook_fn=openf1_hook,
                fetch_fia_docs_fn=lambda **_: [],
            )
        if auto_git_push and rep.state_written:
            commit_and_push_state(state_path)

    return 0


def run_countdown_demo(
    *,
    lead_minutes: int = 5,
    duration_minutes: int = 5,
    total_laps: int = 10,
    avg_lap_seconds: float = 30.0,
    tick_seconds: int = 60,
) -> tuple[int | None, int, bool]:
    """Run a live countdown demo in the channel prefixed '🔁 DEMO · '.

    Fake 10-lap race (30s/lap) starting in 5m and lasting 5m: pins, ticks countdown,
    shows estimated laps while LIVE, edits to finished, and unpins.
    Returns (message_id, edit_count, pin_service_deleted).
    """
    prefix = "🔁 DEMO · "
    session_name = "Demo Race"
    now_utc = datetime.now(UTC)
    start_utc = now_utc + timedelta(minutes=lead_minutes)

    first_text = (
        prefix + format_session_reminder_post("", session_name, start_utc, lead_minutes).text
    )
    res = send_message(first_text, disable_notification=True)
    if not res.ok or res.message_id is None:
        raise RuntimeError(f"Failed sending demo countdown message: {res.error}")

    msg_id = res.message_id
    pin_res, service_deleted = pin_and_try_delete_service_message(msg_id, disable_notification=True)
    print(
        f"[T-{lead_minutes}m] SENT message_id={msg_id} | pinned={pin_res.ok} | "
        f"pin_service_msg_deleted={service_deleted}"
    )
    print(f"  {first_text}")

    last_text = first_text
    edits = 0

    # Countdown ticks: lead-1 down to 1
    for mins_left in range(lead_minutes - 1, 0, -1):
        time.sleep(tick_seconds)
        new_text = (
            prefix + format_session_reminder_post("", session_name, start_utc, mins_left).text
        )
        if new_text != last_text:
            er = edit_message_text(msg_id, new_text)
            if er.ok:
                edits += 1
                last_text = new_text
                print(f"[T-{mins_left}m] EDITED #{edits}: {new_text}")
            else:
                print(f"[T-{mins_left}m] EDIT ERROR: {er.error}")

    # LIVE ticks: 0 in .. duration-1 in (with estimated laps!)
    for mins_in in range(0, duration_minutes):
        time.sleep(tick_seconds)
        rem = duration_minutes - mins_in
        est_lap = estimate_current_lap(mins_in * 60.0, total_laps, avg_lap_seconds)
        new_text = (
            prefix
            + format_session_live_post(
                "",
                session_name,
                minutes_in=mins_in,
                minutes_left=rem,
                est_lap=est_lap,
                total_laps=total_laps,
            ).text
        )
        if new_text != last_text:
            er = edit_message_text(msg_id, new_text)
            if er.ok:
                edits += 1
                last_text = new_text
                print(f"[T+{mins_in}m] EDITED #{edits}: {new_text}")
            else:
                print(f"[T+{mins_in}m] EDIT ERROR: {er.error}")

    # Finished tick + unpin
    time.sleep(tick_seconds)
    fin_text = prefix + format_session_finished_post("", session_name).text
    if fin_text != last_text:
        er = edit_message_text(msg_id, fin_text)
        if er.ok:
            edits += 1
            print(f"[END] EDITED #{edits}: {fin_text}")
        else:
            print(f"[END] EDIT ERROR: {er.error}")

    unpin_res = unpin_chat_message(msg_id)
    print(f"[END] UNPINNED message_id={msg_id}: ok={unpin_res.ok}")

    return msg_id, edits, service_deleted
