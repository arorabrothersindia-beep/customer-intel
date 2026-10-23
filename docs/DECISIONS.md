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
