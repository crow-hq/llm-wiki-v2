# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""OrcaRouter as a provider of both models: its key, its requests, what setup and the settings do with it. No network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from llmw2 import cli
from llmw2.config import CLASSIFIER_PROVIDERS, PROVIDERS, ROUTERS, ClassifierConfig, LLMConfig, WikiConfig, missing_keys
from llmw2.errors import ConfigError, InputError, ModelError, SpendingCap
from llmw2.models.classifier import Classifier
from llmw2.models.client import HttpModel, reported_cost
from llmw2.models.llm import LLM, live_models
from llmw2.models.usage import UsageTracker
from llmw2.settings import Settings
from llmw2.wiki import Wiki
from tests.wiki.conftest import FakeClassifier, FakeLLM

HOME = "https://api.orcarouter.ai/v1"
ORCA, OPEN = "sk-orca-0123456789abcd", "sk-or-0123456789abcdef"
COST_HEADER = "X-OrcaRouter-Include-Cost"


@pytest.fixture(autouse=True)
def alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(HttpModel, "backoff", 0)
    monkeypatch.setenv("OKF_CONFIG", str(tmp_path / "config.json"))


def env(**more: str) -> dict[str, str]:
    return {"OKF_BUNDLE": "wiki", **more}


def settings(tmp_path: Path, **more: str) -> Settings:
    return Settings({"OKF_CONFIG": str(tmp_path / "config.json"), **more})


def serve(*replies: httpx.Response) -> tuple[httpx.Client, list[httpx.Request]]:
    """A client over a mock transport: one reply per request, the last one repeating."""
    queue, requests = list(replies), []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(reply.status_code, content=reply.content)

    return httpx.Client(transport=httpx.MockTransport(handle)), requests


def reply(text: str = "ok", **more: Any) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}], **more})


def writer(tracker: UsageTracker, *replies: httpx.Response, **cfg: Any) -> tuple[LLM, list[httpx.Request]]:
    client, requests = serve(*replies)
    return LLM(LLMConfig(**{"provider": "orcarouter", "api_key": ORCA, **cfg}), tracker, client=client), requests


# -- config and keys ------------------------------------------------------------------


def test_the_provider_alone_gives_its_address_its_default_model_and_its_variable() -> None:
    cfg = WikiConfig.from_env(env(OKF_LLM_PROVIDER="orcarouter", ORCAROUTER_API_KEY=ORCA))

    assert (cfg.llm.provider, cfg.llm.base_url, cfg.llm.api_key) == ("orcarouter", HOME, ORCA)
    assert cfg.llm.model == PROVIDERS["openrouter"].models[0]  # the writer the thresholds are calibrated with, on either router
    assert "orcarouter/auto" in PROVIDERS["orcarouter"].models
    assert cfg.effective_read_chars == 100_000


def test_okf_llm_api_key_wins_over_the_variable_of_the_provider() -> None:
    cfg = WikiConfig.from_env(env(OKF_LLM_PROVIDER="orcarouter", ORCAROUTER_API_KEY=ORCA, OKF_LLM_API_KEY="explicit-key"))

    assert cfg.llm.api_key == "explicit-key"


@pytest.mark.parametrize("variable", ["ORCAROUTER_API_KEY", "OKF_LLM_API_KEY"])
def test_one_key_serves_both_models_on_the_router(variable: str) -> None:
    both = {"OKF_LLM_PROVIDER": "orcarouter", "OKF_CLASSIFIER_PROVIDER": "orcarouter"}

    cfg = WikiConfig.from_env(env(**both, **{variable: ORCA}))

    assert (cfg.classifier.api_key, cfg.classifier.base_url, cfg.classifier.model) == (ORCA, HOME, "typesafe/jev-1.13")
    assert missing_keys(cfg) == []
    assert cfg.crow == WikiConfig(bundle=Path("wiki")).crow  # Jev's thresholds, as on OpenRouter


def test_the_routers_are_the_providers_that_run_both_models_with_a_key() -> None:
    assert ROUTERS == ("openrouter", "orcarouter")
    assert all(PROVIDERS[name].base_url == CLASSIFIER_PROVIDERS[name].base_url for name in ROUTERS)


@pytest.mark.parametrize(
    "chosen",
    [
        {"OKF_LLM_PROVIDER": "orcarouter"},
        {"OKF_LLM_PROVIDER": "orcarouter", "OKF_CLASSIFIER_PROVIDER": "typesafe"},
        {"OKF_LLM_PROVIDER": "orcarouter", "OKF_CLASSIFIER_PROVIDER": "custom", "OKF_CLASSIFIER_BASE_URL": "http://laya.lan/v1"},
        {"OKF_LLM_PROVIDER": "orcarouter", "OKF_CLASSIFIER_PROVIDER": "orcarouter", "OKF_CLASSIFIER_BASE_URL": "http://x.lan/v1"},
        {"OKF_LLM_PROVIDER": "orcarouter", "OKF_CLASSIFIER_PROVIDER": "orcarouter", "OKF_LLM_BASE_URL": "http://gateway.lan/v1"},
    ],
    ids=["openrouter", "typesafe", "custom", "orcarouter-elsewhere", "writer-elsewhere"],
)
def test_the_writers_key_never_reaches_another_provider_or_address(chosen: dict[str, str]) -> None:
    cfg = WikiConfig.from_env(env(**chosen, OKF_LLM_API_KEY=ORCA))

    assert cfg.llm.api_key == ORCA and cfg.classifier.api_key == ""


def test_an_openrouter_key_never_reaches_orcarouter_nor_the_other_way_round(tmp_path: Path) -> None:
    file = settings(tmp_path)
    file.save({"api_key": OPEN})

    cfg = file.save({"provider": "orcarouter", "api_key": ORCA})
    assert (cfg.llm.api_key, cfg.classifier.provider, cfg.classifier.api_key) == (ORCA, "openrouter", OPEN)

    cfg = file.save({"classifier_provider": "orcarouter"})
    assert (cfg.llm.api_key, cfg.classifier.api_key) == (ORCA, ORCA)

    cfg = file.save({"provider": "openrouter"})  # and back, each with the key it had
    assert (cfg.llm.api_key, cfg.classifier.provider, cfg.classifier.api_key) == (OPEN, "orcarouter", ORCA)
    memory = file.view()["memory"]
    assert memory["llm"]["orcarouter"]["api_key"] == "…abcd" and memory["llm"]["openrouter"]["api_key"] == "…cdef"


def test_a_key_saved_for_the_classifier_serves_the_writer_when_it_moves_there(tmp_path: Path) -> None:
    file = settings(tmp_path)
    file.save({"provider": "ollama", "classifier_provider": "orcarouter", "classifier_api_key": ORCA})

    assert file.save({"provider": "orcarouter"}).llm.api_key == ORCA


# -- CROW without a classifier ---------------------------------------------------------


def test_crow_with_no_key_for_its_classifier_is_refused_and_says_the_router_can_run_it(tmp_path: Path) -> None:
    with pytest.raises(InputError) as e:
        settings(tmp_path).save({"provider": "orcarouter", "api_key": ORCA})

    assert "classifier on OpenRouter" in str(e.value)
    assert "choose OrcaRouter there (OKF_CLASSIFIER_PROVIDER=orcarouter)" in str(e.value)
    assert not (tmp_path / "config.json").exists()


@pytest.mark.parametrize(
    "more",
    [
        {"OKF_CLASSIFIER_PROVIDER": "orcarouter", "OKF_LLM_BASE_URL": "http://gateway.lan/v1"},
        {"OKF_CLASSIFIER_PROVIDER": "orcarouter", "OKF_CLASSIFIER_BASE_URL": "http://gateway.lan/v1"},
        {"OKF_LLM_BASE_URL": "http://gateway.lan/v1"},
        {"OKF_CLASSIFIER_BASE_URL": "http://gateway.lan/v1"},
    ],
    ids=["writer-elsewhere", "classifier-elsewhere", "writer-elsewhere-classifier-on-openrouter", "openrouter-elsewhere"],
)
def test_the_router_is_not_suggested_when_its_key_would_not_serve_the_classifier(more: dict[str, str]) -> None:
    cfg = WikiConfig.from_env(env(OKF_LLM_PROVIDER="orcarouter", OKF_LLM_API_KEY=ORCA, **more))

    (problem,) = missing_keys(cfg)

    assert "serves it too" not in problem


def test_a_missing_key_for_both_models_is_asked_once() -> None:
    cfg = WikiConfig.from_env(env(OKF_LLM_PROVIDER="orcarouter", OKF_CLASSIFIER_PROVIDER="orcarouter"))

    (problem,) = missing_keys(cfg)

    assert problem.startswith("OrcaRouter needs an API key (it serves the CROW classifier too)")


# -- requests -------------------------------------------------------------------------


def test_the_writer_asks_for_the_cost_and_for_no_thinking(tracker: UsageTracker) -> None:
    llm, requests = writer(tracker, reply())

    llm.complete("s", "u", max_tokens=50)

    body = json.loads(requests[0].content)
    assert str(requests[0].url) == f"{HOME}/chat/completions"
    assert requests[0].headers["Authorization"] == f"Bearer {ORCA}" and requests[0].headers[COST_HEADER] == "true"
    assert (body["reasoning_effort"], body["max_tokens"]) == ("none", 50)
    assert "reasoning" not in body and "provider" not in body


def test_a_model_that_must_think_is_asked_for_the_least(tracker: UsageTracker) -> None:
    refused = httpx.Response(400, json={"error": {"message": "reasoning_effort 'none' is not supported"}})
    llm, requests = writer(tracker, refused, reply())

    assert llm.complete("s", "u") == "ok"

    assert [json.loads(r.content)["reasoning_effort"] for r in requests] == ["none", "low"]


def test_thinking_turned_on_sends_no_switch(tracker: UsageTracker) -> None:
    llm, requests = writer(tracker, reply(), reasoning=True)

    llm.complete("s", "u")

    assert "reasoning_effort" not in json.loads(requests[0].content)


def test_the_classifier_asks_for_the_cost_too_and_counts_it(tracker: UsageTracker) -> None:
    usage = {"input_tokens": 80, "output_tokens": 0, "cost_usd": 0.0004}
    client, requests = serve(httpx.Response(200, json={"answers": {"q": {"noul": 0.9}}, "usage": usage}))
    jev = Classifier(ClassifierConfig(provider="orcarouter", api_key=ORCA), tracker, client=client)

    assert jev.nouls("a note", {"q": "It is a note."}) == {"q": 0.9}

    assert str(requests[0].url) == f"{HOME}/systemone" and requests[0].headers[COST_HEADER] == "true"
    assert tracker.spent() == pytest.approx(0.0004)


@pytest.mark.parametrize("provider", [name for name in PROVIDERS if name != "orcarouter"])
def test_no_other_provider_gets_the_header(tracker: UsageTracker, provider: str) -> None:
    client, requests = serve(reply())
    LLM(LLMConfig(provider=provider, base_url="http://llm.test/v1", model="m", api_key="k"), tracker, client=client).complete("s", "u")

    assert COST_HEADER not in requests[0].headers


def test_a_refused_key_is_not_repeated_in_the_error(tracker: UsageTracker) -> None:
    llm, _ = writer(tracker, httpx.Response(401, text=f"invalid key {ORCA}"))

    with pytest.raises(ModelError) as e:
        llm.complete("s", "u")

    assert e.value.status == 401 and ORCA not in str(e.value)


# -- what is counted ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("usage", "cost"),
    [({"cost_usd": 0.002}, 0.002), ({"cost_usd": 0}, 0.0), ({"cost_usd": "x"}, None), ({"cost": 0.1, "cost_usd": 0.2}, 0.1), ({}, None)],
)
def test_the_cost_is_read_under_either_name(usage: dict[str, Any], cost: float | None) -> None:
    assert reported_cost(usage) == cost


def test_the_spending_cap_counts_what_orcarouter_reports(tracker: UsageTracker) -> None:
    llm, requests = writer(tracker, reply(usage={"prompt_tokens": 10, "completion_tokens": 2, "cost_usd": 0.02}))

    with tracker.limit(0.01):
        llm.complete("s", "u")
        with pytest.raises(SpendingCap):
            llm.complete("s", "u")

    assert len(requests) == 1


def test_auto_is_one_line_of_by_model_whatever_answers_and_the_log_says_which_did(tmp_path: Path) -> None:
    tracker = UsageTracker(tmp_path / "usage.jsonl")
    usage = {"prompt_tokens": 10, "completion_tokens": 2}
    answers = [reply(model=name, usage=usage) for name in ("deepseek-v4.1-flash", "gpt-6-luna")]
    llm, _ = writer(tracker, *answers, reply(usage=usage), model="orcarouter/auto")

    with tracker.span() as report:
        for _ in range(3):
            llm.complete("s", "u")

    assert {name: used.calls for name, used in report.by_model.items()} == {"llm:orcarouter/auto": 3}
    lines = [json.loads(line) for line in (tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [line["model"] for line in lines] == ["orcarouter/auto"] * 3
    assert [line.get("answered_by") for line in lines] == ["deepseek-v4.1-flash", "gpt-6-luna", None]


@pytest.mark.parametrize("named", ["deepseek/deepseek-v4.1-flash", "deepseek-v4.1-flash"])
def test_the_log_does_not_repeat_the_model_that_was_asked_for(tmp_path: Path, named: str) -> None:
    llm, _ = writer(UsageTracker(tmp_path / "usage.jsonl"), reply(model=named))

    llm.complete("s", "u")

    assert "answered_by" not in json.loads((tmp_path / "usage.jsonl").read_text(encoding="utf-8"))


def test_the_list_of_another_provider_is_as_it_gives_it() -> None:
    client, _ = serve(httpx.Response(200, json={"data": [{"id": "claude", "supported_endpoint_types": ["anthropic"]}]}))

    assert live_models(LLMConfig(provider="custom", base_url="http://gateway.lan/v1", model="m"), client) == ["claude"]


def test_the_list_of_models_leaves_out_those_that_do_not_chat() -> None:
    served = {
        "deepseek/deepseek-v4.1-flash": ["openai", "openai-response"], "orcarouter/auto": ["openai"], "said/nothing": None,
        "said/none": [],
        "typesafe/jev-1.13": ["systemone"], "openai/text-embedding-3-small": ["embeddings"], "google/imagen": ["image-generation"],
    }
    data = [{"id": name, "supported_endpoint_types": kinds} for name, kinds in served.items()] + [{"id": "older/server"}]
    client, _ = serve(httpx.Response(200, json={"data": data}))

    models = live_models(LLMConfig(provider="orcarouter", api_key=ORCA), client)

    assert models == ["deepseek/deepseek-v4.1-flash", "orcarouter/auto", "said/nothing", "older/server"]


# -- setup ----------------------------------------------------------------------------


class Setup:
    """`llmwiki2 setup` with its questions answered by a script."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, path: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
        self.path, self.asked, self.keys = path, [], []
        self.replies: list[str] = []
        self.probed: list[WikiConfig] = []
        monkeypatch.setenv("OKF_CONFIG", str(path))
        for name in ("ORCAROUTER_API_KEY", "OPENROUTER_API_KEY", "OKF_LLM_PROVIDER", "OKF_CLASSIFIER_PROVIDER", "OKF_MODE"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(cli, "prompt", lambda q: self.asked.append(q) or self.replies.pop(0))
        monkeypatch.setattr(cli, "secret", lambda q: self.asked.append(q) or self.keys.pop(0))
        monkeypatch.setattr(cli, "build_wiki", lambda cfg: Wiki(cfg, llm=llm, classifier=classifier))
        monkeypatch.setattr(cli, "build_classifier", lambda cfg: self.probed.append(cfg) or classifier)
        monkeypatch.setattr(cli, "probe_classifier", lambda c: 0.9)
        llm.add("settings/probe", "OK")

    def run(self, *replies: str, keys: tuple[str, ...]) -> int:
        self.replies, self.keys = list(replies), list(keys)
        return cli.main(["setup"])

    def saved(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def offered(self) -> bool:
        return any("runs on OrcaRouter too" in q for q in self.asked)


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, llm: FakeLLM, classifier: FakeClassifier) -> Setup:
    return Setup(monkeypatch, tmp_path / "config.json", llm, classifier)


def test_setup_offers_the_classifier_on_the_same_key_and_tests_both(setup: Setup) -> None:
    assert setup.run("", "orcarouter", "", "", keys=(ORCA,)) == 0

    assert setup.offered()
    assert setup.saved() == {
        "llm": {"provider": "orcarouter", "api_key": ORCA, "model": "deepseek/deepseek-v4.1-flash"},
        "classifier": {"provider": "orcarouter"},
    }
    assert [cfg.classifier.api_key for cfg in setup.probed] == [ORCA]


def test_setup_when_the_offer_is_declined_asks_for_the_classifiers_own_key(setup: Setup) -> None:
    assert setup.run("", "orcarouter", "", "n", keys=(ORCA, OPEN)) == 0

    assert setup.saved()["classifier"] == {"api_key": OPEN} and setup.probed == []


def test_setup_with_no_classifier_at_all_says_it_is_classic(setup: Setup, capsys: pytest.CaptureFixture[str]) -> None:
    assert setup.run("", "orcarouter", "", "no", keys=(ORCA, "")) == 0

    assert setup.saved()["mode"] == "classic" and "Classic mode" in capsys.readouterr().out


def test_setup_leaves_a_classifier_that_has_its_key_where_it_is(setup: Setup, tmp_path: Path) -> None:
    settings(tmp_path).save({"api_key": OPEN})

    assert setup.run("", "orcarouter", "", keys=(ORCA,)) == 0

    assert not setup.offered() and "classifier" not in setup.saved()
    assert settings(tmp_path).config().classifier.api_key == OPEN


def test_setup_does_not_offer_what_the_environment_fixes(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OKF_CLASSIFIER_PROVIDER", "openrouter")

    assert setup.run("", "orcarouter", "", keys=(ORCA, OPEN)) == 0

    assert not setup.offered()


def test_setup_asks_before_saving_a_classifier_that_does_not_answer(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(classifier: object) -> float:
        raise ModelError("classifier 503")

    monkeypatch.setattr(cli, "probe_classifier", down)

    assert setup.run("", "orcarouter", "", "", "n", keys=(ORCA,)) == 1

    assert not setup.path.exists()


@pytest.mark.parametrize("save", ["y", "n"])
def test_setup_when_the_router_refuses_the_key_for_the_classifier_asks_whether_to_save(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, save: str
) -> None:
    def refused(classifier: object) -> float:
        raise ConfigError("refused its key (403)")

    monkeypatch.setattr(cli, "probe_classifier", refused)

    assert setup.run("", "orcarouter", "", "", save, keys=(ORCA,)) == (0 if save == "y" else 1)

    assert setup.path.exists() == (save == "y")


@pytest.mark.parametrize("provider", ["openrouter", "orcarouter"])
@pytest.mark.parametrize("variable", ["OKF_LLM_BASE_URL", "OKF_CLASSIFIER_BASE_URL"])
def test_setup_does_not_offer_a_router_whose_key_would_not_serve_the_classifier(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, provider: str, variable: str
) -> None:
    monkeypatch.setenv(variable, "http://gateway.lan/v1")

    assert setup.run("", provider, "", keys=(ORCA, "")) == 0

    assert not any("Use it there?" in q for q in setup.asked)
    assert setup.saved()["mode"] == "classic" and setup.probed == []


def test_setup_hybrid_takes_orcarouter_for_the_classifier(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "connect", lambda bundle: None)

    assert setup.run("2", "2", "4", keys=(ORCA,)) == 0

    assert setup.saved()["classifier"] == {"provider": "orcarouter", "api_key": ORCA}
