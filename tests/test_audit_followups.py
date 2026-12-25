"""Tests for Phase 4 audit follow-ups: exclusive LiveWatcherDO ownership & OpenF1 date_end."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from bot.openf1_hook import _effective_ready_after
from bot.runner import run_poll
from bot.state import BotState
from bot.telegram import SendResult


def _base_kwargs(tmp_path: Path) -> dict:
    return {
        "state_path": tmp_path / "state.json",
        "now": datetime(2027, 3, 14, 14, 30, tzinfo=UTC),
        "enable_phase5_extras": True,
        "respect_source_gates": False,
        "fetch_schedule_fn": lambda _y: {
            "MRData": {
                "RaceTable": {
                    "Races": [
                        {
                            "season": "2027",
                            "round": "1",
                            "raceName": "Bahrain Grand Prix",
                            "date": "2027-03-14",
                            "time": "15:00:00Z",
                            "Circuit": {
                                "circuitId": "bahrain",
                                "Location": {"lat": "26.0", "long": "50.5"},
                            },
                        }
                    ]
                }
            }
        },
        "fetch_calendar_fn": lambda _y: {
            "season": 2027,
            "events": [
                {
                    "round": 1,
                    "name": "Bahrain Grand Prix",
                    "circuit_id": "bahrain",
                    "start_date": "2027-03-12",
                    "end_date": "2027-03-14",
                    "tbc": False,
                    "sessions": {"gp": "2027-03-14T15:00:00Z"},
                }
            ],
        },
        "fetch_drivers_fn": lambda _y: {},
        "fetch_openf1_car_map_fn": lambda _y: {},
        "fetch_race_fn": lambda: {"MRData": {"RaceTable": {"Races": []}}},
        "fetch_qualifying_fn": lambda: {"MRData": {"RaceTable": {"Races": []}}},
        "fetch_sprint_qualifying_fn": lambda: None,
        "skip_calendar_change_check": True,
        "fetch_sprint_fn": lambda: {"MRData": {"RaceTable": {"Races": []}}},
        "fetch_driver_standings_fn": lambda: {"MRData": {"StandingsTable": {"StandingsLists": []}}},
        "fetch_constructor_standings_fn": lambda: {
            "MRData": {"StandingsTable": {"StandingsLists": []}}
        },
        "fetch_fia_docs_fn": lambda **_kw: [],
        "fetch_youtube_fn": lambda: [],
    }


def test_python_yields_pinned_status_and_description_when_do_healthy(tmp_path: Path) -> None:
    sent_plain: list[str] = []
    descs: list[str] = []
    state = BotState(active_season=2027)
    kwargs = _base_kwargs(tmp_path)
    run_poll(
        **kwargs,
        initial_state_override=state,
        check_live_watcher_ok_fn=lambda: True,
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=99),
        pin_fn=lambda *_a, **_kw: SendResult(ok=True),
        delete_msg_fn=lambda *_a, **_kw: SendResult(ok=True),
        send_plain_fn=lambda text, **_kw: (
            sent_plain.append(text) or SendResult(ok=True, message_id=1)
        ),
        set_chat_description_fn=lambda text: descs.append(text) or SendResult(ok=True),
    )
    assert not any("starts in" in t for t in sent_plain)
    assert descs == []

    # When DO is down, Python takes over as fallback.
    run_poll(
        **kwargs,
        initial_state_override=BotState(active_season=2027),
        check_live_watcher_ok_fn=lambda: False,
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=99),
        pin_fn=lambda *_a, **_kw: SendResult(ok=True),
        delete_msg_fn=lambda *_a, **_kw: SendResult(ok=True),
        send_plain_fn=lambda text, **_kw: (
            sent_plain.append(text) or SendResult(ok=True, message_id=2)
        ),
        set_chat_description_fn=lambda text: descs.append(text) or SendResult(ok=True),
    )
    assert any("starts in" in t for t in sent_plain)
    assert len(descs) == 1


def test_openf1_effective_ready_after_respects_date_end() -> None:
    start = datetime(2027, 3, 14, 15, 0, tzinfo=UTC)
    assert _effective_ready_after(start, 120, None) == start + timedelta(minutes=125)
    # Red-flagged race ending 3h after start must wait until date_end + 5 min.
    delayed = {"date_end": "2027-03-14T18:00:00Z"}
    assert _effective_ready_after(start, 120, delayed) == datetime(2027, 3, 14, 18, 5, tzinfo=UTC)
