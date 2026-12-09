"""Tests for Final Polish: pin service message guard, 13-month state pruning, and 2027 rollover simulation."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

from bot.simulator import run_simulation
from bot.state import BotState, prune_old_state
import bot.telegram as tg


def test_pin_service_message_guard_skips_delete_if_another_send_happened() -> None:
    # Case 1: Nothing sent since pin -> deletes id+1
    del_mock_1 = MagicMock(return_value=tg.SendResult(ok=True))
    pin_mock_1 = MagicMock(return_value=tg.SendResult(ok=True))
    pres1, deleted1 = tg.pin_and_try_delete_service_message(
        500, pin_fn=pin_mock_1, delete_fn=del_mock_1
    )
    assert pres1.ok is True
    assert deleted1 is True
    del_mock_1.assert_called_once_with(501)

    # Case 2: Bot sends another message during/after pin -> MUST skip deleting id+1!
    del_mock_2 = MagicMock(return_value=tg.SendResult(ok=True))

    def _pin_with_interleaved_send(msg_id: int, **kwargs):
        tg._bump_send_seq()
        return tg.SendResult(ok=True)

    pres2, deleted2 = tg.pin_and_try_delete_service_message(
        500, pin_fn=_pin_with_interleaved_send, delete_fn=del_mock_2
    )
    assert pres2.ok is True
    assert deleted2 is False
    assert del_mock_2.call_count == 0


def test_prune_old_state_drops_records_older_than_13_months() -> None:
    now = datetime(2027, 4, 1, 12, 0, tzinfo=timezone.utc)
    st = BotState(
        active_season="2027",
        posted_fia_docs=["https://fia.com/old.pdf", "https://fia.com/recent.pdf"],
        fia_doc_timestamps={
            "https://fia.com/old.pdf": "2025-12-01T10:00:00Z",      # > 13 months old -> drop
            "https://fia.com/recent.pdf": "2027-03-14T10:00:00Z",   # recent -> keep
        },
        posted_youtube_videos=["old_vid", "recent_vid"],
        youtube_video_timestamps={
            "old_vid": "2026-01-01T10:00:00Z",     # > 13 months old -> drop
            "recent_vid": "2027-03-14T18:00:00Z",  # recent -> keep
        },
        penalty_points={
            "Old Driver": {"entries": [{"date": "2025-11-01", "points": 2}], "total_12m": 2},
            "Mixed Driver": {
                "entries": [
                    {"date": "2025-10-01", "points": 2},  # > 13 months -> drop
                    {"date": "2027-03-14", "points": 3},  # recent -> keep
                ],
                "total_12m": 5,
            },
        },
        pinned_standings_message_id=400,
    )

    removed = prune_old_state(st, now)
    assert removed == 4  # 1 FIA + 1 YT + 2 penalty entries
    assert st.posted_fia_docs == ["https://fia.com/recent.pdf"]
    assert st.posted_youtube_videos == ["recent_vid"]
    assert "Old Driver" not in st.penalty_points
    assert st.penalty_points["Mixed Driver"]["total_12m"] == 3
    assert st.pinned_standings_message_id == 400  # everything else kept untouched


def test_2027_rollover_simulations() -> None:
    # 1. Testing day 1 end
    r1 = run_simulation("2027-02-24T17:00+03:00")
    assert any(p.post_type == "testing_day" for p in r1.planned_posts)

    # 2. Bahrain FP1 (sprint weekend)
    r2 = run_simulation("2027-03-12T13:00")
    assert any(p.post_type == "practice_result" for p in r2.planned_posts)

    # 3. Post-Bahrain 2027 race rollover (new pin + unpin prev #36 + Car 99 unmapped)
    r3 = run_simulation("2027-03-14T20:00+03:00")
    assert any("SEND+PIN + UNPIN prev #36" in s for s in r3.posts_sent)
    fia_posts = [p for p in r3.planned_posts if p.post_type == "fia_document"]
    assert fia_posts
    assert "Car 12 (Kimi Antonelli)" in fia_posts[0].text
    assert "Car 99" in fia_posts[0].text
    assert "Car 99 (" not in fia_posts[0].text
