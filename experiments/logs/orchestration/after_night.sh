#!/usr/bin/env bash
# User 2026-12-15 23:30: no deadline; continue idle work until they say stop.
# Waits for night_go.sh (stops at 16:45), then resumes ground truth (no-op if done) and
# the M10 race+guard with no time limit, under the parallel setting the rule chose.
S=/tmp/runs
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
PY=../.venv/bin/python
export GOLDEN_DB=ic_golden LIVE_DB=ic_live GUARD_WASHOUT_S=3
log() { echo "$(date '+%F %T') $*"; }
while kill -0 1952381 2>/dev/null; do sleep 30; done
CHOICE=$(grep -o "parallel choice: [a-z]*" $S/night_go.log | tail -1 | awk '{print $3}')
log "after-night starts; parallel choice ${CHOICE:-unknown}"
[ "$CHOICE" = off ] && export PGOPTIONS="-c max_parallel_workers_per_gather=0"

$PY scripts/ground_truth_blocks.py --blocks 50 --tag ic >> data/external/ground_truth_ic.log 2>&1
log "ground truth (resume) rc=$?"; tail -1 data/external/ground_truth_ic.log
$PY scripts/llm_proposals_run.py --suffix _ic --tag ic >> data/external/llm_proposals_ic.log 2>&1
log "M10 proposals rc=$?"; tail -2 data/external/llm_proposals_ic.log
$PY scripts/llm_proposals_run.py --suffix _ic --tag ic --stage summary >> data/external/llm_proposals_ic.log 2>&1
log "after-night done"
