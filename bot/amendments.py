"""Amended-results detection: compare posted results/standings with Jolpica's current data.

When a race, sprint or qualifying classification (or the championship standings) changes after
it was posted (post-race penalty, disqualification, successful Right of Review, ...), the bot
posts ONE loud "📝 Results amended: <GP>" reply under the original result post showing only what
changed, edits the pinned standings in place and re-exports site/data.

Every posted result is watched for ``RESULT_WATCH_DAYS`` days after that round's race.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from bot.formatter_base import (
    TelegramPost,
    _Block,
    _esc,
    _format_driver_code,
    _format_driver_full_name,
    _format_table,
    _full_team_name,
    _render_rich_table,
    _split_blocks,
    _TableBlock,
    _TextBlock,
)

RESULT_WATCH_DAYS = 7
RESULT_KINDS = ("race", "sprint", "qualifying")

_KIND_RESULTS_KEY = {
    "race": "Results",
    "sprint": "SprintResults",
    "qualifying": "QualifyingResults",
}
_KIND_LABEL = {
    "race": "🏁 Race",
    "sprint": "⚡ Sprint",
    "qualifying": "⏱ Qualifying",
}


def result_watch_key(season: str | int, round_num: str | int, kind: str) -> str:
    """Canonical state key for a watched posted result, e.g. ``2026-R23-race``."""
    return f"{season}-R{int(round_num)}-{kind}"


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _race_start_utc(race: dict[str, Any]) -> datetime | None:
    """Jolpica race ``date`` + ``time`` (the Grand Prix itself, also on quali/sprint payloads)."""
    d_str = str(race.get("date") or "").strip()
    if not d_str:
        return None
    t_str = str(race.get("time") or "00:00:00Z").strip() or "00:00:00Z"
    return _parse_iso(f"{d_str}T{t_str}")


def _first_race(data: dict[str, Any] | None) -> dict[str, Any] | None:
    races = (data or {}).get("MRData", {}).get("RaceTable", {}).get("Races", [])
    if races and isinstance(races[0], dict):
        return races[0]
    return None


def _driver_key(driver: dict[str, Any]) -> str:
    return str(
        driver.get("driverId") or driver.get("code") or _format_driver_full_name(driver) or ""
    ).strip()


def _num_str(value: Any) -> str:
    """Normalize Jolpica numeric strings ("15", "15.0", 15) so cosmetic changes never diff."""
    s = str(value if value is not None else "").strip()
    if not s:
        return ""
    try:
        f = float(s)
    except ValueError:
        return s
    return str(int(f)) if f.is_integer() else str(f)


def build_result_rows(data: dict[str, Any] | None, kind: str) -> dict[str, dict[str, Any]]:
    """Return ``{driver_key: row}`` with the comparable fields of one session's classification."""
    race = _first_race(data)
    if race is None:
        return {}
    rows: dict[str, dict[str, Any]] = {}
    for item in race.get(_KIND_RESULTS_KEY[kind]) or []:
        drv = item.get("Driver") or {}
        key = _driver_key(drv)
        if not key:
            continue
        row: dict[str, Any] = {
            "code": _format_driver_code(drv),
            "name": _format_driver_full_name(drv),
            "position": str(item.get("positionText") or item.get("position") or ""),
        }
        if kind == "qualifying":
            row["time"] = str(item.get("Q3") or item.get("Q2") or item.get("Q1") or "")
        else:
            row["points"] = _num_str(item.get("points"))
            t_obj = item.get("Time") or {}
            row["time"] = str(t_obj.get("time") or item.get("status") or "")
        rows[key] = row
    return rows


def build_result_record(
    data: dict[str, Any] | None,
    kind: str,
    *,
    message_id: int | None,
    now_utc: datetime,
) -> dict[str, Any] | None:
    """Build the state record stored when a result is posted (``None`` if data is unusable)."""
    race = _first_race(data)
    if race is None:
        return None
    rows = build_result_rows(data, kind)
    season = str(race.get("season") or "")
    round_s = str(race.get("round") or "")
    if not rows or not season.isdigit() or not round_s.isdigit():
        return None
    race_start = _race_start_utc(race)
    watch_until = (race_start or now_utc) + timedelta(days=RESULT_WATCH_DAYS)
    return {
        "season": season,
        "round": int(round_s),
        "kind": kind,
        "gp_name": str(race.get("raceName") or "Grand Prix"),
        "message_id": message_id,
        "posted_at": _iso(now_utc),
        "watch_until": _iso(watch_until),
        "rows": rows,
    }


def build_standings_rows(
    driver_standings: dict[str, Any] | None,
    constructor_standings: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return ``{season, round, drivers, constructors}`` comparable standings snapshot."""
    d_lists = (driver_standings or {}).get("MRData", {}).get("StandingsTable", {}).get(
        "StandingsLists"
    ) or []
    if not d_lists:
        return None
    d_list = d_lists[0]
    drivers: dict[str, dict[str, Any]] = {}
    for s in d_list.get("DriverStandings") or []:
        drv = s.get("Driver") or {}
        key = _driver_key(drv)
        if key:
            drivers[key] = {
                "code": _format_driver_code(drv),
                "name": _format_driver_full_name(drv),
                "position": str(s.get("positionText") or s.get("position") or ""),
                "points": _num_str(s.get("points")),
            }
    constructors: dict[str, dict[str, Any]] = {}
    c_lists = (constructor_standings or {}).get("MRData", {}).get("StandingsTable", {}).get(
        "StandingsLists"
    ) or []
    if c_lists:
        for s in c_lists[0].get("ConstructorStandings") or []:
            con = s.get("Constructor") or {}
            key = str(con.get("constructorId") or con.get("name") or "").strip()
            if key:
                constructors[key] = {
                    "name": _full_team_name(str(con.get("name") or key)),
                    "position": str(s.get("positionText") or s.get("position") or ""),
                    "points": _num_str(s.get("points")),
                }
    round_s = str(d_list.get("round") or "")
    if not drivers or not round_s.isdigit():
        return None
    return {
        "season": str(d_list.get("season") or ""),
        "round": int(round_s),
        "drivers": drivers,
        "constructors": constructors,
    }


@dataclass
class RowChange:
    """One driver/team whose classification changed: old vs new values (``""`` = absent)."""

    name: str
    code: str
    old_position: str
    new_position: str
    old_points: str = ""
    new_points: str = ""
    old_time: str = ""
    new_time: str = ""


def _pos_sort_key(change: RowChange) -> tuple[int, str]:
    p = change.new_position or change.old_position
    return (int(p), change.name) if p.isdigit() else (999, change.name)


def diff_rows(
    old_rows: dict[str, dict[str, Any]],
    new_rows: dict[str, dict[str, Any]],
    *,
    compare_time: bool = True,
) -> list[RowChange]:
    """Return the rows whose position, points (or time/status) changed, sorted by new position."""
    changes: list[RowChange] = []
    for key in list(dict.fromkeys([*old_rows.keys(), *new_rows.keys()])):
        o = old_rows.get(key) or {}
        n = new_rows.get(key) or {}
        fields = ["position", "points"] + (["time"] if compare_time else [])
        if all(str(o.get(f) or "") == str(n.get(f) or "") for f in fields):
            continue
        ref = n or o
        changes.append(
            RowChange(
                name=str(ref.get("name") or key),
                code=str(ref.get("code") or ref.get("name") or key)[:3].upper(),
                old_position=str(o.get("position") or ""),
                new_position=str(n.get("position") or ""),
                old_points=str(o.get("points") or ""),
                new_points=str(n.get("points") or ""),
                old_time=str(o.get("time") or ""),
                new_time=str(n.get("time") or ""),
            )
        )
    changes.sort(key=_pos_sort_key)
    return changes


def is_watch_active(record: dict[str, Any] | None, now_utc: datetime) -> bool:
    """True while ``now_utc`` is within the record's 7-day post-race watch window."""
    if not record:
        return False
    until = _parse_iso(record.get("watch_until"))
    return until is not None and now_utc.astimezone(UTC) <= until


def prune_result_watch(watch: dict[str, dict[str, Any]], now_utc: datetime) -> bool:
    """Drop expired watch records (1-day grace); return True if anything was removed."""
    removed = False
    for key, rec in list(watch.items()):
        until = _parse_iso((rec or {}).get("watch_until"))
        if until is None or now_utc.astimezone(UTC) > until + timedelta(days=1):
            watch.pop(key, None)
            removed = True
    return removed


@dataclass
class AmendmentSection:
    """Changed rows of one session (race/sprint/qualifying) or standings table."""

    label: str
    kind: str
    changes: list[RowChange] = field(default_factory=list)


def _fmt_pos(p: str) -> str:
    if not p:
        return "—"
    return f"P{p}" if p.isdigit() else p


def _arrow(old: str, new: str, fmt: Any = None) -> str:
    f = fmt or (lambda v: v or "—")
    if old == new:
        return f(new)
    return f"{f(old)} → {f(new)}"


def _short_arrow(old: str, new: str) -> str:
    o = old or "-"
    n = new or "-"
    return n if o == n else f"{o}→{n}"


def format_results_amended_post(
    gp_name: str,
    season: str | int,
    sections: list[AmendmentSection],
) -> list[TelegramPost]:
    """ONE loud rich "📝 Results amended: <GP>" message showing only what changed.

    The rich message always carries every change; only the legacy ``<pre>`` fallback text may
    be split into parts if it ever exceeded Telegram's length limit.
    """
    sections = [s for s in sections if s.changes]
    if not sections:
        return []
    title = f"📝 Results amended: {gp_name}"
    intro = (
        f"{season} classification changed after it was posted "
        "(e.g. a post-race penalty or a successful Right of Review). Only the changes are shown."
    )
    rich_parts = [f"<h1>{_esc(title)}</h1>", f"<p>{_esc(intro)}</p>"]
    blocks: list[_Block] = [_TextBlock(f"<b>{_esc(title)}</b>\n<i>{_esc(intro)}</i>")]

    for sec in sections:
        is_team = sec.kind == "constructors"
        show_points = sec.kind != "qualifying"
        show_time = sec.kind in ("race", "sprint", "qualifying") and any(
            c.old_time != c.new_time for c in sec.changes
        )
        headers = ["Team" if is_team else "Driver", "Pos"]
        if show_points:
            headers.append("Pts")
        if show_time:
            headers.append("Time" if sec.kind == "qualifying" else "Time/Status")
        rich_rows: list[list[str]] = []
        pre_rows: list[list[str]] = []
        for c in sec.changes:
            r_row = [c.name, _arrow(c.old_position, c.new_position, _fmt_pos)]
            p_row = [
                c.name[:12] if is_team else c.code,
                _short_arrow(c.old_position, c.new_position),
            ]
            if show_points:
                r_row.append(_arrow(c.old_points, c.new_points))
                p_row.append(_short_arrow(c.old_points, c.new_points))
            if show_time:
                r_row.append(_arrow(c.old_time, c.new_time))
            rich_rows.append(r_row)
            pre_rows.append(p_row)
        rich_parts.append(f"<h2>{_esc(sec.label)}</h2>")
        rich_parts.append(_render_rich_table(headers, rich_rows))
        pre_headers = ["Team" if is_team else "Drv", "Pos"] + (["Pts"] if show_points else [])
        hdr, sep, lines = _format_table(pre_headers, pre_rows)
        blocks.append(
            _TableBlock(
                heading_html=f"<b>{_esc(sec.label)}</b>",
                header_line=hdr,
                separator_line=sep,
                row_lines=lines,
            )
        )

    return _split_blocks(
        blocks,
        post_type="results_amended",
        rich_html="\n".join(rich_parts),
        disable_notification=False,
    )


def build_standings_record(
    driver_standings: dict[str, Any] | None,
    constructor_standings: dict[str, Any] | None,
    *,
    target_season: str | int,
    target_round: int,
    gp_name: str,
    watch_until: str,
) -> dict[str, Any] | None:
    """State record for the standings shown in the pinned message after round ``target_round``.

    If Jolpica's standings still lagged behind ``target_round`` at posting time, the record keeps
    the stale round so the next scan silently refreshes the pinned message instead of announcing.
    """
    snap = build_standings_rows(driver_standings, constructor_standings)
    if snap is None:
        return None
    snap.update(
        {
            "target_season": str(target_season),
            "target_round": int(target_round),
            "gp_name": gp_name,
            "watch_until": watch_until,
        }
    )
    return snap


@dataclass
class RoundAmendment:
    """Everything that changed for one Grand Prix weekend in this scan."""

    season: str
    round: int
    gp_name: str
    sections: list[AmendmentSection] = field(default_factory=list)
    new_records: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class AmendmentScan:
    """Result of comparing every active watch record with Jolpica's current data."""

    rounds: dict[tuple[str, int], RoundAmendment] = field(default_factory=dict)
    new_standings_record: dict[str, Any] | None = None
    standings_data: tuple[dict[str, Any], dict[str, Any]] | None = None
    standings_changed: bool = False
    standings_silent_refresh: bool = False


def detect_amendments(
    *,
    result_watch: dict[str, dict[str, Any]],
    standings_watch: dict[str, Any] | None,
    now_utc: datetime,
    fetch_session: Callable[[str, int, str], dict[str, Any] | None],
    current_standings: Callable[[], tuple[dict[str, Any], dict[str, Any]] | None],
) -> AmendmentScan:
    """Compare every active watch record with Jolpica's current data (records are not mutated).

    ``fetch_session(season, round, kind)`` returns the current Jolpica payload (or ``None``);
    ``current_standings()`` returns ``(driver_standings, constructor_standings)`` (or ``None``).
    """
    scan = AmendmentScan()
    for key, rec in result_watch.items():
        if not is_watch_active(rec, now_utc):
            continue
        kind = str(rec.get("kind") or "")
        if kind not in RESULT_KINDS:
            continue
        season = str(rec.get("season") or "")
        rnd = int(rec.get("round") or 0)
        data = fetch_session(season, rnd, kind)
        race = _first_race(data)
        if race is None:
            continue
        if str(race.get("round") or "") != str(rnd) or str(race.get("season") or "") != season:
            continue
        new_rows = build_result_rows(data, kind)
        if not new_rows:
            # Never announce "amendments" from an empty/partial Jolpica response.
            continue
        changes = diff_rows(dict(rec.get("rows") or {}), new_rows)
        if not changes:
            continue
        ra = scan.rounds.setdefault(
            (season, rnd),
            RoundAmendment(season, rnd, str(rec.get("gp_name") or "Grand Prix")),
        )
        ra.sections.append(AmendmentSection(_KIND_LABEL[kind], kind, changes))
        new_rec = dict(rec)
        new_rec["rows"] = new_rows
        new_rec["amended_at"] = _iso(now_utc)
        ra.new_records[key] = new_rec

    sw = standings_watch
    if not (sw and is_watch_active(sw, now_utc)):
        return scan
    cur = current_standings()
    if cur is None:
        return scan
    new_st = build_standings_rows(cur[0], cur[1])
    if new_st is None:
        return scan
    t_season = str(sw.get("target_season") or sw.get("season") or "")
    t_round = int(sw.get("target_round") or sw.get("round") or 0)
    if str(new_st["season"]) != t_season or int(new_st["round"]) != t_round:
        return scan
    new_rec = dict(sw)
    new_rec.update(new_st)
    if str(sw.get("season") or "") != t_season or int(sw.get("round") or 0) != t_round:
        # Pinned standings were posted while Jolpica still lagged: refresh quietly, no announcement.
        scan.new_standings_record = new_rec
        scan.standings_data = cur
        scan.standings_silent_refresh = True
        return scan
    d_changes = diff_rows(dict(sw.get("drivers") or {}), new_st["drivers"], compare_time=False)
    c_changes = (
        diff_rows(dict(sw.get("constructors") or {}), new_st["constructors"], compare_time=False)
        if new_st["constructors"]
        else []
    )
    if not (d_changes or c_changes):
        return scan
    # Keep ONE message per amendment: attach standings changes to the newest round whose results
    # changed in this scan (e.g. an older round amended while a newer round's standings are pinned).
    if scan.rounds:
        ra = scan.rounds[max(scan.rounds, key=lambda k: (int(k[0]) if k[0].isdigit() else 0, k[1]))]
    else:
        ra = scan.rounds.setdefault(
            (t_season, t_round),
            RoundAmendment(t_season, t_round, str(sw.get("gp_name") or "Grand Prix")),
        )
    if d_changes:
        ra.sections.append(AmendmentSection("🏆 Drivers' Championship", "drivers", d_changes))
    if c_changes:
        new_rec["constructors"] = new_st["constructors"]
        ra.sections.append(
            AmendmentSection("🏗 Constructors' Championship", "constructors", c_changes)
        )
    scan.new_standings_record = new_rec
    scan.standings_data = cur
    scan.standings_changed = True
    return scan


def serialize_sections(sections: list[AmendmentSection]) -> list[dict[str, Any]]:
    """JSON-safe form of amendment sections (stored so a later scan can merge into the post)."""
    return [
        {"label": sec.label, "kind": sec.kind, "changes": [asdict(c) for c in sec.changes]}
        for sec in sections
    ]


def deserialize_sections(raw: list[dict[str, Any]] | None) -> list[AmendmentSection]:
    out: list[AmendmentSection] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        changes = [
            RowChange(**{k: str(v) for k, v in c.items() if k in RowChange.__dataclass_fields__})
            for c in item.get("changes") or []
            if isinstance(c, dict)
        ]
        out.append(
            AmendmentSection(str(item.get("label") or ""), str(item.get("kind") or ""), changes)
        )
    return out


def merge_sections(
    earlier: list[AmendmentSection], later: list[AmendmentSection]
) -> list[AmendmentSection]:
    """Combine two amendment scans: keep the earliest "old" and the latest "new" value per row."""
    merged: dict[str, AmendmentSection] = {}
    order: list[str] = []
    for sec in [*earlier, *later]:
        if sec.kind not in merged:
            merged[sec.kind] = AmendmentSection(sec.label, sec.kind, [])
            order.append(sec.kind)
        target = merged[sec.kind]
        by_name = {c.name: c for c in target.changes}
        for c in sec.changes:
            prev = by_name.get(c.name)
            if prev is None:
                target.changes.append(RowChange(**asdict(c)))
                by_name[c.name] = target.changes[-1]
            else:
                prev.new_position = c.new_position
                prev.new_points = c.new_points
                prev.new_time = c.new_time
    result: list[AmendmentSection] = []
    for kind in order:
        sec = merged[kind]
        sec.changes = [
            c
            for c in sec.changes
            if (c.old_position, c.old_points, c.old_time)
            != (c.new_position, c.new_points, c.new_time)
        ]
        sec.changes.sort(key=_pos_sort_key)
        if sec.changes:
            result.append(sec)
    return result


def reply_target_for(records: dict[str, dict[str, Any]], season: str, round_num: int) -> int | None:
    """Reply under the race post, else the sprint post, else the Q3 post of that round."""
    for kind in RESULT_KINDS:
        mid = (records.get(result_watch_key(season, round_num, kind)) or {}).get("message_id")
        if mid is not None:
            return int(mid)
    return None
