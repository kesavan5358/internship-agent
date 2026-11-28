import { useEffect, useState, type FormEvent } from "react";
import { backendUrl, getToken, request, send, TOKEN_KEY } from "@/lib/api";
import type { SettingsData } from "@/lib/types";
import { Panel, State } from "../primitives";
import { useData } from "../use-data";
import type { Shared } from "../types";

export function Settings({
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
