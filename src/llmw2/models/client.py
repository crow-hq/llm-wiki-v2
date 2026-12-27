# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The small JSON-over-HTTP base shared by the LLM and the classifier clients."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import random
import time
from collections.abc import Mapping
from typing import Any, Self

import httpx

from llmw2.errors import ModelError
from llmw2.models.usage import UsageTracker


def reported_cost(usage: dict[str, Any]) -> float | None:
    """USD cost in a usage block, when the provider reports it: `cost` (OpenRouter) or `cost_usd` (OrcaRouter)."""
    for cost in (usage.get("cost"), usage.get("cost_usd")):
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            return float(cost)
    return None


class HttpModel:
    """POST JSON to `{base_url}{path}` with bearer auth and retries on transient errors."""

    kind = "llm"
    retry_status = frozenset({408, 429, 500, 502, 503, 504, 529})
    attempts = 3
    backoff = 0.5  # seconds, doubled on each retry, plus up to as much again at random so clients don't retry in step
    retry_transport = True  # False: a connection that fails or times out is not tried again
    max_retry_after = 30.0  # a provider's Retry-After is honoured up to this; longer waits fail instead of hanging a request

    def __init__(
        self,
        base_url: str,
        model: str,
        usage: UsageTracker,
        *,
        api_key: str = "",
        needs_key: bool = False,
        timeout: float | httpx.Timeout = 60.0,
        client: httpx.Client | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.usage = usage
        self.api_key = api_key
        self.needs_key = needs_key
        self.headers = dict(headers or {})
        self._owns_client = client is None  # a client passed in belongs to the caller, who closes it
        self.client = client or httpx.Client(timeout=timeout)

    def close(self) -> None:
        """Release the connection pool; a no-op for a client passed in."""
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _without_key(self, text: object) -> str:
        """What a server or the HTTP client says of a request, for a message: a key it repeats is left out."""
        return str(text).replace(self.api_key, "[key]") if self.api_key else str(text)

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self.needs_key and not self.api_key:  # fail here, not with the provider's 401 after a round trip
            raise ModelError(f"no API key for the {self.kind}: add one in the settings (the gear) or run llmwiki2 setup")
        headers = {**self.headers, **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {})}
        url = f"{self.base_url}{path}"
        for attempt in range(1, self.attempts + 1):
            self.usage.check()  # a spending cap stops every request, a retry too; an answer from a cache never gets here
            backoff = wait = self.backoff * 2 ** (attempt - 1)
            try:
                response = self.client.post(url, json=payload, headers=headers)
            except httpx.TransportError as e:
                if attempt == self.attempts or not self.retry_transport:
                    raise ModelError(f"{self.kind} request to {url} failed: {self._without_key(e)}") from e
            else:
                if response.status_code < 400:
                    try:
                        data = response.json()
                    except ValueError as e:
                        raise ModelError(f"{self.kind} answered non-JSON from {url}") from e
                    if not isinstance(data, dict):
                        raise ModelError(f"{self.kind} answered a non-object from {url}")
                    return data
                if response.status_code not in self.retry_status or attempt == self.attempts:
                    said = self._without_key(response.text)[:300]
                    raise ModelError(f"{self.kind} {response.status_code} from {url}: {said}", status=response.status_code)
                wait = max(wait, _retry_after(response))
                if wait > self.max_retry_after:
                    raise ModelError(f"{self.kind} {response.status_code} from {url}: busy for {wait:.0f}s, try again later")
            time.sleep(wait + random.uniform(0, backoff))  # the jitter spreads retries, never a provider's Retry-After
        raise AssertionError("unreachable")


def _retry_after(response: httpx.Response) -> float:
    """Seconds the provider asks to wait (Retry-After in seconds), 0 when it does not say."""
    try:
        return max(float(response.headers.get("retry-after", 0)), 0.0)
    except ValueError:  # the HTTP-date form: rare for APIs, the exponential backoff covers it
        return 0.0
