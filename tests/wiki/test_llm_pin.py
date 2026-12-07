# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A pinned OpenRouter provider that has no endpoint for every parameter: one request without require_parameters, then an error."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from llmw2.config import LLMConfig
from llmw2.errors import ModelError
from llmw2.models.client import HttpModel
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageTracker

NO_ENDPOINTS = httpx.Response(404, text="No endpoints found that can handle the requested parameters")
OK = httpx.Response(200, json={"choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}}]})


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HttpModel, "backoff", 0)


def make(*replies: httpx.Response, pin: list[str] | None = None) -> tuple[LLM, list[dict[str, Any]]]:
    queue, bodies = list(replies), []

    def handle(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(reply.status_code, content=reply.content)

    cfg = LLMConfig(
        provider="openrouter", base_url="http://llm.test/v1", model="vendor/writer", api_key="k",
        pin_provider=["Acme"] if pin is None else pin,
    )
    return LLM(cfg, UsageTracker(), client=httpx.Client(transport=httpx.MockTransport(handle))), bodies


def test_chat_when_pinned_provider_has_no_endpoint_then_resends_once_without_require_parameters() -> None:
    llm, bodies = make(NO_ENDPOINTS, OK)

    assert llm.chat([{"role": "user", "content": "x"}]) == "hi"

    assert bodies[0]["provider"] == {"order": ["Acme"], "allow_fallbacks": False, "require_parameters": True}
    assert bodies[1]["provider"] == {"order": ["Acme"], "allow_fallbacks": False}


def test_chat_when_resend_worked_then_later_calls_go_without_require_parameters() -> None:
    llm, bodies = make(NO_ENDPOINTS, OK)

    llm.chat([{"role": "user", "content": "x"}])
    llm.chat([{"role": "user", "content": "y"}], json_mode=True)

    assert len(bodies) == 3
    assert "require_parameters" not in bodies[2]["provider"]
    assert bodies[2]["response_format"] == {"type": "json_object"}


def test_chat_when_still_no_endpoint_then_raises_an_error_that_names_the_pin() -> None:
    llm, bodies = make(NO_ENDPOINTS)

    with pytest.raises(ModelError, match=r"no endpoint of \['Acme'\].*pin_provider") as caught:
        llm.chat([{"role": "user", "content": "x"}])

    assert caught.value.status == 404
    assert len(bodies) == 2


class Title(BaseModel):
    title: str


def test_json_when_pinned_and_the_json_retry_gets_a_404_then_only_response_format_goes() -> None:
    bad = httpx.Response(200, json={"choices": [{"index": 0, "message": {"role": "assistant", "content": '{"name": "x"}'}}]})
    good = httpx.Response(200, json={"choices": [{"index": 0, "message": {"role": "assistant", "content": '{"title": "Cats"}'}}]})
    llm, bodies = make(bad, NO_ENDPOINTS, good)

    assert llm.json("system", "Name it.", Title) == Title(title="Cats")

    assert "response_format" in bodies[1] and "response_format" not in bodies[2]
    assert bodies[2]["provider"]["require_parameters"] is True  # the pin keeps it
    assert llm._require is True


def test_chat_when_the_resend_fails_too_then_later_calls_ask_for_require_parameters_again() -> None:
    llm, _ = make(NO_ENDPOINTS)

    with pytest.raises(ModelError):
        llm.chat([{"role": "user", "content": "x"}])
    assert llm._require is True


def test_chat_when_two_threads_get_the_404_then_both_resend_and_succeed() -> None:
    barrier = threading.Barrier(2, timeout=10)
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "require_parameters" in body["provider"]:
            barrier.wait()
            return httpx.Response(404, text="No endpoints found that can handle the requested parameters")
        return httpx.Response(200, content=OK.content)

    cfg = LLMConfig(provider="openrouter", base_url="http://llm.test/v1", model="vendor/writer", api_key="k", pin_provider=["Acme"])
    llm = LLM(cfg, UsageTracker(), client=httpx.Client(transport=httpx.MockTransport(handle)))
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: llm.chat([{"role": "user", "content": "x"}]), range(2)))

    assert replies == ["hi", "hi"]
    assert sum("require_parameters" in b["provider"] for b in bodies) == 2 and len(bodies) == 4


def test_body_when_not_pinned_and_json_mode_then_it_is_the_same_as_before() -> None:
    llm, _ = make(OK, pin=[])

    body = llm._body([{"role": "user", "content": "x"}], True)

    assert body["provider"] == {"require_parameters": True}
    assert body["response_format"] == {"type": "json_object"}


def test_chat_when_not_pinned_then_a_no_endpoints_404_is_not_resent() -> None:
    llm, bodies = make(NO_ENDPOINTS, pin=[])

    with pytest.raises(ModelError):
        llm.chat([{"role": "user", "content": "x"}])

    assert len(bodies) == 1
