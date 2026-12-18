#!/usr/bin/env bash
# Start the tracker web server. Used by the Home Toolbox card.
set -euo pipefail
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt; }
exec .venv/bin/python -m app.server "$@"
