#!/usr/bin/env bash
# After M6: A/A null checks of the final guard (fresh, all 4 profiles), then planted
# flash10 and flash20 runs (resumable). Hard end 12:15; LLM runs stay frozen.
log() { echo "$(date '+%F %T') $*"; }
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
END=$(date -d "2026-12-15 12:15" +%s)
left() { echo $(( END - $(date +%s) )); }
while kill -0 1072390 2>/dev/null; do sleep 20; done
for seed in 20261215 20261216 20261217; do
  if [ "$(left)" -lt 5400 ]; then log "A/A seed $seed skipped (too little time)"; continue; fi
  log "A/A seed $seed starts"
  GUARD_WASHOUT_S=3 timeout -s INT -k 120 "$(left)" ../.venv/bin/python scripts/guard_aa_check.py \
    --modes fresh --profiles normal,flash5,flash10,flash20 --blocks 40 --seed $seed \
    --out ../experiments/results/guard_aa_final_s$seed.json > data/external/guard_aa_final_s$seed.log 2>&1
  log "A/A seed $seed rc=$?"; tail -2 data/external/guard_aa_final_s$seed.log
done
for prof in flash10 flash20; do
  if [ "$(left)" -lt 1800 ]; then log "planted $prof skipped (too little time)"; continue; fi
  log "planted $prof starts (limit $(left)s)"
  GUARD_WASHOUT_S=3 timeout -s INT -k 120 "$(left)" ../.venv/bin/python scripts/planted_effects.py \
    --plant-both --flash-profile $prof --tag $prof --levels 0,0.06 --normal-blocks 60 --flash-blocks 60 \
    > data/external/planted_run_$prof.log 2>&1
  log "planted $prof rc=$?"; tail -3 data/external/planted_run_$prof.log
done
log "idle work done; thawing LLM runs"
kill -CONT 862427 862443 862444 && log "LLM runs resumed"
