"""Telegram HTML & Rich Message post formatters for F1 updates."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bot.formatter_base import (
    DNF_POSITION_CODES as DNF_POSITION_CODES,
)
from bot.formatter_base import (
    EAT_TZ as EAT_TZ,
)
from bot.formatter_base import (
    MAX_PRE_LINE_WIDTH as MAX_PRE_LINE_WIDTH,
)
from bot.formatter_base import (
    MAX_TEAM_NAME_LENGTH as MAX_TEAM_NAME_LENGTH,
)
from bot.formatter_base import (
    MAX_TELEGRAM_MESSAGE_LENGTH as MAX_TELEGRAM_MESSAGE_LENGTH,
)
from bot.formatter_base import (
    PODIUM_MEDALS as PODIUM_MEDALS,
)
from bot.formatter_base import (
    QUIET_HOURS_LOUD_EXEMPT_TYPES as QUIET_HOURS_LOUD_EXEMPT_TYPES,
)
from bot.formatter_base import (
    SESSION_FULL_LABELS as SESSION_FULL_LABELS,
)
from bot.formatter_base import (
    SESSION_LABELS as SESSION_LABELS,
)
from bot.formatter_base import (
    STICKER_CHECKERED_FLAG as STICKER_CHECKERED_FLAG,
)
from bot.formatter_base import (
    STICKER_SET_NAME as STICKER_SET_NAME,
)
from bot.formatter_base import (
    STICKER_TROPHY as STICKER_TROPHY,
)
from bot.formatter_base import (
    TEAM_SHORT_NAMES as TEAM_SHORT_NAMES,
)
from bot.formatter_base import (
    UTC_TZ as UTC_TZ,
)
from bot.formatter_base import (
    TelegramPost as TelegramPost,
)
from bot.formatter_base import (
    _as_normalized_calendar as _as_normalized_calendar,
)
from bot.formatter_base import (
    _Block as _Block,
)
from bot.formatter_base import (
    _compute_movers as _compute_movers,
)
from bot.formatter_base import (
    _esc as _esc,
)
from bot.formatter_base import (
    _event_end_utc as _event_end_utc,
)
from bot.formatter_base import (
    _format_date_range as _format_date_range,
)
from bot.formatter_base import (
    _format_driver_code as _format_driver_code,
)
from bot.formatter_base import (
    _format_driver_full_name as _format_driver_full_name,
)
from bot.formatter_base import (
    _format_movers_html as _format_movers_html,
)
from bot.formatter_base import (
    _format_result_status as _format_result_status,
)
from bot.formatter_base import (
    _format_table as _format_table,
)
from bot.formatter_base import (
    _full_team_name as _full_team_name,
)
from bot.formatter_base import (
    _parse_iso_utc as _parse_iso_utc,
)
from bot.formatter_base import (
    _render_rich_table as _render_rich_table,
)
from bot.formatter_base import (
    _short_gp_name as _short_gp_name,
)
from bot.formatter_base import (
    _short_team_name as _short_team_name,
)
from bot.formatter_base import (
    _split_blocks as _split_blocks,
)
from bot.formatter_base import (
    _TableBlock as _TableBlock,
)
from bot.formatter_base import (
    _TextBlock as _TextBlock,
)
from bot.formatter_base import (
    apply_quiet_hours as apply_quiet_hours,
)
from bot.formatter_base import (
    is_quiet_hours_eat as is_quiet_hours_eat,
)
from bot.formatter_openf1 import (
    format_bot_status_alert as format_bot_status_alert,
)
from bot.formatter_openf1 import (
    format_practice_results_post as format_practice_results_post,
)
from bot.formatter_openf1 import (
    format_session_recap_post as format_session_recap_post,
)
from bot.formatter_openf1 import (
    format_strategy_and_pit_post as format_strategy_and_pit_post,
)
from bot.formatter_openf1 import (
    format_testing_day_post as format_testing_day_post,
)
from bot.formatter_openf1 import (
    format_weekly_health_post as format_weekly_health_post,
)
from bot.formatter_weekend import (
    format_countdown_post as format_countdown_post,
)
from bot.formatter_weekend import (
    format_monday_post as format_monday_post,
)
from bot.formatter_weekend import (
    format_qualifying_split_posts as format_qualifying_split_posts,
)
from bot.formatter_weekend import (
    format_race_week_preview_post as format_race_week_preview_post,
)
from bot.formatter_weekend import (
    format_session_finished_post as format_session_finished_post,
)
from bot.formatter_weekend import (
    format_session_live_post as format_session_live_post,
)
from bot.formatter_weekend import (
    format_session_reminder_post as format_session_reminder_post,
)
from bot.formatter_weekend import (
    format_standings_and_title_reply as format_standings_and_title_reply,
)
from bot.formatter_weekend import (
    format_standings_update_reply as format_standings_update_reply,
)
from bot.formatter_weekend import (
    format_starting_grid_post as format_starting_grid_post,
)
from bot.formatter_weekend import (
    format_title_fight_post as format_title_fight_post,
)
from bot.formatter_weekend import (
    format_weather_post as format_weather_post,
)
from bot.formatter_weekend import (
    format_weekend_recap_post as format_weekend_recap_post,
)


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
                rich_html=(
                    "<h1>🏁 Latest F1 Race Results</h1>\n<p>No race results available yet.</p>"
                ),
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
        team_full = _full_team_name(team_raw)
        result_str = _format_result_status(item, winner_laps)
        pre_rows.append([pos, driver_code, team_short, result_str])
        rich_rows.append([pos, driver_full, team_full, result_str])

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
    for medal, item in zip(PODIUM_MEDALS, results[:3], strict=False):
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
    constructor_entries: list[dict[str, Any]] = (
        c_lists[0].get("ConstructorStandings", []) if c_lists else []
    )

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
            team_full = _full_team_name(raw_team)
            pts = str(entry.get("points", "0"))
            wins = str(entry.get("wins", "0"))
            d_pre_rows.append([pos, driver_code, team_short, pts, wins])
            d_rich_rows.append([pos, driver_full, team_full, pts, wins])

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
            raw_team = str(entry.get("Constructor", {}).get("name", "Unknown"))
            team_short = _short_team_name(raw_team)
            team_full = _full_team_name(raw_team)
            pts = str(entry.get("points", "0"))
            wins = str(entry.get("wins", "0"))
            c_pre_rows.append([pos, team_short, pts, wins])
            c_rich_rows.append([pos, team_full, pts, wins])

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
        rich_parts.append(
            "<h2>Constructors' Championship</h2>\n<p>No standings data available.</p>"
        )

    blocks.append(_TextBlock(f"<i>Data as of {_esc(date_str)}</i>"))
    rich_parts.append(f"<p><i>Data as of {_esc(date_str)}</i></p>")

    return _split_blocks(
        blocks,
        post_type="standings",
        rich_html="\n".join(rich_parts),
        max_length=max_length,
    )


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
                rich_html=(
                    f"<h1>🏁 The {_esc(current_season or 'current')} F1 season is over.</h1>\n"
                    f"<p>{body}</p>"
                ),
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
            session_rows_rich.append(
                [dt_utc.strftime("%a %d %b"), label, f"{utc_str} UTC", f"{eat_str} EAT"]
            )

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
        msg = (
            f"The {_esc(season)} F1 calendar is not yet published."
            if season
            else "Calendar not yet published."
        )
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
    results: list[dict[str, Any]] = (
        race.get("QualifyingResults") or race.get("SprintQualifyingResults") or []
    )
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
        raw_team = str(item.get("Constructor", {}).get("name", "Unknown"))
        team_short = _short_team_name(raw_team)
        team_full = _full_team_name(raw_team)
        q1 = str(item.get("Q1") or item.get("SQ1") or "—").strip() or "—"
        q2 = str(item.get("Q2") or item.get("SQ2") or "—").strip() or "—"
        q3 = str(item.get("Q3") or item.get("SQ3") or "—").strip() or "—"
        best = q3 if q3 != "—" else (q2 if q2 != "—" else q1)
        pre_rows.append([pos, driver_code, team_short, best])
        rich_rows.append([pos, driver_full, team_full, q1, q2, q3])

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
    pole_line = f"🏁 <b>Pole:</b> {_esc(pole_driver)}" + (
        f" ({_esc(pole_time)})" if pole_time else ""
    )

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
        raw_team = str(item.get("Constructor", {}).get("name", "Unknown"))
        team_short = _short_team_name(raw_team)
        team_full = _full_team_name(raw_team)
        result_str = _format_result_status(item, winner_laps)
        pts = str(item.get("points", "0"))
        pre_rows.append([pos, driver_code, team_short, result_str])
        rich_rows.append([pos, driver_full, team_full, result_str, pts])

    podium_parts = [
        f"{medal} {_esc(_format_driver_full_name(item.get('Driver', {})))}"
        for medal, item in zip(PODIUM_MEDALS, results[:3], strict=False)
    ]
    podium_line = "  ".join(podium_parts)
    movers_html = _format_movers_html(results)

    hdr, sep, row_lines = _format_table(
        ["#", "Drv", "Team", "Time/Status"], pre_rows, right_align={0}
    )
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
