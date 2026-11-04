"""Scores of one eval run: per company, the summary, the stdout table and the JSON results."""

import statistics
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from tests.eval.harness import CompanyRun
from tests.eval.scoring import (
    CallStats,
    FactMatch,
    SetScore,
    WebsiteVerdict,
    match_fact,
    ratio,
    rejected_hit,
    social_false_accepts,
    social_score,
    website_verdict,
)

# Summary metrics where a lower number is better (for the comparison arrows).
LOWER_IS_BETTER = {
    "website_wrong_confirmed",
    "website_rejected_hit",
    "social_false_accepts",
    "cost_inr_per_company",
    "cost_usd_per_company",
    "seconds_per_company",
    "seconds_max",
    "llm_ms_per_call",
    "llm_errors",
}
# Counts and totals that are neither better nor worse when they move.
NEUTRAL = {
    "companies",
    "facts_expected",
    "claims",
    "llm_calls",
    "cost_inr_total",
    "search_cost_inr",
    "llm_cost_inr",
}


@dataclass
class CompanyScore:
    run: CompanyRun
    website: WebsiteVerdict
    social: SetScore
    facts: list[FactMatch]
    calls: CallStats
    rejected_hit: bool = False
    social_false: int = 0

    @property
    def facts_verified(self) -> int:
        return sum(1 for f in self.facts if f.status == "verified")

    @property
    def facts_any(self) -> int:
        return sum(1 for f in self.facts if f.found)

    @property
    def cost_inr(self) -> Decimal:
        return self.run.search_cost_inr + self.run.llm_cost_inr


def score(run: CompanyRun) -> CompanyScore:
    company = run.company
    calls = CallStats()
    for call in run.llm_calls:
        calls.add(call.status, call.cost_inr, call.latency_ms)
    return CompanyScore(
        run=run,
        website=website_verdict(company.expected_website, run.outcome, run.website),
        social=social_score(company.expected_social, run.social),
        facts=[match_fact(fact, run.claims) for fact in company.expected_facts],
        calls=calls,
        rejected_hit=rejected_hit(company.not_website, run.outcome, run.website),
        social_false=social_false_accepts(company.not_social, run.social),
    )


def summary(scores: list[CompanyScore], inr_per_usd: Decimal) -> dict[str, Any]:
    n = len(scores)
    verdicts = [s.website for s in scores]
    social = sum((s.social for s in scores), SetScore(0, 0, 0))
    calls = CallStats()
    for s in scores:
        for call in s.run.llm_calls:
            calls.add(call.status, call.cost_inr, call.latency_ms)
    claims = [c for s in scores for c in s.run.claims]
    facts = sum(len(s.facts) for s in scores)
    cost = sum((s.cost_inr for s in scores), Decimal(0))
    seconds = [s.run.seconds for s in scores]
    return {
        "companies": n,
        "website_accuracy": ratio(verdicts.count("correct"), n),
        "website_found": ratio(verdicts.count("correct") + verdicts.count("review"), n),
        "website_wrong_confirmed": sum(
            1 for s in scores if s.website == "wrong" and s.run.outcome == "confirmed"
        ),
        "website_rejected_hit": sum(1 for s in scores if s.rejected_hit),
        "website_review_rate": ratio(sum(1 for s in scores if s.run.outcome == "review"), n),
        "social_precision": social.precision,
        "social_recall": social.recall,
        "social_false_accepts": sum(s.social_false for s in scores),
        "social_review_left": sum(len(s.run.social_review) for s in scores),
        "facts_expected": facts,
        "fact_recall": ratio(sum(s.facts_verified for s in scores), facts),
        "fact_recall_with_inferred": ratio(sum(s.facts_any for s in scores), facts),
        "claims": len(claims),
        "claims_quoted_rate": ratio(sum(1 for c in claims if c.quotes), len(claims)),
        "claims_verified_rate": ratio(
            sum(1 for c in claims if c.status == "verified"), len(claims)
        ),
        "llm_calls": calls.calls,
        "json_valid_rate": calls.json_valid_rate,
        "llm_errors": calls.error + calls.refused,
        "llm_ms_per_call": round(calls.latency_ms / calls.calls) if calls.calls else None,
        "cost_inr_total": float(cost),
        "cost_inr_per_company": float(cost / n) if n else None,
        "cost_usd_per_company": float(cost / n / inr_per_usd) if n else None,
        "search_cost_inr": float(sum((s.run.search_cost_inr for s in scores), Decimal(0))),
        "llm_cost_inr": float(calls.cost_inr),
        "seconds_per_company": round(statistics.mean(seconds), 2) if seconds else None,
        "seconds_max": max(seconds, default=None),
    }


def company_json(s: CompanyScore, *, keep_claims: bool) -> dict[str, Any]:
    run, company = s.run, s.run.company
    item: dict[str, Any] = {
        "id": company.id,
        "website": {
            "verdict": s.website,
            "outcome": run.outcome,
            "found": run.website,
            "expected": company.expected_website,
            "confidence": run.confidence,
        },
        "pages_crawled": run.pages,
        "social": {
            "found": run.social,
            "review": run.social_review,
            "expected": list(company.expected_social),
            "hits": s.social.hits,
            "precision": s.social.precision,
            "recall": s.social.recall,
        },
        "facts": [
            {"fact": f.fact, "status": f.status, "how": f.how, "score": round(f.score, 1)}
            for f in s.facts
        ],
        "claims": {
            "total": len(run.claims),
            "quoted": sum(1 for c in run.claims if c.quotes),
            "verified": sum(1 for c in run.claims if c.status == "verified"),
            "inferred": sum(1 for c in run.claims if c.status == "inferred"),
        },
        "llm": {
            "calls": s.calls.calls,
            "ok": s.calls.ok,
            "invalid": s.calls.invalid,
            "refused": s.calls.refused,
            "error": s.calls.error,
            "json_valid_rate": s.calls.json_valid_rate,
            "latency_ms": s.calls.latency_ms,
            "by_call": [
                {
                    "task": c.task,
                    "model": c.model,
                    "status": c.status,
                    "latency_ms": c.latency_ms,
                    "input_tokens": c.input_tokens,
                    "output_tokens": c.output_tokens,
                    "cost_inr": float(c.cost_inr),
                }
                for c in run.llm_calls
            ],
        },
        "searches": [
            {
                "adapter": c.adapter,
                "status": c.status,
                "results": c.results,
                "latency_ms": c.latency_ms,
                "cost_inr": float(c.cost_inr),
            }
            for c in run.searches
        ],
        "cost_inr": float(s.cost_inr),
        "seconds": run.seconds,
        "gaps": run.gaps,
    }
    if keep_claims:  # website text can name people; kept only when asked for
        item["claim_list"] = [
            {"field": c.field, "status": c.status, "text": c.text} for c in run.claims
        ]
    return item


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def _num(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def table(scores: list[CompanyScore], totals: dict[str, Any]) -> str:
    header = (
        "company",
        "website",
        "outcome",
        "conf",
        "pages",
        "social h/f/e",
        "facts v/any/n",
        "claims q/v/n",
        "json",
        "INR",
        "secs",
    )
    rows: list[tuple[str, ...]] = [header]
    for s in scores:
        run = s.run
        claims = run.claims
        rows.append(
            (
                run.company.id[:28],
                s.website,
                run.outcome,
                f"{run.confidence:.2f}",
                str(run.pages),
                f"{s.social.hits}/{s.social.found}/{s.social.expected}",
                f"{s.facts_verified}/{s.facts_any}/{len(s.facts)}",
                f"{sum(1 for c in claims if c.quotes)}/"
                f"{sum(1 for c in claims if c.status == 'verified')}/{len(claims)}",
                _pct(s.calls.json_valid_rate),
                f"{s.cost_inr:.2f}",
                f"{run.seconds:.1f}",
            )
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(header))]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)) for row in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))
    t = totals
    lines += [
        "",
        f"companies              {t['companies']}",
        f"website accuracy       {_pct(t['website_accuracy'])}   (right site found incl. review: "
        f"{_pct(t['website_found'])}; wrong site confirmed: {t['website_wrong_confirmed']})",
        f"social links           precision {_pct(t['social_precision'])}   "
        f"recall {_pct(t['social_recall'])}",
        f"fact recall            {_pct(t['fact_recall'])} verified   "
        f"{_pct(t['fact_recall_with_inferred'])} incl. inferred   ({t['facts_expected']} facts)",
        f"claims                 {t['claims']}   quoted verbatim {_pct(t['claims_quoted_rate'])}"
        f"   verified {_pct(t['claims_verified_rate'])}",
        f"LLM calls              {t['llm_calls']}   JSON valid {_pct(t['json_valid_rate'])}   "
        f"errors {t['llm_errors']}   {_num(t['llm_ms_per_call'], 0)} ms/call",
        f"cost per company       INR {_num(t['cost_inr_per_company'])}   "
        f"USD {_num(t['cost_usd_per_company'], 4)}   (search INR {t['search_cost_inr']:.2f}, "
        f"LLM INR {t['llm_cost_inr']:.2f})",
        f"time per company       {_num(t['seconds_per_company'], 1)} s (max "
        f"{_num(t['seconds_max'], 1)} s)",
    ]
    return "\n".join(lines)


def compare(now: dict[str, Any], before: dict[str, Any]) -> str:
    """Summary metrics side by side with an earlier results file."""
    lines = [f"{'metric':<28}{'before':>12}{'now':>12}"]
    for key, value in now.items():
        old: object = before.get(key)
        if not isinstance(value, int | float) or not isinstance(old, int | float):
            continue
        delta = float(value) - float(old)
        better = (delta < 0) if key in LOWER_IS_BETTER else (delta > 0)
        if abs(delta) < 1e-9:
            mark = ""
        elif key in NEUTRAL:
            mark = "  changed"
        else:
            mark = "  better" if better else "  WORSE"
        lines.append(f"{key:<28}{float(old):>12.4g}{float(value):>12.4g}{mark}")
    return "\n".join(lines)
