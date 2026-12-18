"""A/A check of the guard's own block loop: fresh clone pairs versus one reused pair.

Runs app.guard.run_guard on a harmless candidate (an index on customers.city;
no protected transaction writes customers) with GUARD_CLONE_MODE=fresh and
then per_profile, on the same seeds. Setting min_runs = max_blocks = N means
no sequential look happens before block N, so every cell collects exactly N
paired blocks (unless the error ledger fails a cell). That gives each mode
enough blocks to estimate the lag-1 autocorrelation of the block log ratios,
and the verdict at block N is a fixed-n A/A decision.

Under the null (A and B equivalent) a cell should PASS, the mean log ratio
should be near 0, and the blocks should be independent (lag-1 near 0).
Writes experiments/results/guard_aa_clone_mode.json.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.guard import run_guard
from app.models import Candidate
from app.stats import lag1_autocorr

_LOG = logging.getLogger("guard_aa_check")


def _cell_series(profile: dict) -> dict[str, list[float]]:
    series: dict[str, list[float]] = {}
    for block in profile["blocks"]:
        for txn, record in block.get("transactions", {}).items():
            if record.get("d") is not None:
                series.setdefault(txn, []).append(float(record["d"]))
    return series


def _summarize(result) -> dict:
    out: dict = {"passed": result.passed, "failed_cell": result.failed_cell, "profiles": {}}
    rhos = []
    for name, profile in result.profiles.items():
        cells = {}
        for txn, d in _cell_series(profile).items():
            arr = np.array(d)
            rho = lag1_autocorr(arr) if arr.size >= 3 else math.nan
            if math.isfinite(rho):
                rhos.append(rho)
            cell = profile["cells"].get(txn, {})
            cells[txn] = {
                "n": int(arr.size),
                "mean_log": float(arr.mean()) if arr.size else None,
                "sd_log": float(arr.std(ddof=1)) if arr.size >= 2 else None,
                "lag1_autocorr": rho if math.isfinite(rho) else None,
                "state": cell.get("state"),
                "upper": cell.get("upper"),
                "se_inflation": cell.get("se_inflation"),
                "d": d,
            }
        out["profiles"][name] = {
            "clone_mode": profile.get("clone_mode"),
            "blocks": len(profile["blocks"]),
            "valid_blocks": sum(1 for b in profile["blocks"] if b.get("valid")),
            "seconds": profile.get("seconds"),
            "cells": cells,
        }
    out["mean_lag1_autocorr"] = float(np.mean(rhos)) if rhos else None
    out["cells_passed"] = sum(
        1 for p in out["profiles"].values() for c in p["cells"].values() if c["state"] == "PASS"
    )
    out["cells_total"] = sum(len(p["cells"]) for p in out["profiles"].values())
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blocks", type=int, default=40)
    parser.add_argument("--profiles", default="normal,flash5")
    parser.add_argument("--modes", default="fresh,per_profile")
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).parents[2] / "experiments/results/guard_aa_clone_mode.json",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    base = get_settings()
    profiles = [p.strip() for p in args.profiles.split(",") if p.strip()]
    candidate = Candidate(
        id="aa-harmless-city-index",
        job_id="guard-aa-check",
        shape_id="recent_orders",
        kind="index",
        sql="CREATE INDEX guard_aa_city ON customers(city)",
        rationale="A/A: no protected transaction writes customers",
        sample_idx=0,
    )
    report: dict = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "blocks_per_profile": args.blocks,
            "profiles": profiles,
            "candidate_sql": candidate.sql,
            "base_rate_tps": base.base_rate_tps,
            "block_seconds": base.block_seconds,
            "workers": base.workers,
            "delta": base.delta,
            "alpha": base.alpha,
            "seq_spending": base.seq_spending,
            "design": "min_runs = max_blocks = N: one look at block N per cell",
        },
        "modes": {},
    }
    for mode in [m.strip() for m in args.modes.split(",") if m.strip()]:
        settings = replace(
            base,
            guard_clone_mode=mode,
            max_blocks=args.blocks,
            min_runs=args.blocks,
            max_runs=max(base.max_runs, args.blocks),
            guard_profiles=profiles,
        )
        started = time.perf_counter()

        def progress(event: dict, mode: str = mode) -> None:
            if event.get("block", 0) % 10 == 0 or event.get("state"):
                _LOG.info("%s %s block %s", mode, event.get("profile"), event.get("block"))

        result = run_guard(
            replace(candidate), profiles, settings, seed=args.seed, progress=progress
        )
        summary = _summarize(result)
        summary["seconds"] = time.perf_counter() - started
        report["modes"][mode] = summary
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=1, default=str) + "\n")
        _LOG.info(
            "%s: %d/%d cells PASS, mean lag-1 %.3f, %.0f s",
            mode,
            summary["cells_passed"],
            summary["cells_total"],
            summary["mean_lag1_autocorr"] or float("nan"),
            summary["seconds"],
        )


if __name__ == "__main__":
    main()
