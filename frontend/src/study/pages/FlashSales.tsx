import { useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Next, Segmented, StudyPage } from "../ui";
import { PROFILES, PROFILE_LABEL } from "../data";
import { GT_DESC } from "./Guard";

const LINE: Record<string, string> = {
  A1: "#dc2626",
  A2: "#ea580c",
  A4: "#b91c1c",
  A8: "#7f1d1d",
  B1: "#2563eb",
  C1: "#16a34a",
  C2: "#0891b2",
};

export default function FlashSales() {
  const [only, setOnly] = useState("normal");
  return (
    <StudyPage
      step="Proof · research question 5"
      title="Why flash sales matter"
      lead="The main finding: a change that looks harmless on a normal day can slow customers badly during a flash sale. And the biggest spike is not the worst one, so you have to test several levels."
    >
      {(s) => {
        const gt = s.ground_truth;
        const data = PROFILES.map((p) => {
          const row: Record<string, string | number> = { profile: PROFILE_LABEL[p] };
          Object.entries(gt.candidates).forEach(([c, v]) => {
            row[c] = Math.round(v.profiles[p].worst_effect * 1000) / 10;
          });
          return row;
        });
        const harmfulAnywhere = Object.entries(gt.candidates).filter(([, v]) =>
          PROFILES.some((p) => v.profiles[p].worst_effect > 0.05),
        );
        const missed = harmfulAnywhere.filter(([, v]) => v.profiles[only].worst_effect <= 0.05);
        const llm = s.overnight.rq5_flips;
        return (
          <>
            <Card title="Cost of each planted change at each traffic level" sub="Worst slowdown among the 5 customer transactions (average of 50 real blocks). Red lines are the harmful sets, blue and green are harmless.">
              <div style={{ height: 320 }}>
                <ResponsiveContainer>
                  <LineChart data={data} margin={{ top: 10, right: 30 }}>
                    <CartesianGrid stroke={CHART.grid} />
                    <XAxis dataKey="profile" />
                    <YAxis tickFormatter={(v) => `${v}%`} width={44} />
                    <Tooltip formatter={(v, name) => [`${v}%`, `${name}: ${GT_DESC[String(name)] ?? ""}`]} />
                    <Legend />
                    <ReferenceLine y={5} stroke={CHART.ink} strokeDasharray="5 4" label={{ value: "+5% limit", position: "right", fontSize: 11 }} />
                    {Object.keys(gt.candidates).map((c) => (
                      <Line key={c} dataKey={c} stroke={LINE[c] ?? CHART.neutral} strokeWidth={2} dot={{ r: 3 }} />
                    ))}
                  </LineChart>
                </ResponsiveContainer>
              </div>
              <p className="small">
                The harm rises from a normal day to 5× and 10×, then nearly vanishes at 20×. We did not isolate why. Our hypothesis:
                at 5–10× the extra index work on each order competes with reads for memory and CPU, while at 20× everything is
                dominated by contention on the 10 hot stock rows, which the index does not change.
              </p>
            </Card>

            <Card title="What if you only tested at one traffic level?" sub="Pick the single level you would test at. Harmful changes (over +5% somewhere) that look fine at that level are missed.">
              <Segmented value={only} options={PROFILES.map((p) => [p, PROFILE_LABEL[p]] as [string, string])} onChange={setOnly} />
              <Callout tone={missed.length ? "bad" : "good"}>
                {missed.length
                  ? `Testing only on "${PROFILE_LABEL[only]}" misses ${missed.length} of ${harmfulAnywhere.length} harmful changes: ${missed.map(([c]) => `${c} (${GT_DESC[c]})`).join(", ")}.`
                  : `"${PROFILE_LABEL[only]}" alone happens to catch all ${harmfulAnywhere.length} harmful changes here, but no single level does this reliably; the guard tests all four.`}
              </Callout>
            </Card>

            <Card title="Normal-day approvals that a flash sale reverses" sub="Out of 500 replays, how often the guard approved on a normal day, and how many of those approvals then failed under each flash sale.">
              <table className="table">
                <thead>
                  <tr><th>Planted change</th><th>Approved on a normal day</th>{PROFILES.slice(1).map((p) => <th key={p}>Then failed at {PROFILE_LABEL[p].replace("Flash sale ", "")}</th>)}</tr>
                </thead>
                <tbody>
                  {Object.entries(gt.rq5).map(([c, v]) => (
                    <tr key={c}>
                      <td><strong>{c}</strong> <span className="small">{GT_DESC[c]}</span></td>
                      <td>{v.normal_pass} of 500</td>
                      {PROFILES.slice(1).map((p) => {
                        const f = v.flip_given_normal_pass[p];
                        return <td key={p} className={f && f.rate > 0.5 ? "hot" : ""}>{f ? `${f.k} (${Math.round(f.rate * 100)}%)` : "–"}</td>;
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
              <Callout tone="warn" title="Read the A2 row">
                A normal-day test approved A2 in {gt.rq5.A2?.normal_pass} of 500 replays, about seven times in ten. Every one of
                those approvals failed at 5× and at 10×.
              </Callout>
            </Card>

            <Card title="The same pattern on the AI's own fixes">
              <p>
                Of the {llm.flash5?.normal_pass} AI fixes that passed on a normal day, {llm.flash5?.flash_fail_or_block} failed or
                were blocked at 5×, {llm.flash10?.flash_fail_or_block} at 10× and {llm.flash20?.flash_fail_or_block} at 20×. Every
                failure was on the order status column.
              </p>
            </Card>
            <Next to="/proof/counters" label="Work counters vs time" />
          </>
        );
      }}
    </StudyPage>
  );
}
