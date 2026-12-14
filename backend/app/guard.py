"""Fail-closed non-inferiority guard for protected order transactions.

Decision rule: a candidate is approved only if *every* (profile, transaction)
cell passes its latency non-inferiority test and its cumulative unexpected-error
increase stays within GUARD_ERROR_MARGIN. Because approval needs all cells to
pass, this is an intersection-union test (Berger 1982): the probability of
approving when any one cell is truly harmful is at most that cell's own alpha,
so no correction across cells is needed (family=1). Within a cell, repeated
looks are controlled by group-sequential alpha spending (app.boundaries).
The previous engine divided alpha by looks x cells (35 x 20 = 700), which
blocked harmless changes and inflated validation cost without making approval
any safer.
"""

from __future__ import annotations

import logging
import math
import tempfile
import time
import zlib
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from scipy.stats import norm

from app.cancel import check_cancelled
from app.config import Settings
from app.errors import BadRequest
from app.measure import a_first
from app.models import Candidate, GuardResult
from app.pg import admin_connect
from app.sandbox import clone_pair
from app.shapes import ORDER_TXNS
from app.stats import SequentialTest, lag1_autocorr
from app.workload import (
    build_schedule,
    load_pools,
    load_profiles,
    prepare_clone,
    run_block,
    warm_reports,
)

_LOG = logging.getLogger(__name__)
_CH_TXNS = ("NewOrder", "Payment", "OrderStatus", "Delivery", "StockLevel")


def estimate_guard_seconds(settings: Settings, profiles: list[str] | None = None) -> float:
    """Estimate minimum measured workload time, excluding clone and setup costs."""
    selected = settings.guard_profiles if profiles is None else profiles
    if not selected or len(selected) != len(set(selected)):
        raise BadRequest("Guard needs a nonempty list of unique profiles")
    known = set(load_profiles())
    if not set(selected) <= known:
        raise BadRequest("Unknown guard profile")
    return float(2 * settings.block_seconds * settings.min_runs * len(selected))


def _safe_summary(test: SequentialTest, reason: str | None = None) -> dict[str, Any]:
    """Serialize sequential evidence without emitting NaN or infinity as JSON."""
    summary = test.summary()
    result: dict[str, Any] = {"n": summary.n, "state": summary.state}
    for key in ("mean_rel", "lower", "upper", "sd_log"):
        value = getattr(summary, key)
        result[key] = value if math.isfinite(value) else None
    if reason:
        result["reason"] = reason
    # Dependence diagnostics: the t interval assumes independent blocks.
    rho = lag1_autocorr(test.d) if test.d.size >= 3 else math.nan
    result["lag1_autocorr"] = rho if math.isfinite(rho) else None
    result["se_inflation"] = test.inflation
    result["t_crit"] = (
        test.t_crit if test.t_crit is not None and math.isfinite(test.t_crit) else None
    )
    result["spending"] = test.spending
    return result


def _notify(progress: Callable[[dict], None] | None, event: dict) -> None:
    if progress is not None:
        progress(event)


def _unexpected_errors(block: Any, txn: str) -> int:
    """Exclude expected out-of-stock attempts from unexpected-error rates."""
    errors = int(block.errors.get(txn, 0))
    expected = int(block.metadata.get("oos", {}).get(txn, 0))
    return max(0, errors - expected)


def _metric(values: list[float], statistic: str) -> float:
    if not values:
        raise ValueError("A guard statistic needs at least one latency sample")
    value = float(np.mean(values) if statistic == "mean" else np.quantile(values, 0.95))
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid guard latency statistic")
    return value


def _make_tests(settings: Settings, txn_names: tuple[str, ...], n_profiles: int):
    """One sequential non-inferiority test per transaction for one profile.

    family=1 by the intersection-union principle (see module docstring);
    n_profiles is kept in the signature for callers and logging only.
    """
    del n_profiles
    # One sample arrives per valid block. The first look is at min_runs;
    # blocks before then cannot produce a decision or spend alpha.
    looks = settings.max_blocks - settings.min_runs + 1
    return {
        txn: SequentialTest(
            settings.delta,
            settings.alpha,
            looks,
            1,
            settings.min_runs,
            settings.max_blocks,
            mode="noninferiority",
            spending=settings.seq_spending,
        )
        for txn in txn_names
    }


class _ErrorLedger:
    """Cumulative unexpected-error counts per transaction across paired blocks.

    A single block's error difference is too noisy to label a candidate as
    harmful (the old rule failed on one block above 1 percentage point). The
    ledger pools counts across blocks. FAIL needs a significant increase beyond
    the margin (one-sided Wald test on Agresti-Caffo adjusted proportions,
    Bonferroni across blocks so repeated checks do not inflate false FAILs).
    Approval needs the pooled point increase to be within the margin; anything
    else is BLOCK, never PASS.
    """

    def __init__(self, txns: tuple[str, ...], margin: float, alpha: float, max_blocks: int):
        self.margin = margin
        self.z_fail = float(norm.isf(alpha / max(1, max_blocks)))
        self.counts = {txn: [0, 0, 0, 0] for txn in txns}  # n_a, e_a, n_b, e_b

    def add(self, txn: str, n_a: int, e_a: int, n_b: int, e_b: int) -> None:
        row = self.counts[txn]
        row[0] += max(0, n_a)
        row[1] += max(0, min(e_a, n_a))
        row[2] += max(0, n_b)
        row[3] += max(0, min(e_b, n_b))

    def delta(self, txn: str) -> float:
        n_a, e_a, n_b, e_b = self.counts[txn]
        return (e_b / n_b if n_b else 0.0) - (e_a / n_a if n_a else 0.0)

    def significant_increase(self, txn: str) -> bool:
        n_a, e_a, n_b, e_b = self.counts[txn]
        if not n_a or not n_b or self.delta(txn) <= self.margin:
            return False
        p_a, p_b = (e_a + 1) / (n_a + 2), (e_b + 1) / (n_b + 2)
        se = math.sqrt(p_a * (1 - p_a) / (n_a + 2) + p_b * (1 - p_b) / (n_b + 2))
        return (p_b - p_a - self.margin) / se > self.z_fail

    def within_margin(self, txn: str) -> bool:
        return self.delta(txn) <= self.margin


def _gate_errors(cells: dict[str, dict], ledger: _ErrorLedger) -> None:
    """Attach pooled error evidence; a latency PASS with excess errors becomes BLOCK."""
    for txn, cell in cells.items():
        if txn not in ledger.counts:
            continue
        cell["error_rate_delta"] = ledger.delta(txn)
        if cell.get("state") == "PASS" and not ledger.within_margin(txn):
            cell["state"] = "BLOCK"
            cell["reason"] = "error_rate_unproven"


def _invalid_cells(tests: dict[str, SequentialTest], reason: str) -> dict[str, dict]:
    return {txn: _safe_summary(test, reason) | {"state": "BLOCK"} for txn, test in tests.items()}


def _prepare_pair(pair, profile, seed: int) -> dict[str, dict]:
    return {"a": prepare_clone(pair.a, profile, seed), "b": prepare_clone(pair.b, profile, seed)}


def _washout(seconds: float) -> dict[str, Any]:
    """Flush pending writes cluster-wide (CHECKPOINT), then let the host settle.

    Both arms of a block share one Postgres server and one CPU. Without this,
    the first arm's dirty buffers and WAL are written back while the second arm
    runs, and its CPU boost and heat carry over. Balanced arm order removes a
    plain period effect but not differential carryover (A leaving a different
    state for B than B leaves for A), which biases the paired mean by half the
    difference. Running every arm from a flushed, settled state removes the
    channel instead of relying on balance.
    """
    started = time.perf_counter()
    checkpoint = "done"
    try:
        with admin_connect() as conn:
            conn.execute("/* dpa:sys */ CHECKPOINT")
    except psycopg.Error as exc:
        checkpoint = f"failed: {type(exc).__name__}"
        _LOG.warning("Washout checkpoint failed (%s); settling only", type(exc).__name__)
    flushed = time.perf_counter() - started
    time.sleep(seconds)
    return {"checkpoint": checkpoint, "checkpoint_s": round(flushed, 3), "settle_s": seconds}


def _run_paired_block(
    pair, schedule, starts_a: bool, workers: int, warm: bool, washout_s: float = 0.0
):
    """Run one A/B block in the given arm order (see `measure.a_first`).

    washout_s > 0: before each arm, CHECKPOINT and settle (`_washout`);
    0: the original 1 s pause between arms only.
    """
    order = (pair.a, pair.b) if starts_a else (pair.b, pair.a)
    results = {}
    for position, dbname in enumerate(order):
        washout = None
        if washout_s > 0:
            washout = _washout(washout_s)
        elif position:
            time.sleep(1)
        if warm:
            warm_reports(dbname)
        results[dbname] = run_block(dbname, schedule, workers)
        if washout is not None:
            results[dbname].metadata["washout"] = washout
    return results[pair.a], results[pair.b]


def measure_fresh_block(
    open_pair: Callable[[], AbstractContextManager],
    profile_name: str,
    seed: int,
    index: int,
    settings: Settings,
    flip_order: bool = False,
) -> tuple[list, Any, Any, bool, dict[str, dict]]:
    """Measure one paired block on a newly cloned, prepared and warmed pair.

    Returns (schedule, result_a, result_b, starts_a, prepare). The pair is
    dropped before this returns, so the block's analysis never holds clones.
    flip_order runs the arms in the opposite order to the seeded one, with the
    same schedule; experiments use it to see each schedule in both orders.
    """
    profile = load_profiles()[profile_name]
    with open_pair() as pair:
        prep = _prepare_pair(pair, profile, seed + index)
        pools = load_pools(pair.a, profile)
        schedule = build_schedule(
            profile, settings.block_seconds, seed + index, settings.base_rate_tps, pools
        )
        starts_a = a_first(seed, zlib.crc32(profile_name.encode()), index) != flip_order
        result_a, result_b = _run_paired_block(
            pair, schedule, starts_a, settings.workers, True, settings.guard_washout_s
        )
    return schedule, result_a, result_b, starts_a, prep


BlockSource = Callable[[int], tuple[list, Any, Any, bool, "dict[str, dict] | None"]]


def _guard_custom_profile(
    open_pair: Callable[[], AbstractContextManager],
    profile_name: str,
    seed: int,
    settings: Settings,
    tests: dict[str, SequentialTest],
    progress: Callable[[dict], None] | None,
    total_started: float,
    measure: BlockSource | None = None,
) -> tuple[dict, tuple[str, str] | None, bool]:
    """Run paired open-loop blocks; return profile data, a failure, and stop flag.

    `measure`, when given, supplies block `index` instead of measuring it (the
    planted-effects study replays recorded blocks through this same decision
    code); `open_pair` is then unused.

    With GUARD_CLONE_MODE=fresh (default) every block gets its own newly cloned,
    prepared and warmed pair, as in the A/A reliability study, which is the only
    design shown to give independent blocks (lag-1 autocorrelation -0.03).
    Reusing one pair for all blocks (per_profile) lets state left by earlier
    blocks (bloat, dead tuples, cache, autovacuum) carry into later ones, so
    blocks may be dependent; it is kept for ablation only.
    """
    profiles = load_profiles()
    profile = profiles[profile_name]
    fresh = settings.guard_clone_mode == "fresh"
    blocks: list[dict] = []
    blocked_reason: str | None = None
    failed_cell: tuple[str, str] | None = None
    ledger = _ErrorLedger(
        tuple(tests), settings.guard_error_margin, settings.alpha, settings.max_blocks
    )

    with ExitStack() as profile_scope:
        shared_prep: dict[str, dict] | None = None
        if not fresh and measure is None:
            shared_pair = profile_scope.enter_context(open_pair())
            shared_prep = _prepare_pair(shared_pair, profile, seed)
            shared_pools = load_pools(shared_pair.a, profile)

        for index in range(settings.max_blocks):
            check_cancelled()
            if measure is not None:
                schedule, result_a, result_b, starts_a, block_prep = measure(index)
            elif fresh:
                schedule, result_a, result_b, starts_a, block_prep = measure_fresh_block(
                    open_pair, profile_name, seed, index, settings
                )
            else:
                block_prep = None
                schedule = build_schedule(
                    profile,
                    settings.block_seconds,
                    seed + index,
                    settings.base_rate_tps,
                    shared_pools,
                )
                starts_a = a_first(seed, zlib.crc32(profile_name.encode()), index)
                result_a, result_b = _run_paired_block(
                    shared_pair,
                    schedule,
                    starts_a,
                    settings.workers,
                    warm=False,
                    washout_s=settings.guard_washout_s,
                )

            valid = bool(result_a.metadata.get("valid")) and bool(result_b.metadata.get("valid"))
            block_record: dict[str, Any] = {
                "index": index,
                "seed": seed + index,
                "order": ["a", "b"] if starts_a else ["b", "a"],
                "scheduled": len(schedule),
                "valid": valid,
                "a_metadata": result_a.metadata,
                "b_metadata": result_b.metadata,
                "transactions": {},
            }
            if block_prep is not None:
                block_record["prepare"] = block_prep
            if not valid:
                blocked_reason = "invalid_block"
                blocks.append(block_record)
                _notify(
                    progress,
                    {
                        "profile": profile_name,
                        "block": index + 1,
                        "state": "BLOCK",
                        "reason": blocked_reason,
                        "worst_upper": None,
                    },
                )
                break

            scheduled = Counter(arrival.txn for arrival in schedule)
            for txn, test in tests.items():
                a_values = result_a.latencies.get(txn, [])
                b_values = result_b.latencies.get(txn, [])
                a_errors = _unexpected_errors(result_a, txn)
                b_errors = _unexpected_errors(result_b, txn)
                attempts = scheduled.get(txn, 0)
                error_delta = b_errors / attempts - a_errors / attempts if attempts else 0.0
                tx_record: dict[str, Any] = {
                    "n_a": len(a_values),
                    "n_b": len(b_values),
                    "unexpected_errors_a": a_errors,
                    "unexpected_errors_b": b_errors,
                    "error_rate_delta": error_delta,
                }
                ledger.add(txn, attempts, a_errors, attempts, b_errors)
                tx_record["cumulative_error_rate_delta"] = ledger.delta(txn)
                if ledger.significant_increase(txn):
                    tx_record.update({"state": "FAIL", "reason": "errors_increased"})
                    block_record["transactions"][txn] = tx_record
                    failed_cell = (profile_name, txn)
                    blocked_reason = "errors_increased"
                    break
                if test.state == "CONTINUE" and (
                    len(a_values) >= settings.min_samples_per_block
                    and len(b_values) >= settings.min_samples_per_block
                ):
                    try:
                        stat_a = _metric(a_values, settings.guard_stat)
                        stat_b = _metric(b_values, settings.guard_stat)
                        p95_a = _metric(a_values, "p95")
                        p95_b = _metric(b_values, "p95")
                        d = math.log(stat_b / stat_a)
                        test.add([d])
                        tx_record.update(
                            {
                                "stat_a": stat_a,
                                "stat_b": stat_b,
                                "p95_a": p95_a,
                                "p95_b": p95_b,
                                "p95_ratio": p95_b / p95_a,
                                "d": d,
                            }
                        )
                        if test.state == "FAIL":
                            failed_cell = (profile_name, txn)
                            blocked_reason = "slowdown_exceeds_delta"
                    except (ValueError, OverflowError):
                        blocked_reason = "invalid_statistic"
                        tx_record.update({"state": "BLOCK", "reason": blocked_reason})
                tx_record["state"] = test.state if test.state != "CONTINUE" else "CONTINUE"
                block_record["transactions"][txn] = tx_record
                if failed_cell:
                    break

            blocks.append(block_record)
            if failed_cell or blocked_reason:
                _notify(
                    progress,
                    {
                        "profile": profile_name,
                        "block": index + 1,
                        "state": "FAIL" if failed_cell else "BLOCK",
                        "reason": blocked_reason,
                        "failed_cell": failed_cell,
                        "worst_upper": None,
                        "elapsed_seconds": time.perf_counter() - total_started,
                    },
                )
                break
            finite_uppers = [
                float(summary["upper"])
                for summary in (_safe_summary(test) for test in tests.values())
                if summary["upper"] is not None
            ]
            worst_upper = max(finite_uppers) if finite_uppers else None
            _notify(
                progress,
                {
                    "profile": profile_name,
                    "block": index + 1,
                    "states": {txn: test.state for txn, test in tests.items()},
                    "worst_upper": worst_upper,
                    "elapsed_seconds": time.perf_counter() - total_started,
                },
            )
            if all(test.state == "PASS" for test in tests.values()) and all(
                ledger.within_margin(txn) for txn in tests
            ):
                break

    cells: dict[str, dict] = {}
    for txn, test in tests.items():
        reason = None
        if failed_cell == (profile_name, txn):
            if test.state == "FAIL":
                cells[txn] = _safe_summary(test, "slowdown_exceeds_delta")
            else:
                cells[txn] = {
                    "n": test.d.size,
                    "mean_rel": None,
                    "lower": None,
                    "upper": None,
                    "sd_log": None,
                    "state": "FAIL",
                    "reason": blocked_reason or "errors_increased",
                }
            continue
        if blocked_reason and test.state == "CONTINUE":
            reason = blocked_reason
        elif test.state == "CONTINUE":
            reason = "insufficient_samples" if test.d.size == 0 else "max_blocks_unproven"
        cell = _safe_summary(test, reason)
        if cell["state"] == "CONTINUE":
            cell["state"] = "BLOCK"
        cells[txn] = cell
    _gate_errors(cells, ledger)
    return (
        {
            "cells": cells,
            "blocks": blocks,
            "block_seconds": settings.block_seconds,
            "base_rate_tps": settings.base_rate_tps,
            "guard_stat": settings.guard_stat,
            "workload": "custom",
            "clone_mode": settings.guard_clone_mode,
            "prepare": shared_prep,
            "seconds": sum(
                float(block.get("a_metadata", {}).get("actual_seconds", 0))
                + float(block.get("b_metadata", {}).get("actual_seconds", 0))
                for block in blocks
            ),
        },
        failed_cell,
        bool(blocked_reason),
    )


def _guard_ch_profile(
    pair,
    profile_name: str,
    seed: int,
    settings: Settings,
    tests: dict[str, SequentialTest],
    progress: Callable[[dict], None] | None,
    total_started: float,
) -> tuple[dict, tuple[str, str] | None, bool]:
    """Run paired BenchBase blocks against the separate CH database clones."""
    from app import benchbase

    root = benchbase.ROOT / "benchbase/results"
    root.mkdir(parents=True, exist_ok=True)
    blocks: list[dict] = []
    failed_cell: tuple[str, str] | None = None
    blocked_reason: str | None = None
    ledger = _ErrorLedger(
        tuple(tests), settings.guard_error_margin, settings.alpha, settings.max_blocks
    )
    for index in range(settings.max_blocks):
        check_cancelled()
        block_started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="dpa_guard_ch_", dir=root) as folder:
            out_a, out_b = Path(folder) / "a", Path(folder) / "b"
            starts_a = a_first(seed, zlib.crc32(profile_name.encode()), index)
            if starts_a:
                run_a = benchbase.run_profile(pair.a, profile_name, out_a, settings.block_seconds)
                time.sleep(1)
                run_b = benchbase.run_profile(pair.b, profile_name, out_b, settings.block_seconds)
            else:
                run_b = benchbase.run_profile(pair.b, profile_name, out_b, settings.block_seconds)
                time.sleep(1)
                run_a = benchbase.run_profile(pair.a, profile_name, out_a, settings.block_seconds)
        transactions: dict[str, dict] = {}
        for txn, test in tests.items():
            a = run_a["transactions"].get(txn, {})
            b = run_b["transactions"].get(txn, {})
            a_values, b_values = a.get("latencies_ms", []), b.get("latencies_ms", [])
            a_errors, b_errors = a.get("errors"), b.get("errors")
            if a_errors is None or b_errors is None:
                blocked_reason = "error_counts_unknown"
                transactions[txn] = {"state": "BLOCK", "reason": blocked_reason}
                break
            count_a = max(1, int(a.get("count", len(a_values))))
            count_b = max(1, int(b.get("count", len(b_values))))
            a_rate, b_rate = a_errors / count_a, b_errors / count_b
            ledger.add(txn, count_a, int(a_errors), count_b, int(b_errors))
            tx_record = {
                "n_a": len(a_values),
                "n_b": len(b_values),
                "unexpected_errors_a": a_errors,
                "unexpected_errors_b": b_errors,
                "error_rate_delta": b_rate - a_rate,
                "cumulative_error_rate_delta": ledger.delta(txn),
            }
            if ledger.significant_increase(txn):
                tx_record.update({"state": "FAIL", "reason": "errors_increased"})
                failed_cell = (profile_name, txn)
                transactions[txn] = tx_record
                break
            if test.state == "CONTINUE" and (
                len(a_values) >= settings.min_samples_per_block
                and len(b_values) >= settings.min_samples_per_block
            ):
                stat_a = _metric(a_values, settings.guard_stat)
                stat_b = _metric(b_values, settings.guard_stat)
                p95_a, p95_b = _metric(a_values, "p95"), _metric(b_values, "p95")
                d = math.log(stat_b / stat_a)
                test.add([d])
                tx_record.update(
                    {
                        "stat_a": stat_a,
                        "stat_b": stat_b,
                        "p95_a": p95_a,
                        "p95_b": p95_b,
                        "p95_ratio": p95_b / p95_a,
                        "d": d,
                    }
                )
                if test.state == "FAIL":
                    failed_cell = (profile_name, txn)
                    blocked_reason = "slowdown_exceeds_delta"
            tx_record["state"] = test.state
            transactions[txn] = tx_record
            if failed_cell:
                break
        blocks.append(
            {
                "index": index,
                "order": ["a", "b"] if starts_a else ["b", "a"],
                "transactions": transactions,
                "valid": True,
                "seconds": time.perf_counter() - block_started,
            }
        )
        if failed_cell or blocked_reason:
            _notify(
                progress,
                {
                    "profile": profile_name,
                    "block": index + 1,
                    "state": "FAIL" if failed_cell else "BLOCK",
                    "reason": blocked_reason,
                    "failed_cell": failed_cell,
                    "worst_upper": None,
                    "elapsed_seconds": time.perf_counter() - total_started,
                },
            )
            break
        finite_uppers = [
            float(value["upper"])
            for value in (_safe_summary(test) for test in tests.values())
            if value["upper"] is not None
        ]
        _notify(
            progress,
            {
                "profile": profile_name,
                "block": index + 1,
                "states": {txn: test.state for txn, test in tests.items()},
                "worst_upper": max(finite_uppers) if finite_uppers else None,
                "elapsed_seconds": time.perf_counter() - total_started,
            },
        )
        if all(test.state == "PASS" for test in tests.values()) and all(
            ledger.within_margin(txn) for txn in tests
        ):
            break

    cells: dict[str, dict] = {}
    for txn, test in tests.items():
        if failed_cell == (profile_name, txn):
            if test.state == "FAIL":
                cells[txn] = _safe_summary(test, "slowdown_exceeds_delta")
            else:
                cells[txn] = {
                    "n": test.d.size,
                    "mean_rel": None,
                    "lower": None,
                    "upper": None,
                    "sd_log": None,
                    "state": "FAIL",
                    "reason": blocked_reason or "errors_increased",
                }
        else:
            reason = (blocked_reason if test.state == "CONTINUE" else None) or (
                "insufficient_samples"
                if test.d.size == 0
                else "max_blocks_unproven"
                if test.state == "CONTINUE"
                else None
            )
            cells[txn] = _safe_summary(test, reason)
            if cells[txn]["state"] == "CONTINUE":
                cells[txn]["state"] = "BLOCK"
    _gate_errors(cells, ledger)
    return (
        {
            "cells": cells,
            "blocks": blocks,
            "block_seconds": settings.block_seconds,
            "base_rate_tps": settings.base_rate_tps,
            "guard_stat": settings.guard_stat,
            "workload": "ch",
            "clone_mode": "per_profile",
            "prepare": None,
            "seconds": sum(block.get("seconds", 0) for block in blocks),
        },
        failed_cell,
        bool(blocked_reason),
    )


def run_guard(
    candidate: Candidate,
    profiles: list[str] | None,
    settings: Settings,
    *,
    seed: int,
    progress: Callable[[dict], None] | None = None,
    workload: str = "custom",
) -> GuardResult:
    """Verify candidate write cost against every protected transaction/profile."""
    if candidate.kind not in {"index", "stats"}:
        raise BadRequest("The write-cost guard applies only to index/statistics candidates")
    selected = settings.guard_profiles if profiles is None else profiles
    if (
        not selected
        or len(selected) != len(set(selected))
        or not set(selected) <= set(load_profiles())
        or seed < 0
        or workload not in {"custom", "ch"}
    ):
        raise BadRequest("Invalid guard profiles, seed, or workload")
    if workload == "ch" and any(
        name not in {"normal", "flash5", "flash10", "flash20"} for name in selected
    ):
        raise BadRequest("CH guard supports the four standard profiles")
    if settings.max_clones < 2:
        raise BadRequest("Guard requires at least two sandbox clone slots")

    txns = tuple(ORDER_TXNS) if workload == "custom" else _CH_TXNS
    results: dict[str, dict] = {}
    failed_cell: tuple[str, str] | None = None
    stopped = False
    started = time.perf_counter()
    for profile_name in selected:
        check_cancelled()
        if stopped:
            break
        tests = _make_tests(settings, txns, len(selected))
        if workload == "custom":
            result, failure, should_stop = _guard_custom_profile(
                lambda: clone_pair(candidate, settings),
                profile_name,
                seed,
                settings,
                tests,
                progress,
                started,
            )
        else:
            # BenchBase CH runs keep one pair per profile: its template is large
            # and the fresh-pair design has only been validated on the custom
            # workload. The result records clone_mode so this stays visible.
            with clone_pair(candidate, settings, template="qc_ch_golden") as pair:
                result, failure, should_stop = _guard_ch_profile(
                    pair, profile_name, seed, settings, tests, progress, started
                )
        results[profile_name] = result
        if failure:
            failed_cell, stopped = failure, True
        elif should_stop:
            stopped = True

    passed = (
        not stopped
        and set(results) == set(selected)
        and all(
            cell["state"] == "PASS"
            for profile_data in results.values()
            for cell in profile_data["cells"].values()
        )
    )
    if not passed and failed_cell is None:
        candidate.status = "blocked_unproven"
    block_counts = {name: len(value["blocks"]) for name, value in results.items()}
    return GuardResult(passed, results, time.perf_counter() - started, block_counts, failed_cell)
