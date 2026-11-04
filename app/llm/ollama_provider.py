"""Ollama provider: a local model on this machine, free to run (models named "ollama/<tag>").

Uses Ollama's /api/chat with a JSON schema in `format` (structured outputs). Documents are
cut to fit the model's context window rather than overflowing it silently. Images must be
inline (base64); image URLs are refused so nothing is fetched behind the crawler's back.
"""

import threading
from typing import Any

import httpx

from app.llm.router import Completion, ProviderError

PREFIX = "ollama/"
CHARS_PER_TOKEN = 3

# One local generation at a time per server: on a small GPU, parallel requests each reserve a
# context and push the model onto the CPU (pitches took 1-4.5 minutes and extractions timed
# out at 10 minutes with 5 in parallel; one at a time a call takes seconds). Waiting for the
# slot is not counted against the HTTP timeout.
_slots: dict[str, threading.Semaphore] = {}
_slots_lock = threading.Lock()


def _slot(base_url: str, parallel: int) -> threading.Semaphore:
    with _slots_lock:
        if base_url not in _slots:
            _slots[base_url] = threading.Semaphore(parallel)
        return _slots[base_url]


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        *,
        num_ctx: int = 16_384,
        keep_alive: str = "30m",
        parallel: int = 1,
        timeout: float = 600.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._num_ctx = num_ctx
        self._keep_alive = keep_alive
        self._slot = _slot(base_url.rstrip("/"), parallel)
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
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
        texts: list[str] = []
        images: list[str] = []
        for block in content:
            if block.get("type") == "text":
                texts.append(str(block.get("text", "")))
            elif block.get("type") == "image":
                source: dict[str, Any] = block.get("source") or {}
                if source.get("type") != "base64":
                    raise ProviderError("fatal", "local model needs inline images")
                images.append(str(source.get("data", "")))
        room = (self._num_ctx - max_tokens) * CHARS_PER_TOKEN - len(system)
        text = "\n".join(texts)
        if room <= 0:
            raise ProviderError("fatal", "context window too small for the instructions")
        if len(text) > room:
            text = text[:room]  # later documents are dropped; quotes stay exact
        message: dict[str, Any] = {"role": "user", "content": text}
        if images:
            message["images"] = images
        payload = {
            "model": model.removeprefix(PREFIX),
            "messages": [{"role": "system", "content": system}, message],
            "format": schema,
            "stream": False,
            "keep_alive": self._keep_alive,
            "options": {"num_predict": max_tokens, "num_ctx": self._num_ctx, "temperature": 0},
        }
        try:
            with self._slot:
                response = self._client.post("/api/chat", json=payload)
        except httpx.ConnectError as exc:  # the server is not running: pause it (D73)
            raise ProviderError(
                "retryable", "ollama unreachable: ConnectError", outage=True
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("retryable", f"ollama unreachable: {type(exc).__name__}") from exc
        if response.status_code == 404:
            raise ProviderError(
                "fatal", f"model not pulled: run `ollama pull {payload['model']}`", outage=True
            )
        if response.status_code >= 400:
            raise ProviderError("retryable", f"ollama HTTP {response.status_code}")
        data: dict[str, Any] = response.json()
        done = data.get("done_reason")
        reply: dict[str, Any] = data.get("message") or {}
        return Completion(
            text=str(reply.get("content", "")),
            stop_reason="max_tokens" if done == "length" else "end_turn",
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
        )
