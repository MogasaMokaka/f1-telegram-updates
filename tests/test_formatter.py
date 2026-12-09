"""Tests for bot.formatter using saved real Jolpica JSON fixtures."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re

import pytest

from bot.formatter import (
    F1_RESULTS_URL,
    F1_SCHEDULE_URL,
    InlineButton,
    format_next_race_post,
    format_race_result_post,
    format_standings_post,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


@pytest.fixture
def last_race_results() -> dict:
    return _load_fixture("last_race_results.json")


@pytest.fixture
def driver_standings() -> dict:
    return _load_fixture("driver_standings.json")


@pytest.fixture
def constructor_standings() -> dict:
    return _load_fixture("constructor_standings.json")


@pytest.fixture
def current_schedule() -> dict:
    return _load_fixture("current_schedule.json")


@pytest.fixture
def next_season_schedule() -> dict:
    return _load_fixture("next_season_schedule.json")


def _extract_pre_data_rows(html_text: str) -> list[str]:
    """Extract all data rows (excluding header & separator lines) from <pre> blocks."""
    rows: list[str] = []
    for block in re.findall(r"<pre>(.*?)</pre>", html_text, flags=re.DOTALL):
        lines = [line for line in block.splitlines() if line.strip()]
        # Skip header line and dashed separator line
        if len(lines) >= 2:
            rows.extend(lines[2:])
    return rows


def test_race_result_post_matches_source_totals_and_details(last_race_results: dict) -> None:
    posts = format_race_result_post(last_race_results)
    assert len(posts) >= 1
    for post in posts:
        assert len(post.text) < 4096
        assert any(b.text == "Source: Jolpica" for b in post.buttons)
        assert any(b.url == F1_RESULTS_URL for b in post.buttons)

    combined = "\n".join(p.text for p in posts)
    race = last_race_results["MRData"]["RaceTable"]["Races"][0]
    source_results = race["Results"]

    assert race["raceName"] in combined
    assert race["date"] in combined

    # All drivers from source appear in the table and row count matches total
    table_rows = _extract_pre_data_rows(combined)
    assert len(table_rows) == len(source_results) == int(last_race_results["MRData"]["total"])

    for result in source_results:
        driver = result["Driver"]
        full_name = f"{driver['givenName']} {driver['familyName']}"
        assert full_name in combined
        assert result["Constructor"]["name"] in combined

    # DNFs are marked
    dnf_count = sum(1 for r in source_results if r.get("positionText") == "R")
    assert dnf_count > 0
    assert combined.count("DNF") >= dnf_count

    # Fastest lap matches rank == "1"
    fastest = next(r for r in source_results if (r.get("FastestLap") or {}).get("rank") == "1")
    fl_driver = f"{fastest['Driver']['givenName']} {fastest['Driver']['familyName']}"
    assert "Fastest Lap" in combined
    assert fl_driver in combined
    assert fastest["FastestLap"]["Time"]["time"] in combined


def test_standings_post_matches_source_totals(
    driver_standings: dict, constructor_standings: dict
) -> None:
    posts = format_standings_post(
        driver_standings, constructor_standings, as_of_date="2026-12-09"
    )
    assert len(posts) >= 1
    for post in posts:
        assert len(post.text) < 4096
        assert post.text.count("<pre>") == post.text.count("</pre>")
        assert any(b.text == "Source: Jolpica" for b in post.buttons)
        assert any(b.text == "F1 Standings" and b.url == F1_RESULTS_URL for b in post.buttons)

    combined = "\n".join(p.text for p in posts)
    d_list = driver_standings["MRData"]["StandingsTable"]["StandingsLists"][0]
    c_list = constructor_standings["MRData"]["StandingsTable"]["StandingsLists"][0]

    assert d_list["season"] in combined
    assert f"Round {d_list['round']}" in combined
    assert "Data as of 2026-12-09" in combined

    source_drivers = d_list["DriverStandings"]
    source_constructors = c_list["ConstructorStandings"]
    table_rows = _extract_pre_data_rows(combined)
    assert len(table_rows) == len(source_drivers) + len(source_constructors)
    assert len(source_drivers) == int(driver_standings["MRData"]["total"])
    assert len(source_constructors) == int(constructor_standings["MRData"]["total"])

    for entry in source_drivers:
        d = entry["Driver"]
        name = f"{d['givenName']} {d['familyName']}"
        assert name in combined
        assert str(entry["points"]) in combined

    for entry in source_constructors:
        assert entry["Constructor"]["name"] in combined
        assert str(entry["points"]) in combined


def test_next_race_post_mid_season_sprint_weekend_utc_and_eat(current_schedule: dict) -> None:
    # Right after Round 1 (2026-03-08), next race is Round 2 (Chinese GP, a Sprint weekend)
    now = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
    posts = format_next_race_post(current_schedule, now=now)
    assert len(posts) == 1
    text = posts[0].text
    assert len(text) < 4096

    assert "Chinese Grand Prix" in text
    assert "FP1" in text
    assert "Sprint Qualifying" in text
    assert "Sprint" in text
    assert "Qualifying" in text
    assert "Grand Prix" in text

    # Round 2 GP is 2026-03-15 07:00:00Z -> 10:00 EAT (Africa/Dar_es_Salaam, UTC+3)
    assert "Sun 15 Mar 07:00" in text
    assert "Sun 15 Mar 10:00" in text
    assert any(b.url == F1_SCHEDULE_URL for b in posts[0].buttons)


def test_next_race_post_season_over_no_next_calendar(
    current_schedule: dict, next_season_schedule: dict
) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    posts = format_next_race_post(current_schedule, next_season_schedule, now=now)
    assert len(posts) == 1
    text = posts[0].text
    assert len(text) < 4096
    assert "2026 F1 season is over" in text
    assert "calendar not yet published" in text


def test_next_race_post_season_over_with_next_season_opener(current_schedule: dict) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    next_sched = copy.deepcopy(current_schedule)
    next_sched["MRData"]["RaceTable"]["season"] = "2027"
    first_race = copy.deepcopy(current_schedule["MRData"]["RaceTable"]["Races"][0])
    first_race["season"] = "2027"
    first_race["date"] = "2027-03-07"
    first_race["time"] = "04:00:00Z"
    next_sched["MRData"]["RaceTable"]["Races"] = [first_race]

    posts = format_next_race_post(current_schedule, next_sched, now=now)
    assert len(posts) == 1
    text = posts[0].text
    assert "2026 F1 season is over" in text
    assert "2027 Australian Grand Prix" in text
    assert "Sun 07 Mar 04:00" in text
    assert "Sun 07 Mar 07:00" in text


def test_html_escaping_prevents_raw_tags(last_race_results: dict, driver_standings: dict, constructor_standings: dict) -> None:
    race_data = copy.deepcopy(last_race_results)
    race = race_data["MRData"]["RaceTable"]["Races"][0]
    race["raceName"] = "Test <script>alert(1)</script> & Grand Prix"
    race["Results"][0]["Driver"]["givenName"] = "<b>Max</b>"
    race["Results"][0]["Constructor"]["name"] = "Red & <Bull>"
    race["Results"][-1]["status"] = "Crash <T1 & T2>"

    posts = format_race_result_post(race_data)
    text = "\n".join(p.text for p in posts)

    assert "<script>" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; Grand Prix" in text
    assert "&lt;b&gt;Max&lt;/b&gt;" in text
    assert "Red &amp; &lt;Bull&gt;" in text
    assert "DNF (Crash &lt;T1 &amp; T2&gt;)" in text

    d_data = copy.deepcopy(driver_standings)
    c_data = copy.deepcopy(constructor_standings)
    d_data["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"][0]["Driver"]["familyName"] = "A<B>&C"
    c_data["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"][0]["Constructor"]["name"] = "Team <X> & Y"

    s_posts = format_standings_post(d_data, c_data, as_of_date="2026-12-09")
    s_text = "\n".join(p.text for p in s_posts)
    assert "A&lt;B&gt;&amp;C" in s_text
    assert "Team &lt;X&gt; &amp; Y" in s_text


def test_splitting_keeps_tables_intact_and_under_limit(
    driver_standings: dict, constructor_standings: dict
) -> None:
    # Choose a limit where drivers + constructors together exceed the limit,
    # but each individual table fits in its own message (so it splits between tables).
    posts = format_standings_post(
        driver_standings,
        constructor_standings,
        as_of_date="2026-12-09",
        max_length=1800,
    )
    assert len(posts) >= 2
    for post in posts:
        assert len(post.text) <= 1800
        assert post.text.count("<pre>") == post.text.count("</pre>")
        assert all(isinstance(b, InlineButton) for b in post.buttons)

    # Drivers table should be completely inside one message, not split across two
    driver_msgs = [p for p in posts if "Drivers' Championship" in p.text]
    constructor_msgs = [p for p in posts if "Constructors' Championship" in p.text]
    assert len(driver_msgs) == 1
    assert len(constructor_msgs) == 1

    # Verify total rows across all split messages still match source
    combined = "\n".join(p.text for p in posts)
    d_count = len(driver_standings["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"])
    c_count = len(constructor_standings["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"])
    assert len(_extract_pre_data_rows(combined)) == d_count + c_count


def test_splitting_oversized_single_table_preserves_all_rows_and_valid_pre_tags(
    last_race_results: dict,
) -> None:
    # Force a single race result table to split across multiple messages
    posts = format_race_result_post(last_race_results, max_length=700)
    assert len(posts) >= 3
    for post in posts:
        assert len(post.text) <= 700
        assert post.text.count("<pre>") == post.text.count("</pre>")

    combined = "\n".join(p.text for p in posts)
    source_results = last_race_results["MRData"]["RaceTable"]["Races"][0]["Results"]
    assert len(_extract_pre_data_rows(combined)) == len(source_results)
