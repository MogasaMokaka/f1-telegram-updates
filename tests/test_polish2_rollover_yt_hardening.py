"""Tests for Polish 2, Season Rollover (2027), YouTube Highlights, and Hardening."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from bot.fia_documents import (
    FIADocument,
    build_grouped_fia_reply,
    group_incident_fia_docs,
    is_deleted_lap_times_doc,
)
from bot.formatter import (
    format_qualifying_split_posts,
    format_testing_day_post,
    format_weekly_health_post,
)
from bot.runner import run_poll, send_rate_limited_bot_status
from bot.state import BotState, load_state, rollover_season, save_state
from bot.telegram import SendResult
from bot.youtube import (
    format_highlight_html,
    is_f1_highlight_video,
    is_race_highlight_video,
    parse_youtube_rss,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_quali_split_loudness_and_stickers_silent() -> None:
    race = json.loads((FIXTURES_DIR / "last_race_results.json").read_text(encoding="utf-8"))
    results = race["MRData"]["RaceTable"]["Races"][0]["Results"]
    q_rows = [
        {
            "position": str(i),
            "Driver": r["Driver"],
            "Constructor": r["Constructor"],
            "Q1": "1:24.000",
            **({"Q2": "1:23.500"} if i <= 15 else {}),
            **({"Q3": "1:23.000"} if i <= 10 else {}),
        }
        for i, r in enumerate(results[:20], start=1)
    ]
    payload = {
        "MRData": {
            "RaceTable": {
                "season": "2026",
                "round": "23",
                "Races": [
                    {
                        "season": "2026",
                        "round": "23",
                        "raceName": "Abu Dhabi Grand Prix",
                        "QualifyingResults": q_rows,
                    }
                ],
            }
        }
    }
    posts = format_qualifying_split_posts(payload, is_sprint_quali=False)
    assert len(posts) == 3
    assert posts[0].post_type == "qualifying_q1" and posts[0].disable_notification is True  # SILENT
    assert posts[1].post_type == "qualifying_q2" and posts[1].disable_notification is True  # SILENT
    assert posts[2].post_type == "qualifying_q3" and posts[2].disable_notification is False  # LOUD

    sq_posts = format_qualifying_split_posts(payload, is_sprint_quali=True)
    assert sq_posts[0].disable_notification is True
    assert sq_posts[1].disable_notification is True
    assert sq_posts[2].disable_notification is False


def test_fia_grouping_and_deleted_laps_excluded_standalone() -> None:
    s1 = FIADocument(
        "Summons - Car 10 - Alleged impeding of Car 27",
        "Abu Dhabi Grand Prix",
        "20",
        "04.12.26 17:15 CET",
        "https://fia.com/s1.pdf",
    )
    s2 = FIADocument(
        "Summons - Car 27 - Alleged impeding by Car 10",
        "Abu Dhabi Grand Prix",
        "21",
        "04.12.26 17:25 CET",
        "https://fia.com/s2.pdf",
    )
    other = FIADocument(
        "Race Director Notes",
        "Abu Dhabi Grand Prix",
        "22",
        "04.12.26 17:40 CET",
        "https://fia.com/n.pdf",
    )
    deleted = FIADocument(
        "Infringement - Free Practice 1 Deleted Lap Times",
        "Abu Dhabi Grand Prix",
        "15",
        "04.12.26 15:05 CET",
        "https://fia.com/dl.pdf",
    )

    assert is_deleted_lap_times_doc(deleted) is True
    groups = group_incident_fia_docs([s1, s2, other])
    assert len(groups) == 2
    assert len(groups[0]) == 2  # s1 and s2 grouped together!
    assert len(groups[1]) == 1

    sample_pdf = (FIXTURES_DIR / "fia_sample_decision.pdf").read_bytes()
    rich, plain = build_grouped_fia_reply(
        [(s1, sample_pdf), (s2, sample_pdf)],
        car_map={"10": "Pierre Gasly", "27": "Nico Hülkenberg"},
    )
    assert "<table bordered striped>" in rich
    assert "Pierre Gasly" in rich and "Nico Hülkenberg" in rich
    assert "Pierre Gasly" in plain


def test_session_status_message_lifecycle_send_edit_live_edit_finished(tmp_path: Path) -> None:
    sp = tmp_path / "state.json"
    schedule = json.loads((FIXTURES_DIR / "current_schedule.json").read_text(encoding="utf-8"))
    # Round 2 Chinese GP FP1 starts 2026-03-13T03:30:00Z (60 min -> finishes 04:30:00Z)
    save_state(BotState(active_season="2026", last_race={"season": "2026", "round": 1}), sp)

    send_plain = MagicMock(return_value=SendResult(ok=True, message_id=888))
    edit_plain = MagicMock(return_value=SendResult(ok=True, message_id=888))

    common_kwargs = dict(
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

    # 1. T-30 min -> sends ONE status message (reminder)
    run_poll(now=datetime(2026, 3, 13, 3, 0, tzinfo=UTC), **common_kwargs)
    assert send_plain.call_count == 1
    assert edit_plain.call_count == 0
    entry = load_state(sp).session_status_messages["2026-R2-fp1"]
    assert entry["message_id"] == 888 and entry["stage"] == "reminder"

    # 2. T+5 min -> EDITS message #888 to LIVE (no new message!)
    run_poll(now=datetime(2026, 3, 13, 3, 35, tzinfo=UTC), **common_kwargs)
    assert send_plain.call_count == 1
    assert edit_plain.call_count == 1
    assert "LIVE" in edit_plain.call_args.args[1]
    assert load_state(sp).session_status_messages["2026-R2-fp1"]["stage"] == "live"

    # 3. T+65 min -> EDITS message #888 to finished (no new message!)
    run_poll(now=datetime(2026, 3, 13, 4, 35, tzinfo=UTC), **common_kwargs)
    assert send_plain.call_count == 1
    assert edit_plain.call_count == 2
    assert "finished" in edit_plain.call_args.args[1]
    assert load_state(sp).session_status_messages["2026-R2-fp1"]["stage"] == "finished"


def test_season_rollover_preserves_history_and_resets_season_state() -> None:
    st = BotState(
        active_season="2026",
        posted_fia_docs=["https://fia.com/old.pdf"],
        posted_youtube_videos=["old_vid"],
        last_race={"season": "2026", "round": 23},
        last_qualifying={"season": "2026", "round": 23},
        pinned_standings_message_id=36,
        fia_summons_threads={"abu dhabi|car:10": 55},
    )
    assert rollover_season(st, "2026") is False
    assert rollover_season(st, "2027") is True
    assert st.active_season == "2027"
    assert st.last_race is None
    assert st.last_qualifying is None
    assert st.fia_summons_threads == {}
    assert st.pinned_standings_message_id is None
    assert st.previous_season_pinned_standings_id == 36
    # History preserved!
    assert st.posted_fia_docs == ["https://fia.com/old.pdf"]
    assert st.posted_youtube_videos == ["old_vid"]


def test_youtube_rss_parsing_and_highlights_filter() -> None:
    xml_text = (FIXTURES_DIR / "f1_youtube_rss.xml").read_text(encoding="utf-8")
    videos = parse_youtube_rss(xml_text)
    assert len(videos) == 15

    f1_hl = [v for v in videos if is_f1_highlight_video(v)]
    assert len(f1_hl) == 1
    assert f1_hl[0].video_id == "gYVEQWkpIMA"
    assert "Race Highlights" in f1_hl[0].title
    assert is_race_highlight_video(f1_hl[0]) is True

    # F2 highlights excluded!
    assert all("F2" not in v.title for v in f1_hl)
    html_out = format_highlight_html(f1_hl[0])
    assert html_out.startswith("🎥")
    assert "youtube.com/watch?v=gYVEQWkpIMA" in html_out


def test_testing_day_formatter_and_hardening_alerts(tmp_path: Path) -> None:
    rows = [
        {
            "pos": 1,
            "driver": "Max Verstappen",
            "code": "VER",
            "team": "Red Bull",
            "best_lap": "1:30.123",
            "laps": 85,
        }
    ]
    t_post = format_testing_day_post(1, rows, season="2027", is_final_day=True, overall_rows=rows)
    assert t_post is not None
    assert t_post.disable_notification is False  # LOUD
    assert "🧪 Testing day 1 complete" in t_post.text
    assert "Overall Testing Summary" in (t_post.rich_html or "")

    # Bot status alert rate-limiting (at most 1/hour for same error)
    sp = tmp_path / "state.json"
    save_state(BotState(), sp)
    mock_send = MagicMock(return_value=SendResult(ok=True, message_id=999))
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

    r1 = send_rate_limited_bot_status(
        "TimeoutError", "run_poll", state_path=sp, now=t0, send_plain_fn=mock_send
    )
    assert r1 is not None and r1.ok is True
    assert mock_send.call_count == 1
    assert "🛠" in mock_send.call_args.args[0]

    # 30 minutes later -> suppressed by 1h rate limit
    r2 = send_rate_limited_bot_status(
        "TimeoutError",
        "run_poll",
        state_path=sp,
        now=datetime(2026, 12, 9, 12, 30, tzinfo=UTC),
        send_plain_fn=mock_send,
    )
    assert r2 is None
    assert mock_send.call_count == 1

    # Weekly health post
    hp = format_weekly_health_post(
        {"runs": 120, "posts_loud": 8, "posts_silent": 22, "errors": 1},
        {"jolpica": {"ok": True}, "openf1": {"ok": False, "since": "2026-12-08T10:00:00Z"}},
    )
    assert hp.disable_notification is True
    assert "Runs: <b>120</b>" in hp.text
    assert "Jolpica: ok" in hp.text
    assert "OpenF1: failing since 2026-12-08T10:00:00Z" in hp.text
