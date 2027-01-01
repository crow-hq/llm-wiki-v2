# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Prompt files: `prompts/<role>/<name>.md` with `{{placeholders}}`.

`shared/*.md` fragments can be embedded anywhere as `{{shared/<name>}}`. A
directory passed as `override_dir` (env `OKF_PROMPTS_DIR`) wins file by file.
The files start with a license header in an HTML comment, which `load` strips, so it never reaches the model
and never enters the fingerprint.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import hashlib
import re
from importlib import resources
from pathlib import Path

_PLACEHOLDER = re.compile(r"\{\{\s*([\w/]+)\s*\}\}")
_CLOSING = re.compile(r"</([a-z]+)>")
_HEADER = re.compile(r"\A<!--.*?-->\r?\n", re.DOTALL)
_PACKAGE = resources.files("llmw2.agents") / "prompts"
# the templates only some configurations read: not in `fingerprint`, so the hash of the others stays what it was; `decision_hash` takes
# each where it is read: the one of `answer_reasoning` when the option is on, in CROW mode the one of
# `answer_conflicts` when on and the questions about update arcs
ANSWER_REASON = "researcher/answer_reason"  # `answer_reasoning`: put after the answer's template
ANSWER_WEIGH = "researcher/answer_weigh"  # CROW, `answer_conflicts`: put after the question when a fact may rule out what a note states
UPDATE = "classifier/update"  # CROW: what the match asks about the notes a new document may change (`agents.arcs`)
OPTIONAL = frozenset({ANSWER_REASON, ANSWER_WEIGH, UPDATE})


def free_tag(tag: str, text: str) -> str:
    """`tag`, or `tag-2`, `tag-3`… when `text` closes it: the first one `text` does not close."""
    n, free = 1, tag
    while re.search(rf"<\s*/\s*{free}\s*>", text, re.IGNORECASE):
        n, free = n + 1, f"{tag}-{n + 1}"
    return free


class Prompts:
    def __init__(self, override_dir: Path | None = None) -> None:
        self.override_dir = override_dir
        self._packaged: dict[str, str] = {}  # the prompts that ship with the package never change while it runs

    def load(self, name: str, /) -> str:
        if self.override_dir and (path := self.override_dir / f"{name}.md").is_file():
            return _HEADER.sub("", path.read_text(encoding="utf-8"), count=1)
        if (text := self._packaged.get(name)) is None:
            resource = _PACKAGE.joinpath(*f"{name}.md".split("/"))
            if not resource.is_file():
                raise FileNotFoundError(f"no prompt named {name!r}")
            text = self._packaged[name] = _HEADER.sub("", resource.read_text(encoding="utf-8"), count=1)
        return text

    def fingerprint(self) -> str:
        """First 12 hex chars of a sha256 over the text of every template as `load` resolves it (overrides included), but those of
        OPTIONAL."""
        text = "\0".join(f"{name}\0{self.load(name)}" for name in self.names() if name not in OPTIONAL)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    def render(self, name: str, /, **values: object) -> str:
        """Fill `{{var}}` from `values` and `{{shared/x}}` from shared fragments; a missing value raises.

        A value that closes a tag of the prompt (a text with "</source>" in it) would end it early, and what follows would read as the
        prompt's own: the prompt's tag takes another name then (`free_tag`), and the value stays as it is.
        """
        template = self.load(name)
        if tags := set(_CLOSING.findall(template)):
            used = "\n".join(str(values[key]) for key in self.placeholders(name) & values.keys())
            for tag in tags:
                if (free := free_tag(tag, used)) != tag:
                    template = re.sub(rf"<(/?){tag}>", rf"<\g<1>{free}>", template)

        def fill(match: re.Match[str]) -> str:
            key = match.group(1)
            if key.startswith("shared/"):  # fragments may use the prompt's own placeholders
                return _PLACEHOLDER.sub(fill, self.load(key).strip())
            if key not in values:
                raise KeyError(f"prompt {name!r} needs {{{{{key}}}}}")
            return str(values[key])

        return _PLACEHOLDER.sub(fill, template).strip()

    def render_sections(self, name: str, /, **values: object) -> dict[str, str]:
        """Split a rendered prompt on `## <key>` headings: {"instructions": …, "Here": …}.

        Used by classifier prompts, where one file holds a question and its options.
        """
        sections: dict[str, str] = {}
        key = ""
        for line in self.render(name, **values).splitlines():
            if line.startswith("## "):
                key = line[3:].strip()
                sections[key] = ""
            elif key:
                sections[key] = f"{sections[key]}\n{line}".strip()
        return sections

    def placeholders(self, name: str) -> set[str]:
        """Values `render` needs, including those used inside embedded shared fragments."""
        keys = set(_PLACEHOLDER.findall(self.load(name)))
        shared = {k for k in keys if k.startswith("shared/")}
        return (keys - shared).union(*(self.placeholders(k) for k in shared))

    @staticmethod
    def names() -> list[str]:
        return sorted(
            f"{role.name}/{file.name[:-3]}"
            for role in _PACKAGE.iterdir()
            if role.is_dir()
            for file in role.iterdir()
            if file.name.endswith(".md")
        )
