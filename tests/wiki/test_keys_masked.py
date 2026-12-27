# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A key whose form says what it is reaches neither the disk nor a model: masked in what comes in, and in what the memory's tools give.

The keys here are made up, and put together when the test runs: no scanner takes this file for a leak."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from llmw2 import Item, Wiki, import_notes
from llmw2.bundle.files import extract_text
from llmw2.bundle.keys import MASK, masked
from tests.wiki.test_memory import call, text
from tests.wiki.test_remember import make as remember_wiki

TAIL = "Zq7Lm3Vt9Hw2Rb5Nd8Kc1Yg4Pa6Xs0Jf"
AWS = "Mu" + "Wcd0Rn/LojVIdXeu5yfVIceWYDmiwxfM65xIfJ"
FAKE = "sk-" + TAIL
PRIVATE = f"-----BEGIN {'RSA PRIVATE'} KEY-----"
HOSTILE = ["a", "://a:", "curl ", "?token=", "-----BEGIN PRIVATE KEY-----", "sk-", "eyJaaaaaaaa.", "Bearer a.", "AKIA"]


@pytest.mark.parametrize(
    ("given", "left"),
    [
        (f"the key is {FAKE}, keep it", f"the key is sk-{MASK}, keep it"),
        (f"OPENAI_API_KEY={'sk-' + 'proj-'}{TAIL}_{TAIL}", f"OPENAI_API_KEY=sk-{MASK}"),
        (f"{'gh' + 'p_'}{TAIL}{TAIL[:4]}.", f"ghp_{MASK}."),
        (f"{'xox' + 'b-'}17653672481-19874698323-{TAIL}", f"xoxb-{MASK}"),
        (f"id {'AK' + 'IA'}JSUNWRJ2N0YEI3GP secret {AWS}", f"id AKIA{MASK} secret {MASK}"),
        (f"SG.{TAIL[:22]}.{TAIL}", f"SG.{MASK}"),
        (f"bot 71840{'23456'}:AA{TAIL}{TAIL[0]}", f"bot 7184023456:{MASK}"),
        (f"Authorization: Bearer {TAIL}", f"Authorization: Bearer {MASK}"),
        (f"token {'ey' + 'J'}hbGciOiJIUzI1NiJ9.{'ey' + 'J'}zdWIiOiIxMjM0In0.{TAIL}", f"token eyJ{MASK}"),
        ("postgres://anna:gatto-blu@db.example.org/shop", f"postgres://anna:{MASK}@db.example.org/shop"),
        ("curl -u anna:gatto-blu https://example.org", f"curl -u anna:{MASK} https://example.org"),
        (f"https://example.org/x?api_key={TAIL}&page=2", f"https://example.org/x?api_key={MASK}&page=2"),
        (f"{PRIVATE}\nMIIE{TAIL}\n-----END RSA PRIVATE KEY-----", f"{PRIVATE}{MASK}-----END RSA PRIVATE KEY-----"),
    ],
)
def test_a_key_is_masked_and_its_start_says_whose_it_was(given: str, left: str) -> None:
    assert masked(given) == left
    assert masked(left) == left


@pytest.mark.parametrize(
    "written",
    [
        "Install sk-learn-contrib-imbalanced-tools and hf_transfer.",
        "postgres://user:password@localhost, https://$USER:$TOKEN@git.example.org, redis://:<password>@host",
        "postgres://postgres:postgres@localhost/test",
        "Send `Authorization: Bearer <token>` or ?api_key=YOUR_API_KEY; the bearer of this letter signs here.",
        "commit 308391da82720e24e681feb0a9aa7cd1aa283596, note b7a9f1c2-5d4e-4f3a-9b8c-1d2e3f4a5b6c",
        "See [the form](https://lnks.example/l/eyJhbGciOiJIUzI1NiJ9.eyJidWxsZXRpbiI6MTB9.Zq7Lm3Vt9Hw2/s/64/br/91).",
        "the login is sunflower",  # the limit: plain words are not seen
        "mail me at anna@example.org at 10:30",
    ],
)
def test_what_is_no_key_stays(written: str) -> None:
    assert masked(written) == written


@pytest.mark.parametrize("piece", HOSTILE)
def test_a_hostile_text_is_read_in_linear_time(piece: str) -> None:
    start = time.perf_counter()
    masked(piece * (200_000 // len(piece)))
    assert time.perf_counter() - start < 5


def test_it_is_on_no_file_whatever_way_the_text_comes_in(bundle: Path, tmp_path: Path) -> None:
    said = f"topic: robots-1\nThe robot logs in with {FAKE} at bay 4."
    wiki, _ = remember_wiki(bundle)
    assert FAKE not in extract_text(said.encode(), "a.md")
    wiki.remember(said)
    wiki.drain(20)
    wiki.ingest(said.replace("robots-1", "robots-2"))
    wiki.ingest_file(said.replace("robots-1", "robots-3").encode(), "a.md")
    wiki.ingest_many([Item("b.md", text=said.replace("robots-1", "robots-4"))])
    (vault := tmp_path / "vault").mkdir()
    (vault / "Robot.md").write_text(f"---\nkey: {FAKE}\n---\n\n{said}", encoding="utf-8")
    import_notes(wiki, vault)
    kept = [p.read_bytes() for p in bundle.rglob("*") if p.is_file() and p.suffix != ".lock"]
    assert any(b"at bay 4" in data for data in kept)
    assert not any(TAIL.encode() in data for data in kept)
    assert FAKE in (vault / "Robot.md").read_text("utf-8")  # the folder is only read


def test_a_note_that_already_has_it_is_given_without(crow_wiki: Wiki) -> None:
    here = crow_wiki.store.load().find("/")
    crow_wiki.store.write_note(
        here, title="Dock", summary=f"Bay 4, {FAKE}", body=f"# Overview\n\nThe dock at bay 4 opens with {FAKE}.", tags=[],
        source={"resource": "/raw/s.md", "title": "S"},
    )
    for tool, given in (("read_note", {"path": "dock.md"}), ("search", {"query": "dock"})):
        got = call(crow_wiki, tool, given)
        said = text(got) + json.dumps(got.structured_content, ensure_ascii=False)
        assert "ay 4" in said and MASK in said and TAIL not in said and not got.is_error, tool
