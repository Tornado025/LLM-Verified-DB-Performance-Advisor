#!/usr/bin/env bash
# After the pilot: rerun M6 (Q1 rewrite fixed). LLM runs stay frozen. Ends by 12:00.
log() { echo "$(date '+%F %T') $*"; }
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
while kill -0 884292 2>/dev/null; do sleep 20; done
left=$(( $(date -d "2026-12-15 12:00" +%s) - $(date +%s) ))
log "M6 run (retry, limit ${left}s)"
timeout -s INT -k 120 "$left" ../.venv/bin/python scripts/agmarknet_feasibility.py run > data/external/agm_feasibility_run.log 2>&1
log "M6 run rc=$?"; tail -5 data/external/agm_feasibility_run.log
