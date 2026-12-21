"""Regression tests for FIA identity dedup, summons parser, car-map season, and grouping."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

import bot.fia_documents as fia_mod
from bot.data_export import build_fia_export
from bot.fia_documents import (
    FIADocument,
    build_fia_reply,
    build_grouped_fia_reply,
    fia_doc_identity_key,
    fia_pdf_text_hash,
    fia_url_identity_key,
    group_incident_fia_docs,
    infer_fia_doc_season,
    normalize_fia_pdf_url,
)
from bot.runner import run_poll
from bot.state import BotState
from bot.telegram import SendResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"
STEWARD_NAMES = ("Garry Connelly", "Mathieu Remmerie", "Vitantonio Liuzzi", "Mohammed Al Hashmi")
CAR_MAP_2026 = {
    "1": "Lando Norris",
    "3": "Max Verstappen",
    "51": "Rafael Camara",
    "63": "George Russell",
    "81": "Oscar Piastri",
    "87": "Oliver Bearman",
}


def _doc65(url: str | None = None) -> FIADocument:
    return FIADocument(
        title="Summons - Car 1 - Right of Review (Document 62)",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="65",
        published="09.12.26 11:30 CET",
        pdf_url=url
        or "https://www.fia.com/system/files/documents/doc_65_-_2026_abu_dhabi_grand_prix_-_summons_-_car_1_-_right_of_review_document_62.pdf",
    )


def _doc66(url: str | None = None) -> FIADocument:
    return FIADocument(
        title="Summons - FIA - Right of Review (Document 62)",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="66",
        published="09.12.26 11:45 CET",
        pdf_url=url
        or "https://www.fia.com/system/files/documents/doc_66_-_2026_abu_dhabi_grand_prix_-_summons_-_fia_-_right_of_review_document_62.pdf",
    )


def _doc40() -> FIADocument:
    return FIADocument(
        title="Decision - Qualifying SC2-SC1 Times",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="40",
        published="05.12.26 16:50 CET",
        pdf_url="https://www.fia.com/system/files/decision-document/2026_abu_dhabi_grand_prix_-_decision_-_qualifying_sc2-sc1_times.pdf",
    )


def _doc36() -> FIADocument:
    return FIADocument(
        title="Summons - Car 3 - Alleged unsafe release by Car 87",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="36",
        published="05.12.26 15:59 CET",
        pdf_url="https://www.fia.com/system/files/decision-document/2026_abu_dhabi_grand_prix_-_summons_-_car_3_-_alleged_unsafe_release_by_car_87.pdf",
    )


def test_fia_identity_dedup_rename_and_content_change(tmp_path: Path) -> None:
    """Renamed FIA PDF URLs must not repost; changed PDF text posts one silent Updated reply."""
    orig_url = _doc65().pdf_url
    renamed_url = orig_url.replace("_document_62.pdf", "_document_62_.pdf")
    assert normalize_fia_pdf_url(orig_url) == normalize_fia_pdf_url(renamed_url)
    assert fia_doc_identity_key(_doc65(orig_url)) == "2026|abu-dhabi|doc:65"
    assert fia_url_identity_key(orig_url) == "2026|abu-dhabi|doc:65"

    pdf65 = (FIXTURES_DIR / "fia_doc_65_right_of_review_car1.pdf").read_bytes()
    pdf66 = (FIXTURES_DIR / "fia_doc_66_right_of_review_fia.pdf").read_bytes()

    # 1) Legacy state migration: only posted_fia_docs had orig_url (no posted_fia_doc_keys)
    migrated = BotState.from_dict({"posted_fia_docs": [orig_url]})
    assert "2026|abu-dhabi|doc:65" in migrated.posted_fia_doc_keys

    # 2) Same content under renamed URL -> silently recorded, zero Telegram posts
    from bot.fia_documents import extract_pdf_text

    orig_hash = fia_pdf_text_hash(extract_pdf_text(pdf65))
    st_same = BotState(
        active_season="2026",
        posted_fia_docs=[orig_url],
        posted_fia_doc_keys=["2026|abu-dhabi|doc:65"],
        fia_doc_records={
            "2026|abu-dhabi|doc:65": {
                "url": orig_url,
                "message_id": 355,
                "text_hash": orig_hash,
                "updated_at": "2026-12-09T19:00:20Z",
            }
        },
        last_race={"season": "2026", "round": 23},
        last_qualifying={"season": "2026", "round": 23},
        posted_season_reviews=["2026"],
    )
    doc_calls: list[str] = []
    plain_calls: list[tuple[str, int | None, bool]] = []

    def _fake_send_doc(_b: bytes, fn: str, _cap: str, **_kw: object) -> SendResult:
        doc_calls.append(fn)
        return SendResult(ok=True, message_id=900)

    def _fake_send_plain(
        text: str,
        *,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
        **_kw: object,
    ) -> SendResult:
        plain_calls.append((text, reply_to_message_id, disable_notification))
        return SendResult(ok=True, message_id=901)

    state_file = tmp_path / "state_same.json"
    cal_2027 = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            }
        ],
    }

    run_poll(
        state_path=state_file,
        initial_state_override=st_same,
        now=datetime(2026, 12, 10, 22, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: CAR_MAP_2026 if str(s) == "2026" else {},
        fetch_openf1_car_map_fn=lambda _y: {},
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [_doc65(renamed_url)],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf65, "doc65.pdf"),
        send_doc_fn=_fake_send_doc,
        send_plain_fn=_fake_send_plain,
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=902, used_rich=True),
    )
    assert doc_calls == []
    assert plain_calls == []

    # 3) Changed PDF content under renamed URL -> ONE silent "🔄 Updated:" reply to original msg 355
    state_file2 = tmp_path / "state_changed.json"
    run_poll(
        state_path=state_file2,
        initial_state_override=st_same,
        now=datetime(2026, 12, 10, 22, 35, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: CAR_MAP_2026 if str(s) == "2026" else {},
        fetch_openf1_car_map_fn=lambda _y: {},
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [_doc65(renamed_url)],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf66, "doc65_changed.pdf"),
        send_doc_fn=_fake_send_doc,
        send_plain_fn=_fake_send_plain,
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=902, used_rich=True),
    )
    assert doc_calls == []
    assert len(plain_calls) == 1
    upd_text, reply_to, silent = plain_calls[0]
    assert "🔄 <b>Updated:</b>" in upd_text
    assert "Car 1 (Lando Norris)" in upd_text
    assert reply_to == 355
    assert silent is True


def test_fia_summons_parser_right_of_review_and_standard() -> None:
    """Dedicated summons handler parses Docs 65, 66, 36 into rich KV tables without signatures."""
    pdf65 = (FIXTURES_DIR / "fia_doc_65_right_of_review_car1.pdf").read_bytes()
    rich65, plain65 = build_fia_reply(_doc65(), pdf65, car_map=CAR_MAP_2026)
    assert "<table bordered striped>" in rich65
    assert "McLaren Mastercard F1 Team" in rich65
    assert "Car 1 (Lando Norris)" in rich65
    assert "Doc 65" in rich65
    assert "11:00 CET (13:00 EAT)" in rich65
    assert "Virtual (video conference)" in rich65
    assert "Document 62" in rich65
    assert "Article 14.1.1" in rich65
    assert "Article B1.8.6" in rich65
    assert "What it means:" in rich65
    assert "reopen Document 62" in rich65
    for sig in STEWARD_NAMES:
        assert sig not in rich65 and sig not in plain65

    pdf66 = (FIXTURES_DIR / "fia_doc_66_right_of_review_fia.pdf").read_bytes()
    rich66, plain66 = build_fia_reply(_doc66(), pdf66, car_map=CAR_MAP_2026)
    assert "<table bordered striped>" in rich66
    assert "Tim Malyon (FIA)" in rich66
    assert "11:00 CET (13:00 EAT)" in rich66
    assert "What it means:" in rich66
    for sig in STEWARD_NAMES:
        assert sig not in rich66 and sig not in plain66

    pdf36 = (FIXTURES_DIR / "fia_doc_36_summons_car3.pdf").read_bytes()
    rich36, plain36 = build_fia_reply(_doc36(), pdf36, car_map=CAR_MAP_2026)
    assert "<table bordered striped>" in rich36
    assert "Oracle Red Bull Racing" in rich36
    assert "Car 3 (Max Verstappen)" in rich36
    assert "19:30 local (18:30 EAT)" in rich36
    assert "19:30 local (18:30 EAT)" in plain36
    assert "Article B1.6.2a" in rich36
    assert "<th>Reason</th>" in rich36
    assert "Car 87 (Oliver Bearman)" in rich36
    assert "What it means:" in rich36
    for sig in STEWARD_NAMES:
        assert sig not in rich36 and sig not in plain36


def test_fia_doc40_no_cover_bleed_and_no_signatures() -> None:
    """Doc 40 cover page and stewards' signatures must never bleed into extracted fields."""
    pdf40 = (FIXTURES_DIR / "fia_doc_40_sc2_sc1_times.pdf").read_bytes()
    rich40, plain40 = build_fia_reply(_doc40(), pdf40, car_map=CAR_MAP_2026)
    assert "<table bordered striped>" in rich40
    assert "<th>Session</th><td>Qualifying</td>" in rich40
    assert "No further action." in rich40
    assert "No penalty issued." in rich40
    assert "Enclosed" not in rich40 and "Enclosed" not in plain40
    assert "Title Decision" not in rich40 and "Title Decision" not in plain40
    for sig in STEWARD_NAMES:
        assert sig not in rich40 and sig not in plain40


def test_fia_car_map_offseason_resolves_doc_season(tmp_path: Path) -> None:
    """Off-season rollover to 2027 must still resolve 2026 car_map for 2026 FIA documents."""
    assert infer_fia_doc_season(_doc65()) == "2026"
    pdf65 = (FIXTURES_DIR / "fia_doc_65_right_of_review_car1.pdf").read_bytes()
    queried_seasons: list[str] = []
    sent_captions: list[str] = []

    def _fake_drivers(season: str | int) -> dict[str, str]:
        queried_seasons.append(str(season))
        return CAR_MAP_2026 if str(season) == "2026" else {}

    def _fake_send_doc(_b: bytes, _fn: str, caption: str, **_kw: object) -> SendResult:
        sent_captions.append(caption)
        return SendResult(ok=True, message_id=700)

    st = BotState(
        active_season="2026",
        last_race={"season": "2026", "round": 23},
        last_qualifying={"season": "2026", "round": 23},
        posted_season_reviews=["2026"],
    )
    cal_2027 = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            }
        ],
    }

    run_poll(
        state_path=tmp_path / "state.json",
        initial_state_override=st,
        now=datetime(2026, 12, 10, 22, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=_fake_drivers,
        fetch_openf1_car_map_fn=lambda _y: {},
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [_doc65()],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf65, "doc65.pdf"),
        send_doc_fn=_fake_send_doc,
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=701, used_rich=True),
        send_plain_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=702),
    )
    assert queried_seasons[0] == "2026"
    assert len(sent_captions) == 1
    assert "Car 1 (Lando Norris)" in sent_captions[0]


def test_fia_grouping_by_reference_and_party_column() -> None:
    """Docs 65 & 66 share Document 62 within 15 min -> grouped with Party column (Car 1 + FIA)."""
    d65, d66 = _doc65(), _doc66()
    groups = group_incident_fia_docs([d65, d66])
    assert len(groups) == 1
    assert len(groups[0]) == 2

    pdf65 = (FIXTURES_DIR / "fia_doc_65_right_of_review_car1.pdf").read_bytes()
    pdf66 = (FIXTURES_DIR / "fia_doc_66_right_of_review_fia.pdf").read_bytes()
    rich, plain = build_grouped_fia_reply([(d65, pdf65), (d66, pdf66)], car_map=CAR_MAP_2026)
    assert "<th>Party</th>" in rich
    assert "Car 1 (Lando Norris)" in rich
    assert "Tim Malyon (FIA)" in rich
    assert "11:00 CET (13:00 EAT)" in rich
    assert "What it means:" in rich
    # Both rows share "Right of Review (Document 62)": a Role column replaces the repeated Summary
    assert "<th>Role</th>" in rich and "<th>Summary</th>" not in rich
    assert "<td>Petitioner (McLaren)</td>" in rich
    assert "<td>FIA representative</td>" in rich
    assert rich.count("Right of Review (Document 62)") == 1  # header only
    assert "Subject:" not in rich  # already in the header
    assert ": Petitioner (McLaren)" in plain and ": FIA representative" in plain
    for sig in STEWARD_NAMES:
        assert sig not in rich and sig not in plain

    # Unrelated solo track-limits infringements at the same timestamp must NOT be grouped
    tl1 = FIADocument(
        "Infringement - Car 30 - Leaving the track multiple times",
        "Abu Dhabi Grand Prix",
        "52",
        "06.12.26 15:40 CET",
        "https://www.fia.com/tl1.pdf",
    )
    tl2 = FIADocument(
        "Infringement - Car 23 - Leaving the track multiple times",
        "Abu Dhabi Grand Prix",
        "53",
        "06.12.26 15:40 CET",
        "https://www.fia.com/tl2.pdf",
    )
    assert len(group_incident_fia_docs([tl1, tl2])) == 2


def test_fia_car_map_strict_per_season_no_previous_season_fallback(tmp_path: Path) -> None:
    """A season X FIA doc must ONLY use season X's driver list (never season X-1)."""
    doc_2027 = FIADocument(
        title="Summons - Car 1 - Alleged unsafe release",
        grand_prix="Bahrain Grand Prix",
        doc_number="12",
        published="12.03.27 14:00 AST",
        pdf_url="https://www.fia.com/system/files/documents/doc_12_-_2027_bahrain_grand_prix_-_summons_-_car_1_-_alleged_unsafe_release.pdf",
    )
    assert infer_fia_doc_season(doc_2027) == "2027"
    pdf_bytes = (FIXTURES_DIR / "fia_doc_65_right_of_review_car1.pdf").read_bytes()
    cal_2027 = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            }
        ],
    }

    def _base_state() -> BotState:
        return BotState(
            active_season="2026",
            last_race={"season": "2026", "round": 23},
            last_qualifying={"season": "2026", "round": 23},
            posted_season_reviews=["2026"],
        )

    # 1) 2027 doc while 2027 data is empty -> MUST show "Car 1" (no name), never 2026's Norris
    queried_j1: list[str] = []
    queried_o1: list[int] = []
    caps_1: list[str] = []
    exp_1 = tmp_path / "exp_2027_empty"

    run_poll(
        state_path=tmp_path / "state_1.json",
        initial_state_override=_base_state(),
        now=datetime(2027, 3, 12, 11, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        export_data_dir=exp_1,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2027", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: (
            queried_j1.append(str(s)),
            CAR_MAP_2026 if str(s) == "2026" else {},
        )[1],
        fetch_openf1_car_map_fn=lambda y: (queried_o1.append(int(y)), {})[1],
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_driver_standings_fn=lambda: {},
        fetch_constructor_standings_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [doc_2027],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf_bytes, "doc12.pdf"),
        send_doc_fn=lambda _b, _fn, cap, **_kw: (
            caps_1.append(cap),
            SendResult(ok=True, message_id=801),
        )[1],
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=802, used_rich=True),
        send_plain_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=803),
    )
    assert queried_j1 == ["2027"]
    assert queried_o1 == [2027]
    assert len(caps_1) == 1
    assert "Car 1" in caps_1[0]
    assert "Lando Norris" not in caps_1[0]
    assert "Car 1 (" not in caps_1[0]
    fia_json_1 = json.loads((exp_1 / "fia.json").read_text(encoding="utf-8"))
    assert fia_json_1["season"] == "2027"
    assert "Car 1" in fia_json_1["documents"][0]["title"]
    assert "Lando Norris" not in fia_json_1["documents"][0]["title"]
    assert "Car 1 (" not in fia_json_1["documents"][0]["title"]

    # 2) 2026 doc in the 2026/27 off-season -> MUST show "Car 1 (Lando Norris)" in TG & fia.json
    queried_j2: list[str] = []
    caps_2: list[str] = []
    exp_2 = tmp_path / "exp_2026_offseason"

    run_poll(
        state_path=tmp_path / "state_2.json",
        initial_state_override=_base_state(),
        now=datetime(2026, 12, 10, 22, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        export_data_dir=exp_2,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: (
            queried_j2.append(str(s)),
            CAR_MAP_2026 if str(s) == "2026" else {},
        )[1],
        fetch_openf1_car_map_fn=lambda _y: {},
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_driver_standings_fn=lambda: {},
        fetch_constructor_standings_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [_doc65()],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf_bytes, "doc65.pdf"),
        send_doc_fn=lambda _b, _fn, cap, **_kw: (
            caps_2.append(cap),
            SendResult(ok=True, message_id=811),
        )[1],
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=812, used_rich=True),
        send_plain_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=813),
    )
    assert queried_j2 == ["2026"]
    assert len(caps_2) == 1
    assert "Car 1 (Lando Norris)" in caps_2[0]
    fia_json_2 = json.loads((exp_2 / "fia.json").read_text(encoding="utf-8"))
    assert fia_json_2["season"] == "2026"
    assert "Car 1 (Lando Norris)" in fia_json_2["documents"][0]["title"]

    # 3a) 2027 doc after 2027 Jolpica data exists -> uses 2027 name in TG & fia.json
    car_map_2027 = {"1": "Oscar Piastri"}
    caps_3: list[str] = []
    exp_3 = tmp_path / "exp_2027_jolpica"

    run_poll(
        state_path=tmp_path / "state_3.json",
        initial_state_override=_base_state(),
        now=datetime(2027, 3, 12, 11, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        export_data_dir=exp_3,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2027", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: car_map_2027 if str(s) == "2027" else CAR_MAP_2026,
        fetch_openf1_car_map_fn=lambda _y: {},
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_driver_standings_fn=lambda: {},
        fetch_constructor_standings_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [doc_2027],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf_bytes, "doc12.pdf"),
        send_doc_fn=lambda _b, _fn, cap, **_kw: (
            caps_3.append(cap),
            SendResult(ok=True, message_id=821),
        )[1],
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=822, used_rich=True),
        send_plain_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=823),
    )
    assert len(caps_3) == 1
    assert "Car 1 (Oscar Piastri)" in caps_3[0]
    assert "Lando Norris" not in caps_3[0]
    fia_json_3 = json.loads((exp_3 / "fia.json").read_text(encoding="utf-8"))
    assert fia_json_3["season"] == "2027"
    assert "Car 1 (Oscar Piastri)" in fia_json_3["documents"][0]["title"]

    # 3b) 2027 doc when Jolpica 2027 is empty but OpenF1 2027 exists -> uses OpenF1 2027 name
    caps_4: list[str] = []
    exp_4 = tmp_path / "exp_2027_openf1"

    run_poll(
        state_path=tmp_path / "state_4.json",
        initial_state_override=_base_state(),
        now=datetime(2027, 3, 12, 11, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        export_data_dir=exp_4,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2027", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: CAR_MAP_2026 if str(s) == "2026" else {},
        fetch_openf1_car_map_fn=lambda y: car_map_2027 if int(y) == 2027 else CAR_MAP_2026,
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_driver_standings_fn=lambda: {},
        fetch_constructor_standings_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [doc_2027],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf_bytes, "doc12.pdf"),
        send_doc_fn=lambda _b, _fn, cap, **_kw: (
            caps_4.append(cap),
            SendResult(ok=True, message_id=831),
        )[1],
        send_rich_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=832, used_rich=True),
        send_plain_fn=lambda *_a, **_kw: SendResult(ok=True, message_id=833),
    )
    assert len(caps_4) == 1
    assert "Car 1 (Oscar Piastri)" in caps_4[0]
    fia_json_4 = json.loads((exp_4 / "fia.json").read_text(encoding="utf-8"))
    assert fia_json_4["season"] == "2027"
    assert "Car 1 (Oscar Piastri)" in fia_json_4["documents"][0]["title"]

    # 4) Defense-in-depth: build_fia_export refuses mismatched car_map_season
    exported = build_fia_export(
        [doc_2027],
        "2027-03-12T11:30:00Z",
        car_map=CAR_MAP_2026,
        car_map_season="2026",
    )
    assert exported is not None
    assert exported["season"] == "2027"
    assert "Car 1" in exported["documents"][0]["title"]
    assert "Lando Norris" not in exported["documents"][0]["title"]
    assert "Car 1 (" not in exported["documents"][0]["title"]


def test_fia_consistency_check_reexports_and_alerts_on_persistent_mismatch(
    tmp_path: Path,
) -> None:
    """Channel <-> fia.json mismatch re-exports; persistent mismatch alerts max once per hour."""
    doc65 = _doc65()
    pdf65 = (FIXTURES_DIR / "fia_doc_65_right_of_review_car1.pdf").read_bytes()
    cal_2027 = {
        "season": "2027",
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "start_date": "2027-03-12",
                "end_date": "2027-03-14",
                "sessions": {"gp": "2027-03-14T15:00:00Z"},
            }
        ],
    }

    def _stale_fia_json(exp_dir: Path) -> None:
        exp_dir.mkdir(parents=True, exist_ok=True)
        stale = {
            "season": "2026",
            "grand_prix": "Abu Dhabi Grand Prix",
            "documents": [
                {
                    "title": "Summons - Car 1 - Right of Review (Document 62)",
                    "grand_prix": "Abu Dhabi Grand Prix",
                    "doc_number": "65",
                    "published": doc65.published,
                    "pdf_url": doc65.pdf_url,
                    "category": "summons",
                    "session": "Weekend",
                    "one_line_decision": "Stewards' summons",
                    "fields": {},
                    "what_it_means": None,
                    "driver_rows": [],
                }
            ],
            "updated_at": "2026-12-10T20:00:00Z",
        }
        (exp_dir / "fia.json").write_text(json.dumps(stale), encoding="utf-8")

    def _recorded_state() -> BotState:
        return BotState(
            active_season="2026",
            posted_fia_docs=[doc65.pdf_url],
            posted_fia_doc_keys=["2026|abu-dhabi|doc:65"],
            fia_doc_records={
                "2026|abu-dhabi|doc:65": {
                    "url": doc65.pdf_url,
                    "message_id": 355,
                    "text_hash": "abc",
                    "title": "Summons - Car 1 (Lando Norris) - Right of Review (Document 62)",
                    "party": "Car 1 (Lando Norris)",
                    "driver": "Lando Norris",
                    "updated_at": "2026-12-10T20:00:00Z",
                }
            },
            last_race={"season": "2026", "round": 23},
            last_qualifying={"season": "2026", "round": 23},
            posted_season_reviews=["2026"],
        )

    # 1) Auto-heal: stale fia.json is re-exported with 2026 car_map -> zero mismatch alerts
    exp_heal = tmp_path / "exp_heal"
    _stale_fia_json(exp_heal)
    alerts_1: list[tuple[str, bool]] = []
    run_poll(
        state_path=tmp_path / "state_heal.json",
        initial_state_override=_recorded_state(),
        now=datetime(2026, 12, 10, 22, 30, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        export_data_dir=exp_heal,
        fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _y: cal_2027,
        fetch_drivers_fn=lambda s: CAR_MAP_2026 if str(s) == "2026" else {},
        fetch_openf1_car_map_fn=lambda _y: {},
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_driver_standings_fn=lambda: {},
        fetch_constructor_standings_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [doc65],
        fetch_youtube_fn=lambda: [],
        download_pdf_fn=lambda _u: (pdf65, "doc65.pdf"),
        send_plain_fn=lambda text, *, disable_notification=False, **_kw: (
            alerts_1.append((text, disable_notification)),
            SendResult(ok=True, message_id=950),
        )[1],
    )
    assert alerts_1 == []
    healed = json.loads((exp_heal / "fia.json").read_text(encoding="utf-8"))
    assert "Car 1 (Lando Norris)" in healed["documents"][0]["title"]

    # 2) Persistent mismatch (re-export still lacks driver name) -> silent alert max 1/hour
    exp_bad = tmp_path / "exp_bad"
    _stale_fia_json(exp_bad)
    state_bad_path = tmp_path / "state_bad.json"
    alerts_2: list[tuple[str, bool]] = []

    def _run_persistent(ts: datetime, st_override: BotState | None) -> None:
        run_poll(
            state_path=state_bad_path,
            initial_state_override=st_override,
            now=ts,
            respect_source_gates=False,
            skip_calendar_change_check=True,
            export_data_dir=exp_bad,
            fetch_schedule_fn=lambda _s: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
            fetch_calendar_fn=lambda _y: cal_2027,
            fetch_drivers_fn=lambda _s: {},
            fetch_openf1_car_map_fn=lambda _y: {},
            fetch_race_fn=lambda: {},
            fetch_qualifying_fn=lambda: {},
            fetch_sprint_qualifying_fn=lambda: None,
            fetch_sprint_fn=lambda: {},
            fetch_driver_standings_fn=lambda: {},
            fetch_constructor_standings_fn=lambda: {},
            fetch_fia_docs_fn=lambda **_kw: [doc65],
            fetch_youtube_fn=lambda: [],
            download_pdf_fn=lambda _u: (pdf65, "doc65.pdf"),
            send_plain_fn=lambda text, *, disable_notification=False, **_kw: (
                alerts_2.append((text, disable_notification)),
                SendResult(ok=True, message_id=960),
            )[1],
        )

    _run_persistent(datetime(2026, 12, 10, 22, 30, tzinfo=UTC), _recorded_state())
    assert len(alerts_2) == 1
    assert "🛠 Bot status: data mismatch fia" in alerts_2[0][0]
    assert alerts_2[0][1] is True

    # 15 minutes later -> suppressed by 1-hour rate limit
    _run_persistent(datetime(2026, 12, 10, 22, 45, tzinfo=UTC), None)
    assert len(alerts_2) == 1

    # 65 minutes later -> allowed again
    _run_persistent(datetime(2026, 12, 10, 23, 35, tzinfo=UTC), None)
    assert len(alerts_2) == 2
    assert "🛠 Bot status: data mismatch fia" in alerts_2[1][0]


def _summons_text(doc_no: str, team: str, car_driver: str, reason: str) -> str:
    return (
        f"Document {doc_no}\nDate 04 December 2026\nTo The Team Manager,\n{team}\n"
        f"Time 17:15\nNo / Driver {car_driver}\nReason {reason}\n"
    )


def _patch_pdf_text(monkeypatch: pytest.MonkeyPatch, texts: dict[bytes, str]) -> None:
    fake: Callable[[bytes], str] = lambda b: texts[b]  # noqa: E731
    monkeypatch.setattr(fia_mod, "extract_pdf_text", fake)


def test_grouped_summons_same_reason_uses_role_column_and_subject_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s1 = FIADocument(
        "Summons - Car 81 - Alleged collision with Car 63",
        "Abu Dhabi Grand Prix",
        "40",
        "06.12.26 15:40 CET",
        "https://fia.com/s40.pdf",
    )
    s2 = FIADocument(
        "Summons - Car 63 - Alleged collision with Car 81",
        "Abu Dhabi Grand Prix",
        "41",
        "06.12.26 15:41 CET",
        "https://fia.com/s41.pdf",
    )
    reason = "Alleged collision between Car 81 and Car 63 at Turn 6."
    _patch_pdf_text(
        monkeypatch,
        {
            b"s40": _summons_text("40", "McLaren Mastercard F1 Team", "81 - Oscar Piastri", reason),
            b"s41": _summons_text(
                "41", "Mercedes-AMG PETRONAS F1 Team", "63 - George Russell", reason
            ),
        },
    )
    rich, plain = build_grouped_fia_reply([(s1, b"s40"), (s2, b"s41")], car_map=CAR_MAP_2026)
    assert "<th>Role</th>" in rich and "<th>Summary</th>" not in rich
    assert rich.count("<td>Summoned driver</td>") == 2
    # The shared reason is not in the party-list header, so it is kept once as a Subject line
    assert rich.count("Subject:") == 1
    assert rich.count("Alleged collision between Car 81 (Oscar Piastri)") == 1
    assert plain.count("Alleged collision between") == 1
    assert plain.count(": Summoned driver") == 2


def test_grouped_summons_different_summaries_keep_summary_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s1 = FIADocument(
        "Summons - Car 81 - Alleged impeding of Car 63",
        "Abu Dhabi Grand Prix",
        "42",
        "06.12.26 15:40 CET",
        "https://fia.com/s42.pdf",
    )
    s2 = FIADocument(
        "Summons - Car 63 - Alleged impeding by Car 81",
        "Abu Dhabi Grand Prix",
        "43",
        "06.12.26 15:41 CET",
        "https://fia.com/s43.pdf",
    )
    _patch_pdf_text(
        monkeypatch,
        {
            b"s42": _summons_text(
                "42",
                "McLaren Mastercard F1 Team",
                "81 - Oscar Piastri",
                "Alleged impeding of Car 63 at Turn 9.",
            ),
            b"s43": _summons_text(
                "43",
                "Mercedes-AMG PETRONAS F1 Team",
                "63 - George Russell",
                "Alleged impeding by Car 81 at Turn 9.",
            ),
        },
    )
    rich, _plain = build_grouped_fia_reply([(s1, b"s42"), (s2, b"s43")], car_map=CAR_MAP_2026)
    assert "<th>Summary</th>" in rich and "<th>Role</th>" not in rich
    assert "Subject:" not in rich
    assert "Alleged impeding of Car 63 (George Russell) at Turn 9." in rich


def _doc67() -> FIADocument:
    return FIADocument(
        title="Decision - McLaren Right of Review (Document 62)",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="67",
        published="12.12.26 09:15 CET",
        pdf_url="https://www.fia.com/system/files/documents/doc_67_-_2026_abu_dhai_grand_prix_-_decision_-_mclaren_right_of_review_document_62.pdf",
    )


_CONSTRUCTORS_2026 = [
    {"position": 2, "name": "Ferrari"},
    {"position": 3, "name": "Red Bull Racing"},
    {"position": 4, "name": "McLaren"},
]


def test_fia_doc67_right_of_review_all_rulings_and_final_outcome() -> None:
    """Doc 67: Ruling 1 admissible, Ruling 2 REJECTED. Both show; the end result is "no"."""
    from bot.fia_documents import _format_party_label, extract_pdf_text

    pdf67 = (FIXTURES_DIR / "fia_doc_67_right_of_review_decision.pdf").read_bytes()
    ctx = {"reviewed_decision": "5 second time penalty.", "constructors": _CONSTRUCTORS_2026}
    rich, plain = build_grouped_fia_reply([(_doc67(), pdf67)], car_map=CAR_MAP_2026, context=ctx)

    assert "— Rejected</h1>" in rich
    assert "<tr><th>Subject</th><td>Car 1 (Lando Norris)</td></tr>" in rich
    assert "<tr><th>Petitioner</th><td>McLaren</td></tr>" in rich
    assert "<tr><th>Opposing party</th><td>Red Bull</td></tr>" in rich
    assert (
        "<th>Ruling 1</th><td>Petition admissible (only for sporting fairness, Art 14.4.2" in rich
    )
    assert "no precedent). Can be appealed." in rich
    r2 = rich.split("<th>Ruling 2</th>")[1]
    assert r2.startswith("<td>Petition rejected on the merits")
    for bit in (
        "360° onboard footage is new and relevant but not significant",
        "it was available before the original decision",
        "all four criteria must be met",
        "Document 62 stands",
        "Not appealable (Art 14.3)",
    ):
        assert bit in r2
    want = (
        "<b>What it means:</b> Petition rejected - Norris's 5s penalty stands, "
        "Red Bull keeps P3 in the constructors'"
    )
    assert want in rich and want in plain
    assert "Ruling 2" in plain and "Ruling 1" in plain
    for name in STEWARD_NAMES:
        assert name not in rich
    # Without context it still never says "yes": the end result is the rejection.
    rich_nc, _ = build_fia_reply(_doc67(), pdf67, car_map=CAR_MAP_2026)
    assert "Petition rejected - Document 62 stands" in rich_nc
    # Party recorded for state / fia.json: the subject car, never the title fragment.
    party = _format_party_label(_doc67(), {}, {}, CAR_MAP_2026, text=extract_pdf_text(pdf67))
    assert party == "Car 1 (Lando Norris)"


def test_fia_ruling_negative_wording_never_reads_as_yes() -> None:
    from bot.fia_documents import ruling_outcome

    for no in (
        "The petition is not admissible.",
        "The petition of review is inadmissible.",
        "The protest is rejected.",
        "The appeal is dismissed.",
        "No further action.",
        "The petition does not meet the standard required.",
        "The request is refused.",
        "The protest is not upheld.",
    ):
        assert ruling_outcome(no) == "no", no
    for yes in ("The petition of review is admissible.", "The protest is upheld."):
        assert ruling_outcome(yes) == "yes", yes
    assert ruling_outcome("The Stewards heard the team.") is None


def test_fia_doc67_export_lists_every_ruling_with_context() -> None:
    pdf67 = (FIXTURES_DIR / "fia_doc_67_right_of_review_decision.pdf").read_bytes()
    pdf62 = (FIXTURES_DIR / "fia_sample_decision.pdf").read_bytes()
    doc62 = FIADocument(
        title="Infringement - Car 1 - Leaving the track and gaining an advantage",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="62",
        published="06.12.26 18:35 CET",
        pdf_url="https://www.fia.com/system/files/decision-document/doc62.pdf",
    )
    texts = {_doc67().pdf_url: pdf67, doc62.pdf_url: pdf62}
    payload = build_fia_export(
        [_doc67(), doc62],
        "2026-12-12T10:00:00Z",
        car_map=CAR_MAP_2026,
        car_map_season="2026",
        download_pdf_fn=lambda url: (texts[url], "x.pdf"),
        constructors_by_season=lambda season: _CONSTRUCTORS_2026 if season == "2026" else None,
    )
    assert payload is not None
    d67 = payload["documents"][0]
    assert d67["fields"]["driver"] == "Lando Norris"
    assert d67["fields"]["subject"] == "Car 1 (Lando Norris)"
    assert len(d67["fields"]["rulings"]) == 2
    assert d67["fields"]["rulings"][0].startswith("Ruling 1: Petition admissible")
    assert d67["fields"]["rulings"][1].startswith("Ruling 2: Petition rejected")
    assert d67["fields"]["decision"].startswith("Petition rejected")
    assert d67["what_it_means"].startswith("Petition rejected - Norris's")
    assert "Red Bull keeps P3 in the constructors'" in d67["what_it_means"]
