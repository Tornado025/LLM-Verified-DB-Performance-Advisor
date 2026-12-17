import { useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Explain, Next, Select, Slider, Steps, StudyPage } from "../ui";
import { SHAPES, type ShapeProposal } from "../data";

/** Where the sampling loop stops for a given patience and cap, replayed on a recorded curve. */
function stopAt(curve: number[], patience: number, kmax: number): { stop: number; plans: number; beyond: boolean } {
  let still = 0;
  for (let i = 0; i < curve.length && i < kmax; i++) {
    const gained = i === 0 ? curve[0] > 0 : curve[i] > curve[i - 1];
    still = gained ? 0 : still + 1;
    if (still >= patience) return { stop: i + 1, plans: curve[i], beyond: false };
  }
  const last = Math.min(curve.length, kmax);
  return { stop: last, plans: curve[last - 1] ?? 0, beyond: last < kmax && curve.length < kmax };
}

export default function Propose() {
  const [model, setModel] = useState("opencode_gemini-4-argon");
  const [shape, setShape] = useState("stockouts_15m");
  const [patience, setPatience] = useState(3);
  const [kmax, setKmax] = useState(10);
  return (
    <StudyPage
      step="Stage 1"
      title="Observe and propose"
      lead="First we measure the slow report as it is. Then we show the AI the same context a database expert would look at and ask it for fixes, sampling again and again until new answers stop adding new ideas."
    >
      {(s) => {
        const m = s.models.find((x) => x.id === model) ?? s.models[0];
        const sh: ShapeProposal | undefined = m.shapes.find((x) => x.shape === shape);
        const curve = sh?.curve ?? [];
        const sim = stopAt(curve, patience, kmax);
        const data = curve.map((v, i) => ({ sample: i + 1, plans: v }));
        const maxSamples = Math.max(...s.models.flatMap((x) => x.shapes.map((y) => y.samples)));
        return (
          <>
            <Card title="What happens">
              <Steps
                items={[
                  ["Observe", "Run the report on a throw-away copy, record how PostgreSQL executes it (its query plan) and how long it takes. This is the baseline everything is compared against."],
                  ["Build the context", "The AI sees the report's SQL, the size of each table, the indexes that already exist, the current plan, and which columns change often (an index on those costs more)."],
                  ["Ask for fixes", "It may suggest a new index, a statistics command, or a rewritten query. Each answer goes straight through the safety check on the next page."],
                  ["Keep sampling until saturated", "Models give different answers each time. We keep asking until a few answers in a row produce no new query plan, then stop. That avoids paying for repeat ideas while still catching the rarer good ones."],
                ]}
              />
              <Explain
                items={[
                  ["Distinct plan", "Two suggestions that make PostgreSQL run the report the same way count as one idea, even if the SQL text differs."],
                  ["Patience", "How many answers in a row may add nothing new before we stop. We used 3."],
                  ["Cap", "The most answers we ask for per report. We used 10."],
                ]}
              />
            </Card>

            <Card title="Try the stopping rule on a real run" sub="Pick a model and a report. The line is how many distinct plans it had found after each answer, recorded on 15 Dec. Move the sliders to see where sampling would stop.">
              <div className="controls">
                <Select label="Model" value={model} options={s.models.map((x) => [x.id, x.label] as [string, string])} onChange={setModel} />
                <Select label="Report" value={shape} options={Object.entries(SHAPES).map(([k, v]) => [k, v.label] as [string, string])} onChange={setShape} />
                <Slider label="Patience" value={patience} min={1} max={5} onChange={setPatience} hint="answers in a row with nothing new" />
                <Slider label="Cap" value={kmax} min={2} max={10} onChange={setKmax} hint="most answers per report" />
              </div>
              <div style={{ height: 240 }}>
                <ResponsiveContainer>
                  <LineChart data={data} margin={{ top: 10, right: 20, left: 0 }}>
                    <CartesianGrid stroke={CHART.grid} />
                    <XAxis dataKey="sample" label={{ value: "answer number", position: "insideBottom", offset: -2, fontSize: 12 }} />
                    <YAxis allowDecimals={false} width={40} />
                    <Tooltip formatter={(v) => [`${v} distinct plans`, ""]} labelFormatter={(l) => `after answer ${l}`} />
                    <Line type="stepAfter" dataKey="plans" stroke={CHART.accent} strokeWidth={2} dot={{ r: 4 }} />
                    <ReferenceLine x={sim.stop} stroke={CHART.warn} strokeDasharray="4 4" label={{ value: "stop", fill: CHART.warn, fontSize: 12 }} />
                  </LineChart>
                </ResponsiveContainer>
              </div>
              <Callout tone={sim.plans < (curve.at(-1) ?? 0) ? "warn" : "good"}>
                With patience {patience} and a cap of {kmax}, sampling stops after answer {sim.stop} with{" "}
                {sim.plans} distinct plan{sim.plans === 1 ? "" : "s"}. The real run (patience 3, cap 10) asked{" "}
                {sh?.samples} times and found {curve.at(-1) ?? 0}.
                {sim.plans < (curve.at(-1) ?? 0) && " Stopping earlier would have missed ideas."}
                {patience > 3 && " (The real run stopped at patience 3, so higher patience cannot be replayed past its end.)"}
                {sh && !sh.saturated && " This model was still producing new ideas when it hit the cap."}
              </Callout>
              {sh && sh.kept_sql.length > 0 && (
                <>
                  <h3>What it proposed that survived the filters</h3>
                  <ul className="sql-list">
                    {sh.kept_sql.map((q) => (
                      <li key={q}><code>{q}</code></li>
                    ))}
                  </ul>
                </>
              )}
            </Card>

            <Card title="How many answers each model needed" sub="Number of answers before saturation, per model and report. Darker = more answers. A ★ means it was still producing new ideas at the cap of 10.">
              <div className="scroll-x">
                <table className="table heat">
                  <thead>
                    <tr>
                      <th>Model</th>
                      {Object.values(SHAPES).map((v) => <th key={v.label}>{v.label}</th>)}
                      <th>Seconds per answer</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.models.map((mm) => (
                      <tr key={mm.id}>
                        <td><strong>{mm.label}</strong>{mm.local && <span className="tag">local</span>}</td>
                        {Object.keys(SHAPES).map((k) => {
                          const x = mm.shapes.find((y) => y.shape === k);
                          const a = x ? x.samples / maxSamples : 0;
                          return (
                            <td key={k} style={{ background: `rgba(37,99,235,${0.08 + a * 0.55})`, color: a > 0.7 ? "#fff" : undefined }}>
                              {x?.samples ?? "–"}{x && !x.saturated ? " ★" : ""}
                            </td>
                          );
                        })}
                        <td>{mm.median_s_per_call ?? "–"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="small">
                Four answers is the minimum: one useful answer, then three with nothing new. Hosted models mostly settled in
                4–5. The small local models and Qwen4-Max often hit the cap. DeepSeek took about 168 seconds per answer.
              </p>
            </Card>
            <Next to="/step/filter" label="Safety and plan filter" />
          </>
        );
      }}
    </StudyPage>
  );
}
