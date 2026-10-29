"""The fact checker is asked again for claims it skipped (found on Finn's run: 1 of 25 answered)."""

import json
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
