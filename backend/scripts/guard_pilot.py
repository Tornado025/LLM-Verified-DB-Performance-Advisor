"""M10 pilot: one real candidate through guard blocks under every load profile.

Before the RQ1-RQ5 runs this answers three planning questions:

1. Does each profile reach its configured rate? Configured rate is the
   schedule's arrivals per second; achieved rate is completed transactions per
   second of block time, per arm. A configured multiplier is not achieved
   throughput, so the paper quotes the achieved one.
2. How long is one block per profile, wall clock, including clone and washout?
3. How noisy is the paired statistic d = log(mean_B / mean_A) per transaction?
   This sizes the number of blocks the guard needs at margin DELTA.

The candidate is an index a hosted LLM proposed in the smoke runs, applied to B
only by `clone_pair`, exactly as in the guard. Blocks are appended to a JSONL
file as they finish, so an interrupted pilot resumes where it stopped.

Usage (from backend/, idle laptop):

    GUARD_WASHOUT_S=3 python scripts/guard_pilot.py --blocks 12
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import statistics
import sys
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import hostinfo
from app.config import get_settings
from app.guard import measure_fresh_block
from app.models import Candidate
from app.sandbox import clone_pair
from app.shapes import ORDER_TXNS

_LOG = logging.getLogger("guard_pilot")
ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("normal", "flash5", "flash10", "flash20")
# Proposed by deepseek-v4-pro for recent_orders in llm_smoke (2026-12-14); kept by
# the plan filter. It touches orders, which every order transaction writes.
CANDIDATE_SQL = "CREATE INDEX ON public.orders(customer_id, created_at)"


def _side(result, block_seconds: float) -> dict:
    completed = sum(len(v) for v in result.latencies.values())
    errors = sum(result.errors.values())
    return {
        "seconds": result.seconds,
        "dropped": result.dropped,
        "completed": completed,
        "errors": errors,
        "achieved_tps": completed / result.seconds if result.seconds else None,
        "achieved_tps_nominal": completed / block_seconds,
        "mean_ms": {k: statistics.fmean(v) if v else None for k, v in result.latencies.items()},
        "n": {k: len(v) for k, v in result.latencies.items()},
        "metadata_keys": sorted(result.metadata),
    }


def _d(a: dict, b: dict) -> dict:
    out = {}
    for txn in ORDER_TXNS:
        ma, mb = a["mean_ms"].get(txn), b["mean_ms"].get(txn)
        out[txn] = math.log(mb / ma) if ma and mb else None
    return out


def _load(path: Path) -> dict[tuple[str, int], dict]:
    done: dict[tuple[str, int], dict] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # torn last line after an interruption
            done[(record["profile"], record["index"])] = record
    return done


def summarise(records: list[dict], block_seconds: float, delta: float) -> dict:
    out = {}
    for profile in PROFILES:
        rows = [r for r in records if r["profile"] == profile]
        if not rows:
            continue
        configured = [r["scheduled_total"] / block_seconds for r in rows]
        achieved = [r[arm]["achieved_tps"] for r in rows for arm in ("a", "b")]
        dropped = [r[arm]["dropped"] / max(r["scheduled_total"], 1) for r in rows for arm in "ab"]
        errors = [r[arm]["errors"] / max(r[arm]["completed"], 1) for r in rows for arm in "ab"]
        cells = {}
        for txn in ORDER_TXNS:
            ds = [r["d"][txn] for r in rows if r["d"].get(txn) is not None]
            if len(ds) >= 2:
                sd = statistics.stdev(ds)
                # Blocks for a one-sided 95% bound to sit DELTA from an effect of zero.
                need = math.ceil((1.645 * sd / math.log(1 + delta)) ** 2) if sd else 1
                cells[txn] = {
                    "n": len(ds),
                    "mean_d": statistics.fmean(ds),
                    "sd_d": sd,
                    "blocks_for_margin_at_zero_effect": need,
                }
        out[profile] = {
            "blocks": len(rows),
            "configured_tps": statistics.fmean(configured),
            "achieved_tps_mean": statistics.fmean(achieved),
            "achieved_tps_min": min(achieved),
            "achieved_over_configured": statistics.fmean(achieved) / statistics.fmean(configured),
            "dropped_fraction_mean": statistics.fmean(dropped),
            "dropped_fraction_max": max(dropped),
            "error_rate_mean": statistics.fmean(errors),
            "wall_seconds_per_block": statistics.fmean(r["wall_seconds"] for r in rows),
            "cells": cells,
        }
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--blocks", type=int, default=12, help="blocks per profile")
    parser.add_argument("--profiles", default=",".join(PROFILES))
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--candidate", default=CANDIDATE_SQL)
    parser.add_argument("--blocks-file", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=ROOT / "experiments/results/guard_pilot.json")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    blocks_file = args.blocks_file or ROOT / "backend/data/external/guard_pilot_blocks.jsonl"
    blocks_file.parent.mkdir(parents=True, exist_ok=True)
    profiles = [p for p in args.profiles.split(",") if p]
    done = _load(blocks_file)
    plan = [(p, i) for i in range(args.blocks) for p in profiles]  # interleaved over time
    todo = [key for key in plan if key not in done]
    _LOG.info("%d blocks planned, %d done, %d to go", len(plan), len(plan) - len(todo), len(todo))
    for n, (profile, index) in enumerate(todo, 1):
        candidate = Candidate(
            id="pilot",
            job_id="guard-pilot",
            shape_id="recent_orders",
            kind="index",
            sql=args.candidate,
            rationale="M10 pilot",
            sample_idx=0,
        )
        host = hostinfo.snapshot()
        started = time.perf_counter()
        try:
            schedule, result_a, result_b, starts_a, prep = measure_fresh_block(
                partial(clone_pair, candidate, settings), profile, args.seed, index, settings
            )
        except Exception:
            _LOG.exception("block %s %d failed; it stays to-do", profile, index)
            time.sleep(30)
            continue
        wall = time.perf_counter() - started
        a = _side(result_a, settings.block_seconds)
        b = _side(result_b, settings.block_seconds)
        record = {
            "profile": profile,
            "index": index,
            "seed": args.seed,
            "starts_a": starts_a,
            "scheduled_total": len(schedule),
            "wall_seconds": wall,
            "a": a,
            "b": b,
            "d": _d(a, b),
            "prepare_seconds": {k: v.get("seconds") for k, v in (prep or {}).items()},
            "host_before": host,
        }
        with blocks_file.open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        _LOG.info(
            "%d/%d %s #%d: %.0f s wall, scheduled %d, achieved A %.1f B %.1f tps, dropped %d/%d",
            n,
            len(todo),
            profile,
            index,
            wall,
            len(schedule),
            a["achieved_tps"] or 0,
            b["achieved_tps"] or 0,
            a["dropped"],
            b["dropped"],
        )
    records = list(_load(blocks_file).values())
    report = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "candidate": args.candidate,
            "blocks_per_profile": args.blocks,
            "profiles": profiles,
            "block_seconds": settings.block_seconds,
            "base_rate_tps": settings.base_rate_tps,
            "workers": settings.workers,
            "guard_washout_s": settings.guard_washout_s,
            "guard_clone_mode": settings.guard_clone_mode,
            "delta": settings.delta,
            "blocks_file": str(blocks_file),
            "note": "configured rate = scheduled arrivals / block_seconds; "
            "achieved = completed / measured block seconds, per arm",
        },
        "profiles": summarise(records, settings.block_seconds, settings.delta),
    }
    args.out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("written to %s", args.out)


if __name__ == "__main__":
    main()
