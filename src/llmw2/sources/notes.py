# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""`import_notes`: a folder whose Markdown files are notes already (another OKF wiki, an Obsidian vault) taken into the wiki as they are,
with no model call: folders, links, properties and days too. The folder is only read.

The notes go in one folder of the wiki, closed to automatic filing: `search` and `ask` read them, and no filing merges a text into
them. Imported again, the folder brings what changed in it; a note changed here meanwhile is left as it is, and said. Everything is
written in one section of the store: a failure, or a process that dies in it, leaves the wiki as it was.

What a file says of itself is data. Its properties other than the title, the description and the tags go under `fields`; it gets a new
`id`; its update arcs hold between the notes of the same folder only; it may say that it is external, never that it is not.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import ctypes
import itertools
import json
import os
import posixpath
import re
import unicodedata
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote

from llmw2.bundle import txn
from llmw2.bundle.check import _LINK as CHECKED
from llmw2.bundle.document import OKFDocument, OKFDocumentError
from llmw2.bundle.files import extract_text
from llmw2.bundle.origin import Origin, content_hash
from llmw2.bundle.store import _descriptions, authored, body_hash, current_author, now_iso, write_atomic
from llmw2.bundle.tree import (
    ARC_TYPES,
    AS_NOTES,
    CHANGED_BY,
    CHANGES,
    CODE,
    INDEX,
    LOG,
    NOTE_TYPE,
    RAW,
    REMOVED,
    SOURCE_TYPE,
    WITH_NOTES,
    Folder,
    Note,
    arcs_of,
    join_see_also,
    latest_source,
    link_target,
    note_dir,
    note_sources,
    rel_link,
    slugify,
    split_see_also,
)
from llmw2.errors import InputError
from llmw2.sources.local import LocalFolderSource
from llmw2.sources.sync import SyncReport, _load_cursor, _state_path

if TYPE_CHECKING:
    from llmw2.wiki import Wiki

SUMMARY_CHARS = 200  # of a note with no description: the start of its first paragraph
TITLE_CHARS = 200
VALUES_MOST = 10_000  # values in the properties of a file (YAML aliases can make billions of a few lines)
DEEPEST = 50
PATH_CHARS = 160  # where a path ends at 260 characters (`_short_paths`) no folder of a longer one is opened: its notes go in the one above
DECLARED = 500  # files told to the undo log in one record

_DEST = r"<[^<>\n]{1,1000}>|(?:[^()<>\s]|\([^()\s]{0,200}\)){1,1000}"
# [[note]], [[note|text]], [[note#heading]], ![[note]]; the "](note.md)" of a Markdown link; "[name]: note.md"
_LINK = re.compile(
    r"!?\[\[(?P<wiki>[^\[\]|\n]{1,500}?)(?:\\?\|(?P<label>(?:(?!\]\]|\[\[)[^\n]){0,500}))?\]\]"
    rf"|\]\((?P<dest>{_DEST})(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'))?[ \t]*\)"
    rf"|^(?P<name> {{0,3}}\[(?!\^)[^\]\n]{{1,200}}\]:[ \t]*)(?P<ref>{_DEST})",
    re.MULTILINE,
)
_ELSEWHERE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:|//|#")  # the start of a link to no file of the folder: a URL, a heading of the page
_TAG = re.compile(r"(?<!\S)#([^\s#,.;:!?'\"()\[\]{}<>|\\`~@$%^&*+=]+)")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}(?!\d)")
_NO_PROSE = re.compile(r"\s*(?:$|#|>|\||!\[|<|%%|---|\*\*\*|```|~~~|\$\$|\^)")
_MARKUP = re.compile(r"!?\[([^\]]*)\]\([^)]*\)|!?\[\[(?:[^\]|]*\|)?([^\]]*)\]\]|[*_=`~]{2,}|^\s*(?:[-*+]|\d+[.)])\s+(?:\[.\]\s+)?")


@dataclass
class ImportReport(SyncReport):
    """What `import_notes` did. `created`: notes new here; `removed`: notes whose file is gone, left here; `skipped`: files that are no
    notes, not copied; `errors`: files that could not be read, and notes changed both here and in the folder, left as they are."""

    updated: int = 0  # the file changed and the note here did not: written again, its earlier version archived
    links: int = 0  # links to a note of the folder: they lead to it here
    ambiguous_links: int = 0  # of these, those by a name more than one note has
    attachments: int = 0  # links to a file that is not a note, left as written
    broken_links: int = 0  # links to nothing in the folder, left as written
    broken_properties: int = 0  # files whose block of properties cannot be read: kept as text, at the start of the note
    folder: str = ""  # where the notes are


def import_notes(
    wiki: Wiki, folder: Path, *, into: str | None = None, external: bool = False, routable: bool = False, author: str | None = None
) -> ImportReport:
    """Take the notes of `folder` into the wiki as they are (see the module), or bring what changed since the last time.

    `into`: the folder of the wiki they go in; by default one of its own at the top, named as `folder`. `external`: the notes are
    somebody else's, neither said nor written by the user (as for `Wiki.remember`), and stay so at the next import; otherwise they are
    taken for the user's, as `sync` does. `routable`: the folder made for them is open to automatic filing (a document gets a note of
    its own beside them)."""
    source = _NotesFolder(folder)
    wiki.store.recover(blocking=False)  # a move that a process died in is undone before the notes here are read
    was = json.loads(_load_cursor(_state_path(wiki, source)) or "{}").get("files", {})
    kept = {note.id for note in wiki.store.load().all_notes()} if was else set()
    source.followed = {rel for rel, entry in was.items() if entry[1] in kept}  # not a note deleted here
    here, bundle = Path(source.account), wiki.cfg.bundle.resolve()
    if here.is_relative_to(bundle) or bundle.is_relative_to(here):
        raise InputError(f"{folder} and the wiki are one inside the other: import a folder apart from it")
    report = ImportReport()
    state = json.loads(_load_cursor(_state_path(wiki, source)) or "{}")
    vault = _Vault(source, external or state.get("external") is True, report)  # as in `sync`, the mark is not lost without the flag
    wiki.init()
    with authored(author or current_author() or wiki.author), wiki.store.session(), wiki.store.lock():
        _Import(wiki, source, vault, report).run(into, routable)
    return report


class _NotesFolder(LocalFolderSource):
    name = "notes"

    def __init__(self, folder: Path) -> None:
        super().__init__(folder, ignore=False)  # its `.llmwikiignore` files count all the same
        if os.name == "nt" and not self.account.startswith("\\\\"):
            self.folder = Path("\\\\?\\" + self.account)  # a path longer than 260 characters is read too


@dataclass
class _File:
    """A note of the folder as read: `hash` changes with its text, with what its links lead to and with the sources it cites."""

    rel: str
    version: str
    text: str
    title: str
    description: str
    tags: list[str]
    fields: dict[str, Any]
    body: str
    day: str | None
    external: bool
    raws: list[tuple[str, str]] = field(default_factory=list)  # the sources it cites in the folder's own raw/, with the id of each
    arcs: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    hash: str = ""


def _short_paths() -> bool:
    """Whether this system refuses a path of 260 characters (Windows, unless its long paths are turned on)."""
    return os.name == "nt" and not ctypes.WinDLL("ntdll").RtlAreLongPathsEnabled()  # type: ignore[attr-defined,unused-ignore]


def _key(path: str) -> str:
    """A path or a name as links are compared: whatever the letter case and the form of the accents."""
    return unicodedata.normalize("NFC", path).casefold()


def _line(value: Any, most: int) -> str:
    return " ".join(str(value).split())[:most].strip() if isinstance(value, str | int | float) else ""


def _plain(value: Any, room: Iterator[int], deep: int = 0) -> Any:
    """A value of the properties as YAML and JSON hold it; OKFDocumentError past VALUES_MOST, or DEEPEST one in another."""
    if next(room, None) is None or deep > DEEPEST:
        raise OKFDocumentError("too many values in the frontmatter")
    if isinstance(value, dict):
        return {str(k): _plain(v, room, deep + 1) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_plain(v, room, deep + 1) for v in value]
    return value if value is None or isinstance(value, str | int) else str(value)


def _says_external(props: dict[str, Any]) -> bool:
    """Whether a file says it is external, at its top or in one of its `sources`; outside an OKF wiki a value is the word written."""
    return any(str(entry.get("external")).lower() in ("true", "yes") for entry in (props, *note_sources(props)))


def _day(value: Any) -> str | None:
    if m := _DAY.match(str(value or "")):
        try:
            return date.fromisoformat(m[0]).isoformat()
        except ValueError:
            return None
    return None


class _Vault:
    """The folder read whole, before the wiki is locked: its notes, the raw copies of an OKF wiki, and what each link leads to."""

    def __init__(self, source: LocalFolderSource, external: bool, report: ImportReport) -> None:
        self.source, self.external, self.report = source, external, report
        self.listing = source._listing(None, source.followed or ())
        report.passed_over = source.passed_over
        self.notes: dict[str, _File] = {}
        self.raws: dict[str, OKFDocument] = {}
        self.raw_hashes: dict[str, str] = {}
        self._by_name: dict[str, list[str]] = {}  # name of a note -> the notes that have it
        self._by_alias: dict[str, list[str]] = {}
        try:
            self.okf = INDEX in self.listing and "okf_version" in OKFDocument.read(source.folder / INDEX).frontmatter
        except OKFDocumentError:
            self.okf = False
        files = [rel for rel in self.listing if rel.lower().endswith(".md")]
        self._files = {_key(rel) for rel in self.listing if not rel.lower().endswith(".md")}
        self._file_names = {f.rpartition("/")[2] for f in self._files}
        report.skipped = len(self.listing) - len(files)
        for rel in sorted(files, key=lambda rel: not rel.startswith(f"{RAW}/")):  # the raw copies first: the notes cite them
            if self.okf and PurePosixPath(rel).name in (INDEX, LOG):  # what they hold is made again
                continue
            try:
                rel.encode()  # a name that is no text (possible on Linux) cannot be written in the wiki's files
                text = extract_text((source.folder / rel).read_bytes(), rel)
            except (OSError, InputError, UnicodeError) as e:
                report.errors.append((rel.encode("utf-8", "backslashreplace").decode(), str(e)))
                continue
            if self.okf and rel.startswith(f"{RAW}/") and self._is_raw_copy(rel, text):
                continue
            self.notes[rel] = self._file(rel, text, external)
        for rel in sorted(self.notes):
            self._by_name.setdefault(_key(PurePosixPath(rel).stem), []).append(rel)
            aliases = self.notes[rel].fields.get("aliases")
            for alias in aliases if isinstance(aliases, list) else [aliases]:
                if isinstance(alias, str) and alias:
                    self._by_alias.setdefault(_key(alias), []).append(rel)
        self._exact = {_key(rel): rel for rel in reversed(sorted(self.notes))}
        for doc in self.notes.values():
            leads: list[str | None] = []
            self.rewrite(doc, lambda rel, _anchor, leads=leads: leads.append(rel), report)
            told = [doc.text, leads, doc.external, [(raw, self.raw_hashes[raw]) for raw, _ in doc.raws]]
            doc.hash = content_hash(json.dumps(told, ensure_ascii=False))

    def _is_raw_copy(self, rel: str, text: str) -> bool:
        try:
            doc = OKFDocument.parse(text)
        except OKFDocumentError:
            return False
        if doc.frontmatter.get("type") != SOURCE_TYPE:
            return False
        self.raws[rel], self.raw_hashes[rel] = doc, content_hash(text)
        return True

    def _file(self, rel: str, text: str, external: bool) -> _File:
        stem = PurePosixPath(rel).stem
        try:  # an OKF wiki's values as it reads them, anybody else's as they are written
            doc = OKFDocument.parse(text, as_written=not self.okf)
            props = _plain(doc.frontmatter, iter(range(VALUES_MOST)))
        except OKFDocumentError:
            doc, props = OKFDocument({}, text), {}
            self.report.broken_properties += 1
        title = _line(props.get("title"), TITLE_CHARS)
        description = _line(props.get("description"), 2 * SUMMARY_CHARS)
        tags = props.get("tags") or props.get("tag") or []
        tags = [str(t).strip().lstrip("#") for t in (re.split(r"[,\s]+", tags) if isinstance(tags, str) else tags)]
        out = _File(rel, self.listing[rel], text, title or _line(stem, TITLE_CHARS), description, tags, {}, doc.body, None, external)
        kept = {k: v for k, v in props.items() if k not in ("title", "description", "tags", "tag")}
        out.day = _day(kept.get("date")) or _day(stem)
        if self.okf:
            own = kept.pop("fields", None)
            if kept.get("type") == NOTE_TYPE:
                del kept["type"]
            out.external = external or _says_external(props)
            for n, entry in enumerate(note_sources(props), 1):
                raw = str(entry.get("resource") or "").lstrip("/")
                if raw in self.raws:
                    out.raws.append((raw, str(entry.get("id") or f"s{n}")))
                    out.external = out.external or self.raws[raw].frontmatter.get("external") is True
            if len(out.raws) == len(note_sources(props)):
                kept.pop("sources", None)  # each is cited here too: nothing more to say of them
            for key in (CHANGES, CHANGED_BY):
                if out_arcs := arcs_of(props, key):
                    out.arcs[key] = out_arcs
                kept.pop(key, None)
            kept.update(own if isinstance(own, dict) else {})
        else:
            out.external = external or _says_external(props)
            tags += [t for t in _TAG.findall(CODE.sub(" ", doc.body)) if not t.replace("/", "").isdigit()]
        cased: dict[str, str] = {}
        for tag in tags:
            cased.setdefault(_key(tag), tag)
        out.tags, out.fields = [t for t in cased.values() if t], kept
        return out

    def lead(self, link: str, here: str, *, relative: bool) -> tuple[str | None, str]:
        """The note a link of `here` leads to, and what it is: "note", "ambiguous" (the nearest of the notes of that name), "file" or
        "broken". A path from the note (a Markdown link) or from the top of the folder, else the end of one: a name alone finds the note
        wherever it is, first in the folder of `here` and below, then by the shortest path."""
        key = _key(link.strip())
        base = _key(note_dir(here))
        near = posixpath.normpath(posixpath.join(base, key))
        climbs = key.startswith(("./", "../"))
        paths = [near] if climbs else [near, key.lstrip("/")] if relative and not key.startswith("/") else [key.lstrip("/")]
        for path in paths:
            for name in (path, f"{path}.md"):
                if name in self._exact:
                    return self._exact[name], "note"
        if any(path in self._files for path in paths) or (not climbs and key in self._file_names):
            return None, "file"
        wanted = key.lstrip("/").removesuffix(".md")
        named = self._by_name.get(wanted.rpartition("/")[2], [])
        found = [] if climbs else [rel for rel in named if f"/{_key(rel)[:-3]}".endswith(f"/{wanted}")]
        found = found or self._by_alias.get(key, [])
        if not found:
            return None, "broken"
        under = f"{base}/" if base else ""
        best = min(found, key=lambda rel: (not _key(rel).startswith(under), rel.count("/"), len(rel), rel))
        return best, "note" if len(found) == 1 else "ambiguous"

    def rewrite(self, doc: _File, to: Any, report: ImportReport | None = None) -> str:
        """The body of `doc` with each link to a note of the folder as a Markdown link to what `to` gives for the note (None: the link stays
        as written, as any other does); code is left as it is. With `report` the links are counted."""
        code = [(m.start(), m.end()) for m in CODE.finditer(doc.body)]
        at = 0

        def put(m: re.Match[str]) -> str:
            nonlocal at
            while at < len(code) and code[at][1] <= m.start():
                at += 1
            if at < len(code) and code[at][0] <= m.start():
                return m[0]
            wiki = m["wiki"]
            link = wiki if wiki is not None else (m["dest"] or m["ref"]).strip("<>")
            path, _, anchor = link.partition("#")
            if wiki is None:
                if _ELSEWHERE.match(link):
                    return m[0]
                path, anchor = unquote(path), unquote(anchor)
            label = (m["label"] or " > ".join(p.strip() for p in [path, *anchor.split("#")] if p.strip())) if wiki is not None else ""
            anchor = "#" + re.sub(r"[\s()<>\[\]%#]", lambda c: quote(c[0]), anchor.strip()) if anchor.strip() else ""
            label = label.replace("[", "(").replace("]", ")").strip()
            if not path.strip():  # a heading of this page
                return f"[{label}]({anchor})" if anchor else m[0]
            rel, kind = self.lead(path, doc.rel, relative=wiki is None)
            if report is not None:
                report.links += rel is not None
                report.ambiguous_links += kind == "ambiguous"
                report.attachments += kind == "file"
                report.broken_links += kind == "broken"
            new = to(rel, anchor)
            if new is None:
                return m[0]
            return f"[{label}]({new})" if wiki is not None else f"]({new})" if m["dest"] else m["name"] + new

        return _LINK.sub(put, doc.body)


class _Import:
    """The writing of a `_Vault` into the wiki, the lock held.

    What was taken is kept in the state file of the folder, next to the cursors of `sync`: where each folder of it is here (`dirs`); for
    each note (`files`) its hash, the id of the note here, the raw copy it cites last and a hash of its title, summary, tags and
    fields; for each source (`raws`) its hash and the raw copy here."""

    def __init__(self, wiki: Wiki, source: _NotesFolder, vault: _Vault, report: ImportReport) -> None:
        self.wiki, self.store, self.source, self.vault, self.report = wiki, wiki.store, source, vault, report
        self.root = self.store.load()
        self.taken: dict[str, set[str]] = {}  # folder -> the names of files given in this import
        self.tried: dict[tuple[str, str], int] = {}
        self.folders: dict[str, Folder] = {}  # folder of the source -> the one here
        self.touched: dict[str, Folder] = {}  # the folders here whose index is to be written
        self.log: list[tuple[str, str, str | None, str | None]] = []
        self.now = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")

    def run(self, into: str | None, routable: bool) -> None:
        path = _state_path(self.wiki, self.source)
        was = _load_cursor(path) or "{}"
        state = json.loads(was)
        self.dirs: dict[str, str] = state.get("dirs", {})
        self.raws: dict[str, list[str]] = state.get("raws", {})
        files: dict[str, list[str]] = state.get("files", {})
        self.source._check_unread(files)
        self.report.warnings = sorted(self.source.unread.items())
        by_id = {n.id: n for n in self.root.all_notes() if n.id}
        held = {rel: by_id[entry[1]] for rel, entry in files.items() if entry[1] in by_id}
        gone = {files[rel][0]: rel for rel in held if rel not in self.vault.notes}
        for rel, doc in self.vault.notes.items():
            if rel not in held and (old := gone.pop(doc.hash, None)) is not None:  # the same note under another name
                held[rel], files[rel] = held.pop(old), ["", *files.pop(old)[1:]]
        files = {rel: files[rel] for rel in held}  # a note deleted here comes back as long as its file is there
        self.report.removed = sum(rel not in self.vault.listing for rel in held)  # one that cannot be read is in errors
        self.report.unchanged = sum(rel in held and files[rel][0] == doc.hash for rel, doc in self.vault.notes.items())
        work = []
        for rel, doc in sorted(self.vault.notes.items()):
            if rel in held and files[rel][0] == doc.hash:
                continue
            if rel in held and not _as_imported(held[rel], files[rel]):
                self.report.errors.append((rel, f"changed in the folder and here too: /{held[rel].rel} is left as it is"))
                continue
            work.append(doc)
        top = self._top(into, state.get("into"), bool(held), routable, make=any(doc.rel not in held for doc in work))
        self.report.folder = f"/{top}"
        paths = {rel: note.rel for rel, note in held.items()}
        for doc in work:
            if doc.rel not in held:
                folder = self._folder(note_dir(doc.rel))
                name = slugify(self.wiki._redacted(PurePosixPath(doc.rel).stem))
                paths[doc.rel] = f"{folder.rel}/{self._free(folder.path, name)}.md"
        copies = {doc.rel: self._copies(doc) for doc in work}
        self._declare(
            [self.store.root / raw for made in copies.values() for raw in made] + [self.store.root / paths[d.rel] for d in work],
            [held[d.rel].path for d in work if d.rel in held],
        )
        known = set(paths.values())
        for doc in work:
            files[doc.rel] = self._write(doc, held.get(doc.rel), paths, known, list(copies[doc.rel].values()))
        for folder in self.touched.values():
            folder.notes.sort(key=lambda n: os.path.normcase(n.path.name))
            self.store.write_index(folder)
        if work:
            text = f"{self.report.created} new, {self.report.updated} changed, from {self.source.account}"
            self.store.append_logs([*self.log, ("Imported notes", text, f"{top}/{INDEX}", f"/{top}")])
        kept = {"into": top, "external": self.vault.external, "dirs": self.dirs, "raws": self.raws, "files": files}
        now = json.dumps(kept, ensure_ascii=False, sort_keys=True)
        if now != was:
            txn.mkdir(path.parent, parents=True, exist_ok=True)
            write_atomic(path, json.dumps({"cursor": now}))

    # -- where the notes go ---------------------------------------------------

    def _top(self, into: str | None, before: str | None, held: bool, routable: bool, *, make: bool) -> str:
        """The folder of the import, made if there is none."""
        name = self.wiki._redacted(Path(self.source.account).name)
        parts = [slugify(p, max_len=40, fallback="notes") for p in (into or before or name).split("/") if p.strip()]
        if not parts:
            raise InputError("the notes go in a folder of the wiki, not at its top: name one")
        folder = self.root.find("/".join(parts))
        if folder is not None and not (into or before):
            raise InputError(f"{folder.label} is there already: say in which folder the notes go (into)")
        if folder is None and held and make and not into:
            raise InputError(f"/{'/'.join(parts)}, where the notes of this folder were, is not there any more: say where they go (into)")
        if folder is None and make:
            folder = self.root
            for n, part in enumerate(parts, 1):
                words = f'Notes imported from "{name}".' if n == len(parts) else "Imported notes."
                folder, _ = self.store.create_folder(folder, part, words, log_it=False, routable=routable or n < len(parts))
        if folder is not None:
            self.folders[""] = folder
        return folder.rel if folder is not None else "/".join(parts)

    def _folder(self, rel: str) -> Folder:
        """The folder here of a folder of the source: the one it had, else a new one under that of its parent."""
        if rel in self.folders:
            return self.folders[rel]
        folder = self.root.find(self.dirs[rel]) if rel in self.dirs else None
        if folder is None:
            parent = self._folder(note_dir(rel))
            used = {f.rel for f in self.folders.values()} | set(self.dirs.values())
            name, words = PurePosixPath(rel).name, _descriptions(self.source.folder / note_dir(rel)) if self.vault.okf else {}
            slug = slugify(self.wiki._redacted(name), max_len=40, fallback="folder")
            slugs = (slug if n == 1 else f"{slug}-{n}" for n in range(1, 10_000))
            free = next(s for s in slugs if (old := parent.subfolder(s)) is None or old.rel not in used)  # two folders are not made one
            if _short_paths() and len(str(parent.path / free)) > PATH_CHARS:
                folder = parent
            else:
                text = self.wiki._redacted(words.get(name) or f'Notes of the folder "{rel}".')
                if self.vault.external:  # a folder has no mark: nothing somebody else wrote describes it
                    text = "Notes from outside, neither written nor confirmed by the user."
                folder, _ = self.store.create_folder(parent, free, text, log_it=False)
        self.folders[rel], self.dirs[rel] = folder, folder.rel
        return folder

    def _free(self, folder: Path, slug: str) -> str:
        """`slug`, numbered when a file of the folder, or one given in this import, has it (as `WikiStore.unique_slug`, without trying
        again the numbers it tried)."""
        taken = self.taken.setdefault(str(folder), set())
        n = self.tried.get((str(folder), slug), 1)
        while (name := slug if n == 1 else f"{slug}-{n}") in taken or (folder / f"{name}.md").exists():
            n += 1
        self.tried[str(folder), slug] = n
        taken.add(name)
        return name

    # -- what is written ------------------------------------------------------

    def _copies(self, doc: _File) -> dict[str, dict[str, Any]]:
        """`doc`'s entries of `sources`, by the path of the raw copy each cites: those of the sources it cites in an OKF wiki, which come
        with it, else one of the file itself, whole. The copies not here yet are only named, for `_declare`."""
        out: dict[str, dict[str, Any]] = {}
        for rel, ident in doc.raws or [(doc.rel, "s1")]:
            title = doc.title if not doc.raws else str(self.vault.raws[rel].frontmatter.get("title") or PurePosixPath(rel).stem)
            digest = self.vault.raw_hashes[rel] if doc.raws else content_hash(doc.text)
            entry = self.raws.get(rel, ["", ""])
            if entry[0] != f"{digest}{doc.external}" or not (self.store.root / entry[1]).is_file():
                name = self._free(self.store.root / RAW, f"{self.now}-{slugify(self.wiki._redacted(title), max_len=40)}")
                entry = self.raws[rel] = [f"{digest}{doc.external}", f"{RAW}/{name}.md"]
            out[entry[1]] = {"id": ident, "resource": f"/{entry[1]}", "title": title, "rel": rel}
        return out

    def _declare(self, new: list[Path], changed: list[Path]) -> None:
        """Tell the undo log of the files to come (a path of `new` that is there is left out), many at a time and not one by one, each
        with a flush of its own."""
        if new and (section := txn.current()) is not None:
            section.declare(extend=[self.store.root / LOG])
            for i in range(0, len(new), DECLARED):
                section.declare(new=new[i : i + DECLARED], images=changed[i : i + DECLARED])

    def _raw(self, doc: _File, source: dict[str, Any]) -> dict[str, Any]:
        """Save the raw copy an entry of `_copies` names, if it is not here, and give the entry as the note holds it."""
        rel = source.pop("rel")
        old = self.vault.raws[rel].frontmatter if doc.raws else {"event_day": doc.day}
        text = self.vault.raws[rel].body if doc.raws else doc.text
        when = {k: str(old[k]) for k in ("event_at", "event_day") if _day(old.get(k))}
        author = _line(old.get("author"), 60)
        if doc.external:  # somebody else's text does not sign itself, nor make itself the latest word with a day to come
            when, author = {k: v for k, v in when.items() if v[:10] <= now_iso()[:10]}, ""
        path = Path(self.source.account) / rel
        mtime = int(self.vault.listing[rel].partition("-")[0]) / 1e9
        origin_was = old.get("origin")
        was = origin_was if isinstance(origin_was, dict) else {}
        origin = Origin(
            LocalFolderSource.name, self.source.account, rel, link=str(path), version=self.vault.listing[rel],
            modified=_line(was.get("modified"), 40) or datetime.fromtimestamp(mtime, UTC).isoformat(timespec="seconds"),
        )
        if not (self.store.root / source["resource"].lstrip("/")).is_file():
            self.store.save_raw(
                text, title=source["title"], resource=_line(old.get("resource"), 500) or str(path), origin=origin,
                slug=PurePosixPath(source["resource"]).stem, event_at=when.get("event_at"), event_day=when.get("event_day"),
                external=doc.external, author=author or None,
            )
        out = {**source, "hash": content_hash(text), **when}
        if doc.external:
            out["external"] = True
        if author:
            out["author"] = author
        return {**out, "steps": {"name": WITH_NOTES if doc.raws else AS_NOTES}}  # the note is known by it (`is_imported`)

    def _write(self, doc: _File, note: Note | None, paths: dict[str, str], known: set[str], sources: list[dict[str, Any]]) -> list[str]:
        """Write the note of `doc` (`note`: the one it made before) and its line of the log; what the state keeps of it."""
        rel = paths[doc.rel]
        body = self.vault.rewrite(doc, lambda to, anchor: rel_link(note_dir(rel), paths[to]) + anchor if to in paths else None)
        body = _no_dead_links(body, rel, known)
        sources = [self._raw(doc, s) for s in sources]
        fm: dict[str, Any] = {
            "type": NOTE_TYPE,
            "id": uuid.uuid4().hex[:12],
            "title": self.wiki._redacted(doc.title),
            "description": self.wiki._redacted(doc.description or _summary(body)),
            "tags": doc.tags,
            "generated": {"by": self.store.actor, "at": now_iso(), "body_hash": body_hash(split_see_also(body)[0])},
            "sources": sources,
        }
        if doc.fields:
            fm["fields"] = doc.fields
        for key, arcs in doc.arcs.items():
            if mapped := [arc for a in arcs if (arc := self._arc(a, paths))]:
                fm[key] = mapped
        if note is None:
            folder = self.folders[note_dir(doc.rel)]
            note = Note(self.store.root / rel, rel, fm, body.rstrip("\n") + "\n", folder)
            self.store._save(note, add=True)
            self.touched[folder.rel] = folder
            self.report.created += 1
        else:
            shown = (note.title, note.summary)
            if isinstance(made := note.frontmatter.get("generated"), dict):  # with the keys somebody else put there
                fm["generated"] = {**made, **fm["generated"]}
            fm["id"], fm["previous_version"] = note.id, self.store.archive_note(note)
            now, used = {s["resource"] for s in sources}, {s["id"] for s in sources}
            before = [dict(s) for s in note_sources(note.frontmatter) if s.get("resource") not in now]  # cited still, as by any note
            free = (f"s{n}" for n in itertools.count(1) if f"s{n}" not in used)
            fm["sources"] = [{**s, "id": next(free)} for s in before] + sources
            main, entries = split_see_also(body)
            links = {link for e in entries for link in _LINK.findall(e)}
            entries += [e for e in split_see_also(note.body)[1] if not links.intersection(_LINK.findall(e))]  # those the wiki added
            for key in (CHANGES, CHANGED_BY):  # with the arcs the wiki made since, with notes of its own
                if theirs := [arc for arc in arcs_of(note.frontmatter, key, (*ARC_TYPES, REMOVED)) if arc["note"] not in known]:
                    fm[key] = [*fm.get(key, []), *theirs]
            note.frontmatter = {**{k: v for k, v in note.frontmatter.items() if k not in ("fields", CHANGES, CHANGED_BY)}, **fm}
            note.body = join_see_also(main, entries)
            self.store._save(note)
            if note.folder is not None:
                self.touched[note.folder.rel] = note.folder
            if (note.title, note.summary) != shown:
                self.store._refresh_see_also(note)
            self.report.updated += 1
        title = note.title.replace("[", "(").replace("]", ")")
        self.log.append(("Imported", f"from {doc.rel}", rel, title))
        return [doc.hash, str(note.id), sources[-1]["resource"], _shown(note)]

    def _arc(self, arc: dict[str, Any], paths: dict[str, str]) -> dict[str, Any] | None:
        """An update arc of an OKF wiki between two of its notes, as it is here; None if one of them did not come."""
        if arc["note"] not in paths or arc["type"] not in ARC_TYPES:
            return None
        out = {"note": paths[arc["note"]], **{k: _line(arc[k], TITLE_CHARS) for k in ("type", "title", "on", "of_title") if arc.get(k)}}
        if of := str(arc.get("of") or "").lstrip("/"):
            if of not in self.raws:
                return None
            out["of"] = f"/{self.raws[of][1]}"
        return out


def _shown(note: Note) -> str:
    """A hash of what the import writes outside the body, as the file of the note holds it: title, summary, tags and fields."""
    front = OKFDocument.read(note.path).frontmatter
    return content_hash(repr([front.get(key) for key in ("title", "description", "tags", "fields")]))


def _as_imported(note: Note, entry: list[str]) -> bool:
    """Whether a note is still as the import wrote it, by its `entry` in the state: no hand and no filing changed it since."""
    raw, shown = entry[2], entry[3]
    if _shown(note) != shown:
        return False
    generated, last = note.frontmatter.get("generated"), latest_source(note.frontmatter)
    saved = generated.get("body_hash") if isinstance(generated, dict) else None
    return saved == body_hash(note.main_body()) and last is not None and last.get("resource") == raw


def _no_dead_links(body: str, rel: str, known: set[str]) -> str:
    """`body` with a space in each "](x.md)" that leads to no note of the import, so that it is text and no longer a link."""
    bare = CODE.sub(lambda m: " " * len(m[0]), body)
    dead = [m.start() for m in CHECKED.finditer(bare) if "://" not in m[1] and link_target(rel, m[1]) not in known]
    for at in reversed(dead):
        body = f"{body[: at + 1]} {body[at + 1 :]}"
    return body


def _summary(body: str) -> str:
    """The start of the first paragraph of a note, without its markup; "" for a note that has none."""
    fence = False
    for line in body[:20_000].split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        if fence or _NO_PROSE.match(line):
            continue
        text = " ".join(_MARKUP.sub(lambda m: m[1] or m[2] or "", line[: 5 * SUMMARY_CHARS]).split())
        if text:
            return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS].rsplit(" ", 1)[0] + "…"
    return ""
