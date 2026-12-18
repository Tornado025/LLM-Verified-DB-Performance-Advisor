import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ErrorBar, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Explain, Next, Select, Slider, Stats, Steps, StudyPage } from "../ui";
import { SHAPES, modelLabel, shortSql } from "../data";

export default function Race() {
  const [shape, setShape] = useState("recent_orders");
  const [need, setNeed] = useState(0);
  return (
    <StudyPage
      step="Stage 4"
      title="Race: is the report really faster?"
      lead="Every surviving fix is timed against the original report on its own throw-away copy. One timing is noise, so we time in pairs, repeat, and stop as soon as the statistics are clear."
    >
      {(s) => {
        const all = Object.values(s.overnight.race).flat();
        const groups = s.overnight.race_groups;
        const rows = (s.overnight.race[shape] ?? [])
          .filter((r) => r.mean_rel !== null)
          .map((r) => {
            const speed = -(r.mean_rel ?? 0) * 100;
            const lo = -(r.upper ?? 0) * 100;
            const hi = -(r.lower ?? 0) * 100;
            return {
              ...r,
              name: `${r.kind === "rewrite" ? "Rewrite" : shortSql(r.sql).slice(0, 38)}`,
              speed: Math.round(speed * 10) / 10,
              lo,
              err: [Math.max(0, speed - lo), Math.max(0, hi - speed)],
              who: r.models.map((m) => modelLabel(s, m)).join(", "),
            };
          })
          .sort((a, b) => b.speed - a.speed);
        const meets = rows.filter((r) => r.state === "PASS" && r.lo >= need);
        return (
          <>
            <Card title="How one race works">
              <Steps
                items={[
                  ["Pair up", "For each fix, make a copy of the database with the fix and use the original as the comparison. Run the report on both, alternating which goes first."],
                  ["Measure the ratio", "Each pair gives one number: time with the fix ÷ time without it. Ratios cancel out the machine getting faster or slower over time."],
                  ["Repeat in rounds of 3", "After each round, compute a confidence interval for the average ratio. Stop when it is clear, with at least 6 and at most 60 runs."],
                  ["Drop the losers early", "Fixes that are confidently slower than the current leader, or not faster than the original, are dropped so time is spent on the promising ones. Up to 6 fixes race together."],
                ]}
              />
              <Explain
                items={[
                  ["PASS", "Confidently faster than the original report."],
                  ["Dropped", "Confidently worse than the leader, or not faster than the original."],
                  ["Multiple comparisons", "With 6 fixes racing, one could look good by luck. The confidence level is tightened (Bonferroni) so the chance of any false winner stays at 5%."],
                ]}
              />
            </Card>

            <Stats
              items={[
                [String(all.length), "fixes raced", "all 8 models, all 8 reports"],
                [String(groups.length), "race groups"],
                [groups.reduce((a, g) => a + (g.runs ?? 0), 0).toLocaleString(), "timed runs"],
                [String(all.filter((r) => r.state === "PASS").length), "proven faster"],
              ]}
            />

            <Card title="Race results per report" sub="Bars show how much faster the report got (average), and the line shows the confidence interval. Green = proven faster, amber = still undecided when dropped, red = slower than the original. Recorded 16 Dec.">
              <div className="controls">
                <Select label="Report" value={shape} options={Object.entries(SHAPES).map(([k, v]) => [k, v.label] as [string, string])} onChange={setShape} />
                <Slider
                  label="Require at least this speed-up, with confidence"
                  value={need}
                  min={0}
                  max={95}
                  step={5}
                  onChange={setNeed}
                  format={(v) => `${v}% faster`}
                />
              </div>
              <div style={{ height: Math.max(220, rows.length * 30 + 40) }}>
                <ResponsiveContainer>
                  <BarChart data={rows} layout="vertical" margin={{ left: 10, right: 30 }}>
                    <CartesianGrid stroke={CHART.grid} horizontal={false} />
                    <XAxis type="number" domain={[-50, 100]} tickFormatter={(v) => `${v}%`} />
                    <YAxis type="category" dataKey="name" width={260} tick={{ fontSize: 11, fill: CHART.ink }} />
                    <Tooltip
                      formatter={(v, _n, p) => [`${v}% faster (proposed by ${p.payload.who})`, p.payload.kind]}
                      labelFormatter={(_, p) => p?.[0]?.payload?.sql ?? ""}
                    />
                    <ReferenceLine x={0} stroke={CHART.ink} />
                    {need > 0 && <ReferenceLine x={need} stroke={CHART.accent} strokeDasharray="4 4" />}
                    <Bar dataKey="speed">
                      {rows.map((r) => (
                        <Cell
                          key={r.id}
                          fill={r.state === "PASS" ? (r.lo >= need ? CHART.good : CHART.accent2) : r.speed < 0 ? CHART.bad : CHART.warn}
                        />
                      ))}
                      <ErrorBar dataKey="err" direction="x" stroke={CHART.ink} width={4} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <Callout tone="info">
                {meets.length} of {rows.length} fixes for "{SHAPES[shape].label}" are proven at least {need}% faster
                (the lower end of their interval clears the line). The race only looks at the report. It says nothing about
                whether customer orders got slower. That is the guard's job.
              </Callout>
            </Card>
            <Next to="/step/guard" label="The guard" />
          </>
        );
      }}
    </StudyPage>
  );
}
