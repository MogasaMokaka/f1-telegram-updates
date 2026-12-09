"""Tests for Phase 6C: dual-source calendar merge, TBC->confirmed, schedule change alerts."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from bot.calendar_diff import (
    diff_calendars,
    format_schedule_change_post,
    format_session_times_confirmed_post,
)
from bot.data_export import (
    build_calendar_and_next_exports,
    build_fia_export,
    build_live_export,
    export_chart_png,
)
from bot.f1_data import merge_season_calendars
from bot.fia_documents import FIADocument


def test_merge_season_calendars_prefers_real_times_and_jolpica_on_conflict(caplog) -> None:
    jolpica = {
        "season": "2027",
        "source": "jolpica",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "tbc": False,
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            },
            {
                "round": 2,
                "name": "Saudi Arabian Grand Prix",
                "start_date": "2027-03-19",
                "end_date": "2027-03-21",
                "tbc": True,
                "sessions": {"gp": "2027-03-21"},
            },
        ],
    }
    sportstimes = {
        "season": "2027",
        "source": "sportstimes",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "tbc": False,
                "sessions": {"gp": "2027-03-14T16:00:00Z"},
            },
            {
                "round": 2,
                "name": "Saudi Arabian Grand Prix",
                "start_date": "2027-03-19",
                "end_date": "2027-03-21",
                "tbc": False,
                "sessions": {"gp": "2027-03-21T17:00:00Z"},
            },
        ],
    }
    with caplog.at_level(logging.INFO):
        merged = merge_season_calendars(jolpica, sportstimes)

    evs = {e["round"]: e for e in merged["events"]}
    # Round 1: conflict -> Jolpica wins and mismatch is logged
    assert evs[1]["sessions"]["gp"] == "2027-03-14T15:00:00Z"
    assert "Calendar time mismatch" in caplog.text
    # Round 2: Jolpica TBC, sportstimes real -> sportstimes wins and tbc becomes False
    assert evs[2]["tbc"] is False
    assert evs[2]["sessions"]["gp"] == "2027-03-21T17:00:00Z"


def test_diff_calendars_confirmed_single_and_combined_plus_schedule_change() -> None:
    prev = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "tbc": True,
                "sessions": {"gp": "2027-03-14"},
            },
            {
                "round": 2,
                "name": "Saudi Arabian Grand Prix",
                "tbc": True,
                "sessions": {"gp": "2027-03-21"},
            },
            {
                "round": 3,
                "name": "Australian Grand Prix",
                "tbc": False,
                "sessions": {"gp": "2027-04-04T05:00:00Z"},
            },
        ],
    }
    curr = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "tbc": False,
                "sessions": {"qualifying": "2027-03-13T16:00:00Z", "gp": "2027-03-14T15:00:00Z"},
            },
            {
                "round": 2,
                "name": "Saudi Arabian Grand Prix",
                "tbc": False,
                "sessions": {"gp": "2027-03-21T17:00:00Z"},
            },
            {
                "round": 3,
                "name": "Australian Grand Prix",
                "tbc": False,
                "sessions": {"gp": "2027-04-04T06:00:00Z"},
            },
        ],
    }

    confirmed, changes = diff_calendars(prev, curr)
    assert len(confirmed) == 2
    combined_post = format_session_times_confirmed_post(confirmed)
    assert combined_post is not None
    assert combined_post.disable_notification is True
    assert "2 Grands Prix" in combined_post.text
    assert combined_post.rich_html is not None
    assert "Bahrain Grand Prix" in combined_post.rich_html
    assert "Saudi Arabian Grand Prix" in combined_post.rich_html

    single_post = format_session_times_confirmed_post([confirmed[0]])
    assert single_post is not None
    assert "🕒 Session times confirmed: Bahrain Grand Prix" in single_post.text

    assert len(changes) == 1
    gp, sk, old_i, new_i = changes[0]
    ch_post = format_schedule_change_post(gp, sk, old_i, new_i)
    assert ch_post.disable_notification is False
    assert "⚠️" in ch_post.text
    assert "Australian Grand Prix" in ch_post.text
    assert "08:00" in ch_post.text and "09:00 EAT" in ch_post.text


def test_calendar_export_includes_winner_for_past_rounds() -> None:
    cal = {
        "season": "2026",
        "events": [
            {
                "round": 23,
                "name": "Abu Dhabi Grand Prix",
                "start_date": "2026-12-04",
                "end_date": "2026-12-06",
                "tbc": False,
                "sessions": {"gp": "2026-12-06T13:00:00Z"},
            }
        ],
    }
    races = [
        {
            "season": "2026",
            "round": "23",
            "Results": [
                {
                    "Driver": {"givenName": "Max", "familyName": "Verstappen"},
                    "Constructor": {"name": "Red Bull Racing"},
                }
            ],
        }
    ]
    cal_out, _ = build_calendar_and_next_exports(
        cal,
        datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        "2026-12-09T12:00:00Z",
        season_races=races,
    )
    assert cal_out is not None
    assert cal_out["events"][0]["winner"] == "Max Verstappen"
    assert cal_out["events"][0]["winner_team"] == "Red Bull Racing"


def test_fia_live_and_chart_exports(tmp_path) -> None:
    docs = [
        FIADocument(
            title="Infringement - Car 12 - Track Limits",
            grand_prix="2026 Abu Dhabi Grand Prix",
            doc_number="42",
            published="06.12.26 19:00 CET",
            pdf_url="https://www.fia.com/doc42.pdf",
        )
    ]
    fia_out = build_fia_export(docs, "2026-12-09T20:00:00Z")
    assert fia_out is not None
    assert fia_out["grand_prix"] == "2026 Abu Dhabi Grand Prix"
    assert fia_out["documents"][0]["category"] == "Stewards' Decision"

    cal = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "tbc": False,
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            }
        ],
    }
    live_active = build_live_export(
        cal,
        datetime(2027, 3, 14, 15, 30, tzinfo=UTC),
        "2027-03-14T15:30:00Z",
        est_lap=18,
        total_laps=57,
    )
    assert live_active["active"] is True
    assert live_active["weekend_active"] is True
    assert live_active["status"] == "live"
    assert live_active["est_lap"] == 18

    chart_path = export_chart_png(
        "drivers_progression",
        "2026 Drivers' Progression",
        b"\x89PNG\r\n\x1a\n",
        output_dir=tmp_path,
        updated_at="2026-12-09T20:00:00Z",
    )
    assert chart_path.exists()
    assert (tmp_path / "charts" / "index.json").exists()
