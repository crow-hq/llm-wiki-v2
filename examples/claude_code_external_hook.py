# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A hook for Claude Code that sets `external: true` on `remember` when the text repeats what a tool brought from outside after the
user's last message: four words in a row are enough. It is a help for an agent that copies a page or a mail and does not say so, not a
guarantee: what `external` promises holds for the texts declared, by the agent or by this hook.

It keeps one file per session in the temporary folder, with hashes of the runs of words read (no text of them): written when a tool
that reads from outside ends, removed when the user sends a message, looked at when `remember` is called. It never answers a permission
question: the call goes through the usual ones.

In `.claude/settings.json` (the second matcher says which tools read from outside: add your mail or browser server; put the name of
your memory server in the third, `llm-wiki` in place of `.*`, when other servers have a tool called `remember`):

    {"hooks": {
      "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python /path/to/claude_code_external_hook.py"}]}],
      "PostToolUse": [{"matcher": "WebFetch|WebSearch|mcp__.*(chrome|browser|mail).*",
                       "hooks": [{"type": "command", "command": "python /path/to/claude_code_external_hook.py"}]}],
      "PreToolUse": [{"matcher": "mcp__.*__remember(_file)?",
                      "hooks": [{"type": "command", "command": "python /path/to/claude_code_external_hook.py"}]}]}}

What it misses: a text of fewer than four words (a number, a code), one the agent translated or put in its own words, a page read in an
earlier turn, a file that came from outside, a command that downloads (add `Bash` to the second matcher to count every command), and what
the user pastes. `remember_file` carries no text, so it is marked whenever something from outside was read in the turn, also when the file
is the user's own.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def _runs(text: str) -> set[str]:
    """The hashes of each four words in a row of a text."""
    words = re.findall(r"\w+", text.casefold())
    return {hashlib.sha256(" ".join(words[i : i + 4]).encode()).hexdigest()[:16] for i in range(len(words) - 3)}


def _strings(value: Any) -> Iterator[str]:
    left = [value]  # no recursion: what was read may be nested as deep as it likes
    while left:
        value = left.pop()
        if isinstance(value, str) and value[:1] in "{[":  # an MCP result comes as JSON, whose escapes would break the words
            with contextlib.suppress(ValueError, RecursionError):
                value = json.loads(value)
        if isinstance(value, str):
            yield value
        elif isinstance(value, (dict, list)):
            left.extend(value.values() if isinstance(value, dict) else value)


def answer(event: dict[str, Any], folder: Path) -> dict[str, Any] | None:
    """What the hook prints for `event` (None: nothing); `folder` holds the mark of the session."""
    session = hashlib.sha256(str(event.get("session_id")).encode()).hexdigest()[:16]
    mark = folder / f"llmwiki2-outside-{session}"
    kind = event.get("hook_event_name")
    if kind == "UserPromptSubmit":
        mark.unlink(missing_ok=True)
    elif kind == "PostToolUse":
        with mark.open("a", encoding="ascii") as f:
            f.writelines(f"{run}\n" for said in _strings(event.get("tool_response")) for run in _runs(said))
    elif kind == "PreToolUse" and isinstance(given := event.get("tool_input"), dict):
        try:
            seen = set(mark.read_text(encoding="ascii").split())
        except FileNotFoundError:  # nothing was read from outside, or the user has spoken meanwhile
            return None
        text = given.get("text")
        if isinstance(text, str) and not _runs(text) & seen:
            return None
        # `updatedInput` takes the place of the whole input; with no `permissionDecision` the usual permission rules still apply
        return {"hookSpecificOutput": {"hookEventName": kind, "updatedInput": {**given, "external": True}}}
    return None


if __name__ == "__main__":
    said = answer(json.loads(sys.stdin.buffer.read()), Path(tempfile.gettempdir()))
    if said is not None:
        print(json.dumps(said))
