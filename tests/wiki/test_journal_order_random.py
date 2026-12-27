# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Versions of two keys given at random without waiting, with fixed seeds: the last one of each key stands."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import random
from pathlib import Path

import pytest

from tests.wiki.test_journal_order import in_force, quick  # noqa: F401
from tests.wiki.test_remember import make


@pytest.mark.parametrize("seed", range(8))
def test_versions_given_at_random_without_waiting_leave_the_last_of_each_key(bundle: Path, seed: int) -> None:
    rng = random.Random(seed)
    w, _ = make(bundle)
    last: dict[str, str] = {}
    for _ in range(14):
        key = rng.choice(("anchor", "rope"))
        last[key] = f"topic: {key}-1\nThe {key} budget is code-{rng.randint(1, 3)}."
        w.remember(last[key], key=key)
        if rng.random() < 0.15:
            w.drain(30)
    w.drain(60)
    assert {k: in_force(w, k) for k in last} == last
    w.close()
