"""Tests for bot.state, FIA filter, per-run cap, keepalive rule, baseline, and polling."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from bot.f1_data import normalize_sportstimes_calendar
from bot.fia_documents import FIADocument, is_notable_fia_document
from bot.runner import MAX_FIA_POSTS_PER_RUN, run_poll
from bot.state import (
    BotState,
    compute_calendar_hashes,
    is_newer_round,
    load_state,
    make_round_ref,
    save_state,
    should_run_weekly_keepalive,
)
from bot.telegram import SendResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def _sample_fia_doc(num: int, title: str) -> FIADocument:
    return FIADocument(
        title=title,
        grand_prix="Abu Dhabi Grand Prix",
        doc_number=str(num),
        published="06.12.26 19:00 CET",
        pdf_url=f"https://www.fia.com/system/files/decision-document/doc_{num}.pdf",
    )


def _sample_qualifying_payload(season: str = "2026", round_num: str = "23") -> dict:
    return {
        "MRData": {
            "RaceTable": {
                "season": season,
                "round": round_num,
                "Races": [
                    {
                        "season": season,
                        "round": round_num,
                        "raceName": "Abu Dhabi Grand Prix",
                        "date": "2026-12-05",
                        "QualifyingResults": [
                            {
                                "position": "1",
                                "Driver": {
                                    "code": "VER",
                                    "givenName": "Max",
                                    "familyName": "Verstappen",
                                },
                                "Constructor": {"name": "Red Bull"},
                                "Q1": "1:23.000",
                                "Q2": "1:22.500",
                                "Q3": "1:22.100",
                            }
                        ],
                    }
                ],
            }
        }
    }


def _sample_sprint_payload(season: str = "2026", round_num: str = "22") -> dict:
    return {
        "MRData": {
            "RaceTable": {
                "season": season,
                "round": round_num,
                "Races": [
                    {
                        "season": season,
                        "round": round_num,
                        "raceName": "Qatar Grand Prix",
                        "date": "2026-11-28",
                        "SprintResults": [
                            {
                                "position": "1",
                                "positionText": "1",
                                "points": "8",
                                "laps": "19",
                                "status": "Finished",
                                "Time": {"time": "27:10.123"},
                                "Driver": {
                                    "code": "ANT",
                                    "givenName": "Andrea Kimi",
                                    "familyName": "Antonelli",
                                },
                                "Constructor": {"name": "Mercedes"},
                            }
                        ],
                    }
                ],
            }
        }
    }


def test_state_atomic_save_and_load_and_round_compare(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    assert load_state(state_file) is None

    st = BotState(
        posted_fia_docs=["https://www.fia.com/a.pdf"],
        last_race={"season": "2026", "round": 23},
        last_qualifying={"season": "2026", "round": 23},
        last_sprint={"season": "2026", "round": 22},
        calendar_hash="abc",
        calendar_structure_hash="def",
        last_run="2026-12-09T14:00:00Z",
    )
    save_state(st, state_file)
    loaded = load_state(state_file)
    assert loaded == st

    assert is_newer_round(make_round_ref("2026", "24"), make_round_ref("2026", "23")) is True
    assert is_newer_round(make_round_ref("2027", "1"), make_round_ref("2026", "23")) is True
    assert is_newer_round(make_round_ref("2026", "23"), make_round_ref("2026", "23")) is False
    assert is_newer_round(make_round_ref("2026", "22"), make_round_ref("2026", "23")) is False


def test_fia_document_filter() -> None:
    should_post = [
        "Decision - Car 51 - Alleged failing to follow Race Directors Instructions",
        "Infringement - Car 1 - Leaving the track and gaining an advantage",
        "Summons - Car 63 - Leaving the track",
        "Race Director's Event Notes",
        "Final Race Classification",
        "Provisional Race Classification",
        "Final Qualifying Classification",
        "Provisional Sprint Classification",
        "Penalty - Car 14 - Unsafe release",
    ]
    should_skip = [
        "Championship Points",
        "Race Scrutineering",
        "Entry List",
        "Car Presentation Submissions",
        "Pirelli Preview",
        "New PU Elements for this Competition",
        "Final Starting Grid",
    ]
    for title in should_post:
        assert is_notable_fia_document(_sample_fia_doc(1, title)) is True, (
            f"Expected notable: {title}"
        )
    for title in should_skip:
        assert is_notable_fia_document(_sample_fia_doc(2, title)) is False, (
            f"Expected skip: {title}"
        )


def test_baseline_records_everything_and_sends_nothing(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    schedule = _load_fixture("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)
    race = _load_fixture("last_race_results.json")
    docs = [
        _sample_fia_doc(64, "Championship Points"),
        _sample_fia_doc(63, "Final Race Classification"),
    ]

    send_rich = MagicMock()
    send_plain = MagicMock()
    send_doc = MagicMock()

    report = run_poll(
        state_path=state_file,
        force_baseline=False,  # state.json doesn't exist -> auto baseline!
        dry_run=False,
        now=datetime(2026, 12, 9, 14, 0, tzinfo=UTC),
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload(),
        fetch_fia_docs_fn=lambda **_: docs,
        send_rich_fn=send_rich,
        send_plain_fn=send_plain,
        send_doc_fn=send_doc,
    )

    assert report.is_baseline is True
    assert report.state_written is True
    assert send_rich.call_count == 0
    assert send_plain.call_count == 0
    assert send_doc.call_count == 0

    saved = load_state(state_file)
    assert saved is not None
    assert saved.last_race == {"season": "2026", "round": 23}
    assert saved.last_qualifying == {"season": "2026", "round": 23}
    assert saved.last_sprint == {"season": "2026", "round": 22}
    assert len(saved.posted_fia_docs) == 2
    assert saved.calendar_hash is not None


def test_change_detection_and_dry_run_and_timeout(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    schedule = _load_fixture("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)
    race = _load_fixture("last_race_results.json")
    d_stand = _load_fixture("driver_standings.json")
    c_stand = _load_fixture("constructor_standings.json")
    cal_hash, struct_hash = compute_calendar_hashes(cal_2027)

    # Seed state one round behind on race/quali/sprint and with old calendar hash
    initial_state = BotState(
        posted_fia_docs=[],
        last_race={"season": "2026", "round": 22},
        last_qualifying={"season": "2026", "round": 22},
        last_sprint={"season": "2026", "round": 21},
        calendar_hash="old_hash",
        calendar_structure_hash=struct_hash,  # structure unchanged -> next_race only
        last_run="2026-12-08T12:00:00Z",
    )
    save_state(initial_state, state_file)

    send_rich = MagicMock(return_value=SendResult(ok=True, message_id=500, used_rich=True))
    send_plain = MagicMock(return_value=SendResult(ok=True, message_id=501))
    edit_rich = MagicMock(return_value=SendResult(ok=True, message_id=500, used_rich=True))
    pin_msg = MagicMock(return_value=SendResult(ok=True))

    # First: dry-run must change neither state.json nor Telegram
    dry_report = run_poll(
        state_path=state_file,
        dry_run=True,
        quali_split_delay=0.0,
        enable_stickers_override=False,
        now=datetime(2026, 12, 9, 14, 0, tzinfo=UTC),
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload("2026", "23"),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload("2026", "22"),
        fetch_driver_standings_fn=lambda: d_stand,
        fetch_constructor_standings_fn=lambda: c_stand,
        fetch_fia_docs_fn=lambda **_: [],
        send_rich_fn=send_rich,
        send_plain_fn=send_plain,
        edit_rich_fn=edit_rich,
        pin_fn=pin_msg,
    )
    # quali_q3 + sprint (+ standings, reply) + race (+ standings, reply) + next_race = 8
    assert len(dry_report.posts_sent) == 8
    assert send_rich.call_count == 0
    assert load_state(state_file) == initial_state

    # Now live run: simulate timeout (delivery_uncertain) on race -> still marked posted!
    send_rich.side_effect = [
        SendResult(ok=True, message_id=501, used_rich=True),  # quali_q3
        SendResult(ok=True, message_id=502, used_rich=True),  # sprint
        SendResult(ok=True, message_id=503, used_rich=True),  # standings (pinned)
        SendResult(ok=False, delivery_uncertain=True, error="timeout"),  # race
        SendResult(ok=True, message_id=505, used_rich=True),  # next_race
    ]
    live_report = run_poll(
        state_path=state_file,
        dry_run=False,
        quali_split_delay=0.0,
        enable_stickers_override=False,
        now=datetime(2026, 12, 9, 14, 0, tzinfo=UTC),
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload("2026", "23"),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload("2026", "22"),
        fetch_driver_standings_fn=lambda: d_stand,
        fetch_constructor_standings_fn=lambda: c_stand,
        fetch_fia_docs_fn=lambda **_: [],
        send_rich_fn=send_rich,
        send_plain_fn=send_plain,
        edit_rich_fn=edit_rich,
        pin_fn=pin_msg,
    )
    assert live_report.state_written is True
    updated = load_state(state_file)
    assert updated is not None
    assert updated.last_race == {"season": "2026", "round": 23}
    assert updated.last_qualifying == {"season": "2026", "round": 23}
    assert updated.last_sprint == {"season": "2026", "round": 22}
    assert updated.calendar_hash == cal_hash


def test_fia_per_run_cap_and_skip_marking(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    schedule = _load_fixture("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)
    race = _load_fixture("last_race_results.json")
    cal_hash, struct_hash = compute_calendar_hashes(cal_2027)

    save_state(
        BotState(
            posted_fia_docs=[],
            last_race={"season": "2026", "round": 23},
            last_qualifying={"season": "2026", "round": 23},
            last_sprint={"season": "2026", "round": 22},
            calendar_hash=cal_hash,
            calendar_structure_hash=struct_hash,
            last_run="2026-12-09T10:00:00Z",
        ),
        state_file,
    )

    # 7 notable docs + 1 non-notable doc (listed newest-first like FIA website)
    docs = [
        _sample_fia_doc(77, "Decision - Car 7"),
        _sample_fia_doc(76, "Decision - Car 6"),
        _sample_fia_doc(75, "Decision - Car 5"),
        _sample_fia_doc(74, "Decision - Car 4"),
        _sample_fia_doc(73, "Decision - Car 3"),
        _sample_fia_doc(72, "Decision - Car 2"),
        _sample_fia_doc(71, "Decision - Car 1"),
        _sample_fia_doc(70, "Race Scrutineering"),  # non-notable -> skipped & marked seen
    ]
    sample_pdf = (FIXTURES_DIR / "fia_sample_decision.pdf").read_bytes()

    send_doc = MagicMock(return_value=SendResult(ok=True, message_id=600))
    send_rich = MagicMock(return_value=SendResult(ok=True, message_id=601, used_rich=True))

    report = run_poll(
        state_path=state_file,
        dry_run=False,
        now=datetime(2026, 12, 9, 14, 0, tzinfo=UTC),
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload(),
        fetch_fia_docs_fn=lambda **_: docs,
        download_pdf_fn=lambda _: (sample_pdf, "doc.pdf"),
        send_doc_fn=send_doc,
        send_rich_fn=send_rich,
    )

    assert len(report.fia_docs_sent) == MAX_FIA_POSTS_PER_RUN == 5
    assert len(report.fia_docs_skipped) == 1
    assert report.fia_docs_deferred == 2
    assert send_doc.call_count == 5
    assert send_rich.call_count == 5

    saved = load_state(state_file)
    assert saved is not None
    # 1 skipped + 5 posted = 6 marked seen; 2 newest notable docs remain unmarked!
    assert len(saved.posted_fia_docs) == 6
    assert docs[0].pdf_url not in saved.posted_fia_docs
    assert docs[1].pdf_url not in saved.posted_fia_docs
    assert docs[-1].pdf_url in saved.posted_fia_docs


def test_keepalive_rule_only_writes_on_monday_once(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    schedule = _load_fixture("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)
    race = _load_fixture("last_race_results.json")
    cal_hash, struct_hash = compute_calendar_hashes(cal_2027)

    base = BotState(
        posted_fia_docs=[],
        last_race={"season": "2026", "round": 23},
        last_qualifying={"season": "2026", "round": 23},
        last_sprint={"season": "2026", "round": 22},
        calendar_hash=cal_hash,
        calendar_structure_hash=struct_hash,
        last_run="2026-12-09T14:00:00Z",  # Wednesday
    )
    save_state(base, state_file)

    mock_send = MagicMock(return_value=SendResult(ok=True, message_id=1))

    wed = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
    assert should_run_weekly_keepalive(base, wed) is False
    quiet_kwargs: dict = dict(
        state_path=state_file,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload(),
        fetch_fia_docs_fn=lambda **_: [],
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
    )
    # First Wednesday run inside the 7-day post-race window: one-off seeding of the amended-results
    # watch for the already-posted R23 race/quali (no Telegram posts) is persisted once.
    rep_seed = run_poll(now=wed - timedelta(minutes=5), **quiet_kwargs)
    assert rep_seed.state_written is True
    assert rep_seed.posts_sent == []
    assert mock_send.call_count == 0
    seeded = load_state(state_file)
    assert seeded is not None
    assert "2026-R23-race" in seeded.result_watch

    # Wednesday (quiet run) -> should NOT write state.json
    rep_wed = run_poll(
        state_path=state_file,
        now=wed,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload(),
        fetch_fia_docs_fn=lambda **_: [],
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
    )
    assert rep_wed.state_written is False
    assert rep_wed.keepalive_updated is False

    # Next Monday (2026-12-14) -> SHOULD update last_run once
    mon_1 = datetime(2026, 12, 14, 0, 15, tzinfo=UTC)
    assert should_run_weekly_keepalive(base, mon_1) is True
    rep_mon1 = run_poll(
        state_path=state_file,
        now=mon_1,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload(),
        fetch_fia_docs_fn=lambda **_: [],
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
    )
    assert rep_mon1.state_written is True
    assert rep_mon1.keepalive_updated is True

    # Later on the SAME Monday (before 09:00 EAT digest) -> should NOT write again
    mon_2 = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)
    rep_mon2 = run_poll(
        state_path=state_file,
        now=mon_2,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _sample_qualifying_payload(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: _sample_sprint_payload(),
        fetch_fia_docs_fn=lambda **_: [],
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
    )
    assert rep_mon2.state_written is False
    assert rep_mon2.keepalive_updated is False
