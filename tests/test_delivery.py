"""Phase 2: Telegram outage simulation for the Python bot. Zero duplicates, zero silent losses."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from bot.delivery import (
    DeliveryGuard,
    classify,
    first_line_key,
    mark_late,
    resolve_pending,
)
from bot.state import BotState, load_state, save_state
from bot.telegram import SendResult, _parse_telegram_response

T0 = datetime(2027, 3, 14, 13, 0, tzinfo=UTC)


class FakeChannel:
    """A channel with gap-free message numbers and a scripted Telegram.

    mode per call: ok | timeout_posted | timeout_lost | 429 | 502_posted | 502_lost.
    """

    def __init__(self, first_id: int = 100) -> None:
        self.messages: dict[int, str] = {}
        self.next_id = first_id
        self.script: list[str] = []
        self.default = "ok"
        self.alerts: list[str] = []
        self.probe_down = False
        self.probes = 0

    def _post(self, text: str) -> int:
        mid = self.next_id
        self.messages[mid] = text
        self.next_id += 1
        return mid

    def _answer(self, text: str) -> SendResult:
        mode = self.script.pop(0) if self.script else self.default
        if mode == "ok":
            mid = self._post(text)
            return SendResult(ok=True, message_id=mid, message_ids=(mid,))
        if mode == "429":
            return SendResult(ok=False, error="Too Many Requests", retry_after=3, retryable=True)
        if mode in {"timeout_posted", "502_posted"}:
            self._post(text)
        return SendResult(ok=False, error=f"{mode}", delivery_uncertain=True)

    def send_plain(self, html: str, **kw: Any) -> SendResult:
        return self._answer(html)

    def send_rich(self, rich: str, fallback: str, **kw: Any) -> SendResult:
        return self._answer(rich)

    def alert(self, html: str, **kw: Any) -> SendResult:
        if self.default != "ok":
            return SendResult(ok=False, error="502", delivery_uncertain=True)
        self.alerts.append(html)
        return SendResult(ok=True, message_id=self._post(html))

    def probe(self, mid: int) -> tuple[str, str]:
        self.probes += 1
        if self.probe_down:
            return "down", ""
        if mid in self.messages:
            return "found", self.messages[mid]
        return "absent", ""

    def copies(self, needle: str) -> int:
        return sum(1 for t in self.messages.values() if needle in t)


def _run(ch: FakeChannel, state: BotState, now: datetime, posts: list[str]) -> DeliveryGuard:
    """One bot run: look for unclear posts first, then send this run's posts (like run_poll)."""
    sleeps: list[float] = []
    guard = DeliveryGuard(state, now, alert_fn=ch.alert, sleep=sleeps.append)
    if any(p.get("status") == "checking" for p in state.pending_posts):
        resolve_pending(
            state,
            now,
            probe=ch.probe,
            guard=guard,
            send_rich_fn=ch.send_rich,
            send_plain_fn=ch.send_plain,
            alert_fn=ch.alert,
        )
    send = guard.wrap("plain", ch.send_plain)
    for text in posts:
        res = send(text, disable_notification=True)
        if res.ok and res.message_id is not None:
            state.sent_message_ids.append(res.message_id)
    guard.sleeps = sleeps  # type: ignore[attr-defined]
    return guard


def _seed(ch: FakeChannel, state: BotState) -> None:
    ch.script = ["ok"]
    _run(ch, state, T0 - timedelta(minutes=10), ["🏁 <b>Seed post</b>"])


def test_classify_four_kinds() -> None:
    assert classify(SendResult(ok=True)) == "ok"
    assert classify(SendResult(ok=False, retry_after=5)) == "retry"
    assert classify(SendResult(ok=False, retryable=True)) == "retry"
    assert classify(SendResult(ok=False, delivery_uncertain=True)) == "unknown"
    assert classify(SendResult(ok=False, error="Bad Request: chat not found")) == "refused"


def test_http_answers_map_to_kinds() -> None:
    def resp(code: int, body: dict[str, Any] | None) -> requests.Response:
        r = requests.Response()
        r.status_code = code
        r._content = (
            b"<html>bad gateway</html>" if body is None else __import__("json").dumps(body).encode()
        )
        return r

    assert classify(_parse_telegram_response(resp(502, None))) == "unknown"
    assert (
        classify(_parse_telegram_response(resp(500, {"ok": False, "description": "Internal"})))
        == "unknown"
    )
    r429 = _parse_telegram_response(
        resp(
            429, {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 7}}
        )
    )
    assert classify(r429) == "retry" and r429.retry_after == 7
    assert (
        classify(_parse_telegram_response(resp(400, {"ok": False, "description": "Bad"})))
        == "refused"
    )


def test_timeout_that_did_post_is_found_not_doubled() -> None:
    ch, st = FakeChannel(), BotState()
    _seed(ch, st)
    ch.script = ["timeout_posted"]
    _run(ch, st, T0, ["🚩 <b>Red flag</b> in FP1"])
    assert [p["status"] for p in st.pending_posts] == ["checking"]
    assert "Red flag" in st.pending_posts[0]["text"]  # full text kept
    _run(ch, st, T0 + timedelta(minutes=5), [])
    assert ch.copies("Red flag") == 1
    assert st.pending_posts[0]["status"] == "found"
    assert st.pending_posts[0]["message_id"] in st.sent_message_ids


def test_timeout_that_did_not_post_is_sent_again_with_rewind_mark() -> None:
    ch, st = FakeChannel(), BotState()
    _seed(ch, st)
    ch.script = ["timeout_lost"]
    _run(ch, st, T0, ["🚩 <b>Red flag</b> in FP1"])
    assert ch.copies("Red flag") == 0
    _run(ch, st, T0 + timedelta(minutes=5), [])
    assert ch.copies("Red flag") == 1
    assert any(t.startswith("⏪ 🚩") for t in ch.messages.values())
    assert st.pending_posts[0]["status"] == "resent"
    # A third run changes nothing.
    _run(ch, st, T0 + timedelta(minutes=10), [])
    assert ch.copies("Red flag") == 1


def test_429_waits_retry_after_then_posts_once() -> None:
    ch, st = FakeChannel(), BotState()
    ch.script = ["429", "429", "ok"]
    g = _run(ch, st, T0, ["📋 <b>Qualifying results</b>"])
    assert ch.copies("Qualifying results") == 1
    assert g.sleeps == [3.0, 3.0]  # type: ignore[attr-defined]
    assert st.pending_posts == []


def test_429_beyond_budget_is_not_posted_and_not_marked() -> None:
    ch, st = FakeChannel(), BotState()
    ch.default = "429"
    guard = DeliveryGuard(st, T0, alert_fn=None, sleep=lambda s: None, budget_s=5)
    res = guard.wrap("plain", ch.send_plain)("x")
    assert not res.ok and res.retryable and not res.delivery_uncertain
    assert st.pending_posts == [] and ch.messages == {}


def test_edits_are_repeated_and_never_saved_as_pending() -> None:
    calls: list[int] = []

    def edit(mid: int, html: str, **kw: Any) -> SendResult:
        calls.append(mid)
        if len(calls) < 3:
            return SendResult(ok=False, error="502", delivery_uncertain=True)
        return SendResult(ok=True, message_id=mid)

    st = BotState()
    res = DeliveryGuard(st, T0, sleep=lambda s: None).wrap("edit_plain", edit)(5, "x")
    assert res.ok and calls == [5, 5, 5] and st.pending_posts == []


def test_unclear_when_owner_check_impossible_alerts_once_never_resends() -> None:
    ch, st = FakeChannel(), BotState()
    _seed(ch, st)
    ch.script = ["timeout_lost"]
    _run(ch, st, T0, ["🟡 <b>Yellow flag</b>"])
    g = DeliveryGuard(st, T0 + timedelta(minutes=5), alert_fn=ch.alert, sleep=lambda s: None)
    resolve_pending(
        st,
        T0 + timedelta(minutes=5),
        probe=None,
        guard=g,
        send_rich_fn=ch.send_rich,
        send_plain_fn=ch.send_plain,
        alert_fn=ch.alert,
    )
    assert st.pending_posts[0]["status"] == "unclear"
    assert ch.copies("Yellow flag") == 1  # only the alert line mentions it
    assert len([a for a in ch.alerts if "Could not confirm" in a]) == 1
    _run(ch, st, T0 + timedelta(minutes=10), [])
    assert len([a for a in ch.alerts if "Could not confirm" in a]) == 1


def test_one_and_a_half_hours_of_502_zero_duplicates_zero_silent_losses(tmp_path: Path) -> None:
    """Runs every 5 min; Telegram answers 502 for 90 min (some 502s did post)."""
    ch, st = FakeChannel(), BotState()
    path = tmp_path / "state.json"
    _seed(ch, st)
    save_state(st, path)
    start = T0
    sent_texts: list[str] = []
    for i in range(0, 19):  # 0..90 min
        now = start + timedelta(minutes=5 * i)
        st = load_state(path) or BotState()
        ch.default = "502_lost"
        ch.probe_down = True
        ch.script = ["502_posted"] if i % 4 == 1 else []
        text = f"📰 <b>Post number {i}</b>"
        sent_texts.append(text)
        _run(ch, st, now, [text])
        save_state(st, path)
    # Alert never got through during the outage.
    assert ch.alerts == []
    # Telegram is back.
    ch.default = "ok"
    ch.probe_down = False
    st = load_state(path) or BotState()
    _run(ch, st, start + timedelta(minutes=95), ["✔️ <b>After the outage</b>"])
    save_state(st, path)

    for i in range(19):
        assert ch.copies(f"Post number {i}</b>") <= 1, f"duplicate of post {i}"
    by_status: dict[str, int] = {}
    for p in st.pending_posts:
        by_status[p["status"]] = by_status.get(p["status"], 0) + 1
    # Every post of the outage is accounted for: found, resent (fresh ones), or listed.
    assert sum(by_status.values()) == 19
    assert by_status.get("checking", 0) == 0
    listed = "\n".join(ch.alerts)
    for p in st.pending_posts:
        num = first_line_key(p["text"]).split()[-1]
        if p["status"] == "found":
            assert ch.copies(f"Post number {num}</b>") == 1
        elif p["status"] == "resent":
            assert any(
                t.startswith(f"⏪ 📰 <b>Post number {num}</b>") for t in ch.messages.values()
            )
        else:
            assert p["status"] == "dropped"
            assert f"Post number {num}" in listed
            assert ch.copies(f"Post number {num}</b>") == 0
    # Posts newer than 30 min were sent again; older ones were only listed.
    assert by_status.get("resent", 0) >= 1 and by_status.get("dropped", 0) >= 1
    # One "back" alert for the outage, one list alert.
    assert len([a for a in ch.alerts if "answering again" in a]) == 1
    assert len([a for a in ch.alerts if "Not sent again (too old)" in a]) == 1
    assert ch.copies("After the outage") == 1


def test_outage_alert_once_after_five_minutes_and_back_once() -> None:
    ch, st = FakeChannel(), BotState()
    sends = {"n": 0}

    def partly_down(html: str, **kw: Any) -> SendResult:
        sends["n"] += 1
        return SendResult(ok=False, error="Could not connect", retryable=True)

    for i in range(4):
        g = DeliveryGuard(
            st, T0 + timedelta(minutes=2 * i), alert_fn=ch.alert, sleep=lambda s: None, budget_s=0
        )
        g.wrap("plain", partly_down)("x")
    assert len([a for a in ch.alerts if "not answering" in a]) == 1
    g = DeliveryGuard(st, T0 + timedelta(minutes=9), alert_fn=ch.alert, sleep=lambda s: None)
    g.wrap("plain", ch.send_plain)("fine")
    g.wrap("plain", ch.send_plain)("fine again")
    assert len([a for a in ch.alerts if "answering again" in a]) == 1
    assert st.telegram_outage == {}


def test_mark_late_and_match_keys() -> None:
    assert mark_late("<h1>📄 Doc</h1><p>x</p>").startswith("<h1>⏪ 📄 Doc")
    assert mark_late("🚩 <b>Red</b>") == "⏪ 🚩 <b>Red</b>"
    assert mark_late("⏪ x") == "⏪ x"
    assert first_line_key("<h1>📄 Decision &amp; Car 1</h1><p>more</p>") == "decision car 1"


def test_pending_posts_survive_state_round_trip(tmp_path: Path) -> None:
    st = BotState()
    st.pending_posts.append({"id": "a", "status": "checking", "text": "x"})
    st.telegram_outage.update({"since": "2027-03-14T13:00:00Z"})
    save_state(st, tmp_path / "s.json")
    back = load_state(tmp_path / "s.json")
    assert back is not None
    assert back.pending_posts == st.pending_posts and back.telegram_outage == st.telegram_outage


def test_skip_run_after_resume_records_but_never_sends() -> None:
    """Phase 4: the first run after /resume marks pause items as seen; Telegram is never called."""
    st = BotState()

    def must_not_send(*a: Any, **k: Any) -> SendResult:
        raise AssertionError("nothing may reach Telegram in a skip run")

    g = DeliveryGuard(st, T0, alert_fn=must_not_send, skip_posts=True)
    for kind in ("rich", "plain", "document", "media_group", "edit_rich", "pin", "delete"):
        res = g.wrap(kind, must_not_send)("x", "y")
        assert res.ok and res.message_id is None
    assert g.skipped == 7 and st.pending_posts == []
