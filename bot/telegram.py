"""Telegram Bot API sender for F1 updates (Rich Messages, HTML fallback, Documents, Pin/Edit)."""

from __future__ import annotations

import contextlib
import logging
import os
from dataclasses import dataclass
from typing import Any

import requests
from dotenv import load_dotenv

TELEGRAM_API_BASE = "https://api.telegram.org"
SEND_TIMEOUT_SECONDS = 10
DOCUMENT_TIMEOUT_SECONDS = 30

_TELEGRAM_SESSION = requests.Session()
_send_seq: int = 0


def _bump_send_seq() -> None:
    """Increment process-local send counter whenever a new channel message is sent."""
    global _send_seq
    _send_seq += 1


logger = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    """Base error for Telegram API failures (never includes the bot token)."""


@dataclass(frozen=True)
class SendResult:
    """Outcome of a single Telegram send/edit/pin call."""

    ok: bool
    message_id: int | None = None
    message_ids: tuple[int, ...] = ()
    error: str | None = None
    delivery_uncertain: bool = False
    used_rich: bool = False
    fallback_reason: str | None = None
    retry_after: int | None = None
    # True when Telegram certainly did NOT post (429 / never connected): safe to retry.
    retryable: bool = False
    poll_options: tuple[dict[str, Any], ...] = ()


def _load_credentials() -> tuple[str, str]:
    load_dotenv()
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    channel_id = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    if not token:
        raise TelegramError("TELEGRAM_BOT_TOKEN is not set in environment or .env.")
    if not channel_id:
        raise TelegramError("TELEGRAM_CHANNEL_ID is not set in environment or .env.")
    return token, channel_id


_NEVER_CONNECTED = (
    "NewConnectionError",
    "NameResolutionError",
    "Failed to resolve",
    "getaddrinfo failed",
    "Connection refused",
    "ConnectTimeout",
)


def _network_error(exc: Exception, token: str, what: str) -> SendResult:
    """A transport error: 'retry' if the connection never opened, otherwise delivery is unknown."""
    safe_msg = str(exc).replace(token, "[REDACTED]") if token else str(exc)
    never = isinstance(exc, requests.ConnectTimeout) or any(m in safe_msg for m in _NEVER_CONNECTED)
    if never:
        return SendResult(
            ok=False, error=f"Could not connect to Telegram ({what}).", retryable=True
        )
    return SendResult(
        ok=False,
        error=f"Network error on {what}: {safe_msg} — delivery uncertain.",
        delivery_uncertain=True,
    )


def _reply_parameters(message_id: int) -> dict[str, Any]:
    """Reply target that still delivers the post if the original message was deleted."""
    return {"message_id": message_id, "allow_sending_without_reply": True}


def _is_not_modified(error: str | None) -> bool:
    """Telegram rejects edits whose content is identical; the message is already up to date."""
    return "message is not modified" in str(error or "").lower()


def _parse_telegram_response(response: requests.Response, *, used_rich: bool = False) -> SendResult:
    server_error = int(getattr(response, "status_code", 200) or 200) >= 500
    try:
        data = response.json()
    except ValueError:
        # A 5xx (or an unreadable 200) never proves that nothing was posted.
        return SendResult(
            ok=False,
            error=f"Telegram returned HTTP {response.status_code} with non-JSON body.",
            used_rich=used_rich,
            delivery_uncertain=server_error or response.ok,
        )

    if not response.ok or not data.get("ok"):
        description = data.get("description") or f"HTTP {response.status_code} error"
        params = data.get("parameters") or {}
        retry_after = (
            int(params["retry_after"]) if str(params.get("retry_after", "")).isdigit() else None
        )
        return SendResult(
            ok=False,
            error=str(description),
            used_rich=used_rich,
            retry_after=retry_after,
            retryable=retry_after is not None or response.status_code == 429,
            delivery_uncertain=server_error,
        )

    result_obj = data.get("result")
    if isinstance(result_obj, list):
        ids = tuple(
            int(item["message_id"])
            for item in result_obj
            if isinstance(item, dict) and "message_id" in item
        )
        if ids:
            _bump_send_seq()
        return SendResult(
            ok=True, message_id=ids[0] if ids else None, message_ids=ids, used_rich=used_rich
        )
    message_id = result_obj.get("message_id") if isinstance(result_obj, dict) else None
    ids = (int(message_id),) if message_id is not None else ()
    if ids:
        _bump_send_seq()
    return SendResult(ok=True, message_id=message_id, message_ids=ids, used_rich=used_rich)


def send_message(
    html: str,
    *,
    reply_to_message_id: int | None = None,
    disable_notification: bool = False,
    enable_link_preview: bool = False,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send a single HTML message (no link buttons; link previews disabled unless enabled)."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "text": html,
        "parse_mode": "HTML",
        "disable_notification": bool(disable_notification),
        "link_preview_options": {"is_disabled": not bool(enable_link_preview)},
    }
    if reply_to_message_id is not None:
        payload["reply_parameters"] = _reply_parameters(reply_to_message_id)

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"Request timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error contacting Telegram")

    return _parse_telegram_response(response, used_rich=False)


def send_rich_message(
    rich_html: str,
    fallback_html: str,
    *,
    reply_to_message_id: int | None = None,
    disable_notification: bool = False,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send a native Telegram Rich Message (HTML), falling back to <pre> HTML on API error."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendRichMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "rich_message": {"html": rich_html},
        "disable_notification": bool(disable_notification),
    }
    if reply_to_message_id is not None:
        payload["reply_parameters"] = _reply_parameters(reply_to_message_id)

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendRichMessage timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        # Never fall back here: the rich message may already be in the channel (or nothing
        # works at all). The delivery guard retries or checks it.
        return _network_error(exc, token, "sendRichMessage")

    rich_result = _parse_telegram_response(response, used_rich=True)
    if rich_result.ok:
        return rich_result
    if rich_result.retryable or rich_result.delivery_uncertain:
        # 429 / 5xx: a plain copy now could double the post.
        return rich_result

    reason = rich_result.error or "Unknown sendRichMessage error"
    logger.warning("sendRichMessage returned error (%s); falling back to <pre> HTML.", reason)
    fb = send_message(
        fallback_html,
        reply_to_message_id=reply_to_message_id,
        disable_notification=disable_notification,
        timeout=timeout,
        session=session,
    )
    return SendResult(
        ok=fb.ok,
        message_id=fb.message_id,
        error=fb.error,
        delivery_uncertain=fb.delivery_uncertain,
        used_rich=False,
        fallback_reason=reason,
    )


def edit_rich_message(
    message_id: int,
    rich_html: str,
    fallback_html: str,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Edit a Telegram message in place via editMessageText (rich_message, HTML fallback)."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/editMessageText"
    client = session or _TELEGRAM_SESSION

    # Try editing with rich_message first
    rich_payload: dict[str, Any] = {
        "chat_id": channel_id,
        "message_id": message_id,
        "rich_message": {"html": rich_html},
    }
    import time as _time

    for attempt in range(2):
        try:
            resp = client.post(url, json=rich_payload, timeout=timeout)
        except requests.ConnectTimeout as exc:
            return _network_error(exc, token, "connect")
        except requests.Timeout:
            return SendResult(
                ok=False,
                error=f"editMessageText timed out after {timeout}s — delivery uncertain.",
                delivery_uncertain=True,
            )
        except requests.RequestException as exc:
            return _network_error(exc, token, "Network error editing message")

        rich_res = _parse_telegram_response(resp, used_rich=True)
        if rich_res.ok or _is_not_modified(rich_res.error):
            # Identical content is already displayed: never downgrade it to the <pre> fallback.
            return SendResult(ok=True, message_id=message_id, used_rich=True)
        if rich_res.delivery_uncertain:
            # A 5xx may have applied the rich edit: the guard repeats it instead of downgrading.
            return rich_res
        if rich_res.retry_after is None or attempt == 1:
            if rich_res.retry_after is not None:
                return rich_res
            break
        logger.warning(
            "Telegram 429 on rich editMessageText; sleeping %ss (retry_after).",
            rich_res.retry_after,
        )
        _time.sleep(rich_res.retry_after)

    # Fallback: try editing with legacy HTML text
    fb_payload: dict[str, Any] = {
        "chat_id": channel_id,
        "message_id": message_id,
        "text": fallback_html,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    try:
        fb_resp = client.post(url, json=fb_payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"editMessageText fallback timed out after {timeout}s — delivery uncertain.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error editing message fallback")

    fb_res = _parse_telegram_response(fb_resp, used_rich=False)
    if fb_res.ok or _is_not_modified(fb_res.error):
        return SendResult(
            ok=True,
            message_id=message_id,
            used_rich=False,
            fallback_reason=rich_res.error,
        )
    return SendResult(ok=False, error=fb_res.error or rich_res.error)


def pin_chat_message(
    message_id: int,
    *,
    disable_notification: bool = True,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Pin a message in the Telegram channel (silently by default)."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/pinChatMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "message_id": message_id,
        "disable_notification": bool(disable_notification),
    }

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"pinChatMessage timed out after {timeout}s — delivery uncertain.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error pinning message")

    return _parse_telegram_response(response, used_rich=False)


def unpin_chat_message(
    message_id: int,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Unpin a specific message in the Telegram channel."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/unpinChatMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "message_id": message_id,
    }

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"unpinChatMessage timed out after {timeout}s — delivery uncertain.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error unpinning message")

    return _parse_telegram_response(response, used_rich=False)


def send_document(
    pdf_bytes: bytes,
    filename: str,
    caption: str,
    *,
    reply_to_message_id: int | None = None,
    disable_notification: bool = False,
    timeout: int = DOCUMENT_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Upload and send a PDF document to the Telegram channel with an HTML caption."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendDocument"

    data: dict[str, Any] = {
        "chat_id": channel_id,
        "caption": caption,
        "parse_mode": "HTML",
        "disable_notification": "true" if disable_notification else "false",
    }
    if reply_to_message_id is not None:
        import json as _json

        data["reply_parameters"] = _json.dumps(_reply_parameters(reply_to_message_id))
    files = {
        "document": (filename, pdf_bytes, "application/pdf"),
    }

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, data=data, files=files, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendDocument timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error contacting Telegram")

    return _parse_telegram_response(response, used_rich=False)


def edit_message_text(
    message_id: int,
    html: str,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Edit a plain HTML message in place via editMessageText (handles 429 retry_after)."""
    import time as _time

    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/editMessageText"
    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "message_id": message_id,
        "text": html,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    client = session or _TELEGRAM_SESSION
    for attempt in range(2):
        try:
            resp = client.post(url, json=payload, timeout=timeout)
        except requests.ConnectTimeout as exc:
            return _network_error(exc, token, "connect")
        except requests.Timeout:
            return SendResult(
                ok=False,
                error=f"editMessageText timed out after {timeout}s — delivery uncertain.",
                delivery_uncertain=True,
            )
        except requests.RequestException as exc:
            return _network_error(exc, token, "Network error editing message")

        res = _parse_telegram_response(resp, used_rich=False)
        if not res.ok and _is_not_modified(res.error):
            return SendResult(ok=True, message_id=message_id, used_rich=False)
        if res.ok or res.retry_after is None or attempt == 1:
            return res
        logger.warning(
            "Telegram 429 on editMessageText; sleeping %ss (retry_after).", res.retry_after
        )
        _time.sleep(res.retry_after)

    return SendResult(ok=False, error="editMessageText failed after 429 retry.")


def send_media_group(
    documents: list[tuple[bytes, str, str]],
    *,
    reply_to_message_id: int | None = None,
    disable_notification: bool = False,
    timeout: int = DOCUMENT_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send 2..10 PDF documents as a single Telegram media group (sendMediaGroup).

    Each item in documents is (pdf_bytes, filename, caption).
    If only 1 document is passed, delegates to send_document.
    """
    if not documents:
        return SendResult(ok=False, error="No documents provided to send_media_group.")
    if len(documents) == 1:
        pdf_b, fname, cap = documents[0]
        return send_document(
            pdf_b,
            fname,
            cap,
            reply_to_message_id=reply_to_message_id,
            disable_notification=disable_notification,
            timeout=timeout,
            session=session,
        )

    import json as _json

    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMediaGroup"

    media_list: list[dict[str, Any]] = []
    files: dict[str, tuple[str, bytes, str]] = {}
    for idx, (pdf_b, fname, cap) in enumerate(documents[:10]):
        attach_key = f"file{idx}"
        entry: dict[str, Any] = {
            "type": "document",
            "media": f"attach://{attach_key}",
        }
        if cap:
            entry["caption"] = cap[:1023]
            entry["parse_mode"] = "HTML"
        media_list.append(entry)
        files[attach_key] = (fname, pdf_b, "application/pdf")

    data: dict[str, Any] = {
        "chat_id": channel_id,
        "media": _json.dumps(media_list),
        "disable_notification": "true" if disable_notification else "false",
    }
    if reply_to_message_id is not None:
        data["reply_parameters"] = _json.dumps(_reply_parameters(reply_to_message_id))

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, data=data, files=files, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendMediaGroup timed out after {timeout}s — delivery uncertain (not retried).",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error contacting Telegram")

    return _parse_telegram_response(response, used_rich=False)


def send_sticker(
    sticker_file_id: str,
    *,
    disable_notification: bool = False,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send an animated sticker by file_id to the Telegram channel."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendSticker"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "sticker": sticker_file_id,
        "disable_notification": bool(disable_notification),
    }

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendSticker timed out after {timeout}s — delivery uncertain.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error sending sticker")

    return _parse_telegram_response(response, used_rich=False)


def delete_message(
    message_id: int,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Delete a message from the Telegram channel."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/deleteMessage"

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "message_id": message_id,
    }

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"deleteMessage timed out after {timeout}s.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error deleting message")

    return _parse_telegram_response(response, used_rich=False)


def send_photo(
    photo_bytes: bytes,
    filename: str,
    caption: str = "",
    *,
    reply_to_message_id: int | None = None,
    disable_notification: bool = True,
    timeout: int = DOCUMENT_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Upload and send a PNG photo (e.g. chart or track map) to the Telegram channel."""
    import json as _json

    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendPhoto"

    data: dict[str, Any] = {
        "chat_id": channel_id,
        "disable_notification": "true" if disable_notification else "false",
    }
    if caption:
        data["caption"] = caption[:1023]
        data["parse_mode"] = "HTML"
    if reply_to_message_id is not None:
        data["reply_parameters"] = _json.dumps(_reply_parameters(reply_to_message_id))

    files = {"photo": (filename, photo_bytes, "image/png")}
    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, data=data, files=files, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendPhoto timed out after {timeout}s — delivery uncertain.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error sending photo")

    return _parse_telegram_response(response, used_rich=False)


MAX_POLL_OPTIONS = 12


def send_poll(
    question: str,
    options: list[str],
    *,
    disable_notification: bool = True,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Send a Telegram poll (max 12 options per current Bot API)."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendPoll"

    clean_opts = [{"text": str(o)[:100]} for o in options[:MAX_POLL_OPTIONS] if str(o).strip()]
    if len(clean_opts) < 2:
        return SendResult(ok=False, error="sendPoll requires at least 2 options.")

    payload: dict[str, Any] = {
        "chat_id": channel_id,
        "question": question[:300],
        "options": clean_opts,
        "is_anonymous": True,
        "disable_notification": bool(disable_notification),
    }
    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False,
            error=f"sendPoll timed out after {timeout}s — delivery uncertain.",
            delivery_uncertain=True,
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error sending poll")

    return _parse_telegram_response(response, used_rich=False)


def stop_poll(
    message_id: int,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Close an active poll and return SendResult with poll_options populated."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/stopPoll"
    payload = {"chat_id": channel_id, "message_id": message_id}

    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(
            ok=False, error="stopPoll timed out — delivery uncertain.", delivery_uncertain=True
        )
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error stopping poll")

    try:
        data = response.json()
    except ValueError:
        return SendResult(ok=False, error=f"HTTP {response.status_code} non-JSON from stopPoll")

    if not response.ok or not data.get("ok"):
        return SendResult(
            ok=False, error=str(data.get("description") or f"HTTP {response.status_code}")
        )

    poll_obj = data.get("result") or {}
    opts = poll_obj.get("options") if isinstance(poll_obj, dict) else []
    return SendResult(ok=True, message_id=message_id, poll_options=tuple(opts or []))


def set_chat_description(
    description: str,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> SendResult:
    """Set the Telegram channel description (max 255 characters)."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/setChatDescription"
    payload = {
        "chat_id": channel_id,
        "description": description[:255],
    }
    client = session or _TELEGRAM_SESSION
    try:
        response = client.post(url, json=payload, timeout=timeout)
    except requests.ConnectTimeout as exc:
        return _network_error(exc, token, "connect")
    except requests.Timeout:
        return SendResult(ok=False, error="setChatDescription timed out.", delivery_uncertain=True)
    except requests.RequestException as exc:
        return _network_error(exc, token, "Network error setting description")

    return _parse_telegram_response(response, used_rich=False)


def get_chat_description(
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> str | None:
    """Fetch the current channel description via getChat (used to restore after replay)."""
    token, channel_id = _load_credentials()
    url = f"{TELEGRAM_API_BASE}/bot{token}/getChat"
    client = session or _TELEGRAM_SESSION
    try:
        response = client.get(url, params={"chat_id": channel_id}, timeout=timeout)
        if not response.ok:
            return None
        data = response.json()
        if not data.get("ok"):
            return None
        return str((data.get("result") or {}).get("description") or "")
    except (requests.RequestException, ValueError):
        return None


def stickers_enabled() -> bool:
    """Return True if ENABLE_STICKERS=true in environment or .env."""
    load_dotenv()
    return os.getenv("ENABLE_STICKERS", "").strip().lower() in {"1", "true", "yes", "on"}


def pin_and_try_delete_service_message(
    message_id: int,
    *,
    disable_notification: bool = True,
    pin_fn: Any = None,
    delete_fn: Any = None,
) -> tuple[SendResult, bool]:
    """Pin message_id silently and delete Telegram's 'pinned a message' service msg (id+1)
    ONLY if this process has sent no other messages since the pin started.
    """
    p_fn = pin_fn or pin_chat_message
    d_fn = delete_fn or delete_message
    seq_before = _send_seq
    pin_res = p_fn(message_id, disable_notification=disable_notification)
    service_deleted = False
    if pin_res.ok and _send_seq == seq_before:
        del_res = d_fn(message_id + 1)
        service_deleted = bool(del_res.ok)
    return pin_res, service_deleted


def probe_channel_message(
    message_id: int,
    *,
    timeout: int = SEND_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> tuple[str, str]:
    """Look at one channel message without posting anything in the channel.

    Forwards it silently to the owner's private chat (OWNER_ID) and deletes the copy at once.
    Returns ("found", text) | ("absent", "") | ("down", "") | ("unclear", "").
    """
    token, channel_id = _load_credentials()
    owner = os.getenv("OWNER_ID", "").strip()
    if not owner:
        return "unclear", ""
    client = session or _TELEGRAM_SESSION
    base = f"{TELEGRAM_API_BASE}/bot{token}"
    try:
        resp = client.post(
            f"{base}/forwardMessage",
            json={
                "chat_id": owner,
                "from_chat_id": channel_id,
                "message_id": int(message_id),
                "disable_notification": True,
            },
            timeout=timeout,
        )
        data = resp.json()
    except (requests.RequestException, ValueError):
        return "down", ""
    if data.get("ok"):
        msg = data.get("result") or {}
        copy_id = msg.get("message_id")
        if copy_id is not None:
            with contextlib.suppress(requests.RequestException):
                client.post(
                    f"{base}/deleteMessage",
                    json={"chat_id": owner, "message_id": copy_id},
                    timeout=timeout,
                )
        import json as _json

        body = (
            msg.get("text")
            or msg.get("caption")
            or _json.dumps(msg.get("rich_message") or msg.get("poll") or {}, ensure_ascii=False)
        )
        return "found", str(body)
    desc = str(data.get("description") or "").lower()
    if "message to forward not found" in desc or "message_id_invalid" in desc:
        return "absent", ""
    if resp.status_code == 429 or resp.status_code >= 500:
        return "down", ""
    if "can't be forwarded" in desc:
        return "found", ""
    return "unclear", ""
