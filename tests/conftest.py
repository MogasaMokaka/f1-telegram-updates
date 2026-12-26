"""Global pytest safety guard: never allow non-live tests to use real Telegram secrets."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _block_real_telegram_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear real Telegram credentials during tests unless RUN_LIVE_TELEGRAM=1."""
    if os.getenv("RUN_LIVE_TELEGRAM") == "1":
        return
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHANNEL_ID", raising=False)
    monkeypatch.delenv("OWNER_ID", raising=False)
