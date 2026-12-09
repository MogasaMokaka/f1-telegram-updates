"""Phase 5 extras: Polls, Teammate Battles, Live Channel Description, and Penalty Points Tracker."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from bot.f1_data import (
    F1DataError,
    _fetch_json,
    fetch_round_constructor_standings,
    fetch_round_driver_standings,
)
from bot.formatter import (
    TelegramPost,
    _compute_movers,
    _esc,
    _format_driver_code,
    _format_driver_full_name,
    _format_table,
    _full_team_name,
    _render_rich_table,
    _short_team_name,
)
from bot.telegram import MAX_POLL_OPTIONS


# ---------------------------------------------------------------------------
# 3. POLLS (max 12 options per current Telegram Bot API)
# ---------------------------------------------------------------------------
def build_winner_poll(
    gp_name: str, qualifying_data: dict[str, Any]
) -> tuple[str, list[str]] | None:
    """Build '🏆 Who wins the <GP>?' poll: top 11 qualifiers + 'Someone else' (12 options)."""
    races = qualifying_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return None
    q_results = races[0].get("QualifyingResults") or []
    if len(q_results) < 2:
        return None

    max_drivers = MAX_POLL_OPTIONS - 1  # 11 drivers + "Someone else" = 12
    options: list[str] = []
    for item in q_results[:max_drivers]:
        pos = item.get("position", "")
        drv = _format_driver_full_name(item.get("Driver", {}))
        options.append(f"P{pos} {drv}")
    options.append("Someone else")
    return f"🏆 Who wins the {gp_name}?", options


def build_dotd_poll(
    gp_name: str, race_results_data: dict[str, Any]
) -> tuple[str, list[str]] | None:
    """Build '⭐ Driver of the Day?' poll: top finishers + notable movers (up to 12 options)."""
    races = race_results_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if not races:
        return None
    results = races[0].get("Results") or []
    if len(results) < 2:
        return None

    gainers, _ = _compute_movers(results)
    mover_codes = {code for code, _ in gainers}

    options: list[str] = []
    seen_names: set[str] = set()

    # Add top 9 finishers first
    for item in results[:9]:
        drv = _format_driver_full_name(item.get("Driver", {}))
        code = _format_driver_code(item.get("Driver", {}))
        pos = item.get("position", "")
        if drv not in seen_names:
            seen_names.add(drv)
            options.append(f"P{pos} {drv}")

    # Add notable movers from outside top 9
    for item in results[9:]:
        if len(options) >= MAX_POLL_OPTIONS:
            break
        code = _format_driver_code(item.get("Driver", {}))
        drv = _format_driver_full_name(item.get("Driver", {}))
        if code in mover_codes and drv not in seen_names:
            seen_names.add(drv)
            grid = int(item.get("grid") or 0)
            pos = int(item.get("position") or 0)
            delta = grid - pos
            options.append(f"{drv} (+{delta} places)")

    # Fill remaining slots up to MAX_POLL_OPTIONS with next finishers
    for item in results[9:]:
        if len(options) >= MAX_POLL_OPTIONS:
            break
        drv = _format_driver_full_name(item.get("Driver", {}))
        pos = item.get("position", "")
        if drv not in seen_names:
            seen_names.add(drv)
            options.append(f"P{pos} {drv}")

    return f"⭐ Driver of the Day — {gp_name}?", options[:MAX_POLL_OPTIONS]


def format_dotd_poll_result(options_with_votes: Sequence[dict[str, Any]]) -> str | None:
    """Format the winning option from a closed Driver of the Day poll."""
    if not options_with_votes:
        return None
    ranked = sorted(options_with_votes, key=lambda o: int(o.get("voter_count") or 0), reverse=True)
    top = ranked[0]
    votes = int(top.get("voter_count") or 0)
    if votes <= 0:
        return None
    plural = "s" if votes != 1 else ""
    return (
        f"⭐ <b>Driver of the Day (Channel Poll):</b> "
        f"{_esc(top.get('text', ''))} ({votes} vote{plural})"
    )


# ---------------------------------------------------------------------------
# 4. TEAMMATE BATTLES (after each race, SILENT)
# ---------------------------------------------------------------------------
def _is_classified_finish(result: dict[str, Any]) -> bool:
    pos_text = str(result.get("positionText") or "").strip().upper()
    return pos_text.isdigit()


def compute_teammate_battles(
    season_races: list[dict[str, Any]],
    season_qualis: list[dict[str, Any]],
    driver_standings_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compute per-team teammate H2H (quali, race both classified, points) across swaps."""
    # Determine current driver pair per team from the most recent race
    if not season_races:
        return []
    latest_race = season_races[-1]
    team_current_drivers: dict[
        str, list[tuple[str, str, str]]
    ] = {}  # team_id -> [(drv_id, code, team_name)]
    for item in latest_race.get("Results", []):
        c = item.get("Constructor") or {}
        d = item.get("Driver") or {}
        cid = str(c.get("constructorId") or "")
        cname = str(c.get("name") or cid)
        did = str(d.get("driverId") or "")
        code = _format_driver_code(d)
        if cid and did:
            lst = team_current_drivers.setdefault(cid, [])
            if all(x[0] != did for x in lst):
                lst.append((did, code, cname))

    # Points map from driver standings
    pts_by_drv: dict[str, str] = {}
    d_lists = (
        driver_standings_data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    )
    if d_lists:
        for entry in d_lists[0].get("DriverStandings", []):
            did = str((entry.get("Driver") or {}).get("driverId") or "")
            if did:
                pts_by_drv[did] = str(entry.get("points") or "0")

    battles: list[dict[str, Any]] = []
    for cid, drv_list in team_current_drivers.items():
        if len(drv_list) < 2:
            continue
        (id_a, code_a, cname), (id_b, code_b, _) = drv_list[0], drv_list[1]

        # Race H2H: only rounds where BOTH drove for cid AND both classified
        race_a, race_b = 0, 0
        for r in season_races:
            by_d: dict[str, tuple[int, bool]] = {}
            for item in r.get("Results", []):
                if str((item.get("Constructor") or {}).get("constructorId") or "") != cid:
                    continue
                did = str((item.get("Driver") or {}).get("driverId") or "")
                pos_s = str(item.get("position") or "")
                if did in (id_a, id_b) and pos_s.isdigit():
                    by_d[did] = (int(pos_s), _is_classified_finish(item))
            if id_a in by_d and id_b in by_d and by_d[id_a][1] and by_d[id_b][1]:
                if by_d[id_a][0] < by_d[id_b][0]:
                    race_a += 1
                elif by_d[id_b][0] < by_d[id_a][0]:
                    race_b += 1

        # Qualifying H2H: only rounds where BOTH drove for cid
        quali_a, quali_b = 0, 0
        for q in season_qualis:
            by_q: dict[str, int] = {}
            for item in q.get("QualifyingResults", []):
                if str((item.get("Constructor") or {}).get("constructorId") or "") != cid:
                    continue
                did = str((item.get("Driver") or {}).get("driverId") or "")
                pos_s = str(item.get("position") or "")
                if did in (id_a, id_b) and pos_s.isdigit():
                    by_q[did] = int(pos_s)
            if id_a in by_q and id_b in by_q:
                if by_q[id_a] < by_q[id_b]:
                    quali_a += 1
                elif by_q[id_b] < by_q[id_a]:
                    quali_b += 1

        battles.append(
            {
                "team": _short_team_name(cname),
                "team_full": _full_team_name(cname),
                "pair": f"{code_a} vs {code_b}",
                "quali_h2h": f"{quali_a}–{quali_b}",
                "race_h2h": f"{race_a}–{race_b}",
                "points": f"{pts_by_drv.get(id_a, '0')}–{pts_by_drv.get(id_b, '0')}",
            }
        )

    battles.sort(key=lambda b: b["team"])
    return battles


def fetch_season_all_races_and_qualis(
    season: int | str, max_round: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch season race results and qualifying results up to max_round from Jolpica (paginated)."""
    import time as _time

    races: list[dict[str, Any]] = []
    qualis: list[dict[str, Any]] = []
    try:
        # Jolpica returns up to 100 rows per page; fetch in pages of 100 with gentle pacing
        for offset in range(0, max_round * 24, 100):
            if offset > 0:
                _time.sleep(0.35)
            data = _fetch_json(f"{season}/results.json", params={"limit": 100, "offset": offset})
            mr = data.get("MRData", {})
            batch = mr.get("RaceTable", {}).get("Races", [])
            if not batch:
                break
            _merge_race_batches(races, batch, "Results", max_round)
            total = int(mr.get("total") or 0)
            if offset + 100 >= total:
                break
    except F1DataError:
        pass

    _time.sleep(0.5)
    try:
        for offset in range(0, max_round * 24, 100):
            if offset > 0:
                _time.sleep(0.35)
            data = _fetch_json(f"{season}/qualifying.json", params={"limit": 100, "offset": offset})
            mr = data.get("MRData", {})
            batch = mr.get("RaceTable", {}).get("Races", [])
            if not batch:
                break
            _merge_race_batches(qualis, batch, "QualifyingResults", max_round)
            total = int(mr.get("total") or 0)
            if offset + 100 >= total:
                break
    except F1DataError:
        pass

    return races, qualis


def _merge_race_batches(
    target: list[dict[str, Any]],
    batch: list[dict[str, Any]],
    list_key: str,
    max_round: int,
) -> None:
    by_round = {int(r["round"]): r for r in target if str(r.get("round", "")).isdigit()}
    for r in batch:
        rn_s = str(r.get("round") or "")
        if not rn_s.isdigit() or int(rn_s) > max_round:
            continue
        rn = int(rn_s)
        if rn not in by_round:
            by_round[rn] = dict(r)
            by_round[rn][list_key] = list(r.get(list_key) or [])
            target.append(by_round[rn])
        else:
            by_round[rn][list_key].extend(r.get(list_key) or [])
    target.sort(key=lambda x: int(x.get("round") or 0))


def format_teammate_battles_post(
    season: str | int,
    round_num: int,
    battles: list[dict[str, Any]],
) -> TelegramPost | None:
    """Format a SILENT Rich Table of season-to-date Teammate Battles."""
    if not battles:
        return None

    rich_rows = [
        [b.get("team_full") or b["team"], b["pair"], b["quali_h2h"], b["race_h2h"], b["points"]]
        for b in battles
    ]
    pre_rows = [[b["team"][:10], b["pair"], b["quali_h2h"], b["race_h2h"]] for b in battles]

    hdr, sep, lines = _format_table(["Team", "Pair", "Q", "R"], pre_rows)
    text = (
        f"⚔️ <b>{_esc(season)} Teammate Battles — After Round {round_num}</b>\n\n"
        f"<pre>{hdr}\n{sep}\n" + "\n".join(lines) + "</pre>\n\n"
        "<i>Race H2H counts rounds where both drivers classified for the same team.</i>"
    )
    rich_html = "\n".join(
        [
            f"<h1>⚔️ {_esc(season)} Teammate Battles — After Round {round_num}</h1>",
            _render_rich_table(["Team", "Drivers", "Quali H2H", "Race H2H", "Points"], rich_rows),
            "<p><i>Race H2H counts rounds where both drivers classified for the same team.</i></p>",
        ]
    )
    return TelegramPost(
        post_type="teammate_battles",
        text=text,
        rich_html=rich_html,
        disable_notification=True,
    )


# ---------------------------------------------------------------------------
# 5. LIVE CHANNEL DESCRIPTION (max 255 chars)
# ---------------------------------------------------------------------------
def build_channel_description(
    *,
    live_gp: str | None = None,
    live_session: str | None = None,
    next_gp: str | None = None,
    next_is_sprint: bool = False,
    days_until: int | None = None,
    leader_code: str | None = None,
    leader_pts: str | None = None,
) -> str:
    """Build a concise <= 255-char Telegram channel description."""
    parts = ["🏎 F1 Updates"]
    if live_gp and live_session:
        gp_short = live_gp.replace(" Grand Prix", " GP")
        parts.append(f"🟢 LIVE: {gp_short} {live_session}")
    elif next_gp:
        gp_short = next_gp.replace(" Grand Prix", " GP")
        sprint_tag = " (Sprint)" if next_is_sprint else ""
        if days_until is not None:
            parts.append(f"Next: {gp_short}{sprint_tag} in {days_until}d")
        else:
            parts.append(f"Next: {gp_short}{sprint_tag}")

    if leader_code and leader_pts:
        parts.append(f"Leader: {leader_code} {leader_pts} pts")

    return " · ".join(parts)[:255]


# ---------------------------------------------------------------------------
# 6. PENALTY POINTS TRACKER (only numbers found in FIA docs)
# ---------------------------------------------------------------------------
def extract_penalty_points_from_pdf(pdf_text: str) -> dict[str, Any] | None:
    """Extract driver, points_added, and optional 12-month total strictly from FIA PDF text."""
    if not pdf_text:
        return None
    norm = " ".join(pdf_text.replace("\xa0", " ").split())
    m_add = re.search(r"\b(\d+)\s+penalty\s+point(?:s)?\b", norm, flags=re.IGNORECASE)
    if not m_add:
        return None
    added = int(m_add.group(1))
    if added <= 0:
        return None

    m_drv = re.search(
        r"No\s*/\s*Driver\s+(\d{1,3})\s*[-–]\s*([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\- ]+?)(?=\s+Competitor\b)",
        norm,
    )
    if not m_drv:
        return None
    driver_name = m_drv.group(2).strip()

    # Look for explicit 12-month total stated in the FIA document
    total_12m: int | None = None
    m_tot = re.search(
        r"total\s+(?:of\s+)?(\d+)\s+(?:for\s+the\s+12[\s-]*month|penalty\s+point|points?\s+for\s+the\s+12)",
        norm,
        flags=re.IGNORECASE,
    )
    if m_tot:
        total_12m = int(m_tot.group(1))

    return {
        "driver": driver_name,
        "points_added": added,
        "total_12m": total_12m,
    }


def update_penalty_points_tracker(
    tracker: dict[str, Any],
    parsed: dict[str, Any],
    event_date: str,
) -> tuple[int, int]:
    """Update per-driver penalty points tracker. Returns (added, effective_12m_total)."""
    drv = parsed["driver"]
    added = int(parsed["points_added"])
    doc_total = parsed.get("total_12m")

    rec = tracker.setdefault(drv, {"entries": [], "total_12m": 0})
    rec["entries"].append({"date": event_date, "points": added})

    # Prune entries older than 365 days relative to event_date
    try:
        ref_d = datetime.strptime(event_date[:10], "%Y-%m-%d").date()
        cutoff = ref_d - timedelta(days=365)
        rec["entries"] = [
            e
            for e in rec["entries"]
            if datetime.strptime(e["date"][:10], "%Y-%m-%d").date() >= cutoff
        ]
    except ValueError:
        pass

    computed_sum = sum(int(e["points"]) for e in rec["entries"])
    # If the FIA document explicitly stated the 12-month total, that number wins!
    effective_total = int(doc_total) if doc_total is not None else computed_sum
    rec["total_12m"] = effective_total
    return added, effective_total


def format_penalty_points_update_post(
    driver: str,
    added: int,
    total_12m: int,
) -> TelegramPost:
    """Format a SILENT Rich Table when FIA penalty points are added."""
    until_ban = max(0, 12 - total_12m)
    rich_rows = [[driver, f"+{added}", f"{total_12m} / 12", str(until_ban)]]
    pre_rows = [[driver[:14], f"+{added}", f"{total_12m}/12", str(until_ban)]]
    hdr, sep, lines = _format_table(
        ["Driver", "Add", "12m", "Left"], pre_rows, right_align={1, 2, 3}
    )

    text = (
        f"⚠️ <b>FIA Penalty Points Update</b>\n\n"
        f"<pre>{hdr}\n{sep}\n" + "\n".join(lines) + "</pre>\n\n"
        "<i>12 points in 12 months = race ban • Tracked since Dec 2026</i>"
    )
    rich_html = "\n".join(
        [
            "<h1>⚠️ FIA Penalty Points Update</h1>",
            _render_rich_table(
                ["Driver", "Points Added", "12-Month Total", "Until Ban (12)"], rich_rows
            ),
            "<p><i>12 points in 12 months = race ban • Tracked since Dec 2026</i></p>",
        ]
    )
    return TelegramPost(
        post_type="penalty_points",
        text=text,
        rich_html=rich_html,
        disable_notification=True,
    )


def format_monthly_penalty_points_summary(tracker: dict[str, Any]) -> str | None:
    """Build a monthly penalty points summary block for the first Monday post of the month."""
    active = [
        (drv, int(rec.get("total_12m") or 0))
        for drv, rec in tracker.items()
        if int(rec.get("total_12m") or 0) > 0
    ]
    if not active:
        return None
    active.sort(key=lambda x: (-x[1], x[0]))
    lines = ["⚠️ <b>Penalty Points Summary (Tracked since Dec 2026)</b>"]
    for drv, tot in active:
        left = max(0, 12 - tot)
        lines.append(f"• {_esc(drv)}: <b>{tot}/12</b> ({left} until ban)")
    return "\n".join(lines)


def fetch_per_round_driver_standings(
    season: int | str, up_to_round: int
) -> list[tuple[int, list[dict[str, Any]]]]:
    """Fetch Jolpica DriverStandings list after each round 1..up_to_round for progression charts."""
    import time as _time

    out: list[tuple[int, list[dict[str, Any]]]] = []
    for rnd in range(1, max(1, int(up_to_round)) + 1):
        if rnd > 1 and up_to_round > 4:
            _time.sleep(0.35)
        try:
            data = fetch_round_driver_standings(season, rnd)
            s_lists = data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
            if s_lists and s_lists[0].get("DriverStandings"):
                out.append((rnd, list(s_lists[0]["DriverStandings"])))
        except F1DataError:
            continue
    return out


def fetch_per_round_constructor_standings(
    season: int | str, up_to_round: int
) -> list[tuple[int, list[dict[str, Any]]]]:
    """Fetch Jolpica ConstructorStandings list after each round 1..up_to_round."""
    import time as _time

    out: list[tuple[int, list[dict[str, Any]]]] = []
    for rnd in range(1, max(1, int(up_to_round)) + 1):
        if rnd > 1 and up_to_round > 4:
            _time.sleep(0.35)
        try:
            data = fetch_round_constructor_standings(season, rnd)
            s_lists = data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
            if s_lists and s_lists[0].get("ConstructorStandings"):
                out.append((rnd, list(s_lists[0]["ConstructorStandings"])))
        except F1DataError:
            continue
    return out
