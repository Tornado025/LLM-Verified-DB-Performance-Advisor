"""Host snapshots never raise and give a sane busy fraction."""

from app import hostinfo


def test_snapshot_has_every_field_and_never_raises():
    snap = hostinfo.snapshot()
    assert set(snap) == {
        "cpu_temp_c",
        "nvme_temp_c",
        "load_1m",
        "clock_mhz",
        "governor",
        "on_ac",
        "cpu_jiffies",
        "cpus",
    }


def test_busy_fraction_bounds_and_missing_data():
    assert hostinfo.busy_fraction({"cpu_jiffies": [10, 100]}, {"cpu_jiffies": [60, 200]}) == 0.5
    assert hostinfo.busy_fraction({"cpu_jiffies": None}, {"cpu_jiffies": [1, 2]}) is None
    assert hostinfo.busy_fraction({"cpu_jiffies": [5, 9]}, {"cpu_jiffies": [5, 9]}) is None
