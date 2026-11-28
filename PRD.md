# PRD — Internship Agent

Status: **Draft for approval** · Date: 2026-11-08

## 1. Problem

Finding cybersecurity internships in the UAE takes hours of searching across LinkedIn, Bayt, GulfTalent, company career pages and university listings. Each application then needs its own tailored CV and cover letter, and much of the time goes into repetitive form filling. Generic AI tools make this faster but tend to invent experience, and fabricated claims get candidates rejected.

## 2. Goal

A local-first personal agent that finds relevant internships, explains how well each one fits, produces a **truthful** tailored CV and cover letter, pre-fills supported application forms, and tracks every application. Submission runs in **auto mode** (the user's choice): it's automatic when every safety check passes, and goes to human review otherwise. The AI runs on the user's existing Claude Code and Codex subscriptions. **No API keys are needed.**

Non-goals:
- Mass-applying.
- Bypassing CAPTCHAs, logins or anti-bot protections.
- Scraping sites whose terms forbid it.
- Predicting hiring probability.
- Multiple users or cloud hosting.

## 3. User

One user: a BCS (Cyber Security) student at a university in Dubai with no professional work experience yet. Strengths are coursework, lab pentesting (OWASP Juice Shop), Linux administration and C/C++/Python. Comfortable with a CLI and a local web dashboard. Application email: set in the user's own Resume facts (not stored in the repo).

## 4. Targets (configurable in Settings)

- **Roles:** Cybersecurity, SOC Analyst, Information Security, Penetration Testing, Network Security, Security Engineer, Cloud Security, GRC / IT Risk — intern or genuine entry level only.
- **Locations:** Dubai, Abu Dhabi, other emirates, and remote roles that accept UAE-based students.
- **Excluded:** roles requiring more than 1 year of professional experience, senior or lead titles, and nationality-restricted roles. When the user's nationality is set in settings, "UAE Nationals only", "Emiratis only", Emiratisation-only and "GCC nationals only" postings are filtered out, with that as the reason. Security-clearance roles requiring UAE citizenship are filtered too.

## 5. Functional requirements

| ID | Requirement | Priority |
|---|---|---|
| F1 | Upload a master CV (PDF/DOCX). Extract it into a structured profile, which the user reviews and confirms. Confirmed facts are the **only** source of truth. | MVP |
| F2 | Discover jobs from public ATS APIs (Greenhouse, Lever, Ashby, SmartRecruiters; Workday is best-effort) and from manual URL/paste intake. Optional web-search discovery through Antigravity. | MVP |
| F3 | Capture title, company, location, description, required skills, eligibility, deadline, apply URL, source and date discovered. Deduplicate across sources. | MVP |
| F4 | Pre-filter without AI (seniority, years of experience, location) → `filtered`, with a stated reason. | MVP |
| F5 | Match each job: a 0–100 score with configurable weights, matched and missing skills, relevant projects, eligibility, priority and reasoning. Labelled "fit score, not hiring probability". | MVP |
| F6 | Tailored CV per job: reordered, rewritten, with ATS keywords only where profile facts back them. Exported as DOCX and PDF, saved per company and role, with a change summary. | MVP |
| F7 | A fact-check gate on every generated document. Any claim that doesn't trace to a confirmed fact blocks the document with "Needs your review". | MVP |
| F8 | Cover letter per job: ≤ 300 words, specific to the company, no AI clichés, and checked by the same gate. | MVP |
| F9 | Browser assistant (Playwright): open the form, map fields, fill verified data, upload documents, draft screening answers, flag missing or ambiguous fields, take a preview screenshot, **wait for approval**, submit, and record the result. | MVP |
| F10 | Legal, visa, work-authorization, demographic, salary and eligibility questions are filled **only** from the user's own verified answers. Otherwise they're left blank and flagged. | MVP |
| F11 | Tracker with the §6 states, duplicate-application prevention, notes and follow-up dates. | MVP |
| F12 | Follow-up assistant: drafts messages and shows reminders. There is no send path. | MVP |
| F13 | Dashboard: Overview, Discovery, Matches, Resume Builder, Review Queue, Tracker, Analytics, Settings. Filters by location, role, company, status and score. | MVP |
| F14 | AI runs through subscription-backed CLIs (`claude -p`, `codex exec`), with Ollama as a local fallback. An optional API-key provider can be switched on in config. | MVP |
| F15 | Session mode: AI tasks queue in the app, and an interactive Claude Code session completes them through the CLI. | MVP |
| F16 | A CLI over the backend, generated with CLI-Anything (`--json`), used by session mode and by other agents. | MVP |
| F17 | **Auto-submit mode** (the user's chosen default): Playwright fills, screenshots and submits on its own when every auto-submit check passes (SECURITY.md §3). Anything that fails a check goes to the Review Queue instead. | MVP |
| F19 | **Run report**: an Excel file (`reports/applications-YYYY-MM-DD.xlsx`) after every apply run, also downloadable from the dashboard. Sheets: Submitted, Needs Review, Skipped. Columns: company, role, location, source, score, date, CV file, cover letter file, apply URL, screenshot, reason. | MVP |
| F18 | Ingest job-alert emails (Gmail, read-only). | Later |
| F20 | **Job-board automation**, chosen by the user, who accepts each site's ToS risk. **LinkedIn → Claude in Chrome session mode**: in a Claude Code session, Claude drives the user's real Chrome to search and Easy-Apply to a batch the user approves once. **Indeed, Bayt, GulfTalent → Playwright adapters** in the backend: logged-in persistent browser profile (the user logs in by hand), search plus apply, in the same auto mode as the ATS adapters. All use the app's fact-checked documents and verified answers, at most 15 applications per board per day, CAPTCHAs, logins and account creation handed to the user, no anti-detection; results go to the tracker and the Excel report. | MVP |

## 6. Application states

`Discovered → Evaluated → CV Prepared → Ready for Review → Approved → Submitted → Interview → Offer`

- `Rejected` is reachable from `Submitted` and `Interview`.
- Any edit after approval moves the application back to `Ready for Review` and voids the approval.

## 7. Dashboard metrics

- Jobs discovered.
- Qualified opportunities (score ≥ threshold and eligible).
- Applications prepared.
- Applications submitted.
- Interviews.
- Response rate (responses ÷ submitted).
- Median time from discovery to submission.
- AI calls this week and their failure rate.

## 8. Definition of done (MVP)

1. Upload the master CV, then review and confirm the profile.
2. Configure roles and locations.
3. Run discovery and see deduplicated, pre-filtered listings.
4. Read match explanations.
5. Generate a tailored CV (DOCX + PDF) that passes the fact-check.
6. Generate a cover letter.
7. Review the full application in the Review Queue.
8. Autofill the **mock portal** with Playwright, and one real Greenhouse or Lever form, stopping before submit.
9. Auto-submit (mock portal), with failing cases routed to review; then download the Excel run report.
10. See the result in the Tracker and Analytics.

The system recovers safely from network errors, AI-call errors and timeouts, changed forms and a crashed browser.

## 9. Constraints

- Arch Linux, Ryzen 9, 14 GiB usable RAM, RTX 4050 with 6 GB VRAM. No Docker.
- Single user, bound to 127.0.0.1.
- AI usage counts against the user's Claude Code limit, so the design minimises AI calls: deterministic pre-filtering, and AI only for jobs that pass it.
- Every external submission or message needs explicit human approval.
