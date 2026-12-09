"""Tests for untruncated rich table names and rich-message fallback alerting."""

from __future__ import annotations

from unittest.mock import MagicMock

from bot.formatter import (
    TelegramPost,
    format_qualifying_result_post,
    format_race_result_post,
    format_standings_post,
)
from bot.runner_helpers import _send_telegram_posts
from bot.state import BotState
from bot.telegram import SendResult


def test_python_rich_tables_do_not_truncate_team_or_driver_names() -> None:
    race_payload = {
        "MRData": {
            "RaceTable": {
                "Races": [
                    {
                        "season": "2026",
                        "round": "1",
                        "raceName": "Bahrain Grand Prix",
                        "date": "2026-03-14",
                        "Circuit": {
                            "circuitName": "Bahrain International Circuit",
                            "Location": {"locality": "Sakhir", "country": "Bahrain"},
                        },
                        "Results": [
                            {
                                "position": "1",
                                "positionText": "1",
                                "grid": "1",
                                "laps": "57",
                                "status": "Finished",
                                "Time": {"time": "1:30:00.000"},
                                "Driver": {
                                    "code": "VER",
                                    "givenName": "Max",
                                    "familyName": "Verstappen",
                                },
                                "Constructor": {"name": "Red Bull Racing"},
                            },
                            {
                                "position": "2",
                                "positionText": "2",
                                "grid": "2",
                                "laps": "57",
                                "status": "Finished",
                                "Time": {"time": "+2.000"},
                                "Driver": {
                                    "code": "LEC",
                                    "givenName": "Charles",
                                    "familyName": "Leclerc",
                                },
                                "Constructor": {"name": "Scuderia Ferrari HP"},
                            },
                        ],
                    }
                ]
            }
        }
    }
    posts = format_race_result_post(race_payload)
    assert posts and posts[0].rich_html is not None
    assert "Red Bull Racing" in posts[0].rich_html
    assert "Scuderia Ferrari HP" in posts[0].rich_html
    assert "Max Verstappen" in posts[0].rich_html

    d_stand = {
        "MRData": {
            "StandingsTable": {
                "StandingsLists": [
                    {
                        "season": "2026",
                        "round": "1",
                        "DriverStandings": [
                            {
                                "position": "1",
                                "points": "25",
                                "wins": "1",
                                "Driver": {
                                    "code": "VER",
                                    "givenName": "Max",
                                    "familyName": "Verstappen",
                                },
                                "Constructors": [{"name": "Red Bull Racing"}],
                            }
                        ],
                    }
                ]
            }
        }
    }
    c_stand = {
        "MRData": {
            "StandingsTable": {
                "StandingsLists": [
                    {
                        "season": "2026",
                        "round": "1",
                        "ConstructorStandings": [
                            {
                                "position": "1",
                                "points": "25",
                                "wins": "1",
                                "Constructor": {"name": "Red Bull Racing"},
                            }
                        ],
                    }
                ]
            }
        }
    }
    sposts = format_standings_post(d_stand, c_stand)
    assert sposts and sposts[0].rich_html is not None
    assert "Red Bull Racing" in sposts[0].rich_html

    q_payload = {
        "MRData": {
            "RaceTable": {
                "Races": [
                    {
                        "season": "2026",
                        "round": "1",
                        "raceName": "Bahrain Grand Prix",
                        "date": "2026-03-13",
                        "QualifyingResults": [
                            {
                                "position": "1",
                                "Q1": "1:30.000",
                                "Q2": "1:29.500",
                                "Q3": "1:29.000",
                                "Driver": {
                                    "code": "VER",
                                    "givenName": "Max",
                                    "familyName": "Verstappen",
                                },
                                "Constructor": {"name": "Red Bull Racing"},
                            }
                        ],
                    }
                ]
            }
        }
    }
    qposts = format_qualifying_result_post(q_payload)
    assert qposts and qposts[0].rich_html is not None
    assert "Red Bull Racing" in qposts[0].rich_html


def test_rich_fallback_posts_silent_rate_limited_status_alert() -> None:
    state = BotState()
    post = TelegramPost(
        post_type="race_result",
        text="<pre>fallback</pre>",
        rich_html="<h1>Race</h1>",
    )
    rich_sender = MagicMock(
        return_value=SendResult(
            ok=True,
            message_id=101,
            used_rich=False,
            fallback_reason="Bad Request: invalid rich html",
        )
    )
    plain_sender = MagicMock(return_value=SendResult(ok=True, message_id=102))

    # First fallback -> sends silent status alert
    _send_telegram_posts(
        [post],
        state,
        "2026-12-09T20:00:00Z",
        rich_sender=rich_sender,
        plain_sender=plain_sender,
    )
    assert plain_sender.call_count == 1
    alert_text = plain_sender.call_args.args[0]
    assert "rich message fallback used for <code>race_result</code>" in alert_text
    assert plain_sender.call_args.kwargs["disable_notification"] is True

    # Second fallback within 1 hour -> rate-limited (no duplicate alert)
    _send_telegram_posts(
        [post],
        state,
        "2026-12-09T20:30:00Z",
        rich_sender=rich_sender,
        plain_sender=plain_sender,
    )
    assert plain_sender.call_count == 1

    # Third fallback after > 1 hour -> alerts again
    _send_telegram_posts(
        [post],
        state,
        "2026-12-09T21:05:00Z",
        rich_sender=rich_sender,
        plain_sender=plain_sender,
    )
    assert plain_sender.call_count == 2
