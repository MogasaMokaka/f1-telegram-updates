"""Historical race-week replay engine (--replay START_DATE END_DATE)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import logging
from pathlib import Path
import re
import time
from typing import Any

from bot.f1_data import (
    F1DataError,
    fetch_circuit_last_year_history,
    fetch_open_meteo_weather,
    fetch_round_constructor_standings,
    fetch_round_driver_standings,
    fetch_round_qualifying,
    fetch_round_results,
    fetch_round_sprint,
    fetch_season_calendar,
    fetch_season_schedule,
    normalize_jolpica_schedule,
)
from bot.fia_documents import (
    FIADocument,
    FIADocumentsError,
    download_pdf,
    fetch_f1_documents,
    is_notable_fia_document,
)
from bot.formatter import (
    EAT_TZ,
    TelegramPost,
    _parse_iso_utc,
    format_standings_post,
)
from bot.runner import _prefix_post, run_poll
from bot.state import (
    BotState,
    compute_calendar_hashes,
    load_state,
    make_round_ref,
    save_state,
)
from bot.telegram import (
    SendResult,
    edit_rich_message,
    pin_chat_message,
    send_document,
    send_message,
    send_rich_message,
    unpin_chat_message,
)

REPLAY_STATE_PATH = Path(__file__).resolve().parent.parent / "state_replay.json"
REPLAY_PREFIX = "🔁 REPLAY · "
MAX_REPLAY_FIA_DOCS = 15
SEND_DELAY_SECONDS = 3.0

logger = logging.getLogger(__name__)

_FIA_PUB_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})\s*(CET|CEST|UTC)?", re.IGNORECASE)


@dataclass
class ReplayLogEntry:
    """One post emitted (or planned in dry-run) during the replay."""

    sim_time_eat: str
    post_type: str
    notification: str
    first_line: str
    delivery: str = ""


@dataclass
class ReplaySummary:
    """Complete result of a --replay run."""

    dry_run: bool
    entries: list[ReplayLogEntry] = field(default_factory=list)
    pinned_standings_id: int | None = None
    unpinned_ok: bool | None = None
    errors: list[str] = field(default_factory=list)


def parse_fia_published_utc(published: str) -> datetime | None:
    """Parse FIA '06.12.26 19:55 CET' into a UTC datetime."""
    m = _FIA_PUB_RE.search(published or "")
    if not m:
        return None
    day, month, yr2, hour, minute = (int(m.group(i)) for i in range(1, 6))
    tz_label = (m.group(6) or "CET").upper()
    offset_hours = 2 if tz_label == "CEST" else (1 if tz_label == "CET" else 0)
    dt_local = datetime(2000 + yr2, month, day, hour, minute, tzinfo=timezone(timedelta(hours=offset_hours)))
    return dt_local.astimezone(timezone.utc)


def _strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()


def _first_line_preview(html_text: str) -> str:
    first = (html_text.splitlines() or [""])[0]
    return _strip_html_tags(first)


def run_replay(
    start_date_str: str,
    end_date_str: str,
    *,
    dry_run: bool = False,
    state_path: Path = REPLAY_STATE_PATH,
    send_delay: float = SEND_DELAY_SECONDS,
) -> ReplaySummary:
    """Replay a historical race week in time order using state_replay.json."""
    start_d = datetime.strptime(start_date_str[:10], "%Y-%m-%d").date()
    end_d = datetime.strptime(end_date_str[:10], "%Y-%m-%d").date()
    season = start_d.year

    summary = ReplaySummary(dry_run=dry_run)

    # 1. Fetch historical data once upfront
    schedule_raw = fetch_season_schedule(season)
    next_cal = None
    try:
        next_cal = fetch_season_calendar(season + 1)
    except F1DataError:
        next_cal = None

    races = schedule_raw.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    target_race: dict[str, Any] | None = None
    for r in races:
        r_date_str = r.get("date")
        if r_date_str:
            rd = datetime.strptime(r_date_str[:10], "%Y-%m-%d").date()
            if start_d <= rd <= end_d:
                target_race = r
                break

    if target_race is None:
        raise F1DataError(f"No {season} race found between {start_date_str} and {end_date_str}.")

    target_round = int(target_race["round"])
    prev_round = max(1, target_round - 1)
    gp_name = str(target_race.get("raceName") or "Grand Prix")
    circuit = target_race.get("Circuit") or {}
    circuit_id = str(circuit.get("circuitId") or "")
    loc = circuit.get("Location") or {}
    lat = float(loc["lat"]) if loc.get("lat") else None
    lon = float(loc["long"]) if loc.get("long") else None

    # Standings before (round - 1) and after (round)
    d_stand_before = fetch_round_driver_standings(season, prev_round)
    c_stand_before = fetch_round_constructor_standings(season, prev_round)
    d_stand_after = fetch_round_driver_standings(season, target_round)
    c_stand_after = fetch_round_constructor_standings(season, target_round)

    # Qualifying, Race, Sprint (if any) for target round
    quali_data = fetch_round_qualifying(season, target_round)
    race_data = fetch_round_results(season, target_round)
    try:
        sprint_data = fetch_round_sprint(season, target_round)
    except F1DataError:
        sprint_data = {"MRData": {"RaceTable": {"Races": []}}}

    # Previous year circuit history
    history_data = fetch_circuit_last_year_history(circuit_id, season - 1) if circuit_id else None

    # Historical Open-Meteo weather for Fri-Sun
    active_cal = normalize_jolpica_schedule(schedule_raw)
    target_event = next(
        (ev for ev in active_cal["events"] if ev.get("round") == target_round),
        None,
    )
    weather_data: dict[str, Any] | None = None
    if lat is not None and lon is not None and target_event:
        w_start = str(target_event.get("start_date") or start_date_str)
        w_end = str(target_event.get("end_date") or end_date_str)
        try:
            weather_data = fetch_open_meteo_weather(lat, lon, w_start, w_end, historical=True)
        except F1DataError:
            try:
                weather_data = fetch_open_meteo_weather(lat, lon, w_start, w_end, historical=False)
            except F1DataError:
                weather_data = None

    # FIA documents for this GP with their real publication timestamps
    all_fia_docs: list[tuple[datetime, FIADocument]] = []
    try:
        raw_docs = fetch_f1_documents(limit=None)
        gp_key = gp_name.lower().replace(" grand prix", "").strip()
        for doc in raw_docs:
            if gp_key in doc.grand_prix.lower():
                pub_dt = parse_fia_published_utc(doc.published)
                if pub_dt is not None:
                    all_fia_docs.append((pub_dt, doc))
    except FIADocumentsError as exc:
        logger.warning("Could not fetch FIA docs for replay: %s", exc)
        summary.errors.append(str(exc))

    # Session completion timestamps for gating results
    quali_sess = target_race.get("Qualifying") or {}
    quali_start_utc, _ = _parse_iso_utc(
        f"{quali_sess.get('date')}T{quali_sess.get('time', '14:00:00Z')}" if quali_sess.get("date") else None
    )
    quali_avail_utc = (quali_start_utc + timedelta(minutes=75)) if quali_start_utc else None

    race_start_utc, _ = _parse_iso_utc(
        f"{target_race.get('date')}T{target_race.get('time', '13:00:00Z')}"
    )
    race_avail_utc = (race_start_utc + timedelta(hours=2)) if race_start_utc else None

    # 2. Initialize separate replay state (NEVER touch real state.json)
    cal_hash, cal_struct_hash = compute_calendar_hashes(active_cal)
    replay_state = BotState(
        posted_fia_docs=[],
        last_race=make_round_ref(season, prev_round),
        last_qualifying=make_round_ref(season, prev_round),
        last_sprint_qualifying=None,
        last_sprint=None,
        calendar_hash=cal_hash,
        calendar_structure_hash=cal_struct_hash,
        pinned_standings_message_id=None,
        last_run=f"{start_d.strftime('%Y-%m-%d')}T00:00:00Z",
    )
    if not dry_run:
        save_state(replay_state, state_path)

    # Rate-limited Telegram wrappers (3s sleep between sends, never retry on timeout)
    send_count = 0

    def _pace() -> None:
        nonlocal send_count
        if send_count > 0 and send_delay > 0:
            time.sleep(send_delay)
        send_count += 1

    def _paced_send_rich(rich_html: str, fallback_html: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_rich_message(rich_html, fallback_html, **kwargs)

    def _paced_send_plain(html: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_message(html, **kwargs)

    def _paced_edit_rich(message_id: int, rich_html: str, fallback_html: str, **kwargs: Any) -> SendResult:
        _pace()
        return edit_rich_message(message_id, rich_html, fallback_html, **kwargs)

    def _paced_pin(message_id: int, **kwargs: Any) -> SendResult:
        _pace()
        return pin_chat_message(message_id, **kwargs)

    def _paced_send_doc(pdf_bytes: bytes, filename: str, caption: str, **kwargs: Any) -> SendResult:
        _pace()
        return send_document(pdf_bytes, filename, caption, **kwargs)

    # 3. Post & pin initial Round 22 replay standings at start of race week (06:00 EAT on start_d)
    init_standings_time = datetime(start_d.year, start_d.month, start_d.day, 3, 0, tzinfo=timezone.utc)
    init_standings_posts = format_standings_post(
        d_stand_before, c_stand_before, as_of_date=start_d.strftime("%Y-%m-%d")
    )
    if init_standings_posts:
        st_post = _prefix_post(init_standings_posts[0], REPLAY_PREFIX)
        eat_lbl = init_standings_time.astimezone(EAT_TZ).strftime("%a %d %b %H:%M EAT")
        if dry_run:
            replay_state.pinned_standings_message_id = -1  # placeholder for dry-run
            summary.entries.append(
                ReplayLogEntry(
                    sim_time_eat=eat_lbl,
                    post_type="standings (initial R22, SEND+PIN)",
                    notification="SILENT",
                    first_line=_first_line_preview(st_post.text),
                    delivery="DRY-RUN",
                )
            )
        else:
            res = _paced_send_rich(st_post.rich_html or st_post.text, st_post.text, disable_notification=True)
            if res.ok and res.message_id is not None:
                replay_state.pinned_standings_message_id = res.message_id
                summary.pinned_standings_id = res.message_id
                _paced_pin(res.message_id, disable_notification=True)
                save_state(replay_state, state_path)
                mode = "RICH" if res.used_rich else "FALLBACK"
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type="standings (initial R22, SEND+PIN)",
                        notification="SILENT",
                        first_line=_first_line_preview(st_post.text),
                        delivery=f"SENT [{mode}] message_id={res.message_id} (pinned)",
                    )
                )
            else:
                err = res.error or "unknown error"
                summary.errors.append(f"Initial R22 standings failed: {err}")
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type="standings (initial R22, SEND+PIN)",
                        notification="SILENT",
                        first_line=_first_line_preview(st_post.text),
                        delivery=f"ERROR: {err}",
                    )
                )

    # 4. Step through the week (15-min steps Mon-Thu, 5-min steps Fri-Sun)
    cur_utc = datetime(start_d.year, start_d.month, start_d.day, 0, 0, tzinfo=timezone.utc)
    end_utc = datetime(end_d.year, end_d.month, end_d.day, 23, 59, tzinfo=timezone.utc)
    total_fia_sent = 0
    pdf_cache: dict[str, tuple[bytes, str]] = {}

    def _cached_download(url: str) -> tuple[bytes, str]:
        if url not in pdf_cache:
            pdf_cache[url] = download_pdf(url)
        return pdf_cache[url]

    while cur_utc <= end_utc:
        sim_now = cur_utc
        eat_lbl = sim_now.astimezone(EAT_TZ).strftime("%a %d %b %H:%M EAT")

        quali_ready = quali_avail_utc is not None and sim_now >= quali_avail_utc
        race_ready = race_avail_utc is not None and sim_now >= race_avail_utc

        visible_fia = [doc for pub_dt, doc in all_fia_docs if pub_dt <= sim_now]
        fia_remaining = max(0, MAX_REPLAY_FIA_DOCS - total_fia_sent)

        # In live mode, read from state_replay.json; in dry-run, use in-memory replay_state
        step_state_override = replay_state if dry_run else None

        report = run_poll(
            state_path=state_path,
            force_baseline=False,
            dry_run=dry_run,
            now=sim_now,
            initial_state_override=step_state_override,
            message_prefix=REPLAY_PREFIX,
            recorded_weather=True,
            allow_preview_on_date=start_d,
            fia_max_remaining=fia_remaining,
            fetch_schedule_fn=lambda _: schedule_raw,
            fetch_calendar_fn=lambda _: next_cal or active_cal,
            fetch_race_fn=lambda r=race_ready: race_data if r else {"MRData": {"RaceTable": {"Races": []}}},
            fetch_qualifying_fn=lambda q=quali_ready: quali_data if q else {"MRData": {"RaceTable": {"Races": []}}},
            fetch_sprint_qualifying_fn=lambda: None,
            fetch_sprint_fn=lambda: sprint_data,
            fetch_driver_standings_fn=lambda r=race_ready: d_stand_after if r else d_stand_before,
            fetch_constructor_standings_fn=lambda r=race_ready: c_stand_after if r else c_stand_before,
            fetch_history_fn=lambda cid, yr: history_data,
            fetch_weather_fn=lambda la, lo, sd, ed: weather_data or {"daily": {}},
            fetch_fia_docs_fn=lambda **_: visible_fia,
            download_pdf_fn=_cached_download,
            send_rich_fn=_paced_send_rich,
            send_plain_fn=_paced_send_plain,
            edit_rich_fn=_paced_edit_rich,
            pin_fn=_paced_pin,
            send_doc_fn=_paced_send_doc,
        )

        if dry_run:
            # Mirror state updates in memory so dry-run doesn't repeat posts on subsequent ticks
            for post in report.planned_posts:
                notif = "SILENT" if post.disable_notification else "LOUD"
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type=post.post_type,
                        notification=notif,
                        first_line=_first_line_preview(post.text),
                        delivery="DRY-RUN",
                    )
                )
            _advance_dry_run_state(
                replay_state,
                report,
                sim_now,
                active_cal,
                next_cal,
                season,
                target_round,
                visible_fia,
                fia_remaining,
            )
            total_fia_sent += len(report.fia_docs_sent)
        else:
            for item in report.posts_sent:
                notif = "SILENT" if "/SILENT" in item else "LOUD"
                ptype = item.split(" ")[0]
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type=ptype,
                        notification=notif,
                        first_line=f"{REPLAY_PREFIX}{ptype}",
                        delivery=item,
                    )
                )
            for item in report.fia_docs_sent:
                summary.entries.append(
                    ReplayLogEntry(
                        sim_time_eat=eat_lbl,
                        post_type="fia_document + reply",
                        notification="LOUD/SILENT",
                        first_line=f"{REPLAY_PREFIX}{item.split(' (')[0]}",
                        delivery=item,
                    )
                )
            total_fia_sent += len(report.fia_docs_sent)
            summary.errors.extend(report.errors)

            loaded = load_state(state_path)
            if loaded and loaded.pinned_standings_message_id:
                summary.pinned_standings_id = loaded.pinned_standings_message_id

        step_minutes = 5 if cur_utc.weekday() in (4, 5, 6) else 15
        cur_utc += timedelta(minutes=step_minutes)

    # 5. Unpin the replay standings message at the end of a live replay
    if not dry_run and summary.pinned_standings_id is not None:
        _pace()
        unpin_res = unpin_chat_message(summary.pinned_standings_id)
        summary.unpinned_ok = unpin_res.ok
        if not unpin_res.ok:
            summary.errors.append(f"Failed to unpin replay standings #{summary.pinned_standings_id}: {unpin_res.error}")

    return summary


def _advance_dry_run_state(
    state: BotState,
    report: Any,
    sim_now: datetime,
    active_cal: dict[str, Any],
    next_cal: dict[str, Any] | None,
    season: int,
    target_round: int,
    visible_fia: list[FIADocument],
    fia_remaining: int,
) -> None:
    """Update in-memory BotState during --replay --dry-run so each post fires once."""
    now_eat = sim_now.astimezone(EAT_TZ)
    types = {p.post_type for p in report.planned_posts}

    if "race_week_preview" in types:
        state.posted_previews.append(f"{season}-R{target_round}")
    if "weather" in types:
        state.posted_weather.append(f"{season}-R{target_round}")
    if "qualifying_result" in types:
        state.last_qualifying = make_round_ref(season, target_round)
    if "race_result" in types:
        state.last_race = make_round_ref(season, target_round)
    if "title_fight" in types:
        state.posted_title_fights.append(f"{season}-R{target_round}-race")
    if "weekend_recap" in types:
        state.posted_recaps.append(f"{season}-R{target_round}")
    if "countdown" in types:
        state.last_countdown_date = now_eat.strftime("%Y-%m-%d")
    if "starting_grid" in types:
        state.posted_grids.append(f"{season}-R{target_round}-race")
    if ("next_race" in types or "calendar" in types) and next_cal:
        nh, nsh = compute_calendar_hashes(next_cal)
        state.calendar_hash = nh
        state.calendar_structure_hash = nsh

    # Mark reminders and live alerts that were triggered at this tick
    for ev in active_cal.get("events", []):
        if ev.get("round") != target_round:
            continue
        for sess_key, iso_val in (ev.get("sessions") or {}).items():
            start_utc, has_time = _parse_iso_utc(iso_val)
            if not start_utc or not has_time:
                continue
            delta_min = (start_utc - sim_now).total_seconds() / 60.0
            if 0 < delta_min <= 60 and "session_reminder" in types:
                k = f"{season}-R{target_round}-{sess_key}-reminder"
                if k not in state.posted_reminders:
                    state.posted_reminders.append(k)
            elif -15 <= delta_min <= 0 and "session_live" in types:
                k = f"{season}-R{target_round}-{sess_key}-live"
                if k not in state.posted_live:
                    state.posted_live.append(k)

    # Mark seen FIA docs (non-notable + up to step_cap notable)
    seen = set(state.posted_fia_docs)
    unseen = [d for d in reversed(visible_fia) if d.pdf_url not in seen]
    posted_here = 0
    step_cap = min(5, max(0, fia_remaining))
    for doc in unseen:
        if not is_notable_fia_document(doc):
            state.posted_fia_docs.append(doc.pdf_url)
            seen.add(doc.pdf_url)
        elif posted_here < step_cap:
            state.posted_fia_docs.append(doc.pdf_url)
            seen.add(doc.pdf_url)
            posted_here += 1
        else:
            break
