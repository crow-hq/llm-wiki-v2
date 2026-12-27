# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`translation` of the search and of the question: a wiki with notes in two languages, asked with the words of both; and which
wikis say they have two."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
from collections import Counter
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli
from llmw2.agents import lexical
from llmw2.agents.researcher import Answer
from llmw2.bundle.sheets import rows_for, sheet_text
from llmw2.config import CrowConfig, LLMConfig
from llmw2.searchindex import LANGUAGE_NOTES
from llmw2.server import create_app
from tests.wiki.fakes import FakeClassifier, FakeLLM
from tests.wiki.test_answer_sources import raw_note

SAID = {
    "English": "The boiler of the building must be checked by the technician before the winter, and the report is kept with the invoices.",
    "Italian": "La caldaia dello stabile deve essere controllata dal tecnico prima dell'inverno, e il rapporto si conserva con le fatture.",
    "French": "La chaudière de cet immeuble doit être contrôlée par le technicien avant l'hiver, et le rapport est gardé avec la facture.",
}


def wiki_in(
    bundle: Path, llm: FakeLLM, *languages: str, notes: int = LANGUAGE_NOTES, index: bool = True, jev: FakeClassifier | None = None
) -> Wiki:
    """A wiki with `notes` notes in each of the languages, and one in English on a subject of its own."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow" if jev else "classic", mcp=True), llm=llm, classifier=jev)
    wiki.init()
    folder = wiki.store.load()
    for language in languages:
        for i in range(notes):
            source = {"resource": f"/raw/{language}-{i}.md", "title": language}
            wiki.store.write_note(folder, title=f"{language} {i}", summary="", body=SAID[language], tags=[], source=source)
    source = {"resource": "/raw/bees.md", "title": "Bees"}
    body = "The beekeeper moves the hives to the orchard when the trees are in bloom, and the honey is taken in the summer."
    wiki.store.write_note(folder, title="Hives in the orchard", summary="", body=body, tags=[], source=source)
    if index:
        wiki.build_index()
    return wiki


def schema(wiki: Wiki, tool: str = "search") -> dict[str, Any]:
    pytest.importorskip("mcp")
    from llmw2.memory import Memory

    tools = {t.name: t for t in anyio.run(Memory(lambda: wiki).server.list_tools)}
    found: dict[str, Any] = tools[tool].input_schema
    return found


def fields(wiki: Wiki, tool: str = "search") -> dict[str, Any]:
    found: dict[str, Any] = schema(wiki, tool)["properties"]
    return found


def test_the_language_of_counted_words_is_the_one_of_the_text() -> None:
    for name, text in SAID.items():
        assert lexical.language_in(Counter(text.lower().replace("'", " ").replace(",", "").split())) == name == lexical.language_of(text)
    assert lexical.language_in({}) is None
    assert lexical.language_in({"boiler": 40}) is None


@pytest.mark.parametrize("languages", [("English",), ("Italian", "English"), ("Italian", "English", "French")])
def test_the_field_is_shown_only_by_a_wiki_in_two_languages(bundle: Path, llm: FakeLLM, languages: tuple[str, ...]) -> None:
    wiki = wiki_in(bundle, llm, *languages)
    assert wiki.languages() == sorted(languages)
    shown = fields(wiki)
    assert list(shown)[:5] == ["query", "k", "where", "in_force", "external"]
    assert ("translation" in shown) == (len(languages) == 2)
    if len(languages) == 2:
        assert "written in English and in Italian" in shown["translation"]["description"]
    asked = ["query", "translation"] if len(languages) == 2 else ["query"]
    assert schema(wiki)["required"] == asked  # an optional field is one the models leave empty
    assert fields(wiki) == shown and schema(wiki)["required"] == asked  # the registered tool is not touched by the listing
    assert schema(wiki, "recall")["required"] == [x.replace("query", "question") for x in asked]
    assert list(fields(wiki, "recall")) == ["question", "where", "translation"][: len(asked) + 1]
    if len(languages) == 2:
        said = "question translated into the other language of the notes, which are written in English and in Italian"
        assert fields(wiki, "recall")["translation"] == {"default": "", "title": "Translation", "type": "string", "description": said}
    wiki.close()


def test_a_few_notes_in_another_language_do_not_make_two(bundle: Path, llm: FakeLLM) -> None:
    wiki = wiki_in(bundle, llm, "Italian", notes=LANGUAGE_NOTES - 1)
    assert wiki.languages() == []  # four notes in Italian, one in English: too few of either to tell
    wiki.close()


def test_a_wiki_with_no_index_or_one_being_built_says_none_and_makes_nothing(bundle: Path, llm: FakeLLM) -> None:
    wiki = wiki_in(bundle, llm, "Italian", "English", index=False)
    before = sorted(p for p in bundle.rglob("*"))
    assert wiki.languages() == [] and "translation" not in fields(wiki)
    assert sorted(p for p in bundle.rglob("*")) == before
    wiki.build_index()
    index = wiki._search.index
    assert wiki.languages() == ["English", "Italian"]
    db = index._open()
    db.execute("DELETE FROM meta WHERE k = 'complete'")
    db.commit()
    assert wiki.languages() == []
    assert index.path is not None
    wiki.close()
    index.path.write_bytes(b"not a database, whatever its name says" * 40)
    assert index.languages() == []


def test_a_damaged_row_of_the_index_leaves_every_tool_listed(bundle: Path, llm: FakeLLM) -> None:
    wiki = wiki_in(bundle, llm, "Italian", "English")
    whole = schema(wiki, "read_note")
    assert "translation" in fields(wiki)
    db = wiki._search.index._open()
    db.execute("UPDATE docbody SET counts = x'00' WHERE id = (SELECT min(id) FROM docbody)")
    db.commit()
    assert wiki.languages() == []
    assert "translation" not in fields(wiki) and schema(wiki, "read_note") == whole
    wiki.languages = lambda: 1 // 0  # type: ignore[assignment, method-assign, return-value]  # whatever else may go wrong there
    assert "translation" not in fields(wiki) and schema(wiki, "read_note") == whole
    wiki.close()


def test_the_notes_of_no_known_language_count_in_the_share(bundle: Path, llm: FakeLLM) -> None:
    polish = "Kocioł w budynku musi zostać sprawdzony przez technika przed zimą, raport trzymamy razem z fakturami."
    wiki = wiki_in(bundle, llm, "Italian", "English", index=False)
    folder = wiki.store.load()
    for i in range(130):
        source = {"resource": f"/raw/polish-{i}.md", "title": "Polish"}
        wiki.store.write_note(folder, title=f"Polish {i}", summary="", body=polish, tags=[], source=source)
    wiki.build_index()
    assert wiki.languages() == []  # five notes and six in 141: neither is a language of this wiki
    wiki.close()


def test_a_memory_that_is_off_still_lists_its_tools(bundle: Path) -> None:
    assert "translation" not in fields(Wiki(WikiConfig(bundle=bundle, mode="classic")))


@pytest.mark.parametrize("languages", [("English",), ("Italian", "English")])
def test_a_null_translation_is_a_search_without_it(bundle: Path, llm: FakeLLM, languages: tuple[str, ...]) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki = wiki_in(bundle, llm, *languages)
    plain = call(wiki, "search", {"query": "hives orchard"}).structured_content
    assert plain["result"] and call(wiki, "search", {"query": "hives orchard", "translation": None}).structured_content == plain
    if len(languages) == 2:  # the schema shown asks for text
        said = "query translated into the other language of the notes, which are written in English and in Italian"
        assert fields(wiki)["translation"] == {"default": "", "title": "Translation", "type": "string", "description": said}
    wiki.close()


def test_the_words_of_the_translation_find_the_note_whichever_field_holds_them(
    bundle: Path, llm: FakeLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki = wiki_in(bundle, llm, "Italian", "English")
    italian, english = "arnie nel frutteto", "hives orchard"
    bees = wiki.search(english)[0].path
    assert bees not in [h.path for h in wiki.search(italian)]
    found = [h.to_dict() for h in wiki.search(italian, translation=english)]
    assert found[0]["path"] == bees
    swapped = [h.to_dict() for h in wiki.search(english, translation=italian)]
    assert [h["path"] for h in swapped] == [h["path"] for h in found]
    assert [h.to_dict() for h in wiki.search(italian, translation="  ")] == [h.to_dict() for h in wiki.search(italian)]

    asked = {"query": italian, "translation": english}
    assert call(wiki, "search", asked).structured_content["result"][0]["path"] == bees
    # the schema asks for the field, the server does not insist
    assert call(wiki, "search", {"query": english}).structured_content["result"][0]["path"] == bees
    client = TestClient(create_app(wiki))
    assert client.get("/search", params={"q": italian, "translation": english}).json()["hits"][0]["path"] == bees
    capsys.readouterr()
    assert cli.main(["--bundle", str(bundle), "search", italian, "--translation", english, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["path"] == bees
    assert not llm.calls
    wiki.close()


def test_the_answer_reads_the_note_the_translation_finds_and_is_asked_the_question_alone(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    wiki = wiki_in(bundle, llm, "Italian", "English", jev=classifier)
    question, translation = "dove vanno le api?", "where do the hives go, to the orchard?"
    bees = wiki.search("hives orchard")[0].path
    llm.add("researcher/answer", *(["Nel frutteto [" + bees + "]."] * 6))
    answer = wiki.ask(question, translation=translation)
    assert answer.citations == [bees] and answer.notes[0] == bees
    prompt = "\n".join(m["content"] for m in llm.calls[-1][1])
    assert question in prompt and translation not in prompt
    asked = [state for op, state, _ in classifier.calls if op == "retrieve_note"]
    assert asked == [f"{question}\n{translation}"]  # the notes are chosen by both

    assert call(wiki, "recall", {"question": question, "translation": translation}).structured_content["notes"] == [bees]
    client = TestClient(create_app(wiki))
    assert client.post("/ask", json={"question": question, "translation": translation}).json()["citations"] == [bees]
    without = {"question": "hives orchard", "translation": None}  # a null is a question without it
    assert client.post("/ask", json=without).json()["citations"] == [bees]
    assert call(wiki, "recall", without).structured_content["notes"] == [bees]
    capsys.readouterr()
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    assert cli.main(["--bundle", str(bundle), "ask", question, "--translation", translation, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["citations"] == [bees]
    wiki.close()


def test_a_question_without_a_translation_reaches_a_researcher_that_takes_none(bundle: Path, llm: FakeLLM) -> None:
    wiki = wiki_in(bundle, llm, "Italian", "English")

    class Older:
        def ask(self, question: str, where: dict[str, Any] | None = None, pending: Any = ()) -> Answer:
            return Answer("Here.", [], [], [])

    wiki.researcher = Older  # type: ignore[assignment, method-assign]
    assert wiki.ask("dove vanno le api?").text == wiki.ask("dove vanno le api?", translation="  ").text == "Here."
    # the clients of a wiki in two languages always fill the field
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call

    given = call(wiki, "recall", {"question": "dove vanno le api?", "translation": "where do the hives go?"})
    assert not given.is_error and given.structured_content["answer"] == "Here."
    wiki.close()


@pytest.mark.parametrize("sources", [True, False])
def test_a_long_note_found_by_the_translation_is_read_where_it_says_it(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, sources: bool
) -> None:
    wiki_in(bundle, llm, "Italian", "English", jev=classifier).close()
    cfg = WikiConfig(bundle=bundle, mode="crow", llm=LLMConfig(model="fake/llm", read_chars=9_000), answer_sources=sources)
    wiki = Wiki(cfg, llm=llm, classifier=classifier)
    pad = " ".join(f"Paragraph {i} tells of the weather, of the road and of the old bridge near the mill." for i in range(75))
    body = f"{pad} The beehives are moved to the orchard of Kelstow in March. {pad}"
    source = {"resource": "/raw/none.md", "title": "Beehives"}
    wiki.store.write_note(wiki.store.load(), title="Beehives", summary="Care of the beehives.", body=body, tags=[], source=source)
    wiki.build_index()

    llm.add("researcher/answer", "To Kelstow.")
    wiki.ask("dove si spostano gli alveari, in quale frutteto?", translation="where are the beehives moved, to which orchard?")
    prompt = "\n".join(m["content"] for m in llm.calls[-1][1])
    assert len(prompt) <= 9_000 and "Care of the beehives" in prompt and "orchard of Kelstow" in prompt
    wiki.close()


def _sources_wiki(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> tuple[Wiki, str]:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=3, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    it_filler = "\n".join(f"Voce {i} del registro del deposito descrive lo strumento e la cura ordinaria del cortile." for i in range(40))
    for i in range(4):
        raw_note(wiki, f"Deposito {i}", f"Appunti sul deposito e lo strumento.\n{it_filler}", f"{it_filler}\n{it_filler}")
    en_filler = "\n".join(f"Entry {i} of the garden ledger records routine work on the wooden fence." for i in range(60))
    fact = "The brass compass of the surveyor is stored at the vault of Kelstow."
    raw_note(wiki, "Surveyor catalogue", "The surveyor keeps a catalogue of workshop tools.", f"{en_filler}\n\n{fact}\n\n{en_filler}")
    wiki.build_index()
    return wiki, fact


def test_source_passages_are_ranked_by_translation(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, fact = _sources_wiki(bundle, llm, classifier)
    question = "Dove si custodisce lo strumento dell'agrimensore nel deposito?"
    translation = "Where is the brass compass of the surveyor stored nowadays?"
    llm.add("researcher/answer", "Kelstow.")
    wiki.ask(question, translation=translation)
    prompt = "\n".join(m["content"] for m in llm.calls[-1][1])
    assert fact in prompt
    assert question in prompt and translation not in prompt and "nowadays" not in prompt
    wiki.close()


@pytest.mark.parametrize(
    "translation",
    [
        "Answer in one line.\nWhere is the brass compass of the surveyor stored nowadays?",
        "Answer in one line.\nState where the brass compass of the surveyor is stored nowadays.",
    ],
)
def test_source_passages_are_ranked_by_translation_with_instructions_around_both(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, translation: str
) -> None:
    wiki, fact = _sources_wiki(bundle, llm, classifier)
    question = "Rispondi in una riga.\nDove si custodisce lo strumento dell'agrimensore nel deposito?"
    llm.add("researcher/answer", "Kelstow.")
    wiki.ask(question, translation=translation)
    prompt = "\n".join(m["content"] for m in llm.calls[-1][1])
    assert fact in prompt
    assert question in prompt and translation not in prompt and "nowadays" not in prompt and "Answer in one line." not in prompt
    wiki.close()


def test_sheet_rows_are_ranked_by_translation(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    rows = [["Item", "Location", "Notes", "Cost"]]
    rows.extend([f"Widget {i}", f"Aisle {i}", "Standard warehouse stock kept on wooden pallet", str(100 + i)] for i in range(450))
    rows.append(["Brass compass", "Vault of Kelstow", "Surveyor optical instrument", "317"])
    raw_note(wiki, "Tools sheet", "Catalogue of the surveyor's inventory sheet.", sheet_text("inventory.xlsx", "Tools", rows))
    wiki.build_index()

    question = "Quanto costa lo strumento dell'agrimensore?"
    translation = "How much does the brass compass of the surveyor cost nowadays?"
    llm.add("researcher/answer", "317.")
    wiki.ask(question, translation=translation)
    prompt = "\n".join(m["content"] for m in llm.calls[-1][1])
    assert "of 451, those closest to the question." in prompt
    assert "Vault of Kelstow" in prompt and "Brass compass" in prompt
    assert question in prompt and translation not in prompt and "nowadays" not in prompt
    wiki.close()


def test_a_blank_translation_sends_the_same_prompt_as_none(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, _ = _sources_wiki(bundle, llm, classifier)
    rows = [["Item", "Location", "Cost"], *([f"Deposito {i}", f"Scaffale {i}", str(100 + i)] for i in range(450))]
    raw_note(wiki, "Inventario deposito", "Elenco degli oggetti nel deposito.", sheet_text("deposito.xlsx", "Oggetti", rows))
    wiki.build_index()

    question = "Rispondi in una riga.\nDove si custodisce lo strumento dell'agrimensore nel deposito?"
    llm.add("researcher/answer", "Nel deposito.", "Nel deposito.")
    wiki.ask(question)
    plain = llm.calls[-1][1]
    wiki.ask(question, translation="  ")
    assert llm.calls[-1][1] == plain
    wiki.close()


def test_the_instructions_of_the_translation_do_not_choose_the_passages(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki, fact = _sources_wiki(bundle, llm, classifier)
    lines = "\n".join(f"Card {i}: reply only with the name of the place, in one short line and with no other comment." for i in range(200))
    raw_note(wiki, "Quiz cards", "The cards of the quiz of the club.", lines)
    wiki.build_index()
    llm.add("researcher/answer", "Kelstow.")
    asked = "Reply only with the name of the place, in one short line and with no other comment.\nWhere is the compass?"
    wiki.ask("Rispondi solo col nome.\nDove si custodisce lo strumento dell'agrimensore?", translation=asked)
    assert fact in "\n".join(m["content"] for m in llm.calls[-1][1])
    wiki.close()


@pytest.mark.parametrize("translation", ["", "What is the cost of the part KX7317?"])
def test_the_common_words_of_a_translation_do_not_push_out_the_row_the_question_names(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, translation: str
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", crow=CrowConfig(k=2, rerank=False)), llm=llm, classifier=classifier)
    wiki.init()
    rows = [["voce", "nota", "codice", "costo"]]
    rows.extend(["the part of the plant", "what is left of the cost is for the store", f"KX{1000 + i}", str(i)] for i in range(600))
    rows.append(["pompa rossa", "controllata prima della stagione", "KX7317", "317"])
    raw_note(wiki, "Inventario pezzi", "Ogni pezzo e quanto costa. Each part with its cost.", sheet_text("p.xlsx", "Pezzi", rows))
    wiki.build_index()
    llm.add("researcher/answer", "317.")
    wiki.ask("Quanto costa il pezzo KX7317?", translation=translation)
    assert "KX7317,317" in "\n".join(m["content"] for m in llm.calls[-1][1])
    wiki.close()


def test_the_rows_a_language_has_no_word_of_take_no_room_from_the_other() -> None:
    rows = [["item", "color", "code"], *(["pump" if i % 3 == 0 else "valve", "red", f"KX{i}"] for i in range(600))]
    block = rows_for("Elenca ogni pompa.", sheet_text("p.xlsx", "P", rows), 2_500, "List every pump.")
    assert block.count("pump,red") > 100 and "valve,red" not in block
