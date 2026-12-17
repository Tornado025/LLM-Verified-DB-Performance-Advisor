import { useState } from "react";
import { Bar, BarChart, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Next, Segmented, Slider, Steps, StudyPage, Verdict } from "../ui";
import { SHAPES } from "../data";

const TIER_NAME = [
  "Syntax and output shape",
  "Rewrite-rule checks",
  "Counterexample databases",
  "Full data, three time zones",
];

export default function Equivalence() {
  const [maxTier, setMaxTier] = useState(3);
  const [show, setShow] = useState<"trap" | "equivalent">("trap");
  return (
    <StudyPage
      step="Stage 3"
      title="Equivalence: does the rewrite give the same answers?"
      lead="An index never changes results, but a rewritten query can. A rewrite that is faster but subtly wrong (a missing row at midnight, a duplicated customer) is worse than no fix. So every rewrite must give identical results under four increasingly hard tests."
    >
      {(s) => {
        const pairs = s.equivalence.pairs;
        const traps = pairs.filter((p) => p.expected === "rejected");
        const good = pairs.filter((p) => p.expected !== "rejected");
        const survives = (t: number) => traps.filter((p) => (p.tier_reached ?? 99) > t).length;
        const chart = TIER_NAME.map((name, t) => ({ name: `Tier ${t}`, full: name, value: survives(t) }));
        const accepted = traps.filter((p) => (p.tier_reached ?? 99) > maxTier);
        const list = show === "trap" ? traps : good;
        return (
          <>
            <Card title="The four tiers">
              <Steps
                items={[
                  [`Tier 0 · ${TIER_NAME[0]}`, "Does it parse, and does it return the same columns in the same order?"],
                  [`Tier 1 · ${TIER_NAME[1]}`, "Known rewrite patterns have known conditions. Example: turning a subquery into a join is only safe if duplicates are removed. Rewrites outside the allowed patterns are rejected."],
                  [`Tier 2 · ${TIER_NAME[2]}`, "Both queries run on 50 small, randomly generated databases built to hit edge cases (NULLs, ties, empty groups, rows exactly at midnight), each under three time zones (UTC, India, Los Angeles). Any difference rejects the rewrite and keeps the counterexample."],
                  [`Tier 3 · ${TIER_NAME[3]}`, "Both queries run on the full database under the same three time zones and must match row for row."],
                ]}
              />
              <Callout tone="info">
                A rewrite that passes all four is labelled <strong>tested</strong>, never "proven". Testing can show a
                difference; it cannot prove there is none. A human still approves it.
              </Callout>
            </Card>

            <Card title="How well the tiers catch wrong rewrites" sub="We wrote 22 labelled rewrite pairs: 10 deliberately wrong (traps) and 12 correct. The bars show how many wrong rewrites are still accepted if testing stops after each tier.">
              <div style={{ height: 230 }}>
                <ResponsiveContainer>
                  <BarChart data={chart} margin={{ top: 24 }}>
                    <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                    <YAxis hide domain={[0, 10]} />
                    <Tooltip formatter={(v) => [`${v} of 10 wrong rewrites accepted`, ""]} labelFormatter={(_, p) => p?.[0]?.payload?.full ?? ""} />
                    <Bar dataKey="value" radius={[4, 4, 0, 0]}>
                      {chart.map((c, i) => (
                        <Cell key={i} fill={i <= maxTier ? (c.value > 0 ? CHART.bad : CHART.good) : CHART.grid} />
                      ))}
                      <LabelList dataKey="value" position="top" fontSize={13} formatter={(v) => `${v}/10`} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <Slider
                label="Stop testing after"
                value={maxTier}
                min={0}
                max={3}
                onChange={setMaxTier}
                format={(v) => `Tier ${v} · ${TIER_NAME[v]}`}
              />
              <Callout tone={accepted.length ? "bad" : "good"}>
                {accepted.length
                  ? `Stopping after tier ${maxTier} would accept ${accepted.length} wrong rewrite${accepted.length > 1 ? "s" : ""}: ${accepted.map((p) => p.note).join(" · ")}`
                  : `Testing through tier ${maxTier} catches all 10 wrong rewrites. None of the 12 correct rewrites was rejected at any tier.`}
              </Callout>
            </Card>

            <Card title="All 22 test pairs">
              <Segmented value={show} options={[["trap", "10 wrong rewrites"], ["equivalent", "12 correct rewrites"]]} onChange={setShow} />
              <table className="table">
                <thead><tr><th>Pair</th><th>Report</th><th>What is special about it</th><th>Result</th><th>Decided at</th></tr></thead>
                <tbody>
                  {list.map((p) => (
                    <tr key={p.id}>
                      <td>{p.id}</td>
                      <td>{SHAPES[p.shape ?? ""]?.label ?? p.shape}</td>
                      <td>{p.note}</td>
                      <td><Verdict state={p.label === "tested" ? "PASS" : "FAIL"} /></td>
                      <td>Tier {p.tier_reached}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>

            <Card title="On the AI's real rewrites">
              <p>
                Rewrites were rare and mostly lost. On "Delivered yesterday", every rewrite that passed equivalence was
                23–34% slower than the original. On "Payout report", 7 of 8 models proposed the same correct rewrite: it
                passed all tiers and was 19% faster, but an index was 63% faster. The local Llama model wrote 13 rewrites
                for "Delivered yesterday", and 12 of them gave wrong answers.
              </p>
            </Card>
            <Next to="/step/race" label="Race" />
          </>
        );
      }}
    </StudyPage>
  );
}
