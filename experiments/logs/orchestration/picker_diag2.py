import sys, math, statistics as st, logging
from functools import partial
from dataclasses import replace
sys.path.insert(0, '.')
from app.config import get_settings
from app.models import Candidate
from app.sandbox import clone_pair
from app.guard import measure_fresh_block
s = replace(get_settings(), guard_washout_s=3.0)
def cand(kind, sql):
    return Candidate(id="d", job_id="diag", shape_id="recent_orders", kind=kind, sql=sql, rationale="", sample_idx=0)
for label, c in [("customers_city_index", cand("index", "CREATE INDEX guard_aa_city ON customers(city)")),
                 ("noop_analyze", cand("stats", "ANALYZE customers"))]:
    ds = []
    for i in range(4):
        sched, ra, rb, starts_a, _ = measure_fresh_block(partial(clone_pair, c, s), "flash10", 777, i, s)
        a, b = ra.latencies["picker_queue_read"], rb.latencies["picker_queue_read"]
        d = math.log(st.fmean(b) / st.fmean(a)); ds.append(d)
        def w(r):
            out = {}
            for v in (r.metadata.get("work") or {}).get("statements", []):
                if "status IN" in v.get("text", ""):
                    out = {f: v.get(f) for f in ("calls", "shared_blks_hit", "shared_blks_read")}
            return out
        print(label, i, "A first" if starts_a else "B first", "d=%.3f" % d, "A", w(ra), "B", w(rb), flush=True)
    print(label, "mean d %.3f" % st.fmean(ds), flush=True)
