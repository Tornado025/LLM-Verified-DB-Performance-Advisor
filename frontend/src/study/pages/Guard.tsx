import { useMemo, useState } from "react";
import {
  Area,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  ErrorBar,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Link } from "react-router-dom";
import { CHART, Callout, Card, Explain, Next, Segmented, Select, Slider, Steps, StudyPage, Verdict, stateColor } from "../ui";
import { PROFILES, PROFILE_LABEL, SHAPES, TXNS, meanSd, modelLabel, pct, shortSql, tCrit, type Study } from "../data";

export const GT_DESC: Record<string, string> = {
  A1: "orders(status) · harmful",
  A2: "orders(status) + orders(delivered_at) · harmful",
  A4: "4 indexes on orders · harmful",
  A8: "8 indexes on orders · harmful",
  B1: "store_stock(qty) · harmless",
  C1: "customers(city) · harmless",
  C2: "riders(store_id) · harmless",
};

function verdictAt(xs: number[], margin: number, minN: number) {
  const n = xs.length;
  if (n < 2) return { state: "MEASURING", mean: xs[0] ?? 0, lo: NaN, hi: NaN };
  const { mean, sd } = meanSd(xs);
  const h = (tCrit(n - 1) * sd) / Math.sqrt(n);
  const lo = mean - h;
  const hi = mean + h;
  let state = "MEASURING";
  if (n >= minN && hi < margin) state = "PASS";
  else if (n >= minN && lo > margin) state = "FAIL";
  return { state, mean, lo, hi };
}

const toPct = (x: number) => (Math.exp(x) - 1) * 100;

function Simulator({ s }: { s: Study }) {
  const [cand, setCand] = useState("A2");
  const [profile, setProfile] = useState("flash10");
  const [txn, setTxn] = useState("order_status");
  const [n, setN] = useState(12);
  const [delta, setDelta] = useState(5);
  const series = s.ground_truth.blocks[cand]?.[profile]?.[txn] ?? [];
  const margin = Math.log(1 + delta / 100);
  const maxN = Math.min(50, series.length);
  const shown = Math.min(n, maxN);
  const data = useMemo(() => {
    const out = [];
    for (let k = 1; k <= shown; k++) {
      const v = verdictAt(series.slice(0, k), margin, 6);
      out.push({
        k,
        block: toPct(series[k - 1]),
        mean: toPct(v.mean),
        band: k >= 2 ? [toPct(v.lo), toPct(v.hi)] : null,
      });
    }
    return out;
  }, [series, shown, margin]);
  const now = verdictAt(series.slice(0, shown), margin, 6);
  const allTx = Object.keys(TXNS).map((t) => {
    const xs = (s.ground_truth.blocks[cand]?.[profile]?.[t] ?? []).slice(0, shown);
    return { t, ...verdictAt(xs, margin, 6) };
  });
  const profileState = allTx.some((x) => x.state === "FAIL")
    ? "FAIL"
    : allTx.every((x) => x.state === "PASS")
      ? "PASS"
      : "MEASURING";
  const truth = s.ground_truth.candidates[cand]?.profiles[profile];
  return (
    <Card
      title="Watch the guard decide, block by block"
      sub="These are real measurement blocks recorded on 16 Dec: for a planted index of known effect, 50 paired blocks per traffic level. Move the sliders to replay what the guard sees as blocks come in."
      wide
    >
      <div className="controls">
        <Select
          label="Change being tested"
          value={cand}
          options={Object.keys(s.ground_truth.candidates).map((k) => [k, `${k}: ${GT_DESC[k] ?? ""}`] as [string, string])}
          onChange={setCand}
        />
        <Select label="Traffic" value={profile} options={PROFILES.map((p) => [p, PROFILE_LABEL[p]] as [string, string])} onChange={setProfile} />
        <Select label="Transaction" value={txn} options={Object.entries(TXNS).map(([k, v]) => [k, v.label] as [string, string])} onChange={setTxn} />
      </div>
      <div className="controls">
        <Slider label="Blocks measured" value={n} min={1} max={maxN || 1} onChange={setN} hint="each block ≈ 31 s on two fresh copies" />
        <Slider label="Allowed slowdown δ" value={delta} min={1} max={15} onChange={setDelta} format={(v) => `${v}%`} hint="we used 5%" />
      </div>
      <div style={{ height: 300 }}>
        <ResponsiveContainer>
          <ComposedChart data={data} margin={{ top: 10, right: 20, left: 0 }}>
            <CartesianGrid stroke={CHART.grid} />
            <XAxis dataKey="k" type="number" domain={[1, Math.max(6, shown)]} allowDecimals={false} label={{ value: "block", position: "insideBottom", offset: -2, fontSize: 12 }} />
            <YAxis tickFormatter={(v) => `${Math.round(v)}%`} width={48} domain={["auto", "auto"]} />
            <Tooltip formatter={(v) => (Array.isArray(v) ? `${Number(v[0]).toFixed(1)}% to ${Number(v[1]).toFixed(1)}%` : `${Number(v).toFixed(1)}%`)} />
            <Area dataKey="band" stroke="none" fill={CHART.accent} fillOpacity={0.15} name="confidence interval" />
            <Scatter dataKey="block" fill={CHART.neutral} name="one block" />
            <Line dataKey="mean" stroke={CHART.accent} strokeWidth={2} dot={false} name="average so far" />
            <ReferenceLine y={delta} stroke={CHART.bad} strokeDasharray="5 4" label={{ value: `+${delta}% limit`, position: "right", fill: CHART.bad, fontSize: 11 }} />
            <ReferenceLine y={0} stroke={CHART.ink} />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
      <p className="small">
        Grey dots: how much slower this transaction was in one block (with the change vs without). Blue line: the average so far.
        Shaded band: where the true slowdown probably lies. PASS when the whole band is under the red line, FAIL when it is all
        above, otherwise keep measuring (never before 6 blocks).
      </p>
      <div className="grid2">
        <Callout tone={now.state === "PASS" ? "good" : now.state === "FAIL" ? "bad" : "warn"} title={`${TXNS[txn].label}: ${now.state.toLowerCase()} after ${shown} blocks`}>
          Average {toPct(now.mean).toFixed(1)}% slower
          {Number.isFinite(now.lo) && `, interval ${toPct(now.lo).toFixed(1)}% to ${toPct(now.hi).toFixed(1)}%`}. The
          true effect, from all 50 blocks, is {pct(truth?.cells[txn]?.effect)}.
        </Callout>
        <div>
          <table className="table compact">
            <thead><tr><th>All 5 transactions at block {shown}</th><th>Average</th><th>Verdict</th></tr></thead>
            <tbody>
              {allTx.map((x) => (
                <tr key={x.t}>
                  <td>{TXNS[x.t].label}</td>
                  <td>{toPct(x.mean).toFixed(1)}%</td>
                  <td><Verdict state={x.state === "MEASURING" ? "continue" : x.state} /></td>
                </tr>
              ))}
              <tr>
                <td><strong>{PROFILE_LABEL[profile]} verdict</strong></td>
                <td />
                <td><Verdict state={profileState === "MEASURING" ? "continue" : profileState} /></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <p className="small">
        Simplified for the demo: this replay uses a fixed 95% interval. The real guard uses stricter boundaries at early looks
        (O'Brien-Fleming), calibrated so that peeking every 3 blocks still keeps false approvals at 5%; it therefore stops a
        little later. Try A2 at "Normal day" and then at "Flash sale 10×".
      </p>
    </Card>
  );
}

function Overnight({ s }: { s: Study }) {
  const [pick, setPick] = useState(s.overnight.guard.find((g) => g.overall === "FAIL")?.id ?? s.overnight.guard[0].id);
  const [profile, setProfile] = useState("flash5");
  const g = s.overnight.guard.find((x) => x.id === pick) ?? s.overnight.guard[0];
  const p = g.profiles[profile];
  const cellRows = Object.entries(p?.cells ?? {}).map(([t, c]) => {
    const m = (c.mean_rel ?? 0) * 100;
    return {
      name: TXNS[t]?.label ?? t,
      mean: Math.round(m * 10) / 10,
      err: [Math.max(0, m - (c.lower ?? 0) * 100), Math.max(0, (c.upper ?? 0) * 100 - m)],
      state: c.state,
      n: c.n,
    };
  });
  return (
    <>
      <Card
        title="The overnight run: 22 AI fixes through the guard"
        sub="16 Dec 12:57 to 17 Dec 02:05, 13.3 hours, 1,566 blocks. Each square is one traffic level; the number is how many blocks it took to decide. Click a row for detail."
        wide
      >
        <div className="scroll-x">
          <table className="table guard-grid">
            <thead>
              <tr>
                <th>Report</th>
                <th>Index proposed</th>
                <th>By</th>
                {PROFILES.map((pp) => <th key={pp}>{PROFILE_LABEL[pp]}</th>)}
                <th>Overall</th>
              </tr>
            </thead>
            <tbody>
              {s.overnight.guard.map((row) => (
                <tr key={row.id} className={row.id === pick ? "picked" : ""} onClick={() => setPick(row.id)}>
                  <td>{SHAPES[row.shape]?.label}</td>
                  <td><code>{shortSql(row.sql).slice(0, 60)}</code></td>
                  <td className="small">{row.models.map((m) => modelLabel(s, m)).join(", ")}</td>
                  {PROFILES.map((pp) => {
                    const c = row.profiles[pp];
                    return (
                      <td key={pp}>
                        <span className="sq" style={{ background: stateColor(c?.state) }} title={`${c?.state} in ${c?.blocks} blocks`}>
                          {c?.blocks ?? "–"}
                        </span>
                      </td>
                    );
                  })}
                  <td><Verdict state={row.overall} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="small">
          All 7 failures index the order <em>status</em> column, which changes at every delivery step. In this study every fix
          was run at all four levels so we could measure the flash-sale effect; in normal use the guard stops at the first FAIL.
        </p>
      </Card>

      <Card title={`Detail: ${shortSql(g.sql)}`} sub={`Proposed by ${g.models.map((m) => modelLabel(s, m)).join(", ")} for "${SHAPES[g.shape]?.label}". The race found the report ${pct(-(g.race_mean_rel ?? 0), 0).replace("+", "")} faster.`}>
        <Segmented value={profile} options={PROFILES.map((pp) => [pp, PROFILE_LABEL[pp]] as [string, string])} onChange={setProfile} />
        {p ? (
          <>
            <p>
              <Verdict state={p.state} /> after {p.blocks} blocks ({Math.round(p.seconds / 60)} min)
              {p.failed_cell ? `, failed on ${TXNS[p.failed_cell]?.label ?? p.failed_cell}` : ""}.
            </p>
            <div style={{ height: 240 }}>
              <ResponsiveContainer>
                <BarChart data={cellRows} layout="vertical" margin={{ left: 10, right: 30 }}>
                  <CartesianGrid stroke={CHART.grid} horizontal={false} />
                  <XAxis type="number" domain={[-30, 30]} tickFormatter={(v) => `${v}%`} allowDataOverflow />
                  <YAxis type="category" dataKey="name" width={140} tick={{ fontSize: 12, fill: CHART.ink }} />
                  <Tooltip formatter={(v, _n, q) => [`${v}% slower, ${q.payload.n} blocks`, q.payload.state]} />
                  <ReferenceLine x={5} stroke={CHART.bad} strokeDasharray="5 4" label={{ value: "+5%", fill: CHART.bad, fontSize: 11 }} />
                  <ReferenceLine x={0} stroke={CHART.ink} />
                  <Bar dataKey="mean">
                    {cellRows.map((r) => <Cell key={r.name} fill={stateColor(r.state)} />)}
                    <ErrorBar dataKey="err" direction="x" stroke={CHART.ink} width={4} />
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
            <p className="small">Change in each transaction's time with the index, with its confidence interval, at the moment the guard decided.</p>
          </>
        ) : (
          <p>No result for this level.</p>
        )}
      </Card>
    </>
  );
}

export default function Guard() {
  return (
    <StudyPage
      step="Stage 5 · the core"
      title="The guard: do customer orders stay fast?"
      lead="The race proved the report got faster. The guard asks the question nobody else asks: does the change slow down the customers' transactions, on a normal day and during a flash sale? It approves only what it can prove is safe."
    >
      {(s) => (
        <>
          <Card title="The rule in one sentence">
            <p className="big">
              Approve only if, at every traffic level, every one of the 5 customer transactions is proven to be no more than 5%
              slower. If that cannot be proven, block.
            </p>
            <Explain
              items={[
                ["Why the race is not enough", "An index on the orders table makes a report faster, but every new order and status change must now also update that index. The race never measures that side."],
                ["Proven, not just 'no difference found'", "A normal test asks 'is it significantly worse?' and passes whenever data is noisy. Ours asks 'can we show it is not meaningfully worse?' Noise then leads to a block, not an approval. This is called a non-inferiority test."],
                ["Fail closed", "A wrong approval slows every customer; a wrong block only delays a report fix. So doubt, a timeout, or rising errors all mean BLOCK."],
              ]}
            />
          </Card>

          <Card title="How one measurement block works (about 31 seconds)">
            <Steps
              items={[
                ["Two fresh copies", "Clone the database twice from the frozen template: A without the change, B with it. Fresh copies every block, because reusing one pair let leftover state leak from block to block (we measured this)."],
                ["Same start", "Prepare both copies identically from the same random seed and warm them up with two reports."],
                ["Washout", "Flush pending writes (CHECKPOINT) and wait 3 seconds, so B does not inherit A's leftover work. We found and fixed this carryover during development."],
                ["Same traffic", "Fire the identical seeded timetable of orders, status updates, stock changes and reads at A, then B (8 seconds each). Even blocks run A first, odd blocks B first."],
                ["One number per transaction", "For each transaction: log(average time in B ÷ average time in A). Zero means no change; +5% is the limit."],
                ["Throw away", "Drop both copies. Nothing touches the live database."],
              ]}
            />
          </Card>

          <Simulator s={s} />

          <Card title="When it stops, and how it decides">
            <Steps
              items={[
                ["Look every 3 blocks", "At least 6 and at most 40 blocks per traffic level. A clear case stops early (about 3 minutes); a close one runs to 40."],
                ["Peeking safely", "Looking at data repeatedly raises the chance of a lucky false pass. The stopping boundaries use O'Brien-Fleming alpha spending, the method clinical trials use, calibrated by simulation: measured false-approval rate 4.92% against a 5% target."],
                ["20 cells must all pass", "5 transactions × 4 traffic levels. All must pass (an intersection-union test), so one bad cell is enough to stop an approval and no further correction is needed."],
                ["Errors count too", "If failed transactions rise by more than 1 percentage point, the change is blocked even if the timings look fine."],
              ]}
            />
            <table className="table compact">
              <thead><tr><th>Setting</th><th>Value</th><th>Meaning</th></tr></thead>
              <tbody>
                <tr><td>δ (margin)</td><td>5%</td><td>Largest slowdown we accept</td></tr>
                <tr><td>α</td><td>5%</td><td>Allowed chance of a wrong approval, per cell</td></tr>
                <tr><td>Blocks per level</td><td>6 to 40</td><td>Checked every 3 blocks</td></tr>
                <tr><td>Traffic per side</td><td>8 s</td><td>Per block, on each copy</td></tr>
                <tr><td>Washout</td><td>3 s</td><td>Settle time before each side</td></tr>
                <tr><td>Error margin</td><td>1%</td><td>Allowed rise in failed transactions</td></tr>
                <tr><td>Fixes guarded per report</td><td>3</td><td>The fastest from the race (cost limit)</td></tr>
              </tbody>
            </table>
          </Card>

          <Overnight s={s} />

          <Callout tone="info" title="Is the guard itself right?">
            We tested the tester: a change that does nothing passed (no invented harm), planted harm of known size was caught,
            and on 1,400 real blocks it approved none of 2,000 harmful replays. See{" "}
            <Link to="/proof/guard-accuracy">Is the guard right?</Link> and <Link to="/proof/flash-sales">Why flash sales</Link>.
          </Callout>
          <Next to="/step/decide" label="Decide and confirm" />
        </>
      )}
    </StudyPage>
  );
}
