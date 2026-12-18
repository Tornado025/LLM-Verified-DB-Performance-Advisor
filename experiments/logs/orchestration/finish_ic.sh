#!/usr/bin/env bash
# After the Instacart queue and the DeepSeek resume end: finish any model left with
# unfinished shapes (stop raised to 95%), then re-screen it.
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
S=/tmp/runs
PY=../.venv/bin/python
export GOLDEN_DB=ic_golden LIVE_DB=ic_live LLM_MAX_TOKENS=32768 LLM_TIMEOUT_S=600
log() { echo "$(date '+%F %T') $*"; }
while kill -0 1757335 2>/dev/null || pgrep -f "^bash /tmp/runs/ds_resume.sh" >/dev/null; do sleep 30; done
for m in kimi-k3.1-pro deepseek-v4-pro; do
  out=../experiments/results/llm_smoke_opencode_${m}_ic.json
  left=$($PY -c "
import json; d=json.load(open('$out'))
done={s['shape_id'] for s in d['shapes'] if not s.get('rejected',{}).get('provider_error')}
print(8-len(done))")
  if [ "$left" = 0 ]; then log "$m complete"; continue; fi
  log "$m has $left unfinished shapes: resuming with stop 98"
  $PY scripts/llm_smoke.py --provider opencode --model $m --allow-paid --stop-weekly 98 \
    --stop-rolling 85 --resume --out $out >> $S/ic_smoke_$m.log 2>&1 &
  pid=$!; echo $pid >> $S/ic_pids.txt; wait $pid; log "$m resume rc=$?"
  $PY scripts/llm_screen.py $out > $S/ic_screen_$m.log 2>&1 &
  pid=$!; echo $pid >> $S/ic_pids.txt; wait $pid; log "$m screen rc=$?"
done
log "finisher done"
