import sys, math, statistics as st
from contextlib import contextmanager
from dataclasses import replace
sys.path.insert(0, '.')
from app.config import get_settings
from app.models import Candidate
from app.sandbox import clone_pair, ClonePair
from app.guard import measure_fresh_block
s = replace(get_settings(), guard_washout_s=3.0)
c = Candidate(id="d", job_id="diag", shape_id="recent_orders", kind="stats", sql="ANALYZE customers", rationale="", sample_idx=0)
@contextmanager
def normal():
    with clone_pair(c, s) as p: yield p
@contextmanager
def swapped():
    with clone_pair(c, s) as p: yield ClonePair(p.b, p.a)
def w(r):
    for v in (r.metadata.get("work") or {}).get("statements", []):
        if "status FROM orders" in v.get("text", ""):
            return {f: v[f] for f in ("calls", "shared_blks_hit", "shared_blks_read")}
for label, opener in [("swapped(second-created is A)", swapped), ("normal(second-created is B)", normal)]:
    ds = []
    for i in range(4):
        _, ra, rb, starts_a, _ = measure_fresh_block(opener, "flash10", 778, i, s)
        d = math.log(st.fmean(rb.latencies["picker_queue_read"]) / st.fmean(ra.latencies["picker_queue_read"])); ds.append(d)
        print(label, i, "A first" if starts_a else "B first", "d=%.3f" % d, "A", w(ra), "B", w(rb), flush=True)
    print(label, "mean d %.3f" % st.fmean(ds), flush=True)
