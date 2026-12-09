"""Tests for bot.formatter using saved real Jolpica and sportstimes JSON fixtures."""

from __future__ import annotations

import copy
import html
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bot.f1_data import normalize_sportstimes_calendar
from bot.formatter import (
    MAX_PRE_LINE_WIDTH,
    _format_driver_code,
    _short_team_name,
    format_calendar_post,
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


@pytest.fixture
def sportstimes_2027() -> dict:
    return normalize_sportstimes_calendar(_load_fixture("sportstimes_2027.json"), 2027)


def _extract_pre_lines(html_text: str) -> list[str]:
    lines: list[str] = []
    for block in re.findall(r"<pre>(.*?)</pre>", html_text, flags=re.DOTALL):
        lines.extend(block.splitlines())
    return lines


def _extract_pre_data_rows(html_text: str) -> list[str]:
    rows: list[str] = []
    for block in re.findall(r"<pre>(.*?)</pre>", html_text, flags=re.DOTALL):
        lines = [line for line in block.splitlines() if line.strip()]
        if len(lines) >= 2:
            rows.extend(lines[2:])
    return rows


def test_all_pre_lines_are_at_most_34_chars_and_no_links(
    last_race_results: dict,
    driver_standings: dict,
    constructor_standings: dict,
    current_schedule: dict,
    sportstimes_2027: dict,
) -> None:
    all_posts = []
    all_posts.extend(format_race_result_post(last_race_results))
    all_posts.extend(
        format_standings_post(driver_standings, constructor_standings, as_of_date="2026-12-09")
    )
    all_posts.extend(
        format_next_race_post(current_schedule, now=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
    )
    all_posts.extend(
        format_next_race_post(
            current_schedule, sportstimes_2027, now=datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
        )
    )
    all_posts.extend(format_calendar_post(sportstimes_2027))

    pre_lines: list[str] = []
    for post in all_posts:
        assert "jolpi.ca" not in post.text.lower()
        assert "formula1.com" not in post.text.lower()
        assert "http://" not in post.text.lower() and "https://" not in post.text.lower()
        if post.rich_html:
            assert "jolpi.ca" not in post.rich_html.lower()
            assert "formula1.com" not in post.rich_html.lower()
            assert (
                "http://" not in post.rich_html.lower() and "https://" not in post.rich_html.lower()
            )
        pre_lines.extend(_extract_pre_lines(post.text))

    assert len(pre_lines) > 0
    for line in pre_lines:
        visible = html.unescape(line)
        assert len(visible) <= MAX_PRE_LINE_WIDTH, (
            f"Line exceeds 34 chars ({len(visible)}): {visible!r}"
        )


def test_driver_code_fallback_and_short_team_names() -> None:
    assert _format_driver_code({"code": "VER", "familyName": "Verstappen"}) == "VER"
    assert _format_driver_code({"familyName": "Antonelli"}) == "ANT"
    assert _format_driver_code({"code": "", "familyName": "De Vries"}) == "DEV"

    assert _short_team_name("Alpine F1 Team") == "Alpine"
    assert _short_team_name("Haas F1 Team") == "Haas"
    assert _short_team_name("RB F1 Team") == "Racing Bulls"
    assert _short_team_name("Cadillac F1 Team") == "Cadillac"
    assert len(_short_team_name("Very Long Custom Motorsport Team")) <= 12


def test_race_result_post_rich_and_fallback(last_race_results: dict) -> None:
    posts = format_race_result_post(last_race_results)
    assert len(posts) == 1
    post = posts[0]
    assert len(post.text) < 4096
    assert post.rich_html is not None
    assert "<table bordered striped>" in post.rich_html

    race = last_race_results["MRData"]["RaceTable"]["Races"][0]
    source_results = race["Results"]

    # Fallback <pre> has 3-letter codes and matches total count
    table_rows = _extract_pre_data_rows(post.text)
    assert len(table_rows) == len(source_results) == int(last_race_results["MRData"]["total"])

    # Rich HTML table has full driver names and all rows
    assert post.rich_html.count("<tr>") == len(source_results) + 1
    for result in source_results:
        full_name = f"{result['Driver']['givenName']} {result['Driver']['familyName']}"
        assert full_name in post.rich_html
        assert _format_driver_code(result["Driver"]) in post.text

    podium = "🥇 Max Verstappen  🥈 Oscar Piastri  🥉 Andrea Kimi Antonelli"
    assert podium in post.text
    assert podium in post.rich_html
    assert "Fastest Lap" in post.text and "Fastest Lap" in post.rich_html


def test_standings_post_rich_and_fallback(
    driver_standings: dict, constructor_standings: dict
) -> None:
    posts = format_standings_post(driver_standings, constructor_standings, as_of_date="2026-12-09")
    assert len(posts) == 1
    post = posts[0]
    assert len(post.text) < 4096
    assert post.rich_html is not None
    assert post.rich_html.count("<table bordered striped>") == 2
    assert "Data as of 2026-12-09" in post.text
    assert "Data as of 2026-12-09" in post.rich_html

    source_drivers = driver_standings["MRData"]["StandingsTable"]["StandingsLists"][0][
        "DriverStandings"
    ]
    source_constructors = constructor_standings["MRData"]["StandingsTable"]["StandingsLists"][0][
        "ConstructorStandings"
    ]
    assert len(_extract_pre_data_rows(post.text)) == len(source_drivers) + len(source_constructors)
    assert post.rich_html.count("<tr>") == len(source_drivers) + len(source_constructors) + 2


def test_2027_calendar_parsing_and_next_race_tbc(
    current_schedule: dict, sportstimes_2027: dict
) -> None:
    assert sportstimes_2027["season"] == "2027"
    assert len(sportstimes_2027["events"]) == 24

    cal_posts = format_calendar_post(sportstimes_2027)
    assert len(cal_posts) == 1
    cal_post = cal_posts[0]
    assert cal_post.rich_html is not None
    assert "<table bordered striped>" in cal_post.rich_html
    assert cal_post.rich_html.count("<tr>") == 25  # 1 header + 24 rounds
    assert "✓" in cal_post.rich_html
    assert len(_extract_pre_data_rows(cal_post.text)) == 24

    # Next race after 2026-12-09 should be Round 1 of 2027 (Bahrain) with Session times TBC
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    next_posts = format_next_race_post(current_schedule, sportstimes_2027, now=now)
    assert len(next_posts) == 1
    text = next_posts[0].text
    assert "2026 F1 season is over" in text
    assert "2027 Bahrain Grand Prix" in text
    assert "Sprint Weekend" in text
    assert "Session times TBC" in text


def test_next_race_post_mid_season_utc_and_eat(current_schedule: dict) -> None:
    now = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
    posts = format_next_race_post(current_schedule, now=now)
    assert len(posts) == 1
    text = posts[0].text
    assert "Chinese Grand Prix" in text
    assert "Sprint Weekend" in text
    assert "15 Mar" in text
    assert "07:00" in text
    assert "10:00" in text


def test_next_race_post_season_over_no_next_calendar(
    current_schedule: dict, next_season_schedule: dict
) -> None:
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    posts = format_next_race_post(current_schedule, next_season_schedule, now=now)
    assert len(posts) == 1
    assert "The 2027 F1 calendar is not yet published." in posts[0].text


def test_html_escaping_prevents_raw_tags(last_race_results: dict) -> None:
    race_data = copy.deepcopy(last_race_results)
    race = race_data["MRData"]["RaceTable"]["Races"][0]
    race["raceName"] = "Test <script>alert(1)</script> & Grand Prix"
    race["Results"][0]["Driver"]["givenName"] = "<b>Max</b>"

    posts = format_race_result_post(race_data)
    assert "<script>" not in posts[0].text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; Grand Prix" in posts[0].text
    assert posts[0].rich_html is not None
    assert "<script>" not in posts[0].rich_html
    assert "&lt;b&gt;Max&lt;/b&gt;" in posts[0].rich_html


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
