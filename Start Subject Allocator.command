#!/bin/bash
# macOS double-click launcher for the Subject Allocator Web App.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN=""
for candidate in \
  "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3" \
  "$(command -v python3 || true)"; do
  if [[ -n "$candidate" && -x "$candidate" ]]; then
    PYTHON_BIN="$candidate"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "Python 3 was not found. Please install Python 3 from python.org."
  read -r -p "Press Enter to close..."
  exit 1
fi

echo "Starting Subject Allocator with $PYTHON_BIN..."
exec "$PYTHON_BIN" "$SCRIPT_DIR/app.py" --port 8765
