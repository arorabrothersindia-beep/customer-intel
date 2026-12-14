"""Analysis step (F7-F9, FR-11..FR-14, SI-3, SI-7).

1. Collect stored pages and posts as numbered documents (S1.., P1..).
2. Extraction call (cheap tier) proposes claims, each with document ids and exact quotes.
3. Quote check in code: a quote counts only if it appears verbatim in the stored text.
   This check does not depend on the model; a weaker model yields fewer claims, not
   invented ones.
4. Sensitive-trait filter in code drops claims about protected characteristics.
5. Verification call checks that the surviving quotes actually support each claim:
   supported -> verified, partial -> inferred, unsupported -> unverified.
6. Image call reads post thumbnails in memory (by URL, nothing stored); every image-based
   claim is inferred.
7. Content statistics (frequency, formats, hashtags, engagement trend) are computed in code.
"""

import base64
import datetime as dt
import io
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlsplit

from PIL import Image
from sqlalchemy import delete, select

from app.admin import settings as tenant_settings
from app.crawl.fetcher import FetchError
from app.crawl.site import normalize as normalize_url
from app.crawl.site import priority as crawl_priority
from app.db.session import system_session
from app.intake.normalize import is_listing_host
from app.llm.router import (
    LOCAL_PREFIX,
    AwaitingBatchError,
    BatchKey,
    Budget,
    CallLog,
    CustomerCapError,
    LLMUnavailableError,
    Router,
)
from app.models import (
    Claim,
    Evidence,
    ImportBatch,
    LLMCall,
    SocialAccount,
    SocialPost,
    Source,
    Tenant,
)
from app.reports.view import evidence_for
from app.research import prompts
from app.research.budget import month_left
from app.research.highlights import is_current, prepare, read_highlights
from app.research.listings import LISTING_ADAPTERS, MANTA_ADAPTER, YELP_ADAPTER
from app.research.pipeline import WEBSITE_ADAPTER, StepContext, StepResult, same_site
from app.research.places import GOOGLE_ADAPTERS, PLACES_ADAPTER, REVIEWS_ADAPTER
from app.research.reuse import (
    analysis_fingerprint,
    copy_claims,
    has_brief,
    last_brief_run,
    reusable_analysis,
)
from app.research.site_facts import store_site_facts

log = logging.getLogger(__name__)

MAX_PAGES = 10  # of up to 30 crawled; the input-size cap still applies
PAGE_CHARS = 15_000
POSTS_PER_ACCOUNT = 30
MAX_CLAIMS = 45  # matches EXTRACT_SYSTEM (D108)
MIN_QUOTE_CHARS = 10
STALE_AFTER_DAYS = 180

Sink = Callable[[CallLog], None]

_SENSITIVE = re.compile(
    r"\b(religio\w*|caste|ethnic\w*|race|racial|political|politics|party member|"
    r"sexual orientation|gay|lesbian|transgender|disab\w*|illness|diagnos\w*|pregnan\w*|"
    r"trade union|union member\w*|hindu|muslim|christian|sikh|jain|jewish|buddhist)\b",
    re.I,
)
_QUOTES = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)
# Characters that never show on a page but break a verbatim match (D73).
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))
ELIDED_GAP = 400  # characters a "..." in a quote may skip on the page


@dataclass(frozen=True, slots=True)
class Doc:
    id: str
    kind: Literal["page", "post"]
    row_id: Any  # Source.id or SocialPost.id
    text: str
    label: str  # url or "instagram post 2026-10-02 <permalink>"
    posted_at: dt.datetime | None
    thumbnail_url: str | None = None


def normalize(text: str) -> str:
    """Comparison form for the quote check: Unicode, quotes and whitespace normalized."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).translate(_INVISIBLE)
    return " ".join(text.split()).casefold()


def _find(haystack: str, needle: str, start: int = 0) -> int:
    """Where the needle starts as whole words ("ring sets" is not inside "earring sets")."""
    before = r"(?<![a-z0-9])" if needle[:1].isalnum() else ""
    after = r"(?![a-z0-9])" if needle[-1:].isalnum() else ""
    found = re.compile(before + re.escape(needle) + after).search(haystack, start)
    return found.start() if found else -1


def quote_found(quote: str, doc_text: str) -> bool:
    """The quote is on the page, word for word (D26). Since D73 on whole words only, and a quote
    the model shortened with "..." counts when every part is there, in order, close together."""
    needle = normalize(quote)
    if len(needle) < MIN_QUOTE_CHARS:
        return False
    haystack = normalize(doc_text)
    if _find(haystack, needle) >= 0:
        return True  # word for word, a literal "..." included
    parts = [p.strip(" ,;:") for p in needle.split("...")]
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return False
    if sum(map(len, parts)) < MIN_QUOTE_CHARS or any(len(p) < 4 for p in parts):
        return False
    at = _find(haystack, parts[0])
    for part in parts[1:]:
        if at < 0:
            return False
        nxt = _find(haystack, part, at + 1)
        if nxt < 0 or nxt - at > ELIDED_GAP + len(part):
            return False
        at = nxt
    return at >= 0


def engagement(metrics: dict[str, Any]) -> int:
    """Likes plus comments, whichever names the source used (D73: the no-login YouTube source
    writes like_count / comment_count, so its engagement always read 0)."""
    likes = metrics.get("likes", metrics.get("like_count", 0)) or 0
    comments = metrics.get("comments", metrics.get("comment_count", 0)) or 0
    return int(likes) + int(comments)


def load_docs(ctx: StepContext) -> list[Doc]:
    customer = ctx.customer
    docs: list[Doc] = []
    pages = ctx.db.scalars(
        select(Source)
        .where(Source.customer_id == customer.id, Source.adapter == WEBSITE_ADAPTER)
        .order_by(Source.fetched_at.desc())
    ).all()
    # Only pages of the confirmed website count: a page stored while trying a guessed or later
    # rejected address must never become a fact about this customer.
    site = customer.resolved_website if customer.website_status == "confirmed" else None
    if site and is_listing_host(urlsplit(site).hostname):
        # An Instagram or Facebook page confirmed as "the website" (before D73) is not a
        # dateless website page: its posts come through the social step with their dates
        # (out-8), so a 2021 reel never reads as a current fact.
        site = None
    home = normalize_url(site) if site else None
    # The homepage first, then the pages most likely to say what the company sells and to whom
    # (newest copy wins within the same priority, as the query is newest first).
    pages = sorted(
        pages, key=lambda p: (normalize_url(p.final_url) != home, -crawl_priority(p.final_url))
    )
    seen_urls: set[str] = set()
    for page in pages:
        if page.final_url in seen_urls or not page.text or page.http_status >= 400:
            continue
        if not same_site(page.final_url, site):
            continue
        seen_urls.add(page.final_url)
        docs.append(Doc(f"S{len(seen_urls)}", "page", page.id, page.text[:PAGE_CHARS],
                        page.final_url, None))  # fmt: skip
        if len(seen_urls) >= MAX_PAGES:
            break
    google = {
        row.adapter: row
        for row in ctx.db.scalars(
            select(Source)
            .where(
                Source.customer_id == customer.id,
                Source.adapter.in_((*GOOGLE_ADAPTERS, *LISTING_ADAPTERS)),
            )
            .order_by(Source.fetched_at)  # newest last, so it wins
        )
    }
    for adapter, label in ((PLACES_ADAPTER, "Google business profile"),
                           (REVIEWS_ADAPTER, "Google reviews"), (YELP_ADAPTER, "Yelp listing"),
                           (MANTA_ADAPTER, "Manta listing")):  # fmt: skip
        row = google.get(adapter)
        if row is not None and row.text:
            seen_urls.add(f"{row.final_url}#{adapter}")
            docs.append(Doc(f"S{len(seen_urls)}", "page", row.id, row.text[:PAGE_CHARS],
                            f"{label} {row.final_url}", row.fetched_at))  # fmt: skip
    posts = ctx.db.execute(
        select(SocialPost, SocialAccount.platform)
        .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
        .where(
            SocialAccount.customer_id == customer.id,
            SocialAccount.status == "accepted",
            SocialAccount.account_type != "personal",
            SocialPost.removed_at.is_(None),
            SocialPost.caption_excerpt.is_not(None),
        )
        .order_by(SocialPost.posted_at.desc())
    ).all()
    per_platform: Counter[str] = Counter()
    for post, platform in posts:
        if per_platform[platform] >= POSTS_PER_ACCOUNT:
            continue
        per_platform[platform] += 1
        label = f"{platform} post {post.posted_at:%Y-%m-%d} {post.permalink}"
        docs.append(Doc(f"P{sum(per_platform.values())}", "post", post.id,
                        post.caption_excerpt or "", label, post.posted_at,
                        post.thumbnail_url))  # fmt: skip
    return docs


def _render(docs: list[Doc], max_chars: int) -> str:
    parts: list[str] = []
    used = 0
    for doc in docs:
        # A document cannot close its own tag and smuggle text outside it.
        body = doc.text.replace("</document", "</ document")
        block = (
            f'<document id="{doc.id}" type="{doc.kind}" source="{doc.label}">\n{body}\n</document>'
        )
        if used + len(block) > max_chars:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)


def _budget(ctx: StepContext) -> Budget:
    return Budget(
        customer_left_inr=tenant_settings.customer_cap(
            ctx.db, ctx.customer.tenant_id, ctx.settings.per_customer_cap_inr
        )
        - ctx.run.pass_cost_inr,
        month_left_inr=tenant_month_left(ctx),
    )


def analyze_step(ctx: StepContext) -> StepResult:
    if ctx.llm is None:
        return StepResult(gaps=["Analysis skipped: no language model is configured"])
    if not tenant_settings.for_tenant(ctx.db, ctx.customer.tenant_id).llm_enabled:
        return StepResult(gaps=["Analysis skipped: the language model is switched off"])
    docs = load_docs(ctx)
    if not docs:
        # A rerun whose sources are gone (a website rejected after the first pass) must not
        # keep the facts that pass took from them.
        ctx.db.execute(delete(Claim).where(Claim.run_id == ctx.run.id))
        return StepResult(gaps=["Nothing to analyze: no website text or posts were collected"])
    rendered = _render(docs, ctx.settings.llm_max_input_chars)
    images = [d.thumbnail_url for d in docs if d.kind == "post" and d.thumbnail_url]
    fingerprint = analysis_fingerprint(rendered, images, ctx.settings)
    earlier = reusable_analysis(ctx.db, ctx.customer.id, fingerprint)
    if earlier is not None:
        # Same pages, posts, prompts and models as a complete earlier analysis: reuse it. Only
        # what is new and attractive is read when that was not done then (D125), before any
        # write: a model answer can take a minute.
        kept = {**(earlier.analysis or {}), "reused_from": str(earlier.id)}
        extra = _budget(ctx)
        if not is_current(kept):
            found = read_highlights(prepare(ctx, docs), ctx.llm, extra, ledger_sink(ctx))
            kept = {**kept, "highlights": found} if found else kept
        if earlier.id != ctx.run.id:
            ctx.db.execute(delete(Claim).where(Claim.run_id == ctx.run.id))
            copy_claims(ctx.db, earlier, ctx.run)
        store_site_facts(ctx.db, ctx.customer, ctx.run)  # what their site shows now (D114)
        ctx.db.flush()
        ctx.run.analysis = kept
        return StepResult(cost_inr=extra.spent_inr)

    budget = _budget(ctx)
    ledger = ledger_sink(ctx)
    answered: list[tuple[str, str]] = []  # (task, model) of each usable answer

    def sink(call: CallLog) -> None:
        if call.status == "ok":
            answered.append((call.task, call.model))
        ledger(call)

    gaps: list[str] = []
    # Every model question first, every write after: a delete or an insert here locks rows
    # (the old claims; the customer, by its key) that a page may need, and a model answer can
    # take a minute (audit M13).
    by_id = {d.id: d for d in docs}
    tone: dict[str, Any] | None = None
    claims: list[_Checked] = []
    seen: list[_Seen] = []
    key = batch_key_for(ctx)
    name = ctx.customer.company_name
    to_read = prepare(ctx, docs)
    # D110: in a live run the post images are read while the facts are extracted and checked
    # (they need none of it). In a batch run the step is entered again for every round, so the
    # images wait for the last entry, as before, and are asked once.
    pool = ThreadPoolExecutor(max_workers=2) if key is None else None
    image_job: Future[tuple[list[_Seen], str | None]] | None = (
        pool.submit(_images_or_gap, ctx, docs, budget, sink, name) if pool else None
    )
    # What is new and attractive (D125), read alongside; its own sink, so it has no say in
    # whether the facts were read by the main model.
    read_job: Future[dict[str, Any] | None] | None = (
        pool.submit(read_highlights, to_read, ctx.llm, budget, ledger) if pool else None
    )
    try:
        extracted = ctx.llm.run(
            "extract",
            system=prompts.EXTRACT_SYSTEM,
            content=[{"type": "text", "text": rendered}],
            output=prompts.ExtractionOut,
            prompt_version=prompts.EXTRACT_VERSION,
            budget=budget,
            sink=sink,
            batch_key=key,
        )
        claims = _check_quotes(extracted.claims[:MAX_CLAIMS], by_id, name)
        tone = _tone(ctx, extracted.tone, by_id)
        try:
            unchecked = _verify(ctx.llm, claims, budget, sink, key)
            if unchecked:
                # Said, so the run is not "complete" and a later run does not reuse a thin
                # result (out-6): the checker once answered 2 of 30 and 28 found quotes stayed
                # unverified with nothing to show for it.
                noun = "claim" if unchecked == 1 else "claims"
                gaps.append(f"{unchecked} {noun} could not be checked and stay unverified")
        except (LLMUnavailableError, CustomerCapError):
            # Keep what was extracted, all unverified: never pitched, still auditable.
            for claim in claims:
                claim.status = "unverified"
            gaps.append("Analysis failed: claims could not be verified and stay unverified")
    except CustomerCapError:
        claims = []
        gaps.append("Per-customer cost cap reached; analysis is incomplete")
    except LLMUnavailableError:
        claims = []
        gaps.append("Analysis failed: the language model did not return a usable answer")
    finally:
        if pool is not None:
            pool.shutdown(wait=True)  # never leave the image thread behind, even on an error

    seen, image_gap = (
        image_job.result() if image_job else _images_or_gap(ctx, docs, budget, sink, name)
    )
    if image_gap:
        gaps.append(image_gap)
    found = read_job.result() if read_job else read_highlights(to_read, ctx.llm, budget, ledger)

    main = ctx.settings.llm_route("extract").model
    weak = not main.startswith(LOCAL_PREFIX) and any(
        task in ("extract", "verify") and model.startswith(LOCAL_PREFIX) for task, model in answered
    )
    failed = any(g.startswith(("Analysis failed", "Per-customer cost cap")) for g in gaps)
    if (weak or failed) and has_brief(ctx.db, ctx.customer.id):
        # The AI service is down: facts it checked earlier are never replaced by nothing, or by
        # the small local model's (D123: a rejected key emptied a good report that way).
        mine = select(Claim.id).where(Claim.run_id == ctx.run.id).limit(1)
        source = last_brief_run(ctx.db, ctx.customer.id)
        if source is not None and ctx.db.scalar(mine) is None:  # a new run: it starts with none
            copy_claims(ctx.db, source, ctx.run)
            ctx.db.flush()
        return StepResult(cost_inr=budget.spent_inr, gaps=[KEPT_FACTS])

    # A rerun (refresh or resume) replaces this run's claims.
    ctx.db.execute(delete(Claim).where(Claim.run_id == ctx.run.id))
    _store(ctx, claims, by_id)
    _store_images(ctx, seen)
    store_site_facts(ctx.db, ctx.customer, ctx.run)  # free, from the stored pages (D114)
    ctx.db.flush()
    ctx.run.analysis = {
        **content_stats(ctx), **content_summary(ctx), "tone": tone,
        **({"highlights": found} if found else {}),
        # A later run with the same inputs reuses this, but only if nothing failed here.
        "fingerprint": fingerprint, "complete": not gaps,
    }  # fmt: skip
    return StepResult(cost_inr=budget.spent_inr, gaps=gaps)


def _tone(
    ctx: StepContext, out: prompts.ToneOut | None, by_id: dict[str, Doc]
) -> dict[str, Any] | None:
    """The tone of the business's own posts, kept only with posts that show it."""
    if out is None:
        return None
    ids = [by_id[d].row_id for d in out.posts if d in by_id and by_id[d].kind == "post"]
    if not ids:
        return None  # no evidence, no tone
    links = [p.permalink for p in ctx.db.scalars(select(SocialPost).where(SocialPost.id.in_(ids)))]
    return {"label": out.label, "description": out.description[:200], "evidence": links[:5]}


KEPT_FACTS = "The AI could not read everything this time, so the facts found earlier were kept"


def content_summary(ctx: StepContext) -> dict[str, Any]:
    """Content themes and product mentions in posts, each with the links that back it."""
    claims = ctx.db.scalars(
        select(Claim).where(
            Claim.run_id == ctx.run.id,
            Claim.status.in_(("verified", "inferred")),
            Claim.field.in_(("content_theme", "product")),
        )
    ).all()
    evidence = evidence_for(ctx.db, [c.id for c in claims])
    themes: list[dict[str, Any]] = []
    mentions: list[dict[str, Any]] = []
    for claim in claims:
        found = [
            e
            for e in evidence.get(claim.id, [])
            if e.url and (e.quote_found or e.image_description)
        ]
        if claim.field == "content_theme" and found:
            themes.append({"theme": claim.text, "status": claim.status,
                           "evidence": [e.url for e in found][:5]})  # fmt: skip
        posts = [e.url for e in found if e.kind == "post"]
        if claim.field == "product" and posts:
            mentions.append({"product": claim.text, "status": claim.status, "posts": posts[:5]})
    return {"themes": themes, "product_mentions": mentions}


@dataclass
class _Checked:
    out: prompts.ClaimOut
    quotes: list[tuple[Doc, str, bool]]  # (doc, quote, found verbatim)
    status: Literal["verified", "inferred", "unverified"] = "unverified"
    note: str | None = None

    @property
    def has_valid_quote(self) -> bool:
        return any(found for _, _, found in self.quotes)


def is_sensitive(text: str, company_name: str | None) -> bool:
    """True if the text mentions a protected characteristic.

    The customer's own name is removed first: "Jain Jewellers" or "Christian Bros Gems" are
    business names, not statements about anyone's religion. The filter errs on the side of
    dropping a claim; a dropped claim is a gap, a wrongly kept one is a privacy breach.
    """
    if company_name:
        # Any case (D73): an ERP name in capitals, "JAIN JEWELLERS", protects "Jain Jewellers".
        for name in {company_name, *company_name.split(" ")}:
            if len(name) >= 3 and name[0].isalpha():
                text = re.sub(rf"\b{re.escape(name)}\b", " ", text, flags=re.I)
    return bool(_SENSITIVE.search(text))


def _check_quotes(
    claims: list[prompts.ClaimOut], by_id: dict[str, Doc], company_name: str | None
) -> list[_Checked]:
    checked: list[_Checked] = []
    for claim in claims:
        text = " ".join(claim.text.split())[:500]
        if not text or is_sensitive(text, company_name):
            log.info("dropped claim: empty or sensitive")
            continue
        quotes: list[tuple[Doc, str, bool]] = []
        for ev in claim.evidence[:3]:
            doc = by_id.get(ev.doc.strip().upper())
            if doc is None:
                continue  # cites a document that does not exist
            quotes.append((doc, ev.quote[:600], quote_found(ev.quote, doc.text)))
        checked.append(_Checked(claim.model_copy(update={"text": text}), quotes))
    return checked


def _verify(
    router: Router,
    claims: list[_Checked],
    budget: Budget,
    sink: Sink,
    batch_key: BatchKey | None = None,
) -> int:
    """Set each claim's status from the checker; returns how many it never answered."""
    candidates = [c for c in claims if c.has_valid_quote]
    if not candidates:
        return 0
    # Found on Finn's runs: at low effort the checker often answered only claim 1 of a long
    # list (a third of answers in November, all four on 24 Nov). Asked VERIFY_GROUP at a time
    # it answers them all; the ones it still skips are asked once more, then stay unverified.
    verdicts: dict[int, prompts.VerdictOut] = {}
    _ask_in_groups(router, candidates, list(range(1, len(candidates) + 1)), verdicts, budget,
                   sink, batch_key)  # fmt: skip
    skipped = [n for n in range(1, len(candidates) + 1) if n not in verdicts]
    if skipped:
        # Asked live even in a batch run (D110): a whole batch round, 5 to 7 minutes, for the
        # few facts the checker skipped cost more time than the half price saved.
        _ask_in_groups(router, [candidates[n - 1] for n in skipped], skipped, verdicts, budget,
                       sink, None)  # fmt: skip
    unchecked = 0
    for number, claim in enumerate(candidates, start=1):
        verdict = verdicts.get(number)
        if verdict is None:
            unchecked += 1
            continue  # unchecked stays unverified
        if verdict.verdict == "supported":
            claim.status = "verified"
        elif verdict.verdict == "partial":
            claim.status = "inferred"
        else:
            claim.status = "unverified"
        claim.note = verdict.note[:500]
    return unchecked


VERIFY_GROUP = 10
VERIFY_THREADS = 4  # groups asked at once in a live run


def _ask_in_groups(
    router: Router,
    claims: list[_Checked],
    numbers: list[int],
    verdicts: dict[int, prompts.VerdictOut],
    budget: Budget,
    sink: Sink,
    batch_key: BatchKey | None,
) -> None:
    """Ask about `claims` (whose numbers in the full list are `numbers`) VERIFY_GROUP at a
    time, filling `verdicts`. In a list run every group is queued before the run waits, so
    the groups share one batch round instead of waiting one after another."""
    starts = list(range(0, len(claims), VERIFY_GROUP))
    if batch_key is None and len(starts) > 1:
        # Live: the groups are asked at once (D110), about 5 seconds instead of 5 per group.
        with ThreadPoolExecutor(max_workers=min(VERIFY_THREADS, len(starts))) as pool:
            jobs = [
                pool.submit(_ask_verdicts, router, claims[s : s + VERIFY_GROUP], budget, sink, None)
                for s in starts
            ]
        failure: Exception | None = None
        for start, job in zip(starts, jobs, strict=True):
            try:
                answers = job.result()
            except (CustomerCapError, LLMUnavailableError) as exc:
                failure = failure or exc
                continue
            for n, verdict in answers.items():
                verdicts[numbers[start + n - 1]] = verdict
        if failure is not None:
            raise failure
        return
    waiting: AwaitingBatchError | None = None
    for start in starts:
        group = claims[start : start + VERIFY_GROUP]
        try:
            answers = _ask_verdicts(router, group, budget, sink, batch_key)
        except AwaitingBatchError as exc:
            waiting = exc
            continue
        for n, verdict in answers.items():
            verdicts[numbers[start + n - 1]] = verdict
    if waiting is not None:
        raise waiting


def _ask_verdicts(
    router: Router,
    claims: list[_Checked],
    budget: Budget,
    sink: Sink,
    batch_key: BatchKey | None,
) -> dict[int, prompts.VerdictOut]:
    lines: list[str] = []
    for number, claim in enumerate(claims, start=1):
        quotes = " | ".join(f'"{q}"' for _, q, found in claim.quotes if found)
        lines.append(f"{number}. Claim: {claim.out.text}\n   Quotes: {quotes}")
    count = f"There are {len(claims)} claims. Give exactly one result for each, 1 to {len(claims)}."
    result = router.run(
        "verify",
        system=prompts.VERIFY_SYSTEM,
        content=[
            {"type": "text", "text": "<claims>\n" + "\n".join(lines) + "\n</claims>\n" + count}
        ],
        output=prompts.VerificationOut,
        prompt_version=prompts.VERIFY_VERSION,
        budget=budget,
        sink=sink,
        batch_key=batch_key,
    )
    return {r.claim: r for r in result.results if 1 <= r.claim <= len(claims)}


def _store(ctx: StepContext, claims: list[_Checked], by_id: dict[str, Doc]) -> None:
    now = dt.datetime.now(dt.UTC)
    for item in claims:
        dates = [d.posted_at for d, _, found in item.quotes if found and d.posted_at]
        observed = max(dates) if dates else None
        claim = Claim(
            tenant_id=ctx.customer.tenant_id,
            run_id=ctx.run.id,
            customer_id=ctx.customer.id,
            field=item.out.field,
            text=item.out.text,
            status=item.status if item.has_valid_quote else "unverified",
            basis="text",
            reasoning=item.note or (None if item.has_valid_quote else "No exact quote found"),
            # Their own site and accounts (SI-7); Google reviews are their customers' words.
            self_reported=not all(d.label.startswith("Google") for d, _, f in item.quotes if f),
            observed_at=observed,
            stale=bool(observed and now - observed > dt.timedelta(days=STALE_AFTER_DAYS)),
        )
        ctx.db.add(claim)
        ctx.db.flush()
        for doc, quote, found in item.quotes:
            ctx.db.add(
                Evidence(
                    tenant_id=ctx.customer.tenant_id,
                    claim_id=claim.id,
                    source_type=doc.kind,
                    page_id=doc.row_id if doc.kind == "page" else None,
                    post_id=doc.row_id if doc.kind == "post" else None,
                    quote=quote,
                    quote_found=found,
                    accessed_at=now,
                )
            )


@dataclass(frozen=True, slots=True)
class _Seen:
    """One thing the model saw in a post's image, kept until the writes after every call."""

    doc: Doc
    field: str
    text: str
    description: str


def _images_or_gap(
    ctx: StepContext, docs: list[Doc], budget: Budget, sink: Sink, name: str | None
) -> tuple[list[_Seen], str | None]:
    """The images, or the gap that says why not. Safe on a worker thread: no database."""
    try:
        return _images(ctx, docs, budget, sink, name), None
    except CustomerCapError:
        return [], "Per-customer cost cap reached; images were not analyzed"
    except LLMUnavailableError:
        return [], "Images could not be analyzed"


def _images(
    ctx: StepContext, docs: list[Doc], budget: Budget, sink: Sink, name: str | None
) -> list[_Seen]:
    if ctx.llm is None or not ctx.llm.available("images"):
        return []
    content: list[dict[str, Any]] = []
    used: list[Doc] = []
    for doc in docs:
        if len(used) >= ctx.settings.llm_images_per_customer:
            break
        if doc.kind != "post" or not doc.thumbnail_url:
            continue
        source = inline_image(ctx, doc.thumbnail_url)
        if source is None:
            continue
        content.append({"type": "text", "text": f"Image from post {doc.id}:"})
        content.append({"type": "image", "source": source})
        used.append(doc)
    if not used:
        return []
    result = ctx.llm.run(
        "images",
        system=prompts.IMAGES_SYSTEM,
        content=content,
        output=prompts.ImagesOut,
        prompt_version=prompts.IMAGES_VERSION,
        budget=budget,
        sink=sink,
        # Asked live, never batched: a queued batch request would keep the picture in the
        # database, and Culet stores links to posts, never their media.
        batch_key=None,
    )
    by_id = {d.id: d for d in used}
    seen: list[_Seen] = []
    for obs in result.observations:
        doc = by_id.get(obs.doc.strip().upper())
        text = " ".join((obs.claim or "").split())[:500]
        if doc is None or not text or is_sensitive(f"{text} {obs.description}", name):
            continue
        seen.append(_Seen(doc, obs.field, text, obs.description))
    return seen


IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")
IMAGE_EDGE = 1024  # longest side sent to the model; jewellery reads fine at this size


def inline_image(ctx: StepContext, url: str) -> dict[str, str] | None:
    """A post image as inline data, fetched by Culet's own crawler so robots.txt and the
    address guard apply as for any page (D109). The model service refused image links that a
    site's robots.txt closes (Instagram's image servers do), and one refused link failed the
    images of the whole customer; now such an image is skipped. Read in memory, never kept."""
    try:
        got = ctx.fetcher.fetch(url, accept=IMAGE_TYPES)
    except FetchError:
        return None
    if got.status >= 400 or got.truncated or not got.body:
        return None
    try:
        with Image.open(io.BytesIO(got.body)) as img:
            img.thumbnail((IMAGE_EDGE, IMAGE_EDGE))
            out = io.BytesIO()
            img.convert("RGB").save(out, "JPEG", quality=80)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    data = base64.b64encode(out.getvalue()).decode("ascii")
    return {"type": "base64", "media_type": "image/jpeg", "data": data}


def _store_images(ctx: StepContext, seen: list[_Seen]) -> None:
    now = dt.datetime.now(dt.UTC)
    for item in seen:
        doc = item.doc
        claim = Claim(
            tenant_id=ctx.customer.tenant_id,
            run_id=ctx.run.id,
            customer_id=ctx.customer.id,
            field=item.field,
            text=item.text,
            status="inferred",  # FR-13: image-based claims are always inferred
            basis="image",
            self_reported=True,
            observed_at=doc.posted_at,
            stale=bool(doc.posted_at and now - doc.posted_at > dt.timedelta(days=STALE_AFTER_DAYS)),
        )
        ctx.db.add(claim)
        ctx.db.flush()
        ctx.db.add(
            Evidence(
                tenant_id=ctx.customer.tenant_id,
                claim_id=claim.id,
                source_type="post",
                post_id=doc.row_id,
                quote=None,
                quote_found=False,
                image_description=item.description[:600],
                accessed_at=now,
            )
        )


def content_stats(ctx: StepContext) -> dict[str, Any]:
    """FR-12 numbers computed in code, not by the model."""
    now = dt.datetime.now(dt.UTC)
    stats: dict[str, Any] = {"computed_at": now.isoformat(), "platforms": {}}
    rows = ctx.db.execute(
        select(SocialPost, SocialAccount.platform)
        .join(SocialAccount, SocialAccount.id == SocialPost.account_id)
        .where(SocialAccount.customer_id == ctx.customer.id, SocialAccount.status == "accepted")
        .order_by(SocialPost.posted_at)
    ).all()
    by_platform: dict[str, list[SocialPost]] = {}
    for post, platform in rows:
        by_platform.setdefault(platform, []).append(post)
    for platform, posts in by_platform.items():
        recent = [p for p in posts if now - p.posted_at <= dt.timedelta(days=90)]
        likes = [engagement(p.metrics) for p in posts]
        half = len(likes) // 2
        older, newer = likes[:half], likes[half:]
        trend = None
        if older and newer:
            before, after = sum(older) / len(older), sum(newer) / len(newer)
            trend = "up" if after > before * 1.15 else "down" if after < before * 0.85 else "flat"
        tags: Counter[str] = Counter(t for p in posts for t in p.hashtags)
        formats: Counter[str] = Counter((p.media_type or "unknown").lower() for p in posts)
        stats["platforms"][platform] = {
            "posts_stored": len(posts),
            "posts_last_90_days": len(recent),
            "posts_per_month": round(len(recent) / 3, 1),
            "last_post": posts[-1].posted_at.isoformat() if posts else None,
            "formats": dict(formats.most_common()),
            "top_hashtags": [t for t, _ in tags.most_common(10)],
            "avg_engagement": round(sum(likes) / len(likes), 1) if likes else None,
            "engagement_trend": trend,
        }
    return stats


def tenant_month_left(ctx: StepContext) -> Decimal | None:
    tenant = ctx.db.get(Tenant, ctx.customer.tenant_id)
    return month_left(ctx.db, tenant) if tenant is not None else None


def batch_key_for(ctx: StepContext) -> BatchKey | None:
    """List runs send model requests through the Message Batches API (half price) only when
    the tenant chose it in Settings (D110): every batch round waits 4-7 minutes, and a
    customer needs three or four rounds one after another. A single company looked up on its
    own is always answered live."""
    if not ctx.settings.llm_batch_mode:
        return None
    if not tenant_settings.for_tenant(ctx.db, ctx.customer.tenant_id).batch_ai:
        return None
    batch = ctx.db.get(ImportBatch, ctx.run.batch_id)
    if batch is None or batch.row_count <= 1 or batch.is_chat:  # Ask Culet waits for no one
        return None
    return BatchKey(ctx.customer.tenant_id, ctx.run.id, ctx.customer.id)


def ledger_sink(ctx: StepContext) -> Sink:
    """Write each call to the ledger immediately, in its own transaction, so spend is
    recorded even if the step later fails and rolls back."""
    run_id, customer_id, tenant_id = ctx.run.id, ctx.customer.id, ctx.customer.tenant_id

    def write(call: CallLog) -> None:
        with system_session() as db:
            db.add(
                LLMCall(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    customer_id=customer_id,
                    task=call.task,
                    provider=call.provider,
                    model=call.model,
                    prompt_version=call.prompt_version,
                    input_tokens=call.input_tokens,
                    output_tokens=call.output_tokens,
                    cache_read_tokens=call.cache_read_tokens,
                    cache_write_tokens=call.cache_write_tokens,
                    cost_inr=call.cost_inr,
                    latency_ms=call.latency_ms,
                    status=call.status,
                    stop_reason=call.stop_reason,
                    error=call.error,
                )
            )
            db.commit()

    return write
