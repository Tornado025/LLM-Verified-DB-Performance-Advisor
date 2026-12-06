"""Download one state's Agmarknet variety-wise price history to resumable CSV parts.

Data: data.gov.in resource 35985678-0d79-46b4-9ed6-6f13308a1d24 ("Variety-wise
Daily Market Prices Data of Commodity", Ministry of Agriculture and Farmers
Welfare; Government Open Data Licence - India). Needs AGMARKNET_API_KEY (.env).

Output: <out-dir>/<state>/part-<offset>.csv.gz, one file per API page, plus
manifest.json with the total, page size and per-part row counts/SHA-256. Pages
already on disk are skipped, so an interrupted run resumes where it stopped.
Large data must stay outside OneDrive (project rule); the default is
~/data/agmarknet, overridable with AGMARKNET_DATA_DIR or --out-dir.

Known defect, measured 2026-12-06: the API does not return rows in a stable
order between calls, so offset paging duplicates some rows and misses others
(Karnataka: 262,938 cross-page duplicates, about 6.5% of the total, with the
same number of source rows never fetched). Deduplication removes the
duplicates but cannot recover the missed rows. Use this script only for a
quick profile; for a complete copy use `agmarknet_download_partitioned.py`,
which partitions by district and commodity and checks every partition's total.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from dotenv import find_dotenv, load_dotenv

RESOURCE_ID = "35985678-0d79-46b4-9ed6-6f13308a1d24"
BASE_URL = "https://api.data.gov.in/resource/"
COLUMNS = (
    "Arrival_Date",
    "Commodity",
    "Commodity_Code",
    "District",
    "Grade",
    "Market",
    "Max_Price",
    "Min_Price",
    "Modal_Price",
    "State",
    "Variety",
)
_LOG = logging.getLogger("agmarknet_download")


def fetch_page(client: httpx.Client, key: str, state: str, offset: int, limit: int) -> dict:
    """Fetch one page, retrying with exponential backoff; raise after 6 failures."""
    params = {
        "api-key": key,
        "format": "json",
        "limit": str(limit),
        "offset": str(offset),
        "filters[State]": state,
    }
    for attempt in range(6):
        try:
            response = client.get(BASE_URL + RESOURCE_ID, params=params, timeout=180)
            if response.status_code == 200:
                data = response.json()  # raises on truncated bodies
                if isinstance(data.get("records"), list):
                    return data
            _LOG.warning("offset %d: HTTP %s", offset, response.status_code)
        except (httpx.HTTPError, ValueError) as exc:
            _LOG.warning("offset %d: %s", offset, type(exc).__name__)
        time.sleep(min(120, 3 * 2**attempt))
    raise RuntimeError(f"Failed repeatedly at offset {offset}")


def write_part(path: Path, records: list[dict]) -> str:
    """Write records as gzip CSV atomically; return the SHA-256 of the bytes."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    for record in records:
        writer.writerow([record.get(column, "") for column in COLUMNS])
    payload = gzip.compress(buffer.getvalue().encode("utf-8"), mtime=0)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)
    return hashlib.sha256(payload).hexdigest()


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default="Karnataka")
    parser.add_argument("--page-size", type=int, default=5000)
    parser.add_argument("--max-pages", type=int, default=0, help="0 = all pages")
    parser.add_argument("--sleep", type=float, default=0.5)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(os.getenv("AGMARKNET_DATA_DIR", str(Path.home() / "data/agmarknet"))),
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx logs full request URLs, which contain the API key: keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    key = os.getenv("AGMARKNET_API_KEY", "")
    if not key:
        parser.error("AGMARKNET_API_KEY is not set (add it to .env)")
    if not 1 <= args.page_size <= 5000:
        parser.error("--page-size must be 1..5000 (larger pages are truncated by the API)")
    folder = args.out_dir / args.state.replace(" ", "_")
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    parts: dict[str, dict] = manifest.get("parts", {})
    started = time.perf_counter()
    with httpx.Client(headers={"User-Agent": "research-data-downloader"}) as client:
        head = fetch_page(client, key, args.state, 0, 1)
        total = int(head["total"])
        offsets = list(range(0, total, args.page_size))
        if args.max_pages:
            offsets = offsets[: args.max_pages]
        _LOG.info("%s: %d rows, %d pages of %d", args.state, total, len(offsets), args.page_size)
        for index, offset in enumerate(offsets, 1):
            name = f"part-{offset:09d}.csv.gz"
            if name in parts and (folder / name).exists():
                continue
            page = fetch_page(client, key, args.state, offset, args.page_size)
            records = page["records"]
            digest = write_part(folder / name, records)
            parts[name] = {"offset": offset, "rows": len(records), "sha256": digest}
            manifest = {
                "resource_id": RESOURCE_ID,
                "title": head.get("title"),
                "source_updated": head.get("updated_date"),
                "licence": "Government Open Data Licence - India (GODL)",
                "state": args.state,
                "total_at_start": total,
                "page_size": args.page_size,
                "columns": list(COLUMNS),
                "parts": dict(sorted(parts.items())),
                "rows_downloaded": sum(p["rows"] for p in parts.values()),
                "updated_at": datetime.now(UTC).isoformat(),
            }
            manifest_path.write_text(json.dumps(manifest, indent=1))
            if index % 20 == 0:
                rate = index / max(1e-9, time.perf_counter() - started)
                _LOG.info(
                    "%d/%d pages, %d rows, about %.0f min left",
                    index,
                    len(offsets),
                    manifest["rows_downloaded"],
                    (len(offsets) - index) / max(rate, 1e-9) / 60,
                )
            time.sleep(args.sleep)
    _LOG.info("done: %s", manifest_path)


if __name__ == "__main__":
    main()
