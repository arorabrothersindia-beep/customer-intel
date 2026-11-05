# Culet (formerly Customer Intelligence Tool): Product Requirements Document

Oct 23, 2026 · @Finn

An internal AI tool that takes your existing customer list (Excel or CSV), finds each customer's website and public social profiles, and produces an evidence-backed intelligence report with sales opportunities and a personalized pitch, built to become a commercial product later.

## Vision and goals

Every salesperson should open a customer conversation knowing what the customer sells, who it sells to, how it markets itself, and which of your products fit, with each fact linked to the post or page it came from. The tool starts from the customer data you already hold, so research is done in batches, not one company at a time.

| Goal | Metric | v1 target |
| --- | --- | --- |
| Right customer, right profile | Social profiles auto-accepted that are correct (audited sample) | 95% or higher |
| Trustworthy facts | Material claims correct | 95% or higher |
| Honest evidence | Citations that support their claim | 95% or higher |
| No invented signals | Fabricated opportunities in audited reports | 0 |
| Better data | Incomplete records that get a concrete fix suggestion | 100% |
| Batch scale | Customers processed per night on one VPS | 300 or more (proposed) |
| Cost | Average cost per customer | Rs 8 or less; hard stop Rs 15 |
| Privacy | Contact details sent to any LLM or scraping provider | None |
| Adoption | Invited users working from reports weekly | 70% by day 60 (proposed) |

**Non-goals for v1:** sending any outreach, email and WhatsApp drafts, CRM integration, LinkedIn automation, TikTok and X coverage, analysis of personal (non-business) accounts, inferring sensitive personal traits, buying contact databases, and any logged-in or fake-account scraping. The report includes a personalized pitch and talking points; message drafting waits for a later release.

## Users and customer data

| Persona | What they do | Needs from the tool |
| --- | --- | --- |
| Sales rep | Reads a customer's report before a call or visit | Short report, opportunities with proof, a pitch they can adapt |
| Sales lead / analyst | Uploads customer lists, reviews uncertain matches | Batch status, a review queue, data-quality fixes, exports |
| Admin / tool owner | Runs the tool | Users, spend caps, provider and platform switches, product profile, deletion requests |
| External tenant admin (later) | Runs the tool for another jewelry or diamond firm | Own workspace, own data, own product profile |

**Input:** an Excel or CSV file with your customer records. Useful columns: customer ID, name, company, phone, email, address, country, website (if known), notes. A record needs at least a company name or a non-free-mail email domain to be researchable.

**Customer types:** companies (the main case) and individuals such as sole proprietors. For individuals the tool analyzes only a business or creator account it can verify; personal accounts are skipped and the report falls back to website and business information.

**Regions:** US, UK, India and others. The tool applies the strictest common standard (GDPR-grade controls) to every record, so the same rules cover all regions.

## Social platform feasibility

Checked in October 2026 from official documentation and vendor guides. Re-verify before building, because platform rules change.

| Platform | Route to other accounts' public posts | Cost | Decision |
| --- | --- | --- | --- |
| Customer's own website | Crawl it; its footer, contact page and markup link to its social profiles | Free | First step for every customer |
| YouTube | Official Data API on public channels; default 10,000 units a day | Free | Include |
| Instagram | Official Business Discovery reads other Business and Creator accounts only: profile metrics and media with counts, weekly caps, needs your own linked professional account and a Meta app | Free after review | Apply in week 1; use a provider until approved |
| Facebook Pages | Page Public Content Access: business verification and app review; permitted use is analyzing posts and engagement on Pages | Free after review | Apply in week 1; use a provider until approved |
| Instagram and Facebook via provider | Pay-per-result scraping providers (Apify, Bright Data type), about $0.04 to $1.50 per 1,000 results depending on provider | Paid | Default source in v1, behind a per-platform switch |
| LinkedIn | No official way to read other companies' posts; API terms forbid using member data for sales prospecting and cap storage at 24 to 48 hours; scraping breaches its terms | n/a | Store the URL only; never automate |
| X | Pay-per-use API at about $0.005 per post read; free tier closed to new developers | Paid | Skip in v1 |
| TikTok | Research API excludes commercial use; Display API covers only accounts that authorize your app | n/a | Skip in v1 |

Pinterest and Meta Content Library were not verified; do not plan around them.

**Are official APIs necessary?** No. The website plus a provider covers v1. Official Instagram, Facebook and YouTube access is the cheaper, safer path once approved, so the adapter layer treats them as preferred sources and the provider as fallback.

**What works without paying:** website intelligence, YouTube, and Instagram and Facebook through the official routes after review. Open-source scrapers are fragile: Instagram blocks datacenter IP addresses and rotates its internal endpoints every few weeks, so they are not a production option.

**Matching customers to profiles:** never look up a platform account by phone number or email. Discover profiles from the customer's own website, then verify them with signals such as a link back to the website, the domain in the bio, name and location match, and phone or address shown in public contact fields.

**Legal position on scraping:** US courts have treated collecting public, logged-out data as low risk under the Computer Fraud and Abuse Act (hiQ v. LinkedIn, Meta v. Bright Data), but platforms enforce through contract terms, and these rulings do not address GDPR or other regimes. Fake accounts and logged-in scraping are the high-risk case and are prohibited here. Providers must collect public data only. Get counsel's review before launch.

**Technical limits to design for:** accounts that are private, renamed, inactive or personal; look-alike profiles; small accounts with few posts; non-English captions; videos analyzable only through titles, descriptions and captions; provider outages and blocking; quota and weekly caps; and platform rules on storing and deleting data, so the tool stores excerpts, links and derived insights, not media.

### Social collection strategy

The order below keeps API and provider spend to the gaps that remain after free, compliant sources.

1. **Website first:** take social links from the customer's own site (structured data, footer, contact page). A link from their site is the strongest proof the profile is theirs. Free.
2. **Free official sources:** YouTube through its public feed or free API; Instagram Business Discovery and Facebook Page Public Content Access once approved (apply in week 1).
3. **Activity check before paying:** fetch profile metadata only (one result). If the account is inactive, empty or private, stop before pulling posts.
4. **Pay only for the gap:** for customers still uncovered, pull the 12 newest posts through the cheap provider, ranked by customer value, with automatic fallback to a reliable provider on failure. Later refreshes fetch only new posts.
5. **Never automate LinkedIn:** store the URL for manual viewing.

The cost model assumes 30 to 50% of customers need a paid fetch. That is a guess; measure it in the pilot.

### Data accuracy by type

| Data | Accuracy | Why |
| --- | --- | --- |
| Structured website markup (JSON-LD, Open Graph, sameAs links, sitemaps) | Highest | Machine-readable, no interpretation |
| Contact, about and store-locator pages; product catalog text and specs | High | Exact text, so the quote check works |
| Blog, news and press posts with dates; RSS and Atom feeds | High | Timestamps and permalinks included |
| Trade-show exhibitor lists and directories | High | Structured and repeatable |
| YouTube uploads through the public feed or free API | High | Official, stable format |
| JavaScript-rendered pages | Medium | Needs a headless browser; layout changes break it |
| Images and video content | Medium | Model interpretation, always labeled inferred |
| Follower, like and view counts | Low to medium | Dynamic, can be hidden or rounded |
| Instagram and Facebook logged-out pages | Lowest | Partial, throttled, changes often |

## Core features

Release 1 is the internal MVP and already includes batch processing, since your customers arrive as lists.

| ID | Feature | Release |
| --- | --- | --- |
| F1 | Excel and CSV upload with column mapping, preview and saved mapping templates | 1 |
| F2 | Cleaning: phone, email, address and country normalization; duplicate detection | 1 |
| F3 | Data-quality score per record with issue list and concrete fix suggestions | 1 |
| F4 | Website resolution from the supplied URL or the email domain, with confidence | 1 |
| F5 | Social discovery from the customer's website, then profile verification with a match score and review queue | 1 |
| F6 | Public post collection through source adapters: YouTube API, provider for Instagram and Facebook, official Instagram and Facebook APIs when approved | 1 |
| F7 | Content analysis: captions, hashtags, image thumbnails; video through titles, descriptions and captions | 1 |
| F8 | Business profile: products, services, target markets, activities, content strategy | 1 |
| F9 | Evidence ledger: every claim linked to a post or page, with quote or description, date, status | 1 |
| F10 | Opportunity analysis matched to your product profile, each with the reason and evidence | 1 |
| F11 | Personalized pitch and talking points built only from verified claims | 1 |
| F12 | Individual report (PDF, DOCX) and batch export (XLSX, CSV) | 1 |
| F13 | Batch runner with per-row status, pause, resume, cancel and budget cap | 1 |
| F14 | Provider-agnostic LLM router and source adapters with on/off switches | 1 |
| F15 | PII vault, suppression list, deletion workflow, audit log, admin console | 1 |
| F16 | Scheduled refresh and change alerts; outcome tracking | 2 |
| F17 | Email and WhatsApp drafts; CRM and sender integration | 3 |
| F18 | Multi-tenant workspaces, billing, tenant-level provider keys | 4 |

## Functional requirements

Priority: M = must have for release 1, S = should have, C = could have.

| ID | Requirement | Pri |
| --- | --- | --- |
| FR-1 | Admin creates accounts; roles are admin, lead and rep | M |
| FR-2 | Upload XLSX or CSV of up to 5,000 rows (proposed); map columns; preview; list rejected rows with reasons | M |
| FR-3 | Normalize phone to international format using the country, lowercase and validate email, standardize address and country, strip company suffixes for matching | M |
| FR-4 | Detect duplicates within the file and against existing customers (email, phone, domain, fuzzy name plus city); merge only after review | M |
| FR-5 | Score each record 0 to 100 for completeness; list issues with a suggested fix (for example: free-mail address, ask for the website; missing country; invalid phone); export a needs-fixing list | M |
| FR-6 | Resolve the website from the supplied URL or a non-free-mail email domain; confirm or reject by fetching and matching the company name; below 0.8 confidence goes to review | M |
| FR-7 | Discover social links from the website (footer, contact page, embeds, structured data); never query a platform with a phone number or email | M |
| FR-8 | Verify each profile with signals: link back to the website, domain in bio, name and location match, phone or address in public contact fields; auto-accept at 0.85 or above, review queue between 0.5 and 0.85, reject below (thresholds proposed) | M |
| FR-9 | Analyze business and creator accounts only; skip personal accounts and log the skip | M |
| FR-10 | Fetch through adapters with per-platform switches, up to 30 recent posts per profile, rate-limit handling and retry; provider failures become gaps in the report | M |
| FR-11 | Analyze captions, hashtags and image thumbnails with a vision model (thumbnails processed in memory, not stored); video through titles, descriptions and captions; handle non-English text | M |
| FR-12 | Extract business profile: products, services, target markets, activities, posting frequency, themes, formats, engagement trend | M |
| FR-13 | No claim without evidence: post or page link, quote or image description, post date, access time; text claims must match the stored text verbatim; image-based claims are labeled inferred | M |
| FR-14 | Every claim is verified, inferred or unverified; a separate check call downgrades failures; unverified claims never appear in the pitch | M |
| FR-15 | Opportunity analysis: at most 5 ranked opportunities, each with the product match from your product profile, the reason, evidence links and an inference label | M |
| FR-16 | Pitch and talking points: personalized opener, 5 to 8 points, 3 likely objections; every factual sentence tagged to claim IDs | M |
| FR-17 | Report per customer with source links, gaps and data-quality suggestions; export PDF and DOCX; batch export to XLSX or CSV with one row per customer | M |
| FR-18 | Batch runs execute in the background with per-row status; pause, resume, cancel; failed rows retry; a batch budget cap stops the run | M |
| FR-19 | Rep feedback on a claim or a profile match (wrong profile, outdated, useful); stored for audits | S |
| FR-20 | LLM router: task-to-model config, fallback, token and cost logging per call | M |
| FR-21 | Spend control: warn at 80% of the monthly budget, hard stop at 100%; per-customer hard stop at Rs 15 (proposed) | M |
| FR-22 | Cache social data for 30 days (configurable) with manual refresh; if a post disappears on refresh, remove its stored excerpt | S |
| FR-23 | Admin edits the product profile (what you sell, to whom, proof points) used for opportunity matching | M |
| FR-24 | Privacy controls: PII vault, suppression list, deletion request workflow, retention settings, audit log | M |

## Non-functional requirements

Targets are proposed starting points; revisit after the first month of real usage.

| Area | Requirement | Target |
| --- | --- | --- |
| Speed | One customer, from upload to finished report | Median 3 min, 95th percentile 8 min |
| Throughput | Customers processed overnight on one VPS | 300 or more |
| Accuracy | Social profiles auto-accepted that are correct | 95% or higher |
| Accuracy | Material claims correct / citations that support the claim | 95% / 95% |
| Reliability | Rows that end as a full report, an honest partial, or a review item | 98% or higher |
| Reliability | One failed source, platform or provider | Never fails the batch |
| Availability | Uptime on one VPS, measured monthly | 99%, no redundancy in v1 |
| Cost | Average cost per customer / hard stop | Rs 8 or less / Rs 15 |
| Capacity | Concurrent users / concurrent customer runs | 20 / 5 |
| Privacy | Contact data reaching an LLM or scraping provider | None, enforced by an automated test |
| Security | Contact fields encrypted at rest | Yes, separate vault table |
| Data retention | Reports / cached posts / raw website text | 12 months / 90 days / 30 days, configurable |
| Deletion | Time to erase a customer on request, including reports and cache | 30 days at most |
| Portability | Same behavior on a laptop and the Hostinger VPS | Docker Compose, environment-based config |
| Observability | Per-step trace per customer, provider and platform error rates, alerts | Alert within 5 min of repeated failures |
| Backup | Encrypted database dump off the server | Daily; restore tested monthly |
| Usability | A lead uploads a file and understands the review queue without training | First batch within 15 min of first sign-in |
| Maintainability | Typed Python, tests for matching, verification and cost guards, prompts versioned | CI must pass before deploy |
| Tenancy | tenant\_id on every business table, enforced in queries | From day one |

## Technical architecture

&#91;embedded content: customer pipeline · 7 steps, 1 verification gate\]

A lead uploads a file; the FastAPI app queues one job per customer. Workers clean the record, find the website, verify social profiles, fetch public posts, analyze them, verify every claim, and only then write opportunities and the pitch. Contact details stay in an encrypted vault: workers pass only the company name, URLs and handles to scrapers and LLMs. Every step saves to PostgreSQL, so a failed run is designed to resume from its last good step.

| Layer | Choice | Why |
| --- | --- | --- |
| API and web | Python, FastAPI, Pydantic, SQLAlchemy with Alembic; server-rendered pages with Jinja and HTMX | One language and codebase you already work in |
| Database | PostgreSQL; contact fields encrypted with the cryptography library or pgcrypto | Relational evidence, tenant columns, row-level security later |
| Job queue | Postgres-backed queue first; Redis only if throughput demands it | Fewest moving parts on one VPS |
| Spreadsheet intake | pandas and openpyxl; phonenumbers for phone formats; rapidfuzz for fuzzy matching | Standard, well-tested libraries |
| Website crawler | httpx and trafilatura; Playwright for JavaScript pages | Cheap by default, heavy only when needed |
| Source adapters | One interface, one adapter per source: website, YouTube API, Instagram and Facebook official, provider; each with an on/off switch | Swap sources without touching the pipeline |
| Search | Optional adapter, off by default; records without a URL or usable email domain go to the review queue | Saves about Rs 2,500 a month at volume |
| LLM | Provider-agnostic router with per-task model choice, image input for thumbnails, fallback | Cheap model for extraction, stronger one for synthesis |
| Reports | HTML to PDF with WeasyPrint; DOCX with python-docx; XLSX with openpyxl | One content source, three exports |
| Deployment | Docker Compose behind Caddy for automatic HTTPS; local first, then the Hostinger VPS | Same stack in both places |
| Quality | pytest and a frozen 30-customer test set rerun before any prompt, model or provider change | Catches silent regressions |

### Source integrity requirements

Accuracy comes from provenance and checks, not from who collects the data. All are must-haves for release 1.

1. **SI-1 Immutable raw capture:** store the raw payload of every fetched page or post with its SHA-256 hash, fetch time, URL, adapter and provider version; every claim links to a stored item.
2. **SI-2 Reject incomplete items:** an item without a permalink or timestamp, or failing schema validation, is dropped and logged.
3. **SI-3 Quote check:** a text claim stands only if its quote appears verbatim in the stored text; image-based claims are always labeled inferred.
4. **SI-4 Second-source audit:** re-fetch 5% of items through a different provider or the official API and alert on mismatches in counts, text or dates.
5. **SI-5 Permalink spot-check:** confirm a sample of post URLs still resolve publicly.
6. **SI-6 Identity check:** profile match score with a review band guards against look-alike accounts.
7. **SI-7 Freshness and source labels:** every claim carries the post date; stale posts are flagged; statements from the customer's own marketing are labeled self-reported, since the tool proves what was said, not that it is true.

Zero fabricated or misleading data is a measured target, enforced by the 100-claim audit gate, not a guarantee.

### Build or buy the collectors

| Source | Decision | Why |
| --- | --- | --- |
| Customer websites | Build | Plain HTTP with a headless browser fallback; cheap and easy to maintain |
| YouTube | Official API | Free |
| Instagram and Facebook | Provider now, official APIs once approved | Instagram blocks datacenter IPs and rotates endpoints every few weeks, so a self-built scraper needs residential proxies and constant repair; the provider fees are Rs 0.15 to Rs 5 per customer and also carry part of the platform-terms risk |
| Own social scraper | Revisit only above tens of thousands of results a month | Savings are at most a few thousand rupees a month before proxies and your time |

### Fully local mode

The pipeline can run with no hosted LLM by serving a local open-weight model through Ollama or llama.cpp behind the same LLM router.

| Part | In local mode | Note |
| --- | --- | --- |
| Import, cleaning, matching | Local code | No change |
| Website crawl and extraction | Local crawler and local model | No change in cost |
| Accuracy checks (quote match, hashes, permalink checks) | Local code | Independent of the model |
| Verification and pitch | Local model | If the pitch misses the quality gate, use a hosted model for the pitch only, about Rs 1 to 2 per customer |
| Social data | Provider or official API | Without either, coverage is limited to website links, YouTube public pages and best-effort logged-out pages |

Mid-size local models need roughly a 16 to 24 GB GPU (rough guide; check the chosen model). CPU-only is slow but acceptable for overnight batches. Local mode saves about Rs 2 to 4 per customer of LLM fees but costs hardware, power and your time.

Test: run the 30-customer set locally and hosted. Local mode becomes the default only if it meets the same gates: 95% claim accuracy, 95% citation support, 0 fabricated opportunities. A weaker model should produce more review items, not more invented facts, because the quote check does not depend on the model.

## Database design

PostgreSQL. Every business table carries tenant\_id. Primary keys are UUIDs; timestamps are UTC. Contact details live only in customer\_pii, with restricted access.

| Table | Key columns | Notes |
| --- | --- | --- |
| tenants | id, name, monthly\_budget\_inr | One row at launch |
| users | id, tenant\_id, email, password\_hash, role, active | Roles: admin, lead, rep |
| product\_profiles | id, tenant\_id, version, offering, segments, proof\_points, active | Grounds opportunity matching |
| import\_batches | id, tenant\_id, uploaded\_by, file\_name, row\_count, column\_map, status, budget\_cap\_inr | One per upload |
| customers | id, tenant\_id, batch\_id, external\_ref, kind, company\_name, country, website\_url, quality\_score, status, suppressed | kind: company or individual; no contact fields |
| customer\_pii | customer\_id, tenant\_id, contact\_name, phone, email, address, source, retention\_until | Encrypted; never read by analysis workers |
| data\_quality\_issues | id, customer\_id, code, field, suggestion, resolved | Drives the needs-fixing export |
| social\_accounts | id, customer\_id, platform, handle, url, account\_type, match\_score, match\_signals, status, discovered\_via | status: accepted, review, rejected; type: business, creator, personal, unknown |
| social\_posts | id, account\_id, platform\_post\_id, permalink, posted\_at, caption\_excerpt, hashtags, metrics, content\_hash, fetched\_at, provider | No media stored |
| research\_runs | id, tenant\_id, customer\_id, batch\_id, product\_profile\_id, status, step, cost\_inr, started\_at, finished\_at, error | status: queued, running, done, partial, review, failed |
| sources | id, tenant\_id, customer\_id, run\_id, url, fetched\_at, http\_status, content\_hash, text | Website pages; doubles as crawl cache |
| claims | id, run\_id, field, text, status, confidence, reasoning, verified | status: verified, inferred, unverified |
| evidence | id, claim\_id, source\_type, source\_id, quote, accessed\_at | source\_type: page or post; quote must exist verbatim, or an image description for inferred claims |
| opportunities and opportunity\_claims | id, run\_id, rank, product\_ref, title, rationale; join to claims | One row per ranked opportunity |
| reports | id, run\_id, version, summary, pitch, talking\_points, pdf\_path, docx\_path | Regenerated reports add a version |
| feedback | id, report\_id, claim\_id or account\_id, user\_id, verdict, note | Feeds audits of claims and matches |
| llm\_calls and provider\_calls | id, run\_id, task or platform, provider, model, tokens or results, cost\_inr, latency\_ms, status | Source of truth for cost |
| suppression\_list | tenant\_id, kind, value\_hash, reason | Blocks re-research after an opt-out |
| deletion\_requests | id, tenant\_id, customer\_id, requested\_at, completed\_at | Tracks the 30-day deadline |
| audit\_log | id, tenant\_id, user\_id, action, target, ip, created\_at | Sign-ins, exports, PII views, admin changes |
| outcomes (release 2) | id, tenant\_id, customer\_id, report\_id, outcome\_type, occurred\_at | Feeds the learning loop |

Relationships: an import batch has many customers; a customer has one PII row, many quality issues, many social accounts and many runs. A run has many claims; claims reach pages and posts through evidence, so deleting a source cannot silently leave a claim unsupported.

Indexes: customers (tenant\_id, batch\_id, status), social\_accounts (customer\_id, platform), social\_posts (account\_id, posted\_at), research\_runs (tenant\_id, customer\_id, started\_at), claims (run\_id, status). Add row-level security on tenant\_id before a second tenant onboards.

## Security, privacy and compliance

The tool holds names, phones, emails and addresses and profiles businesses and some individuals, so privacy is a core requirement, not an add-on. Build once to GDPR-grade controls and apply them to every region.

| Area | Requirement |
| --- | --- |
| Contact vault | Phone, email, address and contact name sit in an encrypted table; the key is kept outside the database; access goes through one service, and every view is logged |
| Minimization to third parties | Scraping providers receive handles and URLs only; LLMs receive the company name and public text only; an automated test fails the build if a contact field reaches either |
| Individuals | Analyze business and creator accounts only; skip personal accounts; never infer sensitive traits (health, religion, politics, ethnicity, sexual orientation, union membership) and block them in prompts and output checks |
| United States | California's privacy law covers business-contact data since the B2B exemption expired in 2023: provide notice, access and deletion handling, and honor opt-outs |
| UK and EU | Document a legitimate-interest assessment, notify individuals when their data came from other sources, honor the right to object, and control international transfers |
| India | Follow the Digital Personal Data Protection Act; confirm the current rules and obligations with counsel |
| Rights and deletion | Deletion within 30 days including reports and cached posts; access export; suppression list prevents re-research after an opt-out; backups roll off on a documented schedule |
| Impact assessment | Complete a data protection impact assessment before launch, since the tool profiles people and businesses at scale |
| Platform terms | Public, logged-out data only; no fake or logged-in accounts; no CAPTCHA circumvention; providers must meet the same rule; official APIs preferred; LinkedIn never automated; store excerpts, links and derived insights, never media; remove a stored post when it disappears on refresh |
| Prompt injection | Posts and web pages are untrusted data, never instructions; models have no tools that act on the web; outputs are schema-validated; a text claim is accepted only if its quote appears verbatim in the stored text |
| Authentication | argon2id password hashes; secure cookies; login rate limiting; two-factor for admins |
| Authorization | Role checks on the server; every query scoped by tenant\_id; row-level security before a second tenant |
| Crawler and SSRF | Obey robots.txt; block private and cloud-metadata addresses; cap redirects, size and time per page; per-domain rate limits |
| Secrets and keys | Environment files outside the repo; per-provider keys with provider-side spend limits |
| Logging | No contact data, tokens or full page text in logs |
| Transport and network | HTTPS with HSTS; database and queue not exposed to the internet; firewall on 80 and 443 with key-only SSH |
| Backups | Encrypted daily dump to separate storage; restore drill monthly |
| Supply chain | Pinned dependencies, pip-audit in CI, automatic OS security updates |
| Outreach law | Review CAN-SPAM and UK and EU e-privacy rules, and consent rules for WhatsApp and SMS, with counsel before any sending feature ships |

This is an engineering requirements list, not legal advice. Have a lawyer in each main region review it before launch and before any external customer.

## Cost model

Planning estimates at roughly Rs 90 per US$, from October 2026 price pages; measure on the first 100 runs. The target is Rs 8 per customer, about 55% below the first draft of Rs 18, with no cut to the report.

| Cost per customer | Assumption | Rs |
| --- | --- | --: |
| Social data | Cheap pay-per-result actor first (about $0.04 per 1,000 results), reliable provider as fallback (about $1.00 to $1.50); 12 posts per profile; free YouTube and official APIs where available | 1-3 |
| LLM text and images | Cheap-tier model for extraction, verification and thumbnails; stronger model for the pitch only; Batch API at 50% off; cached prompt prefix | 2-4 |
| Website crawl | Self-hosted, no search API | 0.5 |
| **Total** | Target Rs 8 or less; hard stop Rs 15 | **4-8** |

| Task | Model class | Why |
| --- | --- | --- |
| Extraction, claim building, verification, thumbnail reading | Cheap tier (Haiku 5.5 class: $0.10 in, $0.50 out per million tokens) | Lowest cost; failed verifications escalate to the stronger tier |
| Opportunities and pitch | Stronger tier (Sonnet 5.5 class: $2 in, $10 out per million tokens) | Writing quality where the rep reads it |

Keep each call under 100,000 tokens, because the cheap tier charges more above that. Never send customer data through free LLM tiers; at least one provider uses free-tier content to improve its products.

| Customers per month | Variable (at Rs 8) | Fixed (VPS, domain, backup) | Total (Rs) |
| --- | --: | --: | --: |
| 200 | 1,600 | 1,500 | 3,100 |
| 400 | 3,200 | 1,500 | 4,700 |
| 1,000 | 8,000 | 1,500 | 9,500 |

At the Rs 6 midpoint, a Rs 5,000 pilot budget covers about 600 customers and Rs 10,000 about 1,400.

Cost levers: Batch API for overnight runs; cached product profile and schemas; compute cleaning, matching, link extraction, posting frequency and engagement trends in code, not with the LLM; stop a run early when no website or accepted profile is found; refresh incrementally from the 30-day cache; run locally until the pilot to save about Rs 1,000 a month on the VPS; switch to official Instagram and Facebook APIs once approved.

Never cut: the verification call, the quote check, profile-match review and thumbnail analysis. The cheapest actor has few users and one review, so test it on the 30-customer set and fall back to a reliable provider automatically on failure.

## Development roadmap

Durations assume you build part-time with Claude Code alongside your job. Each phase has an exit gate. The website-first phases deliver value even if social data disappoints.

| Phase | Weeks | Deliverables | Exit gate |
| --- | --- | --- | --- |
| 0. Baseline and approvals | 1-2 | Sample 50 customer records and measure completeness; build a 30-customer test set with hand-verified websites and profiles; file Meta business verification and app reviews; plan the provider bake-off; start legal review; collect the product profile | Baseline recorded; test set frozen; applications filed |
| 1. Import, quality, website | 2-5 | Upload and mapping, cleaning, duplicates, quality score, website resolution, PII vault, batch runner skeleton | 90% of resolvable test customers get the correct website; no contact data in logs |
| 2. Social discovery and fetch | 5-8 | Profile discovery from websites, match scoring and review queue, YouTube adapter, provider adapter, provider bake-off | 95% of auto-accepted profiles correct on the test set; failure cases handled |
| 3. Analysis and reports | 8-11 | Content analysis, evidence ledger, verification, opportunities, pitch, reports and exports, web interface, VPS deployment with backups | 100-claim audit passes, 0 fabricated opportunities, average cost at or under Rs 8 |
| 4. Pilot and social go/no-go | 11-15 | 5 to 20 users, a 200-customer batch, legal review and impact assessment complete, social value test | All release-1 gates below pass |
| 5. Release 2 | 16-21 | Scheduled refresh and change alerts, outcome tracking, official Instagram and Facebook APIs replacing the provider where approved | Outcomes logged for at least 40 customers |
| 6. Release 3 | 22-28 | Email and WhatsApp drafts, CRM and sender integration, after compliance review | Opt-out handling tested; counsel sign-off |
| 7. Release 4 (conditional) | After month 7 | Multi-tenant workspaces, row-level security, billing, onboarding, tenant provider keys | At least 3 paying external pilots |

## Product validation criteria

Thresholds are proposed internal targets, not market benchmarks.

| Gate | Test | Pass |
| --- | --- | --- |
| Data baseline | 50 sampled customer records | Completeness measured; share researchable (name or usable email domain) known |
| Identification | 30-customer test set with hand-verified website and profiles | 90% correct websites; 95% of auto-accepted profiles correct; recall reported |
| Accuracy | Human audit of 100 claims across 20 customers against cited posts and pages | 95% material accuracy, 95% citation support, 0 fabricated opportunities |
| Social value | Same 30 customers, with and without social data | Social adds at least one evidence-backed, actionable signal the website lacked in at least 50% of customers (proposed bar; you set it) |
| Reliability | Failure cases: private, renamed, inactive and look-alike accounts; no posts; non-English captions; provider outage; deleted posts; individuals with only personal accounts | Each ends in an honest report, a review item or a gap, never an invented fact |
| Privacy | Automated tests and a drill | No contact data reaches an LLM or provider; personal accounts skipped; a deletion request completes within 30 days |
| Workflow | 10 customers researched with the tool and by hand | 50% less time with no drop in accuracy |
| Sales impact | 40 customers split 20/20, current process against tool-assisted, positive reply defined before starting | Directional lift in positive replies and meetings; repeat before claiming a gain |
| Economics | Cost log over 100 runs | Average at or under Rs 8 per customer |
| Adoption | Weekly use by invited users | 70% by day 60 |
| Commercial (before SaaS) | Sell reviewed reports or a managed service to outside businesses | At least 3 paying pilots |

**Go:** all internal gates pass and outside pilots pay. **Iterate:** the tool saves time but social data, sales impact or cost is not yet proven; keep the website-first pipeline and revisit social. **Stop or pivot:** reports are unreliable, users do not use them, or legal review blocks the data sources.

## Risks, assumptions and open questions

| Risk | Mitigation |
| --- | --- |
| Wrong profile matched to a customer | Website link-back as the main signal, match score with a review band, audit gate at 95%, rep feedback button |
| Model states things the posts do not say | Evidence ledger, verbatim quote check, separate verification call, image claims labeled inferred, 0-fabrication gate |
| Provider blocked, repriced or legally challenged | Adapter layer with switches, official APIs as preferred sources, a second provider as backup |
| Meta or YouTube access denied or slow | Provider covers v1; apply in week 1; website-first pipeline still useful |
| Privacy or platform-terms breach across US, UK and India | Contact vault, data minimization, public logged-out data only, counsel review and impact assessment before launch |
| Cost per customer above budget | Per-customer and batch caps, value-ranked processing, cache, cheaper models, official APIs |
| Small jewelers have thin social presence | Report shows gaps honestly; social-value gate decides whether social stays default |
| Vision models misread images | Image claims labeled inferred and never used alone in the pitch |
| Users distrust or ignore reports | Involve users from phase 0, sources one click away, audit results shared back |
| Single VPS failure | Docker Compose rebuild, daily offsite backup, monthly restore drill |
| SaaS scope creep delays the internal win | tenant\_id from day one; everything else gated on paid pilots |

**Assumptions:** customers are companies and some individuals in the US, UK, India and other regions; a paid scraping provider is allowed; amounts are in INR at about Rs 90 per US$; the Hostinger plan has enough RAM for Postgres, workers and a headless browser; you build with Claude Code.

**Open questions:**

- How many customers are in the list, and can they be ranked by value so the best get researched first?
- Does LGD USA LLC already have Meta business verification?
- Who supplies the product profile (catalog, price tiers, proof points), and by when?
- Which provider and which models win the phase 2 bake-off?
- Do the customer records carry any consent or lawful-basis notes from when the data was collected?
- Who owns the legal review in each region?
