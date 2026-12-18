# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The patterns that find links and code in a text give what they gave on every ordinary text, and cost time in proportion to its size."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import re
import time
from pathlib import Path

import pytest

from llmw2.agents import lexical, note_checks
from llmw2.bundle import check, tree

ROOT = Path(__file__).resolve().parents[2]
# the patterns as they were: quadratic on long runs of "[" or backticks
OLD = {
    "_LINK": (tree._LINK, re.compile(r"\[(?P<text>[^\]]*)\]\((?P<link>[^)\s]+)\)")),
    "_MD_LINK": (tree._MD_LINK, re.compile(r"\[(?P<text>[^\]]*)\]\((?P<link>[^)\s#:]+\.md(?:#[^)\s]*)?)\)")),
    "_WIKI_LINK": (tree._WIKI_LINK, re.compile(r"!?\[\[(?P<name>[^\]|]+)(?:\|(?P<label>[^\]]*))?\]\]")),
    "CODE": (
        tree.CODE,
        re.compile(
            r"^ {0,3}(?P<fence>`{3,}|~{3,}).*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)"
            r"|(?P<ticks>`+)(?!`)(?:[^\n]|\n(?!\s*\n))*?(?<!`)(?P=ticks)(?!`)",
            re.MULTILINE | re.DOTALL,
        ),
    ),
}

EDGE_CASES = [
    "",
    "plain words",
    "[a](b.md) and [c](d.md#part) and [e](https://x.org/y)",
    "[a [nested] bracket](x.md) then [b](y.md)",
    "[[Note]] and [[Note|label]] and ![[Image.png]] and [[a b#c]]",
    "[[open",
    "[open](",
    "[title](x.md \"a title\") and [t](y.md)",
    "`code` and ``two ` ticks`` and `unclosed",
    "```\nfence [a](b.md)\n```\nafter [c](d.md)",
    "~~~\ntilde fence\n~~~\n[a](b.md)",
    "````\nfour\n```\nstill inside\n````\nout",
    "```\nunclosed fence [a](b.md)\nto the end",
    "   ```py\nindented fence\n   ```",
    "`a\n\nb` is not one span, `c\nd` is",
    "text `[a](b.md)` code, [x `y` z](w.md), [[`n`]]",
    "- [Title](x.md) - text\n* [T2](y.md)",
    "[a](b.md)[c](d.md)[[e]][[f]]",
    f"[{'a long title ' * 35}](b.md)",
]


def corpus() -> list[str]:
    files = [*(ROOT / "src/llmw2/demo").rglob("*.md"), *(ROOT / "docs").rglob("*.md"), ROOT / "README.md"]
    return [f.read_text(encoding="utf-8") for f in files]


def matches(pattern: re.Pattern[str], text: str) -> list[tuple[int, int, dict[str, str | None]]]:
    return [(m.start(), m.end(), m.groupdict()) for m in pattern.finditer(text)]


@pytest.mark.parametrize("name", sorted(OLD))
def test_the_patterns_find_what_they_found_in_the_markdown_of_the_demo_the_docs_and_the_readme(name: str) -> None:
    new, old = OLD[name]
    texts = corpus()

    assert len(texts) > 100
    assert all(matches(new, t) == matches(old, t) for t in texts)


@pytest.mark.parametrize("name", sorted(OLD))
@pytest.mark.parametrize("text", EDGE_CASES)
def test_the_patterns_find_what_they_found_in_the_edge_cases(name: str, text: str) -> None:
    new, old = OLD[name]

    assert matches(new, text) == matches(old, text)


def test_a_note_with_many_code_spans_and_many_links_is_not_read_in_the_product_of_the_two() -> None:
    text = "`a` [x](y.md) " * 20_000

    started = time.process_time()
    out = tree.dead_links_to_text(text, "n.md", lambda path: False)

    assert out.count("y.md") == 20_000 and time.process_time() - started < 5


@pytest.mark.parametrize("unit", ["[", "`", "[[", "[a](x", "[a](x.md#", "](x.md#", "x`", " ", "~", "[[a|", "``a"])
@pytest.mark.parametrize("name", sorted(OLD))
def test_a_long_run_costs_time_in_proportion_to_its_size(name: str, unit: str) -> None:
    pattern = OLD[name][0]
    text = unit * (50_000 // len(unit))  # under a second of CPU; the old patterns take ten or more
    started = time.process_time()

    for start in ("", "\n", "x"):
        list(pattern.finditer(start + text))
        list(check._LINK.finditer(start + text))

    assert time.process_time() - started < 8


@pytest.mark.parametrize("unit", ["1-", "1.", " ", "\n", "a", "[ ", "."])
@pytest.mark.parametrize("pattern", [note_checks._CODE, note_checks._ELLIPSIS, lexical._ADDRESS], ids=["code", "ellipsis", "address"])
def test_the_patterns_that_read_a_source_cost_time_in_proportion_to_its_size(pattern: re.Pattern[str], unit: str) -> None:
    text = unit * (200_000 // len(unit))
    started = time.process_time()

    pattern.findall(text)

    assert time.process_time() - started < 10
