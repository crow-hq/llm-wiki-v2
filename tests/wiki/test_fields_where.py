# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`fields` of `remember`, over MCP too, and `where` of `GET /search`: one memory for several projects."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient

from llmw2.server import create_app
from tests.wiki.test_remember import make
from tests.wiki.test_search_pending import paths, seeded

pytest.importorskip("mcp")

from llmw2.memory import Memory


def test_remember_over_mcp_keeps_fields_that_where_finds(bundle: Path) -> None:
    wiki = seeded(bundle)
    wiki.cfg.mcp = True
    memory = Memory(lambda: wiki)

    async def remember(text: str, **more: object) -> str:
        result = await memory.server.call_tool("remember", {"text": text, **more})
        return str((result.structured_content or {})["id"])

    ops = anyio.run(lambda: remember("quokka budget for ops", fields={"team": "ops"}))
    anyio.run(lambda: remember("quokka budget for legal"))
    assert paths(wiki, "quokka budget", where={"team": "ops"}) == [f"pending:{ops}"]
    assert len(paths(wiki, "quokka budget")) == 2
    wiki.close()


def test_get_search_takes_where(bundle: Path) -> None:
    wiki = seeded(bundle)
    ops = wiki.remember("quokka budget for ops", fields={"team": "ops", "year": "2026"})
    wiki.remember("quokka budget for legal", fields={"team": "legal"})
    with TestClient(create_app(wiki)) as client:
        def found(*where: str) -> list[str]:
            got = client.get("/search", params={"q": "quokka budget", "where": list(where)})
            return [h["path"] for h in got.json()["hits"]]

        assert found("team=ops") == found("team=ops", "year=2026") == [f"pending:{ops.id}"]
        assert found("team=ops", "year=1999") == []
        assert len(found()) == 2
        bad = client.get("/search", params={"q": "quokka", "where": "team"})
        assert bad.status_code in (400, 422) and "KEY=VALUE" in bad.text
    wiki.close()


@pytest.mark.parametrize("external", [False, True])
def test_the_same_text_with_other_fields_is_another_memory(bundle: Path, external: bool) -> None:
    wiki, _ = make(bundle)
    text = "topic: robots-1\nThe quokka server is restarted by hand."
    a, b = (wiki.remember(text, fields={"project": p, "year": 2026}, external=external) for p in ("atlas", "borea"))
    again = wiki.remember(text, fields={"year": 2026, "project": "borea"}, external=external)
    assert a.id != b.id == again.id  # a retry is the same text with the same fields, in any order
    assert a.wait(30)["note"] != b.wait(30)["note"]  # and once filed, a note for each
    for project in ("atlas", "borea"):
        (hit,) = wiki.search("quokka", where={"project": project})
        assert wiki.read_note(hit.path).frontmatter["fields"]["project"] == project
    wiki.close()


def test_a_where_no_note_meets_says_which_fields_there_are(bundle: Path) -> None:
    wiki = seeded(bundle)
    wiki.cfg.mcp = True
    assert wiki.search("whale", where={"project": "atlas"}).unmet == "No note has the field project. No note has any field."
    source = {"resource": "/orca"}
    wiki.store.write_note(wiki.store.load(), title="Orca", summary="s", body="orca whale", tags=[], fields={"team": "ops"}, source=source)
    wiki.remember("quokka budget", fields={"area": "sea"})
    said = "No note has the field project. Fields there are: team, area."
    assert wiki.search("whale", where={"project": "atlas", "team": "ops"}).unmet == said
    assert wiki.search("whale", where={"team": "Ops"}).unmet == "No note has team=Ops: a value is compared whole."
    assert wiki.search("zebra", where={"team": "ops"}).unmet == wiki.search("quokka", where={"area": "sea"}).unmet == ""
    assert wiki.search("zebra").unmet == ""

    memory = Memory(lambda: wiki)
    got = anyio.run(lambda: memory.server.call_tool("search", {"query": "whale", "where": {"project": "atlas"}}))
    assert got.structured_content == {"result": [], "message": said} and [c.text for c in got.content] == [said]
    with TestClient(create_app(wiki)) as client:
        assert client.get("/search", params={"q": "whale", "where": "project=atlas"}).json() == {"hits": [], "message": said}
        assert "message" not in client.get("/search", params={"q": "zebra", "where": "team=ops"}).json()
    wiki.close()


def test_the_same_text_with_no_fields_has_the_key_it_had(bundle: Path) -> None:
    wiki = seeded(bundle)
    first = wiki.remember("quokka budget")
    assert first.key.startswith("text:") and wiki.remember("quokka budget", fields={}).id == first.id
    assert wiki.remember("quokka budget", key="budget", fields={"team": "ops"}).key == "budget"
    wiki.close()


def test_the_fields_of_a_text_kept_before_with_none_are_not_lost(bundle: Path) -> None:
    wiki, _ = make(bundle)
    text = "topic: robots-1\nThe quokka server is restarted by hand."
    wiki.remember(text).wait(30)
    wiki.remember(text, fields={"project": "atlas"}).wait(30)
    assert wiki.search("quokka", where={"project": "atlas"})
    wiki.close()
