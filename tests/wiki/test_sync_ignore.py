# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a sync of a folder passes over (`.gitignore`, `exclude`, dependencies, types it does not read), what it says of it, and
what is still followed. The judge of the `.gitignore` rules is git itself, where it is installed."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from llmw2 import LocalFolderSource, SyncReport, Wiki, cli, sync
from llmw2.memory import Memory
from llmw2.sources import documents, estimate, import_notes, local
from llmw2.sources.base import ChangeBatch
from llmw2.sources.sync import _purge_command
from tests.wiki.fakes import FakeLLM
from tests.wiki.office_files import xlsx
from tests.wiki.test_sources import made, script, seed, touch  # noqa: F401

FILES = (
    "a.md", "b.md", "ab.md", "x/a.md", "x/b.md", "x/y/a.md", "x/y/z/a.md", "y/x/a.md", "y/ab.md", "a b.md", "doc/x/b.md", "!a.md", "#b.md",
)
BY_HAND = (
    "a.md", "/a.md", "x/", "x", "/x/", "y/", "x/y", "x/*", "x/**", "**/y", "**/x/a.md", "x/**/a.md", "*.md\n!a.md",
    "x/\n!x/a.md", "x/*\n!x/y/\nx/y/*\n!x/y/a.md", "/*\n!/x/", "\\!a.md", "\\#b.md", "# a.md", "a.md   ", "a\\ b.md", "a b.md\r\nb.md\r",
    "[ab].md", "[!a].md", "[^a].md", "?.md", "a?.md", "**", "**/", "*/", "!", "/", "!/",
    "x/**/", "a*/", "x/y/**/a.md", "*/a.md", "doc/x",
    "doc/*/b.md", "\N{ZERO WIDTH NO-BREAK SPACE}a.md", "", "\n\n", "**a.md", "x//a.md", "\\a.md", "[z-a].md", "[]a].md", "*a*", "*a*b*",
    "x/a.md/", "a.md/", "!a.md\na.md", "**/**/a.md", "***/ab.md", "x/***",
)
# one in the folder, and one in its x/
TWO = (("*.md", "!a.md"), ("x/", "!a.md"), ("/x/a.md", "!a.md"), ("", "/a.md\n/y/"), ("!x/a.md", "a.md"), ("a.md", "!/a.md"))


@pytest.fixture
def wiki(classic_wiki: Wiki) -> Wiki:
    return seed(classic_wiki)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return put(tmp_path / "repo", {"a.md": "Alpha.", "sub/b.md": "Beta."})


def put(folder: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    return folder


def ids(source: LocalFolderSource, cursor: str | None = None) -> set[str]:
    return {c.origin.id for c in source.changes(cursor).changes}


def key(folder: Path, rel: str) -> str:
    return f"local:{folder.resolve()}:{rel}"


# -- the rules, against git ------------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="git is the judge")
def test_the_rules_are_git_s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "all"
    cases = [*((text, "") for text in BY_HAND), *TWO]
    for n, (text, below) in enumerate(cases):  # a folder each, so that git is asked once
        put(root / f"r{n}", {rel: "x" for rel in FILES} | {".gitignore": text, "x/.gitignore": below})
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    every = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.md"))
    asked = ["git", "-C", str(root), "-c", "core.ignorecase=false", "-c", "core.excludesFile="]
    asked += ["check-ignore", "--no-index", "--stdin", "-z"]
    said = subprocess.run(asked, input="\0".join(every).encode(), capture_output=True, check=False).stdout.decode()
    monkeypatch.setattr(local, "PAGE", len(every))

    ours = set(every) - ids(LocalFolderSource(root))

    wrong = ours ^ {rel for rel in said.split("\0") if rel}
    assert not wrong, [(rel, cases[int(rel.split("/")[0][1:])], rel in ours) for rel in sorted(wrong)][:8]
    assert len(every) // 5 < len(ours) < len(every)


def test_two_stars_beside_other_letters_are_one(tmp_path: Path) -> None:
    """What git's documentation says. Git is no judge here: an older one (2.43) goes down into the subfolders, a newer one does not."""
    folder = put(tmp_path / "r", dict.fromkeys(FILES, "x") | {".gitignore": "x**/a.md"})
    assert set(FILES) - ids(LocalFolderSource(folder)) == {"x/a.md"}


@pytest.mark.parametrize(
    "pattern",
    ["/".join(["a"] + ["**", "b"] * 60 + ["c"]), "*a" * 40 + "c", "**/" * 200 + "c", "x\\" * 5000, " " * 100_000 + "x" + " " * 100_000],
    ids=["folders", "stars", "only folders", "escapes", "spaces"],
)
def test_a_pattern_made_to_hang_a_matcher_does_not(tmp_path: Path, pattern: str) -> None:
    put(tmp_path / "r", {".gitignore": pattern, "a/" + "b/" * 25 + "a" * 40 + ".md": "x"})
    began = time.process_time()
    LocalFolderSource(tmp_path / "r").changes(None)
    assert time.process_time() - began < 20  # a fraction of a second; a pattern that goes back over the spaces takes over half a minute


# -- what is passed over, and said ------------------------------------------------------


def test_what_gitignore_leaves_out_is_counted_and_the_notes_named(folder: Path) -> None:
    put(folder, {".gitignore": "private/\nout/\n", "private/diary.md": "x", "private/log.txt": "x", "out/app.js": "x"})
    put(folder, {"main.py": "x", "util.py": "x"})
    source = LocalFolderSource(folder)
    assert ids(source) == {"a.md", "sub/b.md"}
    assert source.passed_over == {"gitignore": 3, "types": {".py": 2}, "notes": ["private/diary.md"]}


def test_the_notes_named_are_a_few_and_say_how_many_more(folder: Path) -> None:
    put(folder, {".gitignore": "p/"} | {f"p/{n}.md": "x" for n in range(9)})
    source = LocalFolderSource(folder)
    source.changes(None)
    assert source.passed_over["notes"] == [f"p/{n}.md" for n in range(5)] + ["and 4 more"]


def test_a_folder_with_no_gitignore_is_listed_as_before(folder: Path) -> None:
    put(folder, {"vendor/acme.md": "x", "build/plan.md": "x", "dist/map.html": "x"})
    put(folder, {"cache/CACHEDIR.TAG": "not the signature", "cache/c.md": "x"})
    source = LocalFolderSource(folder)
    batch = source.changes(None)
    assert batch == LocalFolderSource(folder, ignore=False).changes(None)
    assert {c.origin.id for c in batch.changes} == {"a.md", "sub/b.md", "vendor/acme.md", "build/plan.md", "dist/map.html", "cache/c.md"}
    assert source.passed_over == {"types": {".tag": 1}}


def test_dependencies_caches_and_lock_files_are_left_out(folder: Path) -> None:
    tag = "Signature: 8a477f597d28d172789f06886806bc55\n"
    put(folder, {"web/node_modules/p/README.md": "x", "web/package-lock.json": "{}", "env/pyvenv.cfg": "", "env/Lib/LICENSE": "x",
                 "tmp/CACHEDIR.TAG": tag, "tmp/c.json": "{}", ".gitignore": "env/\nnode_modules/\n"})
    source = LocalFolderSource(folder)
    assert ids(source) == {"a.md", "sub/b.md"}
    assert source.passed_over == {"dependencies": 6}
    assert ids(LocalFolderSource(folder / "env")) == {"Lib/LICENSE"}  # the folder asked for is read


def test_ignore_false_takes_everything_as_before(folder: Path) -> None:
    put(folder, {".gitignore": "*", "node_modules/p.md": "x", "package-lock.json": "{}"})
    every = {"a.md", "sub/b.md", "node_modules/p.md", "package-lock.json"}
    assert ids(LocalFolderSource(folder, ignore=False)) == every
    put(folder, {".llmwikiignore": "sub/"})  # the user's own word stays
    assert ids(LocalFolderSource(folder, ignore=False)) == every - {"sub/b.md"}


def test_a_vault_is_taken_as_it_is(wiki: Wiki, folder: Path) -> None:
    put(folder, {".gitignore": "sub/", "node_modules/p.md": "# P", "private/d.md": "# D", ".llmwikiignore": "private/"})
    done = import_notes(wiki, folder)
    assert (done.created, done.passed_over) == (3, {"exclude": 1})  # only the wiki's own rules count
    put(folder, {".llmwikiignore": "*.md"})
    again = import_notes(wiki, folder)
    assert (again.unchanged, again.removed, again.passed_over) == (3, 0, {"exclude": 1, "followed": 3})


def test_exclude_has_the_last_word_over_gitignore(folder: Path) -> None:
    put(folder, {".gitignore": "private/\n", "private/diary.md": "x", "data/1.md": "x", "data/2.md": "x"})
    source = LocalFolderSource(folder, exclude=["!private/", "data/"])
    assert ids(source) == {"a.md", "sub/b.md", "private/diary.md"}
    assert source.passed_over == {"exclude": 2}


def test_a_file_of_the_folder_can_hold_the_exclusions(folder: Path) -> None:
    put(folder, {".gitignore": "private/\n", ".llmwikiignore": "!private/\nsub/\n", "private/diary.md": "x"})
    source = LocalFolderSource(folder)
    assert ids(source) == {"a.md", "private/diary.md"}
    assert source.passed_over == {"exclude": 1}


@pytest.mark.parametrize(
    ("git", "own", "back"),
    [
        ("docs/", "!docs/", "a sub/c x/d"),
        ("docs/", "!docs/**", "a sub/c x/d"),
        ("docs/*", "!docs/**", "a sub/c x/d"),
        ("*", "!docs/**", "a sub/c x/d"),
        ("docs/", "!docs/sub/", "sub/c"),  # git takes back nothing inside a folder left out
        ("docs/", "!docs/a.md", "a"),
        ("docs/", "!docs/**\ndocs/x/", "a sub/c"),
        ("docs/", "!docs/**\nx/", "a sub/c"),
        ("docs/", "!a.md\n!*.md\n!sub/\n!**/c.md", ""),  # no path: not there
        ("", "docs/\n!docs/a.md", ""),  # nor inside what these lines left out
    ],
)
def test_the_wiki_s_own_lines_take_back_what_gitignore_hides(tmp_path: Path, git: str, own: str, back: str) -> None:
    held = {"docs/a.md": "x", "docs/sub/c.md": "x", "docs/x/d.md": "x", ".gitignore": git, ".llmwikiignore": own}
    wanted = {f"docs/{rel}.md" for rel in back.split()}
    assert ids(LocalFolderSource(put(tmp_path / "r", held))) == wanted


def test_they_win_over_a_gitignore_further_down(tmp_path: Path) -> None:
    held = {"docs/a.md": "x", "docs/.gitignore": "*", ".llmwikiignore": "!docs/**", "docs/node_modules/p.md": "x"}
    assert ids(LocalFolderSource(put(tmp_path / "r", held))) == {"docs/a.md"}


# -- what was already filed stays followed ------------------------------------------------


def test_a_file_already_filed_is_followed_though_now_ignored(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    script(llm, "Alpha")
    script(llm, "Beta")
    sync(wiki, LocalFolderSource(folder))
    put(folder, {".gitignore": "sub/\n", "sub/new.md": "New."})
    touch(folder / "sub" / "b.md", "Beta, edited.", 1_700_000_000)
    script(llm, "Beta two")

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert (report.created + report.merged, report.removed) == (1, 0)
    assert report.passed_over == {"gitignore": 1, "notes": ["sub/new.md"], "followed": 1}
    record = wiki.origin(key(folder, "sub/b.md"))
    assert record is not None and not record.removed and record.notes


def test_it_is_followed_with_no_cursor_too_and_by_a_rebuild(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    script(llm, "Alpha")
    script(llm, "Beta")
    sync(wiki, LocalFolderSource(folder))
    put(folder, {".gitignore": "sub/\n"})
    shutil.rmtree(wiki.cfg.bundle / ".llmw2" / "sync")

    assert {i.origin.id for i in documents(LocalFolderSource(folder), wiki) if i.origin} == {"a.md", "sub/b.md"}
    assert sync(wiki, LocalFolderSource(folder)) == SyncReport(skipped=2, passed_over={"followed": 1})


# -- the command, the estimate ---------------------------------------------------------------


def test_estimate_counts_by_folder_and_says_what_is_passed_over(wiki: Wiki, folder: Path) -> None:
    put(folder, {"bench/corpus/1.md": "x", "bench/corpus/deep/2.md": "x", "main.py": "x"})
    found = estimate(wiki, LocalFolderSource(folder))
    assert found["documents"] == 4 and found["folders"] == {"bench/corpus": 2, ".": 1, "sub": 1}
    assert found["passed_over"] == {"types": {".py": 1}}


@pytest.mark.usefixtures("made")
def test_cli_sync_says_what_it_passed_over(bundle: Path, llm: FakeLLM, folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    put(folder, {".gitignore": "private/\n", "private/diary.md": "x", "main.py": "x", ".llmwikiignore": "data/", "data/1.md": "x"})
    script(llm, "Alpha")
    script(llm, "Beta")
    assert cli.main(["--bundle", str(bundle), "sync", str(folder)]) == 0
    done = capsys.readouterr()
    assert done.out.strip() == "created 2, merged 0, unchanged 0, removed 0, skipped 0"
    for said in ("1 by .gitignore", "1 by .llmwikiignore", "1 .py", "private/diary.md", "--no-ignore", "write it in a .llmwikiignore"):
        assert said in done.err
    assert cli.main(["--bundle", str(bundle), "sync", str(folder), "--no-ignore", "--estimate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["documents"] == 1


def test_mcp_sync_folder_reports_what_it_left_out(classic_wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    put(folder, {".gitignore": "private/\n", "private/diary.md": "x", ".llmwikiignore": "data/", "data/1.md": "x"})
    seed(classic_wiki).cfg.mcp = True
    script(llm, "Alpha")
    script(llm, "Beta")
    memory = Memory(lambda: classic_wiki, local_files=True)

    async def go() -> Any:
        async with Client(memory.server) as client:
            return (await client.call_tool("sync_folder", {"folder": str(folder)})).structured_content

    done = asyncio.run(go())
    how = done["passed_over"].pop("how")
    assert done["created"] == 2 and done["passed_over"] == {"gitignore": 1, "exclude": 1, "notes": ["private/diary.md"]}
    line = how.partition("a line ")[2].split()[0].replace("FOLDER", "private")  # what it says to write
    put(folder, {".llmwikiignore": f"data/\n{line}\n"})
    script(llm, "Diary")
    done = asyncio.run(go())
    assert (done["created"], done["passed_over"]) == (1, {"exclude": 1})


# -- what was found reading the code again -------------------------------------------------


def test_a_purged_file_that_is_ignored_does_not_come_back(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    script(llm, "Alpha")
    script(llm, "Beta")
    sync(wiki, LocalFolderSource(folder))
    put(folder, {".gitignore": "sub/\n"})
    wiki.purge(key(folder, "sub/b.md"))
    touch(folder / "sub" / "b.md", "Beta, edited.", 1_700_000_000)

    report = sync(wiki, LocalFolderSource(folder))

    assert (report.created, report.merged, report.removed) == (0, 0, 0) and report.passed_over["gitignore"] == 1
    assert wiki.origin(key(folder, "sub/b.md")) is None


def test_a_note_deleted_here_and_ignored_there_is_not_imported_again(wiki: Wiki, folder: Path) -> None:
    done = import_notes(wiki, folder)
    wiki.delete_note(f"{done.folder.strip('/')}/sub/b.md")
    put(folder, {".llmwikiignore": "sub/\n"})
    again = import_notes(wiki, folder)
    assert (again.created, again.passed_over) == (0, {"exclude": 1})


def test_the_exclusions_of_a_folder_taken_back_count_too(tmp_path: Path) -> None:
    held = {".gitignore": "private/", ".llmwikiignore": "!private/**", "private/.llmwikiignore": "secret.md"}
    files = {"private/secret.md": "x", "private/a.md": "x", "private/sub/secret.md": "x", "private/.gitignore": "*"}
    assert ids(LocalFolderSource(put(tmp_path / "r", held | files))) == {"private/a.md"}


def test_a_folder_left_out_that_does_not_open_stops_nothing(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(folder, {".gitignore": "private/\n", "private/in/d.md": "x", "node_modules/p/r.md": "x"})
    real, closed = os.scandir, {folder.resolve() / "private" / "in", folder.resolve() / "node_modules" / "p"}

    def scandir(path: Any = ".") -> Any:
        if not isinstance(path, int) and Path(path) in closed:  # Linux deletes a folder by its descriptor
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    source = LocalFolderSource(folder)
    assert len(documents(source)) == 2 and source.unread == {}
    source.followed = {"private/in/d.md"}  # taken before: it may be there still
    with pytest.raises(OSError, match="cannot be opened"):
        source.changes('{"private/in/d.md": "1-1"}')


def test_a_sheet_with_a_hash_in_its_name_keeps_its_file_followed(wiki: Wiki, llm: FakeLLM, tmp_path: Path) -> None:
    folder = tmp_path / "repo"
    put(folder, {"data/x.md": "x"})
    (folder / "data" / "budget.xlsx").write_bytes(xlsx({"Q1 #2": [["Bolt", "7"]]}))
    script(llm, "Budget")
    script(llm, "X")
    sync(wiki, LocalFolderSource(folder))
    put(folder, {".gitignore": "data/\n"})
    assert len(documents(LocalFolderSource(folder), wiki)) == 2


# -- what is gone from where the rules leave files out ---------------------------------


def taken(wiki: Wiki, llm: FakeLLM, folder: Path, n: int) -> None:
    for i in range(n):
        script(llm, f"Note {i}")
    assert sync(wiki, LocalFolderSource(folder)).created == n


@pytest.mark.parametrize("own", [False, True])
def test_a_file_renamed_and_edited_where_it_is_left_out_is_only_marked(wiki: Wiki, llm: FakeLLM, folder: Path, own: bool) -> None:
    taken(wiki, llm, put(folder, {"drafts/plan.md": "The plan."}), 3)
    put(folder, {"drafts/.gitignore": "*\n"} if own else {".gitignore": "drafts/\n"})
    now = folder / "drafts"
    if own:  # the line goes with its folder: the sync before knew of it
        assert sync(wiki, LocalFolderSource(folder)).passed_over["followed"] == 1
        now = now.rename(folder / "old")
    touch((now / "plan.md").rename(now / "other.md"), "Another plan.", 1_700_000_000)

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    record = wiki.origin(key(folder, "drafts/plan.md"))
    assert (report.removed, [rel for rel, _ in report.warnings], report.errors) == (1, ["drafts/plan.md"], [])
    assert record is not None and record.removed and wiki.store.read(record.notes[0])
    assert len(wiki.store.origin_keys("local:")) == 3


@pytest.mark.parametrize("text", ["Alpha.", "Alpha, edited."])
def test_a_file_moved_where_it_is_left_out_is_only_marked(wiki: Wiki, llm: FakeLLM, folder: Path, text: str) -> None:
    taken(wiki, llm, folder, 2)
    put(folder, {".gitignore": "private/\n", "private/a.md": text})
    (folder / "a.md").unlink()
    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)
    assert (report.removed, [rel for rel, _ in report.warnings]) == (1, ["a.md"])
    assert wiki.store.origin_keys("local:") == {key(folder, "a.md"), key(folder, "sub/b.md")}


def test_a_file_deleted_with_the_name_of_one_left_out_stays_and_the_report_says_how_to_purge_it(
    wiki: Wiki, llm: FakeLLM, folder: Path
) -> None:
    put(folder, {"docs/README.md": "The token room is 42.", ".gitignore": "out/\n", "out/README.md": "Build notes."})
    taken(wiki, llm, folder, 3)
    (folder / "docs" / "README.md").unlink()

    [(rel, why)] = sync(wiki, LocalFolderSource(folder), purge_removed=True).warnings

    gone = key(folder, "docs/README.md")
    assert rel == "docs/README.md" and "out/README.md" in why and "still in the wiki" in why
    assert why.endswith(_purge_command(gone)) and gone in why
    assert (record := wiki.origin(gone)) is not None and record.removed
    assert wiki.purge(gone) is not None and wiki.origin(gone) is None


def test_what_is_only_marked_stays_so_on_the_next_page(
    wiki: Wiki, llm: FakeLLM, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(folder, {"docs/README.md": "Forty-two.", "lib/README.md": "Seven.", ".gitignore": "out/\n", "out/README.md": "Build notes."})
    taken(wiki, llm, folder, 4)
    for rel in ("docs/README.md", "lib/README.md"):
        (folder / rel).unlink()
    monkeypatch.setattr(local, "PAGE", 1)

    class Cleaned(LocalFolderSource):
        def changes(self, cursor: str | None) -> ChangeBatch:
            batch = super().changes(cursor)
            (folder / "out" / "README.md").unlink(missing_ok=True)  # the file left out goes too, between two pages
            return batch

    report = sync(wiki, Cleaned(folder), purge_removed=True)

    assert (report.removed, [rel for rel, _ in report.warnings]) == (2, ["docs/README.md", "lib/README.md"])


@pytest.mark.parametrize("name", ["x$ & calc.md", "a|calc.md", "$(calc).md", "`calc`.md", "%PATH%.md", "a\nb.md", 'a" b.md', "it's.md"])
def test_a_name_a_shell_could_run_gets_no_command_to_copy(name: str) -> None:
    said = _purge_command(f"local:/docs:{name}")
    assert said.startswith("llmwiki2 purge KEY, where KEY is: ") and "--yes" not in said and said.isprintable()
    assert _purge_command("local:C:\\docs:a (b), c+d_e@f=g-h.md") == 'llmwiki2 purge "local:C:\\docs:a (b), c+d_e@f=g-h.md" --yes'


def test_a_file_deleted_elsewhere_is_purged_as_asked(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    taken(wiki, llm, folder, 2)
    put(folder, {".gitignore": "private/\n", "private/z.md": "Mine alone."})
    (folder / "a.md").unlink()
    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)
    assert (report.removed, report.warnings, wiki.origin(key(folder, "a.md"))) == (1, [], None)


def test_a_private_file_at_the_path_of_one_gone_does_not_enter(wiki: Wiki, llm: FakeLLM, folder: Path) -> None:
    taken(wiki, llm, put(folder, {"drafts/plan.md": "The plan."}), 3)
    (folder / "drafts" / "plan.md").unlink()
    assert sync(wiki, LocalFolderSource(folder)).removed == 1
    put(folder, {".gitignore": "drafts/\n", "drafts/plan.md": "Mine alone."})
    report = sync(wiki, LocalFolderSource(folder))
    assert (report.created, report.merged, report.passed_over["gitignore"]) == (0, 0, 1)
    assert {item.filename for item in documents(LocalFolderSource(folder), wiki)} == {"a.md", "b.md"}


def test_a_followed_file_in_other_letters_is_the_same_only_where_the_disk_says_so(folder: Path) -> None:
    put(folder, {".gitignore": "drafts/\n", "drafts/plan.md": "The plan."})
    source = LocalFolderSource(folder)
    source.followed = {"drafts/plan.md"}
    (folder / "drafts" / "plan.md").rename(folder / "drafts" / "Plan.md")
    assert ("drafts/Plan.md" in ids(source)) == (folder / "A.MD").exists()
