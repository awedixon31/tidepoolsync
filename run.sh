#!/usr/bin/env bash
# One-command local runner: sets up a virtualenv, asks for your settings the first
# time, then keeps syncing. Any arguments are passed to tidepoolsync
# (default: --loop), e.g.  ./run.sh --all   or   ./run.sh --check
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "tidepoolsync needs Python 3.9 or newer (set PYTHON=/path/to/python3 to choose one)." >&2
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "Creating virtualenv in .venv ..."
  "$PYTHON" -m venv .venv
fi
if [ ! -f .venv/.installed ] || [ pyproject.toml -nt .venv/.installed ]; then
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -e .
  touch .venv/.installed
fi

if [ ! -f .env ] && [ -z "${TIDEPOOL_EMAIL:-}" ]; then
  echo "No .env found, let's set one up."
  .venv/bin/tidepoolsync --setup
  echo
fi

if [ $# -eq 0 ]; then
  set -- --loop
fi
exec .venv/bin/tidepoolsync "$@"
