import { useEffect, useState } from "react";

export type Counts = Record<string, number>;

export interface ShapeProposal {
  shape: string;
  samples: number;
  saturated: boolean;
  curve: number[];
  kept: Counts;
  rejected: Counts;
  seconds: number | null;
  safety_reasons: [string, number][];
  kept_sql: string[];
}

export interface ModelRun {
  id: string;
  label: string;
  local: boolean;
  shapes: ShapeProposal[];
  calls: number | null;
  rejected_safety: number | null;
  median_s_per_call: number | null;
  completion_tokens: number | null;
  indexes_after_filter: number | null;
  rewrites_tested: number | null;
  rewrites_screened: number | null;
}

export interface RaceRow {
  id: string;
  kind: string;
  sql: string;
  models: string[];
  mean_rel: number | null;
  lower: number | null;
  upper: number | null;
  n: number | null;
  state: string | null;
  dropped: string | null;
  guard: string | null;
}

export interface GuardCell {
  n: number | null;
  state: string | null;
  mean_rel: number | null;
  lower: number | null;
  upper: number | null;
}

export interface GuardProfile {
  state: string;
  blocks: number;
  seconds: number;
  failed_cell: string | null;
  at: string | null;
  cells: Record<string, GuardCell>;
}

export interface GuardRow {
  shape: string;
  id: string;
  sql: string;
  models: string[];
  overall: string;
  race_mean_rel: number | null;
  profiles: Record<string, GuardProfile | null>;
}

export interface GtCandidate {
  label: string;
  sql: string[];
  profiles: Record<
    string,
    {
      label: string;
      worst_txn: string;
      worst_effect: number;
      cells: Record<string, { effect: number; ci: [number, number] }>;
    }
  >;
}

export interface RateStat {
  k: number;
  n: number;
  rate: number;
  wilson95: [number, number];
}

export interface TrafficBlock {
  block: number;
  at: string | null;
  tps: number | null;
  completed: number | null;
  mean_ms: Record<string, number | null>;
  p95_ms: Record<string, number | null>;
  lag_p95_ms: number | null;
}

export interface Study {
  traffic?: Record<string, TrafficBlock[]>;
  generated_at: string;
  sources: string;
  dataset: {
    provenance: Record<string, number>;
    counts: Counts;
    generated: string;
    as_of: string;
    profiles: {
      name: string;
      rate_mult: number;
      zipf_s: number;
      hot_set_size: number;
      hot_share: number;
      status_poll_mult: number;
      dashboard_refresh_s: number;
    }[];
    calibration: Record<string, unknown>;
  };
  models: ModelRun[];
  overnight: {
    meta: Record<string, unknown>;
    race: Record<string, RaceRow[]>;
    race_groups: { shape: string; group: number; seconds: number; runs: number }[];
    guard: GuardRow[];
    decisions: Record<string, Record<string, { decision: string; candidate: string | null }>>;
    rq5_flips: Record<string, { normal_pass: number; flash_fail_or_block: number }>;
  };
  equivalence: {
    tiers: Record<
      string,
      { false_accept_count: number; trap_count: number; false_block_count: number; equivalent_count: number }
    >;
    pairs: {
      id: string;
      shape: string | null;
      note: string | null;
      expected: string;
      label: string;
      tier_reached: number | null;
      reason: string | null;
    }[];
  };
  ground_truth: {
    meta: { seed: number; replays: number; delta: number; alpha: number; max_blocks: number };
    candidates: Record<string, GtCandidate>;
    blocks: Record<string, Record<string, Record<string, number[]>>>;
    rq2_real: Record<string, { false_apply: RateStat; false_block: RateStat; mean_blocks: number }>;
    rq5: Record<
      string,
      {
        verdicts: Record<string, Record<string, number>>;
        normal_pass: number;
        flip_given_normal_pass: Record<string, { k: number; rate: number }>;
      }
    >;
    rq2_sim: {
      noise_levels: number[];
      harmful: number[];
      harmless: number[];
      trials: number;
      deciders: Record<
        string,
        {
          label: string;
          by_noise: Record<string, { false_apply: number; false_block: number; mean_runs: number }>;
        }
      >;
    };
  };
  rq3: {
    meta: Record<string, unknown>;
    summary: Record<string, { median_sd: number; flip_rate: number }>;
    cells: ({ candidate: string; profile: string; blocks: number } & Record<
      string,
      unknown
    >)[];
  };
  monitor: Record<string, unknown>;
  agmarknet: {
    decision: { count: number; outcome: string; queries_evaluated: string[] };
    scales: Record<string, Record<string, { median_ms: number; bottleneck: boolean }>>;
  } | null;
}

let cache: Promise<Study> | null = null;

export function loadStudy(): Promise<Study> {
  if (!cache) {
    cache = fetch("/study.json").then((r) => {
      if (!r.ok) throw new Error(`study.json: ${r.status}`);
      return r.json() as Promise<Study>;
    });
    cache.catch(() => {
      cache = null;
    });
  }
  return cache;
}

export function useStudy(): { data: Study | null; error: string | null } {
  const [data, setData] = useState<Study | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    loadStudy()
      .then((d) => live && setData(d))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, []);
  return { data, error };
}

export const SHAPES: Record<string, { label: string; question: string; pattern: string }> = {
  recent_orders: {
    label: "Recent orders",
    question: "A customer's 20 most recent orders in the last 30 days",
    pattern: "Lookup by customer, sorted by time",
  },
  delivered_yesterday: {
    label: "Delivered yesterday",
    question: "Orders delivered yesterday per store, with revenue",
    pattern: "Date-range totals",
  },
  stockouts_15m: {
    label: "Stock-outs (15 min)",
    question: "Products that went out of stock in the last 15 minutes",
    pattern: "Recent changes, filtered",
  },
  hourly_sales: {
    label: "Hourly sales",
    question: "Hourly orders and revenue per store, last 24 hours",
    pattern: "Time-bucketed totals",
  },
  open_order_customers: {
    label: "Open-order customers",
    question: "Customers in a city who have an open order",
    pattern: "Join + status filter",
  },
  payout_report: {
    label: "Payout report",
    question: "Delivered-order payouts per store over 7 days",
    pattern: "Join + totals",
  },
  top_products_store: {
    label: "Top products",
    question: "Top 20 products by units at one store, last 7 days",
    pattern: "Top-N ranking",
  },
  picker_queue: {
    label: "Picker queue",
    question: "Orders waiting to be picked at one store",
    pattern: "Live operational read",
  },
};

export const TXNS: Record<string, { label: string; what: string; share: number }> = {
  place_order: { label: "Place order", what: "Create an order and reserve stock for 2–4 items", share: 45 },
  update_status: { label: "Update status", what: "Move an order one delivery step forward", share: 20 },
  order_status: { label: "Check status", what: "Read one order's current state", share: 15 },
  stock_decrement: { label: "Decrement stock", what: "Take one item out of a store's stock", share: 15 },
  picker_queue_read: { label: "Picker queue read", what: "Read the next 50 open orders for a store", share: 5 },
};

export const PROFILE_LABEL: Record<string, string> = {
  normal: "Normal day",
  flash5: "Flash sale 5×",
  flash10: "Flash sale 10×",
  flash20: "Flash sale 20×",
};

export const PROFILES = ["normal", "flash5", "flash10", "flash20"];

export function modelLabel(study: Study, id: string): string {
  return study.models.find((m) => m.id === id)?.label ?? id.replace(/^(ollama|opencode)_/, "");
}

export function pct(x: number | null | undefined, digits = 1): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "–";
  const v = x * 100;
  return `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`;
}

export function shortSql(sql: string): string {
  return sql
    .replace(/CREATE INDEX\s+(\S+\s+)?ON\s+(public\.)?/i, "")
    .replace(/USING btree/i, "")
    .replace(/\s+/g, " ")
    .trim();
}

/** One-sided 95% t critical values by degrees of freedom (linear interpolation between rows). */
const T95: [number, number][] = [
  [1, 6.314], [2, 2.92], [3, 2.353], [4, 2.132], [5, 2.015], [6, 1.943], [7, 1.895],
  [8, 1.86], [9, 1.833], [10, 1.812], [12, 1.782], [15, 1.753], [20, 1.725],
  [25, 1.708], [30, 1.697], [40, 1.684], [60, 1.671], [1000, 1.646],
];

export function tCrit(df: number): number {
  if (df <= 1) return T95[0][1];
  for (let i = 1; i < T95.length; i++) {
    const [d1, t1] = T95[i - 1];
    const [d2, t2] = T95[i];
    if (df <= d2) return t1 + ((df - d1) / (d2 - d1)) * (t2 - t1);
  }
  return 1.645;
}

export function meanSd(xs: number[]): { mean: number; sd: number } {
  const n = xs.length;
  if (!n) return { mean: 0, sd: 0 };
  const mean = xs.reduce((a, b) => a + b, 0) / n;
  const sd = n > 1 ? Math.sqrt(xs.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1)) : 0;
  return { mean, sd };
}
