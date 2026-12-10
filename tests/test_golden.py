"""Golden-output regression tests for CLI dry-run, simulate, and Singapore replay."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

GOLDEN_DIR = Path(__file__).parent / "golden"

_TIMING_LINE_RE = re.compile(r"^Timings: .*$", re.MULTILINE)
_DATA_AS_OF_RE = re.compile(r"Data as of \d{4}-\d{2}-\d{2}")
_ISO_NOW_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def normalize_output(text: str) -> str:
    """Strip timing lines and wall-clock 'now' timestamps for stable diffs."""
    out = text.replace("\r\n", "\n")
    out = _TIMING_LINE_RE.sub("Timings: <TIMINGS>", out)
    out = _DATA_AS_OF_RE.sub("Data as of <TODAY>", out)
    out = _ISO_NOW_RE.sub("<ISO_NOW>", out)
    return out.strip()


def _run_cli(*args: str) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "bot.main", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout


@pytest.mark.parametrize(
    ("golden_file", "cli_args"),
    [
        ("simulate_2027_02_24.txt", ("--simulate", "2027-02-24T17:00+03:00")),
        ("simulate_2027_03_12.txt", ("--simulate", "2027-03-12T13:00+03:00")),
        ("simulate_2027_03_14.txt", ("--simulate", "2027-03-14T20:00+03:00")),
        ("simulate_2026_12_07_season_review.txt", ("--simulate", "2026-12-07T09:00+03:00")),
    ],
)
def test_golden_cli_outputs(golden_file: str, cli_args: tuple[str, ...]) -> None:
    expected = (GOLDEN_DIR / golden_file).read_text(encoding="utf-8")
    actual = _run_cli(*cli_args)
    assert normalize_output(actual) == normalize_output(expected)


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_GOLDEN") != "1",
    reason="Set RUN_LIVE_GOLDEN=1 to run live-network dry-run golden check against current state.",
)
def test_golden_live_run_dry_run() -> None:
    expected = (GOLDEN_DIR / "run_dry_run.txt").read_text(encoding="utf-8")
    actual = _run_cli("--run", "--dry-run")
    assert normalize_output(actual) == normalize_output(expected)


@pytest.mark.skipif(
    os.getenv("RUN_LIVE_GOLDEN") != "1",
    reason="Set RUN_LIVE_GOLDEN=1 to run the ~2-minute live-network Singapore replay golden test.",
)
def test_golden_singapore_replay_dry_run() -> None:
    expected = (GOLDEN_DIR / "replay_singapore_dry_run.txt").read_text(encoding="utf-8")
    actual = _run_cli("--replay", "2026-10-05", "2026-10-12", "--dry-run")
    assert normalize_output(actual) == normalize_output(expected)
