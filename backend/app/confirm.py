"""Confirmation measurement of the selected candidate on fresh clones.

The race selects the candidate that looked best, then reports its speedup from
the same measurements. Selecting on noisy data biases that estimate upward
(the winner's curse). The confirmation run measures the selected candidate once
more, on newly cloned databases, with a fixed number of counterbalanced pairs
and no sequential stopping. Its estimate is independent of the selection, so it
is the speedup the evidence card and the paper quote (`confirmed_speedup`).
The race estimate stays in `speedup` as the selection estimate.

The confirmation never changes the decision: write safety is the guard's job.
If the fresh measurement does not show a speedup, the card says so and the
human approver sees it.
"""

from __future__ import annotations

import logging
import math
from contextlib import ExitStack
from time import perf_counter

import numpy as np
from scipy import stats as sstats

from app.cancel import check_cancelled
from app.config import Settings
from app.measure import ORDER_DESIGN, QueryTimeout, a_first, run_once
from app.models import Candidate
from app.pg import connect
from app.sandbox import clone_pair, single_clone

_LOG = logging.getLogger(__name__)
CI_LEVEL = 0.95
_ORDER_STREAM = 0xC0F1  # separates confirmation rounds from race rounds of the same job
WARMUPS = 2


def _interval(d: np.ndarray) -> tuple[float, float, float]:
    """Mean and two-sided t interval of paired log ratios, as relative changes."""
    mean = float(d.mean())
    if d.size < 2:
        return math.expm1(mean), -math.inf, math.inf
    half = float(sstats.t.ppf(0.5 + CI_LEVEL / 2, d.size - 1)) * float(d.std(ddof=1))
    half /= math.sqrt(d.size)
    return math.expm1(mean), math.expm1(mean - half), math.expm1(mean + half)


def confirm(
    candidate: Candidate,
    rendered_sql: str,
    settings: Settings,
    *,
    budget_s: float,
    seed: int = 0,
) -> dict:
    """Measure baseline vs candidate on fresh clones; return the confirmation record."""
    pairs = settings.confirm_pairs
    record: dict = {
        "pairs_planned": pairs,
        "metric": settings.metric,
        "ci_level": CI_LEVEL,
        "fresh_clones": True,
        "design": "fixed-n paired rounds, no sequential stopping",
        "order_design": ORDER_DESIGN,
        "order_seed": seed,
    }
    if not math.isfinite(budget_s) or budget_s <= 0:
        return record | {"state": "skipped_budget", "n": 0}
    started = perf_counter()
    a_vals: list[float] = []
    b_vals: list[float] = []
    with ExitStack() as stack:
        if candidate.kind == "rewrite":
            clone = stack.enter_context(single_clone(settings))
            conn_a = stack.enter_context(connect(clone))
            conn_b = stack.enter_context(connect(clone))
            sql_b = candidate.sql
        else:
            pair = stack.enter_context(clone_pair(candidate, settings))
            conn_a = stack.enter_context(connect(pair.a))
            conn_b = stack.enter_context(connect(pair.b))
            sql_b = rendered_sql
        try:
            for _ in range(WARMUPS):
                run_once(conn_a, rendered_sql, settings.metric)
                run_once(conn_b, sql_b, settings.metric)
            for i in range(pairs):
                check_cancelled()
                if perf_counter() - started >= budget_s:
                    break
                order = ("a", "b") if a_first(seed, _ORDER_STREAM, i) else ("b", "a")
                got = {}
                for side in order:
                    got[side] = (
                        run_once(conn_a, rendered_sql, settings.metric)
                        if side == "a"
                        else run_once(conn_b, sql_b, settings.metric)
                    )
                a_vals.append(got["a"])
                b_vals.append(got["b"])
        except QueryTimeout as exc:
            record["timeout_side"] = getattr(exc, "side", None)
            return record | {
                "state": "timeout",
                "n": len(a_vals),
                "a_vals": a_vals,
                "b_vals": b_vals,
                "seconds": perf_counter() - started,
            }
    n = len(a_vals)
    record.update({"n": n, "a_vals": a_vals, "b_vals": b_vals})
    record["seconds"] = perf_counter() - started
    if n < 3:
        return record | {"state": "skipped_budget" if n < pairs else "insufficient"}
    d = np.log(np.array(b_vals)) - np.log(np.array(a_vals))
    mean_rel, lower, upper = _interval(d)
    record.update(
        {
            "mean_rel": mean_rel,
            "lower": lower,
            "upper": upper,
            "speedup": 1 / (1 + mean_rel),
            # Faster with the stated confidence: the whole interval is below 0.
            "state": "confirmed" if upper < 0 else "not_confirmed",
            "complete": n == pairs,
        }
    )
    _LOG.info(
        "Confirmation of %s: %.1f%% [%.1f%%, %.1f%%] over %d fresh pairs",
        candidate.id,
        100 * mean_rel,
        100 * lower,
        100 * upper,
        n,
    )
    return record
