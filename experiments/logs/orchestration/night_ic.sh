#!/usr/bin/env bash
# Idle night 2026-12-15 23:00 -> 2026-12-16 16:30 (user-approved window).
# 22:50 freeze LLM runs; 23:00 A/A on ic (parallel on, then off); pre-set rule picks
# the session setting; ground-truth blocks until 16:15; 16:30 thaw LLM runs.
S=/tmp/runs
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
PY=../.venv/bin/python
export GOLDEN_DB=ic_golden LIVE_DB=ic_live GUARD_WASHOUT_S=3
log() { echo "$(date '+%F %T') $*"; }
until_ts() { local t; t=$(date -d "$1" +%s); while [ "$(date +%s)" -lt "$t" ]; do sleep 20; done; }
left() { echo $(( $(date -d "2026-12-16 16:15" +%s) - $(date +%s) )); }
alive() { for p in $(cat $S/scratchpad/ic_pids.txt 2>/dev/null); do kill -0 "$p" 2>/dev/null && echo "$p"; done; }

until_ts "2026-12-15 22:50"
FROZEN=$(alive | tr '\n' ' '); [ -n "$FROZEN" ] && kill -STOP $FROZEN
log "LLM runs frozen: ${FROZEN:-none}"
until_ts "2026-12-15 23:00"

log "A/A ic parallel on starts"
timeout -s TERM -k 60 "$(left)" $PY scripts/guard_aa_check.py --modes fresh \
  --profiles normal,flash5,flash10,flash20 --blocks 40 --seed 20261218 \
  --out ../experiments/results/guard_aa_ic_parallel_on.json > data/external/guard_aa_ic_parallel_on.log 2>&1
log "A/A parallel on rc=$?"; tail -1 data/external/guard_aa_ic_parallel_on.log

log "A/A ic parallel off starts"
PGOPTIONS="-c max_parallel_workers_per_gather=0" timeout -s TERM -k 60 "$(left)" $PY scripts/guard_aa_check.py \
  --modes fresh --profiles normal,flash5,flash10,flash20 --blocks 40 --seed 20261218 \
  --out ../experiments/results/guard_aa_ic_parallel_off.json > data/external/guard_aa_ic_parallel_off.log 2>&1
log "A/A parallel off rc=$?"; tail -1 data/external/guard_aa_ic_parallel_off.log

# Pre-set rule: use parallel off for the ground-truth blocks only if parallel on shows
# an A/A cell with |mean log ratio| > 0.03 and parallel off shows none.
CHOICE=$($PY - <<'PY'
import json
def worst(name):
    try:
        f = json.load(open(f"../experiments/results/guard_aa_ic_parallel_{name}.json"))["modes"]["fresh"]
    except Exception:
        return None
    return max(abs(c["mean_log"]) for p in f["profiles"].values() for c in p["cells"].values()
               if c.get("mean_log") is not None)
on, off = worst("on"), worst("off")
print("off" if on is not None and off is not None and on > 0.03 and off <= 0.03 else "on", on, off)
PY
)
log "parallel choice for ground truth: $CHOICE"
if [ "${CHOICE%% *}" = off ]; then export PGOPTIONS="-c max_parallel_workers_per_gather=0"; fi

log "ground-truth blocks start (limit $(left)s)"
timeout -s TERM -k 60 "$(left)" $PY scripts/ground_truth_blocks.py --blocks 50 --tag ic \
  > data/external/ground_truth_ic.log 2>&1
log "ground truth rc=$?"; tail -2 data/external/ground_truth_ic.log
unset PGOPTIONS

until_ts "2026-12-16 16:30"
FROZEN=$(alive | tr '\n' ' '); [ -n "$FROZEN" ] && kill -CONT $FROZEN
log "LLM runs thawed: ${FROZEN:-none}"
