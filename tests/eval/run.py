"""Accuracy eval: `uv run python -m tests.eval.run [--dry-run] [--golden FILE] [--compare FILE]`.

A real run uses the settings in .env (search provider, models, crawler) and makes the same
paid calls as the worker, so it only starts with EVAL=1 set. `--dry-run` needs nothing: fake
websites, search and model (tests/eval/dryrun.py) score golden/template.json.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.research import prompts
from tests.eval.golden import GoldenCompany, GoldenError, load_golden
from tests.eval.harness import CompanyRun, Tools, run_company
from tests.eval.report import company_json, compare, score, summary, table

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "golden" / "template.json"
GOLDEN = HERE / "golden" / "golden.json"
RESULTS = HERE / "results"
FORMAT = 1


class CachedSearch:
    """Search results kept in a file and reused (D73): two runs compared on the same results, so
    a difference comes from the code, not from what the search engine returned that hour. A
    query not in the file is searched live and added. Costs are reported as first paid."""

    def __init__(self, inner: Any, path: Path) -> None:
        self.inner, self.path, self.name = inner, path, inner.name
        self.data: dict[str, Any] = (
            json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        )

    def search(self, query: str, *, country: str | None) -> tuple[Any, Any]:
        from app.research.search import SearchCall, SearchHit

        key = f"{country or ''}|{query}"
        if key not in self.data:
            hits, call = self.inner.search(query, country=country)
            self.data[key] = {
                "hits": [{"url": h.url, "title": h.title} for h in hits],
                "cost_inr": str(call.cost_inr),
            }
            self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        item = self.data[key]
        hits = [SearchHit(h["url"], h["title"]) for h in item["hits"]]
        return hits, SearchCall(self.name, len(hits), Decimal(item["cost_inr"]), 0, "ok")


def live_tools(settings: Settings) -> Tools:
    """The worker's own fetcher, crawler, search and model router, from settings."""
    from app.crawl.site import Crawl4AIFetcher
    from app.research.search import get_search
    from app.worker import make_fetcher, make_router

    fetcher = make_fetcher(settings)
    crawler = (
        Crawl4AIFetcher(settings.crawl4ai_url)
        if settings.crawler_backend == "crawl4ai"
        else fetcher
    )
    return Tools(fetcher, crawler, get_search(settings), make_router(settings))


def settings_snapshot(settings: Settings, tools: Tools) -> dict[str, Any]:
    """What decides the results, so two runs can be compared. No keys or secrets."""
    routes = {task: settings.llm_route(task).model_dump() for task in ("extract", "verify")}
    models = {m for r in routes.values() for m in (r["model"], r["fallback_model"]) if m}
    providers = sorted(tools.llm.providers or {}) if tools.llm and tools.llm.providers else []
    if tools.llm is not None and tools.llm.provider is not None:
        providers = [tools.llm.provider.name]
    return {
        "llm_routes": routes,
        "llm_providers": providers,
        "llm_prices_usd": {
            m: p.model_dump(mode="json") for m, p in settings.llm_prices_usd.items() if m in models
        },
        "llm_local_model": settings.local_model,
        "ollama_num_ctx": settings.ollama_num_ctx,
        "llm_max_input_chars": settings.llm_max_input_chars,
        "prompt_versions": {"extract": prompts.EXTRACT_VERSION, "verify": prompts.VERIFY_VERSION},
        "search": tools.search.name if tools.search else None,
        "search_provider": settings.search_provider,
        "search_fallback": settings.search_fallback,
        "search_results": settings.search_results,
        "search_trade_terms": settings.search_trade_terms,
        "search_inr_per_query": str(settings.search_inr_per_query),
        "crawler_backend": settings.crawler_backend,
        "crawl_max_pages": settings.crawl_max_pages,
        "website_confirm_threshold": settings.website_confirm_threshold,
        "website_review_floor": settings.website_review_floor,
        "per_customer_cap_inr": str(settings.per_customer_cap_inr),
        "inr_per_usd": str(settings.inr_per_usd),
    }


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            done = subprocess.run(  # noqa: S603
                ["git", *args],  # noqa: S607
                cwd=HERE,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout.strip()

    status = git("status", "--porcelain")
    return {"commit": git("rev-parse", "--short", "HEAD"), "dirty": bool(status)}


def evaluate(
    companies: list[GoldenCompany],
    tools: Tools,
    settings: Settings,
    *,
    progress: bool = True,
    max_inr: float | None = None,
    crawl_supplied: bool = False,
) -> list[CompanyRun]:
    runs: list[CompanyRun] = []
    spent = 0.0
    for number, company in enumerate(companies, start=1):
        if max_inr is not None and spent >= max_inr:
            print(f"Stopped at the spend cap: {spent:.2f} INR of {max_inr:.2f}", file=sys.stderr)
            break
        if progress:
            print(f"[{number}/{len(companies)}] {company.id}", file=sys.stderr, flush=True)
        run = run_company(company, tools, settings, crawl_supplied=crawl_supplied)
        spent += float(run.search_cost_inr + run.llm_cost_inr)
        runs.append(run)
    return runs


def results_json(
    runs: list[CompanyRun],
    *,
    settings: Settings,
    tools: Tools,
    golden: Path,
    dry_run: bool,
    label: str | None,
    started: dt.datetime,
    keep_claims: bool,
) -> dict[str, Any]:
    scores = [score(r) for r in runs]
    return {
        "format": FORMAT,
        "label": label,
        "dry_run": dry_run,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "golden": {
            "path": str(golden),
            "sha256": hashlib.sha256(golden.read_bytes()).hexdigest()[:16],
            "companies": len(runs),
        },
        "git": git_state(),
        "settings": settings_snapshot(settings, tools),
        "summary": summary(scores, settings.inr_per_usd),
        "companies": [company_json(s, keep_claims=keep_claims) for s in scores],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.eval.run", description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="fake web, search and model")
    parser.add_argument(
        "--golden",
        type=Path,
        help="golden-set file (default: golden.json; template.json with --dry-run)",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="ID",
        help="score just this company id (repeatable)",
    )
    parser.add_argument(
        "--max-inr",
        type=float,
        default=None,
        help="stop starting new companies once this many rupees are spent (D73)",
    )
    parser.add_argument(
        "--no-llm", action="store_true", help="websites and profiles only; no model calls"
    )
    parser.add_argument(
        "--crawl-supplied",
        action="store_true",
        help="crawl the website on file even when it is left for Review: scores fact "
        "extraction apart from website scoring (golden/facts.json)",
    )
    parser.add_argument(
        "--search-cache",
        type=Path,
        help="reuse search results from this file (and add new ones), for a fair comparison",
    )
    parser.add_argument("--label", help="name for this run, e.g. m1-baseline")
    parser.add_argument("--out", type=Path, default=RESULTS, help="folder for the results file")
    parser.add_argument(
        "--compare",
        type=Path,
        metavar="FILE",
        help="earlier results file to compare the summary with",
    )
    parser.add_argument(
        "--keep-claims",
        action="store_true",
        help="write each claim's text to the results file (may name people)",
    )
    args = parser.parse_args(argv)

    if not args.dry_run and os.environ.get("EVAL") != "1":
        print(
            "A real eval makes paid search and model calls. Set EVAL=1 to run it\n"
            '(PowerShell: $env:EVAL = "1"), or use --dry-run.',
            file=sys.stderr,
        )
        return 2
    golden: Path = args.golden or (TEMPLATE if args.dry_run else GOLDEN)
    try:
        companies = load_golden(golden)
    except GoldenError as exc:
        print(f"Golden set {golden} is not valid:\n{exc}", file=sys.stderr)
        return 2
    if args.only:
        companies = [c for c in companies if c.id in set(args.only)]
        if not companies:
            print(f"No company with id {', '.join(args.only)}", file=sys.stderr)
            return 2

    if args.dry_run:
        from tests.eval.dryrun import dry_settings, dry_tools

        settings = dry_settings()
        tools = dry_tools(settings)
    else:
        settings = get_settings()
        tools = live_tools(settings)
        if args.search_cache and tools.search is not None:
            tools.search = CachedSearch(tools.search, args.search_cache)
        if args.no_llm:
            tools.llm = None
        elif tools.llm is None:
            print("No language model is configured: facts will not be scored.", file=sys.stderr)
        if tools.search is None:
            print(f"Website search is not set up ({settings.search_provider}).", file=sys.stderr)

    started = dt.datetime.now(dt.UTC)
    runs = evaluate(
        companies, tools, settings, max_inr=args.max_inr, crawl_supplied=args.crawl_supplied
    )
    result = results_json(
        runs,
        settings=settings,
        tools=tools,
        golden=golden,
        dry_run=args.dry_run,
        label=args.label,
        started=started,
        keep_claims=args.keep_claims,
    )
    print(table([score(r) for r in runs], result["summary"]))

    args.out.mkdir(parents=True, exist_ok=True)
    name = f"{started:%Y%m%d-%H%M%S}{'-dry' if args.dry_run else ''}"
    if args.label:
        name += "-" + "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in args.label)
    path = args.out / f"{name}.json"
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"\nResults: {path}")

    if args.compare:
        before = json.loads(args.compare.read_text(encoding="utf-8"))
        if before.get("golden", {}).get("sha256") != result["golden"]["sha256"]:
            print("\nNote: the golden set changed since that run; compare with care.")
        print(f"\nCompared with {args.compare}:\n{compare(result['summary'], before['summary'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
