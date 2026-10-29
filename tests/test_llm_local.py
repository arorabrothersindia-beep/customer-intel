"""Local model (Ollama) for extraction, paid model for the pitch, and the switch between them."""

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.config import Settings, get_settings
from app.llm.ollama_provider import OllamaProvider
from app.llm.router import Budget, CallLog, Completion, ProviderError, Router, strict_schema
from tests.test_llm_router import Answer, ScriptedLLM, ok

LOCAL = "ollama/qwen2.5:3b"


def _settings(**overrides: Any) -> Settings:
    return get_settings().model_copy(update={"llm_local_model": LOCAL, **overrides})


class Named(ScriptedLLM):
    def __init__(self, name: str, script: dict[str, list[Any]]) -> None:
        super().__init__(script)
        self.name = name


def _run(router: Router, task: str) -> tuple[Answer, list[CallLog]]:
    logs: list[CallLog] = []
    answer = router.run(
        task, system="sys", content=[{"type": "text", "text": "docs"}], output=Answer,
        prompt_version="v1", budget=Budget(Decimal(15), None), sink=logs.append,
    )  # fmt: skip
    return answer, logs


def test_routes_extraction_local_and_pitch_paid_with_local_fallback() -> None:
    settings = _settings()
    extract = settings.llm_route("extract")
    assert (extract.model, extract.fallback_model) == ("claude-haiku-5-5", LOCAL)
    local_first = _settings(llm_prefer_local=True)
    assert local_first.llm_route("extract").model == LOCAL
    assert local_first.llm_route("verify").model == LOCAL
    pitch = settings.llm_route("pitch")
    assert (pitch.model, pitch.fallback_model) == ("claude-sonnet-5-5", LOCAL)
    whole_local = _settings(llm_pitch_model=LOCAL).llm_route("pitch")
    assert (whole_local.model, whole_local.fallback_model) == (LOCAL, None)
    assert get_settings().llm_route("extract").model == "claude-haiku-5-5"  # switch off


def test_local_calls_cost_nothing_and_are_logged() -> None:
    local = Named("ollama", {LOCAL: [ok({"value": "x", "items": []}, (9000, 800))]})
    router = Router({"ollama": local}, _settings())

    answer, logs = _run(router, "extract")

    assert answer.value == "x"
    assert [(c.provider, c.model, c.cost_inr) for c in logs] == [("ollama", LOCAL, Decimal(0))]
    assert (logs[0].input_tokens, logs[0].output_tokens) == (9000, 800)


def test_revoked_key_falls_back_to_the_local_model_for_the_pitch() -> None:
    paid = Named("anthropic", {"claude-sonnet-5-5": [ProviderError("fatal", "auth")]})
    local = Named("ollama", {LOCAL: [ok({"value": "pitch", "items": []})]})
    router = Router({"anthropic": paid, "ollama": local}, _settings())

    answer, logs = _run(router, "pitch")

    assert answer.value == "pitch"
    assert [(c.provider, c.status) for c in logs] == [("anthropic", "error"), ("ollama", "ok")]


def test_without_a_key_the_pitch_runs_locally_and_images_are_skipped() -> None:
    local = Named("ollama", {LOCAL: [ok({"value": "p", "items": []})]})
    router = Router({"ollama": local}, _settings())

    answer, logs = _run(router, "pitch")

    assert answer.value == "p"
    assert [c.provider for c in logs] == ["ollama"]
    assert router.available("pitch")
    assert not router.available("images")  # no key and no local vision model


def _ollama(handler: Any, num_ctx: int = 4096) -> OllamaProvider:
    return OllamaProvider("http://ollama.test", num_ctx=num_ctx,
                          transport=httpx.MockTransport(handler))  # fmt: skip


def test_ollama_provider_sends_the_schema_and_reads_usage() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert request.url.path == "/api/chat"
        return httpx.Response(200, json={
            "message": {"role": "assistant", "content": '{"value": "v", "items": []}'},
            "done_reason": "stop", "prompt_eval_count": 120, "eval_count": 30,
        })  # fmt: skip

    schema = strict_schema(Answer)
    completion = _ollama(handler).complete(
        model=LOCAL, system="sys", content=[{"type": "text", "text": "doc"}], schema=schema,
        max_tokens=500, effort="low",
    )  # fmt: skip

    assert completion == Completion('{"value": "v", "items": []}', "end_turn", 120, 30)
    body = seen[0]
    assert body["model"] == "qwen2.5:3b"
    assert body["format"] == schema
    assert body["stream"] is False
    assert body["keep_alive"] == "30m"  # stays loaded: the first load takes about 100 s
    assert body["options"]["num_ctx"] == 4096
    assert body["messages"][0] == {"role": "system", "content": "sys"}


def test_ollama_provider_cuts_documents_to_the_context_window() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"][1]["content"])
        return httpx.Response(200, json={"message": {"content": "{}"}, "done_reason": "length"})

    completion = _ollama(handler, num_ctx=1000).complete(
        model=LOCAL, system="s" * 100, content=[{"type": "text", "text": "x" * 10_000}],
        schema={}, max_tokens=500, effort="low",
    )  # fmt: skip

    assert len(sent[0]) == (1000 - 500) * 3 - 100
    assert completion.stop_reason == "max_tokens"  # truncated output is reported, not hidden


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (httpx.Response(404, json={"error": "model not found"}), "fatal"),
        (httpx.Response(500), "retryable"),
    ],
)
def test_ollama_errors_map_to_provider_errors(response: httpx.Response, kind: str) -> None:
    def reply(_request: httpx.Request) -> httpx.Response:
        return response

    provider = _ollama(reply)
    with pytest.raises(ProviderError) as caught:
        provider.complete(model=LOCAL, system="s", content=[], schema={}, max_tokens=10,
                          effort="low")  # fmt: skip
    assert caught.value.kind == kind


def test_ollama_not_running_is_retryable_and_image_urls_are_refused() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderError) as caught:
        _ollama(down).complete(model=LOCAL, system="s", content=[], schema={}, max_tokens=10,
                               effort="low")  # fmt: skip
    assert caught.value.kind == "retryable"

    image = {"type": "image", "source": {"type": "url", "url": "https://cdn.test/a.jpg"}}
    with pytest.raises(ProviderError) as refused:
        _ollama(down).complete(model=LOCAL, system="s", content=[image], schema={},
                               max_tokens=10, effort="low")  # fmt: skip
    assert refused.value.kind == "fatal"


def test_local_calls_run_one_at_a_time() -> None:
    import threading
    import time

    active: list[int] = []
    peak: list[int] = []
    lock = threading.Lock()

    def handler(request: httpx.Request) -> httpx.Response:
        with lock:
            active.append(1)
            peak.append(len(active))
        time.sleep(0.05)
        with lock:
            active.pop()
        return httpx.Response(200, json={"message": {"content": "{}"}, "done_reason": "stop"})

    provider = OllamaProvider("http://one-slot.test", num_ctx=4096,
                              transport=httpx.MockTransport(handler))  # fmt: skip
    threads = [
        threading.Thread(
            target=provider.complete,
            kwargs={
                "model": LOCAL,
                "system": "s",
                "content": [],
                "schema": {},
                "max_tokens": 10,
                "effort": "low",
            },
        )
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max(peak) == 1
