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
from bot.telegram import TelegramError, send_document, send_message, send_rich_message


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

    for idx, (doc, pdf_bytes, filename, caption, summary) in enumerate(fia_bundle, start=1):
        print(divider)
        print(f"FIA DOC #{idx} [{filename}] — {len(pdf_bytes)} bytes | caption={len(caption)} chars")
        print(divider)
        print(caption)
        print("-" * 72)
        print(f"FIA SUMMARY REPLY #{idx} — {len(summary)} chars")
        print(summary)
        print()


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
            print(f"POST #{idx} [{post.post_type}] — SENT [{mode}] (message_id={result.message_id}){fb_note}")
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
            print(f"FIA DOC #{idx} [{doc.title}] — SENT [DOCUMENT] (message_id={doc_res.message_id})")
        elif doc_res.delivery_uncertain:
            print(f"FIA DOC #{idx} [{doc.title}] — DELIVERY UNCERTAIN: {doc_res.error}", file=sys.stderr)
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
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch live data and print formatted posts without sending.",
    )
    group.add_argument(
        "--send",
        action="store_true",
        help="Fetch live data and send formatted posts to TELEGRAM_CHANNEL_ID.",
    )
    parser.add_argument(
        "--fia-latest",
        type=int,
        default=0,
        metavar="N",
        help="Also fetch (and send with --send) the N most recent official F1 FIA documents + summary replies.",
    )
    args = parser.parse_args(argv)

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
