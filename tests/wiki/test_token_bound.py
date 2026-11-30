# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`token_bound`: never under the tokens that Granite 4.1, Gemma 4 and MiniCPM5 count (tokenizers rebuilt from their GGUF files by
`benchmarks/token_counts/count_tokens.py`, which wrote `data/token_counts.json`), over texts written for this test in 30 kinds of
language and data, and not much over it for the prose the answers read. A kind the bound does not cover is in KNOWN_LIMITS, and the test
says so when it is covered after all."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
import json
from pathlib import Path

import pytest

from llmw2.agents.tokens import token_bound

DATA = Path(__file__).parent / "data"
TEXTS = json.loads((DATA / "token_texts.json").read_text(encoding="utf-8"))
HOLDOUT_FILE = DATA / "token_texts_holdout.json"
HOLDOUT = json.loads(HOLDOUT_FILE.read_text(encoding="utf-8")) if HOLDOUT_FILE.exists() else {}
COUNTS = json.loads((DATA / "token_counts.json").read_text(encoding="utf-8"))
KNOWN_LIMITS: set[str] = set()  # kinds of text the bound does not cover (none)


def _sha256_lf(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_the_counts_are_of_the_texts_in_the_repository() -> None:
    """Otherwise run `benchmarks/token_counts/count_tokens.py` again."""
    digests = COUNTS["texts_sha256"]
    assert digests["token_texts.json"] == _sha256_lf(DATA / "token_texts.json")
    if HOLDOUT_FILE.exists():
        assert digests["token_texts_holdout.json"] == _sha256_lf(HOLDOUT_FILE)
    assert set(COUNTS["gguf_sha256"]) == {"granite", "gemma", "minicpm"}


@pytest.mark.parametrize("part", ["calibration", "check"])
@pytest.mark.parametrize("kind", sorted(TEXTS))
def test_the_bound_is_not_under_the_tokens_of_any_of_the_three_readers(kind: str, part: str) -> None:
    counted = COUNTS["counts"][kind][part]
    assert token_bound(TEXTS[kind][part]) >= max(counted.values()), (kind, counted)


@pytest.mark.parametrize("kind", sorted(HOLDOUT))
def test_the_bound_is_not_under_the_tokens_of_a_text_written_after_its_constants_were_chosen(kind: str) -> None:
    counted = COUNTS["holdout"][kind]
    bound = token_bound(HOLDOUT[kind])
    if kind in KNOWN_LIMITS:
        assert bound < max(counted.values()), f"{kind} is covered now: take it out of KNOWN_LIMITS"
    else:
        assert bound >= max(counted.values()), (kind, counted, bound)


@pytest.mark.parametrize("kind", ["en", "it", "fr", "de", "nl"])
def test_it_is_not_far_over_the_prose_the_answers_read(kind: str) -> None:
    for part in ("calibration", "check"):
        assert token_bound(TEXTS[kind][part]) <= 2.0 * max(COUNTS["counts"][kind][part].values())


def test_small_cases() -> None:
    assert token_bound("") == 0
    assert token_bound("hello") >= 1
    assert token_bound("a" * 4_000) >= 4_000 * 0.85 / 1.6  # no word of a thousand letters is a few tokens
    assert token_bound("x" * 2 + "\U0001f600" * 10) >= 40  # an emoji: up to four byte tokens
    assert token_bound("今日は" * 50) >= 150 * 1.5 * 0.9


def test_the_bound_adds_up_over_pieces_of_text() -> None:
    text = TEXTS["en"]["calibration"]
    assert token_bound(text + "\n\n" + text) >= token_bound(text) * 2 - 1
