import json, sys, time, subprocess
from dataclasses import replace
sys.path.insert(0, ".")
import numpy as np
from app.config import get_settings
from app.catalog import get_catalog
from app.llm.base import SchemaContext
from app.llm.ollama import OllamaProvider
from app.llm.prompts import SYSTEM, render as render_prompt
from app.pg import connect
from app.plans import explain
from app.sandbox import single_clone
from app.safety import check
from app.shapes import REPORT_SHAPES, load_as_of, render, sample_params
import logging; logging.getLogger("httpx").setLevel(logging.WARNING)
model = sys.argv[1]
s = replace(get_settings(), llm_provider="ollama", ollama_model=model)
shape = list(REPORT_SHAPES.values())[0] if isinstance(REPORT_SHAPES, dict) else REPORT_SHAPES[0]
with single_clone(s) as name, connect(name) as conn:
    sampled = sample_params(shape, conn, np.random.default_rng(1), load_as_of(conn))
    sql = render(shape, conn, sampled)
    plan = explain(conn, sql)
    cat = replace(get_catalog(conn), original_sql=sql)
    ctx = SchemaContext(cat.tables, cat.indexes, cat.row_counts, json.dumps(plan), 0)
    prompt = render_prompt(shape, ctx, 0, sql)
    print("prompt chars", len(SYSTEM) + len(prompt))
    p = OllamaProvider(s); p.request_budget = 4
    t = time.perf_counter(); r = p.suggest(shape, ctx, 0, sql); dt = time.perf_counter() - t
    print("seconds", round(dt, 1), "usage", {k: v for k, v in r.usage.items() if k != "calls"})
    print("candidates", len(r.candidates), [ (c.kind, check(c, cat)[0]) for c in r.candidates])
    for c in r.candidates[:3]: print("  ", c.kind, c.sql[:200].replace("\n", " "))
print(subprocess.run(["ollama", "ps"], capture_output=True, text=True).stdout)
