"""Provider-agnostic LLM router (F14, FR-20): task -> model, fallback, schema validation,
token and cost logging per call, and budget checks before every call (FR-21).

Content from websites and posts is untrusted data. It is passed inside <document> tags,
models get no tools, and every answer must validate against a Pydantic schema.
"""

import datetime as dt
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from app.config import LLMRoute, ModelPrice, Settings

log = logging.getLogger(__name__)


class BudgetExhaustedError(Exception):
    """The tenant's monthly budget is used up; research pauses until it is raised."""


class CustomerCapError(Exception):
    """This customer's per-customer cap would be exceeded; the step records a gap."""


class LLMUnavailableError(Exception):
    """No model could produce a valid answer (errors, refusals, invalid JSON)."""


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    stop_reason: str | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    request_id: str | None = None


class ProviderError(Exception):
    def __init__(self, kind: Literal["retryable", "fatal"], message: str) -> None:
        super().__init__(message)
        self.kind = kind


class LLMProvider(Protocol):
    name: str

    def complete(
        self,
        *,
        model: str,
        system: str,
        content: list[dict[str, Any]],
        schema: dict[str, Any],
        max_tokens: int,
        effort: str,
    ) -> Completion: ...


@dataclass
class CallLog:
    """One model call, persisted to llm_calls by the caller's sink."""

    task: str
    provider: str
    model: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_inr: Decimal
    latency_ms: int
    status: Literal["ok", "invalid", "refused", "error"]
    stop_reason: str | None = None
    error: str | None = None


@dataclass
class Budget:
    """What may still be spent: per customer (FR-21 hard stop) and per tenant month."""

    customer_left_inr: Decimal
    month_left_inr: Decimal | None  # None: no monthly budget configured
    spent_inr: Decimal = Decimal(0)
    calls: list[CallLog] = field(default_factory=list[CallLog])

    def charge(self, call: CallLog) -> None:
        self.calls.append(call)
        self.spent_inr += call.cost_inr
        self.customer_left_inr -= call.cost_inr
        if self.month_left_inr is not None:
            self.month_left_inr -= call.cost_inr


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema with additionalProperties: false on every object."""
    schema = model.model_json_schema()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            obj: dict[str, Any] = node  # pyright: ignore[reportUnknownVariableType]
            if obj.get("type") == "object":
                obj.setdefault("additionalProperties", False)
                if "properties" in obj:
                    obj["required"] = list(obj["properties"])
            for value in obj.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:  # pyright: ignore[reportUnknownVariableType]
                walk(item)

    walk(schema)
    return schema


class Router:
    def __init__(self, provider: LLMProvider, settings: Settings) -> None:
        self.provider = provider
        self.settings = settings

    def cost_inr(self, model: str, completion: Completion) -> Decimal:
        price = self.settings.llm_prices_usd.get(model)
        if price is None:
            raise LLMUnavailableError(f"No price configured for {model}")
        return _cost(price, completion, self.settings.inr_per_usd)

    def estimate_inr(self, model: str, input_chars: int, max_tokens: int) -> Decimal:
        """Upper-bound estimate before a call: ~3 chars per token, full output budget."""
        price = self.settings.llm_prices_usd[model]
        guess = Completion("", None, input_tokens=input_chars // 3 + 1, output_tokens=max_tokens)
        return _cost(price, guess, self.settings.inr_per_usd)

    def run[T: BaseModel](
        self,
        task: str,
        *,
        system: str,
        content: list[dict[str, Any]],
        output: type[T],
        prompt_version: str,
        budget: Budget,
        sink: Callable[[CallLog], None],
    ) -> T:
        route: LLMRoute = self.settings.llm_routes[task]
        models: Sequence[str] = [m for m in (route.model, route.fallback_model) if m]
        schema = strict_schema(output)
        input_chars = len(system) + sum(len(json.dumps(c)) for c in content)
        last_error = "no model tried"
        for model in models:
            estimate = self.estimate_inr(model, input_chars, route.max_tokens)
            if budget.month_left_inr is not None and estimate > budget.month_left_inr:
                raise BudgetExhaustedError("Monthly budget reached")
            if estimate > budget.customer_left_inr:
                raise CustomerCapError("Per-customer cost cap reached")
            started = time.monotonic()
            try:
                completion = self.provider.complete(
                    model=model,
                    system=system,
                    content=content,
                    schema=schema,
                    max_tokens=route.max_tokens,
                    effort=route.effort,
                )
            except ProviderError as exc:
                call = self._log(task, model, prompt_version, None, started, "error", str(exc))
                budget.charge(call)
                sink(call)
                last_error = str(exc)
                if exc.kind == "fatal":
                    break
                continue
            status: Literal["ok", "invalid", "refused"] = "ok"
            parsed: T | None = None
            if completion.stop_reason == "refusal":
                status = "refused"
            else:
                try:
                    parsed = output.model_validate_json(completion.text)
                except ValidationError:
                    status = "invalid"  # includes truncation at max_tokens
            call = self._log(task, model, prompt_version, completion, started, status, None)
            budget.charge(call)
            sink(call)
            if parsed is not None:
                return parsed
            last_error = f"{model}: {status}"
        raise LLMUnavailableError(last_error)

    def _log(
        self,
        task: str,
        model: str,
        prompt_version: str,
        completion: Completion | None,
        started: float,
        status: Literal["ok", "invalid", "refused", "error"],
        error: str | None,
    ) -> CallLog:
        return CallLog(
            task=task,
            provider=self.provider.name,
            model=model,
            prompt_version=prompt_version,
            input_tokens=completion.input_tokens if completion else 0,
            output_tokens=completion.output_tokens if completion else 0,
            cache_read_tokens=completion.cache_read_tokens if completion else 0,
            cache_write_tokens=completion.cache_write_tokens if completion else 0,
            cost_inr=self.cost_inr(model, completion) if completion else Decimal(0),
            latency_ms=int((time.monotonic() - started) * 1000),
            status=status,
            stop_reason=completion.stop_reason if completion else None,
            error=(error or "")[:300] or None,
        )


def _cost(price: ModelPrice, completion: Completion, inr_per_usd: Decimal) -> Decimal:
    prompt_tokens = (
        completion.input_tokens + completion.cache_read_tokens + completion.cache_write_tokens
    )
    long = price.long_threshold is not None and prompt_tokens > price.long_threshold
    in_rate = price.long_input if long and price.long_input is not None else price.input
    out_rate = price.long_output if long and price.long_output is not None else price.output
    usd = (
        Decimal(completion.input_tokens) * in_rate
        + Decimal(completion.cache_write_tokens) * in_rate * Decimal("1.25")
        + Decimal(completion.cache_read_tokens) * in_rate * Decimal("0.1")
        + Decimal(completion.output_tokens) * out_rate
    ) / Decimal(1_000_000)
    return (usd * inr_per_usd).quantize(Decimal("0.0001"))


def month_start(now: dt.datetime | None = None) -> dt.datetime:
    now = now or dt.datetime.now(dt.UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
