"""Telegram HTML & Rich Message post formatters for F1 updates."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from bot.f1_data import normalize_jolpica_schedule
from bot.names import normalize_driver_name

MAX_TELEGRAM_MESSAGE_LENGTH = 4095
MAX_PRE_LINE_WIDTH = 34
MAX_TEAM_NAME_LENGTH = 12
EAT_TZ = ZoneInfo("Africa/Dar_es_Salaam")
UTC_TZ = UTC

SESSION_LABELS: list[tuple[str, str]] = [
    ("fp1", "FP1"),
    ("fp2", "FP2"),
    ("fp3", "FP3"),
    ("sprintQualifying", "Sprint Q"),
    ("sprint", "Sprint"),
    ("qualifying", "Quali"),
    ("gp", "Race"),
]

SESSION_FULL_LABELS: dict[str, str] = {
    "fp1": "FP1",
    "fp2": "FP2",
    "fp3": "FP3",
    "sprintQualifying": "Sprint Qualifying",
    "sprint": "Sprint",
    "qualifying": "Qualifying",
    "gp": "Race",
}

TEAM_SHORT_NAMES: dict[str, str] = {
    "Alpine F1 Team": "Alpine",
    "Haas F1 Team": "Haas",
    "RB F1 Team": "Racing Bulls",
    "Racing Bulls": "Racing Bulls",
    "Cadillac F1 Team": "Cadillac",
    "Red Bull Racing": "Red Bull",
    "Red Bull": "Red Bull",
    "Mercedes": "Mercedes",
    "Ferrari": "Ferrari",
    "McLaren": "McLaren",
    "Aston Martin": "Aston Martin",
    "Williams": "Williams",
    "Audi": "Audi",
    "Sauber": "Sauber",
    "Kick Sauber": "Kick Sauber",
    "Stake F1 Team Kick Sauber": "Kick Sauber",
    "AlphaTauri": "AlphaTauri",
    "Alfa Romeo": "Alfa Romeo",
}

PODIUM_MEDALS = ("🥇", "🥈", "🥉")
DNF_POSITION_CODES = {"R", "D", "E", "W", "F", "N"}
_FINISHED_LAP_RE = re.compile(r"^\+\d+\s+laps?$", re.IGNORECASE)
_NON_START_STATUSES = {"did not start", "withdrew", "illness"}


def is_finished_status(status: str) -> bool:
    """True when Jolpica status means the car finished (Finished, Lapped, +N Lap(s))."""
    s = status.strip()
    if not s:
        return False
    sl = s.lower()
    if sl in ("finished", "lapped"):
        return True
    return bool(_FINISHED_LAP_RE.match(s))


def classify_dnf(item: dict[str, Any]) -> tuple[bool, bool]:
    """Return (is_dnf, is_classified_retirement) for a Jolpica or archive race result row.

    Counts a DNF when status is NOT Finished / Lapped / +N Lap(s) (excluding DNS/WD/DSQ),
    whether classified (numeric positionText) or not.
    """
    pos_text = str(item.get("positionText") or item.get("position_text") or "").strip().upper()
    status = str(item.get("status") or "").strip()
    sl = status.lower()

    if pos_text in ("W", "D", "E", "F") or sl in _NON_START_STATUSES or sl == "disqualified":
        return False, False

    if status:
        if is_finished_status(status):
            return False, False
        return True, pos_text.isdigit()

    if pos_text in DNF_POSITION_CODES:
        return True, False
    return False, False


def is_dnf_result(item: dict[str, Any]) -> bool:
    """True if the result row is a retirement/DNF (whether classified or not)."""
    return classify_dnf(item)[0]


def is_classified_finish(item: dict[str, Any]) -> bool:
    """True if the driver finished the race (not DNF, DNS, DSQ, or classified retirement)."""
    pos_text = str(item.get("positionText") or item.get("position_text") or "").strip().upper()
    status = str(item.get("status") or "").strip()
    sl = status.lower()
    if pos_text in DNF_POSITION_CODES or sl in _NON_START_STATUSES or sl == "disqualified":
        return False
    if status:
        return is_finished_status(status)
    if pos_text:
        return pos_text.isdigit()
    pos_raw = str(item.get("position") or "").strip()
    return pos_raw.isdigit()


# Public Telegram animated sticker set: AnimatedEmojies ("Animated Emoji")
STICKER_SET_NAME = "AnimatedEmojies"
STICKER_CHECKERED_FLAG = "CAACAgEAAxUAAWsZZ_e4p4FDhh0Xva3ijjU4uh6UAAKDAgAC_dowRJpdJcex42EaPQQ"
STICKER_TROPHY = "CAACAgEAAxUAAWsZZ_fOjES-0AAB8UUgRc0F5ukp-wACOQMAAnUeIETJ2Ej04lDt8D0E"

QUIET_HOURS_LOUD_EXEMPT_TYPES = {
    "race_result",
    "sprint_result",
    "qualifying_result",
    "qualifying_q1",
    "qualifying_q2",
    "qualifying_q3",
    "sprint_qualifying_result",
    "sprint_qualifying_sq1",
    "sprint_qualifying_sq2",
    "sprint_qualifying_sq3",
    "results_amended",
}


def is_quiet_hours_eat(now_utc: datetime) -> bool:
    """Return True between 23:00 and 07:00 EAT (Africa/Dar_es_Salaam)."""
    hour = now_utc.astimezone(EAT_TZ).hour
    return hour >= 23 or hour < 7


def apply_quiet_hours(post: TelegramPost, now_utc: datetime) -> TelegramPost:
    """Silence any post during 23:00-07:00 EAT except race, sprint, and qualifying results."""
    if not is_quiet_hours_eat(now_utc):
        return post
    if post.post_type in QUIET_HOURS_LOUD_EXEMPT_TYPES or post.disable_notification:
        return post
    return TelegramPost(
        post_type=post.post_type,
        text=post.text,
        rich_html=post.rich_html,
        disable_notification=True,
    )


@dataclass(frozen=True)
class TelegramPost:
    """A formatted Telegram post with optional native Rich Message HTML and <pre> fallback."""

    post_type: str
    text: str
    rich_html: str | None = None
    disable_notification: bool = False


@dataclass(frozen=True)
class _TextBlock:
    """A non-table HTML text block."""

    html_text: str


@dataclass(frozen=True)
class _TableBlock:
    """A titled <pre> table block that splits cleanly on row boundaries if needed."""

    heading_html: str
    header_line: str
    separator_line: str
    row_lines: list[str]

    def render(self, rows: list[str] | None = None) -> str:
        selected = self.row_lines if rows is None else rows
        body = "\n".join([self.header_line, self.separator_line, *selected])
        pre = f"<pre>{body}</pre>"
        return f"{self.heading_html}\n{pre}" if self.heading_html else pre


_Block = _TextBlock | _TableBlock


def _esc(value: Any) -> str:
    """Escape text for Telegram HTML parse_mode and Rich Message HTML."""
    return html.escape(str(value), quote=False)


TEAM_FULL_NAMES: dict[str, str] = {
    "RB F1 Team": "Racing Bulls",
    "Racing Bulls": "Racing Bulls",
    "Alpine F1 Team": "Alpine",
    "Haas F1 Team": "Haas",
    "Cadillac F1 Team": "Cadillac",
    "Stake F1 Team Kick Sauber": "Kick Sauber",
    "Red Bull": "Red Bull Racing",
    "Red Bull Racing": "Red Bull Racing",
}


def _full_team_name(name: str) -> str:
    """Return a clean, untruncated constructor name for Telegram Rich Tables."""
    cleaned = name.strip()
    if cleaned in TEAM_FULL_NAMES:
        return TEAM_FULL_NAMES[cleaned]
    for suffix in (" Formula 1 Team", " F1 Team"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break
    return cleaned or "Unknown"


def _short_team_name(name: str) -> str:
    """Map constructor name to a mobile-friendly short name (<= 12 chars)."""
    cleaned = name.strip()
    if cleaned in TEAM_SHORT_NAMES:
        return TEAM_SHORT_NAMES[cleaned][:MAX_TEAM_NAME_LENGTH]
    for suffix in (" Formula 1 Team", " F1 Team", " Racing Team"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
            break
    return cleaned[:MAX_TEAM_NAME_LENGTH].rstrip() or "Unknown"


def _format_driver_code(driver: dict[str, Any]) -> str:
    """Return 3-letter driver code, falling back to first 3 letters of family name."""
    code = str(driver.get("code") or "").strip().upper()
    if code:
        return code[:3]
    family = str(driver.get("familyName") or "").strip()
    letters = "".join(ch for ch in family if ch.isalpha())
    fallback = (letters or family or "UNK")[:3]
    return fallback.upper()


def _format_driver_full_name(driver: dict[str, Any]) -> str:
    given = (driver.get("givenName") or "").strip()
    family = (driver.get("familyName") or "").strip()
    full = f"{given} {family}".strip()
    return normalize_driver_name(full) if full else _format_driver_code(driver)


def _render_rich_table(headers: list[str], rows: list[list[str]]) -> str:
    """Build a native Telegram Rich Message HTML <table>."""
    parts = ["<table bordered striped>"]
    parts.append("<tr>" + "".join(f"<th>{_esc(h)}</th>" for h in headers) + "</tr>")
    for row in rows:
        parts.append("<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in row) + "</tr>")
    parts.append("</table>")
    return "\n".join(parts)


def _format_table(
    headers: list[str],
    rows: list[list[str]],
    right_align: set[int] | None = None,
    max_width: int = MAX_PRE_LINE_WIDTH,
) -> tuple[str, str, list[str]]:
    """Build aligned monospace header, separator, and row lines <= max_width."""
    right_align = right_align or set()
    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    num_gaps = max(0, len(headers) - 1)
    sep = "  " if (sum(widths) + 2 * num_gaps) <= max_width else " "

    total_width = sum(widths) + len(sep) * num_gaps
    if total_width > max_width and widths:
        excess = total_width - max_width
        last_idx = len(widths) - 1
        new_last = max(len(headers[last_idx]), widths[last_idx] - excess)
        if sum(widths[:-1]) + new_last + len(sep) * num_gaps > max_width:
            new_last = max(1, max_width - sum(widths[:-1]) - len(sep) * num_gaps)
        widths[last_idx] = new_last

    def _fit_cell(cell: str, width: int, align_right: bool) -> str:
        text = cell[:width] if len(cell) > width else cell
        return text.rjust(width) if align_right else text.ljust(width)

    def _fmt_row(cells: list[str]) -> str:
        parts: list[str] = []
        for idx, cell in enumerate(cells):
            padded = _fit_cell(cell, widths[idx], idx in right_align)
            parts.append(_esc(padded))
        return sep.join(parts).rstrip()

    header_line = _fmt_row(headers)
    separator_line = sep.join("-" * w for w in widths)
    row_lines = [_fmt_row(row) for row in rows]
    return header_line, separator_line, row_lines


def _split_blocks(
    blocks: list[_Block],
    *,
    post_type: str,
    rich_html: str | None = None,
    disable_notification: bool = False,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Assemble fallback blocks into one or more TelegramPosts, never cutting mid-table."""
    rendered_all = "\n\n".join(
        block.html_text if isinstance(block, _TextBlock) else block.render()
        for block in blocks
        if (block.html_text if isinstance(block, _TextBlock) else True)
    )
    if len(rendered_all) <= max_length:
        return [
            TelegramPost(
                post_type=post_type,
                text=rendered_all,
                rich_html=rich_html,
                disable_notification=disable_notification,
            )
        ]

    part_budget = max_length - 16
    if part_budget <= 40:
        raise ValueError(f"max_length ({max_length}) is too small to format a post cleanly.")

    chunks: list[str] = []
    current_parts: list[str] = []

    def _flush() -> None:
        if current_parts:
            chunks.append("\n\n".join(current_parts))
            current_parts.clear()

    def _append_text(piece: str) -> None:
        candidate = "\n\n".join([*current_parts, piece]) if current_parts else piece
        if len(candidate) <= part_budget:
            current_parts.append(piece)
        else:
            _flush()
            if len(piece) <= part_budget:
                current_parts.append(piece)
            else:
                lines = piece.splitlines()
                buf: list[str] = []
                for line in lines:
                    cand_lines = "\n".join([*buf, line]) if buf else line
                    if len(cand_lines) <= part_budget:
                        buf.append(line)
                    else:
                        if buf:
                            chunks.append("\n".join(buf))
                        buf = [line]
                if buf:
                    current_parts.append("\n".join(buf))

    for block in blocks:
        if isinstance(block, _TextBlock):
            if block.html_text:
                _append_text(block.html_text)
            continue

        full_table = block.render()
        candidate = "\n\n".join([*current_parts, full_table]) if current_parts else full_table
        if len(candidate) <= part_budget:
            current_parts.append(full_table)
            continue

        _flush()
        if len(full_table) <= part_budget:
            current_parts.append(full_table)
            continue

        row_group: list[str] = []
        for row_line in block.row_lines:
            test_render = block.render([*row_group, row_line])
            if len(test_render) <= part_budget or not row_group:
                row_group.append(row_line)
            else:
                chunks.append(block.render(row_group))
                row_group = [row_line]
        if row_group:
            current_parts.append(block.render(row_group))

    _flush()

    total_parts = len(chunks)
    if total_parts == 1:
        return [
            TelegramPost(
                post_type=post_type,
                text=chunks[0],
                rich_html=rich_html,
                disable_notification=disable_notification,
            )
        ]

    posts: list[TelegramPost] = []
    for idx, chunk in enumerate(chunks, start=1):
        labeled = f"{chunk}\n\n<i>(Part {idx}/{total_parts})</i>"
        posts.append(
            TelegramPost(
                post_type=post_type,
                text=labeled,
                rich_html=rich_html if idx == 1 else None,
                disable_notification=disable_notification,
            )
        )
    return posts


def _format_result_status(result: dict[str, Any], winner_laps: int | None) -> str:
    status = str(result.get("status") or "").strip()
    pos_text = str(result.get("positionText") or "").strip().upper()
    time_info = result.get("Time") or {}
    time_str = str(time_info.get("time") or "").strip()

    if pos_text == "D" or status.lower() == "disqualified":
        return "DSQ"
    if pos_text == "W" or status.lower() in {"did not start", "withdrew"}:
        return "DNS"

    if status == "Finished":
        return time_str or "Finished"

    if status == "Lapped":
        laps_raw = result.get("laps")
        if winner_laps is not None and laps_raw is not None and str(laps_raw).isdigit():
            diff = winner_laps - int(laps_raw)
            if diff > 0:
                return f"+{diff} Lap" if diff == 1 else f"+{diff} Laps"
        return "Lapped"

    if status.startswith("+") and "lap" in status.lower():
        return status

    if pos_text in DNF_POSITION_CODES or status:
        if not status or status.lower() == "retired":
            return "DNF"
        return f"DNF ({status})"

    return time_str or "DNF"


def _compute_movers(
    results: list[dict[str, Any]],
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Compute top 3 gainers and top 3 losers (grid vs finish position, finishers only)."""
    deltas: list[tuple[str, int]] = []
    for item in results:
        if not is_classified_finish(item):
            continue
        grid_raw = str(item.get("grid") or "").strip()
        pos_raw = str(item.get("position") or "").strip()
        if not grid_raw.isdigit() or not pos_raw.isdigit():
            continue
        grid = int(grid_raw)
        pos = int(pos_raw)
        if grid <= 0 or pos <= 0:
            continue
        delta = grid - pos
        code = _format_driver_code(item.get("Driver", {}))
        deltas.append((code, delta))

    gainers = sorted([d for d in deltas if d[1] > 0], key=lambda x: (-x[1], x[0]))[:3]
    losers = sorted([d for d in deltas if d[1] < 0], key=lambda x: (x[1], x[0]))[:3]
    return gainers, losers


def _format_movers_html(results: list[dict[str, Any]]) -> str:
    gainers, losers = _compute_movers(results)
    if not gainers and not losers:
        return ""
    lines = ["<b>Movers</b>"]
    if gainers:
        g_str = ", ".join(f"{_esc(code)} (+{delta})" for code, delta in gainers)
        lines.append(f"📈 Top gainers: {g_str}")
    if losers:
        l_str = ", ".join(f"{_esc(code)} ({delta})" for code, delta in losers)
        lines.append(f"📉 Top losers: {l_str}")
    return "\n".join(lines)


def _as_normalized_calendar(data: dict[str, Any] | None) -> dict[str, Any]:
    """Accept either a normalized calendar dict or a raw Jolpica schedule dict."""
    if not data:
        return {"season": "", "source": "", "events": []}
    if "events" in data:
        return data
    if "MRData" in data:
        return normalize_jolpica_schedule(data)
    return {"season": str(data.get("season") or ""), "source": "", "events": []}


def _parse_iso_utc(iso_str: str | None) -> tuple[datetime | None, bool]:
    """Parse ISO date or datetime string into UTC datetime and has_time flag."""
    if not iso_str:
        return None, False
    val = iso_str.strip()
    if "T" in val:
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC_TZ)
            return dt.astimezone(UTC_TZ), True
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(f"{val[:10]}T23:59:59+00:00")
        return dt.astimezone(UTC_TZ), False
    except ValueError:
        return None, False


def _format_date_range(start_date: str, end_date: str) -> str:
    """Format YYYY-MM-DD..YYYY-MM-DD as compact readable dates (e.g. '12–14 Mar')."""
    if not start_date:
        return "TBC"
    try:
        s = datetime.strptime(start_date[:10], "%Y-%m-%d")
        e = datetime.strptime((end_date or start_date)[:10], "%Y-%m-%d")
    except ValueError:
        return start_date if not end_date or start_date == end_date else f"{start_date}–{end_date}"
    if s.date() == e.date():
        return s.strftime("%d %b")
    if s.month == e.month:
        return f"{s.day:02d}–{e.day:02d} {s.strftime('%b')}"
    return f"{s.strftime('%d %b')}–{e.strftime('%d %b')}"


def _event_end_utc(event: dict[str, Any]) -> datetime | None:
    sessions = event.get("sessions") or {}
    if "gp" in sessions:
        dt, _ = _parse_iso_utc(sessions["gp"])
        if dt is not None:
            return dt
    dt, _ = _parse_iso_utc(event.get("end_date") or event.get("start_date"))
    return dt


def _short_gp_name(name: str, max_len: int = 16) -> str:
    cleaned = name.replace(" Grand Prix", "").strip()
    return cleaned[:max_len].rstrip()
