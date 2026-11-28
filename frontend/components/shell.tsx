import type { ReactNode } from "react";
import { icons, sections, type Section } from "./types";

export function Shell({
  section,
  navigate,
  connected,
  busy,
  notice,
  onDismissNotice,
  refresh,
  children,
}: {
  section: Section;
  navigate: (section: Section) => void;
  connected: boolean;
  busy: boolean;
  notice: string;
  onDismissNotice: () => void;
  refresh: () => void;
  children: ReactNode;
}) {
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
                onDismissNotice();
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
                onClick={() => onDismissNotice()}
              >
                ×
              </button>
            </div>
          )}</div>
          <fieldset disabled={busy} className="workspace-body">
            {children}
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
