import { useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { PROFILES, PROFILE_LABEL, TXNS, useStudy } from "./data";
import { CHART, Segmented, Stats } from "./ui";

const COLORS = ["#2563eb", "#15803d", "#d97706", "#7c3aed", "#0891b2"];

/** Traffic recorded during the guard runs (unchanged copy, 50 blocks per level). */
export function RecordedTraffic({ title = "Recorded traffic" }: { title?: string }) {
  const { data } = useStudy();
  const [profile, setProfile] = useState("flash10");
  const [metric, setMetric] = useState<"mean_ms" | "p95_ms">("mean_ms");
  const blocks = data?.traffic?.[profile] ?? [];
  if (!data?.traffic) return null;
  const txns = Object.keys(TXNS).filter((t) => t !== "picker_queue_read");
  const rows = blocks.map((b, i) => {
    const r: Record<string, number | null> = { n: i + 1, tps: b.tps };
    txns.forEach((t) => (r[t] = b[metric][t] ?? null));
    return r;
  });
  const avg = (xs: (number | null)[]) => {
    const v = xs.filter((x): x is number => x !== null);
    return v.length ? v.reduce((a, b) => a + b, 0) / v.length : 0;
  };
  const day = blocks[0]?.at ? new Date(blocks[0].at).toLocaleDateString() : "";
  return (
    <section className="card recorded">
      <div className="card-head">
        <h2>{title}</h2>
        <p>
          Customer transactions replayed against the database during an earlier run ({day}), 50 blocks of 8 seconds per
          traffic level.
        </p>
      </div>
      <div className="controls">
        <Segmented label="Traffic" value={profile} options={PROFILES.map((p) => [p, PROFILE_LABEL[p]] as [string, string])} onChange={setProfile} />
        <Segmented label="Show" value={metric} options={[["mean_ms", "Average"], ["p95_ms", "Slowest 5%"]]} onChange={(v) => setMetric(v as "mean_ms" | "p95_ms")} />
      </div>
      <Stats
        items={[
          [`${Math.round(avg(blocks.map((b) => b.tps)))} /s`, "transactions per second"],
          [Math.round(avg(blocks.map((b) => b.completed))).toLocaleString(), "transactions per block"],
          [`${avg(blocks.map((b) => b.mean_ms.place_order ?? null)).toFixed(1)} ms`, "average place order"],
          [`${avg(blocks.map((b) => b.lag_p95_ms)).toFixed(1)} ms`, "queue delay (95th pct)"],
        ]}
      />
      <div style={{ height: 280 }}>
        <ResponsiveContainer>
          <LineChart data={rows} margin={{ top: 10, right: 20, left: 0 }}>
            <CartesianGrid stroke={CHART.grid} />
            <XAxis dataKey="n" label={{ value: "block", position: "insideBottom", offset: -2, fontSize: 12 }} />
            <YAxis width={48} tickFormatter={(v) => `${v} ms`} />
            <Tooltip formatter={(v, name) => [`${Number(v).toFixed(2)} ms`, TXNS[String(name)]?.label ?? name]} labelFormatter={(l) => `block ${l}`} />
            <Legend formatter={(v) => TXNS[String(v)]?.label ?? v} />
            {txns.map((t, i) => (
              <Line key={t} dataKey={t} stroke={COLORS[i]} strokeWidth={2} dot={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </section>
  );
}
