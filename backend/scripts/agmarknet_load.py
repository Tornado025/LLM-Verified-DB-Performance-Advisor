"""Load downloaded Agmarknet CSV parts into a PostgreSQL template database.

Input: the folder written by scripts/agmarknet_download.py (part-*.csv.gz plus
manifest.json). Output: a database (default agm_golden) holding the untuned
schema of sql/agmarknet_schema.sql, and a JSON load report.

Steps:
1. COPY every part into the unlogged staging table agm_stage, checking each
   part's row count against the manifest.
2. Parse and validate each staged row. Rows that cannot be stored faithfully
   (unparseable date, missing market/commodity/variety/grade, non-numeric or
   out-of-range price, missing modal price) go to agm_reject with a reason.
3. Deduplicate on the natural key (market, commodity, variety, grade, date).
   The first row in file order is kept. Later copies are logged in agm_reject
   as duplicate_exact (same prices) or duplicate_conflict (different prices).
4. Normalize into agm_market, agm_commodity and agm_price, then VACUUM ANALYZE.

Rows with suspicious but representable values (min > max, modal outside
[min, max], zero prices) are kept and counted, not rejected: they are what a
real dashboard would see, and the profile reports them separately.

The target database is dropped and recreated only with --replace, and only if
its name starts with "agm_". The loader never touches the quick-commerce
databases.
"""

from __future__ import annotations

import argparse
import gzip
import json
import logging
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import find_dotenv, load_dotenv
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SCHEMA = ROOT / "sql/agmarknet_schema.sql"
STAGE_COLUMNS = (
    "arrival_date",
    "commodity",
    "commodity_code",
    "district",
    "grade",
    "market",
    "max_price",
    "min_price",
    "modal_price",
    "state",
    "variety",
)
CSV_HEADER = (
    "Arrival_Date,Commodity,Commodity_Code,District,Grade,Market,"
    "Max_Price,Min_Price,Modal_Price,State,Variety"
)
_LOG = logging.getLogger("agmarknet_load")

# Session-local helpers (pg_temp), so the template database stays clean.
_HELPERS = r"""
CREATE FUNCTION pg_temp.agm_date(t text) RETURNS date
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF t IS NULL OR btrim(t) !~ '^\d{2}/\d{2}/\d{4}$' THEN
        RETURN NULL;
    END IF;
    RETURN to_date(btrim(t), 'DD/MM/YYYY');
EXCEPTION WHEN others THEN
    RETURN NULL;
END $$;

-- NULL for empty input; 'NaN' marks text that is present but not a price
-- that numeric(12,2) can hold.
CREATE FUNCTION pg_temp.agm_price(t text) RETURNS numeric
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN t IS NULL OR btrim(t) = '' THEN NULL
        WHEN btrim(t) ~ '^\d{1,10}(\.\d+)?$' THEN round(btrim(t)::numeric, 2)
        ELSE 'NaN'::numeric
    END
$$;
"""

_PARSE = r"""
CREATE TEMP TABLE agm_parsed AS
SELECT
    s.stage_id,
    s.src_part,
    btrim(s.state) AS state,
    btrim(s.district) AS district,
    btrim(s.market) AS market,
    btrim(s.commodity) AS commodity,
    btrim(s.commodity_code) AS commodity_code,
    btrim(s.variety) AS variety,
    btrim(s.grade) AS grade,
    pg_temp.agm_date(s.arrival_date) AS arrival_date,
    pg_temp.agm_price(s.min_price) AS min_price,
    pg_temp.agm_price(s.max_price) AS max_price,
    pg_temp.agm_price(s.modal_price) AS modal_price,
    to_jsonb(s) - 'stage_id' - 'src_part' AS raw
FROM agm_stage s;

ALTER TABLE agm_parsed ADD COLUMN reason text;
UPDATE agm_parsed SET reason = CASE
    WHEN arrival_date IS NULL THEN 'bad_date'
    WHEN coalesce(commodity_code, '') !~ '^\d{1,9}$' THEN 'bad_commodity_code'
    WHEN coalesce(commodity, '') = '' THEN 'missing_commodity_name'
    WHEN coalesce(state, '') = '' OR coalesce(district, '') = ''
         OR coalesce(market, '') = '' THEN 'missing_market'
    WHEN coalesce(variety, '') = '' OR coalesce(grade, '') = '' THEN 'missing_variety_grade'
    WHEN min_price = 'NaN' OR max_price = 'NaN' OR modal_price = 'NaN' THEN 'bad_price'
    WHEN modal_price IS NULL THEN 'missing_modal_price'
END;

INSERT INTO agm_reject (stage_id, src_part, reason, raw)
SELECT stage_id, src_part, reason, raw FROM agm_parsed WHERE reason IS NOT NULL;
DELETE FROM agm_parsed WHERE reason IS NOT NULL;

-- Natural-key duplicates: keep the first row in file order.
CREATE TEMP TABLE agm_ranked AS
SELECT
    p.*,
    row_number() OVER w AS copy_no,
    first_value(ARRAY[min_price, max_price, modal_price]) OVER w AS kept_prices
FROM agm_parsed p
WINDOW w AS (
    PARTITION BY state, district, market, commodity_code, variety, grade, arrival_date
    ORDER BY stage_id
);

INSERT INTO agm_reject (stage_id, src_part, reason, raw)
SELECT
    stage_id,
    src_part,
    CASE
        WHEN ARRAY[min_price, max_price, modal_price] IS NOT DISTINCT FROM kept_prices
        THEN 'duplicate_exact'
        ELSE 'duplicate_conflict'
    END,
    raw
FROM agm_ranked
WHERE copy_no > 1;
DELETE FROM agm_ranked WHERE copy_no > 1;

INSERT INTO agm_market (state, district, market)
SELECT DISTINCT state, district, market FROM agm_ranked
ORDER BY 1, 2, 3;

-- A code with several spellings keeps its most frequent name; the report lists
-- such codes.
INSERT INTO agm_commodity (commodity_id, name)
SELECT commodity_code::integer, mode() WITHIN GROUP (ORDER BY commodity)
FROM agm_ranked
GROUP BY commodity_code::integer;

-- Insert in date order, as a daily feed would have appended the rows.
INSERT INTO agm_price (
    market_id, commodity_id, variety, grade, arrival_date,
    min_price, max_price, modal_price
)
SELECT m.market_id, r.commodity_code::integer, r.variety, r.grade, r.arrival_date,
       r.min_price, r.max_price, r.modal_price
FROM agm_ranked r
JOIN agm_market m USING (state, district, market)
ORDER BY r.arrival_date, r.stage_id;
"""


def _connect(dbname: str) -> psycopg.Connection:
    """Open an autocommit session without building or logging a password DSN."""
    conn = psycopg.connect(
        host=os.getenv("PG_HOST", "localhost"),
        port=int(os.getenv("PG_PORT", "5432")),
        user=os.getenv("PG_USER", "advisor"),
        password=os.getenv("PG_PASSWORD", "advisor"),
        dbname=dbname,
        connect_timeout=5,
        autocommit=True,
    )
    conn.execute("/* dpa:sys */ SET TIME ZONE 'UTC'")
    conn.execute("/* dpa:sys */ SET statement_timeout = 0")
    conn.execute("/* dpa:sys */ SET maintenance_work_mem = '512MB'")
    conn.execute("/* dpa:sys */ SET work_mem = '256MB'")
    return conn


def _check_target(name: str) -> None:
    protected = {
        os.getenv("GOLDEN_DB", "qc_golden"),
        os.getenv("LIVE_DB", "qc_live"),
        os.getenv("MAINT_DB", "postgres"),
        "template0",
        "template1",
    }
    if name in protected or re.fullmatch(r"agm_[a-z0-9_]{1,59}", name) is None:
        raise SystemExit(f"Refusing target database {name!r}: it must match agm_[a-z0-9_]+")


def _recreate(name: str, replace: bool) -> None:
    with _connect(os.getenv("MAINT_DB", "postgres")) as admin:
        exists = admin.execute(
            "/* dpa:sys */ SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if exists and not replace:
            raise SystemExit(f"Database {name} exists; pass --replace to rebuild it")
        if exists:
            admin.execute(
                sql.SQL("/* dpa:sys */ ALTER DATABASE {} IS_TEMPLATE false").format(
                    sql.Identifier(name)
                )
            )
            admin.execute(
                "/* dpa:sys */ SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            admin.execute(sql.SQL("/* dpa:sys */ DROP DATABASE {}").format(sql.Identifier(name)))
        admin.execute(sql.SQL("/* dpa:sys */ CREATE DATABASE {}").format(sql.Identifier(name)))


def _parts(folder: Path, max_parts: int) -> tuple[dict, list[Path]]:
    manifest_path = folder / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"No manifest.json in {folder}")
    manifest = json.loads(manifest_path.read_text())
    names = sorted(manifest.get("parts", {}))
    if max_parts:
        names = names[:max_parts]
    missing = [name for name in names if not (folder / name).exists()]
    if missing:
        raise SystemExit(f"{len(missing)} manifest parts are missing on disk, e.g. {missing[0]}")
    return manifest, [folder / name for name in names]


def _copy_part(conn: psycopg.Connection, path: Path) -> int:
    """COPY one gzip CSV part into agm_stage; return the number of rows loaded."""
    raw = gzip.decompress(path.read_bytes())
    header, _, _body = raw.partition(b"\n")
    if header.decode("utf-8").strip().replace("\r", "") != CSV_HEADER:
        raise SystemExit(f"Unexpected CSV header in {path.name}")
    conn.execute(
        sql.SQL("ALTER TABLE agm_stage ALTER COLUMN src_part SET DEFAULT {}").format(
            sql.Literal(path.name)
        )
    )
    columns = sql.SQL(", ").join(sql.Identifier(c) for c in STAGE_COLUMNS)
    statement = sql.SQL("COPY agm_stage ({}) FROM STDIN (FORMAT csv, HEADER true)").format(columns)
    with conn.cursor() as cursor:
        with cursor.copy(statement) as copy:
            copy.write(raw)
        return cursor.rowcount


def _scalar(conn: psycopg.Connection, query: str):
    row = conn.execute(query).fetchone()
    return None if row is None else row[0]


def _report(conn: psycopg.Connection) -> dict:
    rejects = dict(
        conn.execute(
            "SELECT reason, count(*) FROM agm_reject GROUP BY reason ORDER BY reason"
        ).fetchall()
    )
    by_year = {
        int(year): int(n)
        for year, n in conn.execute(
            "SELECT extract(year FROM arrival_date)::int, count(*) FROM agm_price "
            "GROUP BY 1 ORDER BY 1"
        )
    }
    quality = conn.execute(
        """
        SELECT
            count(*) FILTER (WHERE min_price > max_price),
            count(*) FILTER (WHERE modal_price < min_price OR modal_price > max_price),
            count(*) FILTER (WHERE modal_price = 0),
            count(*) FILTER (WHERE min_price IS NULL OR max_price IS NULL)
        FROM agm_price
        """
    ).fetchone()
    return {
        "rows": {
            "agm_price": _scalar(conn, "SELECT count(*) FROM agm_price"),
            "agm_market": _scalar(conn, "SELECT count(*) FROM agm_market"),
            "agm_commodity": _scalar(conn, "SELECT count(*) FROM agm_commodity"),
            "districts": _scalar(conn, "SELECT count(DISTINCT district) FROM agm_market"),
            "rejected": sum(rejects.values()),
        },
        "rejects_by_reason": rejects,
        "date_range": [
            str(_scalar(conn, "SELECT min(arrival_date) FROM agm_price")),
            str(_scalar(conn, "SELECT max(arrival_date) FROM agm_price")),
        ],
        "rows_by_year": by_year,
        "kept_with_quality_flags": {
            "min_gt_max": quality[0],
            "modal_outside_min_max": quality[1],
            "modal_zero": quality[2],
            "min_or_max_missing": quality[3],
        },
        "sizes_bytes": {
            "database": _scalar(conn, "SELECT pg_database_size(current_database())"),
            "agm_price_total": _scalar(conn, "SELECT pg_total_relation_size('agm_price')"),
            "agm_price_heap": _scalar(conn, "SELECT pg_relation_size('agm_price')"),
        },
    }


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    default_dir = Path(os.getenv("AGMARKNET_DATA_DIR", str(Path.home() / "data/agmarknet")))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default="Karnataka")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--db", default="agm_golden")
    parser.add_argument("--replace", action="store_true", help="drop and rebuild the target")
    parser.add_argument(
        "--max-parts", type=int, default=0, help="load only the first N parts (smoke tests)"
    )
    parser.add_argument("--out", type=Path, default=None, help="JSON report path")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    folder = args.data_dir or default_dir / args.state.replace(" ", "_")
    out = args.out or ROOT.parent / f"experiments/results/agmarknet_load_{args.db}.json"
    _check_target(args.db)
    manifest, parts = _parts(folder, args.max_parts)
    started = time.perf_counter()
    _recreate(args.db, args.replace)
    timings: dict[str, float] = {}
    mismatched: list[dict] = []
    with _connect(args.db) as conn:
        conn.execute(SCHEMA.read_text())
        conn.execute(_HELPERS)
        t0 = time.perf_counter()
        staged = 0
        for index, path in enumerate(parts, 1):
            rows = _copy_part(conn, path)
            expected = manifest["parts"][path.name]["rows"]
            if rows != expected:
                mismatched.append({"part": path.name, "copied": rows, "manifest": expected})
            staged += rows
            if index % 100 == 0:
                _LOG.info("staged %d/%d parts, %d rows", index, len(parts), staged)
        conn.execute("ALTER TABLE agm_stage ALTER COLUMN src_part DROP DEFAULT")
        timings["copy_seconds"] = time.perf_counter() - t0
        _LOG.info("staged %d rows from %d parts", staged, len(parts))
        if mismatched:
            raise SystemExit(f"{len(mismatched)} parts differ from the manifest: {mismatched[:3]}")

        t0 = time.perf_counter()
        with conn.transaction():
            conn.execute(_PARSE)
            name_conflicts = [
                {"commodity_code": code, "names": names}
                for code, names in conn.execute(
                    "SELECT commodity_code, array_agg(DISTINCT commodity ORDER BY commodity) "
                    "FROM agm_ranked GROUP BY commodity_code "
                    "HAVING count(DISTINCT commodity) > 1 ORDER BY commodity_code"
                )
            ]
            conn.execute("DROP TABLE agm_parsed, agm_ranked")
            conn.execute("TRUNCATE agm_stage")
        timings["normalize_seconds"] = time.perf_counter() - t0
        t0 = time.perf_counter()
        conn.execute("VACUUM (ANALYZE) agm_price")
        conn.execute("VACUUM (ANALYZE) agm_market")
        conn.execute("VACUUM (ANALYZE) agm_commodity")
        conn.execute("VACUUM (ANALYZE) agm_reject")
        timings["vacuum_analyze_seconds"] = time.perf_counter() - t0
        report = _report(conn)
    with _connect(os.getenv("MAINT_DB", "postgres")) as admin:
        # Mark as a template so sandbox clones can be created from it.
        admin.execute(
            sql.SQL("/* dpa:sys */ ALTER DATABASE {} IS_TEMPLATE true").format(
                sql.Identifier(args.db)
            )
        )

    downloaded = int(manifest.get("rows_downloaded", 0))
    result = {
        "meta": {
            "database": args.db,
            "state": args.state,
            "resource_id": manifest.get("resource_id"),
            "source_updated": manifest.get("source_updated"),
            "licence": manifest.get("licence"),
            "manifest_total_at_start": manifest.get("total_at_start"),
            "manifest_rows_downloaded": downloaded,
            "parts_loaded": len(parts),
            "parts_in_manifest": len(manifest.get("parts", {})),
            "partial_load": bool(args.max_parts),
            "created_at": datetime.now(UTC).isoformat(),
            "seconds": time.perf_counter() - started,
            "timings": timings,
        },
        "staged_rows": staged,
        **report,
        "commodity_codes_with_several_names": name_conflicts,
        "accounting_ok": staged == report["rows"]["agm_price"] + report["rows"]["rejected"],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str) + "\n")
    _LOG.info(
        "loaded %d rows (%d rejected) into %s in %.0f s; report %s",
        report["rows"]["agm_price"],
        report["rows"]["rejected"],
        args.db,
        result["meta"]["seconds"],
        out,
    )
    if not result["accounting_ok"]:
        raise SystemExit("Row accounting failed: staged != loaded + rejected")


if __name__ == "__main__":
    main()
