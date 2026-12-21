"""Phase 3: the second watchdog (bot/heartbeat_check.py, run by heartbeat.yml)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from bot.heartbeat_check import decide, fetch_health, main, run

NOW = datetime(2027, 3, 14, 12, 0, tzinfo=UTC)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _health(
    tick_min: int = 2,
    dispatch_ok: bool = True,
    paused: bool = False,
    worker_alert_min: int | None = None,
    err: str | None = None,
) -> dict[str, Any]:
    return {
        "ok": dispatch_ok and tick_min < 20,
        "paused": paused,
        "cron": {"lastTickAt": _iso(NOW - timedelta(minutes=tick_min))},
        "dispatch": {"ok": dispatch_ok, "lastError": err},
        "liveWatcher": {"ok": True},
        "workerWatchdogAlertAt": (
            _iso(NOW - timedelta(minutes=worker_alert_min))
            if worker_alert_min is not None
            else None
        ),
    }


class _Resp:
    def __init__(self, payload: Any) -> None:
        self.payload = payload

    def json(self) -> Any:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def test_healthy_worker_no_alert() -> None:
    assert decide(_health(), NOW) is None


def test_stale_tick_alerts_with_minutes() -> None:
    assert decide(_health(tick_min=47), NOW) == "🛠 <b>Bot status:</b> Worker not ticking for 47 min"


def test_health_unreachable_alerts() -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise requests.ConnectionError("down")

    assert fetch_health("u", get=boom) is None
    assert fetch_health("u", get=lambda *a, **k: _Resp(ValueError("html"))) is None
    assert "GET /health failed" in str(decide(None, NOW))


def test_dispatch_failing_alerts_unless_worker_watchdog_already_did() -> None:
    text = decide(_health(dispatch_ok=False, err="HTTP 401 Bad credentials"), NOW)
    assert text is not None and "cannot start bot runs (HTTP 401 Bad credentials)" in text
    # The Worker's own watchdog alerted an hour ago: never both about the same problem.
    assert decide(_health(dispatch_ok=False, worker_alert_min=60), NOW) is None


def test_paused_never_alerts() -> None:
    assert decide(_health(tick_min=5, dispatch_ok=False, paused=True), NOW) is None


def test_cooldown_six_hours_and_stamp(tmp_path: Path) -> None:
    stamp = tmp_path / "hb" / "last_alert"
    sent: list[str] = []

    def send(t: str) -> bool:
        sent.append(t)
        return True

    def get(*a: Any, **k: Any) -> _Resp:
        return _Resp(_health(tick_min=30))

    r1 = run(url="u", stamp_file=stamp, dry_run=False, now=NOW, get=get, send=send)
    assert r1["alerted"] and len(sent) == 1
    assert (stamp.parent / "alerted_now").exists()
    r2 = run(
        url="u", stamp_file=stamp, dry_run=False, now=NOW + timedelta(hours=5), get=get, send=send
    )
    assert r2.get("suppressed_by_cooldown") and len(sent) == 1
    r3 = run(
        url="u",
        stamp_file=stamp,
        dry_run=False,
        now=NOW + timedelta(hours=6, minutes=1),
        get=get,
        send=send,
    )
    assert r3["alerted"] and len(sent) == 2


def test_dry_run_never_posts(tmp_path: Path) -> None:
    def send(t: str) -> bool:
        raise AssertionError("must not post in dry run")

    r = run(
        url="u",
        stamp_file=tmp_path / "s",
        dry_run=True,
        now=NOW,
        get=lambda *a, **k: _Resp(_health(tick_min=90)),
        send=send,
    )
    assert r["would_alert"] and not r["alerted"] and not (tmp_path / "s").exists()


def test_failed_send_keeps_no_stamp(tmp_path: Path) -> None:
    stamp = tmp_path / "s"
    r = run(
        url="u",
        stamp_file=stamp,
        dry_run=False,
        now=NOW,
        get=lambda *a, **k: _Resp(None),
        send=lambda t: False,
    )
    assert not r["alerted"] and not stamp.exists()


def test_main_dry_run_prints_json(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr("bot.heartbeat_check.requests.get", lambda *a, **k: _Resp(_health()))
    assert main(["--dry-run", "--url", "u", "--stamp-file", str(tmp_path / "s")]) == 0
    assert '"problem": null' in capsys.readouterr().out
