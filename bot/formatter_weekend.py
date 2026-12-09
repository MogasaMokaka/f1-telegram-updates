"""Race-weekend, live session, recap, and title-fight post formatters."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from bot.formatter_base import (
    EAT_TZ,
    MAX_TELEGRAM_MESSAGE_LENGTH,
    SESSION_FULL_LABELS,
    SESSION_LABELS,
    TelegramPost,
    _as_normalized_calendar,
    _Block,
    _esc,
    _format_date_range,
    _format_driver_code,
    _format_driver_full_name,
    _format_table,
    _full_team_name,
    _parse_iso_utc,
    _render_rich_table,
    _short_team_name,
    _split_blocks,
    _TableBlock,
    _TextBlock,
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
    """Format a silent live-countdown status message while LIVE (with est. laps)."""
    sess_label = SESSION_FULL_LABELS.get(session_key, session_key)
    if est_lap is not None and total_laps is not None and minutes_in is not None:
        m_in = max(0, int(minutes_in))
        line1 = (
            f"🟢 <b>{_esc(sess_label)} LIVE</b> · "
            f"~Lap {int(est_lap)}/{int(total_laps)} (est.) · {m_in} min in"
        )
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

    round_line = (
        f"Round {round_num} of {total_rounds}" if round_num is not None else "Special Event"
    )
    info_lines = [
        f"🏁 <b>Race Week Preview: {_esc(season)} {_esc(name)}</b>",
        f"📍 {_esc(circuit)}" + (f" ({_esc(location_str)})" if location_str else "")
        if circuit
        else f"📍 {_esc(location_str)}",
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
        note = (
            f"Official FIA grid ({fia_doc_title})"
            if fia_doc_title
            else "Official FIA Starting Grid"
        )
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
            raw_team = str(item.get("Constructor", {}).get("name", "Unknown"))
            team_short = _short_team_name(raw_team)
            team_full = _full_team_name(raw_team)
            rich_rows.append([pos, drv_full, team_full])
            pre_rows.append([pos, drv_code, team_short])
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
    """Compute and format championship title fight status from standings and calendar."""
    lists = (
        driver_standings_data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    )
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
    # After a Sprint on the current round, the current round's GP is still remaining.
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
        (
            f"Points still available: <b>{points_available}</b> "
            f"({remaining_races} GP × 25 + {remaining_sprints} Sprint × 8)"
        ),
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
            raw_team = str(it.get("Constructor", {}).get("name", "Unknown"))
            team_short = _short_team_name(raw_team)
            team_full = _full_team_name(raw_team)
            t_val = (
                str(
                    it.get(time_key)
                    or it.get(f"S{time_key}")
                    or it.get("Q2")
                    or it.get("Q1")
                    or "No time"
                ).strip()
                or "No time"
            )
            pre_rows.append([pos, drv_code, team_short, t_val])
            drv_display = f"🏁 {drv_full}" if (highlight_pole and idx == 0) else drv_full
            rich_rows.append([pos, drv_display, team_full, t_val])

        seg_label = f"{prefix}{seg_num} — {title_suffix}"
        hdr, sep, row_lines = _format_table(
            ["#", "Drv", "Team", f"{prefix}{seg_num}"], pre_rows, right_align={0}
        )
        blocks: list[_Block] = [
            _TextBlock(
                f"⏱ <b>{_esc(season)} {_esc(race_name)} — {seg_label}</b> (Round {_esc(round_num)})"
            ),
            _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=row_lines),
        ]
        rich_parts = [
            f"<h1>⏱ {_esc(season)} {_esc(race_name)} — {seg_label}</h1>",
            _render_rich_table(["Pos", "Driver", "Team", f"{prefix}{seg_num}"], rich_rows),
        ]
        if highlight_pole and items:
            pole_drv = _format_driver_full_name(items[0].get("Driver", {}))
            pole_t = str(
                items[0].get(time_key)
                or items[0].get(f"S{time_key}")
                or items[0].get("Q2")
                or items[0].get("Q1")
                or ""
            )
            pole_line = f"🏁 <b>Pole:</b> {_esc(pole_drv)}" + (
                f" ({_esc(pole_t)})" if pole_t else ""
            )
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
    post_type = (
        "monday_recap_countdown"
        if (recap_post and countdown_post)
        else (
            recap_post.post_type if recap_post else countdown_post.post_type  # type: ignore[union-attr]
        )
    )
    return TelegramPost(
        post_type=post_type,
        text="\n\n".join(parts),
        rich_html=None,
        disable_notification=True,
    )
