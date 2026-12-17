import { Link } from "react-router-dom";
import { Callout, Card, Explain, Next, Steps, StudyPage } from "../ui";

export default function Monitor() {
  return (
    <StudyPage
      step="Stage 7"
      title="Approve, apply and watch"
      lead="Even a fix that passed every test is not applied automatically. A person reads the evidence and approves it; only then is the live database changed, and it keeps being watched afterwards."
    >
      {(s) => (
        <>
          <Card title="What happens after the decision">
            <Steps
              items={[
                ["Evidence card", "One page per decision: the AI's suggestion, the plan change, the equivalence result, the race speed-up with its interval, every guard cell at every traffic level, and the settings and random seeds used. It is checked against a fixed format before it is shown."],
                ["Human approval", "A person approves or rejects. Without an approval record, nothing can touch the live database."],
                ["Apply", "Only the apply step may change the live database, and only for an approved change."],
                ["Watch", "The monitor compares live timings of the report and of the customer transactions before and after, in rolling windows."],
                ["Auto-revert", "If customer transactions get worse, the change is rolled back automatically, without waiting for a person."],
              ]}
            />
          </Card>
          <Card title="The revert, tested" sub="A controlled demo on 30 Oct: an index was applied, then a delay was deliberately injected into the customer transactions to see whether the monitor reacts.">
            <Explain
              items={[
                ["Automatic revert", String(s.monitor.automatic_revert ? "yes, triggered by the monitor" : "no")],
                ["Final state", String(s.monitor.final_state ?? "–")],
                ["Index still there afterwards", s.monitor.index_absent ? "no, it was removed" : "yes"],
                ["What this shows", String(s.monitor.interpretation ?? "")],
              ]}
            />
            <Callout tone="info">
              The slowdown was injected on purpose to test the monitor; it was not caused by the index. The point is that a bad
              change is undone without a human in the loop.
            </Callout>
          </Card>
          <Card title="See it in the live demo">
            <p>
              The <Link to="/applied">Applied changes</Link> page in the live demo shows approved changes, their monitoring
              windows and the revert button.
            </p>
          </Card>
          <Next to="/proof/guard-accuracy" label="Is the guard right?" />
        </>
      )}
    </StudyPage>
  );
}
