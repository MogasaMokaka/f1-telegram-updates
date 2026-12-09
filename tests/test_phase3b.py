"""Tests for Phase 3b race-weekend features, notifications, pinned standings, and --simulate."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from bot.f1_data import normalize_jolpica_schedule
from bot.fia_documents import FIADocument, is_loud_fia_document
from bot.formatter import (
    format_countdown_post,
    format_title_fight_post,
)
from bot.runner import run_poll
from bot.simulator import run_simulation
from bot.state import BotState, compute_calendar_hashes, load_state, save_state
from bot.telegram import SendResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_simulate_sprint_weekend_friday_reminder_live_and_late_cutoff() -> None:
    # Chinese GP 2026 FP1 is 2026-03-13T03:30:00Z (06:30 EAT)
    rem_rep = run_simulation("2026-03-13T03:00:00Z")
    assert rem_rep.dry_run is True
    assert rem_rep.state_written is False
    rem_posts = [p for p in rem_rep.planned_posts if p.post_type == "session_reminder"]
    assert len(rem_posts) == 1
    assert rem_posts[0].disable_notification is True
    assert "⏰" in rem_posts[0].text
    assert "06:30 EAT" in rem_posts[0].text
    assert "in 30 min" in rem_posts[0].text

    # 5 min after FP1 start -> LIVE (silent)
    live_rep = run_simulation("2026-03-13T03:35:00Z")
    live_posts = [p for p in live_rep.planned_posts if p.post_type == "session_live"]
    assert len(live_posts) == 1
    assert live_posts[0].disable_notification is True
    assert "🟢" in live_posts[0].text
    assert "FP1 LIVE" in live_posts[0].text

    # 20 min after FP1 start (>15 min late) -> neither reminder nor live!
    late_rep = run_simulation("2026-03-13T03:50:00Z")
    assert all(
        p.post_type not in ("session_reminder", "session_live") for p in late_rep.planned_posts
    )


def test_simulate_quali_evening() -> None:
    # Chinese GP 2026 Qualifying starts 2026-03-14T07:00:00Z; at 09:00Z it's finished
    rep = run_simulation("2026-03-14T09:00:00Z")
    types = [p.post_type for p in rep.planned_posts]
    assert "qualifying_q1" in types
    assert "qualifying_q2" in types
    assert "qualifying_q3" in types
    assert "sprint_result" in types
    assert "standings" in types
    assert "standings_update_reply" in types
    assert "title_fight" not in types  # Merged into standings_update_reply!

    q3 = next(p for p in rep.planned_posts if p.post_type == "qualifying_q3")
    assert q3.disable_notification is False  # LOUD
    assert "🏁" in q3.text and "Pole:" in q3.text
    assert q3.rich_html is not None and "<table bordered striped>" in q3.rich_html

    reply = next(p for p in rep.planned_posts if p.post_type == "standings_update_reply")
    assert "Points still available:" in reply.text

    sprint = next(p for p in rep.planned_posts if p.post_type == "sprint_result")
    assert sprint.disable_notification is False  # LOUD
    assert "Movers" in sprint.text


def test_simulate_race_morning() -> None:
    # Chinese GP 2026 Race starts 2026-03-15T07:00:00Z (10:00 EAT); at 06:15Z -> Grid + Reminder
    rep = run_simulation("2026-03-15T06:15:00Z")
    types = [p.post_type for p in rep.planned_posts]
    assert "starting_grid" in types
    assert "session_reminder" in types

    grid = next(p for p in rep.planned_posts if p.post_type == "starting_grid")
    assert grid.disable_notification is False  # LOUD
    assert "Provisional, based on qualifying" in grid.text
    assert grid.rich_html is not None and "<table bordered striped>" in grid.rich_html

    rem = next(p for p in rep.planned_posts if p.post_type == "session_reminder")
    assert rem.disable_notification is True  # SILENT
    assert "10:00 EAT" in rem.text
    assert "in 45 min" in rem.text


def test_simulate_post_race() -> None:
    # Chinese GP 2026 Race starts 2026-03-15T07:00:00Z; at 09:30Z -> Race + Standings + Reply
    rep = run_simulation("2026-03-15T09:30:00Z")
    types = [p.post_type for p in rep.planned_posts]
    assert "race_result" in types
    assert "standings" in types
    assert "standings_update_reply" in types
    assert "title_fight" not in types  # Merged into standings_update_reply!

    race = next(p for p in rep.planned_posts if p.post_type == "race_result")
    assert race.disable_notification is False  # LOUD
    assert "Movers" in race.text
    assert "Top gainers:" in race.text

    reply = next(p for p in rep.planned_posts if p.post_type == "standings_update_reply")
    assert reply.disable_notification is False  # LOUD
    assert "📊" in reply.text
    assert "Standings updated after the Chinese Grand Prix" in reply.text
    assert "Points still available:" in reply.text


def test_simulate_race_week_preview_weather_and_recap() -> None:
    # Monday of Chinese GP race week, 09:00 EAT (06:00 UTC) -> Preview (SILENT, Rich)
    prev_rep = run_simulation("2026-03-09T06:00:00Z")
    previews = [p for p in prev_rep.planned_posts if p.post_type == "race_week_preview"]
    assert len(previews) == 1
    assert previews[0].disable_notification is True
    assert previews[0].rich_html is not None
    assert "Round 2 of 23" in previews[0].text
    assert "Sprint Weekend: <b>Yes</b>" in previews[0].text
    assert "Oscar Piastri" in previews[0].text

    # Thursday of Chinese GP race week, 09:00 EAT (06:00 UTC) -> Weather (SILENT, Rich table)
    w_rep = run_simulation("2026-03-12T06:00:00Z")
    weathers = [p for p in w_rep.planned_posts if p.post_type == "weather"]
    assert len(weathers) == 1
    assert weathers[0].disable_notification is True
    assert weathers[0].rich_html is not None and "<table bordered striped>" in weathers[0].rich_html

    # Monday after Chinese GP, 09:00 EAT (06:00 UTC) -> ONE merged Monday post (SILENT)
    mon_rep = run_simulation("2026-03-16T06:00:00Z")
    merged = [p for p in mon_rep.planned_posts if p.post_type == "monday_recap_countdown"]
    assert len(merged) == 1
    assert merged[0].disable_notification is True
    assert "Weekend Recap" in merged[0].text
    assert "🏁" in merged[0].text and "Next:" in merged[0].text


def test_title_fight_math_states() -> None:
    schedule = _load_fixture("current_schedule.json")
    cal = normalize_jolpica_schedule(schedule)
    d_stand = _load_fixture("driver_standings.json")

    # 1. After final round (23 of 23) -> 0 pts available -> Title decided
    post_decided = format_title_fight_post(d_stand, cal, current_round=23, after_sprint=False)
    assert post_decided is not None
    assert "Points still available: <b>0</b>" in post_decided.text
    assert "Title decided!" in post_decided.text

    # 2. Still open early in season (Round 2, close points)
    close_stand = copy.deepcopy(d_stand)
    ds = close_stand["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"]
    ds[0]["points"], ds[1]["points"], ds[2]["points"] = "50", "45", "40"
    post_open = format_title_fight_post(close_stand, cal, current_round=2, after_sprint=False)
    assert post_open is not None
    assert "Title fight is still open" in post_open.text

    # 3. Match point (R21/23, remaining = 2 GPs + 1 Sprint = 58 pts, gap = 35 pts)
    clinch_stand = copy.deepcopy(d_stand)
    ds2 = clinch_stand["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"]
    ds2[0]["points"], ds2[1]["points"], ds2[2]["points"] = "400", "365", "300"
    post_clinch = format_title_fight_post(clinch_stand, cal, current_round=21, after_sprint=False)
    assert post_clinch is not None
    assert "can clinch the title next round" in post_clinch.text


def test_pinned_standings_edit_fallback_and_dedup(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    schedule = _load_fixture("current_schedule.json")
    cal = normalize_jolpica_schedule(schedule)
    cal_hash, struct_hash = compute_calendar_hashes(cal)
    race = _load_fixture("last_race_results.json")
    d_stand = _load_fixture("driver_standings.json")
    c_stand = _load_fixture("constructor_standings.json")

    save_state(
        BotState(
            last_race={"season": "2026", "round": 22},
            last_qualifying={"season": "2026", "round": 23},
            calendar_hash=cal_hash,
            calendar_structure_hash=struct_hash,
            pinned_standings_message_id=99,
            last_run="2026-12-05T12:00:00Z",
        ),
        state_file,
    )

    # Simulate edit failing -> send new standings msg, pin silently, update ID, reply loudly
    send_rich = MagicMock(
        side_effect=[
            SendResult(ok=True, message_id=701, used_rich=True),  # race_result
            SendResult(ok=True, message_id=702, used_rich=True),  # new standings
        ]
    )
    edit_rich = MagicMock(return_value=SendResult(ok=False, error="message to edit not found"))
    pin_msg = MagicMock(return_value=SendResult(ok=True))
    send_plain = MagicMock(
        side_effect=[
            SendResult(ok=True, message_id=703),  # standings_update_reply
            SendResult(ok=True, message_id=704),  # title_fight
        ]
    )

    run_poll(
        state_path=state_file,
        now=datetime(2026, 12, 6, 16, 0, tzinfo=UTC),
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: d_stand,
        fetch_constructor_standings_fn=lambda: c_stand,
        fetch_fia_docs_fn=lambda **_: [],
        send_rich_fn=send_rich,
        edit_rich_fn=edit_rich,
        pin_fn=pin_msg,
        send_plain_fn=send_plain,
    )

    assert edit_rich.call_count == 1
    assert pin_msg.call_count == 1
    assert pin_msg.call_args.kwargs["disable_notification"] is True
    saved = load_state(state_file)
    assert saved is not None
    assert saved.pinned_standings_message_id == 702
    assert "2026-R23-race" in saved.posted_title_fights

    # Second run at the same moment must post NOTHING!
    send_rich.reset_mock()
    send_plain.reset_mock()
    rep2 = run_poll(
        state_path=state_file,
        now=datetime(2026, 12, 6, 16, 5, tzinfo=UTC),
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: d_stand,
        fetch_constructor_standings_fn=lambda: c_stand,
        fetch_fia_docs_fn=lambda **_: [],
        send_rich_fn=send_rich,
        edit_rich_fn=edit_rich,
        pin_fn=pin_msg,
        send_plain_fn=send_plain,
    )
    assert send_rich.call_count == 0
    assert send_plain.call_count == 0
    assert rep2.posts_sent == []


def test_fia_loud_vs_silent_and_countdown_with_testing() -> None:
    penalty_doc = FIADocument(
        "Infringement - Car 1", "Abu Dhabi GP", "62", "06.12.26", "https://fia.com/1.pdf"
    )
    notes_doc = FIADocument(
        "Race Director's Event Notes", "Abu Dhabi GP", "10", "04.12.26", "https://fia.com/2.pdf"
    )
    assert is_loud_fia_document(penalty_doc) is True
    assert is_loud_fia_document(notes_doc) is False

    cd = format_countdown_post(
        {
            "name": "Bahrain Grand Prix",
            "start_date": "2027-03-12",
            "end_date": "2027-03-14",
            "is_sprint": True,
        },
        days_until=93,
        preseason_testing={
            "name": "Pre-Season Testing",
            "start_date": "2027-02-24",
            "end_date": "2027-02-26",
        },
    )
    assert cd.disable_notification is True
    assert "in 93 days" in cd.text
    assert "Pre-season testing: 24–26 Feb" in cd.text
