"""Jolpica (Ergast-compatible) F1 API client and calendar fallback."""

from __future__ import annotations

from datetime import datetime, timezone
import time
from typing import Any

import requests

BASE_URL = "https://api.jolpi.ca/ergast/f1"
SPORTSTIMES_CALENDAR_URL = "https://raw.githubusercontent.com/sportstimes/f1/main/_db/f1/{season}.json"
DEFAULT_TIMEOUT = 10
DEFAULT_RETRIES = 2
RETRY_BACKOFF_SECONDS = 1.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MIN_COMPLETE_SEASON_ROUNDS = 15


class F1DataError(RuntimeError):
    """Raised when fetching or parsing F1 data fails."""


def _fetch_json_url(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
    require_mrdata: bool = True,
) -> dict[str, Any]:
    """Fetch JSON from a URL with timeout, retry handling, and clear errors."""
    client = session or requests
    last_error: Exception | None = None
    total_attempts = max(1, retries + 1)

    for attempt in range(1, total_attempts + 1):
        try:
            response = client.get(
                url,
                params=params,
                timeout=timeout,
                headers={"Accept": "application/json", "User-Agent": "f1-telegram-updates/1.0"},
            )
        except requests.Timeout as exc:
            last_error = F1DataError(
                f"Request to {url} timed out after {timeout}s (attempt {attempt}/{total_attempts})."
            )
            last_error.__cause__ = exc
        except requests.RequestException as exc:
            last_error = F1DataError(
                f"Network error requesting {url} (attempt {attempt}/{total_attempts}): {exc}"
            )
            last_error.__cause__ = exc
        else:
            if response.status_code in RETRYABLE_STATUS_CODES:
                last_error = F1DataError(
                    f"API returned HTTP {response.status_code} for {url} "
                    f"(attempt {attempt}/{total_attempts})."
                )
            elif not response.ok:
                raise F1DataError(
                    f"API returned HTTP {response.status_code} for {url}: "
                    f"{response.text[:200].strip() or response.reason}"
                )
            else:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise F1DataError(f"Invalid JSON received from {url}: {exc}") from exc
                if not isinstance(data, dict):
                    raise F1DataError(f"Unexpected JSON payload from {url}: expected object.")
                if require_mrdata and "MRData" not in data:
                    raise F1DataError(f"Unexpected Jolpica payload structure from {url}: missing 'MRData'.")
                return data

        if attempt < total_attempts:
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)

    assert last_error is not None
    raise last_error


def _fetch_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    url = f"{BASE_URL}/{path.lstrip('/')}"
    return _fetch_json_url(
        url,
        params=params,
        timeout=timeout,
        retries=retries,
        session=session,
        require_mrdata=True,
    )


def fetch_season_schedule(
    season: str | int = "current",
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the F1 schedule for the given season (default: 'current')."""
    return _fetch_json(
        f"{season}.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_sportstimes_calendar(
    season: int,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch an F1 season calendar from sportstimes/f1 on GitHub (MIT License)."""
    url = SPORTSTIMES_CALENDAR_URL.format(season=season)
    return _fetch_json_url(
        url,
        timeout=timeout,
        retries=retries,
        session=session,
        require_mrdata=False,
    )


def normalize_jolpica_schedule(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Jolpica schedule payload into a unified calendar dict."""
    race_table = data.get("MRData", {}).get("RaceTable", {})
    season = str(race_table.get("season") or "")
    events: list[dict[str, Any]] = []

    session_key_map = [
        ("FirstPractice", "fp1"),
        ("SecondPractice", "fp2"),
        ("ThirdPractice", "fp3"),
        ("SprintQualifying", "sprintQualifying"),
        ("Sprint", "sprint"),
        ("Qualifying", "qualifying"),
    ]

    for race in race_table.get("Races", []):
        sessions: dict[str, str] = {}
        dates: list[str] = []
        for jolpica_key, norm_key in session_key_map:
            sess = race.get(jolpica_key)
            if isinstance(sess, dict) and sess.get("date"):
                d = str(sess["date"])
                t = str(sess.get("time") or "")
                dates.append(d)
                sessions[norm_key] = f"{d}T{t}" if t else d

        if race.get("date"):
            d = str(race["date"])
            t = str(race.get("time") or "")
            dates.append(d)
            sessions["gp"] = f"{d}T{t}" if t else d

        circuit = race.get("Circuit", {})
        loc = circuit.get("Location", {})
        venue = str(loc.get("locality") or circuit.get("circuitName") or "")
        start_date = min(dates) if dates else str(race.get("date") or "")
        end_date = max(dates) if dates else str(race.get("date") or "")
        has_times = any("T" in val for val in sessions.values())

        events.append(
            {
                "round": int(race["round"]) if str(race.get("round", "")).isdigit() else None,
                "name": str(race.get("raceName") or "Grand Prix"),
                "venue": venue,
                "circuit": str(circuit.get("circuitName") or ""),
                "start_date": start_date,
                "end_date": end_date,
                "is_sprint": "sprint" in sessions or "sprintQualifying" in sessions,
                "tbc": not has_times,
                "sessions": sessions,
            }
        )

    return {"season": season, "source": "jolpica", "events": events}


def normalize_sportstimes_calendar(data: dict[str, Any], season: int | str) -> dict[str, Any]:
    """Normalize a sportstimes/f1 calendar JSON payload into a unified calendar dict."""
    events: list[dict[str, Any]] = []
    for race in data.get("races", []):
        raw_name = str(race.get("name") or "Grand Prix").strip()
        if "grand prix" not in raw_name.lower() and "testing" not in raw_name.lower():
            gp_name = f"{raw_name} Grand Prix"
        else:
            gp_name = raw_name

        sessions_raw = race.get("sessions") or {}
        sessions: dict[str, str] = {str(k): str(v) for k, v in sessions_raw.items() if v}

        parsed_dates: list[str] = []
        for iso_val in sessions.values():
            try:
                dt = datetime.fromisoformat(iso_val.replace("Z", "+00:00")).astimezone(timezone.utc)
                parsed_dates.append(dt.strftime("%Y-%m-%d"))
            except ValueError:
                if len(iso_val) >= 10:
                    parsed_dates.append(iso_val[:10])

        start_date = min(parsed_dates) if parsed_dates else ""
        end_date = max(parsed_dates) if parsed_dates else ""

        events.append(
            {
                "round": race.get("round"),
                "name": gp_name,
                "venue": str(race.get("location") or ""),
                "circuit": "",
                "start_date": start_date,
                "end_date": end_date,
                "is_sprint": "sprint" in sessions or "sprintQualifying" in sessions,
                "tbc": bool(race.get("tbc", False)),
                "sessions": sessions,
            }
        )

    events.sort(key=lambda e: (e["start_date"] or "9999-12-31", e["round"] or 999))
    return {"season": str(season), "source": "sportstimes", "events": events}


def fetch_season_calendar(
    season: int,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch a season calendar from Jolpica, falling back to sportstimes/f1 if empty/incomplete."""
    jolpica_cal: dict[str, Any] | None = None
    try:
        raw = fetch_season_schedule(season, timeout=timeout, retries=retries, session=session)
        jolpica_cal = normalize_jolpica_schedule(raw)
        if len(jolpica_cal["events"]) >= MIN_COMPLETE_SEASON_ROUNDS:
            return jolpica_cal
    except F1DataError:
        jolpica_cal = None

    try:
        st_raw = fetch_sportstimes_calendar(season, timeout=timeout, retries=retries, session=session)
        return normalize_sportstimes_calendar(st_raw, season)
    except F1DataError:
        if jolpica_cal is not None:
            return jolpica_cal
        raise


def fetch_last_race_results(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the full classification of the most recent completed race."""
    return _fetch_json(
        "current/last/results.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_last_qualifying_results(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the most recent qualifying session results."""
    return _fetch_json(
        "current/last/qualifying.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_last_sprint_results(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the most recent sprint race results."""
    return _fetch_json(
        "current/last/sprint.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_driver_standings(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the current season driver championship standings."""
    return _fetch_json(
        "current/driverstandings.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_constructor_standings(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch the current season constructor championship standings."""
    return _fetch_json(
        "current/constructorstandings.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )
