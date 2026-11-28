"use client";
import {
  Fragment,
  useCallback,
  useEffect,
  useState,
  useRef,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  ApiError,
  backendUrl,
  downloadDocument,
  getToken,
  query,
  request,
  safeLink,
  send,
  TOKEN_KEY,
} from "@/lib/api";
import type {
  Answer,
  Application,
  AppliedItem,
  ApplyStatus,
  Doc,
  Fact,
  Job,
  NeedsYouItem,
  ReviewItem,
  ReviewPreview,
  ReviewPreviewField,
  SettingsData,
  DiscoveryStatus,
  RescoreStatus,
  ManualEmployer,
  Task,
} from "@/lib/types";
const sections = [
  "Overview",
  "Discovery",
  "Matches",
  "Resume",
  "Review",
  "Tracker",
  "Analytics",
  "Settings",
] as const;
type Section = (typeof sections)[number];
const icons = ["◫", "⌕", "◇", "▤", "☑", "▦", "▥", "⚙"];
function useData<T>(path: string, epoch: number) {
  const [state, setState] = useState<{
    path: string;
    data?: T;
    loaded: boolean;
    error: string;
  }>({ path, loaded: false, error: "" });
  useEffect(() => {
    let active = true;
    // A same-path refetch keeps the loaded value visible; clear only the error.
    setState((current) =>
      current.path === path && current.error
        ? { ...current, error: "" }
        : current,
    );
    request<T>(path)
      .then((value) => {
        if (active)
          setState({ path, data: value, loaded: true, error: "" });
      })
      .catch((e) => {
        if (!active) return;
        const message =
          e instanceof ApiError && e.status === 404
            ? "Unavailable · pending backend support."
            : e.message;
        // A failed background refetch keeps the loaded value and surfaces the
        // error; an initial failure has no value to keep.
        setState((current) =>
          current.path === path
            ? { ...current, error: message }
            : { path, loaded: false, error: message },
        );
      });
    return () => {
      active = false;
    };
  }, [path, epoch]);
  // Data belongs to the path that produced it, so a different query never
  // renders the previous query's records while its first response is pending.
  const current = state.path === path ? state : undefined;
  return {
    data: current?.data,
    error: current?.error ?? "",
    loading: !current || (!current.loaded && !current.error),
  };
}
function Panel({
  id,
  title,
  children,
  aside,
}: {
  id?: string;
  title: string;
  children: ReactNode;
  aside?: ReactNode;
}) {
  return (
    <section className="panel" id={id}>
      <div className="panel-head">
        <h2>{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}
function State({
  loading,
  error,
  empty,
}: {
  loading: boolean;
  error: string;
  empty?: boolean;
}) {
  return loading ? (
    <p className="empty" role="status">
      Loading local records…
    </p>
  ) : error ? (
    <p className="empty error" role="alert">
      {error}
    </p>
  ) : empty ? (
    <p className="empty">
      Nothing here yet. Your real records will appear here.
    </p>
  ) : null;
}
function Json({ value }: { value: unknown }) {
  return <pre>{JSON.stringify(value, null, 2)}</pre>;
}
function Fields({ names }: { names: string[] }) {
  return (
    <>
      {names.map((name) => (
        <label key={name}>
          {name.replaceAll("_", " ")}
          <input
            name={name}
            required
            type={name.includes("url") ? "url" : "text"}
          />
        </label>
      ))}
    </>
  );
}
export default function Dashboard() {
  const [section, setSection] = useState<Section>("Overview");
  const [epoch, setEpoch] = useState(0);
  const [connected, setConnected] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const navigate = useCallback((s: Section) => {
    setSection(s);
    window.location.hash = s.toLowerCase();
  }, []);
  useEffect(() => {
    const syncSection = () => {
      const hash = window.location.hash.replace(/^#/, "").toLowerCase();
      const match = sections.find((s) => s.toLowerCase() === hash);
      if (match) {
        setSection(match);
      } else {
        setSection("Overview");
        window.history.replaceState(
          null,
          "",
          window.location.pathname + window.location.search + "#overview",
        );
      }
    };
    syncSection();
    window.addEventListener("hashchange", syncSection);
    return () => window.removeEventListener("hashchange", syncSection);
  }, []);
  useEffect(() => {
    setConnected(!!getToken());
  }, []);
  const refresh = useCallback(() => setEpoch((n) => n + 1), []);
  const action = async (
    work: () => Promise<unknown>,
    message = "Saved to your local workspace.",
  ) => {
    setBusy(true);
    setNotice("");
    try {
      await work();
      setNotice(message);
      refresh();
    } catch (e) {
      setNotice(e instanceof Error ? e.message : "Request failed");
    } finally {
      setBusy(false);
    }
  };
  const shared = { epoch, action, busy };
  return (
    <div className="shell">
      <aside className="sidebar">
        <a
          href="#overview"
          className="brand"
          onClick={() => navigate("Overview")}
        >
          <span className="brand-icon">
            f<span>↗</span>
          </span>
          fieldwork<span className="brand-dot" aria-hidden="true">.</span>
        </a>
        <div className="workspace-label">PERSONAL WORKSPACE</div>
        <nav aria-label="Main navigation">
          {sections.map((s, i) => (
            <button
              key={s}
              className={section === s ? "nav active" : "nav"}
              onClick={() => {
                navigate(s);
                setNotice("");
              }}
              aria-current={section === s ? "page" : undefined}
            >
              <span aria-hidden="true">{icons[i]}</span>
              {s}
              {s === "Review" && <span className="nav-pip" />}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <span className="privacy-mark">◈</span>
          <strong>Local by design</strong>
          <p>
            Your next chapter.
            <br />
            Your data, on your machine.
          </p>
          <span className="local-pill">
            <i /> LOCAL WORKSPACE
          </span>
        </div>
      </aside>
      <main>
        <header className="topbar">
          <span>
            Workspace <span className="slash">/</span>{" "}
            <strong>{section}</strong>
          </span>
          <div className="top-actions">
            <span className="connection">
              <i className={connected ? "on" : ""} />
              {connected ? "Token saved" : "Not connected"}
            </span>
            <button
              className="avatar"
              aria-label="Open session settings"
              onClick={() => navigate("Settings")}
            >
              ME
            </button>
          </div>
        </header>
        <div className="content">
          <div className="page-heading">
            <div>
              <p className="eyebrow">YOUR CAREER, WITH INTENTION</p>
              <h1>
                {section === "Overview" ? "Make your next move." : section}
              </h1>
              <p className="subtitle">
                {
                  {
                    Overview:
                      "A little clarity. A focused search. A step closer to what’s next.",
                    Discovery: "Find opportunities worth your attention.",
                    Matches: "See where your experience meets opportunity.",
                    Resume:
                      "Build from the facts. Tell your story with confidence.",
                    Review: "A human checkpoint for every important detail.",
                    Tracker: "Keep your applications moving forward.",
                    Analytics: "Understand your search through real activity.",
                    Settings: "Your workspace. Your rules.",
                  }[section]
                }
              </p>
            </div>
            <button className="secondary" disabled={busy} onClick={refresh}>
              ↻ Refresh
            </button>
          </div>
          {!connected && section !== "Settings" && (
            <div className="connect-banner">
              <span>◈ Connect to your local backend to get started.</span>
              <button onClick={() => navigate("Settings")}>
                Open settings ↗
              </button>
            </div>
          )}
          <div aria-live="polite" aria-atomic="true">{notice && (
            <div className="notice">
              {notice}
              <button
                aria-label="Dismiss notification"
                onClick={() => setNotice("")}
              >
                ×
              </button>
            </div>
          )}</div>
          <fieldset disabled={busy} className="workspace-body">
            {section === "Overview" ? (
              <Overview {...shared} navigate={navigate} />
            ) : section === "Discovery" || section === "Matches" ? (
              <Jobs key={section} {...shared} matches={section === "Matches"} />
            ) : section === "Resume" ? (
              <Resume {...shared} />
            ) : section === "Review" ? (
              <Review {...shared} navigate={navigate} />
            ) : section === "Tracker" ? (
              <Tracker {...shared} />
            ) : section === "Analytics" ? (
              <Metrics {...shared} />
            ) : (
              <Settings {...shared} onConnection={setConnected} />
            )}
          </fieldset>
          <footer>
            <span>FIELDWORK / A MORE INTENTIONAL SEARCH</span>
            <span>No telemetry. No external assets.</span>
          </footer>
        </div>
      </main>
    </div>
  );
}
type Shared = {
  epoch: number;
  busy: boolean;
  action: (work: () => Promise<unknown>, message?: string) => Promise<void>;
};
function asCount(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function Overview({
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
const ACRONYMS: Record<string, string> = {
  ai: "AI",
  cv: "CV",
  it: "IT",
  uae: "UAE",
  url: "URL",
  api: "API",
};
function formatLabel(raw: string): string {
  return raw
    .replaceAll("_", " ")
    .trim()
    .split(/\s+/)
    .map((word, index) => {
      const lower = word.toLowerCase();
      if (ACRONYMS[lower]) return ACRONYMS[lower];
      if (index === 0) return lower.charAt(0).toUpperCase() + lower.slice(1);
      return lower;
    })
    .join(" ");
}
function localTimestamp(value: string): string {
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z";
  const d = new Date(normalized);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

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
function Jobs({ epoch, action, matches }: Shared & { matches: boolean }) {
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
function eligibilityLabel(eligibility?: string | null): string {
  const norm = eligibility?.toLowerCase();
  if (norm === "eligible") return "Eligible";
  if (norm === "review") return "Check details";
  if (norm === "ineligible" || norm === "excluded") return "Not eligible";
  return "Unscored";
}

function scoreBand(score: number): { label: string; cls: string } {
  if (score >= 70) return { label: "Strong", cls: "band-strong" };
  if (score >= 50) return { label: "Fair", cls: "band-fair" };
  return { label: "Weak", cls: "band-weak" };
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
function CvKeywordChips({ payload }: { payload: unknown }) {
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
const FACT_KINDS = [
  "contact",
  "education",
  "experience",
  "projects",
  "skills",
  "certifications",
  "other",
] as const;

function Resume({ epoch, action }: Shared) {
  const facts = useData<Fact[]>("/api/profile/facts", epoch);
  const [selected, setSelected] = useState<number[]>([]);
  const grouped = FACT_KINDS.map((kind) => {
    const items = (facts.data ?? []).filter((f) => {
      const k = f.kind.toLowerCase();
      if (kind === "other") {
        return !FACT_KINDS.slice(0, -1).includes(
          k as (typeof FACT_KINDS)[number],
        );
      }
      return k === kind;
    });
    return { kind, items };
  }).filter((g) => g.items.length > 0);
  return (
    <Panel
      title="Your source of truth"
      aside={
        <span className="tag">
          {facts.data?.filter((f) => f.confirmed).length ?? "—"} CONFIRMED
        </span>
      }
    >
      <p className="muted">
        Import a PDF or DOCX, review extracted facts, then confirm only what is
        accurate.
      </p>
      <form
        className="upload"
        onSubmit={(e) => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          const file = form.get("file") as File;
          if (file.size > 10 * 1024 * 1024) {
            void action(async () => {
              throw new Error("CV exceeds 10 MiB");
            });
            return;
          }
          void action(
            () => request("/api/profile/cv", { method: "POST", body: form }),
            "CV import requested. If queued, complete the task in Review.",
          );
        }}
      >
        <label>
          ↑ Import your resume
          <input type="file" accept=".pdf,.docx" name="file" required />
        </label>
        <button className="primary">Import CV</button>
      </form>
      <State {...facts} empty={!facts.data?.length} />
      <div className="button-row">
        <button
          className="secondary"
          disabled={!selected.length}
          onClick={() =>
            action(async () => {
              await send("/api/profile/facts/confirm", { ids: selected });
              setSelected([]);
            }, "Selected facts confirmed.")
          }
        >
          Confirm selected ({selected.length})
        </button>
      </div>
      {grouped.map(({ kind, items }) => (
        <details
          key={kind}
          open={kind === "contact" || kind === "skills"}
          className="fact-group"
        >
          <summary>
            {formatLabel(kind)} ({items.length})
          </summary>
          {items.map((f) => (
            <FactRow
              key={f.id}
              fact={f}
              selected={selected.includes(f.id)}
              toggle={() =>
                setSelected(
                  selected.includes(f.id)
                    ? selected.filter((id) => id !== f.id)
                    : [...selected, f.id],
                )
              }
              action={action}
            />
          ))}
        </details>
      ))}
    </Panel>
  );
}
function FactRow({
  fact,
  selected,
  toggle,
  action,
}: {
  fact: Fact;
  selected: boolean;
  toggle: () => void;
  action: Shared["action"];
}) {
  const [text, setText] = useState(fact.text);
  useEffect(() => setText(fact.text), [fact.text]);
  const isShort = fact.text.length <= 80 && !fact.text.includes("\n");
  const rows = Math.max(2, Math.min(8, Math.ceil(text.length / 72)));
  return (
    <div className="fact-row">
      <input
        aria-label={`Select fact ${fact.id}`}
        type="checkbox"
        checked={selected}
        onChange={toggle}
      />
      <div className="fact-main">
        <span className="tag">
          {fact.confirmed ? "confirmed" : "needs review"}
        </span>
        <label className="sr-only" htmlFor={`fact-${fact.id}`}>
          Fact {fact.id}
        </label>
        {isShort ? (
          <input
            id={`fact-${fact.id}`}
            type="text"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        ) : (
          <textarea
            id={`fact-${fact.id}`}
            rows={rows}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        )}
      </div>
      <div className="button-row">
        <button
          className="secondary"
          disabled={text === fact.text}
          onClick={() =>
            action(() =>
              send(`/api/profile/facts/${fact.id}`, { text }, "PATCH"),
            )
          }
        >
          Save edit
        </button>
        <button
          className="danger danger-outline"
          onClick={() => {
            if (
              !window.confirm(
                "Delete this fact?\n\n" + fact.text.slice(0, 80),
              )
            )
              return;
            void action(
              () =>
                request(`/api/profile/facts/${fact.id}`, { method: "DELETE" }),
              "Fact deleted.",
            );
          }}
        >
          Delete
        </button>
      </div>
    </div>
  );
}
const REASON_LABELS: Record<string, string> = {
  captcha: "CAPTCHA challenge required",
  login: "Login required",
  email_code: "Email verification code required",
  mfa: "Two-step verification / MFA required",
  unsupported: "Unsupported job application site",
  missing_answer: "Missing required answer",
  unsupported_field: "Unsupported form field or assessment",
  profile_unsafe: "Browser profile unsafe",
  profile_busy: "Browser profile busy",
  board_cap: "Daily board submission cap reached",
  form_changed: "Application form changed",
  stale: "Application preview is stale",
  document_changed: "Application documents changed",
  adapter_disabled: "Site adapter is disabled",
  submit_unconfirmed: "Runner clicked submit but could not confirm",
  not_prepared: "Form not prepared",
};

const BLOCKER_HINTS: Record<string, string> = {
  login: "Run scripts/browser_login.py <board> and log in by hand",
  captcha: "Complete the CAPTCHA or verification challenge manually on the site",
  mfa: "Complete two-factor authentication or verification code challenge on the site",
  missing_answer: "Provide answers for required questions in Review or Verified Answers",
  unsupported_field: "Form contains an unsupported widget or assessment; complete manually",
  profile_unsafe: "Fix profile directory permissions (must be mode 0700 and inside data directory)",
  profile_busy: "Browser profile is locked by another process; wait or close the browser",
  board_cap: "Daily board limit reached; further submissions deferred until tomorrow",
};

function formatReason(reason: string): string {
  return REASON_LABELS[reason] || reason.replace(/_/g, " ");
}

function formatBlockerHint(reason: string): string | null {
  return BLOCKER_HINTS[reason] || null;
}

function ReviewScreenshot({
  applicationId,
  title,
}: {
  applicationId: number;
  title: string;
}) {
  const [src, setSrc] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    request<Blob>(`/api/review/${applicationId}/screenshot`, {}, true)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch(() => {});

    return () => {
      active = false;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [applicationId]);

  if (!src) return null;
  return (
    <details className="review-screenshot-details">
      <summary>Form screenshot</summary>
      <div className="review-screenshot-wrap">
        <a href={src} target="_blank" rel="noreferrer">
          <img
            src={src}
            alt={`Form screenshot for ${title}`}
            className="review-screenshot"
          />
        </a>
      </div>
    </details>
  );
}

function ReceiptModal({
  applicationId,
  onClose,
}: {
  applicationId: number;
  onClose: () => void;
}) {
  const [src, setSrc] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    request<Blob>(`/api/review/${applicationId}/receipt`, {}, true)
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed to load receipt");
      });

    return () => {
      active = false;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [applicationId]);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    closeBtnRef.current?.focus();
    return () => {
      if (previous && previous.isConnected) {
        previous.focus();
      }
    };
  }, []);

  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
      return;
    }
    if (e.key !== "Tab") return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const focusables = Array.from(
      dialog.querySelectorAll<HTMLElement>(
        "button, [href], [tabindex]:not([tabindex=\"-1\"])",
      ),
    );
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (e.shiftKey) {
      if (document.activeElement === first) {
        e.preventDefault();
        last.focus();
      }
    } else {
      if (document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  };

  return (
    <div
      ref={dialogRef}
      className="receipt-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Submission receipt"
      onKeyDown={handleKeyDown}
    >
      <div className="receipt-modal-content">
        <div className="receipt-modal-header">
          <h3>Submission receipt</h3>
          <button
            ref={closeBtnRef}
            type="button"
            className="secondary"
            onClick={onClose}
          >
            Close
          </button>
        </div>
        {error && <p className="danger-text">{error}</p>}
        {!error && !src && <p className="muted">Loading receipt...</p>}
        {src && (
          <img src={src} alt="Submission receipt" className="receipt-image" />
        )}
      </div>
    </div>
  );
}

type ReviewField = ReviewPreviewField & {
  kind?: string;
  sensitive?: boolean;
  options?: string[];
};

function isFileField(field: ReviewField): boolean {
  return field.kind === "file" || /\battach\b/i.test(field.label || field.key);
}

function fileAttachLabel(field: ReviewField): string {
  return /cover/i.test(field.label || field.key)
    ? "Attached automatically: Cover letter"
    : "Attached automatically: CV";
}

function humanSourceLabel(source: string, hasValue: boolean): string {
  if (source === "fact" || source === "profile") return "From your profile";
  if (source === "document") return "Your CV / cover letter";
  if (source === "verified" || source === "answer") return "Saved answer";
  if (!source || source === "empty") return "Needs your answer";
  return hasValue ? source : "Needs your answer";
}

function FieldRow({
  applicationId,
  field,
  action,
  inputId,
}: {
  applicationId: number;
  field: ReviewField;
  action: Shared["action"];
  inputId?: string;
}) {
  const [val, setVal] = useState(field.value);
  const [localSource, setLocalSource] = useState(field.source);
  const [remember, setRemember] = useState(false);
  const [drafting, setDrafting] = useState(false);
  const [draftError, setDraftError] = useState("");

  useEffect(() => {
    setVal(field.value);
    setLocalSource(field.source);
  }, [field.value, field.source]);

  const isFile = isFileField(field);
  const isDraft = localSource === "ai_draft";
  const isEmpty = !val || !val.trim();
  const fieldKind = field.kind || "text";
  const canDraft =
    !isFile &&
    isEmpty &&
    !field.sensitive &&
    ["text", "textarea", "select"].includes(fieldKind);
  const useTextarea = !isFile && (fieldKind === "textarea" || val.length > 80);
  const textareaRows = Math.max(
    3,
    Math.min(10, Math.ceil(Math.max(val.length, 1) / 80)),
  );

  const handleDraft = async () => {
    setDrafting(true);
    setDraftError("");
    try {
      const res = await send<ReviewField>(
        `/api/review/${applicationId}/fields/${encodeURIComponent(field.key)}/draft`,
        {},
      );
      if (res && typeof res.value === "string") {
        setVal(res.value);
      }
      setLocalSource(res?.source || "ai_draft");
    } catch (err) {
      setDraftError(
        err instanceof Error ? err.message : "Could not draft answer.",
      );
    } finally {
      setDrafting(false);
    }
  };

  return (
    <div className={`review-field-row${isDraft ? " draft" : ""}`}>
      <div className="review-field-header">
        <strong>{field.label || field.key}</strong>
        {field.required && <span className="tag">Required</span>}
        {isDraft ? (
          <span className="draft-badge">AI draft: check this</span>
        ) : (
          <span className="muted review-field-source">
            {humanSourceLabel(localSource, !isEmpty)}
          </span>
        )}
      </div>

      {isFile ? (
        <p className="muted review-field-file">{fileAttachLabel(field)}</p>
      ) : (
        <div className="review-field-controls">
          {useTextarea ? (
            <textarea
              id={inputId}
              rows={textareaRows}
              value={val}
              onChange={(e) => setVal(e.target.value)}
              aria-label={`Value for ${field.label || field.key}`}
            />
          ) : (
            <input
              id={inputId}
              value={val}
              onChange={(e) => setVal(e.target.value)}
              aria-label={`Value for ${field.label || field.key}`}
            />
          )}
          <div className="review-field-actions">
            <label className="check">
              <input
                type="checkbox"
                checked={remember}
                onChange={(e) => setRemember(e.target.checked)}
              />
              Remember
            </label>
            <button
              type="button"
              className="secondary"
              onClick={() =>
                action(
                  () =>
                    send(
                      `/api/review/${applicationId}/fields/${encodeURIComponent(field.key)}`,
                      { value: val, remember },
                      "PUT",
                    ),
                  "Field updated.",
                )
              }
            >
              Save
            </button>
            {canDraft && (
              <button
                type="button"
                className="secondary"
                disabled={drafting}
                onClick={() => void handleDraft()}
              >
                {drafting ? "Drafting…" : "Draft with AI"}
              </button>
            )}
          </div>
        </div>
      )}

      {field.sensitive && (
        <p className="muted field-sensitive-note">
          Answer this yourself (AI never answers this)
        </p>
      )}
      {draftError && (
        <p className="danger-text field-draft-error" role="status">
          {draftError}
        </p>
      )}
    </div>
  );
}

function ReviewCard({
  item,
  selected,
  onToggleSelect,
  action,
  error,
}: {
  item: ReviewItem;
  selected: boolean;
  onToggleSelect: () => void;
  action: Shared["action"];
  error?: string;
}) {
  const canApprove = !!item.preview && !item.preview.blocker;
  const [cvPayload, setCvPayload] = useState<unknown>(
    (item as { cv_payload?: unknown }).cv_payload ?? null,
  );

  useEffect(() => {
    const inlinePayload = (item as { cv_payload?: unknown }).cv_payload;
    if (inlinePayload) {
      setCvPayload(inlinePayload);
      return;
    }
    if (!item.cv_doc_id) {
      setCvPayload(null);
      return;
    }
    let active = true;
    request<Doc>(`/api/documents/${item.cv_doc_id}`)
      .then((doc) => {
        if (active && doc && typeof doc === "object" && "payload" in doc) {
          setCvPayload(doc.payload);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [item]);

  const fields: ReviewField[] = item.preview?.fields || [];
  const missingRequired = fields.filter(
    (f) => f.required && !isFileField(f) && (!f.value || !f.value.trim()),
  );
  const firstMissingId = missingRequired[0]
    ? `field-${item.application_id}-${missingRequired[0].key}`
    : null;

  const needsAnswer = fields.filter(
    (f) => !isFileField(f) && (!f.value || !f.value.trim() || f.source === "empty"),
  );
  const aiDrafts = fields.filter(
    (f) =>
      !isFileField(f) &&
      Boolean(f.value && f.value.trim()) &&
      f.source === "ai_draft",
  );
  const filled = fields.filter(
    (f) => !needsAnswer.includes(f) && !aiDrafts.includes(f),
  );

  const fieldGroups = [
    { title: `Needs your answer (${needsAnswer.length})`, items: needsAnswer },
    { title: `AI drafts to check (${aiDrafts.length})`, items: aiDrafts },
    { title: `Filled (${filled.length})`, items: filled },
  ].filter((g) => g.items.length > 0);

  return (
    <div className="review-card">
      <div className="review-card-header">
        <label className="check review-check-label">
          <input
            type="checkbox"
            checked={selected}
            disabled={!canApprove}
            aria-label={`Select ${item.job.title}`}
            onChange={onToggleSelect}
          />
          <strong>{item.job.title}</strong> · <span>{item.job.company}</span>
        </label>
        <div className="review-card-score">
          <span className="tag">
            Score: {item.score != null ? item.score : "N/A"}
          </span>
        </div>
      </div>

      <div className="review-card-docs">
        {item.cv_doc_id && (
          <button
            type="button"
            className="secondary"
            onClick={() => downloadDocument(item.cv_doc_id!, "pdf")}
          >
            Download CV
          </button>
        )}
        {item.cover_doc_id && (
          <button
            type="button"
            className="secondary"
            onClick={() => downloadDocument(item.cover_doc_id!, "pdf")}
          >
            Download Cover Letter
          </button>
        )}
      </div>

      <CvKeywordChips payload={cvPayload} />

      {!item.preview && (
        <div className="prepare-wrap">
          <p className="muted">Form preparation needed before review.</p>
          <button
            type="button"
            className="primary"
            onClick={() =>
              action(
                () => send(`/api/review/${item.application_id}/prepare`, {}),
                "Form prepared.",
              )
            }
          >
            Prepare form
          </button>
        </div>
      )}

      {item.preview?.blocker && (
        <div className="blocker-banner" role="alert">
          {item.preview.blocker === "missing_answer" ||
          missingRequired.length > 0 ? (
            <>
              <strong>
                Blocked: {missingRequired.length || 1} required answers missing
              </strong>
              {firstMissingId && (
                <>
                  {" · "}
                  <a
                    className="text-link"
                    href={`#${firstMissingId}`}
                    onClick={(e) => {
                      e.preventDefault();
                      document.getElementById(firstMissingId)?.focus();
                    }}
                  >
                    Jump to first missing field
                  </a>
                </>
              )}
            </>
          ) : (
            <>
              <strong>Blocked:</strong> {formatReason(item.preview.blocker)}
            </>
          )}
        </div>
      )}

      {error && (
        <div className="card-error-banner" role="alert">
          {error}
        </div>
      )}

      {item.preview?.has_screenshot && (
        <ReviewScreenshot
          applicationId={item.application_id}
          title={item.job.title}
        />
      )}

      {fieldGroups.length > 0 && (
        <div className="review-fields-groups">
          {fieldGroups.map((group) => (
            <div key={group.title} className="review-field-group">
              <h3 className="review-field-group-title">{group.title}</h3>
              <div className="review-fields-list">
                {group.items.map((f) => (
                  <FieldRow
                    key={f.key}
                    applicationId={item.application_id}
                    field={f}
                    action={action}
                    inputId={`field-${item.application_id}-${f.key}`}
                  />
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function Review({ epoch, busy, action, navigate }: Shared & { navigate?: (section: Section) => void }) {
  const tasks = useData<Task[]>("/api/ai/tasks?status=pending", epoch);
  const answers = useData<Answer[]>("/api/answers", epoch);

  const reviewList = useData<ReviewItem[]>("/api/review", epoch);
  const needsYouList = useData<NeedsYouItem[]>("/api/review/needs-you", epoch);
  const appliedList = useData<AppliedItem[]>("/api/review/applied", epoch);
  const applications = useData<Application[]>("/api/applications", epoch);

  const [tickedIds, setTickedIds] = useState<Set<number>>(new Set());
  const [itemErrors, setItemErrors] = useState<Record<number, string>>({});
  const [runnerStatus, setRunnerStatus] = useState<string>("");
  const [applying, setApplying] = useState(false);
  const [isPolling, setIsPolling] = useState(false);
  const [receiptModalId, setReceiptModalId] = useState<number | null>(null);

  const [retryingId, setRetryingId] = useState<number | null>(null);
  const [retryErrors, setRetryErrors] = useState<Record<number, string>>({});
  const [discardingId, setDiscardingId] = useState<number | null>(null);

  const handleRetry = async (taskId: number) => {
    setRetryingId(taskId);
    setRetryErrors((prev) => {
      const copy = { ...prev };
      delete copy[taskId];
      return copy;
    });
    try {
      await send(`/api/ai/tasks/${taskId}/retry`, {});
      await action(
        async () => {},
        "AI retry completed. Follow-on tasks and documents refreshed.",
      );
    } catch (err: unknown) {
      const msg =
        err instanceof ApiError
          ? err.message
          : err instanceof Error
            ? err.message
            : String(err);
      setRetryErrors((prev) => ({ ...prev, [taskId]: msg }));
      await action(() => Promise.reject(new Error("Retry failed: " + msg)), "");
    } finally {
      setRetryingId(null);
    }
  };

  const handleDiscard = async (taskId: number) => {
    setDiscardingId(taskId);
    try {
      await action(
        () => send(`/api/ai/tasks/${taskId}/discard`, {}),
        "Task discarded.",
      );
    } finally {
      setDiscardingId(null);
    }
  };

  const approvableItems = (reviewList.data || []).filter(
    (it) => it.preview && !it.preview.blocker && it.preview.payload_sha256,
  );

  const handleTickAll = () => {
    const allTicked =
      approvableItems.length > 0 &&
      approvableItems.every((it) => tickedIds.has(it.application_id));
    if (allTicked) {
      setTickedIds(new Set());
    } else {
      setTickedIds(new Set(approvableItems.map((it) => it.application_id)));
    }
  };

  const handleApply = async () => {
    const toApply = approvableItems.filter((it) =>
      tickedIds.has(it.application_id),
    );
    if (!toApply.length) return;

    setApplying(true);
    setRunnerStatus("");
    setItemErrors({});

    try {
      const items = toApply.map((it) => ({
        application_id: it.application_id,
        payload_sha256: it.preview!.payload_sha256,
      }));

      const res = await send<{
        results: Array<{
          application_id: number;
          ok: boolean;
          error: string | null;
        }>;
      }>("/api/review/approve", { items });

      const newErrors: Record<number, string> = {};
      if (res?.results) {
        for (const r of res.results) {
          if (!r.ok && r.error) {
            newErrors[r.application_id] = r.error;
          }
        }
      }
      setItemErrors(newErrors);

      try {
        await send("/api/apply/run", {});
        setRunnerStatus("Apply runner started.");
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          setRunnerStatus("Apply runner is already running.");
        } else {
          throw err;
        }
      }

      setIsPolling(true);
    } catch (err) {
      setRunnerStatus(
        err instanceof Error ? err.message : "Error during apply",
      );
    } finally {
      setApplying(false);
    }
  };

  useEffect(() => {
    if (!isPolling) return;
    const interval = setInterval(async () => {
      try {
        const st = await request<ApplyStatus>("/api/apply/status");
        if (!st.running) {
          setIsPolling(false);
          setRunnerStatus("Runner finished.");
          void action(async () => {}, "Applications submitted.");
        }
      } catch {
        setIsPolling(false);
      }
    }, 3000);
    return () => clearInterval(interval);
  }, [isPolling, action]);

  const approvedCount =
    applications.data?.filter((a) => a.status === "Approved").length ?? 0;

  return (
    <>
      <div className="stage-bar">
        <a
          className="stage-counter"
          href="#review-ready"
          onClick={(e) => {
            e.preventDefault();
            document.getElementById("review-ready")?.scrollIntoView({ block: "start" });
          }}
        >
          <span className="stage-label">To review</span>
          <strong className="stage-number">
            {reviewList.data?.length ?? 0}
          </strong>
        </a>
        <a
          className="stage-counter"
          href="#review-needs-you"
          onClick={(e) => {
            e.preventDefault();
            document.getElementById("review-needs-you")?.scrollIntoView({ block: "start" });
          }}
        >
          <span className="stage-label">Needs you</span>
          <strong className="stage-number">
            {needsYouList.data?.length ?? 0}
          </strong>
        </a>
        <a
          className="stage-counter"
          href="#review-ready"
          onClick={(e) => {
            e.preventDefault();
            document.getElementById("review-ready")?.scrollIntoView({ block: "start" });
          }}
        >
          <span className="stage-label">Applying (Approved)</span>
          <strong className="stage-number">{approvedCount}</strong>
        </a>
        <a
          className="stage-counter"
          href="#review-applied"
          onClick={(e) => {
            e.preventDefault();
            document.getElementById("review-applied")?.scrollIntoView({ block: "start" });
          }}
        >
          <span className="stage-label">Applied</span>
          <strong className="stage-number">
            {appliedList.data?.length ?? 0}
          </strong>
        </a>
      </div>

      <Panel
        id="review-ready"
        title="Ready for review"
        aside={<span className="tag">APPROVAL REQUIRED</span>}
      >
        <div className="review-actions">
          <button
            type="button"
            className="secondary"
            onClick={handleTickAll}
            disabled={!approvableItems.length}
          >
            Tick all
          </button>
          <button
            type="button"
            className="primary"
            disabled={tickedIds.size === 0 || applying}
            onClick={handleApply}
          >
            Apply to {tickedIds.size} ticked
          </button>
          {runnerStatus && <span className="muted">{runnerStatus}</span>}
        </div>

        <State
          loading={reviewList.loading}
          error={reviewList.error}
          empty={false}
        />
        {!reviewList.loading &&
          !reviewList.error &&
          (!reviewList.data || reviewList.data.length === 0) && (
            <div className="empty">
              <p>
                No applications are ready yet. A job appears here once its CV and
                cover letter are both ready.
              </p>
              {(() => {
                const cvPreparedCount = (applications.data || []).filter(
                  (a) => a.status === "CV Prepared",
                ).length;
                if (cvPreparedCount > 0) {
                  return (
                    <div style={{ marginTop: "12px" }}>
                      <p>
                        {cvPreparedCount} job(s) have a CV but no finished cover
                        letter — open them from Matches.
                      </p>
                      <button
                        type="button"
                        className="secondary"
                        style={{ marginTop: "8px" }}
                        onClick={() => navigate?.("Matches")}
                      >
                        Open Matches
                      </button>
                    </div>
                  );
                }
                return null;
              })()}
            </div>
          )}
        {reviewList.data?.map((item) => (
          <ReviewCard
            key={item.application_id}
            item={item}
            selected={tickedIds.has(item.application_id)}
            onToggleSelect={() => {
              setTickedIds((prev) => {
                const next = new Set(prev);
                if (next.has(item.application_id)) {
                  next.delete(item.application_id);
                } else {
                  next.add(item.application_id);
                }
                return next;
              });
            }}
            action={action}
            error={itemErrors[item.application_id]}
          />
        ))}
      </Panel>

      <Panel
        id="review-needs-you"
        title="Needs you"
        aside={<span className="tag">MANUAL ACTION</span>}
      >
        <State {...needsYouList} empty={!needsYouList.data?.length} />
        {needsYouList.data?.map((item) => (
          <div key={item.application_id} className="card needs-you-card">
            <div className="card-header">
              <strong>{item.job.title}</strong> · <span>{item.job.company}</span>
            </div>
            <p className="danger-text">
              <strong>Reason:</strong> {formatReason(item.reason)}
            </p>
            {formatBlockerHint(item.reason) && (
              <p className="hint-text">
                {formatBlockerHint(item.reason)}
              </p>
            )}
            <div className="card-actions">
              {safeLink(item.job.apply_url) && (
                <a
                  href={safeLink(item.job.apply_url)}
                  target="_blank"
                  rel="noreferrer"
                  className="secondary button-link"
                >
                  Open application page
                </a>
              )}
              <button
                type="button"
                className="primary"
                onClick={() =>
                  action(
                    () =>
                      send(
                        `/api/applications/${item.application_id}`,
                        { status: "Submitted" },
                        "PATCH",
                      ),
                    "Application marked as submitted.",
                  )
                }
              >
                I applied myself
              </button>
            </div>
          </div>
        ))}
      </Panel>

      <Panel id="review-applied" title="Applied" aside={<span className="tag">COMPLETED</span>}>
        <State {...appliedList} empty={!appliedList.data?.length} />
        {appliedList.data?.map((item) => (
          <div key={item.application_id} className="card applied-card">
            <div className="card-header">
              <strong>{item.job.title}</strong> · <span>{item.job.company}</span>
            </div>
            <p className="muted">
              <span>
                {item.applied_at
                  ? new Date(item.applied_at).toLocaleDateString()
                  : "Recently"}
              </span>
              {" · "}
              <span className="tag">{item.status}</span>
            </p>
            {item.has_receipt && (
              <button
                type="button"
                className="secondary"
                onClick={() => setReceiptModalId(item.application_id)}
              >
                View receipt
              </button>
            )}
          </div>
        ))}
        {receiptModalId !== null && (
          <ReceiptModal
            applicationId={receiptModalId}
            onClose={() => setReceiptModalId(null)}
          />
        )}
      </Panel>

      <Panel
        title="AI task queue"
        aside={<span className="tag">MANUAL HANDOFF</span>}
      >
        <p className="muted">
          Tasks wait here when the AI provider could not run (usage limit, error
          or missing CLI). Retry with AI, or paste a JSON result from another
          tool.
        </p>
        <State {...tasks} empty={!tasks.data?.length} />
        {(() => {
          const allTasks = tasks.data || [];
          const activeTasks = allTasks.filter(
            (t) => !(t.document && t.document.latest === false),
          );
          const supersededTasks = allTasks.filter((t) =>
            Boolean(t.document && t.document.latest === false),
          );

          const taskSummaryLabel = (task: Task): string => {
            if (task.document && task.job) {
              const rawKind = task.document.kind;
              const kindName =
                rawKind === "cv"
                  ? "CV"
                  : rawKind === "cover_letter"
                    ? "Cover letter"
                    : rawKind.replace("_", " ");
              const jobPart = `${task.job.company} — ${task.job.title}`;
              if (task.task === "factcheck_judge") {
                const lowerKind =
                  rawKind === "cv" ? "CV" : kindName.toLowerCase();
                return `Fact check for ${lowerKind} v${task.document.version} · ${jobPart}`;
              }
              return `${kindName} v${task.document.version} · ${jobPart}`;
            }
            return `#${task.id} · ${task.task}`;
          };

          const friendlyTaskError = (err: string): string => {
            if (/usage limit|quota|rate limit/i.test(err)) {
              return "The AI provider hit its usage limit. Try again after it resets.";
            }
            if (/timeout|timed out/i.test(err)) {
              return "The AI provider timed out. Try again.";
            }
            if (/not found|missing cli|unavailable/i.test(err)) {
              return "The AI provider is currently unavailable.";
            }
            return "The last AI attempt failed.";
          };

          return (
            <>
              {activeTasks.map((task) => (
                <div key={task.id} className="task-card">
                  <div className="task-head">
                    <strong>{taskSummaryLabel(task)}</strong>
                    {task.created_at && (
                      <span className="muted">
                        {new Date(task.created_at).toLocaleTimeString()}
                      </span>
                    )}
                    <span
                      className={
                        "chip " + (task.last_error ? "chip-danger" : "chip-wait")
                      }
                    >
                      {task.last_error ? "Failed" : "Waiting"}
                    </span>
                  </div>
                  {task.last_error && (
                    <>
                      <p className="warning-text">
                        {friendlyTaskError(task.last_error)}
                      </p>
                      <details className="task-tech-details">
                        <summary>Technical details</summary>
                        <pre className="task-raw-error">{task.last_error}</pre>
                      </details>
                    </>
                  )}
                  {retryErrors[task.id] && (
                    <p className="danger-text">{retryErrors[task.id]}</p>
                  )}
                  <div className="task-actions">
                    <button
                      type="button"
                      className="primary"
                      disabled={retryingId === task.id || busy}
                      onClick={() => handleRetry(task.id)}
                    >
                      {retryingId === task.id ? "Retrying…" : "Retry with AI"}
                    </button>
                  </div>
                  <details style={{ marginTop: "12px" }}>
                    <summary>Paste a result manually</summary>
                    <h3>System instructions</h3>
                    <pre>{task.system}</pre>
                    <h3>Prompt</h3>
                    <pre>{task.prompt}</pre>
                    <h3>Output schema</h3>
                    <Json value={task.schema} />
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        const output = String(
                          new FormData(e.currentTarget).get("output"),
                        );
                        void action(async () => {
                          const parsed = JSON.parse(output);
                          if (
                            !parsed ||
                            Array.isArray(parsed) ||
                            typeof parsed !== "object"
                          )
                            throw new Error("Output must be a JSON object.");
                          return send(`/api/ai/tasks/${task.id}/submit`, {
                            output: parsed,
                          });
                        }, "Task submitted. Any follow-on fact check appears in the refreshed queue.");
                      }}
                    >
                      <label>
                        Structured output
                        <textarea
                          name="output"
                          required
                          placeholder="Paste JSON object"
                        />
                      </label>
                      <button type="submit" className="primary">
                        Submit task output
                      </button>
                    </form>
                  </details>
                </div>
              ))}

              {supersededTasks.length > 0 && (
                <details className="superseded-tasks">
                  <summary>Superseded ({supersededTasks.length})</summary>
                  {supersededTasks.map((task) => (
                    <div key={task.id} className="task-card task-card-superseded">
                      <div className="task-head">
                        <strong>{taskSummaryLabel(task)}</strong>
                        {task.created_at && (
                          <span className="muted">
                            {new Date(task.created_at).toLocaleTimeString()}
                          </span>
                        )}
                        <span className="tag">Superseded</span>
                      </div>
                      {task.last_error && (
                        <>
                          <p className="warning-text">
                            {friendlyTaskError(task.last_error)}
                          </p>
                          <details className="task-tech-details">
                            <summary>Technical details</summary>
                            <pre className="task-raw-error">{task.last_error}</pre>
                          </details>
                        </>
                      )}
                    </div>
                  ))}
                </details>
              )}
            </>
          );
        })()}
      </Panel>
      <Panel title="Verified answers">
        <State {...answers} empty={!answers.data?.length} />
        {answers.data?.map((answer) => (
          <details key={answer.key}>
            <summary>
              {answer.key}
              {answer.sensitive && <span className="tag">sensitive</span>}
            </summary>
            <AnswerForm initial={answer} action={action} />
            <button
              className="danger"
              onClick={() =>
                action(
                  () =>
                    request(`/api/answers/${encodeURIComponent(answer.key)}`, {
                      method: "DELETE",
                    }),
                  "Answer deleted.",
                )
              }
            >
              Delete answer
            </button>
          </details>
        ))}
        <details className="add-details">
          <summary>Add a verified answer</summary>
          <AnswerForm action={action} />
        </details>
      </Panel>
    </>
  );
}
function AnswerForm({
  initial,
  action,
}: {
  initial?: Answer;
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
            `/api/answers/${encodeURIComponent(String(d.get("key")))}`,
            {
              question_pattern: d.get("question_pattern"),
              answer: d.get("answer"),
              sensitive: d.get("sensitive") === "on",
            },
            "PUT",
          ),
        );
      }}
    >
      <label>
        Key
        <input
          name="key"
          required
          defaultValue={initial?.key}
          readOnly={!!initial}
        />
      </label>
      <label>
        Question pattern
        <input
          name="question_pattern"
          required
          defaultValue={initial?.question_pattern}
        />
      </label>
      <label className="full">
        Answer
        <textarea name="answer" required defaultValue={initial?.answer} />
      </label>
      <label className="check">
        <input
          name="sensitive"
          type="checkbox"
          defaultChecked={initial?.sensitive}
        />
        Sensitive answer
      </label>
      <button className="primary">Save verified answer</button>
    </form>
  );
}
function Tracker({ epoch, action }: Shared) {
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
function localDate(value: string) {
  const d = new Date(
    /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z",
  );
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
function Metrics({ epoch }: Shared) {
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
function Settings({
  epoch,
  action,
  onConnection,
}: Shared & { onConnection: (v: boolean) => void }) {
  const [token, setToken] = useState("");
  const [saved, setSaved] = useState(false);
  const settings = useData<SettingsData>("/api/settings", epoch);
  useEffect(() => {
    setSaved(!!getToken());
  }, [epoch]);
  return (
    <>
      <Panel
        title="Local connection"
        aside={<span className="tag">SESSION ONLY</span>}
      >
        <p className="muted">
          Paste the current token from data/.session_token. It stays in this
          tab’s sessionStorage and is sent only in the x-session-token header.
        </p>
        <form
          className="form-grid"
          onSubmit={(e) => {
            e.preventDefault();
            sessionStorage.setItem(TOKEN_KEY, token.trim());
            setToken("");
            setSaved(true);
            onConnection(true);
            void action(
              () => request("/api/profile/facts"),
              "Session connected and verified.",
            );
          }}
        >
          <label className="full">
            Backend session token
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              required
              autoComplete="off"
              spellCheck={false}
              placeholder={
                saved
                  ? "A token is saved for this tab. Paste to replace."
                  : "Paste your local session token"
              }
            />
          </label>
          <div className="button-row full">
            <button className="primary">Save & test connection</button>
            <button
              className="secondary"
              type="button"
              onClick={() => {
                sessionStorage.removeItem(TOKEN_KEY);
                setToken("");
                setSaved(false);
                onConnection(false);
                void action(async () => {}, "Session token cleared.");
              }}
            >
              Clear session
            </button>
          </div>
        </form>
        <p className="muted">
          Backend: <code>{backendUrl()}</code>
        </p>
      </Panel>
      <Panel title="Search & application preferences">
        <State {...settings} />
        {settings.data && (
          <Preferences
            key={JSON.stringify(settings.data)}
            settings={settings.data}
            action={action}
          />
        )}
      </Panel>
    </>
  );
}
function Preferences({
  settings,
  action,
}: {
  settings: SettingsData;
  action: Shared["action"];
}) {
  const [matching, setMatching] = useState(settings.matching);
  const [application, setApplication] = useState(settings.application);
  const adapters = [
    "mock",
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "linkedin",
    "indeed",
    "bayt",
    "gulftalent",
  ];
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const days = Number(new FormData(e.currentTarget).get("retention_days"));
    void action(
      () =>
        send(
          "/api/settings",
          { matching, application, retention_days: days },
          "PUT",
        ),
      "Preferences saved.",
    );
  }
  return (
    <form className="form-grid" onSubmit={submit}>
      <p className="full muted">
        Changes take effect only when you save. Application mode does not start
        browser automation from this dashboard.
      </p>
      <label>
        Nationality
        <input
          value={matching.nationality}
          onChange={(e) =>
            setMatching({ ...matching, nationality: e.target.value })
          }
        />
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={matching.paid_only}
          onChange={(e) =>
            setMatching({ ...matching, paid_only: e.target.checked })
          }
        />
        Paid opportunities only
      </label>
      <label>
        AI minimum score
        <input
          type="number"
          min="0"
          max="100"
          required
          value={matching.ai_min_score}
          onChange={(e) =>
            setMatching({ ...matching, ai_min_score: Number(e.target.value) })
          }
        />
      </label>
      <label>
        Application mode
        <select
          value={application.mode}
          onChange={(e) =>
            setApplication({
              ...application,
              mode: e.target.value as "auto" | "review",
            })
          }
        >
          <option value="review">Review</option>
          <option value="auto">Auto</option>
        </select>
      </label>
      <label>
        Auto minimum score
        <input
          type="number"
          min="0"
          max="100"
          required
          value={application.auto_min_score}
          onChange={(e) =>
            setApplication({
              ...application,
              auto_min_score: Number(e.target.value),
            })
          }
        />
      </label>
      <label>
        Daily cap
        <input
          type="number"
          min="1"
          max="100"
          required
          value={application.daily_cap}
          onChange={(e) =>
            setApplication({
              ...application,
              daily_cap: Number(e.target.value),
            })
          }
        />
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={!!application.paused}
          onChange={(e) =>
            setApplication({
              ...application,
              paused: e.target.checked,
            })
          }
        />
        Pause auto-apply
      </label>
      <label>
        Minimum minutes between submissions
        <input
          type="number"
          min="0"
          value={
            application.min_gap_seconds != null
              ? Math.round(application.min_gap_seconds / 60)
              : 0
          }
          onChange={(e) =>
            setApplication({
              ...application,
              min_gap_seconds: Number(e.target.value) * 60,
            })
          }
        />
      </label>
      <div className="full">
        <h3>Matching weights</h3>
        <div className="filters">
          {Object.entries(matching.match_weights).map(([key, value]) => (
            <label key={key}>
              {key}
              <input
                type="number"
                min="0"
                step="any"
                required
                value={value}
                onChange={(e) =>
                  setMatching({
                    ...matching,
                    match_weights: {
                      ...matching.match_weights,
                      [key]: Number(e.target.value),
                    },
                  })
                }
              />
            </label>
          ))}
        </div>
      </div>
      <div className="full">
        <h3>Auto-fill application forms on</h3>
        <p className="hint-text">
          Scanning uses the Discovery sources. This only controls which job
          boards the app may fill forms on.
        </p>
        <div className="source-list">
          {adapters
            .filter((adapter) => adapter !== "mock")
            .map((adapter) => (
              <label key={adapter} className="check">
                <input
                  type="checkbox"
                  checked={application.enabled_adapters.includes(adapter)}
                  onChange={(e) =>
                    setApplication({
                      ...application,
                      enabled_adapters: e.target.checked
                        ? [...application.enabled_adapters, adapter]
                        : application.enabled_adapters.filter(
                            (a) => a !== adapter,
                          ),
                    })
                  }
                />
                {adapter}
              </label>
            ))}
        </div>
      </div>
      <label>
        Retention days
        <input
          type="number"
          min="1"
          max="3650"
          name="retention_days"
          required
          defaultValue={settings.retention_days}
        />
      </label>
      <div>
        <p className="muted">Providers · read only</p>
        <p>{settings.providers.join(", ") || "No providers configured"}</p>
      </div>
      <button className="primary">Save preferences</button>
    </form>
  );
}
