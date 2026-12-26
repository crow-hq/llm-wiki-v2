# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`LocalFolderSource`: a folder of documents (for example an rclone-synced OneDrive) as a connector."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import itertools
import json
import os
import re
import stat
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

from llmw2.bundle.files import SUFFIXES
from llmw2.bundle.origin import Origin
from llmw2.errors import InputError
from llmw2.sources import ignore as ignoring
from llmw2.sources.base import Change, ChangeBatch

PAGE = 200  # changes handed over at once: the sync saves its cursor after each page, so a stop redoes at most one
NAMED = 5  # notes named among what `.gitignore` leaves out
LEFT_OUT = "*"  # in a cursor, after the version of a file taken before the rules left it out
REBUILT = "rebuilt-"  # in a cursor, before the version of a file taken before a rebuild


class LocalFolderSource:
    """Every readable file under a folder, hidden files and folders, symbolic links and Windows junctions excepted.

    An item's id is its path relative to the folder and its version is "<mtime_ns>-<size>". The cursor is the
    JSON listing of what has been handed over ({path: version}), so a change is a file that is new, differs or is gone.
    `fields`, if given, is called with each file's path relative to the folder and gives its document's `fields`
    (asked only for the files handed over). It is not part of the cursor: a file's fields are sent again only when the file changes.
    What the folder's `.gitignore` files leave out, dependencies, caches and npm's lock files are passed over (not with `ignore=False`),
    and so is what its `.llmwikiignore` files say, in the same lines, which win ("!private/" takes back); `exclude` is such lines for a
    folder that cannot be written in, and wins over all. What was already taken stays followed. `passed_over` says how many files the
    last listing left out, and why.
    Changes come PAGE at a time, and a page's cursor is the listing with that page applied: asked again from it, the
    source gives the next page, and a sync stopped in the middle resumes from the last page it finished.
    """

    name = "local"

    def __init__(
        self,
        folder: Path,
        fields: Callable[[PurePosixPath], dict[str, Any]] | None = None,
        *,
        exclude: Iterable[str] = (),
        ignore: bool = True,
    ) -> None:
        self.fields = fields
        self.ignore = ignore
        self.exclude = ignoring.rules(exclude, "exclude")
        self.folder = Path(folder).expanduser().resolve()
        if not self.folder.is_dir():
            raise InputError(f"not a folder: {folder}")
        self.account = str(self.folder)
        self._gone: dict[str, list[str]] = {}  # by size, the files taken before and no longer there
        self._rules: dict[tuple[str, ...], tuple[tuple[ignoring.Rule, ...], str]] = {}  # what the last listing tried in each folder
        self._left: set[str] = set()  # the files it listed though the rules leave them out
        self._out: list[Path] = []  # and those it did not list for them, dependencies apart
        self.unread: dict[str, str] = {}  # folders the last listing could not open, and why
        self.passed_over: dict[str, Any] = {}  # files by reason, "types" by suffix, some "notes" of .gitignore, "followed" all the same
        self.followed: Collection[str] | None = None  # ids never passed over: `sync` gives what the wiki holds; None: the cursor's
        self.ask: Callable[[], Collection[str]] | None = None  # when those the cursor lists may miss there: how to have them all

    def changes(self, cursor: str | None) -> ChangeBatch:
        listed: dict[str, str] = json.loads(cursor) if cursor else {}
        seen = {rel: version.removesuffix(LEFT_OUT) for rel, version in listed.items()}
        now = self._listing(followed=seen if self.followed is None else self.followed)
        if self.ask is not None and seen.keys() - now.keys():  # a file taken before is not listed any more
            self.followed, self.ask = self.ask(), None
            now = self._listing(followed=self.followed)
        names = {rel.casefold() for rel in now}  # a file renamed in its letter case only is found by its old name on Windows and macOS
        self._check_unread(seen)
        opened: set[Path] = set()
        had = len(seen)
        for rel in [rel for rel in seen if rel not in now and rel.casefold() not in names]:
            try:
                os.lstat(self.folder / rel)  # not `os.path.lexists`: it says no on any error
            except (FileNotFoundError, NotADirectoryError):  # removed, unless what held it cannot be read
                self._check_readable((self.folder / rel).parent, opened)
                continue
            del seen[rel]  # still there, but no longer listed (behind a junction, a link, a hidden name): not gone, so not removed
        if seen and not now and len(seen) == had:  # not one is still there
            raise InputError(
                f"{self.account} lists no document now and {len(seen)} were taken from it: nothing was done. A drive that is not "
                "mounted looks like this. If you removed them on purpose, put a document in it (a .txt will do) and sync again."
            )
        gone = [rel for rel in seen if rel not in now]
        out = self._like_gone(gone) if gone else {}
        left = {rel for rel in gone if listed[rel].endswith(LEFT_OUT) or self._left_out(rel)}
        # a rule that changed deletes nothing: a file gone from where files are left out, or that may be one of those, is only marked
        held = dict.fromkeys(left, "gone from where the rules leave files out")
        alike = {mark: other for other, version in out.items() for mark in (PurePath(other).name, version)}
        for rel in gone:
            if other := alike.get(seen[rel]) or alike.get(PurePath(rel).name):
                held[rel] = f"gone, but {other}, which the rules leave out, may be the same file"
        known = {seen[old].removeprefix(REBUILT) for old in left}
        moved = {rel: version for rel, version in out.items() if version in known}  # renamed there: still followed
        now |= moved
        self._left |= moved.keys()
        self._gone = {}
        for rel in gone:
            self._gone.setdefault(_size(seen[rel]), []).append(rel)
        new = [rel for rel, version in now.items() if seen.get(rel) != version]
        # of equal files moved together (a licence in each folder) the one most like its old path chooses first
        new.sort(key=lambda rel: -next((n for n, _ in self._like(rel, now[rel])), 0))
        paged, plain = [rel for rel in new if rel not in moved], [rel for rel in gone if rel not in held]
        more = len(paged) + len(plain) > PAGE
        if len(paged) > PAGE:
            new, gone = paged[:PAGE], []
        else:  # what moved where files are left out, and what is only marked, come in one page: the next would judge them again
            gone = [*held, *plain[: PAGE - len(paged)]]
        page: list[Change] = []
        for rel in new:
            why = "left out by the rules" if rel in moved else ""
            page.append(Change("upsert", self._origin(rel, now[rel]), PurePath(rel).name, self._fields(rel), held=why))
            seen[rel] = now[rel]
        for rel in gone:
            why = "gone since before a rebuild" if seen[rel].startswith(REBUILT) else held.get(rel, "")
            page.append(Change("remove", Origin(self.name, self.account, rel), PurePath(rel).name, held=why))
            del seen[rel]
        marked = {rel: version + LEFT_OUT * (rel in self._left or rel in left) for rel, version in seen.items()}
        return ChangeBatch(page, json.dumps(marked, sort_keys=True), more=more, warnings=sorted(self.unread.items()))

    def fetch(self, change: Change) -> bytes:
        return (self.folder / change.origin.id).read_bytes()

    def was(self, change: Change) -> list[str]:
        """The keys of the files gone that `change` may be under another path: those as long, the most alike first."""
        return [Origin(self.name, self.account, old).key for _, old in self._like(change.origin.id, change.origin.version or "")]

    def _like(self, rel: str, version: str) -> list[tuple[int, str]]:
        """The files gone that are as long, each after how many parts its path and `rel` end alike with, the most alike first."""

        def alike(old: str) -> int:
            pairs = zip(reversed(old.split("/")), reversed(rel.split("/")), strict=False)
            return sum(1 for _ in itertools.takewhile(lambda p: p[0] == p[1], pairs))

        return sorted(((alike(old), old) for old in self._gone.get(_size(version), [])), key=lambda found: -found[0])

    def try_open(self, change: Change) -> None:
        """Raise `OSError` if the file of `change` cannot be read: its first byte is read."""
        with (self.folder / change.origin.id).open("rb") as opened:
            opened.read(1)

    def _listing(self, readable: Collection[str] | None = SUFFIXES, followed: Collection[str] = ()) -> dict[str, str]:
        """{relative POSIX path: version} of the files worth reading: those with a `readable` suffix (None: any), and not left out by the
        rules unless in `followed`; the rest is counted in `passed_over`.

        A folder or a file that cannot be read raises: left out, it would be taken for removed. A folder that may not be opened is
        only noted in `unread`, for the caller to judge. Hidden names, Office's `~$` lock
        files and links are left out, as is a Windows junction that leads outside; one that leads back to a folder above it raises."""
        files: list[Path] = []
        missed: set[Path] = set()  # folders something went missing from while they were read
        # a folder, the real folders on the way to it, the rules read on the way, and why it is left out ("": it is not)
        walk: list[tuple[Path, tuple[Path, ...], tuple[ignoring.Rule, ...], str]] = [(self.folder, (self.folder,), (), "")]
        folded = {rel.casefold(): rel for rel in followed}
        self.unread, self._rules, self._left, self._out = {}, {}, set(), []
        passed: Counter[str] = Counter()
        types: Counter[str] = Counter()
        notes: list[str] = []
        while walk:
            folder, above, rules, out = walk.pop()
            try:
                with os.scandir(folder) as opened:
                    entries = list(opened)
            except (FileNotFoundError, NotADirectoryError):  # gone since its parent was read, or a junction to nothing
                missed.add(folder.parent)
                continue
            except PermissionError as error:
                if folder == self.folder:
                    raise
                rel = folder.relative_to(self.folder).as_posix()
                if not out or any(taken.casefold().startswith(f"{rel.casefold()}/") for taken in followed):
                    self.unread[rel] = error.strerror or str(error)
                continue
            at = folder.relative_to(self.folder).parts
            if out != "dependencies":
                held = {e.name for e in entries if e.is_file(follow_symlinks=False)}
                if self.ignore and at and ignoring.installed(folder, held):
                    out = "dependencies"
                elif out != "exclude":
                    rules = (*rules, *ignoring.read(folder, held, len(at), self.ignore and not out))
            tried = (*sorted(rules, key=lambda rule: rule.why == "exclude"), *self.exclude)
            self._rules[at] = tried, out
            for entry in entries:
                path = folder / entry.name
                if entry.name.startswith(".") or entry.is_symlink():  # a link could lead outside the folder
                    continue
                is_dir, names = entry.is_dir(), (*at, entry.name)
                why = self._why(tried, names, is_dir, out)
                if is_dir:
                    try:
                        real = path.resolve()  # a Windows junction is no symbolic link, and leads outside as one does
                    except RuntimeError as error:  # a loop of links, before Python 3.13
                        raise OSError(str(error)) from error
                    if why and real != above[-1] / entry.name:  # only counted: a junction there (pnpm makes many) is not followed
                        continue
                    if real in above:
                        raise OSError(f"a junction leads back to a folder that holds it: {path}")
                    if real.is_relative_to(self.folder):
                        walk.append((path, (*above, real), rules, why))
                elif not entry.name.startswith("~$"):
                    suffix, rel = path.suffix.lower(), "/".join(names)
                    if readable is not None and suffix not in readable:
                        (passed if why else types)[why or suffix] += 1
                    elif why and rel not in followed and not self._same(folded.get(rel.casefold()), path):
                        passed[why] += 1
                        if why != "dependencies":
                            self._out.append(path)
                        if why == "gitignore" and suffix in (".md", ".markdown"):
                            notes.append(rel)
                    else:
                        if why:
                            passed["followed"] += 1
                            self._left.add(rel)
                        files.append(path)
        notes.sort(key=lambda rel: (rel.count("/"), rel))
        named = notes[:NAMED] + ([f"and {len(notes) - NAMED} more"] if len(notes) > NAMED else [])
        said = {**passed, "types": dict(types.most_common()), "notes": named}
        self.passed_over = {why: value for why, value in said.items() if value}
        found: dict[str, str] = {}
        for path in sorted(files):
            try:
                info = path.stat()
            except FileNotFoundError:  # gone since the walk began
                missed.add(path.parent)
                continue
            if stat.S_ISREG(info.st_mode):
                found[path.relative_to(self.folder).as_posix()] = _version(info)
        for folder in {self.folder, *missed}:  # a network drive that drops may answer "not found": these must still open
            _open(folder)
        return found

    def _why(self, tried: tuple[ignoring.Rule, ...], names: tuple[str, ...], is_dir: bool, out: str) -> str:
        """Why a path is left out, "" when it is not; `out` is why its folder is."""
        if self.ignore and (names[-1] == ignoring.MODULES if is_dir else names[-1] in ignoring.LOCKS):
            return "dependencies"
        return ignoring.reason(tried, names, is_dir, out)

    def _like_gone(self, gone: Collection[str]) -> dict[str, str]:
        """{relative POSIX path: version} of the files left out that end as one of those gone does."""
        suffixes, found = {PurePath(rel).suffix.lower() for rel in gone}, {}
        for path in self._out:
            if path.suffix.lower() in suffixes:
                with contextlib.suppress(OSError):
                    found[path.relative_to(self.folder).as_posix()] = _version(path.stat())
        return found

    def _same(self, old: str | None, path: Path) -> bool:
        """Whether `old`, a path in other letters, is the same file: on Windows and macOS, one renamed in its letter case only."""
        with contextlib.suppress(OSError):
            return old is not None and os.path.samefile(self.folder / old, path)
        return False

    def _left_out(self, rel: str) -> bool:
        """Whether the rules of the last listing leave out a path that is gone, as far down as its folders are there."""
        names = tuple(rel.split("/"))
        there = next(n for n in range(len(names) - 1, -1, -1) if names[:n] in self._rules)
        tried, why = self._rules[names[:there]]
        for n in range(there + 1, len(names) + 1):
            why = self._why(tried, names[:n], n < len(names), why)
        return bool(why)

    def _check_unread(self, taken: Collection[str]) -> None:
        """Raise if a document of `taken` is under a folder that could not be opened: it may be there still."""
        for folder, why in self.unread.items():
            if any(rel.casefold().startswith(f"{folder.casefold()}/") for rel in taken):
                raise PermissionError(f"{self.folder / folder} cannot be opened ({why}) and documents were taken from it")

    def _check_readable(self, folder: Path, known: set[Path]) -> None:
        """Raise unless the nearest folder there is, from `folder` up to the source folder, can be read."""
        while folder not in known:
            try:
                _open(folder)
            except (FileNotFoundError, NotADirectoryError) as error:
                if folder == self.folder:
                    raise
                if isinstance(error, FileNotFoundError):
                    try:
                        os.lstat(folder)
                    except (FileNotFoundError, NotADirectoryError):
                        pass
                    else:  # there, and not to be opened: a junction to a disk that is away
                        raise
                folder = folder.parent
            else:
                known.add(folder)

    def _fields(self, rel: str) -> dict[str, Any]:
        return dict(self.fields(PurePosixPath(rel))) if self.fields else {}

    def _origin(self, rel: str, version: str) -> Origin:
        path = self.folder / rel
        modified = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")
        return Origin(self.name, self.account, rel, link=str(path), version=version, modified=modified)


def after_rebuild(cursor: str) -> str | None:
    """A folder's cursor for the same wiki made again: the names it holds, each to be looked at again, so that a file gone meanwhile is
    found gone by the same checks as ever. None for a cursor that is not a folder's."""
    try:
        seen = json.loads(cursor)
        ours = all(re.fullmatch(rf"({REBUILT})?-?\d+-\d+\*?", version) for version in seen.values())
    except (ValueError, TypeError, AttributeError):
        return None
    return json.dumps({rel: REBUILT + version.removeprefix(REBUILT) for rel, version in seen.items()}) if ours else None


def _size(version: str) -> str:
    return version.rpartition("-")[2]


def _version(info: os.stat_result) -> str:
    return f"{info.st_mtime_ns}-{info.st_size}"


def _open(folder: Path) -> None:
    with os.scandir(folder) as entries:
        next(entries, None)
