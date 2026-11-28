# Phase 4 employer sources

Checked **2026-11-08 (Asia/Muscat)**. **32 unique employer research targets: 9 automated API board candidates (3 enabled, 6 disabled) and 23 manual inventory entries.** This is employer coverage, not 32 live feeds or vacancies. Cisco/Splunk and Amazon/AWS each count once. Global vendors are prospects for UAE or location-qualified remote searches; inclusion does not establish that they currently accept UAE-based remote applicants.

No current paid, eligible cybersecurity internship is asserted. Employer identity, careers pages, board tokens, successful API responses, and vacancy eligibility are separate evidence levels. Each listing still needs checks for security scope, internship/junior level, location, remote country restrictions, nationality, work authorization, enrolment, dates and explicit compensation. Unknown pay must not satisfy the paid-only preference.

## API board evidence

All API probes below were made with Python urllib HTTPS GET on the checked date. Sandbox DNS failed; an approved outside-sandbox run reached the APIs. Success required HTTP 200 and parsed JSON with the expected postings array. Counts are observations, not guarantees of freshness, security relevance or eligibility. Raw HTTP 200 verifies endpoint transport/schema only; operational readiness additionally requires the live connector’s robots policy, payload bounds and persistence checks. Visa and Bosch are disabled because the live connector reports robots DENIES for both endpoints, despite the earlier raw API successes. Do not bypass those denials. Zero results also do not prove a token remains the active corporate hiring channel.

| Employer | Provider / exact token | Default | Official identity evidence | API observation |
|---|---|---|---|---|
| Cloudflare | `greenhouse` / `cloudflare` | enabled | [Careers/hosted board](https://www.cloudflare.com/careers/) | [Endpoint](https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs?content=true): HTTP 200; jobs array: 464. Distributed roles are country-specific; Middle East/Africa presence on careers page. |
| Sphere IT Consultants DWC LLC | `greenhouse` / `sphereit` | enabled | [Careers/hosted board](https://job-boards.greenhouse.io/sphereit) | [Endpoint](https://boards-api.greenhouse.io/v1/boards/sphereit/jobs?content=true): HTTP 200; jobs array: 13. Official hosted board names UAE employer and Dubai roles including identity governance. Not the similarly named UK IT support business. |
| Capital.com | `lever` / `capital` | enabled | [Careers/hosted board](https://jobs.lever.co/capital) | [Endpoint](https://api.lever.co/v0/postings/capital?mode=json): HTTP 200; postings array: 51. Corporate careers page confirms Dubai office; board includes security and IT compliance teams. |
| Easygenerator | `ashby` / `easygenerator` | disabled | [Careers/hosted board](https://jobs.ashbyhq.com/easygenerator) | [Endpoint](https://api.ashbyhq.com/posting-api/job-board/easygenerator): HTTP 403; public API not verified. Hosted board title confirms token; corporate careers page has Dubai and privacy/security roles. |
| TENEX.AI | `ashby` / `tenex` | disabled | [Careers/hosted board](https://jobs.ashbyhq.com/tenex) | [Endpoint](https://api.ashbyhq.com/posting-api/job-board/tenex): HTTP 403; public API not verified. MDR employer; observed remote listing specifies USA, not worldwide. Not tenex.co. |
| Options Technology | `ashby` / `options-it` | disabled | [Careers/hosted board](https://jobs.ashbyhq.com/options-it) | [Endpoint](https://api.ashbyhq.com/posting-api/job-board/options-it): HTTP 403; public API not verified. Hosted board title confirms token. Managed security employer; UAE/remote location suitability needs listing review. |
| Checkout.com | `ashby` / `checkout.com` | disabled | [Careers/hosted board](https://jobs.ashbyhq.com/checkout.com) | [Endpoint](https://api.ashbyhq.com/posting-api/job-board/checkout.com): HTTP 403; public API not verified. Preserve literal dot in token; strict connector validation may reject it. Do not substitute checkoutcom or checkout-com. |
| Visa | `smartrecruiters` / `Visa` | disabled | [Careers/hosted board](https://careers.smartrecruiters.com/Visa) | [Endpoint](https://api.smartrecruiters.com/v1/companies/Visa/postings?limit=1): HTTP 200; content array empty; totalFound 0. Live connector robots DENIES; disabled. Board identity verified; no current listings established. |
| Bosch | `smartrecruiters` / `BoschGroup` | disabled | [Careers/hosted board](https://careers.smartrecruiters.com/BoschGroup) | [Endpoint](https://api.smartrecruiters.com/v1/companies/BoschGroup/postings?limit=1): HTTP 200; content array: 1 with limit=1; totalFound 5068. Live connector robots DENIES; disabled. Hosted board redirects to corporate career portal. Global engineering/security prospect; filter geography and role. |

SmartRecruiters remains disabled under the current robots policy. The following query plan applies only if policy later permits fetching. The earlier raw SmartRecruiters probe used `limit=1`; ingestion must paginate rather than treating the sample as the full board. For discovery, query/filter posting summaries for cybersecurity internship titles before requesting any posting detail: require both a security signal (for example cybersecurity, cyber security, information security, SOC, or application security) and an internship signal (intern, internship, or placement). Use provider search filters where supported and verify their semantics; otherwise filter titles locally across paginated summaries. Fetch detail only for matching titles, then apply location, pay and eligibility checks. Do not fetch thousands of Bosch posting details merely to discover candidates; broader graduate/junior searches should be separate explicit search passes. Greenhouse and Lever counts cover all roles returned, without eligibility filtering. HTTP 403 on Ashby does not establish that the employer board is invalid; the API was inaccessible from this environment, so these candidates remain disabled. The web tool could read their hosted board titles, but JavaScript shells are not successful public API verification.

### Live connector status (2026-11-08)

All three enabled feeds completed through the policy-aware connectors: Cloudflare **464**, Sphere IT **13**, Capital.com **51** postings. The combined **528 raw postings** produce **512 unique stored jobs** after role/company/location and URL deduplication. **Zero passed the current profile filters**. A repeat scan created zero jobs, counted 528 duplicates and returned no errors. Reports are local in `data/discovery-phase4-final.json` and `data/discovery-cloudflare.json`.

Cloudflare's complete response exceeded the original 8 MB body bound; a bounded **32 MiB** limit accommodates the feed. Visa and Bosch remain disabled because the connector's robots check denied reads; the four Ashby candidates remain disabled after HTTP 403. Their connector code is covered by mock-response tests, not a successful live scan in this environment.

Two unmodified postings per successful Sphere IT/Capital.com API response were saved as regression fixtures under `backend/tests/fixtures/ats/`; only the outer posting lists were shortened. The fixture jobs are public examples and are not represented as suitable internships.

## Manual employer inventory

Every row below was checked with the web tool on **2026-11-08**. `[[employers]]` uses `method = "manual"`; these entries are research bookmarks and must not be passed to API connectors or counted as enabled feeds. No guessed ATS tokens are stored. Official career pages establish research destinations; sector relevance is a search rationale, not a vacancy claim.

| Employer | Official careers evidence | Research rationale / limits |
|---|---|---|
| Help AG | [Careers](https://www.helpag.com/careers/) | UAE cybersecurity services; national talent programmes have specific nationality conditions; no general eligibility inferred. |
| CPX | [Careers](https://www.cpx.net/careers/) | UAE cybersecurity services, SOC, GRC and offensive security. |
| Etihad Airways | [Careers](https://careers.etihad.com/) | UAE aviation employer; internal IT/security research prospect. Official site links SmartRecruiters, but no company token recorded without API verification. |
| du | [Careers](https://www.du.ae/about-us/careers) | UAE telecom/internal security research prospect; web tool returned no readable body. |
| Emirates NBD | [Careers](https://www.emiratesnbd.com/en/careers) | UAE banking and technology/security research prospect; official page links Oracle careers. |
| First Abu Dhabi Bank | [Careers](https://www.bankfab.com/en-ae/about-fab/careers) | UAE banking/internal security research prospect; no ATS identifier inferred. |
| Mashreq | [Careers](https://www.mashreq.com/en/uae/about-us/careers/) | UAE banking/internal security research prospect; careers page is partly JavaScript rendered. |
| Fortinet | [Careers](https://www.fortinet.com/corporate/careers) | Global network/security vendor; research UAE or location-qualified remote opportunities. |
| CrowdStrike | [Careers](https://www.crowdstrike.com/en-us/careers/) | Global endpoint/cloud security vendor; research UAE or location-qualified remote opportunities. |
| SentinelOne | [Careers](https://www.sentinelone.com/careers/) | Global endpoint/SOC security vendor; research UAE or location-qualified remote opportunities. |
| Zscaler | [Careers](https://www.zscaler.com/careers) | Global cloud/zero-trust security vendor; research UAE or location-qualified remote opportunities. |
| Trend Micro | [Careers](https://www.trendmicro.com/en_us/about/careers.html) | Global cybersecurity vendor; research UAE or location-qualified remote opportunities. |
| Check Point | [Careers](https://www.checkpoint.com/careers/) | Global cybersecurity vendor; research UAE or location-qualified remote opportunities. |
| Cisco (including Splunk) | [Careers](https://careers.cisco.com/global/en/splunk) | Security, networking and SIEM research prospect; Splunk careers redirected here. Counted once with parent Cisco. |
| Microsoft | [Careers](https://careers.microsoft.com/) | Cloud/security research prospect; corporate security evidence: https://www.microsoft.com/en-us/security ; location and work authorization require individual listing review. |
| Amazon / AWS | [Careers](https://www.amazon.jobs/en/) | Cloud/internal security research prospect; use location and security search filters; no worldwide remote eligibility inferred. |
| IBM | [Careers](https://www.ibm.com/careers) | Technology/security research prospect; entry-level programmes described, but no current UAE security internship established. |
| Accenture | [Careers](https://www.accenture.com/ae-en/careers) | UAE careers page explicitly includes cybersecurity services; vacancy suitability unverified. |
| PwC Middle East | [Careers](https://www.pwc.com/m1/en/careers.html) | Regional consulting/technology risk research prospect; inspect UAE cyber listings individually. |
| EY MENA | [Careers](https://www.ey.com/en_ae/careers) | Regional consulting/technology risk research prospect; inspect UAE cyber listings individually. |
| Sophos | [Careers](https://www.sophos.com/en-us/company/careers) | Global endpoint/MDR security vendor; research UAE or location-qualified remote opportunities. |
| Tenable | [Careers](https://www.tenable.com/careers) | Global vulnerability/exposure management vendor; research UAE or location-qualified remote opportunities. |
| Rapid7 | [Careers](https://careers.rapid7.com/) | Global vulnerability/MDR/SIEM vendor; research UAE or location-qualified remote opportunities. |

Help AG’s [national talent page](https://www.helpag.com/join-our-talent-community/) discusses Emirati/Saudi pathways and an internship programme; that is not proof of an open paid internship or this applicant’s eligibility. du returned a page title but no readable body; its listings were not inspected. Mashreq and Microsoft include JavaScript-driven elements. Other readable careers pages also do not constitute a complete listing audit.

## Maintenance and consumption

`[[sources]]` has only `name`, `provider`, `token`, `enabled`, and `evidence_url`; dated probe details are comments and this document. `[[employers]]` has `name`, `method`, `careers_url`, `evidence_url`, `checked_date`, and `notes`. Load the two arrays separately and ignore manual inventory during automated discovery. The four provider names follow the planned public APIs in `ARCHITECTURE.md`; configuration does not demonstrate runtime connector readiness.

Before enabling a disabled candidate, confirm employer identity, permitted robots policy, parsed provider JSON, supported token validation and successful bounded connector execution. A raw endpoint probe alone is insufficient. Recheck existing enabled boards periodically, including whether an empty hosted board still represents the active hiring channel. Respect the project’s robots, rate limits and fetching policy; endpoint reachability alone does not establish those checks have passed. No applications or employer contact were made.

## Temporary connector samples

Fresh HTTP 200 JSON samples captured on 2026-11-08 are in `/tmp/phase4-source-snapshots/`: `cloudflare.json`, `sphereit.json`, `capital.json`, `Visa.json`, and `BoschGroup.json`. `manifest.json` records exact request URLs, status, received and saved counts, and whether the response was sampled. Greenhouse samples retain the response envelope and one unchanged posting, so envelope totals may exceed the saved array length. Lever requested one posting; SmartRecruiters requested `limit=1` and retains its original response (Visa is empty). These are summary/list samples, not SmartRecruiters detail fixtures or evidence of internship suitability. Files under `/tmp` are ephemeral and are not repository fixtures.

**Recorded-fixture coverage:** Greenhouse Sphere IT and Lever Capital.com samples are installed in `backend/tests/fixtures/ats/` and exercised by `test_recorded_sources.py`. Ashby and SmartRecruiters remain covered by mock payloads. Historical SmartRecruiters samples do not override the subsequent robots denial.

## 2026-11-27 Update: Source Re-probe and UAE Employer Expansion

Checked **2026-11-27**. Evaluated existing sources and expanded employer coverage with UAE-located roles across supported ATS providers (Greenhouse, Lever, Ashby, SmartRecruiters).

### Re-probed Existing Sources

- **Enabled Sources (3/3 re-verified):**
  - Cloudflare (`greenhouse`/`cloudflare`): OK (533 total jobs, 0 in UAE).
  - Sphere IT Consultants DWC LLC (`greenhouse`/`sphereit`): OK (14 total jobs, 8 in UAE).
  - Capital.com (`lever`/`capital`): OK (36 total jobs, 7 in UAE).
- **Disabled Sources (6/6 still disabled):**
  - Easygenerator (`ashby`/`easygenerator`): HTTP 401 on `api.ashbyhq.com/robots.txt`; remains disabled.
  - TENEX.AI (`ashby`/`tenex`): HTTP 401 on `api.ashbyhq.com/robots.txt`; remains disabled.
  - Options Technology (`ashby`/`options-it`): HTTP 401 on `api.ashbyhq.com/robots.txt`; remains disabled.
  - Checkout.com (`ashby`/`checkout.com`): HTTP 401 on `api.ashbyhq.com/robots.txt`; remains disabled.
  - Visa (`smartrecruiters`/`Visa`): robots.txt disallows `*` on `api.smartrecruiters.com`; remains disabled.
  - Bosch (`smartrecruiters`/`BoschGroup`): robots.txt disallows `*` on `api.smartrecruiters.com`; remains disabled.

### Newly Added and Enabled Sources (18 added)

All 18 added employers passed public API probes via `discovery.py` (enforcing robots.txt and JSON schemas) and have >= 1 job with a UAE location (Dubai, Abu Dhabi, Sharjah, United Arab Emirates).

| Employer | Provider / Token | Hosted Board Evidence URL | Probe Observation | UAE Jobs | Status |
|---|---|---|---|---|---|
| Careem | `greenhouse` / `careem` | https://job-boards.greenhouse.io/careem | HTTP 200; 9 postings | 5 | enabled |
| Tamara | `greenhouse` / `tamara` | https://job-boards.greenhouse.io/tamara | HTTP 200; 37 postings | 10 | enabled |
| Bybit | `greenhouse` / `bybit` | https://job-boards.greenhouse.io/bybit | HTTP 200; 165 postings | 59 | enabled |
| OKX | `greenhouse` / `okx` | https://job-boards.greenhouse.io/okx | HTTP 200; 387 postings | 2 | enabled |
| Binance | `greenhouse` / `binance` | https://job-boards.greenhouse.io/binance | HTTP 200; 223 postings | 52 | enabled |
| Deliveroo | `greenhouse` / `deliveroo` | https://job-boards.greenhouse.io/deliveroo | HTTP 200; 197 postings | 15 | enabled |
| Cobblestone Energy | `greenhouse` / `cobblestoneenergy` | https://job-boards.greenhouse.io/cobblestoneenergy | HTTP 200; 2 postings | 2 | enabled |
| Jensen Hughes | `greenhouse` / `jensenhughes` | https://job-boards.greenhouse.io/jensenhughes | HTTP 200; 172 postings | 6 | enabled |
| Recorded Future | `greenhouse` / `recordedfuture` | https://job-boards.greenhouse.io/recordedfuture | HTTP 200; 57 postings | 1 | enabled |
| Cato Networks | `greenhouse` / `catonetworks` | https://job-boards.greenhouse.io/catonetworks | HTTP 200; 117 postings | 1 | enabled |
| GitLab | `greenhouse` / `gitlab` | https://job-boards.greenhouse.io/gitlab | HTTP 200; 243 postings | 2 | enabled |
| Datadog | `greenhouse` / `datadog` | https://job-boards.greenhouse.io/datadog | HTTP 200; 390 postings | 1 | enabled |
| MongoDB | `greenhouse` / `mongodb` | https://job-boards.greenhouse.io/mongodb | HTTP 200; 424 postings | 3 | enabled |
| Netskope | `greenhouse` / `netskope` | https://job-boards.greenhouse.io/netskope | HTTP 200; 123 postings | 1 | enabled |
| Braze | `greenhouse` / `braze` | https://job-boards.greenhouse.io/braze | HTTP 200; 357 postings | 1 | enabled |
| Coinbase | `greenhouse` / `coinbase` | https://job-boards.greenhouse.io/coinbase | HTTP 200; 256 postings | 3 | enabled |
| Bitpanda | `greenhouse` / `bitpanda` | https://job-boards.greenhouse.io/bitpanda | HTTP 200; 36 postings | 1 | enabled |
| Animoca Brands | `lever` / `animocabrands` | https://jobs.lever.co/animocabrands | HTTP 200; 12 postings | 1 | enabled |

### Inventory Totals

- Automated API board candidates: **27** (21 enabled, 6 disabled).
- Manual employer inventory: **23** (unchanged).
- Total employer research targets: **50 unique employers**.
