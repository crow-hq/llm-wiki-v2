# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The CROW typed classifier (e.g. TypeSafe Jev), spoken over the System One API.

A request carries one *state* and several named *questions*; all are answered in
parallel with probabilities, and no text is generated. Two primitives are used:
*choice* (one option among up to 255, with a confidence) and *noul* (probability
that a yes/no statement holds). OpenRouter, TypeSafe and local Laya servers all
accept the same request.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from llmw2.config import CLASSIFIER_PROVIDERS, NAMES, ClassifierConfig, WikiConfig
from llmw2.errors import ConfigError, ModelError
from llmw2.models.cache import AnswerCache, cache_key
from llmw2.models.client import HttpModel, reported_cost
from llmw2.models.usage import UsageTracker

MAX_OPTIONS = 255


@dataclass
class ChoiceAnswer:
    choice: str
    probabilities: dict[str, float]
    confidence: float  # how concentrated the distribution is, not whether it is right


def confidence(probabilities: dict[str, float], n: int) -> float:
    """The top probability rescaled so a uniform answer over `n` options is 0 and a certain one 1: Jev's own confidence,
    which the thresholds are calibrated on. Computed here because servers disagree (Ollama sends 1 - normalised entropy,
    some OpenRouter providers the top probability), and the same answer must take the same decision on every server."""
    return (max(probabilities.values()) - 1 / n) / (1 - 1 / n)


class Classifier(HttpModel):
    kind = "classifier"
    # a call may go out before it is known to be needed (the researcher's conflict question, beside the reordering): one left unused is
    # only paid. False for a classifier whose calls are requests to someone (the MCP client's, `models.relay`)
    ahead = True

    def __init__(
        self, cfg: ClassifierConfig, usage: UsageTracker, *, client: httpx.Client | None = None, cache: AnswerCache | None = None
    ) -> None:
        super().__init__(
            cfg.base_url, cfg.model, usage, api_key=cfg.api_key, needs_key=not cfg.ready, timeout=cfg.timeout, client=client,
            headers=CLASSIFIER_PROVIDERS[cfg.provider].headers,
        )
        self.request_chars = cfg.request_chars
        self.attempts = cfg.attempts
        self.provider = NAMES.get(cfg.provider, cfg.provider)
        self.cache = cache  # answers kept by the hash of the request; neither text nor errors are stored
        self.most: int | None = None  # the questions a request may hold, once the server said it (`_asked`); None: not known

    def require_key(self) -> None:
        """ConfigError, not ModelError, when the key is missing: every caller falls back to the LLM on a ModelError,
        and a wiki without its classifier key would then run in classic mode without a word."""
        if self.needs_key and not self.api_key:
            raise ConfigError(
                f"no API key for the CROW classifier on {self.provider}: "
                "paste it in Settings → Advanced → Classifier key, or choose classic mode there"
            )

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        """One request: every question is answered against the same state."""
        key = cache_key(self.base_url, self.model, state, questions) if self.cache is not None else ""
        if self.cache is not None and (hit := self.cache.get(key)) is not None and set(hit) == set(questions):
            self.usage.serve("classifier", self.model, op)
            return hit
        self.require_key()
        start = time.perf_counter()
        try:
            data = self._post("/systemone", {"model": self.model, "state": state, "questions": questions})
        except ModelError as e:
            if e.status in (401, 403):  # a refused key is the settings' fault, not a passing failure: say so
                raise ConfigError(
                    f"the CROW classifier on {self.provider} refused its key ({e.status}): check Settings → Advanced → Classifier key"
                ) from e
            raise
        usage = data.get("usage") or {}
        self.usage.record(
            "classifier",
            self.model,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
            op=op,
            seconds=time.perf_counter() - start,
            cost=reported_cost(usage),
            provider=data["provider"] if isinstance(data.get("provider"), str) else None,
        )
        answers = data.get("answers")
        # A wrong base URL can answer 200 with an HTML page; check the shape, not the status.
        if not isinstance(answers, dict) or set(answers) != set(questions):
            raise ModelError(f"classifier answered without the expected answers (check base_url {self.base_url})")
        if self.cache is not None:
            self.cache.put(key, answers)
        return answers

    def choice(self, state: str, instructions: str, options: dict[str, str], *, op: str = "") -> ChoiceAnswer:
        if not 2 <= len(options) <= MAX_OPTIONS:
            raise ModelError(f"a choice needs 2..{MAX_OPTIONS} options, got {len(options)}")
        answer = self.ask(state, {"q": {"type": "choice", "instructions": instructions, "criteria": options}}, op=op)["q"]
        return _choice(answer, len(options))

    def nouls(self, state: str, questions: dict[str, str], *, op: str = "") -> dict[str, float]:
        """Probability that each statement holds, batched so every request fits the context."""
        answers = self._batched(state, {k: {"type": "noul", "instructions": q} for k, q in questions.items()}, op)
        return {key: _noul(answer) for key, answer in answers.items()}

    def nouls_and_choices(
        self, state: str, nouls: dict[str, str], choices: dict[str, tuple[str, dict[str, str]]], *, op: str = ""
    ) -> tuple[dict[str, float], dict[str, ChoiceAnswer]]:
        """`nouls` (key -> statement) and `choices` (key -> (instructions, options)) against the same state, batched as `nouls` batches
        them: one request when they fit. The probability of each statement, and the answer of each Choice."""
        specs: dict[str, dict[str, Any]] = {k: {"type": "noul", "instructions": q} for k, q in nouls.items()}
        for key, (instructions, options) in choices.items():
            if not 2 <= len(options) <= MAX_OPTIONS:
                raise ModelError(f"a choice needs 2..{MAX_OPTIONS} options, got {len(options)}")
            specs[key] = {"type": "choice", "instructions": instructions, "criteria": options}
        answers = self._batched(state, specs, op)
        return {k: _noul(answers[k]) for k in nouls}, {k: _choice(answers[k], len(choices[k][1])) for k in choices}

    def _batched(self, state: str, questions: dict[str, dict[str, Any]], op: str) -> dict[str, dict[str, Any]]:
        answers: dict[str, dict[str, Any]] = {}
        for batch in self._batches(state, questions):
            answers.update(self._asked(state, batch, op))
        return answers

    def _asked(self, state: str, batch: dict[str, dict[str, Any]], op: str) -> dict[str, dict[str, Any]]:
        """One batch. A server that refuses it for more questions than it takes (the local one takes 64) gets it in requests of that
        many, the number its refusal names, kept (`most`) so that `_batches` never sends it more again; when the refusal names no
        number, or for a context it exceeds (characters are a guess at tokens), it gets it in halves."""
        try:
            answers = self.ask(state, batch, op=op)
        except ModelError as e:
            too_many = _too_many_questions(e)
            if len(batch) < 2 or not (too_many or "context size has been exceeded" in str(e).lower()):
                raise
            keys = list(batch)
            size = len(keys) // 2
            parts = [keys[:size], keys[size:]]
            if too_many and (most := _most_questions(e)) is not None and most < len(keys):
                self.most = most if self.most is None else min(self.most, most)
                parts = [keys[at : at + most] for at in range(0, len(keys), most)]
            out: dict[str, dict[str, Any]] = {}
            for part in parts:
                out.update(self._asked(state, {k: batch[k] for k in part}, op))
            return out
        if not isinstance(answers, Mapping):  # a classifier of one's own may answer anything
            raise ModelError(f"classifier answered with {type(answers).__name__}, not with a mapping")
        if missing := [k for k in batch if k not in answers]:  # ... or skip one
            raise ModelError(f"classifier gave no answer for {missing[0]!r}")
        return answers

    def _batches(self, state: str, questions: dict[str, dict[str, Any]]) -> list[dict[str, dict[str, Any]]]:
        """The questions in groups that fit `request_chars` with the state, and the number of questions the server takes once it said
        it (`most`): a question counts its text and its options."""
        budget = max(self.request_chars - len(state), 1)
        batches: list[dict[str, dict[str, Any]]] = [{}]
        used = 0
        for key, question in questions.items():
            size = len(question["instructions"]) + sum(len(k) + len(v) for k, v in (question.get("criteria") or {}).items())
            if batches[-1] and (used + size > budget or (self.most is not None and len(batches[-1]) >= self.most)):
                batches.append({})
                used = 0
            batches[-1][key] = question
            used += size
        return [b for b in batches if b]


def _noul(answer: Any) -> float:
    try:
        return float(answer["noul"])
    except (KeyError, TypeError, ValueError) as e:
        raise ModelError(f"malformed noul answer: {answer!r}") from e


def _choice(answer: Any, options: int) -> ChoiceAnswer:
    try:
        probabilities = {str(k): float(v) for k, v in answer["probabilities"].items()}
        return ChoiceAnswer(str(answer["choice"]), probabilities, confidence(probabilities, options))
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise ModelError(f"malformed choice answer: {answer!r}") from e


_MOST = re.compile(r"must (?:contain|be an object of) 1\s*(?:-|\N{EN DASH}|\\[u]2013|\.\.)\s*(\d+)")


def _most_questions(e: ModelError) -> int | None:
    """The questions a request may hold, as a refusal for too many names them ("1-64 fields", "1..16 questions"); None if it names
    none."""
    found = _MOST.search(str(e).lower())
    return int(found.group(1)) if found and int(found.group(1)) > 0 else None


def _too_many_questions(e: ModelError) -> bool:
    """Whether a server refused a request for holding more questions than it takes: "questions must contain 1-64 fields" (the
    local server), "questions must be an object of 1..16 questions" (a hosted one)."""
    text = str(e).lower()
    if "must contain 1" in text and "fields" in text:  # the dash between the numbers varies: en dash, hyphen, escaped in JSON
        return True
    return "questions must be an object of 1.." in text


# Seconds a test of the classifier waits: a local model loads on its first request, which takes longer than the timeout of
# a decision, and a request dropped before the load ends leaves it unloaded, so every test would fail.
PROBE_TIMEOUT = 120.0


def probe_config(cfg: WikiConfig) -> WikiConfig:
    """`cfg` for a test of its classifier: the classifier waits at least `PROBE_TIMEOUT`, nothing else changes."""
    timeout = max(cfg.classifier.timeout, PROBE_TIMEOUT)
    return cfg.model_copy(update={"classifier": cfg.classifier.model_copy(update={"timeout": timeout})})


def probe(classifier: Classifier) -> float:
    """One tiny request, to tell a working classifier from a wrong key or address (ModelError)."""
    return classifier.nouls("The sky is blue today.", {"q": "The text is about the weather."}, op="settings/probe")["q"]
