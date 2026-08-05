#!/usr/bin/env bash
# Run hx.py through the repo's venv, so ./hx works without activating it.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
py="$here/.venv/bin/python"
[ -x "$py" ] || py="$(command -v python3)"
exec "$py" "$here/hx.py" "$@"
