"""Regression tests for off-season calendar stability, source switches, and repeat safety nets."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bot.f1_data import F1DataError
from bot.runner import run_poll
from bot.runner_helpers import _resolve_active_calendar, resolve_active_calendar_with_source
from bot.state import BotState, calendar_events_signature, compute_calendar_hashes
from bot.telegram import SendResult

FINISHED_2026_SCHEDULE: dict[str, Any] = {
    "MRData": {
        "RaceTable": {
            "season": "2026",
            "Races": [
                {
                    "season": "2026",
                    "round": "23",
                    "raceName": "Abu Dhabi Grand Prix",
                    "date": "2026-12-06",
                    "time": "13:00:00Z",
                    "Circuit": {
                        "circuitId": "yas_marina",
                        "circuitName": "Yas Marina Circuit",
                        "Location": {"locality": "Abu Dhabi", "country": "UAE"},
                    },
                }
            ],
        }
    }
}


def _make_2027_cal(
    *,
    source: str = "sportstimes",
    bahrain_start: str = "2027-03-12",
    bahrain_end: str = "2027-03-14",
    venue: str = "Sakhir",
) -> dict[str, Any]:
    return {
        "season": "2027",
        "source": source,
        "events": [
            {
                "round": 1,
                "name": "Bahrain Grand Prix",
                "venue": venue,
                "start_date": bahrain_start,
                "end_date": bahrain_end,
                "is_sprint": True,
                "tbc": True,
                "sessions": {"gp": f"{bahrain_end}T15:00:00Z"},
            },
            {
                "round": 2,
                "name": "Saudi Arabian Grand Prix",
                "venue": "Jeddah",
                "start_date": "2027-03-19",
                "end_date": "2027-03-21",
                "is_sprint": False,
                "tbc": True,
                "sessions": {"gp": "2027-03-21T17:00:00Z"},
            },
        ],
    }


def _base_state(cal_2027: dict[str, Any], now_iso: str) -> BotState:
    cal_hash, cal_struct_hash = compute_calendar_hashes(cal_2027)
    return BotState(
        active_season="2026",
        last_race={"season": "2026", "round": 23},
        last_qualifying={"season": "2026", "round": 23},
        last_sprint_qualifying={"season": "2026", "round": 23},
        last_sprint={"season": "2026", "round": 23},
        calendar_hash=cal_hash,
        calendar_structure_hash=cal_struct_hash,
        cached_active_calendar=cal_2027,
        cached_season_calendars={"2027": cal_2027},
        last_channel_description=(
            "🏎 F1 Updates · Next: Bahrain GP (Sprint) in 77d · Leader: ANT 442 pts"
        ),
        last_countdown_date="2026-12-21",
        last_health_post_date="2026-12-21",
        last_run=now_iso,
        source_last_checked={
            "calendar": now_iso,
            "jolpica": now_iso,
            "fia": now_iso,
            "youtube": now_iso,
        },
    )


def _dummy_send_ok(*_args: Any, **_kwargs: Any) -> SendResult:
    return SendResult(ok=True, message_id=999, used_rich=True)


def test_48h_flaky_2027_calendar_fetch_produces_zero_posts_and_stable_hash(
    tmp_path: Path,
) -> None:
    """Simulate 48 hours of 5-min runs with random 503/429/timeout/empty 2027 fetches."""
    cal_2027 = _make_2027_cal()
    initial_hash, _ = compute_calendar_hashes(cal_2027)
    start_dt = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
    state = _base_state(cal_2027, start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"))
    state_file = tmp_path / "state.json"

    rng = random.Random(42)
    sent_posts: list[tuple[str, str]] = []

    def record_rich(rich_html: str, plain_html: str, **_kw: Any) -> SendResult:
        sent_posts.append(("rich", plain_html))
        return SendResult(ok=True, message_id=1000 + len(sent_posts), used_rich=True)

    def record_plain(text: str, **_kw: Any) -> SendResult:
        sent_posts.append(("plain", text))
        return SendResult(ok=True, message_id=1000 + len(sent_posts), used_rich=False)

    # 48h * 12 runs/hour = 576 runs (step every 5 min)
    for i in range(576):
        now_utc = start_dt + timedelta(minutes=5 * i)
        roll = rng.random()

        def flaky_cal(season: int, _roll: float = roll) -> dict[str, Any]:
            if season == 2027:
                if _roll < 0.2:
                    raise F1DataError("HTTP 503 from sportstimes")
                if _roll < 0.35:
                    raise F1DataError("HTTP 429 rate limited")
                if _roll < 0.45:
                    raise F1DataError("Request timed out")
                if _roll < 0.55:
                    return {"season": "2027", "source": "sportstimes", "events": []}
            return cal_2027

        def standings_ok() -> dict[str, Any]:
            return {
                "MRData": {
                    "StandingsTable": {
                        "StandingsLists": [
                            {
                                "DriverStandings": [
                                    {
                                        "points": "442",
                                        "Driver": {"code": "ANT", "familyName": "Antonelli"},
                                    }
                                ]
                            }
                        ]
                    }
                }
            }

        run_poll(
            state_path=state_file,
            now=now_utc,
            initial_state_override=state,
            dry_run=False,
            respect_source_gates=True,
            enable_phase5_extras=False,
            fetch_schedule_fn=lambda _s: FINISHED_2026_SCHEDULE,
            fetch_calendar_fn=flaky_cal,
            fetch_race_fn=lambda: {},
            fetch_qualifying_fn=lambda: {},
            fetch_sprint_qualifying_fn=lambda: None,
            fetch_sprint_fn=lambda: {},
            fetch_driver_standings_fn=standings_ok,
            fetch_fia_docs_fn=lambda **_kw: [],
            fetch_youtube_fn=lambda: [],
            send_rich_fn=record_rich,
            send_plain_fn=record_plain,
            set_chat_description_fn=_dummy_send_ok,
        )
        # Re-use mutated state from disk on next iteration
        from bot.state import load_state

        reloaded = load_state(state_file)
        if reloaded is not None:
            state = reloaded

        assert state.calendar_hash == initial_hash
        assert (state.cached_active_calendar or {}).get("season") == "2027"

    assert sent_posts == []


def test_real_calendar_change_posts_once_silent_offseason_and_respects_cooldown(
    tmp_path: Path,
) -> None:
    """Moving a round posts exactly ONE silent update; a second change within 24h is deferred."""
    cal_v1 = _make_2027_cal(bahrain_start="2027-03-12", bahrain_end="2027-03-14")
    cal_v2 = _make_2027_cal(bahrain_start="2027-03-05", bahrain_end="2027-03-07")
    cal_v3 = _make_2027_cal(bahrain_start="2027-03-26", bahrain_end="2027-03-28")
    now1 = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    state = _base_state(cal_v1, (now1 - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    state_file = tmp_path / "state.json"

    sent: list[dict[str, Any]] = []

    def cap_rich(_rich: str, plain: str, **kw: Any) -> SendResult:
        sent.append({"text": plain, "silent": bool(kw.get("disable_notification"))})
        return SendResult(ok=True, message_id=2000 + len(sent), used_rich=True)

    # First real move -> posts once (next_race + calendar, both silent in off-season)
    run_poll(
        state_path=state_file,
        now=now1,
        initial_state_override=state,
        enable_phase5_extras=False,
        fetch_schedule_fn=lambda _s: FINISHED_2026_SCHEDULE,
        fetch_calendar_fn=lambda _s: cal_v2,
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [],
        fetch_youtube_fn=lambda: [],
        send_rich_fn=cap_rich,
        send_plain_fn=lambda _t, **_k: SendResult(ok=True, message_id=2099),
        set_chat_description_fn=_dummy_send_ok,
    )
    assert len(sent) == 2
    assert all(p["silent"] for p in sent)
    assert "2027 Bahrain Grand Prix" in sent[0]["text"]
    assert "not yet published" not in sent[0]["text"].lower()

    # Second move 1 hour later -> suppressed by 24h cooldown
    from bot.state import load_state

    state2 = load_state(state_file)
    assert state2 is not None
    sent.clear()
    run_poll(
        state_path=state_file,
        now=now1 + timedelta(hours=1),
        initial_state_override=state2,
        enable_phase5_extras=False,
        fetch_schedule_fn=lambda _s: FINISHED_2026_SCHEDULE,
        fetch_calendar_fn=lambda _s: cal_v3,
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [],
        fetch_youtube_fn=lambda: [],
        send_rich_fn=cap_rich,
        send_plain_fn=lambda _t, **_k: SendResult(ok=True, message_id=2199),
        set_chat_description_fn=_dummy_send_ok,
    )
    assert sent == []


def test_source_switch_with_same_events_never_posts(tmp_path: Path) -> None:
    """Switching sportstimes -> jolpica with identical rounds/dates/sprint flags posts nothing."""
    cal_st = _make_2027_cal(source="sportstimes", venue="Sakhir")
    cal_j = _make_2027_cal(source="jolpica", venue="Bahrain International Circuit")
    assert calendar_events_signature(cal_st) == calendar_events_signature(cal_j)

    now1 = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    state = _base_state(cal_st, (now1 - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    state_file = tmp_path / "state.json"

    sent: list[str] = []
    run_poll(
        state_path=state_file,
        now=now1,
        initial_state_override=state,
        enable_phase5_extras=False,
        fetch_schedule_fn=lambda _s: FINISHED_2026_SCHEDULE,
        fetch_calendar_fn=lambda _s: cal_j,
        fetch_race_fn=lambda: {},
        fetch_qualifying_fn=lambda: {},
        fetch_sprint_qualifying_fn=lambda: None,
        fetch_sprint_fn=lambda: {},
        fetch_fia_docs_fn=lambda **_kw: [],
        fetch_youtube_fn=lambda: [],
        send_rich_fn=lambda _r, p, **_k: (
            sent.append(p),
            SendResult(ok=True, message_id=1, used_rich=True),
        )[1],
        send_plain_fn=lambda p, **_k: (sent.append(p), SendResult(ok=True, message_id=1))[1],
        set_chat_description_fn=_dummy_send_ok,
    )
    assert sent == []


def test_resolve_active_calendar_never_falls_back_to_finished_older_season() -> None:
    """Once 2027 is cached, a failed 2027 fetch returns cached 2027 (is_fresh=False), never 2026."""
    cal_2027 = _make_2027_cal()
    now_utc = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)

    resolved, is_fresh = resolve_active_calendar_with_source(
        FINISHED_2026_SCHEDULE,
        None,
        now_utc,
        cached_active_calendar=cal_2027,
        cached_season_calendars={"2027": cal_2027},
    )
    assert resolved is not None
    assert resolved["season"] == "2027"
    assert is_fresh is False

    # Backward-compatible wrapper also never regresses
    resolved_compat = _resolve_active_calendar(
        FINISHED_2026_SCHEDULE,
        None,
        now_utc,
        cached_active_calendar=cal_2027,
        cached_season_calendars={"2027": cal_2027},
    )
    assert resolved_compat is not None
    assert resolved_compat["season"] == "2027"


def test_dec_20_to_26_replay_produces_zero_repeats_and_keeps_leader_description(
    tmp_path: Path,
) -> None:
    """Replay the exact Dec 20-26 failure sequence (Jolpica 530 + 4x sportstimes 503)."""
    cal_2027 = _make_2027_cal()
    initial_hash, _ = compute_calendar_hashes(cal_2027)
    start_dt = datetime(2026, 12, 24, 9, 15, tzinfo=UTC)
    state = _base_state(cal_2027, start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"))
    state_file = tmp_path / "state.json"

    events = [
        # (offset_minutes, schedule_fails, cal_2027_fails, standings_fails)
        (0, True, False, True),  # b14b2c2: Jolpica 530
        (5, False, False, False),  # recovery
        (1470, False, True, False),  # 8290be2: sportstimes 503
        (1475, False, False, False),  # a3db600: recovery
        (1605, False, True, False),  # 03fbdf2: sportstimes 503
        (1610, False, False, False),  # db3f9b9: recovery
        (1870, False, True, False),  # 1b075cc: sportstimes 503
        (1875, False, False, False),  # 20903b1: recovery
        (2105, False, True, False),  # f942044: sportstimes 503
        (2110, False, False, False),  # 23546d7: recovery
    ]

    desc_updates: list[str] = []
    posts: list[str] = []

    for off_min, sched_fail, cal_fail, st_fail in events:
        now_utc = start_dt + timedelta(minutes=off_min)

        def _sched(_s: str | int, _fail: bool = sched_fail) -> dict[str, Any]:
            if _fail:
                raise F1DataError("HTTP 530 Cloudflare 1033")
            return FINISHED_2026_SCHEDULE

        def _cal(_s: int, _fail: bool = cal_fail) -> dict[str, Any]:
            if _fail:
                raise F1DataError("HTTP 503 from sportstimes")
            return cal_2027

        def _st(_fail: bool = st_fail) -> dict[str, Any]:
            if _fail:
                raise F1DataError("HTTP 530 Cloudflare 1033")
            return {
                "MRData": {
                    "StandingsTable": {
                        "StandingsLists": [
                            {
                                "DriverStandings": [
                                    {
                                        "points": "442",
                                        "Driver": {"code": "ANT", "familyName": "Antonelli"},
                                    }
                                ]
                            }
                        ]
                    }
                }
            }

        def _set_desc(desc: str) -> SendResult:
            desc_updates.append(desc)
            return SendResult(ok=True, message_id=None)

        report = run_poll(
            state_path=state_file,
            now=now_utc,
            initial_state_override=state,
            dry_run=True,
            enable_phase5_extras=True,
            fetch_schedule_fn=_sched,
            fetch_calendar_fn=_cal,
            fetch_race_fn=lambda: {},
            fetch_qualifying_fn=lambda: {},
            fetch_sprint_qualifying_fn=lambda: None,
            fetch_sprint_fn=lambda: {},
            fetch_driver_standings_fn=_st,
            fetch_fia_docs_fn=lambda **_kw: [],
            fetch_youtube_fn=lambda: [],
            set_chat_description_fn=_set_desc,
        )
        for p in report.planned_posts:
            if p.post_type in ("next_race", "calendar"):
                posts.append(p.post_type)
            if p.post_type == "channel_description":
                assert "Leader: ANT 442 pts" in p.text
                assert "Bahrain GP" in p.text

        assert state.calendar_hash == initial_hash

    assert posts == []
    assert desc_updates == []
