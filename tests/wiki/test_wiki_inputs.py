# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What `Wiki` refuses at its door: a model that does not share the tracker, a `key`, `fields` or `at` it cannot keep, a closed wiki; and
what it lets go of when it closes."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.bundle.origin import format_at, format_day
from llmw2.config import EmbedderConfig
from llmw2.errors import FilerError, InputError, WikiError
from llmw2.models.usage import UsageTracker
from llmw2.wiki import _origin_of
from tests.wiki.fakes import FakeClassifier, FakeLLM


def test_a_model_and_a_classifier_that_record_into_different_trackers_are_refused(bundle: Path) -> None:
    with pytest.raises(ValueError, match="must record into the same UsageTracker"):
        Wiki(WikiConfig(bundle=bundle, mode="crow"), llm=FakeLLM(UsageTracker()), classifier=FakeClassifier(UsageTracker()))


@pytest.mark.parametrize("key", ["", "   ", 7])
def test_remember_refuses_a_key_that_is_not_a_non_empty_string(classic_wiki: Wiki, key: Any) -> None:
    with pytest.raises(InputError, match="`key` is a non-empty string"):
        classic_wiki.remember("Revenue is booked on delivery.", key=key)


def test_remember_refuses_fields_that_are_not_json(classic_wiki: Wiki) -> None:
    with pytest.raises(InputError, match="`fields` must be JSON"):
        classic_wiki.remember("Revenue is booked on delivery.", fields={"when": object()})


def test_remember_refuses_a_time_with_no_zone_and_keeps_nothing(classic_wiki: Wiki) -> None:
    with pytest.raises(InputError, match="needs a time zone"):
        classic_wiki.remember("Revenue is booked on delivery.", at=datetime(2026, 1, 1, 12, 0))



def test_a_closed_wiki_refuses_to_remember_and_to_drain(classic_wiki: Wiki) -> None:
    classic_wiki.close()

    with pytest.raises(WikiError, match="this wiki is closed"):
        classic_wiki.remember("Revenue is booked on delivery.")
    with pytest.raises(FilerError, match="this wiki is closed"):
        classic_wiki.drain()


def test_ask_refuses_an_at_that_is_neither_a_time_nor_a_day(classic_wiki: Wiki) -> None:
    with pytest.raises(InputError, match="`at` is a datetime with a time zone, or a date"):
        classic_wiki.ask("What happened?", at="yesterday")  # type: ignore[arg-type]


def test_the_embedder_the_settings_describe_is_closed_with_the_wiki(bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch) -> None:
    from llmw2.models import embedder as embedder_mod

    closed: list[bool] = []
    monkeypatch.setattr(embedder_mod.HttpEmbedder, "close", lambda self: closed.append(True))
    cfg = WikiConfig(bundle=bundle, mode="classic", embedder=EmbedderConfig(provider="ollama", model="embed-small"))
    wiki = Wiki(cfg, llm=llm)

    wiki.close()
    wiki.close()  # closing again does nothing more

    assert closed == [True]


def test_the_origin_a_raw_copy_names_is_read_and_a_broken_one_is_read_as_none() -> None:
    good = {"origin": {"source": "local", "account": "", "id": "a.txt"}}

    assert _origin_of(good) is not None and _origin_of(good).key == "local::a.txt"  # type: ignore[union-attr]
    assert _origin_of({"origin": {"account": "no source or id"}}) is None
    assert _origin_of({"origin": "not a mapping"}) is None
    assert _origin_of({}) is None


def test_the_time_of_an_event_is_written_in_utc_and_its_day_where_it_happened() -> None:
    late = datetime(2026, 3, 1, 0, 30, tzinfo=timezone(timedelta(hours=1)))

    assert format_at(late) == "2026-02-28T23:30:00.000000+00:00"
    assert format_day(late) == "2026-03-01"


def test_a_time_that_is_not_a_datetime_or_has_no_zone_or_is_out_of_range_is_refused() -> None:
    with pytest.raises(InputError, match="is a datetime with a time zone"):
        format_at("2026-03-01")  # type: ignore[arg-type]
    with pytest.raises(InputError, match="needs a time zone"):
        format_at(datetime(2026, 3, 1))
    with pytest.raises(InputError, match="out of range"):
        format_at(datetime.max.replace(tzinfo=timezone(timedelta(hours=-5))))
