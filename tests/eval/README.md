# Accuracy eval (M1)

Scores the research pipeline against companies whose right answers you have checked by hand.
Every later change (Claude Batch, new extractors, another local model) ships only if it scores
at least as well as the M1 baseline.

It runs the worker's own code: website resolution, the site crawl, social discovery, and the
analysis (extraction, the verbatim-quote check, verification) through the normal `Router`.
It needs no database and no Docker; pages stay in memory.

## What it reports

| Metric | Meaning |
|---|---|
| `website_accuracy` | Right site **confirmed**, or correctly no site for a company that has none |
| `website_found` | Right site found, including ones left in Review for a person |
| `website_wrong_confirmed` | Wrong site confirmed: the costly mistake, should stay 0 |
| `social_precision` / `social_recall` | Accepted profiles vs your list, by platform + handle (case and `m.`/`www.` ignored) |
| `fact_recall` | Your facts found in **verified** claims (fuzzy text, or the jewellery flags) |
| `fact_recall_with_inferred` | Same, counting "inferred" (partly supported) claims too |
| `claims_quoted_rate` | Claims whose quote is really on the page; lower means the model invents quotes |
| `claims_verified_rate` | Claims the verifier marked supported |
| `json_valid_rate` | Model answers that matched the schema (`LLMCall` status ok vs invalid) |
| `cost_inr_per_company` / `cost_usd_per_company` | Search + model cost, from the same records the worker writes to `provider_calls` / `llm_calls` |
| `seconds_per_company` | Wall time per company (website, crawl, social checks, model calls) |

The table on screen shows the same per company. A results file is written to
`tests/eval/results/<time>[-label].json` with the timestamp, git commit, the settings used
(models, routes, prompt versions, search provider, crawler, thresholds) and every number above.

## Try it first (free, offline)

```powershell
uv run python -m tests.eval.run --dry-run
```

Fake websites, search and model score the three made-up companies in `golden/template.json`.
The fake model is imperfect on purpose (one invented quote per company, one cut-off answer),
so every metric has something to count. The normal test suite runs this too.

## The golden set from your own Review decisions (D73)

```powershell
uv run python -m tests.eval.from_reviews
```

Builds `golden/golden.json` from every customer whose website a person decided in Review: the
site they confirmed or entered is the right answer, a site they rejected is ruled out
(`expected.not_website`), an Instagram or Facebook page given as the "website" means the company
has no site of its own, and profiles rejected in Review are ruled out (`expected.not_social`).
Re-run it whenever more customers have been reviewed; the file is ignored by git. Two extra
metrics read the ruled-out answers: `website_rejected_hit` (a site a person rejected was
confirmed again) and `social_false_accepts`.

Facts written by hand survive a rebuild: `from_reviews` copies `expected.facts` from the file it
replaces and from `golden/facts.json`, for every company whose expected website is unchanged
(facts belong to a site, so a company whose site changed starts again with none).

### Fact recall: `golden/facts.json`

Ten golden companies with 3-6 true facts each, read from their confirmed websites, with
`input.website` set to that site so the run scores fact extraction rather than website search.
Every fact's supporting quote and page are in `golden/facts-evidence.json`, checked word for
word against the live site when written. Both files are ignored by git (customer names).

```powershell
$env:EVAL = "1"
uv run python -m tests.eval.run --golden tests/eval/golden/facts.json `
  --search-cache tests/eval/results/search-cache.json --max-inr 100 --label facts
```

Re-check the evidence when a site changes; a fact that is no longer on the site is no longer a
fair miss.

## Free checks on stored research (D73)

```powershell
uv run python -m tests.eval.replay --json tests/eval/results/replay.json
```

Runs today's quote check, sensitive filter, jewellery flags and pitch citation check over the
pages, claims and pitches already in the database. No network, no model, nothing written: run it
before and after a change to see exactly what the change does to real data.

## Fill in the golden set by hand (~40 companies)

1. Copy `golden/template.json` to `golden/golden.json`.
2. Replace the three fake companies with about 40 real ones from your customer lists. A good
   mix: wholesalers and retailers; US, UK, HK and CA; some with a business email domain, some
   with Gmail/Yahoo; and 3-5 that truly have **no** website (the right answer there is `null`).
3. For each company:
   - `id`: any short unique name, e.g. `nyc-wholesaler-01`. Not the A/c ID if that is private.
   - `input`: copy from the ERP row: `company_name` (the `Name` column), `city`, `region`
     (the `State` column), `country` (as in the file, e.g. `USA`, `HONG KONG`),
     `email_domain` (only the part after `@`, e.g. `acmejewels.com`; `gmail.com` is fine,
     it counts as no domain like in the app), `website` (`null` unless the ERP has one).
   - `expected.website`: the company's real homepage, checked by you in a browser. `null` if
     it has none (a Facebook page or Yelp listing is not a website).
   - `expected.social`: the company's own Instagram / Facebook / YouTube / LinkedIn company /
     X / TikTok profile URLs. Company pages only, never a person's profile.
   - `expected.facts`: 3-6 short things a rep should learn from their site, each true and
     visible on the site, e.g. `"sells loose lab-grown diamonds"`, `"bridal focus"`,
     `"wholesale to the trade"`, `"retail showroom"`, `"custom engagement rings"`.
     A fact can also name a flag directly: `lab_grown`, `natural_diamonds`, `loose_diamonds`,
     `bridal`, `fine_jewelry`, `watches`, `wholesale`, `retail`, `b2b_terms`, `store_count`,
     `brands`, or `diamond_type=lab_grown|natural|both`,
     `business_model=wholesale|retail|both`, `price_tier=budget|mid|luxury`.
4. **Never** add a contact person, phone number, email address or street address. The loader
   refuses unknown keys (`contact_person`, `phone`, ...) and an email domain with `@` in it.

Check the file without spending anything: `uv run python -m tests.eval.run --dry-run --golden
tests/eval/golden/golden.json` validates it first and lists every problem (the dry-run scores
themselves mean nothing for real companies).

`golden.json` holds customer company names and domains (business data, no personal data). It
is not ignored by git: commit it if the repository is private, otherwise keep it local.

## The real run (costs money)

It uses your `.env` exactly like the worker: Serper search, the local model or Claude, crawler
settings. Start Ollama first if `LLM_LOCAL_MODEL` is set. It only starts with `EVAL=1`:

```powershell
$env:EVAL = "1"; uv run python -m tests.eval.run --label m1-baseline
```

Cost is about what the worker spends on the same companies (one Serper query for companies
without a confirmed email domain; extraction + verification per confirmed site; ₹15 cap per
company still applies). With the local model only search is paid. Expect 1-3 minutes per
company with the local model (12 pages at one per second, then the model).

Useful options: `--only ID` (repeatable) to rerun one company, `--keep-claims` to write each
claim's text into the results file when you need to see why a fact was missed (website text
can name people, so it is off by default), `--out FOLDER`.

## Baseline and comparing runs

Search engines return slightly different results hour to hour, so compare two runs on the same
results: `--search-cache tests/eval/results/search-cache.json` keeps every search in that file and
reuses it (a new query is searched live and added). `--max-inr 200` stops before the run spends
more; `--no-llm` scores websites and profiles only.


`tests/eval/results/` is ignored by git. Keep the baseline by copying its file to
`tests/eval/baselines/` and committing it. Compare any later run with it:

```powershell
$env:EVAL = "1"; uv run python -m tests.eval.run --label m2-batch --compare tests/eval/baselines/<file>.json
```

Each summary metric is printed before/now and marked `better` / `WORSE`. A change passes the
gate when `website_accuracy` and `fact_recall` are not lower, `website_wrong_confirmed` is
not higher, and `claims_quoted_rate` does not drop. Run the baseline and the new version close
together: websites change, and the eval fetches them live each time.

## Limits

- `harness.py` mirrors `website_step`, `crawl_step`, `social_step` and `analyze_step`; keep it
  in step when those change.
- Phone and postcode hints are not used (they are personal data), so website confidence is a
  little lower than in the worker, never higher.
- Sites left in Review are not crawled, as in the worker: their facts count as missed.
- Social posts, images and the pitch are not scored.
