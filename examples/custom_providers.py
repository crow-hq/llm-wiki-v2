"""Plug your own model stack into CROW mode: a writer, a typed classifier, an embedder and an answer cache.

CROW splits the work in two: a typed classifier takes every decision (where a note goes, whether it matches an existing
note, which notes are related, which notes help answer a question) and an LLM only writes text. An integrator brings
those pieces; this example shows the whole contract with in-file stand-ins:

  - `MyLLM(LLM)`         overrides `chat`: replies with the JSON (or the text) each op asks for;
  - `MyClassifier`       overrides `ask`: answers the typed "choice" and "noul" questions, and honours an answer cache;
  - `HashEmbedder`       the embedder is a plain callable, texts -> one vector each;
  - `DictCache`          an `AnswerCache` backend: `get(key)` and `put(key, answers)` (in production: Redis, a database).

The stand-ins are rule-based (keyword overlap), so five short documents really are filed into two areas and a question
is really answered with citations, end to end, with NO API key and no network. In production only the bodies of `chat`
and `ask` change: they call your provider instead; the rest of the contract stays as it is.

    python examples/custom_providers.py [bundle-folder]

Without a folder it uses a temporary one. A second wiki is then filled from the same cache, to show the cache hits.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llmw2 import LLM, Answer, Classifier, ModelError, UsageTracker, Wiki, WikiConfig
from llmw2.config import ClassifierConfig, LLMConfig
from llmw2.models.cache import Answers, cache_key

DOCS = [
    (
        "VC-4 valve controller datasheet",
        "The VC-4 valve controller drives up to four irrigation valves from one 24 V supply. It stores eight watering "
        "schedules and reports valve faults on its serial port. Datasheet rating: IP65, outdoor use.",
    ),
    (
        "RS-2 rain sensor datasheet",
        "The RS-2 rain sensor pauses irrigation when rainfall passes 3 mm. It plugs into the sensor input of a valve "
        "controller. Datasheet rating: IP67, outdoor use.",
    ),
    (
        "Reset a valve controller after a power cut",
        "Support procedure. After a power cut the VC-4 valve controller keeps its schedules but loses its clock. Hold the "
        "reset button for five seconds, set the time, then test each valve by hand. Contact support if a valve fault stays.",
    ),
    (
        "Warranty and returns",
        "Support procedure. The warranty covers valve controllers and rain sensors for 24 months. To return a unit, "
        "contact support for a return number and ship the unit in its box.",
    ),
    (
        "VC-4 valve controller firmware 2.1",
        "Firmware 2.1 for the VC-4 valve controller amends its datasheet: the controller now stores twelve watering "
        "schedules instead of eight. Datasheet rating unchanged.",
    ),
]
QUESTION = "What should I do with a VC-4 valve controller after a power cut?"

STOP = {"the", "and", "for", "with", "from", "that", "this", "its", "are", "was", "has", "not", "into", "than", "when", "then"}
PLACEMENT = {"Here", "New subfolder", "None of these"}  # the options that are not folders (see classifier/route*.md)


def stems(text: str) -> set[str]:
    """The distinct words of a text, cut to five characters, so "reset", "resets" and "resetting" are one word."""
    return {w[:5] for w in re.findall(r"[a-z0-9][a-z0-9-]+", text.lower()) if w not in STOP}


def between(text: str, start: str, end: str) -> str:
    head = text.index(start) + len(start)
    return text[head : text.index(end, head)]


# -- the writing model ------------------------------------------------------------------------------------------------

# What a model would invent when it names a folder: a name and a description. The words are stand-in only: they pick the area.
AREAS = {
    "hardware": ("Datasheets: specifications and ratings of controllers and sensors.", "datasheet rating specification firmware"),
    "support": ("Support procedures: resetting, returns and warranty.", "support procedure reset warranty return"),
}


class MyLLM(LLM):
    """The writer. Subclass `LLM` and override `chat`: `LLM.json` and `LLM.complete`, which the librarian and the researcher
    call, stay as they are. They build the messages, validate the JSON against a schema and ask again (twice) when a reply is
    not valid, all through `chat`."""

    def __init__(self, usage: UsageTracker) -> None:
        # One UsageTracker for both clients: a Wiki refuses an llm and a classifier that record into different ones.
        super().__init__(LLMConfig(model="stand-in-writer", api_key="unused"), usage)

    def chat(
        self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None
    ) -> str:
        """The reply, as text. `messages` is [system, user]; `op` names the prompt that asked ("librarian/summarize").

        What an implementer must honour:
          - `self.usage.check()` BEFORE the request: it raises `SpendingCap` once a cap is spent, so no call goes out;
          - `self.usage.record("llm", model, tokens_in, tokens_out, op=op, cost=...)` AFTER it, as the real client does:
            the report, the cap and the per-op counts all come from it (`cost` in USD, None when the provider reports none);
          - for an op that asks for JSON, one JSON object (fences and chatter around it are tolerated);
          - `ModelError(message, status=...)` for an endpoint that fails, never a bare exception.
        """
        self.usage.check()
        user = messages[-1]["content"]
        reply: Any
        if op == "librarian/summarize":  # a note from a source: {"title", "summary", "tags", "body"}
            text = between(user, "<source>\n", "\n</source>")
            area = self._area(text)
            summary = next(s for s in text.split(". ") if len(s.split()) > 3).rstrip(".") + "."  # the first real sentence
            reply = {"title": between(user, "Source title: ", "\n"), "summary": summary, "tags": [area], "body": "# Overview\n\n" + text}
        elif op == "librarian/name_folder":  # a new folder: {"name", "description"}
            area = self._area(between(user, "<note>\n", "\n</note>"))
            reply = {"name": area, "description": AREAS[area][0]}
        elif op == "librarian/merge":  # a note updated with an incoming one: the whole note again
            incoming = between(user, "<note>\n", "\n</note>").split("\n\n", 2)[-1].removeprefix("# Overview\n\n")
            body = between(user, "<existing>\n", "\n</existing>") + "\n\n# Update\n\n" + incoming
            title, summary = between(user, "Existing note\nTitle: ", "\nTags: ").split("\nSummary: ")
            reply = {"title": title, "summary": summary, "tags": [], "body": body}
        elif op == "researcher/answer":  # plain text that cites each note it uses as [folder/note.md]
            reply = self._answer(user)
        else:
            raise ModelError(f"MyLLM has no reply for {op!r}")
        out = reply if isinstance(reply, str) else json.dumps(reply)
        self.usage.record("llm", self.model, len(user) // 4, len(out) // 4, op=op)
        return out

    @staticmethod
    def _area(text: str) -> str:
        return max(AREAS, key=lambda a: len(stems(text) & stems(AREAS[a][1])))

    @staticmethod
    def _answer(user: str) -> str:
        """Quote, from each note it was given, the sentence closest to the question, and cite the note by its path."""
        question = user.rpartition("Question: ")[2].split("\n")[0]
        lines = []
        for path, block in NOTE_BLOCK.findall(between(user, "<notes>\n", "\n</notes>")):
            body = re.sub(r"(?m)^#+ .*$", "", "# " + block.partition("\n# ")[2])  # the sections, without the header lines before them
            best = max(re.split(r"(?<=\.)\s+", body.strip()), key=lambda s: len(stems(s) & stems(question)))
            if len(stems(best) & stems(question)) >= 3:  # a note that helps; the others are not cited
                lines.append(f"{best.replace(chr(10), ' ')} [{path}]")
        return "\n".join(lines) or "The notes do not answer this."


NOTE_BLOCK = re.compile(r"^### ([\w./-]+\.md)\n(.*?)(?=^### |\Z)", re.S | re.M)  # how the prompt lists the notes it reads


# -- the answer cache -----------------------------------------------------------------------------------------------

class DictCache:
    """An `AnswerCache`: any object with `get` and `put`. The key is a sha256 of the whole request (address, model, state,
    questions), so nothing but hashes and answers is stored. Share one instance (or one Redis) between wikis and machines to
    reuse answers: a rebuild, a resumed sync and a repeated audit then ask the classifier nothing it was already asked."""

    def __init__(self) -> None:
        self.store: dict[str, Answers] = {}
        self.hits = self.misses = 0

    def get(self, key: str) -> Answers | None:
        found = self.store.get(key)
        self.hits += found is not None
        self.misses += found is None
        return found

    def put(self, key: str, answers: Answers) -> None:
        self.store[key] = answers


# -- the typed classifier ---------------------------------------------------------------------------------------------

class MyClassifier(Classifier):
    """The decider. Subclass `Classifier` and override `ask`: `choice`, `nouls` and the batching of questions stay as they are
    and call it, and CROW's steps read `ChoiceAnswer`s and probabilities from them."""

    def __init__(self, usage: UsageTracker, cache: DictCache | None = None) -> None:
        super().__init__(ClassifierConfig(model="stand-in-jev", api_key="unused"), usage, cache=cache)

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> Answers:
        """One request: every question in `questions` is answered against the same `state`; one answer per key.

        An answer is {"type": "choice", "choice": option, "probabilities": {option: p, ...}} for a choice question (its
        `criteria` are the options, name -> description) or {"type": "noul", "noul": p} for a yes/no statement, p in [0, 1].
        CROW's thresholds (`cfg.crow`) are applied to these numbers: a sharp choice routes, a weak one makes the writer decide.

        What an implementer must honour:
          - the cache first, as the real client does: a hit is counted with `usage.serve` (no call, no tokens, no cost) and
            needs no `usage.check()`, since nothing is spent;
          - `self.usage.check()` before a request, `self.usage.record("classifier", ...)` after it;
          - exactly the keys of `questions`, or the step takes the answers for a failure (`ModelError`) and falls back to the LLM.
        """
        key = cache_key(self.base_url, self.model, state, questions)
        if self.cache is not None and (hit := self.cache.get(key)) is not None and set(hit) == set(questions):
            self.usage.serve("classifier", self.model, op)
            return hit
        self.usage.check()
        answers = {k: self._one(op, k, state, q) for k, q in questions.items()}
        self.usage.record("classifier", self.model, len(state) // 4, 0, op=op)
        if self.cache is not None:
            self.cache.put(key, answers)
        return answers

    def _one(self, op: str, key: str, state: str, question: dict[str, Any]) -> dict[str, Any]:
        # do the notes read disagree? Keyword rules cannot tell: never. A real classifier answers it (`ask/together`: with `answer_refute`,
        # the same beside which notes help and which text rules a statement out)
        if op in ("ask/conflict", "ask/together"):
            if question["type"] == "choice":  # ... how they stand to each other, asked with `answer_refute`: no answer over another
                return choice(dict.fromkeys(question["criteria"], 0.0))
            return {"type": "noul", "noul": 0.0}
        if question["type"] == "choice":
            if set(question["criteria"]) == ARC_KINDS:  # how the document changes a note it names (asked with the yes/no below)
                cue = ARC_CUE.search(state.lower())
                kind = next((k for k in sorted(ARC_KINDS) if cue and cue.group(1).startswith(k)), "amend")
                return choice({o: 3.0 if o == kind else 0.0 for o in question["criteria"]})
            if op == "consolidate":  # modify the existing note, or write a new one
                incoming, _, existing = state.partition("\n\n--- Existing note ---\n")
                shared = len(stems(incoming) & stems(existing)) / max(1, min(len(stems(incoming)), len(stems(existing))))
                return choice({"Modify": shared, "New note": 0.5 - shared / 2 if shared < 0.5 else 0.0})
            # routing: a folder whose description shares words with the note; a placement option wins when none does
            scores = {o: len(stems(state) & stems(f"{o} {d}")) for o, d in question["criteria"].items()}
            return choice({o: (1.5 if o in PLACEMENT else s) for o, s in scores.items()})
        if key[0] == "u":  # does the document amend, replace or withdraw a note it names? How it does is the choice above
            return {"type": "noul", "noul": 0.9 if ARC_CUE.search(state.lower()) else 0.02}
        quoted = re.findall(r'"([^"]*)"', question["instructions"])  # the notes' title, summary and, for retrieval, passage
        shared = len(stems(state) & stems(" ".join(quoted)))
        return {"type": "noul", "noul": shared / (shared + (1.5 if op in ("match", "match+relate") and key[0] != "r" else 2.5))}


ARC_KINDS = {"amend", "replace", "withdraw"}  # the options of the choice CROW asks about an update
ARC_CUE = re.compile(r"\b(amends?|replaces?|withdraws?)\b")


def choice(scores: dict[str, float]) -> dict[str, Any]:
    """A choice answer from raw scores: sharpened and normalised into probabilities."""
    weights = {o: (s + 0.05) ** 2 for o, s in scores.items()}
    total = sum(weights.values())
    probabilities = {o: w / total for o, w in weights.items()}
    return {"type": "choice", "choice": max(probabilities, key=lambda o: probabilities[o]), "probabilities": probabilities}


# -- the embedder ---------------------------------------------------------------------------------------------------

class HashEmbedder:
    """An embedder is any callable `(texts: list[str]) -> one vector per text`, all of one length. This one hashes words into
    64 buckets (no meaning, but deterministic and offline); in production, call your embedding endpoint here and send the
    texts in as few requests as you can. `Wiki.search` and, in CROW mode, `Wiki.ask` combine it with the word ranking."""

    dim = 64

    def __init__(self) -> None:
        self.calls = 0
        self.texts = 0

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.texts += len(texts)
        out = []
        for text in texts:
            vector = [0.0] * self.dim
            for word in stems(text):
                vector[int(hashlib.sha1(word.encode()).hexdigest()[:8], 16) % self.dim] += 1.0
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            out.append([x / norm for x in vector])
        return out


# -- the wiring -----------------------------------------------------------------------------------------------------

@dataclass
class Stack:
    """A wiki and the stand-ins it was built with, so that a test (or a curious reader) can look at what each one did."""

    wiki: Wiki
    llm: MyLLM
    classifier: MyClassifier
    embedder: HashEmbedder


def build(bundle: Path, cache: DictCache) -> Stack:
    tracker = UsageTracker()  # the ledger of the wiki: both clients record into it
    llm, classifier, embedder = MyLLM(tracker), MyClassifier(tracker, cache), HashEmbedder()
    # mode="crow" needs a classifier: given here, so none is built from the settings (and none needs a key).
    # short_source=0: these five texts are short, and the example is about what the writer is asked
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", short_source=0), llm=llm, classifier=classifier, embedder=embedder)
    wiki.init()
    return Stack(wiki, llm, classifier, embedder)


def report(stack: Stack) -> None:
    usage = stack.wiki.usage
    print("  usage:", usage.summary())
    for op, u in usage.by_op.items():
        print(f"    {op:28} {u.calls} calls" + (f", {u.served} served from the cache" if u.served else ""))


def main(bundle: Path | None = None) -> tuple[Stack, Answer, Stack, DictCache]:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-providers-"))
    cache = DictCache()

    print("== 1. file five documents with the custom stack")
    first = build(bundle / "first", cache)
    with first.wiki:  # a Wiki is closed when you are done with it: its filer stops and its index files are released
        for title, text in DOCS:
            result = first.wiki.ingest(text, title=title)
            # Every decision says who took it: the classifier, or the LLM as a fallback (a sign the classifier was unsure or failed).
            print(f"  {result.action:8} {result.note:45} decided by", ", ".join(sorted({d.decider for d in result.decisions})))
        for folder in first.wiki.tree().walk():
            if not folder.is_root:
                print(f"  {folder.label}: {', '.join(n.title for n in folder.notes)}")
        assert first.wiki.check() == []

        print(f"== 2. ask: {QUESTION}")
        answer = first.wiki.ask(QUESTION)
        print(" ", answer.text.replace("\n", "\n  "))
        print("  cited:", answer.citations)
        report(first)
        print(f"  embedder: {first.embedder.calls} calls for {first.embedder.texts} texts (the notes, then the question)")

    print("== 3. a second wiki on the same cache: the classifier answers from it")
    second = build(bundle / "second", cache)
    with second.wiki:
        for title, text in DOCS:
            second.wiki.ingest(text, title=title)
        report(second)
    print(f"  cache: {len(cache.store)} entries, {cache.hits} hits, {cache.misses} misses")
    return first, answer, second, cache


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
