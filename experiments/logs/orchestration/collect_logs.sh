#!/bin/bash
# Copy run logs and raw block records into the repo (experiments/logs, experiments/raw),
# with scratch paths neutralised. Run after measurements finish.
set -e
R=/home/subab/LLM-Verified-DB-Performance-Advisor
X=$R/backend/data/external
S=/tmp/runs
L=$R/experiments/logs; W=$R/experiments/raw
mkdir -p $L/runs $L/orchestration $W
for f in $X/*.log; do cp -p "$f" $L/runs/; done
cp -p $S/night_go.log $L/runs/ 2>/dev/null || true
for f in $X/run_logs/*.log; do b=$(basename "$f"); [ -e $L/runs/$b ] || cp -p "$f" $L/runs/; done
for f in $X/run_logs/*.sh $X/run_logs/*.py; do cp -p "$f" $L/orchestration/; done
for f in $S/after_gt.sh $S/night_go.sh; do [ -e "$f" ] && cp -p "$f" $L/orchestration/; done
grep -rlF "$S" $L | xargs -r sed -i "s#$S/scratchpad#/tmp/runs#g; s#$S#/tmp/runs#g"
for f in $X/*.jsonl; do nice -n 19 gzip -c "$f" > $W/$(basename "$f").gz; done
grep -rlF "SCRATCH" $L $W || echo "no scratch paths left"
du -sh $L $W
