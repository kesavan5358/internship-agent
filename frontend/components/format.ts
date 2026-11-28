const ACRONYMS: Record<string, string> = {
  ai: "AI",
  cv: "CV",
  it: "IT",
  uae: "UAE",
  url: "URL",
  api: "API",
};
export function formatLabel(raw: string): string {
  return raw
    .replaceAll("_", " ")
    .trim()
    .split(/\s+/)
    .map((word, index) => {
      const lower = word.toLowerCase();
      if (ACRONYMS[lower]) return ACRONYMS[lower];
      if (index === 0) return lower.charAt(0).toUpperCase() + lower.slice(1);
      return lower;
    })
    .join(" ");
}
export function localTimestamp(value: string): string {
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z";
  const d = new Date(normalized);
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString();
}

export function eligibilityLabel(eligibility?: string | null): string {
  const norm = eligibility?.toLowerCase();
  if (norm === "eligible") return "Eligible";
  if (norm === "review") return "Check details";
  if (norm === "ineligible" || norm === "excluded") return "Not eligible";
  return "Unscored";
}

export function scoreBand(score: number): { label: string; cls: string } {
  if (score >= 70) return { label: "Strong", cls: "band-strong" };
  if (score >= 50) return { label: "Fair", cls: "band-fair" };
  return { label: "Weak", cls: "band-weak" };
}

const REASON_LABELS: Record<string, string> = {
  captcha: "CAPTCHA challenge required",
  login: "Login required",
  email_code: "Email verification code required",
  mfa: "Two-step verification / MFA required",
  unsupported: "Unsupported job application site",
  missing_answer: "Missing required answer",
  unsupported_field: "Unsupported form field or assessment",
  profile_unsafe: "Browser profile unsafe",
  profile_busy: "Browser profile busy",
  board_cap: "Daily board submission cap reached",
  form_changed: "Application form changed",
  stale: "Application preview is stale",
  document_changed: "Application documents changed",
  adapter_disabled: "Site adapter is disabled",
  submit_unconfirmed: "Runner clicked submit but could not confirm",
  not_prepared: "Form not prepared",
};

const BLOCKER_HINTS: Record<string, string> = {
  login: "Run scripts/browser_login.py <board> and log in by hand",
  captcha: "Complete the CAPTCHA or verification challenge manually on the site",
  mfa: "Complete two-factor authentication or verification code challenge on the site",
  missing_answer: "Provide answers for required questions in Review or Verified Answers",
  unsupported_field: "Form contains an unsupported widget or assessment; complete manually",
  profile_unsafe: "Fix profile directory permissions (must be mode 0700 and inside data directory)",
  profile_busy: "Browser profile is locked by another process; wait or close the browser",
  board_cap: "Daily board limit reached; further submissions deferred until tomorrow",
};

export function formatReason(reason: string): string {
  return REASON_LABELS[reason] || reason.replace(/_/g, " ");
}

export function formatBlockerHint(reason: string): string | null {
  return BLOCKER_HINTS[reason] || null;
}

export function localDate(value: string) {
  const d = new Date(
    /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z",
  );
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
