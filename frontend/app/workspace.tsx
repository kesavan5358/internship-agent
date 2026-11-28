"use client";
import { useCallback, useEffect, useState } from "react";
import { getToken } from "@/lib/api";
import { Shell } from "@/components/shell";
import { sections, type Section } from "@/components/types";
import { Overview } from "@/components/sections/overview";
import { Jobs } from "@/components/sections/jobs";
import { Resume } from "@/components/sections/resume";
import { Review } from "@/components/sections/review";
import { Tracker } from "@/components/sections/tracker";
import { Metrics } from "@/components/sections/analytics";
import { Settings } from "@/components/sections/settings";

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
    <Shell
      section={section}
      navigate={navigate}
      connected={connected}
      busy={busy}
      notice={notice}
      onDismissNotice={() => setNotice("")}
      refresh={refresh}
    >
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
    </Shell>
  );
}
