# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A setting nobody knows is said, not dropped in silence; `Wiki.from_env` takes the objects `Wiki` takes."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import warnings
from dataclasses import replace
from pathlib import Path

import pytest

from llmw2 import Wiki, WikiConfig
from llmw2.agents.steps import CLASSIC


def test_an_unknown_setting_is_said(bundle: Path) -> None:
    with pytest.warns(UserWarning, match="unknown setting, ignored: mispelt"):
        WikiConfig(bundle=bundle, mispelt=1)
    with pytest.warns(UserWarning, match="mispelt"):
        WikiConfig.from_env({}, bundle=bundle, mispelt=1)


def test_an_unknown_setting_of_a_section_is_said(bundle: Path) -> None:
    with pytest.warns(UserWarning, match=r"unknown setting, ignored: llm\.modle, crow\.cardz"):
        WikiConfig(bundle=bundle, llm={"modle": "x"}, crow={"cardz": "all"})


def test_known_settings_say_nothing(bundle: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        WikiConfig(**WikiConfig(bundle=bundle).model_dump())


def test_from_env_runs_the_steps_given(bundle: Path) -> None:
    mine = replace(CLASSIC, name="mine")
    wiki = Wiki.from_env(bundle=bundle, mode="classic", steps=mine, author="ada", llm={"api_key": "fake"})

    assert wiki.steps is mine and wiki.author == "ada"
    wiki.close()
