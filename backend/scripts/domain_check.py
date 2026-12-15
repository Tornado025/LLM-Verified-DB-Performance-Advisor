"""Check that the report shapes and order transactions work on the configured data.

For every report shape: render it with seeded parameters on the live database,
run it, and record rows, median time over 5 runs and the plan's top node. Then
run one short workload block per profile on a fresh clone pair with no
candidate (A/A) and record validity, achieved rate and per-transaction counts.
Point GOLDEN_DB/LIVE_DB at the data to check (e.g. ic_golden/ic_live).

    GOLDEN_DB=ic_golden LIVE_DB=ic_live python scripts/domain_check.py \
        --out ../experiments/results/domain_check_ic.json
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.guard import measure_fresh_block
from app.models import Candidate
from app.pg import connect
from app.sandbox import clone_pair
from app.shapes import REPORT_SHAPES, load_as_of, render, sample_params

_LOG = logging.getLogger("domain_check")


def check_shapes(dbname: str, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    out = {}
    with connect(dbname) as conn:
        as_of = load_as_of(conn)
        for shape_id, shape in REPORT_SHAPES.items():
            params = sample_params(shape, conn, rng, as_of)
            query = render(shape, conn, params)
            times, rows = [], 0
            for _ in range(5):
                started = time.perf_counter()
                rows = len(conn.execute(query).fetchall())
                times.append((time.perf_counter() - started) * 1000)
            plan = conn.execute("EXPLAIN (FORMAT JSON) " + query).fetchone()[0][0]["Plan"]
            out[shape_id] = {
                "rows": rows,
                "median_ms": statistics.median(times),
                "top_node": plan["Node Type"],
                "total_cost": plan["Total Cost"],
            }
            _LOG.info(
                "%s: %d rows, %.1f ms, %s",
                shape_id,
                rows,
                out[shape_id]["median_ms"],
                plan["Node Type"],
            )
    return out


def check_workload(settings, profiles: list[str], seed: int) -> dict:
    candidate = Candidate(
        id="domain-check",
        job_id="domain-check",
        shape_id="recent_orders",
        kind="stats",
        sql="ANALYZE customers",
        rationale="A/A: no change",
        sample_idx=0,
    )
    out = {}
    for profile in profiles:
        started = time.perf_counter()
        schedule, ra, rb, _, _ = measure_fresh_block(
            lambda: clone_pair(candidate, settings), profile, seed, 0, settings
        )
        side = {}
        for arm, r in (("a", ra), ("b", rb)):
            side[arm] = {
                "valid": bool(r.metadata.get("valid")),
                "dropped": r.dropped,
                "completed": sum(len(v) for v in r.latencies.values()),
                "errors": dict(r.errors),
                "oos": dict(r.metadata.get("oos") or {}),
                "mean_ms": {k: statistics.fmean(v) if v else None for k, v in r.latencies.items()},
            }
        out[profile] = {
            "scheduled": len(schedule),
            "configured_tps": len(schedule) / settings.block_seconds,
            "wall_seconds": time.perf_counter() - started,
            **side,
        }
        _LOG.info(
            "%s: scheduled %d, valid %s/%s, completed %d/%d",
            profile,
            len(schedule),
            side["a"]["valid"],
            side["b"]["valid"],
            side["a"]["completed"],
            side["b"]["completed"],
        )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--profiles", default="normal,flash5,flash10,flash20")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    report = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "golden_db": settings.golden_db,
            "live_db": settings.live_db,
            "seed": args.seed,
            "note": "smoke check, not a measurement: run on a busy machine is fine",
        },
        "shapes": check_shapes(settings.live_db, args.seed),
        "workload": check_workload(settings, [p for p in args.profiles.split(",") if p], args.seed),
    }
    args.out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("written to %s", args.out)


if __name__ == "__main__":
    main()
