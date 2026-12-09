"""Global pytest guards to prevent tests from loading .env Telegram secrets."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _block_real_telegram_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from reading real Telegram credentials from .env or host env."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHANNEL_ID", raising=False)
    monkeypatch.setattr("bot.telegram.load_dotenv", lambda *a, **kw: False)
