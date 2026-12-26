# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The wiki as a tree in memory: notes, folders, their links, and the OKF index lines they are read from.

Pure: nothing here touches the disk, `store.WikiStore` reads and writes it.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import bisect
import os
import posixpath
import re
import unicodedata
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llmw2.bundle.document import OKFDocument, OKFDocumentError

INDEX, LOG, RAW = "index.md", "log.md", "raw"
ARC_TYPES = ("amends", "replaces", "withdraws")  # the update arcs between two notes (`agents.arcs`), in `changes` and `changed_by`
CLOSED = ".closed"  # the file that marks a folder closed to automatic filing (hidden, so the OKF layout stays as it is)
NOTE_TYPE, SOURCE_TYPE = "Note", "Source"
SEE_ALSO = "# See also"
PENDING = "pending:"  # the path of an entry of the journal that `Wiki.search` shows before its note is in the index: this and its id
OKF_VERSION = "0.2"

Stamp = tuple[int, int, int]  # st_mtime_ns, st_size, st_ino

AS_NOTES = "as-notes"  # the name of the `steps` of a source whose text is the note itself, taken as it was (`sources.notes`)
WITH_NOTES = "with-notes"  # and of one that came with such a note, which cites it

# the line that says so wherever a model or a client reads the text of an external note
EXTERNAL_ORIGIN = "Origin: external, not written or confirmed by the user"


def stamp_of(st: os.stat_result) -> Stamp:
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def same_stamp(a: Stamp, b: Stamp) -> bool:
    """Whether two stamps are of the same file content. A listing gives no inode on Windows (0): it then says nothing."""
    return a[:2] == b[:2] and (a[2] == b[2] or 0 in (a[2], b[2]))

# The parts of a link have a size limit (a title, a path, a name: none is longer in a real text), so that a run of "[" costs time in
# proportion to its length, not to its square.
_ENTRY = re.compile(r"^[*-]\s+\[(?P<title>[^\]]*)\]\((?P<link>[^)\s]+)\)\s*(?:-\s*(?P<text>.*))?$")
_LINK = re.compile(r"\[(?P<text>[^\]]{0,500})\]\((?P<link>[^)\s]{1,500})\)")
_MD_LINK = re.compile(r"\[(?P<text>[^\]]{0,500})\]\((?P<link>[^)\s#:]{1,500}\.md(?:#[^)\s]{0,200})?)\)")
_WIKI_LINK = re.compile(r"!?\[\[(?P<name>[^\][|]{1,250})(?:\|(?P<label>[^\]]{0,250}))?\]\]")
# a fenced block (``` or ~~~, to its closing fence or the end) or an inline code span (not across a blank line)
CODE = re.compile(
    r"^ {0,3}(?P<fence>`{3,}|~{3,}).*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*$|\Z)"
    r"|(?<!`)(?P<ticks>`+)(?!`)(?:[^\n]|\n(?!\s*\n))*?(?<!`)(?P=ticks)(?!`)",
    re.MULTILINE | re.DOTALL,
)


# the names Windows keeps for devices: a file or a folder of one of them (with or without an extension) cannot be made there
WINDOWS_DEVICES = frozenset({"nul", "con", "prn", "aux", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))})
DEVICE_SUFFIX = "-1"
_WINDOWS = os.name == "nt"  # tests set it to run the other rules


def device_safe(slug: str) -> str:
    """`slug`, with a suffix if Windows would take it for a device. On every system, so a wiki can be copied between them."""
    return slug + DEVICE_SUFFIX if slug in WINDOWS_DEVICES else slug


def is_remote(path: str) -> bool:
    """Whether a path that comes from a text (a link, a request) could name a file on another machine, or on another drive, when
    Windows resolves it: two separators in a row (a UNC path, whatever its first character) or a colon. Windows takes a backslash
    for a separator, so it is turned into one first (`finance\\pricing.md` is still a path of the wiki). Decided on the text alone,
    before any file is looked at: asking for a UNC path makes the machine send the user's credentials to its host. Elsewhere a
    backslash and a colon are ordinary characters, and nothing is remote."""
    if not _WINDOWS:
        return False
    return "//" in (path.replace("\\", "/")) or ":" in path


def is_raw(resource: object) -> bool:
    """Whether the `resource` of a note's source is a raw copy of the bundle ("/raw/x.md"). One that climbs out of the folder is not:
    a note made elsewhere could have any file of this computer read as its source, or deleted with it."""
    return isinstance(resource, str) and resource.startswith(f"/{RAW}/") and ".." not in re.split(r"[/\\]", resource)


def is_external(frontmatter: Mapping[str, Any]) -> bool:
    """Whether a note cites a source that was declared external (`external: true`, written by the code from the call that gave it, never
    from the text): words the user neither said nor wrote. One such source is enough: a mark that goes away in a mix is no mark."""
    return any(s.get("external") is True for s in note_sources(frontmatter))


def note_sources(frontmatter: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `sources` entries of a note's frontmatter that are mappings, in the order recorded (latest last)."""
    sources = frontmatter.get("sources")
    return [s for s in sources if isinstance(s, dict)] if isinstance(sources, list) else []


def is_imported(frontmatter: Mapping[str, Any]) -> bool:
    """Whether the note was taken in as it was (`sources.notes`): a raw copy it cites says it."""
    made = [s.get("steps") for s in note_sources(frontmatter) if is_raw(s.get("resource"))]
    return any(isinstance(steps, dict) and steps.get("name") in (AS_NOTES, WITH_NOTES) for steps in made)


def earlier(source: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Whether a source tells of an earlier day than another (`event_day`, else the day of `event_at`); not when a day is not known."""
    return bool(day := source_day(source)) and day < source_day(other)


def source_day(source: Mapping[str, Any]) -> str:
    """The day of what a source tells of ("YYYY-MM-DD"): `event_day`, else that of `event_at`; "" when not known."""
    return str(source.get("event_day") or source.get("event_at") or "")[:10]


def latest_source(frontmatter: Mapping[str, Any]) -> dict[str, Any] | None:
    """The latest source a note cites (the last entry of `sources`, as `WikiStore.update_note` appends them); None when it has none."""
    sources = note_sources(frontmatter)
    return sources[-1] if sources else None


def slugify(text: str, *, max_len: int = 60, fallback: str = "note", filename: bool = True) -> str:
    """Lowercase ASCII words joined by '-', cut at a word boundary; as a `filename`, a Windows device name gets a suffix
    (`device_safe`)."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    if len(slug) > max_len:
        cut = slug[:max_len]
        slug = (cut if slug[max_len] == "-" else cut.rsplit("-", 1)[0] or cut).strip("-")
    if slug in {"index", "log"}:
        slug = f"{slug}-{fallback}"
    return device_safe(slug or fallback) if filename else slug or fallback


def rel_link(from_dir: str, to_rel: str) -> str:
    """Relative link from a bundle directory ("" = root) to a bundle path."""
    return Path(os.path.relpath(to_rel, from_dir or ".")).as_posix()


def note_dir(rel: str) -> str:
    """Bundle directory of a bundle path ("" = root)."""
    parent = Path(rel).parent.as_posix()
    return "" if parent == "." else parent


@dataclass(eq=False)
class Note:
    path: Path
    rel: str  # bundle-relative, e.g. "finance/revenue-recognition.md"
    frontmatter: dict[str, Any]
    body: str
    folder: Folder | None = field(default=None, repr=False)
    # the file as the store last read or wrote it (modification time, size, inode): None for a note not on disk yet.
    # The store writes a note only if its file still has this stamp (see `WikiStore._save`)
    stamp: tuple[int, int, int] | None = field(default=None, repr=False)
    # the lines its update arcs give a reader (`agents.arcs.status`), set only on the copies an answer reads (and, by `Wiki.read_note`, on
    # one given up): "" everywhere else, so the text the ingestion reads (ranking, consolidation, the writer's prompts) never holds them
    status: str = field(default="", repr=False)
    # the day line right under the title (`agents.reading.note_day`), set only on the copy `read_note` of the MCP memory gives: ""
    # everywhere else, so the classifier, filing, search and the note's file never hold it
    day: str = field(default="", repr=False)

    @property
    def slug(self) -> str:
        return self.path.stem

    @property
    def title(self) -> str:
        return str(self.frontmatter.get("title") or self.slug)

    @property
    def id(self) -> str | None:
        """The stable id a note gets when it is created (never in a link); None for a note written before ids."""
        value = self.frontmatter.get("id")
        return str(value) if value else None

    @property
    def summary(self) -> str:
        return str(self.frontmatter.get("description") or "")

    @property
    def tags(self) -> list[str]:
        tags = self.frontmatter.get("tags") or []
        return [str(t) for t in tags] if isinstance(tags, list) else [str(tags)]

    def main_body(self) -> str:
        """The body without the code-managed See-also section. An entry not filed yet has none: its text is all as it was given."""
        return self.body.rstrip() if self.rel.startswith(PENDING) else split_see_also(self.body)[0]

    @property
    def external(self) -> bool:
        """Whether one of the note's sources was declared external when it was given (`is_external`)."""
        return is_external(self.frontmatter)

    def full_text(self) -> str:
        day = f"{self.day}\n" if self.day else ""
        origin = f"{EXTERNAL_ORIGIN}\n" if self.external else ""
        return f"Title: {self.title}\n{day}Summary: {self.summary}\n{origin}{self.status}\n{self.main_body()}".strip()

    def compact(self, max_chars: int) -> str:
        return self.full_text()[:max_chars]


@dataclass(eq=False)
class Folder:
    path: Path
    rel: str  # "" for the root, else e.g. "finance/pricing"
    description: str = ""
    subfolders: list[Folder] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    parent: Folder | None = field(default=None, repr=False)
    routable: bool = True  # False: the librarian files nothing here by itself (a person or the code still can); see `is_routable`

    @property
    def name(self) -> str:
        return self.path.name if self.rel else "/"

    @property
    def is_routable(self) -> bool:
        """Whether automatic filing may enter this folder: it and every folder above it are open."""
        return all(f.routable for f in self.ancestors())

    @property
    def label(self) -> str:
        """Display path: "/" or "/finance/pricing"."""
        return f"/{self.rel}"

    @property
    def is_root(self) -> bool:
        return not self.rel

    @property
    def depth(self) -> int:
        return self.rel.count("/") + 1 if self.rel else 0

    def walk(self) -> Iterator[Folder]:
        yield self
        for sub in self.subfolders:
            yield from sub.walk()

    def find(self, rel: str) -> Folder | None:
        rel = rel.strip("/")
        return next((f for f in self.walk() if f.rel == rel), None)

    def subfolder(self, name: str) -> Folder | None:
        """The subfolder called `name`; for a name that `device_safe` made, the folder of the plain name a wiki written elsewhere has."""
        found = next((f for f in self.subfolders if f.name == name), None)
        if found is None and name.endswith(DEVICE_SUFFIX) and (plain := name.removesuffix(DEVICE_SUFFIX)) in WINDOWS_DEVICES:
            found = next((f for f in self.subfolders if f.name == plain), None)
        return found

    def note(self, slug: str) -> Note | None:
        return next((n for n in self.notes if n.slug == slug), None)

    def ancestors(self) -> list[Folder]:
        """Root first, self last."""
        chain: list[Folder] = []
        folder: Folder | None = self
        while folder is not None:
            chain.append(folder)
            folder = folder.parent
        return chain[::-1]

    def all_notes(self) -> list[Note]:
        return [n for f in self.walk() for n in f.notes]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.label,
            "description": self.description,
            "notes": [
                {"path": n.rel, "title": n.title, "summary": n.summary, **({"state": state} if state else {})}
                for n in self.notes
                for state in [arc_state(arcs_of(n.frontmatter, CHANGED_BY))]
            ],
            "subfolders": [f.to_dict() for f in self.subfolders],
        }


def area_of(rel: str) -> str:
    """The top-level folder of a bundle path ("finance/pricing.md" and "finance/a/b.md" are in "finance"; "" for a path at the root)."""
    return rel.split("/", 1)[0] if "/" in rel else ""


def within_area(a: Note, b: Note) -> bool:
    """Whether two notes may be linked by code: they are in the same top-level folder, and it is not closed."""
    area = a.folder
    while area is not None and area.parent is not None and area.parent.parent is not None:
        area = area.parent
    return area_of(a.rel) == area_of(b.rel) and (area is None or area.routable)


def within_folder(a: Note, b: Note) -> bool:
    """Whether two notes may be linked by code with `link_scope` "folder": they are in the same folder, and its area is not
    closed."""
    return a.rel.rpartition("/")[0] == b.rel.rpartition("/")[0] and within_area(a, b)


def _held(value: Any, wanted: Any) -> bool:
    """A field holds `wanted` when it is equal to it as text, or, for a list, when one of its items is."""
    if isinstance(value, (list, tuple, set)):
        return any(str(item) == str(wanted) for item in value)
    return str(value) == str(wanted)


def fields_match(fields: Any, where: dict[str, Any]) -> bool:
    """Whether a note's `fields` (its frontmatter value, any type) hold every key of `where`, as `matching` reads them."""
    return isinstance(fields, dict) and all(k in fields and _held(fields[k], v) for k, v in where.items())


def matching(root: Folder, where: dict[str, Any]) -> Folder:
    """A copy of the tree with only the notes whose `fields` hold every key of `where` (compared as strings; a field that
    is a list holds a value when one of its items is equal to it).

    The folders are new and the notes the same objects, so the tree it is made from, which a session shares, is not touched.
    A folder with no such note, itself or below, is left out.
    """

    def keep(note: Note) -> bool:
        return fields_match(note.frontmatter.get("fields"), where)

    def copy(folder: Folder, parent: Folder | None) -> Folder:
        out = Folder(folder.path, folder.rel, folder.description, parent=parent, routable=folder.routable)
        out.notes = [n for n in folder.notes if keep(n)]
        out.subfolders = [s for s in (copy(sub, out) for sub in folder.subfolders) if s.notes or s.subfolders]
        return out

    return copy(root, None)


CHANGES, CHANGED_BY = "changes", "changed_by"  # the update arcs of a note's frontmatter, both ways (see `agents.arcs`)
REMOVED = "removed"  # the type of an arc that was taken off (`Wiki.set_arc`)


def _points(entry: Any) -> bool:
    """Whether an entry of an arc list names a note (a mapping whose `note` is a bundle path), whatever else it holds."""
    return isinstance(entry, dict) and isinstance(entry.get("note"), str) and bool(entry["note"])


def arcs_of(frontmatter: dict[str, Any], key: str, types: Collection[str] = ARC_TYPES) -> list[dict[str, Any]]:
    """The update arcs of a note under `key` (`changes` or `changed_by`) that can be read: a mapping with the `note` it points to and
    a `type` of `types`. Any other entry (damaged, or written another way) is left out; a note without the key has none."""
    entries = frontmatter.get(key)
    return [e for e in entries if _points(e) and e.get("type") in types] if isinstance(entries, list) else []


def arc_state(later: list[dict[str, Any]]) -> str:
    """What the later documents leave of a note, from the arcs of its `changed_by`; "" for none. One that replaces or withdraws the note
    leaves nothing of it, unless a document merged into the note after it (an arc with `of`, a later day) changed it again."""
    if not any(e["type"] != "amends" for e in later):
        return "in force, amended" if later else ""
    order = {i: (str(e.get("on") or ""), i) for i, e in enumerate(later)}  # by day, then as they were recorded
    whole = [order[i] for i, e in enumerate(later) if e["type"] != "amends" and not e.get("of")]
    inside = [order[i] for i, e in enumerate(later) if e.get("of")]
    return "superseded" if whole and (not inside or max(whole) > max(inside)) else "partly superseded"


def arc_targets(frontmatter: dict[str, Any]) -> list[str]:
    """The notes the arcs of a note name, sorted, once each (its own path for an arc between two of its sources)."""
    return sorted({e["note"] for key in (CHANGES, CHANGED_BY) if isinstance(v := frontmatter.get(key), list) for e in v if _points(e)})


def arcs_remapped(frontmatter: dict[str, Any], remap: Callable[[str], str]) -> dict[str, list[Any]]:
    """The arc lists of a note whose entries name a note `remap` moves, with those entries pointed through it (copies, the
    frontmatter untouched); {} when no entry moves."""
    out: dict[str, list[Any]] = {}
    for key in (CHANGES, CHANGED_BY):
        entries = frontmatter.get(key)
        if isinstance(entries, list):
            moved = [{**e, "note": remap(e["note"])} if _points(e) else e for e in entries]
            if moved != entries:
                out[key] = moved
    return out


def arcs_without(frontmatter: dict[str, Any], gone: Callable[[str], bool]) -> dict[str, list[Any]]:
    """The arc lists of a note with the entries that name a note `gone` says left out (copies; an empty list: the key goes);
    {} when no entry names one."""
    out: dict[str, list[Any]] = {}
    for key in (CHANGES, CHANGED_BY):
        entries = frontmatter.get(key)
        if isinstance(entries, list):
            kept = [e for e in entries if not (_points(e) and gone(e["note"]))]
            if len(kept) < len(entries):
                out[key] = kept
    return out


def set_arcs(frontmatter: dict[str, Any], lists: dict[str, list[Any]]) -> None:
    """Put the arc lists `arcs_remapped` or `arcs_without` gave in a frontmatter: an empty one takes its key away."""
    for key, entries in lists.items():
        if entries:
            frontmatter[key] = entries
        else:
            frontmatter.pop(key, None)


def split_see_also(body: str) -> tuple[str, list[str]]:
    """(body before "# See also", its list lines).

    The entries are the list lines right after the last "# See also" heading (blank lines between them allowed).
    Whatever follows the first other line (a paragraph or section added by hand) goes back into the main part, so
    rewriting the note keeps it, above the one See-also section.
    """
    lines = body.rstrip("\n").split("\n")
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip() == SEE_ALSO:
            entries: list[str] = []
            end = len(lines)
            for k in range(i + 1, len(lines)):
                if _ENTRY.match(lines[k].strip()):
                    entries.append(lines[k])
                elif lines[k].strip():
                    end = k
                    break
            main = "\n".join(lines[:i]).rstrip()
            tail = "\n".join(lines[end:]).strip()
            return (f"{main}\n\n{tail}" if main else tail) if tail else main, entries
    return body.rstrip(), []


def see_also_targets(body: str, from_rel: str) -> list[str]:
    """The bundle paths the See-also entries of the document at `from_rel` link to."""
    targets = [link_target(from_rel, m["link"]) for e in split_see_also(body)[1] if (m := _ENTRY.match(e.strip()))]
    return [t for t in targets if t is not None]


def drop_see_also(body: str, from_rel: str, gone: Callable[[str], bool]) -> str:
    """`body` without the See-also entries that link to a path `gone` says; inline links stay."""
    main, entries = split_see_also(body)
    kept = [e for e in entries if not ((m := _ENTRY.match(e.strip())) and (t := link_target(from_rel, m["link"])) is not None and gone(t))]
    return body if kept == entries else join_see_also(main, kept)


def join_see_also(main: str, entries: list[str]) -> str:
    main = main.rstrip()
    if not entries:
        return main + "\n"
    return f"{main}\n\n{SEE_ALSO}\n\n" + "\n".join(entries) + "\n"


def refresh_entries(body: str, from_rel: str, target: str, entry: Callable[[str], str]) -> str:
    """`body` of the document at `from_rel` with each See-also entry that links to `target` replaced by `entry(link)`.

    The rest of the body stays as it is, byte for byte.
    """
    for old in split_see_also(body)[1]:
        m = _ENTRY.match(old.strip())
        if m and link_target(from_rel, m["link"]) == target:
            body = body.replace(old, entry(m["link"]))
    return body


def link_target(from_rel: str, link: str) -> str | None:
    """The bundle path a link in the document at `from_rel` points to ("/x.md" from the root); None off the bundle."""
    link = link.split("#")[0]
    if not link or ":" in link or is_remote(link):  # a web or mail link, only an anchor, or a path off this machine
        return None
    return posixpath.normpath(link.lstrip("/") if link.startswith("/") else posixpath.join(note_dir(from_rel), link))


def link_targets(body: str, from_rel: str) -> list[str]:
    """The bundle paths the links of the document at `from_rel` point to, sorted, once each: its See-also entries and the inline links of
    the rest, the links `drop_links` looks at, so that `drop_links` changes the body only when one of these is gone."""
    main, entries = split_see_also(body)
    links = [m["link"] for e in entries if (m := _ENTRY.match(e.strip()))] + [m["link"] for m in _LINK.finditer(main)]
    return sorted({t for link in links if (t := link_target(from_rel, link)) is not None})


def drop_links(body: str, from_rel: str, gone: Callable[[str], bool]) -> str:
    """`body` without its links to deleted paths: their See-also entries go, inline links keep only their text (`link_targets` lists
    the paths it looks at)."""

    def dead(link: str) -> bool:
        target = link_target(from_rel, link)
        return target is not None and gone(target)

    main, entries = split_see_also(body)
    kept = [e for e in entries if not ((m := _ENTRY.match(e.strip())) and dead(m["link"]))]
    text = _LINK.sub(lambda m: m["text"] if dead(m["link"]) else m[0], main)
    return body if kept == entries and text == main else join_see_also(text, kept)


def rewrite_links(body: str, from_rel: str, to_rel: str, remap: Callable[[str], str]) -> str:
    """`body` of the document at `from_rel`, which will live at `to_rel`, with its links kept pointing where they did.

    A link to a path that `remap` changes follows it; every relative link is rewritten from the new directory.
    See-also entries and inline links alike; anchors stay. Off-bundle links and anchors alone are left as they are.
    """

    def fix(link: str) -> str:
        target = link_target(from_rel, link)
        if target is None or target.startswith(".."):
            return link
        new = remap(target)
        if new == target and note_dir(from_rel) == note_dir(to_rel):
            return link
        path, sep, anchor = link.partition("#")
        return ("/" + new if path.startswith("/") else rel_link(note_dir(to_rel), new)) + sep + anchor

    main, entries = split_see_also(body)

    def fix_entry(entry: str) -> str:
        m = _ENTRY.match(entry.strip())
        if not m:
            return entry
        line, link = entry.strip(), fix(m["link"])
        return entry if link == m["link"] else line[: m.start("link")] + link + line[m.end("link") :]

    kept = [fix_entry(e) for e in entries]
    text = _LINK.sub(lambda m: m[0][: m.start("link") - m.start()] + fix(m["link"]) + ")", main)
    return body if kept == entries and text == main else join_see_also(text, kept)


def dead_links_to_text(body: str, from_rel: str, exists: Callable[[str], bool]) -> str:
    """`body` of the note at `from_rel` with the links that lead nowhere written as plain text; code is left as it is.

    "[text](x.md)" whose file is not in the bundle (`exists` is asked for a path inside it) becomes "text (x.md)", or
    "x.md" when the text is the same; "[[name]]", "[[name|label]]" and "![[name]]" become the name or the label.
    """

    def md(m: re.Match[str]) -> str:
        target = link_target(from_rel, m["link"])
        if target is not None and not target.startswith("..") and exists(target):
            return m[0]
        return m["link"] if m["text"] == m["link"] else f"{m['text']} ({m['link']})"

    def convert(text: str, pattern: re.Pattern[str], fix: Callable[[re.Match[str]], str]) -> str:
        """Fix the matches of `pattern` unless one lies wholly in code: code inside a link's text does not protect it."""
        spans = [(c.start(), c.end()) for c in CODE.finditer(text)]  # in order, none inside another
        starts = [a for a, _ in spans]

        def in_code(m: re.Match[str]) -> bool:
            i = bisect.bisect_right(starts, m.start()) - 1
            return i >= 0 and m.end() <= spans[i][1]

        return pattern.sub(lambda m: m[0] if in_code(m) else fix(m), text)

    body = convert(body, _WIKI_LINK, lambda m: m["label"] or m["name"])
    return convert(body, _MD_LINK, md)


def graph(root: Folder, formats: Mapping[str, str] | None = None) -> dict[str, list[dict[str, Any]]]:
    """The wiki as a graph: folders and notes as nodes; containment, See-also links and update arcs as edges.

    An update arc goes from the note of the later document to the note it changes, its kind the arc's type (amends, replaces or
    withdraws), as the `changes` of the later note record it; an arc inside one note is left out. `formats` gives a note the kind
    of file its first source was made from ("pdf"), by the source's resource (`WikiStore.source_formats`), and `updated`, the day
    it was last written.
    """
    notes = {n.rel for n in root.all_notes()}
    nodes: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for folder in root.walk():
        area = folder.rel.split("/")[0]
        nodes.append({
            "id": folder.label, "kind": "folder", "label": folder.name if folder.rel else "brain",
            "description": folder.description, "area": area, "depth": folder.depth, "notes": len(folder.all_notes()),
        })
        if folder.parent is not None:
            links.append({"source": folder.parent.label, "target": folder.label, "kind": "contains"})
        for note in folder.notes:
            node = {"id": note.rel, "kind": "note", "label": note.title, "summary": note.summary, "area": area}
            sources = note.frontmatter.get("sources")
            first = sources[0] if isinstance(sources, list) and sources and isinstance(sources[0], dict) else {}
            if formats and (kind := formats.get(str(first.get("resource") or ""))):
                node["format"] = kind
            generated = note.frontmatter.get("generated")
            if isinstance(generated, dict) and generated.get("at"):
                node["updated"] = str(generated["at"])[:10]  # the day the note was last written, as its page shows it
            nodes.append(node)
            links.append({"source": folder.label, "target": note.rel, "kind": "contains"})
            changes = note.frontmatter.get("changes")
            for e in changes if isinstance(changes, list) else []:
                if not isinstance(e, dict) or e.get("type") not in ARC_TYPES or e.get("of"):
                    continue
                target = str(e.get("note") or "").lstrip("/")
                if target in notes and target != note.rel:
                    links.append({"source": note.rel, "target": target, "kind": e["type"]})
            for entry in split_see_also(note.body)[1]:
                if not (m := _ENTRY.match(entry.strip())):
                    continue
                target = posixpath.normpath(posixpath.join(note_dir(note.rel), m["link"]))
                pair = (min(note.rel, target), max(note.rel, target))
                if target in notes and target != note.rel and pair not in seen:
                    seen.add(pair)
                    links.append({"source": note.rel, "target": target, "kind": "see_also"})
    return {"nodes": nodes, "links": links}


def parse_index(text: str) -> list[tuple[str, str, str]]:
    """Entries (title, link, text) of an index.md, links normalised ("./a/index.md" → "a/index.md")."""
    try:
        body = OKFDocument.parse(text).body
    except OKFDocumentError:
        body = text  # a broken frontmatter block must not hide the entries below it
    entries = []
    for line in body.splitlines():
        if m := _ENTRY.match(line.strip()):
            link = m["link"]
            if "://" not in link and not link.startswith("/"):
                link = posixpath.normpath(link) + ("/" if link.endswith("/") else "")
            entries.append((m["title"], link, (m["text"] or "").strip()))
    return entries


def subfolder_of(link: str) -> str | None:
    """The subfolder an index entry points to ("sub/index.md" or "sub/"), else None."""
    if link.endswith(f"/{INDEX}") or link.endswith("/"):
        return link.split("/")[0]
    return None
