#!/usr/bin/env bash
# User 2026-12-16 06:30: write and run the analysis before the models' fixes.
# Waits for the running ground-truth python (PID 2100395), resumes it if it was cut
# short, runs the analysis, then the M10 race+guard with no deadline (user: idle
# work continues until they say stop). Parallel setting: "on" (rule result 00:09).
S=/tmp/runs
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
PY=../.venv/bin/python
export GOLDEN_DB=ic_golden LIVE_DB=ic_live GUARD_WASHOUT_S=3
log() { echo "$(date '+%F %T') $*"; }
while kill -0 2100395 2>/dev/null; do sleep 30; done
log "ground truth process ended"; tail -2 data/external/ground_truth_ic.log
$PY scripts/ground_truth_blocks.py --blocks 50 --tag ic >> data/external/ground_truth_ic.log 2>&1
log "ground truth (resume check) rc=$?"; tail -1 data/external/ground_truth_ic.log
log "analysis starts"
$PY scripts/ground_truth_analyse.py --tag ic --replays 500 > data/external/ground_truth_analyse_ic.log 2>&1
log "analysis rc=$?"
log "M10 proposals race+guard start (no deadline)"
$PY scripts/llm_proposals_run.py --suffix _ic --tag ic >> data/external/llm_proposals_ic.log 2>&1
log "M10 proposals rc=$?"; tail -2 data/external/llm_proposals_ic.log
$PY scripts/llm_proposals_run.py --suffix _ic --tag ic --stage summary >> data/external/llm_proposals_ic.log 2>&1
log "all done"
