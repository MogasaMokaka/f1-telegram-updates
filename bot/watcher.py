"""Session watcher loop for GitHub Actions (--run --watch)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import subprocess
import time

from bot.f1_data import F1DataError, fetch_season_schedule, normalize_jolpica_schedule
from bot.formatter import _parse_iso_utc
from bot.openf1_hook import SESSION_DURATION_MIN, make_openf1_hook
from bot.runner import run_poll
from bot.state import DEFAULT_STATE_PATH

logger = logging.getLogger(__name__)

WATCH_LEAD_MINUTES = 10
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
            if window_start <= now_utc <= window_end:
                if latest_end is None or window_end > latest_end:
                    latest_end = window_end
    return latest_end


def commit_and_push_state(state_path: Path = DEFAULT_STATE_PATH) -> None:
    """Commit and push state.json immediately after a post batch to prevent crash duplicates."""
    repo_dir = str(state_path.parent)
    try:
        diff = subprocess.run(
            ["git", "-C", repo_dir, "diff", "--quiet", "--", state_path.name],
            check=False,
        )
        if diff.returncode == 0:
            return
        subprocess.run(["git", "-C", repo_dir, "add", state_path.name], check=True)
        subprocess.run(
            ["git", "-C", repo_dir, "commit", "-m", "Update state [skip ci]"],
            check=True,
        )
        subprocess.run(["git", "-C", repo_dir, "pull", "--rebase"], check=True)
        subprocess.run(["git", "-C", repo_dir, "push"], check=True)
        logger.info("Committed and pushed state.json after post batch.")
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

    now_utc = datetime.now(timezone.utc)
    watch_until = find_active_watch_window_end(now_utc)
    if watch_until is None or dry_run:
        return 0

    logger.info("Session watcher active until %s UTC.", watch_until.strftime("%Y-%m-%d %H:%M"))
    iteration = 0
    while datetime.now(timezone.utc) < watch_until:
        if (time.monotonic() - started_mono) >= WATCH_MAX_RUNTIME_SECONDS:
            logger.info("Reached 5.5h watcher safety limit; exiting cleanly.")
            break
        time.sleep(WATCH_POLL_INTERVAL_SECONDS)
        iteration += 1
        # Check FIA every 2 minutes (even iterations) to stay polite on fia.com
        fetch_fia = None if (iteration % 2 == 0) else (lambda **_: [])
        kwargs = {
            "state_path": state_path,
            "dry_run": False,
            "openf1_hook_fn": openf1_hook,
        }
        if fetch_fia is not None:
            kwargs["fetch_fia_docs_fn"] = fetch_fia

        rep = run_poll(**kwargs)
        if auto_git_push and rep.state_written:
            commit_and_push_state(state_path)

    return 0
