# Phase 1: milestones

Each milestone is a shippable, testable slice. Status: TODO / WIP / DONE. Gates come from the PRD validation table.

## M0 Scaffold and toolchain (DONE except CI run)
Repo, uv lockfile, FastAPI app, settings from env, ruff/pyright/pytest, Dockerfile + Compose, CI workflow.
- [x] `ruff check`, `ruff format --check`, `pyright` (strict) pass
- [x] `pytest` passes; `/healthz` returns 200 from a running server
- [ ] CI workflow runs the same checks against a Postgres service (written; unverified until a GitHub remote exists)
- [x] Docker image builds; runs as non-root; `alembic current` reaches head inside the container
- [x] No secrets in repo; `.env.example` documents every setting; pip-audit clean

## M1 Auth, tenancy, intake and data quality (DONE)
Alembic baseline (11 tables), PII vault service, login, roles, upload/mapping/preview, cleaning, dedupe, quality score, needs-fixing export.
- [x] Migrations apply from empty DB and downgrade cleanly; `alembic check` reports no drift
- [x] Admin creates users; roles admin/lead/rep enforced server-side; login rate-limited; argon2id hashes
- [x] Every query on business tables is tenant-scoped (selects, get, joins, aggregates, bulk updates; no-tenant sessions fail closed; cross-tenant URLs 404)
- [x] 5,000-row upload: mapping, preview, saved templates, rejected rows with reasons (CSV 5,000 rows end to end in 7.7 s; XLSX covered by parser tests)
- [x] Phone to E.164 by country, email lowercase+validated, country ISO-normalized, company suffix stripping; unit tests cover US/UK/IN cases
- [x] Duplicates within file and against existing customers via email/phone blind index, domain, fuzzy name+city; merge only after review
- [x] Quality score 0-100 with issue codes and fix suggestions; needs-fixing export (formula-injection safe)
- [x] Contact fields encrypted at rest; plaintext never in logs, non-vault tables or exports (E2E test); every PII view audited

Not in M1, carried forward: admin TOTP and login-attempt pruning (Phase 3); OAuth deferred per DECISIONS D7.

## M2 Batch runner and website resolution (F4, F13, FR-6, FR-18)
Postgres job queue + worker, per-row status, pause/resume/cancel, retry, budget cap; safe crawler; website resolution with confidence and review queue.
- [x] Worker resumes a killed run from its last good step (lease expiry; step not repeated)
- [x] Pause/resume/cancel and batch budget cap stop work within one step (cap overshoot at most one step's cost, D15)
- [x] Failed steps retry with backoff, then fail with the exception type only (no page text in errors)
- [x] Crawler: robots.txt, blocks private/metadata IPs at connect time (DNS rebinding, NAT64, IPv4-mapped), redirect/size/time caps, gzip-bomb cap, per-domain rate limit; real HTTPS verified incl. bad-cert rejection
- [x] Website from URL or non-free-mail domain; name match confirms; < 0.8 confidence to review; parked domains rejected; unreachable sites become report gaps
- [x] Review queue: confirm / reject / enter URL; confirmed customers resume their run
- [x] Every migration applies over existing rows and downgrades (test)
- [ ] Gate: 90% correct websites on the resolvable part of the 30-customer test set (BLOCKED: needs Finn's hand-verified test set)

Status: DONE except the test-set gate.

## M3 Social discovery and verification (F5, FR-7..9, SI-6)
- [x] Links from JSON-LD sameAs, header/footer/social blocks, up to 2 contact/about pages, rel=me, embeds; never a platform query and never contact data in a request (E2E records every outbound URL)
- [x] Profile URL parser for Instagram, Facebook, YouTube, LinkedIn, X, TikTok; share buttons, posts, videos and platform pages ignored
- [x] Match score from website signals (D19): link-back from the confirmed site, placement, pages, handle vs company/domain; designer credits rejected; competing handles capped at review; auto-accept >= 0.85, review 0.5-0.85, reject < 0.5
- [ ] Bio/domain-in-bio, profile name/location and public contact fields: need profile metadata, moved to M4 adapters (D19)
- [x] Personal accounts (LinkedIn /in/) skipped and logged; review queue: accept / reject / add by URL; lead decisions survive reruns
- [ ] Gate: 95% of auto-accepted profiles correct on the test set (BLOCKED: needs Finn's test set)

Status: DONE except metadata signals (M4) and the test-set gate.

## M4 Source adapters and capture (F6, F14 sources, FR-10, FR-22, SI-1, SI-2)
- [x] One adapter interface; YouTube Data API adapter (quota-aware, key in header); Apify-style provider adapter (token in header, configurable actors); official IG/FB adapters stubbed; per-platform switches via SOURCES_<PLATFORM> (admin console switches: M7)
- [x] Activity check before paid fetch (private, personal, empty, inactive stop early); 12 posts default, cap 30; fallback on retryable errors only; adapter crashes treated as unavailable; failures become report gaps, never run failures
- [x] Raw payload stored with SHA-256, fetch time, permalink and adapter version; first capture immutable; items without id/permalink/timestamp dropped and counted (SI-1, SI-2)
- [x] 30-day cache; manual refresh per customer; posts missing from a refreshed window lose excerpt and raw item (FR-22)
- [x] provider_calls logged for every call (ok and failed) with results, units, cost, latency; run cost includes collection; per-customer Rs 15 cap checked before each paid call (FR-21 per-customer part)
- [x] No contact data in any outbound byte (E2E inspects URL, headers and body of every request)
- [ ] Real provider and YouTube keys; verify provider field mapping against live output in the bake-off (D22)

Status: DONE against fakes; live verification waits for keys.

## M5 LLM router, analysis and evidence ledger (F7-F9, F14 LLM, FR-11..14, FR-20, FR-21, SI-3, SI-7)
- [x] Router: task-to-model config (Haiku 5.5 extract/verify/images at low effort, Sonnet 5.5 fallback and pitch), fallback on invalid/refused/retryable errors, token+cost logging per call to llm_calls in its own transaction (spend is recorded even when a step rolls back)
- [ ] Batch API path for overnight runs (50% off): next, once live latency and volume are known (D29)
- [x] Monthly budget warn at 80% (audited once per month), stop at 100% (queue pauses the batch before a step; router estimate stops a call mid-step); per-customer Rs 15 hard stop before every call
- [x] Prompts versioned; page/post text wrapped as untrusted <document>s that cannot close their own tag; no tools; outputs schema-validated (strict JSON schema)
- [x] Text claims accepted only if their quote appears verbatim (modulo whitespace/typography/case) in the stored text; image claims always inferred; separate verification call: supported -> verified, partial -> inferred, unsupported -> unverified; verification failure keeps claims unverified for audit
- [x] Sensitive traits blocked in prompts and by a code filter that ignores the customer's own name ("Jain Jewellers")
- [x] PII-leak test: no vault value in any captured LLM payload; injection test: an injected instruction that the model obeys still ends unverified
- [x] Content stats computed in code (posts/month, formats, top hashtags, engagement trend); claims carry observed date, stale flag, self-reported label (SI-7)
- [ ] Live run with ANTHROPIC_API_KEY on 3 real customers; then the 100-claim audit gate (M6)

Status: DONE against a scripted model; live verification waits for the key.

## M6 Opportunities, pitch, reports, exports (F10-F12, FR-15..17, FR-23)
- [x] Product profile editor (admin; every save is a new version; reports record the version used)
- [x] <= 5 ranked opportunities with product match (codes must exist in the profile), reason, evidence links, inference label; uncited or unknown-product opportunities dropped and recorded
- [x] Pitch: opener, up to 8 points, 3 objections; every factual sentence must cite a verified claim; inferred claims only alongside verified ones; unverified claims never reach the model (tests)
- [x] Report page with numbered source footnotes, gaps, data-quality fixes, unused statements, audited contact reveal; regenerate (report step only)
- [x] PDF (WeasyPrint, Docker image; verified rendering incl. Rs sign and typography), DOCX (python-docx), batch XLSX/CSV one row per customer (formula-injection safe), all exports audited
- [x] Audit-sample CSV (admin) for the PRD's 100-claim human audit
- [ ] Gate: 100-claim audit at 95/95, 0 fabricated opportunities; average cost <= Rs 8 on first 100 runs (BLOCKED: needs live keys, the product profile and real customers)

Status: DONE against a scripted model; the gate needs live runs.

## M7 Privacy and admin (F15, FR-19, FR-24)
- [x] Suppression list by email, phone, domain or company (stored as HMAC only): suppresses matching existing customers, cancels their queued runs, blocks matches at import and research
- [x] Deletion workflow: request with 30-day due date, explicit confirm, erases customer, contact vault, claims/evidence, reports, runs, accounts, posts, pages, issues, duplicates, feedback; ledgers kept unlinked; optional opt-out; overdue requests flagged (test checks every FK to customers is empty afterwards)
- [x] Access export (JSON, admin, audited PII view)
- [x] Retention job (reports+claims 12 mo, posts 90 d, raw page text 30 d, per tenant), run daily by the worker and via `python -m app.cli retention`; also prunes login attempts (>1 day) and expired sessions (carried from M1)
- [x] Admin console: monthly budget, per-customer cap override, per-platform source switches, LLM on/off, retention periods, spend this month by task/platform; changes audited with before/after
- [x] Rep feedback (useful / wrong / outdated / wrong profile) on report claims and profiles; admin feedback list

Status: DONE. Not yet: admin 2FA (Phase 3).

## Phase 3 Hardening
- [x] Admin 2FA: TOTP (RFC 6238 vectors tested) + 10 single-use recovery codes; admins forced to enroll; password-only sessions grant nothing; replay rejected; wrong codes rate-limited; admin reset + `app.cli reset-2fa` (D39)
- [x] CSRF on every form (since M1); CSP tightened (`object-src 'none'`), Permissions-Policy, COOP/CORP, HSTS in prod, no API schema in prod, no server header
- [x] Request rate limits per client IP (600/min, 60 writes/min), 429 + Retry-After (D40)
- [x] pip-audit: no known vulnerabilities (2026-10-27)
- [x] Observability: per-customer step trace (`run_steps`), provider/model/step error rates, worker heartbeats, alerts within about 2 min (log + optional webhook), `/healthz/worker` for uptime monitors, admin Health page and run trace (D41)
- [x] SI-4 second-source audit (5% of accounts, alert on mismatch) and SI-5 permalink spot-check (D42)
- [x] Failure-case suite through the real pipeline: private, renamed/deleted, inactive, look-alike, no posts, non-English, provider outage, deleted posts, personal-only individual
- [x] Load test: 300 customers, 0 failures, projected 2.0 h/night at 5 threads, avg Rs 2.56 (docs/LOADTEST.md)

Status: DONE. Gates needing live keys stay open: real cost per customer, alert webhook delivery, SI-4 with two real providers.

## Phase 4 Ship
- [x] Production Compose (`deploy/compose.prod.yml`): Caddy HTTPS, app, worker, Postgres, backup; hardened containers (D43)
- [x] Migrations on deploy (one-shot `migrate` service); seed = `app.cli bootstrap` (tenant + admin)
- [x] Encrypted daily off-server backups (restic), pre-deploy backup, weekly automatic restore check, disaster restore script (D44)
- [x] VPS setup (`install-vps.sh`: Docker, firewall, auto security updates, generated secrets) and release deploy with smoke test and rollback (`deploy.ps1` → `deploy.sh`) (D45)
- [x] `setup.ps1` for a clean Windows machine
- [x] README, RUNBOOK
- Verified locally on Docker Desktop: full stack up behind Caddy (HTTPS, HSTS, redirect, real client IP), bootstrap + sign-in + 2FA redirect, PDF render in the read-only container, backup, restore check (31 tables), disaster restore drill (data rolled back, app healthy), scheduler firing on time; shellcheck clean; `setup.ps1` run end to end with tests

Status: DONE locally. Open, needs Finn: VPS + DNS name, backup bucket, then first install per RUNBOOK; `install-vps.sh`/`deploy.sh` have only been linted, not run on a real Ubuntu server.
