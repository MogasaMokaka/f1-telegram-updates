"""Persistent state management (state.json) with atomic writes, rollover, and health."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

DEFAULT_STATE_PATH = Path(__file__).resolve().parent.parent / "state.json"


class RoundRef(TypedDict):
    """Canonical pointer to a completed session round."""

    season: str
    round: int


class SourceHealthEntry(TypedDict, total=False):
    """Per-source health status tracked in state.json."""

    ok: bool
    since: str


@dataclass
class BotState:
    """Tracks everything posted to Telegram, season state, and health metrics."""

    active_season: str | None = None
    posted_fia_docs: list[str] = field(default_factory=list)
    posted_fia_doc_keys: list[str] = field(default_factory=list)
    fia_doc_records: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_race: RoundRef | dict[str, Any] | None = None
    last_qualifying: RoundRef | dict[str, Any] | None = None
    last_sprint_qualifying: RoundRef | dict[str, Any] | None = None
    last_sprint: RoundRef | dict[str, Any] | None = None
    calendar_hash: str | None = None
    calendar_structure_hash: str | None = None
    last_weekly_post_date: str | None = None
    last_run: str | None = None
    # Phase 3b tracking fields
    posted_reminders: list[str] = field(default_factory=list)
    posted_live: list[str] = field(default_factory=list)
    posted_previews: list[str] = field(default_factory=list)
    posted_weather: list[str] = field(default_factory=list)
    posted_grids: list[str] = field(default_factory=list)
    posted_recaps: list[str] = field(default_factory=list)
    posted_title_fights: list[str] = field(default_factory=list)
    last_countdown_date: str | None = None
    pinned_standings_message_id: int | None = None
    previous_season_pinned_standings_id: int | None = None
    # Part A & Phase 3c tracking fields
    fia_summons_threads: dict[str, int] = field(default_factory=dict)
    session_status_messages: dict[str, dict[str, Any]] = field(default_factory=dict)
    posted_practices: list[str] = field(default_factory=list)
    posted_session_recaps: list[str] = field(default_factory=list)
    posted_strategies: list[str] = field(default_factory=list)
    posted_testing_days: list[str] = field(default_factory=list)
    posted_youtube_videos: list[str] = field(default_factory=list)
    youtube_shorts_cache: dict[str, bool] = field(default_factory=dict)
    sent_message_ids: list[int] = field(default_factory=list)
    # Hardening & health tracking
    error_alert_timestamps: dict[str, str] = field(default_factory=dict)
    source_status: dict[str, dict[str, Any]] = field(default_factory=dict)
    health_stats: dict[str, Any] = field(default_factory=dict)
    last_health_post_date: str | None = None
    # Phase 5 tracking fields
    active_polls: dict[str, dict[str, Any]] = field(default_factory=dict)
    posted_charts: list[str] = field(default_factory=list)
    posted_teammate_battles: list[str] = field(default_factory=list)
    last_channel_description: str | None = None
    description_permission_missing: bool = False
    penalty_points: dict[str, Any] = field(default_factory=dict)
    last_penalty_summary_month: str | None = None
    # Polish 4: fast-run source gating & caches
    source_last_checked: dict[str, str] = field(default_factory=dict)
    cached_active_calendar: dict[str, Any] | None = None
    cached_season_calendars: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_calendar_post_at: str | None = None
    recent_post_hashes: dict[str, str] = field(default_factory=dict)
    cached_per_round_standings: dict[str, Any] = field(default_factory=dict)
    # Final polish: 13-month pruning timestamps
    fia_doc_timestamps: dict[str, str] = field(default_factory=dict)
    youtube_video_timestamps: dict[str, str] = field(default_factory=dict)
    # Phase 6A: Season review tracking
    posted_season_reviews: list[str] = field(default_factory=list)
    pending_season_review: dict[str, Any] | None = None
    # Phase 6G: Last-posted canonical summary for channel <-> site/data consistency check
    last_posted_summary: dict[str, Any] = field(default_factory=dict)
    # Amended-results detection: snapshots of posted results/standings watched for 7 days
    result_watch: dict[str, dict[str, Any]] = field(default_factory=dict)
    standings_watch: dict[str, Any] | None = None
    posted_amendments: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Delivery ledger: posts whose Telegram answer was unclear ("checking" -> sent/resent/unclear)
    pending_posts: list[dict[str, Any]] = field(default_factory=list)
    # Telegram outage memory: {"since": iso, "alerted": bool}
    telegram_outage: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.posted_fia_docs:
            from bot.fia_documents import fia_url_identity_key

            seen_k = set(self.posted_fia_doc_keys)
            for u in self.posted_fia_docs:
                uk = fia_url_identity_key(u)
                if uk and uk not in seen_k:
                    self.posted_fia_doc_keys.append(uk)
                    seen_k.add(uk)

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_season": self.active_season,
            "posted_fia_docs": list(self.posted_fia_docs),
            "posted_fia_doc_keys": list(self.posted_fia_doc_keys),
            "fia_doc_records": dict(self.fia_doc_records),
            "last_race": self.last_race,
            "last_qualifying": self.last_qualifying,
            "last_sprint_qualifying": self.last_sprint_qualifying,
            "last_sprint": self.last_sprint,
            "calendar_hash": self.calendar_hash,
            "calendar_structure_hash": self.calendar_structure_hash,
            "last_weekly_post_date": self.last_weekly_post_date,
            "last_run": self.last_run,
            "posted_reminders": list(self.posted_reminders),
            "posted_live": list(self.posted_live),
            "posted_previews": list(self.posted_previews),
            "posted_weather": list(self.posted_weather),
            "posted_grids": list(self.posted_grids),
            "posted_recaps": list(self.posted_recaps),
            "posted_title_fights": list(self.posted_title_fights),
            "last_countdown_date": self.last_countdown_date,
            "pinned_standings_message_id": self.pinned_standings_message_id,
            "previous_season_pinned_standings_id": self.previous_season_pinned_standings_id,
            "fia_summons_threads": dict(self.fia_summons_threads),
            "session_status_messages": dict(self.session_status_messages),
            "posted_practices": list(self.posted_practices),
            "posted_session_recaps": list(self.posted_session_recaps),
            "posted_strategies": list(self.posted_strategies),
            "posted_testing_days": list(self.posted_testing_days),
            "posted_youtube_videos": list(self.posted_youtube_videos),
            "youtube_shorts_cache": dict(self.youtube_shorts_cache),
            "sent_message_ids": list(self.sent_message_ids),
            "error_alert_timestamps": dict(self.error_alert_timestamps),
            "source_status": dict(self.source_status),
            "health_stats": dict(self.health_stats),
            "last_health_post_date": self.last_health_post_date,
            "active_polls": dict(self.active_polls),
            "posted_charts": list(self.posted_charts),
            "posted_teammate_battles": list(self.posted_teammate_battles),
            "last_channel_description": self.last_channel_description,
            "description_permission_missing": bool(self.description_permission_missing),
            "penalty_points": dict(self.penalty_points),
            "last_penalty_summary_month": self.last_penalty_summary_month,
            "source_last_checked": dict(self.source_last_checked),
            "cached_active_calendar": self.cached_active_calendar,
            "cached_season_calendars": {
                str(k): dict(v) for k, v in self.cached_season_calendars.items()
            },
            "last_calendar_post_at": self.last_calendar_post_at,
            "recent_post_hashes": dict(self.recent_post_hashes),
            "cached_per_round_standings": dict(self.cached_per_round_standings),
            "fia_doc_timestamps": dict(self.fia_doc_timestamps),
            "youtube_video_timestamps": dict(self.youtube_video_timestamps),
            "posted_season_reviews": list(self.posted_season_reviews),
            "pending_season_review": (
                dict(self.pending_season_review)
                if isinstance(self.pending_season_review, dict)
                else None
            ),
            "last_posted_summary": dict(self.last_posted_summary),
            "result_watch": {k: dict(v) for k, v in self.result_watch.items()},
            "standings_watch": (
                dict(self.standings_watch) if isinstance(self.standings_watch, dict) else None
            ),
            "posted_amendments": {k: dict(v) for k, v in self.posted_amendments.items()},
            "pending_posts": [dict(p) for p in self.pending_posts],
            "telegram_outage": dict(self.telegram_outage),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BotState:
        from bot.fia_documents import fia_url_identity_key

        posted_urls = list(data.get("posted_fia_docs") or [])
        raw_keys = [str(k) for k in (data.get("posted_fia_doc_keys") or [])]
        seen_k = set(raw_keys)
        # Migrate any existing posted_fia_docs URLs into canonical identity keys
        for u in posted_urls:
            uk = fia_url_identity_key(u)
            if uk and uk not in seen_k:
                raw_keys.append(uk)
                seen_k.add(uk)
        raw_records: dict[str, dict[str, Any]] = {}
        for k, v in (data.get("fia_doc_records") or {}).items():
            if isinstance(v, dict):
                raw_records[str(k)] = dict(v)

        return cls(
            active_season=data.get("active_season"),
            posted_fia_docs=posted_urls,
            posted_fia_doc_keys=raw_keys,
            fia_doc_records=raw_records,
            last_race=data.get("last_race"),
            last_qualifying=data.get("last_qualifying"),
            last_sprint_qualifying=data.get("last_sprint_qualifying"),
            last_sprint=data.get("last_sprint"),
            calendar_hash=data.get("calendar_hash"),
            calendar_structure_hash=data.get("calendar_structure_hash"),
            last_weekly_post_date=data.get("last_weekly_post_date"),
            last_run=data.get("last_run"),
            posted_reminders=list(data.get("posted_reminders") or []),
            posted_live=list(data.get("posted_live") or []),
            posted_previews=list(data.get("posted_previews") or []),
            posted_weather=list(data.get("posted_weather") or []),
            posted_grids=list(data.get("posted_grids") or []),
            posted_recaps=list(data.get("posted_recaps") or []),
            posted_title_fights=list(data.get("posted_title_fights") or []),
            last_countdown_date=data.get("last_countdown_date"),
            pinned_standings_message_id=data.get("pinned_standings_message_id"),
            previous_season_pinned_standings_id=data.get("previous_season_pinned_standings_id"),
            fia_summons_threads={
                str(k): int(v) for k, v in (data.get("fia_summons_threads") or {}).items()
            },
            session_status_messages=dict(data.get("session_status_messages") or {}),
            posted_practices=list(data.get("posted_practices") or []),
            posted_session_recaps=list(data.get("posted_session_recaps") or []),
            posted_strategies=list(data.get("posted_strategies") or []),
            posted_testing_days=list(data.get("posted_testing_days") or []),
            posted_youtube_videos=list(data.get("posted_youtube_videos") or []),
            youtube_shorts_cache={
                str(k): bool(v) for k, v in (data.get("youtube_shorts_cache") or {}).items()
            },
            sent_message_ids=[int(x) for x in (data.get("sent_message_ids") or [])],
            error_alert_timestamps=dict(data.get("error_alert_timestamps") or {}),
            source_status=dict(data.get("source_status") or {}),
            health_stats=dict(data.get("health_stats") or {}),
            last_health_post_date=data.get("last_health_post_date"),
            active_polls=dict(data.get("active_polls") or {}),
            posted_charts=list(data.get("posted_charts") or []),
            posted_teammate_battles=list(data.get("posted_teammate_battles") or []),
            last_channel_description=data.get("last_channel_description"),
            description_permission_missing=bool(data.get("description_permission_missing", False)),
            penalty_points=dict(data.get("penalty_points") or {}),
            last_penalty_summary_month=data.get("last_penalty_summary_month"),
            source_last_checked={
                str(k): str(v) for k, v in (data.get("source_last_checked") or {}).items()
            },
            cached_active_calendar=data.get("cached_active_calendar"),
            cached_season_calendars={
                str(k): dict(v)
                for k, v in (data.get("cached_season_calendars") or {}).items()
                if isinstance(v, dict)
            },
            last_calendar_post_at=data.get("last_calendar_post_at"),
            recent_post_hashes={
                str(k): str(v) for k, v in (data.get("recent_post_hashes") or {}).items()
            },
            cached_per_round_standings=dict(data.get("cached_per_round_standings") or {}),
            fia_doc_timestamps={
                str(k): str(v) for k, v in (data.get("fia_doc_timestamps") or {}).items()
            },
            youtube_video_timestamps={
                str(k): str(v) for k, v in (data.get("youtube_video_timestamps") or {}).items()
            },
            posted_season_reviews=[str(x) for x in (data.get("posted_season_reviews") or [])],
            pending_season_review=(
                dict(data["pending_season_review"])
                if isinstance(data.get("pending_season_review"), dict)
                else None
            ),
            last_posted_summary=dict(data.get("last_posted_summary") or {}),
            result_watch={
                str(k): dict(v)
                for k, v in (data.get("result_watch") or {}).items()
                if isinstance(v, dict)
            },
            standings_watch=(
                dict(data["standings_watch"])
                if isinstance(data.get("standings_watch"), dict)
                else None
            ),
            posted_amendments={
                str(k): dict(v)
                for k, v in (data.get("posted_amendments") or {}).items()
                if isinstance(v, dict)
            },
            pending_posts=[
                dict(p) for p in (data.get("pending_posts") or []) if isinstance(p, dict)
            ],
            telegram_outage=dict(data.get("telegram_outage") or {}),
        )


def prune_old_state(
    state: BotState,
    now_utc: datetime,
    *,
    max_age_days: int = 395,
) -> int:
    """Drop seen FIA doc IDs, YouTube video IDs, and penalty point records older than 13 months."""
    from datetime import timedelta

    cutoff_dt = now_utc.astimezone(UTC) - timedelta(days=max_age_days)
    cutoff_date = cutoff_dt.date()
    removed = 0

    def _is_expired(iso_str: str | None) -> bool:
        if not iso_str:
            return False
        try:
            dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(UTC)
            return dt < cutoff_dt
        except ValueError:
            return False

    # 1. Prune FIA docs older than 13 months
    kept_fia: list[str] = []
    pruned_urls: set[str] = set()
    for url in state.posted_fia_docs:
        ts = state.fia_doc_timestamps.get(url)
        if _is_expired(ts):
            state.fia_doc_timestamps.pop(url, None)
            pruned_urls.add(url)
            removed += 1
        else:
            kept_fia.append(url)
    state.posted_fia_docs = kept_fia

    # Prune FIA doc records & identity keys older than 13 months
    pruned_keys: set[str] = set()
    for key, rec in list(state.fia_doc_records.items()):
        ts = str(rec.get("updated_at") or "")
        if _is_expired(ts):
            state.fia_doc_records.pop(key, None)
            pruned_keys.add(key)
    if pruned_urls or pruned_keys:
        from bot.fia_documents import fia_url_identity_key

        still_live_keys = {fia_url_identity_key(u) for u in kept_fia}
        pruned_url_keys = {fia_url_identity_key(u) for u in pruned_urls} - still_live_keys
        drop_keys = pruned_keys | pruned_url_keys
        if drop_keys:
            state.posted_fia_doc_keys = [k for k in state.posted_fia_doc_keys if k not in drop_keys]

    # 2. Prune YouTube video IDs older than 13 months
    kept_yt: list[str] = []
    for vid in state.posted_youtube_videos:
        ts = state.youtube_video_timestamps.get(vid)
        if _is_expired(ts):
            state.youtube_video_timestamps.pop(vid, None)
            removed += 1
        else:
            kept_yt.append(vid)
    state.posted_youtube_videos = kept_yt

    # 3. Prune penalty point records older than 13 months
    empty_drivers: list[str] = []
    for drv, rec in list(state.penalty_points.items()):
        entries = list(rec.get("entries") or [])
        kept_entries = []
        pruned_here = 0
        for e in entries:
            d_str = str(e.get("date") or "")[:10]
            try:
                ed = datetime.strptime(d_str, "%Y-%m-%d").date()
                if ed < cutoff_date:
                    pruned_here += 1
                    continue
            except ValueError:
                pass
            kept_entries.append(e)
        if pruned_here > 0:
            removed += pruned_here
            rec["entries"] = kept_entries
            if kept_entries:
                rec["total_12m"] = sum(int(x.get("points") or 0) for x in kept_entries)
            else:
                empty_drivers.append(drv)
    for drv in empty_drivers:
        state.penalty_points.pop(drv, None)

    # 4. Prune 7-day content-hash safety net entries older than 14 days
    hash_cutoff = now_utc.astimezone(UTC) - timedelta(days=14)
    stale_hashes: list[str] = []
    for hkey, hts in state.recent_post_hashes.items():
        try:
            hdt = datetime.fromisoformat(str(hts).replace("Z", "+00:00")).astimezone(UTC)
            if hdt < hash_cutoff:
                stale_hashes.append(hkey)
        except ValueError:
            stale_hashes.append(hkey)
    for hkey in stale_hashes:
        state.recent_post_hashes.pop(hkey, None)
        removed += 1

    return removed


def is_source_due(
    state: BotState,
    source: str,
    now_utc: datetime,
    interval_minutes: int,
) -> bool:
    """Return True if `source` has never been checked or >= interval_minutes have elapsed."""
    if interval_minutes <= 0:
        return True
    last_iso = state.source_last_checked.get(source)
    if not last_iso:
        return True
    try:
        last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return True
    return (now_utc - last_dt).total_seconds() >= interval_minutes * 60


def rollover_season(state: BotState, new_season: str) -> bool:
    """Reset per-season state when a new season starts, preserving posted ID history."""
    if not new_season or not str(new_season).isdigit():
        return False
    if state.active_season and str(state.active_season).isdigit():
        if int(new_season) <= int(state.active_season):
            return False
    elif (
        state.last_race
        and str(state.last_race.get("season", "")).isdigit()
        and int(new_season) <= int(state.last_race["season"])
    ):
        state.active_season = str(state.last_race["season"])
        return False

    state.active_season = str(new_season)
    state.last_race = None
    state.last_qualifying = None
    state.last_sprint_qualifying = None
    state.last_sprint = None
    state.fia_summons_threads = {}
    state.session_status_messages = {}
    state.last_posted_summary = {}
    if state.pinned_standings_message_id is not None:
        state.previous_season_pinned_standings_id = state.pinned_standings_message_id
        state.pinned_standings_message_id = None
    return True


def record_source_health(state: BotState, source: str, ok: bool, now_iso: str) -> None:
    """Track ok / failing since <time> for Jolpica, OpenF1, FIA, YouTube, Telegram."""
    prev = state.source_status.get(source) or {}
    if ok:
        state.source_status[source] = {"ok": True}
    else:
        since = prev.get("since") if prev.get("ok") is False and prev.get("since") else now_iso
        state.source_status[source] = {"ok": False, "since": since}


def load_state(path: Path = DEFAULT_STATE_PATH) -> BotState | None:
    """Load BotState from state.json, or return None if the file does not exist."""
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid state file {path}: expected JSON object.")
    return BotState.from_dict(raw)


def save_state(state: BotState, path: Path = DEFAULT_STATE_PATH) -> None:
    """Atomically write BotState to state.json (temp file + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(state.to_dict(), indent=2, sort_keys=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".state_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
        raise


def make_round_ref(season: str | int | None, round_num: str | int | None) -> RoundRef | None:
    """Create a canonical {season, round} marker, or None if missing."""
    if not season or round_num is None or str(round_num).strip() == "":
        return None
    s_str = str(season).strip()
    r_str = str(round_num).strip()
    if not r_str.isdigit():
        return None
    return {"season": s_str, "round": int(r_str)}


def is_newer_round(
    candidate: RoundRef | dict[str, Any] | None,
    previous: RoundRef | dict[str, Any] | None,
    *,
    min_season: str | int | None = None,
) -> bool:
    """Return True if candidate {season, round} is newer than previous and >= min_season."""
    if candidate is None:
        return False
    cand_season = int(candidate["season"]) if str(candidate["season"]).isdigit() else 0
    if min_season is not None and str(min_season).isdigit() and cand_season < int(min_season):
        return False
    if previous is None:
        return True
    cand_key = (cand_season, int(candidate["round"]))
    prev_key = (
        int(previous["season"]) if str(previous["season"]).isdigit() else 0,
        int(previous["round"]),
    )
    return cand_key > prev_key


def compute_calendar_hashes(calendar: dict[str, Any]) -> tuple[str, str]:
    """Compute (full_hash, structure_hash) for a normalized calendar dict."""
    season = str(calendar.get("season") or "")
    events = calendar.get("events") or []

    full_payload = {
        "season": season,
        "events": [
            {
                "round": ev.get("round"),
                "name": ev.get("name"),
                "venue": ev.get("venue"),
                "start_date": ev.get("start_date"),
                "end_date": ev.get("end_date"),
                "is_sprint": bool(ev.get("is_sprint")),
                "tbc": bool(ev.get("tbc")),
                "sessions": dict(sorted((ev.get("sessions") or {}).items())),
            }
            for ev in events
        ],
    }
    structure_payload = {
        "season": season,
        "events": [
            {
                "round": ev.get("round"),
                "name": ev.get("name"),
                "start_date": ev.get("start_date"),
                "end_date": ev.get("end_date"),
            }
            for ev in events
        ],
    }

    full_hash = hashlib.sha256(
        json.dumps(full_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    structure_hash = hashlib.sha256(
        json.dumps(structure_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return full_hash, structure_hash


def calendar_events_signature(calendar: dict[str, Any] | None) -> str | None:
    """Source-agnostic signature of a calendar's season, rounds, names, dates, and sprint flags."""
    if not calendar or not calendar.get("events"):
        return None
    season = str(calendar.get("season") or "")
    items = []
    for ev in calendar.get("events") or []:
        name_norm = str(ev.get("name") or "").strip().lower()
        name_norm = name_norm.removesuffix(" grand prix").strip()
        items.append(
            {
                "round": ev.get("round"),
                "name": name_norm,
                "start_date": str(ev.get("start_date") or "")[:10],
                "end_date": str(ev.get("end_date") or "")[:10],
                "is_sprint": bool(ev.get("is_sprint")),
            }
        )
    items.sort(key=lambda x: (str(x["start_date"]), x["round"] if x["round"] is not None else 999))
    payload = {"season": season, "events": items}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def should_run_weekly_keepalive(state: BotState, now: datetime | None = None) -> bool:
    """Return True once on Monday (UTC) if last_run is not already from today."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    if now_utc.weekday() != 0:
        return False
    today_str = now_utc.strftime("%Y-%m-%d")
    return not (state.last_run and state.last_run.startswith(today_str))
