"""New Year until round 1: Jolpica has no finished race yet. That is not a failing source."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bot.f1_data import F1DataError, NoRaceYetError, fetch_last_race_results
from bot.runner import run_poll
from bot.state import BotState, save_state
from bot.telegram import SendResult

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _session(status: int, text: str) -> MagicMock:
    resp = MagicMock(status_code=status, ok=False, text=text, reason="Not Found", headers={})
    return MagicMock(get=MagicMock(return_value=resp))


def test_only_the_exact_no_race_answer_counts_as_no_race_yet() -> None:
    with pytest.raises(NoRaceYetError):
        fetch_last_race_results(session=_session(404, '{"detail":"Race round not found"}'))
    for status, text in ((404, '{"detail":"Not found"}'), (403, "Race round not found")):
        with pytest.raises(F1DataError) as err:
            fetch_last_race_results(session=_session(status, text))
        assert not isinstance(err.value, NoRaceYetError)


@pytest.mark.parametrize(
    ("error", "expected", "errors"),
    [
        (NoRaceYetError("No finished race yet"), "Jolpica: ok", 0),
        (F1DataError("API returned HTTP 500"), "Jolpica: failing since", 1),
    ],
)
def test_monday_health_post_tells_no_race_from_a_real_failure(
    tmp_path: Path, error: F1DataError, expected: str, errors: int
) -> None:
    def no_result() -> dict:
        raise error

    schedule = json.loads((FIXTURES_DIR / "current_schedule.json").read_text(encoding="utf-8"))
    state_file = tmp_path / "state.json"
    save_state(BotState(active_season="2026"), state_file)
    send = MagicMock(return_value=SendResult(ok=True, message_id=1))
    report = run_poll(
        state_path=state_file,
        now=datetime(2026, 2, 9, 6, 5, tzinfo=UTC),  # Monday 09:05 EAT, before round 1
        skip_calendar_change_check=True,
        enable_stickers_override=False,
        fetch_schedule_fn=lambda _: schedule,
        fetch_calendar_fn=lambda _: {"season": "2027", "events": []},
        fetch_drivers_fn=lambda _: {},
        fetch_openf1_car_map_fn=lambda _: {},
        fetch_race_fn=no_result,
        fetch_qualifying_fn=no_result,
        fetch_sprint_qualifying_fn=no_result,
        fetch_sprint_fn=no_result,
        fetch_fia_docs_fn=lambda **_: [],
        fetch_youtube_fn=lambda: [],
        send_plain_fn=send,
        send_rich_fn=send,
    )
    assert expected in str(send.call_args_list)
    assert len(report.errors) == errors
