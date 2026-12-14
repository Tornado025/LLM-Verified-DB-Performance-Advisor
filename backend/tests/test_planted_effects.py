"""Planted-effects study (scripts/planted_effects.py): plan, plant, truth and replay."""

import importlib.util
import json
import math
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from app.config import get_settings
from app.shapes import ORDER_TXNS

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "planted_effects.py"
_SPEC = importlib.util.spec_from_file_location("planted_effects", _PATH)
assert _SPEC and _SPEC.loader
pe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pe)


def _settings():
    return replace(
        get_settings(),
        min_runs=6,
        max_blocks=40,
        max_runs=60,
        guard_stat="mean",
        delta=0.05,
        alpha=0.05,
        seq_spending="obf",
        guard_profiles=["normal", "flash5"],
    )


def _record(rng, effect: float, sd: float, level=0.0, profile="normal", index=0) -> dict:
    """A synthetic block: place_order slowed by `effect`, block noise `sd` (log scale)."""
    sides = {"a": {}, "b": {}}
    scheduled = {}
    for txn in ORDER_TXNS:
        n = 40
        scheduled[txn] = n
        base = rng.lognormal(math.log(5.0), 0.3, size=n)
        shift = effect if txn == "place_order" else 0.0
        noise = float(rng.normal(0, sd))
        sides["a"][txn] = base.tolist()
        sides["b"][txn] = (base * (1 + shift) * math.exp(noise)).tolist()

    def side(latencies):
        return {
            "seconds": 8.0,
            "dropped": 0,
            "latencies": latencies,
            "errors": dict.fromkeys(ORDER_TXNS, 0),
            "metadata": {"valid": True, "oos": {}},
        }

    return {
        "level": level,
        "profile": profile,
        "index": index,
        "seed": 1,
        "spin_us": 0.0,
        "starts_a": True,
        "scheduled": scheduled,
        "a": side(sides["a"]),
        "b": side(sides["b"]),
    }


def test_spin_and_plant_sql():
    assert pe.spin_for(0.05, 4.0) == pytest.approx(200.0)
    with pytest.raises(ValueError):
        pe.spin_for(-0.1, 4.0)
    function, trigger = pe.plant_sql(125.0)
    assert "clock_timestamp()" in function and "pg_sleep" not in function
    assert "AFTER INSERT ON orders FOR EACH STATEMENT" in trigger
    assert "'125.0'" in trigger
    with pytest.raises(ValueError):
        pe.plant_sql(float("nan"))


def test_measurement_plan_covers_every_block_once_with_calibration_first():
    profiles = {"normal": 12, "flash5": 6}
    plan = pe.measurement_plan(profiles, pe.LEVELS, seed=7, calibration=3)
    assert len(plan) == len(set(plan)) == len(pe.LEVELS) * (12 + 6)
    assert plan[:6] == [(0.0, name, i) for i in range(3) for name in profiles]
    assert all(level == 0.0 for level, _, _ in plan[:6])
    counts = Counter((level, name) for level, name, _ in plan)
    assert all(counts[(lv, "normal")] == 12 and counts[(lv, "flash5")] == 6 for lv in pe.LEVELS)
    # Seeded: same seed, same plan; the level order differs between rounds.
    assert plan == pe.measurement_plan(profiles, pe.LEVELS, seed=7, calibration=3)
    rounds = {}
    for level, name, i in plan[6:]:
        if name == "normal" and i >= 3:
            rounds.setdefault(i, []).append(level)
    assert len({tuple(levels) for levels in rounds.values()}) > 1


def test_rebuild_matches_the_guard_block_shape():
    rng = np.random.default_rng(1)
    record = _record(rng, 0.0, 0.01)
    schedule, a, b, starts_a, prep = pe.rebuild(record)
    assert Counter(x.txn for x in schedule) == Counter(record["scheduled"])
    assert a.latencies == record["a"]["latencies"] and b.metadata["valid"]
    assert starts_a is True and prep is None


def test_truth_recovers_the_planted_effect():
    rng = np.random.default_rng(2)
    pool = [_record(rng, 0.10, 0.02, index=i) for i in range(60)]
    cells = pe.truth(pool, _settings())
    assert cells["place_order"]["effect"] == pytest.approx(0.10, abs=0.01)
    low, high = cells["place_order"]["effect_ci"]
    assert low < 0.10 < high
    assert abs(cells["order_status"]["effect"]) < 0.01
    verdict = pe.classify({"normal": cells}, 0.05)
    assert verdict["harmful"] is True and verdict["worst_cell"] == ["normal", "place_order"]
    harmless = pe.classify(
        {"normal": pe.truth([_record(rng, 0.0, 0.02) for _ in range(30)], _settings())}, 0.05
    )
    assert harmless["harmful"] is False


def test_replay_uses_the_guard_rule_pass_and_fail():
    rng = np.random.default_rng(3)
    settings = _settings()
    harmless = {
        name: [_record(rng, 0.0, 0.02, profile=name, index=i) for i in range(30)]
        for name in ("normal", "flash5")
    }
    harmful = {
        name: [_record(rng, 0.20, 0.02, profile=name, index=i) for i in range(30)]
        for name in ("normal", "flash5")
    }
    order = {name: list(range(30)) for name in harmless}
    verdict, used = pe.guard_verdict(harmless, order, settings, seed=1)
    assert verdict == "PASS" and set(used) == {"normal", "flash5"}
    assert all(settings.min_runs <= n <= 30 for n in used.values())
    verdict, used = pe.guard_verdict(harmful, order, settings, seed=1)
    assert verdict == "FAIL" and list(used) == ["normal"]  # stops at the first profile

    scored = pe.replay_level(harmless, settings, seed=1, replays=20, outer=2, inner=5)
    rates = scored["verdicts"]
    assert sum(rates[v]["k"] for v in ("PASS", "FAIL", "BLOCK")) == 20
    assert rates["PASS"]["rate"] > 0.8
    assert "pool_bootstrap95" in rates["PASS"]
    assert scored["chronological"] and scored["chronological"][0]["start"] == {
        "normal": 0,
        "flash5": 0,
    }
    # Chronological replays never reuse a consumed block.
    starts = [c["start"]["normal"] for c in scored["chronological"]]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)


def test_load_blocks_skips_a_torn_last_line(tmp_path):
    rng = np.random.default_rng(4)
    path = tmp_path / "blocks.jsonl"
    record = _record(rng, 0.0, 0.01, level=0.025, profile="flash5", index=3)
    path.write_text(json.dumps(record) + "\n" + '{"level": 0.1, "prof')
    blocks = pe.load_blocks(path)
    assert list(blocks) == [(0.025, "flash5", 3)]


def test_wilson_interval():
    low, high = pe.wilson(0, 100)
    assert low == 0.0 and 0.03 < high < 0.04
    low, high = pe.wilson(50, 100)
    assert low < 0.5 < high


def test_truth_separates_differential_carryover():
    """Planted carryover: the paired estimate is off by (c_A - c_B)/2, first slot is not."""
    rng = np.random.default_rng(6)
    effect, c_a, c_b = 0.05, 0.04, 0.0  # A run first slows B by 4%; B first leaves A alone
    pool = []
    for i in range(400):
        record = _record(rng, effect, 0.005, index=i)
        record["starts_a"] = i % 2 == 0
        level = math.exp(float(rng.normal(0, 0.05)))  # between-block variation
        for side in ("a", "b"):
            lat = record[side]["latencies"]["place_order"]
            record[side]["latencies"]["place_order"] = [x * level for x in lat]
        if record["starts_a"]:
            b = record["b"]["latencies"]["place_order"]
            record["b"]["latencies"]["place_order"] = [x * math.exp(c_a) for x in b]
        else:
            a = record["a"]["latencies"]["place_order"]
            record["a"]["latencies"]["place_order"] = [x * math.exp(c_b) for x in a]
        pool.append(record)
    cell = pe.truth(pool, _settings())["place_order"]
    true_log = math.log1p(effect)
    assert cell["mean_log"] == pytest.approx(true_log + (c_a - c_b) / 2, abs=0.006)
    estimate, low, high = cell["first_slot_log"]
    assert low < true_log < high and estimate == pytest.approx(true_log, abs=0.015)
    gap, low, high = cell["carryover_gap_log"]
    assert low < c_a - c_b < high and low > 0
    assert cell["n_a_first"] == 200
    both = pe.classify({"normal": {"place_order": cell}}, 0.05, "first_slot_log")
    assert both["worst_cell"] == ["normal", "place_order"]


def test_schedule_matched_removes_a_schedule_order_confound():
    """Order tied to heavy schedules fools the unmatched gap, not the matched one.

    Every A-first schedule is 5% heavier (both arms), with no carryover at all.
    Unmatched, Grizzle's gap reads that as carryover; measuring each schedule
    again in the flipped order and differencing within schedule recovers 0.
    """
    rng = np.random.default_rng(7)
    effect, heavy = 0.03, 0.05
    weight = {i: (heavy if i % 2 == 0 else 0.0) + float(rng.normal(0, 0.03)) for i in range(120)}

    def run(flip: bool) -> dict:
        blocks = {}
        for i in range(120):
            record = _record(rng, effect, 0.005, index=i)
            record["starts_a"] = (i % 2 == 0) != flip
            for side in ("a", "b"):
                lat = record[side]["latencies"]["place_order"]
                record[side]["latencies"]["place_order"] = [x * math.exp(weight[i]) for x in lat]
            blocks[(0.0, "normal", i)] = record
        return blocks

    seeded, flipped = run(False), run(True)
    unmatched = pe.truth(list(seeded.values()), _settings())["place_order"]
    assert unmatched["carryover_gap_log"][1] > 0  # spurious "carryover"
    cell = pe.schedule_matched(seeded, flipped, _settings())["0.0"]["normal"]["place_order"]
    assert cell["n_schedules"] == 120
    gap, low, high = cell["carryover_gap_log"]
    assert low < 0 < high and abs(gap) < 0.03
    estimate, low, high = cell["first_slot_log"]
    assert low < math.log1p(effect) < high
    assert cell["paired_log"][0] == pytest.approx(math.log1p(effect), abs=0.005)
