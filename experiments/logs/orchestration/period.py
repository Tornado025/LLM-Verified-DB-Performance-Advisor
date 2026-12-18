import sys, math, json
from pathlib import Path
import numpy as np
sys.path.insert(0, "scripts"); sys.path.insert(0, ".")
from planted_effects import load_blocks, block_logs, valid
from app.config import get_settings
s = get_settings()
for path in sys.argv[1:]:
    blocks = list(load_blocks(Path(path)).values())
    print("==", path.split("/")[-1], len(blocks))
    for prof in ("normal", "flash5"):
        for txn in ("place_order", "update_status", "stock_decrement", "picker_queue_read", "order_status"):
            pa, pb, wa, wb = [], [], [], []
            for lv in sorted({b["level"] for b in blocks}):
                pool = [b for b in blocks if b["level"] == lv and b["profile"] == prof]
                rows = [(b["starts_a"], block_logs(b, txn, s)) for b in pool]
                rows = [(f, x) for f, x in rows if x is not None]
                a1 = np.array([x[0] for f, x in rows if f]); a2 = np.array([x[0] for f, x in rows if not f])
                b1 = np.array([x[1] for f, x in rows if not f]); b2 = np.array([x[1] for f, x in rows if f])
                pa.append(a1.mean() - a2.mean()); wa.append(a1.var(ddof=1)/a1.size + a2.var(ddof=1)/a2.size)
                pb.append(b1.mean() - b2.mean()); wb.append(b1.var(ddof=1)/b1.size + b2.var(ddof=1)/b2.size)
            def pool_(v, w):
                w = 1/np.array(w); m = float((np.array(v)*w).sum()/w.sum()); se = math.sqrt(1/w.sum())
                return f"{100*m:6.2f} ±{196*se:5.2f}"
            gap = [a-b for a, b in zip(pa, pb)]
            print(f"  {prof:7} {txn:18} P_A(first-second) {pool_(pa,wa)}  P_B {pool_(pb,wb)}  gap {pool_(gap,[x+y for x,y in zip(wa,wb)])}")
