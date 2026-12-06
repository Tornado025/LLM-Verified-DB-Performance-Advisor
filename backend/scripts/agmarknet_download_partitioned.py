"""Download one state's Agmarknet history by (district, commodity) partitions.

Why not plain offset paging (`agmarknet_download.py`): the data.gov.in API does
not return rows in a stable order between calls. On 2026-12-06 the same offset
returned entirely different rows a few minutes apart, and an offset-paged
download of Karnataka held 262,938 cross-page duplicate rows, with the source's
own rows missing in their place. Paging over an unstable order gives
duplicates and gaps together, so it cannot give a complete copy.

This script partitions the state by district and commodity code, so most
partitions fit in one API response (a single response is one consistent
snapshot). A partition larger than one page is paged with a sort on
Arrival_Date and the pass is repeated, taking the union, until the number of
distinct rows reaches the partition's total or stops growing. Every partition
records its total, its distinct rows, the passes used and any duplicates seen
inside a single response (evidence of duplicates in the source itself).

Partition values come from an earlier download (`--seed-dir`, the offset-paged
copy). Coverage is checked, not assumed: each district's commodity totals must
add up to the district total, and the district totals to the state total. Any
shortfall is reported in the manifest as unaccounted rows.

Output: <out-dir>/<State>_partitioned/<district>__<code>.csv.gz plus a
manifest.json compatible with `agmarknet_load.py --data-dir`. Finished
partitions are skipped, so the run can be stopped and resumed at any point.
The API key goes in the request URL: httpx request logging is silenced.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import logging
import os
import re
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
from agmarknet_download import BASE_URL, COLUMNS, RESOURCE_ID, write_part
from dotenv import find_dotenv, load_dotenv

_LOG = logging.getLogger("agmarknet_download_partitioned")
PAGE = 5000
MAX_PASSES = 6
ZERO_RECHECKS = 3
ATTEMPTS = 10  # backoff up to 5 min: the server has gateway-timeout spells


def _line(record: dict) -> str:
    buffer = io.StringIO()
    csv.writer(buffer).writerow([record.get(column, "") for column in COLUMNS])
    return buffer.getvalue().rstrip("\r\n")


class Api:
    """Small client: retries with backoff, never logs the key."""

    def __init__(self, key: str, state: str, sleep: float):
        self.key, self.state, self.sleep = key, state, sleep
        self.client = httpx.Client(headers={"User-Agent": "research-data-downloader"})
        self.requests = 0

    def get(self, filters: dict, offset: int = 0, limit: int = PAGE, sort: bool = False) -> dict:
        params = {
            "api-key": self.key,
            "format": "json",
            "limit": str(limit),
            "offset": str(offset),
            "filters[State]": self.state,
        }
        params |= {f"filters[{name}]": value for name, value in filters.items()}
        if sort:
            params["sort[Arrival_Date]"] = "asc"
        for attempt in range(ATTEMPTS):
            try:
                response = self.client.get(BASE_URL + RESOURCE_ID, params=params, timeout=180)
                self.requests += 1
                if response.status_code == 200:
                    data = response.json()
                    if isinstance(data.get("records"), list) and "total" in data:
                        time.sleep(self.sleep)
                        return data
                _LOG.warning("%s offset %d: HTTP %s", filters, offset, response.status_code)
            except (httpx.HTTPError, ValueError) as exc:
                _LOG.warning("%s offset %d: %s", filters, offset, type(exc).__name__)
            time.sleep(min(300, 2**attempt))
        raise RuntimeError(f"Failed repeatedly for {filters} at offset {offset}")

    def total(self, filters: dict) -> int:
        for _ in range(ZERO_RECHECKS):
            value = int(self.get(filters, limit=1)["total"])
            if value:
                return value
            time.sleep(5)
        return 0


def fetch_partition(api: Api, filters: dict) -> dict:
    """All distinct rows of one partition, with completeness evidence."""
    first = api.get(filters)
    total = int(first["total"])
    # The server sometimes answers total 0 for a partition that has rows (seen
    # 2026-12-06 for 14 partitions and one district): ask again before trusting it.
    for _ in range(ZERO_RECHECKS):
        if total:
            break
        time.sleep(5)
        first = api.get(filters)
        total = int(first["total"])
    response_dups = 0
    lines = [_line(r) for r in first["records"]]
    response_dups += len(lines) - len(set(lines))
    rows = set(lines)
    passes = 1
    if total > PAGE:
        rows = set()
        passes = 0
        while passes < MAX_PASSES:
            passes += 1
            before = len(rows)
            for offset in range(0, total, PAGE):
                page = [_line(r) for r in api.get(filters, offset=offset, sort=True)["records"]]
                response_dups += len(page) - len(set(page))
                rows.update(page)
            if len(rows) >= total or (passes > 1 and len(rows) == before):
                break
    return {
        "rows": rows,
        "total": total,
        "passes": passes,
        "response_duplicates": response_dups,
    }


def _seed_partitions(seed_dir: Path) -> dict[str, set[str]]:
    """District -> commodity codes seen in an earlier download."""
    found: dict[str, set[str]] = {}
    for path in sorted(seed_dir.glob("part-*.csv.gz")):
        with gzip.open(path, "rt", newline="") as handle:
            for record in csv.DictReader(handle):
                found.setdefault(record["District"], set()).add(record["Commodity_Code"])
    return found


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state", default="Karnataka")
    default_root = Path(os.getenv("AGMARKNET_DATA_DIR", Path.home() / "data/agmarknet"))
    parser.add_argument("--out-dir", type=Path, default=default_root)
    parser.add_argument("--seed-dir", type=Path, default=None)
    parser.add_argument("--sleep", type=float, default=0.5)
    parser.add_argument("--max-partitions", type=int, default=0, help="stop early (smoke test)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx logs full request URLs, which contain the API key: keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_dotenv(find_dotenv(usecwd=True))
    key = os.getenv("AGMARKNET_API_KEY", "")
    if not key:
        parser.error("AGMARKNET_API_KEY is not set (add it to .env)")

    state_slug = args.state.replace(" ", "_")
    seed_dir = args.seed_dir or args.out_dir / state_slug
    folder = args.out_dir / f"{state_slug}_partitioned"
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    parts: dict[str, dict] = manifest.get("parts", {})
    districts: dict[str, dict] = manifest.get("districts", {})

    api = Api(key, args.state, args.sleep)
    head = api.get({}, limit=1)
    state_total = int(head["total"])
    seeds = _seed_partitions(seed_dir)
    _LOG.info("%s: %d rows; %d districts in seed", args.state, state_total, len(seeds))

    def save() -> None:
        body = {
            "resource_id": RESOURCE_ID,
            "title": head.get("title"),
            "source_updated": head.get("updated_date"),
            "licence": "Government Open Data Licence - India (GODL)",
            "state": args.state,
            "method": "partitioned by district x commodity code; sorted, repeated passes",
            "total_at_start": state_total,
            "columns": list(COLUMNS),
            "districts": dict(sorted(districts.items())),
            "parts": dict(sorted(parts.items())),
            "rows_downloaded": sum(p["rows"] for p in parts.values()),
            "partitions_short": sorted(n for n, p in parts.items() if p["rows"] < p["total"]),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        temporary = manifest_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(body, indent=1))
        os.replace(temporary, manifest_path)

    started = time.perf_counter()
    done_now = 0
    failed: list[str] = []
    plan = [(d, c) for d in sorted(seeds) for c in sorted(seeds[d], key=lambda x: (len(x), x))]
    for index, (district, code) in enumerate(plan, 1):
        if district not in districts or not districts[district]["total"]:
            codes = districts.get(district, {}).get("codes", {})
            districts[district] = {"total": api.total({"District": district}), "codes": codes}
        name = f"{_slug(district)}__{_slug(code)}.csv.gz"
        if name in parts and parts[name]["total"] and (folder / name).exists():
            continue
        if args.max_partitions and done_now >= args.max_partitions:
            break
        try:
            got = fetch_partition(api, {"District": district, "Commodity_Code": code})
        except RuntimeError as exc:
            # A partition that keeps failing is set aside; a later run retries it.
            _LOG.warning("skipped for now: %s", exc)
            failed.append(name)
            continue
        records = [dict(zip(COLUMNS, row, strict=True)) for row in csv.reader(sorted(got["rows"]))]
        digest = write_part(folder / name, records)
        parts[name] = {
            "district": district,
            "commodity_code": code,
            "rows": len(records),
            "total": got["total"],
            "passes": got["passes"],
            "response_duplicates": got["response_duplicates"],
            "sha256": digest,
        }
        districts[district]["codes"][code] = got["total"]
        done_now += 1
        save()
        if done_now % 25 == 0:
            rate = done_now / max(1e-9, time.perf_counter() - started)
            _LOG.info(
                "%d/%d partitions, %d rows, about %.0f min left",
                index,
                len(plan),
                sum(p["rows"] for p in parts.values()),
                (len(plan) - index) / max(rate, 1e-9) / 60,
            )

    complete = all(f"{_slug(d)}__{_slug(c)}.csv.gz" in parts for d, c in plan)
    if complete:
        coverage = {d: info["total"] - sum(info["codes"].values()) for d, info in districts.items()}
        unaccounted = {d: gap for d, gap in coverage.items() if gap}
        short = Counter()
        for p in parts.values():
            short["rows_missing_after_passes"] += p["total"] - p["rows"]
            short["response_duplicates"] += p["response_duplicates"]
        manifest = json.loads(manifest_path.read_text())
        manifest["coverage"] = {
            "state_total": state_total,
            "district_totals_sum": sum(info["total"] for info in districts.values()),
            "partition_totals_sum": sum(p["total"] for p in parts.values()),
            "unaccounted_by_district": unaccounted,
            **short,
        }
        manifest_path.write_text(json.dumps(manifest, indent=1))
        summary = {k: v for k, v in manifest["coverage"].items() if k != "unaccounted_by_district"}
        _LOG.info("coverage: %s", summary)
    if failed:
        _LOG.warning("%d partitions failed; run again to retry them: %s", len(failed), failed)
    _LOG.info("done (%d requests): %s", api.requests, manifest_path)


if __name__ == "__main__":
    main()
