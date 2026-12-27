# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`answer_sources` reads the passages of the sources of every note of the wiki (of those `where` keeps), ranked by BM25 on the
question alone, so that a fact a note left out is read even when its note is not found; the index of the passages is kept between
answers and gives what a fresh one gives. On by default wherever the wiki is opened: the library, the settings, the command line, the
HTTP API and the MCP memory; `OKF_ANSWER_SOURCES=false` (or `answer_sources: false`) turns it off. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli, passageindex
from llmw2.agents import reading
from llmw2.bundle.origin import Origin
from llmw2.bundle.store import raw_sources
from llmw2.bundle.tree import Note
from llmw2.config import CrowConfig
from llmw2.passageindex import OK, PASSAGES_FILE, PassageIndex
from llmw2.server import create_app
from llmw2.settings import Settings
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_answer_sources import ANSWER, FILLER, PLACE, QUESTION, ask, raw_note

ARCHIVE = "Shipping archive"


def make_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, **cfg: object) -> tuple[Wiki, str]:
    """A CROW wiki that reads one note: the zebra team's, its meetings, and an archive note that shares no word with the question,
    whose source says where the team met. Returns the archive note's path."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=1, rerank=False), **cfg), llm=llm, classifier=classifier)
    wiki.init()
    raw_note(wiki, "Zebra team", "The zebra team runs the widget launch. " * 3 + FILLER, "The zebra team was set up. " + FILLER)
    archive = raw_note(wiki, ARCHIVE, "Cargo manifests of the port, by quarter.", f"{FILLER} {PLACE} {FILLER}")
    for i in range(20):  # notes on the team the search finds before the archive, which shares no word with the question
        raw_note(wiki, f"Zebra team meeting {i}", f"The zebra team met to review item {i}. {FILLER}", f"Item {i} was reviewed.")
    return wiki, archive


def note(rel: str, body: str = "Other words.") -> Note:
    return Note(path=Path(rel), rel=rel, frontmatter={"title": rel[:-3], "description": "x"}, body=body)


def test_a_passage_of_a_note_the_search_did_not_find_is_read(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE: the same wiki, with the notes alone and with the passages (the default)
    off_wiki, _ = make_wiki(bundle / "off", llm, classifier, answer_sources=False)
    off, _ = ask(off_wiki, llm)
    on_wiki, archive = make_wiki(bundle / "on", llm, classifier)

    # ACT
    on, answer = ask(on_wiki, llm, f"In the harbour office in Lisbon [{archive}].")

    # ASSERT: read under the title and summary of the note that cites its source, in no more characters than the notes alone
    assert archive not in [hit.path for hit in on_wiki.search(QUESTION, k=16)]  # all the search offers the answer
    assert PLACE not in off and PLACE in on
    assert f"### {archive}\n\nTitle: {ARCHIVE}\nSummary: About {ARCHIVE.lower()}.\n\n{reading.PASSAGE_UNDATED}\n\n" in on
    # no source has a day and each was filed with no original: the passages come after the best note's text, in the order the
    # copies were filed; the line of the best note's passages of their own is paid by the passages
    assert on.index("The zebra team runs the widget launch.") < on.index(f"### {archive}")
    assert len(on) <= len(off)
    assert answer.citations == [archive]  # type: ignore[attr-defined]
    off_wiki.close()
    on_wiki.close()


def test_the_time_of_a_source_s_version_is_its_original_s_else_when_it_was_filed(bundle: Path) -> None:
    # ARRANGE: a copy of a synced file (its original's time), one told with no original, one of a file kept with no time of its own
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow"))
    wiki.init()
    store = wiki.store
    synced = store.save_raw("A.", title="a", resource=None, origin=Origin("local", "", "a.md", modified="2024-05-01T10:20:30+02:00"))
    zulu = store.save_raw("Z.", title="z", resource=None, origin=Origin("onedrive", "me", "z", modified="2024-05-01T08:20:30.5Z"))
    told = store.save_raw("B.", title="b", resource=None)
    kept = store.save_raw("C.", title="c", resource="C:/docs/c.pdf")
    elsewhere = "/raw/imported-copy.md"
    (bundle / "raw" / "imported-copy.md").write_text((bundle / told.lstrip("/")).read_text(encoding="utf-8"), encoding="utf-8")

    # ACT
    times = [store.raw_version_at(raw) for raw in (synced, zulu, told, kept, elsewhere, "/raw/../x.md")]

    # ASSERT: in UTC to the second; the time it was filed from its name; none known for the others
    stamp = told.removeprefix("/raw/")[:15]
    assert times[:2] == ["2024-05-01T08:20:30", "2024-05-01T08:20:30"]
    assert times[2] == f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}"
    assert times[3:] == [None, None, None]
    wiki.close()


def test_where_keeps_out_the_sources_of_the_notes_it_leaves_out(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    # ARRANGE: the zebra team's note, and the archive's, of another team, whose source says where the zebra team met
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=1, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    for title, team, body, text in [
        ("Zebra team", "zebra", "The zebra team runs the widget launch. " + FILLER, "The zebra team was set up. " + FILLER),
        (ARCHIVE, "port", "Cargo manifests of the port, by quarter.", f"{FILLER} {PLACE} {FILLER}"),
    ]:
        raw = wiki.store.save_raw(text, title=f"{title} source", resource=None)
        wiki.store.write_note(
            wiki.store.load(), title=title, summary=f"About {title.lower()}.", body=body, tags=[], source={"resource": raw, "title": title},
            fields={"team": team},
        )

    # ACT
    llm.add(ANSWER, "Answer.", "Answer.")
    wiki.ask(QUESTION)
    everywhere = answer_prompt(llm)
    llm.calls.clear()
    wiki.ask(QUESTION, where={"team": "zebra"})
    kept = answer_prompt(llm)

    # ASSERT: the archive's source is read, unless `where` leaves its note out
    assert PLACE in everywhere and PLACE not in kept
    wiki.close()


def test_a_copy_is_ranked_by_its_words_alone() -> None:
    weak = reading.Copy("/raw/a.md", "The plan was talked about once.", note("a.md"))
    strong = reading.Copy("/raw/b.md", "The plan was signed in Lisbon: the plan, signed, in Lisbon.", note("b.md"))
    out = reading.best_passages("Where was the plan signed in Lisbon?", [weak, strong], 5_000)
    assert [c.raw for c, _, _ in out] == ["/raw/b.md", "/raw/a.md"]  # the first copy, of the note found first, does not come first


def test_a_note_read_whole_is_never_left_out_for_the_passages() -> None:
    # ARRANGE: notes all read whole, and long sources of other notes whose passages match the question
    notes = [note(f"n{i}.md", f"Fact {i} of the budget, as agreed. " * 12) for i in range(6)]
    texts = [f"{FILLER} The plan was signed in Lisbon on day {i}. {FILLER}" for i in range(6)]
    copies = [reading.Copy(f"/raw/r{i}.md", text, note(f"x{i}.md")) for i, text in enumerate(texts)]
    room = sum(reading.room_of(n) for n in notes) + 100
    assert reading.within(QUESTION, notes, room) == notes

    # ACT
    given, count = reading.with_passages("Where was the plan signed in Lisbon?", notes, room, copies, lambda raw: None)

    # ASSERT: passages are read, every note is still read (at least its title and summary), and the whole is no longer
    assert count > 0
    assert {n.rel for n in notes} <= {n.rel for n in given}
    assert sum(reading.room_of(n) for n in given) <= sum(reading.room_of(n) for n in notes)


# -- the index on disk -------------------------------------------------------------------------------------------------------------

TEXTS = [f"{FILLER} The plan was signed in Lisbon on day {i}. {FILLER}" for i in range(6)]
QUESTIONS = ("Where was the plan signed?", "What happened on day 3 in Lisbon?", "Which item of the widget plan was kept?")


def saved(bundle: Path, llm: FakeLLM, texts: list[str]) -> tuple[Wiki, list[str]]:
    """A wiki with these raw copies; their paths."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    return wiki, [wiki.store.save_raw(text, title=f"Source {i}", resource=None) for i, text in enumerate(texts)]


def same(got: list[tuple[reading.Copy, int, str]]) -> list[tuple[str, int, str]]:
    return [(c.raw, s, t) for c, s, t in got]


def test_the_index_on_disk_gives_the_passages_of_an_index_of_the_copies_alone(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE: copies with ties, one of which its note says in part, given in three orders
    wiki, raws = saved(bundle, llm, TEXTS)
    notes = [note(f"n{i}.md", "The plan was signed in Lisbon on day 0." if i == 0 else "Other words.") for i in range(6)]
    index = PassageIndex(bundle)
    index.sync(wiki.store)

    for q in QUESTIONS:
        for order in (range(6), range(5, -1, -1), range(2, 6)):
            # ACT
            got = index.best(q, [reading.Copy(raws[i], "", notes[i]) for i in order], 5_000)

            # ASSERT: the same passages in the same order as a fresh index of these copies' texts
            texts = [reading.Copy(raws[i], wiki.store.read(raws[i]).body, notes[i]) for i in order]
            assert same(got) == same(reading.best_passages(q, texts, 5_000))
    index.close()
    wiki.close()


def test_the_notes_and_the_passages_are_ranked_by_the_one_bm25_of_lexical(
    bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections import Counter

    from llmw2.agents import lexical

    # ARRANGE: the term of BM25 counted where it is summed
    wiki, raws = saved(bundle, llm, TEXTS)
    index = PassageIndex(bundle)
    index.sync(wiki.store)
    term, summed = lexical.term, []

    def counted(*args: float) -> float:
        summed.append(args)
        return term(*args)

    monkeypatch.setattr(lexical, "term", counted)
    docs = {"x": "alpha beta beta", "y": "beta gamma", "z": "delta alpha"}

    # ACT
    scores = lexical.Bm25({k: Counter(lexical.words(t)) for k, t in docs.items()}).scores("beta alpha")
    from_index = len(summed)
    got = index.best(QUESTIONS[0], [reading.Copy(r, "", note("a.md")) for r in raws], 5_000)

    # ASSERT: both sum `lexical.term` with `lexical.idf`, to the last bit as written out here
    avg = 7 / 3
    want_x = term(lexical.idf(3, 2), 2, 3, avg) + term(lexical.idf(3, 2), 1, 3, avg)
    assert scores["x"] == want_x and scores["z"] == term(lexical.idf(3, 2), 1, 2, avg)
    assert from_index in (2, 4) and got and len(summed) > from_index  # a call a word with numpy, a call a posting without
    index.close()
    wiki.close()


def test_the_sources_of_the_answers_live_with_the_passages_index(bundle: Path, llm: FakeLLM) -> None:
    from llmw2.agents import researcher

    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)

    assert researcher.Sources is passageindex.Sources  # the name the answers and the wiki read it by
    assert isinstance(wiki._sources, passageindex.Sources) and isinstance(wiki._sources.passages, PassageIndex)
    wiki.close()


def test_another_process_reads_the_index_without_splitting_the_copies_again(
    bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki, raws = saved(bundle, llm, TEXTS)
    first = PassageIndex(bundle)
    first.sync(wiki.store)
    want = same(first.best(QUESTIONS[0], [reading.Copy(r, "", note("a.md")) for r in raws], 5_000))
    first.close()

    def split(text: str) -> object:
        raise AssertionError("split again")

    monkeypatch.setattr(reading, "_counted", split)
    second = PassageIndex(bundle)
    second.sync(wiki.store)

    assert want and same(second.best(QUESTIONS[0], [reading.Copy(r, "", note("a.md")) for r in raws], 5_000)) == want
    second.close()
    wiki.close()


def test_the_index_takes_a_copy_changed_or_gone_and_a_note_that_changed(bundle: Path, llm: FakeLLM) -> None:
    wiki, raws = saved(bundle, llm, ["The plan was signed in Porto."])
    index = PassageIndex(bundle)
    index.sync(wiki.store)
    old = reading.Copy(raws[0], "", note("a.md"))
    assert [t for _, _, t in index.best("Where was the plan signed?", [old], 5_000)] == ["The plan was signed in Porto."]

    path = bundle / raws[0].lstrip("/")
    path.write_text(path.read_text(encoding="utf-8").replace("Porto", "Lisbon"), encoding="utf-8")
    index.written(wiki.store, [raws[0].lstrip("/")])
    assert [t for _, _, t in index.best("Where was the plan signed?", [old], 5_000)] == ["The plan was signed in Lisbon."]
    said = reading.Copy(raws[0], "", note("a.md", "The plan was signed in Lisbon."))
    assert index.best("Where was the plan signed?", [said], 5_000) == []  # its note now says it word for word

    path.unlink()
    index.sync(wiki.store, again=True)
    assert len(index) == 0 and index.best("Where was the plan signed?", [old], 5_000) == []
    index.close()
    wiki.close()


def test_a_purged_copy_leaves_no_word_in_the_files_of_the_index(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE: a copy with a word no other holds, indexed
    wiki, raws = saved(bundle, llm, ["The code word is Zorblaxquint. " * 5, TEXTS[0]])
    sources = wiki._sources
    sources.passages.sync(wiki.store)
    assert sources.passages.best("Zorblaxquint", [reading.Copy(raws[0], "", note("a.md"))], 5_000)

    # ACT: the copy goes, as a purge takes it
    (bundle / raws[0].lstrip("/")).unlink()
    done = sources.forget(wiki.store)

    # ASSERT: its rows are zeroed and the WAL cut: none of its words is left in the files
    files = b"".join(p.read_bytes() for p in (bundle / PASSAGES_FILE).parent.glob("passages-v1.sqlite*"))
    assert done and b"orblaxquint" not in files.lower() and b"code word" not in files.lower()
    wiki.close()


def test_a_damaged_file_is_made_again_and_one_that_cannot_be_written_is_kept_in_memory(
    bundle: Path, llm: FakeLLM, tmp_path: Path
) -> None:
    wiki, raws = saved(bundle, llm, TEXTS[:2])
    copies = [reading.Copy(r, "", note("a.md")) for r in raws]
    (bundle / PASSAGES_FILE).parent.mkdir(parents=True, exist_ok=True)
    (bundle / PASSAGES_FILE).write_bytes(b"not a database" * 100)
    damaged = PassageIndex(bundle)
    damaged.sync(wiki.store)
    blocked = tmp_path / "blocked"
    (blocked / ".llmw2").mkdir(parents=True)
    (blocked / ".llmw2" / "cache").write_text("a file where the folder goes", encoding="utf-8")
    memory = PassageIndex(blocked)
    memory.sync(wiki.store)

    assert damaged.best(QUESTIONS[0], copies, 5_000) and memory.best(QUESTIONS[0], copies, 5_000)
    assert same(damaged.best(QUESTIONS[0], copies, 5_000)) == same(memory.best(QUESTIONS[0], copies, 5_000))
    damaged.close()
    memory.close()
    wiki.close()


def test_a_file_of_another_version_is_made_again(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE: a file of an older version, whose tables have other columns
    wiki, raws = saved(bundle, llm, TEXTS[:2])
    copies = [reading.Copy(r, "", note("a.md")) for r in raws]
    (bundle / PASSAGES_FILE).parent.mkdir(parents=True, exist_ok=True)
    old = sqlite3.connect(bundle / PASSAGES_FILE)
    old.executescript(
        "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID; INSERT INTO meta VALUES ('format', 'old');"
        "CREATE TABLE copies(id INTEGER PRIMARY KEY, raw TEXT UNIQUE NOT NULL, stamp TEXT NOT NULL);"
        "INSERT INTO copies(raw, stamp) VALUES ('raw/x.md', '1:1');"
    )
    old.commit()
    old.close()

    # ACT
    index = PassageIndex(bundle)
    index.sync(wiki.store)

    # ASSERT
    texts = [reading.Copy(c.raw, wiki.store.read(c.raw).body, c.note) for c in copies]
    assert same(index.best(QUESTIONS[0], copies, 5_000)) == same(reading.best_passages(QUESTIONS[0], texts, 5_000))
    assert index.states(raws) == dict.fromkeys(raws, OK)
    index.close()
    wiki.close()


def test_a_filing_puts_its_copy_in_the_index_before_any_answer(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    wiki.store.save_raw("The plan was signed in Porto.", title="Plan", resource=None)
    assert not (bundle / PASSAGES_FILE).exists()  # no file before an answer, a search or an index build
    wiki.build_index()
    with wiki.store.lock():
        raw = wiki.store.save_raw("The plan was signed in Lisbon.", title="Plan again", resource=None)

    assert wiki._sources.passages.states([raw]) == {raw: OK}  # told by the write, no answer and no search yet
    wiki.close()


def test_the_passages_go_through_the_wiki_s_redact(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, _ = make_wiki(bundle, llm, classifier)
    wiki.redact = lambda text: text.replace("harbour office", "[redacted]")

    prompt, _ = ask(wiki, llm)

    assert "harbour office" not in prompt and "[redacted] in Lisbon" in prompt
    wiki.close()


def test_a_source_that_cannot_be_read_is_left_out_and_traced(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ARRANGE: the archive's source held by another program (an antivirus, an editor on Windows)
    wiki, _ = make_wiki(bundle, llm, classifier)
    store_read, tried = wiki.store.read, []

    def read(rel: str) -> object:
        if "shipping-archive" in rel:
            tried.append(rel)
            raise PermissionError(13, "The process cannot access the file", rel)
        return store_read(rel)

    monkeypatch.setattr(wiki.store, "read", read)

    # ACT
    first, answer = ask(wiki, llm)
    again, _ = ask(wiki, llm)

    # ASSERT: the answer is given with the other sources, the copy left out is traced, and not tried again while its file is the same
    assert PLACE not in first and first == again
    assert any(d.step == "answer_sources" and d.fallback and "could not be read" in d.choice for d in answer.decisions)  # type: ignore[attr-defined]
    assert len(tried) == 1
    wiki.close()


def test_a_purged_copy_leaves_the_kept_index(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, archive = make_wiki(bundle, llm, classifier)
    first, _ = ask(wiki, llm)
    kept = len(wiki._sources.passages)
    note = wiki.store.note_at(archive)
    assert note is not None
    for raw in raw_sources(note.frontmatter):
        (bundle / raw.lstrip("/")).unlink()  # as a purge leaves it

    again, _ = ask(wiki, llm)

    assert PLACE in first and PLACE not in again
    assert 0 < len(wiki._sources.passages) < kept
    wiki.close()


def test_answers_at_once_share_the_index(bundle: Path, llm: FakeLLM) -> None:
    # ARRANGE: copies with ties, read by eight answers at once in different orders, while the folder is looked at again
    wiki, raws = saved(bundle, llm, TEXTS * 2)
    notes = [note(f"n{i}.md") for i in range(len(raws))]
    jobs = [(QUESTIONS[i % 3], list(range(i % 4, len(raws))) if i % 2 else list(range(len(raws)))[::-1]) for i in range(24)]
    index = wiki._sources.passages

    def run(job: tuple[str, list[int]]) -> list[tuple[str, int, str]]:
        index.sync(wiki.store, again=True)
        return same(index.best(job[0], [reading.Copy(raws[i], "", notes[i]) for i in job[1]], 5_000))

    # ACT
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(run, jobs))

    # ASSERT: each as a fresh index of its copies gives
    for (q, order), out in zip(jobs, got, strict=True):
        texts = [reading.Copy(raws[i], wiki.store.read(raws[i]).body, notes[i]) for i in order]
        assert out == same(reading.best_passages(q, texts, 5_000))
    wiki.close()


def test_the_wiki_on_the_client_models_shares_the_kept_index(bundle: Path, llm: FakeLLM) -> None:
    pytest.importorskip("mcp")
    from llmw2.memory import with_client
    from llmw2.models.relay import Relay

    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    client = with_client(wiki, Relay())
    assert client._sources is wiki._sources
    client.close()
    wiki.close()


def test_the_wiki_on_the_client_models_leaves_the_shared_index_open_when_it_closes(bundle: Path, llm: FakeLLM) -> None:
    pytest.importorskip("mcp")
    from llmw2.memory import with_client
    from llmw2.models.relay import Relay

    # ARRANGE: the wiki's passages' index open, as after an answer
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic"), llm=llm)
    wiki.init()
    wiki.store.save_raw("The plan was signed in Lisbon.", title="Plan", resource=None)
    wiki._sources.passages.sync(wiki.store)
    held = wiki._sources.passages._db

    # ACT: a job on the client's models ends (`Memory.run` closes its wiki)
    with with_client(wiki, Relay()):
        pass

    # ASSERT: the connection the wiki lent is the one it still holds, open; the wiki closes it
    assert held is not None and wiki._sources.passages._db is held
    assert held.execute("SELECT count(*) FROM copies").fetchone()[0] == 1
    wiki.close()
    assert wiki._sources.passages._db is None


# -- on by default wherever the wiki is opened --------------------------------------------------------------------------------------


def write_settings(tmp_path: Path, **saved: object) -> dict[str, str]:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    return {"OKF_CONFIG": str(path), "OKF_BUNDLE": str(tmp_path / "wiki")}


def test_the_settings_turn_it_on_by_default_and_off_from_the_file_or_the_environment(tmp_path: Path) -> None:
    assert Settings(env=write_settings(tmp_path)).config().answer_sources is True
    assert Settings(env=write_settings(tmp_path, answer_sources=False)).config().answer_sources is False
    assert Settings(env={**write_settings(tmp_path), "OKF_ANSWER_SOURCES": "false"}).config().answer_sources is False


@pytest.mark.parametrize(("env", "on"), [({}, True), ({"OKF_ANSWER_SOURCES": "false"}, False)])
def test_the_command_line_opens_the_wiki_with_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], on: bool) -> None:
    for name, value in {**write_settings(tmp_path), **env}.items():
        monkeypatch.setenv(name, value)
    wiki = cli.settings_wiki(bundle=tmp_path / "wiki")
    assert wiki.cfg.answer_sources is on
    wiki.close()


def answer_prompt(llm: FakeLLM) -> str:
    return next(msgs[-1]["content"] for op, msgs in llm.calls if op == ANSWER)


def test_the_http_api_and_the_mcp_memory_read_the_passages(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki, _ = make_wiki(bundle, llm, classifier)

    llm.add(ANSWER, "Answer.")
    assert TestClient(create_app(wiki)).post("/ask", json={"question": QUESTION}).status_code == 200
    by_http = answer_prompt(llm)
    llm.calls.clear()
    llm.add(ANSWER, "Answer.")
    call(wiki, "recall", {"question": QUESTION})
    by_mcp = answer_prompt(llm)

    assert PLACE in by_http and by_http == by_mcp
    wiki.close()


# -- the index's file failing never breaks an answer or a search ---------------------------------------------------------


def _locked(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    """Another connection that holds a write on the passages' file (another program writing), the wait cut to nothing."""
    monkeypatch.setattr(passageindex, "BUSY_S", 0.05)
    other = sqlite3.connect(str(bundle / PASSAGES_FILE), isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    return other


def test_an_answer_with_the_index_locked_is_given(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    monkeypatch.setattr(passageindex, "BUSY_S", 0.05)  # set before the held connection opens, else it waits 30 s
    wiki, _, _ = found_wiki(bundle, llm, classifier)
    ask(wiki, llm)  # the file is made
    other = _locked(bundle, monkeypatch)
    try:
        raw_note(wiki, "Late note", "A late note on the zebra team.", "The zebra team met again in Porto.")  # a copy to take
        _, answer = ask(wiki, llm)
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert answer.text == "Answer."  # type: ignore[attr-defined]
    assert any(d.step == "answer_sources" and d.fallback and "index failed" in str(d.choice) for d in answer.decisions)  # type: ignore[attr-defined]
    assert "the passages' index failed" in caplog.text
    wiki.close()


def test_an_answer_with_the_index_failing_reads_the_sources_of_the_notes_found(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    wiki, team, log = found_wiki(bundle, llm, classifier)

    def failing(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(PassageIndex, "sync", failing)
    prompt, answer = ask(wiki, llm)
    assert PLACE in prompt  # the launch log the search finds after the note read: its source read now
    assert answer.notes == [team, log]  # type: ignore[attr-defined]
    assert next(d.fallback for d in answer.decisions if d.step == "answer_sources")  # type: ignore[attr-defined]
    wiki.close()


def test_a_search_with_the_index_locked_gives_the_passages_read_without_it(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    monkeypatch.setattr(passageindex, "BUSY_S", 0.05)  # set before the held connection opens, else it waits 30 s
    wiki, _, _ = found_wiki(bundle, llm, classifier)
    expected = {h.path: h.passages for h in wiki.search(QUESTION)}
    other = _locked(bundle, monkeypatch)
    try:
        wiki.store.save_raw("A copy more, for the index to take.", title="More", resource=None)
        hits = wiki.search(QUESTION)
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert {h.path: h.passages for h in hits} == expected  # the same passages, read from the copies
    assert any(PLACE in p for h in hits for p in h.passages)
    assert "without the passages' index" in caplog.text
    wiki.close()


def test_a_copy_unreadable_while_its_note_is_compared_loses_no_passage(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Read once for its passages, then held by another program when what its note says of it is worked out: none of its passages is
    taken as said, nothing is kept, and the next answer works it out again."""
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    wiki, _, log = found_wiki(bundle, llm, classifier)
    target = str(wiki.store.note_at(log).frontmatter["sources"][0]["resource"]).lstrip("/")  # type: ignore[union-attr]
    read, seen = wiki.store.read, {"n": 0}

    def flaky(rel: str, *args: object, **kwargs: object) -> object:
        if str(rel).lstrip("/") == target:
            seen["n"] += 1
            if seen["n"] == 2:  # the read of `_joined`, after the one that split it
                raise PermissionError(13, "held by another program")
        return read(rel, *args, **kwargs)

    monkeypatch.setattr(wiki.store, "read", flaky)
    prompt, _ = ask(wiki, llm)
    assert seen["n"] >= 2
    assert "could not be read to see what its note says" in caplog.text
    with contextlib.closing(sqlite3.connect(str(bundle / PASSAGES_FILE))) as db, db:  # `with db` commits, `closing` closes
        said = db.execute("SELECT count(*) FROM said s JOIN copies c ON c.id = s.copy WHERE length(s.js) / 4 = c.count").fetchone()[0]
    assert said == 0  # no copy kept as wholly said
    monkeypatch.setattr(wiki.store, "read", read)
    prompt, _ = ask(wiki, llm)
    assert PLACE in prompt
    wiki.close()


@pytest.mark.parametrize("options", [{}, {"answer_sources": False, "search_passages": False}])
def test_a_purge_never_makes_the_passages_file(bundle: Path, llm: FakeLLM, classifier: FakeClassifier, options: dict[str, bool]) -> None:
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    wiki, _, _ = found_wiki(bundle, llm, classifier, **options)
    origin = Origin("test", "acct", "a.md")
    raw = wiki.store.save_raw("The purple falcon lands at midnight.", title="Falcon", resource=None, origin=origin)
    source = {"resource": raw, "title": "Falcon"}
    wiki.store.write_note(wiki.store.load(), title="Falcon", summary="About the falcon.", body="F.", tags=[], source=source)
    assert wiki.purge(origin.key) is not None
    assert not (bundle / PASSAGES_FILE).exists()
    assert wiki._sources.forget(wiki.store)
    assert not (bundle / PASSAGES_FILE).exists()
    wiki.close()


# -- the index being made never holds an answer or a search up for long ------------------------------------------------


def test_while_the_index_is_being_made_the_answer_reads_the_sources_of_the_notes_found(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No time to make the index (MAKING_S past): the answer goes on as when its file fails, the copies of the notes found read now, and
    the index is left as far as it got; with the time back, the next answer makes it whole and reads it."""
    from llmw2.agents import researcher
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    wiki, team, log = found_wiki(bundle, llm, classifier)
    monkeypatch.setattr(researcher, "MAKING_S", -1.0)  # past, whatever the clock's step

    prompt, answer = ask(wiki, llm)

    assert PLACE in prompt
    assert answer.notes == [team, log]  # type: ignore[attr-defined]
    assert any(d.fallback and "being made" in str(d.choice) for d in answer.decisions)  # type: ignore[attr-defined]
    assert len(wiki._sources.passages) == 0  # nothing split in no time
    monkeypatch.setattr(researcher, "MAKING_S", passageindex.MAKING_S)

    prompt, answer = ask(wiki, llm)

    assert PLACE in prompt
    assert not any(d.fallback for d in answer.decisions)  # type: ignore[attr-defined]
    assert len(wiki._sources.passages) > 0
    wiki.close()


def test_while_the_index_is_being_made_a_search_reads_the_copies_of_its_hits(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llmw2 import wiki as wiki_module
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    expected_wiki, _, _ = found_wiki(bundle / "made", llm, classifier)
    expected = {h.path: h.passages for h in expected_wiki.search(QUESTION)}
    expected_wiki.close()
    wiki, _, _ = found_wiki(bundle / "making", llm, classifier)
    monkeypatch.setattr(wiki_module, "MAKING_S", -1.0)

    hits = wiki.search(QUESTION)

    assert {h.path: h.passages for h in hits} == expected
    assert len(wiki._sources.passages) == 0
    wiki.close()


def test_the_index_made_in_steps_keeps_what_each_step_made(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    import time

    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    wiki, _, _ = found_wiki(bundle, llm, classifier)
    index = PassageIndex(bundle)
    with pytest.raises(passageindex.Making):
        index.sync(wiki.store, until=time.monotonic() - 1)  # no time: nothing taken
    assert len(index) == 0
    index.sync(wiki.store)  # the next look takes them all
    assert len(index) > 0
    copies = [reading.Copy(raw, "", n) for n in wiki.store.load().all_notes() for raw in raw_sources(n.frontmatter)]
    with pytest.raises(passageindex.Making):
        index.ready(copies, time.monotonic() - 1)
    index.ready(copies, time.monotonic() + 60)
    index.ready(copies, time.monotonic() - 1)  # all worked out: nothing to time
    index.sync(wiki.store, again=True, until=time.monotonic() - 1)  # nothing to take: nothing to time
    index.close()
    wiki.close()


@pytest.mark.parametrize("whole", [True, False])
def test_the_time_to_make_the_index_counts_only_the_work_to_do(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, monkeypatch: pytest.MonkeyPatch, whole: bool
) -> None:
    """The time to make the index counts the work to do only: not the tree's load (slowed here, as a large tree loaded cold), not
    what is already worked out. With the index whole an answer reads it even with no time at all; with what the notes say of their
    copies still to work out, the time starts once the tree is loaded."""
    import time

    from llmw2.agents import researcher
    from tests.wiki.test_answer_sources import make_wiki as found_wiki

    made, _, _ = found_wiki(bundle, llm, classifier)
    if whole:
        made.build_index()
    else:
        index = PassageIndex(bundle)
        index.sync(made.store)  # the copies taken, what their notes say of them not worked out
        index.close()
    made.close()
    monkeypatch.setattr(researcher, "MAKING_S", -1.0 if whole else 0.5)
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=1, rerank=False)), llm=llm, classifier=classifier)
    load = wiki.store.load

    def slowly(*args: object, **kwargs: object) -> object:
        time.sleep(1.0)
        return load(*args, **kwargs)

    monkeypatch.setattr(wiki.store, "load", slowly)

    prompt, answer = ask(wiki, llm)

    assert PLACE in prompt
    assert not any(d.fallback for d in answer.decisions)  # type: ignore[attr-defined]
    wiki.close()
