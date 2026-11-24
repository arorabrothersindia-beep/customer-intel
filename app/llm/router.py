"""Provider-agnostic LLM router (F14, FR-20): task -> model, fallback, schema validation,
token and cost logging per call, and budget checks before every call (FR-21).

Content from websites and posts is untrusted data. It is passed inside <document> tags,
models get no tools, and every answer must validate against a Pydantic schema.
"""

import datetime as dt
import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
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


class AwaitingBatchError(Exception):
    """The request went into a Message Batch (half price); the run continues when the batch
    poller has its answer. Not a failure: the step is simply tried again later."""


@dataclass(frozen=True, slots=True)
class BatchKey:
    """Which run a batched request belongs to (set only for list runs, never single lookups)."""

    tenant_id: uuid.UUID
    run_id: uuid.UUID
    customer_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class BatchAnswer:
    item_id: uuid.UUID
    status: Literal["pending", "succeeded", "failed"]
    completion: "Completion | None" = None
    error: str | None = None


class BatchBroker(Protocol):
    """Stores batched requests and their answers (app.llm.batch.DbBatchBroker)."""

    def lookup(self, key: BatchKey, request_hash: str) -> BatchAnswer | None: ...

    def enqueue(
        self, key: BatchKey, request_hash: str, *, task: str, model: str,
        prompt_version: str, request: dict[str, Any], estimate_inr: Decimal,
    ) -> None: ...  # fmt: skip

    def mark_charged(self, item_id: uuid.UUID) -> bool:
        """True only the first time: each answer is charged to the ledger once."""
        ...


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
    """`outage`: the provider itself is down or refusing us (a bad key, the local server not
    running, the model not pulled), not just this one request (D73)."""

    def __init__(
        self, kind: Literal["retryable", "fatal"], message: str, *, outage: bool = False
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.outage = outage


# After an outage a provider is skipped for this long, by every call of this worker (D73): a
# revoked key or a stopped Ollama failed 66 calls one by one, each waiting for its own error.
PAUSE_SECONDS = 600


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
    # Calls of one step may run at once (D110: the fact-check groups and the images).
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def charge(self, call: CallLog) -> None:
        with self._lock:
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


LOCAL_PREFIX = "ollama/"  # LiteLLM-style: "ollama/qwen2.5:3b" runs on the local Ollama
FREE = ModelPrice(input=Decimal(0), output=Decimal(0))


def provider_for(model: str) -> str:
    return "ollama" if model.startswith(LOCAL_PREFIX) else "anthropic"


IMAGE_CHARS = 4800  # an inline image is billed as about 1,600 tokens, not by its base64 length


def _chars(block: dict[str, Any]) -> int:
    """Characters a content block stands for in a cost estimate."""
    if block.get("type") == "image":
        return IMAGE_CHARS
    return len(json.dumps(block))


class Router:
    """`providers` maps a provider name to its client. A single provider serves every model
    (tests); a mapping picks by model name, and a model whose provider is missing is skipped."""

    def __init__(
        self,
        providers: LLMProvider | Mapping[str, LLMProvider],
        settings: Settings,
        *,
        batch: BatchBroker | None = None,
    ) -> None:
        self.batch = batch
        self.providers: Mapping[str, LLMProvider] | None = (
            providers if isinstance(providers, Mapping) else None
        )
        self.provider: LLMProvider | None = None if isinstance(providers, Mapping) else providers
        self.settings = settings
        self._paused: dict[str, tuple[float, str]] = {}  # provider -> (until, why)
        self._pause_lock = threading.Lock()

    def paused(self, provider: str) -> str | None:
        """Why the provider is paused, or None when it may be called."""
        with self._pause_lock:
            until, why = self._paused.get(provider, (0.0, ""))
        return why if until > time.monotonic() else None

    def _pause(self, provider: str, why: str) -> None:
        with self._pause_lock:
            was = self._paused.get(provider, (0.0, ""))[0] > time.monotonic()
            self._paused[provider] = (time.monotonic() + PAUSE_SECONDS, why)
        if not was:
            log.warning("LLM provider %s paused for %ds after: %s", provider, PAUSE_SECONDS, why)

    def _provider(self, model: str) -> LLMProvider | None:
        if self.providers is None:
            return self.provider
        return self.providers.get(provider_for(model))

    def available(self, task: str) -> bool:
        route = self.settings.llm_route(task)
        return any(self._provider(m) for m in (route.model, route.fallback_model) if m)

    def _price(self, model: str) -> ModelPrice:
        price = self.settings.llm_prices_usd.get(model)
        if price is None and model.startswith(LOCAL_PREFIX):
            return FREE  # runs on this machine
        if price is None:
            raise LLMUnavailableError(f"No price configured for {model}")
        return price

    def cost_inr(self, model: str, completion: Completion, *, batch: bool = False) -> Decimal:
        return _cost(self._price(model), completion, self.settings.inr_per_usd, batch=batch)

    def estimate_inr(
        self, model: str, input_chars: int, max_tokens: int, *, batch: bool = False
    ) -> Decimal:
        """Upper-bound estimate before a call: ~3 chars per token, full output budget."""
        guess = Completion("", None, input_tokens=input_chars // 3 + 1, output_tokens=max_tokens)
        return _cost(self._price(model), guess, self.settings.inr_per_usd, batch=batch)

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
        batch_key: BatchKey | None = None,
    ) -> T:
        """Ask the task's models in turn until one gives a valid answer. With `batch_key` (a
        list run) Anthropic requests go through the Message Batches API at half price: the
        first call queues the request and raises AwaitingBatchError; once the poller has the
        answer, the same call returns it."""
        route: LLMRoute = self.settings.llm_route(task)
        models: Sequence[str] = [m for m in (route.model, route.fallback_model) if m]
        failed_providers: set[str] = set()
        schema = strict_schema(output)
        input_chars = len(system) + sum(_chars(c) for c in content)
        last_error = "no model tried"
        for model in models:
            provider = self._provider(model)
            if provider is None or provider.name in failed_providers:
                last_error = f"{model}: provider not available"
                continue
            if why := self.paused(provider.name):
                last_error = f"{model}: paused after {why}"
                continue
            batched = (
                batch_key is not None and self.batch is not None
                and provider_for(model) == "anthropic"
            )  # fmt: skip
            estimate = self.estimate_inr(model, input_chars, route.max_tokens, batch=batched)
            if budget.month_left_inr is not None and estimate > budget.month_left_inr:
                raise BudgetExhaustedError("Monthly budget reached")
            if estimate > budget.customer_left_inr:
                raise CustomerCapError("Per-customer cost cap reached")
            started = time.monotonic()
            if batched and batch_key is not None and self.batch is not None:
                request: dict[str, Any] = {
                    "model": model, "system": system, "content": content, "schema": schema,
                    "max_tokens": route.max_tokens, "effort": route.effort,
                }  # fmt: skip
                request_hash = hashlib.sha256(
                    json.dumps(request, sort_keys=True).encode()
                ).hexdigest()
                answer = self.batch.lookup(batch_key, request_hash)
                if answer is None:
                    self.batch.enqueue(batch_key, request_hash, task=task, model=model,
                                       prompt_version=prompt_version, request=request,
                                       estimate_inr=estimate)  # fmt: skip
                    raise AwaitingBatchError(task)
                if answer.status == "pending":  # new, submitting or submitted
                    raise AwaitingBatchError(task)
                if answer.status == "failed" or answer.completion is None:
                    last_error = f"{model}: batch {answer.error or 'failed'}"
                    continue  # the next model (e.g. the local one) answers live
                completion = answer.completion
                charge = self.batch.mark_charged(answer.item_id)
                parsed_b, status_b = _parse(output, completion)
                call = self._log(task, provider, model, prompt_version, completion, started,
                                 status_b, None, batch=True)  # fmt: skip
                if charge:  # an answer read again on a later try is not paid for twice
                    budget.charge(call)
                    sink(call)
                if parsed_b is not None:
                    return parsed_b
                last_error = f"{model}: {status_b}"
                continue
            try:
                completion = provider.complete(
                    model=model,
                    system=system,
                    content=content,
                    schema=schema,
                    max_tokens=route.max_tokens,
                    effort=route.effort,
                )
            except ProviderError as exc:
                call = self._log(
                    task, provider, model, prompt_version, None, started, "error", str(exc)
                )
                budget.charge(call)
                sink(call)
                last_error = str(exc)
                if exc.outage:
                    self._pause(provider.name, str(exc))
                if exc.kind == "fatal":
                    # A revoked key or missing model will not recover; another provider
                    # (the local model, say) still may.
                    failed_providers.add(provider.name)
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
            call = self._log(
                task, provider, model, prompt_version, completion, started, status, None
            )
            budget.charge(call)
            sink(call)
            if parsed is not None:
                return parsed
            last_error = f"{model}: {status}"
        raise LLMUnavailableError(last_error)

    def _log(
        self,
        task: str,
        provider: LLMProvider,
        model: str,
        prompt_version: str,
        completion: Completion | None,
        started: float,
        status: Literal["ok", "invalid", "refused", "error"],
        error: str | None,
        *,
        batch: bool = False,
    ) -> CallLog:
        return CallLog(
            task=task,
            provider=provider.name,
            model=model,
            prompt_version=prompt_version,
            input_tokens=completion.input_tokens if completion else 0,
            output_tokens=completion.output_tokens if completion else 0,
            cache_read_tokens=completion.cache_read_tokens if completion else 0,
            cache_write_tokens=completion.cache_write_tokens if completion else 0,
            cost_inr=self.cost_inr(model, completion, batch=batch) if completion else Decimal(0),
            latency_ms=int((time.monotonic() - started) * 1000),
            status=status,
            stop_reason=completion.stop_reason if completion else None,
            error=(error or "")[:300] or None,
        )


def _parse[T: BaseModel](
    output: type[T], completion: Completion
) -> tuple[T | None, Literal["ok", "invalid", "refused"]]:
    if completion.stop_reason == "refusal":
        return None, "refused"
    try:
        return output.model_validate_json(completion.text), "ok"
    except ValidationError:
        return None, "invalid"  # includes truncation at max_tokens


def _cost(
    price: ModelPrice, completion: Completion, inr_per_usd: Decimal, *, batch: bool = False
) -> Decimal:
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
    if batch:
        usd /= 2  # Message Batches API: half price on all tokens
    return (usd * inr_per_usd).quantize(Decimal("0.0001"))


def month_start(now: dt.datetime | None = None) -> dt.datetime:
    now = now or dt.datetime.now(dt.UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
