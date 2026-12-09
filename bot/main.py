"""CLI entrypoint for F1 Telegram updates bot."""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from bot.f1_data import (
    F1DataError,
    fetch_constructor_standings,
    fetch_driver_standings,
    fetch_last_race_results,
    fetch_season_calendar,
    fetch_season_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    download_pdf,
    fetch_f1_documents,
    format_document_caption,
    summarize_fia_pdf,
)
from bot.formatter import (
    TelegramPost,
    format_calendar_post,
    format_next_race_post,
    format_race_result_post,
    format_standings_post,
)
from bot.openf1_hook import make_openf1_hook
from bot.replay import ReplaySummary, cleanup_replay, run_replay
from bot.runner import RunReport, run_poll, send_rate_limited_bot_status
from bot.simulator import run_simulation
from bot.telegram import TelegramError, send_document, send_message, send_rich_message
from bot.watcher import run_countdown_demo, run_with_watcher


def _fetch_all_posts() -> list[TelegramPost]:
    schedule = fetch_season_schedule("current")
    last_results = fetch_last_race_results()
    driver_standings = fetch_driver_standings()
    constructor_standings = fetch_constructor_standings()

    season_str = str(schedule.get("MRData", {}).get("RaceTable", {}).get("season") or "")
    next_season = int(season_str) + 1 if season_str.isdigit() else 2027
    next_season_calendar = None
    try:
        next_season_calendar = fetch_season_calendar(next_season)
    except F1DataError:
        next_season_calendar = None

    posts: list[TelegramPost] = []
    posts.extend(format_race_result_post(last_results))
    posts.extend(format_standings_post(driver_standings, constructor_standings))
    posts.extend(format_next_race_post(schedule, next_season_calendar))
    if next_season_calendar is not None:
        posts.extend(format_calendar_post(next_season_calendar))
    return posts


def _fetch_fia_bundle(count: int) -> list[tuple[FIADocument, bytes, str, str, str]]:
    """Return list of (doc, pdf_bytes, filename, caption, summary_html)."""
    docs = fetch_f1_documents(limit=count)
    bundle: list[tuple[FIADocument, bytes, str, str, str]] = []
    for doc in docs:
        pdf_bytes, filename = download_pdf(doc.pdf_url)
        caption = format_document_caption(doc)
        summary = summarize_fia_pdf(doc, pdf_bytes)
        bundle.append((doc, pdf_bytes, filename, caption, summary))
    return bundle


def _print_dry_run(
    posts: list[TelegramPost],
    fia_bundle: list[tuple[FIADocument, bytes, str, str, str]],
) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    divider = "=" * 72
    for idx, post in enumerate(posts, start=1):
        rich_info = f" | rich={len(post.rich_html)} chars" if post.rich_html else ""
        print(divider)
        print(f"POST #{idx} [{post.post_type}] — fallback={len(post.text)} chars{rich_info}")
        print(divider)
        print(post.text)
        print()

    for idx, (_doc, pdf_bytes, filename, caption, summary) in enumerate(fia_bundle, start=1):
        print(divider)
        print(
            f"FIA DOC #{idx} [{filename}] — {len(pdf_bytes)} bytes | caption={len(caption)} chars"
        )
        print(divider)
        print(caption)
        print("-" * 72)
        print(f"FIA SUMMARY REPLY #{idx} — {len(summary)} chars")
        print(summary)
        print()


def _print_run_report(report: RunReport) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if report.is_baseline:
        return

    prefix = "[DRY-RUN] " if report.dry_run else ""
    if not report.posts_sent and not report.fia_docs_sent and not report.fia_docs_skipped:
        if report.keepalive_updated:
            print(
                f"{prefix}No new updates. Weekly Monday keepalive updated last_run in state.json."
            )
        else:
            print(f"{prefix}No new updates. Nothing posted; state.json unchanged.")
        if report.step_timings:
            t_str = " | ".join(f"{k}={v}" for k, v in report.step_timings.items())
            print(f"Timings: {t_str}")
        return

    if report.posts_sent:
        print(f"{prefix}Posts ({len(report.posts_sent)}):")
        for item in report.posts_sent:
            print(f"  - {item}")
    if report.fia_docs_sent:
        print(f"{prefix}FIA documents ({len(report.fia_docs_sent)}):")
        for item in report.fia_docs_sent:
            print(f"  - {item}")
    if report.fia_docs_skipped:
        print(f"{prefix}FIA documents skipped (marked seen): {len(report.fia_docs_skipped)}")
    if report.fia_docs_deferred:
        print(f"{prefix}FIA documents deferred to next run: {report.fia_docs_deferred}")
    if report.state_written:
        print("state.json updated.")
    if report.step_timings:
        t_str = " | ".join(f"{k}={v}" for k, v in report.step_timings.items())
        print(f"Timings: {t_str}")

    if report.dry_run and report.planned_posts:
        divider = "=" * 72
        for idx, post in enumerate(report.planned_posts, start=1):
            notif = "SILENT" if post.disable_notification else "LOUD"
            rich_tag = f" | rich={len(post.rich_html)} chars" if post.rich_html else ""
            print(divider)
            print(
                f"SIM/DRY POST #{idx} [{post.post_type}] [{notif}] — "
                f"{len(post.text)} chars{rich_tag}"
            )
            print(divider)
            print(post.text)
            print()


def _print_replay_summary(summary: ReplaySummary) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    mode = "DRY-RUN" if summary.dry_run else "LIVE"
    print(f"=== REPLAY SUMMARY ({mode}) — {len(summary.entries)} entries ===")
    for idx, entry in enumerate(summary.entries, start=1):
        print(
            f"{idx:2d}. [{entry.sim_time_eat}] {entry.post_type} [{entry.notification}] | "
            f"{entry.first_line} | {entry.delivery}"
        )
    if not summary.dry_run:
        print(f"\nPinned replay standings message_id: {summary.pinned_standings_id}")
        print(f"Unpinned replay standings at end:   {summary.unpinned_ok}")
        print(f"Restored channel description:       {summary.description_restored_ok}")
    if summary.errors:
        print(f"\nErrors ({len(summary.errors)}):")
        for err in summary.errors:
            print(f"  - {err}")


def _send_all(
    posts: list[TelegramPost],
    fia_bundle: list[tuple[FIADocument, bytes, str, str, str]],
) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    had_error = False
    for idx, post in enumerate(posts, start=1):
        try:
            if post.rich_html:
                result = send_rich_message(post.rich_html, post.text)
            else:
                result = send_message(post.text)
        except TelegramError as exc:
            print(f"POST #{idx} [{post.post_type}] — ERROR: {exc}", file=sys.stderr)
            return 1

        mode = "RICH" if result.used_rich else "FALLBACK"
        fb_note = f" (fallback_reason={result.fallback_reason})" if result.fallback_reason else ""
        if result.ok:
            print(
                f"POST #{idx} [{post.post_type}] — SENT [{mode}] "
                f"(message_id={result.message_id}){fb_note}"
            )
        elif result.delivery_uncertain:
            print(
                f"POST #{idx} [{post.post_type}] — DELIVERY UNCERTAIN: {result.error}",
                file=sys.stderr,
            )
            had_error = True
        else:
            print(
                f"POST #{idx} [{post.post_type}] — ERROR: {result.error}{fb_note}",
                file=sys.stderr,
            )
            had_error = True

    for idx, (doc, pdf_bytes, filename, caption, summary) in enumerate(fia_bundle, start=1):
        try:
            doc_res = send_document(pdf_bytes, filename, caption)
        except TelegramError as exc:
            print(f"FIA DOC #{idx} — ERROR: {exc}", file=sys.stderr)
            return 1

        if doc_res.ok:
            print(
                f"FIA DOC #{idx} [{doc.title}] — SENT [DOCUMENT] (message_id={doc_res.message_id})"
            )
        elif doc_res.delivery_uncertain:
            print(
                f"FIA DOC #{idx} [{doc.title}] — DELIVERY UNCERTAIN: {doc_res.error}",
                file=sys.stderr,
            )
            had_error = True
            continue
        else:
            print(f"FIA DOC #{idx} [{doc.title}] — ERROR: {doc_res.error}", file=sys.stderr)
            had_error = True
            continue

        reply_res = send_message(summary, reply_to_message_id=doc_res.message_id)
        if reply_res.ok:
            print(
                f"FIA SUMMARY #{idx} — SENT [REPLY to {doc_res.message_id}] "
                f"(message_id={reply_res.message_id})"
            )
        elif reply_res.delivery_uncertain:
            print(f"FIA SUMMARY #{idx} — DELIVERY UNCERTAIN: {reply_res.error}", file=sys.stderr)
            had_error = True
        else:
            print(f"FIA SUMMARY #{idx} — ERROR: {reply_res.error}", file=sys.stderr)
            had_error = True

    return 1 if had_error else 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="F1 Updates Telegram Bot.")
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run one incremental polling pass (posts only what changed since state.json).",
    )
    parser.add_argument(
        "--baseline",
        action="store_true",
        help=(
            "Record all current FIA docs, results, and calendar hash in state.json without posting."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be posted without sending to Telegram or changing state.json.",
    )
    parser.add_argument(
        "--simulate",
        type=str,
        default=None,
        metavar="ISO_DATETIME",
        help="Simulate --run at the given ISO datetime using saved fixtures (--dry-run forced on).",
    )
    parser.add_argument(
        "--replay",
        nargs=2,
        default=None,
        metavar=("START_DATE", "END_DATE"),
        help=(
            "Replay a historical race week (YYYY-MM-DD YYYY-MM-DD) in time order "
            "using state_replay.json."
        ),
    )
    parser.add_argument(
        "--cleanup-replay",
        action="store_true",
        help="Delete every message ID recorded in state_replay.json from the channel and clear it.",
    )
    parser.add_argument(
        "--test-status-alert",
        action="store_true",
        help="Send one silent test '🛠 Bot status' alert to the channel.",
    )
    parser.add_argument(
        "--demo-countdown",
        action="store_true",
        help=(
            "Run a live 8-minute Demo Session countdown "
            "(5 min before + 3 min live + finished) in the channel."
        ),
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="With --run, stay in a 60s watcher loop if a session starts within 10 minutes.",
    )
    parser.add_argument(
        "--auto-git-push",
        action="store_true",
        help="With --watch, commit and push state.json after every post batch.",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        help="Send a full snapshot of formatted posts to TELEGRAM_CHANNEL_ID.",
    )
    parser.add_argument(
        "--fia-latest",
        type=int,
        default=0,
        metavar="N",
        help="With --dry-run or --send, also include the N most recent official F1 FIA documents.",
    )
    args = parser.parse_args(argv)

    if args.demo_countdown:
        msg_id, edits, svc_deleted = run_countdown_demo(
            lead_minutes=5, duration_minutes=5, total_laps=10, avg_lap_seconds=30.0, tick_seconds=60
        )
        print(
            f"Countdown demo complete: message_id={msg_id}, total_edits={edits}, "
            f"pin_service_msg_deleted={svc_deleted}"
        )
        return 0

    if args.test_status_alert:
        res = send_rate_limited_bot_status("TestAlert", "health_check", force=True)
        if res and res.ok:
            print(f"Sent test Bot status alert (message_id={res.message_id})")
            return 0
        print(
            f"Failed sending test Bot status alert: {res.error if res else 'skipped'}",
            file=sys.stderr,
        )
        return 1

    if args.cleanup_replay:
        deleted, errors = cleanup_replay()
        print(f"Cleanup complete: deleted {deleted} messages from channel.")
        if errors:
            print(f"Errors ({len(errors)}):")
            for err in errors:
                print(f"  - {err}")
        return 0

    if args.replay:
        start_d, end_d = args.replay
        summary = run_replay(start_d, end_d, dry_run=args.dry_run)
        _print_replay_summary(summary)
        return 1 if summary.errors and not args.dry_run else 0

    if args.simulate:
        report = run_simulation(args.simulate)
        _print_run_report(report)
        return 0

    if args.baseline:
        report = run_poll(force_baseline=True, dry_run=args.dry_run)
        return 1 if report.errors and not report.state_written and not args.dry_run else 0

    if args.run:
        try:
            if args.watch:
                return run_with_watcher(dry_run=args.dry_run, auto_git_push=args.auto_git_push)
            report = run_poll(
                force_baseline=False,
                dry_run=args.dry_run,
                openf1_hook_fn=make_openf1_hook(),
            )
            _print_run_report(report)
            return 0
        except Exception as exc:
            logging.error("Unhandled error in --run: %s", type(exc).__name__)
            if not args.dry_run:
                send_rate_limited_bot_status(type(exc).__name__, "run_poll")
            return 1

    if not args.dry_run and not args.send:
        parser.print_help()
        return 0

    try:
        posts = _fetch_all_posts()
    except F1DataError as exc:
        print(f"Error fetching F1 data: {exc}", file=sys.stderr)
        return 1

    fia_bundle: list[tuple[FIADocument, bytes, str, str, str]] = []
    if args.fia_latest > 0:
        try:
            fia_bundle = _fetch_fia_bundle(args.fia_latest)
        except FIADocumentsError as exc:
            print(f"Error fetching FIA documents: {exc}", file=sys.stderr)
            return 1

    if args.dry_run:
        _print_dry_run(posts, fia_bundle)
        return 0

    return _send_all(posts, fia_bundle)


if __name__ == "__main__":
    raise SystemExit(main())
