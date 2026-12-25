"""Second watchdog (runs in .github/workflows/heartbeat.yml every 30 minutes).

Watches the Cloudflare Worker from the outside. The Worker's own watchdog (cron) reports
"no successful bot run"; this one reports only what the Worker cannot report itself:
- the Worker's cron has not ticked for 20+ minutes,
- GET /health does not answer (or answers garbage),
- dispatching f1_bot.yml is failing (e.g. an expired GITHUB_TOKEN).

At most ONE silent channel alert every 6 hours. The last alert time is kept in a small file
that the workflow carries between runs in the Actions cache (never in state.json commits).
Nothing is alerted while the owner has paused the bot. Never prints tokens or chat IDs.

Usage: python -m bot.heartbeat_check [--dry-run] [--stamp-file PATH] [--url URL]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

DEFAULT_HEALTH_URL = "https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev/health"
TICK_STALE_MIN = 20
COOLDOWN_S = 6 * 3600
# The Worker's own watchdog alerted within this window: the problem is already reported.
WORKER_ALERT_WINDOW_S = 6 * 3600


def _parse(iso: Any) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def fetch_health(url: str, get: Callable[..., Any] | None = None) -> dict[str, Any] | None:
    """The Worker's /health JSON, or None when it does not answer with JSON."""
    try:
        resp = (get or requests.get)(url, timeout=20, headers={"User-Agent": "f1-heartbeat"})
        data = resp.json()
    except (requests.RequestException, ValueError):
        return None
    return data if isinstance(data, dict) and "cron" in data else None


def decide(health: dict[str, Any] | None, now: datetime) -> str | None:
    """The alert text (without cooldown), or None when nothing is wrong for this watchdog."""
    if health is None:
        return "🛠 <b>Bot status:</b> Worker not answering (GET /health failed)"
    if health.get("paused"):
        return None
    cron = health.get("cron") or {}
    last_tick = _parse(cron.get("lastTickAt"))
    if last_tick is None:
        return "🛠 <b>Bot status:</b> Worker not ticking (no cron tick recorded)"
    age_min = int((now - last_tick).total_seconds() // 60)
    if age_min >= TICK_STALE_MIN:
        return f"🛠 <b>Bot status:</b> Worker not ticking for {age_min} min"
    dispatch = health.get("dispatch") or {}
    if not dispatch.get("ok"):
        worker_alert = _parse(health.get("workerWatchdogAlertAt"))
        if worker_alert and (now - worker_alert).total_seconds() < WORKER_ALERT_WINDOW_S:
            return None  # the Worker's own watchdog already told the channel
        err = str(dispatch.get("lastError") or "no recent successful dispatch")[:80]
        return f"🛠 <b>Bot status:</b> Worker cannot start bot runs ({_esc(err)})"
    return None


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def read_stamp(path: Path) -> datetime | None:
    try:
        return _parse(path.read_text(encoding="utf-8").strip())
    except OSError:
        return None


def run(
    *,
    url: str,
    stamp_file: Path,
    dry_run: bool,
    now: datetime | None = None,
    get: Callable[..., Any] | None = None,
    send: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    alerted_flag = stamp_file.parent / "alerted_now"
    if alerted_flag.exists():
        alerted_flag.unlink()
    health = fetch_health(url, get=get)
    text = decide(health, now)
    out: dict[str, Any] = {
        "health_ok": bool(health and health.get("ok")),
        "problem": text,
        "alerted": False,
        "dry_run": dry_run,
    }
    if text is None:
        return out
    last = read_stamp(stamp_file)
    if last and (now - last).total_seconds() < COOLDOWN_S:
        out["suppressed_by_cooldown"] = True
        return out
    if dry_run:
        out["would_alert"] = True
        return out
    sender = send or _send_silent
    if sender(text):
        stamp_file.parent.mkdir(parents=True, exist_ok=True)
        stamp_file.write_text(now.strftime("%Y-%m-%dT%H:%M:%SZ"), encoding="utf-8")
        # Tells the workflow to save the new time in the Actions cache.
        (stamp_file.parent / "alerted_now").write_text("1", encoding="utf-8")
        out["alerted"] = True
    return out


def _send_silent(text: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    if not token or not chat:
        print("Telegram credentials missing; no alert sent.")
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat,
                "text": text,
                "parse_mode": "HTML",
                "disable_notification": True,
                "link_preview_options": {"is_disabled": True},
            },
            timeout=20,
        )
        return bool(r.json().get("ok"))
    except (requests.RequestException, ValueError):
        print("Telegram did not answer; the alert is tried again next run.")
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="decide only, never post")
    ap.add_argument("--url", default=os.getenv("WORKER_HEALTH_URL") or DEFAULT_HEALTH_URL)
    ap.add_argument("--stamp-file", default=".heartbeat/last_alert")
    args = ap.parse_args(argv)
    result = run(url=args.url, stamp_file=Path(args.stamp_file), dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
