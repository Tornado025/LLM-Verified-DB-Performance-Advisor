"""Fresh-clone confirmation of the selected candidate, with controlled timings."""

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from app.config import get_settings
from app.measure import QueryTimeout
from app.models import Candidate


def _candidate(kind="rewrite"):
    return Candidate(
        id="c1",
        job_id="job",
        shape_id="recent_orders",
        kind=kind,
        sql="SELECT 2" if kind == "rewrite" else "CREATE INDEX c1 ON orders(store_id)",
        rationale="test",
        sample_idx=0,
    )


def _wire(monkeypatch, ratio=0.8, sd=0.01, timeout_at=None):
    import app.confirm as module

    opened = {"single": 0, "pair": 0}
    calls: list[str] = []
    rng = np.random.default_rng(7)

    @contextmanager
    def single_clone(_settings):
        opened["single"] += 1
        yield "clone"

    @contextmanager
    def clone_pair(_candidate, _settings):
        opened["pair"] += 1
        yield SimpleNamespace(a="clone-a", b="clone-b")

    @contextmanager
    def connect(dbname):
        yield SimpleNamespace(name=dbname)

    def run_once(conn, sql, _metric):
        side = "b" if (sql == "SELECT 2" or conn.name == "clone-b") else "a"
        calls.append(side)
        if timeout_at is not None and len(calls) == timeout_at:
            raise QueryTimeout(1.0)
        base = 10.0 * float(np.exp(rng.normal(0, sd)))
        return base * ratio if side == "b" else base

    monkeypatch.setattr(module, "single_clone", single_clone)
    monkeypatch.setattr(module, "clone_pair", clone_pair)
    monkeypatch.setattr(module, "connect", connect)
    monkeypatch.setattr(module, "run_once", run_once)
    return opened, calls


def _settings(pairs=10):
    return replace(get_settings(), confirm_pairs=pairs)


def test_rewrite_speedup_is_confirmed_on_one_fresh_clone(monkeypatch):
    from app.confirm import confirm

    opened, calls = _wire(monkeypatch, ratio=0.8)
    result = confirm(_candidate(), "SELECT 1", _settings(), budget_s=60)
    assert opened == {"single": 1, "pair": 0}
    assert result["state"] == "confirmed" and result["n"] == 10 and result["complete"]
    assert result["mean_rel"] == pytest.approx(-0.2, abs=0.02)
    assert result["upper"] < 0 and result["speedup"] == pytest.approx(1.25, abs=0.04)
    # Two warm-ups per side, then rounds whose arm order follows `a_first`.
    from app.confirm import _ORDER_STREAM
    from app.measure import a_first

    assert calls[:4] == ["a", "b", "a", "b"]
    rounds = [calls[4 + 2 * i : 6 + 2 * i] for i in range(10)]
    expected = [["a", "b"] if a_first(0, _ORDER_STREAM, i) else ["b", "a"] for i in range(10)]
    assert rounds == expected
    assert result["order_seed"] == 0 and "randomised" in result["order_design"]


def test_index_is_confirmed_on_a_fresh_clone_pair(monkeypatch):
    from app.confirm import confirm

    opened, _ = _wire(monkeypatch, ratio=0.7)
    result = confirm(_candidate("index"), "SELECT 1", _settings(), budget_s=60)
    assert opened == {"single": 0, "pair": 1}
    assert result["state"] == "confirmed"


def test_no_real_speedup_is_reported_as_not_confirmed(monkeypatch):
    from app.confirm import confirm

    _wire(monkeypatch, ratio=1.0, sd=0.05)
    result = confirm(_candidate(), "SELECT 1", _settings(20), budget_s=60)
    assert result["state"] == "not_confirmed"
    assert result["lower"] < 0 < result["upper"]


def test_no_budget_skips_without_measuring(monkeypatch):
    from app.confirm import confirm

    opened, calls = _wire(monkeypatch)
    result = confirm(_candidate(), "SELECT 1", _settings(), budget_s=0)
    assert result["state"] == "skipped_budget" and result["n"] == 0
    assert opened == {"single": 0, "pair": 0} and calls == []


def test_timeout_is_recorded_not_raised(monkeypatch):
    from app.confirm import confirm

    _wire(monkeypatch, timeout_at=7)
    result = confirm(_candidate(), "SELECT 1", _settings(), budget_s=60)
    assert result["state"] == "timeout" and result["n"] == 1
    assert "mean_rel" not in result


def test_confirm_pairs_must_allow_an_interval():
    with pytest.raises(ValueError, match="CONFIRM_PAIRS"):
        replace(get_settings(), confirm_pairs=2)
