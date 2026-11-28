import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import Dashboard from "../app/workspace";

beforeEach(() => {
  sessionStorage.setItem("internship-session-token", "test-token");
  Object.defineProperty(URL, "createObjectURL", {
    value: vi.fn(() => "blob:mock-url"),
    configurable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: vi.fn(),
    configurable: true,
  });
});

it("draft row highlighted with badge and class", async () => {
  const reviewItems = [
    {
      application_id: 1,
      status: "Ready for Review",
      job: {
        id: 1,
        title: "Frontend Intern",
        company: "Acme Corp",
        apply_url: "https://example.com/apply/1",
      },
      score: 90,
      cv_doc_id: 10,
      cover_doc_id: 11,
      preview: {
        id: 101,
        adapter: "greenhouse",
        apply_url: "https://example.com/apply/1",
        payload_sha256: "hash-draft",
        blocker: null,
        has_screenshot: false,
        fields: [
          {
            key: "full_name",
            label: "Full Name",
            required: true,
            value: "Alice",
            source: "fact",
          },
          {
            key: "cover_letter",
            label: "Why work here?",
            required: true,
            value: "I love coding",
            source: "ai_draft",
          },
        ],
        files: [],
      },
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review/applied")) return new Response("[]");
    if (s.includes("/api/review")) return new Response(JSON.stringify(reviewItems));
    if (s.includes("/api/applications")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Frontend Intern")).toBeInTheDocument();
  expect(await screen.findByText("AI draft: check this")).toBeInTheDocument();

  const draftRow = screen.getByText("AI draft: check this").closest(".review-field-row");
  expect(draftRow).toHaveClass("draft");
});

it("Tick all then Apply sends approve with the right hashes and then apply/run", async () => {
  const reviewItems = [
    {
      application_id: 10,
      status: "Ready for Review",
      job: {
        id: 10,
        title: "React Developer",
        company: "Alpha Tech",
        apply_url: "https://example.com/apply/10",
      },
      score: 85,
      preview: {
        id: 201,
        adapter: "lever",
        apply_url: "https://example.com/apply/10",
        payload_sha256: "sha-alpha-10",
        blocker: null,
        has_screenshot: false,
        fields: [],
        files: [],
      },
    },
    {
      application_id: 20,
      status: "Ready for Review",
      job: {
        id: 20,
        title: "Backend Intern",
        company: "Beta Systems",
        apply_url: "https://example.com/apply/20",
      },
      score: 80,
      preview: {
        id: 202,
        adapter: "greenhouse",
        apply_url: "https://example.com/apply/20",
        payload_sha256: "sha-beta-20",
        blocker: null,
        has_screenshot: false,
        fields: [],
        files: [],
      },
    },
  ];

  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const s = String(url);
    if (init?.method === "POST" && s.endsWith("/api/review/approve")) {
      return new Response(
        JSON.stringify({
          results: [
            { application_id: 10, ok: true, error: null },
            { application_id: 20, ok: true, error: null },
          ],
        }),
      );
    }
    if (init?.method === "POST" && s.endsWith("/api/apply/run")) {
      return new Response(JSON.stringify({ started: true }));
    }
    if (s.includes("/api/apply/status")) {
      return new Response(JSON.stringify({ running: false, last_results: [] }));
    }
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review/applied")) return new Response("[]");
    if (s.includes("/api/review")) return new Response(JSON.stringify(reviewItems));
    if (s.includes("/api/applications")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("React Developer")).toBeInTheDocument();
  expect(await screen.findByText("Backend Intern")).toBeInTheDocument();

  const tickAllBtn = screen.getByRole("button", { name: "Tick all" });
  await user.click(tickAllBtn);

  const applyBtn = await screen.findByRole("button", { name: "Apply to 2 ticked" });
  expect(applyBtn).toBeEnabled();
  await user.click(applyBtn);

  await waitFor(() => {
    const approveCall = fetcher.mock.calls.find(
      ([url, init]) => String(url).endsWith("/api/review/approve") && init?.method === "POST",
    );
    expect(approveCall).toBeDefined();
    const body = JSON.parse(String(approveCall?.[1]?.body));
    expect(body).toEqual({
      items: [
        { application_id: 10, payload_sha256: "sha-alpha-10" },
        { application_id: 20, payload_sha256: "sha-beta-20" },
      ],
    });

    const runCall = fetcher.mock.calls.find(
      ([url, init]) => String(url).endsWith("/api/apply/run") && init?.method === "POST",
    );
    expect(runCall).toBeDefined();
  });
});

it("blocked card tick disabled", async () => {
  const reviewItems = [
    {
      application_id: 30,
      status: "Ready for Review",
      job: {
        id: 30,
        title: "Security Intern",
        company: "SecureCorp",
        apply_url: "https://example.com/apply/30",
      },
      score: 75,
      preview: {
        id: 301,
        adapter: "ashby",
        apply_url: "https://example.com/apply/30",
        payload_sha256: "sha-blocked",
        blocker: "captcha",
        has_screenshot: false,
        fields: [],
        files: [],
      },
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review/applied")) return new Response("[]");
    if (s.includes("/api/review")) return new Response(JSON.stringify(reviewItems));
    if (s.includes("/api/applications")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Security Intern")).toBeInTheDocument();
  expect(await screen.findByRole("alert")).toHaveTextContent("CAPTCHA challenge required");

  const checkbox = screen.getByRole("checkbox", { name: "Select Security Intern" });
  expect(checkbox).toBeDisabled();
});

it("needs-you 'I applied myself' sends the PATCH", async () => {
  const needsYouItems = [
    {
      application_id: 42,
      status: "Ready for Review",
      job: {
        id: 42,
        title: "Platform Intern",
        company: "CloudInc",
        apply_url: "https://example.com/cloud-jobs/42",
      },
      reason: "login",
      preview: null,
    },
  ];

  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const s = String(url);
    if (init?.method === "PATCH" && s.endsWith("/api/applications/42")) {
      return new Response(JSON.stringify({ id: 42, status: "Submitted" }));
    }
    if (s.includes("/api/review/needs-you")) return new Response(JSON.stringify(needsYouItems));
    if (s.includes("/api/review/applied")) return new Response("[]");
    if (s.includes("/api/review")) return new Response("[]");
    if (s.includes("/api/applications")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Platform Intern")).toBeInTheDocument();
  expect(await screen.findByText("Login required")).toBeInTheDocument();

  const applyMyselfBtn = screen.getByRole("button", { name: "I applied myself" });
  await user.click(applyMyselfBtn);

  await waitFor(() => {
    const patchCall = fetcher.mock.calls.find(
      ([url, init]) => String(url).endsWith("/api/applications/42") && init?.method === "PATCH",
    );
    expect(patchCall).toBeDefined();
    expect(JSON.parse(String(patchCall?.[1]?.body))).toEqual({ status: "Submitted" });
  });
});

it("applied card shows View receipt only when has_receipt", async () => {
  const appliedItems = [
    {
      application_id: 50,
      status: "Submitted",
      applied_at: "2026-11-25T10:00:00Z",
      job: {
        id: 50,
        title: "Data Intern",
        company: "DataCo",
        apply_url: "https://example.com/data/50",
      },
      has_receipt: true,
    },
    {
      application_id: 51,
      status: "Interview",
      applied_at: "2026-11-24T12:00:00Z",
      job: {
        id: 51,
        title: "AI Intern",
        company: "NeuralCo",
        apply_url: "https://example.com/ai/51",
      },
      has_receipt: false,
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/review/applied")) return new Response(JSON.stringify(appliedItems));
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review")) return new Response("[]");
    if (s.includes("/api/applications")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Data Intern")).toBeInTheDocument();
  expect(await screen.findByText("AI Intern")).toBeInTheDocument();

  const receiptBtns = screen.getAllByRole("button", { name: "View receipt" });
  expect(receiptBtns).toHaveLength(1);
});

it("pause checkbox saves paused true", async () => {
  const settings = {
    matching: {
      nationality: "UAE",
      paid_only: true,
      ai_min_score: 50,
      match_weights: { required: 40 },
    },
    application: {
      mode: "review",
      auto_min_score: 60,
      daily_cap: 10,
      enabled_adapters: ["greenhouse"],
      paused: false,
      min_gap_seconds: 120,
    },
    retention_days: 30,
    providers: ["codex_cli"],
    unpaid_changes_only_by_user: true,
  };

  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const s = String(url);
    if (init?.method === "PUT" && s.includes("/api/settings")) {
      return new Response(JSON.stringify({ ok: true }));
    }
    if (s.includes("/api/settings")) return new Response(JSON.stringify(settings));
    if (s.includes("/api/overview")) return new Response("{}");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Settings" }));

  const pauseCheckbox = await screen.findByLabelText("Pause auto-apply");
  expect(pauseCheckbox).not.toBeChecked();

  await user.click(pauseCheckbox);
  expect(pauseCheckbox).toBeChecked();

  await user.click(screen.getByRole("button", { name: "Save preferences" }));

  await waitFor(() => {
    const putCall = fetcher.mock.calls.find(
      ([url, init]) => String(url).includes("/api/settings") && init?.method === "PUT",
    );
    expect(putCall).toBeDefined();
    const payload = JSON.parse(String(putCall?.[1]?.body));
    expect(payload.application.paused).toBe(true);
  });
});

it("renders queue summary labels for cover_letter and factcheck_judge with Superseded tag", async () => {
  const pendingTasks = [
    {
      id: 21,
      task: "cover_letter",
      system: "Write cover letter",
      prompt: "Draft letter",
      schema: {},
      created_at: "2026-11-28T10:00:00Z",
      document: { id: 10, kind: "cover_letter", version: 2, status: "draft", latest: true },
      job: { id: 1, company: "Cobblestone Energy", title: "Junior Market Analyst" },
      last_error: "usage limit reached",
    },
    {
      id: 22,
      task: "factcheck_judge",
      system: "Judge facts",
      prompt: "Verify claims",
      schema: {},
      created_at: "2026-11-28T09:00:00Z",
      document: { id: 9, kind: "cover_letter", version: 2, status: "checking", latest: false },
      job: { id: 1, company: "Cobblestone Energy", title: "Junior Market Analyst" },
      last_error: "provider unavailable",
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/ai/tasks")) return new Response(JSON.stringify(pendingTasks));
    if (s.includes("/api/overview")) return new Response("{}");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Cover letter v2 · Cobblestone Energy — Junior Market Analyst")).toBeInTheDocument();
  expect(await screen.findByText("Fact check for cover letter v2 · Cobblestone Energy — Junior Market Analyst")).toBeInTheDocument();
  expect(await screen.findByText("Superseded")).toBeInTheDocument();
  expect(
    await screen.findByText(
      "The AI provider hit its usage limit. Try again after it resets.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByText("usage limit reached")).toBeInTheDocument();
});

it("retry button disabled and shows Retrying… while in flight and displays 503 error inline on failure", async () => {
  const pendingTasks = [
    {
      id: 31,
      task: "cover_letter",
      system: "Sys",
      prompt: "Prompt",
      schema: {},
      created_at: "2026-11-28T10:00:00Z",
      document: { id: 10, kind: "cover_letter", version: 2, status: "draft", latest: true },
      job: { id: 1, company: "Cobblestone Energy", title: "Junior Market Analyst" },
      last_error: "initial failure",
    },
  ];

  let resolveRetry: ((val: Response) => void) | null = null;
  const retryPromise = new Promise<Response>((resolve) => {
    resolveRetry = resolve;
  });

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const s = String(url);
    if (init?.method === "POST" && s.includes("/api/ai/tasks/31/retry")) {
      return retryPromise;
    }
    if (s.includes("/api/ai/tasks")) return new Response(JSON.stringify(pendingTasks));
    if (s.includes("/api/overview")) return new Response("{}");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  const summary = await screen.findByText("Cover letter v2 · Cobblestone Energy — Junior Market Analyst");
  await user.click(summary);

  const retryBtn = screen.getByRole("button", { name: "Retry with AI" });
  await user.click(retryBtn);

  expect(retryBtn).toBeDisabled();
  expect(retryBtn).toHaveTextContent("Retrying…");

  resolveRetry!(
    new Response(JSON.stringify({ detail: "Quota exhausted. Try again in 15 minutes." }), { status: 503 }),
  );

  await waitFor(() => {
    expect(screen.getAllByText(/Quota exhausted\. Try again in 15 minutes\./)).toHaveLength(2);
  });
  expect(document.querySelector("[aria-live=\"polite\"]")).toHaveTextContent("Retry failed: 503: Quota exhausted. Try again in 15 minutes.");
  expect(retryBtn).not.toBeDisabled();
  expect(retryBtn).toHaveTextContent("Retry with AI");
});

it("Review empty state shows ready copy and CV Prepared hint with navigation button", async () => {
  const applications = [
    {
      id: 1,
      job_id: 1,
      status: "CV Prepared",
      company: "Cobblestone Energy",
      role: "Junior Market Analyst",
      location: "Dubai",
      application_url: "https://example.com",
      score: 80,
      applied_at: null,
      interview_status: "",
      followup_at: null,
      notes: "",
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/review")) return new Response("[]");
    if (s.includes("/api/applications")) return new Response(JSON.stringify(applications));
    if (s.includes("/api/overview")) return new Response("{}");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(
    await screen.findByText("No applications are ready yet. A job appears here once its CV and cover letter are both ready."),
  ).toBeInTheDocument();
  expect(
    await screen.findByText("1 job(s) have a CV but no finished cover letter — open them from Matches."),
  ).toBeInTheDocument();

  const openMatchesBtn = screen.getByRole("button", { name: "Open Matches" });
  await user.click(openMatchesBtn);
  expect(screen.getByRole("button", { name: "Matches" })).toHaveClass("active");
});

it("receipt modal traps focus and restores on close", async () => {
  const appliedItems = [
    {
      application_id: 50,
      status: "Submitted",
      applied_at: "2026-11-25T10:00:00Z",
      job: {
        id: 50,
        title: "Data Intern",
        company: "DataCo",
        apply_url: "https://example.com/data/50",
      },
      has_receipt: true,
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/receipt"))
      return new Response(new Blob(["x"], { type: "image/png" }));
    if (s.includes("/api/review/applied"))
      return new Response(JSON.stringify(appliedItems));
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review")) return new Response("[]");
    if (s.includes("/api/applications")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  expect(await screen.findByText("Data Intern")).toBeInTheDocument();

  const viewBtn = screen.getByRole("button", { name: "View receipt" });
  await user.click(viewBtn);

  const closeBtn = await screen.findByRole("button", { name: "Close" });
  expect(closeBtn).toHaveFocus();

  await user.tab();
  expect(closeBtn).toHaveFocus();

  await user.tab({ shift: true });
  expect(closeBtn).toHaveFocus();

  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(viewBtn).toHaveFocus();
});
