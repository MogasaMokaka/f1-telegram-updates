"""Tests for Polish 4: F1-only YouTube filter, source gating, pinned status & est. laps."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from bot.f1_data import estimate_current_lap
from bot.formatter import format_session_live_post
from bot.openf1_hook import has_openf1_window_active
from bot.runner import run_poll
from bot.state import BotState, is_source_due, save_state
from bot.telegram import SendResult, pin_and_try_delete_service_message
from bot.youtube import (
    YouTubeVideo,
    classify_f1_highlight_session,
    is_f1_highlight_video,
    is_loud_youtube_video,
)


def test_youtube_part_a_real_titles() -> None:
    skip_cases = [
        YouTubeVideo(
            "1",
            "F2 Feature Race Highlights | 2026 Abu Dhabi Grand Prix",
            "https://youtu.be/1",
            None,
        ),
        YouTubeVideo("2", "Formula 3 Sprint Highlights | 2026 Monza", "https://youtu.be/2", None),
        YouTubeVideo(
            "3", "F1 Academy Race Highlights | 2026 Singapore", "https://youtu.be/3", None
        ),
        YouTubeVideo("4", "F1 Sim Racing Highlights | Round 3", "https://youtu.be/4", None),
        YouTubeVideo("5", "Esports Race Highlights | 2026", "https://youtu.be/5", None),
        YouTubeVideo("6", "An EPIC Fight For P1!", "https://www.youtube.com/shorts/6", None),
        YouTubeVideo("7", "FP1 Highlights | 2026 Singapore Grand Prix", "https://youtu.be/7", None),
        YouTubeVideo("8", "Radio Rewind | 2026 Abu Dhabi Grand Prix", "https://youtu.be/8", None),
        YouTubeVideo("9", "F1 Nation Podcast: Race Review", "https://youtu.be/9", None),
    ]
    for v in skip_cases:
        assert is_f1_highlight_video(v) is False, f"Expected skip for {v.title}"

    race = YouTubeVideo(
        "r", "Race Highlights | 2026 Singapore Grand Prix", "https://youtu.be/r", None
    )
    quali = YouTubeVideo(
        "q", "Qualifying Highlights | 2026 Singapore Grand Prix", "https://youtu.be/q", None
    )
    sprint = YouTubeVideo(
        "s", "Sprint Highlights | 2026 Singapore Grand Prix", "https://youtu.be/s", None
    )
    sq = YouTubeVideo(
        "sq",
        "Sprint Qualifying Highlights | 2026 Singapore Grand Prix",
        "https://youtu.be/sq",
        None,
    )

    assert classify_f1_highlight_session(race) == "race"
    assert classify_f1_highlight_session(quali) == "qualifying"
    assert classify_f1_highlight_session(sprint) == "sprint"
    assert classify_f1_highlight_session(sq) == "sprint_qualifying"

    assert is_loud_youtube_video(race) is True
    assert is_loud_youtube_video(quali) is True
    assert is_loud_youtube_video(sprint) is False
    assert is_loud_youtube_video(sq) is False


def test_source_gating_and_openf1_window(tmp_path: Path) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    st = BotState(
        active_season="2026",
        source_last_checked={
            "calendar": "2026-12-09T11:40:00Z",  # 20m ago (< 30m)
            "jolpica": "2026-12-09T11:30:00Z",  # 30m ago (< 6h)
            "fia": "2026-12-09T11:50:00Z",  # 10m ago (< 30m)
            "youtube": "2026-12-09T11:30:00Z",  # 30m ago (< 60m)
        },
        cached_active_calendar={"season": "2027", "events": []},
    )
    assert is_source_due(st, "calendar", now, 30) is False
    assert is_source_due(st, "fia", now, 30) is False
    assert is_source_due(st, "youtube", now, 60) is False

    sp = tmp_path / "state.json"
    save_state(st, sp)
    fia_mock = MagicMock(return_value=[])
    yt_mock = MagicMock(return_value=[])
    race_mock = MagicMock(return_value={"MRData": {"RaceTable": {"Races": []}}})

    cal_mock = MagicMock(return_value={"season": "2027", "events": []})
    sched_mock = MagicMock(return_value={"MRData": {"RaceTable": {"season": "2026", "Races": []}}})
    mock_send = MagicMock(return_value=SendResult(ok=True, message_id=1))
    report = run_poll(
        state_path=sp,
        now=now,
        fetch_schedule_fn=sched_mock,
        fetch_calendar_fn=cal_mock,
        fetch_fia_docs_fn=fia_mock,
        fetch_youtube_fn=yt_mock,
        fetch_race_fn=race_mock,
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
    )
    assert fia_mock.call_count == 1  # FIA documents checked on every run, all year
    assert yt_mock.call_count == 0
    assert race_mock.call_count == 0
    assert sched_mock.call_count == 1  # Phase 6G: calendar checked on every run
    assert cal_mock.call_count == 1
    assert report.step_timings["youtube"] == "0.00s(gated)"
    assert report.step_timings["jolpica"] == "0.00s(gated)"
    assert "total" in report.step_timings

    # OpenF1 window active only within 6h after a session end
    cal = {
        "season": "2026",
        "events": [
            {"round": 18, "name": "Singapore GP", "sessions": {"gp": "2026-10-11T12:00:00Z"}}
        ],
    }
    assert has_openf1_window_active(cal, datetime(2026, 10, 11, 14, 30, tzinfo=UTC)) is True
    assert has_openf1_window_active(cal, datetime(2026, 10, 12, 12, 0, tzinfo=UTC)) is False


def test_estimated_laps_and_pinned_live_status_lifecycle(tmp_path: Path) -> None:
    assert estimate_current_lap(0, 62, 100.0) == 1
    assert estimate_current_lap(2460, 62, 100.0) == 25
    assert estimate_current_lap(99999, 62, 100.0) == 62  # capped at total_laps

    live_post = format_session_live_post(
        "Singapore Grand Prix", "gp", minutes_in=41, minutes_left=79, est_lap=23, total_laps=62
    )
    assert "~Lap 23/62 (est.) · 41 min in" in live_post.text

    # Pin + try delete service message helper
    pin_mock = MagicMock(return_value=SendResult(ok=True, message_id=400))
    del_mock = MagicMock(return_value=SendResult(ok=True))
    pres, svc_del = pin_and_try_delete_service_message(400, pin_fn=pin_mock, delete_fn=del_mock)
    assert pres.ok is True
    assert svc_del is True
    del_mock.assert_called_once_with(401)

    # End-to-end pin at T-60, estimated lap during LIVE, unpin at finished
    sp = tmp_path / "state.json"
    cal_sched = {
        "MRData": {
            "RaceTable": {
                "season": "2026",
                "Races": [
                    {
                        "season": "2026",
                        "round": "18",
                        "raceName": "Singapore Grand Prix",
                        "Circuit": {
                            "circuitId": "marina_bay",
                            "circuitName": "Marina Bay",
                            "Location": {"locality": "Singapore", "country": "Singapore"},
                        },
                        "date": "2026-10-11",
                        "time": "12:00:00Z",
                    }
                ],
            }
        }
    }
    save_state(BotState(active_season="2026", last_race={"season": "2026", "round": 17}), sp)

    send_plain = MagicMock(return_value=SendResult(ok=True, message_id=800))
    edit_plain = MagicMock(return_value=SendResult(ok=True, message_id=800))
    pin_fn = MagicMock(return_value=SendResult(ok=True))
    unpin_fn = MagicMock(return_value=SendResult(ok=True))
    del_fn = MagicMock(return_value=SendResult(ok=False, error="message to delete not found"))

    common = dict(
        state_path=sp,
        skip_calendar_change_check=True,
        respect_source_gates=False,
        enable_phase5_extras=True,
        fetch_schedule_fn=lambda _: cal_sched,
        fetch_calendar_fn=lambda _: {"season": "2027", "events": []},
        fetch_drivers_fn=lambda _: {},
        fetch_race_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: {"MRData": {"StandingsTable": {"StandingsLists": []}}},
        fetch_lap_stats_fn=lambda cid, yr, is_sprint=False: (62, 100.0),
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [],
        send_plain_fn=send_plain,
        edit_plain_fn=edit_plain,
        pin_fn=pin_fn,
        unpin_fn=unpin_fn,
        delete_msg_fn=del_fn,
        set_chat_description_fn=lambda _: SendResult(ok=True),
    )

    # T-60 -> send + pin
    run_poll(now=datetime(2026, 10, 11, 11, 0, tzinfo=UTC), **common)
    pin_fn.assert_called_once_with(800, disable_notification=True)
    del_fn.assert_called_once_with(801)

    # LIVE T+41m -> estimated lap
    run_poll(now=datetime(2026, 10, 11, 12, 41, tzinfo=UTC), **common)
    assert "~Lap 25/62 (est.) · 41 min in" in edit_plain.call_args.args[1]

    # Finished T+120m -> edit + unpin
    run_poll(now=datetime(2026, 10, 11, 14, 0, tzinfo=UTC), **common)
    unpin_fn.assert_called_once_with(800)
