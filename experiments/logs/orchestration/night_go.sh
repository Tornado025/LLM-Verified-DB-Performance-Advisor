#!/usr/bin/env bash
# Started on the user's "go". Usage: night_go.sh "<end time>", e.g. "2026-12-16 16:30".
# Freeze any LLM runs; A/A on ic (parallel on, then off); pre-set rule picks the
# session setting; ground-truth blocks; then the M10 race and guard of the pooled LLM
# proposals with whatever time is left; stop 15 min before the end; thaw LLM runs.
S=/tmp/runs
END="$1"; [ -n "$END" ] || { echo "usage: $0 '<end time>'"; exit 2; }
STOP=$(( $(date -d "$END" +%s) - 900 ))
cd /home/subab/LLM-Verified-DB-Performance-Advisor/backend
PY=../.venv/bin/python
export GOLDEN_DB=ic_golden LIVE_DB=ic_live GUARD_WASHOUT_S=3
log() { echo "$(date '+%F %T') $*"; }
left() { echo $(( STOP - $(date +%s) )); }
alive() { for p in $(cat $S/scratchpad/ic_pids.txt 2>/dev/null); do kill -0 "$p" 2>/dev/null && echo "$p"; done; }

log "night starts; end $END"
FROZEN=$(alive | tr '\n' ' '); [ -n "$FROZEN" ] && kill -STOP $FROZEN
log "LLM runs frozen: ${FROZEN:-none}"
sleep 60

for mode in on off; do
  [ "$(left)" -gt 600 ] || break
  opt=""; [ $mode = off ] && opt="-c max_parallel_workers_per_gather=0"
  log "A/A ic parallel $mode starts"
  PGOPTIONS="$opt" timeout -s INT -k 120 "$(left)" $PY scripts/guard_aa_check.py --modes fresh \
    --profiles normal,flash5,flash10,flash20 --blocks 40 --seed 20261218 \
    --out ../experiments/results/guard_aa_ic_parallel_$mode.json > data/external/guard_aa_ic_parallel_$mode.log 2>&1
  log "A/A parallel $mode rc=$?"; tail -1 data/external/guard_aa_ic_parallel_$mode.log
done

# Pre-set rule: use parallel off for later runs only if parallel on shows an A/A cell
# with |mean log ratio| > 0.03 and parallel off shows none.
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
log "parallel choice: $CHOICE"
if [ "${CHOICE%% *}" = off ]; then export PGOPTIONS="-c max_parallel_workers_per_gather=0"; fi

if [ "$(left)" -gt 600 ]; then
  log "ground-truth blocks start (limit $(left)s)"
  timeout -s INT -k 120 "$(left)" $PY scripts/ground_truth_blocks.py --blocks 50 --tag ic \
    > data/external/ground_truth_ic.log 2>&1
  log "ground truth rc=$?"; tail -2 data/external/ground_truth_ic.log
fi

if [ "$(left)" -gt 1200 ]; then
  log "M10 LLM proposals race+guard start (limit $(left)s)"
  timeout -s INT -k 120 "$(left)" $PY scripts/llm_proposals_run.py --suffix _ic --tag ic \
    >> data/external/llm_proposals_ic.log 2>&1
  log "M10 proposals rc=$?"; tail -2 data/external/llm_proposals_ic.log
  # rc 124 means the deadline cut it; the summary is rebuilt from the checkpoint.
  $PY scripts/llm_proposals_run.py --suffix _ic --tag ic --stage summary >> data/external/llm_proposals_ic.log 2>&1
fi
unset PGOPTIONS

FROZEN=$(alive | tr '\n' ' '); [ -n "$FROZEN" ] && kill -CONT $FROZEN
log "night done; LLM runs thawed: ${FROZEN:-none}"
