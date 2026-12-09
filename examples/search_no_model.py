"""The read path of an edge device or a robot: search a wiki with no model call, from a cold start.

Files a handful of notes with model-free steps, builds the search index once (`build_index`), then searches: hits with their
`path`, `title`, `summary`, `rank` and the passages of the sources behind them, a filter with `where=`, and a tiny in-file
embedder (a hashing bag of character trigrams, no model, no download) that finds a word the notes only contain in another form.
A fresh `Wiki` on the same folder then answers its first search with no rebuild and no model call. This needs NO API key.

    python examples/search_no_model.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import hashlib
import math
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from llmw2 import Candidate, Folder, Note, Route, Source, StepContext, Steps, Wiki, WikiConfig

NOTES = [
    (
        "Battery pack swap",
        "maintenance",
        "Battery pack swap procedure.\nPower off the arm, release the latch and slide the pack out.\n"
        "After the swap run the self test and log the pack serial number in the maintenance book.",
    ),
    (
        "Gripper calibration",
        "maintenance",
        "Gripper calibration steps.\nClose the fingers on the reference block and store the offset.\n"
        "Repeat the calibration after every change of fingers.",
    ),
    (
        "Lidar fault codes",
        "faults",
        "Lidar fault codes.\nCode L3 means the lens is dirty; wipe it and restart the scan.\nCode L5 means the motor is stalled.",
    ),
    (
        "Motor overheating",
        "faults",
        "Motor overheating fault.\nThe drive stops above the limit; let the motor cool and check the fan.\n"
        "A second stop within an hour means the fan must be replaced.",
    ),
    (
        "Docking station",
        "operations",
        "Docking station.\nThe robot returns to the dock when the battery falls below the threshold.\n"
        "The dock LED turns green once charging starts.",
    ),
]


def summarize(ctx: StepContext, source: Source) -> Candidate:
    """The note keeps the first two lines; the rest of the text stays in the raw copy, which search passages read word for word."""
    lines = source.text.splitlines()
    return Candidate(source.title or lines[0], lines[0], [], "\n".join(lines[:2]), fields=dict(source.fields))


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    area = ctx.source.fields["area"] if ctx.source else "general"
    return Route(root, False, [], create=[(area, f"Notes about {area}.")])


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    return None


def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
    return []


STEPS = Steps(name="edge-notes", summarize=summarize, route=route, match=match, relate=relate)


@dataclass
class Trigrams:
    """An embedder is any callable from a list of texts to one vector each. This one hashes the character trigrams of each word, so
    "docked" and "dock" share vectors. It is a stand-in for a local model; it counts what it was asked to embed."""

    dimensions: int = 256
    embedded: list[int] = field(default_factory=list)  # the size of each call

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.embedded.append(len(texts))
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                word = f"^{word}$"
                for i in range(len(word) - 2):
                    vector[int(hashlib.sha256(word[i : i + 3].encode()).hexdigest(), 16) % self.dimensions] += 1.0
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            vectors.append([x / norm for x in vector])
        return vectors


@dataclass
class Report:
    """What the run observed, for a test to assert on."""

    top_path: str = ""
    passage: str = ""
    partial_is_none: bool = False
    filtered_paths: list[str] = field(default_factory=list)
    word_only: list[str] = field(default_factory=list)
    with_embedder: list[str] = field(default_factory=list)
    embedder_calls_while_building: list[int] = field(default_factory=list)
    fresh_hits: list[str] = field(default_factory=list)
    fresh_partial_is_none: bool = False
    fresh_embedded: list[int] = field(default_factory=list)
    fresh_model_calls: int = 0
    index_files: list[str] = field(default_factory=list)
    index_unchanged: bool = False


def main(bundle: Path | None = None) -> Report:
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-search-"))
    report = Report()

    # 1. File the notes. This is the only part that would need a model in CROW mode; a device that only reads never runs it, it is
    #    given the folder (copied, synced or mounted read-only after `build_index`).
    writer = Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=STEPS)
    writer.init()
    for title, area, text in NOTES:
        writer.ingest(text, title=title, fields={"area": area})

    # 2. Build the index once, however long it takes, before the folder goes to the devices: from then on no search is partial and
    #    none waits for a build. (Without it the first search builds in the background and answers `partial` for up to ~5 s.)
    writer.build_index()
    # 3. search(query, k, where, passages): no model call, a `Hits` list. `rank` starts at 1. `passages` are the lines of the raw
    #    copies behind the note that match the query (the note keeps two lines; the copy has three), word for word, best first.
    hits = writer.search("dock charging", k=3)
    report.top_path = hits[0].path
    report.passage = hits[0].passages[0] if hits[0].passages else ""
    report.partial_is_none = hits.partial is None  # a Partial(indexed, notes) says the answer is from a build in progress: retry or accept
    for hit in hits:
        print(f"{hit.rank}. {hit.path}  {hit.title!r}  {hit.summary!r}")
    print("   passage:", report.passage.splitlines()[-1] if report.passage else "")
    print("   partial:", hits.partial)
    print("   no passages wanted:", [h.passages for h in writer.search("dock charging", k=1, passages=0)])

    # 4. `where` keeps the notes whose `fields` hold every key (compared as text; a list holds a value when one item is equal). It
    #    filters on fields, not on folders: to search "inside a folder", file the area as a field when you ingest, as here.
    report.filtered_paths = [h.path for h in writer.search("pack", where={"area": "maintenance"})]
    other_area = [h.path for h in writer.search("pack", where={"area": "faults"})]
    print("where area=maintenance:", report.filtered_paths, "| area=faults:", other_area)

    # 5. Words only (BM25) find the words the notes hold: "docked" is in no note. With an embedder the meaning ranking is fused with
    #    the word ranking. The vectors are kept in the bundle under each note's hash: a note is embedded once, then only queries are.
    report.word_only = [h.path for h in writer.search("docked", k=1)]
    embedder = Trigrams()
    semantic = Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=STEPS, embedder=embedder)
    semantic.build_index()  # embeds the notes whose vector the bundle lacks, so that the first search embeds its query alone
    report.embedder_calls_while_building = list(embedder.embedded)
    report.with_embedder = [h.path for h in semantic.search("docked", k=1, passages=0)]
    print(f"'docked' words only: {report.word_only}; with the embedder: {report.with_embedder}; embed calls: {embedder.embedded}")
    semantic.close()
    writer.close()

    # 6. A fresh Wiki on the same folder (a restart, or another device): no steps are run and no rebuild is needed, because the index
    #    is a file of the bundle shared by every process. The first search reads it; the counters prove no model was called.
    index_files = sorted((bundle / ".llmw2" / "cache").glob("search-v*.sqlite"))
    report.index_files = [p.name for p in index_files]
    before = [(p.stat().st_size, p.stat().st_mtime_ns) for p in index_files]
    fresh_embedder = Trigrams()
    fresh = Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=STEPS, embedder=fresh_embedder)
    try:
        cold = fresh.search("lens dirty", k=2, passages=0)
        report.fresh_hits = [h.path for h in cold]
        report.fresh_partial_is_none = cold.partial is None
        report.fresh_embedded = list(fresh_embedder.embedded)  # [1]: the query; the notes' vectors came from the bundle
        report.fresh_model_calls = fresh.usage.llm.calls + fresh.usage.classifier.calls
        report.index_unchanged = before == [(p.stat().st_size, p.stat().st_mtime_ns) for p in index_files]
        print(f"fresh process: {report.fresh_hits}, partial={cold.partial}, embedded per call={report.fresh_embedded}")
        print(f"model calls: {report.fresh_model_calls}; index file untouched: {report.index_unchanged}")
    finally:
        fresh.close()
    return report


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
