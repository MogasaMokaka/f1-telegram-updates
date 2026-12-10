"""Tests for Phase 6F: DNF rule (Barcelona 2026), movers, teammate battles, and season stats."""

from __future__ import annotations

import json
from pathlib import Path

from bot.archive import compute_season_stats_from_archive
from bot.data_export import compute_season_stats
from bot.extras import compute_teammate_battles
from bot.formatter_base import (
    _compute_movers,
    classify_dnf,
    is_classified_finish,
    is_dnf_result,
    is_finished_status,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_dnf_rule_barcelona_2026_antonelli() -> None:
    """Kimi Antonelli retired late in Barcelona 2026 (classified P16, status='Retired') -> DNF."""
    barca_path = REPO_ROOT / "site" / "data" / "results" / "2026" / "7.json"
    assert barca_path.exists()
    barca = json.loads(barca_path.read_text(encoding="utf-8"))
    by_code = {r["code"]: r for r in barca["results"]}

    ant = by_code["ANT"]
    assert ant["position_text"] == "16"
    assert ant["status"] == "Retired"
    assert classify_dnf(ant) == (True, True)
    assert is_dnf_result(ant) is True
    assert is_classified_finish(ant) is False

    # Unclassified retirement (Alonso, position_text='R')
    alo = by_code["ALO"]
    assert classify_dnf(alo) == (True, False)
    assert is_classified_finish(alo) is False

    # Normal finisher & lapped finishers are NOT DNFs
    assert is_finished_status("Finished") is True
    assert is_finished_status("+1 Lap") is True
    assert is_finished_status("+2 Laps") is True
    assert is_finished_status("Lapped") is True
    assert is_finished_status("Electrical") is False
    assert is_finished_status("Retired") is False

    # DNS / Withdrew / DSQ are neither DNF nor classified finish
    for special in (
        {"positionText": "W", "status": "Did not start"},
        {"positionText": "W", "status": "Withdrew"},
        {"positionText": "D", "status": "Disqualified"},
    ):
        assert classify_dnf(special) == (False, False)
        assert is_classified_finish(special) is False


def test_movers_and_teammate_battles_exclude_classified_retirements() -> None:
    race = {
        "Results": [
            {
                "position": "1",
                "positionText": "1",
                "grid": "4",
                "status": "Finished",
                "Driver": {"driverId": "russell", "code": "RUS"},
                "Constructor": {"constructorId": "mercedes", "name": "Mercedes"},
            },
            {
                "position": "16",
                "positionText": "16",
                "grid": "2",
                "status": "Retired",
                "Driver": {"driverId": "antonelli", "code": "ANT"},
                "Constructor": {"constructorId": "mercedes", "name": "Mercedes"},
            },
            {
                "position": "10",
                "positionText": "10",
                "grid": "7",
                "status": "+1 Lap",
                "Driver": {"driverId": "norris", "code": "NOR"},
                "Constructor": {"constructorId": "mclaren", "name": "McLaren"},
            },
        ]
    }

    # Movers: ANT dropped 14 places due to classified retirement -> must NOT appear in losers
    gainers, losers = _compute_movers(race["Results"])
    assert gainers == [("RUS", 3)]
    assert losers == [("NOR", -3)]

    # Teammate battles: RUS finished, ANT had classified retirement -> race H2H must be 0-0
    standings = {
        "MRData": {
            "StandingsTable": {
                "StandingsLists": [
                    {
                        "DriverStandings": [
                            {"Driver": {"driverId": "russell"}, "points": "25"},
                            {"Driver": {"driverId": "antonelli"}, "points": "0"},
                        ]
                    }
                ]
            }
        }
    }
    battles = compute_teammate_battles([race], [], standings)
    assert len(battles) == 1
    assert battles[0]["race_h2h"] == "0–0"


def test_compute_season_stats_counts_classified_retirements() -> None:
    race = {
        "Results": [
            {
                "position": "16",
                "positionText": "16",
                "grid": "3",
                "status": "Electrical",
                "Driver": {
                    "driverId": "antonelli",
                    "code": "ANT",
                    "givenName": "Andrea Kimi",
                    "familyName": "Antonelli",
                },
                "Constructor": {"constructorId": "mercedes", "name": "Mercedes"},
            },
            {
                "position": "1",
                "positionText": "1",
                "grid": "2",
                "status": "Finished",
                "Driver": {
                    "driverId": "russell",
                    "code": "RUS",
                    "givenName": "George",
                    "familyName": "Russell",
                },
                "Constructor": {"constructorId": "mercedes", "name": "Mercedes"},
            },
        ]
    }
    stats = compute_season_stats([race], [])
    by_code = {d["code"]: d for d in stats["drivers"]}
    assert by_code["ANT"]["dnfs"] == 1
    assert by_code["ANT"]["classified_retirements"] == 1
    assert by_code["ANT"]["avg_grid"] == 3.0
    assert by_code["ANT"]["avg_finish"] is None
    assert by_code["RUS"]["dnfs"] == 0
    assert by_code["RUS"]["best_finish"] == 1


def test_archive_season_stats_2026_antonelli_dnf() -> None:
    stats = compute_season_stats_from_archive(2026, output_dir=REPO_ROOT / "site" / "data")
    assert stats is not None
    by_code = {d["code"]: d for d in stats["drivers"]}
    assert by_code["ANT"]["dnfs"] >= 1
    assert by_code["ANT"]["classified_retirements"] >= 1
    assert by_code["ANT"]["best_finish"] == 1
