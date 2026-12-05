# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The writing model's reasoning switch: off by default on OpenRouter and Ollama, the least effort when a model must think."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from llmw2.config import LLMConfig
from llmw2.errors import ModelError
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageTracker
from tests.wiki.test_llm import BASE_URL, MODEL, Title, completion, sent, serve

MANDATORY = httpx.Response(
    400, json={"error": {"message": "Reasoning is mandatory for this endpoint and cannot be disabled."}}
)


def make_llm(*replies: httpx.Response, **cfg: Any) -> tuple[LLM, list[httpx.Request]]:
    client, requests = serve(*replies)
    fields: dict[str, Any] = {"provider": "openrouter", "base_url": BASE_URL, "model": MODEL, "api_key": "test-key", **cfg}
    return LLM(LLMConfig(**fields), UsageTracker(), client=client), requests


@pytest.mark.parametrize(
    ("provider", "reasoning", "extra_body", "sent_reasoning"),
    [
        ("openrouter", False, {}, {"enabled": False}),
        ("openrouter", True, {}, None),
        ("openrouter", False, {"reasoning": {"effort": "low"}}, {"effort": "low"}),
        ("ollama", False, {}, None),
        ("openai", False, {}, None),
    ],
    ids=["openrouter-default-off", "openrouter-on", "extra-body-wins", "ollama", "openai"],
)
def test_complete_when_reasoning_is_configured_then_sends_the_provider_switch_unless_it_is_on(
    provider: str, reasoning: bool, extra_body: dict[str, Any], sent_reasoning: dict[str, Any] | None
) -> None:
    # ARRANGE
    client, requests = serve(completion("ok"))
    cfg = LLMConfig(
        provider=provider, base_url=BASE_URL, model=MODEL, api_key="test-key", reasoning=reasoning, extra_body=extra_body
    )

    # ACT
    LLM(cfg, UsageTracker(), client=client).complete("sys", "user")

    # ASSERT
    assert sent(requests[0]).get("reasoning") == sent_reasoning


def test_complete_when_the_model_refuses_to_stop_thinking_then_retries_once_with_the_least_effort() -> None:
    # ARRANGE
    llm, requests = make_llm(MANDATORY, completion("ok"))

    # ACT
    reply = llm.complete("sys", "user")

    # ASSERT
    assert reply == "ok"
    assert [sent(r)["reasoning"] for r in requests] == [{"enabled": False}, {"effort": "minimal"}]


def test_complete_on_ollama_when_the_model_refuses_to_stop_thinking_then_retries_once_with_low_effort() -> None:
    # ARRANGE
    llm, requests = make_llm(MANDATORY, completion("ok"), provider="ollama")

    # ACT
    reply = llm.complete("sys", "user")

    # ASSERT
    assert reply == "ok"
    assert [sent(r)["reasoning_effort"] for r in requests] == ["none", "low"]


def test_complete_when_the_least_effort_was_learnt_then_the_next_call_sends_it_directly() -> None:
    # ARRANGE
    llm, requests = make_llm(MANDATORY, completion("first"), completion("second"))
    llm.complete("sys", "user")

    # ACT
    reply = llm.complete("sys", "again")

    # ASSERT
    assert reply == "second"
    assert len(requests) == 3 and sent(requests[2])["reasoning"] == {"effort": "minimal"}


@pytest.mark.parametrize(
    ("reply", "cfg"),
    [
        (httpx.Response(400, json={"error": {"message": "max_tokens is too large"}}), {}),
        (MANDATORY, {"reasoning": True}),
        (MANDATORY, {"extra_body": {"reasoning": {"effort": "high"}}}),
        (MANDATORY, {"provider": "custom"}),
    ],
    ids=["other-400", "reasoning-on", "caller-reasoning", "no-switch-provider"],
)
def test_complete_when_a_400_is_not_about_our_switch_then_raises_without_retry(
    reply: httpx.Response, cfg: dict[str, Any]
) -> None:
    # ARRANGE
    llm, requests = make_llm(reply, completion("ok"), **cfg)

    # ACT
    with pytest.raises(ModelError) as raised:
        llm.complete("sys", "user")

    # ASSERT
    assert (raised.value.status, len(requests)) == (400, 1)


def thought(content: str | None, reasoning: str, field: str = "reasoning") -> httpx.Response:
    """A reply whose text came in the reasoning field, as a provider's reasoning parser leaves it when the model writes no end mark."""
    message = {"role": "assistant", "content": content, field: reasoning}
    return httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop", "message": message}]})


@pytest.mark.parametrize("content", [None, "", "  \n"], ids=["null", "empty", "blank"])
@pytest.mark.parametrize("field", ["reasoning", "reasoning_content"])
def test_complete_when_thinking_is_off_and_the_reply_is_in_the_reasoning_field_then_it_is_the_reply(
    content: str | None, field: str
) -> None:
    # ARRANGE
    llm, requests = make_llm(thought(content, "Yes: the earbuds work with Android [deals.md].", field))

    # ACT
    reply = llm.complete("sys", "user")

    # ASSERT
    assert reply == "Yes: the earbuds work with Android [deals.md]."
    assert len(requests) == 1


def test_complete_when_the_model_had_to_think_least_then_a_reply_in_the_reasoning_field_is_the_reply() -> None:
    # ARRANGE: the off switch refused, the least effort taken (what the answers of the reported runs were asked with)
    llm, requests = make_llm(MANDATORY, thought(None, "No, the opposite."))

    # ACT
    reply = llm.complete("sys", "user")

    # ASSERT
    assert reply == "No, the opposite."
    assert sent(requests[1])["reasoning"] == {"effort": "minimal"}


@pytest.mark.parametrize(
    "cfg", [{"reasoning": True}, {"extra_body": {"reasoning": {"effort": "high"}}}, {"provider": "custom"}],
    ids=["reasoning-on", "caller-reasoning", "no-switch-provider"],
)
def test_complete_when_thinking_is_not_asked_off_then_the_reasoning_is_never_the_reply(cfg: dict[str, Any]) -> None:
    # ARRANGE
    llm, _ = make_llm(thought(None, "Let me think about the notes first."), **cfg)

    # ACT
    reply = llm.complete("sys", "user")

    # ASSERT
    assert reply == ""


def test_complete_when_the_reply_has_content_then_the_reasoning_is_left_out() -> None:
    # ARRANGE
    llm, _ = make_llm(thought("No", "The first article says the opposite, so the answer is No."))

    # ACT
    reply = llm.complete("sys", "user")

    # ASSERT
    assert reply == "No"


def test_json_when_the_object_is_in_the_reasoning_field_then_it_is_taken_without_asking_again() -> None:
    # ARRANGE
    llm, requests = make_llm(thought(None, '{"title": "Beeper Mini"}'), completion('{"title": "asked again"}'))

    # ACT
    reply = llm.json("sys", "user", Title)

    # ASSERT
    assert reply.title == "Beeper Mini"
    assert len(requests) == 1


def test_a_reply_taken_from_the_reasoning_field_is_counted_in_the_usage_and_its_log(tmp_path: Path) -> None:
    # ARRANGE: a usage log, a reply in the reasoning field and one with content
    tracker = UsageTracker(tmp_path / "usage.jsonl")
    client, _ = serve(thought(None, "Yes."), completion("No"))
    llm = LLM(LLMConfig(provider="openrouter", base_url=BASE_URL, model=MODEL, api_key="test-key"), tracker, client=client)

    # ACT
    replies = [llm.complete("sys", "user", op="researcher/answer"), llm.complete("sys", "user", op="researcher/answer")]

    # ASSERT: the first is counted and marked in its line; the second, and the reports of a wiki where it never happens, as before
    assert replies == ["Yes.", "No"]
    report = tracker.snapshot().to_dict()
    assert report["llm"]["from_reasoning"] == 1 and report["by_op"]["llm:researcher/answer"]["from_reasoning"] == 1
    lines = [json.loads(line) for line in (tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [line.get("from_reasoning") for line in lines] == [True, None]
    assert "from_reasoning" not in UsageTracker().snapshot().to_dict()["llm"]
