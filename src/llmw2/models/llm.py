# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The writing model: any provider behind an OpenAI-compatible `/chat/completions`."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import logging
import math
import re
import threading
import time
from typing import Any, TypeVar, overload

import httpx
from pydantic import BaseModel, ValidationError

from llmw2.config import PROVIDERS, LLMConfig, WikiConfig
from llmw2.errors import ModelError, ReplyCut, ReplyInvalid
from llmw2.models.client import HttpModel, reported_cost
from llmw2.models.usage import UsageTracker

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# the spaces before a closing fence are looked at once, from their start: a reply may hold a long run of them
_FENCE = re.compile(r"^```(?:json)?\s*|(?<!\s)\s+```$|```$", re.MULTILINE)

# The output cap of a call. Not in decision_hash: a reply under the cap is the same with or without it (a reply over it fails).
CHARS_PER_TOKEN = 3.5  # Latin-script text; CJK, or JSON that escapes non-ASCII, takes more tokens per character
REPLY_FACTOR = 3  # a call may write this many times the length asked for
MIN_REPLY_TOKENS = 1_024  # no cap is ever lower
REASONING_ROOM = 32_000  # tokens added to the cap when the model may think: they count against it

_CAP_REFUSED = ("max_tokens", "max_completion_tokens", "context length", "maximum context", "max_model_len")
INVALID_RETRIES = 2  # a reply that is not valid JSON of the schema is asked again this many times (`LLM.json`)
_LOOPED = "token repeat limit"  # Ollama's 500 when it stops a model that keeps repeating itself: a bad reply, not an outage


def reply_tokens(chars: int) -> int:
    """The output cap, in tokens, for a reply that should take about `chars` characters."""
    return max(MIN_REPLY_TOKENS, math.ceil(REPLY_FACTOR * chars / CHARS_PER_TOKEN))


_SURROGATE = re.compile("[\ud800-\udfff]")


@overload
def no_surrogates(value: str) -> str: ...
@overload
def no_surrogates(value: Any) -> Any: ...
def no_surrogates(value: Any) -> Any:
    """`value` with every lone UTF-16 surrogate (a reply's "\\ud8a1") made U+FFFD: a note holding one cannot be written
    as UTF-8, and the batch would stop on it. Strings inside lists and objects too."""
    if isinstance(value, str):
        return _SURROGATE.sub("�", value)
    if isinstance(value, list):
        return [no_surrogates(v) for v in value]
    if isinstance(value, dict):
        return {k: no_surrogates(v) for k, v in value.items()}
    return value


def extract_json(text: str) -> str:
    """The first JSON object inside a reply, tolerating code fences and chatter (even with braces) around it.

    An object that does not parse is skipped whole, to the brace that closes it (or to the end of a reply cut short):
    a dict inside it is never taken for the reply, which would read a broken plan as one of its folders, or as none.
    """
    text = _FENCE.sub("", text.strip())
    decoder = json.JSONDecoder()
    skip = 0  # the end of the last object that did not parse
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        if start < skip:
            continue
        try:
            obj, end = decoder.raw_decode(text, start)
        except ValueError:
            skip = _closing(text, start)
            continue
        if isinstance(obj, dict):
            return text[start:end]
    return text


def _closing(text: str, start: int) -> int:
    """Just past the brace that closes the one at `start`, counting braces outside strings; the end of the text if none."""
    depth, quoted, escaped = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if quoted:
            escaped, quoted = (False, True) if escaped else (ch == "\\", ch != '"')
        elif ch == '"':
            quoted = True
        elif ch in "{}":
            depth += 1 if ch == "{" else -1
            if depth == 0:
                return i + 1
    return len(text)


class LLM(HttpModel):
    kind = "llm"

    def __init__(self, cfg: LLMConfig, usage: UsageTracker, *, client: httpx.Client | None = None) -> None:
        super().__init__(
            cfg.base_url, cfg.model, usage, api_key=cfg.api_key, needs_key=not cfg.ready, timeout=cfg.timeout, client=client,
            headers=PROVIDERS[cfg.provider].headers,
        )
        self.temperature = cfg.temperature
        self.seed = cfg.seed
        self.pin = cfg.pin_provider if cfg.provider == "openrouter" else []
        self._openrouter = cfg.provider == "openrouter"
        self._routed = cfg.provider == "orcarouter"  # its "orcarouter/…" names pick a model for each request, which the reply names
        self._require = True  # a pinned provider is asked to take every parameter, until OpenRouter finds no endpoint that does
        self._json_mode = True  # retries ask for response_format json_object, until the provider refuses it
        # Ollama holds a retry to the reply's schema (constrained decoding)
        self._schema_retry = cfg.provider == "ollama"
        self._cap = True  # requests carry the output cap, until the provider refuses it
        if cfg.pin_provider and not self.pin:
            log.warning("pin_provider only works on OpenRouter: ignored for provider %r", cfg.provider)
        preset = PROVIDERS[cfg.provider]
        # No switch when reasoning is wanted, or when the caller's extra_body already says how much.
        off = preset.reasoning_off if not cfg.reasoning and not (preset.reasoning_off or {}).keys() & cfg.extra_body.keys() else None
        self.extra_body = {**(off or {}), **cfg.extra_body}  # the caller's extra_body wins, reasoning included
        self._least = preset.reasoning_least if off else None  # tried once, if the model refuses the off switch
        self._cap_field = preset.max_tokens_field
        self._thinks = not off  # known not to think only while the off switch is applied
        # thinking was asked off (or to the least): a reply with no content and text in its reasoning field is the reply, put there by a
        # provider's reasoning parser (`_from_reasoning`)
        self._quiet = off is not None
        if cfg.provider == "ollama" and preset.reasoning_off and preset.reasoning_off.items() <= cfg.extra_body.items():
            self._thinks = False  # Ollama only: the caller's extra_body is the off switch itself, so the cap needs no reasoning room
        self._least_applied = False  # True once the switch to the least reasoning happened
        self._switch_lock = threading.Lock()

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        op: str = "",
        json_mode: bool | dict[str, Any] = False,
        max_tokens: int | None = None,
        seed: int | None = None,
    ) -> str:
        """`json_mode`: True asks for a JSON object, a JSON schema for an object of that schema. `seed` replaces the configured one."""
        seed = self.seed if seed is None else seed
        start = time.perf_counter()
        reasoning_resent = False  # each request resends at most once for reasoning
        while True:
            built_switched = self._least_applied  # whether this request's body carries the least-reasoning fields
            built_required = self._require  # whether this request's body carries require_parameters
            try:
                data = self._post("/chat/completions", self._body(messages, json_mode, max_tokens, seed))
                break
            except ModelError as e:
                text = str(e).lower()
                if e.status == 400 and "reasoning" in text and not reasoning_resent and self._switch_reasoning(built_switched):
                    reasoning_resent = True
                elif max_tokens is not None and self._cap and e.status in (400, 404) and any(w in text for w in _CAP_REFUSED):
                    log.info("%s refuses the output cap: sending requests without it from now on", self.model)
                    self._cap = False
                elif e.status == 404 and self.pin and not json_mode and "no endpoints" in text:  # with json_mode, `_retry` decides first
                    if not built_required:
                        self._require = True  # the pin is not what failed: later calls ask for it again
                        raise ModelError(
                            f"llm {op or 'chat'}: OpenRouter has no endpoint of {self.pin} for {self.model} with these parameters, "
                            f"even without require_parameters: check pin_provider (OKF_LLM_PIN_PROVIDER) and the model: {e}",
                            status=e.status,
                        ) from e
                    log.info("%s: no endpoint of %s takes every parameter: sending without require_parameters", self.model, self.pin)
                    self._require = False
                elif e.status == 500 and _LOOPED in text:
                    raise ReplyInvalid(f"llm {op or 'chat'}: the server stopped a reply repeating itself: {e}", status=e.status) from e
                else:
                    raise
        usage = data.get("usage") or {}
        try:
            finish = data["choices"][0].get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            finish = None
        finish = finish if isinstance(finish, str) else None
        said = self._from_reasoning(data, op) if finish != "length" else None
        self.usage.record(
            "llm",
            self.model,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
            op=op,
            seconds=time.perf_counter() - start,
            cost=reported_cost(usage),
            cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            provider=data["provider"] if isinstance(data.get("provider"), str) else None,
            temperature=self.temperature,
            seed=seed,
            finish_reason=finish,
            from_reasoning=said is not None,
            answered_by=data["model"] if self._routed and isinstance(data.get("model"), str) else None,
        )
        if finish == "length":
            out = usage.get("completion_tokens")
            cut = f"cut at {out} output tokens" if out is not None else "cut"
            try:
                written = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                written = None
            raise ReplyCut(f"llm {op or 'chat'}: reply {cut} (finish_reason length)", text=written if isinstance(written, str) else "")
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise ReplyInvalid(f"llm reply without content: {str(data)[:300]}") from e
        return no_surrogates(said if said is not None else content or "")

    def _from_reasoning(self, data: dict[str, Any], op: str) -> str | None:
        """The reply's text when it came in the reasoning field, else None. With thinking asked off (or to the least), a message with
        no content (null, empty or blank) and text in `reasoning` (or `reasoning_content`) gives that text: some providers' parsers
        put the whole reply there when the model writes no mark that ends its thinking, and the reply would be lost (an empty answer,
        a JSON asked again). With thinking on, the reasoning is thinking, never the reply. Said in the log and in the usage record
        (`from_reasoning`), so that a run can count and read these replies."""
        if not self._quiet:
            return None
        try:
            message = data["choices"][0]["message"]
            content = message["content"]
        except (KeyError, IndexError, TypeError):
            return None
        if not isinstance(message, dict) or (isinstance(content, str) and content.strip()):
            return None
        said = message.get("reasoning") or message.get("reasoning_content")
        if not (isinstance(said, str) and said.strip()):
            return None
        log.warning("llm %s: a reply with no content, its text in the reasoning field: taken as the reply", op or "chat")
        return said

    def _switch_reasoning(self, built_switched: bool) -> bool:
        """Whether to resend after a 400 on reasoning: switches once to the least reasoning (thread-safe).

        A request built before another thread's switch is resent too, with a body built now.
        """
        with self._switch_lock:
            if not self._least_applied and self._least:
                log.info("%s must think: asking for the least reasoning from now on", self.model)
                self.extra_body, self._least, self._thinks = {**self.extra_body, **self._least}, None, True
                self._least_applied = True
                return True
            return self._least_applied and not built_switched

    def _body(
        self,
        messages: list[dict[str, str]],
        json_mode: bool | dict[str, Any] = False,
        max_tokens: int | None = None,
        seed: int | None = None,
    ) -> dict[str, Any]:
        required = {"require_parameters": True} if self._require else {}
        pin = {"provider": {"order": self.pin, "allow_fallbacks": False, **required}} if self.pin else {}
        seeded = {"seed": seed} if seed is not None else {}
        body = {**pin, **seeded, **self.extra_body, "model": self.model, "messages": messages, "temperature": self.temperature}
        if json_mode:
            body["response_format"] = (
                {"type": "json_schema", "json_schema": {"name": "reply", "schema": json_mode}}
                if isinstance(json_mode, dict)
                else {"type": "json_object"}
            )
            if self._openrouter and (self._require or not self.pin):
                body["provider"] = {**body.get("provider", {}), "require_parameters": True}
        if max_tokens is not None and self._cap and not {"max_tokens", "max_completion_tokens"} & body.keys():  # the caller's cap wins
            body[self._cap_field] = max_tokens + (REASONING_ROOM if self._thinks else 0)
        return body

    def complete(
        self,
        system: str,
        user: str,
        *,
        op: str = "",
        max_tokens: int | None = None,
        keep_cut: bool = False,
        cut: list[str] | None = None,
        seed: int | None = None,
    ) -> str:
        """The reply as text. With `max_tokens`, a reply cut at the limit is asked once more, shorter, then ModelError.

        With `keep_cut`, a reply cut at the limit is not asked again: what was written is returned, with a warning,
        and appended to `cut` if given (so the caller knows the reply is unfinished). `seed` replaces the configured one.
        """
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        extra: dict[str, Any] = {} if seed is None else {"seed": seed}  # only when given: a stand-in `chat` need not take it
        try:
            return no_surrogates(self.chat(messages, op=op, max_tokens=max_tokens, **extra))
        except ReplyCut as e:
            if keep_cut:
                log.warning("%s: reply cut at the output cap: kept the %d characters written", op, len(e.text))
                if cut is not None:
                    cut.append(no_surrogates(e.text))
                return no_surrogates(e.text)
            if max_tokens is None:
                raise
        messages = [messages[0], {"role": "user", "content": user + _cut_note(max_tokens)}]
        return no_surrogates(self.chat(messages, op=op, max_tokens=max_tokens, **extra))

    def json(self, system: str, user: str, schema: type[T], *, op: str = "", max_tokens: int | None = None) -> T:
        """Ask for one JSON object and validate it; up to two retries on invalid JSON (first in JSON mode, then plainly), then ModelError.

        With `max_tokens`, one more retry when the reply is cut at the limit; four requests at most.

        A reply that is not valid is asked again twice: first in JSON mode, then plainly with what was wrong said again (a model that
        answers `{"title": ":"}` in both leaves a document with no note, and the third request is the only cost of it); a valid
        reply is taken at the first request, as it always was. The cut retry and the invalid ones are counted apart.
        """
        user = f"{user}\n\nReply with a single JSON object and nothing else."
        notes = ""  # what the retries add to the user message
        cut_retried = False
        invalid = 0  # the invalid replies so far (INVALID_RETRIES + 1 of them end the request)
        while True:
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user + notes}]
            try:
                if invalid == 1:
                    reply = self._retry(messages, op, max_tokens, schema.model_json_schema() if self._schema_retry else None)
                else:  # the first request, and the last retry (plain, with the note of what was wrong)
                    reply = self.chat(messages, op=op, max_tokens=max_tokens)
            except ReplyCut:
                if max_tokens is None or cut_retried:
                    raise
                cut_retried = True
                log.warning("llm %s: the reply was cut at max_tokens %d: asking again, shorter", op or "json", max_tokens)
                notes += _cut_note(max_tokens)
                continue
            try:
                return schema.model_validate(no_surrogates(json.loads(extract_json(reply))))
            except (ValueError, ValidationError) as e:
                if invalid >= INVALID_RETRIES:
                    raise ReplyInvalid(f"llm {op or 'json'} reply invalid after retry: {_short(e)}") from e
                invalid += 1
                notes += f"\n\nA previous reply to this request was not valid: {_short(e)} Reply with only the JSON object."

    def _retry(self, messages: list[dict[str, str]], op: str, max_tokens: int | None = None, schema: dict[str, Any] | None = None) -> str:
        """The retry, in JSON mode (held to `schema` if given); asked once more without it if the provider refuses response_format."""
        try:
            return self.chat(messages, op=op, json_mode=(schema or True) if self._json_mode else False, max_tokens=max_tokens)
        except ModelError as e:
            text = str(e).lower()
            refused = any(w in text for w in ("response_format", "json_object", "no endpoints"))
            if not (self._json_mode and e.status in (400, 404) and refused):
                raise
            log.info("%s refuses response_format: retrying without it from now on", self.model)
            self._json_mode = False
            return self.chat(messages, op=op, max_tokens=max_tokens)


def _cut_note(max_tokens: int) -> str:
    return (
        f"\n\nYour previous reply to this request was cut off at the length limit ({max_tokens} tokens). "
        "Reply again, complete and much shorter; do not repeat yourself."
    )


def _short(e: Any) -> str:
    return str(e).replace("\n", " ")[:300]


def probe(llm: LLM) -> str:
    """One tiny request, to tell a working model from a wrong key or address (ModelError)."""
    return llm.chat([{"role": "user", "content": "Reply with the single word OK."}], op="settings/probe").strip()[:200]


SHOW_TIMEOUT = 3.0  # seconds: a local Ollama answers /api/show in milliseconds, and one that hangs does not hold a wiki as it opens


def ollama_num_ctx(cfg: WikiConfig, client: httpx.Client | None = None) -> int | None:
    """The context window Ollama gives the writer, in tokens (`num_ctx` of its `/api/show`); None for another provider, or when
    Ollama does not answer or the model sets none. Never raises."""
    if cfg.llm.provider != "ollama":
        return None
    own = client is None
    http = client or httpx.Client(timeout=SHOW_TIMEOUT)
    try:
        url = cfg.llm.base_url.rstrip("/").removesuffix("/v1")
        info = http.post(f"{url}/api/show", json={"model": cfg.llm.model}).raise_for_status().json()
        params = info["parameters"]
        lines = params.splitlines() if isinstance(params, str) else [f"{k} {v}" for k, v in params.items()]
        return next(int(line.split()[1]) for line in lines if line.split()[:1] == ["num_ctx"])
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError, IndexError, StopIteration):
        return None  # no answer, or no num_ctx set: nothing to say
    finally:
        if own:
            http.close()


def _call_chars(cfg: WikiConfig, read_chars: int) -> float:
    """Characters one call can take with `read_chars`: a prompt and the note the model writes."""
    at = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={"read_chars": read_chars})})
    return at.effective_read_chars + 1.2 * at.note_ceiling


def window_read_chars(cfg: WikiConfig, num_ctx: int) -> int:
    """The largest `read_chars` (from 8,000 up to the provider's default) with which a call fits in a window of `num_ctx` tokens:
    about 11,200 characters for 4,096 tokens, and the provider's 16,000 from 8,192 on. What a wiki on Ollama takes when
    `llm.read_chars` is not set and the model's `num_ctx` is known."""
    lo, hi = 8_000, min(PROVIDERS[cfg.llm.provider].read_chars, max(8_000, int(num_ctx * CHARS_PER_TOKEN)))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if _call_chars(cfg, mid) / CHARS_PER_TOKEN <= num_ctx else (lo, mid - 1)
    return lo


def context_warning(cfg: WikiConfig, client: httpx.Client | None = None) -> str | None:
    """For Ollama: a warning when its context window (`num_ctx`) is smaller than a prompt can be; else None. Never raises.
    With `llm.read_chars` not set, the wiki takes it from `num_ctx` (`window_read_chars`), which fits unless the window is
    smaller than 8,000 characters need."""
    if (num_ctx := ollama_num_ctx(cfg, client)) is None:
        return None
    read_chars = cfg.llm.read_chars if cfg.llm.read_chars is not None else window_read_chars(cfg, num_ctx)
    need = _call_chars(cfg, read_chars)
    if need / CHARS_PER_TOKEN <= num_ctx:
        return None
    return (
        f"{cfg.llm.model} has a context of {num_ctx} tokens in Ollama, and a call can take about {round(need / CHARS_PER_TOKEN)}: "
        "Ollama would silently cut the start of long prompts. Raise num_ctx in the model's Modelfile, or lower Characters per call "
        "(left empty, the wiki takes it from num_ctx)."
    )


def _chats(kinds: list[str] | None) -> bool:
    """Whether a model OrcaRouter lists answers `/chat/completions`: it lists embeddings, images, video and Jev too, and says what
    each one takes. One of which it does not say is kept."""
    return kinds is None or "openai" in kinds


def live_models(llm: LLMConfig, client: httpx.Client | None = None) -> list[str]:
    """The text models the provider offers right now (GET {base_url}/models); [] when it does not say."""
    headers = {"Authorization": f"Bearer {llm.api_key}"} if llm.api_key else {}
    own = client is None
    http = client or httpx.Client(timeout=10)
    try:
        response = http.get(f"{llm.base_url.rstrip('/')}/models", headers=headers)
        data = response.raise_for_status().json()["data"]
        return [
            str(m["id"]).removeprefix("models/")  # Gemini names them models/<id>
            for m in data
            if m.get("id")
            and "text" in ((m.get("architecture") or {}).get("output_modalities") or ["text"])
            and (llm.provider != "orcarouter" or _chats(m.get("supported_endpoint_types")))
        ]
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        return []
    finally:
        if own:
            http.close()
