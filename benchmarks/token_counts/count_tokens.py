# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Counts the tokens of `tests/wiki/data/token_texts.json` and `token_texts_holdout.json` with the tokenizers of Granite 4.1 3B,
Gemma 4 E4B and MiniCPM5 2B, rebuilt from their GGUF files in Ollama's store (no model is run), and writes
`tests/wiki/data/token_counts.json`: the file `tests/wiki/test_token_bound.py`
checks `llmw2.agents.tokens.token_bound` against. Run it when the texts change; with no GGUF on this computer it says so and stops, and the
counts already in the file stay.

The byte-level BPE of Granite and MiniCPM5 is rebuilt from the merges of the GGUF (the pre-tokenizer pattern is the one of the GPT-style
models); Gemma's from its merges over the lower-block mark that stands for the space. Rebuilt, a count is within a few tokens of the
`prompt_eval_count` Ollama gives for the same prompt (MiniCPM5: 11 to 13 over 600 prompts, which is why `token_counts.json` keeps that
offset beside the counts). The digest of each GGUF is in the file.

    python benchmarks/token_counts/count_tokens.py
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import glob
import hashlib
import json
import os
import re
import struct
import sys
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEXTS = ROOT / "tests" / "wiki" / "data" / "token_texts.json"
HOLDOUT = ROOT / "tests" / "wiki" / "data" / "token_texts_holdout.json"  # texts written after the bound's constants were chosen
COUNTS = ROOT / "tests" / "wiki" / "data" / "token_counts.json"
STORE = Path(os.environ.get("OLLAMA_MODELS", Path.home() / ".ollama" / "models"))
MANIFESTS = {
    "granite": "manifests/hf.co/ibm-granite/granite-4.1-3b-GGUF/*",
    "gemma": "manifests/registry.ollama.ai/library/gemma4/e4b-it-qat",
    "minicpm": "manifests/hf.co/openbmb/MiniCPM5-2B-GGUF/*",
}
# what the chat template adds to the tokens of the messages, measured against `prompt_eval_count` (MiniCPM5: 11 to 13 on 600 prompts)
TEMPLATE_OFFSET = {"granite": 0, "gemma": 0, "minicpm": 13}

_SIZE = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


def _read(f, fmt: str):
    return struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))[0]


def _string(f) -> str:
    return f.read(_read(f, "Q")).decode("utf-8", "replace")


def _value(f, kind: int):
    if kind == 8:
        return _string(f)
    if kind == 9:
        item = _read(f, "I")
        return [_value(f, item) for _ in range(_read(f, "Q"))]
    return _read(f, _SIZE[kind])


def gguf_meta(path: str) -> dict:
    """The metadata of a GGUF file (its tokenizer's merges and vocabulary are in it)."""
    out: dict = {}
    with open(path, "rb") as f:
        assert f.read(4) == b"GGUF"
        _read(f, "I")
        _read(f, "Q")
        for _ in range(_read(f, "Q")):
            key = _string(f)
            out[key] = _value(f, _read(f, "I"))
    return out


def blob_of(manifest: str) -> str:
    with open(manifest, encoding="utf-8") as f:
        layers = json.load(f)["layers"]
    for layer in layers:
        if layer["mediaType"].endswith("image.model"):
            return str(STORE / "blobs" / layer["digest"].replace(":", "-"))
    raise FileNotFoundError(manifest)


def _merges(meta: dict) -> dict:
    return {tuple(x.split(" ", 1)): i for i, x in enumerate(meta["tokenizer.ggml.merges"])}


def _bytes_to_unicode() -> dict[int, str]:
    bs = list(range(ord("!"), ord("~") + 1)) + list(range(0xA1, 0xAC + 1)) + list(range(0xAE, 0xFF + 1))
    cs, n = bs[:], 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, map(chr, cs), strict=True))


_B2U = _bytes_to_unicode()
_LETTER, _DIGIT = r"[^\W\d_]", r"\d"
_PATTERN = re.compile(
    r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\w]?" + _LETTER + r"+|" + _DIGIT + r"{1,3}| ?[^\s\w]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+"
)


class ByteBPE:
    """Granite's and MiniCPM5's tokenizer: a byte-level BPE over the merges of the GGUF; `count` is the tokens of a text."""

    def __init__(self, meta: dict) -> None:
        self.ranks, self.cache = _merges(meta), {}

    def _word(self, word: str) -> int:
        if word not in self.cache:
            parts = list(word)
            while len(parts) > 1:
                best = min(((self.ranks[p], i) for i, p in enumerate(pairwise(parts)) if p in self.ranks), default=None)
                if best is None:
                    break
                parts[best[1] : best[1] + 2] = [parts[best[1]] + parts[best[1] + 1]]
            self.cache[word] = len(parts)
        return self.cache[word]

    def count(self, text: str) -> int:
        return sum(self._word("".join(_B2U[b] for b in m.encode("utf-8"))) for m in _PATTERN.findall(text))


_MARK = chr(0x2581)  # Gemma's mark for a space
_GEMMA_WORD = re.compile("(?:" + _MARK + "+)?[^" + _MARK + r"\n]+|" + _MARK + r"+|\n+")
_DIGITS = re.compile(r"\d|[^\d]+")


class GemmaBPE:
    """Gemma 4's tokenizer: BPE over the merges of the GGUF, digits one by one, a part outside the vocabulary counted as its bytes."""

    def __init__(self, meta: dict) -> None:
        self.ranks, self.vocab, self.cache = _merges(meta), set(meta["tokenizer.ggml.tokens"]), {}

    def _word(self, word: str) -> int:
        if word not in self.cache:
            parts = list(word)
            while len(parts) > 1:
                best = min(((self.ranks[p], i) for i, p in enumerate(pairwise(parts)) if p in self.ranks), default=None)
                if best is None:
                    break
                parts[best[1] : best[1] + 2] = [parts[best[1]] + parts[best[1] + 1]]
            self.cache[word] = sum(1 if p in self.vocab else len(p.encode("utf-8")) for p in parts)
        return self.cache[word]

    def count(self, text: str) -> int:
        out = 0
        for word in _GEMMA_WORD.findall(text.replace(" ", _MARK)):
            if any(c.isdigit() for c in word):
                out += sum(len(p) if p[0].isdigit() else self._word(p) for p in _DIGITS.findall(word))
            else:
                out += self._word(word)
        return out


def main() -> int:
    texts = json.loads(TEXTS.read_text(encoding="utf-8"))
    counters, digests = {}, {}
    for name, pattern in MANIFESTS.items():
        found = glob.glob(str(STORE / pattern))
        if not found:
            print(f"no GGUF for {name} under {STORE}: the counts in {COUNTS.name} stay as they are", file=sys.stderr)
            return 1
        blob = blob_of(found[0])
        meta = gguf_meta(blob)
        counters[name] = (GemmaBPE if name == "gemma" else ByteBPE)(meta)
        digests[name] = Path(blob).name.removeprefix("sha256-")  # Ollama names a blob by the sha256 of the file
    def count(text: str) -> dict[str, int]:
        return {name: c.count(text) + TEMPLATE_OFFSET[name] for name, c in counters.items()}

    counts = {cls: {part: count(text) for part, text in halves.items()} for cls, halves in texts.items()}
    holdout = json.loads(HOLDOUT.read_text(encoding="utf-8")) if HOLDOUT.exists() else {}
    held = {cls: count(text) for cls, text in holdout.items()}
    digest = {p.name: hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in (TEXTS, HOLDOUT) if p.exists()}
    out = {"texts_sha256": digest, "gguf_sha256": digests, "template_offset": TEMPLATE_OFFSET, "counts": counts, "holdout": held}
    COUNTS.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(f"{len(counts)} classes and {len(held)} held out, counted by {', '.join(counters)} -> {COUNTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
