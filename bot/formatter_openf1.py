"""OpenF1 practice/recap/strategy/testing and bot health post formatters."""

from __future__ import annotations

from typing import Any

from bot.formatter_base import (
    EAT_TZ,
    TelegramPost,
    _Block,
    _esc,
    _format_table,
    _full_team_name,
    _parse_iso_utc,
    _render_rich_table,
    _short_team_name,
    _split_blocks,
    _TableBlock,
    _TextBlock,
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
        raw_team = str(r.get("team") or "Unknown")
        team_short = _short_team_name(raw_team)
        team_full = _full_team_name(raw_team)
        best = str(r["best_lap"])
        gap = str(r["gap"])
        laps = str(r["laps"])
        rich_rows.append([pos, drv, team_full, best, gap, laps])
        pre_rows.append([pos, code, team_short, best if pos == "1" else gap, laps])

    hdr, sep, pre_lines = _format_table(
        ["#", "Drv", "Team", "Time/Gap", "L"], pre_rows, right_align={0, 4}
    )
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
        rich_parts.append(
            _render_rich_table(["Car", "Driver", "Lap", "Turn", "Time Deleted"], deleted_lap_rows)
        )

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

    blocks: list[_Block] = [
        _TextBlock(f"🛞 <b>{_esc(gp_name)} — {sess} Tyre Strategy &amp; Pit Stops</b>")
    ]
    rich_parts = [f"<h1>🛞 {_esc(gp_name)} — {sess} Tyre Strategy &amp; Pit Stops</h1>"]

    if rows:
        hdr, sep, pre_lines = _format_table(["Drv", "Strategy", "P"], pre_rows, right_align={2})
        blocks.append(
            _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=pre_lines)
        )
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
        raw_team = str(r.get("team") or "Unknown")
        team_short = _short_team_name(raw_team)
        team_full = _full_team_name(raw_team)
        best = str(r["best_lap"])
        laps = str(r["laps"])
        rich_rows.append([pos, drv, team_full, best, laps])
        pre_rows.append([pos, code, team_short, best, laps])

    title = f"🧪 Testing day {day_num} complete" + (f" ({season})" if season else "")
    hdr, sep, pre_lines = _format_table(
        ["#", "Drv", "Team", "Best", "L"], pre_rows, right_align={0, 4}
    )
    blocks: list[_Block] = [
        _TextBlock(f"<b>{_esc(title)}</b>"),
        _TableBlock(heading_html="", header_line=hdr, separator_line=sep, row_lines=pre_lines),
    ]
    rich_parts = [
        f"<h1>{_esc(title)}</h1>",
        _render_rich_table(["Pos", "Driver", "Team", "Best Lap", "Laps"], rich_rows),
    ]

    if is_final_day and overall_rows:
        ov_rich = [
            [
                str(r["pos"]),
                str(r["driver"]),
                _full_team_name(str(r.get("team", ""))),
                str(r["best_lap"]),
                str(r["laps"]),
            ]
            for r in overall_rows[:10]
        ]
        rich_parts.append("<h2>Overall Testing Summary (Top 10)</h2>")
        rich_parts.append(
            _render_rich_table(["Pos", "Driver", "Team", "Best Lap", "Total Laps"], ov_rich)
        )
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
        (
            f"• Runs: <b>{runs}</b> | Posts: <b>{loud + silent}</b> "
            f"({loud} loud, {silent} silent) | Errors: <b>{errors}</b>"
        ),
    ]
    sources = [
        ("jolpica", "Jolpica"),
        ("openf1", "OpenF1"),
        ("fia", "FIA"),
        ("youtube", "YouTube"),
        ("telegram", "Telegram"),
    ]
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
