#!/bin/sh
set -eu

root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
python="$root/venv/Scripts/python.exe"
if [ ! -x "$python" ]; then
    echo "See docs/development.md to create venv" >&2
    exit 1
fi
exec "$python" -X utf8 -B "$root/src/proof.py" "$@"
