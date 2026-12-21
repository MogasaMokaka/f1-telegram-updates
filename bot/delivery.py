"""Never lose or double a channel post when Telegram fails.

Every Telegram answer is one of four kinds:
- ok:      posted / edited.
- retry:   certainly NOT posted (429, or the connection never opened): wait and try again.
- unknown: a 5xx, a timeout or a lost answer: it MAY be in the channel. Never sent again blindly.
- refused: Telegram said no (bad request, no rights): not retried.

An unknown post is saved in ``state.pending_posts`` as "checking" with its full text. The next
run looks for it: channel message numbers have no gaps, so it can only be one of the numbers after
the newest one we knew when it was sent. Each such number is looked at by forwarding it to the
owner's private chat (the copy is deleted at once) and comparing the first line.
Found = recorded. Certainly not there = sent again with ⏪. Still unclear = "unclear", never sent
again, and one silent channel alert. Posts older than 30 minutes are not sent again: they are
listed in one silent alert.

Outages: one silent "🛠 Telegram not answering" after 5 minutes of failures, one "✅ back" alert
when Telegram answers again.
"""

from __future__ import annotations

import contextlib
import hashlib
import html as _html
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from bot.state import BotState
from bot.telegram import SendResult

logger = logging.getLogger(__name__)

OK, RETRY, UNKNOWN, REFUSED = "ok", "retry", "unknown", "refused"

BACKOFF_S = (2.0, 5.0, 10.0)  # waits after the 1st, 2nd and 3rd "retry" answer in a row
RETRY_BUDGET_S = 45.0  # most waiting per run; after that the post waits for the next run
EDIT_REPEATS = 2  # an unclear edit is simply repeated (editing twice changes nothing)
OUTAGE_ALERT_AFTER_S = 300
OUTAGE_NEW_AFTER_S = 900  # a failure this long after the last one is a new outage
CHECK_AFTER_S = 60  # an unclear post is looked for after this (next run in practice)
TOO_OLD_S = 1800  # older posts are not sent again, only listed
PROBE_MAX = 15  # numbers looked at per unclear post
PROBE_STOP_EMPTY = 3  # this many empty numbers in a row after the newest one = end of channel
KEEP_RESOLVED_S = 3 * 86400

POST_KINDS = {"rich", "plain", "document", "media_group", "photo", "sticker", "poll"}
EDIT_KINDS = {"edit_rich", "edit_plain", "pin", "unpin", "delete"}


def classify(res: SendResult) -> str:
    if res.ok:
        return OK
    if res.retryable or res.retry_after is not None:
        return RETRY
    if res.delivery_uncertain:
        return UNKNOWN
    return REFUSED


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _eat_hhmm(dt: datetime) -> str:
    return (dt.astimezone(UTC) + timedelta(hours=3)).strftime("%H:%M")


def first_line_key(text: str) -> str:
    """Normalized first line of a post (tags, entities, emoji and ⏪ removed), for matching."""
    s = re.sub(r"(?i)<br\s*/?>|</(p|h[1-6]|tr|div|li)>", "\n", text or "")
    s = _html.unescape(re.sub(r"<[^>]+>", "", s))
    for line in s.splitlines():
        norm = " ".join(re.findall(r"\w+", line.lower()))
        if len(norm) >= 4:
            return norm[:48]
    return ""


def _found_matches(entry: dict[str, Any], body: str) -> bool:
    keys = [k for k in entry.get("match_keys") or [] if k]
    if not keys:
        return False
    hay = " ".join(re.findall(r"\w+", _html.unescape(re.sub(r"<[^>]+>", "", body or "")).lower()))
    return any(k in hay for k in keys)


def mark_late(text: str) -> str:
    """Put ⏪ at the start of a post's first line (rich or plain HTML)."""
    if not text or text.lstrip().startswith("⏪"):
        return text
    m = re.match(r"\s*(<h[1-6][^>]*>|<p[^>]*>|<b>)", text)
    if m:
        return text[: m.end()] + "⏪ " + text[m.end() :]
    return "⏪ " + text


class DeliveryGuard:
    """Wraps the run's Telegram senders. One guard per run."""

    def __init__(
        self,
        state: BotState,
        now_utc: datetime,
        *,
        alert_fn: Callable[..., SendResult] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        budget_s: float = RETRY_BUDGET_S,
        enabled: bool = True,
        skip_posts: bool = False,
    ) -> None:
        self.state = state
        self.now_utc = now_utc
        self.alert_fn = alert_fn
        self.sleep = sleep
        self.clock = clock
        self.budget_s = budget_s
        self.waited_s = 0.0
        self.enabled = enabled
        # First run after /resume: everything is recorded as seen, nothing reaches Telegram.
        self.skip_posts = skip_posts
        self.skipped = 0
        self.changed = False

    # ---- outage memory -------------------------------------------------------------------
    def _now(self) -> datetime:
        return self.now_utc + timedelta(seconds=self.waited_s)

    def _failed(self, error: str | None) -> None:
        now = self._now()
        out = self.state.telegram_outage
        last = _parse(out.get("last"))
        if not out.get("since") or (last and (now - last).total_seconds() > OUTAGE_NEW_AFTER_S):
            if out.get("since") and out.get("alerted"):
                self._recovered(silent_end=last)
            out.clear()
            out["since"] = _iso(now)
        out["last"] = _iso(now)
        out["error"] = str(error or "")[:200]
        self.changed = True
        since = _parse(out.get("since")) or now
        if (
            not out.get("alerted")
            and (now - since).total_seconds() >= OUTAGE_ALERT_AFTER_S
            and self.alert_fn is not None
        ):
            text = (
                "🛠 <b>Bot status:</b> Telegram not answering since "
                f"{_eat_hhmm(since)} EAT. Posts wait and are checked; nothing is doubled."
            )
            res = self._raw_alert(text)
            if res is not None and res.ok:
                out["alerted"] = True

    def _ok(self) -> None:
        if self.state.telegram_outage:
            self._recovered()

    def _recovered(self, silent_end: datetime | None = None) -> None:
        out = dict(self.state.telegram_outage)
        self.state.telegram_outage.clear()
        self.changed = True
        since = _parse(out.get("since"))
        end = silent_end or _parse(out.get("last")) or self._now()
        long = bool(since and (end - since).total_seconds() >= OUTAGE_ALERT_AFTER_S)
        # "✅ back" also when the "not answering" alert itself never got through.
        if (out.get("alerted") or long) and self.alert_fn is not None:
            span = f" ({_eat_hhmm(since)}–{_eat_hhmm(end)} EAT)" if since else ""
            self._raw_alert(f"✅ <b>Bot status:</b> Telegram is answering again{span}.")

    def _raw_alert(self, text: str) -> SendResult | None:
        if self.alert_fn is None:
            return None
        try:
            return self.alert_fn(text, disable_notification=True)
        except Exception as exc:  # an alert must never break a run
            logger.warning("Delivery alert failed: %s", exc)
            return None

    # ---- the wrapper ---------------------------------------------------------------------
    def wrap(self, kind: str, fn: Callable[..., SendResult]) -> Callable[..., SendResult]:
        if not self.enabled and not self.skip_posts:
            return fn

        def guarded(*args: Any, **kwargs: Any) -> SendResult:
            return self.call(kind, fn, *args, **kwargs)

        guarded.__wrapped__ = fn  # type: ignore[attr-defined]
        return guarded

    def call(
        self, kind: str, fn: Callable[..., SendResult], *args: Any, **kwargs: Any
    ) -> SendResult:
        if self.skip_posts:
            self.skipped += 1
            return SendResult(ok=True, message_id=None)
        retries = 0
        repeats = 0
        while True:
            res = fn(*args, **kwargs)
            k = classify(res)
            if k == OK:
                self._ok()
                return res
            if k == REFUSED:
                return res
            self._failed(res.error)
            if k == RETRY:
                wait = float(res.retry_after or BACKOFF_S[min(retries, len(BACKOFF_S) - 1)])
                if self.waited_s + wait > self.budget_s:
                    # Certainly not posted: the caller leaves it for the next run.
                    return SendResult(
                        ok=False, error=res.error, retry_after=res.retry_after, retryable=True
                    )
                logger.warning("Telegram asked to wait %.0fs (%s); retrying.", wait, kind)
                self.sleep(wait)
                self.waited_s += wait
                retries += 1
                continue
            # UNKNOWN
            if kind in EDIT_KINDS and repeats < EDIT_REPEATS:
                repeats += 1
                wait = BACKOFF_S[min(repeats - 1, len(BACKOFF_S) - 1)]
                if self.waited_s + wait <= self.budget_s:
                    self.sleep(wait)
                    self.waited_s += wait
                    continue
            if kind in POST_KINDS:
                self._remember(kind, args, kwargs, res)
            return res

    def _remember(
        self, kind: str, args: tuple[Any, ...], kwargs: dict[str, Any], res: SendResult
    ) -> None:
        """Save an unclear post with everything needed to find it or send it again."""
        entry: dict[str, Any] = {
            "kind": kind,
            "status": "checking",
            "at": _iso(self._now()),
            "after_id": max(self.state.sent_message_ids or [0]),
            "silent": bool(kwargs.get("disable_notification", False)),
            "reply_to": kwargs.get("reply_to_message_id"),
            "error": str(res.error or "")[:200],
        }
        if kind == "rich":
            entry["rich"] = str(args[0] if args else kwargs.get("rich_html", ""))
            entry["text"] = str(args[1] if len(args) > 1 else kwargs.get("fallback_html", ""))
            entry["match_keys"] = [first_line_key(entry["rich"]), first_line_key(entry["text"])]
        elif kind == "plain":
            entry["text"] = str(args[0] if args else kwargs.get("html", ""))
            entry["match_keys"] = [first_line_key(entry["text"])]
        elif kind == "document":
            entry["filename"] = str(args[1] if len(args) > 1 else kwargs.get("filename", ""))
            entry["captions"] = [str(args[2] if len(args) > 2 else kwargs.get("caption", ""))]
            entry["match_keys"] = [first_line_key(c) for c in entry["captions"]]
        elif kind == "media_group":
            docs = args[0] if args else kwargs.get("documents") or []
            entry["captions"] = [str(c) for (_b, _f, c) in docs]
            entry["filenames"] = [str(f) for (_b, f, _c) in docs]
            entry["match_keys"] = [first_line_key(c) for c in entry["captions"]]
        else:
            cap = kwargs.get("caption") or (args[1] if kind == "photo" and len(args) > 1 else "")
            q = kwargs.get("question") or (args[0] if kind == "poll" and args else "")
            entry["text"] = str(cap or q or "")
            entry["match_keys"] = [first_line_key(entry["text"])]
        raw = f"{entry['at']}|{kind}|{entry.get('text') or entry.get('captions')}"
        entry["id"] = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        self.state.pending_posts.append(entry)
        self.changed = True
        logger.warning(
            "Unclear Telegram answer for a %s post: saved as 'checking' (%s).", kind, entry["id"]
        )


ProbeFn = Callable[[int], tuple[str, str]]


def _search(entry: dict[str, Any], state: BotState, probe: ProbeFn) -> tuple[str, int | None]:
    """Look at the numbers after entry['after_id']. Returns (found|absent|unclear|down, id)."""
    low = int(entry.get("after_id") or 0)
    if low <= 0:
        return "unclear", None
    known = {int(x) for x in state.sent_message_ids or []}
    empty_run = 0
    looked = 0
    mid = low
    while looked < PROBE_MAX:
        mid += 1
        if mid in known:
            empty_run = 0
            continue
        looked += 1
        kind, body = probe(mid)
        if kind == "down":
            return "down", None
        if kind == "unclear":
            return "unclear", None
        if kind == "found":
            empty_run = 0
            if _found_matches(entry, body):
                return "found", mid
            continue
        empty_run += 1
        if empty_run >= PROBE_STOP_EMPTY:
            return "absent", None
    return "unclear", None


def resolve_pending(
    state: BotState,
    now_utc: datetime,
    *,
    probe: ProbeFn | None,
    guard: DeliveryGuard,
    send_rich_fn: Callable[..., SendResult],
    send_plain_fn: Callable[..., SendResult],
    send_doc_fn: Callable[..., SendResult] | None = None,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] | None = None,
    alert_fn: Callable[..., SendResult] | None = None,
) -> list[str]:
    """Find out what happened to every "checking" post. Returns log lines."""
    logs: list[str] = []
    unclear_now: list[str] = []
    too_old: list[str] = []
    still: list[dict[str, Any]] = []
    entries = list(state.pending_posts)
    state.pending_posts = []
    # Each number is looked at once per run. Found messages do not move; an empty number stays
    # empty only until this run posts something.
    found_cache: dict[int, tuple[str, str]] = {}
    empty_cache: set[int] = set()

    def cached_probe(mid: int) -> tuple[str, str]:
        if mid in found_cache:
            return found_cache[mid]
        if mid in empty_cache:
            return "absent", ""
        assert probe is not None
        got = probe(mid)
        if got[0] == "found":
            found_cache[mid] = got
        elif got[0] == "absent":
            empty_cache.add(mid)
        return got

    for e in entries:
        at = _parse(e.get("at")) or now_utc
        age = (now_utc - at).total_seconds()
        if e.get("status") != "checking":
            if age < KEEP_RESOLVED_S:
                still.append(e)
            continue
        if age < CHECK_AFTER_S:
            still.append(e)
            continue
        if probe is None:
            result, found_id = "unclear", None
        else:
            result, found_id = _search(e, state, cached_probe)
        if result == "down":
            still.append(e)
            logs.append(f"pending {e.get('id')}: Telegram not answering, checked again next run")
            continue
        if result == "found" and found_id is not None:
            e["status"] = "found"
            e["message_id"] = found_id
            if found_id not in state.sent_message_ids:
                state.sent_message_ids.append(found_id)
            logs.append(f"pending {e.get('id')}: found in the channel (message {found_id})")
        elif result == "absent":
            if age > TOO_OLD_S:
                e["status"] = "dropped"
                too_old.append(_label(e))
                logs.append(f"pending {e.get('id')}: not in the channel, too old to send again")
            else:
                res = _resend(
                    e, guard, send_rich_fn, send_plain_fn, send_doc_fn, download_pdf_fn, state
                )
                empty_cache.clear()
                if res is None:
                    e["status"] = "dropped"
                    too_old.append(_label(e) + " (file, not sent again)")
                elif res.ok:
                    e["status"] = "resent"
                    e["message_id"] = res.message_id
                    if res.message_id is not None:
                        state.sent_message_ids.append(int(res.message_id))
                    logs.append(f"pending {e.get('id')}: not in the channel, sent again with ⏪")
                elif res.delivery_uncertain:
                    # The guard saved the resend as a new "checking" entry.
                    e["status"] = "resent_unclear"
                else:
                    still.append(e)  # certainly not posted (429 / refused): try next run
                    continue
        else:
            e["status"] = "unclear"
            unclear_now.append(_label(e))
            logs.append(f"pending {e.get('id')}: unclear, never sent again")
        still.append(e)
    state.pending_posts = still + [p for p in state.pending_posts if p not in still]
    if (unclear_now or too_old) and alert_fn is not None:
        lines = ["🛠 <b>Bot status:</b> after a Telegram problem"]
        if unclear_now:
            lines.append("Could not confirm (not sent again, to avoid a double post):")
            lines += [f"• {x}" for x in unclear_now]
        if too_old:
            lines.append("Not sent again (too old):")
            lines += [f"• {x}" for x in too_old]
        with contextlib.suppress(Exception):
            alert_fn("\n".join(lines), disable_notification=True)
    if entries:
        guard.changed = True
    return logs


def _label(e: dict[str, Any]) -> str:
    txt = e.get("text") or e.get("rich") or " / ".join(e.get("captions") or [])
    plain = _html.unescape(re.sub(r"<[^>]+>", " ", str(txt)))
    first = next((ln.strip() for ln in plain.splitlines() if ln.strip()), e.get("kind", "post"))
    first = re.sub(r"\s+", " ", first)
    return _html.escape(first[:80])


def _resend(
    e: dict[str, Any],
    guard: DeliveryGuard,
    send_rich_fn: Callable[..., SendResult],
    send_plain_fn: Callable[..., SendResult],
    send_doc_fn: Callable[..., SendResult] | None,
    download_pdf_fn: Callable[[str], tuple[bytes, str]] | None,
    state: BotState,
) -> SendResult | None:
    """Send a post that is certainly not in the channel again, with ⏪. None = cannot."""
    common: dict[str, Any] = {"disable_notification": True}
    if e.get("reply_to"):
        common["reply_to_message_id"] = int(e["reply_to"])
    kind = e.get("kind")
    if kind == "rich":
        return guard.call(
            "rich",
            send_rich_fn,
            mark_late(e.get("rich", "")),
            mark_late(e.get("text", "")),
            **common,
        )
    if kind == "plain":
        return guard.call("plain", send_plain_fn, mark_late(e.get("text", "")), **common)
    if kind in {"document", "media_group"} and send_doc_fn and download_pdf_fn:
        caps = list(e.get("captions") or [])
        names = list(e.get("filenames") or [e.get("filename") or "document.pdf"])
        last: SendResult | None = None
        for i, cap in enumerate(caps):
            url = _fia_url_for_caption(state, cap)
            if not url:
                return None
            try:
                pdf, fname = download_pdf_fn(url)
            except Exception:
                return SendResult(ok=False, error="PDF download failed")
            name = names[i] if i < len(names) else fname
            last = guard.call("document", send_doc_fn, pdf, name, mark_late(cap), **common)
            if not last.ok:
                return last
        return last
    return None


def _fia_url_for_caption(state: BotState, caption: str) -> str | None:
    """The PDF url of the FIA record whose title is in this caption."""
    plain = _html.unescape(re.sub(r"<[^>]+>", "", caption or ""))
    for rec in state.fia_doc_records.values():
        title = str(rec.get("title") or "")
        if title and title in plain and rec.get("url"):
            return str(rec["url"])
    return None


def pending_summary(state: BotState) -> dict[str, int]:
    counts: dict[str, int] = {}
    for p in state.pending_posts:
        st = str(p.get("status"))
        if st in {"checking", "unclear"}:
            counts[st] = counts.get(st, 0) + 1
    return counts
