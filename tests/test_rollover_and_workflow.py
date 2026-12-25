"""Regression tests for Phase 2 (workflow), Phase 3 (rollover), and Phase 6 (heartbeat)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bot import heartbeat_check
from bot.state import BotState, is_newer_round, make_round_ref, rollover_season

ROOT = Path(__file__).resolve().parents[1]


def test_rollover_blocks_older_season_and_resets_last_posted_summary() -> None:
    st = BotState(
        active_season="2026",
        last_race=make_round_ref("2026", 23),
        last_qualifying=make_round_ref("2026", 23),
        last_sprint=make_round_ref("2026", 23),
        last_sprint_qualifying=make_round_ref("2026", 23),
        last_posted_summary={"last_race": {"season": "2026", "round": 23}},
    )
    assert rollover_season(st, "2027") is True
    assert st.active_season == "2027"
    assert st.last_race is None
    assert st.last_posted_summary == {}

    # Older season from Jolpica current/last/* must NEVER post even when previous is None
    assert is_newer_round(make_round_ref("2026", 23), None, min_season=st.active_season) is False
    assert is_newer_round(make_round_ref("2027", 1), None, min_season=st.active_season) is True


def test_f1_bot_workflow_checks_out_after_sha_and_uses_pages_concurrency() -> None:
    yml = (ROOT / ".github" / "workflows" / "f1_bot.yml").read_text(encoding="utf-8")
    assert "after_sha: ${{ steps.commit.outputs.after_sha }}" in yml
    assert "ref: ${{ needs.poll.outputs.after_sha }}" in yml
    assert "group: pages" in yml
    assert "if: always()" in yml
    assert "Verify live Pages manifest matches committed commit" in yml


def test_heartbeat_clears_stale_alerted_now_flag(tmp_path: Path) -> None:
    stamp = tmp_path / "last_alert"
    flag = tmp_path / "alerted_now"
    flag.write_text("1", encoding="utf-8")

    class _FakeResp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "ok": True,
                "cron": {"lastTickAt": "2026-12-25T10:00:00Z"},
                "dispatch": {"ok": True},
            }

    out = heartbeat_check.run(
        url="https://example.invalid/health",
        stamp_file=stamp,
        dry_run=False,
        now=datetime(2026, 12, 25, 10, 5, tzinfo=UTC),
        get=lambda *_a, **_kw: _FakeResp(),
    )
    assert out["health_ok"] is True
    assert not flag.exists()
