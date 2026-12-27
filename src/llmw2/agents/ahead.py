# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Model answers asked ahead of a filing, for the exact requests the filing will make.

While the filer files an entry, the route of the next one (`Librarian.rehearse`: route, its LLM fallback, match) is worked out on
the tree that entry's section read, and every request it makes is kept here with its answer (`Answers`). Only the answers are kept:
what the rehearsal decides is dropped, and a tree that changes under it (the section writes, the next `load` of its session) can only
make its requests differ from the section's. When the next
entry's section asks the same request, byte for byte, it takes that answer instead of asking again; a request the section makes
differently (the section before changed a folder, or the notes the match reads) is asked as it would have been. So the section
decides on the very requests it would have made without this; each answer is taken once, so a request asked twice (a vote) gets two
answers, as from the model. A request still on its way when the section asks it is waited for, not asked twice.

With the client's models the section of an entry of `remember`'s queue never waits for a model with the lock held (`Kept`,
`Wiki._file`).
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import concurrent.futures
import contextvars
import threading
from collections import Counter, deque
from typing import Any

from llmw2.bundle import txn

Key = tuple[Any, ...]
STALE_PASSES = 3  # passes that left an answer unused (the wiki changed meanwhile) before a section keeps the lock while it asks


class Late(Exception):
    """The section has started: a request not asked yet is no longer asked ahead."""


class Answers:
    """The answers asked ahead for one entry, by request. `claim` (the section starts) stops what was not asked yet."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: dict[Key, deque[concurrent.futures.Future[Any]]] = {}
        self.claimed = False
        self.asked = 0  # requests made ahead
        self.taken = 0  # ... and taken by the section

    def claim(self) -> None:
        with self._lock:
            self.claimed = True

    def ask(self, key: Key, call: Any) -> Any:
        """Ahead: make the request (`call()`) and keep its answer, or its error, under `key`."""
        done: concurrent.futures.Future[Any] = concurrent.futures.Future()
        with self._lock:
            if self.claimed:
                raise Late()
            self._by.setdefault(key, deque()).append(done)
            self.asked += 1
        try:
            out = call()
        except BaseException as e:
            done.set_exception(e)
            raise
        done.set_result(out)
        return out

    def take(self, key: Key, call: Any) -> Any:
        """In the section: the answer kept for this very request, waited for if it is on its way; else the request is made now. An
        answer that came as an error is not reused: the request is made again."""
        with self._lock:
            queue = self._by.get(key)
            done = queue.popleft() if queue else None
        if done is not None:
            try:
                out = done.result()
            except Exception:
                return call()
            with self._lock:
                self.taken += 1
            return out
        return call()


class Unanswered(txn.Rerun):
    """A section asked what has no answer yet. Not an Exception: no step may take it for a model that failed and fall back."""


class Kept:
    """The answers of one filing whose models are asked outside the wiki's lock, by request. A request with no answer yet ends the
    section, what it wrote is undone, the request is made with the lock let go, and the section runs again from the start. Unlike
    `Answers` they are not used up: each pass reads them again from the first (a request asked twice, a vote, has two), and only for
    the very same request. A call that failed is kept as its answer, so that the step falls back as it would have."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: dict[Key, list[tuple[bool, Any]]] = {}
        self._used: Counter[Key] = Counter()
        self._missing: list[tuple[Key, Any]] = []
        self._dead: set[tuple[Key, int]] = set()  # answers a pass has left unused, counted once
        self.stale = 0  # passes that left unused an answer no pass had left unused before: the wiki changed under them

    @property
    def holds(self) -> bool:
        """Whether this pass asks what is missing under the lock, so that it ends however fast the wiki changes."""
        return self.stale >= STALE_PASSES

    def start(self) -> None:
        """A new pass of the section: every answer is there to be read again."""
        self._used.clear()
        self._missing.clear()

    def take(self, key: Key, call: Any) -> Any:
        """In the section: the answer kept for this very request; else `Unanswered`, with the request noted for `ask`. A route's
        choice also takes the answer given before folders were only added to it, as if the note had been filed just before."""
        with self._lock:
            if key[:2] == ("choice", "route"):  # the last part of a key: the options offered, each with its description
                older = (k for k, got in self._by.items() if k[:-1] == key[:-1] and set(k[-1]) <= set(key[-1]) and self._used[k] < len(got))
                key = next(older, key)
            at, answers = self._used[key], self._by.get(key, [])
            if at >= len(answers) and not self.holds:
                self._missing.append((key, call))
                raise Unanswered()
            self._used[key] += 1
        if at >= len(answers):
            return call()
        ok, out = answers[at]
        if not ok:
            raise out
        return out

    def ask(self) -> None:
        """With the lock let go: make the requests the last pass missed, together when more than one, and keep what they give."""
        unused = {(key, at) for key, answers in self._by.items() for at in range(self._used[key], len(answers))}
        self.stale += not unused <= self._dead
        self._dead |= unused

        def one(call: Any) -> tuple[bool, Any]:
            try:
                return True, call()
            except Exception as e:
                return False, e

        with concurrent.futures.ThreadPoolExecutor(len(self._missing)) as pool:  # each in a copy of the caller's context: usage follows
            asked = [(key, pool.submit(contextvars.copy_context().run, one, call)) for key, call in self._missing]
        for key, job in asked:
            self._by.setdefault(key, []).append(job.result())


class AheadClassifier:
    """The classifier as a step sees it, its `choice`, `nouls` and `nouls_and_choices` going through `answers` (ahead, or in the
    section)."""

    def __init__(self, inner: Any, answers: Answers, *, ahead: bool) -> None:
        self._inner = inner
        self._answers = answers
        self._ahead = ahead

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _through(self, key: Key, call: Any) -> Any:
        return self._answers.ask(key, call) if self._ahead else self._answers.take(key, call)

    def choice(self, state: str, instructions: str, options: dict[str, str], *, op: str = "") -> Any:
        key = ("choice", op, state, instructions, tuple(options.items()))
        return self._through(key, lambda: self._inner.choice(state, instructions, options, op=op))

    def nouls(self, state: str, questions: dict[str, str], *, op: str = "") -> dict[str, float]:
        key = ("nouls", op, state, tuple(questions.items()))
        return dict(self._through(key, lambda: self._inner.nouls(state, questions, op=op)))

    def nouls_and_choices(
        self, state: str, nouls: dict[str, str], choices: dict[str, tuple[str, dict[str, str]]], *, op: str = ""
    ) -> tuple[dict[str, float], dict[str, Any]]:
        asked = tuple((k, i, tuple(o.items())) for k, (i, o) in choices.items())
        key = ("nouls_and_choices", op, state, tuple(nouls.items()), asked)
        probs, picked = self._through(key, lambda: self._inner.nouls_and_choices(state, nouls, choices, op=op))
        return dict(probs), dict(picked)


class AheadLLM:
    """The writer as a step sees it, its requests going through `answers`, JSON (the route's fallback, a merge) and plain text."""

    def __init__(self, inner: Any, answers: Answers, *, ahead: bool) -> None:
        self._inner = inner
        self._answers = answers
        self._ahead = ahead

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _through(self, key: Key, call: Any) -> Any:
        return self._answers.ask(key, call) if self._ahead else self._answers.take(key, call)

    def json(self, system: str, user: str, schema: Any, *, op: str = "", max_tokens: int | None = None) -> Any:
        key = ("json", op, system, user, f"{schema.__module__}.{schema.__qualname__}", max_tokens)

        def call() -> Any:
            return self._inner.json(system, user, schema, op=op, max_tokens=max_tokens)

        out = self._through(key, call)
        return out.model_copy(deep=True) if hasattr(out, "model_copy") else out

    def complete(self, system: str, user: str, *, cut: list[str] | None = None, **options: Any) -> str:
        key = ("complete", system, user, cut is None, tuple(sorted(options.items())))

        def call() -> tuple[str, list[str]]:
            got: list[str] = []  # `cut` is an output: kept with the reply, given again with it
            return self._inner.complete(system, user, **({} if cut is None else {"cut": got}), **options), got

        out: str
        out, got = self._through(key, call)
        if cut is not None:
            cut.extend(got)
        return out
