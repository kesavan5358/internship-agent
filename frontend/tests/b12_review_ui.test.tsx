import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import Dashboard from "../app/workspace";

beforeEach(() => {
  sessionStorage.setItem("internship-session-token", "test-token");
  Object.defineProperty(URL, "createObjectURL", {
    value: vi.fn(() => "blob:mock-screenshot-url"),
    configurable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: vi.fn(),
    configurable: true,
  });
});

it("V1-V5 & A1-A2: Review renders stacked fields, textarea for long values, human source labels, ordered groups, blocker link, screenshot details, Draft with AI, and sensitive note", async () => {
  const longText =
    "I am currently pursuing a Bachelor of Computer Science with a focus on distributed systems and security engineering.";
  const reviewItems = [
    {
      application_id: 42,
      status: "Ready for Review",
      job: {
        id: 1,
        title: "Security Engineering Intern",
        company: "Acme Corp",
        apply_url: "https://example.com/apply/42",
      },
      score: 91,
      cv_doc_id: 710,
      cover_doc_id: 711,
      preview: {
        id: 101,
        adapter: "greenhouse",
        apply_url: "https://example.com/apply/42",
        payload_sha256: "hash-42",
        blocker: "missing_answer",
        has_screenshot: true,
        fields: [
          {
            key: "full_name",
            label: "Full Name",
            kind: "text",
            required: true,
            value: "Alice Example",
            source: "fact",
          },
          {
            key: "resume_upload",
            label: "Attach Resume",
            kind: "file",
            required: true,
            value: "",
            source: "document",
          },
          {
            key: "cover_upload",
            label: "Attach Cover Letter",
            kind: "file",
            required: false,
            value: "",
            source: "document",
          },
          {
            key: "work_auth",
            label: "Do you require visa sponsorship?",
            kind: "select",
            required: true,
            value: "",
            source: "empty",
            sensitive: true,
          },
          {
            key: "why_us",
            label: "Why do you want to work here?",
            kind: "textarea",
            required: true,
            value: "",
            source: "",
            sensitive: false,
          },
          {
            key: "bio_summary",
            label: "Short bio",
            kind: "text",
            required: false,
            value: longText,
            source: "ai_draft",
          },
          {
            key: "github_url",
            label: "GitHub URL",
            kind: "text",
            required: false,
            value: "https://github.com/alice",
            source: "verified",
          },
        ],
        files: [],
      },
    },
  ];

  let resolveDraft: ((res: Response) => void) | null = null;
  const draftPromise = new Promise<Response>((resolve) => {
    resolveDraft = resolve;
  });
  let draftCalls = 0;

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const s = String(url);
    if (
      init?.method === "POST" &&
      s.includes("/api/review/42/fields/why_us/draft")
    ) {
      draftCalls += 1;
      if (draftCalls === 1) return draftPromise;
      return new Response(
        JSON.stringify({ detail: "Your confirmed facts do not answer this question" }),
        { status: 422 },
      );
    }
    if (s.includes("/api/review/42/screenshot")) {
      return new Response(new Blob(["png"], { type: "image/png" }), {
        status: 200,
      });
    }
    if (s.includes("/api/documents/710")) {
      return new Response(
        JSON.stringify({
          id: 710,
          kind: "cv",
          version: 1,
          status: "ready",
          change_summary: "",
          payload: {
            matched_keywords: ["Python", "SIEM"],
            missing_keywords: ["Kubernetes"],
          },
          factcheck: {},
          downloads: {},
        }),
      );
    }
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review/applied")) return new Response("[]");
    if (s.includes("/api/review")) return new Response(JSON.stringify(reviewItems));
    if (s.includes("/api/applications")) return new Response("[]");
    if (s.includes("/api/ai/tasks")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  // V4: Blocker count text + link focusing first missing required field
  const blocker = await screen.findByRole("alert");
  expect(blocker).toHaveTextContent("Blocked: 2 required answers missing");
  const jumpLink = within(blocker).getByRole("link");
  await user.click(jumpLink);
  const workAuthInput = screen.getByLabelText(
    "Value for Do you require visa sponsorship?",
  );
  expect(workAuthInput).toHaveFocus();

  // V3: Group order & counts
  const needsHeading = screen.getByText("Needs your answer (2)");
  const draftsHeading = screen.getByText("AI drafts to check (1)");
  const filledHeading = screen.getByText("Filled (4)");
  expect(
    needsHeading.compareDocumentPosition(draftsHeading) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    draftsHeading.compareDocumentPosition(filledHeading) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();

  // V1: textarea for long value (> 80 chars) and for kind="textarea"
  const bioInput = screen.getByLabelText("Value for Short bio");
  expect(bioInput.tagName).toBe("TEXTAREA");
  expect(Number(bioInput.getAttribute("rows"))).toBeGreaterThanOrEqual(3);

  const whyInput = screen.getByLabelText(
    "Value for Why do you want to work here?",
  );
  expect(whyInput.tagName).toBe("TEXTAREA");

  // V2: Human source labels & file field auto-attached text (no empty input)
  expect(screen.getByText("From your profile")).toBeInTheDocument();
  expect(screen.getAllByText("Your CV / cover letter")).toHaveLength(2);
  expect(screen.getByText("AI draft: check this")).toBeInTheDocument();
  expect(screen.getByText("Saved answer")).toBeInTheDocument();
  expect(screen.getAllByText("Needs your answer").length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("Attached automatically: CV")).toBeInTheDocument();
  expect(
    screen.getByText("Attached automatically: Cover letter"),
  ).toBeInTheDocument();
  expect(
    screen.queryByLabelText("Value for Attach Resume"),
  ).not.toBeInTheDocument();

  // V5: Screenshot inside closed <details>, image links to full size in new tab
  const shotSummary = await screen.findByText("Form screenshot");
  const shotDetails = shotSummary.closest("details") as HTMLDetailsElement;
  expect(shotDetails).not.toHaveAttribute("open");
  const shotImg = within(shotDetails).getByAltText(
    "Form screenshot for Security Engineering Intern",
  );
  const shotLink = shotImg.closest("a");
  expect(shotLink).toHaveAttribute("target", "_blank");
  expect(shotLink).toHaveAttribute("href", "blob:mock-screenshot-url");

  // C1: Keyword chips in Review card's CV area
  expect(screen.getByText("Job keywords your CV covers:")).toBeInTheDocument();
  expect(screen.getByText("Python")).toBeInTheDocument();
  expect(screen.getByText("SIEM")).toBeInTheDocument();
  expect(
    screen.getByText("In the job, not in your CV (not added):"),
  ).toBeInTheDocument();
  expect(screen.getByText("Kubernetes")).toBeInTheDocument();

  // A2: Sensitive field has no Draft with AI button and shows note
  const workAuthRow = workAuthInput.closest(".review-field-row") as HTMLElement;
  expect(
    within(workAuthRow).queryByRole("button", { name: "Draft with AI" }),
  ).not.toBeInTheDocument();
  expect(
    within(workAuthRow).getByText(
      "Answer this yourself (AI never answers this)",
    ),
  ).toBeInTheDocument();

  // A1: Draft with AI button on empty non-sensitive field
  const whyRow = whyInput.closest(".review-field-row") as HTMLElement;
  const draftBtn = within(whyRow).getByRole("button", { name: "Draft with AI" });
  await user.click(draftBtn);
  expect(draftBtn).toBeDisabled();
  expect(draftBtn).toHaveTextContent("Drafting…");

  resolveDraft!(
    new Response(
      JSON.stringify({
        key: "why_us",
        label: "Why do you want to work here?",
        kind: "textarea",
        required: true,
        value: "I want to build resilient security tooling at Acme.",
        source: "ai_draft",
      }),
      { status: 200 },
    ),
  );

  await waitFor(() => {
    expect(whyInput).toHaveValue(
      "I want to build resilient security tooling at Acme.",
    );
  });
  expect(within(whyRow).getByText("AI draft: check this")).toBeInTheDocument();
});

it("A1 error: Draft with AI shows 422 detail under the field with role=status", async () => {
  const reviewItems = [
    {
      application_id: 55,
      status: "Ready for Review",
      job: {
        id: 2,
        title: "Backend Intern",
        company: "Beta Co",
        apply_url: "https://example.com/apply/55",
      },
      score: 88,
      cv_doc_id: null,
      cover_doc_id: null,
      preview: {
        id: 102,
        adapter: "lever",
        apply_url: "https://example.com/apply/55",
        payload_sha256: "hash-55",
        blocker: null,
        has_screenshot: false,
        fields: [
          {
            key: "custom_q",
            label: "What is your favorite book?",
            kind: "text",
            required: false,
            value: "",
            source: "empty",
            sensitive: false,
          },
        ],
        files: [],
      },
    },
  ];

  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    const s = String(url);
    if (
      init?.method === "POST" &&
      s.includes("/api/review/55/fields/custom_q/draft")
    ) {
      return new Response(
        JSON.stringify({
          detail: "Your confirmed facts do not answer this question",
        }),
        { status: 422 },
      );
    }
    if (s.includes("/api/review/needs-you")) return new Response("[]");
    if (s.includes("/api/review/applied")) return new Response("[]");
    if (s.includes("/api/review")) return new Response(JSON.stringify(reviewItems));
    if (s.includes("/api/applications")) return new Response("[]");
    if (s.includes("/api/ai/tasks")) return new Response("[]");
    return new Response("[]");
  });

  const user = userEvent.setup();
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Review" }));

  const draftBtn = await screen.findByRole("button", { name: "Draft with AI" });
  await user.click(draftBtn);

  const statusEl = await screen.findByRole("status");
  expect(statusEl).toHaveTextContent(
    "Your confirmed facts do not answer this question",
  );
});

it("V6: AI task queue hides raw error inside closed Technical details and collapses Superseded tasks without action buttons", async () => {
  const rawQuota =
    "ERROR: You've hit your usage limit. Upgrade to Pro (https://example.com/pro)";
  const pendingTasks = [
    {
      id: 61,
      task: "cover_letter",
      system: "Sys",
      prompt: "Prompt",
      schema: {},
      created_at: "2026-11-28T10:00:00Z",
      document: {
        id: 11,
        kind: "cover_letter",
        version: 2,
        status: "draft",
        latest: true,
      },
      job: { id: 1, company: "Acme", title: "Security Intern" },
      last_error: rawQuota,
    },
    {
      id: 62,
      task: "generate_cv",
      system: "Sys",
      prompt: "Prompt",
      schema: {},
      created_at: "2026-11-28T09:00:00Z",
      document: {
        id: 10,
        kind: "cv",
        version: 1,
        status: "failed",
        latest: false,
      },
      job: { id: 1, company: "Acme", title: "Security Intern" },
      last_error: "raw superseded error",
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

  expect(
    await screen.findByText(
      "The AI provider hit its usage limit. Try again after it resets.",
    ),
  ).toBeInTheDocument();

  const techSummary = screen.getAllByText("Technical details")[0];
  const techDetails = techSummary.closest("details") as HTMLDetailsElement;
  expect(techDetails).not.toHaveAttribute("open");
  expect(within(techDetails).getByText(rawQuota)).toBeInTheDocument();

  const supSummary = screen.getByText("Superseded (1)");
  const supDetails = supSummary.closest("details") as HTMLDetailsElement;
  expect(supDetails).not.toHaveAttribute("open");
  expect(
    within(supDetails).queryByRole("button", { name: "Retry with AI" }),
  ).not.toBeInTheDocument();
  expect(
    within(supDetails).queryByRole("button", { name: "Discard task" }),
  ).not.toBeInTheDocument();
});

it("C1: Documents shows keyword chips when present and omits them when empty", async () => {
  const jobs = [
    {
      id: 10,
      company: "CyberCo",
      title: "AppSec Intern",
      location: "Dubai",
      description: "Looking for Python and Threat Modeling",
      apply_url: "https://example.com/10",
      status: "evaluated",
      filtered_reason: null,
      match: null,
    },
  ];
  const docsWithKeywords = [
    {
      id: 201,
      kind: "cv",
      version: 1,
      status: "ready",
      change_summary: "",
      payload: {
        matched_keywords: ["Python"],
        missing_keywords: ["Threat Modeling"],
      },
      factcheck: { issues: [] },
      downloads: { pdf: "/api/documents/201/download/pdf" },
    },
  ];
  const docsEmptyKeywords = [
    {
      id: 202,
      kind: "cv",
      version: 1,
      status: "ready",
      change_summary: "",
      payload: {
        matched_keywords: [],
        missing_keywords: [],
      },
      factcheck: { issues: [] },
      downloads: { pdf: "/api/documents/202/download/pdf" },
    },
  ];

  let useEmpty = false;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
    const s = String(url);
    if (s.includes("/api/jobs/10/documents")) {
      return new Response(
        JSON.stringify(useEmpty ? docsEmptyKeywords : docsWithKeywords),
      );
    }
    if (s.includes("/api/jobs/10")) return new Response(JSON.stringify(jobs[0]));
    if (s.includes("/api/jobs")) return new Response(JSON.stringify(jobs));
    return new Response("[]");
  });

  const user = userEvent.setup();
  const { unmount } = render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Matches" }));
  await user.click(await screen.findByText("AppSec Intern"));

  expect(
    await screen.findByText("Job keywords your CV covers:"),
  ).toBeInTheDocument();
  expect(screen.getByText("Python")).toBeInTheDocument();
  expect(
    screen.getByText("In the job, not in your CV (not added):"),
  ).toBeInTheDocument();
  expect(screen.getByText("Threat Modeling")).toBeInTheDocument();

  unmount();
  useEmpty = true;
  render(<Dashboard />);
  await user.click(screen.getByRole("button", { name: "Matches" }));
  await user.click(await screen.findByText("AppSec Intern"));

  await screen.findByText("Application documents");
  expect(
    screen.queryByText("Job keywords your CV covers:"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText("In the job, not in your CV (not added):"),
  ).not.toBeInTheDocument();
});
