#!/usr/bin/env bash
# Overnight 2026-12-14 -> 12-15, hard deadline 10:00.
# 1. Freeze the LLM runs (they are idle, waiting on the 5-hour meter) so nothing runs
#    alongside the timing measurement. 2. Planted-effects band run. 3. Thaw the LLM runs.
# 4. At the deadline stop the queue and any smoke run cleanly (SIGINT; --resume later).
DEADLINE=$(date -d "2026-12-15 10:00" +%s)
SMOKE="862427 862443 862444"; QUEUE=862299
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
log() { echo "$(date '+%F %T') $*"; }
kill -STOP $SMOKE && log "LLM runs frozen: $SMOKE"
budget=$(( DEADLINE - $(date +%s) - 3600 ))   # measurement must end an hour before the deadline
log "planted band run starts (time limit ${budget}s)"
GUARD_WASHOUT_S=3 timeout -s INT -k 300 "$budget" ../.venv/bin/python scripts/planted_effects.py \
    --plant-both --tag band --levels 0,0.046,0.053 > data/external/planted_run_both_band.log 2>&1
log "planted band run ended rc=$?"
kill -CONT $SMOKE 2>/dev/null; log "LLM runs thawed"
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  kill -0 $QUEUE 2>/dev/null || { log "queue finished before the deadline"; exit 0; }
  sleep 60
done
log "deadline: stopping the queue and smoke runs"
pkill -TERM -P $QUEUE 2>/dev/null; kill -TERM $QUEUE 2>/dev/null
for pid in $(pgrep -f "scripts/llm_smoke.py"); do kill -INT "$pid"; done
log "stopped"
