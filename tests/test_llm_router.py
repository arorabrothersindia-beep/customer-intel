import json
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel

from app.config import get_settings
from app.llm.router import (
    Budget,
    BudgetExhaustedError,
    CallLog,
    Completion,
    CustomerCapError,
    LLMUnavailableError,
    ProviderError,
    Router,
    strict_schema,
)
from app.research.analyze import is_sensitive, normalize, quote_found


class Answer(BaseModel):
    value: str
    items: list[str]


class ScriptedLLM:
    """Answers per model from a script: Completion, ProviderError, or a callable."""

    name = "fake"

    def __init__(self, script: dict[str, list[Any]]) -> None:
        self.script = script
        self.requests: list[dict[str, Any]] = []

    def complete(self, **kwargs: Any) -> Completion:
        self.requests.append(kwargs)
        answer = self.script[kwargs["model"]].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(data: dict[str, Any], tokens: tuple[int, int] = (1000, 200)) -> Completion:
    return Completion(json.dumps(data), "end_turn", tokens[0], tokens[1])


def _run(llm: ScriptedLLM, budget: Budget | None = None) -> tuple[Answer, list[CallLog]]:
    logs: list[CallLog] = []
    router = Router(llm, get_settings())
    result = router.run(
        "extract",
        system="sys",
        content=[{"type": "text", "text": "hello"}],
        output=Answer,
        prompt_version="v1",
        budget=budget or Budget(Decimal(15), None),
        sink=logs.append,
    )
    return result, logs


def test_valid_answer_is_parsed_logged_and_priced() -> None:
    llm = ScriptedLLM({"claude-haiku-5-5": [ok({"value": "x", "items": ["a"]}, (10_000, 2_000))]})

    result, logs = _run(llm)

    assert result == Answer(value="x", items=["a"])
    (call,) = logs
    assert (call.model, call.status, call.prompt_version) == ("claude-haiku-5-5", "ok", "v1")
    # (10,000 x $0.10 + 2,000 x $0.50) / 1M = $0.002 -> Rs 0.18 at Rs 90/$
    assert call.cost_inr == Decimal("0.1800")
    sent = llm.requests[0]
    assert sent["effort"] == "low"
    assert sent["schema"]["additionalProperties"] is False


def test_long_context_price_applies_above_threshold() -> None:
    llm = ScriptedLLM({"claude-haiku-5-5": [ok({"value": "x", "items": []}, (150_000, 0))]})

    _, logs = _run(llm)

    # above 100K prompt tokens Haiku 5.5 is $0.50 / M input: 150K -> $0.075 -> Rs 6.75
    assert logs[0].cost_inr == Decimal("6.7500")


@pytest.mark.parametrize(
    "failure",
    [
        Completion("not json", "end_turn", 100, 10),
        Completion('{"value": "cut off', "max_tokens", 100, 8000),
        Completion("", "refusal", 100, 0),
        ProviderError("retryable", "overloaded"),
    ],
)
def test_failures_fall_back_to_stronger_model(failure: Any) -> None:
    llm = ScriptedLLM(
        {"claude-haiku-5-5": [failure], "claude-sonnet-5-5": [ok({"value": "y", "items": []})]}
    )

    result, logs = _run(llm)

    assert result.value == "y"
    assert [c.model for c in logs] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    assert logs[0].status in ("invalid", "refused", "error")


def test_fatal_auth_error_does_not_try_fallback() -> None:
    llm = ScriptedLLM(
        {"claude-haiku-5-5": [ProviderError("fatal", "auth")], "claude-sonnet-5-5": []}
    )

    with pytest.raises(LLMUnavailableError):
        _run(llm)
    assert len(llm.requests) == 1


def test_budget_checks_happen_before_the_call() -> None:
    llm = ScriptedLLM({"claude-haiku-5-5": [], "claude-sonnet-5-5": []})

    with pytest.raises(CustomerCapError):
        _run(llm, Budget(customer_left_inr=Decimal("0.001"), month_left_inr=None))
    with pytest.raises(BudgetExhaustedError):
        _run(llm, Budget(customer_left_inr=Decimal(15), month_left_inr=Decimal("0.001")))
    assert llm.requests == []


def test_strict_schema_closes_nested_objects() -> None:
    class Inner(BaseModel):
        a: int

    class Outer(BaseModel):
        inner: list[Inner]
        note: str | None = None

    schema = strict_schema(Outer)

    assert schema["additionalProperties"] is False
    assert schema["required"] == ["inner", "note"]
    assert schema["$defs"]["Inner"]["additionalProperties"] is False


@pytest.mark.parametrize(
    ("text", "company", "sensitive"),
    [
        ("Jain Jewellers sells 22k gold bangles.", "Jain Jewellers", False),
        ("Christian Bros Gems ships to Texas.", "Christian Bros Gems", False),
        ("The owner is Jain.", "Shree Gems", True),
        ("The founder is a practising Muslim.", "Acme Jewels", True),
        ("Staff include a union member.", "Acme Jewels", True),
        ("Sells bridal sets in Surat.", None, False),
    ],
)
def test_sensitive_filter_ignores_the_customers_own_name(
    text: str, company: str | None, sensitive: bool
) -> None:
    assert is_sensitive(text, company) is sensitive


def test_quote_check_is_verbatim_modulo_typography() -> None:
    lsq, rsq, ldq, rdq, nbsp, endash = (
        chr(c) for c in (0x2018, 0x2019, 0x201C, 0x201D, 0xA0, 0x2013)
    )
    page = (
        f"Our {ldq}Hand{rsq}made{rdq}{nbsp}rings {endash} 22k gold,\n"
        "  crafted in   Surat since 1985."
    )

    assert normalize(page) == normalize(
        'Our "Hand\'made" rings - 22k gold, crafted in Surat since 1985.'
    )
    assert quote_found('"Hand\'made" rings - 22k gold', page)
    assert quote_found("crafted in Surat since 1985", page)
    assert not quote_found("crafted in Mumbai since 1985", page)  # changed word
    assert not quote_found("Surat", page)  # too short to count as evidence
    assert quote_found(f"{lsq}Our", f"{lsq}Our 'best' range") is False  # too short


def test_an_outage_pauses_the_provider_for_later_calls() -> None:
    """D73: a revoked key or a stopped local server is tried once, not by every call."""
    llm = ScriptedLLM(
        {"claude-haiku-5-5": [ProviderError("fatal", "auth: AuthenticationError", outage=True)]}
    )
    router = Router(llm, get_settings())

    def ask() -> None:
        router.run(
            "extract", system="sys", content=[{"type": "text", "text": "hello"}], output=Answer,
            prompt_version="v1", budget=Budget(Decimal(15), None), sink=lambda _: None,
        )  # fmt: skip

    for _ in range(3):
        with pytest.raises(LLMUnavailableError):
            ask()
    assert len(llm.requests) == 1  # the next two calls skipped it without waiting
    assert router.paused("fake") == "auth: AuthenticationError"
