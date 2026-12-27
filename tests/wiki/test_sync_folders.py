# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`sync` and `import_notes` on a folder: one first synced as external, one that cannot be read, and one whose junctions lead
back into it."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from llmw2 import InputError, LocalFolderSource, Wiki, cli, import_notes, sync
from llmw2.models.usage import UsageTracker
from llmw2.sources import local
from llmw2.sources.base import ChangeBatch
from tests.wiki.fakes import ContentLLM
from tests.wiki.test_ingest_many import make_wiki


@pytest.mark.parametrize("suffix", ["md", "csv"])
def test_a_changed_file_of_an_external_folder_stays_external(tmp_path: Path, suffix: str) -> None:
    wiki = make_wiki(tmp_path / "w", llm=ContentLLM(UsageTracker()))
    folder = tmp_path / "v"
    folder.mkdir()
    (folder / f"t.{suffix}").write_text("topic: red-0\nThe pump runs at 9999 rpm.", encoding="utf-8")
    sync(wiki, LocalFolderSource(folder), external=True)
    (folder / f"t.{suffix}").write_text("topic: red-0\nThe pump runs at 7777 rpm.", encoding="utf-8")

    sync(wiki, LocalFolderSource(folder))  # the flag left out, as an agent may

    notes = wiki.store.load().all_notes()
    assert notes and all(n.external for n in notes)


@pytest.mark.parametrize("calls", [("scandir",), ("scandir", "stat", "lstat")])
def test_a_subfolder_that_cannot_be_read_stops_sync_and_import_and_no_note_is_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: tuple[str, ...]
) -> None:
    wiki = make_wiki(tmp_path / "w", llm=ContentLLM(UsageTracker()))
    folder = tmp_path / "v"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("topic: red-0\nThe pump runs at 9999 rpm.", encoding="utf-8")
    (folder / "sub" / "b.md").write_text("topic: blue-0\nThe valve opens at 5 bar.", encoding="utf-8")
    sync(wiki, LocalFolderSource(folder))
    before = {n.rel: n.path.read_bytes() for n in wiki.store.load().all_notes()}
    source = LocalFolderSource(folder)
    under = os.path.normcase(str(folder.resolve() / "sub"))

    def failing(real):  # a network drive that drops
        def call(p=".", *args, **kwargs):
            # import_notes reads with the long-path prefix of Windows
            if not isinstance(p, int) and os.path.normcase(os.fspath(p)).removeprefix("\\\\?\\").startswith(under):
                raise OSError(59, "An unexpected network error occurred")
            return real(p, *args, **kwargs)

        return call

    for name in calls:
        monkeypatch.setattr(os, name, failing(getattr(os, name)))

    for purge in (False, True):
        with pytest.raises(OSError, match="network"):
            sync(wiki, source, purge_removed=purge)
    with pytest.raises(OSError, match="network"):
        import_notes(wiki, folder)

    monkeypatch.undo()
    assert {n.rel: n.path.read_bytes() for n in wiki.store.load().all_notes()} == before


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows's")
@pytest.mark.parametrize(
    "junctions",
    [[("a/loop", "a")], [("a/to0", "b"), ("b/to0", "a"), ("a/to1", "b"), ("b/to1", "a")]],
    ids=["itself", "crossed"],
)
def test_junctions_that_lead_back_stop_sync_and_import_with_an_error(tmp_path: Path, junctions: list[tuple[str, str]]) -> None:
    wiki = make_wiki(tmp_path / "w", llm=ContentLLM(UsageTracker()))
    folder = tmp_path / "v"
    for name in ("a", "b"):
        (folder / name).mkdir(parents=True)
        (folder / name / f"{name}.md").write_text(f"topic: {name}-0\nhello", encoding="utf-8")
    for link, target in junctions:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / link), str(folder / target)], capture_output=True, check=True)
    start = time.monotonic()

    with pytest.raises(OSError):
        sync(wiki, LocalFolderSource(folder))
    with pytest.raises(OSError):
        import_notes(wiki, folder)

    assert time.monotonic() - start < 30 and not wiki.store.load().all_notes()


def _filed(tmp_path: Path) -> tuple[Wiki, Path, dict[str, bytes]]:
    wiki = make_wiki(tmp_path / "w", llm=ContentLLM(UsageTracker()))
    folder = tmp_path / "v"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.md").write_text("topic: red-0\nThe pump runs at 9999 rpm.", encoding="utf-8")
    (folder / "sub" / "b.md").write_text("topic: blue-0\nThe valve opens at 5 bar.", encoding="utf-8")
    sync(wiki, LocalFolderSource(folder))
    return wiki, folder, _notes(wiki)


def _notes(wiki: Wiki) -> dict[str, bytes]:
    return {n.rel: n.path.read_bytes() for n in wiki.store.load().all_notes()}


def _fails(monkeypatch: pytest.MonkeyPatch, calls: tuple[str, ...], path: Path, error: OSError, after: list[bool]) -> None:
    """`calls` of `os` raise `error` on `path` and under it, once `after` is not empty."""
    under = os.path.normcase(str(path))

    def failing(real):
        def call(p=".", *args, **kwargs):
            # import_notes reads with the long-path prefix of Windows
            if after and not isinstance(p, int) and os.path.normcase(os.fspath(p)).removeprefix("\\\\?\\").startswith(under):
                raise error
            return real(p, *args, **kwargs)

        return call

    for name in calls:
        monkeypatch.setattr(os, name, failing(getattr(os, name)))


@pytest.mark.parametrize("calls", [("stat",), ("stat", "lstat")])
@pytest.mark.parametrize("error", [OSError(59, "network error"), PermissionError(13, "denied")], ids=["network", "denied"])
def test_one_file_that_cannot_be_looked_at_stops_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, calls: tuple[str, ...]
) -> None:
    wiki, folder, before = _filed(tmp_path)
    source = LocalFolderSource(folder)
    _fails(monkeypatch, calls, folder.resolve() / "sub" / "b.md", error, [True])

    with pytest.raises(OSError):
        sync(wiki, source, purge_removed=True)

    monkeypatch.undo()
    assert _notes(wiki) == before


def test_a_drive_that_drops_and_answers_not_found_stops_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki, folder, before = _filed(tmp_path)
    source = LocalFolderSource(folder)
    down: list[bool] = []
    real = os.stat

    def first_file_drops_the_drive(p, *args, **kwargs):
        if str(p).endswith(".md"):
            down.append(True)
            raise FileNotFoundError(2, "not found")
        return real(p, *args, **kwargs)

    monkeypatch.setattr(os, "stat", first_file_drops_the_drive)
    _fails(monkeypatch, ("scandir", "stat", "lstat"), folder.resolve(), FileNotFoundError(2, "not found"), down)

    with pytest.raises(OSError):
        sync(wiki, source, purge_removed=True)

    monkeypatch.undo()
    assert _notes(wiki) == before


@pytest.mark.parametrize("purge", [False, True])
@pytest.mark.parametrize("left", ["nothing", "an empty folder"])
def test_the_source_folder_gone_or_emptied_between_two_pages_stops_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: str, purge: bool
) -> None:
    monkeypatch.setattr(local, "PAGE", 1)
    wiki, folder, _ = _filed(tmp_path)
    for name in ("a.md", "sub/b.md"):
        (folder / name).write_text((folder / name).read_text(encoding="utf-8") + " Checked.", encoding="utf-8")
    pages: list[int] = []

    class Unplugged(LocalFolderSource):
        def changes(self, cursor: str | None) -> ChangeBatch:
            pages.append(1)
            if len(pages) == 2:
                folder.rename(tmp_path / "away")
                if left == "an empty folder":
                    folder.mkdir()
            return super().changes(cursor)

    with pytest.raises(FileNotFoundError if left == "nothing" else InputError):
        sync(wiki, Unplugged(folder), purge_removed=purge)

    assert len(_notes(wiki)) == 2


def test_a_folder_emptied_on_purpose_goes_through_once_a_file_is_put_in_it(tmp_path: Path) -> None:
    wiki, folder, _ = _filed(tmp_path)
    (folder / "a.md").unlink()
    (folder / "sub" / "b.md").unlink()
    with pytest.raises(InputError, match="put a document in it"):
        sync(wiki, LocalFolderSource(folder), purge_removed=True)
    (folder / "c.md").write_text("topic: green-0\nAnother.", encoding="utf-8")

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert (report.removed, report.created, len(_notes(wiki))) == (2, 1, 1)


def test_a_folder_really_deleted_is_removed(tmp_path: Path) -> None:
    wiki, folder, _ = _filed(tmp_path)
    shutil.rmtree(folder / "sub")

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert (report.removed, len(_notes(wiki))) == (1, 1)


def test_a_removed_file_whose_note_a_program_holds_is_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki, folder, _ = _filed(tmp_path)
    shutil.rmtree(folder / "sub")
    (folder / "c.md").write_text("topic: green-0\nAnother.", encoding="utf-8")
    purge, left = wiki.store.purge_notes, [True]

    def held(*a, **k):
        if left:
            left.pop()
            raise PermissionError(13, "another program holds it", "/sub/b.md")
        return purge(*a, **k)

    monkeypatch.setattr(wiki.store, "purge_notes", held)

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert (report.removed, report.created, report.stopped) == (1, 1, None)
    assert ["goes once this is solved" in why and "/sub/b.md" in why for _, why in report.warnings] == [True]
    wiki.close()
    assert len(_notes(wiki)) == 2


@pytest.mark.parametrize("how", ["empty", "unreadable"])
def test_rebuild_of_a_folder_that_lists_nothing_or_cannot_be_read_leaves_the_wiki(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    wiki, folder, before = _filed(tmp_path)
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    if how == "empty":
        shutil.rmtree(folder)
        folder.mkdir()
    else:
        _fails(monkeypatch, ("scandir", "stat", "lstat"), folder.resolve() / "sub", OSError(59, "network error"), [True])

    try:
        code = cli.main(["--bundle", str(wiki.cfg.bundle), "rebuild", str(folder), "--yes"])
    except OSError:
        code = 2

    monkeypatch.undo()
    assert code == 2 and _notes(wiki) == before


def test_a_file_import_cannot_read_is_an_error_and_not_a_removed_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wiki = make_wiki(tmp_path / "w", llm=ContentLLM(UsageTracker()))
    folder = tmp_path / "v"
    folder.mkdir()
    (folder / "a.md").write_text("Alpha.", encoding="utf-8")
    (folder / "b.md").write_text("Beta.", encoding="utf-8")
    import_notes(wiki, folder)
    real = Path.read_bytes

    def locked(path: Path) -> bytes:
        if path.name == "b.md" and path.parent.name == "v":
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", locked)

    report = import_notes(wiki, folder)

    assert [rel for rel, _ in report.errors] == ["b.md"] and report.removed == 0


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows's")
def test_a_folder_behind_a_junction_whose_disk_is_away_is_not_taken_for_removed(tmp_path: Path) -> None:
    wiki, folder, before = _filed(tmp_path)
    (folder / "sub").rename(tmp_path / "other-disk")
    link = ["cmd", "/c", "mklink", "/J", str(folder / "sub"), str(tmp_path / "other-disk")]
    subprocess.run(link, capture_output=True, check=True)
    (tmp_path / "other-disk").rename(tmp_path / "away")

    with pytest.raises(OSError):
        sync(wiki, LocalFolderSource(folder), purge_removed=True)

    assert _notes(wiki) == before


def test_a_folder_that_cannot_be_opened_and_gave_nothing_is_passed_over_and_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wiki, folder, _ = _filed(tmp_path)
    (folder / "lost+found").mkdir()
    import_notes(wiki, folder, into="imported")
    _fails(monkeypatch, ("scandir",), folder.resolve() / "lost+found", PermissionError(13, "denied"), [True])
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)

    report = sync(wiki, LocalFolderSource(folder), purge_removed=True)
    notes = import_notes(wiki, folder, into="imported")
    code = cli.main(["--bundle", str(wiki.cfg.bundle), "sync", str(folder)])

    assert report.warnings == notes.warnings == [("lost+found", "denied")]
    assert (report.removed, report.errors, notes.removed, notes.errors, code) == (0, [], 0, [], 0)
    assert "lost+found: denied" in capsys.readouterr().err


@pytest.mark.parametrize("purge", [False, True])
def test_a_folder_that_cannot_be_opened_and_gave_a_document_stops_sync_and_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, purge: bool
) -> None:
    wiki, folder, _ = _filed(tmp_path)
    import_notes(wiki, folder, into="imported")
    before = _notes(wiki)
    _fails(monkeypatch, ("scandir",), folder.resolve() / "sub", PermissionError(13, "denied"), [True])

    with pytest.raises(PermissionError, match="sub"):
        sync(wiki, LocalFolderSource(folder), purge_removed=purge)
    with pytest.raises(PermissionError, match="sub"):
        import_notes(wiki, folder, into="imported")

    monkeypatch.undo()
    assert _notes(wiki) == before


def test_rebuild_refuses_a_folder_it_cannot_open_even_one_that_gave_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wiki, folder, before = _filed(tmp_path)
    (folder / "lost+found").mkdir()
    _fails(monkeypatch, ("scandir",), folder.resolve() / "lost+found", PermissionError(13, "denied"), [True])
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)

    code = cli.main(["--bundle", str(wiki.cfg.bundle), "rebuild", str(folder), "--yes"])

    assert code != 0 and "lost+found" in capsys.readouterr().err and _notes(wiki) == before


def test_rebuild_refuses_a_folder_with_a_file_that_does_not_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wiki, folder, before = _filed(tmp_path)
    monkeypatch.setattr(cli, "make_wiki", lambda **_: wiki)
    locked = folder / "sub" / "b.md"
    with locked.open("rb+") as held:  # listed and looked at, but not read: locked by another program, or no permission
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            locked.chmod(0)
            if os.geteuid() == 0:
                pytest.skip("root reads any file")

        code = cli.main(["--bundle", str(wiki.cfg.bundle), "rebuild", str(folder), "--yes"])

        if sys.platform == "win32":
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
    locked.chmod(0o644)

    err = capsys.readouterr().err
    assert code != 0 and "sub/b.md" in err and _notes(wiki) == before
