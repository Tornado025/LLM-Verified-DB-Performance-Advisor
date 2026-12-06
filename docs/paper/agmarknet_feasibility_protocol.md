# Agmarknet feasibility benchmark: protocol (fixed before measurement)

Status: written 2026-12-06, before any query in this document was timed. Changes
after the first measurement must be listed under "Amendments" with a date and a
reason, and both versions of a criterion must be reported.

## Purpose

The advisor's instruction: millions of rows do not imply slow queries. First
establish that the selected dashboard queries really are bottlenecks, then
check whether an expert candidate gives a measurable improvement. Expand
Agmarknet into a full second domain of the paper only if both hold. A result
of "not slow" or "no measurable improvement" is a valid outcome and will be
reported as such.

## Data and scales

- Source: data.gov.in resource `35985678-0d79-46b4-9ed6-6f13308a1d24`
  (variety-wise daily market prices), filtered to `State = Karnataka`.
- Loaded by `backend/scripts/agmarknet_load.py` into the untuned schema
  `backend/sql/agmarknet_schema.sql`. Its only secondary structure is the ingest
  key `UNIQUE (market_id, commodity_id, variety, grade, arrival_date)`.
- **Full scale**: every accepted Karnataka row (`agm_golden`).
- **1M scale**: the most recent contiguous date window holding at least 1,000,000
  accepted rows (`agm_1m`). The cutoff date is the latest date `c` such that
  `count(arrival_date >= c) >= 1,000,000`. A recent window keeps every
  market and commodity active in that period and keeps the real per-day
  density, so it mimics a younger deployment of the same system. A random row
  sample would thin out every day and change the queries' selectivity.

## Environment

- This machine, PostgreSQL 16 in Docker with the repository's
  `docker/postgres.conf` (`shared_buffers = 256MB`, `work_mem = 16MB`), no
  other benchmark running. Hardware, PostgreSQL version and settings are
  written into the result file.
- Each scale is measured on a fresh clone of its template, after
  `VACUUM ANALYZE`.

## Queries

Written the way an analyst would write a dashboard query, without tuning.
Parameters are drawn with a fixed seed (20261206) and logged. Commodities are
drawn from the 20 most frequent commodities, weighted by row count. All dates
lie inside the 1M window, so both scales answer the same question:

- Q1: a year drawn from that commodity's years in the window, weighted by rows.
- Q3: the last 90 days of data.
- Q4: the last 60 days of data.
- Q5: the six complete months before the last data month.

- **Q1** monthly average modal price of a commodity per district, filtered
  with `extract(year FROM arrival_date) = :year` (function on a column; the
  candidate rewrite is a date range).
- **Q2** latest price per market for a commodity, using a correlated
  `max(arrival_date)` subquery (candidate rewrites: join to a grouped
  subquery, or `DISTINCT ON`).
- **Q3** week-over-week spike detection: (market, variety) series of a
  commodity where the modal price rose more than 30% against 7 days earlier
  (self-join; candidate rewrite: `LAG` with a date check).
- **Q4** daily cross-market price dispersion (stddev and max-min of the modal
  price) per commodity over a date range, with a redundant `DISTINCT` and an
  `ORDER BY` inside a subquery.
- **Q5** volatility ranking: stddev of the modal price per commodity x
  district over a season, grouped by `to_char(arrival_date, 'YYYY-MM')`.

Each query's exact SQL and candidates are in
`backend/scripts/agmarknet_feasibility.py`, written before its first timed run.

## Measurement

1. `EXPLAIN (ANALYZE, BUFFERS)` once per query and scale, after warm-up. The
   plan is saved.
2. **Baseline latency.** Two discarded warm-up executions, then 15 timed
   executions (`app.measure.run_once`, metric `time`, i.e. server execution
   time). Report the median and p10/p90. The statement timeout is 300 s. A
   baseline that times out counts as a bottleneck. If a warm-up exceeds 30 s,
   the query gets 5 timed runs and 6 pairs instead of 15 and 20, to keep the
   benchmark within a day; such queries are flagged `reduced_n`.
3. **Candidates.** For each query, up to three expert candidates, written
   before measurement and of the advisor's kinds: one index, one extended
   statistics object, one rewrite. Rewrites must return the same multiset of
   rows as the baseline on the full data; they are labelled `tested`, never
   `proven`.
4. **Paired comparison** of baseline against candidate: counterbalanced A/B
   order (A first on even pairs), two warm-ups per side, fixed n = 20 pairs.
   There is no sequential stopping, so the protocol does not depend on the
   stopping rule under study. The effect is the geometric mean
   ratio of candidate to baseline time, with a 95% t interval on the paired log
   ratios. Index and statistics candidates are measured on two clones (B has
   the candidate); rewrites on one clone.

## Criteria

- **Bottleneck.** Median warm baseline latency of at least **500 ms** at full
  scale.
- **Measurable improvement.** A candidate with a point-estimate speedup of at
  least **2x** (time ratio at most 0.5) whose 95% interval for the time ratio
  lies entirely below 1.
- **Qualifying query.** A query that meets both criteria at full scale.
- **Decision.**
  - 3 or more qualifying queries: expand Agmarknet into a full second domain
    (protected ingest transactions, guard workload, RQ experiments).
  - 1 or 2: report as a limited case study only; do not build the guard
    workload.
  - 0: report the negative result; do not expand.
- The 1M scale is reported alongside but does not change the decision. It shows
  how latency grows with data size.

## Reporting

All raw timings, plans, parameters and seeds go to
`experiments/results/agmarknet_feasibility.json`. Index build time and size are
reported for index candidates. Write overhead on the ingest path is out of
scope here; it is what the guard measures if the domain is expanded.

## Amendments

None yet.
