#!/usr/bin/env bash
# After M6: the M10 pilot (must end by 12:15), then thaw the LLM runs (no deadline).
log() { echo "$(date '+%F %T') $*"; }
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
while kill -0 881548 2>/dev/null; do sleep 30; done
left=$(( $(date -d "2026-12-15 12:15" +%s) - $(date +%s) ))
log "M10 pilot starts (limit ${left}s)"
GUARD_WASHOUT_S=3 timeout -s INT -k 120 "$left" ../.venv/bin/python scripts/guard_pilot.py --blocks 12 > data/external/guard_pilot.log 2>&1
log "pilot rc=$?"; tail -4 data/external/guard_pilot.log
log "pilot done; LLM runs stay frozen for the next idle step"
