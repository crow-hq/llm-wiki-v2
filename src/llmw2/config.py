# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Configuration: plain pydantic models, filled from `OKF_*` environment variables."""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import json
import os
import warnings
from collections.abc import Collection, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from llmw2 import __version__
from llmw2.errors import ConfigError


class Provider(NamedTuple):
    """An OpenAI-compatible endpoint: where it is, which variable holds its key, models to suggest."""

    base_url: str
    key_env: str  # "" when the endpoint takes no key
    models: tuple[str, ...]  # suggestions; the first is the default
    reasoning_off: Mapping[str, Any] | None = None  # request fields that turn thinking off; None: no one switch
    reasoning_least: Mapping[str, Any] | None = None  # for models that must think and refuse the off switch with a 400
    read_chars: int = 16_000  # characters one prompt may hold, when the user does not say and the model's window is not known
    max_tokens_field: str = "max_tokens"  # the request field that caps the output; OpenAI's reasoning models reject "max_tokens"
    # True for a hosted API, which runs many calls at once: the calls of one document that could go together (the parts of a long
    # source) are made at once. False for a server that may run one at a time and queue the rest without a byte: they go in turn
    # there, so none waits in its queue behind its siblings past `timeout`
    parallel: bool = True
    headers: Mapping[str, str] = MappingProxyType({})  # sent with every request, beside the key


ORCAROUTER_COST = MappingProxyType({"X-OrcaRouter-Include-Cost": "true"})  # without it a reply does not say what it cost

# seconds a search or passage index waits for a build before answering from what is built so far
BUILD_WINDOW = 4.75

PROVIDERS: dict[str, Provider] = {
    # The settings page also asks the provider for its live model list (GET {base_url}/models).
    "openrouter": Provider(
        "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
        # the first is the default: the writer CROW's thresholds and benchmarks are calibrated with
        ("deepseek/deepseek-v4.1-flash", "google/gemini-3.8-flash", "anthropic/claude-sonnet-5", "openai/gpt-6-luna"),
        {"reasoning": {"enabled": False}},  # deepseek-v4.1-flash: 35 output tokens to name a folder, 2722 with effort minimal
        {"reasoning": {"effort": "minimal"}},  # gemini-3.8-flash must think: 400 to the off switch, this one it takes
        read_chars=100_000,
    ),
    "orcarouter": Provider(
        "https://api.orcarouter.ai/v1", "ORCAROUTER_API_KEY",
        # the default is the same writer as on OpenRouter; "orcarouter/auto" picks a model for each request
        ("deepseek/deepseek-v4.1-flash", "openai/gpt-6-luna", "anthropic/claude-sonnet-5", "orcarouter/auto"),
        {"reasoning_effort": "none"},  # "reasoning": {"enabled": false} is taken without an error, and deepseek thinks all the same
        {"reasoning_effort": "low"},
        read_chars=100_000, headers=ORCAROUTER_COST,
    ),
    "openai": Provider(
        "https://api.openai.com/v1", "OPENAI_API_KEY", ("gpt-6-luna", "gpt-6-sol"),
        read_chars=100_000, max_tokens_field="max_completion_tokens",
    ),
    "gemini": Provider(
        "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY",
        ("gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.5-flash-lite"),
        read_chars=100_000,
    ),
    "ollama": Provider(
        "http://localhost:11434/v1", "", ("gemma4", "qwen3.8"),
        {"reasoning_effort": "none"},  # without it every capped reply gets the reasoning room, and a runaway small model writes it all
        {"reasoning_effort": "low"},
        parallel=False,  # one call at a time per model on most machines (OLLAMA_NUM_PARALLEL), the rest queued without a byte
    ),
    # vLLM, LM Studio, llama.cpp, a gateway: set base_url (and api_key if it wants one); how many calls it runs at once is not known
    "custom": Provider("", "", (), parallel=False),
}

# Characters a prompt takes beyond the text it carries (rules, instructions, titles), and the usual longest note body.
PROMPT_ROOM = 6_000
NOTE_CAP = 10_000
SHORT_SOURCE = 1_500  # `short_source` when it is not set
NOTE_RATIO = 4  # a proportional note is about this many times shorter than its source
NOTE_MAX = 45_000  # the longest note a proportional length asks for, when a call holds that much

JEV = "typesafe/jev-1.13"  # pinned: thresholds are calibrated per model version

# Where the CROW classifier runs, apart from the LLM: every route speaks the System One API.
CLASSIFIER_PROVIDERS: dict[str, Provider] = {
    "openrouter": Provider("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", (JEV,)),
    "orcarouter": Provider("https://api.orcarouter.ai/v1", "ORCAROUTER_API_KEY", (JEV,), headers=ORCAROUTER_COST),
    "typesafe": Provider("https://api.typesafe.ai/v1", "TYPESAFE_API_KEY", (JEV,)),
    # Any System One server, such as Laya on this computer (`LAYA_PORT=8001 laya-serve`: the wiki takes 8000): set
    # base_url, and api_key if it wants one. It starts from the Laya thresholds preset and from "typed-decisions", the
    # Laya checkpoint that preset was measured on ("auto" lets Laya pick its English or multilingual one per note).
    "custom": Provider("", "", ("typed-decisions", "auto", "english", "multilingual")),
}

# The providers that run both models, each with one key for the two.
ROUTERS = tuple(name for name, preset in PROVIDERS.items() if preset.key_env and name in CLASSIFIER_PROVIDERS)

# How the settings page and the errors name each provider.
NAMES = {
    "openrouter": "OpenRouter", "orcarouter": "OrcaRouter", "openai": "OpenAI", "gemini": "Gemini", "ollama": "Ollama",
    "typesafe": "TypeSafe", "custom": "your server",
}


def clean_key(key: str) -> str:
    """An API key as it goes in a request header, without the spaces and line ends a paste leaves around it. ValueError for
    one no header can carry, which the HTTP client would refuse with the key in its message."""
    key = key.strip()
    if not (key.isascii() and key.isprintable()):
        raise ValueError("the API key holds a line break or a character no key has: copy it again")
    return key


class LLMConfig(BaseModel):
    """The writing model, behind any OpenAI-compatible `/chat/completions` (see PROVIDERS)."""

    model_config = ConfigDict(hide_input_in_errors=True)  # an error is printed and logged: never with the key in it

    provider: str = "openrouter"
    base_url: str = ""  # empty: the provider's
    model: str = ""  # empty: the provider's first suggestion
    api_key: str = ""
    temperature: float = Field(0.1, ge=0, le=2)
    seed: int | None = None  # sent with every request when set; providers that support it answer the same prompt the same way
    # OpenRouter only: providers allowed to answer, in order, with no fallback to any other (a down one fails the call).
    # Sent as {"provider": {"order": ..., "allow_fallbacks": false, "require_parameters": true}}; extra_body["provider"] wins.
    pin_provider: list[str] = Field(default_factory=list)
    timeout: float = Field(120.0, gt=0)
    # Characters one prompt may hold, text and rules together; None: the provider's (PROVIDERS). Longer sources are read in parts.
    read_chars: int | None = Field(None, ge=8_000)
    # Thinking before answering made filing 5-40x slower in our runs (hidden tokens) and no better: off where the provider can.
    reasoning: bool = False
    # For small local writers, which ignore "write in the language of the source": the prompts that write a note end with a
    # line naming the source's language when it is not English (found by function words, no model call).
    note_language: bool = False
    # For small local writers: the note is written in two calls, its body as plain text and then its title, summary and tags
    # from the body, instead of one JSON reply (`summarize` and the final write of a long source).
    note_steps: bool = False
    # With `note_steps`: a source of fewer words than this is its own body, and only the title, summary and tags are asked
    # for. 0: every body is written.
    note_copy_words: int = Field(0, ge=0)
    # With `note_steps`: a source too long for one call is its own body instead of being written from notes on its parts,
    # which a small writer combines losing much of them; only the title, summary and tags are asked for.
    note_copy_parts: bool = False
    # Extra JSON fields for every request. OpenRouter example:
    # {"provider": {"order": ["together", "coreweave"]}} to pin faster providers.
    extra_body: dict[str, Any] = Field(default_factory=dict)

    _key = field_validator("api_key")(clean_key)

    @field_validator("pin_provider", mode="before")
    @classmethod
    def _split_providers(cls, value: Any) -> Any:
        """A comma-separated string (environment, settings file) is a list."""
        return [p.strip() for p in value.split(",") if p.strip()] if isinstance(value, str) else value

    @model_validator(mode="after")
    def _fill_from_provider(self) -> LLMConfig:
        preset = PROVIDERS.get(self.provider)
        if preset is None:
            raise ValueError(f"unknown provider {self.provider!r}: use one of {', '.join(PROVIDERS)}")
        self.base_url = self.base_url or preset.base_url
        self.model = self.model or next(iter(preset.models), "")
        if not self.base_url or not self.model:
            raise ValueError(f"provider {self.provider!r} needs a base_url and a model")
        return self

    @property
    def ready(self) -> bool:
        """False while the provider still wants a key."""
        return bool(self.api_key or not PROVIDERS[self.provider].key_env)


class ClassifierConfig(BaseModel):
    """The CROW typed classifier, reached through the System One API (POST {base_url}/systemone); see CLASSIFIER_PROVIDERS."""

    model_config = ConfigDict(hide_input_in_errors=True)

    provider: str = "openrouter"
    base_url: str = ""  # empty: the provider's
    model: str = ""  # empty: the provider's, pinned (thresholds are calibrated per model version)
    api_key: str = ""
    timeout: float = Field(8.0, gt=0)  # it answers in under a second; a slow call is dropped and the LLM decides (paper: 60)
    attempts: int = Field(1, gt=0)  # every caller falls back to the LLM, so a retry only makes the ingest wait (paper: 3)
    state_chars: int = Field(6_000, gt=0)  # compact state: title, summary and opening passage
    request_chars: int = Field(90_000, gt=0)  # state + questions per request (~32k tokens on OpenRouter)
    # Keep the answers in the bundle (.llmw2/cache), under a hash of the request: a rebuild, a resumed sync or a repeated
    # audit then asks the classifier nothing it was already asked. A sync of new documents asks only new questions.
    cache: bool = False

    _key = field_validator("api_key")(clean_key)

    @model_validator(mode="after")
    def _fill_from_provider(self) -> ClassifierConfig:
        preset = CLASSIFIER_PROVIDERS.get(self.provider)
        if preset is None:
            raise ValueError(f"unknown classifier provider {self.provider!r}: use one of {', '.join(CLASSIFIER_PROVIDERS)}")
        self.base_url = self.base_url or preset.base_url
        self.model = self.model or preset.models[0]
        if not self.base_url:
            raise ValueError(f"classifier provider {self.provider!r} needs a base_url")
        return self

    @property
    def ready(self) -> bool:
        """False while the provider still wants a key."""
        return bool(self.api_key or not CLASSIFIER_PROVIDERS[self.provider].key_env)


EMBEDDER_URLS = {"openai": "https://api.openai.com/v1", "ollama": "http://localhost:11434"}


DEFAULT_FUSION: Literal["slots", "rrf"] = "rrf"  # `EmbedderConfig.fusion`, and the fusion of a `NoteSearch` that is not told


class EmbedderConfig(BaseModel):
    """The embedder of `Wiki.search` and `ask`: none by default. `openai` is any server with `POST {base_url}/embeddings`
    (a gateway, vLLM, LM Studio, llama.cpp too: set base_url); `ollama` is `POST {base_url}/api/embed`. The prefixes serve an
    embedder passed as a callable too."""

    model_config = ConfigDict(hide_input_in_errors=True)

    provider: Literal["", "openai", "ollama"] = ""  # empty: no embedder, search is BM25 alone
    base_url: str = ""  # empty: the provider's (openai: https://api.openai.com/v1, ollama: http://localhost:11434)
    model: str = ""
    api_key: str = ""  # optional
    timeout: float = Field(60.0, gt=0)
    # put as is before each query and before each note's text: the instruction some models want (Qwen3-Embedding, EmbeddingGemma,
    # nomic, bge's for short queries): a setting of the embedder, chosen with its model, not a lever of the answer. Empty by default.
    # A note's vector is kept under its document prefix too: changing it embeds every note again, the query prefix costs nothing
    query_prefix: str = ""
    document_prefix: str = ""
    # how the notes by words and by meaning make one list: "slots" (k - 1 by meaning, then the best by words), or "rrf"
    # (Reciprocal Rank Fusion of the two lists, the first note of each list always among the ones returned: the default;
    # OKF_EMBEDDER_FUSION=slots gives the earlier search back). With no embedder the two give the same list
    fusion: Literal["slots", "rrf"] = DEFAULT_FUSION

    _key = field_validator("api_key")(clean_key)

    @model_validator(mode="after")
    def _fill_from_provider(self) -> EmbedderConfig:
        if self.provider:
            self.base_url = self.base_url or EMBEDDER_URLS[self.provider]
            if not self.model:
                raise ValueError(f"embedder provider {self.provider!r} needs a model")
        return self

    @property
    def enabled(self) -> bool:
        return bool(self.provider)


# Retrieval settings of CROW that no longer exist: `ask` finds its notes with the search. Seen in the environment, the
# settings file or a caller's mapping they are ignored, with one DeprecationWarning per name and process.
REMOVED_CROW = ("tau_fold", "tau_ret", "retrieval_beam")
_WARNED_REMOVED: set[str] = set()


def warn_removed_crow(names: Collection[str], where: str) -> None:
    for name in REMOVED_CROW:
        if name in names and name not in _WARNED_REMOVED:
            _WARNED_REMOVED.add(name)
            warnings.warn(
                f"crow.{name} ({where.format(name.upper())}) was removed and is ignored: `ask` finds its notes with the search "
                "(see crow.rerank and crow.k)", DeprecationWarning, stacklevel=2,
            )


def warn_removed_source_chars(names: Collection[str], where: str) -> None:
    """`source_chars` was removed in 1.0.0: `llm.read_chars` sets the characters one prompt may hold. Ignored, with a warning."""
    if "source_chars" in names and "source_chars" not in _WARNED_REMOVED:
        _WARNED_REMOVED.add("source_chars")
        warnings.warn(
            f"source_chars ({where}) was removed and is ignored: use llm.read_chars (OKF_LLM_READ_CHARS)", DeprecationWarning, stacklevel=2
        )


class CrowConfig(BaseModel):
    """Thresholds of the CROW paper (§5.3). Calibrate them on a labelled sample of your wiki.

    Ingestion values are the paper's package defaults (never calibrated, Table 2). Retrieval has no threshold:
    the search finds the notes, the classifier reorders them (`rerank`) and `k` of them are read.
    """

    tau_route: float = Field(0.6, ge=0, le=1)  # routing Choice confidence below which the beam splits
    tau_path: float = Field(0.5, ge=0, le=1)  # best path score below which routing falls back to the LLM
    tau_ing: float = Field(0.5, ge=0, le=1)  # note-relevance probability for consolidation candidates
    tau_cons: float = Field(0.6, ge=0, le=1)  # create-or-modify confidence below which a new note is created
    tau_link: float = Field(0.6, ge=0, le=1)  # extension: relatedness probability for a See-also link
    votes: int = Field(1, ge=1, le=9)  # classifier calls averaged per borderline routing decision (1: one call, no averaging)
    vote_band: float = Field(0.05, ge=0, le=1)  # how close to tau_route, tau_path or a tie counts as borderline
    # extension: the folders the routing fallback shows the LLM: those the classifier visited, or those and the rest of the tree
    fallback_menu: Literal["visited", "tree"] = "visited"
    beam: int = Field(2, gt=0)  # b at ingestion: paths kept per uncertain routing step
    k: int = Field(8, gt=0)  # CROW retrieval: notes passed to the answer (paper default 5)
    rerank: bool = True  # CROW retrieval: the classifier reorders the search's notes after the first (False: the search's order)
    # ingestion: for a note the document may become, match asks relate's questions in its own request (False: two requests)
    joint_match_relate: bool = True
    # ingestion: the output cap, in tokens, of the routing fallback's reply, free of the floor of the other calls (None: the cap of
    # a decision). The reply is a short JSON, but a small local writer may ramble in its `reasoning` up to the cap, which only
    # costs time. A reply cut at it is asked once more, shorter; cut again, on Ollama the classifier's best path decides, while
    # with any other provider the ingest stops. So it is for small local writers: some hosted models reason at length there.
    fallback_reply_tokens: int | None = Field(None, gt=0)

    @model_validator(mode="before")
    @classmethod
    def _warn_removed(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            warn_removed_crow(data, "in the settings or the config")
        return data


# CROW thresholds per classifier: Jev's (OpenRouter, OrcaRouter, TypeSafe) are CrowConfig's defaults; a custom
# classifier starts from Laya's, and one that is not a Laya checkpoint (a small local model)
# merges at tau_cons 0.7 (SMALL_CLASSIFIER), where Laya's merge confidence stays below it.
# Laya's typed-decisions checkpoint answers with flatter probabilities: below 0.65 the LLM routes,
# merge confidence is thresholded at 0.26 on Jev's scale (`classifier.confidence`), and linked
# notes threshold at 0.5.
CROW_PRESETS: dict[str, dict[str, float | int]] = {
    "jev": {},
    "laya": {"tau_path": 0.65, "tau_ing": 0.45, "tau_cons": 0.26, "tau_link": 0.5, "k": 5},
}
SMALL_CLASSIFIER: dict[str, float | int] = {"tau_cons": 0.7}  # over Laya's preset, for a custom model that is not Laya's


def crow_preset(classifier_provider: str) -> str:
    """The name of the thresholds preset for a classifier provider: Laya's for a custom one, Jev's for the others."""
    return "laya" if classifier_provider == "custom" else "jev"


# WikiConfig fields read from OKF_<NAME>; the nested models are read by prefix (OKF_LLM_*, OKF_CLASSIFIER_*).
_TOP_LEVEL_ENV = (
    "bundle", "mode", "summarize", "max_depth", "max_top_folders", "max_steps", "max_links", "max_notes", "upload_mb", "concurrency",
    "usage_log",
    "prompts_dir", "note_chars", "note_length", "short_source", "revisions", "plan", "relate_rare_values", "answer_conflicts",
    "answer_refute", "answer_sources", "search_passages", "answer_reasoning", "strict_new_folders", "link_scope", "overflow_folder",
    "mcp", "mcp_models", "mcp_tools", "secret_check",
)
# OKF_<NAME> read as on or off
_BOOL_FIELDS = (
    "relate_rare_values", "answer_conflicts", "answer_refute", "answer_sources", "search_passages", "answer_reasoning",
    "strict_new_folders", "mcp", "secret_check",
)
_BOOL_ENV = {"1": True, "true": True, "yes": True, "on": True, "0": False, "false": False, "no": False, "off": False}


class WikiConfig(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)  # the keys of both models are in it
    # read_chars from the model's window, when the wiki read it and `llm.read_chars` is not set (`Wiki`, Ollama's num_ctx):
    # (provider, model, characters), for that model only
    _window_chars: tuple[str, str, int] | None = PrivateAttr(None)
    # the window of the model in tokens, when the wiki read it (Ollama's `num_ctx`): (provider, model, tokens), for that model only
    _window_tokens: tuple[str, str, int] | None = PrivateAttr(None)
    bundle: Path
    mode: Literal["classic", "crow"] = "crow"
    summarize: bool = True  # CROW step 0; False files the source verbatim
    max_depth: int = Field(4, ge=0)  # deepest folder level the librarian may reach or create
    # CROW: top-level folders a wiki may have: `plan` and `plan_groups` make no more, routing opens no more (OKF_MAX_TOP_FOLDERS);
    # folders made by hand count: as many as the limit closes the wiki to new top-level folders
    max_top_folders: int = Field(10, ge=1)
    max_steps: int = Field(12, gt=0)  # classic researcher: folders it may open per question
    max_links: int = Field(5, ge=0)  # See-also links added per ingest
    max_notes: int = Field(8, gt=0)  # classic researcher: notes read per question (CROW reads crow.k)
    note_chars: int | None = Field(None, ge=1_000)  # about how long a note body may be; None: automatic (see `effective_note_chars`)
    note_length: Literal["fixed", "proportional"] = "proportional"  # in proportion to its source (default), or about `note_chars` long
    # CROW: a source with a title of its own and at most this many characters is its own note, with no call to the writer
    # (OKF_SHORT_SOURCE; 0: the writer is asked for every source). See `Librarian.prepare`.
    short_source: int = Field(default_factory=lambda: SHORT_SOURCE, ge=0)
    # A source that revises the one document a note cites: the note replaced by the new version with the old body archived
    # ("replace", the default; OKF_REVISIONS), or merged into the note ("merge"). See `agents.revisions`.
    revisions: Literal["merge", "replace"] = "replace"
    # CROW: how a batch on an empty wiki lays out its folders: the writer's plan ("writer", the default; OKF_PLAN), or groups
    # made in code with no model call ("groups", for small writers). See `Wiki.plan_groups`.
    plan: Literal["writer", "groups"] = "writer"
    # CROW: `relate` also weighs the notes anywhere that share rare values with the new one (OKF_RELATE_RARE_VALUES; false: 0.3.0's relate).
    relate_rare_values: bool = True
    # CROW: `ask` asks the typed `ask/conflict` question and hints at disagreeing notes (OKF_ANSWER_CONFLICTS; false: 0.3.0's answer input).
    answer_conflicts: bool = True
    # CROW, with `answer_conflicts`: `ask` also runs a second search and tests whether another text rules out what the first note
    # states, setting the two side by side before the question; one request (`ask/together`) then asks this, the reordering and the
    # conflicts (OKF_ANSWER_REFUTE; false by default).
    answer_refute: bool = False
    # `ask` reads passages of the sources of the wiki's notes (their raw copies, best by BM25 on the question), in the room of the notes
    # and in no more characters than the notes alone, laid out after the notes (OKF_ANSWER_SOURCES; false: the notes alone)
    answer_sources: bool = True
    # `search` gives with each hit the passages of the sources its note cites that match the query best, word for word, none its note
    # says word for word, in at most 3,000 characters (`wiki.SEARCH_PASSAGES`): no model call, the hits in the same order
    # (OKF_SEARCH_PASSAGES; false: the hits alone)
    search_passages: bool = True
    # `ask` has the model reason first between <reasoning> and </reasoning> (`researcher/answer_reason`), and gives only the answer
    # after it (OKF_ANSWER_REASONING; false: the answer alone is asked). More output, and slower
    answer_reasoning: bool = False
    # CROW: routing opens a new subfolder only when the classifier is sure of it, and asks whether a folder's description
    # covers the note (OKF_STRICT_NEW_FOLDERS; false: 0.3.0's routing). See `steps_crow._expand`.
    strict_new_folders: bool = True
    # See-also links added by code (`relate`, and its rare-value candidates): between any notes of the wiki ("wiki", the default),
    # or only between notes of the same top-level folder ("root", OKF_LINK_SCOPE), or of the same folder ("folder"). With "root"
    # or "folder" a note that changes area or folder (moved, its folder moved or merged) loses the entries that no longer fit,
    # and a folder closed to automatic filing gives and gets none.
    link_scope: Literal["wiki", "root", "folder"] = "wiki"
    # CROW: the folder (label, "/inbox") a note goes to when routing cannot open a new top-level folder (the limit
    # `max_top_folders` is reached) instead of the likeliest existing one; it is marked as a deviated note. It must exist,
    # else a warning and the likeliest root (OKF_OVERFLOW_FOLDER). It may be closed to automatic filing.
    overflow_folder: str | None = None
    upload_mb: int = Field(25, gt=0)  # largest request body the server reads: a big PDF fits, a runaway upload does not fill memory
    # The server answers as an MCP memory at /mcp (OKF_MCP, or Start on the page's Memory): recall, remember, read_note.
    mcp: bool = False
    # Who does the memory's model work: this wiki's own models, or the MCP client's, on its own plan (models.relay), or
    # "hybrid": the client's model writes and this wiki's classifier decides.
    mcp_models: Literal["wiki", "client", "hybrid"] = "wiki"
    # The only tools the MCP memory serves, separated by commas (OKF_MCP_TOOLS, `llmwiki2 mcp --tools`); empty: all of them.
    mcp_tools: str = ""
    # With `mcp_models` "client", the client that is asked for the folder of a memory is asked too whether its text holds a secret, and one
    # that does is set aside instead of filed (OKF_SECRET_CHECK; false, the default, as it also stops harmless codes). See `relay.SECRET`.
    secret_check: bool = False
    concurrency: int = Field(8, ge=1, le=16)  # documents prepared (extracted, summarized) at once by a batch, the server, the filer
    actor: str = f"llmw2/{__version__}"  # OKF `generated.by`
    usage_log: Path | None = None  # optional JSONL audit of every model call
    prompts_dir: Path | None = None  # optional folder overriding packaged prompts
    llm: LLMConfig = Field(default_factory=LLMConfig)
    classifier: ClassifierConfig = Field(default_factory=ClassifierConfig)
    crow: CrowConfig = Field(default_factory=CrowConfig)
    embedder: EmbedderConfig = Field(default_factory=EmbedderConfig)  # none by default (OKF_EMBEDDER_*)

    @field_validator("bundle", "usage_log", "prompts_dir", mode="after")
    @classmethod
    def _expand_home(cls, path: Path | None) -> Path | None:
        """`~/my-wiki` (typed on the settings page, or in .env) is the home folder's, not a folder named "~"."""
        return path.expanduser() if path is not None else None

    @model_validator(mode="before")
    @classmethod
    def _warn_removed_source_chars(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            warn_removed_source_chars(data, "in the settings or the config")
            # said and not refused: a settings file written for another release must not stop the wiki
            unknown = [str(name) for name in data if name not in cls.model_fields and name != "source_chars"]
            sections: dict[str, type[BaseModel]] = {
                "llm": LLMConfig,
                "classifier": ClassifierConfig,
                "crow": CrowConfig,
                "embedder": EmbedderConfig,
            }
            for section, model in sections.items():
                if isinstance(given := data.get(section), Mapping):
                    unknown += [f"{section}.{name}" for name in given if name not in model.model_fields and name not in REMOVED_CROW]
            if unknown:
                warnings.warn(f"unknown setting, ignored: {', '.join(unknown)}", UserWarning, stacklevel=2)
        return data

    @model_validator(mode="after")
    def _crow_preset(self) -> WikiConfig:
        """The thresholds not set explicitly (environment, settings, caller) come from the classifier's preset."""
        preset = dict(CROW_PRESETS[crow_preset(self.classifier.provider)])
        if self.classifier.provider == "custom" and self.classifier.model not in CLASSIFIER_PROVIDERS["custom"].models:
            preset |= SMALL_CLASSIFIER
        for name, value in preset.items():
            if name not in self.crow.model_fields_set:
                setattr(self.crow, name, value)
        return self

    @model_validator(mode="after")
    def _share_the_router_key(self) -> WikiConfig:
        """One key of a router (ROUTERS) serves both models when the classifier has none of its own."""
        # Both at the router's own address: a key for a gateway named "openrouter" must not travel to the real one.
        home = PROVIDERS[self.llm.provider].base_url
        at_home = self.llm.provider in ROUTERS and self.llm.base_url == home and self.classifier.base_url == home
        if not self.classifier.api_key and at_home:
            self.classifier.api_key = self.llm.api_key
        return self

    @property
    def window_tokens(self) -> int | None:
        """The model's context window in tokens when the wiki read it (Ollama's `num_ctx`, see `Wiki`), else None: a hosted
        provider, or a model whose window is not known, has none, and nothing here guards its prompts."""
        if (window := self._window_tokens) is not None and window[:2] == (self.llm.provider, self.llm.model):
            return window[2]
        return None

    @property
    def effective_read_chars(self) -> int:
        """Characters one prompt may hold: `llm.read_chars`, else what the model's window holds when the wiki read it (Ollama's
        `num_ctx`, see `Wiki`), else the provider's."""
        if self.llm.read_chars is not None:
            return self.llm.read_chars
        if (window := self._window_chars) is not None and window[:2] == (self.llm.provider, self.llm.model):
            return window[2]
        return PROVIDERS[self.llm.provider].read_chars

    @property
    def effective_note_chars(self) -> int:
        """About how long a note body may be: `note_chars` or NOTE_CAP, and never more than half the text of a prompt."""
        return max(1_000, min(self.note_chars or NOTE_CAP, (self.effective_read_chars - PROMPT_ROOM) // 2))

    @property
    def note_ceiling(self) -> int:
        """The longest note a call can hold: `effective_note_chars` when `note_length` is fixed, else up to NOTE_MAX."""
        if self.note_length == "fixed":
            return self.effective_note_chars
        return max(self.effective_note_chars, min(NOTE_MAX, (self.effective_read_chars - PROMPT_ROOM) // 2))

    def target_note_chars(self, source_chars: int, existing_chars: int = 0) -> int:
        """About how long the note being written should be: for a merge, the existing note and the share the source adds."""
        if self.note_length == "fixed":
            return self.effective_note_chars
        own = min(self.note_ceiling, max(self.effective_note_chars, source_chars // NOTE_RATIO))
        return min(self.note_ceiling, existing_chars + own)

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, base: Mapping[str, Any] | None = None, **overrides: Any
    ) -> WikiConfig:
        """Build a config from `OKF_*` variables laid over `base` (e.g. the settings file); keyword overrides win."""
        env = os.environ if env is None else env
        top: dict[str, Any] = {}
        for key in _TOP_LEVEL_ENV:
            if value := env.get(f"OKF_{key.upper()}"):
                if key in _BOOL_FIELDS:
                    if value.strip().lower() not in _BOOL_ENV:
                        raise ConfigError(f"OKF_{key.upper()} must be one of 1/0, true/false, yes/no, on/off, not {value!r}")
                    top[key] = _BOOL_ENV[value.strip().lower()]
                else:
                    top[key] = value
        llm: dict[str, Any] = {
            f: env[f"OKF_LLM_{f.upper()}"] for f in LLMConfig.model_fields if env.get(f"OKF_LLM_{f.upper()}")
        }
        if "extra_body" in llm:
            try:
                llm["extra_body"] = json.loads(llm["extra_body"])
            except ValueError as e:
                raise ConfigError(f"OKF_LLM_EXTRA_BODY must be a JSON object (single-quote it in .env): {e}") from e
        clf = {
            f: env[f"OKF_CLASSIFIER_{f.upper()}"]
            for f in ClassifierConfig.model_fields
            if env.get(f"OKF_CLASSIFIER_{f.upper()}")
        }
        emb = {f: env[f"OKF_EMBEDDER_{f.upper()}"] for f in EmbedderConfig.model_fields if env.get(f"OKF_EMBEDDER_{f.upper()}")}
        crow = {f: env[f"OKF_{f.upper()}"] for f in CrowConfig.model_fields if env.get(f"OKF_{f.upper()}")}
        warn_removed_source_chars([f for f in ("source_chars",) if env.get("OKF_SOURCE_CHARS")], "OKF_SOURCE_CHARS")
        warn_removed_crow([f for f in REMOVED_CROW if env.get(f"OKF_{f.upper()}")], "OKF_{}")
        data = merge(dict(base or {}), {**top, "llm": llm, "classifier": clf, "crow": crow, "embedder": emb})
        # Each model's provider variable (OPENROUTER_API_KEY, …) is its key unless OKF_LLM_API_KEY / OKF_CLASSIFIER_API_KEY is set.
        for name, explicit, presets in (("llm", llm, PROVIDERS), ("classifier", clf, CLASSIFIER_PROVIDERS)):
            preset = presets.get(data[name].get("provider", "openrouter"))
            if "api_key" not in explicit and preset and preset.key_env and env.get(preset.key_env):
                data[name]["api_key"] = env[preset.key_env]
        for key, value in overrides.items():
            if value is not None:
                data[key] = value
        return cls.model_validate(data)


def missing_keys(cfg: WikiConfig) -> list[str]:
    """What stops the wiki from working, in the words of the settings page; [] when every model the mode needs has its key."""
    problems: list[str] = []
    shared = cfg.llm.provider == cfg.classifier.provider and cfg.llm.provider in ROUTERS
    if not cfg.llm.ready:
        too = " (it serves the CROW classifier too)" if shared and cfg.mode == "crow" else ""
        problems.append(f"{NAMES[cfg.llm.provider]} needs an API key{too}: paste it in Settings → API key, or run llmwiki2 setup.")
    if cfg.mode == "crow" and not cfg.classifier.ready and not (shared and not cfg.llm.ready):
        problem = (
            f"CROW mode needs a key for its classifier on {NAMES[cfg.classifier.provider]}: "
            "paste it in Settings → Advanced → Classifier key, or choose classic mode there."
        )
        name = cfg.llm.provider
        at_home = cfg.llm.base_url == PROVIDERS[name].base_url
        classifier_at_home = cfg.classifier.base_url == CLASSIFIER_PROVIDERS[cfg.classifier.provider].base_url
        if name in ROUTERS and name != cfg.classifier.provider and cfg.llm.ready and at_home and classifier_at_home:
            problem += f" Or choose {NAMES[name]} there (OKF_CLASSIFIER_PROVIDER={name}), where the key you have serves it too."
        problems.append(problem)
    return problems


def merge(base: dict[str, Any], top: Mapping[str, Any]) -> dict[str, Any]:
    """`top` laid over `base`, nested mappings merged key by key (a copy; neither is changed)."""
    out = dict(base)
    for key, value in top.items():
        out[key] = merge(out[key], value) if isinstance(value, Mapping) and isinstance(out.get(key), Mapping) else value
    return out
