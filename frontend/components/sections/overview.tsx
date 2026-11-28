import { useData } from "../use-data";
import { Panel, State } from "../primitives";
import type { Section, Shared } from "../types";
import type { Fact, ReviewItem, Task } from "@/lib/types";

function asCount(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function Overview({
  epoch,
  navigate,
}: Shared & { navigate: (s: Section) => void }) {
  const state = useData<Record<string, unknown>>("/api/overview", epoch);
  const tasks = useData<Task[]>("/api/ai/tasks", epoch);
  const reviewItems = useData<ReviewItem[]>("/api/review", epoch);
  const facts = useData<Fact[]>("/api/profile/facts", epoch);

  const d = state.data ?? {};
  const byStatus =
    d.by_status && typeof d.by_status === "object"
      ? (d.by_status as Record<string, number>)
      : {};
  const discovered = asCount(d.jobs_discovered ?? d.total_jobs);
  const qualified = asCount(d.qualified_opportunities ?? d.eligible_jobs);
  const prepared = asCount(d.applications_prepared ?? d.applications);
  const submitted = asCount(d.applications_submitted ?? byStatus.Submitted);
  const interviews = asCount(d.interviews);
  const responses = asCount(d.responses);
  const responseRate = asCount(d.response_rate);

  const confirmedFacts = facts.data?.filter((f) => f.confirmed).length ?? 0;
  const unconfirmedFacts = (facts.data?.length ?? 0) - confirmedFacts;
  const readyReview = reviewItems.data?.length ?? 0;
  const pendingTasks = tasks.data?.length ?? 0;

  return (
    <>
      <div className="overview-header">
        <div>
          <h2>Start with what fits</h2>
          <p className="muted">
            Discover a role, check the fit, and make every application your own.
          </p>
        </div>
        <button className="primary" onClick={() => navigate("Discovery")}>
          Explore opportunities <span aria-hidden="true">↗</span>
        </button>
      </div>
      <div className="two-col">
        <Panel
          title="Your search at a glance"
          aside={<span className="tag">LIVE LOCAL DATA</span>}
        >
          <State {...state} />
          {state.data && (
            <>
              <div className="metrics metrics-overview">
                <div className="metric">
                  <span>Jobs discovered</span>
                  <strong>{discovered}</strong>
                </div>
                <div className="metric">
                  <span>Qualified</span>
                  <strong>{qualified}</strong>
                </div>
                <div className="metric">
                  <span>Applications prepared</span>
                  <strong>{prepared}</strong>
                </div>
                <div className="metric">
                  <span>Submitted</span>
                  <strong>{submitted}</strong>
                </div>
              </div>
              <p className="metrics-secondary">
                Interviews: <strong>{interviews}</strong> · Responses:{" "}
                <strong>{responses}</strong> · Response rate:{" "}
                <strong>{responseRate}%</strong>
              </p>
            </>
          )}
        </Panel>
        <Panel title="Next in your workflow">
          <div className="steps">
            {[
              [
                "01",
                "Discover your next fit",
                `${discovered} jobs discovered, ${qualified} qualified`,
                "Discovery",
                "Open Discovery",
              ],
              [
                "02",
                "Ground your story",
                `${confirmedFacts} confirmed facts, ${unconfirmedFacts} to review`,
                "Resume",
                "Open Resume",
              ],
              [
                "03",
                "Review with care",
                `${readyReview} ready, ${pendingTasks} AI tasks waiting`,
                "Review",
                "Open Review",
              ],
            ].map(([n, t, desc, s, cta]) => (
              <div className="step-row" key={n}>
                <span className="step-num">{n}</span>
                <div className="step-body">
                  <strong>{t}</strong>
                  <p>{desc}</p>
                </div>
                <button
                  className="secondary"
                  onClick={() => navigate(s as Section)}
                >
                  {cta} <span aria-hidden="true">↗</span>
                </button>
              </div>
            ))}
          </div>
        </Panel>
      </div>
    </>
  );
}
