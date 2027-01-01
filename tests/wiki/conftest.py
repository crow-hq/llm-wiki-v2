# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import base64
import contextlib
import json
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from llmw2 import Wiki, WikiConfig, config
from llmw2.models.usage import UsageTracker
from tests.wiki.fakes import FakeClassifier, FakeLLM

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh home and no model settings from the shell: no test sees ~/.config/llm-wiki or a real key."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Path.home() on Windows reads USERPROFILE, not HOME
    for key in [k for k in os.environ if k.startswith("OKF_") or k.endswith("_API_KEY") or k == "XDG_CONFIG_HOME"]:
        monkeypatch.delenv(key)
    return home


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests talk to fakes only: a real model call would pass silently through the LLM fallback."""
    connect = socket.socket.connect

    def local_only(sock: socket.socket, address: Any) -> None:
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise OSError(f"network access in a test: {address}")
        connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", local_only)


@pytest.fixture(autouse=True)
def closed_wikis(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every `Wiki` a test makes is closed after it, as a program closes the wikis it opens: its index files hold SQLite connections
    that would otherwise be left to the garbage collector (a `ResourceWarning` from Python 3.13), at a moment of another test. The same
    for the searches, indexes and journals a test makes on its own (`NoteSearch`, `SearchIndex`, `PassageIndex`, `Sources`, `Journal`):
    closing `Wiki`s first lets `_finish_journal()` use their `Hub`'s journal, then closing remaining `Journal`s joins every background
    spare-segment thread so none outlives its test."""
    from llmw2.bundle.journal import Journal
    from llmw2.passageindex import PassageIndex, Sources
    from llmw2.search import NoteSearch
    from llmw2.searchindex import SearchIndex

    wikis: list[Any] = []
    others: list[Any] = []
    journals: list[Any] = []

    def track(cls: type, bucket: list[Any]) -> None:
        init = cls.__init__

        def tracked(self: Any, *args: Any, **kwargs: Any) -> None:
            init(self, *args, **kwargs)
            bucket.append(self)

        monkeypatch.setattr(cls, "__init__", tracked)

    track(Wiki, wikis)
    for cls in (NoteSearch, SearchIndex, PassageIndex, Sources):
        track(cls, others)
    track(Journal, journals)
    yield
    for bucket in (wikis, others, journals):
        for owner in reversed(bucket):
            with contextlib.suppress(Exception):  # a test may leave one in a state close() refuses: what it opened goes all the same
                owner.close()


@pytest.fixture(autouse=True, scope="session")
def writer_reads_short_sources() -> Iterator[None]:
    """The suite files short texts with a scripted writer: `short_source` is 0 where a test does not set it, also in the fixtures
    of a module (`test_short_sources.py` covers the source that is its own note, with the library's default)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config, "SHORT_SOURCE", 0)
        yield


@pytest.fixture(autouse=True)
def whole_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first search waits for the index's build: on a slow machine it can take more than `BUILD_WINDOW`, and the answer is then
    partial (`test_search_background.py` covers that and sets its own window); the rest of the suite expects whole answers."""
    from llmw2 import searchindex as si

    monkeypatch.setattr(si, "BUILD_WINDOW", 30.0)


@pytest.fixture(autouse=True)
def no_disk_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip hardware disk barriers (`fsync`, `fdatasync`, `sync`) on ephemeral `tmp_path` test files while keeping every library call
    path, spy hook and coverage line intact (`journal._SYNC` stays `_plain_fsync`, which calls `os.fsync`)."""
    from llmw2.bundle import journal as J

    def noop(_fd: int = 0) -> None:
        return None

    monkeypatch.setattr(os, "fsync", noop)
    if hasattr(os, "fdatasync"):
        monkeypatch.setattr(os, "fdatasync", noop)
    if hasattr(os, "sync"):
        monkeypatch.setattr(os, "sync", lambda: None)
    monkeypatch.setattr(J, "_FLUSH", noop)


@pytest.fixture
def tracker() -> UsageTracker:
    return UsageTracker()


@pytest.fixture
def llm(tracker: UsageTracker) -> FakeLLM:
    return FakeLLM(tracker)


@pytest.fixture
def classifier(tracker: UsageTracker) -> FakeClassifier:
    return FakeClassifier(tracker)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    return tmp_path / "wiki"


@pytest.fixture
def bundle_2_1_1(bundle: Path) -> Path:
    """A wiki written by the version 2.1.1 itself with `ContentLLM`, in classic mode: two documents of a connector "mine", one of them
    synced twice, a text ingested ("crane-1"), a note written by hand, and one entry in the journal that was never filed ("lamp-1")."""
    files = json.loads((Path(__file__).parent / "data" / "wiki_2_1_1.json").read_text(encoding="utf-8"))
    for rel, content in files.items():
        path = bundle / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        # a segment of the journal is filled up with zeros, which the file of this test leaves out
        text = content.encode() if isinstance(content, str) else base64.b64decode(content["base64"]).ljust(content["size"], b"\0")
        path.write_bytes(text)
    return bundle


@pytest.fixture
def classic_wiki(bundle: Path, llm: FakeLLM) -> Wiki:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    return wiki


@pytest.fixture
def crow_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> Wiki:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow"), llm=llm, classifier=classifier)
    wiki.init()
    return wiki


@pytest.fixture
def client(classic_wiki: Wiki) -> TestClient:
    """The HTTP API over the classic wiki."""
    from fastapi.testclient import TestClient

    from llmw2.server import create_app

    return TestClient(create_app(classic_wiki))


@pytest.fixture(autouse=True)
def no_ollama_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wiki on Ollama asks the model's window as it opens (`ollama_num_ctx`), and `setup` the models it has: not of an Ollama that may
    run on this computer."""
    from llmw2 import cli, wiki

    monkeypatch.setattr(wiki, "ollama_num_ctx", lambda cfg: None)
    monkeypatch.setattr(cli, "ollama_models", lambda: None)


@pytest.fixture(autouse=True)
def listing_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests edit notes by hand and search at once: a reader lists the wiki at every search here. The window a reader trusts its
    last listing for (`LISTING_LOOK`) has a test of its own, which sets it back."""
    from llmw2 import searchindex

    monkeypatch.setattr(searchindex, "LISTING_LOOK", 0.0)
