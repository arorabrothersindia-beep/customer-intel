"""Rebuilding the golden set keeps hand-written facts. No network, no database."""

from typing import Any

from tests.eval.from_reviews import carry_facts


def company(cid: str, website: str | None, facts: list[str] | None = None) -> dict[str, Any]:
    return {"id": cid, "expected": {"website": website, "facts": facts or []}}


def test_facts_kept_while_the_site_is_the_same() -> None:
    fresh = {"companies": [company("c-1", "https://www.cobalt.test/"), company("c-2", None)]}
    old = {"companies": [company("c-1", "http://cobalt.test", ["bridal focus"])]}
    assert carry_facts(fresh, old) == 1
    assert fresh["companies"][0]["expected"]["facts"] == ["bridal focus"]


def test_facts_dropped_when_the_site_changed_or_is_gone() -> None:
    fresh = {
        "companies": [company("c-1", "https://other.test/"), company("c-2", None)],
    }
    old = {
        "companies": [
            company("c-1", "https://cobalt.test/", ["bridal focus"]),
            company("c-2", "https://finch.test/", ["wholesale"]),
        ]
    }
    assert carry_facts(fresh, old) == 0
    assert all(not c["expected"]["facts"] for c in fresh["companies"])


def test_first_file_with_facts_wins() -> None:
    fresh = {"companies": [company("c-1", "https://cobalt.test/")]}
    replaced = {"companies": [company("c-1", "https://cobalt.test/", ["retail"])]}
    facts_file = {"companies": [company("c-1", "https://cobalt.test/", ["wholesale"])]}
    assert carry_facts(fresh, replaced, facts_file, {}) == 1
    assert fresh["companies"][0]["expected"]["facts"] == ["retail"]
