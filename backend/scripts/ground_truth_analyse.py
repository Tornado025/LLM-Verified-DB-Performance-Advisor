"""Analyse the planted-candidate blocks: reference verdicts (19.2), RQ2 real (19.3), RQ5 planted.

Input: the JSONL written by `ground_truth_blocks.py` (one record per paired block:
candidate, profile, index, starts_a, per-arm mean_ms / n / errors / oos / valid).
No database is used; everything here is computed from the recorded blocks.

1. Reference verdicts (step 19.2). Per candidate, profile and protected
   transaction: the paired estimate mean d = log(mean_B / mean_A) over valid
   blocks, with a 95% t interval. Labels per profile: harmful if some
   transaction's interval lies above log(1 + delta), harmless if every
   transaction's interval lies below it, borderline otherwise. The candidate
   label uses normal and flash10, as 19.2 specifies; an all-profile label is also
   given.
2. RQ2 real (step 19.3, noise 0 only: the 5% and 10% injected-noise variants were
   not run). Each decider sees blocks drawn with replacement from the recorded
   pool of each profile:
   - mars_guard is the guard's own decision code (`_guard_custom_profile`), run
     profile by profile and stopping as `run_guard` does;
   - the baselines from `app.simulate` (single_run, median5_band, threshold10,
     threshold2x, ttest_fixed) get the per-block means as their runs, one cell per
     (profile, transaction), and approve only if every cell approves. That is the
     same structure the guard has, so the comparison is about the rule alone.
   False apply = approved and harmful; false block = not approved and harmless.
   Borderline candidates are reported separately.
3. RQ5 planted (step 19.7): each profile's guard verdict on its own. A flip is
   normal PASS with a flash profile FAIL or BLOCK.

    python scripts/ground_truth_analyse.py --tag ic
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from scipy.stats import t as student_t

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.guard import _guard_custom_profile, _make_tests
from app.shapes import ORDER_TXNS
from app.simulate import (
    decide_median5_band,
    decide_single_run,
    decide_threshold2x,
    decide_threshold10,
    decide_ttest_fixed,
    wilson,
)
from app.workload import BlockResult

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ("normal", "flash5", "flash10", "flash20")
LABEL_PROFILES = ("normal", "flash10")


def load(path: Path) -> dict[str, dict[str, list[dict]]]:
    """{candidate: {profile: [record, ...]}} in measurement order; torn lines skipped."""
    pools: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for line in path.read_text().splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        pools[r["candidate"]][r["profile"]].append(r)
    for profiles in pools.values():
        for records in profiles.values():
            records.sort(key=lambda r: r["index"])
    return pools


def usable(r: dict, txn: str, min_n: int) -> tuple[float, float] | None:
    """(mean A, mean B) for one transaction of a valid block, else None."""
    a, b = r["a"], r["b"]
    if not (a["valid"] and b["valid"]):
        return None
    if a["n"].get(txn, 0) < min_n or b["n"].get(txn, 0) < min_n:
        return None
    ma, mb = a["mean_ms"].get(txn), b["mean_ms"].get(txn)
    if not ma or not mb or ma <= 0 or mb <= 0:
        return None
    return ma, mb


# 1. Reference verdicts -------------------------------------------------------


def cell_truth(records: list[dict], txn: str, min_n: int) -> dict:
    pairs = [x for r in records if (x := usable(r, txn, min_n))]
    if len(pairs) < 2:
        return {"n": len(pairs), "mean_log": None}
    d = np.log([b for _, b in pairs]) - np.log([a for a, _ in pairs])
    mean, se = float(d.mean()), float(d.std(ddof=1)) / math.sqrt(d.size)
    half = float(student_t.ppf(0.975, d.size - 1)) * se
    return {
        "n": int(d.size),
        "mean_log": mean,
        "sd_log": float(d.std(ddof=1)),
        "ci_log": [mean - half, mean + half],
        "effect": math.expm1(mean),
        "effect_ci": [math.expm1(mean - half), math.expm1(mean + half)],
    }


def label(cells: dict[str, dict], delta: float) -> str:
    bound = math.log1p(delta)
    usable_cells = [c for c in cells.values() if c.get("mean_log") is not None]
    if not usable_cells:
        return "unknown"
    if any(c["ci_log"][0] > bound for c in usable_cells):
        return "harmful"
    if all(c["ci_log"][1] < bound for c in usable_cells):
        return "harmless"
    return "borderline"


def combine(labels: list[str]) -> str:
    if "harmful" in labels:
        return "harmful"
    if labels and all(x == "harmless" for x in labels):
        return "harmless"
    return "borderline"


def truth(pools, settings) -> dict:
    out = {}
    for cand, profiles in sorted(pools.items()):
        per_profile = {}
        for p in PROFILES:
            if p not in profiles:
                continue
            cells = {
                txn: cell_truth(profiles[p], txn, settings.min_samples_per_block)
                for txn in ORDER_TXNS
            }
            worst = max(
                ((txn, c) for txn, c in cells.items() if c.get("mean_log") is not None),
                key=lambda x: x[1]["mean_log"],
                default=(None, {}),
            )
            per_profile[p] = {
                "blocks": len(profiles[p]),
                "valid_blocks": sum(r["a"]["valid"] and r["b"]["valid"] for r in profiles[p]),
                "label": label(cells, settings.delta),
                "worst_txn": worst[0],
                "worst_effect": worst[1].get("effect"),
                "cells": cells,
            }
        out[cand] = {
            "label": combine([per_profile[p]["label"] for p in LABEL_PROFILES if p in per_profile]),
            "label_all_profiles": combine([v["label"] for v in per_profile.values()]),
            "profiles": per_profile,
        }
    return out


# 2./3. Replays -----------------------------------------------------------------


def rebuild(r: dict):
    """A recorded block in the shape `_guard_custom_profile` consumes.

    Only per-transaction means and counts were recorded, so each arm's latencies
    are n copies of its mean: the guard statistic (mean) and the sample counts are
    exact; the per-block p95 it logs is not used in any decision. Attempts per
    transaction (for the error ledger) are completed plus errors, the larger arm.
    """
    attempts = {
        txn: max(
            r["a"]["n"].get(txn, 0) + r["a"]["errors"].get(txn, 0),
            r["b"]["n"].get(txn, 0) + r["b"]["errors"].get(txn, 0),
        )
        for txn in ORDER_TXNS
    }
    schedule = [SimpleNamespace(txn=txn) for txn, k in attempts.items() for _ in range(k)]

    def side(s: dict) -> BlockResult:
        lat = {txn: [s["mean_ms"][txn]] * s["n"][txn] for txn in s["n"] if s["mean_ms"].get(txn)}
        meta = {"valid": s["valid"], "oos": s.get("oos") or {}, "actual_seconds": s["seconds"]}
        return BlockResult(s["seconds"], lat, s["errors"], s["dropped"], meta)

    return schedule, side(r["a"]), side(r["b"]), r["starts_a"], None


def guard_profile(
    records: list[dict], profile: str, order: list[int], settings, seed: int
) -> tuple[str, int]:
    """The guard's verdict on one profile from blocks in the given order."""

    def measure(index: int):
        return rebuild(records[order[index]])

    tests = _make_tests(settings, tuple(ORDER_TXNS), 1)
    data, failure, stop = _guard_custom_profile(
        nullcontext, profile, seed, settings, tests, None, 0.0, measure=measure
    )
    used = len(data["blocks"])
    if failure:
        return "FAIL", used
    if stop or any(c["state"] != "PASS" for c in data["cells"].values()):
        return "BLOCK", used
    return "PASS", used


BASELINES = {
    "single_run": lambda a, b, d, al: decide_single_run(a, b, d),
    "median5_band": lambda a, b, d, al: decide_median5_band(a, b, d),
    "threshold10": lambda a, b, d, al: decide_threshold10(a, b),
    "threshold2x": lambda a, b, d, al: decide_threshold2x(a, b),
    "ttest_fixed": lambda a, b, d, al: decide_ttest_fixed(a, b, d, al),
}


def baseline_verdict(name, profiles, orders, settings) -> tuple[bool, int]:
    """Approve only if every (profile, transaction) cell approves."""
    used_total = 0
    for p, records in profiles.items():
        seq = [records[i] for i in orders[p]]
        for txn in ORDER_TXNS:
            pairs = [x for r in seq if (x := usable(r, txn, settings.min_samples_per_block))]
            if len(pairs) < 10:
                return False, used_total
            a = [x[0] for x in pairs]
            b = [x[1] for x in pairs]
            ok, used = BASELINES[name](a, b, settings.delta, settings.alpha)
            used_total = max(used_total, used)
            if not ok:
                return False, used_total
    return True, used_total


def replay(pools, settings, seed: int, replays: int) -> tuple[dict, dict]:
    """RQ2 approval rates per decider and RQ5 per-profile verdicts per candidate."""
    rq2: dict[str, dict] = {}
    rq5: dict[str, dict] = {}
    length = settings.max_blocks
    for ci, (cand, profiles) in enumerate(sorted(pools.items())):
        profiles = {p: profiles[p] for p in PROFILES if p in profiles}
        rng = np.random.default_rng([seed, ci])
        approve: Counter[str] = Counter()
        blocks_used: dict[str, list[int]] = defaultdict(list)
        per_profile: dict[str, Counter] = {p: Counter() for p in profiles}
        flips: Counter[str] = Counter()
        for _ in range(replays):
            orders = {
                p: rng.integers(0, len(r), size=max(length, 40)).tolist()
                for p, r in profiles.items()
            }
            verdicts, used = {}, {}
            for p, records in profiles.items():
                verdicts[p], used[p] = guard_profile(records, p, orders[p], settings, seed)
                per_profile[p][verdicts[p]] += 1
            # Pipeline guard: profiles in order, stop at the first non-PASS.
            total = 0
            passed = True
            for p in profiles:
                total += used[p]
                if verdicts[p] != "PASS":
                    passed = False
                    break
            approve["mars_guard"] += passed
            blocks_used["mars_guard"].append(total)
            if verdicts.get("normal") == "PASS":
                for p in profiles:
                    if p != "normal" and verdicts[p] != "PASS":
                        flips[p] += 1
            for name in BASELINES:
                ok, n = baseline_verdict(name, profiles, orders, settings)
                approve[name] += ok
                blocks_used[name].append(n * len(profiles))
        rq2[cand] = {
            name: {
                "approved": approve[name],
                "rate": approve[name] / replays,
                "wilson95": wilson(approve[name], replays),
                "mean_blocks": float(np.mean(blocks_used[name])),
            }
            for name in ("mars_guard", *BASELINES)
        }
        normal_pass = per_profile.get("normal", Counter())["PASS"]
        rq5[cand] = {
            "verdicts": {p: dict(c) for p, c in per_profile.items()},
            "normal_pass": normal_pass,
            "flip_given_normal_pass": {
                p: {
                    "k": flips[p],
                    "rate": flips[p] / normal_pass if normal_pass else None,
                    "wilson95": wilson(flips[p], normal_pass) if normal_pass else None,
                }
                for p in profiles
                if p != "normal"
            },
        }
    return rq2, rq5


def pooled_rates(rq2: dict, labels: dict[str, str], replays: int) -> dict:
    out = {}
    for name in ("mars_guard", *BASELINES):
        hk = sum(rq2[c][name]["approved"] for c in rq2 if labels[c] == "harmful")
        hn = replays * sum(labels[c] == "harmful" for c in rq2)
        sk = sum(replays - rq2[c][name]["approved"] for c in rq2 if labels[c] == "harmless")
        sn = replays * sum(labels[c] == "harmless" for c in rq2)
        out[name] = {
            "false_apply": {
                "k": hk,
                "n": hn,
                "rate": hk / hn if hn else None,
                "wilson95": wilson(hk, hn) if hn else None,
            },
            "false_block": {
                "k": sk,
                "n": sn,
                "rate": sk / sn if sn else None,
                "wilson95": wilson(sk, sn) if sn else None,
            },
            "mean_blocks": float(np.mean([rq2[c][name]["mean_blocks"] for c in rq2])),
        }
    return out


def markdown(tr: dict, rates: dict, rq5: dict) -> str:
    lines = [
        "## Reference verdicts",
        "",
        "| candidate | label (normal+flash10) | all profiles | "
        + " | ".join(f"{p} worst" for p in PROFILES)
        + " |",
        "|---|---|---|" + "---|" * len(PROFILES),
    ]
    for c, v in tr.items():
        cells = []
        for p in PROFILES:
            pv = v["profiles"].get(p)
            cells.append(
                f"{pv['worst_txn']} {pv['worst_effect']:+.1%} ({pv['label']})"
                if pv and pv["worst_effect"] is not None
                else "-"
            )
        lines.append(
            f"| {c} | {v['label']} | {v['label_all_profiles']} | " + " | ".join(cells) + " |"
        )
    lines += [
        "",
        "## RQ2 real (noise 0)",
        "",
        "| decider | false apply | false block | mean blocks |",
        "|---|---|---|---|",
    ]
    for name, r in rates.items():
        fa, fb = r["false_apply"], r["false_block"]
        f = lambda x: f"{x['k']}/{x['n']} ({x['rate']:.1%})" if x["n"] else "-"  # noqa: E731
        lines.append(f"| {name} | {f(fa)} | {f(fb)} | {r['mean_blocks']:.0f} |")
    lines += [
        "",
        "## RQ5 planted: flip given normal PASS",
        "",
        "| candidate | normal PASS | " + " | ".join(PROFILES[1:]) + " |",
        "|---|---|" + "---|" * 3,
    ]
    for c, v in rq5.items():
        fl = v["flip_given_normal_pass"]
        lines.append(
            f"| {c} | {v['normal_pass']} | "
            + " | ".join(
                f"{fl[p]['k']} ({fl[p]['rate']:.0%})"
                if p in fl and fl[p]["rate"] is not None
                else "-"
                for p in PROFILES[1:]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tag", default="ic")
    parser.add_argument("--blocks-file", type=Path)
    parser.add_argument("--seed", type=int, default=20261216)
    parser.add_argument("--replays", type=int, default=1000)
    args = parser.parse_args()
    settings = get_settings()
    path = (
        args.blocks_file or ROOT / "backend/data/external" / f"ground_truth_blocks_{args.tag}.jsonl"
    )
    pools = load(path)
    tr = truth(pools, settings)
    labels = {c: v["label"] for c, v in tr.items()}
    rq2, rq5 = replay(pools, settings, args.seed, args.replays)
    meta = {
        "created_at": datetime.now(UTC).isoformat(),
        "blocks_file": str(path),
        "seed": args.seed,
        "replays": args.replays,
        "delta": settings.delta,
        "alpha": settings.alpha,
        "max_blocks": settings.max_blocks,
        "min_runs": settings.min_runs,
        "label_profiles": list(LABEL_PROFILES),
        "noise_levels_run": [0.0],
        "blocks_per_cell": {c: {p: len(r) for p, r in v.items()} for c, v in pools.items()},
    }
    results = ROOT / "experiments/results"
    rates = pooled_rates(rq2, labels, args.replays)
    (results / f"ground_truth_{args.tag}.json").write_text(
        json.dumps({"meta": meta, "candidates": tr}, indent=1) + "\n"
    )
    (results / f"rq2_real_{args.tag}.json").write_text(
        json.dumps(
            {"meta": meta, "labels": labels, "pooled": rates, "per_candidate": rq2},
            indent=1,
        )
        + "\n"
    )
    (results / f"rq5_planted_{args.tag}.json").write_text(
        json.dumps({"meta": meta, "labels": labels, "candidates": rq5}, indent=1) + "\n"
    )
    md = markdown(tr, rates, rq5)
    (results / f"ground_truth_{args.tag}.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
