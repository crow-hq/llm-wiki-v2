# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The embedder of `Wiki.search` and `ask`, built from the settings: texts in, one vector each out.

Two protocols: an OpenAI-compatible `POST {base_url}/embeddings` (OpenAI, a gateway, vLLM, LM Studio, llama.cpp) and
Ollama's `POST {base_url}/api/embed`. The texts go in batches of `BATCH` texts and `BATCH_CHARS` characters at most;
a provider that refuses a batch (400, 404 or 413) gets it again in halves, and the smaller size is kept for the next ones.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

from typing import Any

import httpx

from llmw2.config import EmbedderConfig
from llmw2.errors import ModelError
from llmw2.models.client import HttpModel
from llmw2.models.usage import UsageTracker

BATCH = 16  # texts per request
# Ollama cuts a text at the model's window, but an encoder reads a text in one batch, 2,048 tokens unless told otherwise: with some models a
# text between the two is refused instead of cut
OLLAMA_WINDOW = {"num_ctx": 8192, "num_batch": 8192}
BATCH_CHARS = 24_000  # characters per request, but not on Ollama: a request of texts that together run past the window of common models
# (8,192 tokens, about 4 characters a token) is refused by some providers
_TOO_BIG = (
    "too large",
    "too long",
    "too big",
    "too many",
    "exceed",
    "maximum context",
    "maximum input",
    "context length",
    "context window",
    "token limit",
    "max tokens",
    "input length",
    "batch size",
    "payload size",
    "request size",
    "no endpoints",
)


class HttpEmbedder(HttpModel):
    """A callable from a list of texts to a list of vectors, in the order of the texts."""

    kind = "embedder"

    def __init__(self, cfg: EmbedderConfig, usage: UsageTracker, *, client: httpx.Client | None = None) -> None:
        # Ollama is up or it is not: a second to connect, once, and a search goes on by words meanwhile
        ollama = cfg.provider == "ollama"
        timeout = httpx.Timeout(cfg.timeout, connect=min(1.0, cfg.timeout)) if ollama else cfg.timeout
        super().__init__(cfg.base_url, cfg.model, usage, api_key=cfg.api_key, timeout=timeout, client=client)
        self.retry_transport = not ollama
        self.provider = cfg.provider
        self._options: dict[str, int] = {}  # Ollama's: `OLLAMA_WINDOW` once it refused a text for its length
        self._size = BATCH  # texts per request, lowered when a call got through only with smaller requests

    def __call__(self, texts: list[str]) -> list[list[float]]:
        limit = [self._size]  # this call's size: kept for the next calls only if the call succeeds
        out = self._run(texts, limit)
        self._size = min(self._size, limit[0])
        return out

    def _run(self, texts: list[str], limit: list[int]) -> list[list[float]]:
        """The vectors of `texts`, in requests of at most `limit[0]` texts (and `BATCH_CHARS` characters, but on Ollama)."""
        out: list[list[float]] = []
        i = 0
        while i < len(texts):
            n, chars = 0, 0
            while i + n < len(texts) and n < limit[0] and (self.provider == "ollama" or n == 0 or chars + len(texts[i + n]) <= BATCH_CHARS):
                chars += len(texts[i + n])
                n += 1
            out += self._send(texts[i : i + n], limit)
            i += n
        return out

    def _send(self, texts: list[str], limit: list[int]) -> list[list[float]]:
        """One request. Refused as too big (413, or a 400 or 404 that speaks of size), it goes again in two halves, the rest
        in requests of the size that worked. Ollama truncates: a refusal there for a text's length goes again with a wider
        batch (`OLLAMA_WINDOW`), kept from then on, and any other is raised as it is."""
        try:
            return self._batch(texts)
        except ModelError as e:
            text = str(e).lower()
            if self.provider == "ollama" and e.status in (400, 413) and "context length" in text and not self._options:
                self._options = OLLAMA_WINDOW
                return self._send(texts, limit)
            if self.provider == "ollama" or not (e.status == 413 or (e.status in (400, 404) and any(w in text for w in _TOO_BIG))):
                raise
            if len(texts) == 1:
                raise ModelError(
                    f"embedder {self.provider} refused a single text of {len(texts[0])} characters: {e}", status=e.status
                ) from e
            half = len(texts) // 2
            first = self._send(texts[:half], limit)
            limit[0] = min(limit[0], half)
            return first + self._run(texts[half:], limit)

    def _batch(self, texts: list[str]) -> list[list[float]]:
        if self.provider == "ollama":  # truncate: a text longer than the model's window is cut, not refused
            body: dict[str, Any] = {"model": self.model, "input": texts, "truncate": True}
            data = self._post("/api/embed", {**body, "options": self._options} if self._options else body)
            vectors = data.get("embeddings")
        else:
            data = self._post("/embeddings", {"model": self.model, "input": texts})
            rows = data.get("data")
            vectors = [r.get("embedding") if isinstance(r, dict) else None for r in sorted_rows(rows)]
        if not isinstance(vectors, list) or len(vectors) != len(texts) or not all(_vector(v) for v in vectors):
            raise ModelError(f"embedder {self.provider} answered {_count(vectors)} vectors for {len(texts)} texts")
        return [[float(x) for x in v] for v in vectors]


def sorted_rows(rows: Any) -> list[Any]:
    """The rows of an OpenAI-style answer in the order of the texts (`index`), as listed when they have none."""
    if not isinstance(rows, list):
        return []
    if all(isinstance(r, dict) and isinstance(r.get("index"), int) for r in rows):
        return sorted(rows, key=lambda r: r["index"])
    return rows


def _vector(v: Any) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)


def _count(vectors: Any) -> int | str:
    return len(vectors) if isinstance(vectors, list) else "no"
