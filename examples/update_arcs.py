"""The value in force: a later document amends, replaces or withdraws an earlier one, and an answer reads the version in force.

In CROW mode the classifier is asked, when a document is filed, whether it changes the notes of earlier documents that it names or
that share rare values with it, and how (amend, replace, withdraw). Above 0.6 the library records an update arc in the frontmatter
of both notes. Nothing is rewritten by a model: the arcs are written by code from the classifier's answers. `ask` then reads the
later note after the one it changed and tells the answering model, note by note, which version is in force.

This example files a service agreement (notice period: 60 days), an amendment (90 days) and a report with its corrected re-issue, and
shows each way an integrator reads the result: the frontmatter, the status lines an answer is given, the answer's citations and the
search. It needs NO API key: `Writer` and `Rules` below are small stand-ins for a language model and for the classifier, written
with plain rules so the run is deterministic. With real clients you pass nothing (`Wiki(WikiConfig(mode="crow"))`) and the same code
runs; only the quality of the answers changes.

    python examples/update_arcs.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from llmw2 import Answer, Wiki, WikiConfig
from llmw2.config import ClassifierConfig, LLMConfig
from llmw2.models.classifier import Classifier
from llmw2.models.llm import LLM
from llmw2.models.usage import UsageTracker

CODE = re.compile(r"\b[A-Z]{2,}-\d+\b")  # a document number: SA-2041, RP-310
CUES = {"withdraw": "withdraw", "replace": "replace", "supersede": "replace", "re-issue": "replace", "amend": "amend", "chang": "amend"}


class Writer(LLM):
    """Stands in for the language model: it writes the notes and the answer. A real client is an `LLM` too; its `chat` calls the
    provider. Keeping `usage.check()` and `usage.record()` makes the spending cap and the token ledger work as in production."""

    def __init__(self, usage: UsageTracker) -> None:
        super().__init__(LLMConfig(model="stand-in/writer"), usage)
        self.answer_prompts: list[str] = []  # what the answering model was given: the notes with their status lines

    def chat(self, messages: list[dict[str, str]], *, op: str = "", json_mode: bool = False, max_tokens: int | None = None) -> str:
        self.usage.check()
        self.usage.record("llm", self.model, 100, 20, op=op)
        user = messages[-1]["content"]
        if op == "librarian/summarize":
            title = re.search(r"^Source title: (.+)$", user, re.M)
            text = user.split("<source>\n", 1)[1].split("\n</source>", 1)[0]
            summary = text.split(". ")[0].rstrip(".") + "."
            return json.dumps({"title": title.group(1) if title else "Untitled", "summary": summary, "tags": [], "body": text})
        if op == "researcher/answer":
            self.answer_prompts.append(user)
            return self._answer(user)
        raise AssertionError(f"this stand-in writes notes and answers only, not {op!r}")

    @staticmethod
    def _answer(prompt: str) -> str:
        """Cite what is in force and name what is not: the rule a real model follows from the status lines in the prompt."""
        blocks = re.findall(r"^### (\S+\.md)\n(.*?)(?=^### |\Z)", prompt.split("<notes>", 1)[1], re.M | re.S)
        lines = []
        for path, block in blocks:
            said = block.split("\n\n", 1)[1].strip().split(". ")[-1]  # the note's last sentence: the fact itself
            if "Status: superseded" in block:
                lines.append(f"Not in force, replaced by a later note: [{path}]")
            elif "Status: in force, amended" in block:
                lines.append(f"Amended, the later note prevails: [{path}]")
            else:
                lines.append(f"In force: [{path}] {said}")
        return "\n".join(lines)


class Rules(Classifier):
    """Stands in for the classifier, which answers typed questions (a Choice among options, a Noul: the probability that a statement
    holds) against a document's text. A real one is a `Classifier` whose `ask` posts the same questions to a server."""

    def __init__(self, usage: UsageTracker) -> None:
        super().__init__(ClassifierConfig(model="stand-in/rules", api_key="not-needed"), usage)

    def ask(self, state: str, questions: dict[str, dict[str, Any]], *, op: str = "") -> dict[str, dict[str, Any]]:
        self.usage.check()
        self.usage.record("classifier", self.model, 50, 0, op=op)
        return {key: self._answer(state, q) for key, q in questions.items()}

    def _answer(self, state: str, q: dict[str, Any]) -> dict[str, Any]:
        text, low = q["instructions"], state.lower()
        if q["type"] == "noul":
            if "earlier document" in text:  # "does this document amend, replace or withdraw the earlier document ...?"
                named = set(CODE.findall(text)) & set(CODE.findall(state))
                return {"type": "noul", "noul": 0.9 if named and any(cue in low for cue in CUES) else 0.05}
            return {"type": "noul", "noul": 0.0}  # never the same note as another, never related: every document is its own note
        criteria = list(q["criteria"])
        if set(criteria) == {"amend", "replace", "withdraw"}:  # how it changes the earlier document: the cue that comes first
            first = min((low.index(cue), kind) for cue, kind in CUES.items() if cue in low)[1]
            pick = first
        else:  # routing: the folder whose description shares most words with the document
            words = set(re.findall(r"[a-z]{4,}", low))
            score = {c: len(words & set(re.findall(r"[a-z]{4,}", q["criteria"][c].lower()))) for c in criteria}
            pick = max(criteria, key=lambda c: score[c])
        return {"type": "choice", "choice": pick, "probabilities": {pick: 0.95}, "confidence": 0.95}


def show(title: str, answer: Answer) -> None:
    print(f"{title}\n  {answer.text.replace(chr(10), chr(10) + '  ')}\n  citations: {answer.citations}  notes read: {answer.notes}")


def main(bundle: Path | None = None) -> dict[str, Any]:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-arcs-"))
    usage = UsageTracker()  # both clients record into one tracker, or Wiki refuses them
    writer, rules = Writer(usage), Rules(usage)
    with Wiki(WikiConfig(bundle=bundle, mode="crow"), llm=writer, classifier=rules) as wiki:  # closed at the end, after an error too
        return tour(wiki, writer, rules)


def tour(wiki: Wiki, writer: Writer, rules: Rules) -> dict[str, Any]:
    wiki.init()
    wiki.create_folder("/", "contracts", "Service agreements, amendments and contract terms.")
    wiki.create_folder("/", "reports", "Water quality reports and measurements.")

    def day(month: int, d: int) -> datetime:
        return datetime(2026, month, d, 9, 0, tzinfo=UTC)

    # `at` is the day the document is about: it becomes the `on` of the arcs, so a backlog can be filed in any order of arrival.
    filings = [
        (
            "Service agreement SA-2041",
            "Service agreement SA-2041 with Harbour Pumps. Either party ends it with a notice period of 60 days.",
            day(1, 15),
        ),
        (
            "Amendment 1 to SA-2041",
            "Amendment 1 changes clause 7 of service agreement SA-2041. The notice period is now 90 days.",
            day(3, 1),
        ),
        ("Water report RP-310", "Water report RP-310. Turbidity at the north outlet was 4.1 NTU in March.", day(4, 2)),
        (
            "Water report RP-310 corrected",
            "This corrected re-issue replaces report RP-310. Turbidity at the north outlet was 1.4 NTU in March.",
            day(4, 20),
        ),
    ]
    notes: dict[str, str] = {}
    print("1. Filing the documents, oldest first")
    for title, text, at in filings:
        result = wiki.ingest(text, title=title, at=at)
        notes[title] = result.note
        arcs = next((d for d in result.decisions if d.step == "updates"), None)  # the trace: who was asked, what the classifier said
        print(f"   {result.action:8} {result.note:55} updates asked: {arcs.scores if arcs else '-'}")
    old_report, new_report = notes["Water report RP-310"], notes["Water report RP-310 corrected"]

    # 2. The arcs are plain frontmatter, in both notes: read them with the public `read_note` (no parsing of files needed).
    print("\n2. The arcs, as frontmatter")
    arcs_of: dict[str, dict[str, Any]] = {}
    for rel in notes.values():
        fm = wiki.read_note(rel).frontmatter
        arcs_of[rel] = {k: fm[k] for k in ("changes", "changed_by", "checked_on") if k in fm}
        print(f"   {rel}\n     {arcs_of[rel] or 'no arcs'}")

    # 3. The status lines an answer is given. The model reads them with the notes; they are never stored in the note's text,
    #    so the ingestion never sees them and a note cannot be edited into saying it is superseded.
    # `at` is the day the question is asked, told to the model so "now" and "last month" mean something. It does not rewind the wiki to
    #    that day: the arcs always decide which version is in force.
    answer = wiki.ask("Which notice period applies to service agreement SA-2041?", at=datetime(2026, 5, 1, tzinfo=UTC))
    show("\n3. ask(): the amendment is read after the agreement it amends", answer)
    prompt = writer.answer_prompts[-1]
    status_lines = [line for line in prompt.splitlines() if line.startswith(("Status:", "Changes:"))]
    print("   status lines in the prompt:", *status_lines, sep="\n     ")

    # 4. A replaced note stays in the wiki and stays searchable (history), but the answer is told it is not in force.
    answer_report = wiki.ask("What was the turbidity at the north outlet in March?")
    show("\n4. ask(): a replaced report is read, flagged superseded, and its replacement is the one in force", answer_report)

    # 5. search() is a plain ranking with no model: it does not drop or reorder superseded notes. Use the arcs to filter or mark.
    hits = wiki.search("turbidity north outlet RP-310")
    print("\n5. search() ranks by words only; mark the superseded hits yourself from the arcs")
    superseded = {rel for rel, a in arcs_of.items() if any(e["type"] in ("replaces", "withdraws") for e in a.get("changed_by", []))}
    for hit in hits:
        print(f"   {hit.rank}. {hit.path:50} {'SUPERSEDED' if hit.path in superseded else 'in force'}")

    # 6. A note whose arcs name it is moved or deleted with the arcs following; deleting the later note drops the arc that pointed at it.
    wiki.delete_note(new_report)
    after = wiki.read_note(old_report).frontmatter
    print("\n6. After deleting the re-issue, the old report has no arc:", "changed_by" not in after)

    return {
        "wiki": wiki,
        "notes": notes,
        "arcs": arcs_of,
        "answer": answer,
        "answer_report": answer_report,
        "status_lines": status_lines,
        "hits": hits,
        "superseded": superseded,
        "old_report_after_delete": after,
        "writer": writer,
        "rules": rules,
    }


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
