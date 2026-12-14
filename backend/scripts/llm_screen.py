"""Second half of the LLM smoke run: plan filter and equivalence on kept candidates.

Reads a result file of `llm_smoke.py`, re-renders each shape's report SQL with
the same seed on a fresh clone (same parameters, so the same SQL), and passes
the kept candidates through the pipeline's next stages: `plans.filter_candidates`
(plan unchanged, duplicates, unplannable) and, for rewrites, the tiered
equivalence check (`equivalence.check_rewrite`). Writes the outcome back into
the same file under "screen". Nothing is raced or applied.

    python scripts/llm_screen.py experiments/results/llm_smoke_ollama_qwen2.5-coder_7b.json
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.equivalence import EquivConfig, check_rewrite
from app.models import Candidate
from app.pg import connect
from app.plans import filter_candidates
from app.sandbox import single_clone
from app.shapes import REPORT_SHAPES, load_as_of, render, sample_params

_LOG = logging.getLogger("llm_screen")
# Real-clock references: the reports run on a frozen as_of clock, so a rewrite
# that reads the wall clock answers a different question.
WALL_CLOCK = re.compile(r"\b(now\s*\(|current_date\b|current_timestamp\b|localtimestamp\b)", re.I)


def screen_shape(entry: dict, seed: int, settings) -> dict:
    shape = REPORT_SHAPES[entry["shape_id"]]
    with single_clone(settings) as name, connect(name) as conn:
        sampled = sample_params(shape, conn, np.random.default_rng(seed), load_as_of(conn))
        sql = render(shape, conn, sampled)
        candidates = [
            Candidate(f"smoke:{shape.id}:{i:02d}", "smoke", shape.id, c["kind"], c["sql"], "", 0)
            for i, c in enumerate(entry["kept_sql"])
        ]
        kept, dropped = filter_candidates(candidates, sql, conn)
        rows = [
            {"kind": c.kind, "stage": "filter", "status": c.status, "reason": c.reason}
            for c in dropped
        ]
        for c in kept:
            row = {"kind": c.kind, "stage": "filter", "status": "kept", "reason": None}
            if c.kind == "rewrite":
                equiv = check_rewrite(conn, sql, c.sql, EquivConfig(seed=seed))
                row.update(
                    stage="equivalence",
                    status=equiv.label,
                    reason=equiv.reason,
                    tier_reached=equiv.tier_reached,
                    weak=equiv.weak,
                )
            row["wall_clock"] = bool(WALL_CLOCK.search(c.sql))
            rows.append(row)
    for row, c in zip(rows, [*dropped, *kept], strict=True):
        row.setdefault("wall_clock", bool(WALL_CLOCK.search(c.sql)))
        row["sql"] = c.sql
    rewrites = [r for r in rows if r["kind"] == "rewrite"]
    return {
        "report_sql": sql,
        "candidates": rows,
        "summary": {
            "outcomes": dict(Counter(f"{r['kind']}:{r['status']}" for r in rows)),
            "rewrites_tested": sum(r["status"] == "tested" for r in rewrites),
            "rewrites_wall_clock": sum(r["wall_clock"] for r in rewrites),
            "wall_clock_tested": sum(r["wall_clock"] and r["status"] == "tested" for r in rewrites),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("smoke_file", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    report = json.loads(args.smoke_file.read_text())
    seed = int(report["meta"]["seed"])
    settings = get_settings()
    screen: dict = {"created_at": datetime.now(UTC).isoformat(), "shapes": {}}
    for entry in report["shapes"]:
        if "error" in entry:
            continue
        try:
            result = screen_shape(entry, seed, settings)
        except Exception as exc:  # report and go on, as the smoke run does
            _LOG.exception("shape %s failed", entry["shape_id"])
            result = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        screen["shapes"][entry["shape_id"]] = result
        _LOG.info("%s: %s", entry["shape_id"], result.get("summary") or result.get("error"))
    report["screen"] = screen
    args.smoke_file.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("screen written into %s", args.smoke_file)


if __name__ == "__main__":
    main()
