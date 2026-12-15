"""LLM provider smoke run: the pipeline's propose stage on every report shape.

For each shape this does what `pipeline.run_job` does before racing: sample
parameters on a fresh clone, EXPLAIN the report, then sample the provider until
plan saturation (K_MAX, PATIENCE) with every output through the safety screen
and the plan-signature filter. It records parse and safety outcomes, distinct
plans, tokens and wall time per call. Nothing is raced or applied.

    python scripts/llm_smoke.py --provider ollama --model qwen2.5-coder:7b

Output: experiments/results/llm_smoke_<provider>_<model>.json. Local models
only by default; a paid provider needs --allow-paid.

Manual mode, for a model reached only through a chat app (exploratory, not an
API run): --export-prompts DIR writes each prompt the pipeline would send
(<shape>_s<i>.prompt.txt); a person pastes each into a fresh chat and saves the
answer as <shape>_s<i>.reply.txt; then --provider manual --manual-dir DIR runs
the same propose stage on those replies. Model, temperature and the app's own
instructions are not controlled, so record the app, model and date in --model.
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
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.catalog import get_catalog
from app.config import get_settings
from app.errors import LLMError
from app.llm.base import SchemaContext, SuggestResult, get_provider, parse_candidates
from app.llm.prompts import SYSTEM
from app.llm.prompts import render as render_prompt
from app.pg import connect
from app.plans import explain, signature_for
from app.propose import propose
from app.safety import check as safety_check
from app.sandbox import single_clone
from app.shapes import REPORT_SHAPES, load_as_of, render, sample_params

ROOT = Path(__file__).resolve().parents[2]
_LOG = logging.getLogger("llm_smoke")
PAID = {"openrouter", "opencode"}


class BudgetStop(BaseException):  # noqa: N818 - BaseException so propose() cannot swallow it
    """A usage meter reached its limit: stop the whole run cleanly."""


def _interrupted(entry: dict) -> bool:
    """A shape that errored or lost provider calls is rerun on --resume."""
    return "error" in entry or "provider_error" in (entry.get("rejected") or {})


def budget_check(
    settings, stop_weekly: float, stop_rolling: float, poll_s: float = 300.0
) -> Callable[[], dict]:
    """Before each OpenCode call, read the plan's meters.

    The weekly meter is the budget: at stop_weekly the run stops for good. The 5-hour
    meter refills, so at stop_rolling the call waits until it has dropped again.
    """
    from app.llm.opencode import usage_meters

    def check() -> dict:
        failures = 0
        while True:
            try:
                meters = usage_meters(settings)
            except LLMError:
                # No meter, no spending: wait out a network blip, then stop cleanly.
                failures += 1
                if failures > 30:
                    raise BudgetStop("usage meters unreachable for 30 minutes") from None
                _LOG.warning("usage meters unreachable (%d): retrying in 60 s", failures)
                time.sleep(60)
                continue
            if meters["weekly"] >= stop_weekly:
                raise BudgetStop(f"usage meters {meters} reached the weekly limit")
            if meters["rolling"] < stop_rolling:
                return meters
            _LOG.warning("5-hour meter at %s%%: waiting %.0f s", meters["rolling"], poll_s)
            time.sleep(poll_s)

    return check


def _shapes() -> list:
    return list(REPORT_SHAPES.values()) if isinstance(REPORT_SHAPES, dict) else list(REPORT_SHAPES)


def _ollama_ps() -> str:
    try:
        return subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


class ManualProvider:
    """Replies pasted from a chat app: <dir>/<shape>_s<i>.reply.txt."""

    name = "manual"

    def __init__(self, folder: Path, label: str) -> None:
        self.folder, self.label = folder, label

    def suggest(self, shape, ctx, sample_idx: int, rendered_sql: str) -> SuggestResult:
        reply = self.folder / f"{shape.id}_s{sample_idx}.reply.txt"
        if not reply.exists():
            raise LLMError("no reply file")
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "cost": None, "model": self.label}
        return SuggestResult(parse_candidates(reply.read_text()), usage)


def prompt_text(shape, ctx: SchemaContext, sample_idx: int, sql: str) -> str:
    """The pipeline's system and user messages as one block to paste into a chat."""
    return (
        "SYSTEM INSTRUCTIONS\n\n"
        + SYSTEM
        + "\n\nTASK\n\n"
        + render_prompt(shape, ctx, sample_idx, sql)
        + "\n"
    )


def export_prompts(shapes, settings, seed: int, samples: int, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    combined = []
    for shape in shapes:
        with single_clone(settings) as name, connect(name) as conn:
            sampled = sample_params(shape, conn, np.random.default_rng(seed), load_as_of(conn))
            sql = render(shape, conn, sampled)
            plan = explain(conn, sql)
            catalog = replace(get_catalog(conn), original_sql=sql)
        for i in range(samples):
            ctx = SchemaContext(
                catalog.tables, catalog.indexes, catalog.row_counts, json.dumps(plan), i
            )
            text = prompt_text(shape, ctx, i, sql)
            (folder / f"{shape.id}_s{i}.prompt.txt").write_text(text)
            combined.append(f"===== {shape.id}_s{i} =====\n\n{text}")
    (folder / "ALL_PROMPTS.txt").write_text("\n\n".join(combined))
    _LOG.info("%d prompts written to %s", len(combined), folder)


def run_shape(
    shape,
    settings,
    seed: int,
    min_interval: float = 0.0,
    provider: Any = None,
    before_call: Callable[[], Any] | None = None,
) -> dict:
    provider = provider or get_provider(settings)
    timed: list[float] = []
    _last = [0.0]
    original = provider.suggest

    def suggest(*args, **kwargs):
        # Free API tiers limit requests per minute: keep calls at least
        # min_interval apart (a JSON-repair retry inside one call is extra).
        if timed and min_interval > 0:
            wait = min_interval - (time.perf_counter() - _last[0])
            if wait > 0:
                time.sleep(wait)
        if before_call:
            before_call()
        _last[0] = started = time.perf_counter()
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
    parser.add_argument(
        "--min-interval", type=float, default=0.0, help="seconds between requests (rate limits)"
    )
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--export-prompts", type=Path, default=None, metavar="DIR")
    parser.add_argument("--samples", type=int, default=2, help="prompts per shape to export")
    parser.add_argument("--manual-dir", type=Path, default=None)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="keep finished shapes in the output file; rerun those that failed or were cut off",
    )
    parser.add_argument(
        "--stop-weekly", type=float, default=90.0, help="OpenCode: stop at this weekly meter %%"
    )
    parser.add_argument(
        "--stop-rolling", type=float, default=95.0, help="OpenCode: stop at this 5-hour meter %%"
    )
    args = parser.parse_args()
    if args.provider in PAID and not args.allow_paid:
        parser.error(f"{args.provider} may cost money; pass --allow-paid")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # keys can sit in request URLs
    wanted = set(filter(None, args.shapes.split(",")))
    shapes = [s for s in _shapes() if not wanted or s.id in wanted]
    manual = None
    if args.export_prompts or args.provider == "manual":
        settings = replace(get_settings(), llm_provider="mock")
        if args.export_prompts:
            export_prompts(shapes, settings, args.seed, args.samples, args.export_prompts)
            return
        if not args.manual_dir:
            parser.error("--provider manual needs --manual-dir")
        manual = ManualProvider(args.manual_dir, args.model)
        replies = {p.name.rsplit("_s", 1)[0] for p in args.manual_dir.glob("*_s*.reply.txt")}
        shapes = [s for s in shapes if s.id in replies]
        counts = [len(list(args.manual_dir.glob(f"{s.id}_s*.reply.txt"))) for s in shapes]
        settings = replace(settings, k_max=max(counts, default=1))
    else:
        model_field = {
            "ollama": "ollama_model",
            "gemini": "gemini_model",
            "opencode": "opencode_model",
        }.get(args.provider)
        extra = {model_field: args.model} if model_field else {}
        settings = replace(get_settings(), llm_provider=args.provider, **extra)
    safe_model = re.sub(r"[^A-Za-z0-9._-]+", "_", args.model)
    out = args.out or ROOT / f"experiments/results/llm_smoke_{args.provider}_{safe_model}.json"
    report = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "provider": args.provider,
            "model": args.model,
            "golden_db": settings.golden_db,
            "seed": args.seed,
            "k_max": settings.k_max,
            "patience": settings.patience,
            "temperature": settings.openrouter_temperature,
            "max_tokens": settings.llm_max_tokens,
            "timeout_s": settings.llm_timeout_s,
            "min_interval_s": args.min_interval,
            "note": "provider sampling is not seeded; repeated runs differ",
        },
        "shapes": [],
    }
    if args.resume and out.exists():
        previous = json.loads(out.read_text())
        done = [s for s in previous["shapes"] if not _interrupted(s)]
        names = {s["shape_id"] for s in done}
        report["meta"] = previous["meta"] | {
            "resumed": previous["meta"].get("resumed", [])
            + [
                {
                    "at": report["meta"]["created_at"],
                    "rerun": [s.id for s in shapes if s.id not in names],
                }
            ]
        }
        report["shapes"] = done
        shapes = [s for s in shapes if s.id not in names]
    check = None
    if args.provider == "opencode":
        check = budget_check(settings, args.stop_weekly, args.stop_rolling)
        report["meta"] |= {"stop_weekly": args.stop_weekly, "stop_rolling": args.stop_rolling}
        report["meta"].setdefault("meters_before", check())
    for shape in shapes:
        try:
            entry = run_shape(shape, settings, args.seed, args.min_interval, manual, check)
        except BudgetStop as stop:
            _LOG.warning("stopping before %s: %s", shape.id, stop)
            report["meta"]["stopped"] = f"before or during {shape.id}: {stop}"
            break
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
    report["shapes"].sort(key=lambda s: [x.id for x in _shapes()].index(s["shape_id"]))
    report["meta"]["ollama_ps"] = _ollama_ps() if args.provider == "ollama" else None
    if check:
        try:
            report["meta"]["meters_after"] = check()
        except BudgetStop as stop:
            report["meta"]["meters_after"] = str(stop)
    out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    _LOG.info("written to %s", out)


if __name__ == "__main__":
    main()
