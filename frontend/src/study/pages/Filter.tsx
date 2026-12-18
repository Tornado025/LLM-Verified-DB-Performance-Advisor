import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Explain, Next, Select, Steps, StudyPage } from "../ui";
import { SHAPES } from "../data";

export default function Filter() {
  const [model, setModel] = useState("ollama_llama3.1_8b");
  return (
    <StudyPage
      step="Stage 2"
      title="Safety and plan filter"
      lead="Before anything runs, each suggestion must pass two cheap checks: is it a statement we allow at all, and would it actually change how the report runs? Most bad or useless ideas die here, at no measurement cost."
    >
      {(s) => {
        const rows = s.models.map((m) => {
          const sum = (key: string, from: "kept" | "rejected") =>
            m.shapes.reduce((a, x) => a + (x[from][key] ?? 0), 0);
          const kept = m.shapes.reduce((a, x) => a + Object.values(x.kept).reduce((p, q) => p + q, 0), 0);
          return {
            label: m.label,
            Kept: kept,
            "Unsafe (blocked)": sum("rejected_safety", "rejected"),
            "Broken SQL": sum("rejected_invalid_ddl", "rejected"),
            Duplicate: sum("skipped_duplicate", "rejected"),
          };
        });
        const m = s.models.find((x) => x.id === model) ?? s.models[0];
        const reasons: Record<string, number> = {};
        m.shapes.forEach((x) => x.safety_reasons.forEach(([r, n]) => (reasons[r] = (reasons[r] ?? 0) + n)));
        const reasonRows = Object.entries(reasons).sort((a, b) => b[1] - a[1]).slice(0, 8);
        return (
          <>
            <Card title="Check 1: the safety allowlist">
              <p>
                Every suggestion is parsed as SQL (not matched as text) and checked against a short list of what is
                allowed. Anything not on the list is rejected. It is fail-closed: if the parser is unsure, the answer is
                no.
              </p>
              <div className="grid2">
                <div>
                  <h3>Allowed</h3>
                  <ul className="ticks">
                    <li>Exactly one statement, with no SQL comments</li>
                    <li>A normal B-tree index on 1–4 columns (not unique, no special options)</li>
                    <li>Refreshing table statistics on one known table</li>
                    <li>Extended statistics on two or more columns</li>
                    <li>A rewritten read-only query that uses only approved functions</li>
                  </ul>
                </div>
                <div>
                  <h3>Rejected</h3>
                  <ul className="crosses">
                    <li>Anything that writes, deletes or changes data</li>
                    <li>Changing tables (ALTER TABLE), dropping anything</li>
                    <li>Unique or non-B-tree indexes, custom options</li>
                    <li>Several statements at once, or hidden comments</li>
                    <li>Functions outside the approved list</li>
                  </ul>
                </div>
              </div>
              <Callout tone="info">
                Passing this check only means "safe to try on a copy". It says nothing about whether the fix is correct or
                fast. That is what the later stages measure.
              </Callout>
            </Card>

            <Card title="What each model's suggestions ran into" sub="All 8 reports, 15 Dec run on the Instacart data.">
              <div style={{ height: 320 }}>
                <ResponsiveContainer>
                  <BarChart data={rows} layout="vertical" margin={{ left: 10, right: 20 }}>
                    <CartesianGrid stroke={CHART.grid} horizontal={false} />
                    <XAxis type="number" />
                    <YAxis type="category" dataKey="label" width={140} tick={{ fontSize: 12, fill: CHART.ink }} />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="Kept" stackId="a" fill={CHART.good} />
                    <Bar dataKey="Unsafe (blocked)" stackId="a" fill={CHART.bad} />
                    <Bar dataKey="Broken SQL" stackId="a" fill={CHART.warn} />
                    <Bar dataKey="Duplicate" stackId="a" fill={CHART.neutral} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <p className="small">
                The small local models wrote dozens of statements the allowlist blocked; the hosted models wrote almost
                none. Duplicates are the same idea proposed again and are free to drop.
              </p>
            </Card>

            <Card title="Why suggestions were blocked" sub="The exact reasons the allowlist gave, per model.">
              <Select label="Model" value={model} options={s.models.map((x) => [x.id, x.label] as [string, string])} onChange={setModel} />
              {reasonRows.length === 0 ? (
                <Callout tone="good">{m.label} wrote nothing unsafe on these 8 reports.</Callout>
              ) : (
                <table className="table">
                  <thead><tr><th>Reason</th><th>Times</th></tr></thead>
                  <tbody>
                    {reasonRows.map(([r, n]) => (
                      <tr key={r}><td><code>{r}</code></td><td>{n}</td></tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>

            <Card title="Check 2: does it change the plan at all?">
              <Steps
                items={[
                  ["Create a hypothetical index", "An extension called HypoPG lets PostgreSQL pretend an index exists without building it. It costs nothing and takes milliseconds."],
                  ["Ask the planner again", "We re-plan the report with the pretend index in place."],
                  ["Compare the plans", "If the plan is the same as before, the index cannot help this report, so it is dropped without spending any measurement time. If several suggestions lead to the same new plan, only one goes forward."],
                ]}
              />
              <Explain
                items={[
                  ["Query plan", "PostgreSQL's step-by-step recipe for running a query: which index to use, in which order to join tables."],
                  ["Why this matters", "Measuring is the expensive part (seconds to minutes per fix). Removing useless fixes first keeps the race and the guard small."],
                ]}
              />
              <p className="small">
                Example from the log: on "{SHAPES.delivered_yesterday.label}", Gemini's index did not change the plan and
                was dropped; its rewrite went on to the equivalence test.
              </p>
            </Card>
            <Next to="/step/equivalence" label="Equivalence" />
          </>
        );
      }}
    </StudyPage>
  );
}
