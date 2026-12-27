# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`Hit.day` (event day only), `Hit.status` and MCP `read_note` day/status lines: from code, with no model call, reusing
`reading.note_day` and `arcs.status`. Fake models only."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig, cli
from llmw2.bundle.document import OKFDocument
from llmw2.bundle.tree import EXTERNAL_ORIGIN
from llmw2.search import Hit
from llmw2.server import create_app
from tests.wiki.fakes import FakeClassifier, FakeLLM


def write_raw_note(path: Path, fm: dict[str, Any], body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(OKFDocument(fm, body).serialize(), encoding="utf-8", newline="\n")


def test_hit_event_day_only_and_no_filing_day_fallback(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    wiki.store.create_folder(wiki.store.load(), "finance", "Finance notes.")
    folder = wiki.store.load().find("/finance")
    assert folder is not None

    # Event day in note frontmatter (00:30 at +02:00 is 2025-03-14 locally).
    with_event = wiki.store.write_note(
        folder,
        title="Quokka event policy",
        summary="Event dated note.",
        body="Quokka billing event rate is 4%.",
        tags=[],
        source={"resource": "/raw/20250314-100000-e.md", "event_day": "2025-03-14"},
    )
    # Only filing day (generated.at + raw path timestamp, no event_day / event_at) -> no day on the hit.
    with_filed_only = wiki.store.write_note(
        folder,
        title="Quokka filed policy",
        summary="Filed note only.",
        body="Quokka billing filed rate is 5%.",
        tags=[],
        source={"resource": "/raw/20261223-100000-f.md"},
    )
    # Neither event day nor filing day known -> same keys as before.
    undated_path = bundle / "finance" / "quokka-undated.md"
    write_raw_note(
        undated_path,
        {"type": "Note", "title": "Quokka undated policy", "description": "No dates at all."},
        "Quokka billing undated rate is 6%.\n",
    )
    wiki.store.write_index(wiki.store.load().find("/finance"))

    hits = {h.path: h for h in wiki.search("quokka billing", k=5)}

    assert hits[with_event.rel].day == "2025-03-14"
    assert hits[with_event.rel].status == ""
    assert hits[with_event.rel].to_dict()["day"] == "2025-03-14"
    assert "status" not in hits[with_event.rel].to_dict()

    filed_hit = hits[with_filed_only.rel]
    assert filed_hit.day == ""
    assert "day" not in filed_hit.to_dict()
    assert filed_hit.to_dict() == {
        "path": with_filed_only.rel,
        "title": "Quokka filed policy",
        "summary": "Filed note only.",
        "rank": filed_hit.rank,
    }

    undated_hit = hits["finance/quokka-undated.md"]
    assert undated_hit.day == "" and undated_hit.status == ""
    assert undated_hit.to_dict() == {
        "path": "finance/quokka-undated.md",
        "title": "Quokka undated policy",
        "summary": "No dates at all.",
        "rank": undated_hit.rank,
    }
    assert Hit("a.md", "A", "About a.", 1).to_dict() == {"path": "a.md", "title": "A", "summary": "About a.", "rank": 1}
    assert not llm.calls
    wiki.close()


def test_hit_status_superseded_amended_partly_superseded_and_excludes_checked_against(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    wiki.store.create_folder(wiki.store.load(), "finance", "Finance notes.")
    folder = wiki.store.load().find("/finance")
    assert folder is not None

    newer = wiki.store.write_note(
        folder,
        title="New capybara tariff",
        summary="Current tariff.",
        body="Capybara tariff is now 6%.",
        tags=[],
        source={"resource": "/raw/n.md", "event_day": "2025-04-01"},
    )
    superseded = wiki.store.write_note(
        folder,
        title="Old capybara tariff",
        summary="Replaced tariff.",
        body="Capybara tariff was 4%.",
        tags=[],
        source={"resource": "/raw/o.md", "event_day": "2024-02-01"},
    )
    amended = wiki.store.write_note(
        folder,
        title="Base capybara tariff",
        summary="Amended tariff.",
        body="Capybara tariff base rules.",
        tags=[],
        source={"resource": "/raw/b.md", "event_day": "2024-05-01"},
    )
    partly = wiki.store.write_note(
        folder,
        title="Merged capybara tariff",
        summary="Merged tariff.",
        body="Capybara tariff with merged source.",
        tags=[],
        source={"resource": "/raw/m.md", "event_day": "2024-06-01"},
    )
    checked = wiki.store.write_note(
        folder,
        title="Checked capybara tariff",
        summary="Checked only.",
        body="Capybara tariff checked against later docs.",
        tags=[],
        source={"resource": "/raw/c.md", "event_day": "2024-03-01"},
    )
    wiki.store.change_frontmatter(
        superseded,
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": newer.rel, "type": "replaces", "title": "New capybara tariff", "on": "2025-04-01"}])
        ),
    )
    wiki.store.change_frontmatter(
        newer,
        lambda fm: bool(
            fm.setdefault("changes", [{"note": superseded.rel, "type": "replaces", "title": "Old capybara tariff", "on": "2025-04-01"}])
        ),
    )
    wiki.store.change_frontmatter(
        amended,
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": newer.rel, "type": "amends", "title": "New capybara tariff", "on": "2025-04-01"}])
        ),
    )
    wiki.store.change_frontmatter(
        partly,
        lambda fm: bool(
            fm.setdefault(
                "changed_by",
                [
                    {
                        "note": partly.rel,
                        "type": "replaces",
                        "title": "Later source",
                        "on": "2025-04-02",
                        "of": "/raw/old.md",
                        "of_title": "Earlier source",
                    }
                ],
            )
        ),
    )
    wiki.store.change_frontmatter(checked, lambda fm: bool(fm.setdefault("checked_on", "2025-04-01")))

    hits = {h.path: h for h in wiki.search("capybara tariff", k=10)}

    sup_status = hits[superseded.rel].status
    assert sup_status == f'superseded: replaced by "New capybara tariff" (/{newer.rel}) on 2025-04-01.'
    assert not sup_status.startswith("Status:")
    assert newer.rel in sup_status and "2025-04-01" in sup_status
    assert hits[superseded.rel].to_dict()["status"] == sup_status

    amd_status = hits[amended.rel].status
    assert amd_status == f'in force, amended: amended by "New capybara tariff" (/{newer.rel}) on 2025-04-01.'
    assert newer.rel in amd_status and "2025-04-01" in amd_status

    assert hits[partly.rel].status.startswith("partly superseded:")
    # checked_on ("checked against...") and changes-only notes must not populate Hit.status.
    assert hits[checked.rel].status == "" and "status" not in hits[checked.rel].to_dict()
    assert hits[newer.rel].status == "" and "status" not in hits[newer.rel].to_dict()
    wiki.close()


def test_order_is_unchanged_and_only_returned_k_hits_are_enriched(
    bundle: Path, llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    folder = wiki.store.load()
    created = []
    for i in range(10):
        n = wiki.store.write_note(
            folder,
            title=f"Wombat note {i}",
            summary=f"Wombat summary {i}.",
            body="wombat " * (i + 1) + f"unique{i}",
            tags=[],
            source={"resource": f"/raw/w{i}.md", "event_day": f"2025-03-{10 + i:02d}"},
        )
        created.append(n)
    # Mark the top-ranking note as superseded: ranking and order must not change.
    wiki.store.change_frontmatter(
        created[-1],
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": created[0].rel, "type": "replaces", "title": "Wombat note 0", "on": "2025-04-01"}])
        ),
    )
    wiki.build_index()

    expected = [rel for rel, _, _ in wiki._search.find(wiki.store, "wombat", 3)]
    read_paths: list[str] = []
    real_note_at = wiki.store.note_at

    def spy_note_at(rel: str) -> Any:
        read_paths.append(rel)
        return real_note_at(rel)

    monkeypatch.setattr(wiki.store, "note_at", spy_note_at)
    hits = wiki.search("wombat", k=3)

    assert [h.path for h in hits] == expected
    assert [h.rank for h in hits] == [1, 2, 3]
    assert len(read_paths) == 3 and read_paths == expected
    wiki.close()


def test_pending_memory_gets_event_day_only_and_external_mark(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", search_passages=False), llm=llm, classifier=classifier)
    wiki.init()
    wiki._stop_filer()  # keep entries pending so search sees them as pending:<id>

    moment = datetime(2025, 3, 14, 0, 30, tzinfo=timezone(timedelta(hours=2)))
    r_event = wiki.remember("Axolotl tank temperature is 16C.", title="Axolotl event", at=moment)
    r_undated = wiki.remember("Axolotl filter runs daily.", title="Axolotl undated")
    r_ext = wiki.remember("Axolotl forum rumour says 22C.", title="Axolotl external", external=True)

    hits = {h.path: h for h in wiki.search("axolotl", k=5)}

    h_event = hits[f"pending:{r_event.id}"]
    assert h_event.day == "2025-03-14" and h_event.status == "" and h_event.external is False
    assert h_event.to_dict()["day"] == "2025-03-14"

    h_undated = hits[f"pending:{r_undated.id}"]
    assert h_undated.day == "" and "day" not in h_undated.to_dict() and h_undated.external is False

    h_ext = hits[f"pending:{r_ext.id}"]
    assert h_ext.day == "" and "day" not in h_ext.to_dict() and h_ext.external is True
    assert h_ext.to_dict()["external"] is True
    wiki.close()


def test_external_mark_stays_alongside_day_and_status(bundle: Path, llm: FakeLLM) -> None:
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", search_passages=False), llm=llm)
    wiki.init()
    folder = wiki.store.load()
    newer = wiki.store.write_note(
        folder,
        title="Platypus official",
        summary="Official.",
        body="Platypus official rule.",
        tags=[],
        source={"resource": "/raw/p2.md", "event_day": "2025-05-01"},
    )
    ext = wiki.store.write_note(
        folder,
        title="Platypus blog",
        summary="External blog.",
        body="Platypus external blog rule.",
        tags=[],
        source={"resource": "/raw/p1.md", "event_day": "2025-03-14", "external": True},
    )
    wiki.store.change_frontmatter(
        ext,
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": newer.rel, "type": "replaces", "title": "Platypus official", "on": "2025-05-01"}])
        ),
    )

    hit = next(h for h in wiki.search("platypus external", k=5) if h.path == ext.rel)
    as_dict = hit.to_dict()

    assert hit.external is True and as_dict["external"] is True
    assert hit.day == "2025-03-14" and as_dict["day"] == "2025-03-14"
    assert hit.status == f'superseded: replaced by "Platypus official" (/{newer.rel}) on 2025-05-01.'
    assert as_dict["status"] == hit.status
    wiki.close()


def test_mcp_read_note_and_search_and_http_and_cli(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call, text

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", search_passages=False), llm=llm, classifier=classifier)
    wiki.init()
    wiki.store.create_folder(wiki.store.load(), "finance", "Finance notes.")
    folder = wiki.store.load().find("/finance")
    assert folder is not None

    newer = wiki.store.write_note(
        folder,
        title="New pangolin fee",
        summary="Current fee.",
        body="Pangolin fee is 12 EUR.",
        tags=[],
        source={"resource": "/raw/pnew.md", "event_day": "2025-06-01"},
    )
    older = wiki.store.write_note(
        folder,
        title="Old pangolin fee",
        summary="Old fee.",
        body="Pangolin fee was 10 EUR.",
        tags=[],
        source={"resource": "/raw/pold.md", "event_day": "2025-01-15", "external": True},
    )
    filed_only = wiki.store.write_note(
        folder,
        title="Pangolin memo",
        summary="Filed memo.",
        body="Pangolin fee memo.",
        tags=[],
        source={"resource": "/raw/pmemo.md"},
    )
    wiki.store.change_frontmatter(
        older,
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": newer.rel, "type": "replaces", "title": "New pangolin fee", "on": "2025-06-01"}])
        ),
    )
    # Python Wiki.read_note keeps returning the note as it is.
    raw_note = wiki.read_note(older.rel)
    assert raw_note.day == "" and raw_note.status == ""
    assert "Day:" not in raw_note.full_text() and "Status:" not in raw_note.full_text()

    # MCP read_note puts Day (event day only) and Status under the title/summary, keeping external mark.
    mcp_old = text(call(wiki, "read_note", {"path": older.rel}))
    assert (
        f"Title: Old pangolin fee\nDay: 2025-01-15\nSummary: Old fee.\n{EXTERNAL_ORIGIN}\n"
        f'Status: superseded: replaced by "New pangolin fee" (/{newer.rel}) on 2025-06-01.\n\nPangolin fee was 10 EUR.'
        == mcp_old
    )
    mcp_memo = text(call(wiki, "read_note", {"path": filed_only.rel}))
    assert mcp_memo == "Title: Pangolin memo\nSummary: Filed memo.\n\nPangolin fee memo."

    # Pending memory over MCP read_note gets Day: only when it has an event day.
    wiki._stop_filer()
    pending = wiki.remember("Pangolin pending note.", title="Pangolin pending", at=datetime(2025, 3, 14, tzinfo=UTC))
    mcp_pending = text(call(wiki, "read_note", {"path": f"pending:{pending.id}"}))
    assert "Title: Pangolin pending\nDay: 2025-03-14\nSummary:" in mcp_pending

    # MCP search returns day (event day only), status, external through to_dict.
    mcp_hits = {h["path"]: h for h in call(wiki, "search", {"query": "pangolin", "k": 10}).structured_content["result"]}
    assert mcp_hits[older.rel]["day"] == "2025-01-15"
    assert mcp_hits[older.rel]["status"] == f'superseded: replaced by "New pangolin fee" (/{newer.rel}) on 2025-06-01.'
    assert mcp_hits[older.rel]["external"] is True
    assert "day" not in mcp_hits[filed_only.rel]
    assert mcp_hits[f"pending:{pending.id}"]["day"] == "2025-03-14"

    # HTTP API GET /search returns day and status through to_dict.
    http_hits = {h["path"]: h for h in TestClient(create_app(wiki)).get("/search", params={"q": "pangolin", "k": 10}).json()["hits"]}
    assert http_hits[older.rel]["day"] == "2025-01-15"
    assert http_hits[older.rel]["status"] == f'superseded: replaced by "New pangolin fee" (/{newer.rel}) on 2025-06-01.'
    assert "day" not in http_hits[filed_only.rel]

    # CLI search --json returns day and status through to_dict.
    capsys.readouterr()
    assert cli.main(["--bundle", str(bundle), "search", "pangolin", "-k", "10", "--json"]) == 0
    cli_hits = {h["path"]: h for h in json.loads(capsys.readouterr().out)}
    assert cli_hits[older.rel]["day"] == "2025-01-15"
    assert cli_hits[older.rel]["status"] == f'superseded: replaced by "New pangolin fee" (/{newer.rel}) on 2025-06-01.'
    assert "day" not in cli_hits[filed_only.rel]

    assert not llm.calls and not classifier.calls
    wiki.close()


def test_status_holds_path_of_later_note_distinct_from_title(bundle: Path, llm: FakeLLM, classifier: FakeClassifier) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call, text

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", search_passages=False), llm=llm, classifier=classifier)
    wiki.init()
    wiki.store.create_folder(wiki.store.load(), "finance", "Finance notes.")
    wiki.store.create_folder(wiki.store.load(), "legal", "Legal notes.")
    finance = wiki.store.load().find("/finance")
    assert finance is not None

    # Later note has a folder and filename completely unrelated to its title.
    later_rel = "legal/decree-99.md"
    write_raw_note(
        bundle / later_rel,
        {
            "type": "Note",
            "title": "Board tariff ruling",
            "description": "Board ruling on narwhal levies.",
            "sources": [{"resource": "/raw/ruling.md", "event_day": "2025-07-10"}],
        },
        "Board ruling sets the narwhal levy to 9%.\n",
    )
    wiki.store.write_index(wiki.store.load().find("/legal"))

    replaced = wiki.store.write_note(
        finance,
        title="Narwhal levy v1",
        summary="Original levy.",
        body="Narwhal levy was 5%.",
        tags=[],
        source={"resource": "/raw/l1.md", "event_day": "2024-01-10"},
    )
    amended = wiki.store.write_note(
        finance,
        title="Narwhal levy rules",
        summary="Levy rules.",
        body="Narwhal levy collection rules.",
        tags=[],
        source={"resource": "/raw/l2.md", "event_day": "2024-02-10"},
    )
    wiki.store.change_frontmatter(
        replaced,
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": later_rel, "type": "replaces", "title": "Board tariff ruling", "on": "2025-07-10"}])
        ),
    )
    wiki.store.change_frontmatter(
        amended,
        lambda fm: bool(
            fm.setdefault("changed_by", [{"note": later_rel, "type": "amends", "title": "Board tariff ruling", "on": "2025-07-10"}])
        ),
    )

    hits = {h.path: h for h in wiki.search("narwhal levy", k=10)}
    for rel in (replaced.rel, amended.rel):
        assert f"(/{later_rel})" in hits[rel].status
        assert f"(/{later_rel})" in hits[rel].to_dict()["status"]
        assert f"(/{later_rel})" in text(call(wiki, "read_note", {"path": rel}))
    wiki.close()


def test_note_filed_today_without_event_day_never_shows_saved(
    bundle: Path, llm: FakeLLM, classifier: FakeClassifier, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("mcp")
    from tests.wiki.test_memory import call, text

    wiki = Wiki(WikiConfig(bundle=bundle, mode="crow", search_passages=False), llm=llm, classifier=classifier)
    wiki.init()
    wiki.store.create_folder(wiki.store.load(), "ops", "Ops notes.")
    folder = wiki.store.load().find("/ops")
    assert folder is not None

    raw = wiki.store.save_raw("Ocelot shift starts at 08:00.", title="Ocelot roster", resource=None)
    note = wiki.store.write_note(
        folder,
        title="Ocelot roster",
        summary="Morning shift schedule.",
        body="Ocelot shift starts at 08:00.",
        tags=[],
        source={"resource": raw},
    )
    assert note.frontmatter.get("generated", {}).get("at")  # filed today, no event_day / event_at

    wiki._stop_filer()
    pending = wiki.remember("Ocelot backup shift starts at 14:00.", title="Ocelot backup")

    hits = {h.path: h for h in wiki.search("ocelot shift", k=5)}
    mcp_res = call(wiki, "search", {"query": "ocelot shift", "k": 5})
    mcp_hits = {h["path"]: h for h in mcp_res.structured_content["result"]}
    mcp_search_text = "\n".join(c.text for c in mcp_res.content if hasattr(c, "text"))
    http_hits = {h["path"]: h for h in TestClient(create_app(wiki)).get("/search", params={"q": "ocelot shift", "k": 5}).json()["hits"]}
    capsys.readouterr()
    assert cli.main(["--bundle", str(bundle), "search", "ocelot shift", "-k", "5"]) == 0
    cli_text = capsys.readouterr().out
    assert cli.main(["--bundle", str(bundle), "search", "ocelot shift", "-k", "5", "--json"]) == 0
    cli_hits = {h["path"]: h for h in json.loads(capsys.readouterr().out)}

    assert "saved" not in mcp_search_text.lower()
    assert "saved" not in cli_text.lower()
    for path in (note.rel, f"pending:{pending.id}"):
        hit = hits[path]
        assert hit.day == ""
        assert "day" not in hit.to_dict()
        assert "saved" not in str(hit).lower()
        assert "saved" not in json.dumps(hit.to_dict()).lower()
        assert "day" not in mcp_hits[path] and "saved" not in json.dumps(mcp_hits[path]).lower()
        assert "day" not in http_hits[path] and "saved" not in json.dumps(http_hits[path]).lower()
        if path in cli_hits:
            assert "day" not in cli_hits[path] and "saved" not in json.dumps(cli_hits[path]).lower()
        py_read = wiki.read_note(path).full_text()
        mcp_read = text(call(wiki, "read_note", {"path": path}))
        assert "saved" not in py_read.lower() and "day:" not in py_read.lower()
        assert "saved" not in mcp_read.lower() and "day:" not in mcp_read.lower()
    wiki.close()
