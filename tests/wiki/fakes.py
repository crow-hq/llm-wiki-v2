# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Scripted stand-ins for the two model clients.

They subclass the real clients and replace only the network call, so JSON
parsing, retries on invalid JSON, batching and usage accounting all run for real.
"""

from __future__ import annotations

import json
import re
import time
import zlib
from collections.abc import Callable
from typing import Any

from llmw2.agents.conflicts import CONFLICT, CONTRADICTED
from llmw2.agents.steps_crow import JOINT_OP
from llmw2.config import ClassifierConfig, LLMConfig
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageTracker

LLM_TOKENS = (100, 10)
CLASSIFIER_TOKENS = (50, 0)


class FakeLLM(LLM):
    """Replies are queued per op (the prompt name, e.g. "librarian/route"); dicts are sent as JSON."""

    def __init__(self, usage: UsageTracker, replies: dict[str, list[Any]] | None = None, *, cost: float | None = None) -> None:
        super().__init__(LLMConfig(model="fake/llm"), usage)
        self.cost = cost  # what each call reports it cost (USD); None: the provider reports none
        self.replies: dict[str, list[Any]] = {op: list(r) for op, r in (replies or {}).items()}
        self.calls: list[tuple[str, list[dict[str, str]]]] = []

    def add(self, op: str, *replies: Any) -> FakeLLM:
        self.replies.setdefault(op, []).extend(replies)
        return self

    def chat(self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None) -> str:
        self.usage.check()  # as the real client does before each request
        self.calls.append((op, [dict(m) for m in messages]))
        self.usage.record("llm", self.model, *LLM_TOKENS, op=op, cost=self.cost)
        if not self.replies.get(op):
            raise AssertionError(f"FakeLLM: no scripted reply left for {op!r}")
        reply = self.replies[op].pop(0)
        return reply if isinstance(reply, str) else json.dumps(reply)

    @property
    def ops(self) -> list[str]:
        return [op for op, _ in self.calls]


Noul = dict[str, float] | Callable[[str], float]


def step_of(op: str, key: str) -> str:
    """The step a question of a request is for: a request of CROW's match that also asks the relate questions of the note to be
    (op JOINT_OP) has match questions under keys m* and relate questions under keys r*, and the questions about the notes the
    document may change (`agents.arcs`) under keys u* (a Noul) and v* (a Choice), step "update"; any other request is for its op."""
    if op != JOINT_OP:
        return op
    return {"m": "match", "u": "update", "v": "update"}.get(key[:1], "relate")


def _apart(key: str, text: str, state: str) -> tuple[str, str]:
    """The request a question of "ask/together" stands for, and the question as it asks it."""
    if key.startswith("r"):
        title = re.search(rf"^### Text {int(key[1:]) + 1}: (.*)$", state, re.MULTILINE)
        assert title is not None
        return "retrieve_note", f'note titled "{title[1]}"'
    if key in ("disagree", "contradicted"):
        return "ask/conflict", CONFLICT if key == "disagree" else CONTRADICTED
    return "ask/refute", text


class FakeClassifier(Classifier):
    """Scripted typed answers.

    `choices[op]` is a queue of (choice, probabilities, confidence); the Choice of the update arcs (step "update") is the first
    option, "amend", when none is queued; that of "ask/conflict" is even over its options.
    `nouls[op]` maps a substring of the question (e.g. a note title) to a probability,
    first match wins, default 0.0; or is a function of the question text.

    The questions of "ask/together" are scored as those of the requests it stands for, unless that op has its own scores: whether
    a text helps as "retrieve_note" scores a note of its title, the conflict questions as "ask/conflict" scores them in its words,
    and the questions that set a text against the statement as "ask/refute". Its Choice is that queued for "ask/conflict".
    """

    def __init__(
        self,
        usage: UsageTracker,
        *,
        choices: dict[str, list[tuple[str, dict[str, float], float]]] | None = None,
        nouls: dict[str, Noul] | None = None,
        cost: float | None = None,
    ) -> None:
        super().__init__(ClassifierConfig(model="fake/jev", api_key="fake-key"), usage)
        self.cost = cost  # what each call reports it cost (USD); None: the provider reports none
        self.choices = {op: list(c) for op, c in (choices or {}).items()}
        self.noul_scores: dict[str, Noul] = dict(nouls or {})
        self.calls: list[tuple[str, str, dict[str, dict[str, Any]]]] = []

    def add_choice(self, op: str, choice: str, probabilities: dict[str, float], confidence: float) -> FakeClassifier:
        self.choices.setdefault(op, []).append((choice, probabilities, confidence))
        return self

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        self.usage.check()
        self.calls.append((op, state, questions))
        self.usage.record("classifier", self.model, *CLASSIFIER_TOKENS, op=op, cost=self.cost)
        answers: dict[str, dict[str, Any]] = {}
        for key, question in questions.items():
            if question["type"] == "choice":
                step = step_of(op, key)
                if step == "update" and not self.choices.get(step):
                    first = next(iter(question["criteria"]))
                    answers[key] = {"type": "choice", "choice": first, "probabilities": {first: 1.0}, "confidence": 1.0}
                    continue
                if step == "ask/together" and not self.choices.get(step):  # that of the request it stands for
                    step = "ask/conflict"
                if step == "ask/conflict" and not self.choices.get(step):  # none queued: it says nothing either way
                    even = dict.fromkeys(question["criteria"], 1 / len(question["criteria"]))
                    answers[key] = {"type": "choice", "choice": next(iter(even)), "probabilities": even}
                    continue
                if not self.choices.get(step):
                    raise AssertionError(f"FakeClassifier: no scripted choice left for {step!r}")
                choice, probabilities, confidence = self.choices[step].pop(0)
                unknown = {choice, *probabilities} - set(question["criteria"])
                if unknown:
                    raise AssertionError(f"FakeClassifier: {unknown} not among options {list(question['criteria'])}")
                answers[key] = {"type": "choice", "choice": choice, "probabilities": probabilities, "confidence": confidence}
            else:
                step, text = step_of(op, key), question["instructions"]
                if step == "ask/together" and step not in self.noul_scores:
                    step, text = _apart(key, text, state)
                answers[key] = {"type": "noul", "noul": self._noul(step, text)}
        return answers

    def _noul(self, op: str, text: str) -> float:
        score = self.noul_scores.get(op, {})
        if callable(score):
            return score(text)
        return next((p for needle, p in score.items() if needle in text), 0.0)

    @property
    def ops(self) -> list[str]:
        return [op for op, _, _ in self.calls]


class ContentLLM(LLM):
    """A model whose every answer depends only on the prompt it is given, never on the order of the calls.

    That makes it safe under parallel ingest: the same prompt gets the same reply from any thread. Sources are
    written "topic: <group>-<n>" then free lines. Notes are titled "About <topic>"; a note goes in a folder named
    after the group (the part of the topic before the first "-"); a second source of one topic matches that note
    and is merged into it (its text appended); every note is related to the others it is shown.
    A source containing one of `fail_on`'s keys makes its summarize call fail with that error.
    """

    def __init__(
        self, usage: UsageTracker, *, fail_on: dict[str, Exception] | None = None, jitter: float = 0.0, cost: float | None = None
    ) -> None:
        super().__init__(LLMConfig(model="fake/llm"), usage)
        self.cost = cost  # what each call reports it cost (USD); None: the provider reports none
        self.calls: list[tuple[str, list[dict[str, str]]]] = []
        self.fail_on = fail_on or {}
        self.jitter = jitter  # up to this many seconds of delay per call, picked from the prompt: shuffles who finishes first

    @property
    def ops(self) -> list[str]:
        return [op for op, _ in self.calls]

    def chat(self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None) -> str:
        user = messages[1]["content"]
        self.usage.check()
        self.calls.append((op, [dict(m) for m in messages]))
        if self.jitter:
            time.sleep(self.jitter * (zlib.crc32(user.encode()) % 7) / 6)
        self.usage.record("llm", self.model, *LLM_TOKENS, op=op, cost=self.cost)
        if op == "librarian/summarize":
            for key, error in self.fail_on.items():
                if key in user:
                    raise error
        handler = getattr(self, "_" + op.rpartition("/")[2], None)
        if handler is None:
            raise AssertionError(f"ContentLLM: no answer for {op!r}")
        return json.dumps(handler(user))

    # -- the answers ---------------------------------------------------------------

    @staticmethod
    def _between(text: str, start: str, end: str) -> str:
        """What lies between the LAST `start` and the `end` after it."""
        head = text.rindex(start) + len(start)
        return text[head : text.index(end, head)]

    def _summarize(self, user: str) -> dict[str, Any]:
        text = self._between(user, "<source>\n", "\n</source>")
        topic = re.match(r"topic: (\S+)", text)
        name = topic.group(1) if topic else "misc-0"
        return {"title": f"About {name}", "summary": f"All on {name}.", "tags": [name.split("-")[0]], "body": text}

    def _route(self, user: str) -> dict[str, Any]:
        group = self._between(user, "Title: About ", "\n").split("-")[0]
        folders = self._between(user, "Its subfolders (name: description):\n", "\n\n<note>").splitlines()
        if any(line.startswith(f"- {group}:") for line in folders):
            return {"action": "descend", "subfolder": group}
        return {"action": "new" if "(root of the wiki)" in user else "here"}

    def _name_folder(self, user: str) -> dict[str, Any]:
        group = self._between(user, "Title: About ", "\n").split("-")[0]
        return {"name": group, "description": f"Notes on {group}."}

    def _find_match(self, user: str) -> dict[str, Any]:
        title = self._between(user, "Title: ", "\n")
        notes = self._between(user, "<notes>\n", "\n</notes>").splitlines()
        found = next((line[2:].split(":", 1)[0] for line in notes if f": {title} — " in line), None)
        return {"match": found}

    def _consolidate(self, user: str) -> dict[str, Any]:
        return {"decision": "modify"}

    def _merge(self, user: str) -> dict[str, Any]:
        title = self._between(user, "Existing note\nTitle: ", "\n")
        summary = self._between(user, "\nSummary: ", "\n")
        body = self._between(user, "<existing>\n", "\n</existing>")
        return {"title": title, "summary": summary, "tags": [], "body": body + "\n\n" + self._between(user, "<note>\n", "\n</note>")}

    def _relate(self, user: str) -> dict[str, Any]:
        notes = self._between(user, "<notes>\n", "\n</notes>").splitlines()
        return {"related": [line[2:].split(":", 1)[0] for line in notes if line.startswith("- ")]}
