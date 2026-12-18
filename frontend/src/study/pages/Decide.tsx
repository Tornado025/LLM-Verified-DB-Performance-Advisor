import { useState } from "react";
import { Bar, BarChart, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Explain, Next, Slider, Steps, StudyPage, Verdict } from "../ui";
import { SHAPES } from "../data";

const DECISION_LABEL: Record<string, string> = {
  apply_index: "index",
  apply_rewrite: "rewrite",
  block: "blocked",
  pending: "not guarded",
};

export default function Decide() {
  const [ratio, setRatio] = useState(80);
  return (
    <StudyPage
      step="Stage 6"
      title="Decide and confirm"
      lead="After the race and the guard, one rule picks the winner for each report. A rewrite is preferred when it is nearly as fast, because a rewrite adds no work to customer orders. Then the winner is measured once more on brand-new copies."
    >
      {(s) => {
        const payout = s.overnight.race.payout_report ?? [];
        const rw = payout.filter((r) => r.kind === "rewrite" && r.state === "PASS");
        const bestRw = Math.max(...rw.map((r) => -(r.mean_rel ?? 0)), 0);
        const idx = s.overnight.guard.filter((g) => g.shape === "payout_report" && g.overall === "PASS");
        const bestIdx = Math.max(...idx.map((g) => -(g.race_mean_rel ?? 0)), 0);
        const rewriteWins = bestRw >= (ratio / 100) * bestIdx;
        const chart = [
          { name: "Best tested rewrite", value: Math.round(bestRw * 1000) / 10, kind: "rewrite" },
          { name: "Best guarded index", value: Math.round(bestIdx * 1000) / 10, kind: "index" },
          { name: `${ratio}% of the index`, value: Math.round(bestIdx * ratio * 10) / 10, kind: "bar" },
        ];
        const models = s.models;
        return (
          <>
            <Card title="The decision rule">
              <Steps
                items={[
                  ["Collect the survivors", "Rewrites that passed equivalence and the race, and indexes that passed the race and the guard."],
                  ["Prefer a rewrite if it is close", "If the best rewrite gets at least 80% of the best index's speed-up, choose the rewrite: it costs customer orders nothing and needs no guard."],
                  ["Otherwise the best safe index", "The fastest index that passed the guard at all four traffic levels."],
                  ["Otherwise block", "If nothing survived, the report keeps running as it is. That is a valid outcome, not a failure."],
                ]}
              />
            </Card>

            <Card title="Try the rule on Payout report" sub="Real numbers from the overnight run: race speed-ups of the best tested rewrite and the best index that passed the guard.">
              <Slider label="Prefer a rewrite if it reaches at least" value={ratio} min={0} max={100} step={5} onChange={setRatio} format={(v) => `${v}% of the index's gain`} hint="we used 80%" />
              <div style={{ height: 200 }}>
                <ResponsiveContainer>
                  <BarChart data={chart} layout="vertical" margin={{ left: 10, right: 50 }}>
                    <XAxis type="number" hide domain={[0, 100]} />
                    <YAxis type="category" dataKey="name" width={170} tick={{ fontSize: 13, fill: CHART.ink }} />
                    <Tooltip formatter={(v) => `${v}% faster`} />
                    <Bar dataKey="value" radius={[0, 4, 4, 0]}>
                      {chart.map((c) => (
                        <Cell key={c.name} fill={c.kind === "bar" ? CHART.grid : c.kind === "rewrite" ? (rewriteWins ? CHART.good : CHART.neutral) : rewriteWins ? CHART.neutral : CHART.good} />
                      ))}
                      <LabelList dataKey="value" position="right" formatter={(v) => `${v}%`} fontSize={12} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <Callout tone="info">
                At {ratio}%, the {rewriteWins ? "rewrite" : "index"} wins. The rewrite is {Math.round(bestRw * 100)}% faster
                and adds no write cost; the index is {Math.round(bestIdx * 100)}% faster and passed the guard. With our 80%
                rule the index wins, because the rewrite gives up too much speed.
              </Callout>
            </Card>

            <Card title="What each model ended with" sub="For each model, the decision per report if only that model's suggestions had been used. 'Not guarded' means its best fix was not among the 3 per report we had time to guard.">
              <div className="scroll-x">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Model</th>
                      {Object.values(SHAPES).map((v) => <th key={v.label}>{v.label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {models.map((m) => (
                      <tr key={m.id}>
                        <td><strong>{m.label}</strong></td>
                        {Object.keys(SHAPES).map((k) => {
                          const d = s.overnight.decisions[m.id]?.[k]?.decision ?? "pending";
                          return (
                            <td key={k}>
                              <Verdict state={d === "apply_index" || d === "apply_rewrite" ? "PASS" : d === "block" ? "BLOCK" : "–"} />
                              <div className="small">{DECISION_LABEL[d] ?? d}</div>
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>

            <Card title="Confirm: re-measure the winner">
              <Explain
                items={[
                  ["Winner's curse", "The fix that wins a race of noisy measurements is partly the one that got lucky, so its measured speed-up is a little too good."],
                  ["The fix", "Measure the chosen fix again, on brand-new copies, with a fixed number of balanced pairs and no early stopping. That estimate is independent of the selection, and it is the one quoted to the approver."],
                  ["It never overrules safety", "Confirmation only corrects the speed-up number. Whether customers are safe is the guard's decision."],
                ]}
              />
              <Callout tone="warn" title="Honest status">
                The confirmation step is built and tested, but it was not run on the overnight AI fixes. The speed-ups shown
                for those are race estimates.
              </Callout>
            </Card>
            <Next to="/step/monitor" label="Approve, apply and watch" />
          </>
        );
      }}
    </StudyPage>
  );
}
