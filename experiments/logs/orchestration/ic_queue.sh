#!/usr/bin/env bash
# Instacart LLM proposals + screen. New runs start only before 22:00; a separate
# freezer stops everything listed in ic_pids.txt at 22:50 (idle measurement night).
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
PY=../.venv/bin/python
S=/tmp/runs
export GOLDEN_DB=ic_golden LIVE_DB=ic_live LLM_MAX_TOKENS=32768 LLM_TIMEOUT_S=600
CUTOFF=$(date -d "2026-12-15 22:00" +%s)
log() { echo "$(date '+%F %T') $*"; }
weekly() { while true; do
  w=$($PY - 2>/dev/null <<'PY'
from app.config import get_settings
from app.llm.opencode import usage_meters
print(int(usage_meters(get_settings())["weekly"]))
PY
); [ -n "$w" ] && { echo "$w"; return; }; sleep 60; done; }
run() { # provider model stop_weekly
  local p=$1 m=$2 stop=$3 safe=${2//[:\/]/_}
  local out=../experiments/results/llm_smoke_${p}_${safe}_ic.json
  if [ "$(date +%s)" -ge "$CUTOFF" ]; then log "skip $p $m (after 22:00)"; return; fi
  if [ "$p" = opencode ] && [ "$(weekly)" -ge "$stop" ]; then log "skip $m (weekly >= $stop)"; return; fi
  log "start $p $m"
  $PY scripts/llm_smoke.py --provider "$p" --model "$m" --allow-paid --stop-weekly "$stop" \
      --stop-rolling 85 --resume --out "$out" > "$S/ic_smoke_${safe}.log" 2>&1 &
  local pid=$!; echo $pid >> $S/ic_pids.txt; wait $pid; log "end $p $m rc=$?"
  $PY scripts/llm_screen.py "$out" > "$S/ic_screen_${safe}.log" 2>&1 &
  pid=$!; echo $pid >> $S/ic_pids.txt; wait $pid; log "screen $p $m rc=$?"
}
: > $S/ic_pids.txt
log "queue starts (weekly $(weekly)%)"
run opencode gpt-6-luna 88 & run opencode claude-haiku-5-5 88 & run opencode gemini-4-argon 88 &
( run ollama qwen2.5-coder:7b 0; run ollama llama3.1:8b 0 ) &
wait
log "phase 1 done (weekly $(weekly)%)"
run opencode deepseek-v4-pro 88 & run opencode qwen4-max 85 & wait
log "phase 2 done (weekly $(weekly)%)"
run opencode kimi-k3.1-pro 88
log "queue finished (weekly $(weekly)%)"
