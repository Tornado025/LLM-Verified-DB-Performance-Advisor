"""Pure steps of the Instacart loader (scripts/seed_instacart.py); no database."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "seed_instacart.py"
_SPEC = importlib.util.spec_from_file_location("seed_instacart", _PATH)
assert _SPEC and _SPEC.loader
si = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(si)

AS_OF = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _orders():
    # user 1: three orders, gaps 5 and 2 days; user 2: one order.
    return pd.DataFrame(
        {
            "user_id": [1, 1, 1, 2],
            "order_number": [1, 2, 3, 1],
            "order_hour_of_day": [9, 14, 8, 10],
            "days_since_prior_order": [np.nan, 5.0, 2.0, np.nan],
        },
        index=[10, 11, 12, 13],
    )


def test_sample_users_is_deterministic_nested_and_near_fraction():
    users = np.arange(1, 20_001)
    small = si.sample_users(users, 0.1, 7)
    assert np.array_equal(small, si.sample_users(users[::-1], 0.1, 7)[::-1])
    large = si.sample_users(users, 0.3, 7)
    assert not (small & ~large).any()  # a larger fraction keeps a superset
    assert abs(small.mean() - 0.1) < 0.01
    assert not np.array_equal(small, si.sample_users(users, 0.1, 8))
    with pytest.raises(ValueError):
        si.sample_users(users, 0.0, 7)


def test_rank_ids_orders_by_count_then_id():
    ranks = si.rank_ids(np.array([5, 3, 9, 4]), np.array([10, 30, 10, 1]))
    assert ranks == {3: 1, 5: 2, 9: 3, 4: 4}


def test_timeline_keeps_real_gaps_and_hours():
    created = si.build_timeline(_orders(), AS_OF, np.random.default_rng(1))
    assert list(created.index) == [10, 11, 12, 13]
    local = created.map(lambda t: t.astimezone(si.LOCAL_TZ))
    assert [t.hour for t in local] == [9, 14, 8, 10]
    days = [t.date() for t in local]
    assert (days[1] - days[0]).days == 5
    assert (days[2] - days[1]).days == 2
    assert all(t <= AS_OF for t in created)


def test_timeline_anchor_within_mean_gap_and_never_after_as_of():
    rng = np.random.default_rng(3)
    n = 400
    orders = pd.DataFrame(
        {
            "user_id": np.repeat(np.arange(n), 2),
            "order_number": np.tile([1, 2], n),
            "order_hour_of_day": np.tile([23, 23], n),  # late hours force the shift rule
            "days_since_prior_order": np.tile([np.nan, 4.0], n),
        }
    )
    created = si.build_timeline(orders, AS_OF, rng)
    assert (created <= AS_OF).all()
    last = created.groupby(orders["user_id"]).max()
    # Mean gap 4 days: the last order is at most 4 days (plus the one-day shift) back.
    assert (AS_OF - last <= timedelta(days=6)).all()
    assert (AS_OF - last).median() < timedelta(days=4)


def test_timeline_requires_aware_as_of():
    with pytest.raises(ValueError):
        si.build_timeline(_orders(), AS_OF.replace(tzinfo=None), np.random.default_rng(1))


def test_lifecycle_open_only_recent_and_delivery_bounded():
    rng = np.random.default_rng(5)
    created = pd.Series(
        [AS_OF - timedelta(hours=h) for h in np.linspace(0.01, 200, 5000)], dtype=object
    )
    created = pd.to_datetime(created, utc=True)
    life = si.assign_lifecycle(created, AS_OF, rng)
    old = created <= AS_OF - si.OPEN_WINDOW
    assert set(life.loc[old, "status"]) <= {"delivered", "cancelled"}
    assert set(life.loc[~old, "status"]) >= {"placed", "packing", "out_for_delivery"}
    delivered = life["status"] == "delivered"
    assert life.loc[delivered, "delivered_at"].notna().all()
    assert life.loc[~delivered, "delivered_at"].isna().all()
    assert (life.loc[delivered, "delivered_at"] >= created[delivered]).all()
    assert (life.loc[delivered, "delivered_at"] <= AS_OF).all()
    assert set(life["payment_mode"]) <= {"upi", "card", "cod", "wallet"}


def test_latest_noon():
    assert si.latest_noon(datetime(2026, 12, 15, 13, tzinfo=UTC)) == AS_OF
    assert si.latest_noon(datetime(2026, 12, 15, 11, tzinfo=UTC)) == AS_OF - timedelta(days=1)


@pytest.mark.parametrize("name", ["qc_golden", "qc_live", "postgres", "agm_golden", "ic-bad"])
def test_check_target_refuses_other_databases(name):
    with pytest.raises(SystemExit):
        si._check_target(name)
