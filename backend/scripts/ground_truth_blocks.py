"""Step 19.2: raw paired guard blocks for the planted candidate set, all profiles.

One measurement serves several analyses, as in the planted-effects study:
reference verdicts (ground truth, 19.2), every decision rule replayed on the same
blocks (RQ2 real, 19.3) and per-profile guard verdicts (RQ5 flips, 19.7). Each
block is a fresh clone pair (the guard's own `measure_fresh_block`); the
candidate's DDL goes on B only. Blocks are interleaved over time as
(index, profile, candidate) so drift spreads evenly, and every candidate sees the
same schedules (seed + index). Records are appended to a JSONL file as they
finish, so an interrupted run resumes where it stopped.

Planted candidates (19.2 dials):
  A1, A2, A4, A8  1, 2, 4 and 8 redundant indexes on orders (graded write cost)
  B1              store_stock(qty): stock_decrement updates qty, so no HOT updates
  C1, C2          customers(city), riders(store_id): no protected write touches them
A1 is orders(status), which is also dial B's second HOT killer (update_status).

Usage (from backend/, idle laptop):

    GUARD_WASHOUT_S=3 python scripts/ground_truth_blocks.py --blocks 40 --tag ic
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import statistics
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import hostinfo
from app.config import get_settings
from app.guard import measure_fresh_block
from app.models import Candidate
from app.sandbox import analyze, apply_ddl, clone_pair
from app.shapes import ORDER_TXNS

_LOG = logging.getLogger("ground_truth_blocks")
ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("normal", "flash5", "flash10", "flash20")
_REDUNDANT = (
    "CREATE INDEX ON public.orders(status)",
    "CREATE INDEX ON public.orders(delivered_at)",
    "CREATE INDEX ON public.orders(store_id, created_at)",
    "CREATE INDEX ON public.orders(customer_id, status)",
    "CREATE INDEX ON public.orders(created_at)",
    "CREATE INDEX ON public.orders(rider_id)",
    "CREATE INDEX ON public.orders(payment_mode)",
    "CREATE INDEX ON public.orders(total)",
)
CANDIDATES: dict[str, tuple[str, ...]] = {
    "A1": _REDUNDANT[:1],
    "A2": _REDUNDANT[:2],
    "A4": _REDUNDANT[:4],
    "A8": _REDUNDANT[:8],
    "B1": ("CREATE INDEX ON public.store_stock(qty)",),
    "C1": ("CREATE INDEX ON public.customers(city)",),
    "C2": ("CREATE INDEX ON public.riders(store_id)",),
}


@contextmanager
def planted_pair(name: str, settings):
    """A clone pair with every DDL statement of the candidate applied to B only."""
    statements = CANDIDATES[name]
    candidate = Candidate(
        id=f"planted-{name}",
        job_id="ground-truth",
        shape_id="recent_orders",
        kind="index",
        sql=statements[0],
        rationale="19.2 planted candidate",
        sample_idx=0,
    )
    with clone_pair(candidate, settings) as pair:
        for statement in statements[1:]:
            apply_ddl(pair.b, statement)
        if len(statements) > 1:
            analyze(pair.b)
        yield pair


def _side(result, block_seconds: float) -> dict:
    lat = result.latencies
    work = (result.metadata.get("work") or {}).get("totals")
    return {
        "seconds": result.seconds,
        "dropped": result.dropped,
        "completed": sum(len(v) for v in lat.values()),
        "errors": dict(result.errors),
        "oos": dict(result.metadata.get("oos") or {}),
        "valid": bool(result.metadata.get("valid")),
        "mean_ms": {k: statistics.fmean(v) if v else None for k, v in lat.items()},
        "p95_ms": {k: float(np.quantile(v, 0.95)) if v else None for k, v in lat.items()},
        "n": {k: len(v) for k, v in lat.items()},
        "work_totals": work,
        "queue_lag_p95_ms": result.metadata.get("queue_lag_p95_ms"),
        "achieved_tps": sum(len(v) for v in lat.values()) / result.seconds
        if result.seconds
        else None,
    }


def _d(a: dict, b: dict) -> dict:
    out = {}
    for txn in ORDER_TXNS:
        ma, mb = a["mean_ms"].get(txn), b["mean_ms"].get(txn)
        out[txn] = math.log(mb / ma) if ma and mb else None
    return out


def _load(path: Path) -> dict[tuple[str, str, int], dict]:
    done: dict[tuple[str, str, int], dict] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue  # torn last line after an interruption
            done[(r["candidate"], r["profile"], r["index"])] = r
    return done


def summarise(records: list[dict], delta: float) -> dict:
    """Per candidate x profile x transaction: mean d with a t 95% CI (raw view)."""
    out: dict = {}
    for r in records:
        out.setdefault(r["candidate"], {}).setdefault(r["profile"], []).append(r)
    summary: dict = {}
    for cand, by_profile in out.items():
        summary[cand] = {}
        for profile, rows in by_profile.items():
            cells = {}
            for txn in ORDER_TXNS:
                ds = [r["d"][txn] for r in rows if r["d"].get(txn) is not None]
                if len(ds) >= 2:
                    m, sd = statistics.fmean(ds), statistics.stdev(ds)
                    half = 1.96 * sd / math.sqrt(len(ds))
                    cells[txn] = {
                        "n": len(ds),
                        "effect": math.expm1(m),
                        "ci": [math.expm1(m - half), math.expm1(m + half)],
                        "sd_log": sd,
                    }
            summary[cand][profile] = {"blocks": len(rows), "cells": cells}
    return {"delta": delta, "candidates": summary}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--blocks", type=int, default=40, help="blocks per candidate x profile")
    parser.add_argument("--profiles", default=",".join(PROFILES))
    parser.add_argument("--candidates", default=",".join(CANDIDATES))
    parser.add_argument("--seed", type=int, default=20261216)
    parser.add_argument("--tag", default="ic")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    blocks_file = ROOT / f"backend/data/external/ground_truth_blocks_{args.tag}.jsonl"
    out = ROOT / f"experiments/results/ground_truth_blocks_{args.tag}.json"
    profiles = [p for p in args.profiles.split(",") if p]
    names = [c for c in args.candidates.split(",") if c]
    unknown = set(names) - set(CANDIDATES)
    if unknown:
        raise SystemExit(f"unknown candidates: {sorted(unknown)}")
    done = _load(blocks_file)
    plan = [(c, p, i) for i in range(args.blocks) for p in profiles for c in names]
    todo = [key for key in plan if key not in done]
    _LOG.info("%d blocks planned, %d done, %d to go", len(plan), len(plan) - len(todo), len(todo))
    for n, (cand, profile, index) in enumerate(todo, 1):
        host = hostinfo.snapshot()
        started = time.perf_counter()
        try:
            schedule, ra, rb, starts_a, prep = measure_fresh_block(
                lambda cand=cand: planted_pair(cand, settings), profile, args.seed, index, settings
            )
        except Exception:
            _LOG.exception("block %s %s %d failed; it stays to-do", cand, profile, index)
            time.sleep(30)
            continue
        a, b = _side(ra, settings.block_seconds), _side(rb, settings.block_seconds)
        record = {
            "candidate": cand,
            "profile": profile,
            "index": index,
            "seed": args.seed,
            "starts_a": starts_a,
            "scheduled": len(schedule),
            "wall_seconds": time.perf_counter() - started,
            "a": a,
            "b": b,
            "d": _d(a, b),
            "host_before": host,
            "finished_at": datetime.now(UTC).isoformat(),
        }
        with blocks_file.open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        _LOG.info(
            "%d/%d %s %s #%d: %.0f s, achieved A %.0f B %.0f tps, valid %s/%s",
            n,
            len(todo),
            cand,
            profile,
            index,
            record["wall_seconds"],
            a["achieved_tps"] or 0,
            b["achieved_tps"] or 0,
            a["valid"],
            b["valid"],
        )
    records = list(_load(blocks_file).values())
    report = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "golden_db": settings.golden_db,
            "candidates": {c: list(CANDIDATES[c]) for c in names},
            "profiles": profiles,
            "blocks_per_cell": args.blocks,
            "block_seconds": settings.block_seconds,
            "base_rate_tps": settings.base_rate_tps,
            "workers": settings.workers,
            "guard_washout_s": settings.guard_washout_s,
            "pgoptions": os.getenv("PGOPTIONS", ""),
            "blocks_file": str(blocks_file),
        },
        "summary": summarise(records, settings.delta),
    }
    out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("written to %s", out)


if __name__ == "__main__":
    main()
