# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The embedder built from the settings: OpenAI-compatible `/embeddings` and Ollama `/api/embed`, 16 texts a request."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from llmw2 import Wiki, WikiConfig
from llmw2.config import EmbedderConfig
from llmw2.errors import ModelError
from llmw2.models.embedder import BATCH, BATCH_CHARS, OLLAMA_WINDOW, HttpEmbedder
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeLLM


def serve(handler: Callable[[httpx.Request], httpx.Response]) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def run(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(run)), seen


def vector_of(text: str) -> list[float]:
    return [float(len(text)), 1.0]


def openai_reply(request: httpx.Request) -> httpx.Response:
    texts = json.loads(request.content)["input"]
    rows = [{"index": i, "embedding": vector_of(t)} for i, t in enumerate(texts)]
    return httpx.Response(200, json={"data": rows[::-1]})  # out of order: the index decides


def ollama_reply(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"embeddings": [vector_of(t) for t in json.loads(request.content)["input"]]})


def test_openai_posts_to_embeddings_with_the_key_and_orders_by_index() -> None:
    cfg = EmbedderConfig(provider="openai", model="emb-1", api_key="sk-x")
    client, seen = serve(openai_reply)

    vectors = HttpEmbedder(cfg, UsageTracker(), client=client)(["a", "bbb"])

    assert vectors == [[1.0, 1.0], [3.0, 1.0]]
    [request] = seen
    assert str(request.url) == "https://api.openai.com/v1/embeddings"
    assert request.headers["authorization"] == "Bearer sk-x"
    assert json.loads(request.content) == {"model": "emb-1", "input": ["a", "bbb"]}


def test_ollama_posts_to_api_embed_with_truncate_and_no_key() -> None:
    cfg = EmbedderConfig(provider="ollama", model="embeddinggemma")
    client, seen = serve(ollama_reply)

    vectors = HttpEmbedder(cfg, UsageTracker(), client=client)(["ab"])

    assert vectors == [[2.0, 1.0]]
    [request] = seen
    assert str(request.url) == "http://localhost:11434/api/embed" and "authorization" not in request.headers
    assert json.loads(request.content) == {"model": "embeddinggemma", "input": ["ab"], "truncate": True}


@pytest.mark.parametrize("provider", ["openai", "ollama"])
def test_texts_go_in_batches_of_sixteen(provider: str) -> None:
    cfg = EmbedderConfig(provider=provider, model="m", base_url="http://emb.test")  # type: ignore[arg-type]
    client, seen = serve(openai_reply if provider == "openai" else ollama_reply)
    texts = [f"t{n}" for n in range(BATCH * 2 + 3)]

    vectors = HttpEmbedder(cfg, UsageTracker(), client=client)(texts)

    assert [len(json.loads(r.content)["input"]) for r in seen] == [16, 16, 3]
    assert vectors == [vector_of(t) for t in texts]


def refuse_over(texts_max: int, chars_max: int = 10**9, status: int = 404) -> Callable[[httpx.Request], httpx.Response]:
    def reply(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        if len(texts) > texts_max or sum(map(len, texts)) > chars_max:
            return httpx.Response(status, text="No endpoints found that can handle the requested parameters")
        return openai_reply(request)

    return reply


def test_a_batch_that_is_refused_goes_again_in_halves_and_the_size_is_kept() -> None:
    cfg = EmbedderConfig(provider="openai", model="m", base_url="http://emb.test")
    client, seen = serve(refuse_over(4, status=413))
    embed = HttpEmbedder(cfg, UsageTracker(), client=client)
    texts = [f"t{n}" for n in range(BATCH)]

    vectors = embed(texts)

    assert vectors == [vector_of(t) for t in texts]  # in the order of the texts
    assert [len(json.loads(r.content)["input"]) for r in seen] == [16, 8, 4, 4, 4, 4]
    seen.clear()
    embed(texts)
    assert [len(json.loads(r.content)["input"]) for r in seen] == [4, 4, 4, 4]  # the size that worked is remembered


@pytest.mark.parametrize("status", [400, 404, 413])
def test_a_refused_single_text_is_an_explicit_error(status: int) -> None:
    cfg = EmbedderConfig(provider="openai", model="m", base_url="http://emb.test")
    client, _ = serve(refuse_over(0, status=status))

    with pytest.raises(ModelError, match="refused a single text of 3 characters"):
        HttpEmbedder(cfg, UsageTracker(), client=client)(["abc"])


def test_other_errors_are_not_halved() -> None:
    cfg = EmbedderConfig(provider="openai", model="m", base_url="http://emb.test")
    client, seen = serve(lambda r: httpx.Response(401, text="bad key"))

    with pytest.raises(ModelError, match="401"):
        HttpEmbedder(cfg, UsageTracker(), client=client)(["a", "b"])

    assert len(seen) == 1


def test_a_batch_closes_at_the_character_budget_and_keeps_the_order() -> None:
    cfg = EmbedderConfig(provider="openai", model="m", base_url="http://emb.test")
    client, seen = serve(refuse_over(BATCH, BATCH_CHARS))
    texts = ["a" * 9_000, "b" * 9_000, "c" * 9_000, "d" * 100, "e" * 20_000, "f"]

    vectors = HttpEmbedder(cfg, UsageTracker(), client=client)(texts)

    assert vectors == [vector_of(t) for t in texts]
    assert [len(json.loads(r.content)["input"]) for r in seen] == [2, 2, 2]  # 9k+9k, 9k+100, 20k+1: a text is never split
    assert all(sum(map(len, json.loads(r.content)["input"])) <= BATCH_CHARS for r in seen)


def test_an_odd_number_of_texts_is_halved_and_the_rest_is_cut_at_the_half() -> None:
    cfg = EmbedderConfig(provider="openai", model="m", base_url="http://emb.test")
    client, seen = serve(refuse_over(2))
    texts = [f"t{n}" for n in range(5)]

    vectors = HttpEmbedder(cfg, UsageTracker(), client=client)(texts)

    assert vectors == [vector_of(t) for t in texts]
    assert [len(json.loads(r.content)["input"]) for r in seen] == [5, 2, 2, 1]


def test_the_size_does_not_drop_when_halving_does_not_help() -> None:
    cfg = EmbedderConfig(provider="openai", model="m", base_url="http://emb.test")

    def reply(request: httpx.Request) -> httpx.Response:
        if any(t == "huge" for t in json.loads(request.content)["input"]):
            return httpx.Response(413, text="payload too large")
        return openai_reply(request)

    client, seen = serve(reply)
    embed = HttpEmbedder(cfg, UsageTracker(), client=client)

    with pytest.raises(ModelError, match="refused a single text of 4 characters"):
        embed(["a", "b", "c", "d", "e", "f", "g", "huge"])
    seen.clear()
    embed([f"t{n}" for n in range(BATCH)])

    assert [len(json.loads(r.content)["input"]) for r in seen] == [16]


@pytest.mark.parametrize(
    ("provider", "status", "body"),
    [("ollama", 404, 'model "m" not found, try pulling it first'), ("openai", 404, "model not found"), ("openai", 400, "invalid model")],
)
def test_a_refusal_that_is_not_about_size_is_not_halved(provider: str, status: int, body: str) -> None:
    cfg = EmbedderConfig(provider=provider, model="m", base_url="http://emb.test")  # type: ignore[arg-type]
    client, seen = serve(lambda r: httpx.Response(status, text=body))

    with pytest.raises(ModelError, match=str(status)) as caught:
        HttpEmbedder(cfg, UsageTracker(), client=client)(["a", "b", "c", "d"])

    assert len(seen) == 1 and "single text" not in str(caught.value)


def test_a_text_that_ollama_refuses_for_its_length_goes_again_with_a_wider_batch_and_so_do_the_next_ones() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        if "options" not in sent and any(len(t) > 5 for t in sent["input"]):
            return httpx.Response(413, json={"error": "the input length exceeds the context length"})
        return ollama_reply(request)

    client, seen = serve(reply)
    embed = HttpEmbedder(EmbedderConfig(provider="ollama", model="m", base_url="http://emb.test"), UsageTracker(), client=client)

    assert embed(["ab"]) == [[2.0, 1.0]] and embed(["ab", "a long one"]) == [[2.0, 1.0], [10.0, 1.0]] and embed(["c"]) == [[1.0, 1.0]]

    options = [json.loads(r.content).get("options") for r in seen]
    assert options == [None, None, OLLAMA_WINDOW, OLLAMA_WINDOW]


def test_ollama_that_refuses_a_text_with_the_wider_batch_too_is_asked_no_more() -> None:
    client, seen = serve(lambda r: httpx.Response(413, json={"error": "the input length exceeds the context length"}))
    embed = HttpEmbedder(EmbedderConfig(provider="ollama", model="m", base_url="http://emb.test"), UsageTracker(), client=client)

    with pytest.raises(ModelError, match="context length"):
        embed(["a long one"])
    assert len(seen) == 2


def test_ollama_has_no_character_budget() -> None:
    cfg = EmbedderConfig(provider="ollama", model="m", base_url="http://emb.test")
    client, seen = serve(ollama_reply)
    texts = ["x" * 3_400 for _ in range(BATCH)]

    HttpEmbedder(cfg, UsageTracker(), client=client)(texts)

    assert [len(json.loads(r.content)["input"]) for r in seen] == [16]


def test_a_wrong_number_of_vectors_is_a_model_error() -> None:
    cfg = EmbedderConfig(provider="ollama", model="m")
    client, _ = serve(lambda r: httpx.Response(200, json={"embeddings": [[1.0]]}))

    with pytest.raises(ModelError, match="1 vectors for 2 texts"):
        HttpEmbedder(cfg, UsageTracker(), client=client)(["a", "b"])


def test_env_variables_fill_the_config(tmp_path: Path) -> None:
    env = {
        "OKF_BUNDLE": str(tmp_path), "OKF_EMBEDDER_PROVIDER": "ollama", "OKF_EMBEDDER_MODEL": "embeddinggemma",
        "OKF_EMBEDDER_BASE_URL": "http://box:11434", "OKF_EMBEDDER_API_KEY": "k", "OKF_EMBEDDER_TIMEOUT": "9",
    }

    emb = WikiConfig.from_env(env).embedder

    assert (emb.provider, emb.model, emb.base_url, emb.api_key, emb.timeout) == (
        "ollama", "embeddinggemma", "http://box:11434", "k", 9.0
    )


def test_default_is_none_and_a_provider_needs_a_model(tmp_path: Path) -> None:
    assert not WikiConfig(bundle=tmp_path).embedder.enabled
    with pytest.raises(ValidationError, match="needs a model"):
        EmbedderConfig(provider="openai")


def test_wiki_builds_the_embedder_from_the_settings_and_a_callable_wins(tmp_path: Path) -> None:
    def make(path: Path, **kw: object) -> Wiki:
        cfg = WikiConfig(bundle=path, mode="classic", embedder=EmbedderConfig(provider="ollama", model="m"))
        return Wiki(cfg, llm=FakeLLM(UsageTracker()), **kw)  # type: ignore[arg-type]

    assert isinstance(make(tmp_path / "a")._search.embedder, HttpEmbedder)

    def mine(texts: list[str]) -> list[list[float]]:
        return [[1.0] for _ in texts]

    assert make(tmp_path / "b", embedder=mine)._search.embedder is mine
    plain = Wiki(WikiConfig(bundle=tmp_path / "c", mode="classic"), llm=FakeLLM(UsageTracker()))
    assert plain._search.embedder is None
