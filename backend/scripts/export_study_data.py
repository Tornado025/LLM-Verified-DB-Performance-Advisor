"""Export logged study results into one JSON file for the web app's study pages.

Reads only result files written by earlier logged runs (experiments/results, experiments/raw,
backend/data). Nothing is computed that is not already in those files except per-block log
ratios, which are recomputed from the recorded block means.

    python backend/scripts/export_study_data.py
"""

from __future__ import annotations

import gzip
import json
import logging
import math
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "experiments" / "results"
RAW = ROOT / "experiments" / "raw"
DATA = ROOT / "backend" / "data"
OUT = ROOT / "frontend" / "public" / "study.json"

TXNS = ["place_order", "update_status", "order_status", "stock_decrement", "picker_queue_read"]
PROFILES = ["normal", "flash5", "flash10", "flash20"]
MODEL_LABELS = {
    "ollama_llama3.1_8b": ("Llama 3.1 8B", True),
    "ollama_qwen2.5-coder_7b": ("Qwen2.5-Coder 7B", True),
    "opencode_claude-haiku-5-5": ("Claude Haiku 5.5", False),
    "opencode_deepseek-v4-pro": ("DeepSeek V4 Pro", False),
    "opencode_gemini-4-argon": ("Gemini 4 Argon", False),
    "opencode_gpt-6-luna": ("GPT-6 Luna", False),
    "opencode_kimi-k3.1-pro": ("Kimi K3.1 Pro", False),
    "opencode_qwen4-max": ("Qwen4-Max", False),
}

log = logging.getLogger("export_study_data")


def load(path: Path):
    with open(path) as f:
        return json.load(f)


def r4(x):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(x, 4)


def dataset() -> dict:
    seed = load(DATA / "instacart_seed_report.json")
    return {
        "provenance": seed["provenance"],
        "counts": seed["report"]["counts"],
        "generated": seed["meta"]["generated"],
        "as_of": seed["meta"]["as_of"],
        "profiles": load(DATA / "profiles.json"),
        "calibration": load(DATA / "calibration.json"),
    }


def models() -> list[dict]:
    compare = {
        (r["provider"] + "_" + r["model"].replace(":", "_")): r
        for r in load(RES / "llm_compare.json")["runs"]
        if r["data"] == "instacart" and r["run"] == "rep1"
    }
    out = []
    for key, (label, local) in MODEL_LABELS.items():
        provider, name = key.split("_", 1)
        path = RES / f"llm_smoke_{provider}_{name}_ic.json"
        if not path.exists():
            log.warning("missing %s", path)
            continue
        smoke = load(path)
        shapes = []
        for s in smoke["shapes"]:
            safety = [r for r in s["rejected_reasons"] if r["status"] == "rejected_safety"]
            reasons: dict[str, int] = {}
            for r in safety:
                short = r["reason"].split("\n")[0][:80]
                reasons[short] = reasons.get(short, 0) + 1
            shapes.append(
                {
                    "shape": s["shape_id"],
                    "samples": s["samples"],
                    "saturated": s["saturated"],
                    "curve": s["distinct_plan_curve"],
                    "kept": s["kept"],
                    "rejected": s["rejected"],
                    "seconds": r4(s.get("seconds")),
                    "safety_reasons": sorted(reasons.items(), key=lambda kv: -kv[1])[:4],
                    "kept_sql": [k["sql"] for k in s.get("kept_sql", [])][:4],
                }
            )
        c = compare.get(key.replace("opencode_", "opencode_").replace("ollama_", "ollama_"), {})
        out.append(
            {
                "id": key,
                "label": label,
                "local": local,
                "shapes": shapes,
                "calls": c.get("calls"),
                "rejected_safety": c.get("rejected_safety"),
                "median_s_per_call": c.get("median_s_per_call"),
                "completion_tokens": c.get("completion_tokens"),
                "indexes_after_filter": (c.get("screen") or {}).get("indexes_after_plan_filter"),
                "rewrites_tested": (c.get("screen") or {}).get("rewrites_tested"),
                "rewrites_screened": (c.get("screen") or {}).get("rewrites_screened"),
            }
        )
    return out


def overnight() -> dict:
    d = load(RES / "llm_proposals_ic.json")
    race, guard = {}, []
    for shape, cands in d["shapes"].items():
        rows = []
        for c in cands:
            r = c.get("race") or {}
            rows.append(
                {
                    "id": c["id"].split(":")[-1],
                    "kind": c["kind"],
                    "sql": c["sql"],
                    "models": c["models"],
                    "mean_rel": r4(r.get("mean_rel")),
                    "lower": r4(r.get("lower")),
                    "upper": r4(r.get("upper")),
                    "n": r.get("n"),
                    "state": r.get("state"),
                    "dropped": c.get("race_dropped"),
                    "guard": c.get("guard_overall"),
                }
            )
        race[shape] = rows
    cells: dict[tuple[str, str], dict] = {}
    groups = []
    with gzip.open(RAW / "llm_proposals_ic.jsonl.gz", "rt") as f:
        for line in f:
            rec = json.loads(line)
            if rec.get("stage") == "guard":
                cells[(rec["id"].split(":")[-1], rec["profile"])] = {
                    "state": rec["state"],
                    "blocks": rec["blocks"],
                    "seconds": r4(rec["seconds"]),
                    "failed_cell": rec.get("failed_cell"),
                    "at": rec.get("at"),
                    "cells": {
                        t: {
                            "n": v.get("n"),
                            "state": v.get("state"),
                            "mean_rel": r4(v.get("mean_rel")),
                            "lower": r4(v.get("lower")),
                            "upper": r4(v.get("upper")),
                        }
                        for t, v in (rec.get("cells") or {}).items()
                    },
                }
            elif rec.get("stage") == "race":
                groups.append(
                    {
                        "shape": rec["shape_id"],
                        "group": rec["group"],
                        "seconds": r4(rec["seconds"]),
                        "runs": rec.get("runs"),
                    }
                )
    for shape, cands in d["shapes"].items():
        for c in cands:
            if not c.get("guard_overall"):
                continue
            cid = c["id"].split(":")[-1]
            guard.append(
                {
                    "shape": shape,
                    "id": cid,
                    "sql": c["sql"],
                    "models": c["models"],
                    "overall": c["guard_overall"],
                    "race_mean_rel": r4((c.get("race") or {}).get("mean_rel")),
                    "profiles": {p: cells.get((cid, p)) for p in PROFILES},
                }
            )
    return {
        "meta": {k: v for k, v in d["meta"].items() if k != "checkpoint"},
        "race": race,
        "race_groups": groups,
        "guard": guard,
        "decisions": d["decisions"],
        "rq5_flips": d["rq5_flips"],
    }


def equivalence() -> dict:
    rep = load(RES / "equivalence_report.json")
    pairs = {p["id"]: p for p in load(DATA / "rewrite_pairs.json")}
    return {
        "tiers": rep["tiers"],
        "pairs": [
            {
                "id": r["id"],
                "shape": pairs.get(r["id"], {}).get("shape"),
                "note": pairs.get(r["id"], {}).get("note"),
                "expected": r["expected"],
                "label": r["result"]["label"],
                "tier_reached": r["result"].get("tier_reached"),
                "reason": r["result"].get("reason"),
            }
            for r in rep["results"]
        ],
    }


def ground_truth() -> dict:
    gt = load(RES / "ground_truth_ic.json")
    blocks_meta = load(RES / "ground_truth_blocks_ic.json")
    cands = {}
    for name, c in gt["candidates"].items():
        cands[name] = {
            "label": c["label"],
            "sql": blocks_meta["meta"]["candidates"].get(name, []),
            "profiles": {
                p: {
                    "label": v["label"],
                    "worst_txn": v["worst_txn"],
                    "worst_effect": r4(v["worst_effect"]),
                    "cells": {
                        t: {"effect": r4(cv["effect"]), "ci": [r4(x) for x in cv["effect_ci"]]}
                        for t, cv in v["cells"].items()
                    },
                }
                for p, v in c["profiles"].items()
            },
        }
    blocks: dict = {}
    with gzip.open(RAW / "ground_truth_blocks_ic.jsonl.gz", "rt") as f:
        for line in f:
            b = json.loads(line)
            if not (b["a"].get("valid") and b["b"].get("valid")):
                continue
            cell = blocks.setdefault(b["candidate"], {}).setdefault(b["profile"], {})
            for t in TXNS:
                a, bb = b["a"]["mean_ms"].get(t), b["b"]["mean_ms"].get(t)
                if a and bb and a > 0 and bb > 0:
                    cell.setdefault(t, []).append(round(math.log(bb / a), 4))
    sim = load(RES / "rq2_sim.json")
    labels = sim["meta"]["decider_labels"]
    deciders: dict = {}
    for lvl, by in sim["results"].items():
        for name, v in by.items():
            deciders.setdefault(name, {"label": labels.get(name, name), "by_noise": {}})
            deciders[name]["by_noise"][lvl] = {
                "false_apply": r4(v["false_apply"]),
                "false_block": r4(v["false_block"]),
                "mean_runs": r4(v["mean_runs"]),
            }
    return {
        "meta": {k: gt["meta"][k] for k in ("seed", "replays", "delta", "alpha", "max_blocks")},
        "candidates": cands,
        "blocks": blocks,
        "rq2_real": load(RES / "rq2_real_ic.json")["pooled"],
        "rq5": load(RES / "rq5_planted_ic.json")["candidates"],
        "rq2_sim": {
            "noise_levels": sim["meta"]["noise_levels"],
            "harmful": sim["meta"]["harmful"],
            "harmless": sim["meta"]["harmless"],
            "trials": sim["meta"]["trials"],
            "deciders": deciders,
        },
    }


def rq3() -> dict:
    d = load(RES / "rq3_counters_ic.json")
    return {"meta": d["meta"], "summary": d["summary"], "cells": d["cells"]}


def monitor() -> dict:
    d = load(RES / "step14_demo.json")
    return {
        k: d.get(k)
        for k in (
            "demo_only",
            "controlled_delay",
            "interpretation",
            "automatic_revert",
            "final_state",
            "index_absent",
        )
    }


def agmarknet() -> dict | None:
    path = RES / "agmarknet_feasibility.json"
    if not path.exists():
        return None
    d = load(path)
    scales = {
        name: {
            q: {"median_ms": v.get("median_ms"), "bottleneck": v.get("bottleneck")}
            for q, v in s.get("queries", {}).items()
        }
        for name, s in d.get("scales", {}).items()
    }
    return {"decision": d.get("decision"), "scales": scales}


def traffic() -> dict:
    """Recorded traffic: the unchanged copy (arm A) of the harmless C2 blocks, per profile."""
    out: dict = {}
    with gzip.open(RAW / "ground_truth_blocks_ic.jsonl.gz", "rt") as f:
        for line in f:
            b = json.loads(line)
            if b["candidate"] != "C2" or not b["a"].get("valid"):
                continue
            a = b["a"]
            out.setdefault(b["profile"], []).append(
                {
                    "block": b["index"],
                    "at": b.get("finished_at"),
                    "tps": r4(a.get("achieved_tps")),
                    "completed": a.get("completed"),
                    "mean_ms": {t: r4(v) for t, v in a["mean_ms"].items()},
                    "p95_ms": {t: r4(v) for t, v in a["p95_ms"].items()},
                    "lag_p95_ms": r4(a.get("queue_lag_p95_ms")),
                }
            )
    for v in out.values():
        v.sort(key=lambda x: x["block"])
    return out


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    study = {
        "generated_at": datetime.now(UTC).isoformat(),
        "sources": "experiments/results, experiments/raw, backend/data (runs 15-17 Dec 2026)",
        "dataset": dataset(),
        "models": models(),
        "overnight": overnight(),
        "equivalence": equivalence(),
        "ground_truth": ground_truth(),
        "rq3": rq3(),
        "monitor": monitor(),
        "traffic": traffic(),
        "agmarknet": agmarknet(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(study, separators=(",", ":")))
    log.info("wrote %s (%.0f KB)", OUT, OUT.stat().st_size / 1024)


if __name__ == "__main__":
    main()
