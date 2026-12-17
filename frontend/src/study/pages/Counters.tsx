import { useState } from "react";
import { Bar, BarChart, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Explain, Segmented, StudyPage, Verdict } from "../ui";
import { PROFILES, PROFILE_LABEL } from "../data";

const SIGNALS: [string, string][] = [
  ["time", "Time"],
  ["buffers", "Pages read"],
  ["dirtied", "Pages changed"],
  ["wal", "Log bytes written"],
];

type Sig = { mean_pct: number; sd: number; full_verdict: string };

export default function Counters() {
  const [sig, setSig] = useState("wal");
  return (
    <StudyPage
      step="Proof · research question 3"
      title="Could we count work instead of timing it?"
      lead="Time is noisy. The database also reports how much work it did: pages read, pages changed, bytes written to its log. Those counts might be steadier. We checked, using the counters already recorded in the 1,400 ground-truth blocks."
    >
      {(s) => {
        const sd = SIGNALS.map(([k, label]) => ({ k, label, sd: s.rq3.summary[k]?.median_sd ?? 0 }));
        const cells = s.rq3.cells;
        const truth = (c: string, p: string) => s.ground_truth.candidates[c]?.profiles[p]?.label;
        let wrong = 0;
        let total = 0;
        cells.forEach((c) => {
          const v = (c[sig] as Sig | undefined)?.full_verdict;
          const t = truth(c.candidate, c.profile);
          if (!v || !t || t === "borderline") return;
          total++;
          if ((t === "harmful") !== (v === "FAIL")) wrong++;
        });
        return (
          <>
            <Card title="The signals">
              <Explain
                items={[
                  ["Time", "What customers feel. Total transaction time per block (here summed over all 5 transactions, because the counters can only be read as totals)."],
                  ["Pages read", "Memory pages the database touched."],
                  ["Pages changed", "Pages modified, which must later be written to disk."],
                  ["Log bytes", "Bytes written to the write-ahead log, which grows with every index that must be updated."],
                ]}
              />
            </Card>
            <Card title="Steadiness: how much each signal varies between blocks" sub="Median standard deviation of the per-block log ratio across the 28 change × traffic cells. Lower is steadier.">
              <div style={{ height: 220 }}>
                <ResponsiveContainer>
                  <BarChart data={sd} margin={{ top: 24 }}>
                    <XAxis dataKey="label" />
                    <YAxis hide />
                    <Tooltip formatter={(v) => Number(v).toFixed(4)} />
                    <Bar dataKey="sd" radius={[4, 4, 0, 0]}>
                      {sd.map((x) => <Cell key={x.k} fill={x.k === "time" ? CHART.accent : CHART.accent2} />)}
                      <LabelList dataKey="sd" position="top" formatter={(v) => Number(v).toFixed(3)} fontSize={12} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <p className="small">Log bytes and changed pages vary about 40% less than time. On steadiness alone they win.</p>
            </Card>
            <Card title="But do they give the right answer?" sub="Each signal's verdict from all 50 blocks of a cell, next to the true label (borderline cells left out of the count).">
              <Segmented value={sig} options={SIGNALS} onChange={setSig} />
              <Callout tone={wrong ? "bad" : "good"}>
                Deciding on {SIGNALS.find(([k]) => k === sig)?.[1].toLowerCase()} gets {wrong} of {total} cells wrong.
                {sig === "time" &&
                  " Total time is also misleading here: summed over all 5 transactions, the large speed-up on the picker-queue read hides the slowdown on order status. That is exactly why the real guard judges each transaction separately."}
              </Callout>
              <div className="scroll-x">
                <table className="table compact">
                  <thead>
                    <tr><th>Change</th>{PROFILES.map((p) => <th key={p}>{PROFILE_LABEL[p]}</th>)}</tr>
                  </thead>
                  <tbody>
                    {[...new Set(cells.map((c) => c.candidate))].map((cand) => (
                      <tr key={cand}>
                        <td><strong>{cand}</strong></td>
                        {PROFILES.map((p) => {
                          const c = cells.find((x) => x.candidate === cand && x.profile === p);
                          const v = c?.[sig] as Sig | undefined;
                          const t = truth(cand, p);
                          const bad = v && t && t !== "borderline" && (t === "harmful") !== (v.full_verdict === "FAIL");
                          return (
                            <td key={p} className={bad ? "hot" : ""}>
                              <Verdict state={v?.full_verdict} /> <span className="small">{v ? `${v.mean_pct > 0 ? "+" : ""}${v.mean_pct.toFixed(1)}%` : ""}</span>
                              <div className="small">truth: {t}</div>
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Callout tone="warn" title="Conclusion">
                Work counters are steadier but not valid. They fail the harmless B1 on a normal day (it changes more pages but is
                not slower), and they pass the harmful A1 and A2 under flash sales, where the database did about a quarter{" "}
                <em>less</em> work yet customers waited longer. We do not know why for certain; a likely cause is PostgreSQL's
                hint-bit bookkeeping. Time stays the deciding signal; counters are kept for diagnosis.
              </Callout>
            </Card>
          </>
        );
      }}
    </StudyPage>
  );
}
