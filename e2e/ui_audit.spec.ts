import { expect, test, type Page } from "@playwright/test";
import path from "node:path";
import fs from "node:fs";

function requiredEnv(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(
      `${name} is not set; run this suite through e2e/playwright.config.ts`,
    );
  }
  return value;
}

const BACKEND_URL = requiredEnv("E2E_BACKEND_URL");
const FRONTEND_URL = requiredEnv("E2E_FRONTEND_URL");
const TEST_TOKEN = process.env.E2E_TEST_TOKEN || "test-only-e2e-token-1117";
const REPO_ROOT = path.resolve(__dirname, "..");
const SYNTHETIC_DOCX = path.join(REPO_ROOT, "backend", "tests", "fixtures", "synthetic_cv.docx");

const COMPANY = "Harbour Security Advisory";
const TITLE = "Cybersecurity Intern";
const LOCATION = "Dubai, UAE";
const DESCRIPTION = [
  "Paid cybersecurity internship in Dubai. Stipend: AED 4,000 per month.",
  "Visa sponsorship provided. No prior professional experience required.",
  "Requirements: Python, Wireshark, Nmap, Splunk, Linux, networking, penetration testing.",
  "Preferred: SIEM, Burp Suite.",
].join("\n");

function collectAudit() {
  const all = Array.from(document.querySelectorAll("*"));
  const clsOf = (el: Element) => {
    const c = (el.className && typeof el.className === "string")
      ? el.className.trim().split(/\s+/).filter(Boolean)
      : [];
    return el.tagName.toLowerCase() + (c.length ? "." + c.join(".") : "");
  };
  const textOf = (el: Element, max: number) =>
    (el.textContent || "").trim().slice(0, max);

  // overflow
  const overflowItems: any[] = [];
  for (const el of all) {
    if (overflowItems.length >= 10) break;
    const rect = (el as HTMLElement).getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;
    const anc = el.closest(".card, section, article");
    const ancRect = anc ? anc.getBoundingClientRect() : null;
    const cond1 = rect.right > window.innerWidth + 1;
    const cond2 = ancRect ? rect.right > ancRect.right + 1 : false;
    if (cond1 || cond2) {
      const px = cond1
        ? rect.right - window.innerWidth
        : ancRect
          ? rect.right - ancRect.right
          : 0;
      overflowItems.push({ sel: clsOf(el), text: textOf(el, 40), px: Math.round(px) });
    }
  }

  // clipped
  const clipped: any[] = [];
  for (const el of all) {
    if (clipped.length >= 10) break;
    const he = el as HTMLElement;
    if (he.scrollWidth > he.clientWidth + 1) {
      const ox = getComputedStyle(he).overflowX;
      if (ox === "hidden" || ox === "clip") {
        clipped.push({
          sel: clsOf(el),
          text: textOf(el, 40),
          scrollWidth: he.scrollWidth,
          clientWidth: he.clientWidth,
        });
      }
    }
  }

  // unlabeled
  const unlabeled: any[] = [];
  const controls = Array.from(
    document.querySelectorAll("button, a[href], input:not([type='hidden']), select, textarea, [role='button']"),
  );
  for (const el of controls) {
    if (unlabeled.length >= 15) break;
    let name = el.getAttribute("aria-label") || "";
    if (!name) {
      const lb = el.getAttribute("aria-labelledby");
      if (lb) {
        name = lb
          .split(/\s+/)
          .map((id) => document.getElementById(id)?.textContent || "")
          .join(" ")
          .trim();
      }
    }
    if (!name && (el.tagName === "INPUT" || el.tagName === "SELECT" || el.tagName === "TEXTAREA")) {
      const id = el.id;
      if (id) {
        const lab = document.querySelector(`label[for="${CSS.escape(id)}"]`);
        if (lab) name = (lab.textContent || "").trim();
      }
      if (!name) {
        const wrap = el.closest("label");
        if (wrap) name = (wrap.textContent || "").trim();
      }
    }
    if (!name) name = (el.textContent || "").trim();
    if (!name) name = el.getAttribute("title") || "";
    if (!name.trim()) {
      unlabeled.push({ sel: clsOf(el), html: (el.outerHTML || "").slice(0, 80) });
    }
  }

  // low contrast
  const lowContrast: any[] = [];
  const seen = new Set<string>();
  function parseColor(str: string) {
    const m = str.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const parts = m[1].split(",").map((s) => s.trim());
    const r = parseFloat(parts[0]);
    const g = parseFloat(parts[1]);
    const b = parseFloat(parts[2]);
    const a = parts[3] !== undefined ? parseFloat(parts[3]) : 1;
    if (isNaN(r) || isNaN(g) || isNaN(b)) return null;
    return [r, g, b, isNaN(a) ? 1 : a];
  }
  function luminance(r: number, g: number, b: number) {
    const conv = (v: number) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * conv(r) + 0.7152 * conv(g) + 0.0722 * conv(b);
  }
  function findBg(el: Element) {
    let cur: Element | null = el.parentElement;
    while (cur) {
      const bg = getComputedStyle(cur).backgroundColor;
      const c = parseColor(bg);
      if (c && c[3] > 0) return bg;
      cur = cur.parentElement;
    }
    return "rgb(255, 255, 255)";
  }
  for (const el of all) {
    if (lowContrast.length >= 15) break;
    const he = el as HTMLElement;
    let ownText = "";
    for (const node of el.childNodes) {
      if (node.nodeType === Node.TEXT_NODE) ownText += node.textContent || "";
    }
    ownText = ownText.trim();
    if (!ownText) continue;
    const rect = he.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    const style = getComputedStyle(he);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") continue;
    const fontSize = parseFloat(style.fontSize);
    const fontWeight = parseInt(style.fontWeight) || 400;
    const large = fontSize >= 24 || (fontSize >= 18.66 && fontWeight >= 700);
    const threshold = large ? 3 : 4.5;
    const color = style.color;
    const bg = findBg(el);
    const fc = parseColor(color);
    const bc = parseColor(bg);
    if (!fc || !bc) continue;
    const l1 = luminance(fc[0], fc[1], fc[2]);
    const l2 = luminance(bc[0], bc[1], bc[2]);
    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    if (ratio < threshold) {
      const sel = clsOf(el);
      const key = sel + "|" + color + "|" + bg;
      if (seen.has(key)) continue;
      seen.add(key);
      lowContrast.push({
        sel,
        color,
        bg,
        ratio: Math.round(ratio * 100) / 100,
        text: ownText.slice(0, 30),
      });
    }
  }

  const h1 = document.querySelector("h1");
  const nav = document.querySelector("nav, aside");
  const h1Top = h1 ? h1.getBoundingClientRect().top + window.scrollY : null;
  const navHeight = nav ? nav.getBoundingClientRect().height : null;

  return {
    overflow: { docScroll: document.documentElement.scrollWidth - window.innerWidth, items: overflowItems },
    clipped,
    unlabeled,
    lowContrast,
    mobileOnly: { h1Top, navHeight },
  };
}

test("ui audit", async ({ page, request }) => {
  test.skip(!process.env.AUDIT_LABEL, "audit only");
  test.setTimeout(900_000);
  page.setDefaultTimeout(15_000);

  const label = process.env.AUDIT_LABEL as string;
  const outDir = path.join(__dirname, "audit-out", label);
  fs.mkdirSync(outDir, { recursive: true });

  const collectors = { console: [] as any[], bad: [] as any[] };

  page.on("pageerror", (err) => {
    collectors.console.push({ type: "pageerror", text: err.message });
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      collectors.console.push({ type: "console", text: msg.text() });
    }
  });
  page.on("response", (res) => {
    if (res.status() >= 400) {
      collectors.bad.push({ url: res.url(), status: res.status() });
    }
  });
  page.on("requestfailed", (req) => {
    collectors.bad.push({ url: req.url(), status: "requestfailed", error: req.failure()?.errorText });
  });

  const openSection = async (name: string) => {
    await page
      .getByRole("navigation", { name: "Main navigation" })
      .getByRole("button", { name, exact: true })
      .click();
  };

  const ensureAuth = async () => {
    if (await page.locator(".connect-banner").isVisible().catch(() => false)) {
      await openSection("Settings");
      await page.getByLabel("Backend session token").fill(TEST_TOKEN);
      await page.getByRole("button", { name: "Save & test connection" }).click();
      await expect(page.locator(".notice")).toContainText("Session connected and verified.");
    }
  };

  const trySeed = async (view: string, fn: () => Promise<void>, unseeded: string[]) => {
    try {
      await fn();
    } catch (e: any) {
      unseeded.push(`unseeded: ${view}`);
    }
  };

  const unseeded: string[] = [];

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});

  // Login
  await trySeed("Login", async () => {
    await openSection("Settings");
    await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
    await page.getByLabel("Backend session token").fill(TEST_TOKEN);
    await page.getByRole("button", { name: "Save & test connection" }).click();
    await expect(page.locator(".notice")).toContainText("Session connected and verified.");
  }, unseeded);

  // Seed CV
  await trySeed("Resume", async () => {
    await openSection("Resume");
    await expect(page.getByRole("heading", { level: 1, name: "Resume" })).toBeVisible();
    await page.locator('input[type="file"]').setInputFiles(SYNTHETIC_DOCX);
    await page.getByRole("button", { name: "Import CV" }).click();
    await expect(page.locator(".notice")).toContainText("CV import requested");
    const rows = page.locator(".fact-row");
    await expect(rows.first()).toBeVisible();
    const factsRes = await request.get(`${process.env.E2E_BACKEND_URL}/api/profile/facts`,
      { headers: { "x-session-token": TEST_TOKEN } });
    const factsJson = await factsRes.json();
    const ids = Array.isArray(factsJson)
      ? factsJson.map((f: { id: number }) => f.id)
      : (factsJson?.facts || []).map((f: { id: number }) => f.id);
    if (!ids.length) throw new Error("no facts");
    const conf = await request.post(`${process.env.E2E_BACKEND_URL}/api/profile/facts/confirm`,
      { headers: { "x-session-token": TEST_TOKEN }, data: { ids } });
    if (!conf.ok()) throw new Error(`confirm ${conf.status()}`);
  }, unseeded);

  // Seed job
  await trySeed("Discovery", async () => {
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
    const jobs = await (async () => {
      const r = await request.get(BACKEND_URL + "/api/jobs?role=Cybersecurity%20Intern", { headers: { "x-session-token": TEST_TOKEN } });
      return await r.json();
    })();
    console.log(`[seed] jobs=${JSON.stringify(jobs).slice(0,500)}`);
    const apps = await (async () => {
      const r = await request.get(BACKEND_URL + "/api/applications?status=Evaluated", { headers: { "x-session-token": TEST_TOKEN } });
      return await r.json();
    })();
    console.log(`[seed] appsEvaluated=${JSON.stringify(apps).slice(0,500)}`);
    const apps2 = await (async () => {
      const r = await request.get(BACKEND_URL + "/api/applications?pursuing=false", { headers: { "x-session-token": TEST_TOKEN } });
      return await r.json();
    })();
    console.log(`[seed] appsPursuingFalse=${JSON.stringify(apps2).slice(0,500)}`);
    const jobDetail = await (async () => {
      const r = await request.get(BACKEND_URL + "/api/jobs/1", { headers: { "x-session-token": TEST_TOKEN } });
      return await r.json();
    })();
    console.log(`[seed] jobDetail=${JSON.stringify(jobDetail).slice(0,500)}`);
    const matches = await (async () => {
      const r = await request.get(BACKEND_URL + "/api/jobs?mode=matches", { headers: { "x-session-token": TEST_TOKEN } });
      return await r.json();
    })();
    console.log(`[seed] matches=${JSON.stringify(matches).slice(0,500)}`);
    // Make Tracker show the row (pursuing hides Evaluated applications).
    await request.patch(BACKEND_URL + "/api/applications/1", {
      headers: { "x-session-token": TEST_TOKEN, "content-type": "application/json" },
      data: { status: "CV Prepared" },
    });
  }, unseeded);

  // Check Matches
  try {
    await openSection("Matches");
    await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
    await page.waitForSelector(".job-row, .empty", { timeout: 10000 }).catch(() => {});
    const rows = page.locator(".job-row").filter({ hasText: TITLE });
    const c = await rows.count();
    console.log(`[check] Matches rows=${c}`);
    console.log(`[check] Matches main=${(await page.locator("main").innerText()).slice(0,500).replace(/\\n/g," | ")}`);
    if (c === 0) unseeded.push("unseeded: Matches");
  } catch (e: any) {
    console.log(`[check] Matches ERROR: ${e?.message || e}`);
    unseeded.push("unseeded: Matches");
  }

  // Check Tracker
  try {
    await openSection("Tracker");
    await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
    await page.waitForSelector("summary, .empty", { timeout: 10000 }).catch(() => {});
    const app = page.locator("summary").filter({ hasText: `${COMPANY} · ${TITLE}` });
    const c = await app.count();
    console.log(`[check] Tracker rows=${c}`);
    console.log(`[check] Tracker main=${(await page.locator("main").innerText()).slice(0,300).replace(/\\n/g," | ")}`);
    if (c === 0) unseeded.push("unseeded: Tracker");
  } catch (e: any) {
    console.log(`[check] Tracker ERROR: ${e?.message || e}`);
    unseeded.push("unseeded: Tracker");
  }

  // Check Review
  try {
    await openSection("Review");
    await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
    const item = page.getByText(`${COMPANY} · ${TITLE}`);
    const c = await item.count();
    console.log(`[check] Review rows=${c}`);
    if (c === 0) unseeded.push("unseeded: Review");
  } catch (e: any) {
    console.log(`[check] Review ERROR: ${e?.message || e}`);
    unseeded.push("unseeded: Review");
  }

  const audit: any = { viewports: {}, hashProbe: null, unseeded, errors: [] };

  const sections = ["Overview", "Discovery", "Matches", "Resume", "Review", "Tracker", "Analytics", "Settings"];
  const vps = [
    { label: "1440x900", width: 1440, height: 900 },
    { label: "390x844", width: 390, height: 844 },
  ];

  for (const vp of vps) {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto("/");
    await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
    await ensureAuth();

    audit.viewports[vp.label] = { sections: {}, keyboard: null };

    for (const section of sections) {
      try {
        collectors.console.length = 0;
        collectors.bad.length = 0;
        console.log(`[audit] ${vp.label} ${section} start`);
        await openSection(section);
        await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(300);
        await page.screenshot({
          path: path.join(outDir, `${vp.label}-${section}.png`),
          fullPage: true,
        });
        console.log(`[audit] ${vp.label} ${section} collecting`);
        const metrics = await page.evaluate(collectAudit);
        console.log(`[audit] ${vp.label} ${section} collected`);
        metrics.consoleErrors = [...collectors.console];
        metrics.badResponses = [...collectors.bad];
        if (vp.width !== 390) metrics.mobileOnly = null;
        audit.viewports[vp.label].sections[section] = metrics;
      } catch (err: any) {
        const msg = String(err?.message || err).slice(0, 200);
        audit.errors.push({ view: section, vp: vp.label, error: msg });
        console.log(`[audit] ${vp.label} ${section} ERROR ${msg}`);
      }
    }

    // keyboard pass on Overview
    try {
      await openSection("Overview");
      await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
      const kbSteps: any[] = [];
      for (let i = 0; i < 40; i += 1) {
        await page.keyboard.press("Tab");
        const step = await page.evaluate(() => {
          const el = document.activeElement;
          if (!el || el === document.body) {
            return { tag: "body", name: "", visibleFocus: false };
          }
          const name = (el.getAttribute("aria-label") || el.textContent || el.getAttribute("title") || "")
            .trim()
            .slice(0, 30);
          const style = getComputedStyle(el as Element);
          const visibleFocus =
            (style.outlineStyle !== "none" && style.outlineWidth !== "0px") ||
            style.boxShadow !== "none";
          return { tag: (el as Element).tagName.toLowerCase(), name, visibleFocus };
        });
        kbSteps.push(step);
      }
      audit.viewports[vp.label].keyboard = kbSteps;
    } catch (err: any) {
      const msg = String(err?.message || err).slice(0, 200);
      audit.errors.push({ view: "Keyboard", vp: vp.label, error: msg });
      console.log(`[audit] ${vp.label} Keyboard ERROR ${msg}`);
    }

    // incremental write after each viewport
    fs.writeFileSync(path.join(outDir, "audit.json"), JSON.stringify(audit, null, 2));
  }

  // Hash probe at 1440x900
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
  await ensureAuth();
  await openSection("Tracker");
  await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
  await page.evaluate(() => {
    location.hash = "nonexistent";
  });
  await page.waitForTimeout(500);
  const beforeReload = await page.evaluate(() => ({
    h1: (document.querySelector("h1")?.textContent || "").trim(),
    hash: location.hash,
  }));
  await page.reload();
  await page.waitForLoadState("networkidle", { timeout: 15000 }).catch(() => {});
  await ensureAuth();
  const afterReload = await page.evaluate(() => ({
    h1: (document.querySelector("h1")?.textContent || "").trim(),
    hash: location.hash,
  }));
  audit.hashProbe = { beforeReload, afterReload };

  fs.writeFileSync(path.join(outDir, "audit.json"), JSON.stringify(audit, null, 2));
});
