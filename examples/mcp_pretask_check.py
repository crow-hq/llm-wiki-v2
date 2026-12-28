"""Check the project wiki before a task: what a CLAUDE.md rule gets from the library, and where it stops.

An agentic CLI is told, in its CLAUDE.md, to look in the project wiki before any task: for what is known about it, for contradictions
(an older decision against a newer one, two notes that disagree on a figure), for what was tried, and for a tool that already does the
job. This example files a small project wiki in CROW mode, runs that check THROUGH THE MCP TOOLS ONLY (`recall`, `search`, `read_note`),
as a scripted stand-in for the agent, prints the briefing it would give, and then prints the limits, each backed by a value in the
report: `search` marks a superseded note in `status` without reordering it, what the answering model was given, the characters of
the replies, and a task the wiki does not hold.

It needs NO API key and no network: `Writer` and `Rules` are small stand-ins for the language model and the classifier, as in
examples/update_arcs.py. The answer text is written by the stand-in: the library's part is the prompt it receives (the update arcs, the
conflict hint and the source passages), which the example prints. Needs the mcp extra (pip install 'llmwiki2[mcp]').

    python examples/mcp_pretask_check.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from llmw2 import Wiki, WikiConfig
from llmw2.config import ClassifierConfig, LLMConfig
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageTracker

# Copy this block into the project's CLAUDE.md or AGENTS.md. docs/wiki/memory.md holds the same text (a test compares them).
PRETASK_INSTRUCTIONS = """\
## Before any task: check the project wiki (MCP `llm-wiki`)

Before you start a task, look in the project wiki for what is already known about it:

1. `recall` the task as a question, and name in it what you need exactly (a figure, a list, a date): the answer
   reads the sources of the notes for the words of the question. It follows the wiki's update arcs: it says which
   decision is in force and which was amended, replaced or withdrawn.
2. `search` with 2 or 3 other phrasings of the task: its own words, the names of the parts it touches, what may
   already exist (a tool, a plan, an audit). `search` ranks by words without reordering superseded notes; `status`
   on a hit and on `read_note` names the later note, and `recall` says what is in force.
3. `read_note` the best hits. For an exact figure or item, read the `passages` of a hit: they are the words of the
   source itself.

Look for earlier plans and decisions with their reasons; contradictions (between two notes, or between a note and the
request, the code or the live data); what was tried before and how it went; the tools, pages and people the task touches.

Then say briefly what is relevant, citing the notes as `[path.md]`, and ask the user to settle any contradiction,
ambiguity or missing decision before you act on it. When `search` finds nothing for any phrasing, say in one line
that nothing relevant turned up, and proceed."""

TASK = "Add a promotional banner strip to the checkout page."
RECALL_QUESTION = "What is already known about adding a promotional banner strip to the checkout page, and how heavy is that page?"
BARE_QUESTION = "What is already known about adding a promotional banner strip to the checkout page?"  # the task alone
PHRASINGS = ["promotional banner strip checkout", "banner images served by", "checkout page weight budget"]
OTHER_TASK = "Rotate the certificates of the VPN gateway."
OTHER_QUESTION = "What is already known about rotating the certificates of the VPN gateway?"
OTHER_PHRASINGS = ["rotate certificates VPN gateway", "VPN gateway renewal"]

FOLDERS = {
    "plans": "Plans, decisions, amendments and phases for the banner strip and the banner images, with their reasons.",
    "audits": "Audits, performance budgets and release checks: weight figures of the checkout page.",
    "tools": "Tool cards: internal commands that compress images, and how the build runs them.",
    "team": "Team life: onboarding of new teammates, offsite agenda, talks, login incident review.",
}
# (title, text, month, day). The paragraphs after the first of an audit are kept only in its raw copy: the note holds the first.
DOCS = [
    ("Decision DEC-12 banner images", "Decision DEC-12: banner images are served by the Prism Resizer service. Reason: one cache.", 1, 12),
    (
        "Decision DEC-17 banner images",
        "Decision DEC-17 replaces DEC-12: banner images are served by the Glimmer edge cache and the Prism Resizer service is retired. "
        "Reason: slow cold starts.",
        3,
        2,
    ),
    ("Plan PLAN-14 checkout banner", "Plan PLAN-14: the banner strip reaches the checkout page in two phases, the cart first.", 3, 20),
    ("Amendment 1 to PLAN-14", "Amendment 1 amends PLAN-14: phase two is dropped, the strip stays on the cart summary only.", 4, 3),
    (
        "Audit AUD-7 checkout weight",
        "Audit AUD-7 measured the weight of the checkout page on the mobile build and found it heavier than expected.\n\n"
        "Figures: total weight 612 KB; images 388 KB; scripts 171 KB; fonts 53 KB. The banner strip alone is 94 KB.",
        4,
        15,
    ),
    (
        "Tool card Pixelpress",
        "Pixelpress is an internal command that compresses banner images to a size in KB. The storefront build runs it, the checkout not.",
        4,
        20,
    ),
    ("Performance budget storefront", "The page weight budget of the storefront checkout is 450 KB on the mobile build.", 2, 5),
    ("Release checklist storefront", "Before a release, check that the page weight budget of the checkout stays under 500 KB.", 4, 25),
    ("Onboarding checklist", "New teammates get a laptop, a mailbox and a seat for the weekly demo on their first morning.", 2, 9),
    ("Offsite agenda", "The spring offsite has two talks, a long lunch and a walk to the lake on the second day.", 3, 8),
    ("Login incident review", "The login page was slow for twenty minutes after a cache was emptied. Nobody lost a session.", 4, 8),
]
BUDGET = re.compile(r"(page weight budget)\D{0,60}?(\d+) KB", re.I)


class Writer(LLM):
    """Stands in for the language model: it writes the notes and the answer. Keeping `usage.check()` and `usage.record()` makes the
    spending cap and the token ledger work as in production."""

    def __init__(self, usage: UsageTracker) -> None:
        super().__init__(LLMConfig(model="stand-in/writer"), usage)
        self.answer_prompts: list[str] = []  # what the answering model was given

    def chat(self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None) -> str:
        self.usage.check()
        self.usage.record("llm", self.model, 100, 20, op=op)
        user = messages[-1]["content"]
        if op == "librarian/summarize":
            title = re.search(r"^Source title: (.+)$", user, re.M)
            text = user.split("<source>\n", 1)[1].split("\n</source>", 1)[0]
            first = text.split("\n\n", 1)[0]  # the note keeps the first paragraph only
            summary = first.split(". ")[0] + "."
            return json.dumps({"title": title.group(1) if title else "Untitled", "summary": summary, "tags": [], "body": first})
        if op == "researcher/answer":
            self.answer_prompts.append(user)
            return self._answer(user)
        raise AssertionError(f"this stand-in writes notes and answers only, not {op!r}")

    @staticmethod
    def _answer(prompt: str) -> str:
        """What a model follows from the prompt: the status lines say what is in force, the hint says to report every account."""
        blocks = re.findall(r"^### (\S+\.md)\n(.*?)(?=^### |\Z)", prompt.split("<notes>", 1)[1], re.M | re.S)
        lines, figures = [], {}
        for path, block in blocks:
            if "Status: superseded" in block:
                lines.append(f"Not in force, replaced by a later note: [{path}]")
            elif "Status: in force, amended" in block:
                lines.append(f"Amended, the later note prevails: [{path}]")
            else:
                lines.append(f"In force: [{path}]")
            for name, value in BUDGET.findall(block):
                figures.setdefault(name.lower(), []).append((value, path))
        if "different accounts of this" in prompt:  # the conflict hint of the library
            for name, found in figures.items():
                lines.append(f"The notes disagree on the {name}: " + "; ".join(f"{v} KB [{p}]" for v, p in found))
        return "\n".join(lines)


class Rules(Classifier):
    """Stands in for the classifier: arcs between documents that name the same code, the folder by shared words and, for the conflict
    question, one honest rule: two notes give different numbers for the same named thing."""

    def __init__(self, usage: UsageTracker) -> None:
        super().__init__(ClassifierConfig(model="stand-in/rules", api_key="not-needed"), usage)

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        self.usage.check()
        self.usage.record("classifier", self.model, 50, 0, op=op)
        return {key: self._answer(state, q) for key, q in questions.items()}

    def _answer(self, state: str, q: dict[str, Any]) -> dict[str, Any]:
        text, low = q["instructions"], state.lower()
        if q["type"] == "noul":
            if "do not all agree" in text:  # the conflict question, asked on the title and passage of each note read
                values: dict[str, set[str]] = {}
                for block in state.split("### Note: ")[1:]:
                    for name, value in BUDGET.findall(block):
                        values.setdefault(name.lower(), set()).add(value)
                return {"type": "noul", "noul": 0.9 if any(len(v) > 1 for v in values.values()) else 0.05}
            if "earlier document" in text:  # does this document amend, replace or withdraw the earlier document ...?
                named = set(re.findall(r"\b[A-Z]{2,}-\d+\b", text)) & set(re.findall(r"\b[A-Z]{2,}-\d+\b", state))
                return {"type": "noul", "noul": 0.9 if named else 0.05}
            return {"type": "noul", "noul": 0.0}
        criteria = list(q["criteria"])
        if set(criteria) == {"amend", "replace", "withdraw"}:
            pick = "replace" if "replace" in low else "amend"
        else:  # the folder whose description shares most words with the document
            words = set(re.findall(r"[a-z]{4,}", low))
            score = {c: len(words & set(re.findall(r"[a-z]{4,}", q["criteria"][c].lower()))) for c in criteria}
            pick = max(criteria, key=lambda c: score[c])
        return {"type": "choice", "choice": pick, "probabilities": {pick: 0.95}, "confidence": 0.95}


@dataclass
class PretaskReport:
    notes: dict[str, str]  # title -> path
    arcs: dict[str, dict[str, Any]]  # path -> its update arcs (frontmatter)
    recall_answer: str = ""
    recall_notes: list[str] = field(default_factory=list)
    search_hits: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # phrasing -> hits, as search returned them
    read: dict[str, str] = field(default_factory=dict)  # path -> read_note text
    prompt: str = ""  # what the answering model was given for the recall
    status_lines: list[str] = field(default_factory=list)
    hint_in_prompt: bool = False
    read_marks_status: bool = False  # whether read_note of the superseded note says so
    bare_cited: list[str] = field(default_factory=list)  # recall of the task alone: the notes it cites
    bare_passages: bool = True  # ... and whether its prompt held source excerpts
    passages_in_prompt: bool = False
    figures: list[str] = field(default_factory=list)  # the passage lines of the audit
    briefing: list[str] = field(default_factory=list)
    reply_chars: int = 0  # all the tool replies of the check
    search_chars: int = 0  # the three searches, passages on
    search_chars_off: int = 0  # the same three searches with search_passages=False
    other_relevant: bool = True
    other_recall_notes: int = 0
    other_why: str = ""
    other_line: str = ""
    problems: list[str] = field(default_factory=list)


def chars(result: Any) -> int:
    return sum(len(c.text) for c in result.content if hasattr(c, "text"))


async def tools(wiki: Wiki, calls: list[tuple[str, dict[str, Any]]]) -> list[Any]:
    """Call MCP tools of an in-process server over the wiki, in order; every reply is a result of the tool."""
    from mcp import Client

    from llmw2.memory import Memory

    memory = Memory(lambda: wiki)
    try:
        async with Client(memory.server) as client:
            out = []
            for name, args in calls:
                result = await client.call_tool(name, args)
                assert not result.is_error, (name, result.content)
                out.append(result)
            return out
    finally:
        memory.close()


def hits_of(result: Any) -> list[dict[str, Any]]:
    return list(result.structured_content["result"])


def file_wiki(bundle: Path, writer: Writer, rules: Rules) -> dict[str, str]:
    notes: dict[str, str] = {}
    # short_source=0: the notes are the writer's, shorter than their sources, so that the figures left out are read in passages
    with Wiki(WikiConfig(bundle=bundle, mode="crow", mcp=True, short_source=0), llm=writer, classifier=rules) as wiki:
        wiki.init()
        for name, description in FOLDERS.items():
            wiki.create_folder("/", name, description)
        for title, text, month, day in DOCS:  # oldest first; `at` is the day the document is about, the `on` of an arc
            notes[title] = wiki.ingest(text, title=title, at=datetime(2026, month, day, 9, 0, tzinfo=UTC)).note
        wiki.build_index()
    return notes


def run_check(bundle: Path, writer: Writer, rules: Rules, report: PretaskReport, passages: bool) -> None:
    cfg = WikiConfig(bundle=bundle, mode="crow", mcp=True, search_passages=passages, short_source=0)
    with Wiki(cfg, llm=writer, classifier=rules) as wiki:
        if not passages:  # the same three searches, only to measure what the source passages add
            replies = asyncio.run(tools(wiki, [("search", {"query": q, "k": 8}) for q in PHRASINGS]))
            report.search_chars_off = sum(map(chars, replies))
            return
        report.problems = wiki.check()
        for rel in report.notes.values():
            fm = wiki.read_note(rel).frontmatter
            report.arcs[rel] = {k: fm[k] for k in ("changes", "changed_by") if k in fm}
        calls = [("recall", {"question": RECALL_QUESTION}), *(("search", {"query": q, "k": 8}) for q in PHRASINGS)]
        replies = asyncio.run(tools(wiki, calls))
        recall, searches = replies[0], replies[1:]
        report.recall_answer, report.recall_notes = recall.structured_content["answer"], list(recall.structured_content["notes"])
        report.prompt = writer.answer_prompts[-1]  # the prompt of this recall, before the others ask theirs
        report.search_hits = {q: hits_of(r) for q, r in zip(PHRASINGS, searches, strict=True)}
        report.search_chars = sum(map(chars, searches))
        best = list(dict.fromkeys([*report.recall_notes, *(h["path"] for hs in report.search_hits.values() for h in hs[:2])]))
        reads = asyncio.run(tools(wiki, [("read_note", {"path": p}) for p in best]))
        report.read = {p: r.content[0].text for p, r in zip(best, reads, strict=True)}
        old = report.read["plans/decision-dec-12-banner-images.md"].lower()
        report.read_marks_status = "status: superseded" in old
        report.reply_chars = chars(recall) + report.search_chars + sum(map(chars, reads))
        bare = asyncio.run(tools(wiki, [("recall", {"question": BARE_QUESTION})]))[0]  # the task alone, as a question
        report.bare_cited = list(bare.structured_content["notes"])
        report.bare_passages = "Source excerpt" in writer.answer_prompts[-1]
        # a second task, about something the wiki does not hold
        other = asyncio.run(tools(wiki, [("recall", {"question": OTHER_QUESTION})] + [("search", {"query": q}) for q in OTHER_PHRASINGS]))
        cited, found = other[0].structured_content["notes"], [h for r in other[1:] for h in hits_of(r)]
        report.other_relevant = bool(found)  # recall cannot decide it: with no hit it reads notes from the tree anyway
        report.other_recall_notes = len(cited)
        report.other_why = f"{len(found)} search hits; recall still read {len(cited)} notes from the tree"
        report.other_line = "Nothing relevant in the project wiki: proceeding." if not report.other_relevant else "Something turned up."


def brief(report: PretaskReport) -> list[str]:
    """The briefing the agent would give, from the tool replies alone."""
    hit_paths = {h["path"] for hs in report.search_hits.values() for h in hs}
    said = [ln for ln in report.recall_answer.splitlines() if "disagree" not in ln and any(f"[{p}]" in ln for p in hit_paths)]
    said = sorted(dict.fromkeys(said), key=lambda ln: ln.startswith("In force"))  # once each, what changed first
    lines = [f"What is in force (recall): {ln}" for ln in said]
    figs = {}
    for path, text in report.read.items():
        for name, value in set(BUDGET.findall(text)):
            figs.setdefault(name.lower(), []).append(f"{value} KB [{path}]")
    for name, found in figs.items():
        if len(found) > 1:
            lines.append(f"Contradiction (read_note): the {name} is " + " but ".join(found))
    for hits in report.search_hits.values():
        for hit in hits:
            for passage in hit.get("passages", []):
                if "612 KB" in str(passage) and str(passage) not in report.figures:
                    report.figures.append(str(passage))
                    lines.append(f"Exact figures (passage of the source): {' '.join(str(passage).split())} [{hit['path']}]")
    tool = next(h for hs in report.search_hits.values() for h in hs if h["path"].startswith("tools/"))
    lines.append(f"Related tool: {tool['title']} [{tool['path']}]")
    lines.append("Question for the person: which page weight budget applies to the checkout (the two notes differ), and may the strip use")
    lines[-1] += " Pixelpress for its images?"
    return lines


def main(bundle: Path | None = None) -> PretaskReport:
    if importlib.util.find_spec("mcp") is None:
        sys.exit("this example needs the mcp extra: pip install 'llmwiki2[mcp]'")
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-pretask-"))
    usage = UsageTracker()
    writer, rules = Writer(usage), Rules(usage)
    report = PretaskReport(notes=file_wiki(bundle, writer, rules), arcs={})
    run_check(bundle, writer, rules, report, passages=True)
    run_check(bundle, writer, rules, report, passages=False)
    report.status_lines = [ln for ln in report.prompt.splitlines() if ln.startswith(("Status:", "Changes:"))]
    report.hint_in_prompt = "different accounts of this" in report.prompt
    report.passages_in_prompt = "612 KB" in report.prompt
    report.briefing = brief(report)
    show(report)
    return report


def show(r: PretaskReport) -> None:
    print(f"Task: {TASK}\n\n1. The wiki: {len(r.notes)} notes. Update arcs recorded in the notes' frontmatter:")
    for rel, arc in r.arcs.items():
        if arc:
            print(f"   {rel}: {arc}")
    print("\n2. Briefing (from recall, search and read_note only)")
    for line in r.briefing:
        print(f"   - {line}")
    print("\n3. Limits")
    superseded = next(h for hs in r.search_hits.values() for h in hs if "dec-12" in h["path"])
    print(f"   search keeps the superseded note in its word rank, marked in status: {superseded}")
    print(f"   read_note of the superseded note carries its status line: {r.read_marks_status}")
    print(f"   recall of the task alone: source excerpts in its prompt: {r.bare_passages} (cited {len(r.bare_cited)} notes)")
    print("   the answer text above is written by a stand-in; the library's part is the prompt it was given:")
    print(f"     status lines: {r.status_lines}")
    print(f"     conflict hint in the prompt: {r.hint_in_prompt}; source figures in the prompt: {r.passages_in_prompt}")
    print(f"   characters of all tool replies of the check: {r.reply_chars}")
    print(f"   the three searches: {r.search_chars} with source passages, {r.search_chars_off} without")
    print(f"   second task ({OTHER_TASK}): {r.other_line} ({r.other_why})")
    print(f"   wiki.check(): {r.problems}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
