#!/usr/bin/env bash
# Log the OpenCode meters every 10 minutes while any of the given PIDs lives.
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
while true; do
  alive=0; for p in "$@"; do kill -0 "$p" 2>/dev/null && alive=1; done
  m=$(../.venv/bin/python - 2>/dev/null <<'PY'
from app.config import get_settings
from app.llm.opencode import usage_meters
u = usage_meters(get_settings()); print(f"weekly {u['weekly']:.0f} rolling {u['rolling']:.0f} monthly {u['monthly']:.0f}")
PY
)
  echo "$(date '+%F %T') ${m:-meter unavailable}"
  [ $alive = 0 ] && { echo "$(date '+%F %T') runs ended"; break; }
  sleep 600
done
