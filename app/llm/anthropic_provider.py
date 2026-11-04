"""Anthropic Messages API provider for the router (anthropic SDK 2.x).

Structured output via output_config.format (JSON schema); adaptive thinking is on by
default on Haiku 5.5 / Sonnet 5.5 and controlled with output_config.effort. No sampling
parameters are sent (the API rejects them). Refusals arrive as stop_reason "refusal".
"""

from dataclasses import replace
from typing import Any, cast

import anthropic

from app.llm.router import Completion, ProviderError


def message_params(
    *,
    model: str,
    system: str,
    content: list[dict[str, Any]],
    schema: dict[str, Any],
    max_tokens: int,
    effort: str,
) -> Any:
    """The Messages API request, the same live and in a batch."""
    return {
        "model": model,
        "max_tokens": max_tokens,
        # Stable instructions first and cached; per-customer documents follow.
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": content}],
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    }


def completion_of(message: anthropic.types.Message) -> Completion:
    text = next((b.text for b in message.content if b.type == "text"), "")
    usage = message.usage
    return Completion(
        text=text,
        stop_reason=message.stop_reason,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
    )


class AnthropicBatches:
    """The Message Batches API (half price; most batches finish within an hour)."""

    def __init__(self, api_key: str, *, timeout: float = 120.0) -> None:
        self._client = anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=2)

    def submit(self, requests: list[tuple[str, dict[str, Any]]]) -> str:
        """[(custom_id, request)] -> batch id. `request` holds message_params' arguments."""
        batch = self._client.messages.batches.create(
            requests=[
                {"custom_id": custom_id, "params": message_params(**request)}
                for custom_id, request in requests
            ]  # pyright: ignore[reportArgumentType]
        )
        return batch.id

    def ended(self, batch_id: str) -> bool:
        return self._client.messages.batches.retrieve(batch_id).processing_status == "ended"

    def results(self, batch_id: str) -> list[tuple[str, Completion | None, str | None]]:
        """[(custom_id, completion, error)]: errored, canceled and expired requests carry
        the reason instead of a completion."""
        found: list[tuple[str, Completion | None, str | None]] = []
        for item in self._client.messages.batches.results(batch_id):
            result = item.result
            if result.type == "succeeded":
                found.append((item.custom_id, completion_of(result.message), None))
            else:
                found.append((item.custom_id, None, result.type))
        return found


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str, *, timeout: float = 120.0, max_retries: int = 2) -> None:
        self._client = anthropic.Anthropic(
            api_key=api_key, timeout=timeout, max_retries=max_retries
        )

    def complete(
        self,
        *,
        model: str,
        system: str,
        content: list[dict[str, Any]],
        schema: dict[str, Any],
        max_tokens: int,
        effort: str,
    ) -> Completion:
        try:
            params = message_params(
                model=model, system=system, content=content, schema=schema,
                max_tokens=max_tokens, effort=effort,
            )  # fmt: skip
            response = cast(anthropic.types.Message, self._client.messages.create(**params))
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise ProviderError("fatal", f"auth: {type(exc).__name__}", outage=True) from exc
        except anthropic.NotFoundError as exc:
            raise ProviderError("retryable", "model not found") from exc
        except anthropic.BadRequestError as exc:
            raise ProviderError("retryable", f"bad request: {exc.message[:200]}") from exc
        except (
            anthropic.RateLimitError,
            anthropic.APIConnectionError,
            anthropic.APIStatusError,
        ) as exc:
            raise ProviderError("retryable", type(exc).__name__) from exc
        completion = completion_of(response)
        request_id = response._request_id  # pyright: ignore[reportPrivateUsage]
        return replace(completion, request_id=request_id)
