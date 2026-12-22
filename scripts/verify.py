"""One check to run before every PR. Start it with scripts/verify.ps1 (Windows) or scripts/verify.sh.

Runs the steps listed at the bottom, stops at the first failure and prints a PASS/FAIL table with times.
`--quick` runs lint and tests only. Only a full run ends with the line "verify: PASS".

Nothing is ever sent: every secret is blanked before any step starts (values are never read or printed).
"""

# ruff: noqa: E501
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUICK = any(a.lower() in ("-quick", "--quick") for a in sys.argv[1:])
SECRET_PREFIXES = ("TELEGRAM_", "OWNER_", "CLOUDFLARE_", "GITHUB_", "GH_")
PY = sys.executable
STEPS = []


def main_checkout() -> Path:
    """The main folder of this repo (differs from ROOT inside a git worktree)."""
    out = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return Path(out.stdout.strip()).parent if out.returncode == 0 else ROOT


def use_project_python() -> None:
    """Restart with the project's own virtual environment when there is one."""
    for base in (ROOT, main_checkout()):
        for rel in (
            ".venv/Scripts/python.exe",
            ".venv/bin/python",
            "venv/Scripts/python.exe",
            "venv/bin/python",
        ):
            exe = base / rel
            if exe.exists():
                if Path(sys.prefix).resolve() != exe.parents[1].resolve():
                    sys.exit(
                        subprocess.run(
                            [str(exe), str(Path(__file__).resolve()), *sys.argv[1:]]
                        ).returncode
                    )
                return


def safe_env() -> dict[str, str]:
    """Environment without secrets. Names found in .env are set to empty, so load_dotenv cannot fill them in."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(SECRET_PREFIXES)}
    for base in {ROOT, main_checkout()}:
        if (base / ".env").exists():
            for line in (base / ".env").read_text(encoding="utf-8", errors="ignore").splitlines():
                name = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
                if name:
                    env[name.group(1)] = ""
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return env


def run(cmd: list[str], cwd: Path = ROOT, env: dict | None = None, show: str | None = None) -> str:
    """Run a command. On failure print the end of its output; `show` prints only the matching lines."""
    r = subprocess.run(
        cmd,
        cwd=cwd,
        env=env or ENV,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode != 0:
        print("\n".join(r.stdout.splitlines()[-60:]), flush=True)
        raise RuntimeError(f"{Path(cmd[0]).stem} exited with code {r.returncode}")
    lines = r.stdout.splitlines()
    print("\n".join([x for x in lines if re.search(show, x)] if show else lines[-3:]), flush=True)
    return r.stdout


def together(jobs: list) -> None:
    """Run independent jobs at the same time; fail if any of them fails."""
    with ThreadPoolExecutor(len(jobs)) as pool:
        errors = [f.exception() for f in [pool.submit(job) for job in jobs]]
    for e in errors:
        if e:
            raise e


def pytest_shards(n: int) -> None:
    """Run every test file, split over n pytest processes. No tests at all counts as a failure."""
    files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests").glob("test_*.py"))
    if not files:
        raise RuntimeError("no test files found")
    cmd = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    together(
        [
            lambda part=files[i::n]: run([*cmd, *part], show=r"\d+ passed")
            for i in range(min(n, len(files)))
        ]
    )


def git_status() -> str:
    return subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True
    ).stdout


def step(name: str, quick: bool = False):
    """Register a step; quick=True also runs it with --quick."""

    def add(fn):
        STEPS.append((name, quick, fn))
        return fn

    return add


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    before, rows, failed = git_status(), [], False
    for name, quick, fn in STEPS:
        if QUICK and not quick:
            continue
        if failed:
            rows.append((name, "not run", 0.0))
            continue
        print(f"\n===== {name} =====", flush=True)
        t0 = time.monotonic()
        try:
            fn()
            result = "PASS"
        except Exception as exc:
            print(f"FAILED: {exc}", flush=True)
            result, failed = "FAIL", True
        rows.append((name, result, time.monotonic() - t0))
    changed = git_status() != before
    rows.append(("git status unchanged", "FAIL" if changed else "PASS", 0.0))
    if changed:
        print(git_status())
    failed = failed or changed
    print("\n| Step | Result | Time |\n|---|---|---|")
    for name, result, secs in rows:
        print(f"| {name} | {result} | {secs:.0f}s |")
    print(
        f"\nverify{' (quick, not enough for a PR)' if QUICK else ''}: {'FAIL' if failed else 'PASS'}"
    )
    return 1 if failed else 0


# ---------------------------------------------------------------- steps of this project


@step("ruff lint", quick=True)
def _lint():
    run([PY, "-m", "ruff", "check", "bot", "tests", "scripts"])


@step("ruff format")
def _format():
    run([PY, "-m", "ruff", "format", "--check", "bot", "tests", "scripts"])


@step("mypy")
def _types():
    run([PY, "-m", "mypy", "bot"])


@step("pytest + Worker tests", quick=True)
def _tests():
    def worker() -> None:
        run(
            ["node", "--test", "test/*.test.js"],
            cwd=ROOT / "worker",
            show=r"^\S+ (tests|pass|fail) \d",
        )

    together([lambda: pytest_shards(2), worker])


@step("bot dry run (nothing sent, state.json untouched)")
def _dry_run():
    out = run([PY, "-m", "bot.main", "--run", "--dry-run"], show=r"DRY-RUN|^ERROR|Traceback")
    if "[DRY-RUN]" not in out:
        raise RuntimeError("the dry run printed no [DRY-RUN] line")


if __name__ == "__main__":
    use_project_python()
    ENV = safe_env()
    sys.exit(main())
