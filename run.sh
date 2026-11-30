#!/usr/bin/env sh
# Start the WiseWiki viewer with auto-ingest of new files dropped into vault/raw/
cd "$(dirname "$0")"
PY=python3; command -v python3 >/dev/null 2>&1 || PY=python
exec "$PY" wisewiki.py serve --auto "$@"
