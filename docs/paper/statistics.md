# Statistical method notes

These notes describe what `backend/app/stats.py`, `backend/app/boundaries.py` and
`backend/app/guard.py` actually do, and why. Every claim about error rates points to a
test or a logged simulation (`experiments/results/rq2_sim.json`).

## 1. Measurement unit and estimand

For paired positive baseline/candidate measurements, analyze
`d_i = log(candidate_i) - log(baseline_i)`. The estimated relative change is
`expm1(mean(d))`, a geometric mean ratio, not an arithmetic mean latency ratio. In the
guard, one `d_i` is produced per paired block: `log(stat_b / stat_a)`, where `stat` is the
mean (or p95) latency of a protected transaction over the block.

The interval is always computed on the per-block paired differences `d_i`, never by
comparing the baseline and candidate groups separately. Slow drifts that affect both arms
of a block alike (thermal throttling, background load lasting several blocks) cancel in
`d_i`; only changes within a block remain, and those are checked separately (section 9).

### Arm order within a block

Within each block one arm runs after the other. The order is randomised within balanced
pairs of blocks (`measure.a_first`): blocks 2k and 2k+1 always run in opposite orders, and
which of the two starts with the baseline is a fair coin seeded by (job seed, stream, k).
The same rule is used for race rounds and for the confirmation run.

- Balance: after any even number of blocks exactly half started with each arm, and after
  an odd number the counts differ by one. This holds at every sequential stopping point,
  which a single shuffled list of fixed length would not guarantee.
- Randomisation: a background process cannot line up with the order, so noise that hits
  whichever side runs first is unbiased between arms. It widens the interval (pushing
  toward BLOCK) but does not shift it; the false-PASS rate stays bounded by alpha. Strict
  alternation, the earlier design, balanced the order but left it predictable, so a
  process with a period of two blocks could land on one arm every time.
- Within-block counterbalancing (A-B-B-A) would cancel order effects inside each block but
  doubles the time per block; it is not used.

## 2. Decision rule for one cell

Non-inferiority with margin delta: PASS when the upper confidence bound of the relative
change is strictly below delta; FAIL when the lower bound exceeds delta; otherwise
continue, and BLOCK when the run budget is exhausted (fail closed). Improvement tests in
the race use threshold 0 (or minus the required minimum gain).

## 3. Repeated looks: group-sequential alpha spending

Each cell is examined after every block from `min_n` onwards (each race candidate after
every batch of `RACE_BATCH` runs). Successive looks share
most of their data, so their test statistics are strongly correlated. The previous engine
ignored that and split alpha equally across all planned looks (Bonferroni). This is valid
but very conservative.

The engine now uses Lan-DeMets alpha spending (Lan & DeMets 1983) with an
O'Brien-Fleming-type function by default (`SEQ_SPENDING=obf`; `pocock`, `linear`,
`hsd:<gamma>` and `bonferroni` are available for ablation). The information fraction is
`n_k / n_max`, where the maximum sample size is fixed before any measurement
(`MAX_BLOCKS` = 40 for the guard, `MAX_RUNS` = 60 for the race). Spending on
information time against a pre-set maximum is what allows the number and spacing of
looks to depend on the data (early stops, short final batches) without inflating the
error rate. Critical values are computed exactly for the realised look sizes by the
recursive numerical integration of Armitage, McPherson & Rowe (1969), as presented in
Jennison & Turnbull (2000, ch. 19). Futility (FAIL) stopping is treated as non-binding, so
it cannot inflate the type-I error.

Verification (`tests/test_stats.py`):

- The recursion reproduces the published Lan-DeMets tables. For K=5 and one-sided 0.025,
  OBF gives 4.8769, 3.3569, 2.6803, 2.2898, 2.0310 and Pocock gives 2.4380 ... 2.3859,
  both to within 2e-4.
- On the guard schedule (looks at 6..40 blocks) the exact total crossing probability
  under H0 equals alpha to within 1e-5.

Effect on the guard's final-look critical value: t = 4.22 under the old allocation
(alpha / (35 looks x 20 cells)) becomes t = 1.93 (OBF, before calibration).

## 4. Unknown variance: Student-t conversion and calibration

Each z boundary is converted to its nominal one-sided level and then to a Student-t
quantile with `n_k - 1` degrees of freedom (the "significance level approach", Jennison &
Turnbull 2000, sec. 11.4). With dense looks and small n this approximation is
anti-conservative. Measured with 200,000 null trials on the guard schedule, the type-I
error was 5.18% for OBF and 5.34% for Pocock at nominal 5%.

The null distribution of the t-statistic sequence does not depend on the mean or the
variance. So `boundaries.calibrated_alpha` finds, once per look schedule, the largest
alpha' whose simulated error is at most alpha. It uses 100,000 seeded trials and common
random numbers, which makes the error monotone in alpha'. The result is cached in
`backend/data/boundary_calibration.json`. On the guard schedule this gives alpha' = 0.0476
(OBF) and 0.0462 (Pocock). On 100,000 independent null trials the calibrated error is
4.92% (OBF; Monte Carlo standard error 0.07%, 95% interval 4.79%–5.05%) and 4.93%
(Pocock; 4.80%–5.06%) (`test_calibrated_type_i_error_large_sample`). Both intervals
contain 5%, so the calibrated test is consistent with its nominal level; the paper
should not claim it is below it.

## 5. Many cells: intersection-union, not Bonferroni

An index or statistics candidate is approved only if every (profile x transaction) cell
passes. Approval is therefore an intersection-union test (Berger 1982). The probability of
approving a candidate that is harmful in some cell is at most that cell's own alpha, so
no correction across cells is needed. The guard uses `family=1`; previously it divided
alpha by 20 (5 transactions x 4 profiles). That division made approval no safer and made
false blocks far more likely.

The race is different. Any one of the candidates passing falsely could be selected, which
is a union over candidates, so the race uses Bonferroni across candidates. The divisor is
fixed before the run: `RACE_MAX_CANDIDATES` (6). Plan saturation decides how many
candidates exist only at the end of proposal, so dividing by that count would make the
per-test level data-dependent. Instead the race admits at most `RACE_MAX_CANDIDATES`
candidates, in proposal order (which does not depend on any race measurement), and each
admitted candidate's improvement test runs at level alpha / `RACE_MAX_CANDIDATES` with its
own group-sequential boundary.

Dropping candidates during the race (clear losers, or candidates confidently worse than
the leader) does not affect this bound. Each candidate's false-pass probability is bounded
by its own error budget, whatever happens to the other candidates, so stopping others
cannot raise it. The familywise probability that some candidate is falsely declared faster
is therefore at most (admitted / cap) x alpha.

Check (`scripts/race_type1_check.py`, `experiments/results/race_type1.json`; 20,000
simulated races per setting, i.i.d. normal log ratios with SD 0.05, race schedule 6..60 runs
in batches of 3, 19 looks; 95% Wilson intervals):

| Spending | Admitted | Familywise false improvement | Bound |
|---|---|---|---|
| OBF (deployed) | 6 | 3.65% (3.40–3.92%) | 5% |
| OBF (deployed) | 3 | 1.80% (1.62–1.99%) | 2.5% |
| Bonferroni over looks x candidates | 6 | 1.60% (1.44–1.78%) | 5% |
| Bonferroni over looks x candidates | 3 | 0.69% (0.58–0.81%) | 2.5% |

Power for one candidate that is truly 4% faster: 99.9% with OBF (mean 32 runs) and 99.2%
with Bonferroni (mean 27 runs). Bonferroni over looks and candidates is valid but spends
well under its budget; it is reported as an ablation. In the guard, where cells need many
noisy blocks, the same conservatism raised the false-block rate from 1.6% to 25.8% (RQ2
simulation, real-noise bootstrap), which is why the deployed engine uses alpha spending.

## 6. Dependence between blocks

The t interval assumes independent blocks. Two safeguards are in place:

1. **Design (primary).** The A/A reliability study used a fresh clone pair per block and
   counterbalanced order. In that data the mean lag-1 autocorrelation of block log ratios
   is -0.03 across 10 cells (235 blocks), with excess kurtosis 0.11. These are consistent
   with independent, near-Gaussian noise.
   The guard now uses the same design (`GUARD_CLONE_MODE=fresh`, the default): every
   block gets a newly cloned, prepared and warmed pair, which is dropped before the
   block is analysed. Reusing one pair for a whole profile (`per_profile`) is kept for
   ablation only. With a reused pair, state left by earlier blocks (dead tuples, bloat,
   cache contents, autovacuum) carries into later blocks. In the database test run of
   2026-12-06 (reused pairs, `normal` profile, 40 blocks) three of five cells showed
   lag-1 autocorrelations of +0.45, +0.31 and +0.20. The fresh-versus-reused comparison
   through the guard's own loop is `scripts/guard_aa_check.py`
   (`experiments/results/guard_aa_clone_mode.json`; harmless index, 40 blocks per
   profile, no early stopping, quiet machine). Fresh pairs: mean lag-1 -0.044 over 10
   cells (range -0.19 to +0.10), all 10 cells PASS, block SD 0.06-0.07 (`normal`) and
   0.02-0.03 (`flash5`). Reused pairs: mean lag-1 +0.068, with +0.31 and +0.26 in two
   `normal` cells; all cells still PASS on this run, so the difference is in
   dependence, not in the verdicts. A first attempt at this check ran while other
   CPU-heavy jobs shared the machine; its fresh `normal` cells had block SD 0.30, driven
   by 8 of 40 blocks with |d| > 0.15 (SD 0.06 without them), and all five BLOCKed. That
   run was discarded as contaminated, and measurements now run on an otherwise idle
   machine. Contamination of this kind makes the guard block, not pass.
2. **Adjustment (defense in depth).** `stats.ar1_inflation` multiplies the standard error
   by `sqrt((1+rho)/(1-rho))`. Here rho is the lag-1 autocorrelation after the Marriott &
   Pope small-sample bias correction, clipped to [0, 0.9]. The adjustment can only widen
   intervals. Under AR(1) noise with rho = 0.5 it reduces the boundary type-I error from
   about 21% to about 9%. It is partial, which is why design remains primary. Every guard
   cell records `lag1_autocorr` and `se_inflation`, so dependence is measured in every run.

## 7. Error rates of protected transactions

The old rule failed a candidate when a single block showed an unexpected-error increase
above 1 percentage point. That is a noisy, untested rule, and it inflated FAIL counts. The
guard now pools error counts across blocks:

- FAIL requires a significant increase beyond `GUARD_ERROR_MARGIN`. This is a one-sided
  Wald test on Agresti-Caffo adjusted proportions, Bonferroni across blocks.
- PASS requires the pooled point increase to be within the margin.
- Anything else is BLOCK (`error_rate_unproven`), never PASS.

## 8. RQ2 simulation design (`app/simulate.py`)

The decision rules are compared on identical block sequences:

- **Noise models.** i.i.d. Gaussian; Student-t with 3 df; Gaussian AR(1) with rho = 0.5;
  and a bootstrap of the standardized measured A/A residuals (the headline model).
- **Noise level.** Given as the SD of `d`. The measured value is about 0.045.
- **Comparators.** Simple practitioner rules; a fail-open t-test; fail-closed fixed-n
  non-inferiority tests (n = 10, 40); the previous engine as deployed; and the new engine
  with ablations (Pocock spending; no AR(1) adjustment).
- **Reporting.** Type-I error at theta = delta (borderline cells), false apply / false
  block with Wilson intervals, and validation cost (mean and p90 blocks).

Limitations: the simulations are empirical checks under stated noise models, not a
guarantee for arbitrary workloads. Real-workload results come from the DB-backed
experiments (RQ1, RQ3, RQ5).

## 9. Host conditions and work counters

Each side of every guard block records host snapshots at its start and end
(`app/hostinfo.py`): CPU and NVMe temperature, 1-minute load, mean CPU clock, frequency
governor, AC power, and the busy share of all CPUs over the side. A within-block change
(a temperature step or a load burst during one side only) is the one kind of drift the
paired design does not cancel; these records allow it to be checked after the fact.

Each side also records work counters from `pg_stat_statements` for its own database
(`workload.work_delta`): calls, shared buffers hit / read / dirtied / written, WAL records
and bytes, summed over top-level statements (nested foreign-key checks are already inside
their parent statement), plus the cluster WAL written while the side ran. Both arms of a
block replay the same seeded schedule, so their totals compare like with like and are
almost free of timing noise. They are a secondary measure: latency remains the guard's
decision metric, because lock waits and contention under flash-sale load appear only in
time. On a 4-second test block the top-level WAL total (2.28 MB) matched the cluster WAL
(2.31 MB) to within 2%.

## 10. RQ2 ground truth: planted effects (first run)

`scripts/planted_effects.py` plants a slowdown of known mechanism on clone B (a
statement-level trigger on `orders` that busy-spins, so only place_order is
hit), measures 120 normal and 60 flash5 fresh-pair blocks per level once,
without early stopping, and replays the guard's own decision code
(`guard._guard_custom_profile` fed recorded blocks) 2,000 times per level on
blocks drawn with replacement. Truth is the pool mean of the per-block log
ratio per cell; a level is harmful if any cell exceeds log(1.05).

First run, 2026-12-13/14 (900 blocks, 21.6 s each, 0 failed, 0 invalid; seed
20261213). The plant was on B only, and the trigger itself costs time even at
zero spin (+3.6% on place_order under normal, +1.2% under flash5; most likely
the plpgsql call and its per-connection compile). The realised effects are
therefore larger than the nominal levels, and the study is scored on the
realised (measured) effects, never on the nominal ones:

| nominal | worst cell, true effect (95% CI) | harmful | PASS | FAIL | BLOCK | mean blocks |
|---|---|---|---|---|---|---|
| 0%   | normal place_order +3.6% (3.1-4.2) | no  | 75.4% | 0.0% | 24.6% | 40.4 |
| 2.5% | normal place_order +5.8% (5.2-6.5) | yes | 0.0% | 33.8% | 66.2% | 36.7 |
| 4.5% | normal place_order +7.3% (6.8-7.9) | yes | 0.0% | 99.5% | 0.5% | 20.5 |
| 5.5% | normal place_order +8.8% (8.0-9.6) | yes | 0.0% | 100% | 0.1% | 17.4 |
| 10%  | normal place_order +12.7% (12.1-13.2) | yes | 0.0% | 100% | 0.0% | 9.9 |

Rates are over 2,000 replays (Wilson 95% upper bound for 0/2,000: 0.2%). The
outer bootstrap of the pool (100 x 50) is wide where the truth is near the
margin: PASS at the 0% level 37-96%, FAIL at the 2.5% level 5-82%.
Chronological non-overlapping replays (what a live guard would have decided on
these blocks in measurement order) agree: 0% gave PASS, PASS, PASS; 2.5% gave
FAIL, BLOCK, BLOCK; every replay at the higher levels gave FAIL.

Reading: across 8,000 replays on harmful levels (true effects 5.8-12.7%) the
guard never approved; just above the margin it fails closed (BLOCK) more often
than it proves harm; a harmless change at 3.6% is approved three times in four
and never wrongly failed. Not covered by this run: true effects between 0 and
3% and just below the margin (4-5%). The script's `--plant-both` mode installs
the same trigger with zero spin on A, so its own cost cancels; a follow-up run
with it at levels near the margin closes that gap.

## References

- Armitage, McPherson & Rowe (1969), Repeated significance tests on accumulating data.
  JRSS A 132(2).
- Berger (1982), Multiparameter hypothesis testing and acceptance sampling.
  Technometrics 24(4).
- Jennison & Turnbull (2000), Group Sequential Methods with Applications to Clinical
  Trials. Chapman & Hall/CRC.
- Lan & DeMets (1983), Discrete sequential boundaries for clinical trials.
  Biometrika 70(3).
- Marriott & Pope (1954), Bias in the estimation of autocorrelations. Biometrika 41(3/4).
- Agresti & Caffo (2000), Simple and effective confidence intervals for proportions and
  differences of proportions. The American Statistician 54(4).
