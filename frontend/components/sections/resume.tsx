import { useEffect, useState } from "react";
import { request, send } from "@/lib/api";
import type { Fact } from "@/lib/types";
import { Panel, State } from "../primitives";
import { useData } from "../use-data";
import type { Shared } from "../types";
import { formatLabel } from "../format";

const FACT_KINDS = [
  "contact",
  "education",
  "experience",
  "projects",
  "skills",
  "certifications",
  "other",
] as const;

export function Resume({ epoch, action }: Shared) {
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
