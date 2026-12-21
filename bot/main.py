"""CLI entrypoint for F1 Telegram updates bot."""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from bot.archive import (
    backfill_archive,
    backfill_standings_and_stats,
    build_round_archive_payload,
    export_latest_race_openf1_charts,
    rebuild_season_index,
    rebuild_seasons_manifest,
)
from bot.charts import (
    render_championship_progression_chart,
    render_constructors_progression_chart,
)
from bot.data_export import DEFAULT_SITE_DATA_DIR, export_site_data
from bot.extras import (
    fetch_per_round_constructor_standings,
    fetch_per_round_driver_standings,
    fetch_season_all_races_and_qualis,
)
from bot.f1_data import (
    F1DataError,
    fetch_constructor_standings,
    fetch_driver_standings,
    fetch_last_qualifying_results,
    fetch_last_race_results,
    fetch_last_sprint_results,
    fetch_season_calendar,
    fetch_season_drivers,
    fetch_season_schedule,
    normalize_jolpica_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    download_pdf,
    fetch_f1_documents,
    format_document_caption,
    infer_fia_docs_season,
    summarize_fia_pdf,
)
from bot.formatter import (
    TelegramPost,
    format_calendar_post,
    format_next_race_post,
    format_race_result_post,
    format_standings_post,
)
from bot.openf1_hook import fetch_openf1_car_map_for_season, make_openf1_hook
from bot.replay import ReplaySummary, cleanup_replay, run_replay
from bot.runner import RunReport, run_poll, send_rate_limited_bot_status
from bot.season_review import build_season_review_bundle, send_season_review_sequence
from bot.simulator import run_simulation
from bot.state import DEFAULT_STATE_PATH, BotState, load_state, save_state
from bot.telegram import (
    TelegramError,
    send_document,
    send_message,
    send_photo,
    send_rich_message,
    send_sticker,
    stickers_enabled,
)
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


def _run_export_data_cli() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    schedule = fetch_season_schedule("current")
    season_str = str(schedule.get("MRData", {}).get("RaceTable", {}).get("season") or "2026")
    cal = normalize_jolpica_schedule(schedule)
    try:
        next_season = int(season_str) + 1 if season_str.isdigit() else 2027
        next_cal = fetch_season_calendar(next_season)
        # If current season is finished, export next season's calendar for next.json / calendar.json
        cal_for_export = next_cal if next_cal and next_cal.get("events") else cal
    except F1DataError:
        cal_for_export = cal

    d_stand = fetch_driver_standings(season_str)
    c_stand = fetch_constructor_standings(season_str)
    last_race = fetch_last_race_results()
    last_quali = fetch_last_qualifying_results()
    try:
        last_sprint = fetch_last_sprint_results()
    except F1DataError:
        last_sprint = None

    races_list = last_race.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    max_round = int(races_list[0]["round"]) if races_list else len(cal.get("events", []))
    s_races, s_qualis = fetch_season_all_races_and_qualis(season_str, max_round)

    try:
        fia_docs = fetch_f1_documents(limit=25)
    except FIADocumentsError:
        fia_docs = []

    fia_car_map: dict[str, str] = {}
    fia_season_for_map = infer_fia_docs_season(fia_docs) if fia_docs else None
    if fia_season_for_map and fia_season_for_map.isdigit():
        try:
            fia_car_map = fetch_season_drivers(fia_season_for_map)
        except F1DataError:
            fia_car_map = {}
        if not fia_car_map:
            fia_car_map = fetch_openf1_car_map_for_season(int(fia_season_for_map))

    charts_map: dict[str, tuple[str, bytes]] = {}
    per_d = fetch_per_round_driver_standings(season_str, max_round)
    d_png = render_championship_progression_chart(season_str, per_d) if per_d else None
    if d_png:
        charts_map["drivers_progression"] = (
            f"{season_str} Drivers' Championship Progression (Top 10)",
            d_png,
        )
    per_c = fetch_per_round_constructor_standings(season_str, max_round)
    c_png = render_constructors_progression_chart(season_str, per_c) if per_c else None
    if c_png:
        charts_map["constructors_progression"] = (
            f"{season_str} Constructors' Championship Progression",
            c_png,
        )

    written = export_site_data(
        output_dir=DEFAULT_SITE_DATA_DIR,
        driver_standings_data=d_stand,
        constructor_standings_data=c_stand,
        last_race_data=last_race,
        last_quali_data=last_quali,
        last_sprint_data=last_sprint,
        calendar_data=cal_for_export,
        season_races=s_races,
        season_qualis=s_qualis,
        season_label=season_str,
        fia_docs=fia_docs or None,
        fia_car_map=fia_car_map or None,
        fia_car_map_season=fia_season_for_map,
        download_pdf_fn=download_pdf,
        charts=charts_map or None,
    )

    # Also export latest race OpenF1 charts (race positions, tyre strategy, quali speed trace)
    if races_list and season_str.isdigit():
        from bot.formatter import _parse_iso_utc

        last_r_obj = races_list[0]
        last_rnd = int(last_r_obj["round"])
        gp_name = str(last_r_obj.get("raceName") or "")
        cal_ev = next((e for e in cal.get("events", []) if e.get("round") == last_rnd), None)
        gp_dt, _ = (
            _parse_iso_utc((cal_ev.get("sessions") or {}).get("gp")) if cal_ev else (None, False)
        )
        q_dt, _ = (
            _parse_iso_utc((cal_ev.get("sessions") or {}).get("qualifying"))
            if cal_ev
            else (None, False)
        )
        of1_charts = export_latest_race_openf1_charts(
            int(season_str), last_rnd, gp_name, gp_dt, q_dt, output_dir=DEFAULT_SITE_DATA_DIR
        )
        for ch in of1_charts:
            written.append(ch["file"])
        # Keep archive file for latest round in sync with charts + FIA flag
        from datetime import UTC, datetime

        from bot.data_export import _write_json_atomic

        q_list = last_quali.get("MRData", {}).get("RaceTable", {}).get("Races", [])
        sp_list = (last_sprint or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
        q_match = q_list[0] if q_list and int(q_list[0]["round"]) == last_rnd else None
        sp_match = sp_list[0] if sp_list and int(sp_list[0]["round"]) == last_rnd else None
        archive_payload = build_round_archive_payload(
            season_str,
            last_rnd,
            last_r_obj,
            q_match,
            sp_match,
            updated_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            existing_charts=of1_charts,
            has_fia=bool(fia_docs),
        )
        _write_json_atomic(
            DEFAULT_SITE_DATA_DIR / "results" / season_str / f"{last_rnd}.json",
            archive_payload,
        )
        rebuild_season_index(season_str, DEFAULT_SITE_DATA_DIR)
        rebuild_seasons_manifest(DEFAULT_SITE_DATA_DIR)
    print(f"Exported {len(written)} files to {DEFAULT_SITE_DATA_DIR}: {', '.join(written)}")
    return 0


def _run_season_review_cli(season: str, *, dry_run: bool = False) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    state = load_state(DEFAULT_STATE_PATH) or BotState()
    if not dry_run and season in state.posted_season_reviews:
        print(f"Season review for {season} already recorded in state.json; refusing to duplicate.")
        return 0

    schedule = fetch_season_schedule(season)
    races_sched = schedule.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    total_rounds = len(races_sched) or 23

    d_stand = fetch_driver_standings(season)
    c_stand = fetch_constructor_standings(season)
    prev_ds = None
    if season.isdigit():
        try:
            prev_ds = fetch_driver_standings(int(season) - 1)
        except F1DataError:
            prev_ds = None

    s_races, s_qualis = fetch_season_all_races_and_qualis(season, total_rounds)
    bundle = build_season_review_bundle(
        season,
        d_stand,
        c_stand,
        s_races,
        s_qualis,
        prev_driver_standings_data=prev_ds,
        penalty_points_tracker=state.penalty_points,
    )
    if bundle is None:
        print(f"Could not build season review for {season}: missing standings.", file=sys.stderr)
        return 1

    per_round_d = fetch_per_round_driver_standings(season, total_rounds)
    per_round_c = fetch_per_round_constructor_standings(season, total_rounds)
    d_png = render_championship_progression_chart(season, per_round_d) if per_round_d else None
    c_png = render_constructors_progression_chart(season, per_round_c) if per_round_c else None

    res = send_season_review_sequence(
        bundle,
        drivers_chart_png=d_png,
        constructors_chart_png=c_png,
        dry_run=dry_run,
        use_stickers=stickers_enabled() or True,
        send_sticker_fn=send_sticker,
        send_plain_fn=send_message,
        send_rich_fn=send_rich_message,
        send_photo_fn=send_photo,
    )

    prefix = "[DRY-RUN] " if dry_run else ""
    print(f"{prefix}Season Review {season} ({len(res.sent_items)} items):")
    for lbl, mid in res.sent_items:
        print(f"  - {lbl}: message_id={mid}")
    if res.errors:
        print(f"Errors ({len(res.errors)}):", file=sys.stderr)
        for err in res.errors:
            print(f"  - {err}", file=sys.stderr)
    if dry_run:
        divider = "=" * 72
        for idx, post in enumerate(res.planned_posts, start=1):
            notif = "SILENT" if post.disable_notification else "LOUD"
            print(divider)
            print(f"REVIEW POST #{idx} [{post.post_type}] [{notif}] — {len(post.text)} chars")
            print(divider)
            print(post.text)
            print()
        return 0

    if res.ok:
        state.posted_season_reviews.append(season)
        state.pending_season_review = None
        for _, mid in res.sent_items:
            if mid is not None and mid not in state.sent_message_ids:
                state.sent_message_ids.append(mid)
        save_state(state, DEFAULT_STATE_PATH)
        print(f"Recorded '{season}' in state.json posted_season_reviews.")
        return 0 if not res.errors else 1
    return 1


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
        "--skip-posts",
        action="store_true",
        help="First run after /resume: record new items as seen without posting anything.",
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
    parser.add_argument(
        "--season-review",
        type=str,
        default=None,
        metavar="SEASON",
        help="Build and post (or --dry-run) the full Season Review for SEASON (e.g. 2026).",
    )
    parser.add_argument(
        "--export-data",
        action="store_true",
        help="Export current season data to site/data/*.json.",
    )
    parser.add_argument(
        "--backfill-archive",
        type=int,
        default=None,
        metavar="START_SEASON",
        help="Backfill historical race archive JSONs from START_SEASON (e.g. 2021) to current.",
    )
    parser.add_argument(
        "--no-charts",
        action="store_true",
        help="With --backfill-archive, skip OpenF1 chart generation.",
    )
    parser.add_argument(
        "--backfill-stats",
        type=int,
        default=None,
        metavar="START_SEASON",
        help="Export archived standings & recompute per-season stats from START_SEASON to current.",
    )
    args = parser.parse_args(argv)

    if args.backfill_stats is not None:
        bf_res = backfill_standings_and_stats(start_season=args.backfill_stats)
        print(
            f"Stats & standings backfill complete: "
            f"standings={bf_res['exported_standings']}, stats={bf_res['exported_stats']}"
        )
        return 0

    if args.backfill_archive is not None:
        stats = backfill_archive(
            start_season=args.backfill_archive,
            include_charts=not args.no_charts,
        )
        print(
            f"Backfill complete: exported_rounds={stats['exported_rounds']}, "
            f"skipped_rounds={stats['skipped_rounds']}, "
            f"exported_charts={stats['exported_charts']}, "
            f"results_size={stats['results_bytes'] / 1024:.1f} KB, "
            f"charts_size={stats['charts_bytes'] / (1024 * 1024):.2f} MB"
        )
        return 0

    if args.export_data:
        return _run_export_data_cli()

    if args.season_review:
        return _run_season_review_cli(args.season_review, dry_run=args.dry_run)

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
                skip_posts=args.skip_posts,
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
