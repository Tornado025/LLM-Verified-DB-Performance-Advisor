"""Simulation contracts, reproducibility, calibration and CLI checks."""

import json
import subprocess
import sys
from time import perf_counter

import numpy as np
import pytest

from app.simulate import (
    DECIDERS,
    NOISE_MODELS,
    GuardDesign,
    decide_advisor_guard,
    decide_ni_fixed,
    decide_sequential,
    decide_ttest_fixed,
    load_aa_residuals,
    noise_draw,
    run_rq2,
    simulate_pairs,
    wilson,
)


@pytest.fixture(scope="module")
def measured():
    started = perf_counter()
    result = run_rq2(120, 1234, (0.0, 0.05, 0.1))
    return result, perf_counter() - started


def test_reproducible():
    a, b = run_rq2(5, 19), run_rq2(5, 19)
    a["meta"].pop("created_at")
    b["meta"].pop("created_at")
    assert a == b
    extended = run_rq2(5, 19, (0.0, 0.025, 0.05, 0.1, 0.2), borderline=True)
    assert "borderline" not in a
    assert set(extended["borderline"]["0.0"]["advisor_guard"]) == {"0.04", "0.05", "0.06"}


def test_shapes(measured):
    result, _ = measured
    assert set(result["results"]) == {"0.0", "0.05", "0.1"}
    assert result["results"] is result["models"]["normal"]["results"]
    for cell in result["results"].values():
        assert set(cell) == set(DECIDERS)
        for row in cell.values():
            for key in ("false_apply", "false_block"):
                assert 0 <= row[key] <= 1
                assert row[key + "_ci"][0] <= row[key] <= row[key + "_ci"][1]
            assert row["harmful_trials"] == 480
            assert row["harmless_trials"] == 360
            assert len(row["by_theta"]) == 7
            assert 1 <= row["mean_runs"] <= 40


def test_advisor_false_apply_bounded():
    result = run_rq2(300, 1234, (0.1,), models=("normal", "heavy_t3"))
    for model in ("normal", "heavy_t3"):
        assert result["models"][model]["results"]["0.1"]["advisor_guard"]["false_apply"] < 0.02


def test_new_guard_blocks_less_than_old_engine(measured):
    # Same safety target, far less conservative: the point of the redesign.
    row = measured[0]["results"]["0.05"]
    assert row["advisor_guard"]["false_block"] < row["seq_bonferroni"]["false_block"]
    assert row["advisor_guard"]["false_apply"] <= 0.02


def test_simple_rules_climb(measured):
    r = measured[0]["results"]
    assert r["0.1"]["single_run"]["false_apply"] > r["0.0"]["single_run"]["false_apply"]


def test_no_noise_sanity(measured):
    for name, row in measured[0]["results"]["0.0"].items():
        # +25% is rejected even by threshold10; only the 2x rule accepts it.
        expected = 1 if name == "threshold2x" else 0
        assert row["by_theta"]["0.25"]["approve_rate"] == expected


def test_false_block_cost_reported(measured):
    r = measured[0]["results"]
    assert r["0.1"]["advisor_guard"]["false_block"] >= r["0.0"]["advisor_guard"]["false_block"]


def test_runtime(measured):
    assert measured[1] < 120
    print(f"simulation_120_trials_seconds={measured[1]:.3f}")


@pytest.mark.parametrize("model", [m for m in NOISE_MODELS if m != "aa_bootstrap"])
def test_noise_models_have_requested_sd(model):
    draws = noise_draw(np.random.default_rng(3), 0.05, 200_000, model)
    assert np.std(draws) == pytest.approx(0.05, rel=0.03)
    if model == "ar1":
        assert np.corrcoef(draws[:-1], draws[1:])[0, 1] == pytest.approx(0.5, abs=0.02)


def test_aa_bootstrap_pool_is_standardized():
    pool, diagnostics = load_aa_residuals()
    assert diagnostics["residuals"] == pool.size >= 30
    assert abs(float(pool.mean())) < 0.05
    draws = noise_draw(np.random.default_rng(4), 0.05, 50_000, "aa_bootstrap", pool)
    assert np.std(draws) == pytest.approx(0.05, rel=0.05)
    with pytest.raises(ValueError):
        noise_draw(np.random.default_rng(4), 0.05, 10, "aa_bootstrap", None)


def test_noise_and_decider_controls():
    a, b = simulate_pairs(np.random.default_rng(7), 0.1, 0, 60)
    assert b / a == pytest.approx(np.full(60, 1.1))
    assert decide_advisor_guard(a, b) == (False, 6)
    assert decide_ttest_fixed(a, b) == (False, 10)
    assert decide_ni_fixed(a, b, 10) == (False, 10)
    # Non-significance is accepted by the deliberately fail-open comparator ...
    assert decide_ttest_fixed(a, a) == (True, 10)
    # ... but a fail-closed comparator needs positive evidence; identical
    # samples carry it (zero variance), so both approve.
    assert decide_ni_fixed(a, a, 10) == (True, 10)
    design = GuardDesign()
    assert decide_sequential(a, a, design, 20, "bonferroni")[0]
    assert wilson(0, 100)[0] == 0
    assert wilson(100, 100)[1] == pytest.approx(1)
    with pytest.raises(ValueError):
        wilson(1, 0)
    with pytest.raises(ValueError):
        run_rq2(1, 1, delta=0.1)
    with pytest.raises(ValueError):
        run_rq2(1, 1, noise_levels=[-1])
    with pytest.raises(ValueError):
        run_rq2(1, 1, models=("nope",))


def test_cli_atomic_output(tmp_path):
    output = tmp_path / "result.json"
    run = subprocess.run(
        [sys.executable, "-m", "app.simulate", "--trials", "2", "--out", str(output)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "model,noise,decider,false_apply" in run.stdout
    result = json.loads(output.read_text())
    assert result["meta"]["trials"] == 2
    assert not list(tmp_path.glob("*.tmp"))
