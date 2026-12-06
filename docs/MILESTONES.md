# Milestones toward the paper

Branch: `stats-redesign-agmarknet`. Each milestone ends with its acceptance
checks passing, a dated entry in `docs/PROGRESS.md`, and one commit on this
branch. Nothing is pushed, and the branch is not merged into `main` unless that
becomes necessary. Status values: `todo`, `in progress`, `done (commit)`,
`skipped (reason)`.

| # | Milestone | Status |
|---|---|---|
| M1 | Statistics engine verified on PostgreSQL; fresh clone pair per guard block | done (commit) |
| M2 | Claims and race statistics: "verifies" wording, limitations, pre-set race divisor, defence paragraph | done (commit) |
| M3 | Unbiased speedups: confirmation run of the race winner on a fresh copy | done (commit) |
| M4 | RQ2 ground truth: planted effects of known size, guard verdicts scored against them | todo |
| M5 | Agmarknet data: profile, full Karnataka download, loader into `agm_golden` | done (commit) |
| M6 | Agmarknet feasibility benchmark (5 queries) and the expand / limited / stop decision | todo |
| M7 | Agmarknet as a second domain (only if M6 says expand) | todo |
| M8 | Real LLM providers: Gemini (code done), Ollama open model, smoke runs | in progress |
| M9 | Quick-commerce data rebuilt on real Instacart orders | todo |
| M10 | RQ1-RQ5 experiments (step 19) on both domains, with the Bonferroni ablation | todo |
| M11 | Paper figures, tables and draft | todo |

Order rationale (2026-12-06 review): M2-M4 close the objections a reviewer
would raise first (overclaiming, error-rate accounting, inflated speedups,
RQ2 without ground truth), so they come before the second domain.

## M1 — Statistics engine on PostgreSQL; fresh clone pairs

- `make test-db` on the redesigned statistics (IUT, Lan-DeMets spending, t
  calibration, AR(1) inflation, error ledger). Tests that encoded the old
  conservative behaviour are changed only with a stated reason. No safety check
  is weakened.
- `GUARD_CLONE_MODE=fresh` (default): every guard block gets a newly cloned,
  prepared and warmed pair, as in the A/A study. `per_profile` remains for
  ablation.
- Acceptance: unit suite, lint and `make test-db` green with fresh mode;
  an A/A check through the guard path in fresh mode records lag-1
  autocorrelation and type-I behaviour; the BASE_RATE_TPS calibration is
  repeated on this machine.

## M2 — Claims and race statistics

- "Verifies", never "proves"; limitation sentences in the README and the paper:
  equivalence is checked on test data, not formally proven; write safety is
  verified statistically at a stated confidence level, not guaranteed.
- The race divides alpha by a pre-set cap on admitted candidates
  (`RACE_MAX_CANDIDATES`), not by the data-dependent number that plan saturation
  produces.
- `docs/paper/statistics.md` gets the defence paragraph: spending on information
  time against a pre-set maximum (MAX_RUNS, MAX_BLOCKS); Bonferroni across a
  pre-set candidate cap; each candidate's false-pass probability bounded on its
  own budget, so dropping others cannot raise it; Monte Carlo errors quoted with
  their intervals and trial counts. Bonferroni over looks x candidates is
  reported as an ablation.

## M3 — Unbiased speedups

The race picks the winner and then reports its speedup from the same data, which
biases the estimate upward (winner's curse). After selection, measure the winner
once more on a newly cloned pair with a fixed number of pairs, and quote only
that confirmation estimate in the evidence card and the paper (RQ1, RQ4).

## M4 — RQ2 ground truth with planted effects

Plant harm of controlled size on the protected transactions (for example a
trigger that adds calibrated work): about 0%, 2.5%, 4.5% (just under delta),
5.5% (just over) and 10%. Measure each level's true effect separately with a
long oracle run per profile, then run the guard repeatedly and score verdicts:
PASS above delta is a false apply, FAIL below delta is a false fail, BLOCK near
the margin is the fail-closed cost. Report rates with Wilson intervals, as a
check of the RQ2 simulation rather than a replacement for it.

## M5 — Agmarknet data

- Profile (`scripts/agmarknet_profile.py`): coverage by year, missing values,
  duplicates, min > max, modal outside [min, max], zero prices, outliers.
- Download, resumable, outside the repo. The first, offset-paged download
  (`scripts/agmarknet_download.py`, 2026-12-06) is incomplete: the API's row order
  is unstable between calls, so it holds 262,938 cross-page duplicates and misses
  about as many source rows (3,786,681 distinct of 4,049,619). The complete copy
  comes from `scripts/agmarknet_download_partitioned.py` (district x commodity
  partitions, each checked against its own total). Result (2026-12-07): all 3,350
  partitions complete with no duplicates; district totals sum to the state total
  (4,049,619); partitions hold 4,049,601 rows, so 18 rows (1-4 in each of 12
  districts) are unaccounted, most likely commodity codes the seed download
  never saw.
- Loader (`scripts/agmarknet_load.py`): staged COPY, rejects with reasons,
  natural-key deduplication, `agm_golden` template.
- Acceptance: the profile and load reports in `experiments/results/`; staged
  rows = loaded + rejected; loaded rows compared against the API total.

## M6 — Feasibility benchmark

Protocol fixed before measuring: `docs/paper/agmarknet_feasibility_protocol.md`.
Acceptance: `experiments/results/agmarknet_feasibility.json` with every raw
timing, plan and parameter, and the decision stated by the protocol's rule.

## M7 — Agmarknet second domain (conditional on M6)

Ingest upsert and price-correction transactions as protected transactions;
normal and crisis-surge report profiles; sandbox cloning from `agm_golden`.

## M8 — Real LLM providers

Use `gemini` through Google's OpenAI-compatible endpoint, either by reusing the
OpenRouter client or with a small provider, with the contract and `config.py`
updated together. Add an Ollama open model for reproducibility. Acceptance:
`RUN_LLM_TESTS=1` tests pass for both, and one end-to-end job per domain.

## M9 — Instacart rebuild

Real orders and products. Stock levels and riders are generated and labelled as
generated.

## M10 — Experiments

RQ1-RQ5 result files from logged runs, reproducible by one command.

## M11 — Paper

Figures (RQ2 error and cost, RQ5 flip rates, feasibility benchmark), tables, and
the draft.
