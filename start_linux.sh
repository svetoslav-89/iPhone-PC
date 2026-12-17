#!/usr/bin/env bash
# Starts the receiver on Linux. The first run creates a virtual environment and installs what's needed.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Python 3 is not installed. Install it with: sudo apt install python3 python3-venv"
    exit 1
  fi
  echo "First-time setup..."
  python3 -m venv .venv || { rm -rf .venv; echo "The venv module is missing. Install it with: sudo apt install python3-venv"; exit 1; }
fi
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt
exec .venv/bin/python photo_receiver.py "$@"
