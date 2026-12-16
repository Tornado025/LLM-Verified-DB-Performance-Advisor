import sys, time, statistics as st
sys.path.insert(0, '.')
from app.config import get_settings
from app.models import Candidate
from app.sandbox import clone_pair
from app.pg import connect
from app.workload import prepare_clone, load_profiles, warm_reports
from app.shapes import TXN_SQL
s = get_settings()
cand = Candidate(id="aa", job_id="diag", shape_id="recent_orders", kind="index", sql="CREATE INDEX guard_aa_city ON customers(city)", rationale="", sample_idx=0)
sql = TXN_SQL["picker_queue_read"][0]
prof = load_profiles()["normal"]
with clone_pair(cand, s) as pair:
    for db in (pair.a, pair.b):
        prepare_clone(db, prof, 1); warm_reports(db)
    conns = {k: connect(getattr(pair, k)) for k in "ab"}
    for k, c in conns.items():
        plan = c.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, {"store_id": 3}).fetchall()
        print(k, "\n   ".join(r[0] for r in plan))
    times = {"a": [], "b": []}
    for i in range(400):
        for k in ("ab" if i % 2 else "ba"):
            t = time.perf_counter(); conns[k].execute(sql, {"store_id": 1 + i % 20}).fetchall(); times[k].append(time.perf_counter() - t)
    for k in "ab": print(k, "median ms %.3f" % (1000 * st.median(times[k])))
