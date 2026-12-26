# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a folder says is not worth reading: the lines of its `.gitignore` and `.llmwikiignore` files, and the folders a tool installed.

The rules are git's (https://git-scm.com/docs/gitignore): the last line that matches wins, a file further down wins over one above, and
nothing is taken back from inside a folder left out. git itself is never run: the `.git/config` of a folder made by someone else can
name a program that some of its commands start. Unlike git, the letter case always counts, and a `[` that is never closed or holds a
`/`, a `\\` or a class (`[[:alpha:]]`) is not understood. The lines of `.llmwikiignore` come after all of git's, and one that says the
path (`!private/docs/`, not `!README.md`) takes back from inside a folder that git's leave out.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import contextlib
import fnmatch
import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

FILES = {".gitignore": "gitignore", ".llmwikiignore": "exclude"}  # read in each folder, the second after the first: it wins
TAKE_BACK = "a line !FOLDER/** in a .llmwikiignore there takes back a folder"
MODULES = "node_modules"
LOCKS = {"package-lock.json", "npm-shrinkwrap.json"}  # the lock files of a type the wiki reads
_CACHE = b"Signature: 8a477f597d28d172789f06886806bc55"  # how a CACHEDIR.TAG begins (https://bford.info/cachedir/)
_NOTHING = re.compile(r"(?!)")
_SPECIAL = re.compile(r"\\(.)|\[\^", re.DOTALL)


@dataclass(frozen=True)
class Rule:
    """A line: its parts between the `/` (None: `**`, any number of folders), counted from `base` folders down."""

    why: str
    base: int
    negated: bool
    folders: bool  # only folders match
    parts: tuple[re.Pattern[str] | None, ...]

    def matches(self, names: Sequence[str]) -> bool:
        """Whether the parts match the whole path. A name that does not match goes back to the last `**` only, so the time grows with the
        two lengths multiplied, whatever the line: the folder may be someone else's."""
        at, part, back = self.base, 0, (-1, 0)
        while at < len(names):
            glob = self.parts[part] if part < len(self.parts) else _NOTHING
            if glob is None:
                part += 1
                back = (part, at)
            elif glob.match(names[at]):
                part, at = part + 1, at + 1
            elif back[0] >= 0:
                back = (back[0], back[1] + 1)
                part, at = back
            else:
                return False
        return part == len(self.parts)


def _part(glob: str) -> re.Pattern[str]:
    """One name's pattern as `fnmatch` writes it: `\\*` as `[*]`, `[^` as `[!`."""
    plain = _SPECIAL.sub(lambda m: "[!" if m[0] == "[^" else f"[{m[1]}]" if m[1] in "*?[" else m[1], glob)
    return re.compile(fnmatch.translate(plain))


def rules(lines: Iterable[str], why: str, base: int = 0) -> list[Rule]:
    found = []
    for line in lines:
        line = line.removesuffix("\r")
        glob = line.rstrip(" ")
        if glob != line and (len(glob) - len(glob.rstrip("\\"))) % 2:  # "\ " at the end: that space counts
            glob += " "
        if glob.startswith("#"):
            continue
        negated = glob.startswith("!")
        glob = glob[1:] if negated else glob
        folders = glob.endswith("/")
        glob = glob.removesuffix("/")
        if not glob:
            continue
        if "/" in glob:
            parts = [None if len(p) > 1 and not p.strip("*") else _part(p) for p in glob.removeprefix("/").split("/")]
            if parts[-1] is None:  # "x/**" is what x holds, not x
                parts.append(_part("*"))
        else:
            parts = [None, _part(glob)]
        found.append(Rule(why, base, negated, folders, tuple(parts)))
    return found


def read(folder: Path, names: Collection[str], base: int, git: bool) -> list[Rule]:
    """The rules of the files of `FILES` that a folder, `base` folders down, holds; without `git`, only of the wiki's own."""
    there = [name for name in FILES if name in names and (git or FILES[name] == "exclude")]
    texts = {name: (folder / name).read_text(encoding="utf-8-sig", errors="replace") for name in there}
    return [rule for name, text in texts.items() for rule in rules(text.split("\n"), FILES[name], base)]


def reason(tried: Sequence[Rule], names: Sequence[str], is_folder: bool, out: str) -> str:
    """Why a path is left out, by the last rule that matches it; "" when it is not. `out` is why its folder is."""
    if out and out != "gitignore":
        return out
    rules = (r for r in reversed(tried) if not out or (r.why == "exclude" and not (r.negated and r.parts[0] is None)))
    last = next((r for r in rules if (is_folder or not r.folders) and r.matches(names)), None)
    return out if last is None else "" if last.negated else last.why


def installed(folder: Path, names: Collection[str]) -> bool:
    """Whether a tool made the folder: a Python environment, or a cache that says so."""
    if "pyvenv.cfg" in names:
        return True
    with contextlib.suppress(OSError):
        if "CACHEDIR.TAG" in names:
            with (folder / "CACHEDIR.TAG").open("rb") as tag:
                return tag.read(len(_CACHE)) == _CACHE
    return False
