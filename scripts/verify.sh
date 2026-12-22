#!/usr/bin/env bash
# Runs every check of this project and prints a PASS/FAIL table. Usage: scripts/verify.sh [-Quick|--quick]
py=python3; command -v python >/dev/null 2>&1 && py=python
exec "$py" "$(dirname "$0")/verify.py" "$@"
