"""Monte Carlo check of the race's familywise false-improvement rate.

Every candidate in a simulated race has a true effect of 0 (no candidate is
faster). A race errs if any candidate's improvement test reaches PASS. Each
candidate uses the race's own SequentialTest with the race schedule
(MIN_RUNS, MAX_RUNS, RACE_BATCH) and divisor RACE_MAX_CANDIDATES. Errors are
reported with 95% Wilson intervals, for the deployed spending (OBF) and the
Bonferroni-over-looks ablation, with as many candidates as the cap allows and
with fewer. Power for one truly faster candidate is reported alongside.

Writes experiments/results/race_type1.json. No database or LLM is used.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.stats import SequentialTest


def _wilson(k: int, n: int, z: float = 1.959964) -> list[float]:
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0.0, centre - half), min(1.0, centre + half)]


def _run_candidate(rng, settings, spending: str, effect: float, sd: float) -> tuple[str, int]:
    test = SequentialTest(
        settings.delta,
        settings.alpha,
        settings.looks,
        settings.race_max_candidates,
        settings.min_runs,
        settings.max_runs,
        "improvement",
        spending=spending,
    )
    test.add(rng.normal(effect, sd, settings.min_runs).tolist())
    while test.state == "CONTINUE" and len(test.d) < settings.max_runs:
        size = min(settings.race_batch, settings.max_runs - len(test.d))
        test.add(rng.normal(effect, sd, size).tolist())
    return test.state, len(test.d)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=20000)
    parser.add_argument("--power-trials", type=int, default=4000)
    parser.add_argument("--sd", type=float, default=0.05, help="SD of the paired log ratio")
    parser.add_argument("--effect", type=float, default=-0.04, help="true log effect for power")
    parser.add_argument("--seed", type=int, default=20261206)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).parents[2] / "experiments/results/race_type1.json",
    )
    args = parser.parse_args()
    settings = get_settings()
    cap = settings.race_max_candidates
    started = time.perf_counter()
    report: dict = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "trials": args.trials,
            "power_trials": args.power_trials,
            "sd_log": args.sd,
            "alpha": settings.alpha,
            "min_runs": settings.min_runs,
            "max_runs": settings.max_runs,
            "race_batch": settings.race_batch,
            "looks": settings.looks,
            "race_max_candidates": cap,
            "noise": "iid normal paired log ratios",
        },
        "familywise_false_improvement": {},
        "power": {},
    }
    rng = np.random.default_rng(args.seed)
    for spending in ("obf", "bonferroni"):
        for admitted in sorted({cap, max(1, cap // 2)}):
            errors = 0
            for _ in range(args.trials):
                errors += any(
                    _run_candidate(rng, settings, spending, 0.0, args.sd)[0] == "PASS"
                    for _ in range(admitted)
                )
            report["familywise_false_improvement"][f"{spending}_m{admitted}"] = {
                "spending": spending,
                "candidates_admitted": admitted,
                "divisor": cap,
                "errors": errors,
                "rate": errors / args.trials,
                "wilson95": _wilson(errors, args.trials),
                "bound": admitted * settings.alpha / cap,
            }
        hits, runs = 0, 0
        for _ in range(args.power_trials):
            state, n = _run_candidate(rng, settings, spending, args.effect, args.sd)
            hits += state == "PASS"
            runs += n
        report["power"][spending] = {
            "true_log_effect": args.effect,
            "pass_rate": hits / args.power_trials,
            "wilson95": _wilson(hits, args.power_trials),
            "mean_runs": runs / args.power_trials,
        }
    report["meta"]["seconds"] = time.perf_counter() - started
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "meta"}, indent=1))


if __name__ == "__main__":
    main()
