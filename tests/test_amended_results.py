"""Amended-results detection: a removed 5s penalty after the race result was posted."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from bot.amendments import (
    AmendmentSection,
    build_result_rows,
    diff_rows,
    format_results_amended_post,
    merge_sections,
)
from bot.f1_data import normalize_sportstimes_calendar
from bot.runner import run_poll
from bot.state import BotState, compute_calendar_hashes, load_state, save_state
from bot.telegram import SendResult

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _quali(season: str = "2026", round_num: str = "23") -> dict[str, Any]:
    return {
        "MRData": {
            "RaceTable": {
                "Races": [
                    {
                        "season": season,
                        "round": round_num,
                        "raceName": "Abu Dhabi Grand Prix",
                        "date": "2026-12-06",
                        "time": "13:00:00Z",
                        "QualifyingResults": [
                            {
                                "position": "1",
                                "Driver": {
                                    "driverId": "max_verstappen",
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
                ]
            }
        }
    }


def _penalised_standings() -> tuple[dict[str, Any], dict[str, Any]]:
    """Standings as posted with Piastri's 5s penalty (ANT +3, PIA -3; Mercedes +3, McLaren -3)."""
    ds = copy.deepcopy(_load("driver_standings.json"))
    cs = copy.deepcopy(_load("constructor_standings.json"))
    for s in ds["MRData"]["StandingsTable"]["StandingsLists"][0]["DriverStandings"]:
        if s["Driver"]["driverId"] == "antonelli":
            s["points"] = str(int(s["points"]) + 3)
        if s["Driver"]["driverId"] == "piastri":
            s["points"] = str(int(s["points"]) - 3)
    for s in cs["MRData"]["StandingsTable"]["StandingsLists"][0]["ConstructorStandings"]:
        if s["Constructor"]["constructorId"] == "mercedes":
            s["points"] = str(int(s["points"]) + 3)
        if s["Constructor"]["constructorId"] == "mclaren":
            s["points"] = str(int(s["points"]) - 3)
    return ds, cs


class _Telegram:
    """Records every Telegram call and hands out increasing message ids."""

    def __init__(self, first_id: int = 900) -> None:
        self.next_id = first_id
        self.rich = MagicMock(side_effect=self._send)
        self.plain = MagicMock(side_effect=self._send)
        self.edit_rich = MagicMock(
            side_effect=lambda mid, *a, **kw: SendResult(ok=True, message_id=mid, used_rich=True)
        )
        self.pin = MagicMock(return_value=SendResult(ok=True))

    def _send(self, *args: Any, **kwargs: Any) -> SendResult:
        mid = self.next_id
        self.next_id += 1
        return SendResult(ok=True, message_id=mid, used_rich=True)


def _amendment_activity(tg: _Telegram) -> list[Any]:
    """Amendment posts or pinned-standings edits (other scheduled posts are irrelevant here)."""
    sends = [
        c
        for c in [*tg.rich.call_args_list, *tg.plain.call_args_list]
        if "Results amended" in str(c.args[0])
    ]
    return sends + list(tg.edit_rich.call_args_list)


def _run(
    state_file: Path,
    site_dir: Path,
    now: datetime,
    tg: _Telegram,
    race: dict[str, Any],
    standings: tuple[dict[str, Any], dict[str, Any]],
) -> Any:
    schedule = _load("current_schedule.json")
    cal_2027 = normalize_sportstimes_calendar(_load("sportstimes_2027.json"), 2027)
    race_obj = race["MRData"]["RaceTable"]["Races"][0]
    round_fetch = MagicMock(side_effect=AssertionError("latest round must reuse current/last"))
    return run_poll(
        state_path=state_file,
        now=now,
        quali_split_delay=0.0,
        enable_stickers_override=False,
        enable_phase5_extras=False,
        export_data_dir=site_dir,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: cal_2027,
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_youtube_fn=lambda: [],
        fetch_race_fn=lambda: race,
        fetch_qualifying_fn=lambda: _quali(),
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {"MRData": {"RaceTable": {"Races": []}}},
        fetch_driver_standings_fn=lambda: standings[0],
        fetch_constructor_standings_fn=lambda: standings[1],
        fetch_season_races_qualis_fn=lambda _s, _r: (
            [race_obj],
            [
                {
                    "season": "2026",
                    "round": "23",
                    "QualifyingResults": [
                        {
                            "position": "1",
                            "Driver": {
                                "driverId": "max_verstappen",
                                "code": "VER",
                                "givenName": "Max",
                                "familyName": "Verstappen",
                            },
                        }
                    ],
                }
            ],
        ),
        fetch_round_session_fn=round_fetch,
        fetch_fia_docs_fn=lambda **_: [],
        send_rich_fn=tg.rich,
        send_plain_fn=tg.plain,
        edit_rich_fn=tg.edit_rich,
        pin_fn=tg.pin,
    )


def test_amended_results_5s_penalty_removed_posts_reply_edits_pinned_and_reexports(
    tmp_path: Path,
) -> None:
    state_file = tmp_path / "state.json"
    site_dir = tmp_path / "site_data"
    cal_2027 = normalize_sportstimes_calendar(_load("sportstimes_2027.json"), 2027)
    cal_hash, struct_hash = compute_calendar_hashes(cal_2027)
    save_state(
        BotState(
            active_season="2026",
            last_race={"season": "2026", "round": 22},
            last_qualifying={"season": "2026", "round": 23},
            calendar_hash=cal_hash,
            calendar_structure_hash=struct_hash,
            pinned_standings_message_id=351,
            posted_season_reviews=["2026"],  # R23 is the finale: keep the Season Review out of it
            last_run="2026-12-06T13:00:00Z",
        ),
        state_file,
    )
    penalised_race = _load("race_results_pia_5s_penalty.json")
    amended_race = _load("last_race_results.json")  # Piastri's 5s penalty removed
    amended_standings = (_load("driver_standings.json"), _load("constructor_standings.json"))

    # 1) Race result posted with Piastri's 5s penalty (P3 behind Antonelli)
    tg = _Telegram(first_id=900)
    _run(
        state_file,
        site_dir,
        datetime(2026, 12, 6, 15, 30, tzinfo=UTC),
        tg,
        penalised_race,
        _penalised_standings(),
    )
    st = load_state(state_file)
    assert st is not None
    race_rec = st.result_watch["2026-R23-race"]
    assert race_rec["message_id"] == 900
    assert race_rec["rows"]["piastri"]["position"] == "3"
    assert race_rec["watch_until"] == "2026-12-13T13:00:00Z"  # 7 days after the race start
    assert st.standings_watch is not None
    assert st.standings_watch["round"] == 23
    assert st.standings_watch["drivers"]["piastri"]["points"] == "197"
    rd = json.loads((site_dir / "results" / "2026" / "23.json").read_text(encoding="utf-8"))
    assert [r["code"] for r in rd["results"][:3]] == ["VER", "ANT", "PIA"]

    # 2) Two days later Jolpica shows the penalty removed: ONE loud reply, pinned edited, re-export
    tg2 = _Telegram(first_id=1000)
    report = _run(
        state_file,
        site_dir,
        datetime(2026, 12, 8, 10, 0, tzinfo=UTC),
        tg2,
        amended_race,
        amended_standings,
    )
    amended_calls = [c for c in tg2.rich.call_args_list if "Results amended" in c.args[0]]
    assert len(amended_calls) == 1, report.posts_sent
    assert [p for p in report.posts_sent if p.startswith("results_amended")] == [
        "results_amended [RICH/LOUD] (message_id=1000)"
    ]
    assert not any("Results amended" in str(c.args[0]) for c in tg2.plain.call_args_list)
    rich_html, fallback = amended_calls[0].args[:2]
    kwargs = amended_calls[0].kwargs
    assert kwargs["reply_to_message_id"] == 900
    assert kwargs["disable_notification"] is False  # LOUD
    assert "📝 Results amended: Abu Dhabi Grand Prix" in rich_html
    assert "📝 Results amended: Abu Dhabi Grand Prix" in fallback
    # Only what changed: Piastri & Antonelli, never the unchanged winner
    assert "Oscar Piastri" in rich_html and "Andrea Kimi Antonelli" in rich_html
    assert "P3 → P2" in rich_html and "15 → 18" in rich_html
    assert "P2 → P3" in rich_html and "18 → 15" in rich_html
    assert "+6.672 → +1.672" in rich_html
    assert "Max Verstappen" not in rich_html
    assert "Drivers' Championship" in rich_html and "197 → 200" in rich_html
    assert "Constructors' Championship" in rich_html and "481 → 484" in rich_html
    assert "Lando Norris" not in rich_html
    assert "PIA" in fallback and "3→2" in fallback
    assert all(
        len(line) <= 34 for line in fallback.split("<pre>")[1].split("</pre>")[0].splitlines()
    )

    # Pinned standings edited in place (no new standings message, no new pin)
    edit_ids = [c.args[0] for c in tg2.edit_rich.call_args_list]
    assert edit_ids == [351]
    assert "200" in tg2.edit_rich.call_args.args[2]
    assert tg2.pin.call_count == 0

    # site/data re-exported: results, standings, stats match the amended classification
    rd = json.loads((site_dir / "results" / "2026" / "23.json").read_text(encoding="utf-8"))
    assert [r["code"] for r in rd["results"][:3]] == ["VER", "PIA", "ANT"]
    last_race = json.loads((site_dir / "last_race.json").read_text(encoding="utf-8"))
    assert "Piastri" in json.dumps(last_race["results"][1])
    standings = json.loads((site_dir / "standings.json").read_text(encoding="utf-8"))
    pia = next(d for d in standings["drivers"] if d["code"] == "PIA")
    assert float(pia["points"]) == 200
    stats = json.loads((site_dir / "season_stats.json").read_text(encoding="utf-8"))
    assert stats["season"] == "2026"

    st2 = load_state(state_file)
    assert st2 is not None
    assert st2.result_watch["2026-R23-race"]["rows"]["piastri"]["position"] == "2"
    assert st2.standings_watch is not None
    assert st2.standings_watch["drivers"]["piastri"]["points"] == "200"
    assert st2.posted_amendments["2026-R23"]["message_id"] == 1000

    # 3) Same data again -> nothing new is posted or edited
    tg3 = _Telegram(first_id=1100)
    rep3 = _run(
        state_file,
        site_dir,
        datetime(2026, 12, 8, 17, 0, tzinfo=UTC),
        tg3,
        amended_race,
        amended_standings,
    )
    assert "gated" not in rep3.step_timings["jolpica"]  # Jolpica really was compared
    assert not _amendment_activity(tg3)

    # 4) More than 7 days after the race Jolpica is no longer watched for changes
    tg4 = _Telegram(first_id=1200)
    rep4 = _run(
        state_file,
        site_dir,
        datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
        tg4,
        penalised_race,
        _penalised_standings(),
    )
    assert "gated" not in rep4.step_timings["jolpica"]
    assert not _amendment_activity(tg4)


def test_amended_results_ignores_empty_and_cosmetic_jolpica_changes() -> None:
    race = _load("last_race_results.json")
    rows = build_result_rows(race, "race")
    # Cosmetic numeric formatting ("25" vs "25.0") and extra fields never count as amendments
    cosmetic = copy.deepcopy(race)
    for r in cosmetic["MRData"]["RaceTable"]["Races"][0]["Results"]:
        r["points"] = f"{float(r['points'])}"
        r["FastestLap"] = {"rank": "99"}
    assert diff_rows(rows, build_result_rows(cosmetic, "race")) == []
    assert format_results_amended_post("Abu Dhabi Grand Prix", "2026", []) == []


def test_amended_results_standings_catch_up_merges_into_same_message() -> None:
    first = [
        AmendmentSection(
            "🏁 Race",
            "race",
            diff_rows(
                build_result_rows(_load("race_results_pia_5s_penalty.json"), "race"),
                build_result_rows(_load("last_race_results.json"), "race"),
            ),
        )
    ]
    later = [
        AmendmentSection(
            "🏆 Drivers' Championship",
            "drivers",
            diff_rows(
                {"piastri": {"name": "Oscar Piastri", "position": "7", "points": "197"}},
                {"piastri": {"name": "Oscar Piastri", "position": "7", "points": "200"}},
                compare_time=False,
            ),
        )
    ]
    merged = merge_sections(first, later)
    assert [s.kind for s in merged] == ["race", "drivers"]
    posts = format_results_amended_post("Abu Dhabi Grand Prix", "2026", merged)
    assert len(posts) == 1
    assert posts[0].post_type == "results_amended"
    assert "197 → 200" in (posts[0].rich_html or "")
