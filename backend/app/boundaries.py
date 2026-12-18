"""Lan-DeMets group-sequential boundaries for one-sided sequential tests.

Why this exists: the original engine split alpha equally across every planned
look (Bonferroni). Successive looks share most of their data, so their test
statistics are strongly correlated and the union bound wastes most of the error
budget. Group-sequential designs spend alpha with a spending function f(t),
where t = n_k / n_max is the information fraction, and choose each critical
value so that the *exact* probability of first crossing at look k is
f(t_k) - f(t_{k-1}) under the null hypothesis (Lan & DeMets 1983; Jennison &
Turnbull 2000, ch. 7 and 19). Looks need not be pre-scheduled: the boundary for
a look depends only on the sample sizes of the looks already taken.

Computation: the recursive numerical integration of Armitage, McPherson and
Rowe (1969). Under H0 the standardized running sum S_n has independent N(0, 1)
increments; Z_k = S_{n_k} / sqrt(n_k). The sub-density of S on the continuation
region is propagated look to look on a grid and each boundary is solved by root
finding. Upper (efficacy) boundaries are computed with futility ignored
("non-binding" futility), which keeps the type-I guarantee if a caller also
stops for futility.

Unknown variance: callers use Student-t statistics. The z boundary at look k is
converted to its nominal one-sided level p_k = 1 - Phi(c_k) and then to the
Student-t quantile with n_k - 1 degrees of freedom (the "significance level
approach", Jennison & Turnbull 2000, sec. 11.4). That approximation is slightly
anti-conservative with dense looks and small samples (measured on the guard
schedule, 6..40 blocks: 5.2% for OBF and 5.3% for Pocock at nominal 5%). Because
the null distribution of the t-statistic sequence does not depend on the mean or
the variance, calibrated_alpha() removes the excess once per look schedule. A
seeded Monte Carlo run (common random numbers, so the error rate is monotone in
the input level) finds the largest alpha' whose simulated type-I error is at
most alpha. tests/test_stats.py re-checks the result on independent draws.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.optimize import brentq
from scipy.stats import norm
from scipy.stats import t as student_t

SPENDING_NAMES = ("obf", "pocock", "linear", "bonferroni")
_GRID = 1201  # grid points per look; error well below 1e-5 on published tables
_SPAN = 8.0  # grid half-width in standard deviations of S_n
_NEGLIGIBLE = 1e-13


def validate_spending(name: str) -> str:
    """Return a valid spending name: obf, pocock, linear, bonferroni or hsd:<gamma>."""
    if name in SPENDING_NAMES:
        return name
    if name.startswith("hsd:"):
        try:
            gamma = float(name[4:])
        except ValueError as exc:
            raise ValueError("hsd spending needs a numeric gamma, e.g. hsd:-4") from exc
        if not math.isfinite(gamma) or not -40 <= gamma <= 40:
            raise ValueError("hsd gamma must be finite and in [-40, 40]")
        return name
    raise ValueError(f"Unknown alpha-spending function: {name}")


def spend(name: str, alpha: float, frac: float) -> float:
    """Cumulative one-sided alpha spent by information fraction frac in [0, 1].

    obf: O'Brien-Fleming-type, 2 - 2 Phi(z_{1-alpha/2} / sqrt(t)); spends little
         early, keeps nearly the full alpha for the final look.
    pocock: Pocock-type, alpha ln(1 + (e - 1) t); spends more evenly.
    linear: alpha t (Hwang-Shih-DeCani with gamma = 0).
    hsd:<g>: Hwang-Shih-DeCani family, alpha (1 - e^{-g t}) / (1 - e^{-g}).
    """
    name = validate_spending(name)
    if name == "bonferroni":
        raise ValueError("Bonferroni allocation is not a spending function")
    if not 0 < alpha < 0.5:
        raise ValueError("Alpha must be in (0, 0.5)")
    frac = min(max(float(frac), 0.0), 1.0)
    if frac == 0.0:
        return 0.0
    if name == "obf":
        value = 2.0 * norm.sf(norm.isf(alpha / 2.0) / math.sqrt(frac))
    elif name == "pocock":
        value = alpha * math.log1p((math.e - 1.0) * frac)
    elif name == "linear":
        value = alpha * frac
    else:
        gamma = float(name[4:])
        value = (
            alpha * frac
            if abs(gamma) < 1e-9
            else alpha * (-math.expm1(-gamma * frac)) / (-math.expm1(-gamma))
        )
    return min(alpha, max(0.0, value))


def _trapezoid(x: np.ndarray) -> np.ndarray:
    weights = np.empty_like(x)
    h = np.diff(x)
    weights[0], weights[-1] = h[0] / 2, h[-1] / 2
    weights[1:-1] = (h[:-1] + h[1:]) / 2
    return weights


@lru_cache(maxsize=8192)
def z_bounds(looks: tuple[int, ...], n_max: int, alpha: float, spending: str) -> tuple[float, ...]:
    """Upper z critical values for looks at the given cumulative sample sizes.

    Returns math.inf for a look that is allotted (numerically) no alpha. The
    result is cached on the full look history, so a sequential test that adds
    one look at a time recomputes only one new step per look.
    """
    if not looks or any(n < 1 for n in looks) or list(looks) != sorted(set(looks)):
        raise ValueError("Looks must be strictly increasing positive sample sizes")
    if looks[-1] > n_max:
        raise ValueError("A look exceeds the maximum sample size")
    previous = z_bounds(looks[:-1], n_max, alpha, spending) if len(looks) > 1 else ()
    k = len(looks)
    target = spend(spending, alpha, looks[-1] / n_max) - spend(
        spending, alpha, looks[-2] / n_max if k > 1 else 0.0
    )
    if k == 1:
        return (math.inf if target < _NEGLIGIBLE else float(norm.isf(target)),)
    x, g = _continuation_density(looks[:-1], previous)
    if target < _NEGLIGIBLE or g.size == 0:
        return (*previous, math.inf)
    sd = math.sqrt(looks[-1] - looks[-2])
    mass = _trapezoid(x) * g if x.size > 1 else np.zeros(0)

    def crossing(b: float) -> float:
        return float(np.dot(mass, norm.sf((b - x) / sd)))

    root_n = math.sqrt(looks[-1])
    hi = _SPAN * root_n + 10 * sd
    if crossing(hi) >= target:
        return (*previous, hi / root_n)
    lo = -_SPAN * root_n
    if crossing(lo) <= target:
        # All remaining continuation mass is less than the alpha allotted.
        return (*previous, lo / root_n)
    b = brentq(lambda value: crossing(value) - target, lo, hi, xtol=1e-10, rtol=1e-12)
    return (*previous, b / root_n)


@lru_cache(maxsize=8192)
def _continuation_density(
    looks: tuple[int, ...], c: tuple[float, ...]
) -> tuple[np.ndarray, np.ndarray]:
    """Grid and H0 sub-density of S_{n_k} restricted to never having crossed.

    Built incrementally from the cached density of the previous look, so a
    test that adds looks one at a time costs one grid convolution per look.
    """
    root_n = math.sqrt(looks[-1])
    top = min(c[-1] * root_n, _SPAN * root_n)
    bottom = -_SPAN * root_n
    if top <= bottom:
        return np.zeros(0), np.zeros(0)
    y = np.linspace(bottom, top, _GRID)
    y.setflags(write=False)
    if len(looks) == 1:
        g = norm.pdf(y / root_n) / root_n
    else:
        x, previous = _continuation_density(looks[:-1], c[:-1])
        if previous.size == 0:
            return np.zeros(0), np.zeros(0)
        sd = math.sqrt(looks[-1] - looks[-2])
        kernel = norm.pdf((y[:, None] - x[None, :]) / sd) / sd
        g = kernel @ (_trapezoid(x) * previous)
    g.setflags(write=False)
    return y, g


def crossing_probability(
    looks: tuple[int, ...], c: tuple[float, ...], drift_per_sample: float = 0.0
) -> list[float]:
    """Exact first-crossing probability at each look for a given drift.

    drift_per_sample is the standardized mean of one increment (theta / sigma).
    Used by tests to check the recursion against published tables and by the
    simulation to report exact rather than Monte Carlo operating characteristics.
    """
    out: list[float] = []
    mu = drift_per_sample
    root = math.sqrt(looks[0])
    out.append(float(norm.sf(c[0] - mu * root)) if math.isfinite(c[0]) else 0.0)
    top = min(c[0] * root, mu * looks[0] + _SPAN * root)
    x = np.linspace(mu * looks[0] - _SPAN * root, top, _GRID)
    g = norm.pdf((x - mu * looks[0]) / root) / root
    for k in range(1, len(looks)):
        delta_n = looks[k] - looks[k - 1]
        sd = math.sqrt(delta_n)
        root = math.sqrt(looks[k])
        weights = _trapezoid(x) * g
        b = c[k] * root
        out.append(
            float(np.dot(weights, norm.sf((b - x - mu * delta_n) / sd)))
            if math.isfinite(b)
            else 0.0
        )
        top = min(b, mu * looks[k] + _SPAN * root)
        y = np.linspace(mu * looks[k] - _SPAN * root, top, _GRID)
        kernel = norm.pdf((y[:, None] - x[None, :] - mu * delta_n) / sd) / sd
        g = kernel @ weights
        x = y
    return out


_CAL_TRIALS = 100_000
_CAL_SEED = 20261206
_CAL_CHUNK = 25_000


def regular_schedule(min_n: int, max_n: int, batch: int) -> tuple[int, ...]:
    """Look sizes min_n, min_n + batch, ..., capped at max_n (always included)."""
    if not 2 <= min_n <= max_n or batch < 1:
        raise ValueError("Schedule needs 2 <= min_n <= max_n and batch >= 1")
    sizes = list(range(min_n, max_n, batch))
    sizes.append(max_n)
    return tuple(sorted(set(sizes)))


def _null_t_statistics(looks: tuple[int, ...]) -> np.ndarray:
    """Seeded null draws of the standardized t statistic at every look (trials x K)."""
    rng = np.random.default_rng(_CAL_SEED)
    sizes = np.asarray(looks)
    out = np.empty((_CAL_TRIALS, len(looks)), dtype=np.float64)
    for start in range(0, _CAL_TRIALS, _CAL_CHUNK):
        rows = min(_CAL_CHUNK, _CAL_TRIALS - start)
        x = rng.standard_normal((rows, looks[-1]))
        s1, s2 = np.cumsum(x, axis=1), np.cumsum(x * x, axis=1)
        mean = s1[:, sizes - 1] / sizes
        var = (s2[:, sizes - 1] - sizes * mean * mean) / (sizes - 1)
        out[start : start + rows] = mean / np.sqrt(np.maximum(var, 1e-300) / sizes)
    return out


def _t_bounds(looks: tuple[int, ...], n_max: int, level: float, spending: str) -> np.ndarray:
    c = np.asarray(z_bounds(looks, n_max, level, spending))
    p = norm.sf(c)
    return np.array(
        [
            _t_quantile(round(float(pk), 15), n - 1) if pk > 0 else math.inf
            for pk, n in zip(p, looks, strict=True)
        ]
    )


CALIBRATION_CACHE = Path(
    os.getenv(
        "BOUNDARY_CACHE_PATH",
        str(Path(__file__).resolve().parents[1] / "data/boundary_calibration.json"),
    )
)
_CACHE_VERSION = f"v1:{_CAL_TRIALS}:{_CAL_SEED}:{_GRID}:{_SPAN}"
_CACHE_LOCK = threading.Lock()


def _cache_key(min_n: int, max_n: int, batch: int, alpha: float, spending: str) -> str:
    return f"{_CACHE_VERSION}|{min_n}|{max_n}|{batch}|{alpha!r}|{spending}"


def _read_cache() -> dict:
    try:
        data = json.loads(CALIBRATION_CACHE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(key: str, value: float) -> None:
    """Best-effort atomic update; a failed write only costs recomputation."""
    try:
        with _CACHE_LOCK:
            data = _read_cache()
            data[key] = value
            CALIBRATION_CACHE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", dir=CALIBRATION_CACHE.parent, suffix=".tmp", delete=False
            ) as handle:
                json.dump(dict(sorted(data.items())), handle, indent=1)
            os.replace(handle.name, CALIBRATION_CACHE)
    except OSError:
        pass


@lru_cache(maxsize=256)
def calibrated_alpha(min_n: int, max_n: int, batch: int, alpha: float, spending: str) -> float:
    """Largest level alpha' <= alpha whose simulated t-test type-I error is <= alpha.

    The calibration assumes looks follow the regular schedule; a test that
    stops early only skips later looks, which can only lower its error.
    Results are deterministic (fixed seed) and cached on disk by design.
    """
    if validate_spending(spending) == "bonferroni":
        return alpha
    looks = regular_schedule(min_n, max_n, batch)
    if len(looks) == 1:
        return alpha  # a single t-test at its own quantile is exact
    key = _cache_key(min_n, max_n, batch, alpha, spending)
    cached = _read_cache().get(key)
    if isinstance(cached, float) and 0 < cached <= alpha:
        return cached
    value = _search_alpha(looks, max_n, alpha, spending)
    _write_cache(key, value)
    return value


def _search_alpha(looks: tuple[int, ...], max_n: int, alpha: float, spending: str) -> float:
    stats = _null_t_statistics(looks)

    def error(level: float) -> float:
        return float(np.mean((stats > _t_bounds(looks, max_n, level, spending)).any(axis=1)))

    if error(alpha) <= alpha:
        return alpha
    lo, hi = alpha / 4, alpha
    if error(lo) > alpha:
        return lo
    for _ in range(14):
        mid = (lo + hi) / 2
        if error(mid) <= alpha:
            lo = mid
        else:
            hi = mid
    return lo


def t_critical(
    looks: tuple[int, ...], n_max: int, alpha: float, spending: str, bonferroni_looks: int = 1
) -> float:
    """One-sided Student-t critical value for the latest look in `looks`.

    With spending="bonferroni", every look uses alpha / bonferroni_looks (the
    original, conservative engine, retained for ablation). Otherwise the
    Lan-DeMets z boundary is converted through its nominal level to t with
    n_k - 1 degrees of freedom.
    """
    n = looks[-1]
    if n < 2:
        return math.inf
    if validate_spending(spending) == "bonferroni":
        level = alpha / bonferroni_looks
    else:
        c = z_bounds(tuple(looks), n_max, alpha, spending)[-1]
        if not math.isfinite(c):
            return math.inf
        level = float(norm.sf(c))
    if level <= 0:
        return math.inf
    return _t_quantile(round(level, 15), n - 1)


@lru_cache(maxsize=65536)
def _t_quantile(level: float, df: int) -> float:
    # isf keeps precision for tiny levels where 1 - level would round to 1.
    return float(student_t.isf(level, df))
