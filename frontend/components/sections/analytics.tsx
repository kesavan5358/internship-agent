import { useData } from "../use-data";
import { Panel, State } from "../primitives";
import { formatLabel, localTimestamp } from "../format";
import type { Shared } from "../types";

function MetricGrid({ data }: { data: Record<string, unknown> }) {
  const metrics = Object.entries(data).filter(
    ([key, value]) => key !== "by_status" && typeof value === "number",
  );
  const byStatus =
    data.by_status && typeof data.by_status === "object"
      ? Object.entries(data.by_status as Record<string, number>)
      : [];
  const max = Math.max(1, ...byStatus.map(([, count]) => count));
  const totalStatus = Math.max(
    1,
    byStatus.reduce((sum, [, count]) => sum + count, 0),
  );
  return (
    <>
      <div className="metrics">
        {metrics.map(([key, value]) => (
          <div className="metric" key={key}>
            <span>{formatLabel(key)}</span>
            <strong>
              {String(value)}
              {key === "response_rate" ? "%" : ""}
            </strong>
          </div>
        ))}
      </div>
      {byStatus.length > 0 && (
        <div className="status-chart">
          <h3>Opportunity workflow stages</h3>
          {byStatus.map(([status, count]) => {
            const width = count > 0 ? Math.max(2, (count / max) * 100) : 0;
            const pct = ((count / totalStatus) * 100)
              .toFixed(1)
              .replace(/\.0$/, "");
            return (
              <div key={status} className="chart-row">
                <span>{status}</span>
                <div>
                  <i style={{ width: `${width}%` }} />
                </div>
                <strong>
                  {count} ({pct}%)
                </strong>
              </div>
            );
          })}
        </div>
      )}
      {(["eligibility_counts", "rejection_waterfall"] as const).map((key) =>
        data[key] && typeof data[key] === "object" ? (
          <div className="status-chart" key={key}>
            <h3>{key === "eligibility_counts" ? "Stored match classifications" : "Exclusions · first failure"}</h3>
            {Object.entries(data[key] as Record<string, number>).map(([name, count]) => (
              <p key={name}>{name.replaceAll("_", " ")}: <strong>{count}</strong></p>
            ))}
          </div>
        ) : null,
      )}
      {typeof data.qualification_definition === "string" && <p className="muted">{data.qualification_definition}</p>}
      {typeof data.rejection_definition === "string" && <p className="muted">{data.rejection_definition}</p>}
      {typeof data.classification_as_of === "string" && <p className="muted">Counts calculated at {localTimestamp(data.classification_as_of)} from stored evaluations.</p>}
      {typeof data.response_rate_definition === "string" && (
        <p className="muted">Response rate: {data.response_rate_definition}</p>
      )}
    </>
  );
}
export function Metrics({ epoch }: Shared) {
  const state = useData<Record<string, unknown>>("/api/analytics", epoch);
  return (
    <Panel
      title="Your search, measured"
      aside={<span className="tag">REAL ACTIVITY ONLY</span>}
    >
      <State {...state} />
      {state.data && <MetricGrid data={state.data} />}
    </Panel>
  );
}
