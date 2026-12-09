"""Calendar diffing and rich post formatters for confirmed times and schedule changes."""

from __future__ import annotations

from typing import Any

from bot.formatter import (
    EAT_TZ,
    SESSION_FULL_LABELS,
    SESSION_LABELS,
    TelegramPost,
    _esc,
    _format_table,
    _parse_iso_utc,
    _render_rich_table,
)


def _has_timestamped_sessions(ev: dict[str, Any]) -> bool:
    if ev.get("tbc"):
        return False
    return any("T" in str(v) for v in (ev.get("sessions") or {}).values())


def _event_key(ev: dict[str, Any]) -> str:
    if ev.get("round") is not None:
        return f"r:{ev['round']}"
    return f"n:{str(ev.get('name') or '').strip().lower()}"


def diff_calendars(
    prev_cal: dict[str, Any] | None,
    new_cal: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[tuple[str, str, str, str]]]:
    """Compare two same-season calendars for newly confirmed events and changed times.

    Returns:
      - confirmed_events: events that transitioned from TBC -> real session times
      - schedule_changes: list of (gp_name, session_key, old_utc_iso, new_utc_iso)
    """
    if not prev_cal or not new_cal:
        return [], []
    if str(prev_cal.get("season") or "") != str(new_cal.get("season") or ""):
        return [], []

    prev_map = {_event_key(ev): ev for ev in prev_cal.get("events", [])}
    confirmed_events: list[dict[str, Any]] = []
    schedule_changes: list[tuple[str, str, str, str]] = []

    for new_ev in new_cal.get("events", []):
        prev_ev = prev_map.get(_event_key(new_ev))
        if prev_ev is None:
            continue

        was_confirmed = _has_timestamped_sessions(prev_ev)
        is_confirmed = _has_timestamped_sessions(new_ev)

        if not was_confirmed and is_confirmed:
            confirmed_events.append(new_ev)
            continue

        if was_confirmed and is_confirmed:
            prev_sess = prev_ev.get("sessions") or {}
            new_sess = new_ev.get("sessions") or {}
            gp_name = str(new_ev.get("name") or "Grand Prix")
            for sk, _ in SESSION_LABELS:
                old_iso = prev_sess.get(sk)
                new_iso = new_sess.get(sk)
                if not old_iso or not new_iso:
                    continue
                old_dt, old_t = _parse_iso_utc(str(old_iso))
                new_dt, new_t = _parse_iso_utc(str(new_iso))
                if old_dt and new_dt and old_t and new_t and old_dt != new_dt:
                    schedule_changes.append((gp_name, sk, str(old_iso), str(new_iso)))

    return confirmed_events, schedule_changes


def format_session_times_confirmed_post(
    confirmed_events: list[dict[str, Any]],
) -> TelegramPost | None:
    """Build ONE SILENT rich table post for newly confirmed TBC -> real session times."""
    if not confirmed_events:
        return None

    single = len(confirmed_events) == 1
    if single:
        gp_name = str(confirmed_events[0].get("name") or "Grand Prix")
        title = f"🕒 Session times confirmed: {gp_name}"
        rich_rows: list[list[str]] = []
        pre_rows: list[list[str]] = []
        sessions = confirmed_events[0].get("sessions") or {}
        for sk, short_lbl in SESSION_LABELS:
            iso_val = sessions.get(sk)
            if not iso_val:
                continue
            dt_utc, has_t = _parse_iso_utc(str(iso_val))
            if not dt_utc or not has_t:
                continue
            eat_dt = dt_utc.astimezone(EAT_TZ)
            full_lbl = SESSION_FULL_LABELS.get(sk, short_lbl)
            rich_rows.append([full_lbl, eat_dt.strftime("%a %d %b"), eat_dt.strftime("%H:%M EAT")])
            pre_rows.append([short_lbl, eat_dt.strftime("%d %b"), eat_dt.strftime("%H:%M")])
        if not rich_rows:
            return None
        hdr, sep, lines = _format_table(["Session", "Date", "EAT"], pre_rows)
        text = f"<b>{_esc(title)}</b>\n\n<pre>{hdr}\n{sep}\n" + "\n".join(lines) + "</pre>"
        rich_html = f"<h1>{_esc(title)}</h1>\n" + _render_rich_table(
            ["Session", "Date", "Time (EAT)"], rich_rows
        )
        return TelegramPost(
            post_type="session_times_confirmed",
            text=text[:4090],
            rich_html=rich_html[:30000],
            disable_notification=True,
        )

    title = f"🕒 Session times confirmed ({len(confirmed_events)} Grands Prix)"
    rich_rows = []
    pre_rows = []
    for ev in confirmed_events:
        gp_name = str(ev.get("name") or "Grand Prix")
        gp_short = gp_name.replace(" Grand Prix", "")[:11]
        sessions = ev.get("sessions") or {}
        for sk, short_lbl in SESSION_LABELS:
            iso_val = sessions.get(sk)
            if not iso_val:
                continue
            dt_utc, has_t = _parse_iso_utc(str(iso_val))
            if not dt_utc or not has_t:
                continue
            eat_dt = dt_utc.astimezone(EAT_TZ)
            full_lbl = SESSION_FULL_LABELS.get(sk, short_lbl)
            rich_rows.append(
                [gp_name, full_lbl, eat_dt.strftime("%a %d %b"), eat_dt.strftime("%H:%M EAT")]
            )
            pre_rows.append(
                [gp_short, short_lbl, eat_dt.strftime("%d %b"), eat_dt.strftime("%H:%M")]
            )

    if not rich_rows:
        return None
    hdr, sep, lines = _format_table(["GP", "Sess", "Date", "EAT"], pre_rows[:35])
    extra = f"\n<i>…and {len(pre_rows) - 35} more sessions</i>" if len(pre_rows) > 35 else ""
    text = f"<b>{_esc(title)}</b>\n\n<pre>{hdr}\n{sep}\n" + "\n".join(lines) + f"</pre>{extra}"
    rich_html = f"<h1>{_esc(title)}</h1>\n" + _render_rich_table(
        ["Grand Prix", "Session", "Date", "Time (EAT)"], rich_rows
    )
    return TelegramPost(
        post_type="session_times_confirmed",
        text=text[:4090],
        rich_html=rich_html[:30000],
        disable_notification=True,
    )


def format_schedule_change_post(
    gp_name: str,
    session_key: str,
    old_iso: str,
    new_iso: str,
) -> TelegramPost:
    """Build a LOUD schedule change alert when a confirmed session time moves."""
    sess_lbl = SESSION_FULL_LABELS.get(session_key, session_key)
    old_dt, _ = _parse_iso_utc(old_iso)
    new_dt, _ = _parse_iso_utc(new_iso)
    old_eat = old_dt.astimezone(EAT_TZ).strftime("%a %d %b %H:%M") if old_dt else old_iso
    new_eat = new_dt.astimezone(EAT_TZ).strftime("%a %d %b %H:%M") if new_dt else new_iso

    headline = f"⚠️ Schedule change: {gp_name} {sess_lbl} moved from {old_eat} to {new_eat} EAT"
    text = (
        f"⚠️ <b>Schedule change:</b> {_esc(gp_name)} {_esc(sess_lbl)} moved from "
        f"<b>{_esc(old_eat)}</b> to <b>{_esc(new_eat)} EAT</b>"
    )
    rich_html = (
        f"<h1>⚠️ Schedule Change</h1>\n"
        f"<p><b>{_esc(gp_name)} — {_esc(sess_lbl)}</b></p>\n"
        + _render_rich_table(
            ["Previous Time (EAT)", "New Time (EAT)"],
            [[f"{old_eat} EAT", f"{new_eat} EAT"]],
        )
    )
    return TelegramPost(
        post_type="schedule_change",
        text=text if len(text) <= 4090 else headline[:4090],
        rich_html=rich_html,
        disable_notification=False,
    )
