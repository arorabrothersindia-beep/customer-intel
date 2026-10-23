"""Anthropic Messages API provider for the router (anthropic SDK 2.x).

Structured output via output_config.format (JSON schema); adaptive thinking is on by
default on Haiku 5.5 / Sonnet 5.5 and controlled with output_config.effort. No sampling
parameters are sent (the API rejects them). Refusals arrive as stop_reason "refusal".
"""

from typing import Any

import anthropic

from app.llm.router import Completion, ProviderError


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
            response = self._client.messages.create(
                model=model,
                max_tokens=max_tokens,
                # Stable instructions first and cached; per-customer documents follow.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": content}],  # pyright: ignore[reportArgumentType]
                output_config={
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": schema},
                },  # pyright: ignore[reportArgumentType]
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise ProviderError("fatal", f"auth: {type(exc).__name__}") from exc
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
        text = next((b.text for b in response.content if b.type == "text"), "")
        usage = response.usage
        return Completion(
            text=text,
            stop_reason=response.stop_reason,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            cache_write_tokens=usage.cache_creation_input_tokens or 0,
            request_id=response._request_id,  # pyright: ignore[reportPrivateUsage]
        )
