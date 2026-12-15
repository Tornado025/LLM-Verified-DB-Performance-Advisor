# Step 00 — Contracts (shared names, signatures, enums, JSON)

**Goal:** a single reference that every later step obeys. Nothing to build here except what step 03
turns into `app/models.py`, `app/errors.py`, `app/config.py`. If you change anything in this file, update every user in the same commit.

## 0.1 Conventions

| Topic | Rule |
|---|---|
| Language | Python 3.11, type hints everywhere in `app/`, `ruff` line length 100 |
| Units | Latency in **milliseconds** (float). Rates in **transactions per second**. Time spans in **seconds** |
| Relative change | Fraction: `0.05` means +5 % (slower). Negative means faster. Always `ratio − 1` |
| Log ratio | Natural log of `candidate / baseline`. Variable name `d` (per paired run) |
| IDs | `job_id`: `YYYYMMDD-HHMMSS-<4hex>`. `candidate_id`: `<job_id>:<shape_id>:<nn>` (nn zero-padded from 01) |
| Time | Store timestamps as ISO-8601 UTC strings in SQLite. Never naive datetimes |
| RNG | `numpy.random.Generator` created from an explicit integer seed; pass it down; no global RNG |
| Errors | Raise subclasses of `AdvisorError` (see 0.6). API maps them to JSON errors |
| Logging | `logging.getLogger(__name__)`; never log secrets (mask DSN passwords, API keys) |

## 0.2 Environment variables (`.env.example` must contain all of these)

```
# database server (one server, several databases)
PG_HOST=localhost
PG_PORT=5432
PG_USER=advisor
PG_PASSWORD=advisor
GOLDEN_DB=qc_golden           # ic_golden: real Instacart orders (make seed-instacart)
LIVE_DB=qc_live               # ic_live with ic_golden
MAINT_DB=postgres            # used only for CREATE/DROP DATABASE
SANDBOX_PREFIX=qc_sbx_

# metadata store
META_DB_PATH=./data/meta.sqlite

# statistics / policy
DELTA=0.05
ALPHA=0.05
MIN_RUNS=6
MAX_RUNS=60
RACE_BATCH=3
PREFER_RATIO=0.8
METRIC=time                  # time | buffers

# proposer
K_MAX=10
PATIENCE=3

# guard / workload
BASE_RATE_TPS=15
WORKERS=16
BLOCK_SECONDS=8
MAX_BLOCKS=40
MIN_SAMPLES_PER_BLOCK=5
GUARD_PROFILES=normal,flash5,flash10,flash20
STMT_TIMEOUT_MS=60000

# LLM
LLM_PROVIDER=mock            # mock | openrouter | gemini | opencode | ollama
OPENROUTER_API_KEY=
OPENROUTER_MODEL=
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_TEMPERATURE=0.7
OLLAMA_URL=http://localhost:11434
OLLAMA_MODEL=
OLLAMA_NUM_CTX=8192         # context window sent with every request (Ollama's default 4096 can cut long prompts)
GEMINI_API_KEY=
GEMINI_MODEL=                # e.g. gemini-3.5-flash-lite (gemini-2.5-* is closed to new keys)
GEMINI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
OPENCODE_API_KEY=
OPENCODE_MODEL=               # e.g. deepseek-v4-pro (any model the key lists at /models)
OPENCODE_BASE_URL=https://opencode.ai/zen/go/v1   # Go subscription; pay-as-you-go keys use /zen/v1
LLM_TIMEOUT_S=120
LLM_MAX_TOKENS=8192           # output cap per call; reasoning models need more (e.g. 32768)

# extra knobs referenced in later steps
MAX_CLONES=4
MAX_GUARD_CANDIDATES=3
RACE_MAX_CANDIDATES=6        # pre-set race admission cap; race alpha is divided by it
CONFIRM_PAIRS=20             # fixed pairs in the fresh-clone confirmation of the selected candidate
GUARD_STAT=mean              # mean | p95
SEQ_SPENDING=obf             # obf | pocock | linear | hsd:<gamma> | bonferroni (ablation)
GUARD_ERROR_MARGIN=0.01      # max pooled unexpected-error-rate increase per transaction
GUARD_CLONE_MODE=fresh       # fresh (new clone pair per guard block) | per_profile (ablation)
GUARD_WASHOUT_S=3            # before each guard arm: CHECKPOINT, then settle this long (0 = off)
OPENROUTER_JSON_MODE=1
MONITOR_INTERVAL_S=60
MONITOR_MIN_CALLS=30
MONITOR_CONSECUTIVE=2
MIN_AGE_S=120
BASELINE_SECONDS=60
APPLY_TIMEOUT_S=1800
FREE_DISK_GB=                # optional hint for the clone disk check
BENCHBASE_JAR=               # optional path to the built BenchBase jar

# API
API_HOST=0.0.0.0
API_PORT=8000
CORS_ORIGINS=http://localhost:5173
```

## 0.3 Database names and roles

| Name | Purpose | Rules |
|---|---|---|
| `qc_golden` | Seeded template | **No connections** outside `seed.py` while seeding |
| `qc_live` | "Production" | Created `TEMPLATE qc_golden`; receives approved DDL and live traffic |
| `qc_sbx_<token>` | Sandbox clone | Created/dropped by `sandbox.py` only; token = 8 hex chars |
| role `advisor` | Superuser in dev | Needed for `CREATE DATABASE`, extensions |

## 0.4 Enumerations (exact strings)

```python
CandidateKind  = "index" | "stats" | "rewrite"
CandidateStatus = ("proposed" | "rejected_safety" | "rejected_invalid_ddl" | "skipped_duplicate"
                   | "skipped_noplan" | "rejected_equiv" | "dropped_race" | "failed_guard"
                   | "blocked_unproven" | "selected" | "approved" | "applied" | "reverted"
                   | "blocked_by_human")
State          = "CONTINUE" | "PASS" | "FAIL" | "BLOCK"      # sequential test outcome
Metric         = "time" | "buffers"
ProfileName    = "normal" | "flash5" | "flash10" | "flash20"
TxnType        = "place_order" | "stock_decrement" | "update_status" | "order_status" | "picker_queue_read"
Step           = "system" | "observe" | "propose" | "filter" | "equivalence" | "race" | "guard"
               | "decide" | "confirm" | "apply" | "monitor"
Level          = "info" | "warn" | "error" | "result"
JobStatus      = "queued" | "running" | "done" | "failed" | "cancelled"
AppliedState   = "healthy" | "watching" | "reverted" | "revert_failed"
DecisionAction = "apply_rewrite" | "apply_index" | "block"
EquivLabel     = "tested" | "rejected" | "unknown"
```

## 0.5 Dataclasses (`app/models.py`)

```python
@dataclass(frozen=True)
class Bounds:            # one-sided bounds on RELATIVE change (fractions)
    lower: float
    upper: float

@dataclass
class Summary:           # paired-run summary
    n: int
    mean_rel: float      # expm1(mean(d))
    lower: float
    upper: float
    sd_log: float        # std(d, ddof=1)
    state: str           # State

@dataclass
class RawCandidate:      # what an LLM provider returns (untrusted)
    kind: str
    sql: str
    rationale: str

@dataclass
class Candidate:
    id: str
    job_id: str
    shape_id: str
    kind: str                    # CandidateKind
    sql: str
    rationale: str
    sample_idx: int
    status: str = "proposed"     # CandidateStatus
    reason: str | None = None
    signature: str | None = None # plan fingerprint (index/rewrite) or normalised DDL (stats)
    plan_before: dict | None = None
    plan_after: dict | None = None
    equiv: dict | None = None    # EquivResult as dict
    speedup: dict | None = None  # Summary as dict + metric + n_runs (race selection estimate)
    guard: dict | None = None    # GuardResult as dict
    confirmed_speedup: dict | None = None  # fresh-clone confirmation of the selected candidate (app/confirm.py); the quoted speedup

@dataclass
class EquivResult:
    label: str                   # EquivLabel
    rewrite_class: int | None    # 1, 2, 3
    tier_reached: int            # 0..3
    reason: str | None
    counterexample: dict | None  # {"tz": "...", "db": {...}, "orig_rows": [...], "new_rows": [...]}
    cx_dbs: int                  # number of counterexample DBs run
    nonvacuous_fraction: float | None
    weak: bool

@dataclass
class Decision:
    action: str                  # DecisionAction
    candidate_id: str | None
    reason: str
    requires_confirmation: bool = False # weak rewrite requires an explicit human check

@dataclass
class RaceResult:
    states: dict[str, Summary]
    dropped: dict[str, str]
    seconds: float
    runs: int
    clones_created: int = 0

@dataclass
class ProfileSpec:
    name: str                    # ProfileName
    rate_mult: float             # 1, 5, 10, 20
    zipf_s: float                # product skew exponent
    hot_set_size: int            # number of "hot SKUs"
    hot_share: float             # fraction of order lines hitting the hot set
    status_poll_mult: float      # relative rate of order_status reads
    dashboard_refresh_s: float   # background report refresh period
    pre_sale_load: bool          # bulk catalogue load before the block
    analyze_after_load: bool

@dataclass
class Arrival:
    t: float                     # seconds relative to block start
    txn: str
    params: dict                 # precomputed; logical indices for created orders

@dataclass
class BlockResult:
    seconds: float
    latencies: dict[str, list[float]]  # milliseconds, including queueing
    errors: dict[str, int]
    dropped: int
    metadata: dict = field(default_factory=dict) # validity, seed, OOS and dispatcher evidence
```

## 0.6 Errors (`app/errors.py`)

```python
class AdvisorError(Exception): http_status = 500; code = "internal"
class NotFound(AdvisorError):        http_status = 404; code = "not_found"
class BadRequest(AdvisorError):      http_status = 400; code = "bad_request"
class Conflict(AdvisorError):        http_status = 409; code = "conflict"
class SafetyRejected(AdvisorError):  http_status = 422; code = "safety_rejected"
class SandboxError(AdvisorError):    http_status = 500; code = "sandbox_error"
class LLMError(AdvisorError):        http_status = 502; code = "llm_error"
class BudgetExceeded(AdvisorError):  http_status = 408; code = "budget_exceeded"
```
API error body: `{"error": {"code": "...", "message": "...", "detail": {...}}}`.

## 0.7 Module interface table (signatures other modules may rely on)

| Module | Public API |
|---|---|
| `config` | `get_settings() -> Settings` (frozen dataclass; cached) |
| `pg` | `connect(dbname, autocommit=True) -> psycopg.Connection`; `admin_connect()`; `render_sql(conn, sql, params: dict) -> str`; `mask_dsn(str)->str` |
| `store` | `Store(path)`; `create_job(params)->job_id`; `set_job_status`; `emit(job_id, step, level, message, data=None)`; `events_after(job_id, last_id)->list`; `save_candidate(c)`; `get_candidates(job_id)`; `save_evidence(job_id, shape_id, card)`; `get_evidence(job_id)`; `create_applied(...)`; `list_applied()`; `update_applied(...)` |
| `shapes` | `REPORT_SHAPES: dict[str, Shape]`, `ORDER_TXNS: dict[str, TxnDef]`, `load_as_of(conn) -> datetime`, `sample_params(shape, conn, rng, as_of) -> dict`, `render(shape, conn, params) -> str` |
| `catalog` | `get_catalog(conn) -> Catalog` (`tables: list[dict]`, `indexes: list[dict]`, `row_counts: dict[str, float]`, `primary_keys: list[dict]`, `foreign_keys: list[dict]`, `original_sql: str | None = None`; row counts are planner estimates; attach baseline SQL before rewrite safety checks) |
| `observe` | `top_statements(conn, limit=20, order="total") -> list[dict]` (list-compatible `StatementList` has `extension_missing: bool`) |
| `llm.base` | `LLMProvider.suggest(shape, ctx: SchemaContext, sample_idx: int, rendered_sql: str) -> SuggestResult(candidates: list[RawCandidate], usage: dict)`; `get_provider(settings)` |
| `safety` | `check(raw: RawCandidate, catalog: Catalog) -> tuple[bool, str]` |
| `propose` | `propose(shape, provider, ctx, signature_fn, k_max, patience, safety_fn) -> ProposeResult(kept: list[Candidate], samples: int, saturated: bool, usage: dict, rejected: list[dict])` |
| `plans` | `explain(conn, sql, *, analyze=False, buffers=False, generic=False) -> dict`; `fingerprint(plan: dict) -> str`; `hypo_plan(conn, create_index_sql, query_sql) -> dict`; `signature_for(candidate, original_sql, conn) -> str` |
| `equivalence` | `check_rewrite(conn, original_sql, rewrite_sql, cfg: EquivConfig) -> EquivResult`; `EquivConfig(cx_dbs=50, rows_per_table=30, timezones=("UTC","Asia/Kolkata","America/Los_Angeles"), stmt_timeout_ms=60000, min_nonvacuous=0.30, seed=1234, use_llm_veto=False, veto_fn=None)`; `make_llm_veto(provider.complete)` supplies an explicit optional veto callback, never implicit network calls |
| `sandbox` | `create_clone(name=None, template=None, settings=None) -> str` (default commerce golden; also permits `qc_ch_golden`); `drop_clone(name)`; `clone_pair(candidate, settings, template=None) -> ContextManager[ClonePair(a: str, b: str)]`; `apply_ddl(db, sql)`; `analyze(db)` |
| `measure` | `run_once(conn, sql, metric) -> float`; `paired_report(conn_a, sql_a, conn_b, sql_b, *, metric, delta=None, alpha, looks, family, min_n, max_n, batch, mode="noninferiority", budget_s=None, rng=None, sequential_test=None, max_pairs=None, warmup_first=True) -> PairedResult(d: list[float], summary: Summary, seconds: float)` |
| `stats` | `verdict(d, delta, alpha, looks, family, min_n, max_n) -> tuple[State, Bounds | None]`; `summarize(d, delta, alpha, looks, family, min_n, max_n) -> Summary`; `SequentialTest` class |
| `guard` | `run_guard(candidate, profiles, settings, *, seed, progress=None, workload="custom") -> GuardResult`; `estimate_guard_seconds(settings, profiles=None) -> float` (minimum workload time, excludes clone/setup overhead) |
| `race` | `race(candidates, shape, rendered_sql, settings, *, budget_s, progress=None, rng=None) -> RaceResult` |
| `decide` | `decide(survivors, race, shape, settings, *, progress=None) -> Decision` |
| `workload` | `load_profiles() -> dict[str, ProfileSpec]`; `load_pools(dbname, profile) -> dict`; `build_schedule(profile, seconds, seed, base_rate, pools) -> list[Arrival]` (list-compatible `Schedule` preserves duration/profile/seed/pools); `run_block(dbname, schedule, workers, *, stop_event=None, record_timeline=False) -> BlockResult`; `prepare_clone(dbname, profile, seed) -> dict` (sandbox only) |
| `benchbase` | `load_ch(db, scale) -> None`; `run_profile(db, profile, out_dir, seconds, active_warehouses=None) -> dict`; `parse_results(out_dir) -> dict[str, dict]` (per transaction, latencies in ms); `parse_summary(out_dir) -> dict` (elapsed time, requests, throughput and goodput; missing values remain null) |
| `pipeline` | `run_job(job_id, params, store)` (blocking; call from a thread) |
| `main` | `create_app() -> FastAPI`; `JobRunner(store).submit(params) -> str`, `.cancel(job_id)`, `.is_cancelled(job_id)`; one clone job at a time |
| `monitor` | `apply(store, candidate_id, approver="human", *, confirm=False) -> dict`; `revert(store, applied_id, reason, actor="human") -> dict`; `MonitorThread(store, interval_s=60, min_calls=30, consecutive=2, *, z_gate=False)` with `start()`, `stop()`, `evaluate()`; `LiveTraffic(profile="normal", *, seconds=60, seed=1234)` with `start()`, `stop()`, `latest`, `error`; `snapshot(shape_id) -> dict` and pure `evaluate_window(...) -> dict` (statement latency, not transaction latency) |
| `simulate` | `run_rq2(trials, seed, noise_levels, ...) -> dict` and `python -m app.simulate` |

## 0.8 SQL tagging convention

Pipeline jobs use `Store.is_cancelled(job_id)` and a job-local cooperative stop
event. `sandbox.track_clones()` tracks only that job's clone names, count and
creation seconds; final cleanup must never drop another job's clones. Evidence
cards are validated against `docs/evidence_card.schema.json` before persistence.

Live apply records `Store.save_approval(candidate_id, approver, confirmed, digest)`
before DDL; `get_approval(candidate_id)` returns that audit record. Approval binds
the exact candidate SQL with SHA-256. Plain ANALYZE has no undo. Rewrites store
the approved concrete SQL when sampler placeholders cannot be recovered reliably.

Every SQL statement the workload or measurement code sends to PostgreSQL starts with a tag comment so
`pg_stat_statements` rows can be grouped without parsing:

```
/* dpa:txn=place_order */ INSERT INTO orders ...
/* dpa:shape=recent_orders */ SELECT ...
```
The advisor's own bookkeeping queries use `/* dpa:sys */`. Tags are comments only; they never change plans.

## 0.9 Frozen clock

Report shapes that reference "now" use a **seeded timestamp** `as_of` stored in table `meta(key text
primary key, value text)` under key `as_of` (ISO UTC). Shapes render it as a literal, e.g.
`'2026-10-21T00:00:00+00:00'::timestamptz`. Order transactions (`place_order`, etc.) use the real `now()`.

## 0.10 Evidence card JSON (also saved as `docs/evidence_card.schema.json` in step 13)

```json
{
  "job_id": "...", "shape_id": "delivered_yesterday",
  "created_at": "2026-10-23T10:00:00Z",
  "settings": {"delta": 0.05, "alpha": 0.05, "metric": "time", "profiles": ["normal","flash5"],
               "llm": {"provider": "openrouter", "model": "…", "temperature": 0.7}, "seed": 1234},
  "baseline": {"sql": "…", "signature": "ab12cd", "plan": {}, "time_ms": {"mean": 412.0, "n": 12}},
  "propose": {"samples": 5, "saturated": true, "usage": {"prompt_tokens": 0, "completion_tokens": 0}},
  "candidates": [ {
      "id": "…", "kind": "rewrite", "sql": "…", "rationale": "…", "status": "selected", "reason": null,
      "signature": "…", "plan_before": {}, "plan_after": {},
      "equiv": {"label": "tested", "rewrite_class": 1, "tier_reached": 3, "cx_dbs": 50,
                "nonvacuous_fraction": 0.62, "weak": false, "reason": null, "counterexample": null},
      "speedup": {"n": 14, "mean_rel": -0.93, "lower": -0.95, "upper": -0.91, "state": "PASS", "metric": "time"},
      "guard": {"passed": true, "profiles": {"normal": {"place_order":
                 {"n": 18, "mean_rel": 0.012, "lower": -0.01, "upper": 0.031, "state": "PASS"}}}}
  } ],
  "decision": {"action": "apply_rewrite", "candidate_id": "…", "reason": "…"},
  "budget": {"seconds": 214.0, "paired_runs": 96, "llm_calls": 5, "clones_created": 3}
}
```

## 0.11 Threading and connections

* One psycopg connection per thread; never share a connection between threads.
* The job runner executes in a worker thread (`ThreadPoolExecutor(max_workers=2)`).
* The SQLite store is opened with `check_same_thread=False` and every method takes a module-level `threading.Lock`.
* Long-running DB statements set `SET statement_timeout = <STMT_TIMEOUT_MS>` per connection.

## 0.12 Acceptance for this step

* [ ] You can list every enum and signature above from memory of the file (re-read before each step).
* [ ] `.env.example` (step 01) contains every variable in 0.2.

### Candidate review response (Step 17)

`GET /api/candidates/{id}` extends the stored candidate JSON with
`apply_preview: str | null` and `target_database: str`. Preview is the exact
statement used by the apply path (including `CONCURRENTLY` for indexes), and is
only present for selected/approved/applied candidates. Rewrites are registered
for application adoption rather than executing their SELECT on approval.
