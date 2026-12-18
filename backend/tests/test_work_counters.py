"""Per-side work counters: deltas, top-level totals, missing data."""

from app.workload import _WORK_FIELDS, work_delta


def _stmt(text, toplevel, calls, wal, dirtied=0):
    base = dict.fromkeys(_WORK_FIELDS, 0)
    return {"text": text, "toplevel": toplevel, **base} | {
        "calls": calls,
        "wal_bytes": wal,
        "shared_blks_dirtied": dirtied,
    }


def test_delta_counts_only_new_work_and_totals_skip_nested_statements():
    before = {
        "wal_lsn": 1000,
        "statements": {
            "1:true": _stmt("INSERT", True, 10, 500, 3),
            "2:false": _stmt("fk check", False, 10, 0),
        },
    }
    after = {
        "wal_lsn": 4000,
        "statements": {
            "1:true": _stmt("INSERT", True, 25, 2900, 9),
            "2:false": _stmt("fk check", False, 25, 400),  # already inside INSERT
            "3:true": _stmt("SELECT", True, 4, 0),
            "4:true": _stmt("idle", True, 0, 0),
        },
    }
    delta = work_delta(before, after)
    assert delta["wal_bytes_cluster"] == 3000
    assert delta["totals"]["calls"] == 19
    assert delta["totals"]["wal_bytes"] == 2400
    assert delta["totals"]["shared_blks_dirtied"] == 6
    assert [s["text"] for s in delta["statements"]] == ["INSERT", "fk check", "SELECT"]


def test_missing_snapshot_gives_none():
    assert work_delta(None, {"wal_lsn": 0, "statements": {}}) is None
    assert work_delta({"wal_lsn": 0, "statements": {}}, None) is None
