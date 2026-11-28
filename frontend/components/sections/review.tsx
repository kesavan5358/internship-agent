import { useEffect, useRef, useState } from "react";
import { ApiError, downloadDocument, request, safeLink, send } from "@/lib/api";
import type {
  Answer,
  AppliedItem,
  ApplyStatus,
  Application,
  Doc,
  NeedsYouItem,
  ReviewItem,
  ReviewPreviewField,
  Task,
} from "@/lib/types";
import { Panel, State, Json } from "../primitives";
import { useData } from "../use-data";
import type { Section, Shared } from "../types";
import { formatBlockerHint, formatReason } from "../format";
import { CvKeywordChips } from "./jobs";
import { ReceiptModal } from "../modal";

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

export function Review({ epoch, busy, action, navigate }: Shared & { navigate?: (section: Section) => void }) {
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
