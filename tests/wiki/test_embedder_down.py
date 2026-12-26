# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An embedder that does not answer: the searches go on by words alone and say so, and only one of them waits for it."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli, search
from llmw2.config import EmbedderConfig
from llmw2.errors import ModelError
from llmw2.models.embedder import HttpEmbedder
from llmw2.models.usage import UsageTracker
from llmw2.search import WORDS_ALONE
from llmw2.server import create_app
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_remember import make as filing

pytest.importorskip("mcp")

NOTES = [
    ("Refunds", "A customer has thirty days to ask for a refund."),
    ("Shipping", "Parcels leave the depot every Monday."),
    ("Badges", "Lost badges are replaced by the front desk."),
]


class Embedder:
    """The same vector for every text while it is up; keeps what it was asked."""

    def __init__(self) -> None:
        self.up, self.calls, self.seen = False, 0, [""]

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if not self.up:
            raise ModelError("embedder request to http://localhost:11434/api/embed failed: refused")
        self.seen += texts
        return [[1.0, 0.0] for _ in texts]


def add(wiki: Wiki, title: str, body: str) -> None:
    wiki.store.write_note(wiki.store.load(), title=title, summary=title, body=body, tags=[], source={"resource": "/raw/x.md"})


def make(folder: Path, embedder: Embedder | None, fusion: str = "rrf") -> Wiki:
    cfg = WikiConfig(bundle=folder, mode="classic", embedder=EmbedderConfig(fusion=fusion))  # type: ignore[arg-type]
    wiki = Wiki(cfg, llm=FakeLLM(UsageTracker()), embedder=embedder)
    wiki.init()
    for title, body in NOTES:
        add(wiki, title, body)
    return wiki


@pytest.mark.parametrize("fusion", ["rrf", "slots"])
def test_the_search_gives_the_notes_words_alone_give_and_says_so(tmp_path: Path, fusion: str) -> None:
    wiki, plain = make(tmp_path / "down", Embedder(), fusion), make(tmp_path / "none", None, fusion)

    for query in ("refund customer desk", "parcels Monday refund", 'who has "badges" on Monday', "zebra"):
        hits, expected = wiki.search(query, k=3), plain.search(query, k=3)

        assert [h.path for h in hits] == [h.path for h in expected]
        assert (hits.words_alone, hits.message) == (True, WORDS_ALONE) and (expected.words_alone, expected.message) == (False, "")
    [warning] = [w for w in wiki.status()["warnings"] if WORDS_ALONE in w]
    assert warning.endswith("failed: refused")
    assert not [w for w in plain.status()["warnings"] if WORDS_ALONE in w]


def test_it_is_asked_again_after_a_while_and_a_note_written_meanwhile_gets_its_vector_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    emb, now = Embedder(), [1000.0]
    wiki = make(tmp_path / "wiki", emb)
    monkeypatch.setattr(search.time, "monotonic", lambda: now[0])

    wiki.search("refund")
    add(wiki, "Parking", "The gate of the car park opens at seven.")
    found = wiki.search("gate park")
    now[0] += search.EMBEDDER_REST - 1
    wiki.search("refund")
    assert [h.path for h in found] == ["parking.md"] and emb.calls == 1  # the note is found by its words, and nobody else asked

    emb.up, now[0] = True, now[0] + 2
    hits = wiki.search("gate park")

    assert not hits.message and len(hits) == 4  # by meaning too: every note has a vector
    assert sum("car park" in text for text in emb.seen) == 1
    assert not [w for w in wiki.status()["warnings"] if WORDS_ALONE in w]


def test_it_is_not_asked_with_no_note_to_rank_and_an_index_it_made_puts_it_back(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path / "wiki", emb)

    assert wiki.search("refund", where={"team": "x"}).words_alone is False and emb.calls == 0
    assert wiki.search("refund").words_alone is True and wiki.search("refund", where={"team": "x"}).words_alone is False
    emb.up = True
    wiki.build_index()
    assert wiki.search("refund").words_alone is False


def test_the_searches_in_line_behind_the_first_do_not_wait_for_it(tmp_path: Path) -> None:
    emb = Embedder()
    wiki = make(tmp_path / "wiki", emb)
    asked = emb.__call__

    class Slow:
        def __call__(self, texts: list[str]) -> list[list[float]]:
            time.sleep(0.3)
            return asked(texts)

    wiki._search.embedder = Slow()
    found: list[bool] = []
    threads = [threading.Thread(target=lambda: found.append(wiki.search("refund").words_alone)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert found == [True] * 6 and emb.calls == 1


def test_a_memory_filed_while_it_is_down_is_found_by_its_words_and_an_answer_says_so(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from llmw2.memory import Memory

    emb = Embedder()
    filer, _ = filing(bundle, embedder=emb)
    note = filer.remember("topic: robots-1\nThe quokka server is restarted by hand.").wait(30)["note"]
    assert [h.path for h in filer.search("quokka server")] == [note]
    filer.close()
    tracker, question = UsageTracker(), "Is the quokka server restarted by hand?"
    llm = FakeLLM(tracker).add("researcher/answer", *[f"By hand [{note}]."] * 4)
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", mcp=True), llm=llm, classifier=FakeClassifier(tracker), embedder=emb)

    result = anyio.run(lambda: Memory(lambda: wiki).server.call_tool("recall", {"question": question}))
    assert (result.structured_content or {})["message"] == wiki.ask(question).message == WORDS_ALONE
    emb.up, wiki._search._rest_until = True, 0.0
    assert wiki.search("quokka").message == wiki.ask(question).message == ""
    assert sum("restarted by hand" in text for text in emb.seen) >= 1  # its vector, made at the first search that found it back
    emb.up = False
    monkeypatch.setattr(cli, "make_wiki", lambda *a, **k: wiki)
    assert cli.main(["--bundle", str(bundle), "ask", question]) == 0
    assert WORDS_ALONE in capsys.readouterr().err


def test_the_api_and_the_mcp_tool_say_it(tmp_path: Path) -> None:
    from llmw2.memory import listed

    wiki = make(tmp_path / "wiki", Embedder())
    hits = wiki.search("refund")

    result = listed(hits)
    assert result.structured_content["message"] == WORDS_ALONE and result.content[-1].text == WORDS_ALONE  # type: ignore[union-attr]
    assert TestClient(create_app(wiki, local_only=False)).get("/search", params={"q": "refund"}).json()["message"] == WORDS_ALONE


@pytest.mark.parametrize(("provider", "requests"), [("ollama", 1), ("openai", 3)])
def test_an_ollama_that_is_not_there_is_asked_once(provider: str, requests: int, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def refused(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["model"])
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr("llmw2.models.client.time.sleep", lambda s: None)
    client = httpx.Client(transport=httpx.MockTransport(refused))
    with pytest.raises(ModelError, match="refused"):
        HttpEmbedder(EmbedderConfig(provider=provider, model="m"), UsageTracker(), client=client)(["a"])  # type: ignore[arg-type]

    assert len(seen) == requests
