"""Profile the data.gov.in Agmarknet variety-wise price dataset before using it.

Goal: decide, with evidence, whether Agmarknet can be a second experimental
domain. This script answers "what is actually in the data" (size, historical
coverage, columns, missing values, duplicates, price anomalies) from a uniform
random sample of record offsets. It does not load PostgreSQL; see
agmarknet_load.py for that once a full download is available.

Access: https://api.data.gov.in/resource/<RESOURCE_ID>. Set AGMARKNET_API_KEY
(or pass --api-key). The public sample key documented by data.gov.in returns at
most 10 records per request; a free personal key raises that limit. Requests
are rate-limited by --sleep to stay polite to a public government service.

Output: JSON with the request log summary, the sample size, the seed and every
statistic, so each number in the paper traces back to a logged run.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import numpy as np
from dotenv import find_dotenv, load_dotenv

RESOURCE_ID = "35985678-0d79-46b4-9ed6-6f13308a1d24"  # Variety-wise Daily Market Prices
BASE_URL = "https://api.data.gov.in/resource/"
PRICE_FIELDS = ("Min_Price", "Max_Price", "Modal_Price")
TEXT_FIELDS = ("State", "District", "Market", "Commodity", "Variety", "Grade", "Commodity_Code")
_LOG = logging.getLogger("agmarknet_profile")


def fetch(client: httpx.Client, key: str, state: str | None, offset: int, limit: int) -> dict:
    """One API page; retries transient failures with backoff."""
    params = {"api-key": key, "format": "json", "limit": str(limit), "offset": str(offset)}
    if state:
        params["filters[State]"] = state
    for attempt in range(5):
        try:
            response = client.get(BASE_URL + RESOURCE_ID, params=params, timeout=60)
            if response.status_code == 200:
                return response.json()
            _LOG.warning("HTTP %s at offset %s", response.status_code, offset)
        except (httpx.HTTPError, ValueError) as exc:
            _LOG.warning("request failed at offset %s: %s", offset, type(exc).__name__)
        time.sleep(2**attempt)
    raise RuntimeError(f"Giving up at offset {offset}")


def parse_date(value: str | None) -> date | None:
    """Arrival_Date is dd/mm/yyyy text in this resource."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def parse_price(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def profile(records: list[dict]) -> dict:
    """Coverage, completeness and plausibility statistics of sampled rows."""
    n = len(records)
    dates = [parse_date(r.get("Arrival_Date")) for r in records]
    valid_dates = sorted(d for d in dates if d)
    prices = {f: [parse_price(r.get(f)) for r in records] for f in PRICE_FIELDS}
    missing = {
        f: sum(1 for r in records if r.get(f) in (None, "", "NA", "NR"))
        for f in TEXT_FIELDS + PRICE_FIELDS + ("Arrival_Date",)
    }
    triples = [
        (lo, hi, mo)
        for lo, hi, mo in zip(*(prices[f] for f in PRICE_FIELDS), strict=True)
        if None not in (lo, hi, mo)
    ]
    modal = np.array([mo for _, _, mo in triples]) if triples else np.zeros(0)
    keys = Counter(
        tuple(r.get(f) for f in ("Arrival_Date", "Market", "Commodity", "Variety", "Grade"))
        for r in records
    )
    by_year = Counter(d.year for d in valid_dates)
    return {
        "sampled_rows": n,
        "columns": sorted({k for r in records for k in r}),
        "date_min": valid_dates[0].isoformat() if valid_dates else None,
        "date_max": valid_dates[-1].isoformat() if valid_dates else None,
        "rows_by_year": dict(sorted(by_year.items())),
        "unparseable_dates": sum(1 for d in dates if d is None),
        "missing_by_field": missing,
        "zero_or_negative_modal": int(np.sum(modal <= 0)) if modal.size else 0,
        "min_gt_max": sum(1 for lo, hi, _ in triples if lo > hi),
        "modal_outside_min_max": sum(1 for lo, hi, mo in triples if not lo <= mo <= hi),
        "modal_price_quantiles_rs_per_quintal": (
            {q: float(np.quantile(modal, q)) for q in (0.0, 0.01, 0.5, 0.99, 1.0)}
            if modal.size
            else {}
        ),
        "duplicate_sample_keys": sum(c - 1 for c in keys.values() if c > 1),
        "distinct_in_sample": {
            f: len({r.get(f) for r in records}) for f in ("District", "Market", "Commodity")
        },
        "top_commodities": Counter(r.get("Commodity") for r in records).most_common(15),
        "top_markets": Counter(r.get("Market") for r in records).most_common(15),
    }


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-key", default=os.getenv("AGMARKNET_API_KEY", ""))
    parser.add_argument("--state", default="Karnataka")
    parser.add_argument("--pages", type=int, default=200, help="random pages to sample")
    parser.add_argument("--page-size", type=int, default=10)
    parser.add_argument("--seed", type=int, default=20261206)
    parser.add_argument("--sleep", type=float, default=0.5)
    parser.add_argument(
        "--out", type=Path, default=Path("../experiments/results/agmarknet_profile.json")
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # httpx logs full request URLs, which contain the API key: keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not args.api_key:
        parser.error("Set AGMARKNET_API_KEY or pass --api-key")
    rng = np.random.default_rng(args.seed)
    started = time.perf_counter()
    records: list[dict] = []
    with httpx.Client(headers={"User-Agent": "research-data-profiler"}) as client:
        head = fetch(client, args.api_key, args.state, 0, 1)
        total_state = int(head.get("total", 0))
        total_all = int(fetch(client, args.api_key, None, 0, 1).get("total", 0))
        fields = [f.get("id") for f in head.get("field", [])]
        if total_state < 1:
            raise SystemExit(f"No records for state {args.state!r}")
        offsets = sorted(
            int(x)
            for x in rng.choice(
                max(1, total_state - args.page_size),
                size=min(args.pages, total_state),
                replace=False,
            )
        )
        failed_at: int | None = None
        pages_done = 0
        for i, offset in enumerate(offsets, 1):
            try:
                page = fetch(client, args.api_key, args.state, offset, args.page_size)
            except RuntimeError:
                # Keep what was sampled; the output records the early stop.
                failed_at = offset
                _LOG.error("API stopped responding at page %d; saving partial sample", i)
                break
            pages_done = i
            records.extend(page.get("records", []))
            if i % 25 == 0:
                _LOG.info("%d/%d pages, %d rows", i, len(offsets), len(records))
            time.sleep(args.sleep)
    result = {
        "meta": {
            "resource_id": RESOURCE_ID,
            "title": head.get("title"),
            "source_org": head.get("org"),
            "source_updated": head.get("updated_date"),
            "state_filter": args.state,
            "total_records_all_states": total_all,
            "total_records_state": total_state,
            "api_fields": fields,
            "pages_planned": len(offsets),
            "pages_completed": pages_done,
            "stopped_early_at_offset": failed_at,
            "page_size": args.page_size,
            "seed": args.seed,
            "sampling": "uniform random page offsets without replacement; rows within a "
            "page are consecutive in API order, so the sample is clustered by page",
            "created_at": datetime.now(UTC).isoformat(),
            "seconds": time.perf_counter() - started,
        },
        "profile": profile(records),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, default=str) + "\n")
    _LOG.info("wrote %s (%d rows)", args.out, len(records))


if __name__ == "__main__":
    main()
