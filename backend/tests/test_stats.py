"""Deterministic statistical calibration, edge cases and sequential safeguards."""

import json
import math
from time import perf_counter

import numpy as np
import pytest
from scipy.stats import t

from app.models import Bounds, Summary
from app.stats import (
    SequentialTest,
    alpha_per_test,
    best_leader,
    bounds,
    confidently_worse,
    improvement_verdict,
    paired_log_ratios,
    summarize,
    verdict,
)


def draws(theta, n, seed=1234, noise=0.05):
    return np.random.default_rng(seed).normal(np.log1p(theta), noise, n)


def test_log_ratio_basic():
    assert paired_log_ratios([1, 2], [2, 4]) == pytest.approx([math.log(2)] * 2)
    assert np.isfinite(paired_log_ratios([1e-300], [1e300])).all()


@pytest.mark.parametrize(
    "a,b",
    [([0], [1]), ([-1], [1]), ([1], []), ([1], [math.nan]), ([math.inf], [1]), ([[1]], [[1]])],
)
def test_invalid_inputs(a, b):
    with pytest.raises(ValueError):
        paired_log_ratios(a, b)


def test_pass_when_clearly_fast():
    assert verdict(draws(-0.5, 30))[0] == "PASS"


def test_fail_when_clearly_slow():
    assert verdict(draws(0.30, 12))[0] == "FAIL"


def test_continue_before_min_n():
    assert verdict(draws(-0.5, 4))[0] == "CONTINUE"
    assert verdict([]) == ("CONTINUE", Bounds(-math.inf, math.inf))
    assert verdict([0])[0] == "CONTINUE"


def test_block_when_undetermined_at_max():
    # A symmetric constructed sample has exactly the boundary mean, avoiding
    # accidentally selecting a random draw that correctly excludes the boundary.
    deviations = np.random.default_rng(12).normal(0, 0.1, 30)
    d = np.log1p(0.05) + np.concatenate([deviations, -deviations])
    assert verdict(d)[0] == "BLOCK"


def test_zero_variance():
    state, interval = verdict(np.zeros(6))
    assert state == "PASS" and interval.lower < 0 < interval.upper
    assert verdict(np.full(60, math.log1p(0.05)))[0] == "BLOCK"


def test_alpha_split():
    assert alpha_per_test(0.05, 10, 20) == 0.05 / 200


def test_bounds_match_student_t():
    d = draws(0, 20)
    a = 0.05 / 19
    margin = t.ppf(1 - a, len(d) - 1) * np.std(d, ddof=1) / np.sqrt(len(d))
    b = bounds(d, a)
    assert b.lower == pytest.approx(np.expm1(d.mean() - margin), abs=1e-9)
    assert b.upper == pytest.approx(np.expm1(d.mean() + margin), abs=1e-9)


def run_trials(theta, trials, seed, family=1):
    rng = np.random.default_rng(seed)
    counts = dict.fromkeys(["PASS", "FAIL", "BLOCK"], 0)
    for _ in range(trials):
        values = rng.normal(np.log1p(theta), 0.05, 60)
        test = SequentialTest(0.05, 0.05, 19, family, 6, 60)
        test.add(values[:6])
        for i in range(6, 60, 3):
            if test.state != "CONTINUE":
                break
            test.add(values[i : i + 3])
        counts[test.state] += 1
    return counts


def test_typeI_at_boundary():
    counts = run_trials(0.05, 2000, 5001)
    print("boundary_trials=" + json.dumps({"seed": 5001, "trials": 2000, **counts}))
    assert counts["PASS"] / 2000 <= 0.05


def test_power_reasonable():
    counts = run_trials(0, 400, 5002)
    print("power_trials=" + json.dumps({"seed": 5002, "trials": 400, **counts}))
    assert counts["PASS"] / 400 > 0.9


@pytest.mark.parametrize("theta,expected", [(-0.5, "PASS"), (0.3, "FAIL")])
def test_sequential_monotone_states(theta, expected):
    test = SequentialTest(0.05, 0.05, 19, 1, 6, 60)
    assert test.add(draws(theta, 12)) == expected
    original = test.d
    assert test.add(draws(-theta, 48)) == expected
    assert test.d == pytest.approx(original)
    copy = test.d
    copy[:] = 1
    assert test.d == pytest.approx(original)
    assert test.summary().state == expected


def test_improvement_verdict():
    assert improvement_verdict(draws(-0.3, 30), 0.05, 19, 1, 6, 60)[0] == "PASS"
    assert improvement_verdict(draws(-0.1, 30), 0.05, 19, 1, 6, 60, min_gain=0.3)[0] == "FAIL"
    test = SequentialTest(0.05, 0.05, 19, 1, 6, 60, mode="improvement")
    assert test.add(draws(-0.3, 30)) == "PASS"


def test_confidently_worse():
    assert confidently_worse(Bounds(0.1, 0.2), Bounds(-0.2, 0))
    assert not confidently_worse(Bounds(0, 0.2), Bounds(-0.2, 0))
    assert not confidently_worse(Bounds(-math.inf, math.inf), Bounds(-0.2, 0))


def test_best_leader_and_summary():
    summaries = {
        "a": Summary(10, -0.3, -0.4, -0.2, 0.1, "PASS"),
        "b": Summary(10, -0.4, -0.5, -0.3, 0.1, "PASS"),
        "c": Summary(10, -0.8, -0.9, -0.7, 0.1, "CONTINUE"),
    }
    assert best_leader(summaries) == "b"
    assert best_leader({"c": summaries["c"]}) is None
    result = summarize(np.full(6, math.log(0.5)), 0.05, 0.05, 19, 1, 6, 60)
    assert result.mean_rel == pytest.approx(-0.5) and result.sd_log == 0


def test_sequential_budgets_and_block_latch():
    test = SequentialTest(0.05, 0.05, 1, 1, 6, 60)
    d = np.log1p(0.05) + np.array([-0.1, 0.1] * 3)
    assert test.add(d) == "BLOCK"
    assert test.add([-1] * 54) == "BLOCK"
    assert test.add([]) == "BLOCK"
    test = SequentialTest(0.05, 0.05, 19, 1, 6, 60)
    with pytest.raises(ValueError):
        test.add([0] * 61)
    assert len(test.d) == 0
    with pytest.raises(ValueError):
        test.add([math.nan])
    assert test.state == "CONTINUE"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"alpha": 0},
        {"alpha": float("nan")},
        {"looks": 0},
        {"family": -1},
        {"looks": 1.5},
        {"min_n": 2},
        {"max_n": 5},
        {"delta": float("inf")},
        {"delta": -1},
    ],
)
def test_policy_validation(kwargs):
    with pytest.raises(ValueError):
        verdict([0] * 6, **kwargs)


def test_nonfinite_or_excess_samples_never_pass():
    for d in ([math.nan] * 6, [math.inf] * 6, [[0] * 6], [0] * 61):
        with pytest.raises(ValueError):
            verdict(d)
    # Extreme, finite values cannot cause an overflowing confidence calculation to pass.
    assert verdict([1e308, -1e308] * 30)[0] == "BLOCK"
    with pytest.raises(ValueError):
        improvement_verdict([0] * 6, 0.05, 19, 1, 6, 60, min_gain=1)


def test_verdict_microbenchmark():
    d = draws(0, 60)
    verdict(d)  # warm quantile cache
    started = perf_counter()
    for _ in range(1000):
        verdict(d)
    milliseconds = (perf_counter() - started) * 1000 / 1000
    print(f"cached_verdict_mean_ms={milliseconds:.6f}")
    assert milliseconds < 5


# --- group-sequential boundaries (app.boundaries) ---------------------------

from app.boundaries import crossing_probability, spend, t_critical, z_bounds  # noqa: E402


def test_obf_matches_published_lan_demets_table():
    # Lan-DeMets O'Brien-Fleming-type, K=5 equally spaced, one-sided 0.025
    # (Jennison & Turnbull 2000, Table 7.6; gsDesign/ldbounds give the same).
    expected = [4.8769, 3.3569, 2.6803, 2.2898, 2.0310]
    assert z_bounds((1, 2, 3, 4, 5), 5, 0.025, "obf") == pytest.approx(expected, abs=2e-4)


def test_pocock_matches_published_lan_demets_table():
    expected = [2.4380, 2.4268, 2.4101, 2.3966, 2.3859]
    assert z_bounds((1, 2, 3, 4, 5), 5, 0.025, "pocock") == pytest.approx(expected, abs=2e-4)


@pytest.mark.parametrize("spending", ["obf", "pocock", "linear", "hsd:-4"])
def test_exact_alpha_spent_on_guard_schedule(spending):
    looks = tuple(range(6, 41))
    c = z_bounds(looks, 40, 0.05, spending)
    assert sum(crossing_probability(looks, c)) == pytest.approx(0.05, abs=1e-5)
    assert spend(spending, 0.05, 1.0) == pytest.approx(0.05)


def test_spending_is_much_less_conservative_than_bonferroni():
    looks = tuple(range(6, 41))
    old = t_critical(looks, 40, 0.05 / 20, "bonferroni", bonferroni_looks=35)
    new = t_critical(looks, 40, 0.05, "obf")
    assert new < old / 2


def _sequential_pass_rate(theta, spending, trials, seed, noise=None):
    rng = np.random.default_rng(seed)
    passes = 0
    for _ in range(trials):
        eps = rng.normal(0, 0.05, 40) if noise is None else noise(rng)
        values = np.log1p(theta) + eps
        test = SequentialTest(0.05, 0.05, 35, 1, 6, 40, spending=spending)
        test.add(values[:6])
        i = 6
        while test.state == "CONTINUE" and i < 40:
            test.add(values[i : i + 1])
            i += 1
        passes += test.state == "PASS"
    return passes / trials


@pytest.mark.parametrize("spending", ["obf", "pocock"])
def test_type_i_error_at_delta_with_student_t_conversion(spending):
    # 4000 trials: binomial SE about 0.0034, so 0.05 + 3 SE allows MC error only.
    rate = _sequential_pass_rate(0.05, spending, 4000, 7101)
    print(f"type_i_{spending}=" + json.dumps({"seed": 7101, "trials": 4000, "rate": rate}))
    assert rate <= 0.05 + 3 * math.sqrt(0.05 * 0.95 / 4000)


def test_type_i_error_under_heavy_tails():
    def heavy(rng):
        return rng.standard_t(3, 40) * 0.05 / math.sqrt(3)

    rate = _sequential_pass_rate(0.05, "obf", 3000, 7102, heavy)
    print("type_i_heavy_t3=" + json.dumps({"seed": 7102, "trials": 3000, "rate": rate}))
    assert rate <= 0.05 + 3 * math.sqrt(0.05 * 0.95 / 3000)


def test_sequential_records_look_sizes_and_repeated_bounds():
    test = SequentialTest(0.05, 0.05, 35, 1, 6, 40)
    test.add(draws(0.0, 6))
    test.add(draws(0.0, 1, seed=9))
    assert test.look_sizes == [6, 7]
    summary = test.summary()
    expected = stats_interval_reference(test.d, test.t_crit * test.inflation)
    assert (summary.lower, summary.upper) == pytest.approx(expected)


def stats_interval_reference(d, t_crit):
    se = np.std(d, ddof=1) / np.sqrt(len(d))
    return np.expm1(d.mean() - t_crit * se), np.expm1(d.mean() + t_crit * se)


def test_unknown_spending_rejected():
    with pytest.raises(ValueError):
        SequentialTest(0.05, 0.05, 10, 1, 6, 60, spending="magic")
    with pytest.raises(ValueError):
        SequentialTest(0.05, 0.05, 10, 1, 6, 60, spending="hsd:abc")


@pytest.mark.parametrize("spending", ["obf", "pocock"])
def test_calibrated_type_i_error_large_sample(spending):
    """100k independent null trials on the guard schedule: error <= alpha + 2 SE."""
    from scipy.stats import norm as _norm

    from app.boundaries import calibrated_alpha, regular_schedule, z_bounds

    looks = regular_schedule(6, 40, 1)
    level = calibrated_alpha(6, 40, 1, 0.05, spending)
    assert level < 0.05  # the uncalibrated t conversion is anti-conservative here
    c = np.asarray(z_bounds(looks, 40, level, spending))
    crit = t.isf(_norm.sf(c), np.asarray(looks) - 1)
    rng = np.random.default_rng(424242)
    rejected = 0
    trials = 100_000
    for _ in range(4):
        x = rng.standard_normal((trials // 4, 40))
        sizes = np.asarray(looks)
        s1, s2 = np.cumsum(x, 1)[:, sizes - 1], np.cumsum(x * x, 1)[:, sizes - 1]
        mean = s1 / sizes
        stat = mean / np.sqrt((s2 - sizes * mean**2) / (sizes - 1) / sizes)
        rejected += int((stat > crit).any(1).sum())
    rate = rejected / trials
    print(f"calibrated_type_i_{spending}=" + json.dumps({"seed": 424242, "rate": rate}))
    assert rate <= 0.05 + 2 * math.sqrt(0.05 * 0.95 / trials)


def test_ar1_inflation_only_widens_and_detects_dependence():
    from app.stats import ar1_inflation, lag1_autocorr

    rng = np.random.default_rng(31)
    assert ar1_inflation(rng.normal(0, 1, 4)) == 1.0  # below min_n
    trend = np.linspace(0, 1, 30)  # strongly dependent sequence
    assert lag1_autocorr(trend) > 0.8
    assert ar1_inflation(trend) > 2
    alternating = np.array([1.0, -1.0] * 15)
    assert lag1_autocorr(alternating) < 0
    assert ar1_inflation(alternating) == 1.0  # negative rho never narrows
    test = SequentialTest(0.05, 0.05, 35, 1, 6, 40, autocorr_adjust=False)
    test.add(trend[:10] * 0.01)
    assert test.inflation == 1.0
