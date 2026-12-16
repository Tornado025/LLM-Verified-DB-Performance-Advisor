#!/usr/bin/env bash
# After the planted band run: M6 Agmarknet feasibility (LLM runs stay frozen).
# Strict idle-laptop deadline 2026-12-15 12:30; M6 must end by 12:00.
log() { echo "$(date '+%F %T') $*"; }
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
while kill -0 876269 2>/dev/null; do sleep 30; done
log "planted band run ended"; tail -2 data/external/planted_run_both_band.log
left=$(( $(date -d "2026-12-15 12:00" +%s) - $(date +%s) ))
log "M6 make-window"
timeout -s INT -k 120 "$left" ../.venv/bin/python scripts/agmarknet_feasibility.py make-window > data/external/agm_feasibility_window.log 2>&1
log "make-window rc=$?"; tail -3 data/external/agm_feasibility_window.log
left=$(( $(date -d "2026-12-15 12:00" +%s) - $(date +%s) ))
log "M6 run"
timeout -s INT -k 120 "$left" ../.venv/bin/python scripts/agmarknet_feasibility.py run > data/external/agm_feasibility_run.log 2>&1
log "M6 run rc=$?"; tail -5 data/external/agm_feasibility_run.log
