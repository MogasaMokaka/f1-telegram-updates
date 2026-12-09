"""Tests for Phase 6E: FIA full summaries, race archive (2021+), and incremental exports."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from bot.archive import (
    build_round_archive_payload,
    rebuild_season_index,
    rebuild_seasons_manifest,
)
from bot.data_export import build_fia_export, export_site_data
from bot.fia_documents import FIADocument


def test_build_fia_export_categories_and_summary(monkeypatch) -> None:
    docs = [
        FIADocument(
            title="Infringement - Car 4 - Track Limits",
            grand_prix="2026 Abu Dhabi Grand Prix",
            doc_number="51",
            published="06.12.26 19:15 CET",
            pdf_url="https://www.fia.com/doc51.pdf",
        ),
        FIADocument(
            title="Summons - Car 1 - Alleged Impeding",
            grand_prix="2026 Abu Dhabi Grand Prix",
            doc_number="49",
            published="06.12.26 18:10 CET",
            pdf_url="https://www.fia.com/doc49.pdf",
        ),
        FIADocument(
            title="Final Race Classification",
            grand_prix="2026 Abu Dhabi Grand Prix",
            doc_number="55",
            published="06.12.26 20:00 CET",
            pdf_url="https://www.fia.com/doc55.pdf",
        ),
        FIADocument(
            title="Race Director's Event Notes",
            grand_prix="2026 Abu Dhabi Grand Prix",
            doc_number="1",
            published="03.12.26 12:00 CET",
            pdf_url="https://www.fia.com/doc1.pdf",
        ),
    ]

    sample_text = (
        "No / Driver 4 - Lando Norris\n"
        "Competitor McLaren Formula 1 Team\n"
        "Session Race\n"
        "Fact Car 4 left the track without justifiable reason multiple times.\n"
        "Infringement Breach of Article 33.3 of the FIA Formula One Sporting Regulations.\n"
        "Decision 5 second time penalty. 1 penalty point (total of 3 for the 12 month period).\n"
    )

    monkeypatch.setattr(
        "bot.data_export.extract_pdf_text",
        lambda pdf_bytes: sample_text if pdf_bytes == b"pdf-51" else "",
    )

    def fake_download(url: str) -> tuple[bytes, str]:
        if url.endswith("doc51.pdf"):
            return b"pdf-51", "doc51.pdf"
        return b"other", "other.pdf"

    out = build_fia_export(
        docs,
        "2026-12-09T20:00:00Z",
        car_map={"4": "Lando Norris", "1": "Max Verstappen"},
        download_pdf_fn=fake_download,
    )
    assert out is not None
    by_num = {d["doc_number"]: d for d in out["documents"]}

    assert by_num["51"]["category"] == "penalties"
    assert by_num["49"]["category"] == "summons"
    assert by_num["55"]["category"] == "classifications"
    assert by_num["1"]["category"] == "notes"

    d51 = by_num["51"]
    assert "Lando Norris" in d51["title"]
    assert d51["session"] == "Race"
    assert "5 second time penalty" in d51["one_line_decision"]
    assert d51["fields"].get("driver")
    assert d51["what_it_means"]


def test_archive_round_payload_historical_and_sprint_shootout(tmp_path: Path) -> None:
    race_2023 = {
        "season": "2023",
        "round": "17",
        "raceName": "Qatar Grand Prix",
        "date": "2023-10-08",
        "Circuit": {
            "circuitId": "losail",
            "circuitName": "Losail International Circuit",
            "Location": {"locality": "Al Daayen", "country": "Qatar"},
        },
        "Results": [
            {
                "position": "1",
                "number": "1",
                "grid": "1",
                "status": "Finished",
                "points": "26",
                "Time": {"time": "1:27:39.168"},
                "FastestLap": {"rank": "1", "lap": "56", "Time": {"time": "1:24.319"}},
                "Driver": {
                    "code": "VER",
                    "givenName": "Max",
                    "familyName": "Verstappen",
                    "permanentNumber": "33",
                },
                "Constructor": {"name": "Red Bull"},
            },
            {
                "position": "2",
                "number": "81",
                "grid": "6",
                "status": "Finished",
                "points": "18",
                "Time": {"time": "+4.833"},
                "Driver": {
                    "code": "PIA",
                    "givenName": "Oscar",
                    "familyName": "Piastri",
                    "permanentNumber": "81",
                },
                "Constructor": {"name": "McLaren"},
            },
            {
                "position": "10",
                "number": "77",
                "grid": "12",
                "status": "Finished",
                "points": "1",
                "Time": {"time": "+45.000"},
                "Driver": {
                    "code": "BOT",
                    "givenName": "Valtteri",
                    "familyName": "Bottas",
                    "permanentNumber": "77",
                },
                "Constructor": {"name": "Alfa Romeo"},
            },
        ],
    }
    quali_2023 = {
        "season": "2023",
        "round": "17",
        "QualifyingResults": [
            {
                "position": "1",
                "number": "1",
                "Q1": "1:25.007",
                "Q2": "1:24.483",
                "Q3": "1:23.778",
                "Driver": {"code": "VER", "givenName": "Max", "familyName": "Verstappen"},
                "Constructor": {"name": "Red Bull"},
            },
            {
                "position": "12",
                "number": "22",
                "Q1": "1:25.800",
                "Q2": "1:25.400",
                "Driver": {"code": "TSU", "givenName": "Yuki", "familyName": "Tsunoda"},
                "Constructor": {"name": "AlphaTauri"},
            },
            {
                "position": "18",
                "number": "2",
                "Q1": "1:26.500",
                "Driver": {"code": "SAR", "givenName": "Logan", "familyName": "Sargeant"},
                "Constructor": {"name": "Williams"},
            },
        ],
    }
    sprint_2023 = {
        "season": "2023",
        "round": "17",
        "SprintResults": [
            {
                "position": "1",
                "number": "81",
                "grid": "1",
                "status": "Finished",
                "points": "8",
                "Time": {"time": "35:01.297"},
                "Driver": {"code": "PIA", "givenName": "Oscar", "familyName": "Piastri"},
                "Constructor": {"name": "McLaren"},
            }
        ],
    }

    payload = build_round_archive_payload(
        2023,
        17,
        race_2023,
        quali_2023,
        sprint_2023,
        updated_at="2026-12-09T20:00:00Z",
    )
    assert payload["season"] == "2023"
    assert payload["round"] == 17
    assert payload["is_sprint"] is True
    assert payload["sprint_quali_label"] == "Sprint Shootout"
    assert payload["results"][0]["number"] == "1"
    assert payload["results"][2]["team"] == "Alfa Romeo"
    assert payload["fastest_lap"]["code"] == "VER"
    assert payload["movers"]["gainers"][0] == {"code": "PIA", "delta": 4}
    assert payload["knocked_out_q2"] == ["Yuki Tsunoda"]
    assert payload["knocked_out_q1"] == ["Logan Sargeant"]

    # Write round, rebuild index & manifest
    rd_file = tmp_path / "results" / "2023" / "17.json"
    rd_file.parent.mkdir(parents=True, exist_ok=True)
    rd_file.write_text(json.dumps(payload), encoding="utf-8")
    rebuild_season_index(2023, tmp_path)
    rebuild_seasons_manifest(tmp_path)

    idx = json.loads((tmp_path / "results" / "2023" / "index.json").read_text(encoding="utf-8"))
    assert idx["rounds"][0]["winner"] == "Max Verstappen"
    assert idx["rounds"][0]["pole"] == "Max Verstappen"
    assert idx["rounds"][0]["is_sprint"] is True

    manifest = json.loads((tmp_path / "results" / "seasons.json").read_text(encoding="utf-8"))
    assert manifest["seasons"] == ["2023"]
    assert manifest["latest"] == "2023"


def test_incremental_archive_export_via_export_site_data(tmp_path: Path) -> None:
    last_race = {
        "MRData": {
            "RaceTable": {
                "Races": [
                    {
                        "season": "2026",
                        "round": "23",
                        "raceName": "Abu Dhabi Grand Prix",
                        "date": "2026-12-06",
                        "Circuit": {"circuitId": "yas_marina", "circuitName": "Yas Marina Circuit"},
                        "Results": [
                            {
                                "position": "1",
                                "number": "1",
                                "grid": "1",
                                "status": "Finished",
                                "points": "25",
                                "Driver": {
                                    "code": "VER",
                                    "givenName": "Max",
                                    "familyName": "Verstappen",
                                },
                                "Constructor": {"name": "Red Bull"},
                            }
                        ],
                    }
                ]
            }
        }
    }
    written = export_site_data(
        output_dir=tmp_path,
        now_utc=datetime(2026, 12, 9, 20, 0, tzinfo=UTC),
        last_race_data=last_race,
    )
    assert "results/2026/23.json" in written
    assert (tmp_path / "results" / "2026" / "23.json").exists()
    assert (tmp_path / "results" / "2026" / "index.json").exists()
    assert (tmp_path / "results" / "seasons.json").exists()
