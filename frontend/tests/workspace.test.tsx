import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import Dashboard from "../app/workspace";
beforeEach(() => {
  window.location.hash = "";
});
it("navigates eight sections and stores the pasted token only in session storage", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(
    async (url) =>
      new Response(String(url).includes("/settings") ? "{}" : "[]", {
        status: String(url).includes("/settings") ? 404 : 200,
      }),
  );
  const user = userEvent.setup();
  render(<Dashboard />);
  expect(
    screen.getByRole("navigation").querySelectorAll("button"),
  ).toHaveLength(8);
  await user.click(screen.getByRole("button", { name: "Settings" }));
  await user.type(
    screen.getByLabelText("Backend session token"),
    "my-local-token",
  );
  await user.click(
    screen.getByRole("button", { name: "Save & test connection" }),
  );
  await waitFor(() =>
    expect(sessionStorage.getItem("internship-session-token")).toBe(
      "my-local-token",
    ),
  );
  expect(localStorage.length).toBe(0);
  expect(location.href).not.toContain("my-local-token");
  await waitFor(() => expect(fetcher).toHaveBeenCalled());
  expect(screen.getByLabelText("Backend session token")).toHaveValue("");
});
it("shows an honest unavailable state when analytics is absent", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  vi.spyOn(globalThis, "fetch").mockImplementation(
    async () => new Response("{}", { status: 404 }),
  );
  render(<Dashboard />);
  await userEvent.click(screen.getByRole("button", { name: "Analytics" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "pending backend support",
  );
});
it("preserves paid-only and provider metadata when saving settings", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const settings = {
    matching: {
      nationality: "Canadian",
      paid_only: true,
      ai_min_score: 40,
      match_weights: {
        required: 40,
        role: 20,
        location: 15,
        eligibility: 15,
        preferred: 10,
      },
    },
    application: {
      mode: "review",
      auto_min_score: 60,
      daily_cap: 10,
      enabled_adapters: ["mock"],
    },
    retention_days: 90,
    providers: ["codex_cli"],
    unpaid_changes_only_by_user: true,
  };
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(
      async (url, init) =>
        new Response(
          JSON.stringify(
            String(url).includes("/settings")
              ? settings
              : String(url).includes("/overview")
                ? {}
                : [],
          ),
        ),
    );
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Settings" }));
  expect(await screen.findByLabelText("Paid opportunities only")).toBeChecked();
  const cap = screen.getByLabelText("Daily cap");
  await user.clear(cap);
  await user.type(cap, "12");
  await user.click(screen.getByRole("button", { name: "Save preferences" }));
  await waitFor(() =>
    expect(fetcher.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(
      true,
    ),
  );
  const call = fetcher.mock.calls.find(([, init]) => init?.method === "PUT");
  const payload = JSON.parse(String(call?.[1]?.body));
  expect(payload.matching.paid_only).toBe(true);
  expect(payload.application.daily_cap).toBe(12);
  expect(payload.providers).toBeUndefined();
  expect(payload.unpaid_changes_only_by_user).toBeUndefined();
});
it("submits manual AI output as an object and reveals follow-on queued work", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (url, init) => {
      if (init?.method === "POST")
        return new Response('{"queued":true,"task_id":9}', { status: 202 });
      return new Response(
        JSON.stringify(
          String(url).includes("/ai/tasks")
            ? [
                {
                  id: 7,
                  task: "tailor_cv",
                  system: "Use verified facts",
                  prompt: "Draft a CV",
                  schema: { type: "object" },
                },
              ]
            : String(url).includes("/overview")
              ? {}
              : [],
        ),
      );
    });
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Review" }));
  await user.click(await screen.findByText("#7 · tailor_cv"));
  await user.click(screen.getByLabelText("Structured output"));
  await user.paste('{"summary":"Verified experience"}');
  await user.click(screen.getByRole("button", { name: "Submit task output" }));
  await waitFor(() =>
    expect(
      fetcher.mock.calls.some(
        ([url, init]) =>
          String(url).endsWith("/ai/tasks/7/submit") &&
          init?.body === '{"output":{"summary":"Verified experience"}}',
      ),
    ).toBe(true),
  );
  expect(
    await screen.findByText(/Any follow-on fact check/),
  ).toBeInTheDocument();
});
it("keeps an approved status out of notes-only tracker patches", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const app = {
    id: 2,
    job_id: 3,
    company: "Example",
    role: "Intern",
    location: "Muscat",
    application_url: "https://example.com/jobs/3",
    score: 75,
    status: "Approved",
    interview_status: "",
    followup_at: "2026-11-08T12:34:56.123456",
    notes: "",
    applied_at: null,
  };
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(
      async (url, init) =>
        new Response(
          JSON.stringify(
            String(url).includes("/applications")
              ? init?.method === "PATCH"
                ? app
                : [app]
              : String(url).includes("/overview")
                ? {}
                : [],
          ),
        ),
    );
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Tracker" }));
  await user.click(await screen.findByText(/Example · Intern/));
  await user.type(screen.getByLabelText("Notes"), "Reviewed today");
  await user.click(screen.getByRole("button", { name: "Save application" }));
  await waitFor(() =>
    expect(
      fetcher.mock.calls.some(([, init]) => init?.method === "PATCH"),
    ).toBe(true),
  );
  const payload = JSON.parse(
    String(
      fetcher.mock.calls.find(([, init]) => init?.method === "PATCH")?.[1]
        ?.body,
    ),
  );
  expect(payload.status).toBeUndefined();
  expect(payload.followup_at).toBeUndefined();
  expect(payload.notes).toBe("Reviewed today");
});
it("resumes the latest recoverable document and only offers ready downloads", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const job = {
    id: 3,
    company: "Example",
    title: "Intern",
    location: "Muscat",
    description: "Role",
    apply_url: "https://example.com",
    status: "Evaluated",
    filtered_reason: null,
    match: null,
  };
  const docs = [
    {
      id: 12,
      kind: "cv",
      version: 2,
      status: "checking",
      change_summary: "",
      downloads: { pdf: "/ignored" },
    },
    {
      id: 11,
      kind: "cv",
      version: 1,
      status: "draft",
      change_summary: "",
      downloads: {},
    },
    {
      id: 13,
      kind: "cover_letter",
      version: 1,
      status: "ready",
      change_summary: "",
      downloads: { docx: "/download" },
    },
  ];
  const fetcher = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async (url, init) => {
      const path = String(url);
      if (init?.method === "POST")
        return new Response('{"queued":true,"task_id":9,"document_id":12}', {
          status: 202,
        });
      return new Response(
        JSON.stringify(
          path.includes("/documents")
            ? docs
            : path.endsWith("/jobs/3")
              ? job
              : path.includes("/jobs?")
                ? [job]
                : path.includes("/overview")
                  ? {}
                  : [],
        ),
      );
    });
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Discovery" }));
  await user.click(
    await screen.findByRole("button", { name: /Intern.*Example/ }),
  );
  expect(await screen.findAllByRole("button", { name: "Resume" })).toHaveLength(
    2,
  ); // navigation and latest document
  expect(
    screen.queryByRole("button", { name: /PDF ↓/ }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /DOCX ↓/ })).toBeInTheDocument();
  await user.click(screen.getAllByRole("button", { name: "Resume" })[1]);
  await waitFor(() =>
    expect(
      fetcher.mock.calls.some(
        ([url, init]) =>
          String(url).endsWith("/documents/12/resume") &&
          init?.method === "POST",
      ),
    ).toBe(true),
  );
  expect(await screen.findByText(/Resume requested/)).toBeInTheDocument();
});

it("displays board adapters smartrecruiters, linkedin, and indeed in Settings", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const settings = {
    matching: {
      nationality: "Any",
      paid_only: false,
      ai_min_score: 40,
      match_weights: {},
    },
    application: {
      mode: "review",
      auto_min_score: 60,
      daily_cap: 10,
      enabled_adapters: ["mock"],
    },
    retention_days: 90,
    providers: ["codex_cli"],
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(
    async (url) =>
      new Response(
        JSON.stringify(
          String(url).includes("/settings")
            ? settings
            : String(url).includes("/overview")
              ? {}
              : [],
        ),
      ),
  );
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Settings" }));
  expect(await screen.findByText("smartrecruiters")).toBeInTheDocument();
  expect(await screen.findByText("linkedin")).toBeInTheDocument();
  expect(await screen.findByText("indeed")).toBeInTheDocument();
});

it("shows blocker reasons and human hints in Needs you panel", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const needsYouItems = [
    {
      application_id: 101,
      status: "Ready for Review",
      job: {
        id: 1,
        title: "Frontend Intern",
        company: "Alpha Corp",
        location: "Dubai",
        apply_url: "https://www.linkedin.com/jobs/view/101",
      },
      reason: "login",
      preview: {
        id: 1,
        adapter: "linkedin",
        apply_url: "https://www.linkedin.com/jobs/view/101",
        fields: [],
        files: [],
        payload_sha256: "abc",
        blocker: "login",
        has_screenshot: false,
      },
    },
    {
      application_id: 102,
      status: "Ready for Review",
      job: {
        id: 2,
        title: "Backend Intern",
        company: "Beta Corp",
        location: "Abu Dhabi",
        apply_url: "https://indeed.com/viewjob?jk=102",
      },
      reason: "board_cap",
      preview: {
        id: 2,
        adapter: "indeed",
        apply_url: "https://indeed.com/viewjob?jk=102",
        fields: [],
        files: [],
        payload_sha256: "def",
        blocker: "board_cap",
        has_screenshot: false,
      },
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(
    async (url) => {
      const path = String(url);
      if (path.includes("/review/needs-you")) {
        return new Response(JSON.stringify(needsYouItems));
      }
      return new Response(
        JSON.stringify(
          path.includes("/overview")
            ? {}
            : [],
        ),
      );
    },
  );

  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Frontend Intern")).toBeInTheDocument();
  expect(await screen.findByText("Run scripts/browser_login.py <board> and log in by hand")).toBeInTheDocument();
  expect(await screen.findByText("Backend Intern")).toBeInTheDocument();
  expect(await screen.findByText("Daily board limit reached; further submissions deferred until tomorrow")).toBeInTheDocument();
});

it("status filter uses placeholder All statuses", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/overview")) return new Response("{}");
    return new Response("[]");
  });
  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Discovery" }));
  expect(await screen.findByPlaceholderText("All statuses")).toBeInTheDocument();
  expect(screen.queryByPlaceholderText("All statuss")).not.toBeInTheDocument();
});

it("Documents renders needs_review reasons, diff lines with +/- classes, and disables Generate while draft", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const jobs = [
    {
      id: 5,
      company: "Cobblestone Energy",
      title: "Junior Market Analyst",
      location: "Dubai",
      description: "Analyst role",
      apply_url: "https://example.com/5",
      status: "Eligible",
      filtered_reason: null,
      match: {
        score: 85,
        reasoning: "Good fit",
        matched: ["Python"],
        missing: [],
        breakdown: {},
        eligibility: "Eligible",
      },
    },
  ];

  const docs = [
    {
      id: 51,
      job_id: 5,
      kind: "cv",
      version: 1,
      status: "draft",
      change_summary: "--- confirmed_master_profile\n+++ cv_v1\n@@ -1,2 +1,2 @@\n+Added Cyber Security\n-Removed Generic IT",
      payload: {},
      factcheck: {},
      downloads: {},
    },
    {
      id: 52,
      job_id: 5,
      kind: "cover_letter",
      version: 1,
      status: "needs_review",
      change_summary: "",
      payload: {},
      factcheck: {
        issues: [
          { claim_id: "claim_1", reason: "Graduation date 2027 contradicts unconfirmed CV" },
        ],
      },
      downloads: {},
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/jobs/5/documents")) return new Response(JSON.stringify(docs));
    if (s.includes("/api/jobs/5")) return new Response(JSON.stringify(jobs[0]));
    if (s.includes("/api/jobs")) return new Response(JSON.stringify(jobs));
    if (s.includes("/api/overview")) return new Response("{}");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Matches" }));

  // Open job details
  await user.click(await screen.findByText("Junior Market Analyst"));

  // Check Generate CV is disabled because latest cv is draft
  const genCvBtn = await screen.findByRole("button", { name: "Generate CV" });
  expect(genCvBtn).toBeDisabled();
  expect(genCvBtn).toHaveAttribute("title", expect.stringContaining("Waiting for AI"));

  // Check needs_review status tag and reasons
  expect(await screen.findByText("Needs changes")).toBeInTheDocument();
  expect(await screen.findByText("Graduation date 2027 contradicts unconfirmed CV")).toBeInTheDocument();
  expect(await screen.findByText("Generate a new version after checking your profile facts.")).toBeInTheDocument();

  // Check diff view
  const diffSummary = await screen.findByText("Changes from your profile");
  await user.click(diffSummary);

  const addLine = screen.getByText("+Added Cyber Security");
  expect(addLine).toHaveClass("diff-add");
  const removeLine = screen.getByText("-Removed Generic IT");
  expect(removeLine).toHaveClass("diff-remove");
});

it("UI-13..UI-18: formats acronyms, highlights missing doc CTA, cleans Tracker summary, and styles Review verified answers", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  vi.spyOn(global, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/overview") || s.includes("/api/analytics")) {
      return new Response(JSON.stringify({ total_jobs: 12, pending_ai_tasks: 3 }));
    }
    if (s.includes("/api/applications")) {
      return new Response(
        JSON.stringify([
          {
            id: 1,
            company: "Coinbase",
            role: "",
            location: "Dubai",
            score: 88.6,
            status: "saved",
            applied_at: null,
            application_url: "",
            notes: "",
            follow_up_at: null,
          },
        ]),
      );
    }
    if (s.includes("/api/answers")) {
      return new Response(
        JSON.stringify([
          {
            key: "work_auth",
            question_pattern: "visa",
            answer: "UAE resident",
            sensitive: true,
          },
        ]),
      );
    }
    if (s.includes("/api/jobs/5/documents")) {
      return new Response(
        JSON.stringify([
          { id: 10, job_id: 5, kind: "cv", version: 1, status: "ready", content: "cv", downloads: {} },
        ]),
      );
    }
    if (s.includes("/api/jobs/5")) {
      return new Response(
        JSON.stringify({
          id: 5,
          title: "AI Engineer Intern",
          company: "Acme",
          location: "Dubai",
          status: "matched",
          score: 90,
        }),
      );
    }
    if (s.includes("/api/jobs")) {
      return new Response(
        JSON.stringify([
          {
            id: 5,
            title: "AI Engineer Intern",
            company: "Acme",
            location: "Dubai",
            status: "matched",
            score: 90,
          },
        ]),
      );
    }
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);

  // UI-13: Analytics metric label preserves AI acronym
  await user.click(screen.getByRole("button", { name: "Analytics" }));
  expect(await screen.findByText("Pending AI tasks")).toBeInTheDocument();

  // UI-15: Tracker sparse row omits trailing separator and shows location + rounded score
  await user.click(screen.getByRole("button", { name: "Tracker" }));
  const trackerSummary = await screen.findByText(/Coinbase/);
  expect(trackerSummary.textContent).not.toContain("Coinbase ·  ");
  expect(trackerSummary).toHaveTextContent("Dubai · 89");

  // UI-16: Review sensitive badge is a .tag and Add a verified answer uses .add-details
  await user.click(screen.getByRole("button", { name: "Review" }));
  const sensitiveTag = await screen.findByText("sensitive");
  expect(sensitiveTag).toHaveClass("tag");
  const addSummary = screen.getByText("Add a verified answer");
  expect(addSummary.closest("details")).toHaveClass("add-details");

  // UI-18 & UI-13: JobDetail document CTA hierarchy and CV/Cover letter labels
  await user.click(screen.getByRole("button", { name: "Matches" }));
  await user.click(await screen.findByText("AI Engineer Intern"));
  const cvBtn = await screen.findByRole("button", { name: "Generate CV" });
  const clBtn = await screen.findByRole("button", { name: "Generate Cover letter" });
  expect(cvBtn).toHaveClass("secondary");
  expect(clBtn).toHaveClass("primary");
  expect(await screen.findByText("CV · v1")).toBeInTheDocument();
});

it("B12 P2: renders compact Overview, grouped Discovery sources, eligibility/chips/score bands, grouped Resume facts, and local Analytics time", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const overviewPayload = {
    jobs_discovered: 120,
    qualified_opportunities: 15,
    applications_prepared: 8,
    applications_submitted: 5,
    interviews: 2,
    responses: 3,
    response_rate: 60,
    classification_as_of: "2026-11-28T10:20:17.226503",
    by_status: {
      Discovered: 3770,
      Evaluated: 3,
    },
  };
  const sources = [
    { name: "greenhouse_dubai", provider: "greenhouse", enabled: true },
    { name: "disabled_board", provider: "lever", enabled: false },
  ];
  const jobs = [
    {
      id: 1,
      company: "Alpha",
      title: "Security Intern",
      location: "Dubai",
      description: "Desc",
      apply_url: "https://example.com/1",
      status: "Evaluated",
      filtered_reason: null,
      match: {
        score: 82,
        reasoning: "",
        matched: [],
        missing: [],
        breakdown: { review_reasons: ["Reason A", "Reason B", "Reason C"] },
        eligibility: "eligible",
      },
    },
    {
      id: 2,
      company: "Beta",
      title: "Cloud Intern",
      location: "Dubai",
      description: "Desc",
      apply_url: "https://example.com/2",
      status: "Evaluated",
      filtered_reason: null,
      match: { score: 58, reasoning: "", matched: [], missing: [], breakdown: {}, eligibility: "review" },
    },
    {
      id: 3,
      company: "Gamma",
      title: "Sales Intern",
      location: "Dubai",
      description: "Desc",
      apply_url: "https://example.com/3",
      status: "Excluded",
      filtered_reason: "Wrong domain",
      match: { score: 30, reasoning: "", matched: [], missing: [], breakdown: {}, eligibility: "excluded" },
    },
    {
      id: 4,
      company: "Delta",
      title: "Ops Intern",
      location: "Dubai",
      description: "Desc",
      apply_url: "https://example.com/4",
      status: "Discovered",
      filtered_reason: null,
      match: null,
    },
  ];
  const facts = [
    { id: 1, kind: "contact", text: "user@example.com", confirmed: true, data: {} },
    { id: 2, kind: "skills", text: "Python, TypeScript", confirmed: true, data: {} },
    { id: 3, kind: "experience", text: "A".repeat(120), confirmed: false, data: {} },
    { id: 4, kind: "custom_note", text: "Short note", confirmed: false, data: {} },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/overview") || s.includes("/api/analytics")) {
      return new Response(JSON.stringify(overviewPayload));
    }
    if (s.includes("/api/discovery/sources")) return new Response(JSON.stringify(sources));
    if (s.includes("/api/jobs")) return new Response(JSON.stringify(jobs));
    if (s.includes("/api/profile/facts")) return new Response(JSON.stringify(facts));
    if (s.includes("/api/review")) return new Response(JSON.stringify([{ application_id: 1 }]));
    if (s.includes("/api/ai/tasks")) return new Response(JSON.stringify([{ id: 1 }, { id: 2 }]));
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);

  // Overview: 4 main tiles + secondary line + workflow buttons, no marketing hero art
  expect(await screen.findByText("Jobs discovered")).toBeInTheDocument();
  expect(screen.getByText("Qualified")).toBeInTheDocument();
  expect(screen.getByText("Applications prepared")).toBeInTheDocument();
  expect(screen.getByText("Submitted")).toBeInTheDocument();
  expect(
    screen.getByText(
      (_, el) =>
        el?.tagName === "P" &&
        /Interviews:\s*2\s*·\s*Responses:\s*3\s*·\s*Response rate:\s*60%/.test(
          el.textContent ?? "",
        ),
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/A thoughtful search/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Open Review/i })).toBeInTheDocument();

  // Discovery: disabled sources inside closed <details> "Disabled sources (1)"
  await user.click(screen.getByRole("button", { name: "Discovery" }));
  const disabledSummary = await screen.findByText("Disabled sources (1)");
  const disabledDetails = disabledSummary.closest("details");
  expect(disabledDetails).not.toBeNull();
  expect(disabledDetails).not.toHaveAttribute("open");
  expect(disabledDetails).toHaveTextContent("disabled_board");

  // Eligibility labels, chips (2 + "+1 more" with full list in title), score bands
  expect(await screen.findByText("Eligible")).toBeInTheDocument();
  expect(screen.getByText("Check details")).toBeInTheDocument();
  expect(screen.getByText("Not eligible")).toBeInTheDocument();
  expect(screen.getByText("Unscored")).toBeInTheDocument();

  expect(screen.getByText("Reason A")).toBeInTheDocument();
  expect(screen.getByText("Reason B")).toBeInTheDocument();
  expect(screen.queryByText("Reason C")).not.toBeInTheDocument();
  const moreChip = screen.getByText("+1 more");
  expect(moreChip).toHaveAttribute("title", "Reason A; Reason B; Reason C");

  expect(screen.getByText("Strong")).toBeInTheDocument();
  expect(screen.getByText("Fair")).toBeInTheDocument();
  expect(screen.getByText("Weak")).toBeInTheDocument();

  // Resume: grouped by kind with counts; contact and skills open; short uses input, long uses textarea
  await user.click(screen.getByRole("button", { name: "Resume" }));
  const contactSummary = await screen.findByText("Contact (1)");
  const skillsSummary = screen.getByText("Skills (1)");
  const expSummary = screen.getByText("Experience (1)");
  const otherSummary = screen.getByText("Other (1)");
  expect(contactSummary.closest("details")).toHaveAttribute("open");
  expect(skillsSummary.closest("details")).toHaveAttribute("open");
  expect(expSummary.closest("details")).not.toHaveAttribute("open");
  expect(otherSummary.closest("details")).not.toHaveAttribute("open");
  expect(screen.getByDisplayValue("user@example.com").tagName).toBe("INPUT");
  expect(screen.getByDisplayValue("A".repeat(120)).tagName).toBe("TEXTAREA");

  // Analytics: local readable time (not raw ISO) + bar count and percent
  await user.click(screen.getByRole("button", { name: "Analytics" }));
  const calcText = await screen.findByText(/Counts calculated at/);
  expect(calcText.textContent).not.toContain("2026-11-28T10:20:17.226503");
  expect(screen.getByText(/3770 \(99\.9%\)/)).toBeInTheDocument();
  expect(screen.getByText(/3 \(0%\)|3 \(0\.1%\)/)).toBeInTheDocument();
});

it("B13 Q-5: cancelling the fact delete confirmation sends no DELETE", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  const facts = [
    { id: 1, kind: "skills", text: "Python, TypeScript", confirmed: true, data: {} },
  ];
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const path = String(url);
    if (path.includes("/api/profile/facts")) return new Response(JSON.stringify(facts));
    if (path.includes("/api/overview")) return new Response("{}");
    return new Response("[]");
  });
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Resume" }));
  await user.click(await screen.findByRole("button", { name: "Delete" }));
  expect(confirm).toHaveBeenCalledWith(
    expect.stringContaining("Delete this fact?"),
  );
  expect(
    fetcher.mock.calls.some(([, init]) => init?.method === "DELETE"),
  ).toBe(false);
});

it("B13 Q-6: nav click writes the hash and hashchange selects the section", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    new Response(String(url).includes("/api/overview") ? "{}" : "[]"),
  );
  render(<Dashboard />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Tracker" }));
  expect(window.location.hash).toBe("#tracker");
  act(() => {
    window.location.hash = "#analytics";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Analytics" })).toHaveClass(
      "active",
    ),
  );
});

it("B14 F1 (a): unknown hash on load resolves to Overview and rewrites hash", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    new Response(String(url).includes("/api/overview") ? "{}" : "[]"),
  );
  window.location.hash = "#nonexistent";
  render(<Dashboard />);
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Overview" })).toHaveClass(
      "active",
    ),
  );
  await waitFor(() => expect(window.location.hash).toBe("#overview"));
});

it("B14 F1 (b): hashchange to unknown hash resolves to Overview", async () => {
  sessionStorage.setItem("internship-session-token", "test");
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    new Response(String(url).includes("/api/overview") ? "{}" : "[]"),
  );
  render(<Dashboard />);
  await waitFor(() =>
    expect(window.location.hash).toBe("#overview"),
  );
  act(() => {
    window.location.hash = "#nonexistent";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Overview" })).toHaveClass(
      "active",
    ),
  );
  await waitFor(() => expect(window.location.hash).toBe("#overview"));
});
