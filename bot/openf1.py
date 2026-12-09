"""OpenF1 historical & post-session data client (free, no key, <= 30 req/min)."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import requests

OPENF1_BASE_URL = "https://api.openf1.org/v1"
DEFAULT_TIMEOUT = 10
DEFAULT_RETRIES = 2
MIN_REQUEST_INTERVAL_SECONDS = 2.1  # <= 28 req/min (stays safely under 30 req/min)

_OPENF1_SESSION = requests.Session()
_OPENF1_SESSION.headers.update(
    {"Accept": "application/json", "User-Agent": "f1-telegram-updates/1.0"}
)
_last_request_ts: float = 0.0


class OpenF1Error(RuntimeError):
    """Raised when fetching data from OpenF1 fails."""


def _rate_limit() -> None:
    global _last_request_ts
    now = time.monotonic()
    elapsed = now - _last_request_ts
    if _last_request_ts > 0 and elapsed < MIN_REQUEST_INTERVAL_SECONDS:
        time.sleep(MIN_REQUEST_INTERVAL_SECONDS - elapsed)
    _last_request_ts = time.monotonic()


def _get_json(
    endpoint: str,
    params: dict[str, Any],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    url = f"{OPENF1_BASE_URL}/{endpoint.lstrip('/')}"
    client = session or _OPENF1_SESSION
    total_attempts = max(1, retries + 1)
    last_error: Exception | None = None

    for attempt in range(1, total_attempts + 1):
        if session is None:
            _rate_limit()
        try:
            resp = client.get(
                url,
                params=params,
                timeout=timeout,
                headers={"Accept": "application/json", "User-Agent": "f1-telegram-updates/1.0"},
            )
        except requests.RequestException as exc:
            last_error = OpenF1Error(f"OpenF1 network error for {endpoint}: {exc}")
        else:
            if resp.status_code in {429, 500, 502, 503, 504}:
                last_error = OpenF1Error(f"OpenF1 HTTP {resp.status_code} for {endpoint}")
            elif not resp.ok:
                raise OpenF1Error(f"OpenF1 HTTP {resp.status_code} for {endpoint}")
            else:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise OpenF1Error(f"Invalid JSON from OpenF1 {endpoint}: {exc}") from exc
                return data if isinstance(data, list) else []

        if attempt < total_attempts:
            time.sleep(2.0 * attempt)

    assert last_error is not None
    raise last_error


def fetch_sessions(year: int, *, session: requests.Session | None = None) -> list[dict[str, Any]]:
    return _get_json("sessions", {"year": year}, session=session)


def fetch_drivers(
    session_key: int, *, session: requests.Session | None = None
) -> list[dict[str, Any]]:
    return _get_json("drivers", {"session_key": session_key}, session=session)


def fetch_laps(
    session_key: int, *, session: requests.Session | None = None
) -> list[dict[str, Any]]:
    return _get_json("laps", {"session_key": session_key}, session=session)


def fetch_race_control(
    session_key: int, *, session: requests.Session | None = None
) -> list[dict[str, Any]]:
    return _get_json("race_control", {"session_key": session_key}, session=session)


def fetch_stints(
    session_key: int, *, session: requests.Session | None = None
) -> list[dict[str, Any]]:
    return _get_json("stints", {"session_key": session_key}, session=session)


def fetch_pit_stops(
    session_key: int, *, session: requests.Session | None = None
) -> list[dict[str, Any]]:
    return _get_json("pit", {"session_key": session_key}, session=session)


def fetch_position(
    session_key: int, *, session: requests.Session | None = None
) -> list[dict[str, Any]]:
    return _get_json("position", {"session_key": session_key}, session=session)


def fetch_car_data(
    session_key: int,
    driver_number: int,
    date_start: str,
    date_end: str,
    *,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Fetch OpenF1 /car_data filtered to a single driver's fastest lap time window."""
    # OpenF1 uses date>= and date<= query parameters
    url = f"{OPENF1_BASE_URL}/car_data"
    client = session or requests
    if session is None:
        _rate_limit()
    try:
        resp = client.get(
            f"{url}?session_key={session_key}&driver_number={driver_number}&date>={date_start}&date<={date_end}",
            timeout=DEFAULT_TIMEOUT,
            headers={"Accept": "application/json", "User-Agent": "f1-telegram-updates/1.0"},
        )
        if not resp.ok:
            raise OpenF1Error(f"OpenF1 HTTP {resp.status_code} for car_data")
        data = resp.json()
        return data if isinstance(data, list) else []
    except (requests.RequestException, ValueError) as exc:
        raise OpenF1Error(f"OpenF1 car_data error: {exc}") from exc


def fetch_location(
    session_key: int,
    driver_number: int,
    date_start: str,
    date_end: str,
    *,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Fetch OpenF1 /location coordinates for one driver's fastest lap."""
    url = f"{OPENF1_BASE_URL}/location"
    client = session or requests
    if session is None:
        _rate_limit()
    try:
        resp = client.get(
            f"{url}?session_key={session_key}&driver_number={driver_number}&date>={date_start}&date<={date_end}",
            timeout=DEFAULT_TIMEOUT,
            headers={"Accept": "application/json", "User-Agent": "f1-telegram-updates/1.0"},
        )
        if not resp.ok:
            raise OpenF1Error(f"OpenF1 HTTP {resp.status_code} for location")
        data = resp.json()
        return data if isinstance(data, list) else []
    except (requests.RequestException, ValueError) as exc:
        raise OpenF1Error(f"OpenF1 location error: {exc}") from exc


def match_openf1_session(
    sessions: list[dict[str, Any]],
    session_start_utc: datetime,
    session_key_name: str,
) -> dict[str, Any] | None:
    """Match a Jolpica/calendar session (fp1/fp2/fp3/qualifying/sprint/gp) to an OpenF1 session."""
    target_names = {
        "fp1": ("practice 1",),
        "fp2": ("practice 2",),
        "fp3": ("practice 3",),
        "sprintQualifying": ("sprint qualifying", "sprint shootout"),
        "sprint": ("sprint",),
        "qualifying": ("qualifying",),
        "gp": ("race",),
    }.get(session_key_name, ())

    for s in sessions:
        sname = str(s.get("session_name") or "").strip().lower()
        if sname not in target_names:
            continue
        ds = str(s.get("date_start") or "")
        if not ds:
            continue
        try:
            dt = datetime.fromisoformat(ds.replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            continue
        if abs((dt - session_start_utc).total_seconds()) <= 6 * 3600:
            return s
    return None


def compute_practice_classification(
    drivers: list[dict[str, Any]],
    laps: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Aggregate OpenF1 /laps + /drivers into sorted practice classification rows."""
    drv_info: dict[int, dict[str, str]] = {}
    for d in drivers:
        num = d.get("driver_number")
        if num is None:
            continue
        full = str(d.get("full_name") or d.get("broadcast_name") or f"#{num}").strip()
        # Title-case ALL CAPS OpenF1 names nicely (e.g. "MAX VERSTAPPEN" -> "Max Verstappen")
        if full.isupper():
            full = full.title()
        drv_info[int(num)] = {
            "name": full,
            "code": str(d.get("name_acronym") or full[:3]).upper()[:3],
            "team": str(d.get("team_name") or "Unknown").strip(),
        }

    best_lap: dict[int, float] = {}
    lap_counts: dict[int, int] = {}
    for lap in laps:
        num = lap.get("driver_number")
        if num is None:
            continue
        n = int(num)
        lap_counts[n] = lap_counts.get(n, 0) + 1
        dur = lap.get("lap_duration")
        if (
            dur is not None
            and isinstance(dur, (int, float))
            and dur > 0
            and (n not in best_lap or dur < best_lap[n])
        ):
            best_lap[n] = float(dur)

    if not best_lap:
        return []

    ordered_nums = sorted(best_lap.keys(), key=lambda n: best_lap[n])
    # Append drivers who completed laps without a timed lap
    for n in sorted(lap_counts.keys()):
        if n not in best_lap:
            ordered_nums.append(n)

    leader_time = best_lap[ordered_nums[0]]
    rows: list[dict[str, Any]] = []
    for pos, n in enumerate(ordered_nums, start=1):
        info = drv_info.get(n, {"name": f"Car #{n}", "code": f"{n:02d}", "team": "Unknown"})
        t = best_lap.get(n)
        if t is not None:
            mins = int(t // 60)
            secs = t - mins * 60
            best_str = f"{mins}:{secs:06.3f}" if mins > 0 else f"{secs:.3f}"
            gap_str = "—" if pos == 1 else f"+{t - leader_time:.3f}"
        else:
            best_str = "No time"
            gap_str = "—"
        rows.append(
            {
                "pos": pos,
                "driver_number": n,
                "driver": info["name"],
                "code": info["code"],
                "team": info["team"],
                "best_lap": best_str,
                "gap": gap_str,
                "laps": lap_counts.get(n, 0),
            }
        )
    return rows


def extract_notable_race_control_events(rc_events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter OpenF1 /race_control for red flags, safety cars, VSCs, and investigations."""
    notable: list[dict[str, Any]] = []
    seen_msgs: set[str] = set()
    for ev in rc_events:
        msg = str(ev.get("message") or "").strip()
        if not msg:
            continue
        up = msg.upper()
        flag = str(ev.get("flag") or "").upper()
        cat = str(ev.get("category") or "").upper()

        is_match = (
            flag == "RED"
            or "RED FLAG" in up
            or "SAFETY CAR" in up
            or "VIRTUAL SAFETY CAR" in up
            or "VSC" in up
            or "UNDER INVESTIGATION" in up
            or "WILL BE INVESTIGATED" in up
            or "PENALTY" in up
            or (cat == "SAFETYCAR")
        )
        if not is_match:
            continue
        dedup_key = f"{ev.get('lap_number')}|{up}"
        if dedup_key in seen_msgs:
            continue
        seen_msgs.add(dedup_key)
        notable.append(
            {
                "date": str(ev.get("date") or ""),
                "lap": ev.get("lap_number"),
                "message": msg,
            }
        )
    return notable


def summarize_stints_and_pits(
    drivers: list[dict[str, Any]],
    stints: list[dict[str, Any]],
    pit_stops: list[dict[str, Any]],
    finishing_order_numbers: list[int] | None = None,
) -> dict[str, Any]:
    """Build tyre strategy summary (top 10 + unusual), pit counts, and fastest pit stop."""
    drv_map: dict[int, dict[str, str]] = {}
    for d in drivers:
        num = d.get("driver_number")
        if num is None:
            continue
        full = str(d.get("full_name") or f"#{num}").strip()
        if full.isupper():
            full = full.title()
        drv_map[int(num)] = {
            "name": full,
            "code": str(d.get("name_acronym") or full[:3]).upper()[:3],
            "team": str(d.get("team_name") or "Unknown").strip(),
        }

    by_driver: dict[int, list[dict[str, Any]]] = {}
    for st in stints:
        num = st.get("driver_number")
        if num is None:
            continue
        by_driver.setdefault(int(num), []).append(st)

    pit_counts: dict[int, int] = {}
    fastest_pit: dict[str, Any] | None = None
    for pit in pit_stops:
        num = pit.get("driver_number")
        if num is None:
            continue
        n = int(num)
        pit_counts[n] = pit_counts.get(n, 0) + 1
        dur = pit.get("stop_duration")
        dur_kind = "stationary"
        if dur is None or not isinstance(dur, (int, float)) or dur <= 0:
            dur = pit.get("pit_duration") or pit.get("lane_duration")
            dur_kind = "pit lane"
        if (
            dur is not None
            and isinstance(dur, (int, float))
            and dur > 0
            and (fastest_pit is None or float(dur) < fastest_pit["duration"])
        ):
            info = drv_map.get(n, {"name": f"Car #{n}", "code": str(n), "team": "Unknown"})
            fastest_pit = {
                "driver": info["name"],
                "team": info["team"],
                "lap": pit.get("lap_number"),
                "duration": float(dur),
                "kind": dur_kind,
            }

    compound_short = {
        "SOFT": "S",
        "MEDIUM": "M",
        "HARD": "H",
        "INTERMEDIATE": "I",
        "WET": "W",
    }

    all_strats: dict[int, tuple[str, tuple[str, ...], int]] = {}
    pattern_counts: dict[tuple[str, ...], int] = {}
    for n, d_stints in by_driver.items():
        d_stints.sort(key=lambda x: int(x.get("stint_number") or 0))
        parts: list[str] = []
        pattern: list[str] = []
        for s in d_stints:
            comp = str(s.get("compound") or "?").upper()
            short = compound_short.get(comp, comp[:1])
            ls = s.get("lap_start")
            le = s.get("lap_end")
            length = (int(le) - int(ls) + 1) if (ls is not None and le is not None) else 0
            parts.append(f"{short}({length})" if length > 0 else short)
            pattern.append(short)
        pat_tuple = tuple(pattern)
        pattern_counts[pat_tuple] = pattern_counts.get(pat_tuple, 0) + 1
        stops = pit_counts.get(n, max(0, len(d_stints) - 1))
        all_strats[n] = (" → ".join(parts), pat_tuple, stops)

    if not all_strats:
        return {"rows": [], "fastest_pit": fastest_pit}

    modal_pattern = max(pattern_counts.items(), key=lambda x: x[1])[0]

    ordered = finishing_order_numbers or sorted(all_strats.keys())
    top10 = [n for n in ordered if n in all_strats][:10]
    unusual = [
        n
        for n in ordered
        if n in all_strats and n not in top10 and all_strats[n][1] != modal_pattern
    ]
    selected = [*top10, *unusual[:5]]

    rows: list[dict[str, Any]] = []
    for n in selected:
        info = drv_map.get(n, {"name": f"Car #{n}", "code": str(n), "team": "Unknown"})
        strat_str, pat_tuple, stops = all_strats[n]
        rows.append(
            {
                "driver": info["name"],
                "code": info["code"],
                "strategy": strat_str,
                "stops": stops,
                "unusual": pat_tuple != modal_pattern and n not in top10,
            }
        )

    return {"rows": rows, "fastest_pit": fastest_pit}
