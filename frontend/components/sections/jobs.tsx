import { Fragment, useEffect, useRef, useState } from "react";
import { downloadDocument, query, request, safeLink, send } from "@/lib/api";
import type {
  DiscoveryStatus,
  Doc,
  Job,
  ManualEmployer,
  RescoreStatus,
} from "@/lib/types";
import { Panel, State, Json, Fields } from "../primitives";
import { useData } from "../use-data";
import type { Shared } from "../types";
import { eligibilityLabel, formatLabel, scoreBand } from "../format";

export function Jobs({ epoch, action, matches }: Shared & { matches: boolean }) {
  const [filters, setFilters] = useState({
    company: "",
    role: "",
    location: "",
    status: "",
    min_score: "0",
    include_filtered: false,
  });
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Job>();
  const detailRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (selected) {
      detailRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
    }
  }, [selected]);
  const [localEpoch, setLocalEpoch] = useState(0);
  const [progress, setProgress] = useState<DiscoveryStatus>();
  const [scanBusy, setScanBusy] = useState(false);
  const [rescoreBusy, setRescoreBusy] = useState(false);
  const [rescore, setRescore] = useState<RescoreStatus>();
  const [workError, setWorkError] = useState("");
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    let active = true;
    const poll = () => request<DiscoveryStatus>("/api/discovery/status")
      .then((data) => {
        if (active && typeof data.status === "string" && Array.isArray(data.sources) && Array.isArray(data.errors)) setProgress(data);
      })
      .catch((error) => { if (active) setWorkError(error.message); });
    void poll();
    const timer = setInterval(poll, 2000);
    return () => { active = false; mounted.current = false; clearInterval(timer); };
  }, [epoch, localEpoch]);
  const runScan = async () => {
    setScanBusy(true);
    setWorkError("");
    try {
      const data = await send<DiscoveryStatus>("/api/discovery/scan", { sources: chosen });
      if (mounted.current) { setProgress(data); setLocalEpoch((n) => n + 1); }
    } catch (error) {
      if (mounted.current) setWorkError(error instanceof Error ? error.message : "Scan failed");
    } finally { if (mounted.current) setScanBusy(false); }
  };
  const runRescore = async (resume = false) => {
    setRescoreBusy(true);
    setWorkError("");
    let cursor = resume ? rescore : undefined;
    try {
      do {
        cursor = await send<RescoreStatus>("/api/jobs/rescore", {
          ...(cursor ? { run_id: cursor.run_id, after_id: cursor.next_after_id } : {}), limit: 100,
        });
        if (mounted.current) setRescore(cursor);
      } while (mounted.current && cursor.status === "running");
    } catch (error) {
      if (mounted.current) setWorkError(error instanceof Error ? error.message : "Re-score failed");
    } finally {
      if (mounted.current) { setRescoreBusy(false); setLocalEpoch((n) => n + 1); }
    }
  };
  const state = useData<Job[]>(
    "/api/jobs?" + query({ ...filters, mode: matches ? "matches" : "all", offset, limit: 25 }),
    epoch + localEpoch,
  );
  const sources = useData<
    { name: string; provider: string; enabled: boolean }[]
  >("/api/discovery/sources", epoch);
  const employers = useData<ManualEmployer[]>("/api/discovery/employers", epoch);
  const [chosen, setChosen] = useState<string[]>([]);
  return (
    <>
      <Panel title="Match evaluation" aside={
        <button className="secondary" disabled={rescoreBusy || scanBusy || progress?.discovery_running}
          onClick={() => void runRescore()}>Re-score stored jobs</button>
      }>
        <p className="muted">Re-score uses stored descriptions without fetching or AI. It does not check live availability.
          Progress resets after a backend restart; saved jobs remain and can be re-scored.</p>
        <p role="status">{progress?.unscored ?? "—"} unscored jobs. Only eligible and review jobs appear in Matches.</p>
        {progress && <p role="status">Discovery: {progress.discovery_running ? "running" : progress.status}
          {progress.current_source ? ` · ${progress.current_source}` : ""} · {progress.created} new · {progress.duplicates} already saved · {progress.evaluated} scored</p>}
        {progress?.errors.map((error, index) => <p className="error" key={index}>{error.source ? `${error.source}: ` : ""}{error.error}</p>)}
        {rescore && <p role="status">Re-score: {rescoreBusy ? "running" : rescore.status} · {rescore.evaluated} evaluated · {rescore.remaining} remaining</p>}
        {rescore?.errors.map((error) => <p className="error" key={error.job_id}>Job {error.job_id}: {error.error}</p>)}
        {rescore && rescore.status !== "completed" && !rescoreBusy &&
          <button className="secondary" onClick={() => void runRescore(true)}>Resume re-score</button>}
        {workError && <p className="error" role="alert">{workError}</p>}
      </Panel>
      {!matches && (
        <Panel
          title="Discovery sources"
          aside={
            <button
              className="primary"
              disabled={scanBusy || progress?.discovery_running || !sources.data?.some((s) => s.enabled)}
              onClick={() => void runScan()}
            >
              Scan {chosen.length ? "selected" : "configured"} sources ↗
            </button>
          }
        >
          <State {...sources} />
          {(() => {
            const enabledSources = sources.data?.filter((s) => s.enabled) ?? [];
            const disabledSources = sources.data?.filter((s) => !s.enabled) ?? [];
            const renderSource = (s: { name: string; provider: string; enabled: boolean }) => (
              <label className={s.enabled ? "source" : "source source-disabled"} key={s.name}>
                <input
                  type="checkbox"
                  disabled={!s.enabled}
                  checked={chosen.includes(s.name)}
                  onChange={(e) =>
                    setChosen(
                      e.target.checked
                        ? [...chosen, s.name]
                        : chosen.filter((n) => n !== s.name),
                    )
                  }
                />
                <strong>{s.name}</strong>
                <span className="tag">{s.provider}</span>
                {progress?.sources.filter((item) => item.name === s.name).map((item) => (
                  <small key={item.name}>
                    Last scan: <strong>{item.fetched}</strong> found · <strong>{item.created}</strong> new · <strong>{item.evaluated}</strong> scored · <strong>{item.eligible}</strong> eligible
                    {item.errors.length ? ` · ${item.errors.join("; ")}` : ""}
                  </small>
                ))}
              </label>
            );
            return (
              <>
                <div className="source-list">
                  {enabledSources.map(renderSource)}
                </div>
                {disabledSources.length > 0 && (
                  <details>
                    <summary>Disabled sources ({disabledSources.length})</summary>
                    <div className="source-list">
                      {disabledSources.map(renderSource)}
                    </div>
                  </details>
                )}
              </>
            );
          })()}
          <details>
            <summary>Manual employer research links</summary>
            <p className="muted">Dated inventory, not verified vacancies. Confirm Dubai location, pay and eligibility on each careers site.</p>
            <State {...employers} />
            {employers.data?.map((employer) => (
              <p key={employer.name}>
                <a href={safeLink(employer.careers_url)} target="_blank" rel="noreferrer">{employer.name} ↗</a>
                <small> · checked {employer.checked_date} · {employer.notes}</small>
              </p>
            ))}
          </details>
          <details>
            <summary>Add a role manually</summary>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                const data = new FormData(e.currentTarget);
                void action(
                  () =>
                    send("/api/jobs", {
                      ...Object.fromEntries(data),
                      remote: data.get("remote") === "on",
                    }),
                  "Role saved; duplicates are merged by the backend.",
                );
              }}
              className="form-grid"
            >
              <Fields names={["company", "title", "location", "apply_url"]} />
              <label className="full">
                Description
                <textarea name="description" required />
              </label>
              <label className="check">
                <input name="remote" type="checkbox" />
                Remote role
              </label>
              <button className="primary">Save opportunity</button>
            </form>
          </details>
        </Panel>
      )}
      <Panel
        title={matches ? "Find your strongest fit" : "Opportunity board"}
        aside={
          <span className="tag">{state.data?.length ?? "—"} ON THIS PAGE</span>
        }
      >
        <div className="filters">
          {(["company", "role", "location", "status"] as const).map((k) => (
            <label key={k}>
              {k}
              <input
                value={filters[k]}
                placeholder={
                  k === "company"
                    ? "All companies"
                    : k === "status"
                      ? "All statuses"
                      : `All ${k}s`
                }
                onChange={(e) => {
                  setOffset(0);
                  setFilters({ ...filters, [k]: e.target.value });
                }}
              />
            </label>
          ))}
          <label>
            Minimum score
            <input
              type="number"
              min="0"
              max="100"
              value={filters.min_score}
              onChange={(e) => {
                setOffset(0);
                const value = e.target.value;
                setFilters({
                  ...filters,
                  min_score:
                    value === ""
                      ? ""
                      : String(Math.min(100, Math.max(0, Number(value)))),
                });
              }}
            />
          </label>
          {!matches && <label className="check">
            <input
              type="checkbox"
              checked={filters.include_filtered}
              onChange={(e) => {
                setOffset(0);
                setFilters({ ...filters, include_filtered: e.target.checked });
              }}
            />
            Include filtered
          </label>}
        </div>
        <State {...state} />
        {!state.loading && !state.error && !state.data?.length && <p className="empty">
          {matches ? "No eligible or review jobs match these filters. Re-score stored jobs to apply current rules; inspect exclusions in Discovery." : "No opportunities match these filters. Scan configured sources or add a role manually."}
        </p>}
        {matches && <p className="muted">Eligible before review · cyber first · suitability score, then newest ID.</p>}
        <div className="job-list">
          {state.data?.map((job) => {
            const reviewReasons = job.match?.breakdown?.review_reasons ?? [];
            const filteredReasons = job.filtered_reason
              ? job.filtered_reason
                  .split(/;\s*/)
                  .map((r) => r.trim())
                  .filter(Boolean)
              : [];
            const roundedScore = job.match ? Math.round(job.match.score) : null;
            const band = roundedScore !== null ? scoreBand(roundedScore) : null;
            return (
              <button
                className="job-row"
                key={job.id}
                onClick={() => setSelected(job)}
              >
                <span className="company-mark">
                  {job.company.slice(0, 2).toUpperCase()}
                </span>
                <div>
                  <strong>{job.title}</strong>
                  <p>
                    {job.company} <span>·</span> {job.location}
                  </p>
                  <ReasonChips reasons={reviewReasons} tone="amber" />
                  <ReasonChips reasons={filteredReasons} tone="grey" />
                </div>
                <span className="job-tags">
                  <span className="tag">
                    {eligibilityLabel(job.match?.eligibility)}
                  </span>
                  <span className="tag">{job.status}</span>
                </span>
                <span className="score">
                  {roundedScore ?? "—"}
                  {band && (
                    <span className={`score-band ${band.cls}`}>
                      {band.label}
                    </span>
                  )}
                  <small>FIT SCORE</small>
                </span>
                <span aria-hidden="true">↗</span>
              </button>
            );
          })}
        </div>
        <div className="pagination">
          <button
            className="secondary"
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - 25))}
          >
            ← Previous
          </button>
          <span>Page {offset / 25 + 1}</span>
          <button
            className="secondary"
            disabled={state.data?.length !== 25}
            onClick={() => setOffset(offset + 25)}
          >
            Next →
          </button>
        </div>
      </Panel>
      {selected && (
        <div ref={detailRef}>
          <JobDetail
            job={selected}
            {...{ epoch, action }}
            close={() => setSelected(undefined)}
          />
        </div>
      )}
    </>
  );
}
function ReasonChips({
  reasons,
  tone,
}: {
  reasons: string[];
  tone: "amber" | "grey";
}) {
  if (!reasons.length) return null;
  const full = reasons.join("; ");
  const visible = reasons.slice(0, 2);
  const extra = reasons.length - visible.length;
  const cls = `reason-chip reason-chip-${tone}`;
  return (
    <div className="reason-chips" title={full}>
      {visible.map((reason, idx) => (
        <span className={cls} key={idx} title={reason}>
          {reason}
        </span>
      ))}
      {extra > 0 && (
        <span className={cls} title={full}>
          +{extra} more
        </span>
      )}
    </div>
  );
}

function JobDetail({
  job,
  epoch,
  action,
  close,
}: {
  job: Job;
  epoch: number;
  action: Shared["action"];
  close: () => void;
}) {
  const state = useData<Job>(`/api/jobs/${job.id}`, epoch);
  const current = state.data || job;
  return (
    <Panel
      title={current.title}
      aside={
        <button className="secondary" onClick={close}>
          Close ×
        </button>
      }
    >
      <p>
        {current.company} · {current.location}
      </p>
      <State {...state} />
      <p className="description">{current.description}</p>
      {safeLink(current.apply_url) && (
        <a
          className="text-link"
          href={safeLink(current.apply_url)}
          target="_blank"
          rel="noreferrer"
        >
          View original posting ↗
        </a>
      )}
      <div className="button-row">
        <button
          className="secondary"
          onClick={() =>
            action(
              () => send(`/api/jobs/${job.id}/evaluate`, { explain: false }),
              "Match recalculated.",
            )
          }
        >
          Recalculate match
        </button>
        <button
          className="secondary"
          onClick={() =>
            action(
              () => send(`/api/jobs/${job.id}/evaluate`, { explain: true }),
              "Explanation requested. Check Review for queued tasks.",
            )
          }
        >
          Request AI explanation
        </button>
      </div>
      {current.filtered_reason && (
        <p className="muted">Filtered: {current.filtered_reason}</p>
      )}
      {current.match && (
        <>
          <p>{current.match.reasoning || "No AI explanation recorded."}</p>
          {current.match.breakdown?.review_reasons?.length ? (
            <div>
              <h3>Review reasons</h3>
              <ul className="reason-detail-list">
                {current.match.breakdown.review_reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
          <div className="two-col">
            <div>
              <h3>Matched skills</h3>
              {current.match.matched.join(", ") || "None recorded"}
            </div>
            <div>
              <h3>Missing skills</h3>
              {current.match.missing.join(", ") || "None recorded"}
            </div>
          </div>
          <details>
            <summary>Score breakdown & eligibility</summary>
            <Json value={current.match} />
          </details>
        </>
      )}
      <Documents jobId={job.id} epoch={epoch} action={action} />
    </Panel>
  );
}
export function CvKeywordChips({ payload }: { payload: unknown }) {
  if (!payload || typeof payload !== "object") return null;
  const record = payload as Record<string, unknown>;
  const matched = Array.isArray(record.matched_keywords)
    ? record.matched_keywords.filter((k): k is string => typeof k === "string" && k.trim().length > 0)
    : [];
  const missing = Array.isArray(record.missing_keywords)
    ? record.missing_keywords.filter((k): k is string => typeof k === "string" && k.trim().length > 0)
    : [];
  if (!matched.length && !missing.length) return null;

  return (
    <div className="cv-keywords">
      {matched.length > 0 && (
        <div className="cv-keyword-group">
          <span className="muted cv-keyword-label">Job keywords your CV covers:</span>
          <div className="reason-chips">
            {matched.map((kw, idx) => (
              <span className="reason-chip reason-chip-grey" key={idx} title={kw}>
                {kw}
              </span>
            ))}
          </div>
        </div>
      )}
      {missing.length > 0 && (
        <div className="cv-keyword-group">
          <span className="muted cv-keyword-label">In the job, not in your CV (not added):</span>
          <div className="reason-chips">
            {missing.map((kw, idx) => (
              <span className="reason-chip reason-chip-amber" key={idx} title={kw}>
                {kw}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function renderDiffLines(diff: string) {
  if (!diff) return null;
  return (
    <details>
      <summary>Changes from your profile</summary>
      <pre className="diff-view">
        {diff.split("\n").map((line, idx) => {
          let cls = "";
          if (
            line.startsWith("---") ||
            line.startsWith("+++") ||
            line.startsWith("@@")
          ) {
            cls = "diff-header muted";
          } else if (line.startsWith("+")) {
            cls = "diff-add diff-plus plus";
          } else if (line.startsWith("-")) {
            cls = "diff-remove diff-minus minus";
          }
          return (
            <span key={idx} className={cls}>
              {line}
              {"\n"}
            </span>
          );
        })}
      </pre>
    </details>
  );
}

function Documents({
  jobId,
  epoch,
  action,
}: {
  jobId: number;
  epoch: number;
  action: Shared["action"];
}) {
  const state = useData<Doc[]>(`/api/jobs/${jobId}/documents`, epoch);
  const [preview, setPreview] = useState<Doc>();
  const [generatingKind, setGeneratingKind] = useState<string | null>(null);

  const docs = state.data || [];
  const kindsInDocs = Array.from(new Set(docs.map((d) => d.kind)));
  const kindsToDisplay = Array.from(new Set(["cv", "cover_letter", ...kindsInDocs]));

  const renderDocRecord = (doc: Doc) => {
    let statusLabel = doc.status;
    let nextStep: React.ReactNode = null;
    const issues: Array<{ claim_id?: string; reason?: string }> = Array.isArray(
      (doc.factcheck as any)?.issues,
    )
      ? (doc.factcheck as any).issues
      : [];

    if (doc.status === "ready") {
      statusLabel = "Ready";
    } else if (doc.status === "draft") {
      statusLabel = "Waiting for AI";
      nextStep = <p className="muted">See AI task queue on Review</p>;
    } else if (doc.status === "checking") {
      statusLabel = "Fact-checking";
    } else if (doc.status === "needs_review") {
      statusLabel = "Needs changes";
      nextStep = (
        <div>
          {issues.map((iss, i) => (
            <p key={i} className="danger-text">
              {iss.reason || iss.claim_id}
            </p>
          ))}
          <p className="muted">
            Generate a new version after checking your profile facts.
          </p>
        </div>
      );
    } else if (doc.status === "failed") {
      statusLabel = "Failed";
    }

    return (
      <div className="record" key={doc.id}>
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
            <strong>
              {formatLabel(doc.kind)} · v{doc.version}
            </strong>
            <span className="tag">{statusLabel}</span>
          </div>
          {nextStep}
          {doc.kind === "cv" && <CvKeywordChips payload={doc.payload} />}
          {renderDiffLines(doc.change_summary)}
        </div>
        <div className="button-row">
          <button
            type="button"
            className="secondary"
            onClick={() =>
              action(
                async () =>
                  setPreview(await request<Doc>(`/api/documents/${doc.id}`)),
                "Document loaded.",
              )
            }
          >
            Read
          </button>
          {["draft", "checking", "failed"].includes(doc.status) &&
            !docs.some(
              (other) =>
                other.kind === doc.kind && other.version > doc.version,
            ) && (
              <button
                type="button"
                className="secondary"
                onClick={() =>
                  action(
                    () => send(`/api/documents/${doc.id}/resume`, {}),
                    "Resume requested. Check document status and Review for queued tasks.",
                  )
                }
              >
                Resume
              </button>
            )}
          {Object.keys(doc.status === "ready" ? doc.downloads : {})
            .filter((f) => ["pdf", "docx"].includes(f))
            .map((f) => (
              <button
                type="button"
                className="secondary"
                key={f}
                onClick={() =>
                  action(
                    () => downloadDocument(doc.id, f),
                    "Download prepared.",
                  )
                }
              >
                {f.toUpperCase()} ↓
              </button>
            ))}
        </div>
      </div>
    );
  };

  return (
    <>
      <h3>Application documents</h3>
      <p className="muted">
        Generation uses confirmed facts. Queued generation and independent fact
        checks appear in Review.
      </p>
      <div className="button-row">
        {["cv", "cover_letter"].map((kind) => {
          const docsOfKind = docs
            .filter((d) => d.kind === kind)
            .sort((a, b) => b.version - a.version);
          const latestOfKind = docsOfKind[0];
          const isDraftOrChecking =
            latestOfKind && ["draft", "checking"].includes(latestOfKind.status);
          const isGenerating = generatingKind === kind;
          const isDisabled = Boolean(isDraftOrChecking || isGenerating);
          const disableReason = isDraftOrChecking
            ? `Generation already in progress (${
                latestOfKind.status === "draft"
                  ? "Waiting for AI"
                  : "Fact-checking"
              }). Check the AI task queue in Review.`
            : undefined;

          return (
            <Fragment key={kind}>
              <button
                type="button"
                className={latestOfKind ? "secondary" : "primary"}
                disabled={isDisabled}
                title={disableReason}
                aria-describedby={
                  disableReason ? `gen-desc-${kind}` : undefined
                }
                onClick={async () => {
                  setGeneratingKind(kind);
                  try {
                    await action(
                      () => send(`/api/jobs/${jobId}/documents`, { kind }),
                      "Document generation requested. Check status and the AI queue.",
                    );
                  } finally {
                    setGeneratingKind(null);
                  }
                }}
              >
                Generate {kind === "cv" ? "CV" : "Cover letter"}
              </button>
              {disableReason && (
                <span id={`gen-desc-${kind}`} className="sr-only">
                  {disableReason}
                </span>
              )}
            </Fragment>
          );
        })}
      </div>
      <State {...state} empty={!docs.length} />
      {kindsToDisplay.map((kind) => {
        const docsOfKind = docs
          .filter((d) => d.kind === kind)
          .sort((a, b) => b.version - a.version);
        if (!docsOfKind.length) return null;
        const latest = docsOfKind[0];
        const earlier = docsOfKind.slice(1);
        return (
          <div key={kind} style={{ marginBottom: "16px" }}>
            {renderDocRecord(latest)}
            {earlier.length > 0 && (
              <details className="earlier-versions">
                <summary>Earlier versions ({earlier.length})</summary>
                {earlier.map((d) => renderDocRecord(d))}
              </details>
            )}
          </div>
        );
      })}
      {preview && (
        <details open>
          <summary>
            Document #{preview.id} · {preview.status}
          </summary>
          {preview.kind === "cv" && <CvKeywordChips payload={preview.payload} />}
          <Json
            value={{ payload: preview.payload, factcheck: preview.factcheck }}
          />
        </details>
      )}
    </>
  );
}
