# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The examples for people who build on the library: a custom model stack in CROW mode (custom_providers.py) and the failure
paths with a spending cap (errors_and_budget.py). Both run with stand-in models: no key, no network."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import importlib.util
import runpy
import sys
from pathlib import Path
from types import ModuleType

import pytest

from llmw2 import (
    ConfigError,
    DiskFull,
    FailedBacklog,
    FilerError,
    IngestResult,
    InputError,
    ModelError,
    NoteChanged,
    QueueFull,
    ReplyInvalid,
    SpendingCap,
    StepError,
    UsageTracker,
)
from llmw2.errors import BundleFormatError

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"example_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a @dataclass with postponed annotations looks its module up by name while it is built
    spec.loader.exec_module(module)
    return module


# -- custom_providers.py -------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def providers(tmp_path_factory: pytest.TempPathFactory):
    module = load("custom_providers")
    return module, module.main(tmp_path_factory.mktemp("providers") / "wiki")


def test_custom_stack_files_five_documents_into_two_areas_in_crow_mode(providers) -> None:
    _, (first, _answer, _second, _cache) = providers
    wiki = first.wiki
    assert wiki.cfg.mode == "crow" and wiki.steps.name == "crow"
    tree = wiki.tree()
    assert {f.label for f in tree.walk() if not f.is_root} == {"/hardware", "/support"}
    hardware, support = tree.find("/hardware"), tree.find("/support")
    assert hardware is not None
    assert sorted(n.title for n in hardware.notes) == ["RS-2 rain sensor datasheet", "VC-4 valve controller datasheet"]
    assert support is not None
    assert sorted(n.title for n in support.notes) == ["Reset a valve controller after a power cut", "Warranty and returns"]
    assert wiki.check() == []


def test_the_firmware_document_is_merged_into_the_existing_datasheet_note(providers) -> None:
    _, (first, _answer, _second, _cache) = providers
    datasheet = (first.wiki.cfg.bundle / "hardware" / "vc-4-valve-controller-datasheet.md").read_text(encoding="utf-8")
    assert "four irrigation valves" in datasheet and "twelve watering schedules" in datasheet  # the second text joined the first note
    assert len(first.wiki.tree().all_notes()) == 4  # five documents, four notes


def test_the_answer_cites_the_notes_the_stand_in_writer_quoted(providers) -> None:
    module, (_first, answer, _second, _cache) = providers
    assert answer.citations == ["hardware/vc-4-valve-controller-datasheet.md", "support/reset-a-valve-controller-after-a-power-cut.md"]
    assert "loses its clock" in answer.text and module.QUESTION.startswith("What should I do")
    assert "rain-sensor" not in " ".join(answer.citations)  # a note that does not help is not cited


def test_usage_is_counted_per_client_and_per_op(providers) -> None:
    _, (first, _answer, _second, _cache) = providers
    usage = first.wiki.usage
    assert usage.llm.calls == first.llm.usage.snapshot().llm.calls == 9  # five summaries, two folder names, a merge, an answer
    assert usage.by_op["llm:librarian/summarize"].calls == 5 and usage.by_op["llm:researcher/answer"].calls == 1
    assert {"classifier:route", "classifier:match+relate", "classifier:consolidate", "classifier:retrieve_note"} <= set(usage.by_op)
    assert first.classifier.usage is first.llm.usage is first.wiki.tracker  # one tracker for both clients
    assert first.embedder.calls >= 1 and first.embedder.texts >= 5  # the notes and the question went through the embedder


def test_a_second_wiki_on_the_same_cache_asks_the_classifier_nothing(providers) -> None:
    _, (first, _answer, second, cache) = providers
    assert first.wiki.usage.classifier.served == 0 and first.wiki.usage.classifier.calls == len(cache.store)
    served = second.wiki.usage.classifier
    assert served.calls == 0 and served.served == cache.hits > 0  # served answers are counted apart, with no tokens
    assert served.total_tokens == 0 and served.cost_usd == 0
    assert second.wiki.usage.llm.calls == 8  # the writer is not cached
    assert sorted(n.rel for n in second.wiki.tree().all_notes()) == sorted(n.rel for n in first.wiki.tree().all_notes())


def test_the_classifier_contract_choice_noul_and_cache(tmp_path: Path) -> None:
    module = load("custom_providers")
    tracker, cache = UsageTracker(), module.DictCache()
    classifier = module.MyClassifier(tracker, cache)
    options = {"/hardware": "Datasheets: specifications and ratings of controllers and sensors.", "None of these": "No folder covers it."}
    state = "Title: Pump datasheet\n\nDatasheet: rating and specification of the pump controller."
    answer = classifier.choice(state, "Which folder?", options, op="route")
    assert answer.choice == "/hardware" and sum(answer.probabilities.values()) == pytest.approx(1.0) and answer.confidence > 0.6
    statement = 'Does the incoming content concern the same subject as the note titled "Pump datasheet", summarized as "pump rating"?'
    probability = classifier.nouls(state, {"q": statement}, op="match")["q"]
    assert 0.0 <= probability <= 1.0
    classifier.choice(state, "Which folder?", options, op="route")  # the same request again
    report = tracker.snapshot().classifier
    assert (report.calls, report.served, cache.hits) == (2, 1, 1)


def test_the_writer_stand_in_raises_model_error_for_an_op_it_cannot_answer() -> None:
    llm = load("custom_providers").MyLLM(UsageTracker())
    with pytest.raises(ModelError, match="no reply"):
        llm.chat([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], op="librarian/plan")


def test_custom_providers_runs_as_a_script(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["custom_providers.py", str(tmp_path / "wiki")])
    runpy.run_path(str(EXAMPLES / "custom_providers.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "== 3. a second wiki on the same cache" in out and "served from the cache" in out and "cited:" in out
    assert (tmp_path / "wiki" / "first" / "support").is_dir() and (tmp_path / "wiki" / "second" / "hardware").is_dir()


def test_custom_classifier_says_how_a_document_changes_a_note(providers) -> None:
    """The choice CROW asks next to the yes/no of an update: it has its own branch, apart from the routing choices."""
    module, _ = providers
    classifier = module.MyClassifier(UsageTracker(), module.DictCache())
    options = {"amend": "it changes a part", "replace": "it takes its place", "withdraw": "it ends it"}
    for word in ("amends", "replaces", "withdraws"):
        answer = classifier.choice(f"This notice {word} the datasheet of the valve controller.", "How?", options, op="match+relate")
        assert answer.choice == word[:-1] and answer.probabilities[word[:-1]] > 0.9
    assert classifier.choice("Nothing is said about how.", "How?", options, op="match+relate").choice == "amend"
    # the word in the document decides, not the words an option's description shares with it (that is how the folders are chosen)
    wordy = {**options, "amend": "it changes a part of the datasheet of the valve controller"}
    notice = "This notice replaces the datasheet of the valve controller."
    assert classifier.choice(notice, "How?", wordy, op="match+relate").choice == "replace"


# -- errors_and_budget.py ------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def errors(tmp_path_factory: pytest.TempPathFactory):
    module = load("errors_and_budget")
    return module, module.main(tmp_path_factory.mktemp("errors") / "wikis")


def test_a_spending_cap_stops_the_loop_and_leaves_a_consistent_wiki(errors) -> None:
    _, run = errors
    cap = run.caught["cap"]
    assert isinstance(cap, SpendingCap) and not isinstance(cap, ModelError)  # a cap must never be mistaken for a failing provider
    assert len(run.wikis["main"].tree().all_notes()) >= 4  # the two filed under the cap, the rest filed under the higher one
    assert run.wikis["main"].check() == []


def test_estimate_then_a_capped_sync_stops_and_resumes_without_paying_twice(errors) -> None:
    _, run = errors
    assert run.estimates["first"] == {"documents": 3, "est_cost": None, "basis": "no history"}
    second = run.estimates["second"]
    assert second["documents"] == 6 and second["est_cost"] == pytest.approx(0.006)
    capped, resumed = run.reports["capped"], run.reports["resumed"]
    assert capped.stopped is not None and "spending cap" in capped.stopped  # a report, not an exception
    assert 0 < capped.created < 6
    assert resumed.stopped is None and resumed.skipped == capped.created  # what was filed is not fetched or paid again
    assert capped.created + resumed.created == 6
    assert len(run.wikis["sync"].tree().all_notes()) == 9 and run.wikis["sync"].check() == []
    assert isinstance(run.caught["cap_zero"], InputError)


def test_a_failing_provider_is_a_model_error_with_its_status_and_a_batch_hands_back_what_is_left(errors) -> None:
    _, run = errors
    error = run.caught["model"]
    assert isinstance(error, ModelError) and not isinstance(error, ReplyInvalid) and error.status == 503
    outage, retried = run.reports["outage"], run.reports["retried"]
    assert outage.stopped is not None and outage.results == [] and len(outage.not_done) == 3
    assert [r.action for _, r in retried.results if isinstance(r, IngestResult)] == ["created"] * 3


def test_an_invalid_reply_belongs_to_its_document_and_a_batch_files_the_others(errors) -> None:
    _, run = errors
    error = run.caught["invalid"]
    assert isinstance(error, ReplyInvalid) and isinstance(error, ModelError)
    batch = run.reports["mixed"]
    kinds = [type(r) for _, r in batch.results]
    assert kinds == [IngestResult, ReplyInvalid, IngestResult] and batch.stopped is None and batch.not_done == []
    assert run.wikis["main"].check() == []


def test_a_step_that_returns_the_wrong_thing_names_itself_and_writes_nothing(errors) -> None:
    _, run = errors
    error = run.caught["step"]
    assert isinstance(error, StepError) and error.step == "summarize"
    assert run.wikis["broken"].tree().all_notes() == [] and run.wikis["broken"].check() == []


def test_bad_input_is_an_input_error_and_a_value_error(errors) -> None:
    _, run = errors
    names = ["ask('')", "ingest('')", "Item(no content)"]
    assert all(isinstance(run.caught[n], InputError) and isinstance(run.caught[n], ValueError) for n in names)
    assert not any(isinstance(run.caught[n], NoteChanged) for n in names)


def test_a_note_edited_meanwhile_is_not_overwritten_and_the_retry_merges_into_it(errors) -> None:
    _, run = errors
    error = run.caught["changed"]
    assert isinstance(error, NoteChanged) and isinstance(error, InputError)  # catch NoteChanged before InputError
    edited = run.wikis["edited"]
    (note,) = edited.tree().all_notes()  # one note: the retry merged, it did not duplicate
    assert "Hand edit: checked on site." in note.body and "serviced on site" in note.body and "closes in two seconds" in note.body
    assert edited.check() == []


def test_configuration_errors_are_config_errors_and_a_newer_folder_is_left_untouched(errors) -> None:
    _, run = errors
    assert isinstance(run.caught["env"], ConfigError) and isinstance(run.caught["key"], ConfigError)
    assert not isinstance(run.caught["key"], ModelError)  # or every step would fall back to the writer in silence
    assert run.wikis["crow"].tree().all_notes() == [] and run.wikis["crow"].check() == []
    assert isinstance(run.caught["format"], BundleFormatError)
    assert "999" in str(run.caught["format"])


@pytest.mark.parametrize(
    ("error", "words"),
    [
        (SpendingCap("cap"), "more budget"),
        (NoteChanged("n"), "retry the same call"),  # before its parent InputError
        (InputError("i"), "reject the input"),
        (ConfigError("c"), "fix the settings"),
        (StepError("route", "bad"), "custom step"),
        (ReplyInvalid("r"), "quarantine"),  # before its parent ModelError
        (ModelError("m", status=401), "key is refused"),
        (ModelError("m", status=429), "back off"),
        (ModelError("m", status=503), "back off"),
        (ModelError("m", status=400), "refused the request"),
        (FailedBacklog("f"), "given up"),  # before its parent QueueFull
        (QueueFull("q", retry_after_s=3.0), "about 3.0 seconds"),
        (DiskFull("d"), "free space"),
        (FilerError("f"), "filer"),
    ],
)
def test_react_tests_subclasses_before_their_parents(error: Exception, words: str) -> None:
    assert words in load("errors_and_budget").react(error)


def test_errors_and_budget_runs_as_a_script(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["errors_and_budget.py", str(tmp_path / "wikis")])
    runpy.run_path(str(EXAMPLES / "errors_and_budget.py"), run_name="__main__")
    out = capsys.readouterr().out
    assert "the model was asked 3 times before giving up" in out and "stopped: update-" in out and "(not triggered) QueueFull" in out
    assert "wiki.check() = []" in out and "wiki.check() = [Problem" not in out
    assert (tmp_path / "wikis" / "newer" / ".llmw2" / "format").read_text(encoding="utf-8") == "999\n"
