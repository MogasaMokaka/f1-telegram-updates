"""Telegram HTML post formatters for F1 updates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import html
from typing import Any
from zoneinfo import ZoneInfo

MAX_TELEGRAM_MESSAGE_LENGTH = 4095
MAX_PRE_LINE_WIDTH = 34
MAX_TEAM_NAME_LENGTH = 12
EAT_TZ = ZoneInfo("Africa/Dar_es_Salaam")
UTC_TZ = timezone.utc

JOLPICA_SITE_URL = "https://jolpi.ca"
F1_RESULTS_URL = "https://www.formula1.com/en/results"
F1_SCHEDULE_URL = "https://www.formula1.com/en/racing"

SESSION_LABELS: list[tuple[str, str]] = [
    ("FirstPractice", "FP1"),
    ("SecondPractice", "FP2"),
    ("ThirdPractice", "FP3"),
    ("SprintQualifying", "Sprint Q"),
    ("Sprint", "Sprint"),
    ("Qualifying", "Quali"),
]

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


@dataclass(frozen=True)
class InlineButton:
    """Represents a Telegram inline URL button."""

    text: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return {"text": self.text, "url": self.url}


@dataclass(frozen=True)
class TelegramPost:
    """A single formatted Telegram HTML message and its inline URL buttons."""

    post_type: str
    text: str
    buttons: list[InlineButton]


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
    """Escape text for Telegram HTML parse_mode."""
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

    # If the table still exceeds max_width, trim the rightmost column cleanly.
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
    buttons: list[InlineButton],
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Assemble blocks into one or more TelegramPosts, never cutting mid-table."""
    rendered_all = "\n\n".join(
        block.html_text if isinstance(block, _TextBlock) else block.render()
        for block in blocks
        if (block.html_text if isinstance(block, _TextBlock) else True)
    )
    if len(rendered_all) <= max_length:
        return [TelegramPost(post_type=post_type, text=rendered_all, buttons=list(buttons))]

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
        return [TelegramPost(post_type=post_type, text=chunks[0], buttons=list(buttons))]

    posts: list[TelegramPost] = []
    for idx, chunk in enumerate(chunks, start=1):
        labeled = f"{chunk}\n\n<i>(Part {idx}/{total_parts})</i>"
        posts.append(TelegramPost(post_type=post_type, text=labeled, buttons=list(buttons)))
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


def format_race_result_post(
    race_results_data: dict[str, Any],
    *,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format the latest race results as Telegram HTML post(s)."""
    mrdata = race_results_data.get("MRData", {})
    races = mrdata.get("RaceTable", {}).get("Races", [])

    buttons = [
        InlineButton("Data: Jolpica", JOLPICA_SITE_URL),
        InlineButton("F1 Results", F1_RESULTS_URL),
    ]

    if not races:
        return [
            TelegramPost(
                post_type="race_result",
                text="🏁 <b>Latest F1 Race Results</b>\n\nNo race results available yet.",
                buttons=buttons,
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

    rows: list[list[str]] = []
    fastest_lap_info: tuple[str, str, str] | None = None

    for item in results:
        pos = str(item.get("position", "-"))
        driver_code = _format_driver_code(item.get("Driver", {}))
        driver_full = _format_driver_full_name(item.get("Driver", {}))
        team_short = _short_team_name(str(item.get("Constructor", {}).get("name", "Unknown")))
        result_str = _format_result_status(item, winner_laps)
        rows.append([pos, driver_code, team_short, result_str])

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
    if circuit_name:
        circuit_line = f"{_esc(circuit_name)}"
        if location_str:
            circuit_line += f" ({_esc(location_str)})"
        header_lines.append(circuit_line)

    hdr, sep, row_lines = _format_table(
        ["#", "Drv", "Team", "Time/Status"],
        rows,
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
    if podium_parts:
        blocks.append(_TextBlock("  ".join(podium_parts)))

    if fastest_lap_info:
        fl_driver, fl_time, fl_lap = fastest_lap_info
        lap_note = f" (Lap {_esc(fl_lap)})" if fl_lap else ""
        blocks.append(
            _TextBlock(f"⚡ <b>Fastest Lap:</b> {_esc(fl_driver)} — {_esc(fl_time)}{lap_note}")
        )

    return _split_blocks(
        blocks,
        post_type="race_result",
        buttons=buttons,
        max_length=max_length,
    )


def format_standings_post(
    driver_standings_data: dict[str, Any],
    constructor_standings_data: dict[str, Any],
    *,
    as_of_date: str | None = None,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format driver and constructor championship standings as Telegram HTML post(s)."""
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

    buttons = [
        InlineButton("Data: Jolpica", JOLPICA_SITE_URL),
        InlineButton("F1 Standings", F1_RESULTS_URL),
    ]

    date_str = as_of_date or datetime.now(UTC_TZ).strftime("%Y-%m-%d")
    title = f"🏆 <b>{_esc(season)} F1 Championship Standings — Round {_esc(round_num)}</b>"

    driver_entries: list[dict[str, Any]] = d_lists[0].get("DriverStandings", []) if d_lists else []
    constructor_entries: list[dict[str, Any]] = c_lists[0].get("ConstructorStandings", []) if c_lists else []

    blocks: list[_Block] = [_TextBlock(title)]

    if driver_entries:
        driver_rows: list[list[str]] = []
        for entry in driver_entries:
            pos = str(entry.get("position") or entry.get("positionText") or "-")
            driver_code = _format_driver_code(entry.get("Driver", {}))
            constructors = entry.get("Constructors") or []
            raw_team = str(constructors[-1].get("name", "Unknown")) if constructors else "Unknown"
            team_short = _short_team_name(raw_team)
            pts = str(entry.get("points", "0"))
            wins = str(entry.get("wins", "0"))
            driver_rows.append([pos, driver_code, team_short, pts, wins])

        d_hdr, d_sep, d_rows = _format_table(
            ["#", "Drv", "Team", "Pts", "W"],
            driver_rows,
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
    else:
        blocks.append(_TextBlock("<b>Drivers' Championship</b>\nNo standings data available."))

    if constructor_entries:
        constructor_rows: list[list[str]] = []
        for entry in constructor_entries:
            pos = str(entry.get("position") or entry.get("positionText") or "-")
            team_short = _short_team_name(str(entry.get("Constructor", {}).get("name", "Unknown")))
            pts = str(entry.get("points", "0"))
            wins = str(entry.get("wins", "0"))
            constructor_rows.append([pos, team_short, pts, wins])

        c_hdr, c_sep, c_rows = _format_table(
            ["#", "Team", "Pts", "W"],
            constructor_rows,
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
    else:
        blocks.append(_TextBlock("<b>Constructors' Championship</b>\nNo standings data available."))

    blocks.append(_TextBlock(f"<i>Data as of {_esc(date_str)}</i>"))

    return _split_blocks(
        blocks,
        post_type="standings",
        buttons=buttons,
        max_length=max_length,
    )


def _parse_session_utc(date_str: str | None, time_str: str | None) -> tuple[datetime | None, bool]:
    """Parse Jolpica date and optional time into a UTC datetime."""
    if not date_str:
        return None, False
    if time_str:
        normalized = time_str.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(f"{date_str}T{normalized}")
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC_TZ)
            return dt.astimezone(UTC_TZ), True
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(f"{date_str}T23:59:59+00:00")
        return dt.astimezone(UTC_TZ), False
    except ValueError:
        return None, False


def _collect_race_sessions(race: dict[str, Any]) -> list[tuple[datetime | None, bool, str, str]]:
    """Return sorted list of (dt_utc, has_time, label, raw_date) for a race weekend."""
    sessions: list[tuple[datetime | None, bool, str, str]] = []

    for key, label in SESSION_LABELS:
        sess = race.get(key)
        if isinstance(sess, dict) and sess.get("date"):
            dt_utc, has_time = _parse_session_utc(sess.get("date"), sess.get("time"))
            sessions.append((dt_utc, has_time, label, str(sess.get("date"))))

    if race.get("date"):
        dt_utc, has_time = _parse_session_utc(race.get("date"), race.get("time"))
        sessions.append((dt_utc, has_time, "Race", str(race.get("date"))))

    sessions.sort(key=lambda item: item[0] or datetime.max.replace(tzinfo=UTC_TZ))
    return sessions


def _format_race_weekend_blocks(race: dict[str, Any], header_prefix: str) -> list[_Block]:
    season = race.get("season", "")
    round_num = race.get("round", "")
    race_name = race.get("raceName", "Grand Prix")
    circuit = race.get("Circuit", {})
    circuit_name = circuit.get("circuitName", "")
    location = circuit.get("Location", {})
    loc_parts = [p for p in [location.get("locality"), location.get("country")] if p]
    location_str = ", ".join(loc_parts)

    header_lines = [
        f"{header_prefix}<b>{_esc(season)} {_esc(race_name)} (Round {_esc(round_num)})</b>"
    ]
    if circuit_name:
        line = f"📍 {_esc(circuit_name)}"
        if location_str:
            line += f" — {_esc(location_str)}"
        header_lines.append(line)

    sessions = _collect_race_sessions(race)
    rows: list[list[str]] = []
    for dt_utc, has_time, label, raw_date in sessions:
        if dt_utc and has_time:
            dt_eat = dt_utc.astimezone(EAT_TZ)
            date_lbl = dt_utc.strftime("%d %b")
            utc_str = dt_utc.strftime("%H:%M")
            eat_str = dt_eat.strftime("%H:%M")
            if dt_eat.date() != dt_utc.date():
                eat_str += "+1"
            rows.append([date_lbl, label, utc_str, eat_str])
        else:
            short_date = dt_utc.strftime("%d %b") if dt_utc else raw_date[:6]
            rows.append([short_date, label, "TBD", "TBD"])

    blocks: list[_Block] = [_TextBlock("\n".join(header_lines))]
    if rows:
        hdr, sep, row_lines = _format_table(
            ["Date", "Session", "UTC", "EAT"],
            rows,
        )
        blocks.append(
            _TableBlock(
                heading_html="<b>Session Schedule (EAT = UTC+3)</b>",
                header_line=hdr,
                separator_line=sep,
                row_lines=row_lines,
            )
        )
    return blocks


def format_next_race_post(
    current_schedule_data: dict[str, Any],
    next_season_schedule_data: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
    max_length: int = MAX_TELEGRAM_MESSAGE_LENGTH,
) -> list[TelegramPost]:
    """Format the next upcoming race with UTC and EAT session times."""
    now_utc = (now or datetime.now(UTC_TZ)).astimezone(UTC_TZ)
    mrdata = current_schedule_data.get("MRData", {})
    race_table = mrdata.get("RaceTable", {})
    current_season = str(race_table.get("season") or "")
    races: list[dict[str, Any]] = race_table.get("Races", [])

    buttons = [
        InlineButton("Data: Jolpica", JOLPICA_SITE_URL),
        InlineButton("F1 Schedule", F1_SCHEDULE_URL),
    ]

    next_race: dict[str, Any] | None = None
    for race in races:
        race_dt, _ = _parse_session_utc(race.get("date"), race.get("time"))
        if race_dt is not None and race_dt >= now_utc:
            next_race = race
            break

    if next_race is not None:
        blocks = _format_race_weekend_blocks(next_race, "🗓 <b>Next Race:</b> ")
        return _split_blocks(
            blocks,
            post_type="next_race",
            buttons=buttons,
            max_length=max_length,
        )

    next_season_label = str(int(current_season) + 1) if current_season.isdigit() else "next"
    season_over_header = (
        f"🏁 <b>The {_esc(current_season)} F1 season is over.</b>"
        if current_season
        else "🏁 <b>The current F1 season is over.</b>"
    )

    next_races: list[dict[str, Any]] = []
    if next_season_schedule_data:
        next_races = (
            next_season_schedule_data.get("MRData", {})
            .get("RaceTable", {})
            .get("Races", [])
        )

    if next_races:
        first_race = next_races[0]
        blocks: list[_Block] = [_TextBlock(season_over_header)]
        blocks.extend(_format_race_weekend_blocks(first_race, "🗓 <b>Next Season Opener:</b> "))
        return _split_blocks(
            blocks,
            post_type="next_race",
            buttons=buttons,
            max_length=max_length,
        )

    blocks = [
        _TextBlock(
            f"{season_over_header}\n\n"
            f"The {_esc(next_season_label)} F1 calendar is not yet published."
        )
    ]
    return _split_blocks(
        blocks,
        post_type="next_race",
        buttons=buttons,
        max_length=max_length,
    )
