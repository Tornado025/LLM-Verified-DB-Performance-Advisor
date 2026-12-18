"""Paper figures from the result files (no measurement; run after the experiments).

    python scripts/paper_figures.py --out ../docs/paper/ieee_access/figures

Writes PDF and PNG for:
  rq2_sim       false apply / false block against noise (bootstrap noise model)
  gt_profiles   Instacart planted set: true worst-cell slowdown per load profile
  rq5_flips     replays where normal PASSED and a flash profile did not
  llm_guard     guard verdicts per profile for the LLM candidates (if the summary exists)
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "experiments" / "results"
PROFILES = ("normal", "flash5", "flash10", "flash20")
RULES = (
    ("single_run", "single run", "black", "o", "-"),
    ("median5_band", "median of 5", "0.55", "s", "-"),
    ("ttest_fixed", "t-test, n=10 (fail-open)", "tab:orange", "^", "-"),
    ("seq_bonferroni", "sequential, Bonferroni", "tab:purple", "D", "--"),
    ("advisor_guard", "guard", "tab:blue", "o", "-"),
)

plt.rcParams.update({"font.size": 8, "font.family": "serif", "axes.linewidth": 0.6})


def save(fig, out: Path, name: str) -> None:
    for ext in ("pdf", "png"):
        fig.savefig(out / f"{name}.{ext}", bbox_inches="tight", dpi=300)
    plt.close(fig)


def rq2_sim(out: Path) -> None:
    data = json.loads((RES / "rq2_sim.json").read_text())
    model = data["models"][data["meta"]["headline_model"]]
    model = model.get("results", model)
    noise = sorted(model, key=float)
    x = [float(n) for n in noise]
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.4))
    for key, label, color, marker, ls in RULES:
        for ax, metric in zip(axes, ("false_apply", "false_block"), strict=True):
            y = [100 * model[n][key][metric] for n in noise]
            lw = 2.0 if key == "advisor_guard" else 1.0
            ax.plot(x, y, color=color, marker=marker, ls=ls, lw=lw, ms=3.5, label=label)
    for ax, title in zip(axes, ("False apply (%)", "False block (%)"), strict=True):
        ax.set_title(title)
        ax.set_xlabel("noise SD of the block log ratio")
        ax.set_ylim(-2, 100)
        ax.axvline(0.045, color="0.8", lw=0.8, ls=":")
        ax.grid(alpha=0.25, lw=0.4)
    axes[0].legend(frameon=False, fontsize=7)
    save(fig, out, "rq2_sim")


def gt_profiles(out: Path) -> None:
    cands = json.loads((RES / "ground_truth_ic.json").read_text())["candidates"]
    fig, ax = plt.subplots(figsize=(3.5, 2.5))
    styles = {
        "A1": ("darkred", "o"),
        "A2": ("red", "s"),
        "A4": ("tab:orange", "^"),
        "A8": ("saddlebrown", "D"),
        "B1": ("tab:blue", "o"),
        "C1": ("teal", "x"),
        "C2": ("0.5", "+"),
    }
    for cand, info in sorted(cands.items()):
        y = [100 * info["profiles"][p]["worst_effect"] for p in PROFILES]
        color, marker = styles.get(cand, ("black", "."))
        ax.plot(PROFILES, y, color=color, marker=marker, lw=1.2, ms=4, label=cand)
    ax.axhline(5, color="black", lw=0.8, ls="--")
    ax.text(3.05, 5.3, r"$\delta$ = 5%", fontsize=7, ha="right")
    ax.set_ylabel("true worst-cell slowdown (%)")
    ax.grid(alpha=0.25, lw=0.4)
    ax.legend(frameon=False, fontsize=7, ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.13))
    save(fig, out, "gt_profiles")


def rq5_flips(out: Path) -> None:
    cands = json.loads((RES / "rq5_planted_ic.json").read_text())["candidates"]
    names = [c for c in sorted(cands) if cands[c]["normal_pass"] > 0]
    fig, ax = plt.subplots(figsize=(3.5, 2.3))
    width = 0.27
    for i, (prof, color) in enumerate(
        (("flash5", "tab:orange"), ("flash10", "tab:red"), ("flash20", "tab:purple"))
    ):
        rates = [100 * cands[c]["flip_given_normal_pass"][prof]["rate"] for c in names]
        xs = [j + (i - 1) * width for j in range(len(names))]
        ax.bar(xs, rates, width, color=color, label=prof)
    ax.set_xticks(range(len(names)))
    ax.set_xticklabels([f"{c}\n({cands[c]['normal_pass']})" for c in names], fontsize=7)
    ax.set_ylabel("flash not PASS | normal PASS (%)")
    ax.set_ylim(0, 105)
    ax.grid(axis="y", alpha=0.25, lw=0.4)
    ax.legend(frameon=False, fontsize=7)
    save(fig, out, "rq5_flips")


def short_sql(sql: str) -> str:
    """Compact label for a candidate: table(columns) plus INCLUDE/WHERE, or the statement."""
    m = re.search(r"ON\s+(?:public\.)?(\w+)(?:\s+USING\s+btree)?\s*(\(.*)", sql, re.I | re.S)
    text = f"{m.group(1)}{m.group(2)}" if m else sql
    text = re.sub(r"\s+", " ", text).strip().rstrip(";")
    text = re.sub(r"\s+INCLUDE\s*\([^)]*\)", " + extra cols", text)
    text = re.sub(r"\s+WHERE status IN \([^)]*\)", ", open orders only", text)
    text = re.sub(r"\s+WHERE qty = 0", ", zero-stock rows only", text)
    return text.replace(" DESC", "")


def llm_guard(out: Path, tag: str) -> None:
    path = RES / f"llm_proposals_{tag}.json"
    if not path.exists():
        return
    shapes = json.loads(path.read_text())["shapes"]
    rows = []
    for shape, items in shapes.items():
        for item in items:
            guard = item.get("guard")
            if guard:
                label = f"{shape}: {short_sql(item['sql'])}"
                rows.append((label, [guard.get(p, {}).get("state") for p in PROFILES]))
    if not rows:
        return
    colors = {"PASS": "#138a68", "FAIL": "#d1495b", "BLOCK": "#9a8f85"}
    fig, ax = plt.subplots(figsize=(7.0, 0.2 * len(rows) + 0.8))
    for r, (_label, verdicts) in enumerate(rows):
        for c, state in enumerate(verdicts):
            ax.add_patch(plt.Rectangle((c, r), 0.95, 0.88, color=colors.get(state, "white"), lw=0))
            if state:
                ax.text(
                    c + 0.475,
                    r + 0.47,
                    state,
                    ha="center",
                    va="center",
                    fontsize=6,
                    color="white",
                    fontweight="bold",
                )
    ax.set_xlim(0, len(PROFILES))
    ax.set_ylim(len(rows), 0)
    ax.set_xticks([i + 0.47 for i in range(len(PROFILES))])
    ax.set_xticklabels(PROFILES, fontsize=8)
    ax.xaxis.tick_top()
    ax.set_yticks([r + 0.45 for r in range(len(rows))])
    ax.set_yticklabels([label for label, _ in rows], fontsize=6.5)
    ax.tick_params(length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    save(fig, out, "llm_guard")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "docs/paper/ieee_access/figures")
    parser.add_argument("--tag", default="ic")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rq2_sim(args.out)
    gt_profiles(args.out)
    rq5_flips(args.out)
    # llm_guard(args.out, args.tag)  # paper uses Table tab:llmguard instead


if __name__ == "__main__":
    main()
