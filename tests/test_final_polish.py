"""Tests for Final Polish: pin service message guard, 13-month state pruning, and 2027 rollover simulation."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import MagicMock

from bot.runner import run_poll
from bot.simulator import run_simulation
from bot.state import BotState, load_state, prune_old_state, save_state
import bot.telegram as tg


def test_pin_service_message_guard_skips_delete_if_another_send_happened() -> None:
    # Case 1: Nothing sent since pin -> deletes id+1
    del_mock_1 = MagicMock(return_value=tg.SendResult(ok=True))
    pin_mock_1 = MagicMock(return_value=tg.SendResult(ok=True))
    pres1, deleted1 = tg.pin_and_try_delete_service_message(
        500, pin_fn=pin_mock_1, delete_fn=del_mock_1
    )
    assert pres1.ok is True
    assert deleted1 is True
    del_mock_1.assert_called_once_with(501)

    # Case 2: Bot sends another message during/after pin -> MUST skip deleting id+1!
    del_mock_2 = MagicMock(return_value=tg.SendResult(ok=True))

    def _pin_with_interleaved_send(msg_id: int, **kwargs):
        tg._bump_send_seq()
        return tg.SendResult(ok=True)

    pres2, deleted2 = tg.pin_and_try_delete_service_message(
        500, pin_fn=_pin_with_interleaved_send, delete_fn=del_mock_2
    )
    assert pres2.ok is True
    assert deleted2 is False
    assert del_mock_2.call_count == 0


def test_prune_old_state_drops_records_older_than_13_months() -> None:
    now = datetime(2027, 4, 1, 12, 0, tzinfo=timezone.utc)
    st = BotState(
        active_season="2027",
        posted_fia_docs=["https://fia.com/old.pdf", "https://fia.com/recent.pdf"],
        fia_doc_timestamps={
            "https://fia.com/old.pdf": "2025-12-01T10:00:00Z",      # > 13 months old -> drop
            "https://fia.com/recent.pdf": "2027-03-14T10:00:00Z",   # recent -> keep
        },
        posted_youtube_videos=["old_vid", "recent_vid"],
        youtube_video_timestamps={
            "old_vid": "2026-01-01T10:00:00Z",     # > 13 months old -> drop
            "recent_vid": "2027-03-14T18:00:00Z",  # recent -> keep
        },
        penalty_points={
            "Old Driver": {"entries": [{"date": "2025-11-01", "points": 2}], "total_12m": 2},
            "Mixed Driver": {
                "entries": [
                    {"date": "2025-10-01", "points": 2},  # > 13 months -> drop
                    {"date": "2027-03-14", "points": 3},  # recent -> keep
                ],
                "total_12m": 5,
            },
        },
        pinned_standings_message_id=400,
    )

    removed = prune_old_state(st, now)
    assert removed == 4  # 1 FIA + 1 YT + 2 penalty entries
    assert st.posted_fia_docs == ["https://fia.com/recent.pdf"]
    assert st.posted_youtube_videos == ["recent_vid"]
    assert "Old Driver" not in st.penalty_points
    assert st.penalty_points["Mixed Driver"]["total_12m"] == 3
    assert st.pinned_standings_message_id == 400  # everything else kept untouched


def test_2027_rollover_simulations() -> None:
    # 1. Testing day 1 end
    r1 = run_simulation("2027-02-24T17:00+03:00")
    assert any(p.post_type == "testing_day" for p in r1.planned_posts)

    # 2. Bahrain FP1 (sprint weekend)
    r2 = run_simulation("2027-03-12T13:00")
    assert any(p.post_type == "practice_result" for p in r2.planned_posts)

    # 3. Post-Bahrain 2027 race rollover (new pin + unpin prev #36 + Car 99 unmapped)
    r3 = run_simulation("2027-03-14T20:00+03:00")
    assert any("SEND+PIN + UNPIN prev #36" in s for s in r3.posts_sent)
    fia_posts = [p for p in r3.planned_posts if p.post_type == "fia_document"]
    assert fia_posts
    assert "Car 12 (Kimi Antonelli)" in fia_posts[0].text
    assert "Car 99" in fia_posts[0].text
    assert "Car 99 (" not in fia_posts[0].text


def test_real_rollover_reads_pinned_id_from_state_file_and_unpins_351(tmp_path: Path) -> None:
    """Confirm real rollover reads pinned_standings_message_id=351 from state.json and unpins #351."""
    fixtures = Path(__file__).resolve().parent / "fixtures"
    base_race = json.loads((fixtures / "last_race_results.json").read_text(encoding="utf-8"))
    d_st = json.loads((fixtures / "driver_standings.json").read_text(encoding="utf-8"))
    c_st = json.loads((fixtures / "constructor_standings.json").read_text(encoding="utf-8"))

    # Stamp race & standings as 2027 Round 1 (Bahrain GP)
    base_race["MRData"]["RaceTable"]["season"] = "2027"
    base_race["MRData"]["RaceTable"]["round"] = "1"
    base_race["MRData"]["RaceTable"]["Races"][0]["season"] = "2027"
    base_race["MRData"]["RaceTable"]["Races"][0]["round"] = "1"
    base_race["MRData"]["RaceTable"]["Races"][0]["raceName"] = "Bahrain Grand Prix"
    base_race["MRData"]["RaceTable"]["Races"][0]["date"] = "2027-03-14"
    d_st["MRData"]["StandingsTable"]["season"] = "2027"
    d_st["MRData"]["StandingsTable"]["StandingsLists"][0]["season"] = "2027"
    d_st["MRData"]["StandingsTable"]["StandingsLists"][0]["round"] = "1"
    c_st["MRData"]["StandingsTable"]["season"] = "2027"
    c_st["MRData"]["StandingsTable"]["StandingsLists"][0]["season"] = "2027"
    c_st["MRData"]["StandingsTable"]["StandingsLists"][0]["round"] = "1"

    cal_2027 = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "is_sprint": True,
                "tbc": False,
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            }
        ],
    }

    sp = tmp_path / "state.json"
    save_state(
        BotState(
            active_season="2026",
            last_race={"season": "2026", "round": 23},
            pinned_standings_message_id=351,
        ),
        sp,
    )

    msg_counter = iter(range(900, 920))
    send_rich = MagicMock(side_effect=lambda *a, **kw: tg.SendResult(ok=True, message_id=next(msg_counter), used_rich=True))
    send_plain = MagicMock(side_effect=lambda *a, **kw: tg.SendResult(ok=True, message_id=next(msg_counter)))
    pin_fn = MagicMock(return_value=tg.SendResult(ok=True))
    unpin_fn = MagicMock(return_value=tg.SendResult(ok=True))

    run_poll(
        state_path=sp,
        now=datetime(2027, 3, 14, 17, 30, tzinfo=timezone.utc),
        skip_calendar_change_check=True,
        respect_source_gates=False,
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_race_fn=lambda: base_race,
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: d_st,
        fetch_constructor_standings_fn=lambda: c_st,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [],
        send_rich_fn=send_rich,
        send_plain_fn=send_plain,
        pin_fn=pin_fn,
        unpin_fn=unpin_fn,
    )

    # New 2027 standings pinned (message_id=901), and REAL 2026 standings #351 unpinned!
    pin_fn.assert_called_once_with(901, disable_notification=True)
    unpin_fn.assert_called_once_with(351)

    saved = load_state(sp)
    assert saved is not None
    assert saved.active_season == "2027"
    assert saved.pinned_standings_message_id == 901
    assert saved.previous_season_pinned_standings_id is None
