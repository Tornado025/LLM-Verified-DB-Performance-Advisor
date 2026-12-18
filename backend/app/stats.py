"""Paired log-ratio tests for the geometric mean candidate/baseline ratio.

Assumptions: paired log ratios are approximately independent and normally
distributed across runs. exp(mean(d))-1 describes a geometric mean ratio, not
an arithmetic mean latency ratio; these are close under comparable multiplicative
noise. Simulation checks (app.simulate, tests/test_stats.py) are empirical
validation under stated noise models, including heavy-tailed, autocorrelated and
bootstrapped real A/A noise; they are not a proof for arbitrary workloads.

Error control across looks (SequentialTest): by default alpha is spent with a
Lan-DeMets spending function and exact group-sequential boundaries
(app.boundaries), which account for the correlation between successive looks.
spending="bonferroni" restores the original alpha/(looks*family) allocation for
ablation. Error control across simultaneous tests is the caller's choice of
`family`: use family=1 when a decision requires *every* test to pass
(intersection-union test, Berger 1982), and family=m when any one of m tests
passing can trigger an action (e.g. selecting a race winner).

The stateless verdict()/summarize() functions keep the Bonferroni allocation;
callers of that API must honor the declared maximum number of looks.
SequentialTest enforces that budget, rejects samples beyond max_n, and latches
terminal decisions. A look is spent by each nonempty add at or above min_n.
"""

import math
from collections.abc import Iterable, Sequence

import numpy as np
from scipy.stats import t

from app.boundaries import calibrated_alpha, t_critical, validate_spending
from app.models import Bounds, Summary

_T_CACHE: dict[tuple[float, int], float] = {}
_SD_FLOOR = 1e-6


def _values(d: Sequence[float] | np.ndarray) -> np.ndarray:
    value = np.asarray(d, dtype=float)
    if value.ndim != 1 or not np.all(np.isfinite(value)):
        raise ValueError("Measurements must be a finite one-dimensional sequence")
    return value


def paired_log_ratios(
    a: Sequence[float] | np.ndarray, b: Sequence[float] | np.ndarray
) -> np.ndarray:
    """Validate positive paired measurements and return log(b)-log(a)."""
    av, bv = _values(a), _values(b)
    if av.shape != bv.shape or np.any(av <= 0) or np.any(bv <= 0):
        raise ValueError("Pairs must have equal length and strictly positive values")
    # Subtraction avoids overflow/underflow of b/a for valid positive inputs.
    return np.log(bv) - np.log(av)


def alpha_per_test(alpha: float, looks: int, family: int) -> float:
    """Allocate one-sided error across all declared looks and tests."""
    if not math.isfinite(alpha) or not 0 < alpha < 0.5:
        raise ValueError("Alpha must be finite and between 0 and 0.5")
    if any(isinstance(x, bool) or not isinstance(x, int) or x < 1 for x in (looks, family)):
        raise ValueError("Looks and family must be positive integers")
    a = alpha / (looks * family)
    if a <= 0:
        raise ValueError("Per-test alpha underflows")
    return a


def bounds(d: np.ndarray, a: float) -> Bounds:
    """Compute one-sided Student-t bounds, flooring zero sample deviation."""
    values = _values(d)
    if not math.isfinite(a) or not 0 < a < 0.5:
        raise ValueError("Per-test alpha must be between 0 and 0.5")
    if len(values) < 2:
        return Bounds(-math.inf, math.inf)
    key = (round(1 - a, 12), len(values) - 1)
    if key not in _T_CACHE:
        # Use the upper edge of the rounded probability bucket. Reusing a cache
        # entry can widen, never narrow, the intended interval (fail closed).
        probability = min(1.0, key[0] + 0.5e-12)
        _T_CACHE[key] = float(t.ppf(probability, key[1]))
    with np.errstate(over="ignore", invalid="ignore"):
        mean = float(np.mean(values))
        sd = float(np.std(values, ddof=1))
        if not math.isfinite(mean) or not math.isfinite(sd):
            return Bounds(-math.inf, math.inf)
        se = max(sd, _SD_FLOOR) / math.sqrt(len(values))
        margin = _T_CACHE[key] * se
        return Bounds(float(np.expm1(mean - margin)), float(np.expm1(mean + margin)))


def interval_at(d: np.ndarray, t_crit: float) -> Bounds:
    """Relative-change bounds mean(d) -/+ t_crit * se, expressed as expm1 values."""
    values = _values(d)
    if len(values) < 2 or not math.isfinite(t_crit):
        return Bounds(-math.inf, math.inf)
    with np.errstate(over="ignore", invalid="ignore"):
        mean = float(np.mean(values))
        sd = float(np.std(values, ddof=1))
        if not math.isfinite(mean) or not math.isfinite(sd):
            return Bounds(-math.inf, math.inf)
        margin = t_crit * max(sd, _SD_FLOOR) / math.sqrt(len(values))
        return Bounds(float(np.expm1(mean - margin)), float(np.expm1(mean + margin)))


def lag1_autocorr(d: Sequence[float] | np.ndarray) -> float:
    """Sample lag-1 autocorrelation of the pair sequence (nan when n < 3)."""
    values = _values(d)
    if len(values) < 3:
        return math.nan
    centered = values - values.mean()
    denominator = float(np.dot(centered, centered))
    if denominator <= 0:
        return 0.0
    return float(np.dot(centered[:-1], centered[1:]) / denominator)


def ar1_inflation(d: Sequence[float] | np.ndarray, min_n: int = 6) -> float:
    """Standard-error multiplier for positive lag-1 dependence; never below 1.

    Under AR(1) dependence with coefficient rho, the variance of the mean is
    about (1 + rho) / (1 - rho) times the i.i.d. value, so a t interval that
    assumes independence is too narrow. rho is estimated from the data with
    the first-order small-sample bias correction rho_hat + (1 + 3 rho_hat) / n
    (Marriott & Pope 1954) and clipped to [0, 0.9]; negative estimates are
    ignored, so the adjustment can only widen intervals (fail closed).
    This is defense in depth and only a partial remedy (simulated type-I error
    under rho = 0.5 falls from about 21% to about 9%); independence must come
    from the experimental design (fresh clone pairs, counterbalanced order).
    """
    values = _values(d)
    if len(values) < max(3, min_n):
        return 1.0
    rho = lag1_autocorr(values)
    if not math.isfinite(rho):
        return 1.0
    rho = min(max(rho + (1 + 3 * rho) / len(values), 0.0), 0.9)
    return math.sqrt((1 + rho) / (1 - rho))


def _state(interval: Bounds, threshold: float, n: int, min_n: int, max_n: int) -> str:
    if n < min_n:
        return "CONTINUE"
    if interval.upper < threshold:
        return "PASS"
    if interval.lower > threshold:
        return "FAIL"
    return "BLOCK" if n >= max_n else "CONTINUE"


def _policy(delta: float, alpha: float, looks: int, family: int, min_n: int, max_n: int) -> float:
    if not math.isfinite(delta) or delta <= -1:
        raise ValueError("Relative threshold must be finite and greater than -1")
    if (
        isinstance(min_n, bool)
        or isinstance(max_n, bool)
        or not isinstance(min_n, int)
        or not isinstance(max_n, int)
        or min_n < 3
        or max_n < min_n
    ):
        raise ValueError("Run limits require max_n >= min_n >= 3")
    return alpha_per_test(alpha, looks, family)


def verdict(
    d: Sequence[float] | np.ndarray,
    delta: float = 0.05,
    alpha: float = 0.05,
    looks: int = 10,
    family: int = 1,
    min_n: int = 6,
    max_n: int = 60,
) -> tuple[str, Bounds | None]:
    """Pass only when the upper relative-change bound is strictly below delta."""
    a = _policy(delta, alpha, looks, family, min_n, max_n)
    values = _values(d)
    if len(values) > max_n:
        raise ValueError("Measurement count exceeds the declared run budget")
    interval = bounds(values, a)
    if len(values) < min_n:
        return "CONTINUE", interval
    if interval.upper < delta:
        return "PASS", interval
    if interval.lower > delta:
        return "FAIL", interval
    return ("BLOCK" if len(values) >= max_n else "CONTINUE"), interval


def summarize(
    d: Sequence[float] | np.ndarray,
    delta: float,
    alpha: float,
    looks: int,
    family: int,
    min_n: int,
    max_n: int,
) -> Summary:
    """Summarize paired geometric change and its allocated confidence bounds."""
    values = _values(d)
    state, interval = verdict(values, delta, alpha, looks, family, min_n, max_n)
    assert interval is not None
    with np.errstate(over="ignore", invalid="ignore"):
        mean_rel = float(np.expm1(np.mean(values))) if len(values) else math.nan
        sd = float(np.std(values, ddof=1)) if len(values) >= 2 else math.nan
    return Summary(len(values), mean_rel, interval.lower, interval.upper, sd, state)


def improvement_verdict(
    d: Sequence[float] | np.ndarray,
    alpha: float,
    looks: int,
    family: int,
    min_n: int,
    max_n: int,
    min_gain: float = 0.0,
) -> tuple[str, Bounds | None]:
    """Test whether report time decreases by more than min_gain (fraction)."""
    if not math.isfinite(min_gain) or not 0 <= min_gain < 1:
        raise ValueError("Minimum gain must be between 0 and 1")
    return verdict(d, -min_gain, alpha, looks, family, min_n, max_n)


class SequentialTest:
    """Accumulate validated pairs with a bounded look budget and terminal latch.

    Each look's critical value comes from `spending` (see app.boundaries):
    "obf" (default), "pocock", "linear", "hsd:<gamma>", or "bonferroni" for the
    original equal split alpha/(looks*family). Lan-DeMets boundaries depend only
    on the sample sizes of the looks actually taken, so irregular batch sizes and
    early stops remain valid. Alpha not spent because the test stopped early is
    simply unused (conservative).
    """

    def __init__(
        self,
        delta: float,
        alpha: float,
        looks: int,
        family: int,
        min_n: int,
        max_n: int,
        mode: str = "noninferiority",
        *,
        spending: str = "obf",
        calibrate: bool = True,
        autocorr_adjust: bool = True,
    ) -> None:
        _policy(delta, alpha, looks, family, min_n, max_n)
        if mode not in {"noninferiority", "improvement"}:
            raise ValueError("Unknown sequential test mode")
        self.delta, self.alpha, self.looks, self.family = delta, alpha, looks, family
        self.min_n, self.max_n, self.mode = min_n, max_n, mode
        self.spending = validate_spending(spending)
        self.calibrate = calibrate
        self.autocorr_adjust = autocorr_adjust
        self._inflation = 1.0
        self._data: list[float] = []
        self._state = "CONTINUE"
        self._looks_used = 0
        self._look_sizes: list[int] = []
        self._interval: Bounds | None = None
        self._t_crit: float | None = None

    @property
    def batch(self) -> int:
        """Planned look spacing implied by the look budget (1 look: whole range)."""
        if self.looks <= 1:
            return max(1, self.max_n - self.min_n)
        return max(1, math.ceil((self.max_n - self.min_n) / (self.looks - 1)))

    @property
    def level(self) -> float:
        """Per-test spending level: alpha / family, calibrated for the t statistic."""
        base = self.alpha / self.family
        if self.spending == "bonferroni" or not self.calibrate:
            return base
        return calibrated_alpha(self.min_n, self.max_n, self.batch, base, self.spending)

    @property
    def threshold(self) -> float:
        """Relative-change threshold the upper bound must beat to PASS."""
        return self.delta if self.mode == "noninferiority" else 0.0

    def add(self, d_values: Iterable[float]) -> str:
        """Spend a look on a nonempty eligible batch; ignore data after stopping."""
        if self._state != "CONTINUE":
            return self._state
        new = _values(list(d_values))
        if len(self._data) + len(new) > self.max_n:
            raise ValueError("Batch exceeds run budget")
        if not len(new):
            return self._state
        spends_look = len(self._data) + len(new) >= self.min_n
        if spends_look:
            if self._looks_used >= self.looks:
                self._state = "BLOCK"
                return self._state
            self._looks_used += 1
        self._data.extend(new.tolist())
        n = len(self._data)
        if not spends_look:
            return self._state
        self._look_sizes.append(n)
        self._t_crit = t_critical(
            tuple(self._look_sizes),
            self.max_n,
            self.level,
            self.spending,
            bonferroni_looks=self.looks,
        )
        self._inflation = ar1_inflation(self.d) if self.autocorr_adjust else 1.0
        self._interval = interval_at(self.d, self._t_crit * self._inflation)
        self._state = _state(self._interval, self.threshold, n, self.min_n, self.max_n)
        if self._state == "CONTINUE" and self._looks_used >= self.looks:
            self._state = "BLOCK"
        return self._state

    @property
    def d(self) -> np.ndarray:
        """Return a copy so callers cannot mutate accumulated evidence."""
        return np.array(self._data, dtype=float)

    @property
    def state(self) -> str:
        """Return the latched decision without spending another look."""
        return self._state

    @property
    def t_crit(self) -> float | None:
        """Critical value used at the most recent look (None before min_n)."""
        return self._t_crit

    @property
    def inflation(self) -> float:
        """Autocorrelation standard-error multiplier applied at the latest look."""
        return self._inflation

    @property
    def look_sizes(self) -> list[int]:
        """Cumulative sample sizes at which looks were spent."""
        return list(self._look_sizes)

    def summary(self) -> Summary:
        """Describe the same evidence and latched decision, without peeking again.

        Bounds are the repeated confidence bounds of the latest look (the ones the
        decision used). Before min_n they fall back to the Bonferroni display
        bounds of the stateless API; no decision is made from those.
        """
        result = summarize(
            self.d, self.threshold, self.alpha, self.looks, self.family, self.min_n, self.max_n
        )
        if self._interval is not None:
            result.lower, result.upper = self._interval.lower, self._interval.upper
        result.state = self._state
        return result


def confidently_worse(bounds_c: Bounds, bounds_leader: Bounds) -> bool:
    """Drop only when candidate best case is slower than leader worst case."""
    return bounds_c.lower > bounds_leader.upper


def best_leader(summaries: dict[str, Summary]) -> str | None:
    """Choose the lowest finite upper bound among improvement PASS results."""
    eligible = {
        key: value
        for key, value in summaries.items()
        if value.state == "PASS" and math.isfinite(value.upper) and value.upper < 0
    }
    return min(eligible, key=lambda key: eligible[key].upper) if eligible else None
