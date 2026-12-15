"""Build the quick-commerce template from real Instacart orders (M9).

Input: the Instacart Market Basket Analysis CSVs (orders, order_products__prior,
order_products__train, products, aisles), unpacked in --raw. Output: a template
database (default ic_golden) with the same schema as the synthetic qc_golden
(sql/schema.sql), its live clone (default ic_live), and a JSON report.
Switching the app to this data is GOLDEN_DB=ic_golden, LIVE_DB=ic_live.

What is real and what is generated (the report and meta table repeat this):

Real (Instacart)
  customers          sampled users, each with the full order history
  order sequence     order_number, days_since_prior_order, order_hour_of_day
  baskets            the products of every order, in add-to-cart order
  products           names, aisle (category), global popularity

Generated (seeded, explicit numpy Generator)
  calendar anchor    time since each user's last order ~ U(0, mean gap); the
                     dataset has relative days only. Hours are read as local
                     time in the store's city (Asia/Kolkata); minutes are drawn.
  places             6 cities, 50 stores, home store per customer (90% of orders)
  money              prices (10-500), quantities (1-3), payment mode
  lifecycle          status (orders in the last 3 h are mostly still open; 3%
                     cancelled), delivery time 10-40 min, riders
  inventory          store_stock (popular products almost always stocked)

Ids are renumbered so the workload's assumptions hold as on the synthetic data:
product_id is the global popularity rank (1 = most ordered; the hot set is
1..50), customer_id ranks users by order count, order_id is chronological. The
original Instacart ids are kept in products.sku ('IC' + id) and customers.name.

The target must be named ic_*; --replace drops and rebuilds it. Raw data stays
outside git (backend/data/external/instacart); only aggregates are reported.

    python scripts/seed_instacart.py --raw data/external/instacart/raw --replace
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import psycopg
from dotenv import find_dotenv, load_dotenv
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "sql/schema.sql"
TABLES = (
    "meta",
    "stores",
    "categories",
    "products",
    "store_stock",
    "customers",
    "riders",
    "orders",
    "order_items",
)
CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune")
N_STORES = 50
N_RIDERS = 500
LOCAL_TZ = ZoneInfo("Asia/Kolkata")
OPEN_WINDOW = timedelta(hours=3)
CSV_FILES = (
    "orders.csv",
    "order_products__prior.csv",
    "order_products__train.csv",
    "products.csv",
    "aisles.csv",
)
_LOG = logging.getLogger("seed_instacart")


# --- Pure steps (unit-tested) -------------------------------------------------


def sample_users(user_ids: np.ndarray, fraction: float, seed: int) -> np.ndarray:
    """Boolean mask: a user is kept iff a seeded hash of its id falls below `fraction`.

    Hash-based, so the choice of one user does not depend on which others exist
    or on file order, and a larger fraction keeps a superset of users.
    """
    if not 0 < fraction <= 1:
        raise ValueError("fraction must be in (0, 1]")
    keys = [
        int.from_bytes(hashlib.blake2b(f"{seed}:{int(u)}".encode(), digest_size=8).digest())
        for u in user_ids
    ]
    return np.asarray(keys, dtype=np.uint64) < np.uint64(int(fraction * 2**64 - 1))


def rank_ids(ids: np.ndarray, counts: np.ndarray) -> dict[int, int]:
    """Map each id to its rank by count (descending, ties by id): 1 = most frequent."""
    order = np.lexsort((ids, -counts))
    return {int(ids[i]): rank for rank, i in enumerate(order, start=1)}


def build_timeline(orders: pd.DataFrame, as_of: datetime, rng: np.random.Generator) -> pd.Series:
    """Absolute created_at (UTC) for every order, from Instacart's relative timing.

    `orders` holds user_id, order_number, order_hour_of_day, days_since_prior_order
    (NaN for a user's first order). For order n of a user, its local date is the
    user's anchor date minus the sum of the gaps of all later orders, so the
    real gaps are kept exactly. The anchor (date of the last order) lies a
    U(0, mean gap) number of days before as_of, which is the steady state of a
    renewal process: the share of users who ordered in the last day matches
    their ordering rate. Hours are real; minutes are drawn. A user whose last
    order would fall after as_of is moved back one whole day (all orders).
    """
    if as_of.tzinfo is None:
        raise ValueError("as_of must be timezone-aware")
    df = orders.sort_values(["user_id", "order_number"]).reset_index()
    gap = df["days_since_prior_order"].fillna(0.0)
    # Sum of the gaps of later orders = (user's total gap) - (cumulative gap so far).
    total = gap.groupby(df["user_id"]).transform("sum")
    offset_days = (total - gap.groupby(df["user_id"]).cumsum()).astype(int)
    users = df["user_id"].unique()
    mean_gap = (
        df.dropna(subset=["days_since_prior_order"])
        .groupby("user_id")["days_since_prior_order"]
        .mean()
        .reindex(users)
        .fillna(30.0)
        .clip(lower=1.0)
    )
    since_last = rng.random(len(users)) * mean_gap.to_numpy()
    local_now = as_of.astimezone(LOCAL_TZ)
    anchor = {
        int(u): (local_now - timedelta(days=float(d))).date()
        for u, d in zip(users, since_last, strict=True)
    }
    minutes = rng.random(len(df)) * 60.0

    def stamp(user: int, off: int, hour: int, minute: float, shift: int) -> datetime:
        day: date = anchor[user] - timedelta(days=off + shift)
        local = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ)
        return (local + timedelta(hours=int(hour), minutes=float(minute))).astimezone(UTC)

    rows = list(
        zip(
            df["user_id"].astype(int),
            offset_days,
            df["order_hour_of_day"].astype(int),
            minutes,
            strict=True,
        )
    )
    first = [stamp(u, o, h, m, 0) for u, o, h, m in rows]
    late = {u for (u, o, _, _), t in zip(rows, first, strict=True) if o == 0 and t > as_of}
    stamps = [
        stamp(u, o, h, m, 1) if u in late else t
        for (u, o, h, m), t in zip(rows, first, strict=True)
    ]
    return pd.Series(stamps, index=df["index"]).sort_index()


def assign_lifecycle(created: pd.Series, as_of: datetime, rng: np.random.Generator) -> pd.DataFrame:
    """Status, delivered_at and payment mode per order (generated).

    Orders placed within the last 3 h are open (placed, packing or
    out_for_delivery) with probability 0.9; otherwise 3% are cancelled and the
    rest delivered 10-40 min after creation, never after as_of.
    """
    n = len(created)
    r1, r2, r3 = rng.random(n), rng.random(n), rng.random(n)
    recent = (created > as_of - OPEN_WINDOW).to_numpy()
    open_states = np.array(["placed", "packing", "out_for_delivery"])
    status = np.where(
        recent & (r1 < 0.9),
        open_states[np.minimum((r2 * 3).astype(int), 2)],
        np.where(r1 > 0.97, "cancelled", "delivered"),
    )
    delivered = created + pd.to_timedelta(10 + r3 * 30, unit="m")
    delivered = delivered.where(delivered <= as_of, as_of)
    delivered = delivered.where(status == "delivered", pd.NaT)
    modes = np.array(["upi", "card", "cod", "wallet"])
    return pd.DataFrame(
        {
            "status": status,
            "delivered_at": delivered,
            "payment_mode": modes[np.minimum((r2 * 4).astype(int), 3)],
        },
        index=created.index,
    )


def latest_noon(now: datetime) -> datetime:
    """The frozen clock: the latest UTC noon that is not in the future (as in seed.py)."""
    noon = now.astimezone(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    return noon if now >= noon else noon - timedelta(days=1)


# --- Database ----------------------------------------------------------------------


def _connect(dbname: str) -> psycopg.Connection:
    """Open an autocommit UTC session without building or logging a password DSN."""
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
    return conn


def _check_target(name: str) -> None:
    protected = {
        os.getenv("MAINT_DB", "postgres"),
        "qc_golden",
        "qc_live",
        "template0",
        "template1",
    }
    if name in protected or re.fullmatch(r"ic_[a-z0-9_]{1,59}", name) is None:
        raise SystemExit(f"Refusing target database {name!r}: it must match ic_[a-z0-9_]+")


def _drop(admin: psycopg.Connection, name: str) -> None:
    _check_target(name)
    if admin.execute(
        "/* dpa:sys */ SELECT 1 FROM pg_database WHERE datname=%s", (name,)
    ).fetchone():
        admin.execute(
            sql.SQL("/* dpa:sys */ ALTER DATABASE {} ALLOW_CONNECTIONS true").format(
                sql.Identifier(name)
            )
        )
        admin.execute(
            "/* dpa:sys */ SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        admin.execute(sql.SQL("/* dpa:sys */ DROP DATABASE {}").format(sql.Identifier(name)))


def _copy(conn: psycopg.Connection, table: str, columns: list[str], frame: pd.DataFrame) -> None:
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns))
    )
    started = time.perf_counter()
    with conn.cursor() as cursor, cursor.copy(statement) as copy:
        for row in frame[columns].itertuples(index=False, name=None):
            copy.write_row([None if v is None or v is pd.NaT else v for v in row])
    _LOG.info("%s: %d rows in %.1f s", table, len(frame), time.perf_counter() - started)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# --- Build --------------------------------------------------------------------------


def build_frames(raw: Path, fraction: float, seed: int, as_of: datetime) -> dict:
    """Read the CSVs and return every table as a DataFrame, plus provenance numbers."""
    rng = np.random.default_rng(seed)
    orders = pd.read_csv(
        raw / "orders.csv",
        dtype={
            "order_id": "int64",
            "user_id": "int64",
            "eval_set": "string",
            "order_number": "int64",
            "order_dow": "int64",
            "order_hour_of_day": "int64",
            "days_since_prior_order": "float64",
        },
    )
    orders = orders[orders["eval_set"] != "test"]  # test orders carry no products
    users = np.sort(orders["user_id"].unique())
    kept_users = users[sample_users(users, fraction, seed)]
    orders = orders[orders["user_id"].isin(kept_users)].copy()
    kept_orders = set(orders["order_id"].tolist())

    popularity = np.zeros(50_000, dtype=np.int64)
    baskets = []
    for name in ("order_products__prior.csv", "order_products__train.csv"):
        for chunk in pd.read_csv(
            raw / name,
            usecols=["order_id", "product_id", "add_to_cart_order"],
            dtype="int64",
            chunksize=2_000_000,
        ):
            popularity += np.bincount(chunk["product_id"], minlength=popularity.size)
            baskets.append(chunk[chunk["order_id"].isin(kept_orders)])
    items = pd.concat(baskets, ignore_index=True)

    # Products: real names and aisles, renumbered by global popularity.
    products = pd.read_csv(raw / "products.csv")
    product_rank = rank_ids(
        products["product_id"].to_numpy(), popularity[products["product_id"].to_numpy()]
    )
    products["new_id"] = products["product_id"].map(product_rank)
    products = products.sort_values("new_id").reset_index(drop=True)
    prices = np.round(10 + rng.random(len(products)) * 490, 2)
    products_out = pd.DataFrame(
        {
            "product_id": products["new_id"],
            "sku": "IC" + products["product_id"].astype(str).str.zfill(6),
            "name": products["product_name"],
            "category_id": products["aisle_id"],
            "brand": None,
            "price": prices,
            "is_active": True,
            "created_at": [
                as_of - timedelta(days=float(d)) for d in rng.random(len(products)) * 400
            ],
        }
    )
    price_of = dict(zip(products_out["product_id"], products_out["price"], strict=True))

    aisles = pd.read_csv(raw / "aisles.csv")
    categories = pd.DataFrame({"category_id": aisles["aisle_id"], "name": aisles["aisle"]})

    # Places: stores and customers (generated).
    store_city = [CITIES[g % len(CITIES)] for g in range(1, N_STORES + 1)]
    stores = pd.DataFrame(
        {
            "store_id": range(1, N_STORES + 1),
            "name": [f"store_{g}" for g in range(1, N_STORES + 1)],
            "city": store_city,
            "lat": 12.80 + rng.random(N_STORES) * 0.40,
            "lon": 77.40 + rng.random(N_STORES) * 0.40,
        }
    )
    city_stores = {c: [g + 1 for g, sc in enumerate(store_city) if sc == c] for c in CITIES}

    order_counts = orders.groupby("user_id").size()
    customer_rank = rank_ids(order_counts.index.to_numpy(), order_counts.to_numpy())
    cust = pd.DataFrame({"user_id": order_counts.index})
    cust["customer_id"] = cust["user_id"].map(customer_rank)
    cust = cust.sort_values("customer_id").reset_index(drop=True)
    cust["city"] = np.array(CITIES)[rng.integers(len(CITIES), size=len(cust))]
    cust["home_store"] = [
        city_stores[c][int(r * len(city_stores[c]))]
        for c, r in zip(cust["city"], rng.random(len(cust)), strict=True)
    ]

    # Orders: real sequence and hours, generated calendar and lifecycle.
    orders = orders.reset_index(drop=True)
    orders["created_at"] = build_timeline(orders, as_of, rng)
    life = assign_lifecycle(orders["created_at"], as_of, rng)
    orders = pd.concat([orders, life], axis=1)
    by_user = cust.set_index("user_id")
    orders["customer_id"] = orders["user_id"].map(by_user["customer_id"])
    home = orders["user_id"].map(by_user["home_store"]).to_numpy()
    city = orders["user_id"].map(by_user["city"]).to_numpy()
    away = rng.random(len(orders)) < 0.10
    other = [
        city_stores[c][int(r * len(city_stores[c]))]
        for c, r in zip(city, rng.random(len(orders)), strict=True)
    ]
    orders["store_id"] = np.where(away, other, home)
    orders["rider_id"] = 1 + rng.integers(N_RIDERS, size=len(orders))
    orders = orders.sort_values(["created_at", "order_id"]).reset_index(drop=True)
    orders["new_id"] = np.arange(1, len(orders) + 1)

    # Items: real baskets, generated quantity; price is the product's price.
    new_order = dict(zip(orders["order_id"], orders["new_id"], strict=True))
    items["order_id"] = items["order_id"].map(new_order)
    items["product_id"] = items["product_id"].map(product_rank)
    items = items.sort_values(["order_id", "add_to_cart_order"]).reset_index(drop=True)
    r = rng.random(len(items))
    items["qty"] = 1 + (r < 0.20).astype(int) + (r < 0.05).astype(int)
    items["unit_price"] = items["product_id"].map(price_of)
    line = (items["qty"] * items["unit_price"]).round(2)
    totals = line.groupby(items["order_id"]).sum().round(2)
    orders["total"] = orders["new_id"].map(totals).fillna(0.0).round(2)

    # Customers: created before their first order.
    first_order = orders.groupby("customer_id")["created_at"].min()
    cust["created_at"] = [
        t - timedelta(days=float(d))
        for t, d in zip(
            cust["customer_id"].map(first_order), rng.random(len(cust)) * 60, strict=True
        )
    ]
    cust["name"] = "customer_ic" + cust["user_id"].astype(str)
    cust["phone"] = [f"9{int(v):09d}" for v in rng.integers(0, 999_999_999, size=len(cust))]

    # Inventory (generated): popular products are almost always stocked.
    n_products = len(products_out)
    p_stock = np.where(np.arange(1, n_products + 1) <= 2000, 0.95, 0.30)
    stock_rows = []
    for store in range(1, N_STORES + 1):
        stocked = np.nonzero(rng.random(n_products) < p_stock)[0] + 1
        qty = rng.integers(0, 201, size=len(stocked))
        updated = rng.random(len(stocked)) * 2 * 86400
        out = rng.random(len(stocked)) < 0.005
        stock_rows.append(
            pd.DataFrame(
                {
                    "store_id": store,
                    "product_id": stocked,
                    "qty": np.where(out, 0, qty),
                    "reserved": 0,
                    "updated_at_s": np.where(out, rng.random(len(stocked)) * 14 * 60, updated),
                }
            )
        )
    stock = pd.concat(stock_rows, ignore_index=True)
    stock["updated_at"] = [as_of - timedelta(seconds=float(s)) for s in stock["updated_at_s"]]

    riders = pd.DataFrame(
        {
            "rider_id": range(1, N_RIDERS + 1),
            "store_id": [1 + (g % N_STORES) for g in range(1, N_RIDERS + 1)],
            "name": [f"rider_{g}" for g in range(1, N_RIDERS + 1)],
            "status": "idle",
        }
    )
    dow_check = orders["created_at"].map(lambda t: t.astimezone(LOCAL_TZ).weekday())
    provenance = {
        "users_total": int(len(users)),
        "users_kept": int(len(kept_users)),
        "orders_kept": int(len(orders)),
        "items_kept": int(len(items)),
        # Instacart does not document its order_dow convention; this is the share of
        # orders whose generated weekday equals order_dow under 0 = Sunday.
        "dow_match_sunday0": float(((dow_check + 1) % 7 == orders["order_dow"]).mean()),
        "same_day_inversions": int(
            (
                orders.sort_values(["user_id", "order_number"])
                .groupby("user_id")["created_at"]
                .diff()
                < pd.Timedelta(0)
            ).sum()
        ),
    }
    return {
        "categories": categories,
        "stores": stores,
        "products": products_out,
        "store_stock": stock,
        "customers": cust,
        "riders": riders,
        "orders": orders.rename(columns={"order_id": "instacart_order_id"}).rename(
            columns={"new_id": "order_id"}
        ),
        "order_items": items,
        "provenance": provenance,
    }


def populate(conn: psycopg.Connection, frames: dict) -> None:
    conn.execute("/* dpa:sys */ CREATE EXTENSION pg_stat_statements")
    conn.execute("/* dpa:sys */ CREATE EXTENSION hypopg")
    conn.execute("/* dpa:sys */ " + SCHEMA.read_text())
    _copy(conn, "categories", ["category_id", "name"], frames["categories"])
    _copy(conn, "stores", ["store_id", "name", "city", "lat", "lon"], frames["stores"])
    _copy(
        conn,
        "products",
        ["product_id", "sku", "name", "category_id", "brand", "price", "is_active", "created_at"],
        frames["products"],
    )
    _copy(
        conn,
        "store_stock",
        ["store_id", "product_id", "qty", "reserved", "updated_at"],
        frames["store_stock"],
    )
    _copy(
        conn,
        "customers",
        ["customer_id", "name", "phone", "city", "created_at"],
        frames["customers"],
    )
    _copy(conn, "riders", ["rider_id", "store_id", "name", "status"], frames["riders"])
    _copy(
        conn,
        "orders",
        [
            "order_id",
            "customer_id",
            "store_id",
            "status",
            "total",
            "payment_mode",
            "created_at",
            "delivered_at",
            "rider_id",
        ],
        frames["orders"],
    )
    _copy(
        conn, "order_items", ["order_id", "product_id", "qty", "unit_price"], frames["order_items"]
    )
    conn.execute(
        "/* dpa:sys */ SELECT setval(pg_get_serial_sequence('orders','order_id'), "
        "(SELECT max(order_id) FROM orders))"
    )


def report(conn: psycopg.Connection, as_of: datetime) -> dict:
    """Measured facts about the built data (on the live clone)."""

    def one(query: str, *params):
        return conn.execute("/* dpa:sys */ " + query, params or None).fetchone()[0]

    counts = {
        t: one(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(t)).as_string(conn))
        for t in TABLES
    }
    statuses = dict(
        conn.execute("/* dpa:sys */ SELECT status, count(*) FROM orders GROUP BY 1").fetchall()
    )
    per_order = conn.execute(
        "/* dpa:sys */ SELECT min(n), max(n), avg(n)::float8 FROM "
        "(SELECT count(*) n FROM order_items GROUP BY order_id) q"
    ).fetchone()
    return {
        "counts": counts,
        "statuses": statuses,
        "time_min": one("SELECT min(created_at) FROM orders").isoformat(),
        "time_max": one("SELECT max(created_at) FROM orders").isoformat(),
        "orders_last_24h": one(
            "SELECT count(*) FROM orders WHERE created_at >= %s::timestamptz - interval '24 hours'",
            as_of,
        ),
        "orders_last_30d": one(
            "SELECT count(*) FROM orders WHERE created_at >= %s::timestamptz - interval '30 days'",
            as_of,
        ),
        "delivered_yesterday": one(
            "SELECT count(*) FROM orders WHERE DATE(delivered_at) = %s::timestamptz::date - 1",
            as_of,
        ),
        "open_orders": one("SELECT count(*) FROM orders WHERE status IN ('placed','packing')"),
        "recent_stockouts": one(
            "SELECT count(*) FROM store_stock WHERE qty = 0 "
            "AND updated_at >= %s::timestamptz - interval '15 minutes'",
            as_of,
        ),
        "items_per_order": {"min": per_order[0], "max": per_order[1], "mean": per_order[2]},
        "product_top200_share": one(
            "SELECT avg((product_id <= 200)::int)::float8 FROM order_items"
        ),
        "customer_top_1pct_share": one(
            "SELECT sum(n)::float8 / (SELECT count(*) FROM orders) FROM "
            "(SELECT count(*) n FROM orders GROUP BY customer_id ORDER BY n DESC "
            "LIMIT (SELECT greatest(1, count(*) / 100) FROM customers)) q"
        ),
        "invalid_orders": one(
            "SELECT count(*) FROM orders "
            "WHERE (status = 'delivered') <> (delivered_at IS NOT NULL) "
            "OR delivered_at < created_at OR delivered_at > %s::timestamptz "
            "OR created_at > %s::timestamptz",
            as_of,
            as_of,
        ),
        "total_mismatches": one(
            "SELECT count(*) FROM orders o JOIN (SELECT order_id, sum(qty * unit_price) s "
            "FROM order_items GROUP BY order_id) i USING (order_id) WHERE o.total <> i.s"
        ),
        "order_id_time_inversions": one(
            "SELECT count(*) FROM (SELECT created_at < lag(created_at) OVER (ORDER BY order_id) "
            "AS inv FROM orders) q WHERE inv"
        ),
        "indexes": [
            r[0]
            for r in conn.execute(
                "/* dpa:sys */ SELECT indexname FROM pg_indexes "
                "WHERE schemaname='public' ORDER BY 1"
            )
        ],
        "size_bytes": one("SELECT pg_database_size(current_database())"),
    }


def checks(rep: dict, as_of: datetime, expected_users: int) -> dict[str, bool]:
    counts, statuses = rep["counts"], rep["statuses"]
    n = counts["orders"]
    expected_idx = {f"{t}_pkey" for t in TABLES} | {"products_sku_key"}
    return {
        "customers_near_expected": abs(counts["customers"] / expected_users - 1) <= 0.05,
        "products_all": counts["products"] == 49_688,
        "categories_aisles": counts["categories"] == 134,
        "statuses_all_five": set(statuses)
        == {"placed", "packing", "out_for_delivery", "delivered", "cancelled"},
        "delivered_share": statuses.get("delivered", 0) / n >= 0.9,
        "cancelled_share": 0.02 <= statuses.get("cancelled", 0) / n <= 0.04,
        "open_orders": rep["open_orders"] >= 50,
        "history_long": datetime.fromisoformat(rep["time_min"]) < as_of - timedelta(days=180),
        "nothing_after_as_of": datetime.fromisoformat(rep["time_max"]) <= as_of,
        "recent_activity": rep["orders_last_24h"] > 100 and rep["delivered_yesterday"] > 100,
        "stockouts": rep["recent_stockouts"] > 100,
        "baskets_nonempty": rep["items_per_order"]["min"] >= 1,
        "valid_orders": rep["invalid_orders"] == 0,
        "totals_match_items": rep["total_mismatches"] == 0,
        "order_id_chronological": rep["order_id_time_inversions"] == 0,
        "no_secondary_indexes": set(rep["indexes"]) == expected_idx,
    }


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True) or ROOT.parent / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw", type=Path, default=ROOT / "data/external/instacart/raw")
    parser.add_argument("--fraction", type=float, default=0.10, help="share of users kept")
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--golden", default="ic_golden")
    parser.add_argument("--live", default="ic_live")
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "data/instacart_seed_report.json")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for name in (args.golden, args.live):
        _check_target(name)
    if args.golden == args.live:
        raise SystemExit("golden and live must differ")
    started = time.perf_counter()
    as_of = latest_noon(datetime.now(UTC))
    sources = {name: _sha256(args.raw / name) for name in CSV_FILES}
    frames = build_frames(args.raw, args.fraction, args.seed, as_of)
    _LOG.info("frames built in %.0f s: %s", time.perf_counter() - started, frames["provenance"])

    maint = os.getenv("MAINT_DB", "postgres")
    with _connect(maint) as admin:
        for name in (args.live, args.golden):
            exists = admin.execute(
                "/* dpa:sys */ SELECT 1 FROM pg_database WHERE datname=%s", (name,)
            ).fetchone()
            if exists and not args.replace:
                raise SystemExit(f"Database {name} exists; pass --replace to rebuild it")
            _drop(admin, name)
        admin.execute(
            sql.SQL("/* dpa:sys */ CREATE DATABASE {}").format(sql.Identifier(args.golden))
        )
    with _connect(args.golden) as conn:
        populate(conn, frames)
        meta = {
            "as_of": as_of.isoformat(),
            "seed": str(args.seed),
            "seeded_at": datetime.now(UTC).isoformat(),
            "dataset": "instacart",
            "user_fraction": str(args.fraction),
            "generated": "calendar anchor, minutes, cities, stores, prices, quantities, "
            "payment, status lifecycle, riders, store_stock",
        }
        with conn.cursor() as cursor:
            cursor.executemany(
                "/* dpa:sys */ INSERT INTO meta (key, value) VALUES (%s, %s)", list(meta.items())
            )
        for table in TABLES:
            conn.execute(sql.SQL("/* dpa:sys */ VACUUM (ANALYZE) {}").format(sql.Identifier(table)))
        conn.execute("/* dpa:sys */ CHECKPOINT")
    with _connect(maint) as admin:
        admin.execute(
            sql.SQL("/* dpa:sys */ ALTER DATABASE {} ALLOW_CONNECTIONS false").format(
                sql.Identifier(args.golden)
            )
        )
        admin.execute(
            sql.SQL("/* dpa:sys */ CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(args.live), sql.Identifier(args.golden)
            )
        )
    with _connect(args.live) as conn:
        for table in TABLES:
            conn.execute(sql.SQL("/* dpa:sys */ ANALYZE {}").format(sql.Identifier(table)))
        rep = report(conn, as_of)
    expected_users = round(frames["provenance"]["users_total"] * args.fraction)
    rep_checks = checks(rep, as_of, expected_users)
    out = {
        "meta": {
            **meta,
            "golden": args.golden,
            "live": args.live,
            "sources_sha256": sources,
            "seconds": round(time.perf_counter() - started, 1),
        },
        "provenance": frames["provenance"],
        "report": rep,
        "checks": rep_checks,
    }
    args.out.write_text(json.dumps(out, indent=2, default=str) + "\n")
    failed = [k for k, ok in rep_checks.items() if not ok]
    _LOG.info("written %s; %s", args.out, "all checks passed" if not failed else f"FAILED {failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
