"""Jolpica (Ergast-compatible) F1 API client."""

from __future__ import annotations

import time
from typing import Any

import requests

BASE_URL = "https://api.jolpi.ca/ergast/f1"
DEFAULT_TIMEOUT = 10
DEFAULT_RETRIES = 2
RETRY_BACKOFF_SECONDS = 1.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class F1DataError(RuntimeError):
    """Raised when fetching or parsing F1 data from Jolpica fails."""


def _fetch_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch JSON from Jolpica with timeout, retry handling, and clear errors."""
    url = f"{BASE_URL}/{path.lstrip('/')}"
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
                    f"Jolpica API returned HTTP {response.status_code} for {url} "
                    f"(attempt {attempt}/{total_attempts})."
                )
            elif not response.ok:
                raise F1DataError(
                    f"Jolpica API returned HTTP {response.status_code} for {url}: "
                    f"{response.text[:200].strip() or response.reason}"
                )
            else:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise F1DataError(f"Invalid JSON received from {url}: {exc}") from exc
                if not isinstance(data, dict) or "MRData" not in data:
                    raise F1DataError(f"Unexpected Jolpica payload structure from {url}: missing 'MRData'.")
                return data

        if attempt < total_attempts:
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)

    assert last_error is not None
    raise last_error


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
