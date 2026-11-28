import { expect, test, type APIRequestContext, type BrowserContext, type Page } from "@playwright/test";
import path from "node:path";

// The URLs are supplied by playwright.config.ts, which owns the two test ports.
// There is deliberately no fallback: a bare `playwright test` without the
// config must not silently touch the normal dashboard on 127.0.0.1:3000.
function requiredEnv(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(
      `${name} is not set; run this suite through e2e/playwright.config.ts (npm test)`,
    );
  }
  return value;
}

const BACKEND_URL = requiredEnv("E2E_BACKEND_URL");
const FRONTEND_URL = requiredEnv("E2E_FRONTEND_URL");
// Same override/default as e2e/serve_test_backend.py: the disposable backend
// trusts E2E_TEST_TOKEN when set. Test-only, never data/.session_token.
const TEST_TOKEN = process.env.E2E_TEST_TOKEN || "test-only-e2e-token-1117";
const REPO_ROOT = path.resolve(__dirname, "..");
const SYNTHETIC_DOCX = path.join(REPO_ROOT, "backend", "tests", "fixtures", "synthetic_cv.docx");
const SYNTHETIC_PDF = path.join(REPO_ROOT, "backend", "tests", "fixtures", "synthetic_cv.pdf");

const COMPANY = "Harbour Security Advisory";
const TITLE = "Cybersecurity Intern";
const LOCATION = "Dubai, UAE";
const DESCRIPTION = [
  "Paid cybersecurity internship in Dubai. Stipend: AED 4,000 per month.",
  "Visa sponsorship provided. No prior professional experience required.",
  "Requirements: Python, Wireshark, Nmap, Splunk, Linux, networking, penetration testing.",
  "Preferred: SIEM, Burp Suite.",
].join("\n");

type SettingsBody = { application: { mode: string } };
type Fact = { id: number; text: string; confirmed: boolean };
type Job = { id: number; company: string; title: string; status: string; match: null | { score: number } };
type Application = { id: number; company: string; role: string; status: string; score: number | null };
type Overview = {
  jobs_discovered: number;
  qualified_opportunities: number;
  applications_submitted: number;
};

let context: BrowserContext;
let page: Page;
const pageErrors: string[] = [];

async function apiGet<T>(request: APIRequestContext, pathname: string, token = TEST_TOKEN) {
  const response = await request.get(BACKEND_URL + pathname, {
    headers: { "x-session-token": token },
  });
  return { status: response.status(), body: (await response.json()) as T };
}

async function openSection(name: string) {
  await page
    .getByRole("navigation", { name: "Main navigation" })
    .getByRole("button", { name, exact: true })
    .click();
}

test.describe.configure({ mode: "serial" });

test.beforeAll(async ({ browser }) => {
  context = await browser.newContext({
    baseURL: FRONTEND_URL,
    viewport: { width: 1440, height: 900 },
  });
  page = await context.newPage();
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.goto("/");
});

test.afterEach(() => {
  expect(pageErrors, "unexpected browser page errors").toEqual([]);
});

test.afterAll(async () => {
  await context?.close();
});

test("saves the test-only session token through Settings", async () => {
  await expect(page.locator(".connect-banner")).toContainText(
    "Connect to your local backend",
  );
  await openSection("Settings");
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();

  await page.getByLabel("Backend session token").fill(TEST_TOKEN);
  await page.getByRole("button", { name: "Save & test connection" }).click();
  await expect(page.locator(".notice")).toContainText(
    "Session connected and verified.",
  );
  await expect(page.locator(".connection")).toContainText("Token saved");

  const stored = await page.evaluate(() =>
    sessionStorage.getItem("internship-session-token"),
  );
  expect(stored).toBe(TEST_TOKEN);
});

test("keeps Review as the default application mode", async ({ request }) => {
  await openSection("Settings");
  // Wait for the authenticated settings load before reading the select.
  await expect(page.getByLabel("Application mode")).toHaveValue("review");

  const settings = await apiGet<SettingsBody>(request, "/api/settings");
  expect(settings.status).toBe(200);
  expect(settings.body.application.mode).toBe("review");
});

test("imports synthetic CV files and confirms extracted facts without a provider", async ({
  request,
}) => {
  await openSection("Resume");
  await expect(page.getByRole("heading", { level: 1, name: "Resume" })).toBeVisible();

  await page.locator('input[type="file"]').setInputFiles(SYNTHETIC_DOCX);
  await page.getByRole("button", { name: "Import CV" }).click();
  await expect(page.locator(".notice")).toContainText("CV import requested");
  await expect(page.getByText("Your source of truth")).toBeVisible();

  const rows = page.locator(".fact-row");
  await expect(rows.first()).toBeVisible();
  await expect
    .poll(
      async () =>
        (
          await rows
            .locator('input[type="text"], textarea')
            .evaluateAll((elements) =>
              elements.map((element) => (element as HTMLInputElement | HTMLTextAreaElement).value),
            )
        ).join("\n"),
    )
    .toContain("Aisha Rahman");
  const freshPass = await rows.locator('input[type="text"], textarea').evaluateAll((elements) =>
    elements.map((element) => (element as HTMLInputElement | HTMLTextAreaElement).value),
  );
  const extracted = freshPass.join("\n");
  expect(extracted).toContain("Aisha Rahman");
  expect(extracted).toContain("aisha.rahman.test@example.com");
  expect(extracted).toContain("Python");
  expect(extracted).toContain("Home SOC Lab");

  const checkboxes = page.locator('input[aria-label^="Select fact"]');
  await page.locator("details.fact-group").evaluateAll((groups) =>
    groups.forEach((g) => ((g as HTMLDetailsElement).open = true)),
  );
  await expect(page.locator("details.fact-group:not([open])")).toHaveCount(0);
  const factCount = await checkboxes.count();
  expect(factCount).toBeGreaterThan(10);
  for (let index = 0; index < factCount; index += 1) {
    await checkboxes.nth(index).check();
  }
  await page.getByRole("button", { name: /Confirm selected/ }).click();
  await expect(page.locator(".notice")).toContainText("Selected facts confirmed.");
  await expect(
    page
      .locator(".panel")
      .filter({ hasText: "Your source of truth" })
      .locator(".tag")
      .first(),
  ).toHaveText(/^\d+ CONFIRMED$/);

  const facts = await apiGet<Fact[]>(request, "/api/profile/facts");
  expect(facts.status).toBe(200);
  expect(facts.body).toHaveLength(factCount);
  expect(facts.body.every((fact) => fact.confirmed)).toBe(true);

  // A PDF import of the same synthetic CV must not duplicate confirmed facts.
  await page.locator('input[type="file"]').setInputFiles(SYNTHETIC_PDF);
  await page.getByRole("button", { name: "Import CV" }).click();
  await expect(page.locator(".notice")).toContainText("CV import requested");
  await expect(page.locator(".fact-row")).toHaveCount(factCount);

  const pending = await apiGet<unknown[]>(request, "/api/ai/tasks?status=pending");
  expect(pending.body).toHaveLength(0);
});

test("adds a synthetic paid Dubai internship and merges duplicates", async ({
  request,
}) => {
  await openSection("Discovery");
  await expect(page.getByRole("heading", { level: 1, name: "Discovery" })).toBeVisible();

  const intakeForm = page
    .locator("form")
    .filter({ has: page.getByRole("button", { name: "Save opportunity" }) });

  await page.getByText("Add a role manually", { exact: true }).click();
  await intakeForm.getByLabel("company", { exact: true }).fill(COMPANY);
  await intakeForm.getByLabel("title", { exact: true }).fill(TITLE);
  await intakeForm.getByLabel("location", { exact: true }).fill(LOCATION);
  await intakeForm.getByLabel("apply url", { exact: true }).fill(
    "https://example.test/jobs/cyber-intern-42",
  );
  await intakeForm.getByLabel("Description", { exact: true }).fill(DESCRIPTION);
  await page.getByRole("button", { name: "Save opportunity" }).click();
  await expect(page.locator(".notice")).toContainText(
    "Role saved; duplicates are merged by the backend.",
  );

  const jobRows = page.locator(".job-row").filter({ hasText: TITLE });
  await expect(jobRows).toHaveCount(1);
  await expect(jobRows.locator(".tag")).toHaveText(["Eligible", "Evaluated"]);

  // Same company/title/location, tracking parameters only: the backend must
  // merge it instead of creating a second row.
  await intakeForm.getByLabel("apply url", { exact: true }).fill(
    "https://example.test/jobs/cyber-intern-42?utm_source=newsletter&gh_src=test",
  );
  await page.getByRole("button", { name: "Save opportunity" }).click();
  await expect(page.locator(".notice")).toContainText(
    "Role saved; duplicates are merged by the backend.",
  );
  await expect(jobRows).toHaveCount(1);

  const jobs = await apiGet<Job[]>(request, "/api/jobs?role=Cybersecurity%20Intern");
  expect(jobs.status).toBe(200);
  expect(jobs.body.filter((job) => job.company === COMPANY && job.title === TITLE)).toHaveLength(1);
});

test("shows the matching breakdown and keeps Tracker and Overview in sync", async ({
  request,
}, testInfo) => {
  const jobRow = page.locator(".job-row").filter({ hasText: TITLE });
  await jobRow.click();

  const detail = page
    .locator(".panel")
    .filter({ has: page.getByRole("heading", { level: 2, name: TITLE }) });
  await expect(detail).toContainText(`${COMPANY} · ${LOCATION}`);
  await expect(detail.getByRole("heading", { name: "Matched skills" })).toBeVisible();
  await expect(detail.locator(".two-col")).toContainText("python");
  await expect(detail.locator(".two-col")).toContainText("burp suite");

  await detail.getByText("Score breakdown & eligibility").click();
  const breakdown = detail
    .locator("details")
    .filter({ hasText: "Score breakdown & eligibility" })
    .locator("pre");
  await expect(breakdown).toContainText('"required_skills"');
  await expect(breakdown).toContainText('"contributions"');
  await expect(breakdown).toContainText('"weights"');
  await page.screenshot({
    path: testInfo.outputPath("desktop-matching.png"),
    fullPage: true,
  });

  await openSection("Tracker");
  await expect(page.getByRole("heading", { level: 1, name: "Tracker" })).toBeVisible();
  // Tracker hides Discovered/Evaluated by default (Batch 13 Q-4); filter to see the new role.
  await page.locator(".filters").getByLabel("Status", { exact: true }).fill("Evaluated");
  const application = page.locator("summary").filter({ hasText: `${COMPANY} · ${TITLE}` });
  await expect(application).toBeVisible();
  await expect(application.locator(".tag")).toHaveText("Evaluated");

  const apps = await apiGet<Application[]>(request, "/api/applications?pursuing=false");
  expect(apps.status).toBe(200);
  expect(apps.body).toHaveLength(1);
  expect(apps.body[0]).toMatchObject({
    company: COMPANY,
    role: TITLE,
    status: "Evaluated",
  });
  expect(typeof apps.body[0].score).toBe("number");

  await openSection("Overview");
  await expect(
    page.getByRole("heading", { level: 1, name: "Make your next move." }),
  ).toBeVisible();
  const discovered = page.locator(".metric").filter({ hasText: "jobs discovered" });
  await expect(discovered).toContainText("1");
  await expect(
    page.locator(".metric").filter({ hasText: "Submitted" }),
  ).toContainText("0");

  const overview = await apiGet<Overview>(request, "/api/overview");
  expect(overview.status).toBe(200);
  expect(overview.body.jobs_discovered).toBe(1);
  expect(overview.body.qualified_opportunities).toBe(1);
  expect(overview.body.applications_submitted).toBe(0);

  await page.screenshot({
    path: testInfo.outputPath("desktop-overview.png"),
    fullPage: true,
  });
});

test("rejects a bad token and recovers with the test token", async ({ request }) => {
  await openSection("Settings");
  const field = page.getByLabel("Backend session token");

  await field.fill("wrong-token-for-e2e");
  await page.getByRole("button", { name: "Save & test connection" }).click();
  await expect(page.locator(".notice")).toContainText("Session rejected");

  const rejected = await apiGet<{ detail: string }>(
    request,
    "/api/profile/facts",
    "wrong-token-for-e2e",
  );
  expect(rejected.status).toBe(403);

  await field.fill(TEST_TOKEN);
  await page.getByRole("button", { name: "Save & test connection" }).click();
  await expect(page.locator(".notice")).toContainText(
    "Session connected and verified.",
  );
  await expect(page.locator(".connection")).toContainText("Token saved");
});

test("keeps navigation usable at mobile width", async ({}, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  const nav = page.getByRole("navigation", { name: "Main navigation" });
  await expect(nav).toBeVisible();
  await nav.getByRole("button", { name: "Tracker", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Tracker" })).toBeVisible();
  await page.locator(".filters").getByLabel("Status", { exact: true }).fill("Evaluated");
  await expect(
    page.locator("summary").filter({ hasText: `${COMPANY} · ${TITLE}` }),
  ).toBeVisible();

  const horizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(horizontalOverflow, "mobile horizontal overflow in px").toBeLessThanOrEqual(1);

  await page.screenshot({
    path: testInfo.outputPath("mobile-tracker.png"),
    fullPage: true,
  });
});

// Batch 06: mocked responses only; no live board scan.
test("Matches uses its own filters and excludes the filtered toggle", async () => {
  const queries: string[] = [];
  await page.route("**/api/jobs?*", async (route) => {
    queries.push(route.request().url());
    await route.fulfill({ json: [] });
  });
  try {
    await openSection("Discovery");
    await page.locator('.filters').getByLabel("company", { exact: true }).fill("NoSuchCompany");
    await page.getByLabel("Include filtered").check();
    await openSection("Matches");
    await expect(page.locator('.filters').getByLabel("company", { exact: true })).toHaveValue("");
    await expect(page.getByLabel("Include filtered")).toHaveCount(0);
    await expect(page.getByText("No eligible or review jobs match these filters.", { exact: false })).toBeVisible();
    await expect.poll(() => queries.some((url) => {
      const query = new URL(url).searchParams;
      return query.get("mode") === "matches" && !query.get("company") && query.get("offset") === "0";
    })).toBe(true);
  } finally { await page.unroute("**/api/jobs?*"); }
});

test("partial discovery shows source errors and unscored recovery", async () => {
  const result = {
    status: "partial", created: 1, duplicates: 0, evaluated: 0, unscored: 1,
    errors: [{ error: "Evaluation failed; retry re-score" }],
    sources: [{ name: "Synthetic board", status: "partial", fetched: 1, created: 1,
      duplicates: 0, evaluated: 0, eligible: 0, review: 0, excluded: 0, errors: ["Evaluation failed"] }],
  };
  await page.route("**/api/discovery/sources", (route) => route.fulfill({ json: [{ name: "Synthetic board", provider: "greenhouse", enabled: true }] }));
  await page.route("**/api/discovery/status", (route) => route.fulfill({ json: result }));
  await page.route("**/api/discovery/scan", (route) => route.fulfill({ json: result }));
  try {
    await openSection("Overview");
    await openSection("Discovery");
    await page.getByRole("button", { name: /Scan configured sources/ }).click();
    await expect(page.getByText("Discovery: partial", { exact: false })).toBeVisible();
    await expect(page.getByText("1 unscored jobs.", { exact: false })).toBeVisible();
    await expect(page.getByText("Evaluation failed; retry re-score", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Re-score stored jobs" })).toBeEnabled();
  } finally {
    await page.unroute("**/api/discovery/sources");
    await page.unroute("**/api/discovery/status");
    await page.unroute("**/api/discovery/scan");
  }
});

test("manual inventory escapes labels and analytics describes its denominator", async () => {
  await page.route("**/api/discovery/employers", (route) => route.fulfill({ json: [
    { name: "<script>alert(1)</script>", careers_url: "https://example.test/careers", checked_date: "2026-11-08", notes: "Inventory only; eligibility unverified." },
  ] }));
  try {
    await openSection("Overview");
    await openSection("Discovery");
    await page.getByText("Manual employer research links", { exact: true }).click();
    await expect(page.getByRole("link", { name: "<script>alert(1)</script> ↗" })).toHaveAttribute("href", "https://example.test/careers");
    await expect(page.getByText("Dated inventory, not verified vacancies.", { exact: false })).toBeVisible();
    await expect(page.locator('script').filter({ hasText: 'alert(1)' })).toHaveCount(0);
    await openSection("Analytics");
    await expect(page.getByRole("heading", { name: "Opportunity workflow stages" })).toBeVisible();
    await expect(page.getByText("Counts are not raw fetched provider rows.", { exact: false })).toBeVisible();
  } finally { await page.unroute("**/api/discovery/employers"); }
});
