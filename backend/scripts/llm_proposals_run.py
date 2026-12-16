"""Race and guard the models' screened proposals on one domain (M10, RQ1 and RQ5).

Reads every `llm_smoke_*{suffix}.json` that carries a `screen` section (written by
`llm_screen.py`). All models were asked about the same rendered report SQL (same
seed), so their surviving candidates are pooled per shape and deduplicated on
normalised SQL; each pooled candidate keeps the list of models that proposed it.

Stage 1, race: per shape the pooled candidates (indexes, statistics, and rewrites
that passed equivalence without reading the wall clock) go through `race.race` in
groups of RACE_MAX_CANDIDATES, in a fixed model-then-proposal order, so every
candidate gets a report-speed verdict against the unchanged report.

Stage 2, guard: per shape the index/statistics candidates that sped the report up
(race PASS), ranked by the race upper bound as `decide` ranks them, up to
--guard-per-shape. Guard order is round-robin over shapes, so a run cut short
still covers every shape. Each candidate runs `guard.run_guard` on `normal` first;
when normal does not FAIL, every flash profile is run on its own (no early stop
across flash profiles), which gives the RQ5 verdict-flip data. Per-profile tests
are family=1 by the intersection-union principle, so a one-profile call makes the
same decision as that profile inside a full guard run.

Every finished race group and guard profile is appended to a JSONL checkpoint;
reruns skip what is there. The summary also replays `decide` per model offline
from the pooled measurements.

    python scripts/llm_proposals_run.py --suffix _ic --tag ic
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import get_settings
from app.decide import _guard_seed
from app.guard import run_guard
from app.models import Candidate
from app.race import race
from app.shapes import REPORT_SHAPES

_LOG = logging.getLogger("llm_proposals_run")
ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "experiments" / "results"
EXTERNAL = ROOT / "backend" / "data" / "external"
FLASH = ("flash5", "flash10", "flash20")


def norm(sql: str) -> str:
    return " ".join(sql.strip().rstrip(";").split()).lower()


def model_name(path: Path, suffix: str) -> str:
    return re.sub(rf"^llm_smoke_|{re.escape(suffix)}\.json$", "", path.name)


def eligible(row: dict) -> bool:
    if row["kind"] in {"index", "stats"}:
        return row["status"] == "kept"
    return row["kind"] == "rewrite" and row["status"] == "tested" and not row["wall_clock"]


def load_pool(suffix: str) -> tuple[dict, dict, list[str]]:
    """Return {shape: [pooled candidate dict]}, {shape: report_sql}, models."""
    pool: dict[str, dict[tuple, dict]] = defaultdict(dict)
    report_sql: dict[str, str] = {}
    models: list[str] = []
    for path in sorted(RESULTS.glob(f"llm_smoke_*{suffix}.json")):
        data = json.loads(path.read_text())
        shapes = (data.get("screen") or {}).get("shapes") or {}
        if not shapes:
            continue
        model = model_name(path, suffix)
        models.append(model)
        for shape_id, entry in shapes.items():
            if "report_sql" not in entry:
                continue
            if report_sql.setdefault(shape_id, entry["report_sql"]) != entry["report_sql"]:
                raise SystemExit(f"{model}: report SQL for {shape_id} differs; cannot pool")
            for row in entry["candidates"]:
                if not eligible(row):
                    continue
                key = (row["kind"], norm(row["sql"]))
                item = pool[shape_id].get(key)
                if item is None:
                    digest = hashlib.sha256(f"{shape_id}|{key}".encode()).hexdigest()[:10]
                    item = pool[shape_id][key] = {
                        "id": f"llm:{shape_id}:{digest}",
                        "kind": row["kind"],
                        "sql": row["sql"].strip().rstrip(";"),
                        "weak": bool(row.get("weak", False)),
                        "models": [],
                    }
                if model not in item["models"]:
                    item["models"].append(model)
    return {s: list(v.values()) for s, v in pool.items()}, report_sql, models


def to_candidate(item: dict, shape_id: str) -> Candidate:
    c = Candidate(item["id"], "m10", shape_id, item["kind"], item["sql"], "", 0)
    if item["kind"] == "rewrite":
        c.equiv = {"label": "tested", "weak": item["weak"]}
    return c


def read_done(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def append(path: Path, record: dict) -> None:
    with path.open("a") as fh:
        fh.write(json.dumps(record, default=str) + "\n")


def run_races(pool, report_sql, settings, seed, budget_s, ckpt) -> None:
    done = {(r["shape_id"], r["group"]) for r in read_done(ckpt) if r["stage"] == "race"}
    size = settings.race_max_candidates
    for shape_id in REPORT_SHAPES:
        items = pool.get(shape_id, [])
        for g, start in enumerate(range(0, len(items), size)):
            if (shape_id, g) in done:
                continue
            group = [to_candidate(i, shape_id) for i in items[start : start + size]]
            group_seed = int(
                np.random.SeedSequence([seed, g, *shape_id.encode()]).generate_state(1)[0]
            )
            _LOG.info("race %s group %d: %d candidates", shape_id, g, len(group))
            result = race(
                group,
                REPORT_SHAPES[shape_id],
                report_sql[shape_id],
                settings,
                budget_s=budget_s,
                rng=np.random.default_rng(group_seed),
                order_seed=group_seed,
            )
            append(
                ckpt,
                {
                    "stage": "race",
                    "shape_id": shape_id,
                    "group": g,
                    "seed": group_seed,
                    "seconds": result.seconds,
                    "runs": result.runs,
                    "clones": result.clones_created,
                    "states": {k: v.to_dict() for k, v in result.states.items()},
                    "dropped": result.dropped,
                    "at": datetime.now(UTC).isoformat(),
                },
            )
            _LOG.info(
                "race %s group %d done in %.0f s: %s",
                shape_id,
                g,
                result.seconds,
                {k[-10:]: v.state for k, v in result.states.items()},
            )


def race_states(ckpt: Path) -> tuple[dict, dict]:
    states, dropped = {}, {}
    for r in read_done(ckpt):
        if r["stage"] == "race":
            states.update(r["states"])
            dropped.update(r["dropped"])
    return states, dropped


def guard_order(pool, states, per_shape: int) -> list[tuple[str, dict]]:
    ranked = {}
    for shape_id in REPORT_SHAPES:
        cands = [
            i
            for i in pool.get(shape_id, [])
            if i["kind"] in {"index", "stats"} and states.get(i["id"], {}).get("state") == "PASS"
        ]
        cands.sort(key=lambda i: states[i["id"]]["upper"])
        ranked[shape_id] = cands[:per_shape]
    order = []
    for rank in range(per_shape):
        for shape_id in REPORT_SHAPES:
            if rank < len(ranked[shape_id]):
                order.append((shape_id, ranked[shape_id][rank]))
    return order


def run_guards(pool, settings, per_shape, ckpt) -> None:
    states, _ = race_states(ckpt)
    done = {(r["id"], r["profile"]) for r in read_done(ckpt) if r["stage"] == "guard"}
    verdict = {
        (r["id"], r["profile"]): r["state"] for r in read_done(ckpt) if r["stage"] == "guard"
    }
    for shape_id, item in guard_order(pool, states, per_shape):
        cand = to_candidate(item, shape_id)
        seed = _guard_seed(REPORT_SHAPES[shape_id], cand)
        for profile in ("normal", *FLASH):
            if profile != "normal" and verdict.get((item["id"], "normal")) == "FAIL":
                break
            if (item["id"], profile) in done:
                continue
            _LOG.info("guard %s %s %s: %s", shape_id, item["id"][-10:], profile, item["sql"][:90])
            result = run_guard(to_candidate(item, shape_id), [profile], settings, seed=seed)
            cells = result.profiles[profile]["cells"]
            state = (
                "PASS" if result.passed else "FAIL" if result.failed_cell is not None else "BLOCK"
            )
            verdict[(item["id"], profile)] = state
            append(
                ckpt,
                {
                    "stage": "guard",
                    "shape_id": shape_id,
                    "id": item["id"],
                    "profile": profile,
                    "seed": seed,
                    "state": state,
                    "failed_cell": result.failed_cell,
                    "blocks": result.blocks.get(profile),
                    "seconds": result.seconds,
                    "cells": cells,
                    "at": datetime.now(UTC).isoformat(),
                },
            )
            _LOG.info("guard %s %s: %s in %.0f s", item["id"][-10:], profile, state, result.seconds)


def guard_summary(ckpt: Path) -> dict:
    out: dict[str, dict] = defaultdict(dict)
    for r in read_done(ckpt):
        if r["stage"] == "guard":
            out[r["id"]][r["profile"]] = {
                "state": r["state"],
                "blocks": r["blocks"],
                "seconds": round(r["seconds"], 1),
                "failed_cell": r["failed_cell"],
            }
    return out


def overall(profiles: dict) -> str:
    """Pipeline verdict: PASS only if all four profiles pass; FAIL on any failure."""
    if profiles.get("normal", {}).get("state") == "FAIL":
        return "FAIL"
    if any(p.get("state") == "FAIL" for p in profiles.values()):
        return "FAIL"
    if all(profiles.get(p, {}).get("state") == "PASS" for p in ("normal", *FLASH)):
        return "PASS"
    if len(profiles) < 4:
        return "pending"
    return "BLOCK"


def replay_decide(pool, models, states, guards, settings, cap: int) -> dict:
    """Offline `decide` per model and shape from the pooled race and guard results."""
    out: dict[str, dict] = {}
    for model in models:
        per_shape = {}
        for shape_id in REPORT_SHAPES:
            mine = [i for i in pool.get(shape_id, []) if model in i["models"]]
            ranked = [i for i in mine if states.get(i["id"], {}).get("state") == "PASS"]
            ranked.sort(key=lambda i: states[i["id"]]["upper"])
            if not ranked:
                per_shape[shape_id] = {"decision": "block", "reason": "no candidate improves"}
                continue
            best = ranked[0]
            rewrite = next((i for i in ranked if i["kind"] == "rewrite"), None)
            if rewrite is not None:
                b, r = states[best["id"]]["mean_rel"], states[rewrite["id"]]["mean_rel"]
                if b < 0 and r < 0 and -r + 1e-12 >= settings.prefer_ratio * -b:
                    per_shape[shape_id] = {"decision": "apply_rewrite", "candidate": rewrite["id"]}
                    continue
            decision = {"decision": "block", "reason": "no index passed the guard"}
            tried = 0
            for i in ranked:
                if i["kind"] not in {"index", "stats"}:
                    continue
                if tried >= cap:
                    break
                tried += 1
                v = overall(guards.get(i["id"], {}))
                if v == "pending":
                    decision = {"decision": "pending", "candidate": i["id"]}
                    break
                if v == "PASS":
                    decision = {"decision": "apply_index", "candidate": i["id"]}
                    break
            per_shape[shape_id] = decision
        out[model] = per_shape
    return out


def rq5_flips(guards: dict) -> dict:
    flips = {}
    for p in FLASH:
        base = [g for g in guards.values() if g.get("normal", {}).get("state") == "PASS" and p in g]
        flipped = sum(g[p]["state"] in {"FAIL", "BLOCK"} for g in base)
        flips[p] = {"normal_pass": len(base), "flash_fail_or_block": flipped}
    return flips


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--suffix", default="_ic", help="smoke-file suffix, e.g. _ic")
    parser.add_argument("--tag", default="ic")
    parser.add_argument("--seed", type=int, default=20261216)
    parser.add_argument("--race-budget-s", type=float, default=600.0)
    parser.add_argument("--guard-per-shape", type=int, default=3)
    parser.add_argument("--stage", choices=["race", "guard", "all", "summary"], default="all")
    parser.add_argument("--only-shape", help="limit to one shape (smoke test)")
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    settings = get_settings()
    pool, report_sql, models = load_pool(args.suffix)
    if args.only_shape:
        pool = {args.only_shape: pool.get(args.only_shape, [])}
    ckpt = args.checkpoint or EXTERNAL / f"llm_proposals_{args.tag}.jsonl"
    _LOG.info(
        "pool: %d models, %s candidates; checkpoint %s",
        len(models),
        {s: len(v) for s, v in pool.items()},
        ckpt,
    )
    if args.stage in {"race", "all"}:
        run_races(pool, report_sql, settings, args.seed, args.race_budget_s, ckpt)
    if args.stage in {"guard", "all"}:
        run_guards(pool, settings, args.guard_per_shape, ckpt)

    states, dropped = race_states(ckpt)
    guards = guard_summary(ckpt)
    summary = {
        "meta": {
            "created_at": datetime.now(UTC).isoformat(),
            "seed": args.seed,
            "golden_db": settings.golden_db,
            "models": models,
            "race_budget_s": args.race_budget_s,
            "race_max_candidates": settings.race_max_candidates,
            "guard_per_shape": args.guard_per_shape,
            "delta": settings.delta,
            "alpha": settings.alpha,
            "max_blocks": settings.max_blocks,
            "guard_clone_mode": settings.guard_clone_mode,
            "checkpoint": str(ckpt),
        },
        "shapes": {
            s: [
                {
                    **i,
                    "race": states.get(i["id"]),
                    "race_dropped": dropped.get(i["id"]),
                    "guard": guards.get(i["id"]),
                    "guard_overall": overall(guards[i["id"]]) if i["id"] in guards else None,
                }
                for i in items
            ]
            for s, items in pool.items()
        },
        "decisions": replay_decide(pool, models, states, guards, settings, args.guard_per_shape),
        "rq5_flips": rq5_flips(guards),
    }
    out = RESULTS / f"llm_proposals_{args.tag}.json"
    out.write_text(json.dumps(summary, indent=1, default=str) + "\n")
    _LOG.info("written to %s", out)


if __name__ == "__main__":
    main()
