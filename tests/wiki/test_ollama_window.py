# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A wiki on Ollama with no `llm.read_chars` takes it from the model's window (`num_ctx` of `/api/show`), read once when it opens."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path
from typing import Any

import httpx
import pytest

from llmw2 import Wiki, WikiConfig
from llmw2 import wiki as wiki_module
from llmw2.config import PROMPT_ROOM, PROVIDERS, LLMConfig
from llmw2.models.llm import CHARS_PER_TOKEN, context_warning, ollama_num_ctx, window_read_chars


def show(parameters: Any, status: int = 200) -> httpx.Client:
    """A client whose Ollama answers `/api/show` with `parameters`."""

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/show"
        return httpx.Response(status, json={"parameters": parameters})

    return httpx.Client(transport=httpx.MockTransport(answer))


def ollama(bundle: Path, **llm: Any) -> WikiConfig:
    return WikiConfig(bundle=bundle, mode="classic", llm=LLMConfig(provider="ollama", model="writer", **llm))


@pytest.mark.parametrize("parameters", ["temperature 0.1\nnum_ctx 8192\nstop <end>", {"num_ctx": 8192, "temperature": 0.1}])
def test_num_ctx_is_read_from_api_show(bundle: Path, parameters: Any) -> None:
    assert ollama_num_ctx(ollama(bundle), show(parameters)) == 8192


@pytest.mark.parametrize(("parameters", "status"), [("temperature 0.1", 200), ("num_ctx 8192", 404), (None, 200)])
def test_no_num_ctx_or_no_answer_gives_none(bundle: Path, parameters: Any, status: int) -> None:
    assert ollama_num_ctx(ollama(bundle), show(parameters, status)) is None


def test_another_provider_is_not_asked(bundle: Path) -> None:
    assert ollama_num_ctx(WikiConfig(bundle=bundle), show("num_ctx 8192")) is None


@pytest.mark.parametrize(("num_ctx", "least", "most"), [(4_096, 11_000, 11_500), (8_192, 16_000, 16_000), (16_384, 16_000, 16_000)])
def test_the_window_gives_the_largest_read_chars_a_call_fits_in(bundle: Path, num_ctx: int, least: int, most: int) -> None:
    cfg = ollama(bundle)
    got = window_read_chars(cfg, num_ctx)

    assert least <= got <= most
    # a prompt and the note written fit (context_warning's measure), and one character more would not unless capped at the provider default
    at = ollama(bundle, read_chars=got)
    assert (at.effective_read_chars + 1.2 * at.note_ceiling) / CHARS_PER_TOKEN <= num_ctx
    if got < PROVIDERS["ollama"].read_chars:
        over = ollama(bundle, read_chars=got + 1)
        assert (over.effective_read_chars + 1.2 * over.note_ceiling) / CHARS_PER_TOKEN > num_ctx


def test_a_window_too_small_for_any_budget_gives_the_least() -> None:
    assert window_read_chars(ollama(Path("w")), 1_000) == 8_000


def test_the_wiki_takes_read_chars_from_num_ctx_once(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def num_ctx(cfg: WikiConfig) -> int:
        asked.append(cfg.llm.model)
        return 4_096

    monkeypatch.setattr(wiki_module, "ollama_num_ctx", num_ctx)
    cfg = ollama(bundle)

    with Wiki(cfg) as wiki:
        assert wiki.cfg.effective_read_chars == window_read_chars(ollama(bundle), 4_096)
        assert wiki.cfg.effective_read_chars < PROVIDERS["ollama"].read_chars
        assert wiki.cfg.effective_note_chars == (wiki.cfg.effective_read_chars - PROMPT_ROOM) // 2
    with Wiki(cfg):
        pass
    assert asked == ["writer"]  # the config keeps it: a second wiki on it does not ask again
    assert cfg.llm.read_chars is None  # nothing the settings would save


@pytest.mark.parametrize(("llm", "window", "expected"), [({"read_chars": 30_000}, 8_192, 30_000), ({}, None, 16_000)])
def test_a_read_chars_given_or_an_unknown_window_keeps_its_value(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, llm: dict[str, Any], window: int | None, expected: int
) -> None:
    asked: list[bool] = []
    monkeypatch.setattr(wiki_module, "ollama_num_ctx", lambda cfg: asked.append(True) or window)

    with Wiki(ollama(bundle, **llm)) as wiki:
        assert wiki.cfg.effective_read_chars == expected
    assert asked == [True]  # asked for the guard of the answer's prompt (`StepContext.window`), read_chars given or not
    assert wiki.cfg.window_tokens == window if window else wiki.cfg.window_tokens is None


def test_the_warning_is_quiet_with_the_read_chars_from_the_window_and_speaks_for_one_too_large(bundle: Path) -> None:
    assert context_warning(ollama(bundle), show("num_ctx 8192")) is None
    warning = context_warning(ollama(bundle, read_chars=40_000), show("num_ctx 8192"))
    assert warning is not None and "num_ctx" in warning and "left empty" in warning
