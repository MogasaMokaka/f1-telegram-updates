"""CI guard: fails if any test listed in tests/REGRESSIONS.md is missing."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
LEDGER_PATH = Path(__file__).resolve().parent / "REGRESSIONS.md"


def test_regression_ledger_all_tests_exist() -> None:
    """Every test referenced in tests/REGRESSIONS.md must exist in its file."""
    text = LEDGER_PATH.read_text(encoding="utf-8")
    refs = re.findall(r"`([^`]+::[^`]+)`", text)
    assert len(refs) >= 10, f"Expected >= 10 regression ledger entries, found {len(refs)}"

    for ref in refs:
        rel_file, test_name = ref.split("::", 1)
        target = REPO_ROOT / rel_file
        assert target.exists(), f"Regression ledger references missing file: {rel_file}"
        source = target.read_text(encoding="utf-8")
        if rel_file.endswith(".py"):
            assert f"def {test_name}(" in source, (
                f"Regression ledger references missing Python test: {ref}"
            )
        elif rel_file.endswith(".js"):
            assert test_name in source, f"Regression ledger references missing JS test: {ref}"
