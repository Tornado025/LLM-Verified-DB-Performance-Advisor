#!/usr/bin/env bash
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
S=/tmp/runs
export GOLDEN_DB=ic_golden LIVE_DB=ic_live LLM_MAX_TOKENS=32768 LLM_TIMEOUT_S=600
out=../experiments/results/llm_smoke_opencode_deepseek-v4-pro_ic.json
../.venv/bin/python scripts/llm_smoke.py --provider opencode --model deepseek-v4-pro --allow-paid \
  --stop-weekly 88 --stop-rolling 85 --resume --out $out >> $S/ic_smoke_deepseek-v4-pro.log 2>&1 &
pid=$!; echo $pid >> $S/ic_pids.txt; wait $pid; echo "$(date '+%F %T') deepseek resume rc=$?"
../.venv/bin/python scripts/llm_screen.py $out > $S/ic_screen_deepseek-v4-pro.log 2>&1 &
pid=$!; echo $pid >> $S/ic_pids.txt; wait $pid; echo "$(date '+%F %T') deepseek screen rc=$?"
