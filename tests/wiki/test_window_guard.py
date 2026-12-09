# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The prompt of an answer stays within the window of the model when the wiki knows it (Ollama's `num_ctx`): the notes it reads are
composed again in a smaller room when `token_bound` says the prompt does not fit, and no model is called with a prompt over the window.
Where the window is not known (a hosted provider), nothing changes: every prompt is what it was. Fake models;
the tokenizers of Granite, Gemma and MiniCPM5
are rebuilt from their GGUF files when this computer has them (`benchmarks/token_counts`), and the real counts are checked too."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import glob
import importlib.util
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents.reading import token_bound
from llmw2.agents.researcher import NO_ANSWER
from llmw2.agents.steps import CLASSIC, StepContext
from llmw2.bundle.tree import Note
from llmw2.config import LLMConfig
from llmw2.models.llm import reply_tokens, window_read_chars
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeLLM

NAVIGATE, ANSWER = "researcher/navigate", "researcher/answer"
DATA = Path(__file__).parent / "data"
TEXTS = json.loads((DATA / "token_texts.json").read_text(encoding="utf-8"))
QUESTION = "What do the notes say about the delivery terms?"
MARGIN = 64
REAL_HOME = Path.home()  # read at import, before a test gets a home of its own


def stuff(kind: str, chars: int) -> str:
    """About `chars` characters of the text of a kind in `token_texts.json`, in paragraphs that differ (a number heads each)."""
    text = TEXTS[kind]["calibration"]
    out: list[str] = []
    while sum(len(p) + 2 for p in out) < chars:
        out.append(f"{len(out)}. {text}")
    return "\n\n".join(out)


class Recording(FakeLLM):
    """A FakeLLM that keeps the output cap of each call, and reports `prompt_tokens` as the model it stands for would."""

    def __init__(self, usage: UsageTracker, prompt_tokens: int | None = None) -> None:
        super().__init__(usage)
        self.caps: list[tuple[str, int | None]] = []
        self.prompt_tokens = prompt_tokens

    def chat(self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None) -> str:
        self.caps.append((op, max_tokens))
        self.usage.check()
        self.calls.append((op, [dict(m) for m in messages]))
        tokens = self.prompt_tokens if self.prompt_tokens is not None and op == ANSWER else 100
        self.usage.record("llm", self.model, tokens, 10, op=op)
        reply = self.replies[op].pop(0)
        return reply if isinstance(reply, str) else json.dumps(reply)


def make(
    bundle: Path, llm: FakeLLM, bodies: list[str], window: int | None = None, read_chars: int | None = None, **cfg: Any
) -> tuple[Wiki, list[Note]]:
    """A classic wiki of notes with these bodies, asked with the window of the model known (`window` tokens) or not."""
    config = WikiConfig(bundle=bundle, mode="classic", llm=LLMConfig(read_chars=read_chars), **cfg)
    wiki = Wiki(config, llm=llm)
    wiki.init()
    root = wiki.store.load()
    source = {"resource": "https://example.com", "title": "x"}
    notes = [
        wiki.store.write_note(root, title=f"Note {i}", summary=f"What note {i} holds.", body=b, tags=[], source=source)
        for i, b in enumerate(bodies)
    ]
    if window is not None:
        config._window_tokens = (config.llm.provider, config.llm.model, window)
        if read_chars is None:
            config.llm.read_chars = window_read_chars(config, window)  # as a wiki on Ollama takes it
    llm.add(NAVIGATE, {"select": [n.rel for n in notes], "done": True}).add(ANSWER, "Answer.")
    return wiki, [wiki.store.read(n.rel) for n in notes]


def prompt_of(llm: FakeLLM) -> list[dict[str, str]]:
    return next(msgs for op, msgs in llm.calls if op == ANSWER)


def bound_of(messages: list[dict[str, str]]) -> int:
    return sum(token_bound(m["content"]) for m in messages)


def tokenizers() -> dict[str, Any]:
    """The three tokenizers rebuilt from their GGUF files, or a skip when this computer does not have them."""
    path = Path(__file__).parents[2] / "benchmarks" / "token_counts" / "count_tokens.py"
    had = "OLLAMA_MODELS" in os.environ
    prev = os.environ.get("OLLAMA_MODELS")
    if not prev:
        os.environ["OLLAMA_MODELS"] = str(REAL_HOME / ".ollama" / "models")  # the tests have a home of their own (conftest)
    try:
        spec = importlib.util.spec_from_file_location("count_tokens", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if had and prev is not None:
            os.environ["OLLAMA_MODELS"] = prev
        elif not had:
            os.environ.pop("OLLAMA_MODELS", None)
    out = {}
    for name, pattern in module.MANIFESTS.items():
        found = glob.glob(str(module.STORE / pattern))
        if not found:
            pytest.skip(f"no GGUF of {name} on this computer")
        meta = module.gguf_meta(module.blob_of(found[0]))
        out[name] = (module.GemmaBPE if name == "gemma" else module.ByteBPE)(meta), module.TEMPLATE_OFFSET[name]
    return out


KINDS = ["en", "it", "it_noaccents", "nl", "de", "pl", "ru", "el", "zh", "ja", "csv", "ids", "code", "urls"]


@pytest.mark.parametrize("window", [4_096, 8_192, 16_384, 32_768])
@pytest.mark.parametrize("kind", KINDS)
def test_no_answer_prompt_is_over_the_window(bundle: Path, kind: str, window: int) -> None:
    # ARRANGE: notes of this kind of text, many more than the window holds
    llm = FakeLLM(UsageTracker())
    wiki, _ = make(bundle, llm, [stuff(kind, 30_000) for _ in range(4)], window)

    # ACT
    answer = wiki.ask(QUESTION)

    # ASSERT: the bound of the whole prompt and the chat template are within the window, and a note was read
    assert bound_of(prompt_of(llm)) + MARGIN <= window
    assert answer.notes


@pytest.mark.parametrize("kind", ["en", "it", "nl", "pl", "ru", "zh", "csv", "ids", "code"])
def test_the_real_tokens_of_the_three_readers_are_within_the_window_too(bundle: Path, kind: str) -> None:
    readers = tokenizers()
    llm = FakeLLM(UsageTracker())
    wiki, _ = make(bundle, llm, [stuff(kind, 30_000) for _ in range(4)], 8_192)

    wiki.ask(QUESTION)

    for name, (reader, offset) in readers.items():
        tokens = sum(reader.count(m["content"]) for m in prompt_of(llm)) + offset
        assert tokens + MARGIN <= 8_192, (name, tokens)


def test_a_prompt_that_fits_is_the_one_it_was_with_or_without_the_window(tmp_path: Path) -> None:
    prompts = []
    for name, window in (("cloud", None), ("big", 1_000_000)):
        llm = FakeLLM(UsageTracker())
        wiki, _ = make(tmp_path / name, llm, [stuff("en", 3_000), stuff("it", 2_000)], window, read_chars=100_000)
        wiki.ask(QUESTION)
        prompts.append(json.dumps(prompt_of(llm)))
    assert prompts[0] == prompts[1]


def test_a_note_of_dense_text_too_long_for_the_window_is_cut_and_traced(bundle: Path) -> None:
    llm = FakeLLM(UsageTracker())
    wiki, _ = make(bundle, llm, [stuff("csv", 60_000)], 8_192)

    answer = wiki.ask(QUESTION)

    assert bound_of(prompt_of(llm)) + MARGIN <= 8_192
    said = [d.choice for d in answer.decisions if d.step == "answer_room"]
    assert any("over the window" in s for s in said) and answer.text == "Answer."


def test_a_window_too_small_for_the_question_and_the_template_gets_no_call(bundle: Path) -> None:
    llm = FakeLLM(UsageTracker())
    wiki, _ = make(bundle, llm, [stuff("en", 5_000)], 300)

    answer = wiki.ask(QUESTION)

    assert ANSWER not in llm.ops and answer.text == NO_ANSWER
    assert any(d.step == "answer_room" and d.fallback for d in answer.decisions)


def test_a_custom_answer_step_is_kept_within_the_window_too(bundle: Path) -> None:
    def mine(ctx: StepContext, question: str, notes: list[Note]) -> str:
        return ctx.ask_text(ANSWER, question=question, notes="\n\n".join(f"### {n.rel}\n\n{n.full_text()}" for n in notes))

    llm = FakeLLM(UsageTracker())
    config = WikiConfig(bundle=bundle, mode="classic")
    steps = replace(CLASSIC, answer=mine)
    wiki = Wiki(config, llm=llm, steps=steps)
    wiki.init()
    root = wiki.store.load()
    note = wiki.store.write_note(root, title="N", summary="s", body=stuff("it", 40_000), tags=[], source={"resource": "https://example.com"})
    config._window_tokens = (config.llm.provider, config.llm.model, 8_192)
    config.llm.read_chars = window_read_chars(config, 8_192)
    llm.add(NAVIGATE, {"select": [note.rel], "done": True}).add(ANSWER, "Answer.")

    wiki.ask(QUESTION)

    assert bound_of(prompt_of(llm)) + MARGIN <= 8_192


def test_the_reply_cap_is_the_one_of_a_model_whose_window_is_not_known(tmp_path: Path) -> None:
    llm = Recording(UsageTracker())
    wiki, _ = make(tmp_path / "wiki", llm, [stuff("en", 5_000)], 8_192)
    wiki.ask(QUESTION)
    read_chars = window_read_chars(WikiConfig(bundle=tmp_path), 8_192)
    assert dict(llm.caps)[ANSWER] == reply_tokens(WikiConfig(bundle=tmp_path, llm=LLMConfig(read_chars=read_chars)).effective_note_chars)


def test_a_reply_over_the_window_by_the_tokens_it_reports_is_traced(bundle: Path) -> None:
    llm = Recording(UsageTracker(), prompt_tokens=8_150)
    wiki, _ = make(bundle, llm, [stuff("en", 5_000)], 8_192)

    answer = wiki.ask(QUESTION)

    assert any(d.step == "answer_room" and d.fallback and "cut its start" in d.choice for d in answer.decisions)
    quiet = Recording(UsageTracker(), prompt_tokens=3_000)
    wiki2, _ = make(bundle.parent / "other", quiet, [stuff("en", 5_000)], 8_192)
    assert not any("cut its start" in d.choice for d in wiki2.ask(QUESTION).decisions)
