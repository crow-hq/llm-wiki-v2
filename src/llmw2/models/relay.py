# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Models whose calls the MCP client answers, so that its own plan does the memory's model work: no key, no other process.

When the memory's models are the client's (`mcp_models = "client"`), a recall, or the filing of what remember kept in the
journal, runs the wiki's pipeline as usual (CROW: the routing, the thresholds, the files), in a thread of its own. A model
call there does not go out: it waits in the work's `Relay`, and the MCP tool hands it to the client as a request. There are
two kinds:
- `decide`: the System One questions with the typed-decision prompt (`models.typed`), a short decision, which the
  client's model answers itself;
- `write`: the pipeline's own prompt, for the client's model.

Each reply lets the pipeline go on to its next call, until the work is done.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import functools
import itertools
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from llmw2.config import ClassifierConfig, LLMConfig, WikiConfig
from llmw2.errors import ModelError, SecretFound, StepError
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.typed import TYPED_DECISIONS, answers, decision_prompt
from llmw2.models.usage import UsageTracker

# Seconds a call waits for the client's reply before it fails, as a model that does not answer. While a remember files,
# it holds the wiki for writing: a client that went away keeps it this long at most (see `Relay.call`).
PATIENCE = 300.0
TAKEN = 90.0  # seconds a request handed out stays with the session that took it before another can take it
GATHER = 0.1  # seconds with no new call before the calls made together (the parts of a long document) go out together
GATHER_MAX = 1.0  # seconds a gathering lasts at most
CLIENT = "your MCP client"  # who answers, in the errors
# The client's models, as the work's config names them: in log.md and the decision hash, so a note filed by the client
# tells its provenance. A request holds about 12k tokens: a tool result that clients take whole, even counting it twice,
# as the SDK sends it (text and structured content; Claude Code takes 25k tokens from a tool by default).
LLM_CONFIG = LLMConfig(provider="custom", base_url="mcp://client", model="mcp-client", read_chars=40_000)
CLASSIFIER_CONFIG = ClassifierConfig(provider="custom", base_url="mcp://client", model="mcp-client", request_chars=40_000)

# Asked in the same request as the folder of a memory (`RelayClassifier.looks`). Measured with chat models in these words and at this
# threshold, not with Jev or Laya: change either and it is to be measured again.
SECRET = {
    "type": "noul",
    "instructions": "The text states the actual value of a password, PIN, access code, key or recovery code, not just where it is kept "
    "or who has it.",
}
SECRET_AT = 0.5

Kind = Literal["decide", "write"]


@dataclass(frozen=True)
class Request:
    """One model call waiting for the client's reply."""

    id: str
    kind: Kind
    step: str  # the pipeline's step: librarian/summarize, route, relate, researcher/answer, …
    system: str
    prompt: str


class Relay:
    """The model calls of one piece of work, handed to the client and answered by it.

    `run` starts the work in a thread. Its model calls wait in `call` until `answer` brings their replies, and `next`
    hands the tool those not handed out yet. A call left without a reply for `patience` seconds fails with ModelError,
    as a model that does not answer would, and so does every call after it, at once: the client is gone. Its request ids are
    `prefix` and a count: works that share a job id (the runs of the filing job of a server) each have their own prefix, so that a
    late reply to one that ended is never taken for another's.
    """

    def __init__(self, patience: float = PATIENCE, prefix: str = "r") -> None:
        self.patience = patience
        self.prefix = prefix
        self.ended: float | None = None  # time.monotonic() when the work ended
        self.result: Any = None
        self.error: BaseException | None = None
        self._changed = threading.Condition()
        self._asked: dict[str, Request] = {}  # calls waiting for a reply
        self._handed: dict[str, float] = {}  # request id -> time.monotonic() when last handed out
        self._replies: dict[str, str] = {}
        self._ids = itertools.count(1)
        self._gone = False  # a call went without a reply
        self._taking = False  # one next() is gathering and handing out requests

    @property
    def done(self) -> bool:
        return self.ended is not None

    def run(self, work: Callable[[], Any]) -> None:
        """Start `work` in a thread; what it returns, or raises, ends the relay."""

        def go() -> None:
            result, error = None, None
            try:
                result = work()
            except BaseException as e:  # whatever ends the work is the tool's to report: the job must end with it
                error = e
            with self._changed:
                self.result, self.error, self.ended = result, error, time.monotonic()
                self._changed.notify_all()

        threading.Thread(target=go, name="llmw2-relay", daemon=True).start()

    def call(self, kind: Kind, step: str, system: str, prompt: str) -> str:
        """From the pipeline: the client's reply to one model call."""
        with self._changed:
            if self._gone:  # CROW falls back to the LLM when a decision fails: that call must not wait as long again
                raise ModelError(f"{CLIENT} stopped replying: the {step} request was not sent")
            request = Request(f"{self.prefix}{next(self._ids)}", kind, step, system, prompt)
            self._asked[request.id] = request
            self._changed.notify_all()
            self._changed.wait_for(lambda: request.id in self._replies or self._gone, timeout=self.patience)
            del self._asked[request.id]
            self._handed.pop(request.id, None)
            if request.id in self._replies:
                return self._replies.pop(request.id)
            if self._gone:  # another call went without a reply meanwhile
                raise ModelError(f"{CLIENT} stopped replying: the {step} request went unanswered")
            self._gone = True
            self._changed.notify_all()  # the calls still waiting fail now too
            raise ModelError(f"{CLIENT} did not reply to the {step} request within {self.patience:.0f} s")

    def stop(self) -> None:
        """The client is not coming back for this work (its server ends): the calls waiting fail now, and every call after, at once."""
        with self._changed:
            self._gone = True
            self._changed.notify_all()

    def join(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds for the work to end; whether it did."""
        with self._changed:
            return self._changed.wait_for(lambda: self.done, timeout=timeout)

    def next(self, timeout: float, *, wait: bool = False) -> list[Request]:
        """From the tool: the calls not handed out yet (or handed out over `TAKEN` seconds ago), as soon as there are some.

        Unless `wait`, returns at once with nothing when a request taken less than `TAKEN` seconds ago still waits for its reply.
        Only one caller gathers and takes requests at a time.
        """
        with self._changed:
            end = time.monotonic() + timeout
            while True:
                now = time.monotonic()
                if self.done or (not self._taking and not wait and not self._fresh(now) and self._awaited(now)):
                    return []
                if not self._taking and self._fresh(now):
                    break
                if (left := end - now) <= 0:
                    return []
                if not self._taking and (until := self._expires(now)) is not None:
                    left = min(left, until)
                self._changed.wait(left)
            self._taking = True
            try:
                deadline = time.monotonic() + GATHER_MAX
                while self._fresh() and not self.done and time.monotonic() < deadline:  # the calls made together go out together
                    asked = len(self._asked)
                    self._changed.wait(GATHER)
                    if len(self._asked) == asked:
                        break
                now = time.monotonic()
                fresh = [] if self.done else self._fresh(now)
                for r in fresh:
                    self._handed[r.id] = now
                return fresh
            finally:
                self._taking = False
                self._changed.notify_all()

    def awaited(self) -> list[Request]:
        """The requests handed out that still wait for their reply."""
        with self._changed:
            return self._awaited()

    def answer(self, replies: Mapping[str, str]) -> list[str]:
        """From the tool: the client's replies, by request id. The ids that no call waits for are returned."""
        with self._changed:
            unknown = [rid for rid in replies if rid not in self._asked]
            self._replies.update((rid, str(text)) for rid, text in replies.items() if rid in self._asked)
            self._changed.notify_all()
            return unknown

    def _fresh(self, now: float | None = None) -> list[Request]:
        t = time.monotonic() if now is None else now
        return [
            r for rid, r in self._asked.items()
            if rid not in self._replies and (rid not in self._handed or t - self._handed[rid] >= TAKEN)
        ]

    def _awaited(self, now: float | None = None) -> list[Request]:
        t = time.monotonic() if now is None else now
        return [r for rid, r in self._asked.items() if rid not in self._replies and rid in self._handed and t - self._handed[rid] < TAKEN]

    def _expires(self, now: float) -> float | None:
        times = [self._handed[rid] for rid in self._asked if rid in self._handed and rid not in self._replies]
        return max(0.0, min(times) + TAKEN - now) if times else None


def relayed(cfg: WikiConfig) -> WikiConfig:
    """`cfg` with the client's models, and always CROW: the client's light model decides, its own writes.

    The CROW thresholds stay the wiki's (Settings): its routing policy, whichever model decides. No preset is
    calibrated on a chat model's stated probabilities; the bench is the way to tune them.
    """
    return cfg.model_copy(update={"mode": "crow", "llm": LLM_CONFIG.model_copy(), "classifier": CLASSIFIER_CONFIG.model_copy()})


@functools.cache
def idle_http() -> httpx.Client:
    """The one HTTP client of the relayed models: their base classes want one, and the client's replies need none."""
    return httpx.Client()


class RelayLLM(LLM):
    """The writer whose calls the client answers with its own model."""

    def __init__(self, relay: Relay, usage: UsageTracker) -> None:
        super().__init__(LLM_CONFIG, usage, client=idle_http())
        self.relay = relay

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        op: str = "",
        json_mode: bool | dict[str, Any] = False,
        max_tokens: int | None = None,
        seed: int | None = None,
    ) -> str:
        """The client's reply to `messages`. What the reply must be (one JSON object, about a length) is in the prompt."""
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        prompt = "\n\n".join(m["content"] for m in messages if m["role"] != "system")
        return self.relay.call("write", op or "write", system, prompt)


class RelayClassifier(Classifier):
    """The typed classifier whose decisions the client answers, with a light model of its own."""

    ahead = False  # a request the client got stays its to answer: none goes out that may not be needed
    looks = False  # the next folder asked for goes with `SECRET`, once: a yes is `SecretFound` (`memory.ClientFiling` sets it)

    def __init__(self, relay: Relay, usage: UsageTracker) -> None:
        super().__init__(CLASSIFIER_CONFIG, usage, client=idle_http())
        self.relay = relay

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        """The client's answers to the questions, read as System One's; an unusable reply falls to the LLM (ModelError), or with
        `SECRET` is asked again (StepError)."""
        looks = self.looks and op == "route"
        asked = {**questions, "s": SECRET} if looks else questions
        reply = self.relay.call("decide", op or "decide", TYPED_DECISIONS, decision_prompt(state, asked))
        try:
            if looks and answers(reply, asked)["s"]["noul"] >= SECRET_AT:
                raise SecretFound("the memory seems to hold a secret")
            got = answers(reply, questions)  # read as without `SECRET`: a folder is not chosen with every one at 0
        except ValueError as e:
            if looks:  # with a `ModelError` the LLM would choose the folder, and the text be filed with the question unanswered
                raise StepError("secret", "the reply does not say both the folder and whether the text holds a secret") from e
            raise ModelError(f"{CLIENT} replied to a decision without the expected answers: {e}") from e
        if looks:
            self.looks = False
        return got
