"""RQ3: are buffer and WAL counters steadier decision signals than wall-clock time?

Offline analysis of the Instacart planted ground-truth blocks (no new measurement).
Per block and arm, each signal is a block total over the same scheduled transactions:

- time:  total latency, sum over transactions of mean_ms * n
- buffers: shared_blks_hit + shared_blks_read (pg_stat_statements)
- dirtied: shared_blks_dirtied
- wal:   wal_bytes

For each candidate x profile cell, d = log(B / A) per block. Steadiness is the SD of d across
the cell's blocks. Verdicts use the margin delta on a fixed-n one-sided 95% t interval
(PASS if the upper bound < log(1 + delta), FAIL if the lower bound > it, else BLOCK). The full-data
verdict uses all blocks; flips are replays of n blocks drawn with replacement whose verdict
differs from it.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from scipy import stats

ROOT = Path(__file__).resolve().parents[2]
EXTERNAL = ROOT / "backend/data/external"
RESULTS = ROOT / "experiments/results"
SIGNALS = ("time", "buffers", "dirtied", "wal")


def signal(arm: dict, name: str) -> float:
    w = arm["work_totals"]
    if name == "time":
        return sum(arm["mean_ms"][t] * arm["n"][t] for t in arm["mean_ms"])
    if name == "buffers":
        return w["shared_blks_hit"] + w["shared_blks_read"]
    if name == "dirtied":
        return w["shared_blks_dirtied"]
    return w["wal_bytes"]


def verdict(d: np.ndarray, margin: float) -> str:
    n = len(d)
    m, se = d.mean(), d.std(ddof=1) / math.sqrt(n)
    if se == 0:
        return "PASS" if m < margin else "FAIL"
    q = stats.t.ppf(0.95, n - 1)
    if m + q * se < margin:
        return "PASS"
    if m - q * se > margin:
        return "FAIL"
    return "BLOCK"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--blocks", type=Path, default=EXTERNAL / "ground_truth_blocks_ic.jsonl")
    parser.add_argument("--delta", type=float, default=0.05)
    parser.add_argument("--n", type=int, default=10)
    parser.add_argument("--replays", type=int, default=500)
    parser.add_argument("--seed", type=int, default=20261217)
    parser.add_argument("--out", type=Path, default=RESULTS / "rq3_counters_ic.json")
    args = parser.parse_args()
    rng = np.random.default_rng(args.seed)
    margin = math.log1p(args.delta)

    cells: dict[tuple[str, str], dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    skipped = 0
    for line in args.blocks.open():
        r = json.loads(line)
        a, b = r.get("a"), r.get("b")
        if not (a and b and a.get("valid") and b.get("valid")):
            skipped += 1
            continue
        for s in SIGNALS:
            va, vb = signal(a, s), signal(b, s)
            if va > 0 and vb > 0:
                cells[(r["candidate"], r["profile"])][s].append(math.log(vb / va))

    out_cells = []
    agg: dict[str, dict[str, list]] = {s: {"sd": [], "flips": [], "replays": []} for s in SIGNALS}
    for (cand, prof), sig in sorted(cells.items()):
        row = {"candidate": cand, "profile": prof, "blocks": len(sig["time"])}
        for s in SIGNALS:
            d = np.asarray(sig[s])
            full = verdict(d, margin)
            draws = rng.integers(0, len(d), size=(args.replays, args.n))
            rv = [verdict(d[i], margin) for i in draws]
            flips = sum(v != full for v in rv)
            row[s] = {
                "mean_pct": round(100 * math.expm1(d.mean()), 2),
                "sd": round(float(d.std(ddof=1)), 4),
                "full_verdict": full,
                "replay_flips": flips,
            }
            agg[s]["sd"].append(float(d.std(ddof=1)))
            agg[s]["flips"].append(flips)
            agg[s]["replays"].append(args.replays)
        out_cells.append(row)

    summary = {
        s: {
            "median_sd": round(float(np.median(agg[s]["sd"])), 4),
            "flip_rate": round(sum(agg[s]["flips"]) / sum(agg[s]["replays"]), 4),
        }
        for s in SIGNALS
    }
    result = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "blocks_file": args.blocks.name,
            "skipped_invalid": skipped,
            "delta": args.delta,
            "n": args.n,
            "replays": args.replays,
            "seed": args.seed,
        },
        "summary": summary,
        "cells": out_cells,
    }
    args.out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(summary, indent=1))
    for row in out_cells:
        print(
            f"{row['candidate']:3} {row['profile']:8}",
            "  ".join(
                f"{s}:{row[s]['mean_pct']:+6.1f}% sd={row[s]['sd']:.3f} {row[s]['full_verdict']:5}"
                for s in SIGNALS
            ),
        )


if __name__ == "__main__":
    main()
