import { Link } from "react-router-dom";
import { Bar, BarChart, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, StudyPage, Stats } from "../ui";
import type { Study } from "../data";

export const PIPELINE: [string, string, string][] = [
  ["/step/propose", "Observe & propose", "Measure the slow report, ask the AI for fixes"],
  ["/step/filter", "Safety & plan filter", "Block anything unsafe or useless before it runs"],
  ["/step/equivalence", "Equivalence", "Prove a rewritten query returns the same answers"],
  ["/step/race", "Race", "Is the report really faster? Paired timing"],
  ["/step/guard", "Guard", "Do customer orders stay fast, even in a flash sale?"],
  ["/step/decide", "Decide & confirm", "Pick the winner, re-measure it"],
  ["/step/monitor", "Approve, apply, watch", "Human approval, then auto-revert if it hurts"],
];

function funnel(s: Study) {
  const raw = s.models.reduce(
    (a, m) =>
      a +
      m.shapes.reduce(
        (b, sh) =>
          b +
          Object.values(sh.kept).reduce((x, y) => x + y, 0) +
          Object.values(sh.rejected).reduce((x, y) => x + y, 0),
        0,
      ),
    0,
  );
  const race = Object.values(s.overnight.race).flat();
  const racePass = race.filter((r) => r.state === "PASS").length;
  const guarded = s.overnight.guard.length;
  const guardPass = s.overnight.guard.filter((g) => g.overall === "PASS").length;
  return [
    { stage: "Suggestions written by 8 models", value: raw },
    { stage: "Unique, safe, plan-changing fixes", value: race.length },
    { stage: "Proven faster in the race", value: racePass },
    { stage: "Sent to the guard (top 3 per report)", value: guarded },
    { stage: "Proven safe for customers", value: guardPass },
  ];
}

export default function Home() {
  return (
    <StudyPage
      title="Letting an AI tune a live database, without trusting it"
      lead={
        <>
          Language models are good at suggesting database fixes. This project treats every suggestion as a
          hypothesis and only applies it when measurement proves two things: the slow report gets faster, and
          customer orders do not get slower, on a normal day <em>and</em> during a flash sale. Any doubt means
          the change is blocked.
        </>
      }
    >
      {(s) => {
        const f = funnel(s);
        const fixed = new Set(
          Object.values(s.overnight.decisions).flatMap((byShape) =>
            Object.entries(byShape)
              .filter(([, d]) => d.decision.startsWith("apply"))
              .map(([shape]) => shape),
          ),
        );
        const fails = s.overnight.guard.filter((g) => g.overall === "FAIL");
        const normalPassFails = fails.filter((g) => g.profiles.normal?.state === "PASS").length;
        return (
          <>
            <Stats
              items={[
                [String(s.models.length), "AI models tested", "2 local, 6 hosted"],
                [`${fixed.size} of 8`, "slow reports got a verified fix"],
                [`${fails.length}`, "AI indexes caught harming orders", `${normalPassFails} of them looked fine on a normal day`],
                [
                  `0 / ${s.ground_truth.rq2_real.mars_guard.false_apply.n.toLocaleString()}`,
                  "harmful changes approved",
                  "on planted ground truth",
                ],
              ]}
            />

            <Card title="The problem in one picture">
              <div className="problem">
                <div>
                  <h3>One database, two kinds of work</h3>
                  <p>
                    A quick-commerce app (Blinkit, Zepto, Instacart) runs customer transactions and heavy
                    manager reports on the same database. Orders are small and must stay fast. Reports are big
                    and often slow.
                  </p>
                </div>
                <div>
                  <h3>The obvious fix has a hidden cost</h3>
                  <p>
                    An index makes a report fast, but every new order and every status change must now update
                    that index too. On a normal day nobody notices. In a flash sale at 5–10× traffic, that
                    extra work can slow checkout for everyone.
                  </p>
                </div>
                <div>
                  <h3>What we built</h3>
                  <p>
                    A pipeline where the AI only proposes. Each stage can remove a suggestion, none can approve
                    one on its own, and the final call is made by a statistical test that fails closed.
                  </p>
                </div>
              </div>
            </Card>

            <Card title="The pipeline" sub="Click any stage to see how it works and what it did on real data.">
              <ol className="pipeline">
                {PIPELINE.map(([to, name, what], i) => (
                  <li key={to}>
                    <Link to={to}>
                      <span className="pipe-num">{i + 1}</span>
                      <strong>{name}</strong>
                      <span>{what}</span>
                    </Link>
                  </li>
                ))}
              </ol>
            </Card>

            <Card
              title="What happened to the AI's suggestions"
              sub="Overnight run, 16–17 Dec: 8 models × 8 reports on the Instacart database. Each bar is a real count from the run."
            >
              <div style={{ height: 260 }}>
                <ResponsiveContainer>
                  <BarChart data={f} layout="vertical" margin={{ left: 10, right: 40 }}>
                    <XAxis type="number" hide />
                    <YAxis type="category" dataKey="stage" width={260} tick={{ fontSize: 13, fill: CHART.ink }} />
                    <Tooltip />
                    <Bar dataKey="value" radius={[0, 4, 4, 0]}>
                      {f.map((_, i) => (
                        <Cell key={i} fill={i === f.length - 1 ? CHART.good : CHART.accent} />
                      ))}
                      <LabelList dataKey="value" position="right" fill={CHART.ink} fontSize={13} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <Callout tone="warn" title="The key finding">
                Every index that harmed customer orders was invisible on a normal day. It only showed up under 5×
                and 10× flash-sale traffic, and it disappeared again at 20×. A test that checks only one load
                level would have shipped it.
              </Callout>
            </Card>

            <Card title="How to read this site">
              <div className="grid2">
                <div>
                  <h3>Explained (left menu, top)</h3>
                  <p>
                    Every number and chart comes from the runs we logged on 15–17 Dec. Each stage page explains
                    what the stage does, the settings it uses, and shows what it did. Sliders let you change a
                    setting and see the effect on the real measurements.
                  </p>
                </div>
                <div>
                  <h3>Live demo (left menu, bottom)</h3>
                  <p>
                    Runs the real pipeline on the real database right now. Proposals come from a fixed set by
                    default so the demo is repeatable; everything after that is measured live. The full guard takes
                    25–45 minutes per fix, so the finished results are shown here instead.
                  </p>
                </div>
              </div>
            </Card>
          </>
        );
      }}
    </StudyPage>
  );
}
