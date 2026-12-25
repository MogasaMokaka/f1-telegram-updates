"""Phase 6G tests: unified snapshot, manifest versions, consistency checks, and 2021-2026 facts."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

from bot.calendar_diff import format_session_times_confirmed_post
from bot.data_export import (
    DEFAULT_SITE_DATA_DIR,
    compute_payload_version,
    rebuild_site_manifest,
)
from bot.runner import run_poll
from bot.snapshot import (
    build_run_snapshot,
    check_channel_site_consistency,
    export_from_snapshot,
    extract_snapshot_summary,
)
from bot.state import BotState, save_state
from bot.telegram import SendResult

SAMPLE_CAL_CONFIRMED = {
    "season": "2027",
    "source": "sportstimes",
    "events": [
        {
            "round": 1,
            "name": "Bahrain Grand Prix",
            "venue": "Sakhir",
            "circuit": "",
            "start_date": "2027-03-12",
            "end_date": "2027-03-14",
            "is_sprint": True,
            "tbc": False,
            "sessions": {
                "fp1": "2027-03-12T11:30:00Z",
                "sprintQualifying": "2027-03-12T15:30:00Z",
                "sprint": "2027-03-13T12:00:00Z",
                "qualifying": "2027-03-13T16:00:00Z",
                "gp": "2027-03-14T15:00:00Z",
            },
        }
    ],
}

SAMPLE_STANDINGS = {
    "MRData": {
        "StandingsTable": {
            "StandingsLists": [
                {
                    "season": "2026",
                    "round": "23",
                    "DriverStandings": [
                        {
                            "position": "1",
                            "points": "442",
                            "wins": "10",
                            "Driver": {
                                "driverId": "antonelli",
                                "code": "ANT",
                                "givenName": "Andrea Kimi",
                                "familyName": "Antonelli",
                            },
                            "Constructors": [{"constructorId": "mercedes", "name": "Mercedes"}],
                        }
                    ],
                }
            ]
        }
    }
}

SAMPLE_LAST_RACE = {
    "MRData": {
        "RaceTable": {
            "Races": [
                {
                    "season": "2026",
                    "round": "23",
                    "raceName": "Abu Dhabi Grand Prix",
                    "date": "2026-12-06",
                    "Results": [
                        {
                            "position": "1",
                            "positionText": "1",
                            "points": "25",
                            "grid": "1",
                            "laps": "58",
                            "status": "Finished",
                            "Driver": {
                                "driverId": "max_verstappen",
                                "code": "VER",
                                "givenName": "Max",
                                "familyName": "Verstappen",
                            },
                            "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                        }
                    ],
                }
            ]
        }
    }
}


SAMPLE_CONSTRUCTORS = {
    "MRData": {
        "StandingsTable": {
            "season": "2026",
            "StandingsLists": [
                {
                    "season": "2026",
                    "round": "23",
                    "ConstructorStandings": [
                        {
                            "position": "1",
                            "points": "600",
                            "wins": "10",
                            "Constructor": {"constructorId": "red_bull", "name": "Red Bull"},
                        }
                    ],
                }
            ],
        }
    }
}


def test_snapshot_produces_identical_data_for_channel_and_site(tmp_path: Path) -> None:
    now = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    snap = build_run_snapshot(
        now_utc=now,
        calendar_data=SAMPLE_CAL_CONFIRMED,
        driver_standings_data=SAMPLE_STANDINGS,
        constructor_standings_data=SAMPLE_CONSTRUCTORS,
        last_race_data=SAMPLE_LAST_RACE,
    )
    export_from_snapshot(snap, output_dir=tmp_path)

    # Channel post built from snapshot.calendar matches site/data/next.json
    post = format_session_times_confirmed_post([snap.next_event])  # type: ignore[list-item]
    assert post is not None
    next_json = json.loads((tmp_path / "next.json").read_text(encoding="utf-8"))
    assert next_json["season"] == "2027"
    assert next_json["event"]["name"] == "Bahrain Grand Prix"
    assert next_json["event"]["tbc"] is False
    assert next_json["event"]["sessions"]["sprintQualifying"]["eat"] == "2027-03-12T18:30:00+03:00"
    assert "18:30" in post.text
    assert next_json["version"] == compute_payload_version(next_json)

    # Consistency check passes cleanly
    st = BotState(
        cached_active_calendar=snap.calendar,
        last_posted_summary=extract_snapshot_summary(snap),
    )
    assert check_channel_site_consistency(st, snap, tmp_path) == []


def test_manifest_versions_change_when_content_changes(tmp_path: Path) -> None:
    now1 = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    cal_tbc = json.loads(json.dumps(SAMPLE_CAL_CONFIRMED))
    cal_tbc["events"][0]["tbc"] = True

    snap1 = build_run_snapshot(now_utc=now1, calendar_data=cal_tbc)
    export_from_snapshot(snap1, output_dir=tmp_path)
    m1 = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    next_v1 = m1["files"]["next.json"]
    man_v1 = m1["version"]

    # Exporting identical content later must NOT change the version hash
    now2 = datetime(2026, 12, 10, 14, 5, tzinfo=UTC)
    snap2 = build_run_snapshot(now_utc=now2, calendar_data=cal_tbc)
    export_from_snapshot(snap2, output_dir=tmp_path)
    m2 = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert m2["files"]["next.json"] == next_v1
    assert m2["version"] == man_v1

    # Confirming session times (tbc -> False) MUST change both next.json and manifest versions
    now3 = datetime(2026, 12, 10, 14, 10, tzinfo=UTC)
    snap3 = build_run_snapshot(now_utc=now3, calendar_data=SAMPLE_CAL_CONFIRMED)
    export_from_snapshot(snap3, output_dir=tmp_path)
    m3 = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert m3["files"]["next.json"] != next_v1
    assert m3["version"] != man_v1


def test_consistency_check_reexports_and_alerts_rate_limited(tmp_path: Path) -> None:
    now = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    site_dir = tmp_path / "site_data"
    site_dir.mkdir()
    sp = tmp_path / "state.json"

    # Seed site/data with stale TBC next.json while state + live calendar have confirmed times
    stale_cal = json.loads(json.dumps(SAMPLE_CAL_CONFIRMED))
    stale_cal["events"][0]["tbc"] = True
    export_from_snapshot(
        build_run_snapshot(now_utc=now, calendar_data=stale_cal),
        output_dir=site_dir,
    )

    st = BotState(
        active_season="2026",
        cached_active_calendar=SAMPLE_CAL_CONFIRMED,
        source_last_checked={
            "jolpica": "2026-12-10T13:55:00Z",
            "fia": "2026-12-10T13:55:00Z",
            "youtube": "2026-12-10T13:55:00Z",
        },
    )
    save_state(st, sp)
    mock_send = MagicMock(return_value=SendResult(ok=True, message_id=99))

    run_poll(
        state_path=sp,
        export_data_dir=site_dir,
        now=now,
        fetch_schedule_fn=lambda _: {"MRData": {"RaceTable": {"season": "2026", "Races": []}}},
        fetch_calendar_fn=lambda _: SAMPLE_CAL_CONFIRMED,
        fetch_driver_standings_fn=lambda: SAMPLE_STANDINGS,
        fetch_constructor_standings_fn=lambda: SAMPLE_CONSTRUCTORS,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [],
        send_plain_fn=mock_send,
        send_rich_fn=mock_send,
    )

    # Auto-healed via re-export!
    fixed_next = json.loads((site_dir / "next.json").read_text(encoding="utf-8"))
    assert fixed_next["event"]["tbc"] is False
    # No mismatch alert needed because re-export fixed it
    assert not any(
        "data mismatch" in str(call.args[0]) for call in mock_send.call_args_list if call.args
    )


def test_historical_season_stats_2021_2023_2024_facts() -> None:
    """Verify exported 2021-2026 per-season stats match known F1 facts."""
    expected_facts = {
        "2021": {"VER": 10, "HAM": 8},
        "2022": {"VER": 15, "LEC": 3, "PER": 2},
        "2023": {"VER": 19, "PER": 2},
        "2024": {"VER": 9, "NOR": 4, "LEC": 3},
        "2025": {"NOR": 7, "VER": 8, "PIA": 7},
        "2026": {"ANT": 10, "VER": 5},
    }
    for season, driver_wins in expected_facts.items():
        stats_path = DEFAULT_SITE_DATA_DIR / "stats" / f"{season}.json"
        assert stats_path.exists(), f"Missing {stats_path}"
        data = json.loads(stats_path.read_text(encoding="utf-8"))
        assert data["season"] == season
        assert data.get("version"), f"Missing version in {stats_path}"
        assert data.get("updated_at"), f"Missing updated_at in {stats_path}"
        by_code = {d["code"]: d for d in data["drivers"]}
        for code, wins in driver_wins.items():
            assert by_code[code]["wins"] == wins, (
                f"{season} {code}: expected {wins} wins, got {by_code[code]['wins']}"
            )

    # Also verify manifest.json exists and lists core + per-season files
    manifest = rebuild_site_manifest(DEFAULT_SITE_DATA_DIR)
    assert "next.json" in manifest["files"]
    assert "calendar.json" in manifest["files"]
    assert "stats/2021.json" in manifest["files"]
    assert "stats/2024.json" in manifest["files"]
