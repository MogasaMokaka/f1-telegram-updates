"""Tests for Phase 5: Charts, Track Map, Polls, Teammate Battles, Description, Penalty Pts."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from bot.charts import (
    render_championship_progression_chart,
    render_position_chart,
    render_quali_speed_trace_chart,
    render_track_map,
    render_tyre_strategy_chart,
)
from bot.extras import (
    build_channel_description,
    build_dotd_poll,
    build_winner_poll,
    compute_teammate_battles,
    extract_penalty_points_from_pdf,
    format_dotd_poll_result,
    format_monthly_penalty_points_summary,
    format_penalty_points_update_post,
    format_teammate_battles_post,
    update_penalty_points_tracker,
)
from bot.runner import run_poll
from bot.state import BotState
from bot.telegram import MAX_POLL_OPTIONS, SendResult


def _assert_valid_1280x720_png(png_bytes: bytes | None) -> None:
    assert png_bytes is not None
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    img = Image.open(io.BytesIO(png_bytes))
    assert img.size == (1280, 720)


# ---------------------------------------------------------------------------
# 1. CHARTS & TRACK MAP
# ---------------------------------------------------------------------------
def test_render_position_chart_with_dnf() -> None:
    drivers = [
        {
            "driver_number": 1,
            "name_acronym": "VER",
            "team_name": "Red Bull",
            "team_colour": "3671C6",
        },
        {
            "driver_number": 12,
            "name_acronym": "ANT",
            "team_name": "Mercedes",
            "team_colour": "27F4D2",
        },
        {
            "driver_number": 16,
            "name_acronym": "LEC",
            "team_name": "Ferrari",
            "team_colour": "E8002D",
        },
    ]
    laps = [
        {"driver_number": 1, "lap_number": 1, "date_start": "2026-12-06T13:03:00+00:00"},
        {"driver_number": 1, "lap_number": 2, "date_start": "2026-12-06T13:05:00+00:00"},
        {"driver_number": 1, "lap_number": 3, "date_start": "2026-12-06T13:07:00+00:00"},
        {"driver_number": 12, "lap_number": 1, "date_start": "2026-12-06T13:03:00+00:00"},
        {"driver_number": 12, "lap_number": 2, "date_start": "2026-12-06T13:05:00+00:00"},
        {"driver_number": 12, "lap_number": 3, "date_start": "2026-12-06T13:07:00+00:00"},
        # LEC retires after lap 2 (DNF)
        {"driver_number": 16, "lap_number": 1, "date_start": "2026-12-06T13:03:00+00:00"},
        {"driver_number": 16, "lap_number": 2, "date_start": "2026-12-06T13:05:00+00:00"},
    ]
    positions = [
        {"driver_number": 1, "date": "2026-12-06T13:03:10+00:00", "position": 1},
        {"driver_number": 12, "date": "2026-12-06T13:03:10+00:00", "position": 2},
        {"driver_number": 16, "date": "2026-12-06T13:03:10+00:00", "position": 3},
        {"driver_number": 1, "date": "2026-12-06T13:05:10+00:00", "position": 2},
        {"driver_number": 12, "date": "2026-12-06T13:05:10+00:00", "position": 1},
        {"driver_number": 16, "date": "2026-12-06T13:05:10+00:00", "position": 3},
        {"driver_number": 1, "date": "2026-12-06T13:07:10+00:00", "position": 1},
        {"driver_number": 12, "date": "2026-12-06T13:07:10+00:00", "position": 2},
    ]
    png = render_position_chart("Abu Dhabi Grand Prix", drivers, laps, positions)
    _assert_valid_1280x720_png(png)


def test_render_tyre_strategy_chart() -> None:
    drivers = [
        {"driver_number": 1, "name_acronym": "VER", "team_colour": "3671C6"},
        {"driver_number": 12, "name_acronym": "ANT", "team_colour": "27F4D2"},
    ]
    stints = [
        {
            "driver_number": 1,
            "stint_number": 1,
            "compound": "MEDIUM",
            "lap_start": 1,
            "lap_end": 22,
        },
        {"driver_number": 1, "stint_number": 2, "compound": "HARD", "lap_start": 23, "lap_end": 58},
        {"driver_number": 12, "stint_number": 1, "compound": "SOFT", "lap_start": 1, "lap_end": 16},
        {
            "driver_number": 12,
            "stint_number": 2,
            "compound": "HARD",
            "lap_start": 17,
            "lap_end": 58,
        },
    ]
    png = render_tyre_strategy_chart(
        "Abu Dhabi Grand Prix", drivers, stints, finishing_order=[1, 12]
    )
    _assert_valid_1280x720_png(png)


def test_render_championship_progression_chart() -> None:
    per_round = [
        (
            1,
            [
                {
                    "Driver": {"driverId": "ant", "code": "ANT", "familyName": "Antonelli"},
                    "Constructors": [{"constructorId": "mercedes"}],
                    "points": "25",
                },
                {
                    "Driver": {"driverId": "ver", "code": "VER", "familyName": "Verstappen"},
                    "Constructors": [{"constructorId": "red_bull"}],
                    "points": "18",
                },
            ],
        ),
        (
            2,
            [
                {
                    "Driver": {"driverId": "ant", "code": "ANT", "familyName": "Antonelli"},
                    "Constructors": [{"constructorId": "mercedes"}],
                    "points": "43",
                },
                {
                    "Driver": {"driverId": "ver", "code": "VER", "familyName": "Verstappen"},
                    "Constructors": [{"constructorId": "red_bull"}],
                    "points": "43",
                },
            ],
        ),
    ]
    png = render_championship_progression_chart(2026, per_round)
    _assert_valid_1280x720_png(png)


def test_render_quali_speed_trace_chart() -> None:
    p1_data = [
        {"date": f"2026-12-05T14:55:{i:02d}+00:00", "speed": 120 + (i % 10) * 20} for i in range(15)
    ]
    p2_data = [
        {"date": f"2026-12-05T14:56:{i:02d}+00:00", "speed": 118 + (i % 10) * 19} for i in range(15)
    ]
    png = render_quali_speed_trace_chart(
        "Abu Dhabi Grand Prix", "P1 VER", "3671C6", "P2 ANT", "27F4D2", p1_data, p2_data
    )
    _assert_valid_1280x720_png(png)


def test_render_track_map_saves_and_reuses(tmp_path: Path) -> None:
    import math

    pts = [{"x": math.cos(i * 0.2) * 500, "y": math.sin(i * 0.2) * 300} for i in range(35)]
    png1 = render_track_map("Abu Dhabi Grand Prix", "yas_marina", pts, save_dir=tmp_path)
    _assert_valid_1280x720_png(png1)
    saved = tmp_path / "yas_marina.png"
    assert saved.exists()

    # Second call reuses saved file even if empty points are passed
    png2 = render_track_map("Abu Dhabi Grand Prix", "yas_marina", [], save_dir=tmp_path)
    assert png2 == png1


# ---------------------------------------------------------------------------
# 3. POLLS (12 max options, missed-run stopPoll closure, Monday DOTD inclusion)
# ---------------------------------------------------------------------------
def test_winner_and_dotd_polls() -> None:
    q_results = [
        {
            "position": str(i),
            "Driver": {"givenName": f"First{i}", "familyName": f"Last{i}", "code": f"D{i:02d}"},
        }
        for i in range(1, 16)
    ]
    q_data = {"MRData": {"RaceTable": {"Races": [{"QualifyingResults": q_results}]}}}
    res = build_winner_poll("Abu Dhabi Grand Prix", q_data)
    assert res is not None
    q_text, q_opts = res
    assert "Who wins the Abu Dhabi Grand Prix?" in q_text
    assert len(q_opts) == MAX_POLL_OPTIONS == 12
    assert q_opts[-1] == "Someone else"

    r_results = [
        {
            "position": str(i),
            "grid": str(i if i != 12 else 20),
            "Driver": {"givenName": f"First{i}", "familyName": f"Last{i}", "code": f"D{i:02d}"},
        }
        for i in range(1, 16)
    ]
    r_data = {"MRData": {"RaceTable": {"Races": [{"Results": r_results}]}}}
    dotd = build_dotd_poll("Abu Dhabi Grand Prix", r_data)
    assert dotd is not None
    d_text, d_opts = dotd
    assert "Driver of the Day" in d_text
    assert len(d_opts) == MAX_POLL_OPTIONS == 12
    assert any("+8 places" in o for o in d_opts)

    summary_line = format_dotd_poll_result(
        [
            {"text": "P1 First1 Last1", "voter_count": 3},
            {"text": "P2 First2 Last2", "voter_count": 7},
        ]
    )
    assert summary_line is not None
    assert "P2 First2 Last2" in summary_line
    assert "7 votes" in summary_line


def test_poll_closes_even_if_run_missed(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    closed_ids: list[int] = []

    st = BotState(
        active_season="2026",
        active_polls={
            "2026-R23-dotd": {
                "message_id": 555,
                "close_at_utc": "2026-12-07T06:00:00Z",
                "kind": "dotd",
                "closed": False,
                "announced": False,
            }
        },
    )

    def _fake_stop(mid: int) -> SendResult:
        closed_ids.append(mid)
        return SendResult(
            ok=True,
            message_id=mid,
            poll_options=({"text": "P1 Max Verstappen", "voter_count": 10},),
        )

    # Simulate a missed 06:00 UTC run — running 2 hours late at 08:00 UTC still closes the poll!
    report = run_poll(
        state_path=state_path,
        now=datetime(2026, 12, 7, 8, 0, tzinfo=UTC),
        initial_state_override=st,
        enable_phase5_extras=True,
        fetch_schedule_fn=lambda _: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _: {"season": 2027, "events": []},
        fetch_drivers_fn=lambda _: {},
        fetch_race_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: {"MRData": {"StandingsTable": {"StandingsLists": []}}},
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [],
        send_plain_fn=lambda *a, **kw: SendResult(ok=True, message_id=700),
        send_rich_fn=lambda *a, **kw: SendResult(ok=True, message_id=701, used_rich=True),
        stop_poll_fn=_fake_stop,
        set_chat_description_fn=lambda _: SendResult(ok=True),
    )
    assert closed_ids == [555]
    assert any("stop_poll(2026-R23-dotd)" in x for x in report.posts_sent)


# ---------------------------------------------------------------------------
# 4. TEAMMATE BATTLES (mid-season swap & DNF handling)
# ---------------------------------------------------------------------------
def test_teammate_battles_handles_swap_and_dnfs() -> None:
    races = [
        {
            "round": "1",
            "Results": [
                {
                    "position": "1",
                    "positionText": "1",
                    "points": "25",
                    "status": "Finished",
                    "Driver": {"driverId": "ver", "code": "VER", "familyName": "Verstappen"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
                {
                    "position": "4",
                    "positionText": "4",
                    "points": "12",
                    "status": "Finished",
                    "Driver": {"driverId": "law", "code": "LAW", "familyName": "Lawson"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
            ],
        },
        {
            "round": "2",
            "Results": [
                {
                    "position": "1",
                    "positionText": "1",
                    "points": "25",
                    "status": "Finished",
                    "Driver": {"driverId": "ver", "code": "VER", "familyName": "Verstappen"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
                # Mid-season swap to TSU, who DNFs -> should NOT count in race H2H!
                {
                    "position": "19",
                    "positionText": "R",
                    "points": "0",
                    "status": "Retired",
                    "Driver": {"driverId": "tsu", "code": "TSU", "familyName": "Tsunoda"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
            ],
        },
        {
            "round": "3",
            "Results": [
                {
                    "position": "2",
                    "positionText": "2",
                    "points": "18",
                    "status": "Finished",
                    "Driver": {"driverId": "ver", "code": "VER", "familyName": "Verstappen"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
                {
                    "position": "5",
                    "positionText": "5",
                    "points": "10",
                    "status": "+1 Lap",
                    "Driver": {"driverId": "tsu", "code": "TSU", "familyName": "Tsunoda"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
            ],
        },
    ]
    qualis = [
        {
            "round": "1",
            "QualifyingResults": [
                {
                    "position": "1",
                    "Driver": {"driverId": "ver", "code": "VER"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
                {
                    "position": "5",
                    "Driver": {"driverId": "law", "code": "LAW"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
            ],
        },
        {
            "round": "2",
            "QualifyingResults": [
                {
                    "position": "2",
                    "Driver": {"driverId": "ver", "code": "VER"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
                {
                    "position": "6",
                    "Driver": {"driverId": "tsu", "code": "TSU"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
            ],
        },
        {
            "round": "3",
            "QualifyingResults": [
                {
                    "position": "3",
                    "Driver": {"driverId": "ver", "code": "VER"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
                {
                    "position": "1",
                    "Driver": {"driverId": "tsu", "code": "TSU"},
                    "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                },
            ],
        },
    ]
    standings = {
        "MRData": {
            "StandingsTable": {
                "StandingsLists": [
                    {
                        "DriverStandings": [
                            {"Driver": {"driverId": "ver"}, "points": "68"},
                            {"Driver": {"driverId": "tsu"}, "points": "10"},
                        ]
                    }
                ]
            }
        }
    }
    battles = compute_teammate_battles(races, qualis, standings)
    assert len(battles) == 1
    b = battles[0]
    # Latest pairing is VER vs TSU (rounds 2 & 3 only; LAW in round 1 excluded!)
    assert b["pair"] == "VER vs TSU"
    assert b["quali_h2h"] == "1–1"
    # Round 2 TSU retired -> only Round 3 counts in race H2H!
    assert b["race_h2h"] == "1–0"
    assert b["points"] == "68–10"

    post = format_teammate_battles_post(2026, 3, battles)
    assert post is not None
    assert post.disable_notification is True
    assert post.rich_html is not None
    assert "VER vs TSU" in post.rich_html


# ---------------------------------------------------------------------------
# 5. LIVE CHANNEL DESCRIPTION
# ---------------------------------------------------------------------------
def test_build_channel_description_live_and_next() -> None:
    d_next = build_channel_description(
        next_gp="Bahrain Grand Prix",
        next_is_sprint=True,
        days_until=12,
        leader_code="ANT",
        leader_pts="442",
    )
    assert len(d_next) <= 255
    assert "Next: Bahrain GP (Sprint) in 12d" in d_next
    assert "Leader: ANT 442 pts" in d_next

    d_live = build_channel_description(
        live_gp="Abu Dhabi Grand Prix",
        live_session="Qualifying",
        leader_code="ANT",
        leader_pts="442",
    )
    assert len(d_live) <= 255
    assert "🟢 LIVE: Abu Dhabi GP Qualifying" in d_live


# ---------------------------------------------------------------------------
# 6. PENALTY POINTS TRACKER
# ---------------------------------------------------------------------------
def test_penalty_points_doc_total_wins_and_monthly_summary() -> None:
    pdf_text = (
        "No / Driver 27 - Nico Hulkenberg Competitor Haas F1 Team "
        "Decision: 5 second time penalty. 2 penalty points (total of 7 for the 12-month period)."
    )
    parsed = extract_penalty_points_from_pdf(pdf_text)
    assert parsed is not None
    assert parsed["driver"] == "Nico Hulkenberg"
    assert parsed["points_added"] == 2
    assert parsed["total_12m"] == 7

    tracker: dict[str, Any] = {}
    added, total = update_penalty_points_tracker(tracker, parsed, "2026-12-06")
    assert added == 2
    # Document-stated total (7) wins over sum of tracked entries (2)!
    assert total == 7

    post = format_penalty_points_update_post("Nico Hulkenberg", added, total)
    assert post.disable_notification is True
    assert "Tracked since Dec 2026" in post.text
    assert "7 / 12" in (post.rich_html or "")
    assert ">5<" in (post.rich_html or "")  # 12 - 7 = 5 until ban

    monthly = format_monthly_penalty_points_summary(tracker)
    assert monthly is not None
    assert "Tracked since Dec 2026" in monthly
    assert "Nico Hulkenberg" in monthly
    assert "7/12" in monthly
