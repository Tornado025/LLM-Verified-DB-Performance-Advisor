"""Agmarknet feasibility benchmark: are five dashboard queries real bottlenecks?

Implements docs/paper/agmarknet_feasibility_protocol.md. The queries, their
expert candidates and the decision rule below were fixed before the first timed
run; changes after that must be logged as amendments in the protocol.

Usage (from backend/, after scripts/agmarknet_load.py has built agm_golden):

    python scripts/agmarknet_feasibility.py make-window   # builds agm_1m from agm_golden
    python scripts/agmarknet_feasibility.py run           # both scales, writes the JSON

Every measurement runs on disposable sandbox clones of the templates; the
templates themselves are never modified after they are built.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import platform
import re
import sys
import time
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

# Long analytical baselines need more than the advisor's 60 s default.
os.environ.setdefault("STMT_TIMEOUT_MS", "300000")

import numpy as np
from psycopg import sql
from scipy import stats as sstats

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.measure import QueryTimeout, run_once  # noqa: E402
from app.pg import admin_connect, connect, terminate_connections  # noqa: E402
from app.sandbox import apply_ddl, single_clone  # noqa: E402

_LOG = logging.getLogger("agmarknet_feasibility")

FULL_TEMPLATE = "agm_golden"
WINDOW_TEMPLATE = "agm_1m"
WINDOW_ROWS = 1_000_000

# Protocol constants (docs/paper/agmarknet_feasibility_protocol.md).
BOTTLENECK_MS = 500.0
MIN_SPEEDUP = 2.0
CI_LEVEL = 0.95
BASELINE_RUNS = 15
PAIRS = 20
SLOW_BASELINE_MS = 30_000.0  # above this: 5 baseline runs and 6 pairs (time budget)
SLOW_RUNS, SLOW_PAIRS = 5, 6
WARMUPS = 2

# --- Queries as an analyst would write them (baseline) ---------------------

QUERIES: dict[str, dict] = {
    "Q1": {
        "title": "monthly average modal price of a commodity per district (one year)",
        "baseline": """
SELECT m.district,
       date_trunc('month', p.arrival_date)::date AS month,
       round(avg(p.modal_price), 2) AS avg_modal,
       count(*) AS n
FROM agm_price p
JOIN agm_market m ON m.market_id = p.market_id
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE c.name = %(commodity)s
  AND extract(year FROM p.arrival_date) = %(year)s
GROUP BY m.district, date_trunc('month', p.arrival_date)
ORDER BY m.district, month""",
        "candidates": [
            {
                "id": "Q1-rewrite-range",
                "kind": "rewrite",
                "sql": """
SELECT m.district,
       date_trunc('month', p.arrival_date)::date AS month,
       round(avg(p.modal_price), 2) AS avg_modal,
       count(*) AS n
FROM agm_price p
JOIN agm_market m ON m.market_id = p.market_id
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE c.name = %(commodity)s
  AND p.arrival_date >= (%(year)s || '-01-01')::date
  AND p.arrival_date < ((%(year)s + 1) || '-01-01')::date
GROUP BY m.district, date_trunc('month', p.arrival_date)
ORDER BY m.district, month""",
            },
            {
                "id": "Q1-index-commodity-date",
                "kind": "index",
                "sql": "CREATE INDEX agm_price_commodity_date ON agm_price "
                "(commodity_id, arrival_date)",
            },
        ],
    },
    "Q2": {
        "title": "latest price per market for a commodity (correlated max subquery)",
        "baseline": """
SELECT m.district, m.market, p.variety, p.grade, p.arrival_date, p.modal_price
FROM agm_price p
JOIN agm_market m ON m.market_id = p.market_id
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE c.name = %(commodity)s
  AND p.arrival_date = (
      SELECT max(p2.arrival_date)
      FROM agm_price p2
      WHERE p2.market_id = p.market_id
        AND p2.commodity_id = p.commodity_id
  )
ORDER BY m.district, m.market, p.variety, p.grade""",
        "candidates": [
            {
                "id": "Q2-rewrite-grouped-join",
                "kind": "rewrite",
                "sql": """
SELECT m.district, m.market, p.variety, p.grade, p.arrival_date, p.modal_price
FROM agm_commodity c
JOIN (
    SELECT market_id, commodity_id, max(arrival_date) AS latest
    FROM agm_price
    GROUP BY market_id, commodity_id
) l ON l.commodity_id = c.commodity_id
JOIN agm_price p ON p.market_id = l.market_id
                AND p.commodity_id = l.commodity_id
                AND p.arrival_date = l.latest
JOIN agm_market m ON m.market_id = p.market_id
WHERE c.name = %(commodity)s
ORDER BY m.district, m.market, p.variety, p.grade""",
            },
            {
                "id": "Q2-index-market-commodity-date",
                "kind": "index",
                "sql": "CREATE INDEX agm_price_mkt_comm_date ON agm_price "
                "(market_id, commodity_id, arrival_date)",
            },
        ],
    },
    "Q3": {
        "title": "week-over-week spikes over 30% for a commodity (self-join)",
        "baseline": """
SELECT m.market, p.variety, p.grade, p.arrival_date,
       p.modal_price, prev.modal_price AS prev_modal
FROM agm_price p
JOIN agm_price prev
  ON prev.market_id = p.market_id
 AND prev.commodity_id = p.commodity_id
 AND prev.variety = p.variety
 AND prev.grade = p.grade
 AND prev.arrival_date = p.arrival_date - 7
JOIN agm_market m ON m.market_id = p.market_id
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE c.name = %(commodity)s
  AND p.arrival_date >= %(start)s AND p.arrival_date < %(end)s
  AND p.modal_price > 1.3 * prev.modal_price
ORDER BY p.arrival_date, m.market, p.variety, p.grade""",
        "candidates": [
            {
                "id": "Q3-rewrite-window",
                "kind": "rewrite",
                "sql": """
SELECT m.market, s.variety, s.grade, s.arrival_date, s.modal_price, s.prev_modal
FROM (
    SELECT p.market_id, p.variety, p.grade, p.arrival_date, p.modal_price,
           first_value(p.modal_price) OVER (
               PARTITION BY p.market_id, p.variety, p.grade
               ORDER BY p.arrival_date
               RANGE BETWEEN INTERVAL '7 days' PRECEDING AND INTERVAL '7 days' PRECEDING
           ) AS prev_modal
    FROM agm_price p
    JOIN agm_commodity c ON c.commodity_id = p.commodity_id
    WHERE c.name = %(commodity)s
      AND p.arrival_date >= %(start)s::date - 7 AND p.arrival_date < %(end)s
) s
JOIN agm_market m ON m.market_id = s.market_id
WHERE s.arrival_date >= %(start)s
  AND s.modal_price > 1.3 * s.prev_modal
ORDER BY s.arrival_date, m.market, s.variety, s.grade""",
            },
            {
                "id": "Q3-index-commodity-date",
                "kind": "index",
                "sql": "CREATE INDEX agm_price_commodity_date ON agm_price "
                "(commodity_id, arrival_date)",
            },
            {
                "id": "Q3-stats-market-commodity",
                "kind": "stats",
                "sql": "CREATE STATISTICS agm_price_mkt_comm (dependencies, ndistinct) "
                "ON market_id, commodity_id, variety FROM agm_price",
            },
        ],
    },
    "Q4": {
        "title": "daily cross-market price dispersion per commodity (redundant DISTINCT)",
        "baseline": """
SELECT s.commodity_id, s.commodity, s.arrival_date,
       round(stddev_samp(s.modal_price), 2) AS sd_modal,
       max(s.modal_price) - min(s.modal_price) AS spread,
       count(*) AS n
FROM (
    SELECT DISTINCT p.commodity_id, c.name AS commodity, p.arrival_date,
           p.market_id, p.variety, p.grade, p.modal_price
    FROM agm_price p
    JOIN agm_commodity c ON c.commodity_id = p.commodity_id
    WHERE p.arrival_date BETWEEN %(start)s AND %(end)s
    ORDER BY c.name, p.arrival_date
) s
GROUP BY s.commodity_id, s.commodity, s.arrival_date
ORDER BY s.commodity, s.arrival_date""",
        "candidates": [
            {
                "id": "Q4-rewrite-no-distinct",
                "kind": "rewrite",
                "sql": """
SELECT p.commodity_id, c.name AS commodity, p.arrival_date,
       round(stddev_samp(p.modal_price), 2) AS sd_modal,
       max(p.modal_price) - min(p.modal_price) AS spread,
       count(*) AS n
FROM agm_price p
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE p.arrival_date BETWEEN %(start)s AND %(end)s
GROUP BY p.commodity_id, c.name, p.arrival_date
ORDER BY commodity, p.arrival_date""",
            },
            {
                "id": "Q4-index-date",
                "kind": "index",
                "sql": "CREATE INDEX agm_price_date ON agm_price (arrival_date)",
            },
        ],
    },
    "Q5": {
        "title": "volatility ranking per commodity x district over a season (to_char)",
        "baseline": """
SELECT c.name AS commodity, m.district,
       to_char(p.arrival_date, 'YYYY-MM') AS month,
       round(stddev_samp(p.modal_price), 2) AS sd_modal,
       round(avg(p.modal_price), 2) AS avg_modal,
       count(*) AS n
FROM agm_price p
JOIN agm_market m ON m.market_id = p.market_id
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE to_char(p.arrival_date, 'YYYY-MM') BETWEEN %(month_from)s AND %(month_to)s
GROUP BY c.name, m.district, to_char(p.arrival_date, 'YYYY-MM')
HAVING count(*) >= 10
ORDER BY sd_modal DESC NULLS LAST, commodity, district, month
LIMIT 50""",
        "candidates": [
            {
                "id": "Q5-rewrite-date-range",
                "kind": "rewrite",
                "sql": """
SELECT c.name AS commodity, m.district,
       to_char(p.arrival_date, 'YYYY-MM') AS month,
       round(stddev_samp(p.modal_price), 2) AS sd_modal,
       round(avg(p.modal_price), 2) AS avg_modal,
       count(*) AS n
FROM agm_price p
JOIN agm_market m ON m.market_id = p.market_id
JOIN agm_commodity c ON c.commodity_id = p.commodity_id
WHERE p.arrival_date >= to_date(%(month_from)s, 'YYYY-MM')
  AND p.arrival_date < to_date(%(month_to)s, 'YYYY-MM') + interval '1 month'
GROUP BY c.name, m.district, to_char(p.arrival_date, 'YYYY-MM')
HAVING count(*) >= 10
ORDER BY sd_modal DESC NULLS LAST, commodity, district, month
LIMIT 50""",
            },
            {
                "id": "Q5-index-date",
                "kind": "index",
                "sql": "CREATE INDEX agm_price_date ON agm_price (arrival_date)",
            },
        ],
    },
}


# --- helpers -----------------------------------------------------------------


def _render(conn, query: str, params: dict) -> str:
    """Inline trusted, generated parameters (never LLM text)."""
    import psycopg

    with psycopg.ClientCursor(conn) as cursor:
        return cursor.mogrify(query.strip(), params)


def _normalize(value):
    if isinstance(value, Decimal | float):
        return round(float(value), 4)
    if isinstance(value, date | datetime):
        return value.isoformat()
    return value


def _rows(conn, query: str) -> list[tuple]:
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(query).fetchall()
    return [tuple(_normalize(v) for v in row) for row in rows]


def _explain(conn, query: str) -> str:
    with conn.transaction():
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute("EXPLAIN (ANALYZE, BUFFERS) " + query).fetchall()
    return "\n".join(row[0] for row in rows)


def _time(conn, query: str) -> float | None:
    try:
        return run_once(conn, query, "time")
    except QueryTimeout:
        return None


def _paired(conn_a, sql_a: str, conn_b, sql_b: str, pairs: int) -> dict:
    """Fixed-n counterbalanced pairs; effect = geometric mean time ratio b/a."""
    for _ in range(WARMUPS):
        _time(conn_a, sql_a)
        _time(conn_b, sql_b)
    a_vals: list[float | None] = []
    b_vals: list[float | None] = []
    for i in range(pairs):
        order = ("a", "b") if i % 2 == 0 else ("b", "a")
        got: dict[str, float | None] = {}
        for side in order:
            got[side] = _time(conn_a, sql_a) if side == "a" else _time(conn_b, sql_b)
        a_vals.append(got["a"])
        b_vals.append(got["b"])
    complete = [(a, b) for a, b in zip(a_vals, b_vals, strict=True) if a and b]
    result: dict = {"a_ms": a_vals, "b_ms": b_vals, "n": len(complete)}
    if len(complete) < 3:
        result["note"] = "fewer than 3 complete pairs (timeouts)"
        return result
    d = np.log([b for _, b in complete]) - np.log([a for a, _ in complete])
    mean, sd, n = float(d.mean()), float(d.std(ddof=1)), len(d)
    half = float(sstats.t.ppf(0.5 + CI_LEVEL / 2, n - 1)) * sd / math.sqrt(n)
    ratio, low, high = math.exp(mean), math.exp(mean - half), math.exp(mean + half)
    result.update(
        {
            "time_ratio": ratio,
            "ratio_ci": [low, high],
            "speedup": 1 / ratio,
            "speedup_ci": [1 / high, 1 / low],
            "measurable_improvement": bool(ratio <= 1 / MIN_SPEEDUP and high < 1),
        }
    )
    return result


def _environment() -> dict:
    with admin_connect() as admin:
        version = admin.execute("SELECT version()").fetchone()[0]
        settings = dict(
            admin.execute(
                "SELECT name, setting || coalesce(unit, '') FROM pg_settings WHERE name IN "
                "('shared_buffers','work_mem','effective_cache_size','max_parallel_workers_per_gather',"
                "'random_page_cost','jit')"
            ).fetchall()
        )
    cpu = "unknown"
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        match = re.search(r"model name\s*:\s*(.+)", cpuinfo.read_text())
        cpu = match.group(1).strip() if match else cpu
    return {
        "postgres": version,
        "pg_settings": settings,
        "cpu": cpu,
        "cpus": os.cpu_count(),
        "platform": platform.platform(),
        "python": platform.python_version(),
    }


def _window_cutoff(conn, rows: int) -> date:
    """Latest date c with count(arrival_date >= c) >= rows."""
    row = conn.execute(
        """
        SELECT arrival_date FROM (
            SELECT arrival_date,
                   sum(count(*)) OVER (ORDER BY arrival_date DESC) AS cum
            FROM agm_price GROUP BY arrival_date
        ) t
        WHERE cum >= %s
        ORDER BY arrival_date DESC LIMIT 1
        """,
        (rows,),
    ).fetchone()
    if row is None:
        raise SystemExit(f"Fewer than {rows} rows in the full data")
    return row[0]


# --- commands ----------------------------------------------------------------


def make_window(rows: int, replace: bool) -> dict:
    """Build agm_1m: the most recent contiguous date window with >= rows rows."""
    settings = get_settings()
    with admin_connect(settings) as admin:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (WINDOW_TEMPLATE,)
        ).fetchone()
        if exists and not replace:
            raise SystemExit(f"{WINDOW_TEMPLATE} exists; pass --replace")
        if exists:
            admin.execute(
                sql.SQL("ALTER DATABASE {} IS_TEMPLATE false").format(
                    sql.Identifier(WINDOW_TEMPLATE)
                )
            )
            terminate_connections(admin, WINDOW_TEMPLATE)
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(WINDOW_TEMPLATE)))
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {} STRATEGY FILE_COPY").format(
                sql.Identifier(WINDOW_TEMPLATE), sql.Identifier(FULL_TEMPLATE)
            )
        )
    with connect(WINDOW_TEMPLATE) as conn:
        conn.execute("SET statement_timeout = 0")
        cutoff = _window_cutoff(conn, rows)
        deleted = conn.execute("DELETE FROM agm_price WHERE arrival_date < %s", (cutoff,)).rowcount
        conn.execute("VACUUM (FULL, ANALYZE) agm_price")
        kept = conn.execute("SELECT count(*) FROM agm_price").fetchone()[0]
        last = conn.execute("SELECT max(arrival_date) FROM agm_price").fetchone()[0]
    with admin_connect(settings) as admin:
        admin.execute(
            sql.SQL("ALTER DATABASE {} IS_TEMPLATE true").format(sql.Identifier(WINDOW_TEMPLATE))
        )
    info = {"cutoff": str(cutoff), "last": str(last), "rows": kept, "deleted": deleted}
    _LOG.info("built %s: %s", WINDOW_TEMPLATE, info)
    return info


def _parameters(conn, seed: int) -> dict:
    """Seeded parameters inside the 1M window, so both scales answer the same question."""
    rng = np.random.default_rng(seed)
    cutoff = _window_cutoff(conn, WINDOW_ROWS)
    last = conn.execute("SELECT max(arrival_date) FROM agm_price").fetchone()[0]
    top = conn.execute(
        "SELECT c.name, count(*) FROM agm_price p JOIN agm_commodity c USING (commodity_id) "
        "WHERE p.arrival_date >= %s GROUP BY c.name ORDER BY count(*) DESC, c.name LIMIT 20",
        (cutoff,),
    ).fetchall()
    names = [name for name, _ in top]
    weights = np.array([n for _, n in top], dtype=float)
    weights /= weights.sum()

    def pick() -> str:
        return str(rng.choice(names, p=weights))

    q1 = pick()
    years = conn.execute(
        "SELECT extract(year FROM p.arrival_date)::int, count(*) FROM agm_price p "
        "JOIN agm_commodity c USING (commodity_id) "
        "WHERE c.name = %s AND p.arrival_date >= %s GROUP BY 1 ORDER BY 1",
        (q1, cutoff),
    ).fetchall()
    year_w = np.array([n for _, n in years], dtype=float)
    q1_year = int(rng.choice([y for y, _ in years], p=year_w / year_w.sum()))
    q2, q3 = pick(), pick()
    end = last + timedelta(days=1)
    first_of_month = last.replace(day=1)
    last_full_month_end = first_of_month - timedelta(days=1)
    month_to = last_full_month_end.strftime("%Y-%m")
    month_from_date = last_full_month_end.replace(day=1)
    for _ in range(5):
        month_from_date = (month_from_date - timedelta(days=1)).replace(day=1)
    return {
        "seed": seed,
        "window_cutoff": str(cutoff),
        "data_last_date": str(last),
        "top_commodities_in_window": top,
        "Q1": {"commodity": q1, "year": q1_year},
        "Q2": {"commodity": q2},
        "Q3": {"commodity": q3, "start": str(end - timedelta(days=90)), "end": str(end)},
        "Q4": {"start": str(last - timedelta(days=59)), "end": str(last)},
        "Q5": {"month_from": month_from_date.strftime("%Y-%m"), "month_to": month_to},
    }


def _measure_scale(template: str, params: dict, only: list[str]) -> dict:
    settings = get_settings()
    out: dict = {"template": template, "queries": {}}
    with single_clone(settings, template) as clone, connect(clone) as conn:
        out["rows"] = conn.execute("SELECT count(*) FROM agm_price").fetchone()[0]
        out["agm_price_bytes"] = conn.execute(
            "SELECT pg_total_relation_size('agm_price')"
        ).fetchone()[0]
        for qid in only:
            spec = QUERIES[qid]
            base_sql = _render(conn, spec["baseline"], params[qid])
            warm = [_time(conn, base_sql) for _ in range(WARMUPS)]
            slow = any(v is None or v > SLOW_BASELINE_MS for v in warm)
            runs = [_time(conn, base_sql) for _ in range(SLOW_RUNS if slow else BASELINE_RUNS)]
            done = [v for v in runs if v is not None]
            record = {
                "sql": base_sql,
                "warmup_ms": warm,
                "runs_ms": runs,
                "timeouts": runs.count(None),
                "median_ms": float(np.median(done)) if done else None,
                "p10_ms": float(np.quantile(done, 0.1)) if done else None,
                "p90_ms": float(np.quantile(done, 0.9)) if done else None,
                "reduced_n": slow,
            }
            record["bottleneck"] = bool(
                record["timeouts"] or (record["median_ms"] or 0) >= BOTTLENECK_MS
            )
            record["explain"] = _explain(conn, base_sql) if not record["timeouts"] else None
            out["queries"][qid] = record
            _LOG.info("%s %s: median %.1f ms", template, qid, record["median_ms"] or -1)
    return out


def _candidates(template: str, params: dict, only: list[str], baselines: dict) -> dict:
    settings = get_settings()
    results: dict = {}
    for qid in only:
        spec = QUERIES[qid]
        reduced = baselines[qid]["reduced_n"]
        pairs = SLOW_PAIRS if reduced else PAIRS
        for cand in spec["candidates"]:
            entry: dict = {"query": qid, "kind": cand["kind"], "pairs_planned": pairs}
            if cand["kind"] == "rewrite":
                with (
                    single_clone(settings, template) as clone,
                    connect(clone) as conn_a,
                    connect(clone) as conn_b,
                ):
                    base_sql = _render(conn_a, spec["baseline"], params[qid])
                    cand_sql = _render(conn_a, cand["sql"], params[qid])
                    base_rows, cand_rows = _rows(conn_a, base_sql), _rows(conn_a, cand_sql)
                    same = Counter(base_rows) == Counter(cand_rows)
                    entry.update(
                        {
                            "sql": cand_sql,
                            "equivalence": "tested_equal" if same else "different_results",
                            "rows": [len(base_rows), len(cand_rows)],
                        }
                    )
                    if same:
                        entry["paired"] = _paired(conn_a, base_sql, conn_b, cand_sql, pairs)
                        entry["explain"] = _explain(conn_b, cand_sql)
            else:
                with single_clone(settings, template) as a, single_clone(settings, template) as b:
                    started = time.perf_counter()
                    apply_ddl(b, cand["sql"])
                    build = time.perf_counter() - started
                    with connect(b) as conn_b:
                        conn_b.execute("ANALYZE agm_price")
                        size = conn_b.execute(
                            "SELECT coalesce(sum(pg_relation_size(indexrelid)), 0) "
                            "FROM pg_index WHERE indrelid = 'agm_price'::regclass"
                        ).fetchone()[0]
                    with connect(a) as conn_a, connect(b) as conn_b:
                        base_sql = _render(conn_a, spec["baseline"], params[qid])
                        entry.update(
                            {
                                "sql": cand["sql"],
                                "build_seconds": build,
                                "agm_price_index_bytes_after": size,
                                "paired": _paired(conn_a, base_sql, conn_b, base_sql, pairs),
                                "explain": _explain(conn_b, base_sql),
                            }
                        )
            results[cand["id"]] = entry
            paired = entry.get("paired", {})
            _LOG.info(
                "%s %s: speedup %s",
                template,
                cand["id"],
                f"{paired['speedup']:.2f}x" if "speedup" in paired else "n/a",
            )
    return results


def run(seed: int, out: Path, only: list[str]) -> None:
    settings = get_settings()
    started = time.perf_counter()
    with single_clone(settings, FULL_TEMPLATE) as clone, connect(clone) as conn:
        params = _parameters(conn, seed)
    _LOG.info("parameters: %s", {k: params[k] for k in only})
    report: dict = {
        "meta": {
            "protocol": "docs/paper/agmarknet_feasibility_protocol.md",
            "created_at": datetime.now(UTC).isoformat(),
            "environment": _environment(),
            "criteria": {
                "bottleneck_median_ms": BOTTLENECK_MS,
                "min_speedup": MIN_SPEEDUP,
                "ci_level": CI_LEVEL,
                "baseline_runs": BASELINE_RUNS,
                "pairs": PAIRS,
                "slow_baseline_ms": SLOW_BASELINE_MS,
                "slow_runs": SLOW_RUNS,
                "slow_pairs": SLOW_PAIRS,
                "statement_timeout_ms": settings.stmt_timeout_ms,
            },
        },
        "parameters": params,
        "scales": {},
    }
    for name, template in (("1m", WINDOW_TEMPLATE), ("full", FULL_TEMPLATE)):
        scale = _measure_scale(template, params, only)
        scale["candidates"] = _candidates(template, params, only, scale["queries"])
        report["scales"][name] = scale
        out.write_text(json.dumps(report, indent=1, default=str) + "\n")  # checkpoint
    full = report["scales"]["full"]
    qualifying = []
    for qid in only:
        improved = [
            cid
            for cid, c in full["candidates"].items()
            if c["query"] == qid and c.get("paired", {}).get("measurable_improvement")
        ]
        if full["queries"][qid]["bottleneck"] and improved:
            qualifying.append({"query": qid, "candidates": improved})
    count = len(qualifying)
    report["decision"] = {
        "qualifying_queries": qualifying,
        "count": count,
        "outcome": "expand" if count >= 3 else "limited_case_study" if count else "do_not_expand",
        "queries_evaluated": only,
    }
    report["meta"]["seconds"] = time.perf_counter() - started
    out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("decision: %s (%d qualifying)", report["decision"]["outcome"], count)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    window = sub.add_parser("make-window", help=f"build {WINDOW_TEMPLATE} from {FULL_TEMPLATE}")
    window.add_argument("--rows", type=int, default=WINDOW_ROWS)
    window.add_argument("--replace", action="store_true")
    bench = sub.add_parser("run", help="measure both scales and apply the decision rule")
    bench.add_argument("--seed", type=int, default=20261206)
    bench.add_argument("--queries", default="Q1,Q2,Q3,Q4,Q5")
    bench.add_argument(
        "--out", type=Path, default=ROOT.parent / "experiments/results/agmarknet_feasibility.json"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "make-window":
        make_window(args.rows, args.replace)
    else:
        only = [q.strip() for q in args.queries.split(",") if q.strip()]
        if not only or any(q not in QUERIES for q in only):
            parser.error("--queries must list Q1..Q5")
        run(args.seed, args.out, only)


if __name__ == "__main__":
    main()
