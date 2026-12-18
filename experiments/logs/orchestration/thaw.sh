#!/usr/bin/env bash
# Wait for the planted band run (its own 10:00 limit stays), then thaw the LLM runs.
# No deadline on the LLM side: the user allows them to continue after 10:00.
log() { echo "$(date '+%F %T') $*"; }
while kill -0 876269 2>/dev/null; do sleep 30; done
log "planted band run ended; tail:"; tail -3 /home/subab/LLM-Verified-DB-Performance-Advisor/backend/data/external/planted_run_both_band.log
kill -CONT 862427 862443 862444 2>/dev/null; log "LLM runs thawed"
