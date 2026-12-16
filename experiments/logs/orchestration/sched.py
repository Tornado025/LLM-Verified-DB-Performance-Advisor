import sys, math
from pathlib import Path
import numpy as np
sys.path.insert(0, "scripts"); sys.path.insert(0, ".")
from planted_effects import load_blocks, block_logs
from app.config import get_settings
s = get_settings()
for path in sys.argv[1:]:
    bl = list(load_blocks(Path(path)).values())
    print("==", Path(path).name)
    for prof in ("normal", "flash5"):
        by = {}
        for b in bl:
            if b["profile"] != prof: continue
            by.setdefault(b["index"], []).append((b["level"], b["seed"], b["starts_a"], sum(b["scheduled"].values()), b["scheduled"].get("place_order",0)))
        same_seed = all(len({x[1] for x in v}) == 1 for v in by.values())
        same_order = all(len({x[2] for x in v}) == 1 for v in by.values())
        same_sched = all(len({x[3] for x in v}) == 1 for v in by.values())
        print(f"  {prof}: seed same across levels per index={same_seed}, order same={same_order}, schedule size same={same_sched}")
        # block level mean log (A+B)/2 for place_order vs order, and schedule size
        tot = {True: [], False: []}
        for b in bl:
            if b["profile"] != prof: continue
            tot[b["starts_a"]].append(sum(b["scheduled"].values()))
        print(f"    scheduled txns: A-first mean {np.mean(tot[True]):.1f}  B-first mean {np.mean(tot[False]):.1f}")
        # within-index: does the index-level mean log explain the gap? regress sum on index fixed effects is impossible (order fixed per index);
        # instead correlate per-index mean of (logA+logB) across the two runs later
