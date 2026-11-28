import { useState } from "react";
import { query, safeLink, send } from "@/lib/api";
import type { Application } from "@/lib/types";
import { Panel, State } from "../primitives";
import { useData } from "../use-data";
import type { Shared } from "../types";
import { formatLabel, localDate } from "../format";

export function Tracker({ epoch, action }: Shared) {
  const [filters, setFilters] = useState({
    company: "",
    role: "",
    location: "",
    status: "",
    min_score: "0",
  });
  const [offset, setOffset] = useState(0);
  const state = useData<Application[]>(
    "/api/applications?" + query(filters),
    epoch,
  );
  const applications = state.data ?? [];
  const maxOffset = Math.max(0, Math.floor((applications.length - 1) / 25) * 25);
  const safeOffset = Math.min(offset, maxOffset);
  const page = applications.slice(safeOffset, safeOffset + 25);
  const followups = useData<
    {
      application_id: number;
      company: string;
      role: string;
      due_at: string;
      draft: string;
    }[]
  >("/api/followups", epoch);
  return (
    <>
      <Panel title="Application pipeline">
        <div className="filters">
          {Object.entries(filters).map(([k, v]) => (
            <label key={k}>
              {formatLabel(k)}
              <input
                value={v}
                type={k === "min_score" ? "number" : "text"}
                min={k === "min_score" ? 0 : undefined}
                max={k === "min_score" ? 100 : undefined}
                onChange={(e) => {
                  setOffset(0);
                  const value = e.target.value;
                  setFilters({
                    ...filters,
                    [k]:
                      k === "min_score" && value !== ""
                        ? String(Math.min(100, Math.max(0, Number(value))))
                        : value,
                  });
                }}
              />
            </label>
          ))}
        </div>
        <State {...state} empty={!state.data?.length} />
        {page.map((app) => (
          <details key={app.id}>
            <summary>
              {[app.company, app.role].filter(Boolean).join(" · ")}{" "}
              {(app.location || app.score != null) && (
                <span className="muted">
                  {[
                    app.location,
                    app.score != null ? String(Math.round(app.score)) : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              )}{" "}
              <span className="tag">{app.status}</span>
            </summary>
            <p>
              {app.location} · Score {app.score ?? "—"} · Applied{" "}
              {app.applied_at ?? "not recorded"}
            </p>
            {safeLink(app.application_url) && (
              <a
                className="posting-link"
                href={safeLink(app.application_url)}
                target="_blank"
                rel="noreferrer"
              >
                Original posting ↗
              </a>
            )}
            <ApplicationForm app={app} action={action} />
          </details>
        ))}
        {applications.length > 0 && (
          <div className="pagination">
            <button
              className="secondary"
              type="button"
              disabled={safeOffset === 0}
              onClick={() => setOffset(Math.max(0, safeOffset - 25))}
            >
              ← Previous
            </button>
            <span>
              Page {Math.floor(safeOffset / 25) + 1} of{" "}
              {Math.max(1, Math.ceil(applications.length / 25))}
            </span>
            <button
              className="secondary"
              type="button"
              disabled={safeOffset + 25 >= applications.length}
              onClick={() => setOffset(safeOffset + 25)}
            >
              Next →
            </button>
          </div>
        )}
      </Panel>
      <Panel title="Follow-ups">
        <State {...followups} empty={!followups.data?.length} />
        {followups.data?.map((f) => (
          <details key={f.application_id}>
            <summary>
              {f.company} · {f.role} · {f.due_at}
            </summary>
            <p className="description">{f.draft}</p>
            <small>Draft only. Send through your own email workflow.</small>
          </details>
        ))}
      </Panel>
    </>
  );
}
function ApplicationForm({
  app,
  action,
}: {
  app: Application;
  action: Shared["action"];
}) {
  return (
    <form
      className="form-grid"
      onSubmit={(e) => {
        e.preventDefault();
        const d = new FormData(e.currentTarget);
        void action(() =>
          send(
            `/api/applications/${app.id}`,
            {
              ...(d.get("status") !== app.status
                ? { status: d.get("status") }
                : {}),
              notes: d.get("notes"),
              interview_status: d.get("interview_status"),
              ...(String(d.get("followup_at") || "") !==
              (app.followup_at ? localDate(app.followup_at) : "")
                ? {
                    followup_at: d.get("followup_at")
                      ? new Date(String(d.get("followup_at"))).toISOString()
                      : null,
                  }
                : {}),
            },
            "PATCH",
          ),
        );
      }}
    >
      <label>
        Status
        <select name="status" defaultValue={app.status}>
          {[
            "Discovered",
            "Evaluated",
            "CV Prepared",
            "Ready for Review",
            "Approved",
            "Submitted",
            "Interview",
            "Rejected",
            "Offer",
          ].map((status) => (
            <option key={status}>{status}</option>
          ))}
        </select>
        <small>Approved requires the backend’s dedicated approval gate.</small>
      </label>
      <label>
        Interview status
        <input name="interview_status" defaultValue={app.interview_status} />
      </label>
      <label>
        Follow-up time
        <input
          type="datetime-local"
          name="followup_at"
          defaultValue={app.followup_at ? localDate(app.followup_at) : ""}
        />
      </label>
      <label className="full">
        Notes
        <textarea name="notes" defaultValue={app.notes} />
      </label>
      <button className="primary">Save application</button>
    </form>
  );
}
