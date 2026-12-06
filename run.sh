#!/usr/bin/env bash
# One-command local runner: sets up a virtualenv, asks for your settings the first
# time, then keeps syncing. Any arguments are passed to tidepoolsync
# (default: --loop), e.g.  ./run.sh --all   or   ./run.sh --check
set -euo pipefail
cd "$(dirname "$0")"

# Python to use: $PYTHON if set, else the one mise.toml pins (if mise is installed), else python3.
if [ -z "${PYTHON:-}" ] && command -v mise >/dev/null 2>&1; then
  mise install --quiet >/dev/null 2>&1 || true
  PYTHON="$(mise which python 2>/dev/null || true)"
fi
PYTHON="${PYTHON:-python3}"
new_enough() { "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; }
if ! new_enough "$PYTHON"; then
  echo "tidepoolsync needs Python 3.11 or newer (install mise, or set PYTHON=/path/to/python3)." >&2
  exit 1
fi

# Rebuild a virtualenv made with an older Python.
if [ -x .venv/bin/python ] && ! new_enough .venv/bin/python; then
  echo "Rebuilding .venv with $("$PYTHON" --version) ..."
  rm -rf .venv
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
# macOS (e.g. an iCloud-synced Documents folder) can mark files in .venv hidden, and Python skips
# hidden .pth files, which breaks the editable install. Clear the flag.
if command -v chflags >/dev/null 2>&1; then
  chflags nohidden .venv/lib/python*/site-packages/*.pth 2>/dev/null || true
fi

if [ ! -f .env ] && [ -z "${TIDEPOOL_EMAIL:-}" ]; then
  echo "No .env found, let's set one up."
  .venv/bin/python -m tidepoolsync --setup
  echo
fi

if [ $# -eq 0 ]; then
  set -- --loop
fi
# python -m (run from this folder) works even if the install above is broken
exec .venv/bin/python -m tidepoolsync "$@"
