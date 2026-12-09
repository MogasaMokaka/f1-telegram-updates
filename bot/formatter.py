"""Telegram HTML & Rich Message post formatters for F1 updates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import html
from typing import Any
from zoneinfo import ZoneInfo

from bot.f1_data import normalize_jolpica_schedule

MAX_TELEGRAM_MESSAGE_LENGTH = 4095
MAX_PRE_LINE_WIDTH = 34
MAX_TEAM_NAME_LENGTH = 12
EAT_TZ = ZoneInfo("Africa/Dar_es_Salaam")
UTC_TZ = timezone.utc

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
    return full or _format_driver_code(driver)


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


def _compute_movers(results: list[dict[str, Any]]) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Compute top 3 gainers and top 3 losers (grid vs finish position)."""
    deltas: list[tuple[str, int]] = []
    for item in results:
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


def format_race_result_post(
    race_results_data: dict[str, Any],
    *,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format the latest race results as native Rich HTML + <pre> fallback."""
    mrdata = race_results_data.get("MRData", {})
    races = mrdata.get("RaceTable", {}).get("Races", [])

    if not races:
        return [
            TelegramPost(
                post_type="race_result",
                text="🏁 <b>Latest F1 Race Results</b>\n\nNo race results available yet.",
                rich_html="<h1>🏁 Latest F1 Race Results</h1>\n<p>No race results available yet.</p>",
            )
        ]

    race = races[0]
    season = race.get("season", "")
    round_num = race.get("round", "")
    race_name = race.get("raceName", "Grand Prix")
    race_date = race.get("date", "TBD")
    circuit = race.get("Circuit", {})
    circuit_name = circuit.get("circuitName", "")
    location = circuit.get("Location", {})
    loc_parts = [p for p in [location.get("locality"), location.get("country")] if p]
    location_str = ", ".join(loc_parts)

    results: list[dict[str, Any]] = race.get("Results", [])
    winner_laps: int | None = None
    if results and str(results[0].get("laps", "")).isdigit():
        winner_laps = int(results[0]["laps"])

    pre_rows: list[list[str]] = []
    rich_rows: list[list[str]] = []
    fastest_lap_info: tuple[str, str, str] | None = None

    for item in results:
        pos = str(item.get("position", "-"))
        driver_code = _format_driver_code(item.get("Driver", {}))
        driver_full = _format_driver_full_name(item.get("Driver", {}))
        team_raw = str(item.get("Constructor", {}).get("name", "Unknown"))
        team_short = _short_team_name(team_raw)
        result_str = _format_result_status(item, winner_laps)
        pre_rows.append([pos, driver_code, team_short, result_str])
        rich_rows.append([pos, driver_full, team_short, result_str])

        fl = item.get("FastestLap")
        if isinstance(fl, dict) and str(fl.get("rank")) == "1":
            fl_time = str((fl.get("Time") or {}).get("time") or "")
            fl_lap = str(fl.get("lap") or "")
            if fl_time:
                fastest_lap_info = (driver_full, fl_time, fl_lap)

    header_lines = [
        f"🏁 <b>{_esc(season)} {_esc(race_name)} — Race Results</b>",
        f"Round {_esc(round_num)} • {_esc(race_date)}",
    ]
    circuit_line = ""
    if circuit_name:
        circuit_line = f"{_esc(circuit_name)}"
        if location_str:
            circuit_line += f" ({_esc(location_str)})"
        header_lines.append(circuit_line)

    hdr, sep, row_lines = _format_table(
        ["#", "Drv", "Team", "Time/Status"],
        pre_rows,
        right_align={0},
    )

    blocks: list[_Block] = [
        _TextBlock("\n".join(header_lines)),
        _TableBlock(
            heading_html="<b>Full Classification</b>",
            header_line=hdr,
            separator_line=sep,
            row_lines=row_lines,
        ),
    ]

    podium_parts: list[str] = []
    for medal, item in zip(PODIUM_MEDALS, results[:3]):
        podium_parts.append(f"{medal} {_esc(_format_driver_full_name(item.get('Driver', {})))}")
    podium_line = "  ".join(podium_parts)
    if podium_line:
        blocks.append(_TextBlock(podium_line))

    fastest_line = ""
    if fastest_lap_info:
        fl_driver, fl_time, fl_lap = fastest_lap_info
        lap_note = f" (Lap {_esc(fl_lap)})" if fl_lap else ""
        fastest_line = f"⚡ <b>Fastest Lap:</b> {_esc(fl_driver)} — {_esc(fl_time)}{lap_note}"
        blocks.append(_TextBlock(fastest_line))

    movers_html = _format_movers_html(results)
    if movers_html:
        blocks.append(_TextBlock(movers_html))

    # Build native Rich Message HTML
    rich_parts = [
        f"<h1>🏁 {_esc(season)} {_esc(race_name)} — Race Results</h1>",
        f"<p>Round {_esc(round_num)} • {_esc(race_date)}"
        + (f" • {circuit_line}" if circuit_line else "")
        + "</p>",
        _render_rich_table(["Pos", "Driver", "Team", "Time/Status"], rich_rows),
    ]
    if podium_line:
        rich_parts.append(f"<p>{podium_line}</p>")
    if fastest_line:
        rich_parts.append(f"<p>{fastest_line}</p>")
    if movers_html:
        rich_parts.append(f"<p>{movers_html.replace(chr(10), '<br>')}</p>")
    rich_html = "\n".join(rich_parts)

    return _split_blocks(
        blocks,
        post_type="race_result",
        rich_html=rich_html,
        disable_notification=False,
        max_length=max_length,
    )


def format_standings_post(
    driver_standings_data: dict[str, Any],
    constructor_standings_data: dict[str, Any],
    *,
    as_of_date: str | None = None,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format driver and constructor championship standings as native Rich HTML + <pre> fallback."""
    d_mrdata = driver_standings_data.get("MRData", {})
    c_mrdata = constructor_standings_data.get("MRData", {})
    d_table = d_mrdata.get("StandingsTable", {})
    c_table = c_mrdata.get("StandingsTable", {})

    d_lists = d_table.get("StandingsLists", [])
    c_lists = c_table.get("StandingsLists", [])

    season = (
        (d_lists[0].get("season") if d_lists else None)
        or d_table.get("season")
        or c_table.get("season")
        or ""
    )
    round_num = (
        (d_lists[0].get("round") if d_lists else None)
        or d_table.get("round")
        or c_table.get("round")
        or ""
    )

    date_str = as_of_date or datetime.now(UTC_TZ).strftime("%Y-%m-%d")
    title = f"🏆 <b>{_esc(season)} F1 Championship Standings — Round {_esc(round_num)}</b>"

    driver_entries: list[dict[str, Any]] = d_lists[0].get("DriverStandings", []) if d_lists else []
    constructor_entries: list[dict[str, Any]] = c_lists[0].get("ConstructorStandings", []) if c_lists else []

    blocks: list[_Block] = [_TextBlock(title)]
    rich_parts = [f"<h1>🏆 {_esc(season)} F1 Championship Standings — Round {_esc(round_num)}</h1>"]

    if driver_entries:
        d_pre_rows: list[list[str]] = []
        d_rich_rows: list[list[str]] = []
        for entry in driver_entries:
            pos = str(entry.get("position") or entry.get("positionText") or "-")
            driver_code = _format_driver_code(entry.get("Driver", {}))
            driver_full = _format_driver_full_name(entry.get("Driver", {}))
            constructors = entry.get("Constructors") or []
            raw_team = str(constructors[-1].get("name", "Unknown")) if constructors else "Unknown"
            team_short = _short_team_name(raw_team)
            pts = str(entry.get("points", "0"))
            wins = str(entry.get("wins", "0"))
            d_pre_rows.append([pos, driver_code, team_short, pts, wins])
            d_rich_rows.append([pos, driver_full, team_short, pts, wins])

        d_hdr, d_sep, d_rows = _format_table(
            ["#", "Drv", "Team", "Pts", "W"],
            d_pre_rows,
            right_align={0, 3, 4},
        )
        blocks.append(
            _TableBlock(
                heading_html="<b>Drivers' Championship</b>",
                header_line=d_hdr,
                separator_line=d_sep,
                row_lines=d_rows,
            )
        )
        rich_parts.append("<h2>Drivers' Championship</h2>")
        rich_parts.append(_render_rich_table(["Pos", "Driver", "Team", "Pts", "Wins"], d_rich_rows))
    else:
        blocks.append(_TextBlock("<b>Drivers' Championship</b>\nNo standings data available."))
        rich_parts.append("<h2>Drivers' Championship</h2>\n<p>No standings data available.</p>")

    if constructor_entries:
        c_pre_rows: list[list[str]] = []
        c_rich_rows: list[list[str]] = []
        for entry in constructor_entries:
            pos = str(entry.get("position") or entry.get("positionText") or "-")
            team_short = _short_team_name(str(entry.get("Constructor", {}).get("name", "Unknown")))
            pts = str(entry.get("points", "0"))
            wins = str(entry.get("wins", "0"))
            c_pre_rows.append([pos, team_short, pts, wins])
            c_rich_rows.append([pos, team_short, pts, wins])

        c_hdr, c_sep, c_rows = _format_table(
            ["#", "Team", "Pts", "W"],
            c_pre_rows,
            right_align={0, 2, 3},
        )
        blocks.append(
            _TableBlock(
                heading_html="<b>Constructors' Championship</b>",
                header_line=c_hdr,
                separator_line=c_sep,
                row_lines=c_rows,
            )
        )
        rich_parts.append("<h2>Constructors' Championship</h2>")
        rich_parts.append(_render_rich_table(["Pos", "Team", "Pts", "Wins"], c_rich_rows))
    else:
        blocks.append(_TextBlock("<b>Constructors' Championship</b>\nNo standings data available."))
        rich_parts.append("<h2>Constructors' Championship</h2>\n<p>No standings data available.</p>")

    blocks.append(_TextBlock(f"<i>Data as of {_esc(date_str)}</i>"))
    rich_parts.append(f"<p><i>Data as of {_esc(date_str)}</i></p>")

    return _split_blocks(
        blocks,
        post_type="standings",
        rich_html="\n".join(rich_parts),
        max_length=max_length,
    )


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


def format_next_race_post(
    current_schedule_data: dict[str, Any],
    next_season_calendar_data: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format the next upcoming F1 event (testing or GP) with UTC/EAT times or TBC."""
    now_utc = (now or datetime.now(UTC_TZ)).astimezone(UTC_TZ)
    current_cal = _as_normalized_calendar(current_schedule_data)
    next_cal = _as_normalized_calendar(next_season_calendar_data)

    current_season = current_cal.get("season") or ""
    next_event: dict[str, Any] | None = None
    event_season = current_season
    season_over = False

    for ev in current_cal.get("events", []):
        end_dt = _event_end_utc(ev)
        if end_dt is not None and end_dt >= now_utc:
            next_event = ev
            break

    if next_event is None:
        season_over = True
        for ev in next_cal.get("events", []):
            end_dt = _event_end_utc(ev)
            if end_dt is not None and end_dt >= now_utc:
                next_event = ev
                event_season = next_cal.get("season") or (
                    str(int(current_season) + 1) if current_season.isdigit() else ""
                )
                break

    if next_event is None:
        next_season_label = str(int(current_season) + 1) if current_season.isdigit() else "next"
        header = (
            f"🏁 <b>The {_esc(current_season)} F1 season is over.</b>"
            if current_season
            else "🏁 <b>The current F1 season is over.</b>"
        )
        body = f"The {_esc(next_season_label)} F1 calendar is not yet published."
        return [
            TelegramPost(
                post_type="next_race",
                text=f"{header}\n\n{body}",
                rich_html=f"<h1>🏁 The {_esc(current_season or 'current')} F1 season is over.</h1>\n<p>{body}</p>",
            )
        ]

    name = str(next_event.get("name") or "Grand Prix")
    round_num = next_event.get("round")
    venue = str(next_event.get("venue") or "")
    circuit = str(next_event.get("circuit") or "")
    dates_str = _format_date_range(
        str(next_event.get("start_date") or ""),
        str(next_event.get("end_date") or ""),
    )
    is_sprint = bool(next_event.get("is_sprint"))
    is_tbc = bool(next_event.get("tbc"))
    sessions = next_event.get("sessions") or {}

    round_tag = f" (Round {round_num})" if round_num is not None else ""
    sprint_tag = " ⚡ Sprint Weekend" if is_sprint else ""

    title_plain = f"{event_season} {name}{round_tag}".strip()
    meta_parts = [dates_str]
    if venue:
        meta_parts.append(venue)
    if circuit and circuit.lower() != venue.lower():
        meta_parts.append(circuit)
    meta_line = " • ".join(meta_parts) + sprint_tag

    pre_header_lines: list[str] = []
    rich_parts: list[str] = []
    if season_over and current_season:
        pre_header_lines.append(f"🏁 <b>The {_esc(current_season)} F1 season is over.</b>")
        rich_parts.append(f"<p>🏁 <b>The {_esc(current_season)} F1 season is over.</b></p>")

    pre_header_lines.append(f"🗓 <b>Next Event: {_esc(title_plain)}</b>")
    pre_header_lines.append(f"📍 {_esc(meta_line)}")
    rich_parts.append(f"<h1>🗓 Next Event: {_esc(title_plain)}</h1>")
    rich_parts.append(f"<p>📍 {_esc(meta_line)}</p>")

    blocks: list[_Block] = [_TextBlock("\n".join(pre_header_lines))]

    session_rows_pre: list[list[str]] = []
    session_rows_rich: list[list[str]] = []
    if not is_tbc and sessions:
        parsed_sessions: list[tuple[datetime, str, bool]] = []
        for key, label in SESSION_LABELS:
            if key in sessions:
                dt_utc, has_time = _parse_iso_utc(sessions[key])
                if dt_utc is not None and has_time:
                    parsed_sessions.append((dt_utc, label, has_time))
        parsed_sessions.sort(key=lambda x: x[0])

        for dt_utc, label, _ in parsed_sessions:
            dt_eat = dt_utc.astimezone(EAT_TZ)
            date_lbl = dt_utc.strftime("%d %b")
            utc_str = dt_utc.strftime("%H:%M")
            eat_str = dt_eat.strftime("%H:%M")
            if dt_eat.date() != dt_utc.date():
                eat_str += "+1"
            session_rows_pre.append([date_lbl, label, utc_str, eat_str])
            session_rows_rich.append([dt_utc.strftime("%a %d %b"), label, f"{utc_str} UTC", f"{eat_str} EAT"])

    if session_rows_pre:
        hdr, sep, row_lines = _format_table(["Date", "Session", "UTC", "EAT"], session_rows_pre)
        blocks.append(
            _TableBlock(
                heading_html="<b>Session Schedule (EAT = UTC+3)</b>",
                header_line=hdr,
                separator_line=sep,
                row_lines=row_lines,
            )
        )
        rich_parts.append("<h2>Session Schedule (UTC &amp; EAT)</h2>")
        rich_parts.append(_render_rich_table(["Date", "Session", "UTC", "EAT"], session_rows_rich))
    else:
        blocks.append(_TextBlock("<i>Session times TBC</i>"))
        rich_parts.append("<p><i>Session times TBC</i></p>")

    return _split_blocks(
        blocks,
        post_type="next_race",
        rich_html="\n".join(rich_parts),
        max_length=max_length,
    )


def _short_gp_name(name: str, max_len: int = 16) -> str:
    cleaned = name.replace(" Grand Prix", "").strip()
    return cleaned[:max_len].rstrip()


def format_calendar_post(
    calendar_data: dict[str, Any],
    *,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format a full season calendar as a native Rich HTML table + <pre> fallback."""
    cal = _as_normalized_calendar(calendar_data)
    season = cal.get("season") or ""
    events = cal.get("events", [])

    if not events:
        msg = f"The {_esc(season)} F1 calendar is not yet published." if season else "Calendar not yet published."
        return [
            TelegramPost(
                post_type="calendar",
                text=f"📅 <b>{_esc(season)} F1 Calendar</b>\n\n{msg}",
                rich_html=f"<h1>📅 {_esc(season)} F1 Calendar</h1>\n<p>{msg}</p>",
            )
        ]

    rich_rows: list[list[str]] = []
    pre_rows: list[list[str]] = []
    any_tbc = any(ev.get("tbc") for ev in events)

    for ev in events:
        rd = str(ev["round"]) if ev.get("round") is not None else "—"
        gp_full = str(ev.get("name") or "Grand Prix")
        venue = str(ev.get("venue") or "—")
        dates_str = _format_date_range(
            str(ev.get("start_date") or ""),
            str(ev.get("end_date") or ""),
        )
        sprint_mark = "✓" if ev.get("is_sprint") else ""
        rich_rows.append([rd, gp_full, venue, dates_str, sprint_mark])
        pre_rows.append([rd, _short_gp_name(gp_full, 15), dates_str, sprint_mark])

    hdr, sep, row_lines = _format_table(
        ["Rd", "Grand Prix", "Dates", "S"],
        pre_rows,
        right_align={0},
    )

    blocks: list[_Block] = [
        _TextBlock(f"📅 <b>{_esc(season)} Formula 1 Calendar ({len(events)} Rounds)</b>"),
        _TableBlock(
            heading_html="",
            header_line=hdr,
            separator_line=sep,
            row_lines=row_lines,
        ),
    ]
    note = "S = Sprint Weekend" + (" • Session times TBC" if any_tbc else "")
    blocks.append(_TextBlock(f"<i>{_esc(note)}</i>"))

    rich_parts = [
        f"<h1>📅 {_esc(season)} Formula 1 Calendar ({len(events)} Rounds)</h1>",
        _render_rich_table(["Rd", "Grand Prix", "Venue", "Dates", "Sprint"], rich_rows),
        f"<p><i>{_esc('✓ = Sprint Weekend' + (' • Session times TBC' if any_tbc else ''))}</i></p>",
    ]

    return _split_blocks(
        blocks,
        post_type="calendar",
        rich_html="\n".join(rich_parts),
        max_length=max_length,
    )


def format_qualifying_result_post(
    qualifying_data: dict[str, Any],
    *,
    is_sprint_quali: bool = False,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format qualifying or sprint qualifying results with Q1/Q2 knockouts and pole."""
    races = qualifying_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return []

    race = races[0]
    season = race.get("season", "")
    round_num = race.get("round", "")
    race_name = race.get("raceName", "Grand Prix")
    race_date = race.get("date", "")
    results: list[dict[str, Any]] = race.get("QualifyingResults") or race.get("SprintQualifyingResults") or []
    if not results:
        return []

    label = "Sprint Qualifying" if is_sprint_quali else "Qualifying"
    post_type = "sprint_qualifying_result" if is_sprint_quali else "qualifying_result"
    q1_lbl, q2_lbl, q3_lbl = ("SQ1", "SQ2", "SQ3") if is_sprint_quali else ("Q1", "Q2", "Q3")

    pre_rows: list[list[str]] = []
    rich_rows: list[list[str]] = []
    ko_q1: list[str] = []
    ko_q2: list[str] = []

    for item in results:
        pos = str(item.get("position", "-"))
        pos_int = int(pos) if pos.isdigit() else 99
        driver_code = _format_driver_code(item.get("Driver", {}))
        driver_full = _format_driver_full_name(item.get("Driver", {}))
        team_short = _short_team_name(str(item.get("Constructor", {}).get("name", "Unknown")))
        q1 = str(item.get("Q1") or item.get("SQ1") or "—").strip() or "—"
        q2 = str(item.get("Q2") or item.get("SQ2") or "—").strip() or "—"
        q3 = str(item.get("Q3") or item.get("SQ3") or "—").strip() or "—"
        best = q3 if q3 != "—" else (q2 if q2 != "—" else q1)
        pre_rows.append([pos, driver_code, team_short, best])
        rich_rows.append([pos, driver_full, team_short, q1, q2, q3])

        if q2 == "—" and pos_int > 15:
            ko_q1.append(driver_full)
        elif q3 == "—" and 11 <= pos_int <= 15:
            ko_q2.append(driver_full)

    pole_driver = _format_driver_full_name(results[0].get("Driver", {}))
    pole_time = str(
        results[0].get("Q3")
        or results[0].get("SQ3")
        or results[0].get("Q2")
        or results[0].get("SQ2")
        or results[0].get("Q1")
        or results[0].get("SQ1")
        or ""
    )
    pole_line = f"🏁 <b>Pole:</b> {_esc(pole_driver)}" + (f" ({_esc(pole_time)})" if pole_time else "")

    ko_lines: list[str] = []
    if ko_q2:
        ko_lines.append(f"<b>Knocked out in {q2_lbl}:</b> {_esc(', '.join(ko_q2))}")
    if ko_q1:
        ko_lines.append(f"<b>Knocked out in {q1_lbl}:</b> {_esc(', '.join(ko_q1))}")
    ko_html = "\n".join(ko_lines)

    hdr, sep, row_lines = _format_table(["#", "Drv", "Team", "Best"], pre_rows, right_align={0})
    blocks: list[_Block] = [
        _TextBlock(
            f"⏱ <b>{_esc(season)} {_esc(race_name)} — {label}</b>\n"
            f"Round {_esc(round_num)}" + (f" • {_esc(race_date)}" if race_date else "")
        ),
        _TableBlock(
            heading_html=f"<b>{label} Classification</b>",
            header_line=hdr,
            separator_line=sep,
            row_lines=row_lines,
        ),
        _TextBlock(pole_line),
    ]
    if ko_html:
        blocks.append(_TextBlock(ko_html))

    rich_parts = [
        f"<h1>⏱ {_esc(season)} {_esc(race_name)} — {label}</h1>",
        f"<p>Round {_esc(round_num)}" + (f" • {_esc(race_date)}" if race_date else "") + "</p>",
        _render_rich_table(["Pos", "Driver", "Team", q1_lbl, q2_lbl, q3_lbl], rich_rows),
        f"<p>{pole_line}</p>",
    ]
    if ko_html:
        rich_parts.append(f"<p>{ko_html.replace(chr(10), '<br>')}</p>")

    return _split_blocks(
        blocks,
        post_type=post_type,
        rich_html="\n".join(rich_parts),
        disable_notification=False,
        max_length=max_length,
    )


def format_sprint_result_post(
    sprint_data: dict[str, Any],
    *,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format the latest sprint race results with Movers as native Rich HTML + <pre> fallback."""
    races = sprint_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return []

    race = races[0]
    season = race.get("season", "")
    round_num = race.get("round", "")
    race_name = race.get("raceName", "Grand Prix")
    race_date = race.get("date", "")
    results: list[dict[str, Any]] = race.get("SprintResults", [])
    if not results:
        return []

    winner_laps: int | None = None
    if str(results[0].get("laps", "")).isdigit():
        winner_laps = int(results[0]["laps"])

    pre_rows: list[list[str]] = []
    rich_rows: list[list[str]] = []
    for item in results:
        pos = str(item.get("position", "-"))
        driver_code = _format_driver_code(item.get("Driver", {}))
        driver_full = _format_driver_full_name(item.get("Driver", {}))
        team_short = _short_team_name(str(item.get("Constructor", {}).get("name", "Unknown")))
        result_str = _format_result_status(item, winner_laps)
        pts = str(item.get("points", "0"))
        pre_rows.append([pos, driver_code, team_short, result_str])
        rich_rows.append([pos, driver_full, team_short, result_str, pts])

    podium_parts = [
        f"{medal} {_esc(_format_driver_full_name(item.get('Driver', {})))}"
        for medal, item in zip(PODIUM_MEDALS, results[:3])
    ]
    podium_line = "  ".join(podium_parts)
    movers_html = _format_movers_html(results)

    hdr, sep, row_lines = _format_table(["#", "Drv", "Team", "Time/Status"], pre_rows, right_align={0})
    blocks: list[_Block] = [
        _TextBlock(
            f"⚡ <b>{_esc(season)} {_esc(race_name)} — Sprint Results</b>\n"
            f"Round {_esc(round_num)}" + (f" • {_esc(race_date)}" if race_date else "")
        ),
        _TableBlock(
            heading_html="<b>Sprint Classification</b>",
            header_line=hdr,
            separator_line=sep,
            row_lines=row_lines,
        ),
    ]
    if podium_line:
        blocks.append(_TextBlock(podium_line))
    if movers_html:
        blocks.append(_TextBlock(movers_html))

    rich_parts = [
        f"<h1>⚡ {_esc(season)} {_esc(race_name)} — Sprint Results</h1>",
        f"<p>Round {_esc(round_num)}" + (f" • {_esc(race_date)}" if race_date else "") + "</p>",
        _render_rich_table(["Pos", "Driver", "Team", "Time/Status", "Pts"], rich_rows),
    ]
    if podium_line:
        rich_parts.append(f"<p>{podium_line}</p>")
    if movers_html:
        rich_parts.append(f"<p>{movers_html.replace(chr(10), '<br>')}</p>")

    return _split_blocks(
        blocks,
        post_type="sprint_result",
        rich_html="\n".join(rich_parts),
        disable_notification=False,
        max_length=max_length,
    )


def format_session_reminder_post(
    gp_name: str,
    session_key: str,
    start_utc: datetime,
    minutes_until: int,
) -> TelegramPost:
    """Format a silent live-countdown session status message before start."""
    sess_label = SESSION_FULL_LABELS.get(session_key, session_key)
    eat_time = start_utc.astimezone(EAT_TZ).strftime("%H:%M")
    mins = max(1, int(round(minutes_until)))
    prefix = f"{_esc(gp_name)} " if gp_name else ""
    text = f"⏰ <b>{prefix}{_esc(sess_label)}</b> starts in {mins} min ({_esc(eat_time)} EAT)"
    return TelegramPost(
        post_type="session_reminder",
        text=text,
        rich_html=None,
        disable_notification=True,
    )


def format_session_live_post(
    gp_name: str,
    session_key: str,
    *,
    minutes_in: int | None = None,
    minutes_left: int | None = None,
    est_lap: int | None = None,
    total_laps: int | None = None,
) -> TelegramPost:
    """Format a silent live-countdown session status message while LIVE (with est. laps for race/sprint)."""
    sess_label = SESSION_FULL_LABELS.get(session_key, session_key)
    if est_lap is not None and total_laps is not None and minutes_in is not None:
        m_in = max(0, int(minutes_in))
        line1 = f"🟢 <b>{_esc(sess_label)} LIVE</b> · ~Lap {int(est_lap)}/{int(total_laps)} (est.) · {m_in} min in"
    elif minutes_in is not None and minutes_left is not None:
        m_in = max(0, int(minutes_in))
        m_left = max(0, int(minutes_left))
        line1 = f"🟢 <b>{_esc(sess_label)} LIVE</b> · {m_in} min in · ~{m_left} min left"
    else:
        line1 = f"🟢 <b>{_esc(sess_label)} is LIVE</b>"
    text = f"{line1}\n{_esc(gp_name)}" if gp_name else line1
    return TelegramPost(
        post_type="session_live",
        text=text,
        rich_html=None,
        disable_notification=True,
    )


def format_session_finished_post(gp_name: str, session_key: str) -> TelegramPost:
    """Format a silent session-finished status text (edited into the session status message)."""
    sess_label = SESSION_FULL_LABELS.get(session_key, session_key)
    line1 = f"🏁 <b>{_esc(sess_label)} finished</b>"
    text = f"{line1}\n{_esc(gp_name)}" if gp_name else line1
    return TelegramPost(
        post_type="session_finished",
        text=text,
        rich_html=None,
        disable_notification=True,
    )


def format_race_week_preview_post(
    event: dict[str, Any],
    *,
    season: str,
    total_rounds: int,
    last_year_history: dict[str, Any] | None = None,
) -> TelegramPost:
    """Format a silent Monday Race Week Preview as a Rich Message + <pre> fallback (EAT)."""
    name = str(event.get("name") or "Grand Prix")
    round_num = event.get("round")
    circuit = str(event.get("circuit") or "")
    loc_parts = [p for p in [event.get("locality"), event.get("country")] if p]
    location_str = ", ".join(loc_parts) or str(event.get("venue") or "")
    sprint_str = "Yes" if event.get("is_sprint") else "No"

    sessions = event.get("sessions") or {}
    parsed: list[tuple[datetime, str]] = []
    for key, _ in SESSION_LABELS:
        if key in sessions:
            dt_utc, has_time = _parse_iso_utc(sessions[key])
            if dt_utc and has_time:
                parsed.append((dt_utc, SESSION_FULL_LABELS.get(key, key)))
    parsed.sort(key=lambda x: x[0])

    pre_rows: list[list[str]] = []
    rich_rows: list[list[str]] = []
    for dt_utc, full_lbl in parsed:
        dt_eat = dt_utc.astimezone(EAT_TZ)
        short_lbl = full_lbl.replace("Sprint Qualifying", "Sprint Q").replace("Qualifying", "Quali")
        pre_rows.append([dt_eat.strftime("%a %d %b"), short_lbl, dt_eat.strftime("%H:%M")])
        rich_rows.append([dt_eat.strftime("%a %d %b"), full_lbl, dt_eat.strftime("%H:%M EAT")])

    round_line = f"Round {round_num} of {total_rounds}" if round_num is not None else "Special Event"
    info_lines = [
        f"🏁 <b>Race Week Preview: {_esc(season)} {_esc(name)}</b>",
        f"📍 {_esc(circuit)}" + (f" ({_esc(location_str)})" if location_str else "") if circuit else f"📍 {_esc(location_str)}",
        f"{_esc(round_line)} • Sprint Weekend: <b>{sprint_str}</b>",
    ]

    history_lines: list[str] = []
    if last_year_history:
        prev_yr = last_year_history.get("season", "")
        if last_year_history.get("winner"):
            history_lines.append(f"🏆 <b>{prev_yr} Winner:</b> {_esc(last_year_history['winner'])}")
        if last_year_history.get("pole"):
            history_lines.append(f"⏱ <b>{prev_yr} Pole:</b> {_esc(last_year_history['pole'])}")

    blocks: list[_Block] = [_TextBlock("\n".join(info_lines))]
    if pre_rows:
        hdr, sep, row_lines = _format_table(["Day", "Session", "EAT"], pre_rows)
        blocks.append(
            _TableBlock(
                heading_html="<b>Weekend Schedule (EAT)</b>",
                header_line=hdr,
                separator_line=sep,
                row_lines=row_lines,
            )
        )
    else:
        blocks.append(_TextBlock("<i>Session times TBC</i>"))
    if history_lines:
        blocks.append(_TextBlock("\n".join(history_lines)))

    rich_parts = [
        f"<h1>🏁 Race Week Preview: {_esc(season)} {_esc(name)}</h1>",
        f"<p>📍 {_esc(circuit or location_str)}"
        + (f" ({_esc(location_str)})" if circuit and location_str else "")
        + f"<br>{_esc(round_line)} • Sprint Weekend: <b>{sprint_str}</b></p>",
    ]
    if rich_rows:
        rich_parts.append("<h2>Weekend Schedule (EAT)</h2>")
        rich_parts.append(_render_rich_table(["Day", "Session", "Time (EAT)"], rich_rows))
    else:
        rich_parts.append("<p><i>Session times TBC</i></p>")
    if history_lines:
        rich_parts.append(f"<p>{'<br>'.join(history_lines)}</p>")

    posts = _split_blocks(
        blocks,
        post_type="race_week_preview",
        rich_html="\n".join(rich_parts),
        disable_notification=True,
    )
    return posts[0]


def format_weather_post(
    event: dict[str, Any],
    weather_data: dict[str, Any],
    *,
    recorded: bool = False,
) -> TelegramPost:
    """Format a silent Thursday Fri-Sun weather rich table from Open-Meteo."""
    name = str(event.get("name") or "Grand Prix")
    venue = str(event.get("locality") or event.get("venue") or "")
    daily = weather_data.get("daily") or {}
    times = daily.get("time") or []
    t_max = daily.get("temperature_2m_max") or []
    t_min = daily.get("temperature_2m_min") or []
    rain_prob = daily.get("precipitation_probability_max") or []
    rain_sum = daily.get("precipitation_sum") or []
    wind = daily.get("wind_speed_10m_max") or []

    rich_rows: list[list[str]] = []
    pre_rows: list[list[str]] = []
    for idx, day_str in enumerate(times[:3]):
        try:
            day_lbl = datetime.strptime(day_str[:10], "%Y-%m-%d").strftime("%a %d %b")
            day_short = datetime.strptime(day_str[:10], "%Y-%m-%d").strftime("%a %d")
        except ValueError:
            day_lbl = day_str
            day_short = day_str[:6]

        hi = f"{round(t_max[idx])}°C" if idx < len(t_max) and t_max[idx] is not None else "—"
        lo = f"{round(t_min[idx])}°C" if idx < len(t_min) and t_min[idx] is not None else "—"
        if idx < len(rain_prob) and rain_prob[idx] is not None:
            rn = f"{round(rain_prob[idx])}%"
        elif idx < len(rain_sum) and rain_sum[idx] is not None:
            rn = f"{rain_sum[idx]:.1f}mm"
        else:
            rn = "—"
        wd = f"{round(wind[idx])} km/h" if idx < len(wind) and wind[idx] is not None else "—"
        wd_short = f"{round(wind[idx])}k" if idx < len(wind) and wind[idx] is not None else "—"

        rich_rows.append([day_lbl, f"{hi} / {lo}", rn, wd])
        pre_rows.append([day_short, f"{hi}/{lo}", rn, wd_short])

    heading_label = "Recorded weather" if recorded else "Weather Forecast"
    title = f"🌦 <b>{heading_label} — {_esc(name)}</b>"
    subtitle = f"📍 {_esc(venue)}" if venue else ""
    hdr, sep, row_lines = _format_table(["Day", "Hi/Lo", "Rain", "Wind"], pre_rows)

    blocks: list[_Block] = [
        _TextBlock(f"{title}\n{subtitle}".strip()),
        _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=row_lines),
    ]
    rich_html = "\n".join(
        [
            f"<h1>🌦 {heading_label} — {_esc(name)}</h1>",
            f"<p>{subtitle}</p>" if subtitle else "",
            _render_rich_table(["Day", "Max / Min", "Rain", "Wind"], rich_rows),
        ]
    ).strip()

    return _split_blocks(
        blocks,
        post_type="weather",
        rich_html=rich_html,
        disable_notification=True,
    )[0]


def format_starting_grid_post(
    gp_name: str,
    *,
    is_sprint: bool = False,
    qualifying_data: dict[str, Any] | None = None,
    fia_grid_rows: list[dict[str, str]] | None = None,
    fia_doc_title: str | None = None,
) -> TelegramPost | None:
    """Format a loud Starting Grid post (2h before Sprint or Race)."""
    session_lbl = "Sprint" if is_sprint else "Race"
    rich_rows: list[list[str]] = []
    pre_rows: list[list[str]] = []

    if fia_grid_rows:
        note = f"Official FIA grid ({fia_doc_title})" if fia_doc_title else "Official FIA Starting Grid"
        for row in fia_grid_rows:
            pos = str(row["pos"])
            car = str(row["car_no"])
            drv = str(row["driver"])
            rich_rows.append([pos, f"#{car}", drv])
            code = drv.split()[-1][:3].upper() if drv.split() else "UNK"
            pre_rows.append([pos, f"#{car}", code])
        rich_table = _render_rich_table(["Pos", "Car", "Driver"], rich_rows)
        hdr, sep, pre_lines = _format_table(["#", "Car", "Driver"], pre_rows, right_align={0})
    elif qualifying_data:
        races = qualifying_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
        if not races:
            return None
        results = races[0].get("QualifyingResults") or races[0].get("SprintQualifyingResults") or []
        if not results:
            return None
        note = "Provisional, based on qualifying"
        for item in results:
            pos = str(item.get("position", "-"))
            drv_full = _format_driver_full_name(item.get("Driver", {}))
            drv_code = _format_driver_code(item.get("Driver", {}))
            team = _short_team_name(str(item.get("Constructor", {}).get("name", "Unknown")))
            rich_rows.append([pos, drv_full, team])
            pre_rows.append([pos, drv_code, team])
        rich_table = _render_rich_table(["Pos", "Driver", "Team"], rich_rows)
        hdr, sep, pre_lines = _format_table(["#", "Drv", "Team"], pre_rows, right_align={0})
    else:
        return None

    blocks: list[_Block] = [
        _TextBlock(f"🚦 <b>{_esc(gp_name)} — {session_lbl} Starting Grid</b>\n<i>{_esc(note)}</i>"),
        _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=pre_lines),
    ]
    rich_html = "\n".join(
        [
            f"<h1>🚦 {_esc(gp_name)} — {session_lbl} Starting Grid</h1>",
            f"<p><i>{_esc(note)}</i></p>",
            rich_table,
        ]
    )
    return _split_blocks(
        blocks,
        post_type="starting_grid",
        rich_html=rich_html,
        disable_notification=False,
    )[0]


def format_title_fight_post(
    driver_standings_data: dict[str, Any],
    season_calendar: dict[str, Any],
    *,
    current_round: int,
    after_sprint: bool = False,
) -> TelegramPost | None:
    """Compute and format the championship title fight status from standings + remaining calendar."""
    lists = driver_standings_data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    if not lists:
        return None
    standings = lists[0].get("DriverStandings") or []
    if len(standings) < 3:
        return None

    cal = _as_normalized_calendar(season_calendar)
    events = [ev for ev in cal.get("events", []) if ev.get("round") is not None]

    # Remaining races & sprints after this session
    remaining_races = sum(1 for ev in events if int(ev["round"]) > current_round)
    remaining_sprints = sum(
        1 for ev in events if int(ev["round"]) > current_round and ev.get("is_sprint")
    )
    # If this is right after a Sprint on the current round, the current round's GP is still remaining!
    if after_sprint:
        remaining_races += 1

    points_available = remaining_races * 25 + remaining_sprints * 8

    p1, p2, p3 = standings[0], standings[1], standings[2]
    p1_name = _format_driver_full_name(p1.get("Driver", {}))
    p2_name = _format_driver_full_name(p2.get("Driver", {}))
    p3_name = _format_driver_full_name(p3.get("Driver", {}))
    p1_pts = float(p1.get("points", 0))
    p2_pts = float(p2.get("points", 0))
    p3_pts = float(p3.get("points", 0))

    gap_p2 = p1_pts - p2_pts
    gap_p3 = p1_pts - p3_pts

    def _fmt_pts(val: float) -> str:
        return str(int(val)) if val.is_integer() else f"{val:.1f}"

    # Determine next round max points for clinch check
    next_events = [ev for ev in events if int(ev["round"]) > current_round]
    next_is_sprint = bool(next_events[0].get("is_sprint")) if next_events else False
    next_round_max = 25 if after_sprint else (25 + (8 if next_is_sprint else 0))

    if points_available == 0 or gap_p2 > points_available:
        status_line = f"🏆 <b>Title decided!</b> {_esc(p1_name)} cannot be caught."
    elif (gap_p2 + next_round_max) > (points_available - next_round_max):
        status_line = f"🔥 <b>Match point:</b> {_esc(p1_name)} can clinch the title next round!"
    else:
        status_line = "⚔️ <b>Title fight is still open.</b>"

    lines = [
        "🏆 <b>Championship Title Fight</b>",
        f"1. <b>{_esc(p1_name)}</b> — {_fmt_pts(p1_pts)} pts",
        f"2. {_esc(p2_name)} — {_fmt_pts(p2_pts)} pts (-{_fmt_pts(gap_p2)})",
        f"3. {_esc(p3_name)} — {_fmt_pts(p3_pts)} pts (-{_fmt_pts(gap_p3)})",
        "",
        f"Points still available: <b>{points_available}</b> ({remaining_races} GP × 25 + {remaining_sprints} Sprint × 8)",
        status_line,
    ]
    return TelegramPost(
        post_type="title_fight",
        text="\n".join(lines),
        rich_html=None,
        disable_notification=False,
    )


def format_countdown_post(
    next_event: dict[str, Any],
    *,
    days_until: int,
    preseason_testing: dict[str, Any] | None = None,
) -> TelegramPost:
    """Format a silent Monday non-race-week countdown post."""
    name = str(next_event.get("name") or "Grand Prix")
    dates = _format_date_range(
        str(next_event.get("start_date") or ""),
        str(next_event.get("end_date") or ""),
    )
    sprint = "Yes" if next_event.get("is_sprint") else "No"
    lines = [
        f"🏁 <b>Next: {_esc(name)} in {days_until} days</b>",
        f"📅 {_esc(dates)} • Sprint: <b>{sprint}</b>",
    ]
    if preseason_testing:
        t_dates = _format_date_range(
            str(preseason_testing.get("start_date") or ""),
            str(preseason_testing.get("end_date") or ""),
        )
        lines.append(f"🔧 Pre-season testing: {_esc(t_dates)}")
    return TelegramPost(
        post_type="countdown",
        text="\n".join(lines),
        rich_html=None,
        disable_notification=True,
    )


def format_weekend_recap_post(
    *,
    gp_name: str,
    winner: str,
    pole: str | None = None,
    fastest_lap: str | None = None,
    sprint_winner: str | None = None,
    standings_leader: str | None = None,
    next_race_name: str | None = None,
    next_race_dates: str | None = None,
) -> TelegramPost:
    """Format a silent Monday post-race weekend recap."""
    lines = [
        f"📝 <b>Weekend Recap — {_esc(gp_name)}</b>",
        f"🏆 <b>Winner:</b> {_esc(winner)}",
    ]
    if pole:
        lines.append(f"⏱ <b>Pole:</b> {_esc(pole)}")
    if fastest_lap:
        lines.append(f"⚡ <b>Fastest Lap:</b> {_esc(fastest_lap)}")
    if sprint_winner:
        lines.append(f"⚡ <b>Sprint Winner:</b> {_esc(sprint_winner)}")
    if standings_leader:
        lines.append(f"👑 <b>Championship Leader:</b> {_esc(standings_leader)}")
    if next_race_name:
        nxt = f"{_esc(next_race_name)}" + (f" ({_esc(next_race_dates)})" if next_race_dates else "")
        lines.append(f"🗓 <b>Next Race:</b> {nxt}")
    return TelegramPost(
        post_type="weekend_recap",
        text="\n".join(lines),
        rich_html=None,
        disable_notification=True,
    )


def format_standings_update_reply(gp_name: str) -> TelegramPost:
    """Format the short loud reply pointing to the updated pinned standings message."""
    return TelegramPost(
        post_type="standings_update_reply",
        text=f"📊 <b>Standings updated after the {_esc(gp_name)}</b>",
        rich_html=None,
        disable_notification=False,
    )


def format_standings_and_title_reply(
    gp_name: str,
    driver_standings_data: dict[str, Any],
    season_calendar: dict[str, Any],
    *,
    current_round: int,
    after_sprint: bool = False,
) -> tuple[TelegramPost, bool]:
    """Build ONE loud reply under pinned standings combining update notice + Title Fight.

    Returns (TelegramPost, is_champion_decided).
    """
    header = f"📊 <b>Standings updated after the {_esc(gp_name)}</b>"
    tf = format_title_fight_post(
        driver_standings_data,
        season_calendar,
        current_round=current_round,
        after_sprint=after_sprint,
    )
    if tf is None:
        return (
            TelegramPost(
                post_type="standings_update_reply",
                text=header,
                rich_html=None,
                disable_notification=False,
            ),
            False,
        )

    is_decided = "Title decided!" in tf.text
    combined_text = f"{header}\n\n{tf.text}"
    return (
        TelegramPost(
            post_type="standings_update_reply",
            text=combined_text,
            rich_html=None,
            disable_notification=False,
        ),
        is_decided,
    )


def format_qualifying_split_posts(
    qualifying_data: dict[str, Any],
    *,
    is_sprint_quali: bool = False,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format qualifying/sprint qualifying as 3 separate Rich Table posts: Q1, Q2, Q3."""
    races = qualifying_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return []

    race = races[0]
    season = race.get("season", "")
    round_num = race.get("round", "")
    race_name = race.get("raceName", "Grand Prix")
    results: list[dict[str, Any]] = (
        race.get("QualifyingResults") or race.get("SprintQualifyingResults") or []
    )
    if not results:
        return []

    prefix = "SQ" if is_sprint_quali else "Q"
    type_prefix = "sprint_qualifying_sq" if is_sprint_quali else "qualifying_q"

    q1_items: list[dict[str, Any]] = []
    q2_items: list[dict[str, Any]] = []
    q3_items: list[dict[str, Any]] = []

    for item in results:
        pos_raw = str(item.get("position") or "")
        pos_int = int(pos_raw) if pos_raw.isdigit() else 99
        if pos_int <= 10:
            q3_items.append(item)
        elif pos_int <= 15:
            q2_items.append(item)
        else:
            q1_items.append(item)

    posts: list[TelegramPost] = []

    def _build_segment(
        seg_num: int,
        title_suffix: str,
        items: list[dict[str, Any]],
        time_key: str,
        highlight_pole: bool = False,
    ) -> TelegramPost | None:
        if not items:
            return None
        pre_rows: list[list[str]] = []
        rich_rows: list[list[str]] = []
        for idx, it in enumerate(items):
            pos = str(it.get("position", "-"))
            drv_code = _format_driver_code(it.get("Driver", {}))
            drv_full = _format_driver_full_name(it.get("Driver", {}))
            team = _short_team_name(str(it.get("Constructor", {}).get("name", "Unknown")))
            t_val = str(
                it.get(time_key)
                or it.get(f"S{time_key}")
                or it.get("Q2")
                or it.get("Q1")
                or "No time"
            ).strip() or "No time"
            pre_rows.append([pos, drv_code, team, t_val])
            drv_display = f"🏁 {drv_full}" if (highlight_pole and idx == 0) else drv_full
            rich_rows.append([pos, drv_display, team, t_val])

        seg_label = f"{prefix}{seg_num} — {title_suffix}"
        hdr, sep, row_lines = _format_table(["#", "Drv", "Team", f"{prefix}{seg_num}"], pre_rows, right_align={0})
        blocks: list[_Block] = [
            _TextBlock(f"⏱ <b>{_esc(season)} {_esc(race_name)} — {seg_label}</b> (Round {_esc(round_num)})"),
            _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=row_lines),
        ]
        rich_parts = [
            f"<h1>⏱ {_esc(season)} {_esc(race_name)} — {seg_label}</h1>",
            _render_rich_table(["Pos", "Driver", "Team", f"{prefix}{seg_num}"], rich_rows),
        ]
        if highlight_pole and items:
            pole_drv = _format_driver_full_name(items[0].get("Driver", {}))
            pole_t = str(items[0].get(time_key) or items[0].get(f"S{time_key}") or items[0].get("Q2") or items[0].get("Q1") or "")
            pole_line = f"🏁 <b>Pole:</b> {_esc(pole_drv)}" + (f" ({_esc(pole_t)})" if pole_t else "")
            blocks.append(_TextBlock(pole_line))
            rich_parts.append(f"<p>{pole_line}</p>")

        return _split_blocks(
            blocks,
            post_type=f"{type_prefix}{seg_num}",
            rich_html="\n".join(rich_parts),
            disable_notification=(seg_num != 3),  # Q1/Q2 & SQ1/SQ2 SILENT; Q3 & SQ3 LOUD
            max_length=max_length,
        )[0]

    for seg_post in (
        _build_segment(1, "knocked out", q1_items, "Q1", highlight_pole=False),
        _build_segment(2, "knocked out", q2_items, "Q2", highlight_pole=False),
        _build_segment(3, "top 10", q3_items, "Q3", highlight_pole=True),
    ):
        if seg_post is not None:
            posts.append(seg_post)
    return posts


def format_monday_post(
    *,
    recap_post: TelegramPost | None = None,
    countdown_post: TelegramPost | None = None,
) -> TelegramPost | None:
    """Combine Monday Weekend Recap + Next Race Countdown into ONE silent post."""
    parts = [p.text for p in (recap_post, countdown_post) if p is not None]
    if not parts:
        return None
    post_type = "monday_recap_countdown" if (recap_post and countdown_post) else (
        recap_post.post_type if recap_post else countdown_post.post_type  # type: ignore[union-attr]
    )
    return TelegramPost(
        post_type=post_type,
        text="\n\n".join(parts),
        rich_html=None,
        disable_notification=True,
    )


def format_practice_results_post(
    gp_name: str,
    session_label: str,
    rows: list[dict[str, Any]],
) -> TelegramPost | None:
    """Format FP1/FP2/FP3 results from OpenF1 as a SILENT Rich Table + <pre> fallback."""
    if not rows:
        return None

    rich_rows: list[list[str]] = []
    pre_rows: list[list[str]] = []
    for r in rows:
        pos = str(r["pos"])
        drv = str(r["driver"])
        code = str(r.get("code") or drv[:3].upper())
        team = _short_team_name(str(r.get("team") or "Unknown"))
        best = str(r["best_lap"])
        gap = str(r["gap"])
        laps = str(r["laps"])
        rich_rows.append([pos, drv, team, best, gap, laps])
        pre_rows.append([pos, code, team, best if pos == "1" else gap, laps])

    hdr, sep, pre_lines = _format_table(["#", "Drv", "Team", "Time/Gap", "L"], pre_rows, right_align={0, 4})
    blocks: list[_Block] = [
        _TextBlock(f"🏎 <b>{_esc(gp_name)} — {_esc(session_label)} Results</b>"),
        _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=pre_lines),
    ]
    rich_html = "\n".join(
        [
            f"<h1>🏎 {_esc(gp_name)} — {_esc(session_label)} Results</h1>",
            _render_rich_table(["Pos", "Driver", "Team", "Best Lap", "Gap", "Laps"], rich_rows),
        ]
    )
    return _split_blocks(
        blocks,
        post_type="practice_result",
        rich_html=rich_html,
        disable_notification=True,
    )[0]


def format_session_recap_post(
    gp_name: str,
    session_label: str,
    notable_events: list[dict[str, Any]],
    *,
    deleted_lap_rows: list[list[str]] | None = None,
) -> TelegramPost | None:
    """Format a compact SILENT Race Control recap + optional Deleted Laps table."""
    if not notable_events and not deleted_lap_rows:
        return None

    lines = [f"🚩 <b>{_esc(gp_name)} — {_esc(session_label)} Recap</b>"]
    rich_parts = [f"<h1>🚩 {_esc(gp_name)} — {_esc(session_label)} Recap</h1>"]

    if notable_events:
        rich_items: list[str] = []
        for ev in notable_events[:12]:
            prefix_parts: list[str] = []
            if ev.get("lap"):
                prefix_parts.append(f"Lap {ev['lap']}")
            if ev.get("date"):
                dt_utc, has_t = _parse_iso_utc(ev["date"])
                if dt_utc and has_t:
                    prefix_parts.append(dt_utc.astimezone(EAT_TZ).strftime("%H:%M EAT"))
            tag = f"<b>{_esc(' · '.join(prefix_parts))}:</b> " if prefix_parts else ""
            lines.append(f"• {tag}{_esc(ev['message'])}")
            rich_items.append(f"<li>{tag}{_esc(ev['message'])}</li>")
        rich_parts.append("<ul>\n" + "\n".join(rich_items) + "\n</ul>")

    if deleted_lap_rows:
        lines.append("\n<b>Deleted laps</b>")
        for r in deleted_lap_rows[:10]:
            lines.append(f"• {_esc(r[0])} {_esc(r[1])} — {_esc(r[4])} ({_esc(r[3])})")
        rich_parts.append("<h2>Deleted laps</h2>")
        rich_parts.append(_render_rich_table(["Car", "Driver", "Lap", "Turn", "Time Deleted"], deleted_lap_rows))

    return TelegramPost(
        post_type="session_recap",
        text="\n".join(lines),
        rich_html="\n".join(rich_parts) if deleted_lap_rows else None,
        disable_notification=True,
    )


def format_strategy_and_pit_post(
    gp_name: str,
    *,
    is_sprint: bool = False,
    strategy_summary: dict[str, Any],
) -> TelegramPost | None:
    """Format a SILENT Rich Table of tyre strategies, pit counts, and fastest pit stop."""
    rows = strategy_summary.get("rows") or []
    fastest_pit = strategy_summary.get("fastest_pit")
    if not rows and not fastest_pit:
        return None

    sess = "Sprint" if is_sprint else "Race"
    rich_rows: list[list[str]] = []
    pre_rows: list[list[str]] = []
    for r in rows:
        drv = str(r["driver"]) + (" *" if r.get("unusual") else "")
        code = str(r.get("code") or drv[:3].upper())
        strat = str(r["strategy"])
        stops = str(r["stops"])
        rich_rows.append([drv, strat, stops])
        pre_rows.append([code, strat.replace(" → ", "-"), stops])

    pit_line = ""
    if fastest_pit:
        lap_note = f" (Lap {fastest_pit['lap']})" if fastest_pit.get("lap") else ""
        pit_line = (
            f"🔧 <b>Fastest Pit Stop:</b> {_esc(fastest_pit['driver'])} "
            f"({_esc(_short_team_name(str(fastest_pit.get('team', ''))))}) — "
            f"{fastest_pit['duration']:.2f}s{lap_note}"
        )

    blocks: list[_Block] = [_TextBlock(f"🛞 <b>{_esc(gp_name)} — {sess} Tyre Strategy &amp; Pit Stops</b>")]
    rich_parts = [f"<h1>🛞 {_esc(gp_name)} — {sess} Tyre Strategy &amp; Pit Stops</h1>"]

    if rows:
        hdr, sep, pre_lines = _format_table(["Drv", "Strategy", "P"], pre_rows, right_align={2})
        blocks.append(_TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=pre_lines))
        rich_parts.append(_render_rich_table(["Driver", "Strategy (Laps)", "Stops"], rich_rows))
        if any(r.get("unusual") for r in rows):
            blocks.append(_TextBlock("<i>* Unusual strategy outside top 10</i>"))
            rich_parts.append("<p><i>* Unusual strategy outside top 10</i></p>")

    if pit_line:
        blocks.append(_TextBlock(pit_line))
        rich_parts.append(f"<p>{pit_line}</p>")

    return _split_blocks(
        blocks,
        post_type="tyre_strategy",
        rich_html="\n".join(rich_parts),
        disable_notification=True,
    )[0]


def format_testing_day_post(
    day_num: int,
    rows: list[dict[str, Any]],
    *,
    season: str = "",
    is_final_day: bool = False,
    overall_rows: list[dict[str, Any]] | None = None,
) -> TelegramPost | None:
    """Format a LOUD Pre-Season Testing day summary Rich Table from OpenF1."""
    if not rows:
        return None

    rich_rows: list[list[str]] = []
    pre_rows: list[list[str]] = []
    for r in rows:
        pos = str(r["pos"])
        drv = str(r["driver"])
        code = str(r.get("code") or drv[:3].upper())
        team = _short_team_name(str(r.get("team") or "Unknown"))
        best = str(r["best_lap"])
        laps = str(r["laps"])
        rich_rows.append([pos, drv, team, best, laps])
        pre_rows.append([pos, code, team, best, laps])

    title = f"🧪 Testing day {day_num} complete" + (f" ({season})" if season else "")
    hdr, sep, pre_lines = _format_table(["#", "Drv", "Team", "Best", "L"], pre_rows, right_align={0, 4})
    blocks: list[_Block] = [
        _TextBlock(f"<b>{_esc(title)}</b>"),
        _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=pre_lines),
    ]
    rich_parts = [
        f"<h1>{_esc(title)}</h1>",
        _render_rich_table(["Pos", "Driver", "Team", "Best Lap", "Laps"], rich_rows),
    ]

    if is_final_day and overall_rows:
        ov_rich = [[str(r["pos"]), str(r["driver"]), _short_team_name(str(r.get("team", ""))), str(r["best_lap"]), str(r["laps"])] for r in overall_rows[:10]]
        rich_parts.append("<h2>Overall Testing Summary (Top 10)</h2>")
        rich_parts.append(_render_rich_table(["Pos", "Driver", "Team", "Best Lap", "Total Laps"], ov_rich))
        blocks.append(_TextBlock("<b>Overall Testing Summary complete.</b>"))

    return _split_blocks(
        blocks,
        post_type="testing_day",
        rich_html="\n".join(rich_parts),
        disable_notification=False,  # LOUD
    )[0]


def format_bot_status_alert(error_type: str, step: str, run_url: str | None = None) -> TelegramPost:
    """Format a short SILENT error status alert (never includes secrets or tracebacks)."""
    text = f"🛠 <b>Bot status:</b> {_esc(error_type)} in {_esc(step)}"
    if run_url:
        text += f"\n{_esc(run_url)}"
    return TelegramPost(
        post_type="bot_status",
        text=text,
        rich_html=None,
        disable_notification=True,
    )


def format_weekly_health_post(
    health_stats: dict[str, Any],
    source_status: dict[str, dict[str, Any]],
) -> TelegramPost:
    """Format the SILENT Monday 09:00 EAT weekly bot health summary."""
    runs = int(health_stats.get("runs") or 0)
    loud = int(health_stats.get("posts_loud") or 0)
    silent = int(health_stats.get("posts_silent") or 0)
    errors = int(health_stats.get("errors") or 0)

    lines = [
        "🩺 <b>Weekly Bot Health (Last 7 Days)</b>",
        f"• Runs: <b>{runs}</b> | Posts: <b>{loud + silent}</b> ({loud} loud, {silent} silent) | Errors: <b>{errors}</b>",
    ]
    sources = [("jolpica", "Jolpica"), ("openf1", "OpenF1"), ("fia", "FIA"), ("youtube", "YouTube"), ("telegram", "Telegram")]
    status_parts: list[str] = []
    for key, label in sources:
        st = source_status.get(key) or {"ok": True}
        if st.get("ok", True):
            status_parts.append(f"{label}: ok")
        else:
            since = st.get("since", "unknown")
            status_parts.append(f"{label}: failing since {since}")
    lines.append("• Sources: " + " | ".join(_esc(p) for p in status_parts))

    return TelegramPost(
        post_type="weekly_health",
        text="\n".join(lines),
        rich_html=None,
        disable_notification=True,
    )
