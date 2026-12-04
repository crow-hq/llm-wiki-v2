# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The typed classifier against a mocked System One endpoint (POST {base_url}/systemone)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from llmw2.config import ClassifierConfig
from llmw2.models.classifier import MAX_OPTIONS, ChoiceAnswer, Classifier, probe
from llmw2.models.client import HttpModel, ModelError
from llmw2.models.usage import UsageTracker

BASE_URL = "https://router.test/api/v1"
MODEL = "typesafe/jev-test"
USAGE = {"input_tokens": 40, "output_tokens": 2}

Handler = Callable[[httpx.Request], httpx.Response]
Reply = httpx.Response | Exception | Handler


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HttpModel, "backoff", 0)


def serve(*replies: Reply) -> tuple[httpx.Client, list[httpx.Request]]:
    """A real client over a mock transport: one reply per request, the last one repeating.

    A reply is a response, an exception to raise, or a function of the request.
    """
    queue = list(replies)
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, Exception):
            raise reply
        if not isinstance(reply, httpx.Response):
            return reply(request)
        return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)

    return httpx.Client(transport=httpx.MockTransport(handle)), requests


def make_classifier(
    tracker: UsageTracker, *replies: Reply, request_chars: int = 90_000, attempts: int = 1
) -> tuple[Classifier, list[httpx.Request]]:
    client, requests = serve(*replies)
    cfg = ClassifierConfig(base_url=BASE_URL, model=MODEL, api_key="or-key", request_chars=request_chars, attempts=attempts)
    return Classifier(cfg, tracker, client=client), requests


def sent(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)


def answered(answers: Any, usage: dict[str, int] | None = USAGE) -> httpx.Response:
    body: dict[str, Any] = {"answers": answers}
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def answer_each(answer: Callable[[str, dict[str, Any]], Any]) -> Handler:
    """A reply that answers every question of the request with `answer(key, question)`."""

    def reply(request: httpx.Request) -> httpx.Response:
        questions = sent(request)["questions"]
        return answered({key: answer(key, question) for key, question in questions.items()})

    return reply


def always(answer: Any) -> Handler:
    """A reply that gives every question of the request the same answer."""
    return answer_each(lambda key, question: answer)


def noul(p: Any) -> Handler:
    return always({"type": "noul", "noul": p})


ROUTE_OPTIONS = {"science": "Science notes", "Here": "File it here", "New subfolder": "Open a new folder"}
ROUTE_ANSWER = {
    "type": "choice",
    "choice": "science",
    "probabilities": {"science": 0.7, "Here": 0.2, "New subfolder": 0.1},
    "confidence": 0.65,
}


def test_ask_posts_model_state_and_questions_to_systemone(tracker: UsageTracker) -> None:
    questions = {"q": {"type": "noul", "instructions": "The note is about cats."}}
    clf, requests = make_classifier(tracker, answered({"q": {"type": "noul", "noul": 0.8}}))

    assert clf.ask("A note about cats.", questions) == {"q": {"type": "noul", "noul": 0.8}}

    [request] = requests
    assert request.method == "POST"
    assert str(request.url) == f"{BASE_URL}/systemone"
    assert request.headers["authorization"] == "Bearer or-key"
    assert sent(request) == {"model": MODEL, "state": "A note about cats.", "questions": questions}


def test_choice_when_answered_then_sends_one_choice_question_and_parses_the_answer(tracker: UsageTracker) -> None:
    # ARRANGE
    clf, requests = make_classifier(tracker, always(ROUTE_ANSWER))

    # ACT
    answer = clf.choice("A note about photosynthesis.", "Where does it belong?", ROUTE_OPTIONS, op="route")

    # ASSERT
    [request] = requests
    assert sent(request)["state"] == "A note about photosynthesis."
    assert list(sent(request)["questions"].values()) == [
        {"type": "choice", "instructions": "Where does it belong?", "criteria": ROUTE_OPTIONS}
    ]
    assert answer == ChoiceAnswer("science", {"science": 0.7, "Here": 0.2, "New subfolder": 0.1}, pytest.approx(0.55))


@pytest.mark.parametrize("count", [2, MAX_OPTIONS])
def test_choice_accepts_two_to_255_options(tracker: UsageTracker, count: int) -> None:
    options = {f"o{i}": f"option {i}" for i in range(count)}
    picked = {"choice": "o1", "probabilities": {"o0": 0.1, "o1": 0.9}, "confidence": 0.8}
    clf, requests = make_classifier(tracker, always(picked))

    assert clf.choice("state", "Pick one.", options).choice == "o1"
    assert len(requests) == 1


@pytest.mark.parametrize("count", [0, 1, MAX_OPTIONS + 1])
def test_choice_rejects_an_option_count_out_of_range_before_any_request(tracker: UsageTracker, count: int) -> None:
    options = {f"o{i}": f"option {i}" for i in range(count)}
    clf, requests = make_classifier(tracker, always(ROUTE_ANSWER))

    with pytest.raises(ModelError):
        clf.choice("state", "Pick one.", options)

    assert requests == []


def test_nouls_send_noul_questions_and_return_floats(tracker: UsageTracker) -> None:
    questions = {"cats": "The note is about cats.", "dogs": "The note is about dogs."}
    scores = {"cats": 1, "dogs": 0.25}
    clf, requests = make_classifier(tracker, answer_each(lambda key, q: {"type": "noul", "noul": scores[key]}))

    result = clf.nouls("A note about cats.", questions, op="match")

    assert result == {"cats": 1.0, "dogs": 0.25}
    assert all(isinstance(p, float) for p in result.values())
    [request] = requests
    assert sent(request)["questions"] == {
        "cats": {"type": "noul", "instructions": "The note is about cats."},
        "dogs": {"type": "noul", "instructions": "The note is about dogs."},
    }


def test_nouls_without_questions_make_no_request(tracker: UsageTracker) -> None:
    clf, requests = make_classifier(tracker, noul(0.5))

    assert clf.nouls("state", {}) == {}
    assert requests == []


def test_nouls_are_split_over_requests_that_fit_request_chars(tracker: UsageTracker) -> None:
    state = "S" * 20
    questions = {f"n{i}": f"Statement number {i}." for i in range(5)}  # 19 characters each
    clf, requests = make_classifier(
        tracker, answer_each(lambda key, q: {"type": "noul", "noul": int(key[1:]) / 10}), request_chars=65
    )

    result = clf.nouls(state, questions, op="relate")

    batches = [sent(r)["questions"] for r in requests]
    assert [sorted(b) for b in batches] == [["n0", "n1"], ["n2", "n3"], ["n4"]]
    assert all(sent(r)["state"] == state for r in requests)
    assert all(len(state) + sum(len(q["instructions"]) for q in b.values()) <= 65 for b in batches)
    assert result == {"n0": 0.0, "n1": 0.1, "n2": 0.2, "n3": 0.3, "n4": 0.4}


def test_batched_nouls_record_usage_once_per_request(tracker: UsageTracker) -> None:
    questions = {f"n{i}": f"Statement number {i}." for i in range(5)}
    clf, requests = make_classifier(tracker, noul(0.5), request_chars=40)

    clf.nouls("state", questions)

    classifier = tracker.snapshot().classifier
    assert len(requests) > 1
    n = len(requests)
    assert (classifier.calls, classifier.input_tokens, classifier.output_tokens) == (n, 40 * n, 2 * n)
    assert tracker.snapshot().llm.calls == 0


TOO_MANY = "questions must contain 1\N{EN DASH}64 fields"  # what the local classifier server answers (HTTP 400) to a request over its limit


@pytest.mark.parametrize(
    "refusal",
    [
        httpx.Response(400, json={"error": TOO_MANY}),
        httpx.Response(400, content=b'{"error": "questions must contain 1\\u201364 fields"}'),
        httpx.Response(400, text="questions must contain 1-64 fields"),
    ],
    ids=["en-dash", "escaped", "hyphen"],
)
def test_nouls_a_server_that_takes_64_questions_gets_a_longer_batch_in_halves(tracker: UsageTracker, refusal: httpx.Response) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        questions = sent(request)["questions"]
        if len(questions) > 64:
            return httpx.Response(refusal.status_code, content=refusal.content)
        return answered({key: {"type": "noul", "noul": int(key[1:]) / 1000} for key in questions})

    questions = {f"n{i}": f"Statement number {i}." for i in range(150)}
    clf, requests = make_classifier(tracker, reply)

    result = clf.nouls("state", questions, op="match")

    assert result == {key: int(key[1:]) / 1000 for key in questions}
    assert len(sent(requests[0])["questions"]) == 150  # the whole batch went first, as it does to a server with no such limit
    asked = [key for r in requests if len(sent(r)["questions"]) <= 64 for key in sent(r)["questions"]]
    assert sorted(asked) == sorted(questions)  # the questions that were refused are answered in smaller requests, each once


def test_nouls_a_hosted_server_that_takes_16_questions_gets_a_longer_batch_in_halves(tracker: UsageTracker) -> None:
    refusal = '{"error":{"message":"HTTP 422: {\\"detail\\":\\"questions must be an object of 1..16 questions\\"}","code":422}}'

    def reply(request: httpx.Request) -> httpx.Response:
        questions = sent(request)["questions"]
        if len(questions) > 16:
            return httpx.Response(422, text=refusal)
        return answered({key: {"type": "noul", "noul": int(key[1:]) / 1000} for key in questions})

    questions = {f"n{i}": f"Statement number {i}." for i in range(58)}
    clf, requests = make_classifier(tracker, reply)

    assert clf.nouls("state", questions, op="match") == {key: int(key[1:]) / 1000 for key in questions}
    asked = [key for r in requests if len(sent(r)["questions"]) <= 16 for key in sent(r)["questions"]]
    assert sorted(asked) == sorted(questions)  # answered in requests the server takes, each question once


@pytest.mark.parametrize(
    ("refusal", "most"),
    [
        (TOO_MANY, 64),
        ("questions must contain 1-64 fields", 64),
        ('{"error":{"message":"HTTP 422: {\\"detail\\":\\"questions must be an object of 1..16 questions\\"}","code":422}}', 16),
    ],
    ids=["local", "local-hyphen", "hosted"],
)
def test_nouls_once_the_server_named_its_limit_no_request_goes_over_it(tracker: UsageTracker, refusal: str, most: int) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        questions = sent(request)["questions"]
        if len(questions) > most:
            return httpx.Response(400, text=refusal)
        return answered({key: {"type": "noul", "noul": int(key[1:]) / 1000} for key in questions})

    questions = {f"n{i}": f"Statement number {i}." for i in range(150)}
    clf, requests = make_classifier(tracker, reply)

    assert clf.nouls("state", questions, op="match") == {key: int(key[1:]) / 1000 for key in questions}
    sizes = [len(sent(r)["questions"]) for r in requests]
    assert sizes == [150, *[most] * (150 // most), 150 % most]  # one refusal, then requests of the size it names
    assert clf.most == most
    requests.clear()

    assert clf.nouls("state", questions, op="match") == {key: int(key[1:]) / 1000 for key in questions}
    assert [len(sent(r)["questions"]) for r in requests] == [*[most] * (150 // most), 150 % most]  # no refusal: the limit is known


def test_nouls_a_server_that_takes_more_than_64_questions_gets_them_in_one_request(tracker: UsageTracker) -> None:
    clf, requests = make_classifier(tracker, noul(0.5))

    result = clf.nouls("state", {f"n{i}": f"Statement number {i}." for i in range(114)}, op="match")

    assert (len(result), len(requests)) == (114, 1)


def test_nouls_any_other_refusal_is_raised_without_a_split(tracker: UsageTracker) -> None:
    clf, requests = make_classifier(tracker, httpx.Response(400, json={"error": "unknown model"}), noul(0.5))

    with pytest.raises(ModelError, match="unknown model"):
        clf.nouls("state", {f"n{i}": f"Statement number {i}." for i in range(100)})

    assert len(requests) == 1


@pytest.mark.parametrize("count", [1, 5])
def test_nouls_when_every_size_is_refused_then_raises_once_a_batch_cannot_be_halved(tracker: UsageTracker, count: int) -> None:
    clf, requests = make_classifier(tracker, httpx.Response(400, json={"error": TOO_MANY}))

    with pytest.raises(ModelError, match="must contain"):
        clf.nouls("state", {f"n{i}": f"Statement number {i}." for i in range(count)})

    assert len(requests) <= count


def test_answers_without_usage_count_as_missing(tracker: UsageTracker) -> None:
    clf, _ = make_classifier(tracker, answered({"a": {"type": "noul", "noul": 0.5}}, usage=None))

    clf.nouls("state", {"a": "A statement."})

    classifier = tracker.snapshot().classifier
    assert (classifier.calls, classifier.missing) == (1, 1)


def test_answers_missing_a_question_raise(tracker: UsageTracker) -> None:
    clf, _ = make_classifier(tracker, answered({"a": {"type": "noul", "noul": 0.5}}))

    with pytest.raises(ModelError):
        clf.nouls("state", {"a": "First statement.", "b": "Second statement."})


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<!doctype html><html><body>OpenRouter</body></html>"),
        answered(["a"]),
        httpx.Response(200, json={"error": {"message": "unknown model"}}),
        httpx.Response(200, json=[{"a": {"type": "noul", "noul": 0.5}}]),
    ],
    ids=["html-page", "answers-list", "no-answers", "top-level-list"],
)
def test_answers_that_are_not_a_dict_raise(tracker: UsageTracker, response: httpx.Response) -> None:
    clf, _ = make_classifier(tracker, response)

    with pytest.raises(ModelError):
        clf.nouls("state", {"a": "A statement."})


@pytest.mark.parametrize(
    "answer",
    [{"type": "noul"}, {"type": "noul", "noul": "likely"}, {"type": "noul", "noul": None}, "yes", None],
    ids=["missing", "not-a-number", "null", "string", "none"],
)
def test_a_malformed_noul_answer_raises(tracker: UsageTracker, answer: Any) -> None:
    clf, _ = make_classifier(tracker, always(answer))

    with pytest.raises(ModelError, match="malformed noul"):
        clf.nouls("state", {"a": "A statement."})


@pytest.mark.parametrize("server_confidence", [None, "high", 0.01], ids=["absent", "text", "contradicting"])
def test_the_server_confidence_is_ignored_and_computed_from_the_probabilities(
    tracker: UsageTracker, server_confidence: Any
) -> None:
    answer: dict[str, Any] = {"choice": "Here", "probabilities": {"Here": 0.9, "science": 0.1}}
    if server_confidence is not None:
        answer["confidence"] = server_confidence
    clf, _ = make_classifier(tracker, always(answer))

    parsed = clf.choice("state", "Where does it belong?", ROUTE_OPTIONS)

    assert parsed.choice == "Here"
    assert parsed.confidence == pytest.approx((0.9 - 1 / 3) / (1 - 1 / 3))


@pytest.mark.parametrize(
    "answer",
    [
        {"choice": "Here", "confidence": 0.9},
        {"probabilities": {"Here": 0.9}, "confidence": 0.9},
        {"choice": "Here", "probabilities": [0.9, 0.1], "confidence": 0.9},
        {"choice": "Here", "probabilities": {"Here": "most"}, "confidence": 0.9},
        {"choice": "Here", "probabilities": {}, "confidence": 0.9},
        "Here",
    ],
    ids=[
        "no-probabilities",
        "no-choice",
        "list-probabilities",
        "text-probability",
        "empty-probabilities",
        "string",
    ],
)
def test_a_malformed_choice_answer_raises(tracker: UsageTracker, answer: Any) -> None:
    clf, _ = make_classifier(tracker, always(answer))

    with pytest.raises(ModelError, match="malformed choice"):
        clf.choice("state", "Where does it belong?", ROUTE_OPTIONS)


@pytest.mark.parametrize(
    "failure",
    [httpx.Response(503, text="busy"), httpx.ReadTimeout("timed out")],
    ids=["5xx", "timeout"],
)
def test_ask_when_the_request_fails_then_raises_after_one_attempt(tracker: UsageTracker, failure: Reply) -> None:
    # ARRANGE
    clf, requests = make_classifier(tracker, failure, noul(0.5))

    # ACT
    with pytest.raises(ModelError):
        clf.nouls("state", {"a": "A statement."})

    # ASSERT
    assert len(requests) == 1  # no retry: the caller falls back to the LLM


def test_ask_when_attempts_is_three_then_retries_a_5xx_until_the_third_try_succeeds(tracker: UsageTracker) -> None:
    # ARRANGE
    busy = httpx.Response(503, text="busy")
    clf, requests = make_classifier(tracker, busy, busy, noul(0.5), attempts=3)

    # ACT
    result = clf.nouls("state", {"a": "A statement."})

    # ASSERT
    assert (result, len(requests)) == ({"a": 0.5}, 3)


def test_probe_asks_one_noul_and_returns_its_probability(tracker: UsageTracker) -> None:
    # ARRANGE
    clf, requests = make_classifier(tracker, answered({"q": {"type": "noul", "noul": 0.9}}))

    # ACT
    answer = probe(clf)

    # ASSERT
    assert answer == 0.9 and len(requests) == 1 and tracker.snapshot().by_model["classifier:" + MODEL].calls == 1


def test_nouls_a_server_whose_context_a_batch_exceeds_gets_it_in_halves(tracker: UsageTracker) -> None:
    # characters are only a guess at tokens: Ollama answers 500 "Context size has been exceeded" for a batch too long
    def reply(request: httpx.Request) -> httpx.Response:
        questions = json.loads(request.content)["questions"]
        if len(questions) > 2:
            return httpx.Response(500, json={"error": "Context size has been exceeded."})
        return answered({k: {"type": "noul", "noul": 0.5} for k in questions})

    questions = {f"n{i}": f"Statement number {i}." for i in range(5)}
    clf, requests = make_classifier(tracker, reply)

    assert clf.nouls("state", questions, op="match") == {f"n{i}": 0.5 for i in range(5)}
    assert max(len(json.loads(r.content)["questions"]) for r in requests if json.loads(r.content)["questions"]) >= 1


def test_nouls_a_single_question_that_exceeds_the_context_still_raises(tracker: UsageTracker) -> None:
    clf, _ = make_classifier(tracker, always_response(httpx.Response(500, json={"error": "Context size has been exceeded."})))

    with pytest.raises(ModelError):
        clf.nouls("state", {"n0": "One statement."}, op="match")


def always_response(response: httpx.Response) -> Handler:
    return lambda request: response
