import type { ReactNode } from "react";

export function Panel({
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
export function State({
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
export function Json({ value }: { value: unknown }) {
  return <pre>{JSON.stringify(value, null, 2)}</pre>;
}
export function Fields({ names }: { names: string[] }) {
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
