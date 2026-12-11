"""Tests for bot.telegram rich sending, automatic fallback, timeout handling, and documents."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from bot.telegram import send_document, send_message, send_rich_message


def _mock_response(status_code: int, payload: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.json.return_value = payload
    return resp


def test_send_rich_message_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "-100123")

    session = MagicMock()
    session.post.return_value = _mock_response(200, {"ok": True, "result": {"message_id": 101}})

    res = send_rich_message(
        "<h1>Hi</h1><table><tr><td>A</td></tr></table>", "<pre>A</pre>", session=session
    )
    assert res.ok is True
    assert res.used_rich is True
    assert res.message_id == 101
    assert session.post.call_count == 1
    called_url = session.post.call_args.args[0]
    assert called_url.endswith("/sendRichMessage")


def test_send_rich_message_falls_back_on_api_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "-100123")

    session = MagicMock()
    session.post.side_effect = [
        _mock_response(400, {"ok": False, "description": "Bad Request: unsupported rich_message"}),
        _mock_response(200, {"ok": True, "result": {"message_id": 202}}),
    ]

    res = send_rich_message("<h1>Hi</h1>", "<pre>Fallback</pre>", session=session)
    assert res.ok is True
    assert res.used_rich is False
    assert res.message_id == 202
    assert "unsupported rich_message" in (res.fallback_reason or "")
    assert session.post.call_count == 2
    assert session.post.call_args_list[0].args[0].endswith("/sendRichMessage")
    assert session.post.call_args_list[1].args[0].endswith("/sendMessage")
    # Ensure no inline buttons and link previews disabled on fallback
    fb_payload = session.post.call_args_list[1].kwargs["json"]
    assert "reply_markup" not in fb_payload
    assert fb_payload["link_preview_options"] == {"is_disabled": True}


def test_send_rich_message_does_not_retry_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "-100123")

    session = MagicMock()
    session.post.side_effect = requests.Timeout("timed out")

    res = send_rich_message("<h1>Hi</h1>", "<pre>Fallback</pre>", session=session)
    assert res.ok is False
    assert res.delivery_uncertain is True
    assert "delivery uncertain" in (res.error or "").lower()
    assert session.post.call_count == 1


def test_send_document_and_reply_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy-token")
    monkeypatch.setenv("TELEGRAM_CHANNEL_ID", "-100123")

    session = MagicMock()
    session.post.side_effect = [
        _mock_response(200, {"ok": True, "result": {"message_id": 301}}),
        _mock_response(200, {"ok": True, "result": {"message_id": 302}}),
    ]

    doc_res = send_document(b"%PDF-1.4", "doc.pdf", "📄 <b>Test</b>", session=session)
    assert doc_res.ok is True
    assert doc_res.message_id == 301
    assert session.post.call_args_list[0].args[0].endswith("/sendDocument")

    reply_res = send_message("Summary", reply_to_message_id=301, session=session)
    assert reply_res.ok is True
    assert reply_res.message_id == 302
    reply_payload = session.post.call_args_list[1].kwargs["json"]
    assert reply_payload["reply_parameters"] == {
        "message_id": 301,
        "allow_sending_without_reply": True,
    }
