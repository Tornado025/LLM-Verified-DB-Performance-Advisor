import sys, math, statistics as st
from contextlib import contextmanager
from dataclasses import replace
sys.path.insert(0, '.')
from app.config import get_settings
from app.models import Candidate
from app.sandbox import clone_pair
from app.guard import measure_fresh_block
from app.pg import connect
seed = int(sys.argv[1]); n = int(sys.argv[2])
s = replace(get_settings(), guard_washout_s=3.0)
c = Candidate(id="d", job_id="diag", shape_id="recent_orders", kind="stats", sql="ANALYZE customers", rationale="", sample_idx=0)
server = {}
Q = ("SELECT substring(query from 'dpa:txn=([a-z_]+)'), sum(calls)::bigint, sum(total_exec_time) FROM pg_stat_statements "
     "WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database()) AND query LIKE '%dpa:txn=%' GROUP BY 1")
@contextmanager
def opener():
    with clone_pair(c, s) as p:
        yield p
        for k, db in (("a", p.a), ("b", p.b)):
            with connect(db) as conn:
                server[k] = {r[0]: (r[1], r[2]) for r in conn.execute(Q).fetchall()}
for i in range(n):
    _, ra, rb, starts_a, _ = measure_fresh_block(opener, "flash10", seed, i, s)
    for t in ("place_order", "update_status", "order_status", "stock_decrement", "picker_queue_read"):
        la, lb = ra.latencies[t], rb.latencies[t]
        sa, sb = server["a"].get(t), server["b"].get(t)
        ex = (f"server/call A {sa[1]/sa[0]:.2f} B {sb[1]/sb[0]:.2f} d={math.log((sb[1]/sb[0])/(sa[1]/sa[0])):+.3f}" if sa and sb else "server n/a")
        print(f"seed {seed} blk {i} {'A' if starts_a else 'B'}1st {t:18s} client A {st.fmean(la):6.2f} B {st.fmean(lb):6.2f} d={math.log(st.fmean(lb)/st.fmean(la)):+.3f} | {ex}", flush=True)
