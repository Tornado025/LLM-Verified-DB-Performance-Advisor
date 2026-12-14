"""LLM provider smoke run: the pipeline's propose stage on every report shape.

For each shape this does what `pipeline.run_job` does before racing: sample
parameters on a fresh clone, EXPLAIN the report, then sample the provider until
plan saturation (K_MAX, PATIENCE) with every output through the safety screen
and the plan-signature filter. It records parse and safety outcomes, distinct
plans, tokens and wall time per call. Nothing is raced or applied.

    python scripts/llm_smoke.py --provider ollama --model qwen2.5-coder:7b

Output: experiments/results/llm_smoke_<provider>_<model>.json. Local models
only by default; a paid provider needs --allow-paid.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.catalog import get_catalog
from app.config import get_settings
from app.llm.base import SchemaContext, get_provider
from app.pg import connect
from app.plans import explain, signature_for
from app.propose import propose
from app.safety import check as safety_check
from app.sandbox import single_clone
from app.shapes import REPORT_SHAPES, load_as_of, render, sample_params

ROOT = Path(__file__).resolve().parents[2]
_LOG = logging.getLogger("llm_smoke")
PAID = {"openrouter"}


def _shapes() -> list:
    return list(REPORT_SHAPES.values()) if isinstance(REPORT_SHAPES, dict) else list(REPORT_SHAPES)


def _ollama_ps() -> str:
    try:
        return subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def run_shape(shape, settings, seed: int) -> dict:
    provider = get_provider(settings)
    timed: list[float] = []
    original = provider.suggest

    def suggest(*args, **kwargs):
        started = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            timed.append(time.perf_counter() - started)

    provider.suggest = suggest  # type: ignore[method-assign]
    with single_clone(settings) as name, connect(name) as conn:
        sampled = sample_params(shape, conn, np.random.default_rng(seed), load_as_of(conn))
        sql = render(shape, conn, sampled)
        plan = explain(conn, sql)
        catalog = replace(get_catalog(conn), original_sql=sql)
        started = time.perf_counter()
        result = propose(
            shape,
            sql,
            provider,
            lambda i: SchemaContext(
                catalog.tables, catalog.indexes, catalog.row_counts, json.dumps(plan), i
            ),
            lambda c: signature_for(c, sql, conn),
            lambda raw: safety_check(raw, catalog),
            k_max=settings.k_max,
            patience=settings.patience,
            job_id=f"smoke-{shape.id}",
        )
        seconds = time.perf_counter() - started
    calls = result.usage.get("calls", [])
    prompt_tokens = [c.get("prompt_tokens", 0) for c in calls if isinstance(c, dict)]
    return {
        "shape_id": shape.id,
        "samples": result.samples,
        "saturated": result.saturated,
        "distinct_plan_curve": result.distinct_plan_curve,
        "kept": dict(Counter(c.kind for c in result.kept)),
        "kept_sql": [{"kind": c.kind, "sql": c.sql} for c in result.kept],
        "rejected": dict(Counter(str(r.get("status")) for r in result.rejected)),
        "rejected_reasons": [
            {k: r.get(k) for k in ("status", "reason", "kind")} for r in result.rejected
        ],
        "prompt_tokens": result.usage.get("prompt_tokens", 0),
        "completion_tokens": result.usage.get("completion_tokens", 0),
        "max_prompt_tokens_per_call": max(prompt_tokens, default=None),
        "seconds": seconds,
        "seconds_per_call": timed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--provider", default="ollama")
    parser.add_argument("--model", required=True)
    parser.add_argument("--seed", type=int, default=1234)
    parser.add_argument("--shapes", default="", help="comma-separated shape ids (default all)")
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    if args.provider in PAID and not args.allow_paid:
        parser.error(f"{args.provider} may cost money; pass --allow-paid")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # keys can sit in request URLs
    model_field = {"ollama": "ollama_model", "gemini": "gemini_model"}.get(args.provider)
    extra = {model_field: args.model} if model_field else {}
    settings = replace(get_settings(), llm_provider=args.provider, **extra)
    wanted = set(filter(None, args.shapes.split(",")))
    shapes = [s for s in _shapes() if not wanted or s.id in wanted]
    safe_model = re.sub(r"[^A-Za-z0-9._-]+", "_", args.model)
    out = args.out or ROOT / f"experiments/results/llm_smoke_{args.provider}_{safe_model}.json"
    report = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "provider": args.provider,
            "model": args.model,
            "seed": args.seed,
            "k_max": settings.k_max,
            "patience": settings.patience,
            "temperature": settings.openrouter_temperature,
            "note": "provider sampling is not seeded; repeated runs differ",
        },
        "shapes": [],
    }
    for shape in shapes:
        try:
            entry = run_shape(shape, settings, args.seed)
        except Exception as exc:  # a smoke run reports failures instead of stopping
            _LOG.exception("shape %s failed", shape.id)
            entry = {"shape_id": shape.id, "error": f"{type(exc).__name__}: {exc}"[:300]}
        report["shapes"].append(entry)
        _LOG.info(
            "%s: samples %s saturated %s kept %s rejected %s (%.0f s)",
            shape.id,
            entry.get("samples"),
            entry.get("saturated"),
            entry.get("kept"),
            entry.get("rejected"),
            entry.get("seconds", 0.0),
        )
        out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    report["meta"]["ollama_ps"] = _ollama_ps() if args.provider == "ollama" else None
    out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("written to %s", out)


if __name__ == "__main__":
    main()
