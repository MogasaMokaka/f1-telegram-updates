"""Tests for Part A polish fixes and Part B (Phase 3c OpenF1 + cleanup)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from bot.fia_documents import (
    FIADocument,
    build_fia_reply,
    enrich_car_numbers,
    find_summons_thread_id,
    format_document_caption,
    is_loud_fia_document,
    record_summons_thread,
    what_it_means_from_decision,
)
from bot.formatter import (
    TelegramPost,
    apply_quiet_hours,
    format_practice_results_post,
    format_session_recap_post,
    format_strategy_and_pit_post,
    is_quiet_hours_eat,
)
from bot.openf1 import (
    compute_practice_classification,
    extract_notable_race_control_events,
    summarize_stints_and_pits,
)
from bot.replay import cleanup_replay
from bot.state import BotState, load_state, save_state
from bot.telegram import SendResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_fia_car_enrichment_what_it_means_and_rich_reply() -> None:
    car_map = {"27": "Nico Hülkenberg", "1": "Lando Norris"}
    assert enrich_car_numbers("Infringement - Car 27 - Pit Lane Speeding", car_map) == (
        "Infringement - Car 27 (Nico Hülkenberg) - Pit Lane Speeding"
    )

    assert (
        what_it_means_from_decision("5 second time penalty.")
        == "5 seconds added to their race time."
    )
    assert (
        what_it_means_from_decision("Drop of 3 grid positions for the next Race.")
        == "Starts 3 places lower in the next Race."
    )
    assert (
        what_it_means_from_decision("Reprimand (Driving).")
        == "Official warning, no sporting penalty."
    )
    assert (
        what_it_means_from_decision("Drive-through penalty.")
        == "Must drive through the pit lane without stopping."
    )
    assert (
        what_it_means_from_decision("10 second stop and go penalty.")
        == "Must serve a stop-and-go penalty in the pit lane."
    )
    assert "Financial fine" in (what_it_means_from_decision("Fine of €5,000.") or "")
    assert what_it_means_from_decision("No further action.") == "No penalty issued."
    assert what_it_means_from_decision("Some unrecognized note.") is None

    pdf_bytes = (FIXTURES_DIR / "fia_sample_decision.pdf").read_bytes()
    doc = FIADocument(
        title="Infringement - Car 1 - Leaving the track",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="62",
        published="06.12.26 18:35 CET",
        pdf_url="https://www.fia.com/example.pdf",
    )
    cap = format_document_caption(doc, car_map=car_map)
    assert "Car 1 (Lando Norris)" in cap

    rich_html, plain_html = build_fia_reply(doc, pdf_bytes, car_map=car_map)
    assert "<table bordered striped>" in rich_html
    assert "What it means:" in rich_html
    assert "5 seconds added to their race time." in rich_html
    assert "Lando Norris" in plain_html


def test_fia_threading_and_loudness_rules() -> None:
    threads: dict[str, int] = {}
    summons = FIADocument(
        "Summons - Car 10 - Alleged impeding of Car 27",
        "Abu Dhabi Grand Prix",
        "20",
        "04.12.26 17:15 CET",
        "https://fia.com/s1.pdf",
    )
    decision = FIADocument(
        "Infringement - Car 10 - Unnecessarily impeding of Car 27",
        "Abu Dhabi Grand Prix",
        "25",
        "04.12.26 18:55 CET",
        "https://fia.com/d1.pdf",
    )
    deleted_laps = FIADocument(
        "Infringement - Free Practice 1 Deleted Lap Times",
        "Abu Dhabi Grand Prix",
        "15",
        "04.12.26 15:05 CET",
        "https://fia.com/dl.pdf",
    )

    record_summons_thread(summons, 55, threads)
    assert find_summons_thread_id(decision, threads) == 55
    assert find_summons_thread_id(deleted_laps, threads) is None

    assert is_loud_fia_document(summons) is False
    assert is_loud_fia_document(deleted_laps) is False
    assert is_loud_fia_document(decision, "No / Driver 10 - Gasly\nDecision Reprimand.") is False
    assert (
        is_loud_fia_document(decision, "No / Driver 10 - Gasly\nDecision No further action.")
        is False
    )
    assert (
        is_loud_fia_document(decision, "No / Driver 10 - Gasly\nDecision 5 second time penalty.")
        is True
    )


def test_quiet_hours_eat() -> None:
    # 21:00 UTC = 00:00 EAT (inside 23:00-07:00 EAT quiet hours)
    night_utc = datetime(2026, 12, 5, 21, 0, tzinfo=UTC)
    assert is_quiet_hours_eat(night_utc) is True

    grid_post = TelegramPost(post_type="starting_grid", text="Grid", disable_notification=False)
    race_post = TelegramPost(post_type="race_result", text="Race", disable_notification=False)
    q3_post = TelegramPost(post_type="qualifying_q3", text="Q3", disable_notification=False)

    assert apply_quiet_hours(grid_post, night_utc).disable_notification is True
    assert apply_quiet_hours(race_post, night_utc).disable_notification is False
    assert apply_quiet_hours(q3_post, night_utc).disable_notification is False


def test_openf1_practice_recap_and_strategy_from_real_fixture() -> None:
    sample = json.loads((FIXTURES_DIR / "openf1_sample.json").read_text(encoding="utf-8"))

    # 1. Practice classification
    rows = compute_practice_classification(sample["fp1_drivers"], sample["fp1_laps"])
    assert len(rows) > 0
    assert rows[0]["pos"] == 1
    assert rows[0]["gap"] == "—"
    prac_post = format_practice_results_post("Abu Dhabi Grand Prix", "FP1", rows)
    assert prac_post is not None
    assert prac_post.disable_notification is True
    assert prac_post.rich_html is not None and "<table bordered striped>" in prac_post.rich_html

    # 2. Race Control session recap
    notable = extract_notable_race_control_events(sample["race_control"])
    recap_post = format_session_recap_post("Abu Dhabi Grand Prix", "Race", notable)
    if notable:
        assert recap_post is not None
        assert recap_post.disable_notification is True
    assert format_session_recap_post("Abu Dhabi Grand Prix", "FP1", []) is None

    # 3. Tyre strategy & fastest pit stop
    strat = summarize_stints_and_pits(sample["race_drivers"], sample["stints"], sample["pit"])
    assert len(strat["rows"]) >= 10
    assert strat["fastest_pit"] is not None
    strat_post = format_strategy_and_pit_post(
        "Abu Dhabi Grand Prix", is_sprint=False, strategy_summary=strat
    )
    assert strat_post is not None
    assert strat_post.disable_notification is True
    assert "Fastest Pit Stop:" in strat_post.text
    assert strat_post.rich_html is not None and "<table bordered striped>" in strat_post.rich_html


def test_cleanup_replay_deletes_recorded_ids_and_clears_state(tmp_path: Path) -> None:
    sp = tmp_path / "state_replay.json"
    save_state(BotState(sent_message_ids=[41, 42, 43], pinned_standings_message_id=41), sp)

    with patch("bot.replay.delete_message", return_value=SendResult(ok=True)) as mock_del:
        deleted, errors = cleanup_replay(state_path=sp, delay=0.0)
        assert deleted == 3
        assert errors == []
        assert mock_del.call_count == 3

    cleared = load_state(sp)
    assert cleared is not None
    assert cleared.sent_message_ids == []
    assert cleared.pinned_standings_message_id is None
