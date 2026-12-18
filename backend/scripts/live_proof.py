"""Compare freshly measured guard blocks with the saved overnight blocks of the same cell.

Run after `ground_truth_blocks.py --tag demo` (same seed, so the same traffic timetable).
Prints, per block and transaction, the slowdown measured now next to the one recorded
on 16 Dec. Timings differ a little run to run; the direction and size should match.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TXNS = ("place_order", "update_status", "order_status", "stock_decrement", "picker_queue_read")


def load(path: Path) -> dict[tuple[str, str, int], dict]:
    opener = gzip.open if path.suffix == ".gz" else open
    out = {}
    with opener(path, "rt") as f:
        for line in f:
            r = json.loads(line)
            out[(r["candidate"], r["profile"], r["index"])] = r
    return out


def pct(x: float | None) -> str:
    return "   n/a" if x is None else f"{math.expm1(x) * 100:+6.1f}%"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tag", default="demo")
    args = parser.parse_args()
    live = load(ROOT / f"backend/data/external/ground_truth_blocks_{args.tag}.jsonl")
    saved = load(ROOT / "experiments/raw/ground_truth_blocks_ic.jsonl.gz")
    for key in sorted(live):
        now, old = live[key], saved.get(key)
        cand, profile, index = key
        print(f"\n{cand} {profile} block #{index}")
        print(f"  measured now: {now['finished_at'][:19]}   saved: "
              f"{old['finished_at'][:19] if old else 'none'}")
        print(f"  scheduled transactions  now {now['scheduled']}   saved "
              f"{old['scheduled'] if old else '-'}   (same seed = same timetable)")
        print(f"  {'transaction':<20}{'now':>9}{'saved':>9}")
        for t in TXNS:
            print(f"  {t:<20}{pct(now['d'].get(t)):>9}{pct(old['d'].get(t) if old else None):>9}")


if __name__ == "__main__":
    main()
