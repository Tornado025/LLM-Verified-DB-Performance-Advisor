import { useState } from "react";
import { Bar, BarChart, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { CHART, Callout, Card, Explain, Next, Segmented, Stats, StudyPage } from "../ui";
import { PROFILE_LABEL, SHAPES, TXNS } from "../data";

export default function Dataset() {
  const [profile, setProfile] = useState("flash10");
  return (
    <StudyPage
      step="Foundation"
      title="The data, the reports and the traffic"
      lead="Everything is measured on a quick-commerce database rebuilt from real Instacart orders, with eight slow manager reports to tune and five customer transactions that must never slow down."
    >
      {(s) => {
        const d = s.dataset;
        const p = d.profiles.find((x) => x.name === profile) ?? d.profiles[0];
        const base = 41;
        const rates = d.profiles.map((x) => ({ name: PROFILE_LABEL[x.name] ?? x.name, rate: base * x.rate_mult, key: x.name }));
        const agm = s.agmarknet;
        const agmRows = agm
          ? Object.entries(agm.scales.full ?? {}).map(([q, v]) => ({ q, ms: v.median_ms, slow: v.bottleneck }))
          : [];
        return (
          <>
            <Card title="Why Instacart">
              <p>
                We needed real customer behaviour, because that is what creates load: how often people order, how
                big their baskets are, which products are popular. The public Instacart Market Basket dataset has
                about 3.4 million real grocery orders from 206,000 users. No company gave us its production database,
                and invented data would not have the real skew of popular products, which is exactly what makes
                flash sales hurt.
              </p>
              <Stats
                items={[
                  [d.counts.customers.toLocaleString(), "real customers", "a seeded 10% sample, full histories"],
                  [d.counts.orders.toLocaleString(), "real orders"],
                  [d.counts.order_items.toLocaleString(), "real basket lines"],
                  [d.counts.products.toLocaleString(), "real products", `${d.counts.categories} aisles`],
                ]}
              />
            </Card>

            <Card title="What is real and what we generated" sub="Instacart publishes orders and baskets but not store operations. We generated only what was missing, from a fixed random seed so it can be rebuilt exactly.">
              <div className="grid2">
                <div>
                  <h3>Real, from Instacart</h3>
                  <ul className="ticks">
                    <li>Customers, each with their complete order history</li>
                    <li>The order sequence: order number, days between orders, hour of day</li>
                    <li>Every basket: which products, in add-to-cart order</li>
                    <li>Products, their aisles and how popular they are</li>
                  </ul>
                </div>
                <div>
                  <h3>Generated (seeded)</h3>
                  <Explain
                    items={[
                      ["Dates", "Instacart only gives days between orders, so each customer's history is anchored to a calendar; minutes are drawn at random."],
                      ["Places", "6 cities and 50 dark stores; each customer has a home store for 90% of orders."],
                      ["Money", "Prices 10–500, quantities 1–3, a payment mode."],
                      ["Delivery", "Order status timeline (recent orders mostly still open, 3% cancelled), 10–40 minute delivery, 500 riders."],
                      ["Stock", `${d.counts.store_stock.toLocaleString()} store × product stock rows; popular products are almost always in stock.`],
                    ]}
                  />
                </div>
              </div>
              <Callout tone="info">
                Product ids are renumbered by popularity, so "product 1" is the most-ordered item. That lets a flash sale
                pick its hot products realistically. The database is about 400 MB in PostgreSQL 16.
              </Callout>
            </Card>

            <Card title="Throw-away copies: how we never touch the live database" sub="Two databases exist: a frozen template and a 'live' copy that plays production.">
              <p>
                Every measurement runs on a fresh copy made from the frozen template, which takes about one second for
                400 MB. The copy is dropped straight after. Nothing is ever tested on the live database, and only the
                approval step can change it.
              </p>
            </Card>

            <Card title="The 8 slow reports we tune" sub="Written by us to model dark-store operations, and chosen to cover the main kinds of slow query. Each run fills in real customers, stores and dates from the data.">
              <table className="table">
                <thead>
                  <tr><th>Report</th><th>Question it answers</th><th>Kind of query</th></tr>
                </thead>
                <tbody>
                  {Object.entries(SHAPES).map(([k, v]) => (
                    <tr key={k}><td><strong>{v.label}</strong></td><td>{v.question}</td><td>{v.pattern}</td></tr>
                  ))}
                </tbody>
              </table>
            </Card>

            <Card title="The 5 customer transactions we protect" sub="These are replayed as live traffic. The share is how often each one appears in the traffic mix.">
              <div style={{ height: 220 }}>
                <ResponsiveContainer>
                  <BarChart data={Object.values(TXNS)} layout="vertical" margin={{ left: 10, right: 40 }}>
                    <XAxis type="number" hide domain={[0, 50]} />
                    <YAxis type="category" dataKey="label" width={150} tick={{ fontSize: 13, fill: CHART.ink }} />
                    <Tooltip formatter={(v) => `${v}%`} />
                    <Bar dataKey="share" fill={CHART.accent} radius={[0, 4, 4, 0]}>
                      <LabelList dataKey="share" position="right" formatter={(v) => `${v}%`} fontSize={13} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <Explain items={Object.values(TXNS).map((t) => [t.label, t.what] as [string, string])} />
            </Card>

            <Card title="The 4 traffic levels" sub="A normal day is 41 transactions per second: we measured this machine saturating at about 1,280 per second and set the normal day well below it. Flash sales multiply the rate and pile buying onto a few hot products.">
              <Segmented
                label="Traffic level"
                value={profile}
                options={d.profiles.map((x) => [x.name, PROFILE_LABEL[x.name] ?? x.name] as [string, string])}
                onChange={setProfile}
              />
              <Stats
                items={[
                  [`${base * p.rate_mult} /s`, "transactions per second", `${p.rate_mult}× a normal day`],
                  [String(p.hot_set_size), "hot products", "the items everyone wants"],
                  [`${Math.round(p.hot_share * 100)}%`, "of buying goes to them"],
                  [`${p.status_poll_mult}×`, "status checks", `dashboards refresh every ${p.dashboard_refresh_s} s`],
                ]}
              />
              <div style={{ height: 200 }}>
                <ResponsiveContainer>
                  <BarChart data={rates} margin={{ top: 20 }}>
                    <XAxis dataKey="name" tick={{ fontSize: 12, fill: CHART.ink }} />
                    <YAxis hide />
                    <Tooltip formatter={(v) => `${v} transactions/s`} />
                    <Bar dataKey="rate" radius={[4, 4, 0, 0]}>
                      {rates.map((r) => (
                        <Cell key={r.key} fill={r.key === profile ? CHART.accent : CHART.accent2} />
                      ))}
                      <LabelList dataKey="rate" position="top" fontSize={12} />
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <p className="small">
                Traffic is "open-loop": orders arrive on a fixed timetable like real customers, even if the database is
                slow, so queues build up the way they do in a real sale. The same timetable (same random seed) is
                replayed against both copies in a test, so they see identical traffic.
              </p>
            </Card>

            {agm && (
              <Card title="A second dataset: Agmarknet crop prices" sub="About 4 million Indian government mandi price records. Used to check the method on a different schema.">
                <p>
                  Before measuring anything we wrote down a rule: it becomes a full second domain only if at least 3 of
                  5 typical queries are slow. Only {agm.decision.count} was, so it is reported honestly as a limited
                  case study. On that one query a tested rewrite made it about 48× faster.
                </p>
                <div style={{ height: 200 }}>
                  <ResponsiveContainer>
                    <BarChart data={agmRows} margin={{ top: 20 }}>
                      <XAxis dataKey="q" tick={{ fontSize: 12 }} />
                      <YAxis hide scale="log" domain={[1, "auto"]} />
                      <Tooltip formatter={(v) => `${Number(v).toFixed(0)} ms`} />
                      <Bar dataKey="ms" radius={[4, 4, 0, 0]}>
                        {agmRows.map((r) => (
                          <Cell key={r.q} fill={r.slow ? CHART.bad : CHART.neutral} />
                        ))}
                        <LabelList dataKey="ms" position="top" fontSize={12} formatter={(v) => `${Number(v).toFixed(0)} ms`} />
                      </Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </div>
                <p className="small">Median time of each typical query on the full data (log scale). Red = slow enough to count.</p>
              </Card>
            )}
            <Next to="/step/propose" label="Observe and propose" />
          </>
        );
      }}
    </StudyPage>
  );
}
