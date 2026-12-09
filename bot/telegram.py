"""Telegram Bot API sender for F1 updates (Rich Messages, HTML fallback, Documents)."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from typing import Any

from dotenv import load_dotenv
import requests

TELEGRAM_API_BASE = "https://api.telegram.org"
SEND_TIMEOUT_SECONDS = 20
DOCUMENT_TIMEOUT_SECONDS = 30

logger = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    """Base error for Telegram API failures (never includes the bot token)."""


@dataclass(frozen=True)
class SendResult:
    """Outcome of a single Telegram send call."""

    ok: bool
    message_id: int | None = None
    error: str | None = None
    delivery_uncertain: bool = False
    used_rich: bool = False
    fallback_reason: str | None = None


def _load_credentials() -> tuple[str, str]:
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    if not token:
        raise TelegramError("TELEGRAM_BOT_TOKEN is not set in environment or .env.")
    if not channel_id:
        raise TelegramError("TELEGRAM_CHANNEL_ID is not set in environment or .env.")
    return token, channel_id


def _parse_telegram_response(response: requests.Response, *, used_rich: bool = False) -> SendResult:
    try:
        data = response.json()
    except ValueError:
        return SendResult(
            ok=False,
            error=f"Telegram returned HTTP {response.status_code} with non-JSON body.",
            used_rich=used_rich,
        )

    if not response.ok or not data.get("ok"):
        description = data.get("description") or f"HTTP {response.status_code} error"
        return SendResult(ok=False, error=str(description), used_rich=used_rich)

    message_id = (data.get("result") or {}).get("message_id")
    return SendResult(ok=True, message_id=message_id, used_rich=used_rich)


def send_message(
    html: str,
    *,
    reply_to_message_id: int | None = None,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send a single HTML message (no link buttons, link previews disabled).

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
    if reply_to_message_id is not None:
        payload["reply_parameters"] = {"message_id": reply_to_message_id}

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
        safe_msg = str(exc).replace(token, "[REDACTED]")
        return SendResult(ok=False, error=f"Network error contacting Telegram: {safe_msg}")

    return _parse_telegram_response(response, used_rich=False)


def send_rich_message(
    rich_html: str,
    fallback_html: str,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send a native Telegram Rich Message (HTML), falling back to <pre> HTML on API error.

    Does NOT retry or fall back on timeout because Telegram may have already posted it.
    """
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendRichMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "rich_message": {"html": rich_html},
    }

    client = session or requests
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendRichMessage timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        safe_msg = str(exc).replace(token, "[REDACTED]")
        reason = f"Network error on sendRichMessage: {safe_msg}"
        logger.warning("Rich message failed (%s); falling back to <pre> HTML.", reason)
        fb = send_message(fallback_html, timeout=timeout, session=session)
        return SendResult(
            ok=fb.ok,
            message_id=fb.message_id,
            error=fb.error,
            delivery_uncertain=fb.delivery_uncertain,
            used_rich=False,
            fallback_reason=reason,
        )

    rich_result = _parse_telegram_response(response, used_rich=True)
    if rich_result.ok:
        return rich_result

    reason = rich_result.error or "Unknown sendRichMessage error"
    logger.warning("sendRichMessage returned error (%s); falling back to <pre> HTML.", reason)
    fb = send_message(fallback_html, timeout=timeout, session=session)
    return SendResult(
        ok=fb.ok,
        message_id=fb.message_id,
        error=fb.error,
        delivery_uncertain=fb.delivery_uncertain,
        used_rich=False,
        fallback_reason=reason,
    )


def send_document(
    pdf_bytes: bytes,
    filename: str,
    caption: str,
    *,
    timeout: int = DOCUMENT_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Upload and send a PDF document to the Telegram channel with an HTML caption.

    Does NOT retry on timeout because Telegram may have already delivered the document.
    """
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendDocument"

    data = {
        "chat_id": channel_id,
        "caption": caption,
        "parse_mode": "HTML",
    }
    files = {
        "document": (filename, pdf_bytes, "application/pdf"),
    }

    client = session or requests
    try:
        response = client.post(url, data=data, files=files, timeout=timeout)
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendDocument timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        safe_msg = str(exc).replace(token, "[REDACTED]")
        return SendResult(ok=False, error=f"Network error contacting Telegram: {safe_msg}")

    return _parse_telegram_response(response, used_rich=False)
