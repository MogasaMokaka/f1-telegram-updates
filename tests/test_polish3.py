"""Tests for Polish 3: live countdown edits, 429 handling, FIA grouping, YouTube Shorts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from bot.fia_documents import FIADocument, group_incident_fia_docs
from bot.runner import run_poll
from bot.state import BotState, load_state, save_state
from bot.telegram import SendResult, edit_message_text
from bot.youtube import (
    MAX_YOUTUBE_POSTS_PER_RUN,
    YouTubeVideo,
    is_loud_youtube_video,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_fia_grouping_exact_abu_dhabi_pairs() -> None:
    # Exact Abu Dhabi pairs from the replay:
    # Pair 1: Car 10/27 (17:15) + Car 27/10 (17:25) — 10 min apart
    p1_a = FIADocument(
        "Summons - Car 10 - Alleged impeding of Car 27",
        "Abu Dhabi Grand Prix",
        "20",
        "04.12.26 17:15 CET",
        "https://fia.com/p1a.pdf",
    )
    p1_b = FIADocument(
        "Summons - Car 27 - Alleged impeding by Car 10",
        "Abu Dhabi Grand Prix",
        "21",
        "04.12.26 17:25 CET",
        "https://fia.com/p1b.pdf",
    )
    # Pair 2: Car 87 (18:00) + Car 3/87 (18:00) — shares Car 87!
    p2_a = FIADocument(
        "Summons - Car 87 - Alleged unsafe release",
        "Abu Dhabi Grand Prix",
        "40",
        "05.12.26 18:00 CET",
        "https://fia.com/p2a.pdf",
    )
    p2_b = FIADocument(
        "Summons - Car 3 - Alleged unsafe release by Car 87",
        "Abu Dhabi Grand Prix",
        "41",
        "05.12.26 18:00 CET",
        "https://fia.com/p2b.pdf",
    )
    # Separate incident at same time as Pair 1: Car 81/18
    p3_a = FIADocument(
        "Summons - Car 81 - Alleged impeding by Car 18",
        "Abu Dhabi Grand Prix",
        "22",
        "04.12.26 17:25 CET",
        "https://fia.com/p3a.pdf",
    )
    p3_b = FIADocument(
        "Summons - Car 18 - Alleged impeding of Car 81",
        "Abu Dhabi Grand Prix",
        "23",
        "04.12.26 17:25 CET",
        "https://fia.com/p3b.pdf",
    )

    groups_fri = group_incident_fia_docs([p1_a, p1_b, p3_a, p3_b])
    assert len(groups_fri) == 2
    assert groups_fri[0] == [p1_a, p1_b]
    assert groups_fri[1] == [p3_a, p3_b]

    groups_sat = group_incident_fia_docs([p2_a, p2_b])
    assert len(groups_sat) == 1
    assert groups_sat[0] == [p2_a, p2_b]


def test_live_countdown_edits_only_when_text_changes(tmp_path: Path) -> None:
    sp = tmp_path / "state.json"
    schedule = json.loads((FIXTURES_DIR / "current_schedule.json").read_text(encoding="utf-8"))
    # Chinese GP FP1 starts 2026-03-13T03:30:00Z (60 min)
    save_state(BotState(active_season="2026", last_race={"season": "2026", "round": 1}), sp)

    send_plain = MagicMock(return_value=SendResult(ok=True, message_id=901))
    edit_plain = MagicMock(return_value=SendResult(ok=True, message_id=901))

    common = dict(
        state_path=sp,
        skip_calendar_change_check=True,
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: {"season": "2027", "events": []},
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_race_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [],
        send_plain_fn=send_plain,
        edit_plain_fn=edit_plain,
    )

    # T-65m -> sends initial countdown message
    run_poll(now=datetime(2026, 3, 13, 2, 25, tzinfo=UTC), **common)
    assert send_plain.call_count == 1
    assert "starts in 65 min (06:30 EAT)" in send_plain.call_args.args[0]

    # Same minute again -> text unchanged -> NO edit!
    run_poll(now=datetime(2026, 3, 13, 2, 25, 10, tzinfo=UTC), **common)
    assert edit_plain.call_count == 0

    # T-64m -> text changed -> EDITS message #901
    run_poll(now=datetime(2026, 3, 13, 2, 26, tzinfo=UTC), **common)
    assert edit_plain.call_count == 1
    assert "starts in 64 min (06:30 EAT)" in edit_plain.call_args.args[1]

    # During session (T+10m) -> EDITS to LIVE with elapsed & remaining
    run_poll(now=datetime(2026, 3, 13, 3, 40, tzinfo=UTC), **common)
    assert edit_plain.call_count == 2
    assert "LIVE" in edit_plain.call_args.args[1]
    assert "10 min in" in edit_plain.call_args.args[1]
    assert "~50 min left" in edit_plain.call_args.args[1]

    # After session (T+60m) -> EDITS to finished
    run_poll(now=datetime(2026, 3, 13, 4, 30, tzinfo=UTC), **common)
    assert edit_plain.call_count == 3
    assert "finished" in edit_plain.call_args.args[1]


def test_edit_message_text_handles_telegram_429_retry_after(monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "-100123")

    r429 = MagicMock(status_code=429, ok=False)
    r429.json.return_value = {
        "ok": False,
        "description": "Too Many Requests",
        "parameters": {"retry_after": 2},
    }
    r200 = MagicMock(status_code=200, ok=True)
    r200.json.return_value = {"ok": True, "result": {"message_id": 55}}

    session = MagicMock()
    session.post.side_effect = [r429, r200]

    with patch("time.sleep") as mock_sleep:
        res = edit_message_text(55, "Updated", session=session)
        assert res.ok is True
        mock_sleep.assert_called_once_with(2)
        assert session.post.call_count == 2


def test_youtube_f1_session_highlights_only_and_loudness(tmp_path: Path) -> None:
    sp = tmp_path / "state.json"
    schedule = json.loads((FIXTURES_DIR / "current_schedule.json").read_text(encoding="utf-8"))
    save_state(BotState(active_season="2026", last_race={"season": "2026", "round": 23}), sp)

    # Mix of real-world F1 YouTube titles (newest-first like RSS)
    videos = [
        YouTubeVideo(
            "v9",
            "F2 Feature Race Highlights | 2026 Abu Dhabi Grand Prix",
            "https://youtu.be/v9",
            datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v8",
            "An EPIC Fight For P1! 😮‍💨",
            "https://www.youtube.com/shorts/v8",
            datetime(2026, 12, 9, 11, 30, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v7",
            "FP1 Highlights | 2026 Singapore Grand Prix",
            "https://youtu.be/v7",
            datetime(2026, 12, 9, 11, 0, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v6",
            "F1 Academy Race Highlights | 2026 Singapore Grand Prix",
            "https://youtu.be/v6",
            datetime(2026, 12, 9, 10, 30, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v5",
            "F1 Sim Racing Highlights | Round 5",
            "https://youtu.be/v5",
            datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v4",
            "Sprint Qualifying Highlights | 2026 Singapore Grand Prix",
            "https://youtu.be/v4",
            datetime(2026, 12, 9, 9, 30, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v3",
            "Sprint Highlights | 2026 Singapore Grand Prix",
            "https://youtu.be/v3",
            datetime(2026, 12, 9, 9, 0, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v2",
            "Qualifying Highlights | 2026 Singapore Grand Prix",
            "https://youtu.be/v2",
            datetime(2026, 12, 9, 8, 30, tzinfo=UTC),
        ),
        YouTubeVideo(
            "v1",
            "Race Highlights | 2026 Singapore Grand Prix",
            "https://youtu.be/v1",
            datetime(2026, 12, 9, 8, 0, tzinfo=UTC),
        ),
    ]

    assert is_loud_youtube_video(videos[8]) is True  # F1 Race Highlights -> LOUD
    assert is_loud_youtube_video(videos[7]) is True  # F1 Qualifying Highlights -> LOUD
    assert is_loud_youtube_video(videos[6]) is False  # F1 Sprint Highlights -> SILENT
    assert is_loud_youtube_video(videos[5]) is False  # F1 Sprint Qualifying Highlights -> SILENT

    send_plain = MagicMock(return_value=SendResult(ok=True, message_id=777))
    run_poll(
        state_path=sp,
        now=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),  # 15:00 EAT (outside quiet hours)
        skip_calendar_change_check=True,
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: {"season": "2027", "events": []},
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_race_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: videos,
        send_plain_fn=send_plain,
    )

    assert send_plain.call_count == MAX_YOUTUBE_POSTS_PER_RUN == 4
    calls = send_plain.call_args_list
    assert (
        "Race Highlights" in calls[0].args[0] and calls[0].kwargs["disable_notification"] is False
    )
    assert (
        "Qualifying Highlights" in calls[1].args[0]
        and calls[1].kwargs["disable_notification"] is False
    )
    assert (
        "Sprint Highlights" in calls[2].args[0] and calls[2].kwargs["disable_notification"] is True
    )
    assert (
        "Sprint Qualifying Highlights" in calls[3].args[0]
        and calls[3].kwargs["disable_notification"] is True
    )
    assert all(c.kwargs.get("enable_link_preview") is True for c in calls)

    saved = load_state(sp)
    assert saved is not None
    assert len(saved.posted_youtube_videos) == 9
