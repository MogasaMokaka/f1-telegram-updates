"""Jolpica (Ergast-compatible) F1 API client and calendar fallback."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any, TypedDict

import requests

from bot.names import normalize_driver_name

logger = logging.getLogger(__name__)


class DriverInfo(TypedDict, total=False):
    """Ergast/Jolpica driver object."""

    driverId: str
    permanentNumber: str
    code: str
    givenName: str
    familyName: str


class ConstructorInfo(TypedDict, total=False):
    """Ergast/Jolpica constructor object."""

    constructorId: str
    name: str
    nationality: str


class RaceResultRow(TypedDict, total=False):
    """Single driver row from an Ergast/Jolpica race or sprint Results list."""

    position: str
    positionText: str
    points: str
    grid: str
    laps: str
    status: str
    Driver: DriverInfo
    Constructor: ConstructorInfo
    Time: dict[str, Any]
    FastestLap: dict[str, Any]


class DriverStandingRow(TypedDict, total=False):
    """Single row from Ergast/Jolpica DriverStandings."""

    position: str
    positionText: str
    points: str
    wins: str
    Driver: DriverInfo
    Constructors: list[ConstructorInfo]


class ConstructorStandingRow(TypedDict, total=False):
    """Single row from Ergast/Jolpica ConstructorStandings."""

    position: str
    positionText: str
    points: str
    wins: str
    Constructor: ConstructorInfo


BASE_URL = "https://api.jolpi.ca/ergast/f1"
SPORTSTIMES_CALENDAR_URL = (
    "https://raw.githubusercontent.com/sportstimes/f1/main/_db/f1/{season}.json"
)
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
DEFAULT_TIMEOUT = 10
DEFAULT_RETRIES = 2
RETRY_BACKOFF_SECONDS = 1.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
MIN_COMPLETE_SEASON_ROUNDS = 15

_JOLPICA_SESSION = requests.Session()
_JOLPICA_SESSION.headers.update(
    {"Accept": "application/json", "User-Agent": "f1-telegram-updates/1.0"}
)


class F1DataError(RuntimeError):
    """Raised when fetching or parsing F1 data fails."""


class NoRaceYetError(F1DataError):
    """Jolpica answered, but the new season has no finished race yet (1 January until round 1)."""


def _parse_retry_after(header_val: str | None) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date) clamped to [0.5, 30.0]s."""
    if not header_val:
        return None
    raw = str(header_val).strip()
    if not raw:
        return None
    try:
        secs = float(raw)
        if secs > 0:
            return max(0.5, min(30.0, secs))
        return 0.5
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt.astimezone(UTC) - datetime.now(UTC)).total_seconds()
        return max(0.5, min(30.0, delta))
    except (TypeError, ValueError):
        return None


def _fetch_json_url(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
    require_mrdata: bool = True,
) -> dict[str, Any]:
    """Fetch JSON with timeout, Retry-After 429 backoff, retries, and clear errors."""
    client = session or _JOLPICA_SESSION
    last_error: Exception | None = None
    total_attempts = max(1, retries + 1)

    for attempt in range(1, total_attempts + 1):
        sleep_seconds: float | None = None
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
                if response.status_code == 429:
                    ra = _parse_retry_after(
                        response.headers.get("Retry-After")
                        if hasattr(response, "headers") and response.headers is not None
                        else None
                    )
                    exp_wait = min(15.0, 2.0 * (2 ** (attempt - 1)))
                    sleep_seconds = max(ra, exp_wait) if ra is not None else exp_wait
            elif response.status_code == 404 and "Race round not found" in response.text:
                raise NoRaceYetError(f"No finished race yet for {url}.")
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
                    raise F1DataError(
                        f"Unexpected Jolpica payload structure from {url}: missing 'MRData'."
                    )
                return data

        if attempt < total_attempts:
            wait_s = (
                sleep_seconds if sleep_seconds is not None else (RETRY_BACKOFF_SECONDS * attempt)
            )
            time.sleep(wait_s)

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
        locality = str(loc.get("locality") or "")
        country = str(loc.get("country") or "")
        venue = locality or str(circuit.get("circuitName") or "")
        lat_raw = loc.get("lat")
        lon_raw = loc.get("long")
        lat = float(lat_raw) if lat_raw is not None and str(lat_raw).strip() else None
        lon = float(lon_raw) if lon_raw is not None and str(lon_raw).strip() else None
        start_date = min(dates) if dates else str(race.get("date") or "")
        end_date = max(dates) if dates else str(race.get("date") or "")
        has_times = any("T" in val for val in sessions.values())

        events.append(
            {
                "round": int(race["round"]) if str(race.get("round", "")).isdigit() else None,
                "name": str(race.get("raceName") or "Grand Prix"),
                "venue": venue,
                "locality": locality,
                "country": country,
                "circuit": str(circuit.get("circuitName") or ""),
                "circuit_id": str(circuit.get("circuitId") or ""),
                "lat": lat,
                "long": lon,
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
                dt = datetime.fromisoformat(iso_val.replace("Z", "+00:00")).astimezone(UTC)
                parsed_dates.append(dt.strftime("%Y-%m-%d"))
            except ValueError:
                if len(iso_val) >= 10:
                    parsed_dates.append(iso_val[:10])

        start_date = min(parsed_dates) if parsed_dates else ""
        end_date = max(parsed_dates) if parsed_dates else ""

        lat_raw = race.get("latitude")
        lon_raw = race.get("longitude")
        lat = float(lat_raw) if lat_raw is not None else None
        lon = float(lon_raw) if lon_raw is not None else None
        location = str(race.get("location") or "")

        events.append(
            {
                "round": race.get("round"),
                "name": gp_name,
                "venue": location,
                "locality": location,
                "country": "",
                "circuit": "",
                "circuit_id": "",
                "lat": lat,
                "long": lon,
                "start_date": start_date,
                "end_date": end_date,
                "is_sprint": "sprint" in sessions or "sprintQualifying" in sessions,
                "tbc": bool(race.get("tbc", False)),
                "sessions": sessions,
            }
        )

    events.sort(key=lambda e: (e["start_date"] or "9999-12-31", e["round"] or 999))
    return {"season": str(season), "source": "sportstimes", "events": events}


def _has_real_session_times(ev: dict[str, Any]) -> bool:
    if ev.get("tbc"):
        return False
    sessions = ev.get("sessions") or {}
    return any("T" in str(v) for v in sessions.values())


def merge_season_calendars(
    jolpica_cal: dict[str, Any] | None,
    sportstimes_cal: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge Jolpica and sportstimes calendars; prefer real times (Jolpica on conflict)."""
    if jolpica_cal and not sportstimes_cal:
        return jolpica_cal
    if sportstimes_cal and not jolpica_cal:
        return sportstimes_cal
    if not jolpica_cal and not sportstimes_cal:
        return {"season": "", "source": "merged", "events": []}

    assert jolpica_cal is not None and sportstimes_cal is not None
    season = str(jolpica_cal.get("season") or sportstimes_cal.get("season") or "")

    def _ev_key(ev: dict[str, Any]) -> str:
        if ev.get("round") is not None:
            return f"r:{ev['round']}"
        return f"n:{str(ev.get('name') or '').strip().lower()}"

    j_by_key = {_ev_key(ev): ev for ev in jolpica_cal.get("events", [])}
    s_by_key = {_ev_key(ev): ev for ev in sportstimes_cal.get("events", [])}

    merged_events: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for key in [*j_by_key.keys(), *s_by_key.keys()]:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        jev = j_by_key.get(key)
        sev = s_by_key.get(key)
        if jev and not sev:
            merged_events.append(dict(jev))
            continue
        if sev and not jev:
            merged_events.append(dict(sev))
            continue
        assert jev is not None and sev is not None

        j_real = _has_real_session_times(jev)
        s_real = _has_real_session_times(sev)
        base = dict(jev)
        j_sessions: dict[str, str] = dict(jev.get("sessions") or {})
        s_sessions: dict[str, str] = dict(sev.get("sessions") or {})

        if j_real and s_real:
            merged_sess = dict(s_sessions)
            for sk, jv in j_sessions.items():
                sv = s_sessions.get(sk)
                if sv and "T" in str(jv) and "T" in str(sv) and str(jv) != str(sv):
                    logger.info(
                        "Calendar time mismatch for %s %s: Jolpica=%s vs sportstimes=%s (Jolpica)",
                        base.get("name"),
                        sk,
                        jv,
                        sv,
                    )
                merged_sess[sk] = jv
            base["sessions"] = merged_sess
            base["tbc"] = False
        elif j_real:
            base["sessions"] = j_sessions
            base["tbc"] = False
        elif s_real:
            base["sessions"] = s_sessions
            base["tbc"] = False
            if sev.get("start_date"):
                base["start_date"] = sev["start_date"]
            if sev.get("end_date"):
                base["end_date"] = sev["end_date"]
            if sev.get("is_sprint"):
                base["is_sprint"] = True
        else:
            base["sessions"] = j_sessions or s_sessions
            base["tbc"] = True

        merged_events.append(base)

    merged_events.sort(key=lambda e: (e.get("start_date") or "9999-12-31", e.get("round") or 999))
    return {"season": season, "source": "merged", "events": merged_events}


def fetch_season_calendar(
    season: int,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch a season calendar using fixed priority: full Jolpica, else sportstimes/f1."""
    jolpica_cal: dict[str, Any] | None = None
    sportstimes_cal: dict[str, Any] | None = None
    last_err: F1DataError | None = None

    try:
        raw = fetch_season_schedule(season, timeout=timeout, retries=retries, session=session)
        parsed_j = normalize_jolpica_schedule(raw)
        if parsed_j.get("events"):
            jolpica_cal = parsed_j
    except F1DataError as exc:
        last_err = exc

    j_events = jolpica_cal.get("events", []) if jolpica_cal else []
    j_is_full = len(j_events) >= 18

    if j_is_full and jolpica_cal is not None:
        return jolpica_cal

    try:
        st_raw = fetch_sportstimes_calendar(
            season, timeout=timeout, retries=retries, session=session
        )
        parsed_s = normalize_sportstimes_calendar(st_raw, season)
        if parsed_s.get("events"):
            sportstimes_cal = parsed_s
    except F1DataError as exc:
        last_err = exc

    if sportstimes_cal is not None:
        return sportstimes_cal
    if jolpica_cal is not None:
        return jolpica_cal
    if last_err is not None:
        raise last_err
    return {"season": str(season), "source": "sportstimes", "events": []}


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
    season: str | int = "current",
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch driver championship standings for a season (default: 'current')."""
    return _fetch_json(
        f"{season}/driverstandings.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_constructor_standings(
    season: str | int = "current",
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch constructor championship standings for a season (default: 'current')."""
    return _fetch_json(
        f"{season}/constructorstandings.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )


def fetch_last_sprint_qualifying_results(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any] | None:
    """Fetch the most recent sprint qualifying results if supported by Jolpica."""
    try:
        return _fetch_json(
            "current/last/sprintqualifying.json",
            params={"limit": 100},
            timeout=timeout,
            retries=retries,
            session=session,
        )
    except F1DataError:
        return None


def fetch_circuit_last_year_history(
    circuit_id: str,
    prev_season: int,
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any] | None:
    """Fetch last year's winner and pole sitter at a given circuit from Jolpica."""
    if not circuit_id:
        return None
    winner = None
    pole = None

    try:
        res_data = _fetch_json(
            f"{prev_season}/circuits/{circuit_id}/results.json",
            params={"limit": 5},
            timeout=timeout,
            retries=retries,
            session=session,
        )
        races = res_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
        if races and races[0].get("Results"):
            d = races[0]["Results"][0].get("Driver", {})
            c = races[0]["Results"][0].get("Constructor", {})
            winner = normalize_driver_name(
                f"{d.get('givenName', '')} {d.get('familyName', '')}".strip()
            )
            if c.get("name"):
                winner += f" ({c['name']})"
    except F1DataError:
        pass

    try:
        q_data = _fetch_json(
            f"{prev_season}/circuits/{circuit_id}/qualifying.json",
            params={"limit": 5},
            timeout=timeout,
            retries=retries,
            session=session,
        )
        races = q_data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
        if races and races[0].get("QualifyingResults"):
            d = races[0]["QualifyingResults"][0].get("Driver", {})
            c = races[0]["QualifyingResults"][0].get("Constructor", {})
            pole = normalize_driver_name(
                f"{d.get('givenName', '')} {d.get('familyName', '')}".strip()
            )
            if c.get("name"):
                pole += f" ({c['name']})"
    except F1DataError:
        pass

    if not winner and not pole:
        return None
    return {"season": prev_season, "winner": winner, "pole": pole}


def fetch_open_meteo_weather(
    lat: float,
    lon: float,
    start_date: str,
    end_date: str,
    *,
    historical: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch daily Fri-Sun weather from Open-Meteo forecast or historical archive (no API key)."""
    url = OPEN_METEO_ARCHIVE_URL if historical else OPEN_METEO_URL
    daily_fields = (
        "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max"
        if historical
        else (
            "temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max"
        )
    )
    return _fetch_json_url(
        url,
        params={
            "latitude": lat,
            "longitude": lon,
            "daily": daily_fields,
            "timezone": "UTC",
            "start_date": start_date,
            "end_date": end_date,
        },
        timeout=timeout,
        retries=retries,
        session=session,
        require_mrdata=False,
    )


def fetch_round_results(season: int | str, round_num: int | str) -> dict[str, Any]:
    """Fetch race results for a specific season and round."""
    return _fetch_json(f"{season}/{round_num}/results.json", params={"limit": 100})


def fetch_round_qualifying(season: int | str, round_num: int | str) -> dict[str, Any]:
    """Fetch qualifying results for a specific season and round."""
    return _fetch_json(f"{season}/{round_num}/qualifying.json", params={"limit": 100})


def fetch_round_sprint(season: int | str, round_num: int | str) -> dict[str, Any]:
    """Fetch sprint results for a specific season and round."""
    return _fetch_json(f"{season}/{round_num}/sprint.json", params={"limit": 100})


def fetch_round_session(season: int | str, round_num: int | str, kind: str) -> dict[str, Any]:
    """Fetch one round's ``race``, ``sprint`` or ``qualifying`` classification."""
    if kind == "race":
        return fetch_round_results(season, round_num)
    if kind == "sprint":
        return fetch_round_sprint(season, round_num)
    if kind == "qualifying":
        return fetch_round_qualifying(season, round_num)
    raise ValueError(f"Unknown session kind: {kind!r}")


def fetch_round_driver_standings(season: int | str, round_num: int | str) -> dict[str, Any]:
    """Fetch driver championship standings after a specific season and round."""
    return _fetch_json(f"{season}/{round_num}/driverstandings.json", params={"limit": 100})


def fetch_round_constructor_standings(season: int | str, round_num: int | str) -> dict[str, Any]:
    """Fetch constructor championship standings after a specific season and round."""
    return _fetch_json(f"{season}/{round_num}/constructorstandings.json", params={"limit": 100})


def fetch_season_drivers(
    season: str | int = "current",
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, str]:
    """Fetch Jolpica season drivers and return {permanentNumber: 'Given Family'}."""
    data = _fetch_json(
        f"{season}/drivers.json",
        params={"limit": 100},
        timeout=timeout,
        retries=retries,
        session=session,
    )
    drivers = data.get("MRData", {}).get("DriverTable", {}).get("Drivers", [])
    mapping: dict[str, str] = {}
    for drv in drivers:
        num = str(drv.get("permanentNumber") or "").strip()
        full = normalize_driver_name(
            f"{drv.get('givenName', '')} {drv.get('familyName', '')}".strip()
        )
        if num and full:
            mapping[num] = full
    return mapping


def fetch_circuit_lap_stats(
    circuit_id: str,
    season_hint: int,
    *,
    is_sprint: bool = False,
    session: requests.Session | None = None,
) -> tuple[int, float] | None:
    """Return (total_laps, avg_lap_seconds) from the most recent race/sprint at circuit_id."""
    if not circuit_id:
        return None
    endpoint_suffix = "sprint.json" if is_sprint else "results.json"
    result_key = "SprintResults" if is_sprint else "Results"
    for yr in (season_hint - 1, season_hint - 2, season_hint - 3):
        if yr < 2021 and is_sprint:
            break
        try:
            data = _fetch_json(f"{yr}/circuits/{circuit_id}/{endpoint_suffix}", session=session)
        except F1DataError:
            continue
        races = data.get("MRData", {}).get("RaceTable", {}).get("Races", [])
        if not races:
            continue
        results = races[0].get(result_key) or []
        if not results:
            continue
        winner = results[0]
        laps_s = str(winner.get("laps") or "")
        millis_s = str((winner.get("Time") or {}).get("millis") or "")
        if laps_s.isdigit() and millis_s.isdigit():
            total_laps = int(laps_s)
            total_sec = int(millis_s) / 1000.0
            if total_laps > 0 and total_sec > 0:
                avg_lap = total_sec / total_laps
                if avg_lap >= 20.0:
                    return total_laps, avg_lap
    return None


def estimate_current_lap(elapsed_seconds: float, total_laps: int, avg_lap_seconds: float) -> int:
    """Estimate current lap from elapsed seconds and average lap time, capped at total_laps."""
    if total_laps <= 0 or avg_lap_seconds <= 0 or elapsed_seconds <= 0:
        return 1
    est = int(elapsed_seconds // avg_lap_seconds) + 1
    return max(1, min(total_laps, est))
