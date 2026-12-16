#!/usr/bin/env bash
# Copy scratch logs and scripts to the durable run_logs folder every 3 hours.
S=/tmp/runs
D=/home/subab/LLM-Verified-DB-Performance-Advisor/backend/data/external/run_logs
while true; do
  cp -pu $S/*.log $S/scratchpad/*.log $S/*.sh $S/scratchpad/*.sh $S/scratchpad/*.py $D/ 2>/dev/null
  sleep 10800
done
