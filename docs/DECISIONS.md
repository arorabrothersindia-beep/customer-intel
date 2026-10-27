# Phase 0: PRD review and decisions

Source: [PRD.md](PRD.md) (Oct 23, 2026). Decisions below resolve gaps with defaults; change any by editing this file.

## Scope (R1 internal MVP)

1. Lead uploads an XLSX/CSV customer list; records are cleaned, deduped and scored for data quality.
2. Each researchable customer gets a confirmed website, then verified public business social profiles (website-first, never phone/email lookup).
3. Public posts and pages are captured immutably and analyzed into a business profile, with every claim tied to verbatim evidence.
4. Verified claims feed up to 5 ranked opportunities against the product profile and a pitch; exported as PDF/DOCX and batch XLSX/CSV.
5. Runs as background batches with budget caps, PII vault, suppression/deletion, audit log, admin console. Single tenant, tenant-ready.

## Gaps and contradictions, resolved

| # | Issue | Default |
|---|---|---|
| D1 | Posts per profile: FR-10 says up to 30; collection strategy and cost model say 12 | Fetch 12 by default; configurable, hard cap 30 |
| D2 | "tenant_id on every business table" but social_accounts, social_posts, claims, evidence, opportunities, reports, feedback, llm/provider_calls, data_quality_issues list none | Add tenant_id to all of them |
| D3 | Batch API (up to 24 h latency) vs median 3 min per customer | Sync API for single/interactive runs; Batch API only for overnight batches |
| D4 | Haiku 5.5 and Sonnet 5.5 think adaptively by default; thinking is billed as output. Sonnet's default effort is high, which can blow the Rs 2-4 LLM line | Effort `low` for extraction/verification, `medium` for pitch; cap max_tokens; cost gate measured on first 100 runs |
| D5 | Duplicate detection (FR-4) and suppression need email/phone matching, but those are encrypted | Keyed HMAC blind indexes (email_bidx, phone_bidx) in customer_pii; suppression stores the same HMAC |
| D6 | "No contact data to LLM/provider" needs enforcement, not convention | Workers receive a PII-free `ResearchInput` type only; a test captures every outbound LLM/provider/HTTP payload and fails on any vault value |
| D7 | Standing SaaS defaults vs PRD | PRD wins: admin-created users only, no OAuth or self-signup in R1; argon2id; admin TOTP before any internet exposure. Billing deferred to R4; llm_calls/provider_calls are the metering hook. RLS deferred; tenant scoping enforced in the query layer from day one |
| D8 | WeasyPrint needs GTK/Pango; painful on Windows | PDF rendering runs in the Docker image; native Windows dev covers everything else |
| D9 | Hostinger plan RAM unknown; Postgres + workers + Chromium need about 4 GB | Assume 4 GB minimum; Playwright pool size 1 by default |
| D10 | Web UI is server-rendered (Jinja/HTMX) but SaaS defaults ask for a versioned OpenAPI | HTML pages for humans; JSON under `/api/v1` for batch status, exports and integrations, auto-documented by FastAPI |
| D11 | Queue choice | Postgres table with `SELECT ... FOR UPDATE SKIP LOCKED`; separate worker process; one job per customer step chain, resumable per step |
| D12 | LLM router "provider-agnostic" | Interface is provider-agnostic; R1 ships the Anthropic adapter (claude-haiku-5-5 cheap tier, claude-sonnet-5-5 pitch tier) plus a stub for Ollama/local mode |
| D13 | Search adapter off by default | Records with no URL and only free-mail go to the review queue with a "need website" fix suggestion |
| D14 | Python version | 3.13 locally and in Docker; dependencies locked with uv |
| D15 | Budget cap is checked before each step, not mid-step | A step already running finishes; spend can exceed the cap by at most one step's cost. Keep step costs small (one LLM call or one provider fetch per step) |
| D16 | Some networks (DNS64/NAT64) return 64:ff9b::/96 addresses for every IPv4 host | The SSRF guard judges the embedded IPv4 address instead of blocking the prefix; local-use NAT64 (64:ff9b:1::/48) stays blocked |
| D17 | trafilatura/lxml are native and untested under Smart App Control | Website text extraction uses the stdlib HTML parser for now (title, meta, JSON-LD, visible text, links); revisit with trafilatura inside Docker if extraction quality falls short in M5 |
| D19 | FR-8 lists bio/domain-in-bio, profile name/location and public contact fields as match signals, but reading a profile needs a platform call (M4) | M3 scores from website evidence only (link-back 0.5, sameAs +0.2 or own placement +0.15, multi-page +0.05, handle similarity up to +0.2). M4 adds metadata signals during the activity check. Phone/address matching will compare HMAC blind indexes of the profile's public fields with the vault's, so workers still never decrypt contact data |
| D20 | A body-text link (press mention) or designer credit would otherwise make the customer's own footer profile look ambiguous | Only profiles placed where a site lists its own accounts compete; credits ("Website designed by ...") are rejected; personal accounts never compete |
| D21 | PRD wants later refreshes to fetch only new posts, but FR-22 needs deleted posts detected | Refresh fetches the latest N posts again (Rs 0.05 at the cheap actor's price) and treats stored posts inside that window that no longer appear as removed. Incremental "since" fetches can come with scheduled refresh (R2) |
| D22 | Provider actors are chosen in the bake-off; their output field names are not known yet | Actors and inputs are configuration; mapping tries common field names (listed in app/sources/provider.py). Fixtures are modeled on provider docs, not live output: verify the mapping against real responses before trusting collected data |
| D23 | YouTube legacy /c/ URLs need search.list (100 quota units) to resolve | Not resolved automatically; the report gap asks for the channel's @handle or /channel/ URL, which a lead can add in the review queue |
| D24 | Blank optional settings in .env ("PROVIDER_PRIMARY=") crashed startup | Settings ignore empty values, so a blank source is simply off |
| D25 | Router fallback | Cheap tier first; on invalid JSON, truncation, refusal or retryable API error, one retry on Sonnet 5.5. Auth errors stop immediately. Each attempt is billed and logged |
| D26 | "Verbatim" quote check | Exact substring after normalizing Unicode (NFKC), curly quotes/dashes/no-break spaces, whitespace and case; at least 10 characters. Done in code, independent of the model |
| D27 | Verification outcomes | supported -> verified, partial -> inferred, unsupported or unchecked -> unverified. If the verification call fails, extracted claims are kept as unverified (auditable, never pitched) rather than discarded |
| D28 | Sensitive-trait filter | Regex over claim text after removing the customer's own name; over-blocks by design (a dropped claim is a gap; a kept one is a privacy breach). Known gap: a claim repeating a word from the company name about a person ("Jain Jewellers' owner is Jain") passes; the prompt forbids such claims and the audit gate checks |
| D29 | Batch API (50% off) for overnight runs | Not wired yet: the sync path is needed for interactive runs and testing. Add Batch for overnight batches once live latency and volume are measured |
| D30 | Images are read by URL (Anthropic fetches the thumbnail); nothing is downloaded or stored | CDN URLs can expire or block fetches; failures become an "Images could not be analyzed" gap |
| D31 | Opportunities and pitch as separate calls would cost about Rs 6 per customer on the stronger tier | One Sonnet 5.5 call writes summary, opportunities and pitch (~Rs 3); code validation applies the same rules to each part |
| D32 | "Every factual sentence tagged to claim IDs" cannot be judged reliably in code | The model marks each sentence factual or not; factual sentences without a verified claim are dropped. Questions/offers may cite none. The audit gate checks the model's honesty about this flag |
| D33 | PDF/DOCX storage | Rendered on download from the report record, not stored: one source of truth, nothing extra to retain or delete |
| D34 | WeasyPrint on Windows dev | PDF download returns 503 "runs in the Docker deployment" on the Windows dev machine; the Docker image carries Pango/HarfBuzz/DejaVu and renders it |
| D35 | Retention vs evidence: deleting an old post or page would orphan claims citing it | Past their period, posts and pages lose text and raw payload but keep link, date and hash; claims (with their copied quotes) follow the 12-month report period |
| D36 | Erasure keeps cost ledgers (llm_calls, provider_calls) and audit entries | They hold no personal data; the customer link is set to NULL. Spend history stays correct |
| D37 | Opt-out matching | Same normalization as import, then HMAC: email, phone, business domain, company key. Suppression on erasure is on by default, so a re-upload of the same list cannot bring the customer back |
| D38 | Email validation rejects special-use domains (.test, .local, .invalid) | Kept: such addresses are not real customers. Tests use real-format domains where an email must validate |
| D39 | Admin 2FA: which factor, and how to recover | TOTP (RFC 6238, stdlib) + 10 single-use recovery codes (SHA-256). Secret encrypted with the vault key bound to tenant/user. Admins forced to enroll (`REQUIRE_ADMIN_2FA`); password-only sessions are pending for 5 min and grant nothing. Lost device: another admin resets, or `app.cli reset-2fa`. Wrong codes count toward the login rate limit |
| D40 | Request rate limits: where counters live | In-process sliding window per client IP (600 req/min, 60 writes/min, configurable); /healthz exempt. R1 runs one web process; move counters to Postgres/Redis before running several replicas. Run behind a proxy with `--proxy-headers` and `FORWARDED_ALLOW_IPS` set so the real client IP is used. API schema/docs hidden in prod |
| D41 | Observability without a new vendor | Postgres holds it: `run_steps` (per-customer step trace: timing, cost, outcome, exception type only), worker heartbeats, deduplicated `alerts`. Worker checks rules every 60 s (3+ failures in 5 min, and 50%+ error rate for source/model calls) so alerts land in about 2 min; log at ERROR plus optional Slack-compatible `ALERT_WEBHOOK_URL`. `/healthz/worker` returns 503 with no live worker, for an external uptime monitor. Admin Health page and per-run trace |
| D42 | SI-4/SI-5 mechanics | SI-4 samples 5% of collected accounts by stable hash (about 5% of posts, since each account carries ~12) and re-fetches posts through the next enabled adapter in the chain; compares caption, date (24 h tolerance) and engagement (flag only >50% and >20 apart). One source switched on = audit recorded as skipped and shown on Health. Any mismatch in 24 h alerts. SI-5 samples 20 live posts/hour; 404/410 marks the post removed (same as a refresh miss), robots/login walls are inconclusive. Hourly, in the worker; `app.cli integrity` runs it on demand |
| D43 | Hosting shape | One VPS, Docker Compose, Caddy for Let's Encrypt HTTPS (PRD). Only Caddy publishes ports; app/worker containers read-only, no capabilities, no-new-privileges; logs rotate 5 × 10 MB. Migrations run as a one-shot `migrate` service that app and worker wait on |
| D44 | Backups | restic (client-side AES-256, dedup, any backend: B2/S3/SFTP) of a `pg_dump` plus a row-count manifest from the same exported snapshot. Daily, 14/8/12 retention, pre-deploy backup, weekly automatic restore into a scratch DB checked against the manifest, dead-man's-switch ping. Secrets (PII keys, restic password) are NOT in the backups: they live in `.env` and the password manager, so one leaked secret never unlocks both |
| D45 | Shipping without a Git host | `deploy.ps1` uploads `git archive HEAD` over SSH and runs `deploy.sh`; releases kept side by side for code rollback. Works today with no GitHub remote; switch to pulling from GitHub/CI later without changing the server layout |
| D46 | UI redesign stack | Apple-inspired design system in plain CSS/JS served from `/static` (no build step, no CDN, CSP unchanged: scripts only from self). System font (SF Pro on Mac, Segoe UI Variable on Windows), grey canvas + white tiles, one blue for actions. Every page works without JavaScript; JS only adds drag-and-drop upload, menus, confirmations, table search and copy. Stays on FastAPI/Jinja (ui-lab remains a sandbox). PDF/Word exports keep their own print template |
| D47 | UI audit with ui-ux-pro-max 2.15 | Kept the Apple direction (the skill also recommends minimal/Swiss, light mode, sparing motion); declined its Plus Jakarta Sans and orange CTA, which contradict the brief and would need Google Fonts through the CSP. Applied its WCAG 2.2 checks: all text 4.5:1+ (grey-3 now icons only; green/blue badge text darkened), 24px+ targets, no hover-only controls, errors take focus, no double submits, success messages after saves, live progress instead of full-page refresh, confirm on merge, shorter entrance motion |
| D48 | Worker on a Smart App Control PC | Windows began blocking the Anthropic SDK's compiled `jiter` helper (2026-10-27). The worker now imports the SDK only when `ANTHROPIC_API_KEY` is set, and logs the fix if the import is blocked. On this PC, once a key is added, run the worker in Docker (`docker compose up -d worker`); production already runs everything in Linux containers |
| D49 | Audit "Now" fixes | Pagination (100 per page) with server search, filters and sort replaces the silent 500-row cap; review queues page by 50 with a list filter. Branded error pages (JSON kept for machine callers) with a plain fallback. Password change and admin reset; any password someone else set must be replaced at next sign-in. Row menus are native popovers. Every action confirms itself through a `done=` code (never user data in the URL). Glossary in docs/GLOSSARY.md |
| D50 | Audit "Next" phase | One customers index across lists with the global search; bulk research, rewrite, export and erasure (admins) on up to 500 selected rows; retry failed. Leads fix company name, website, city and country in the app: the same cleaning and scoring as an upload reruns, a new website is resolved again, contact details stay in the vault. Review cards explain checks in words, return to the next card, and take J/K/A/R keys. Call brief: one phone screen per customer with a logged contact reveal and Previous/Next through the list. Admins change roles (never their own, never leaving no active admin) and set display names. Reports show their age, a newer product profile, and older versions with what changed. Opt-outs preview their effect before adding and can be removed with a logged reason |
| D18 | Website resolution weights (name 0.45, page text 0.20, domain 0.20, provenance 0.15, city +0.05) | Starting values; tune on the 30-customer test set before the M2 gate |

## Stack

FastAPI + Pydantic v2, SQLAlchemy 2.0 (sync, psycopg 3) + Alembic, Jinja2 + HTMX, PostgreSQL 17, Postgres-backed queue, httpx + trafilatura (+ Playwright fallback), pandas/openpyxl, phonenumbers, rapidfuzz, cryptography (AES-GCM via Fernet-style envelope), argon2-cffi, WeasyPrint, python-docx, Anthropic SDK. Docker Compose + Caddy. GitHub Actions: ruff, mypy, pytest (Postgres service), pip-audit.

## Owned by Finn (not code; PRD phase 0)

- 50-record sample and baseline completeness
- 30-customer frozen test set with hand-verified websites and profiles
- Meta business verification + Instagram/Facebook app review (week 1)
- API keys: Anthropic, YouTube Data API, scraping provider (bake-off candidates)
- Product profile content (catalog, segments, proof points)
- Legal review per region, DPIA, lawful-basis notes on existing records
- Customer count and value ranking
