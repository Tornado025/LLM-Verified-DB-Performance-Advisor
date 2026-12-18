"""Database-free RQ2 study: decision error rates of guard rules under noise.

What is simulated: one guard cell. Each paired block yields one log ratio
d = log(candidate / baseline) = log(1 + theta) + noise. A decider sees blocks
in order and approves or not. "Harmful" thetas exceed delta; "harmless" ones
are below it. False apply = approving a harmful change; false block = not
approving a harmless one.

Noise models (sigma is the SD of d, comparable across models):
  normal        i.i.d. Gaussian - exactly the t-test's assumption (best case)
  heavy_t3      i.i.d. Student-t, 3 df, rescaled to SD sigma (heavy tails)
  ar1           Gaussian AR(1) with rho = 0.5 (drift / cache carry-over)
  aa_bootstrap  resampled standardized residuals of the *measured* A/A blocks
                in experiments/results/workload_aa.json, rescaled to sigma

The previous version of this module only used the first model, so a test that
assumes Gaussian i.i.d. noise could not fail; it also simulated a different
configuration (family 1, 19 looks) from the one the guard deployed (family 20,
35 looks). Both are fixed here: the deployed old rule is `seq_bonferroni`.

Deciders:
  single_run, median5_band, threshold10, threshold2x
                 simple rules used in practice (not reproductions of tools)
  ttest_fixed    fail-OPEN paired t-test (approve unless harm is significant)
  ni_fixed10/40  fail-closed fixed-n non-inferiority t-test (proper baseline)
  seq_bonferroni old engine as deployed: alpha / (35 looks x 20 cells)
  advisor_guard  new engine: intersection-union (family 1) + O'Brien-Fleming
                 Lan-DeMets spending, t-calibrated, AR(1)-adjusted SE
  advisor_pocock same with Pocock-type spending (ablation)
  advisor_iid    same as advisor_guard without the AR(1) adjustment (ablation)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from scipy.stats import kurtosis, skew, t

from app.stats import SequentialTest, paired_log_ratios

HARMFUL = (0.07, 0.10, 0.15, 0.25)
HARMLESS = (0.0, 0.01, 0.02)
BORDERLINE = (0.04, 0.05, 0.06)
NOISE_MODELS = ("normal", "heavy_t3", "ar1", "aa_bootstrap")
DECIDERS = (
    "single_run",
    "median5_band",
    "threshold10",
    "threshold2x",
    "ttest_fixed",
    "ni_fixed10",
    "ni_fixed40",
    "seq_bonferroni",
    "advisor_guard",
    "advisor_pocock",
    "advisor_iid",
)
AR_RHO = 0.5
AA_PATH = Path(__file__).resolve().parents[2] / "experiments/results/workload_aa.json"


@dataclass(frozen=True)
class GuardDesign:
    """Sequential design of one guard cell (defaults mirror .env.example)."""

    min_n: int = 6
    max_n: int = 40
    batch: int = 1
    old_family: int = 20  # 5 protected transactions x 4 profiles

    @property
    def looks(self) -> int:
        return math.ceil((self.max_n - self.min_n) / self.batch) + 1


def load_aa_residuals(path: Path = AA_PATH) -> tuple[np.ndarray, dict]:
    """Standardized per-cell residuals of measured A/A block log ratios.

    For every (profile, transaction) cell, d_i = log(mean_b / mean_a) per block,
    centered by the cell mean and divided by the cell SD, then pooled. Returns
    the pool and descriptive diagnostics of the raw (unstandardized) residuals.
    """
    data = json.loads(path.read_text())
    pooled: list[np.ndarray] = []
    raw: list[np.ndarray] = []
    lag1: list[float] = []
    cells = 0
    for profile in data["profiles"].values():
        for txn in profile["cells"]:
            d = np.array(
                [
                    math.log(np.mean(b["b"]["latencies"][txn]) / np.mean(b["a"]["latencies"][txn]))
                    for b in profile["blocks"]
                ]
            )
            if len(d) < 3:
                continue
            centered = d - d.mean()
            sd = float(np.std(d, ddof=1))
            if sd <= 0:
                continue
            cells += 1
            raw.append(centered)
            pooled.append(centered / sd)
            lag1.append(float(np.corrcoef(centered[:-1], centered[1:])[0, 1]))
    if not pooled:
        raise ValueError("No usable A/A cells for bootstrap noise")
    pool = np.concatenate(pooled)
    raw_all = np.concatenate(raw)
    diagnostics = {
        "source": str(path.name),
        "cells": cells,
        "residuals": int(pool.size),
        "raw_sd_log": float(np.std(raw_all, ddof=1)),
        "skewness": float(skew(pool)),
        "excess_kurtosis": float(kurtosis(pool)),
        "mean_lag1_autocorr": float(np.mean(lag1)),
        "lag1_autocorr_by_cell": lag1,
    }
    return pool, diagnostics


def noise_draw(
    rng: np.random.Generator,
    sigma: float,
    n: int,
    model: str = "normal",
    pool: np.ndarray | None = None,
) -> np.ndarray:
    """Draw n noise terms with SD sigma under the named model."""
    if not math.isfinite(sigma) or sigma < 0 or n < 1:
        raise ValueError("Invalid noise level or count")
    if model == "normal":
        return rng.normal(0.0, sigma, n)
    if model == "heavy_t3":
        return rng.standard_t(3, n) * sigma / math.sqrt(3.0)
    if model == "ar1":
        eps = rng.normal(0.0, sigma, n)
        out = np.empty(n)
        out[0] = eps[0]
        scale = math.sqrt(1 - AR_RHO**2)
        for i in range(1, n):
            out[i] = AR_RHO * out[i - 1] + scale * eps[i]
        return out
    if model == "aa_bootstrap":
        if pool is None or pool.size == 0:
            raise ValueError("aa_bootstrap needs the measured residual pool")
        return rng.choice(pool, n, replace=True) * sigma
    raise ValueError(f"Unknown noise model: {model}")


def simulate_pairs(
    rng: np.random.Generator,
    theta: float,
    noise: float,
    n: int,
    model: str = "normal",
    pool: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Baseline/candidate latencies (ms) whose log ratio is log(1+theta)+noise."""
    if not math.isfinite(theta) or theta <= -1:
        raise ValueError("Invalid relative change")
    d = math.log1p(theta) + noise_draw(rng, noise, n, model, pool)
    a = 100.0 * np.exp(rng.normal(0.0, 0.2, n))  # block-to-block level drift
    b = a * np.exp(d)
    paired_log_ratios(a, b)
    return a, b


def _prefix(a: Sequence[float], b: Sequence[float], n: int) -> tuple[np.ndarray, np.ndarray]:
    av, bv = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    paired_log_ratios(av, bv)
    if len(av) < n:
        raise ValueError("Insufficient pairs for decider")
    return av[:n], bv[:n]


def decide_single_run(
    a: Sequence[float], b: Sequence[float], delta: float = 0.05
) -> tuple[bool, int]:
    """Approve based on one observed relative change."""
    av, bv = _prefix(a, b, 1)
    return bool(bv[0] / av[0] <= 1 + delta), 1


def _median(a: Sequence[float], b: Sequence[float], threshold: float) -> tuple[bool, int]:
    av, bv = _prefix(a, b, 5)
    return bool(np.median(bv / av) <= 1 + threshold), 5


def decide_median5_band(
    a: Sequence[float], b: Sequence[float], delta: float = 0.05
) -> tuple[bool, int]:
    """Approve unless the five-pair median exceeds the permitted band."""
    return _median(a, b, delta)


def decide_threshold10(a: Sequence[float], b: Sequence[float]) -> tuple[bool, int]:
    """Apply the fixed +10% five-pair median rule."""
    return _median(a, b, 0.10)


def decide_threshold2x(a: Sequence[float], b: Sequence[float]) -> tuple[bool, int]:
    """Apply the fixed two-times five-pair median rule."""
    return _median(a, b, 1.0)


def decide_ttest_fixed(
    a: Sequence[float], b: Sequence[float], delta: float = 0.05, alpha: float = 0.05
) -> tuple[bool, int]:
    """Fail-open paired t-test of b-(1+delta)*a > 0 on ten latency pairs."""
    av, bv = _prefix(a, b, 10)
    differences = bv - (1 + delta) * av
    mean, sd = float(differences.mean()), float(differences.std(ddof=1))
    p = (0.0 if mean > 0 else 1.0) if sd == 0 else float(t.sf(mean / (sd / math.sqrt(10)), 9))
    return not (p < alpha), 10


def decide_ni_fixed(
    a: Sequence[float], b: Sequence[float], n: int, delta: float = 0.05, alpha: float = 0.05
) -> tuple[bool, int]:
    """Fail-closed fixed-n non-inferiority: approve iff the upper bound < delta."""
    av, bv = _prefix(a, b, n)
    d = paired_log_ratios(av, bv)
    se = max(float(d.std(ddof=1)), 1e-6) / math.sqrt(n)
    upper = math.expm1(float(d.mean()) + float(t.isf(alpha, n - 1)) * se)
    return upper < delta, n


def decide_sequential(
    a: Sequence[float],
    b: Sequence[float],
    design: GuardDesign,
    family: int,
    spending: str,
    delta: float = 0.05,
    alpha: float = 0.05,
    autocorr_adjust: bool = True,
) -> tuple[bool, int]:
    """Run a SequentialTest over block prefixes; approve only on PASS."""
    av, bv = _prefix(a, b, design.max_n)
    d = paired_log_ratios(av, bv)
    test = SequentialTest(
        delta,
        alpha,
        design.looks,
        family,
        design.min_n,
        design.max_n,
        spending=spending,
        # The previous engine had neither calibration nor dependence adjustment.
        calibrate=spending != "bonferroni",
        autocorr_adjust=autocorr_adjust,
    )
    test.add(d[: design.min_n])
    used = design.min_n
    while test.state == "CONTINUE" and used < design.max_n:
        step = min(design.batch, design.max_n - used)
        test.add(d[used : used + step])
        used += step
    return test.state == "PASS", used


def decide_advisor_guard(
    a: Sequence[float],
    b: Sequence[float],
    delta: float = 0.05,
    alpha: float = 0.05,
    design: GuardDesign | None = None,
) -> tuple[bool, int]:
    """New guard rule: intersection-union (family 1) with O'Brien-Fleming spending."""
    return decide_sequential(a, b, design or GuardDesign(), 1, "obf", delta, alpha)


def wilson(k: int, n: int) -> list[float]:
    """Return the two-sided Wilson 95% binomial confidence interval."""
    if n <= 0 or k < 0 or k > n:
        raise ValueError("Wilson counts require 0 <= k <= n and n > 0")
    z = 1.959963984540054
    p, denom = k / n, 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    radius = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [
        0.0 if k == 0 else max(0.0, center - radius),
        1.0 if k == n else min(1.0, center + radius),
    ]


def _methods(
    delta: float, alpha: float, design: GuardDesign
) -> dict[str, Callable[[np.ndarray, np.ndarray], tuple[bool, int]]]:
    return {
        "single_run": lambda a, b: decide_single_run(a, b, delta),
        "median5_band": lambda a, b: decide_median5_band(a, b, delta),
        "threshold10": decide_threshold10,
        "threshold2x": decide_threshold2x,
        "ttest_fixed": lambda a, b: decide_ttest_fixed(a, b, delta, alpha),
        "ni_fixed10": lambda a, b: decide_ni_fixed(a, b, 10, delta, alpha),
        "ni_fixed40": lambda a, b: decide_ni_fixed(a, b, min(40, design.max_n), delta, alpha),
        "seq_bonferroni": lambda a, b: decide_sequential(
            a, b, design, design.old_family, "bonferroni", delta, alpha, False
        ),
        "advisor_guard": lambda a, b: decide_sequential(a, b, design, 1, "obf", delta, alpha),
        "advisor_pocock": lambda a, b: decide_sequential(a, b, design, 1, "pocock", delta, alpha),
        "advisor_iid": lambda a, b: decide_sequential(a, b, design, 1, "obf", delta, alpha, False),
    }


def run_cell(
    rng: np.random.Generator,
    noise: float,
    thetas: Sequence[float],
    trials: int,
    delta: float = 0.05,
    alpha: float = 0.05,
    model: str = "normal",
    pool: np.ndarray | None = None,
    design: GuardDesign | None = None,
) -> dict:
    """Collect equally weighted per-theta trials with common pairs for all methods."""
    if trials < 1 or not thetas:
        raise ValueError("At least one theta and trial are required")
    design = design or GuardDesign()
    methods = _methods(delta, alpha, design)
    n_pairs = max(design.max_n, 40)
    observations: dict[str, dict[str, list]] = {name: {} for name in methods}
    for theta in thetas:
        key = str(float(theta))
        for name in methods:
            observations[name][key] = []
        for _ in range(trials):
            a, b = simulate_pairs(rng, theta, noise, n_pairs, model, pool)
            for name, method in methods.items():
                observations[name][key].append(method(a, b))
    return observations


def _by_theta(by_theta: dict) -> dict:
    return {
        theta: {
            "approve_rate": sum(x[0] for x in obs) / len(obs),
            "approve_ci": wilson(sum(x[0] for x in obs), len(obs)),
            "mean_runs": float(np.mean([x[1] for x in obs])),
            "trials": len(obs),
        }
        for theta, obs in by_theta.items()
    }


def _aggregate(cells: dict, harmful: Sequence[float], harmless: Sequence[float]) -> dict:
    results = {}
    for name, by_theta in cells.items():
        bad = [obs for theta in harmful for obs in by_theta[str(float(theta))]]
        good = [obs for theta in harmless for obs in by_theta[str(float(theta))]]
        false_apply = sum(approve for approve, _ in bad)
        false_block = sum(not approve for approve, _ in good)
        runs = [n for _, n in bad + good]
        results[name] = {
            "false_apply": false_apply / len(bad),
            "false_apply_ci": wilson(false_apply, len(bad)),
            "false_block": false_block / len(good),
            "false_block_ci": wilson(false_block, len(good)),
            "harmful_trials": len(bad),
            "harmless_trials": len(good),
            "false_apply_count": false_apply,
            "false_block_count": false_block,
            "mean_runs": float(np.mean(runs)),
            "runs_p90": float(np.quantile(runs, 0.9)),
            "by_theta": _by_theta(by_theta),
        }
    return results


def run_rq2(
    trials: int = 400,
    seed: int = 1234,
    noise_levels: Sequence[float] = (0.0, 0.025, 0.05, 0.10),
    delta: float = 0.05,
    alpha: float = 0.05,
    borderline: bool = False,
    models: Sequence[str] = ("normal",),
    design: GuardDesign | None = None,
    aa_path: Path = AA_PATH,
) -> dict:
    """Run every (noise model, noise level) cell; borderline cells stay separate.

    Top-level "results" holds the headline model (aa_bootstrap when requested,
    otherwise the first model) so existing readers keep working; every model is
    under "models".
    """
    if trials < 1 or seed < 0 or not 0 < delta < 1 or not 0 < alpha < 0.5:
        raise ValueError("Invalid simulation policy")
    if not noise_levels or len(set(noise_levels)) != len(noise_levels):
        raise ValueError("Noise levels must be nonempty and unique")
    if any(not math.isfinite(x) or x < 0 for x in noise_levels):
        raise ValueError("Noise must be finite and nonnegative")
    if not models or any(m not in NOISE_MODELS for m in models) or len(set(models)) != len(models):
        raise ValueError(f"Noise models must be unique values from {NOISE_MODELS}")
    # Keep predefined categories honest when CLI delta changes.
    if any(x <= delta for x in HARMFUL) or any(x >= delta for x in HARMLESS):
        raise ValueError("Delta must keep fixed harmless/harmful sets on their declared sides")
    design = design or GuardDesign()
    pool, diagnostics = (None, None)
    if "aa_bootstrap" in models:
        pool, diagnostics = load_aa_residuals(aa_path)
    headline = "aa_bootstrap" if "aa_bootstrap" in models else models[0]
    result: dict = {
        "meta": {
            "trials": trials,
            "seed": seed,
            "delta": delta,
            "alpha": alpha,
            "noise_levels": list(noise_levels),
            "noise_unit": "SD of the per-block log ratio d",
            "noise_models": list(models),
            "headline_model": headline,
            "harmful": list(HARMFUL),
            "harmless": list(HARMLESS),
            "created_at": datetime.now(UTC).isoformat(),
            "trials_unit": "per theta per noise level per model",
            "guard": asdict(design) | {"looks": design.looks},
            "ar1_rho": AR_RHO,
            "aa_noise_diagnostics": diagnostics,
            "decider_labels": {
                "advisor_guard": "DB Performance Advisor (IUT + OBF spending)",
                "advisor_pocock": "Advisor, Pocock spending (ablation)",
                "advisor_iid": "Advisor without AR(1) adjustment (ablation)",
                "seq_bonferroni": "Previous engine (alpha / looks x 20 cells)",
                "ni_fixed10": "Fixed-n NI t-test, n=10 (fail-closed)",
                "ni_fixed40": "Fixed-n NI t-test, n=40 (fail-closed)",
                "ttest_fixed": "Paired t-test, n=10 (fail-open)",
            },
            "seed_scheme": (
                "SeedSequence(seed).spawn(models).spawn(levels).spawn(2); "
                "headline and borderline streams are independent"
            ),
        },
        "models": {},
    }
    model_seeds = np.random.SeedSequence(seed).spawn(len(models))
    for model, model_seed in zip(models, model_seeds, strict=True):
        block: dict = {"results": {}}
        if borderline:
            block["borderline"] = {}
        level_seeds = model_seed.spawn(len(noise_levels))
        for noise, cell_seed in zip(noise_levels, level_seeds, strict=True):
            main_seed, border_seed = cell_seed.spawn(2)
            cells = run_cell(
                np.random.default_rng(main_seed),
                noise,
                HARMFUL + HARMLESS,
                trials,
                delta,
                alpha,
                model,
                pool,
                design,
            )
            key = str(float(noise))
            block["results"][key] = _aggregate(cells, HARMFUL, HARMLESS)
            if borderline:
                border = run_cell(
                    np.random.default_rng(border_seed),
                    noise,
                    BORDERLINE,
                    trials,
                    delta,
                    alpha,
                    model,
                    pool,
                    design,
                )
                block["borderline"][key] = {
                    name: _by_theta(values) for name, values in border.items()
                }
        result["models"][model] = block
    result["results"] = result["models"][headline]["results"]
    if borderline:
        result["borderline"] = result["models"][headline]["borderline"]
    return result


def main() -> None:
    """Write measured JSON atomically and print a compact chart-ready table."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=400)
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--noise", default="0,0.025,0.05,0.1")
    parser.add_argument("--models", default="normal")
    parser.add_argument("--delta", type=float, default=0.05)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--max-n", type=int, default=40)
    parser.add_argument("--min-n", type=int, default=6)
    parser.add_argument("--batch", type=int, default=1)
    parser.add_argument("--borderline", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("../experiments/results/rq2_sim.json"))
    args = parser.parse_args()
    try:
        result = run_rq2(
            args.trials,
            args.seed,
            [float(x) for x in args.noise.split(",")],
            args.delta,
            args.alpha,
            args.borderline,
            [m.strip() for m in args.models.split(",") if m.strip()],
            GuardDesign(args.min_n, args.max_n, args.batch),
        )
    except (ValueError, FileNotFoundError) as exc:
        parser.error(str(exc))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=args.out.parent, prefix=args.out.name + ".", suffix=".tmp", delete=False
        ) as handle:
            temporary = handle.name
            json.dump(result, handle, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, args.out)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    print("model,noise,decider,false_apply,false_block,mean_runs,runs_p90")
    for model, block in result["models"].items():
        for noise, methods in block["results"].items():
            for name, row in methods.items():
                print(
                    f"{model},{noise},{name},{row['false_apply']:.4f},{row['false_block']:.4f},"
                    f"{row['mean_runs']:.2f},{row['runs_p90']:.1f}"
                )


if __name__ == "__main__":
    main()
