"""Compare LLM smoke runs: one row per result file of llm_smoke.py (+ llm_screen.py).

Reads experiments/results/llm_smoke_*.json and writes a JSON summary and a
Markdown table. Counts come straight from the files; nothing is re-measured.
A run is "complete" when every shape finished without a provider error. Plan
meter deltas are not shown: runs shared one meter, often in parallel.

    python scripts/llm_compare.py [--out ../experiments/results/llm_compare.json]
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

RESULTS = Path(__file__).resolve().parents[2] / "experiments" / "results"
SHAPES = 8


def summarise(path: Path) -> dict:
    data = json.loads(path.read_text())
    meta = data["meta"]
    shapes = data["shapes"]
    rejected: Counter = Counter()
    kept: Counter = Counter()
    calls: list[float] = []
    for shape in shapes:
        rejected.update(shape.get("rejected", {}))
        kept.update(shape.get("kept", {}))
        calls.extend(shape.get("seconds_per_call", []))
    interrupted = [s["shape_id"] for s in shapes if s.get("rejected", {}).get("provider_error")]
    row: dict = {
        "file": path.name,
        "provider": meta["provider"],
        "model": meta["model"],
        "data": "instacart"
        if meta.get("golden_db", "qc_golden").startswith("ic_")
        else "synthetic",
        "run": next((p for p in ("rep2", "rep3") if f"_{p}" in path.stem), "rep1"),
        "shapes_done": len(shapes) - len(interrupted),
        "complete": len(shapes) == SHAPES and not interrupted,
        "calls": len(calls),
        "saturated": sum(
            bool(s.get("saturated")) for s in shapes if s["shape_id"] not in interrupted
        ),
        "rejected_safety": rejected.get("rejected_safety", 0),
        "unplannable": rejected.get("rejected_invalid_ddl", 0),
        "provider_errors": rejected.get("provider_error", 0),
        "kept": dict(kept),
        "completion_tokens": sum(s.get("completion_tokens", 0) for s in shapes),
        "median_s_per_call": round(statistics.median(calls), 1) if calls else None,
        "max_tokens": meta.get("max_tokens"),
    }
    screen = data.get("screen")
    if screen:
        outcomes: Counter = Counter()
        tested = wall = 0
        for shape in screen["shapes"].values():
            outcomes.update(shape["summary"]["outcomes"])
            tested += shape["summary"]["rewrites_tested"]
            wall += shape["summary"]["rewrites_wall_clock"]
        rewrites = sum(v for k, v in outcomes.items() if k.startswith("rewrite:"))
        row["screen"] = {
            "indexes_after_plan_filter": outcomes.get("index:kept", 0),
            "stats_kept": outcomes.get("stats:kept", 0),
            "rewrites_tested": tested,
            "rewrites_screened": rewrites,
            "rewrites_wall_clock": wall,
        }
    return row


def table(rows: list[dict]) -> str:
    head = (
        "| data | model | run | shapes | calls | saturated | safety rej. | unplannable | "
        "index after filter | stats | rewrites tested | wall-clock rewrites | "
        "completion tokens | median s/call |"
    )
    lines = [head, "|" + "---|" * (head.count("|") - 1)]
    rows = sorted(rows, key=lambda r: (r["data"], r["provider"], r["model"], r["run"]))
    for r in rows:
        sc = r.get("screen") or {}
        lines.append(
            "| {data} | {m} | {run} | {sd}/8{flag} | {calls} | {sat} | {safe} | {unpl} | "
            "{idx} | {st} | {rt} | {wc} | {tok:,} | {med} |".format(
                data=r["data"],
                m=f"{r['provider']}/{r['model']}",
                run=r["run"],
                sd=r["shapes_done"],
                flag="" if r["complete"] else " (cut)",
                calls=r["calls"],
                sat=r["saturated"],
                safe=r["rejected_safety"],
                unpl=r["unplannable"],
                idx=sc.get("indexes_after_plan_filter", "-"),
                st=sc.get("stats_kept", "-"),
                rt=f"{sc['rewrites_tested']}/{sc['rewrites_screened']}" if sc else "-",
                wc=sc.get("rewrites_wall_clock", "-"),
                tok=r["completion_tokens"],
                med=r["median_s_per_call"],
            )
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS / "llm_compare.json")
    args = parser.parse_args()
    rows = [summarise(p) for p in sorted(RESULTS.glob("llm_smoke_*.json"))]
    args.out.write_text(json.dumps({"runs": rows}, indent=2) + "\n")
    md = table(rows)
    args.out.with_suffix(".md").write_text(md + "\n")
    print(md)


if __name__ == "__main__":
    main()
