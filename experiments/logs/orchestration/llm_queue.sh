#!/usr/bin/env bash
# Priority queue of OpenCode smoke runs against the weekly meter.
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
PY=../.venv/bin/python
LOG=/tmp/runs
export LLM_MAX_TOKENS=32768 LLM_TIMEOUT_S=600
weekly() { while true; do
  w=$($PY - 2>/dev/null <<'PY'
from app.config import get_settings
from app.llm.opencode import usage_meters
print(int(usage_meters(get_settings())["weekly"]))
PY
); [ -n "$w" ] && { echo "$w"; return; }; sleep 60; done; }
run() { # model out-suffix
  local m=$1 sfx=$2 out=""
  [ -n "$sfx" ] && out="--out ../experiments/results/llm_smoke_opencode_${m}_${sfx}.json"
  echo "$(date '+%F %T') start $m $sfx (weekly $(weekly)%)"
  $PY scripts/llm_smoke.py --provider opencode --model "$m" --allow-paid \
      --stop-weekly 95 --stop-rolling 85 --resume $out > "$LOG/smoke_${m}${sfx:+_$sfx}.log" 2>&1
  local rc=$?; echo "$(date '+%F %T') end $m $sfx rc=$rc (weekly $(weekly)%)"
}
# Phase 1: the three strong models, in parallel (the 5-hour meter paces them).
run qwen4-max "" & run glm-5.4 "" & run kimi-k3.1-pro "" & wait
# Phase 2: a cheap new model, then repeats of the cheap models until the weekly stop.
for job in "mimo-v2.6-pro:" "gpt-6-luna:rep2" "claude-haiku-5-5:rep2" "mimo-v2.6-pro:rep2" \
           "gpt-6-luna:rep3" "claude-haiku-5-5:rep3" "mimo-v2.6-pro:rep3"; do
  w=$(weekly); if [ "$w" -ge 93 ]; then echo "$(date '+%F %T') weekly $w%: queue done"; break; fi
  run "${job%%:*}" "${job#*:}"
done
echo "$(date '+%F %T') queue finished (weekly $(weekly)%)"
