"""Tests for bot.formatter using saved real Jolpica JSON fixtures."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re

import pytest

from bot.formatter import (
    F1_RESULTS_URL,
    F1_SCHEDULE_URL,
    JOLPICA_SITE_URL,
    MAX_PRE_LINE_WIDTH,
    InlineButton,
    _format_driver_code,
    _short_team_name,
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


def _extract_pre_lines(html_text: str) -> list[str]:
    """Extract every line inside all <pre>...</pre> blocks."""
    lines: list[str] = []
    for block in re.findall(r"<pre>(.*?)</pre>", html_text, flags=re.DOTALL):
        lines.extend(block.splitlines())
    return lines


def _extract_pre_data_rows(html_text: str) -> list[str]:
    """Extract all data rows (excluding header & separator lines) from <pre> blocks."""
    rows: list[str] = []
    for block in re.findall(r"<pre>(.*?)</pre>", html_text, flags=re.DOTALL):
        lines = [line for line in block.splitlines() if line.strip()]
        if len(lines) >= 2:
            rows.extend(lines[2:])
    return rows


def test_all_pre_lines_are_at_most_34_chars(
    last_race_results: dict,
    driver_standings: dict,
    constructor_standings: dict,
    current_schedule: dict,
) -> None:
    all_posts = []
    all_posts.extend(format_race_result_post(last_race_results))
    all_posts.extend(format_standings_post(driver_standings, constructor_standings, as_of_date="2026-12-09"))
    all_posts.extend(format_next_race_post(current_schedule, now=datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)))
    all_posts.extend(format_next_race_post(current_schedule, now=datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)))

    pre_lines: list[str] = []
    for post in all_posts:
        pre_lines.extend(_extract_pre_lines(post.text))

    assert len(pre_lines) > 0
    for line in pre_lines:
        visible = html.unescape(line)
        assert len(visible) <= MAX_PRE_LINE_WIDTH, f"Line exceeds 34 chars ({len(visible)}): {visible!r}"


def test_driver_code_fallback_and_short_team_names() -> None:
    assert _format_driver_code({"code": "VER", "familyName": "Verstappen"}) == "VER"
    assert _format_driver_code({"familyName": "Antonelli"}) == "ANT"
    assert _format_driver_code({"code": "", "familyName": "De Vries"}) == "DEV"

    assert _short_team_name("Alpine F1 Team") == "Alpine"
    assert _short_team_name("Haas F1 Team") == "Haas"
    assert _short_team_name("RB F1 Team") == "Racing Bulls"
    assert _short_team_name("Cadillac F1 Team") == "Cadillac"
    assert len(_short_team_name("Very Long Custom Motorsport Team")) <= 12


def test_race_result_post_matches_source_totals_and_podium(last_race_results: dict) -> None:
    posts = format_race_result_post(last_race_results)
    assert len(posts) >= 1
    for post in posts:
        assert len(post.text) < 4096
        assert any(b.text == "Data: Jolpica" and b.url == JOLPICA_SITE_URL for b in post.buttons)
        assert any(b.url == F1_RESULTS_URL for b in post.buttons)

    combined = "\n".join(p.text for p in posts)
    race = last_race_results["MRData"]["RaceTable"]["Races"][0]
    source_results = race["Results"]

    assert race["raceName"] in combined
    assert race["date"] in combined

    table_rows = _extract_pre_data_rows(combined)
    assert len(table_rows) == len(source_results) == int(last_race_results["MRData"]["total"])

    for result in source_results:
        assert _format_driver_code(result["Driver"]) in combined
        assert _short_team_name(result["Constructor"]["name"]) in combined

    # Podium line with full names under result table
    assert "🥇 Max Verstappen  🥈 Oscar Piastri  🥉 Andrea Kimi Antonelli" in combined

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
        assert any(b.text == "Data: Jolpica" and b.url == JOLPICA_SITE_URL for b in post.buttons)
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
        assert _format_driver_code(entry["Driver"]) in combined
        assert str(entry["points"]) in combined

    for entry in source_constructors:
        assert _short_team_name(entry["Constructor"]["name"]) in combined
        assert str(entry["points"]) in combined


def test_next_race_post_mid_season_sprint_weekend_utc_and_eat(current_schedule: dict) -> None:
    now = datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)
    posts = format_next_race_post(current_schedule, now=now)
    assert len(posts) == 1
    text = posts[0].text
    assert len(text) < 4096

    assert "Chinese Grand Prix" in text
    assert "FP1" in text
    assert "Sprint Q" in text
    assert "Sprint" in text
    assert "Quali" in text
    assert "Race" in text

    # Round 2 GP is 2026-03-15 07:00:00Z -> 10:00 EAT (Africa/Dar_es_Salaam, UTC+3)
    assert "15 Mar" in text
    assert "07:00" in text
    assert "10:00" in text
    assert any(b.text == "Data: Jolpica" and b.url == JOLPICA_SITE_URL for b in posts[0].buttons)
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
    assert "The 2027 F1 calendar is not yet published." in text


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
    assert "07 Mar" in text
    assert "04:00" in text
    assert "07:00" in text


def test_html_escaping_prevents_raw_tags(
    last_race_results: dict, driver_standings: dict, constructor_standings: dict
) -> None:
    race_data = copy.deepcopy(last_race_results)
    race = race_data["MRData"]["RaceTable"]["Races"][0]
    race["raceName"] = "Test <script>alert(1)</script> & Grand Prix"
    race["Results"][0]["Driver"]["givenName"] = "<b>Max</b>"
    race["Results"][0]["Constructor"]["name"] = "Red & <Bull>"
    race["Results"][-1]["status"] = "T1<T2>&X"

    posts = format_race_result_post(race_data)
    text = "\n".join(p.text for p in posts)

    assert "<script>" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; Grand Prix" in text
    assert "&lt;b&gt;Max&lt;/b&gt;" in text
    assert "Red &amp; &lt;Bull&gt;" in text
    assert "DNF (T1&lt;T2&gt;&amp;X)" in text

    d_data = copy.deepcopy(driver_standings)
    c_data = copy.deepcopy(constructor_standings)
    d_data["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"][0]["Driver"]["code"] = "A<B"
    c_data["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"][0]["Constructor"]["name"] = "T<X>&Y"

    s_posts = format_standings_post(d_data, c_data, as_of_date="2026-12-09")
    s_text = "\n".join(p.text for p in s_posts)
    assert "A&lt;B" in s_text
    assert "T&lt;X&gt;&amp;Y" in s_text


def test_splitting_keeps_tables_intact_and_under_limit(
    driver_standings: dict, constructor_standings: dict
) -> None:
    posts = format_standings_post(
        driver_standings,
        constructor_standings,
        as_of_date="2026-12-09",
        max_length=1000,
    )
    assert len(posts) >= 2
    for post in posts:
        assert len(post.text) <= 1000
        assert post.text.count("<pre>") == post.text.count("</pre>")
        assert all(isinstance(b, InlineButton) for b in post.buttons)

    driver_msgs = [p for p in posts if "Drivers' Championship" in p.text]
    constructor_msgs = [p for p in posts if "Constructors' Championship" in p.text]
    assert len(driver_msgs) == 1
    assert len(constructor_msgs) == 1

    combined = "\n".join(p.text for p in posts)
    d_count = len(driver_standings["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"])
    c_count = len(constructor_standings["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"])
    assert len(_extract_pre_data_rows(combined)) == d_count + c_count


def test_splitting_oversized_single_table_preserves_all_rows_and_valid_pre_tags(
    last_race_results: dict,
) -> None:
    posts = format_race_result_post(last_race_results, max_length=550)
    assert len(posts) >= 3
    for post in posts:
        assert len(post.text) <= 550
        assert post.text.count("<pre>") == post.text.count("</pre>")

    combined = "\n".join(p.text for p in posts)
    source_results = last_race_results["MRData"]["RaceTable"]["Races"][0]["Results"]
    assert len(_extract_pre_data_rows(combined)) == len(source_results)
