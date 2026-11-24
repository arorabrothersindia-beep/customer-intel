"""The fact checker is asked again for claims it skipped (found on Finn's run: 1 of 25 answered)."""

import json
import threading
import time
from decimal import Decimal
from typing import Any

from app.config import get_settings
from app.llm.router import Budget, CallLog, Completion, Router
from app.research import prompts
from app.research.analyze import Doc, _Checked, _verify  # pyright: ignore[reportPrivateUsage]

DOC = Doc("S1", "page", None, "We sell lab-grown diamonds. We sell bridal rings.", "url", None)


def _claim(text: str) -> _Checked:
    out = prompts.ClaimOut(field="product", text=text, evidence=[])
    return _Checked(out, [(DOC, text, True)])


class Lazy:
    """Answers only claim 1 the first time, then the rest when asked again."""

    name = "fake"

    def __init__(self) -> None:
        self.asked: list[str] = []

    def complete(self, **kw: Any) -> Completion:
        text: str = kw["content"][0]["text"]
        self.asked.append(text)
        count = text.count("Claim:")
        results = [{"claim": 1, "verdict": "supported", "note": ""}]
        if len(self.asked) > 1:
            results = [{"claim": n, "verdict": "partial", "note": ""} for n in range(1, count + 1)]
        return Completion(json.dumps({"results": results}), "end_turn", 10, 10)


def test_skipped_claims_are_asked_again() -> None:
    claims = [_claim("Sells lab-grown diamonds."), _claim("Sells bridal rings."),
              _claim("Sells loose stones.")]  # fmt: skip
    model = Lazy()
    logs: list[CallLog] = []
    _verify(Router(model, get_settings()), claims, Budget(Decimal(15), None), logs.append)

    assert [c.status for c in claims] == ["verified", "inferred", "inferred"]
    assert len(model.asked) == 2
    assert "There are 3 claims" in model.asked[0]
    assert "There are 2 claims" in model.asked[1]  # only the two it skipped


class Grouped:
    """Answers every claim it is asked about, as long as the list is short (D109)."""

    name = "fake"

    def __init__(self) -> None:
        self.counts: list[int] = []

    def complete(self, **kw: Any) -> Completion:
        text: str = kw["content"][0]["text"]
        count = text.count("Claim:")
        self.counts.append(count)
        results = [
            {"claim": n, "verdict": "supported" if "verified" in line else "partial", "note": ""}
            for n, line in enumerate([ln for ln in text.splitlines() if "Claim:" in ln], start=1)
        ]
        return Completion(json.dumps({"results": results}), "end_turn", 10, 10)


def test_a_long_list_is_checked_in_groups_and_each_answer_lands_on_its_claim() -> None:
    claims = [_claim(f"Fact {n} {'verified' if n % 2 else 'partial'}.") for n in range(1, 26)]
    model = Grouped()
    unchecked = _verify(Router(model, get_settings()), claims, Budget(Decimal(15), None),
                        lambda call: None)  # fmt: skip
    assert unchecked == 0
    assert sorted(model.counts) == [5, 10, 10]  # asked at once in a live run (D110)
    assert [c.status for c in claims] == ["verified" if n % 2 else "inferred" for n in range(1, 26)]


class Slow(Grouped):
    """Answers like Grouped, but each answer takes a moment, and records how many overlap."""

    def __init__(self) -> None:
        super().__init__()
        self.lock = threading.Lock()
        self.running = 0
        self.most = 0

    def complete(self, **kw: Any) -> Completion:
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.2)
        try:
            return super().complete(**kw)
        finally:
            with self.lock:
                self.running -= 1


def test_live_groups_are_asked_at_once_and_charged_once_each() -> None:
    claims = [_claim(f"Fact {n} verified.") for n in range(1, 31)]
    model = Slow()
    budget = Budget(Decimal(15), None)
    started = time.monotonic()
    _verify(Router(model, get_settings()), claims, budget, lambda call: None)
    assert model.most == 3  # three groups of ten at the same time
    assert time.monotonic() - started < 0.55  # not three waits one after another
    assert len(budget.calls) == 3
    assert budget.spent_inr == sum((c.cost_inr for c in budget.calls), Decimal(0))
    assert all(c.status == "verified" for c in claims)
