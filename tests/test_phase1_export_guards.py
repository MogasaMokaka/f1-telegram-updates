"""Phase 1 regression tests: Jolpica 429/empty guards, cached rounds, and driver name casing."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bot import extras, f1_data
from bot.data_export import DEFAULT_SITE_DATA_DIR, export_site_data
from bot.f1_data import F1DataError, _fetch_json_url, normalize_sportstimes_calendar
from bot.fia_documents import FIADocument, enrich_car_numbers, review_decision_summary
from bot.names import normalize_driver_name
from bot.runner import run_poll
from bot.state import BotState, compute_calendar_hashes, make_round_ref
from bot.telegram import SendResult
from bot.youtube import YouTubeVideo

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_driver_name_normaliser_handles_all_caps_particles_and_special_names() -> None:
    cases = [
        ("Lando NORRIS", "Lando Norris"),
        ("MAX VERSTAPPEN", "Max Verstappen"),
        ("Liam LAWSON", "Liam Lawson"),
        ("Andrea Kimi ANTONELLI", "Andrea Kimi Antonelli"),
        ("Nyck DE VRIES", "Nyck de Vries"),
        ("Nyck de Vries", "Nyck de Vries"),
        ("NYCK DE VRIES", "Nyck de Vries"),
        ("Giedo VAN DER GARDE", "Giedo van der Garde"),
        ("Pedro DE LA ROSA", "Pedro de la Rosa"),
        ("Bruce MCLAREN", "Bruce McLaren"),
        ("Patricio O'WARD", "Patricio O'Ward"),
        ("Jérôme D'AMBROSIO", "Jérôme d'Ambrosio"),
        ("ZHOU Guanyu", "Zhou Guanyu"),
        ("Zhou GUANYU", "Zhou Guanyu"),
        ("Zhou Guanyu", "Zhou Guanyu"),
        ("Jean-Eric VERGNE", "Jean-Eric Vergne"),
        ("JEAN-ERIC VERGNE", "Jean-Eric Vergne"),
        ("Nico HÜLKENBERG", "Nico Hülkenberg"),
        ("Carlos SAINZ JR.", "Carlos Sainz Jr."),
        ("Car 1", "Car 1"),
        ("VER", "VER"),
        ("FIA", "FIA"),
    ]
    for raw, expected in cases:
        assert normalize_driver_name(raw) == expected, f"{raw!r} -> {normalize_driver_name(raw)!r}"

    # FIA car enrichment + Right of Review surname must never emit all-caps surnames
    cm = {"1": "Lando NORRIS", "30": "Liam LAWSON"}
    assert enrich_car_numbers("Summons - Car 1 - Track Limits", cm) == (
        "Summons - Car 1 (Lando Norris) - Track Limits"
    )
    doc = FIADocument(
        title="Decision - McLaren Right of Review (Document 62)",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="67",
        published="12.12.26 09:15 CET",
        pdf_url="https://www.fia.com/doc_67.pdf",
    )
    txt = (
        "Car 1 McLaren vs Red Bull.\n"
        "Decision 1: The petition is admissible.\n"
        "Decision 2: The petition is rejected."
    )
    rev = review_decision_summary(doc, txt, cm, reviewed_decision="5 second time penalty.")
    assert rev is not None
    assert rev["driver"] == "Lando Norris"
    assert rev["subject"] == "Car 1 (Lando Norris)"
    assert "Norris's 5s penalty stands" in str(rev["meaning"])
    assert "NORRIS" not in str(rev["meaning"])


def test_jolpica_429_respects_retry_after_header() -> None:
    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_429.ok = False
    resp_429.headers = {"Retry-After": "6"}
    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.ok = True
    resp_ok.headers = {}
    resp_ok.json.return_value = {"MRData": {"RaceTable": {"Races": []}}}

    sess = MagicMock()
    sess.get.side_effect = [resp_429, resp_ok]

    slept: list[float] = []
    with patch.object(f1_data.time, "sleep", side_effect=slept.append):
        out = _fetch_json_url("https://api.jolpi.ca/ergast/f1/current.json", session=sess)

    assert "MRData" in out
    assert slept == [6.0]


def test_extras_fetchers_raise_on_jolpica_failure_or_empty() -> None:
    # Failing qualifying fetch must raise F1DataError (never return empty qualis)
    def _fake_fetch(path: str, **_kw: Any) -> dict[str, Any]:
        if "results.json" in path:
            return {
                "MRData": {
                    "total": "1",
                    "RaceTable": {"Races": [{"season": "2026", "round": "1", "Results": [{}]}]},
                }
            }
        raise F1DataError("HTTP 429")

    with (
        patch.object(extras, "_fetch_json", side_effect=_fake_fetch),
        patch("time.sleep"),
        pytest.raises(F1DataError),
    ):
        extras.fetch_season_all_races_and_qualis("2026", 1)

    # Empty qualifying response must also raise F1DataError
    def _empty_quali(path: str, **_kw: Any) -> dict[str, Any]:
        if "results.json" in path:
            return {
                "MRData": {
                    "total": "1",
                    "RaceTable": {"Races": [{"season": "2026", "round": "1", "Results": [{}]}]},
                }
            }
        return {"MRData": {"total": "0", "RaceTable": {"Races": []}}}

    with (
        patch.object(extras, "_fetch_json", side_effect=_empty_quali),
        patch("time.sleep"),
        pytest.raises(F1DataError),
    ):
        extras.fetch_season_all_races_and_qualis("2026", 1)

    # Per-round standings must raise on error rather than silently dropping rounds
    with (
        patch.object(extras, "fetch_round_driver_standings", side_effect=F1DataError("HTTP 429")),
        pytest.raises(F1DataError),
    ):
        extras.fetch_per_round_driver_standings("2026", 3)


def test_b14b2c2_replay_jolpica_429_and_empty_qualis_never_overwrite_stats_with_zeros(
    tmp_path: Path,
) -> None:
    """Replay the b14b2c2 failure: Jolpica 429 on standings + empty qualis must not wipe stats."""
    out_dir = tmp_path / "site" / "data"
    out_dir.mkdir(parents=True)
    # Seed real 2026 stats/standings files from repo
    shutil.copy(DEFAULT_SITE_DATA_DIR / "season_stats.json", out_dir / "season_stats.json")
    (out_dir / "stats").mkdir()
    shutil.copy(DEFAULT_SITE_DATA_DIR / "stats" / "2026.json", out_dir / "stats" / "2026.json")
    shutil.copy(DEFAULT_SITE_DATA_DIR / "standings.json", out_dir / "standings.json")
    (out_dir / "standings").mkdir()
    shutil.copy(
        DEFAULT_SITE_DATA_DIR / "standings" / "2026.json", out_dir / "standings" / "2026.json"
    )

    orig_stats_bytes = (out_dir / "season_stats.json").read_bytes()
    orig_2026_bytes = (out_dir / "stats" / "2026.json").read_bytes()
    orig_stand_bytes = (out_dir / "standings.json").read_bytes()

    last_race = _load("last_race_results.json")
    d_stand = _load("driver_standings.json")
    c_stand = _load("constructor_standings.json")
    cal_2027 = normalize_sportstimes_calendar(_load("sportstimes_2027.json"), 2027)

    # Case A: missing standings (points -> 0.0) & empty qualis (poles -> 0)
    skipped: list[tuple[str, str]] = []
    written = export_site_data(
        output_dir=out_dir,
        now_utc=datetime(2026, 12, 24, 9, 16, tzinfo=UTC),
        driver_standings_data=None,
        constructor_standings_data=None,
        last_race_data=last_race,
        calendar_data=cal_2027,
        season_races=last_race["MRData"]["RaceTable"]["Races"],
        season_qualis=[],
        season_label="2026",
        skipped_out=skipped,
    )
    assert "season_stats.json" not in written
    assert "calendar.json" in written  # other valid files still write
    assert (out_dir / "season_stats.json").read_bytes() == orig_stats_bytes
    assert (out_dir / "stats" / "2026.json").read_bytes() == orig_2026_bytes
    assert (out_dir / "standings.json").read_bytes() == orig_stand_bytes
    assert any(f == "season_stats.json" for f, _ in skipped)

    # Case B: standings present, but rounds_completed regressed (1 < 23) and poles dropped to 0
    skipped_b: list[tuple[str, str]] = []
    export_site_data(
        output_dir=out_dir,
        now_utc=datetime(2026, 12, 24, 9, 20, tzinfo=UTC),
        driver_standings_data=d_stand,
        constructor_standings_data=c_stand,
        season_races=last_race["MRData"]["RaceTable"]["Races"],
        season_qualis=[],
        season_label="2026",
        skipped_out=skipped_b,
    )
    assert (out_dir / "season_stats.json").read_bytes() == orig_stats_bytes
    assert (out_dir / "stats" / "2026.json").read_bytes() == orig_2026_bytes
    assert any(f == "season_stats.json" and "regressed" in r for f, r in skipped_b)

    # Case C: 23 races present with real standings, but empty qualis -> poles drop to 0 -> blocked!
    races_23 = [
        {**last_race["MRData"]["RaceTable"]["Races"][0], "round": str(i)} for i in range(1, 24)
    ]
    skipped_c: list[tuple[str, str]] = []
    export_site_data(
        output_dir=out_dir,
        now_utc=datetime(2026, 12, 24, 9, 25, tzinfo=UTC),
        driver_standings_data=d_stand,
        constructor_standings_data=c_stand,
        season_races=races_23,
        season_qualis=[],
        season_label="2026",
        skipped_out=skipped_c,
    )
    assert (out_dir / "season_stats.json").read_bytes() == orig_stats_bytes
    assert any(f == "season_stats.json" and "poles dropped to 0" in r for f, r in skipped_c)


def test_runner_caches_finished_rounds_and_rate_limits_export_skipped_alert(
    tmp_path: Path,
) -> None:
    """Non-race state changes must NOT refetch all rounds; export skipped alerts cap at 1 per 6h."""
    out_dir = tmp_path / "site" / "data"
    out_dir.mkdir(parents=True)
    shutil.copy(DEFAULT_SITE_DATA_DIR / "season_stats.json", out_dir / "season_stats.json")
    (out_dir / "stats").mkdir()
    shutil.copy(DEFAULT_SITE_DATA_DIR / "stats" / "2026.json", out_dir / "stats" / "2026.json")
    shutil.copy(DEFAULT_SITE_DATA_DIR / "standings.json", out_dir / "standings.json")
    (out_dir / "standings").mkdir()
    shutil.copy(
        DEFAULT_SITE_DATA_DIR / "standings" / "2026.json", out_dir / "standings" / "2026.json"
    )

    cal_2027 = normalize_sportstimes_calendar(_load("sportstimes_2027.json"), 2027)
    cal_hash, cal_struct_hash = compute_calendar_hashes(cal_2027)
    state_path = tmp_path / "state.json"

    st = BotState(
        active_season="2026",
        last_race=make_round_ref("2026", 23),
        last_qualifying=make_round_ref("2026", 23),
        calendar_hash=cal_hash,
        calendar_structure_hash=cal_struct_hash,
        last_run="2026-12-24T08:00:00Z",
    )
    from bot.state import save_state

    save_state(st, state_path)

    rq_calls = 0

    def _spy_rq(_s: int | str, _r: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        nonlocal rq_calls
        rq_calls += 1
        raise F1DataError("should not be called on YouTube-only state change")

    sent_msgs: list[tuple[str, bool]] = []

    def _fake_send(text: str, **kw: Any) -> SendResult:
        sent_msgs.append((text, bool(kw.get("disable_notification"))))
        return SendResult(ok=True, message_id=100 + len(sent_msgs))

    # 1. A YouTube highlight arrives (state_changed=True, results_changed=False)
    #    -> ZERO season round fetches!
    yt_vid = YouTubeVideo(
        video_id="vid_phase1_test",
        title="Race Highlights | 2026 Abu Dhabi Grand Prix",
        url="https://youtu.be/vid_phase1_test",
        published_utc=datetime.fromisoformat("2026-12-24T09:00:00+00:00"),
    )
    run_poll(
        state_path=state_path,
        now=datetime(2026, 12, 24, 9, 15, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        fetch_schedule_fn=lambda _: _load("current_schedule.json"),
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_race_fn=lambda: _load("last_race_results.json"),
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: _load("driver_standings.json"),
        fetch_constructor_standings_fn=lambda: _load("constructor_standings.json"),
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [yt_vid],
        fetch_season_races_qualis_fn=_spy_rq,
        send_plain_fn=_fake_send,
        set_chat_description_fn=lambda _d: SendResult(ok=True),
        export_data_dir=out_dir,
    )
    assert rq_calls == 0

    # 2. When stats file is missing/watched AND Jolpica returns 429, export is
    #    skipped and silent alert is posted once per 6 hours.
    (out_dir / "season_stats.json").unlink()

    def _failing_standings() -> dict[str, Any]:
        raise F1DataError("HTTP 429")

    yt_vid2 = YouTubeVideo(
        video_id="vid_phase1_test_2",
        title="Qualifying Highlights | 2026 Abu Dhabi Grand Prix",
        url="https://youtu.be/vid_phase1_test_2",
        published_utc=datetime.fromisoformat("2026-12-24T10:00:00+00:00"),
    )
    run_poll(
        state_path=state_path,
        now=datetime(2026, 12, 24, 10, 0, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        fetch_schedule_fn=lambda _: _load("current_schedule.json"),
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_race_fn=lambda: _load("last_race_results.json"),
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=_failing_standings,
        fetch_constructor_standings_fn=_failing_standings,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [yt_vid, yt_vid2],
        send_plain_fn=_fake_send,
        set_chat_description_fn=lambda _d: SendResult(ok=True),
        export_data_dir=out_dir,
    )
    skip_alerts = [t for t, silent in sent_msgs if "export skipped" in t and silent]
    assert len(skip_alerts) >= 1
    assert any("season_stats.json" in t for t in skip_alerts)

    # Running again 1 hour later must NOT resend the same export skipped alert (< 6h cooldown)
    before_count = len(skip_alerts)
    yt_vid3 = YouTubeVideo(
        video_id="vid_phase1_test_3",
        title="Sprint Highlights | 2026 Abu Dhabi Grand Prix",
        url="https://youtu.be/vid_phase1_test_3",
        published_utc=datetime.fromisoformat("2026-12-24T11:00:00+00:00"),
    )
    run_poll(
        state_path=state_path,
        now=datetime(2026, 12, 24, 11, 0, tzinfo=UTC),
        respect_source_gates=False,
        skip_calendar_change_check=True,
        fetch_schedule_fn=lambda _: _load("current_schedule.json"),
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_race_fn=lambda: _load("last_race_results.json"),
        fetch_qualifying_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=_failing_standings,
        fetch_constructor_standings_fn=_failing_standings,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [yt_vid, yt_vid2, yt_vid3],
        send_plain_fn=_fake_send,
        set_chat_description_fn=lambda _d: SendResult(ok=True),
        export_data_dir=out_dir,
    )
    skip_alerts_after = [t for t, silent in sent_msgs if "export skipped" in t and silent]
    assert len(skip_alerts_after) == before_count


def test_fetch_season_rounds_incremental_uses_cached_archive_and_fetches_only_watched(
    tmp_path: Path,
) -> None:
    """Rounds 1..2 archived -> 0 Jolpica calls; watched round 3 -> fetched from Jolpica."""
    arch_dir = tmp_path / "data"
    r_dir = arch_dir / "results" / "2026"
    r_dir.mkdir(parents=True)
    for rnd in (1, 2):
        src = DEFAULT_SITE_DATA_DIR / "results" / "2026" / f"{rnd}.json"
        shutil.copy(src, r_dir / f"{rnd}.json")

    fetched_rounds: list[tuple[str, int]] = []
    last_race = _load("last_race_results.json")
    r3_race = {**last_race["MRData"]["RaceTable"]["Races"][0], "round": "3"}

    def _fake_r(_s: int | str, rnd: int | str) -> dict[str, Any]:
        fetched_rounds.append(("race", int(rnd)))
        return {"MRData": {"RaceTable": {"Races": [r3_race]}}}

    def _fake_q(_s: int | str, rnd: int | str) -> dict[str, Any]:
        fetched_rounds.append(("quali", int(rnd)))
        q_row = {
            "position": "1",
            "Driver": r3_race["Results"][0]["Driver"],
            "Constructor": r3_race["Results"][0]["Constructor"],
            "Q1": "1:20.0",
        }
        return {
            "MRData": {
                "RaceTable": {
                    "Races": [{"season": "2026", "round": str(rnd), "QualifyingResults": [q_row]}]
                }
            }
        }

    # Test with round 2 watched too -> fetches rounds 2 (watched) and 3 (missing), skips round 1!
    races, qualis = extras.fetch_season_rounds_incremental(
        "2026",
        3,
        archive_dir=arch_dir,
        watched_rounds={2},
        driver_standings_data=_load("driver_standings.json"),
        constructor_standings_data=_load("constructor_standings.json"),
        fetch_round_results_fn=_fake_r,
        fetch_round_qualifying_fn=_fake_q,
        pace_seconds=0.0,
    )
    assert len(races) == 3
    assert len(qualis) == 3
    assert fetched_rounds == [("race", 2), ("quali", 2), ("race", 3), ("quali", 3)]
    # Verify round 1 was loaded from cache with intact driverId
    assert races[0]["round"] == "1"
    assert races[0]["Results"][0]["Driver"]["driverId"]
    assert timedelta(hours=6).total_seconds() == 21600
