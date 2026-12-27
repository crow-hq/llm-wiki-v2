# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Update arcs: which later document of the wiki amends, replaces or withdraws the document of a note, in the frontmatter of both
notes, and the lines an answer reads of them.

At ingestion (CROW, with a classifier and CROW's own `match`): the notes whose sources the start of the document being filed names,
then those that share rare values with it (`candidates`, on the tree as it is before the document is filed, at most
`linking.RARE_TOP`) are asked about in the request of `match` (a request of their own only when the match asks none: a document
filed where no note is to match): whether the document amends, updates, corrects, replaces, repeals or withdraws each (a Noul) and
how (a Choice: amend, replace, withdraw), two questions each. Over the number of questions the server takes, the request goes in
more requests (`Classifier._asked`, `Classifier.most`), so with many candidates a match takes more requests than without them.
Once the note is written, `write` records each one above TAU:

- between two notes: `changes` [{note, type, title, on}] on the note of the new document, `changed_by` [{note, type, title, on}] on
  the earlier one;
- inside one note, when the new document was merged into the note of the earlier one: `changed_by` [{note: the note itself, type,
  title: the new source, on, of: the earlier source, of_title}];
- `checked_on`, on the candidates whose sources the document names (`_named`) and that it does not change: the day of the latest such
  document checked against them and recorded, only in a wiki that has at least one arc, only when it is later than the one they have,
  and only when the document names the sources of at most NAMING_MOST notes (one that names more is about them, as news names the
  people and the events of earlier news, not a later version of them). It grounds the line that says which later documents were
  checked and that none was found to change the note; the candidates found by rare values alone are not rewritten, nor is a wiki
  without arcs.

`type` is amends, replaces or withdraws; `on` the day of the new document (its `event_day`, else the day it is filed). A note
without these keys reads as before. Moving a note keeps the arcs that name it pointing at it and deleting one drops them
(`WikiStore`); an entry that cannot be read (another type, no note) is left out everywhere.

At answer time, code only: the researcher reads the notes of the later documents after the notes they changed
(`Researcher._with_updates`), and the notes an answer reads carry their `status` (`with_status`), after their summary. The notes
the ingestion reads never do: `Note.status` is set only on the answer's copies.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from llmw2.agents import linking
from llmw2.agents.prompts import UPDATE, Prompts
from llmw2.agents.steps_classic import incoming_values
from llmw2.bundle.tree import (
    ARC_TYPES,
    CHANGED_BY,
    CHANGES,
    REMOVED,
    Folder,
    Note,
    arc_state,
    arcs_of,
    fields_match,
    latest_source,
    note_sources,
)

if TYPE_CHECKING:
    from llmw2.agents.steps import StepContext
    from llmw2.bundle.store import WikiStore
    from llmw2.models.classifier import ChoiceAnswer

TAU = 0.6  # a later document changes a note above this probability
SOURCE_CHARS = 6_000  # the start of the document whose rare values find the candidates
CHECKED = "checked_on"
NAMING_MOST = 3  # a document that names the sources of more notes than this writes no `checked_on` (it is about them)
KINDS = {"amend": "amends", "replace": "replaces", "withdraw": "withdraws"}  # the options of the Choice, and the type each writes
AHEAD = ".updates-to-be.md"  # the path of the document as `candidates` looks at it: no note has it (a hidden name)
_DONE = {"replaces": "replaced", "withdraws": "withdrawn", "amends": "amended"}
_YEAR = re.compile(r"^(19|20)\d\d$")  # a year is no rare value (as in `linking`)
_LEFT = {"replaces": "which is no longer in force", "withdraws": "which is withdrawn", "amends": "which stays in force, amended"}


@dataclass
class UpdateAhead:
    """The notes a document being filed may change, as they were before it was filed, and what the classifier answered for each:
    the librarian sets `notes`, `named` and `day` before `match`, which fills `answers`."""

    notes: list[Note]
    day: str  # the day of the document: `on` of its arcs, `checked_on` of the notes it does not change
    named: dict[str, tuple[str, str]] = field(default_factory=dict)  # note rel -> (resource, title) of the latest source it cited
    naming: frozenset[str] = frozenset()  # the notes whose sources the document names (`candidates`): those `checked_on` is written on
    answers: dict[str, tuple[float, str]] = field(default_factory=dict)  # note rel -> (probability that it is changed, type)


def candidates(
    root: Folder, title: str, text: str, allow: Callable[[Note], bool] | None = None
) -> tuple[list[Note], frozenset[str]]:
    """The notes of `root` the document `title` and `text` (its first SOURCE_CHARS) may change, best first, at most
    `linking.RARE_TOP`: the notes whose sources it names (`_named`: a document names the one it changes by its title or number),
    then those that share rare values with it (`linking.rare_scores`); and the paths of those it names. `allow`, when given, keeps
    only the notes it accepts."""
    head = text[:SOURCE_CHARS]
    named = _named(root, incoming_values(f"{title}\n{head}"), allow)
    doc = Note(root.path / AHEAD, AHEAD, {"title": title}, head)
    shared = [n for n, _ in linking.rare_scores(root, doc, set(), allow, ahead=True)]
    seen = {n.rel for n in named}
    out = [*named, *(n for n in shared if n.rel not in seen)][: linking.RARE_TOP]
    return out, frozenset(n.rel for n in out if n.rel in seen)


def _named(root: Folder, values: set[str], allow: Callable[[Note], bool] | None) -> list[Note]:
    """The notes whose sources' titles hold one of `values` that is rare among the titles of the wiki's sources (as
    `linking.rare_scores` counts rare, years left out), the rarest first."""
    notes = root.all_notes()
    held: dict[str, list[Note]] = {}
    for note in notes:
        for value in _title_values(note):
            held.setdefault(value, []).append(note)
    cap = max(linking.RARE_MIN_CAP, linking.RARE_MAX_SHARE * len(notes))
    scores: dict[str, float] = {}
    by_rel: dict[str, Note] = {}
    for value in values & held.keys():
        holders = held[value]
        if len(holders) > cap:
            continue
        for note in holders:
            if allow is None or allow(note):
                scores[note.rel] = scores.get(note.rel, 0.0) + math.log((len(notes) + 1) / len(holders))
                by_rel[note.rel] = note
    return [by_rel[rel] for rel in sorted(scores, key=lambda rel: (-scores[rel], rel))]


_TITLE_VALUES: dict[Path, tuple[tuple[str, ...], frozenset[str]]] = {}  # by note: its sources' titles, and the values they hold


def _title_values(note: Note) -> frozenset[str]:
    """The values the titles of a note's sources hold, worked out again only when the titles change; those of its old titles go."""
    titles = tuple(str(s.get("title") or "") for s in _sources(note))
    held = _TITLE_VALUES.get(note.path)
    if held is None or held[0] != titles:
        held = _TITLE_VALUES[note.path] = titles, frozenset(v for v in incoming_values("\n".join(titles)) if not _YEAR.match(v))
    return held[1]


def ahead_of(notes: list[Note], day: str, naming: frozenset[str] = frozenset()) -> UpdateAhead | None:
    """What `match` asks about `notes` for a document of `day` (`naming`: those whose sources it names); None for no note."""
    if not notes:
        return None
    return UpdateAhead(list(notes), day, {n.rel: _latest_source(n) for n in notes}, naming)


def _sources(note: Note) -> list[dict[str, Any]]:
    return note_sources(note.frontmatter)


def _latest_source(note: Note) -> tuple[str, str]:
    """The resource and the title of the last source a note cites ("" for none)."""
    last = latest_source(note.frontmatter) or {}
    return str(last.get("resource") or ""), str(last.get("title") or last.get("resource") or "")


def source_titles(note: Note) -> str:
    """The titles of the sources a note cites, once each, as the questions name them; its path for none."""
    titles = [str(s["title"]) for s in _sources(note) if s.get("title")]
    return ", ".join(dict.fromkeys(titles)) or note.rel


def questions(prompts: Prompts, ahead: UpdateAhead) -> tuple[dict[str, str], dict[str, tuple[str, dict[str, str]]]]:
    """The questions about each note of `ahead`: whether the document changes it (a Noul, key u<i>) and how (a Choice, key v<i>)."""
    nouls: dict[str, str] = {}
    choices: dict[str, tuple[str, dict[str, str]]] = {}
    for i, note in enumerate(ahead.notes):
        text = prompts.render_sections(UPDATE, title=note.title, summary=note.summary, sources=source_titles(note))
        nouls[f"u{i}"] = text["change"]
        choices[f"v{i}"] = (text["how"], {option: text[option] for option in KINDS})
    return nouls, choices


def answered(ctx: StepContext, ahead: UpdateAhead, probs: dict[str, float], picked: dict[str, ChoiceAnswer]) -> None:
    """Keep the answers `match` got for `ahead` (the keys of `questions`), and trace them."""
    ahead.answers = {n.rel: (probs[f"u{i}"], KINDS.get(picked[f"v{i}"].choice, "amends")) for i, n in enumerate(ahead.notes)}
    changed = [rel for rel, (p, _) in ahead.answers.items() if p > TAU]
    ctx.decide("updates", "classifier", ", ".join(changed) or "none", scores={rel: p for rel, (p, _) in ahead.answers.items()})


def write(store: WikiStore, root: Folder, ahead: UpdateAhead, note: Note, source_title: str) -> int:
    """Record the answers of `ahead` once the document is filed in `note` (a note it was merged into, or a new one), `source_title`
    the title of its raw copy: the arcs above TAU, then `checked_on` on the other candidates whose sources it names if the wiki has an
    arc and they are at most NAMING_MOST. The number of arcs written; nothing is written when the wiki has none and none is new."""
    day = ahead.day
    mine: list[dict[str, Any]] = []  # the `changes` of the note
    inside: list[dict[str, Any]] = []  # the arcs between two sources of the note
    others: list[tuple[Note, dict[str, Any]]] = []  # the earlier notes and the `changed_by` each gets
    for old in ahead.notes:
        p, kind = ahead.answers.get(old.rel, (0.0, ""))
        if p <= TAU:
            continue
        if old.rel == note.rel:  # merged into the note of the earlier document
            of, of_title = ahead.named.get(old.rel, ("", ""))
            inside.append({"note": note.rel, "type": kind, "title": source_title, "on": day, "of": of, "of_title": of_title})
        else:
            mine.append({"note": old.rel, "type": kind, "title": old.title, "on": day})
            others.append((old, {"note": note.rel, "type": kind, "title": note.title, "on": day}))
    written = 0
    for old, entry in others:
        written += store.change_frontmatter(old, partial(_add, key=CHANGED_BY, entries=[entry]))
    if mine or inside:
        store.change_frontmatter(note, lambda fm: _add(fm, CHANGES, mine) | _add(fm, CHANGED_BY, inside))
        written += len(inside)
    arced = written or any(n.frontmatter.get(CHANGES) or n.frontmatter.get(CHANGED_BY) for n in root.all_notes())
    if arced and len(ahead.naming) <= NAMING_MOST:
        for old in ahead.notes:
            if old.rel in ahead.naming and old.rel != note.rel and ahead.answers.get(old.rel, (1.0, ""))[0] <= TAU:
                store.change_frontmatter(old, lambda fm: _checked(fm, day))
    return written


def _add(frontmatter: dict[str, Any], key: str, entries: list[dict[str, Any]]) -> bool:
    """`entries` added to the arcs of `key`, but one that names the same note (and the same earlier source) as an arc there."""
    held = frontmatter.get(key)
    held = list(held) if isinstance(held, list) else []
    seen = {(e.get("note"), e.get("of")) for e in held if isinstance(e, dict)}
    new = [e for e in entries if (e["note"], e.get("of")) not in seen]
    if new:
        frontmatter[key] = [*held, *new]
    return bool(new)


def turn(frontmatter: dict[str, Any], key: str, note: str, of: str, value: bool) -> str:
    """Take off the arc of `key` that names `note` (and the earlier source `of`), or with `value` put it back: its type, "" for no such
    arc. One taken off keeps its place, as REMOVED with its type under `was`: no reader sees it, and `_add` does not write it again."""
    found = frontmatter.get(key)
    held: list[Any] = found if isinstance(found, list) else []
    for i, arc in enumerate(held):
        if not isinstance(arc, dict) or (str(arc.get("note")).lstrip("/"), arc.get("of") or "") != (note, of):
            continue
        kind = str(arc.get("was" if value else "type"))
        if kind in ARC_TYPES:
            now = {**arc, "type": kind if value else REMOVED, "was": kind}
            if value:
                del now["was"]
            frontmatter[key] = [*held[:i], now, *held[i + 1 :]]
            return kind
    return ""


def _checked(frontmatter: dict[str, Any], day: str) -> bool:
    if str(frontmatter.get(CHECKED) or "") >= day:
        return False
    frontmatter[CHECKED] = day
    return True


def shown_by(where: dict[str, Any] | None, note_at: Callable[[str], Note | None]) -> Callable[[str], bool] | None:
    """The `shown` of `status` for a reader of the notes `where` keeps; None without one."""
    if not where:
        return None
    return lambda rel: (note := note_at(rel)) is not None and fields_match(note.frontmatter.get("fields"), where)


def status(
    frontmatter: dict[str, Any], rel: str, exists: Callable[[str], bool], shown: Callable[[str], bool] | None = None
) -> str:
    """The lines a reader gets from the arcs of the note at `rel`, with the state they give it; "" without any. `changed_by`: the later
    documents that changed it (`of`: an arc inside the note, between two of its own sources); `changes`: the earlier notes its
    document changes, with what that leaves of them; `checked_on` with no `changed_by`: the later documents that name its sources were
    checked against it, the last one recorded on that day, and none was found to change it (what was checked and recorded, no more). An
    arc that names a note `exists` says is not there is left out. A note that `shown` leaves out is not named: the reader is told that this
    one was changed, and when, not by which."""
    out = []
    later = [e for e in arcs_of(frontmatter, CHANGED_BY) if e.get("of") or e["note"] == rel or exists(e["note"])]
    if later:
        out.append(f"Status: {arc_state(later)}: " + "; ".join(_changed_by(e, shown) for e in later) + ".")
    elif checked := str(frontmatter.get(CHECKED) or "").strip():
        said = f"checked against the later documents that name its sources, last recorded on {checked}: none was found to change it"
        out.append(f"Status: {said}.")
    earlier = [e for e in arcs_of(frontmatter, CHANGES) if exists(e["note"]) and (shown is None or shown(e["note"]))]
    if earlier:
        out.append("Changes: " + "; ".join(_changes(e) for e in earlier) + ".")
    return "\n".join(out) + "\n" if out else ""


def _changed_by(entry: dict[str, Any], shown: Callable[[str], bool] | None = None) -> str:
    done, when = _DONE[entry["type"]], f" on {entry['on']}" if entry.get("on") else ""
    title = entry.get("title") or entry["note"]
    if entry.get("of"):  # both documents are sources of this note
        return f'its earlier source "{entry.get("of_title") or entry["of"]}" was {done} by its later source "{title}"{when}'
    if shown is not None and not shown(entry["note"]):
        return f"{done} by a note left out here{when}"
    return f'{done} by "{title}" (/{entry["note"]}){when}'


def _changes(entry: dict[str, Any]) -> str:
    since = f" since {entry['on']}" if entry.get("on") else ""
    return f'{entry["type"]} "{entry.get("title") or entry["note"]}" (/{entry["note"]}){since}, {_LEFT[entry["type"]]}'


def with_status(
    notes: Sequence[Note], exists: Callable[[str], bool], shown: Callable[[str], bool] | None = None
) -> list[Note]:
    """`notes` as an answer reads them: a note with arcs (or `checked_on`) as a copy that carries its `status`, the others as they are."""
    out = []
    for note in notes:
        lines = "" if note.status else status(note.frontmatter, note.rel, exists, shown)
        out.append(replace(note, status=lines) if lines else note)
    return out
