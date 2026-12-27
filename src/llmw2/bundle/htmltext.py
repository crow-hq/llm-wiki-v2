# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""HTML pages read with the standard library, a line for each block: headings with "#", lists, table rows with "|", code as it is.

Only what is never text goes: scripts, styles, templates and comments. Menus and footers stay, and so does what the page hides: tabs and
answers that open with a click are content. But a hidden text is also how a page speaks to a model with no person seeing it: a block that
has one begins with formats.HIDDEN, when a tag itself hides it (a style sheet, or a text in the colour of the page, is not looked at). To
find the article, or to trust the page, is not done here.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import codecs
import contextlib
import re
from html.parser import HTMLParser

from llmw2.bundle import formats
from llmw2.errors import InputError

MARKS = {"title": "# ", **{f"h{n}": "#" * n + " " for n in range(1, 7)}}
OWN_LINE = {"li", "ol", "pre", "table", "tr", "ul", *MARKS}  # also in a cell, where the other blocks are only a space
BLOCKS = OWN_LINE | {
    "address", "article", "aside", "blockquote", "body", "br", "caption", "center", "dd", "details", "dialog", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "header", "hr", "legend", "main", "nav", "option", "p", "search", "section",
    "summary",
}
NEVER_TEXT = {"script", "style", "template"}
NO_END = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
# The tags whose end a page may leave out: a tag that opens -> those it ends, unless they are outside the last open one of the others.
_CELL, _ROWS = ("td", "th"), ("tbody", "tfoot", "thead")
_LIMITS = ("caption", "object", "table", *_CELL)
_ENDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    **dict.fromkeys(BLOCKS - {"body", "br", "caption", "legend", "option", "title"}, (("p",), _LIMITS)),
    **{"li": (("li", "p"), ("ol", "ul", *_LIMITS)), **dict.fromkeys(("dd", "dt"), (("dd", "dt", "p"), ("dl", *_LIMITS)))},
    **{"option": (("option",), ("select",)), "a": (("a",), _LIMITS), **dict.fromkeys(_CELL, (_CELL, ("table",)))},
    **{"tr": (("tr", *_CELL), ("table",)), **dict.fromkeys(_ROWS, ((*_ROWS, "tr", *_CELL), ("table",)))},
}
_LEFT_OUT = {name for ends, _ in _ENDS.values() for name in ends}
_ZERO = r"\s*:\s*(?:0+(?:\.0*)?|\.0+)(?:[a-z%]+)?\s*(?:[;!]|$)"
_HIDES = re.compile(  # (the two in a group are undone by a tag inside that sets them again)
    rf"(?<![\w-])(?:display\s*:\s*none|opacity{_ZERO}|(font-size){_ZERO}|(visibility)\s*:\s*hidden|(?:left|top|text-indent)\s*:\s*-\d{{3}})",
    re.IGNORECASE,
)
# One of these makes a page. A file with none is a text ("a<b && c>d", "copy <source> <option>"), and all of it stays.
_TAG = re.compile(
    r"</[a-z][\w-]*\s*>|<!doctype\s|<(?:html|body|p|br|hr|div|h[1-6]|li|t[dhr]|pre|script|style)(?:\s*/?>|\s+[a-z-]+\s*=)", re.IGNORECASE
)
_COMMENT_END = re.compile("--!?>")
_DECLARATION = re.compile(r"(?i)<!(?:\[CDATA\[|doctype[^>]*>|[^<>]*>)")
_WEB = re.compile(r"(?:https?://|mailto:)(\S+?)/?", re.IGNORECASE)  # (the address as people write it)
_CHARSET = re.compile(rb"<(?:meta|\?xml)\b[^>]{0,500}?\b(?:charset|encoding)\s*=\s*[\"']?\s*([\w.:-]+)", re.IGNORECASE)
# The names a page may declare, letters and digits only -> the codec browsers read them with. Any other name counts as none: not all of
# Python's codecs are charsets.
_CODECS = {
    **{f"{kind}{n}": f"cp{n}" for kind in ("windows", "cp") for n in (874, *range(1250, 1259))},
    **{f"iso8859{n}": f"iso8859-{n}" for n in (2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 16)},
    **{"latin2": "iso8859-2", "latin3": "iso8859-3", "latin4": "iso8859-4", "iso88598i": "iso8859-8", "latin6": "iso8859-10"},
    **dict.fromkeys(("iso88591", "latin1", "usascii", "ascii"), "cp1252"),
    **{"utf8": "utf-8", "iso88599": "cp1254", "latin5": "cp1254", "iso885911": "cp874", "tis620": "cp874", "ibm866": "cp866"},
    **{"koi8r": "koi8-r", "koi8u": "koi8-u", "macintosh": "mac-roman", "macroman": "mac-roman", "maccyrillic": "mac-cyrillic"},
    **{"eucjp": "euc-jp", "iso2022jp": "iso2022-jp", "big5": "big5hkscs", "big5hkscs": "big5hkscs", "cnbig5": "big5hkscs"},
    **dict.fromkeys(("shiftjis", "sjis", "windows31j", "ms932", "mskanji"), "cp932"),
    **dict.fromkeys(("gb2312", "gbk", "gb18030"), "gb18030"),
    **dict.fromkeys(("euckr", "ksc5601", "ksc56011987", "windows949"), "cp949"),
}


def read(data: bytes) -> str:
    """The page as Markdown; InputError when it cannot be read."""
    text = decode(data)
    return "\n".join(formats._reading(lambda: _Page(text)).out).strip("\n") if _TAG.search(text) else text


def declared(data: bytes) -> str | None:
    """The codec of the first encoding a page declares that this module knows; None when there is none."""
    head = re.sub(rb"(?i)<!--(?s:.*?)(?:-->|\Z)|<meta\s+name\b[^>]*>", b"", data[:65536])
    names = (re.sub(r"[^a-z0-9]", "", m[1].decode("ascii", "replace").lower()).removeprefix("x") for m in _CHARSET.finditer(head))
    return next((_CODECS[name] for name in names if name in _CODECS), None)


def decode(data: bytes) -> str:
    """The text of a page: UTF-16 by its byte order mark; UTF-8 when its bytes are, whatever it declares (a saved page often declares
    what it was before); as declared; when that is one of the two, as UTF-8 with a few broken bytes or as Windows-1252."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", "replace")
    elif 0 in data[:8192]:
        raise InputError("a binary file, not text")
    else:
        text = _by_bytes(data)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _by_bytes(data: bytes) -> str:
    codec = declared(data)
    if codec != "iso2022-jp":  # its bytes are all ASCII: UTF-8 too, and wrong
        with contextlib.suppress(UnicodeDecodeError):
            return data.decode("utf-8-sig")
    if codec not in (None, "utf-8", "cp1252"):
        return data.decode(codec, "replace")
    text = data.decode("utf-8-sig", "replace")
    beyond_ascii = sum(not c.isascii() for c in text)
    return text if beyond_ascii >= 2 * text.count("\N{REPLACEMENT CHARACTER}") else data.decode("cp1252", "replace")


class _Page(HTMLParser):
    """A page being read: `out` gets its blocks. No recursion: tags can be as deep as they like."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.out: list[str] = []
        self.line: list[str] = []  # the block being read
        self.mark = ""  # what it begins with
        self.lists: list[int] = []  # for each open list the number of its last item, -1 for a bulleted one
        self.skipped = 0  # open tags that are never text
        self.tags: list[tuple[str, str]] = []  # a tag that hides its text, and those open in it, each with what hides it ("": nothing)
        self.open: dict[str, list[int]] = {}  # where in `tags` those of a name are
        self.unseen = False  # a hidden text is in the block being read
        self.inline = self.pre = False  # in a heading or a cell; in code
        self.href, self.at = "", 0  # of the open link, and where in `line` its text begins
        self.links: dict[int, str] = {}  # where a link is in `line` -> what it is with its address
        self.endless = False  # no comment ends from here on
        end = text.rfind(">") + 1  # after it no tag ends: "<" is a character (see `parse_comment`)
        self.feed(text[:end] + text[end:].replace("<", "&lt;"))
        self.close()
        self._end("pre")
        self._flush()

    def parse_comment(self, i: int, report: bool = True) -> int:
        """Where a comment ends; one that never does loses only its start. Before 3.12.11 and 3.13.6 html.parser looks for the end of
        some tags as far as the end of the page, for each of them, and refuses a page for a "<![" it does not know."""
        end = None if self.endless else _COMMENT_END.search(self.rawdata, i + 2)
        self.endless = end is None
        return end.end() if end else i + 4

    def parse_html_declaration(self, i: int) -> int:
        """Where "<!doctype …>", Word's "<![if …]>" and the like end; of any other "<!" and of "<![CDATA[" only the start goes."""
        end = _DECLARATION.match(self.rawdata, i)
        return end.end() if end else i + 2

    def handle_starttag(self, name: str, attrs: list[tuple[str, str | None]]) -> None:
        self.skipped += name in NEVER_TEXT
        if self.skipped:
            return
        values = {k: v or "" for k, v in reversed(attrs)}  # of an attribute given twice, the first counts
        if name in ("a", "td", "th"):  # a link left open ends here
            self._end("a")
        if name in BLOCKS:
            self._end_block(name)
        if self.tags or "style" in values or "hidden" in values:
            self._open(name, values)
        if name in MARKS and (name != "title" or not self.out):
            self.mark, self.inline = MARKS[name], True
        elif name in ("ul", "ol"):
            self.lists.append(0 if name == "ol" else -1)
        elif name == "li":
            self.mark = "  " * min(len(self.lists) - 1, 8) + "- "
            if self.lists and self.lists[-1] >= 0:
                self.lists[-1] += 1
                self.mark = self.mark.replace("-", f"{self.lists[-1]}.")
        elif name in ("td", "th"):
            self.line.append(" | ")
            self.inline, self.mark = True, ""
        elif name == "a" and self.mark[:1] != "#":  # an address in a heading would count as its words (`omitted_headings`)
            self.href, self.at = "%20".join(values.get("href", "").split()), len(self.line)
        elif name == "img" and not self.pre:
            self.line.append(" ")
        elif name == "sup":
            self.line.append("^")  # 10^6, not 106
        elif name == "pre":
            self.pre = True
        elif name == "input" and self.lists and values.get("type", "").lower() == "checkbox":
            self.line.append("[x] " if "checked" in values else "[ ] ")

    def handle_endtag(self, name: str) -> None:
        if self.skipped:
            self.skipped -= name in NEVER_TEXT
            return
        self._end(name)
        if self.open.get(name):
            self._close((name,), () if name == "table" else ("table",) if name in ("tr", *_CELL, *_ROWS) else _LIMITS)
        elif self.tags and self.tags[0][0] in _LEFT_OUT:  # the end of what the hidden tag is in
            self._cut(0)

    def _open(self, name: str, values: dict[str, str]) -> None:
        if self.tags and name in _ENDS:
            self._close(*_ENDS[name])
        why = self._hidden(name, values)
        if (self.tags or why) and name not in NO_END:
            self.open.setdefault(name, []).append(len(self.tags))
            self.tags.append((name, why))

    def _close(self, names: tuple[str, ...], limits: tuple[str, ...]) -> None:
        """Close the last open tag of each of `names`, and what is open in it, unless it is outside the last one of `limits`."""
        found = [self.open[n][-1] for n in names if self.open.get(n)]
        if not found:
            return
        limit = max((self.open[n][-1] for n in limits if self.open.get(n)), default=-1)
        self._cut(min((i for i in found if i > limit), default=len(self.tags)))

    def _cut(self, at: int) -> None:
        while len(self.tags) > at:
            self.open[self.tags.pop()[0]].pop()

    def _hidden(self, name: str, values: dict[str, str]) -> str:
        """What hides the text of a tag that opens now: itself, or the tag it is in. A page hidden whole is shown by its script."""
        before = self.tags[-1][1] if self.tags else ""
        if before == "display" or name in ("body", "html") or not ("style" in values or "hidden" in values):
            return before
        style = values.get("style", "")
        if m := _HIDES.search(style):
            return (m[1] or m[2] or "display").lower()
        if "hidden" in values and "display" not in style.lower():
            return "display"
        return "" if before in style.lower() else before

    def _end(self, name: str) -> None:
        if name == "pre" and self.pre:
            code = "".join(self.line).strip("\n")
            fence = "`" * max(3, 1 + max(map(len, re.findall("`+", code)), default=0))
            self.line, self.pre, self.inline, self.href = [], False, False, ""
            mark, self.unseen = f"\n{formats.HIDDEN.strip()}" * self.unseen, False
            self.out += [f"{mark}\n{fence}\n{code}\n{fence}"] * bool(code.strip())
        elif name == "a" and self.href and not self.pre:
            text = link = "".join(self.line[self.at :])
            shown, web = " ".join(text.split()), _WEB.fullmatch(self.href)
            if shown and web and shown.rstrip("/") not in (self.href.rstrip("/"), web[1]):
                link = text.replace(text.strip(), f"[{shown}]({self.href.replace('(', '%28').replace(')', '%29')})")
            self.line[self.at :], self.links[self.at], self.href = [text], link, ""
        elif name in BLOCKS and name not in ("br", "hr"):
            self._end_block(name)
        self.mark = "" if name in OWN_LINE else self.mark
        if name in ("ul", "ol") and self.lists:
            self.lists.pop()

    def handle_data(self, data: str) -> None:
        if not self.skipped:
            self.line.append(data)
            if self.tags and self.tags[-1][1] and data.strip():
                self.unseen = True

    def _end_block(self, name: str) -> None:
        if self.pre:
            self.line.append("\n" if name == "br" or not (self.line and self.line[-1].endswith("\n")) else "")
        elif self.inline and name not in OWN_LINE:
            self.line.append(" ")
        else:
            self._flush()

    def _flush(self) -> None:
        if re.search(r"\w", "".join(t for i, t in enumerate(self.line) if i not in self.links)):  # a line of links alone, a menu, gets none
            self.line = [self.links.get(i, t) for i, t in enumerate(self.line)]
        text = " ".join("".join(self.line).split())
        if text.strip("| "):
            if self.unseen:
                text = f"| {formats.HIDDEN}{text[1:].lstrip()}" if text[0] == "|" else formats.HIDDEN + text
            self.out.append(("" if text[0] == "|" or self.mark.strip("# ") else "\n") + self.mark + text)
            self.mark = ""
        self.line, self.links, self.inline, self.href, self.unseen = [], {}, False, "", False
