"""Telegram Bot API sender for F1 updates."""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Any, Sequence

from dotenv import load_dotenv
import requests

from bot.formatter import InlineButton

TELEGRAM_API_BASE = "https://api.telegram.org"
SEND_TIMEOUT_SECONDS = 20


class TelegramError(RuntimeError):
    """Base error for Telegram API failures (never includes the bot token)."""


class TelegramDeliveryUncertainError(TelegramError):
    """Raised on timeout when Telegram may have already posted the message."""


@dataclass(frozen=True)
class SendResult:
    """Outcome of a single Telegram sendMessage call."""

    ok: bool
    message_id: int | None = None
    error: str | None = None
    delivery_uncertain: bool = False


def _load_credentials() -> tuple[str, str]:
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    if not token:
        raise TelegramError("TELEGRAM_BOT_TOKEN is not set in environment or .env.")
    if not channel_id:
        raise TelegramError("TELEGRAM_CHANNEL_ID is not set in environment or .env.")
    return token, channel_id


def _build_inline_keyboard(buttons: Sequence[InlineButton | dict[str, str]]) -> dict[str, Any]:
    row: list[dict[str, str]] = []
    for btn in buttons:
        if isinstance(btn, InlineButton):
            row.append(btn.to_dict())
        else:
            row.append({"text": str(btn["text"]), "url": str(btn["url"])})
    return {"inline_keyboard": [row]} if row else {}


def send_message(
    html: str,
    buttons: Sequence[InlineButton | dict[str, str]] | None = None,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send a single HTML message with inline URL buttons to the Telegram channel.

    Does NOT retry on timeout because Telegram may have already delivered the post.
    """
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "text": html,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    if buttons:
        reply_markup = _build_inline_keyboard(buttons)
        if reply_markup:
            payload["reply_markup"] = reply_markup

    client = session or requests
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"Request timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        # Sanitize exception message so the bot token can never leak via URL.
        safe_msg = str(exc).replace(token, "[REDACTED]")
        return SendResult(ok=False, error=f"Network error contacting Telegram: {safe_msg}")

    try:
        data = response.json()
    except ValueError:
        return SendResult(
            ok=False,
            error=f"Telegram returned HTTP {response.status_code} with non-JSON body.",
        )

    if not response.ok or not data.get("ok"):
        description = data.get("description") or f"HTTP {response.status_code} error"
        return SendResult(ok=False, error=str(description))

    message_id = (data.get("result") or {}).get("message_id")
    return SendResult(ok=True, message_id=message_id)
