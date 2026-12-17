import { useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Next, Slider, Steps, StudyPage } from "../ui";
import { PROFILES, PROFILE_LABEL, TXNS } from "../data";
import { GT_DESC } from "./Guard";

const METHOD: Record<string, string> = {
  mars_guard: "Our guard",
  advisor_guard: "Our guard",
  single_run: "Single run",
  median5_band: "Median of 5, within a band",
  threshold10: "Within 10%",
  threshold2x: "Within 2×",
  ttest_fixed: "Plain t-test (fail-open)",
  ni_fixed40: "Fixed 40-block test",
};

export default function GuardAccuracy() {
  const [delta, setDelta] = useState(5);
  const [noiseIdx, setNoiseIdx] = useState(2);
  return (
    <StudyPage
      step="Proof · research question 2"
      title="Is the guard right?"
      lead="A guard is only useful if it is accurate. We tested the tester: does it invent harm that is not there, does it catch harm that is, and does it beat the simpler methods people actually use?"
    >
      {(s) => {
        const gt = s.ground_truth;
        const cands = Object.keys(gt.candidates);
        const real = Object.entries(gt.rq2_real).map(([k, v]) => ({
          name: METHOD[k] ?? k,
          "Harmful approved": Math.round(v.false_apply.rate * 1000) / 10,
          "Harmless blocked": Math.round(v.false_block.rate * 1000) / 10,
          blocks: Math.round(v.mean_blocks),
        }));
        const lvl = gt.rq2_sim.noise_levels[noiseIdx];
        const simKeys = ["advisor_guard", "single_run", "median5_band", "threshold10", "threshold2x", "ttest_fixed", "ni_fixed40"];
        const sim = simKeys
          .filter((k) => gt.rq2_sim.deciders[k])
          .map((k) => {
            const by = gt.rq2_sim.deciders[k].by_noise;
            const v = Object.entries(by).find(([key]) => Number(key) === lvl)?.[1];
            return {
              name: METHOD[k] ?? k,
              "Harmful approved": v ? Math.round(v.false_apply * 1000) / 10 : 0,
              "Harmless blocked": v ? Math.round(v.false_block * 1000) / 10 : 0,
            };
          });
        return (
          <>
            <Card title="How we built and checked it">
              <Steps
                items={[
                  ["Maths first, on simulated data", "Before trusting real measurements, the statistics were tested on simulated blocks with known effects and noise."],
                  ["A/A test", "Guard a change that does nothing (an index on customers' city). It must pass, and it did: drift between −0.7% and +1.3%."],
                  ["Flaw found: reusing copies", "Results from one block leaked into the next (correlation up to +0.31). Fix: two fresh copies for every block."],
                  ["Flaw found: carryover", "The second side inherited the first side's unwritten pages. Fix: flush + 3-second washout + alternate which side goes first."],
                  ["Planted harm", "Add indexes whose cost we know and check the guard: +0.5% passed every time; +6.5% failed 88% and was blocked 12%, never passed."],
                  ["Peeking fixed properly", "Replaced a crude correction with calibrated O'Brien-Fleming boundaries: measured false-approval rate 4.92% for a 5% target."],
                  ["Ground truth on real data", "7 planted index sets × 4 traffic levels × 50 blocks = 1,400 real recorded blocks. The 50-block average of each cell is the 'truth'; then every method is replayed 500 times on random subsets of those blocks."],
                ]}
              />
            </Card>

            <Card title="The ground truth: real cost of each planted change" sub="Worst slowdown among the 5 transactions, from 50 blocks per cell. Move the margin to see which cells count as harmful.">
              <Slider label="Harmful if slower than" value={delta} min={1} max={15} onChange={setDelta} format={(v) => `${v}%`} hint="we used 5%" />
              <div className="scroll-x">
                <table className="table heat">
                  <thead>
                    <tr><th>Planted change</th>{PROFILES.map((p) => <th key={p}>{PROFILE_LABEL[p]}</th>)}</tr>
                  </thead>
                  <tbody>
                    {cands.map((c) => (
                      <tr key={c}>
                        <td><strong>{c}</strong> <span className="small">{GT_DESC[c]}</span></td>
                        {PROFILES.map((p) => {
                          const cell = gt.candidates[c].profiles[p];
                          const v = cell.worst_effect * 100;
                          const harmful = v > delta;
                          return (
                            <td key={p} className={harmful ? "hot" : "cool"} title={`worst: ${TXNS[cell.worst_txn]?.label}`}>
                              {v > 0 ? "+" : ""}{v.toFixed(1)}%
                              <div className="small">{TXNS[cell.worst_txn]?.label}</div>
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="small">
                The "A" sets put extra indexes on the busy orders table. Look at A1 and A2: under the 5% margin on a normal day,
                around 10–12% under 5× and 10× traffic, and almost nothing at 20×.
              </p>
            </Card>

            <Card title="Our guard vs simpler methods, on the real blocks" sub="2,000 harmful and 1,500 harmless replays per method. Lower is better for both bars.">
              <div style={{ height: 300 }}>
                <ResponsiveContainer>
                  <BarChart data={real} margin={{ bottom: 40 }}>
                    <CartesianGrid stroke={CHART.grid} vertical={false} />
                    <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} angle={-15} textAnchor="end" />
                    <YAxis tickFormatter={(v) => `${v}%`} width={44} />
                    <Tooltip formatter={(v) => `${v}%`} />
                    <Legend verticalAlign="top" />
                    <Bar dataKey="Harmful approved" fill={CHART.bad} radius={[4, 4, 0, 0]} />
                    <Bar dataKey="Harmless blocked" fill={CHART.warn} radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <Callout tone="good">
                Our guard approved 0 of 2,000 harmful replays (upper bound 0.19%). "Within 2×", a common rule of thumb, approved
                every harmful one. A single run blocked 43% of good fixes. Our 10% false blocks came almost all from B1, whose true
                cost (+2.6%) sits close to the margin. On this set the effects are large, so a plain t-test also looked perfect.
                The simulation below shows where it breaks.
              </Callout>
            </Card>

            <Card title="Under more noise: simulation" sub={`${gt.rq2_sim.trials} trials per effect size, harmful effects ${gt.rq2_sim.harmful.map((x) => `${x * 100}%`).join(", ")} and harmless ${gt.rq2_sim.harmless.map((x) => `${x * 100}%`).join(", ")}, with noise drawn from our real A/A measurements.`}>
              <Slider
                label="Extra measurement noise"
                value={noiseIdx}
                min={0}
                max={gt.rq2_sim.noise_levels.length - 1}
                onChange={setNoiseIdx}
                format={(i) => `${(gt.rq2_sim.noise_levels[i] * 100).toFixed(1)}% (SD of each block)`}
              />
              <div style={{ height: 300 }}>
                <ResponsiveContainer>
                  <BarChart data={sim} margin={{ bottom: 40 }}>
                    <CartesianGrid stroke={CHART.grid} vertical={false} />
                    <XAxis dataKey="name" tick={{ fontSize: 11 }} interval={0} angle={-15} textAnchor="end" />
                    <YAxis tickFormatter={(v) => `${v}%`} width={44} domain={[0, 100]} />
                    <Tooltip formatter={(v) => `${v}%`} />
                    <Legend verticalAlign="top" />
                    <Bar dataKey="Harmful approved" fill={CHART.bad} radius={[4, 4, 0, 0]} />
                    <Bar dataKey="Harmless blocked" fill={CHART.warn} radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <p className="small">
                As noise grows, simple rules start approving harm or blocking good fixes. The guard keeps harmful approvals near
                zero and pays for it by measuring longer, which is the trade-off we want for production.
              </p>
            </Card>
            <Next to="/proof/flash-sales" label="Why flash sales matter" />
          </>
        );
      }}
    </StudyPage>
  );
}
