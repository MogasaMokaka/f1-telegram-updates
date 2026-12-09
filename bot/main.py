"""CLI entrypoint for F1 Telegram updates bot."""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from bot.f1_data import (
    F1DataError,
    fetch_constructor_standings,
    fetch_driver_standings,
    fetch_last_race_results,
    fetch_season_schedule,
)
from bot.formatter import (
    TelegramPost,
    format_next_race_post,
    format_race_result_post,
    format_standings_post,
)
from bot.telegram import TelegramError, send_message


def _fetch_all_posts() -> list[TelegramPost]:
    schedule = fetch_season_schedule("current")
    last_results = fetch_last_race_results()
    driver_standings = fetch_driver_standings()
    constructor_standings = fetch_constructor_standings()

    next_season_schedule = None
    season_str = str(schedule.get("MRData", {}).get("RaceTable", {}).get("season") or "")
    if season_str.isdigit():
        try:
            next_season_schedule = fetch_season_schedule(int(season_str) + 1)
        except F1DataError:
            next_season_schedule = None

    posts: list[TelegramPost] = []
    posts.extend(format_race_result_post(last_results))
    posts.extend(format_standings_post(driver_standings, constructor_standings))
    posts.extend(format_next_race_post(schedule, next_season_schedule))
    return posts


def _print_dry_run(posts: list[TelegramPost]) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    divider = "=" * 72
    for idx, post in enumerate(posts, start=1):
        print(divider)
        print(f"POST #{idx} [{post.post_type}] — {len(post.text)} chars")
        print(divider)
        print(post.text)
        print("-" * 72)
        print("Buttons:")
        for btn in post.buttons:
            print(f"  - [{btn.text}] -> {btn.url}")
        print()


def _send_posts(posts: list[TelegramPost]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    had_error = False
    for idx, post in enumerate(posts, start=1):
        try:
            result = send_message(post.text, post.buttons)
        except TelegramError as exc:
            print(f"POST #{idx} [{post.post_type}] — ERROR: {exc}", file=sys.stderr)
            return 1

        if result.ok:
            print(f"POST #{idx} [{post.post_type}] — SENT (message_id={result.message_id})")
        elif result.delivery_uncertain:
            print(
                f"POST #{idx} [{post.post_type}] — DELIVERY UNCERTAIN: {result.error}",
                file=sys.stderr,
            )
            had_error = True
        else:
            print(
                f"POST #{idx} [{post.post_type}] — ERROR: {result.error}",
                file=sys.stderr,
            )
            had_error = True

    return 1 if had_error else 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(description="F1 Updates Telegram Bot.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch live Jolpica data and print formatted Telegram HTML posts without sending.",
    )
    group.add_argument(
        "--send",
        action="store_true",
        help="Fetch live Jolpica data and send formatted posts to the configured Telegram channel.",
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

    if args.dry_run:
        _print_dry_run(posts)
        return 0

    return _send_posts(posts)


if __name__ == "__main__":
    raise SystemExit(main())
