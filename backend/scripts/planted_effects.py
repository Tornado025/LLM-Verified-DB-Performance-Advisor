"""RQ2 ground truth: plant slowdowns of known size and score the guard's verdicts.

Plant. Clone B of every fresh pair gets a statement-level trigger on `orders`
that spins (busy CPU work, not sleep) for a fixed number of microseconds after
each INSERT. Only place_order inserts into orders, so the harm lands on one
protected transaction, as an index that adds write cost to one table would.
The spin per level and profile is set from the measured baseline mean latency
of place_order (calibration blocks): spin = level x baseline mean. Level 0
installs the same trigger with zero spin, so every level uses one mechanism.

Measurement (once, no early stopping). Each block is the guard's own block
(`app.guard.measure_fresh_block`: new clone pair, identical preparation,
warm-up, randomised balanced arm order, open-loop schedule). Blocks are
interleaved across levels in a seeded order within each round, so slow drift
over the night spreads over all levels alike. Every block is appended to a
JSONL checkpoint as soon as it finishes; a restart skips finished blocks.

Ground truth. For each level, profile and transaction the true effect is the
mean over the level's pool of the per-block log ratio d = log(mean_B/mean_A)
(the guard's own statistic), with a t interval. A level is harmful if any
cell's effect exceeds log(1 + DELTA).

Scoring. The guard's decision code (`app.guard._guard_custom_profile`, the
same function the live guard runs) is replayed on blocks drawn with
replacement from each pool: PASS on a harmful level is a false apply, FAIL on
a harmless one a false fail, BLOCK is the fail-closed cost. Rates carry
Wilson intervals for Monte Carlo error and a percentile interval from
re-drawing the pool itself (outer bootstrap). Chronological replays run the
guard on the pool's blocks in recorded order without overlap: these are the
verdicts a live guard would have reached on exactly these measurements.

Arm order and schedule. Block index i gets the same schedule (seed + i) and
the same arm order at every level and in every run with the same seed, so
comparisons between A-first and B-first blocks (first slot, Grizzle's gap)
compare two fixed sets of schedules and repeating them across levels or runs
adds no independent evidence. --flip-order measures the same schedules in the
opposite order; --compare-with then matches each schedule's two orders, which
removes schedule effects from the carryover and first-slot estimates.

Raw blocks: backend/data/external/planted_blocks.jsonl (git-ignored).
Summary: experiments/results/planted_effects.json.
Stop with Ctrl-C (SIGINT): the open clone pair is dropped and the run resumes
from the checkpoint. Run nothing CPU-heavy alongside the measurement.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
import zlib
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from scipy.stats import t as student_t

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import hostinfo
from app.config import Settings, get_settings
from app.guard import _guard_custom_profile, _make_tests, _metric, measure_fresh_block
from app.models import BlockResult, Candidate
from app.pg import connect
from app.sandbox import _validate, clone_pair
from app.shapes import ORDER_TXNS

_LOG = logging.getLogger("planted_effects")
ROOT = Path(__file__).resolve().parents[2]
TARGET_TXN = "place_order"
LEVELS = (0.0, 0.025, 0.045, 0.055, 0.10)
CALIBRATION_BLOCKS = 8

PLANT_FUNCTION = """
CREATE OR REPLACE FUNCTION dpa_plant_spin() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  deadline timestamptz := clock_timestamp()
    + make_interval(secs => TG_ARGV[0]::double precision / 1000000);
BEGIN
  WHILE clock_timestamp() < deadline LOOP
  END LOOP;
  RETURN NULL;
END $$
"""


def plant_sql(spin_us: float) -> tuple[str, str]:
    """The two statements that install the plant (function, trigger)."""
    if not math.isfinite(spin_us) or spin_us < 0 or spin_us > 1_000_000:
        raise ValueError("spin must be between 0 and 1 s")
    trigger = (
        "CREATE TRIGGER dpa_plant AFTER INSERT ON orders FOR EACH STATEMENT "
        f"EXECUTE FUNCTION dpa_plant_spin('{spin_us:.1f}')"
    )
    return PLANT_FUNCTION, trigger


def spin_for(level: float, baseline_ms: float) -> float:
    """Spin (microseconds) that adds `level` of the baseline mean latency."""
    if level < 0 or baseline_ms <= 0:
        raise ValueError("Invalid level or baseline")
    return level * baseline_ms * 1000.0


@contextmanager
def planted_pair(settings: Settings, spin_us: float, both: bool = False) -> Iterator[Any]:
    """A fresh clone pair with the plant's spin on B.

    With both=False (first run, 2026-12-13) A is untouched, so the trigger's
    own cost (plpgsql call and per-connection compile) is part of the effect:
    it measured +3.6% on place_order under normal at zero spin. With
    both=True A gets the same trigger with zero spin, so the trigger's fixed
    cost drops out of the A-B difference on average. That does not remove
    differential carryover between the two runs of a block (see `truth`).
    """
    candidate = Candidate(
        id="planted-effect",
        job_id="planted-effects",
        shape_id="recent_orders",
        kind="rewrite",  # clone_pair applies nothing for a rewrite
        sql="SELECT 1",
        rationale="RQ2 planted effect",
        sample_idx=0,
    )
    with clone_pair(candidate, settings) as pair:
        targets = [(pair.b, spin_us)] + ([(pair.a, 0.0)] if both else [])
        for dbname, spin in targets:
            _validate(dbname, settings)
            with connect(dbname) as conn:
                for statement in plant_sql(spin):
                    conn.execute(statement)
        yield pair


def _strip(metadata: dict) -> dict:
    """Block metadata without the per-statement work listing (kept small)."""
    out = dict(metadata)
    work = out.get("work")
    if isinstance(work, dict):
        out["work"] = {k: v for k, v in work.items() if k != "statements"}
    return out


def _side(result: BlockResult) -> dict:
    return {
        "seconds": result.seconds,
        "dropped": result.dropped,
        "latencies": {k: [round(x, 4) for x in v] for k, v in result.latencies.items()},
        "errors": dict(result.errors),
        "metadata": _strip(result.metadata),
    }


def block_record(level, profile, index, seed, spin_us, measured) -> dict:
    schedule, result_a, result_b, starts_a, prep = measured
    return {
        "level": level,
        "profile": profile,
        "index": index,
        "seed": seed,
        "spin_us": spin_us,
        "starts_a": starts_a,
        "scheduled": dict(Counter(arrival.txn for arrival in schedule)),
        "a": _side(result_a),
        "b": _side(result_b),
        "prepare_seconds": {k: v.get("seconds") for k, v in (prep or {}).items()},
        "finished_at": datetime.now(UTC).isoformat(),
    }


def rebuild(record: dict) -> tuple[list, BlockResult, BlockResult, bool, None]:
    """A recorded block in the shape `_guard_custom_profile` consumes."""
    schedule = [
        SimpleNamespace(txn=txn) for txn, count in record["scheduled"].items() for _ in range(count)
    ]

    def result(side: dict) -> BlockResult:
        return BlockResult(
            side["seconds"], side["latencies"], side["errors"], side["dropped"], side["metadata"]
        )

    return schedule, result(record["a"]), result(record["b"]), record["starts_a"], None


def load_blocks(path: Path) -> dict[tuple[float, str, int], dict]:
    """Finished blocks keyed by (level, profile, index); a torn last line is skipped."""
    blocks: dict[tuple[float, str, int], dict] = {}
    if not path.exists():
        return blocks
    for line in path.read_text().splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        blocks[(float(record["level"]), record["profile"], int(record["index"]))] = record
    return blocks


def valid(record: dict) -> bool:
    return bool(record["a"]["metadata"].get("valid") and record["b"]["metadata"].get("valid"))


def block_d(record: dict, txn: str, settings: Settings) -> float | None:
    """The guard's per-block statistic d for one transaction, or None if unusable."""
    if not valid(record):
        return None
    a = record["a"]["latencies"].get(txn, [])
    b = record["b"]["latencies"].get(txn, [])
    if len(a) < settings.min_samples_per_block or len(b) < settings.min_samples_per_block:
        return None
    return math.log(_metric(b, settings.guard_stat) / _metric(a, settings.guard_stat))


def block_logs(record: dict, txn: str, settings: Settings) -> tuple[float, float] | None:
    """(log stat A, log stat B) of one usable block, else None."""
    d = block_d(record, txn, settings)
    if d is None:
        return None
    log_a = math.log(_metric(record["a"]["latencies"][txn], settings.guard_stat))
    return log_a, log_a + d


def welch(x: np.ndarray, y: np.ndarray) -> list[float] | None:
    """mean(x) - mean(y) with a 95% Welch t interval: [estimate, low, high]."""
    if x.size < 2 or y.size < 2:
        return None
    vx, vy = x.var(ddof=1) / x.size, y.var(ddof=1) / y.size
    se = math.sqrt(vx + vy)
    if se == 0:
        return [float(x.mean() - y.mean())] * 3
    df = se**4 / (vx**2 / (x.size - 1) + vy**2 / (y.size - 1))
    half = float(student_t.ppf(0.975, df)) * se
    estimate = float(x.mean() - y.mean())
    return [estimate, estimate - half, estimate + half]


def truth(pool: list[dict], settings: Settings) -> dict[str, dict]:
    """Per-transaction effect of one pool, three ways (log scale, 95% intervals).

    - mean_log: the paired estimate, mean of d = log(B/A) per block (the
      guard's own statistic). Arm order is balanced, which removes a plain
      period effect but not differential carryover: if A run first leaves a
      different state for B than B leaves for A (c_A != c_B), this estimate is
      biased by (c_A - c_B)/2.
    - first_slot_log: B from B-first blocks minus A from A-first blocks. Only
      the first run of each block is used, so no within-block carryover can
      enter; unbiased but between blocks, hence about twice as wide.
    - carryover_gap_log: Grizzle's test, mean(log A + log B) in A-first blocks
      minus B-first blocks, which estimates c_A - c_B. Paired equals first slot
      plus half this gap.
    """
    cells: dict[str, dict[str, Any]] = {}
    for txn in ORDER_TXNS:
        rows = [(r["starts_a"], x) for r in pool if (x := block_logs(r, txn, settings))]
        if len(rows) < 2:
            cells[txn] = {"n": len(rows), "mean_log": None}
            continue
        first = np.array([starts for starts, _ in rows], dtype=bool)
        log_a = np.array([x[0] for _, x in rows])
        log_b = np.array([x[1] for _, x in rows])
        d = log_b - log_a
        mean, se = float(d.mean()), float(d.std(ddof=1) / math.sqrt(d.size))
        half = float(student_t.ppf(0.975, d.size - 1)) * se
        first_slot = welch(log_b[~first], log_a[first])
        gap = welch((log_a + log_b)[first], (log_a + log_b)[~first])
        cells[txn] = {
            "n": int(d.size),
            "n_a_first": int(first.sum()),
            "mean_log": mean,
            "sd_log": float(d.std(ddof=1)),
            "ci_log": [mean - half, mean + half],
            "effect": math.expm1(mean),
            "effect_ci": [math.expm1(mean - half), math.expm1(mean + half)],
            "first_slot_log": first_slot,
            "first_slot_effect": [math.expm1(v) for v in first_slot] if first_slot else None,
            "carryover_gap_log": gap,
        }
    return cells


def _t_interval(x: np.ndarray) -> list[float] | None:
    """[mean, low, high], 95% one-sample t interval."""
    if x.size < 2:
        return None
    mean = float(x.mean())
    half = float(student_t.ppf(0.975, x.size - 1)) * float(x.std(ddof=1)) / math.sqrt(x.size)
    return [mean, mean - half, mean + half]


def schedule_matched(
    blocks: dict[tuple[float, str, int], dict],
    other: dict[tuple[float, str, int], dict],
    settings: Settings,
) -> dict[str, dict[str, dict[str, dict]]]:
    """Crossover estimates with each schedule measured in both arm orders.

    `blocks` and `other` come from runs with the same seed, one with
    --flip-order, so a key (level, profile, index) names the same schedule run
    once A-first and once B-first. Differences within a key remove schedule
    effects (log scale, 95% t intervals over schedules):
    - carryover_gap_log: (log A + log B) A-first minus B-first; c_A - c_B.
    - first_slot_log: log B when B ran first minus log A when A ran first.
    - paired_log: mean of the two records' d = log(B/A); the guard's statistic
      with order balanced within each schedule.
    """
    out: dict[str, dict[str, dict[str, dict]]] = {}
    keys = sorted(k for k in blocks if k in other)
    for level, name in sorted({(k[0], k[1]) for k in keys}):
        cells: dict[str, dict] = {}
        for txn in ORDER_TXNS:
            gap, first_slot, paired = [], [], []
            for key in keys:
                if key[:2] != (level, name):
                    continue
                one, two = blocks[key], other[key]
                if one["starts_a"] == two["starts_a"]:
                    continue
                a_first, b_first = (one, two) if one["starts_a"] else (two, one)
                x, y = block_logs(a_first, txn, settings), block_logs(b_first, txn, settings)
                if x is None or y is None:
                    continue
                gap.append((x[0] + x[1]) - (y[0] + y[1]))
                first_slot.append(y[1] - x[0])
                paired.append(((x[1] - x[0]) + (y[1] - y[0])) / 2)
            cells[txn] = {
                "n_schedules": len(gap),
                "carryover_gap_log": _t_interval(np.array(gap)),
                "first_slot_log": _t_interval(np.array(first_slot)),
                "paired_log": _t_interval(np.array(paired)),
            }
        out.setdefault(str(level), {})[name] = cells
    return out


def guard_verdict(
    pools: dict[str, list[dict]], order: dict[str, list[int]], settings: Settings, seed: int
) -> tuple[str, dict[str, int]]:
    """Run the guard's decision code over given block orders, profile by profile
    in order and stopping as run_guard does. Returns (verdict, blocks used per
    profile reached). IndexError if an order runs out of blocks."""
    used: dict[str, int] = {}
    for name in pools:

        def measure(index: int, pool=pools[name], sequence=order[name]):
            return rebuild(pool[sequence[index]])

        tests = _make_tests(settings, tuple(ORDER_TXNS), len(pools))
        data, failure, stop = _guard_custom_profile(
            nullcontext, name, seed, settings, tests, None, 0.0, measure=measure
        )
        used[name] = len(data["blocks"])
        if failure:
            return "FAIL", used
        if stop or any(cell["state"] != "PASS" for cell in data["cells"].values()):
            return "BLOCK", used
    return "PASS", used


def wilson(k: int, n: int, z: float = 1.959964) -> list[float]:
    if n == 0:
        return [0.0, 1.0]
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0.0, centre - half), min(1.0, centre + half)]


def _random_orders(rng, pools: dict[str, list[dict]], length: int) -> dict[str, list[int]]:
    return {name: rng.integers(0, len(pool), size=length).tolist() for name, pool in pools.items()}


def replay_level(
    pools: dict[str, list[dict]],
    settings: Settings,
    seed: int,
    replays: int,
    outer: int,
    inner: int,
) -> dict:
    """Score the guard on one level's pools (see module docstring)."""
    length = settings.max_blocks
    rng = np.random.default_rng([seed, 1])
    counts: Counter[str] = Counter()
    blocks_used = []
    for _ in range(replays):
        verdict, used = guard_verdict(pools, _random_orders(rng, pools, length), settings, seed)
        counts[verdict] += 1
        blocks_used.append(sum(used.values()))
    rates = {
        v: {"k": counts[v], "rate": counts[v] / replays, "wilson95": wilson(counts[v], replays)}
        for v in ("PASS", "FAIL", "BLOCK")
    }

    # Outer bootstrap: re-draw each pool, then replay on the re-drawn pool.
    outer_rates: dict[str, list[float]] = {"PASS": [], "FAIL": [], "BLOCK": []}
    orng = np.random.default_rng([seed, 2])
    for _ in range(outer):
        drawn = {
            name: [pool[i] for i in orng.integers(0, len(pool), size=len(pool))]
            for name, pool in pools.items()
        }
        inner_counts: Counter[str] = Counter()
        for _ in range(inner):
            verdict, _used = guard_verdict(
                drawn, _random_orders(orng, drawn, length), settings, seed
            )
            inner_counts[verdict] += 1
        for v in outer_rates:
            outer_rates[v].append(inner_counts[v] / inner)
    for v, values in outer_rates.items():
        if values:
            rates[v]["pool_bootstrap95"] = [
                float(np.quantile(values, 0.025)),
                float(np.quantile(values, 0.975)),
            ]

    # Chronological, non-overlapping replays: what a live guard would have done
    # on these measurements in the order they were taken. Each profile's next
    # replay starts after the blocks its previous one consumed.
    chrono = []
    start = {name: 0 for name in pools}
    while True:
        order = {name: list(range(start[name], len(pool))) for name, pool in pools.items()}
        try:
            verdict, used = guard_verdict(pools, order, settings, seed)
        except IndexError:
            break  # a pool ran out of blocks before the guard decided
        chrono.append({"verdict": verdict, "start": dict(start), "blocks": used})
        for name, count in used.items():
            start[name] += count
    return {
        "replays": replays,
        "verdicts": rates,
        "mean_blocks_used": float(np.mean(blocks_used)) if blocks_used else None,
        "outer_bootstrap": {"outer": outer, "inner": inner},
        "chronological": chrono,
    }


def classify(level_truth: dict[str, dict], delta: float, key: str = "mean_log") -> dict:
    """Harmful if any cell's effect (by `key`) exceeds delta; also the worst cell.

    key "mean_log" uses the paired estimate, "first_slot_log" the carryover-free one.
    """
    worst = None
    for profile, cells in level_truth.items():
        for txn, cell in cells.items():
            value = cell.get(key)
            if isinstance(value, list):
                value = value[0]
            if value is None:
                continue
            if worst is None or value > worst[2]:
                worst = (profile, txn, value)
    if worst is None:
        return {"harmful": None}
    return {
        "harmful": worst[2] > math.log1p(delta),
        "worst_cell": [worst[0], worst[1]],
        "worst_effect": math.expm1(worst[2]),
    }


def calibrate(blocks: dict, profiles: list[str]) -> dict[str, float]:
    """Baseline mean place_order latency (ms) per profile from level-0 A sides."""
    baseline = {}
    for name in profiles:
        means = [
            float(np.mean(r["a"]["latencies"][TARGET_TXN]))
            for (level, profile, _i), r in blocks.items()
            if level == 0.0 and profile == name and r["a"]["latencies"].get(TARGET_TXN)
        ]
        if not means:
            raise RuntimeError(f"No calibration blocks for {name}")
        baseline[name] = float(np.mean(means))
    return baseline


def measurement_plan(
    profiles: dict[str, int],
    levels: tuple[float, ...],
    seed: int,
    calibration: int = CALIBRATION_BLOCKS,
) -> list[tuple[float, str, int]]:
    """Calibration blocks first (level 0), then rounds with levels in seeded order."""
    plan = [(0.0, name, i) for i in range(calibration) for name in profiles]
    for i in range(max(profiles.values())):
        for name, size in profiles.items():
            if i >= size:
                continue
            rng = np.random.default_rng([seed, zlib.crc32(name.encode()), i])
            for level in [levels[j] for j in rng.permutation(len(levels))]:
                if not (level == 0.0 and i < calibration):
                    plan.append((level, name, i))
    return plan


def measure_all(args, settings: Settings, profiles: dict[str, int]) -> int:
    """One pass over the blocks still to do; returns how many remain."""
    blocks = load_blocks(args.blocks_file)
    plan = measurement_plan(profiles, args.levels, args.seed, args.calibration_blocks)
    state = json.loads(args.state_file.read_text()) if args.state_file.exists() else {}
    todo = [key for key in plan if key not in blocks]
    _LOG.info("%d blocks planned, %d done, %d to go", len(plan), len(plan) - len(todo), len(todo))
    started, done_now = time.perf_counter(), 0
    failures = consecutive = 0
    args.blocks_file.parent.mkdir(parents=True, exist_ok=True)
    for level, name, index in todo:
        if level > 0 and "baseline_ms" not in state:
            blocks = load_blocks(args.blocks_file)
            state["baseline_ms"] = calibrate(blocks, list(profiles))
            state["spin_us"] = {
                name_: {str(lv): spin_for(lv, ms) for lv in args.levels}
                for name_, ms in state["baseline_ms"].items()
            }
            state["calibrated_at"] = datetime.now(UTC).isoformat()
            args.state_file.write_text(json.dumps(state, indent=1))
            _LOG.info("calibrated: baseline %s, spin %s", state["baseline_ms"], state["spin_us"])
        spin = 0.0 if level == 0.0 else state["spin_us"][name][str(level)]
        host = hostinfo.snapshot()
        try:
            measured = measure_fresh_block(
                partial(planted_pair, settings, spin, args.plant_both),
                name,
                args.seed,
                index,
                settings,
                flip_order=args.flip_order,
            )
        except Exception:
            # One broken block (connection hiccup, clone error) must not end an
            # unattended run; the block stays to-do for the next pass.
            failures += 1
            consecutive += 1
            _LOG.exception("block %s %s %d failed (%d in a row)", name, level, index, consecutive)
            if consecutive >= 5:
                raise
            time.sleep(30)
            continue
        consecutive = 0
        record = block_record(level, name, index, args.seed, spin, measured)
        record["host_before"] = host
        with args.blocks_file.open("a") as handle:
            handle.write(json.dumps(record) + "\n")
        done_now += 1
        if done_now % 10 == 0 or done_now == len(todo):
            per_block = (time.perf_counter() - started) / done_now
            _LOG.info(
                "%d/%d blocks this run (%.1f s/block, about %.0f min left); last %s %s %d",
                done_now,
                len(todo),
                per_block,
                per_block * (len(todo) - done_now) / 60,
                name,
                level,
                index,
            )
    remaining = sum(1 for key in plan if key not in load_blocks(args.blocks_file))
    _LOG.info("pass finished: %d failed blocks, %d remaining", failures, remaining)
    return remaining


def compare(args, settings: Settings) -> None:
    """Write the schedule-matched crossover estimates against --compare-with."""
    report = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "blocks_file": str(args.blocks_file),
            "compare_with": str(args.compare_with),
            "flip_order": args.flip_order,
            "guard_washout_s": settings.guard_washout_s,
        },
        "schedule_matched": schedule_matched(
            load_blocks(args.blocks_file), load_blocks(args.compare_with), settings
        ),
    }
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    _LOG.info("schedule-matched comparison written to %s", args.out)


def analyse(args, settings: Settings, profiles: dict[str, int]) -> None:
    blocks = load_blocks(args.blocks_file)
    state = json.loads(args.state_file.read_text()) if args.state_file.exists() else {}
    report: dict = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "levels": list(args.levels),
            "plant_arms": "A (zero spin) and B" if args.plant_both else "B only",
            "flip_order": args.flip_order,
            "pool_sizes_planned": profiles,
            "target_txn": TARGET_TXN,
            "plant": "AFTER INSERT ON orders FOR EACH STATEMENT, busy spin on clone B",
            "calibration": state,
            "delta": settings.delta,
            "alpha": settings.alpha,
            "min_runs": settings.min_runs,
            "max_blocks": settings.max_blocks,
            "seq_spending": settings.seq_spending,
            "guard_stat": settings.guard_stat,
            "base_rate_tps": settings.base_rate_tps,
            "block_seconds": settings.block_seconds,
            "workers": settings.workers,
            "guard_washout_s": settings.guard_washout_s,
            "replays": args.replays,
            "outer_bootstrap": [args.outer, args.inner],
            "blocks_file": str(args.blocks_file),
        },
        "levels": {},
    }
    for level in args.levels:
        pools = {
            name: [blocks[(level, name, i)] for i in range(size) if (level, name, i) in blocks]
            for name, size in profiles.items()
        }
        if any(len(pool) < settings.min_runs for pool in pools.values()):
            report["levels"][str(level)] = {"pending": {k: len(v) for k, v in pools.items()}}
            continue
        level_truth = {name: truth(pool, settings) for name, pool in pools.items()}
        entry: dict[str, Any] = {
            "pool_sizes": {k: len(v) for k, v in pools.items()},
            "invalid_blocks": {
                k: sum(
                    1
                    for r in v
                    if not (r["a"]["metadata"].get("valid") and r["b"]["metadata"].get("valid"))
                )
                for k, v in pools.items()
            },
            "truth": level_truth,
            "classification": classify(level_truth, settings.delta),
            "classification_first_slot": classify(level_truth, settings.delta, "first_slot_log"),
        }
        started = time.perf_counter()
        entry["scoring"] = replay_level(
            pools, settings, args.seed, args.replays, args.outer, args.inner
        )
        entry["scoring"]["seconds"] = time.perf_counter() - started
        report["levels"][str(level)] = entry
        _LOG.info(
            "level %s: harmful=%s worst=%.4f PASS %.3f FAIL %.3f BLOCK %.3f",
            level,
            entry["classification"].get("harmful"),
            entry["classification"].get("worst_effect") or math.nan,
            entry["scoring"]["verdicts"]["PASS"]["rate"],
            entry["scoring"]["verdicts"]["FAIL"]["rate"],
            entry["scoring"]["verdicts"]["BLOCK"]["rate"],
        )
        args.out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    args.out.write_text(json.dumps(report, indent=1, default=str) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=20261213)
    parser.add_argument("--normal-blocks", type=int, default=120)
    parser.add_argument("--flash-blocks", type=int, default=60)
    parser.add_argument(
        "--flash-profile",
        default="flash5",
        choices=("flash5", "flash10", "flash20"),
        help="the burst profile measured alongside normal",
    )
    parser.add_argument("--calibration-blocks", type=int, default=CALIBRATION_BLOCKS)
    parser.add_argument("--replays", type=int, default=2000)
    parser.add_argument("--outer", type=int, default=100)
    parser.add_argument("--inner", type=int, default=50)
    parser.add_argument(
        "--levels", default=",".join(str(x) for x in LEVELS), help="comma-separated, 0 first"
    )
    parser.add_argument(
        "--plant-both",
        action="store_true",
        help="also install the trigger (zero spin) on A, so its fixed cost drops out",
    )
    parser.add_argument(
        "--flip-order",
        action="store_true",
        help="run each block's arms in the opposite of the seeded order (same schedules)",
    )
    parser.add_argument(
        "--compare-with",
        type=Path,
        default=None,
        help="blocks file of the same seed in the other order: write the schedule-matched"
        " crossover estimates instead of scoring",
    )
    parser.add_argument("--tag", default="", help="suffix for this run's files")
    parser.add_argument("--measure-only", action="store_true")
    parser.add_argument("--analyse-only", action="store_true")
    parser.add_argument("--blocks-file", type=Path, default=None)
    parser.add_argument("--state-file", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    args.levels = tuple(float(x) for x in args.levels.split(","))
    # Runs with the plant on both arms keep their own files, so pools never mix.
    suffix = ("_both" if args.plant_both else "") + (f"_{args.tag}" if args.tag else "")
    args.blocks_file = (
        args.blocks_file or ROOT / f"backend/data/external/planted_blocks{suffix}.jsonl"
    )
    args.state_file = args.state_file or ROOT / f"backend/data/external/planted_state{suffix}.json"
    args.out = args.out or ROOT / f"experiments/results/planted_effects{suffix}.json"
    if not args.levels or args.levels[0] != 0.0:
        parser.error("--levels must start with 0 (the calibration level)")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    profiles = {
        name: size
        for name, size in (("normal", args.normal_blocks), (args.flash_profile, args.flash_blocks))
        if size > 0
    }
    settings = replace(get_settings(), guard_clone_mode="fresh", guard_profiles=list(profiles))
    if not args.analyse_only:
        for _ in range(3):  # later passes retry blocks that failed
            if not measure_all(args, settings, profiles):
                break
    if args.compare_with:
        compare(args, settings)
    elif not args.measure_only:
        analyse(args, settings, profiles)


if __name__ == "__main__":
    main()
