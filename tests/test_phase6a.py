"""Tests for Phase 6A: site/data JSON export, constructors chart, and Season Review."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from bot.charts import render_constructors_progression_chart
from bot.data_export import compute_season_stats, export_site_data
from bot.f1_data import normalize_sportstimes_calendar
from bot.runner import run_poll
from bot.season_review import build_season_review_bundle, compute_biggest_movers
from bot.simulator import run_simulation
from bot.state import BotState, compute_calendar_hashes, load_state, save_state
from bot.telegram import SendResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_data_export_writes_all_five_json_files(tmp_path: Path) -> None:
    d_stand = _load("driver_standings.json")
    c_stand = _load("constructor_standings.json")
    last_race = _load("last_race_results.json")
    cal_2027 = normalize_sportstimes_calendar(_load("sportstimes_2027.json"), 2027)
    races = last_race["MRData"]["RaceTable"]["Races"]

    out_dir = tmp_path / "site" / "data"
    written = export_site_data(
        output_dir=out_dir,
        now_utc=datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        driver_standings_data=d_stand,
        constructor_standings_data=c_stand,
        last_race_data=last_race,
        last_quali_data=None,
        last_sprint_data=None,
        calendar_data=cal_2027,
        season_races=races,
        season_qualis=[],
        season_label="2026",
    )
    assert set(written) == {
        "standings.json",
        "last_race.json",
        "calendar.json",
        "next.json",
        "season_stats.json",
        "live.json",
        "results/2026/23.json",
        "manifest.json",
    }
    standings = json.loads((out_dir / "standings.json").read_text(encoding="utf-8"))
    assert standings["updated_at"] == "2026-12-09T12:00:00Z"
    assert len(standings["drivers"]) > 0
    assert len(standings["constructors"]) > 0

    nxt = json.loads((out_dir / "next.json").read_text(encoding="utf-8"))
    assert nxt["event"] is not None
    sessions = nxt["event"]["sessions"]
    assert sessions
    first_sess = next(iter(sessions.values()))
    assert "utc" in first_sess and "eat" in first_sess

    stats = json.loads((out_dir / "season_stats.json").read_text(encoding="utf-8"))
    assert stats["season"] == "2026"
    assert stats["drivers"][0]["wins"] == 1
    assert stats["teams"][0]["wins"] == 1


def test_constructors_progression_chart_and_season_review_bundle() -> None:
    d_stand = _load("driver_standings.json")
    c_stand = _load("constructor_standings.json")
    last_race = _load("last_race_results.json")
    races = last_race["MRData"]["RaceTable"]["Races"]

    c_entries = c_stand["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"]
    half_c = copy.deepcopy(c_entries)
    for e in half_c:
        e["points"] = str(int(float(e["points"]) * 0.5))
    png = render_constructors_progression_chart("2026", [(1, half_c), (23, c_entries)])
    assert png is not None and png.startswith(b"\x89PNG")

    prev_d = copy.deepcopy(d_stand)
    d_entries = prev_d["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"]
    d_entries[0]["points"] = str(int(float(d_entries[0]["points"])) - 100)
    d_entries[1]["points"] = str(int(float(d_entries[1]["points"])) + 50)
    movers = compute_biggest_movers(d_stand, prev_d)
    assert movers["gainers"][0]["delta"] == 100.0
    assert movers["losers"][0]["delta"] == -50.0

    bundle = build_season_review_bundle(
        "2026",
        d_stand,
        c_stand,
        races,
        [],
        prev_driver_standings_data=prev_d,
        penalty_points_tracker={"Max Verstappen": {"total_12m": 4, "entries": []}},
    )
    assert bundle is not None
    assert bundle.headline.disable_notification is False
    assert "Drivers' Champion:" in bundle.headline.text
    assert "Constructors' Champion:" in bundle.headline.text
    assert "Season Stats" in bundle.stats_post.text
    assert "Biggest Movers vs 2025" in bundle.highlights_post.text
    assert "Max Verstappen" in bundle.highlights_post.text


def test_season_review_schedules_after_final_round_and_fires_once(tmp_path: Path) -> None:
    schedule = _load("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load("sportstimes_2027.json"), 2027)
    d_stand = _load("driver_standings.json")
    c_stand = _load("constructor_standings.json")
    last_race = _load("last_race_results.json")
    cal_hash, struct_hash = compute_calendar_hashes(cal_2027)

    sp = tmp_path / "state.json"
    export_dir = tmp_path / "site_data"
    save_state(
        BotState(
            active_season="2026",
            last_race={"season": "2026", "round": 22},
            last_qualifying={"season": "2026", "round": 23},
            last_sprint={"season": "2026", "round": 23},
            calendar_hash=cal_hash,
            calendar_structure_hash=struct_hash,
            pinned_standings_message_id=36,
            last_run="2026-12-06T12:00:00Z",
        ),
        sp,
    )

    msg_counter = iter(range(500, 600))
    mock_send = MagicMock(
        side_effect=lambda *a, **kw: SendResult(ok=True, message_id=next(msg_counter))
    )
    races = last_race["MRData"]["RaceTable"]["Races"]
    d_entries = d_stand["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"]
    c_entries = c_stand["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"]

    # 1. Final round (R23 of 23) finishes on 2026-12-06 -> schedules pending_season_review
    run_poll(
        state_path=sp,
        now=datetime(2026, 12, 6, 15, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        enable_stickers_override=True,
        export_data_dir=export_dir,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: last_race,
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: d_stand,
        fetch_constructor_standings_fn=lambda: c_stand,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_season_races_qualis_fn=lambda _s, _r: (
            races,
            [
                {
                    "season": "2026",
                    "round": "1",
                    "QualifyingResults": [
                        {
                            "position": "1",
                            "Driver": {
                                "driverId": "max_verstappen",
                                "code": "VER",
                                "givenName": "Max",
                                "familyName": "Verstappen",
                            },
                        }
                    ],
                }
            ],
        ),
        fetch_per_round_standings_fn=lambda _s, _r: [(1, d_entries), (23, d_entries)],
        fetch_per_round_constructor_standings_fn=lambda _s, _r: [(1, c_entries), (23, c_entries)],
        fetch_prev_driver_standings_fn=lambda _y: d_stand,
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
        edit_rich_fn=mock_send,
        send_sticker_fn=mock_send,
        send_photo_fn=mock_send,
        send_poll_fn=mock_send,
        stop_poll_fn=mock_send,
        set_chat_description_fn=mock_send,
    )
    st1 = load_state(sp)
    assert st1 is not None
    assert st1.pending_season_review is not None
    assert st1.pending_season_review["season"] == "2026"
    assert st1.pending_season_review["trigger_after_utc"] == "2026-12-07T06:00:00Z"
    assert (export_dir / "standings.json").exists()
    assert (export_dir / "season_stats.json").exists()

    # 2. Next day 09:00 EAT (06:00 UTC) -> fires Season Review and marks 2026 posted
    rep2 = run_poll(
        state_path=sp,
        now=datetime(2026, 12, 7, 6, 5, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        enable_stickers_override=True,
        export_data_dir=export_dir,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: last_race,
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: d_stand,
        fetch_constructor_standings_fn=lambda: c_stand,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_season_races_qualis_fn=lambda _s, _r: (
            races,
            [
                {
                    "season": "2026",
                    "round": "1",
                    "QualifyingResults": [
                        {
                            "position": "1",
                            "Driver": {
                                "driverId": "max_verstappen",
                                "code": "VER",
                                "givenName": "Max",
                                "familyName": "Verstappen",
                            },
                        }
                    ],
                }
            ],
        ),
        fetch_per_round_standings_fn=lambda _s, _r: [(1, d_entries), (23, d_entries)],
        fetch_per_round_constructor_standings_fn=lambda _s, _r: [(1, c_entries), (23, c_entries)],
        fetch_prev_driver_standings_fn=lambda _y: d_stand,
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
        edit_rich_fn=mock_send,
        send_sticker_fn=mock_send,
        send_photo_fn=mock_send,
        send_poll_fn=mock_send,
        stop_poll_fn=mock_send,
        set_chat_description_fn=mock_send,
    )
    assert any("season_review_headline" in s for s in rep2.posts_sent)
    assert any("season_review_drivers_chart" in s for s in rep2.posts_sent)
    assert any("season_review_constructors_chart" in s for s in rep2.posts_sent)
    assert any("season_review_stats" in s for s in rep2.posts_sent)
    assert any("season_review_highlights" in s for s in rep2.posts_sent)

    st2 = load_state(sp)
    assert st2 is not None
    assert "2026" in st2.posted_season_reviews
    assert st2.pending_season_review is None


def test_simulate_season_review_2026() -> None:
    rep = run_simulation("2026-12-07T09:00+03:00")
    types = [p.post_type for p in rep.planned_posts]
    assert "sticker_trophy" in types
    assert "season_review_headline" in types
    assert "season_review_drivers_chart" in types
    assert "season_review_constructors_chart" in types
    assert "season_review_stats" in types
    assert "season_review_highlights" in types
    stats_out = compute_season_stats([], [])
    assert stats_out == {"drivers": [], "teams": []}
