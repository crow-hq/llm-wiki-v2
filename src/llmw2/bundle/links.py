# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where a file that a wiki holds as a link may lead: a wiki folder may come from somebody else, and a note, a raw copy or `log.md` that is
a link to a file elsewhere must not be read or written through as if it were the wiki's own.

A person may link a note, or a folder of notes, into a wiki, so a link to a file is followed for a note when it leads to another
`.md` file (`note_link`). A raw copy, `log.md` and `index.md` are the library's own files: a link there must stay inside the bundle.
Only `raw/` itself may be a link to another place, as a person does to keep the copies on another disk: the files in it are then
taken for raw copies only by a name this library gives them (`RAW_NAME`).
Nothing here costs a call for a file that is not a link: the caller asks only when its directory listing says it is one.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import logging
import os
import re
from pathlib import Path

from llmw2.bundle.tree import RAW

log = logging.getLogger(__name__)

RAW_NAME = re.compile(r"\d{8}-\d{6}-.*\.md")  # the name of a raw copy: the time it was filed and its title (`raw_slug`)


def inside(root: str | os.PathLike[str], path: str | os.PathLike[str]) -> bool:
    """Whether `path`, once its links are followed (the folders above it and the file itself), is in `root`, once its own are."""
    try:
        return Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(root)))
    except (OSError, ValueError):
        return False


def stray(top: Path) -> Path | None:
    """The first link below the folder `top` that leads out of it (a symbolic link or a Windows junction, also one to nothing yet);
    None if there is none. `top` itself may be a link."""
    pending = [str(top)]
    while pending:
        try:
            with os.scandir(pending.pop()) as listing:
                entries = list(listing)
        except OSError:
            continue
        for entry in entries:
            folder = entry.is_dir(follow_symlinks=False)  # True for a junction: only a folder may be one
            if (folder or entry.is_symlink()) and not inside(top, entry.path):
                return Path(entry.path)
            if folder:
                pending.append(entry.path)
    return None


def note_link(path: str | os.PathLike[str]) -> bool:
    """Whether a note that is a link may be read: it leads to a `.md` file. Any other target (a key, a document of another kind) is
    not a note, and a page of the wiki that names it would read it."""
    try:
        target = os.path.realpath(path)
        return target.lower().endswith(".md") and os.path.isfile(target)
    except (OSError, ValueError):
        return False


class Folders:
    """Which folders of a bundle lead outside it, asked once for each: a file in a folder that is a link (or a Windows junction) to another
    place is not the wiki's, however plain the file is. `raw/` may be one (see above)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._raw = root / RAW
        self._known: dict[str, bool] = {}

    def holds(self, path: str | os.PathLike[str], *, link: bool | None = None) -> bool:
        """Whether the file at `path` is in the bundle: its folder stays in it, and the file, if it is a link, does too. `link`: whether
        it is one, if a listing said so already."""
        folder = os.path.dirname(path)
        if (ok := self._known.get(folder)) is None:
            ok = self._known[folder] = inside(self.root, folder)
        if not ok and not (folder == str(self._raw) and RAW_NAME.fullmatch(os.path.basename(path))):
            return False
        return not (os.path.islink(path) if link is None else link) or inside(self.root, path) or inside(self._raw, path)


def warn_skipped(path: str | os.PathLike[str], why: str) -> None:
    log.warning("skipping %s: %s", path, why)
