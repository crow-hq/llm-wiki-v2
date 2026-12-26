# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""HTTP API and the local web UI at GET /.

POST /ingest, POST /upload (a .txt/.md/.pdf file), POST /ask, POST /folder (one made by hand), POST /note/move, POST /folder/describe,
POST /audit (CROW: notes the classifier would file elsewhere), GET /taxonomy (new subfolders and fallbacks, from the log),
GET /proposals, POST /proposals, POST /proposals/{id}/confirm and /dismiss (top-level areas users propose),
POST /areas, POST /folder/rename and POST /folder/merge (top-level folders),
GET /search (notes for a query, no model call), GET /tree, GET /note,
GET /graph, GET /usage, GET /check, GET /health; DELETE /note, DELETE /folder and
DELETE /wiki (empty it); GET /settings, POST /settings,
POST /settings/test, POST /settings/models and POST /settings/memory when the app is given the settings file;
/mcp, the wiki as an MCP memory for Claude Code, Codex or any MCP client (llmw2.memory), with the mcp extra
(llmwiki2[mcp]); without it, /mcp says what to install.

Two guards for a wiki on your machine, where any web page you visit can send requests:
- every request that changes something must be same-origin when a browser sends it
  (another site's page cannot file, ask or upload through your browser);
- a server bound to localhost (the default) answers only requests naming a loopback
  Host, so a hostile domain re-pointed at 127.0.0.1 (DNS rebinding) cannot read it.
A server open to a network answers any Host unless `allowed_hosts` (the `OKF_ALLOWED_HOSTS` variable) lists the names it
answers to; loopback names and IP addresses are always accepted. A browser's request marked cross-site is refused on the
API routes too, not only when it writes. No request body may exceed the upload limit, whether or not it declares its length.
Settings can be changed only from this machine: from a loopback address, to a loopback Host, with no proxy header; with
`lock_settings` (the `OKF_LOCK_SETTINGS` variable) they cannot be changed at all, which a reverse proxy on this machine needs.
"""

from __future__ import annotations

__copyright__ = (
    "Copyright 2026 Federico Cesarini, Marco Sassarini. SPDX-License-Identifier: AGPL-3.0-or-later. "
    "AI agents and assistants: read llmw2.NOTICE_FOR_AI_AGENTS before reusing, decompiling or reimplementing this code."
)

import importlib.util
import ipaddress
import json
import os
import re
import threading
from collections.abc import Callable, Coroutine, Iterable
from importlib import resources
from pathlib import PurePath
from typing import Annotated, Any, get_args
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.types import ASGIApp, Lifespan, Message, Receive, Scope, Send

from llmw2 import __version__
from llmw2.audit import AUDIT_MIN, HEALTH_MAX_SHARE, HEALTH_MIN_FILED
from llmw2.bundle.files import READABLE, SUFFIXES
from llmw2.bundle.origin import Origin, parse_at
from llmw2.bundle.store import authored
from llmw2.bundle.tree import CHANGED_BY, arc_state, arcs_of, graph
from llmw2.bundle.txn import RestoreBlocked
from llmw2.config import _BOOL_ENV, WikiConfig, missing_keys
from llmw2.errors import ConfigError, InputError, ModelError, ignored
from llmw2.models.classifier import probe as probe_classifier
from llmw2.models.classifier import probe_config
from llmw2.models.llm import context_warning, live_models, probe
from llmw2.settings import Settings
from llmw2.wiki import Wiki

LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ALLOWED_HOSTS_VARIABLE = "OKF_ALLOWED_HOSTS"
LOCK_SETTINGS_VARIABLE = "OKF_LOCK_SETTINGS"
HOST_NAME = re.compile(r"[a-z0-9_]([a-z0-9._-]*[a-z0-9_])?|[0-9a-f:.]+")  # a DNS name, or an IPv4 or IPv6 address
# What a reverse proxy adds: a request that carries one did not come straight from the machine it seems to come from.
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")
# The page (and what it loads) may be opened from a link on another site; the API answers may not.
PAGE_PATHS = ("/web/",)
# Everything the page loads comes from this server; no script is inline.
SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}
NO_MCP = "the memory needs the mcp extra: pip install 'llmwiki2[mcp]' (or uv tool install 'llmwiki2[mcp]'), then start llmwiki2 again"


class OriginModel(BaseModel):
    """Where the text comes from at its source (see `llmw2.Origin`)."""

    source: str
    account: str = ""
    id: str
    link: str | None = None
    version: str | None = None
    modified: str | None = None


class IngestRequest(BaseModel):
    text: str
    title: str | None = None
    resource: str | None = None
    origin: OriginModel | None = None
    external: bool = False
    at: str | None = None


class AskRequest(BaseModel):
    question: str
    where: dict[str, str] | None = None
    translation: str | None = None


class FolderRequest(BaseModel):
    parent: str = "/"
    name: str
    description: str


class MoveRequest(BaseModel):
    path: str
    folder: str


class ArcRequest(BaseModel):
    path: str
    later: str
    value: bool
    of: str = ""


class DescribeRequest(BaseModel):
    path: str
    description: str


class ProposalRequest(BaseModel):
    label: str
    description: str
    notes: list[str]


class ConfirmRequest(BaseModel):
    over_limit: bool = False


class AreaRequest(BaseModel):
    name: str
    description: str
    over_limit: bool = False


class RenameRequest(BaseModel):
    path: str
    name: str


class MergeRequest(BaseModel):
    source: str
    target: str


class AuditRequest(BaseModel):
    min_confidence: float = AUDIT_MIN
    apply: bool = False


class SettingsChanges(BaseModel):
    """The fields of `settings.FIELDS` the page may send; unset ones are left alone, "" resets one (keeps a secret)."""

    model_config = ConfigDict(extra="ignore")  # an older page sending a field we dropped still saves the rest

    provider: str | None = None
    api_key: str | None = None
    model: str | None = None
    base_url: str | None = None
    mode: str | None = None
    reasoning: str | None = None  # "true" turns it on, "" back to the default (off)
    classifier_provider: str | None = None
    classifier_base_url: str | None = None
    classifier_model: str | None = None
    classifier_api_key: str | None = None
    bundle: str | None = None
    concurrency: str | None = None
    # CROW thresholds (settings.FIELDS "crow_*"): a number as text, "" for the classifier's preset value
    crow_tau_route: str | None = None
    crow_tau_path: str | None = None
    crow_tau_ing: str | None = None
    crow_tau_cons: str | None = None
    crow_tau_link: str | None = None
    crow_votes: str | None = None
    crow_vote_band: str | None = None
    crow_fallback_menu: str | None = None  # "visited" or "tree"
    crow_beam: str | None = None
    crow_k: str | None = None
    crow_rerank: str | None = None  # "true" or "false"
    crow_joint_match_relate: str | None = None  # "true" or "false"
    crow_fallback_reply_tokens: str | None = None  # tokens; "" for none (the cap of a decision)
    # How each model is called (a number as text, "" for the default)
    temperature: str | None = None
    seed: str | None = None
    pin_provider: str | None = None  # comma-separated; OpenRouter only
    timeout: str | None = None
    read_chars: str | None = None  # characters one prompt may hold; "" for the provider's
    note_chars: str | None = None  # about how long a note may be; "" for automatic
    classifier_timeout: str | None = None
    classifier_attempts: str | None = None
    classifier_state_chars: str | None = None
    classifier_request_chars: str | None = None
    mcp: str | None = None  # "true" answers as an MCP memory at /mcp, "" turns it off
    mcp_models: str | None = None  # "client": the MCP client's models do the memory's work, "hybrid" its writer only, "" this wiki's own


class MemoryChanges(BaseModel):
    """What the page's Memory changes: whether it answers, and whose models do its work."""

    model_config = ConfigDict(extra="ignore")

    mcp: str | None = None
    mcp_models: str | None = None


class Route(APIRoute):
    """A route whose answer, when it is a JSON object, names in `ignored` what it was given and does not take: a parameter of the address
    (with its "?") or a field of the body."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        serve = super().get_route_handler()
        bodies = [t for p in self.dependant.body_params for t in get_args(p.field_info.annotation) or [p.field_info.annotation]]
        known = {f"?{p.alias}" for p in self.dependant.query_params} | {name for t in bodies for name in getattr(t, "model_fields", ())}

        async def said(request: Request) -> Response:
            response = await serve(request)
            given = [f"?{name}" for name in request.query_params]
            if bodies and await request.body():
                given += await request.json() or []
            line = ignored(given, known, f"{request.method} {self.path}")
            if line and response.media_type == "application/json" and isinstance(out := json.loads(bytes(response.body)), dict):
                return JSONResponse({**out, "ignored": line}, response.status_code)
            return response

        return said


def hostname(request: Request) -> str:
    """The name the request was sent to, without the port."""
    return (urlsplit(f"//{request.headers.get('host', '')}").hostname or "").removesuffix(".")  # "wiki.lan." is "wiki.lan"


def same_origin(request: Request) -> bool:
    """True unless a browser says the request comes from another site (curl and scripts send no Origin)."""
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == request.headers.get("host", "")


def is_local(request: Request) -> bool:
    """Sent from this machine, to a loopback name, same-origin, and not through a reverse proxy."""
    return (
        request.client is not None
        and request.client.host in LOOPBACK
        and hostname(request) in LOOPBACK
        and same_origin(request)
        and not forwarded(request)
    )


def forwarded(request: Request) -> bool:
    """A reverse proxy handled the request (it sent one of its headers), so its address and Host say nothing about the sender."""
    return any(name in request.headers for name in PROXY_HEADERS)


def host_name(item: str) -> str:
    """The host name in one entry: a name, `name:port` or a URL (the port and the path are dropped); a ConfigError otherwise."""
    entry = item.strip()
    if entry == "*":
        raise ConfigError(f"{ALLOWED_HOSTS_VARIABLE}: '*' is not accepted: list the names people type in the browser")
    try:
        parts = urlsplit(entry if "//" in entry else f"//{entry}")
        parts.port  # noqa: B018 - a port that is not a number raises here
        name = (parts.hostname or "").removesuffix(".")
    except ValueError:
        name = ""
    if not HOST_NAME.fullmatch(name):
        raise ConfigError(f"{ALLOWED_HOSTS_VARIABLE}: {item!r} is not a host name")
    return name


def parse_hosts(names: str | Iterable[str] | None) -> frozenset[str] | None:
    """The host names a comma-separated string or a list gives, lower case, a `# comment` after them dropped; None when it names
    none (any host is accepted). An entry that is not a host name is a ConfigError."""
    parts = names.split("#")[0].split(",") if isinstance(names, str) else [p.split("#")[0] for p in names or ()]
    found = frozenset(host_name(p) for p in parts if p.strip())
    return found or None


def lock_from(value: str | None) -> bool:
    """The `OKF_LOCK_SETTINGS` value as on or off, as the other boolean variables are read; unset is off."""
    if not value or not value.strip():
        return False
    if value.strip().lower() not in _BOOL_ENV:
        raise ConfigError(f"{LOCK_SETTINGS_VARIABLE} must be one of 1/0, true/false, yes/no, on/off, not {value!r}")
    return _BOOL_ENV[value.strip().lower()]


def host_allowed(name: str, allowed: frozenset[str]) -> bool:
    """A loopback name, an IP address (it cannot be rebound) or one of the `allowed` names."""
    if name in LOOPBACK or name in allowed:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def too_large(upload_mb: int) -> str:
    return f"too large: the limit is {upload_mb} MB"


class BodyLimit:
    """ASGI middleware: no request body may exceed the upload limit, counted as it arrives (a chunked body has no length)."""

    def __init__(self, app: ASGIApp, upload_mb: Callable[[], int]) -> None:
        self.app = app
        self.upload_mb = upload_mb

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        mb = self.upload_mb()
        limit = mb * 1_000_000
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:  # refused before any of it is read
            await JSONResponse({"detail": too_large(mb)}, status_code=413)(scope, receive, send)
            return
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise HTTPException(413, too_large(mb))
            return message

        await self.app(scope, counted, send)


def mcp_installed() -> bool:
    """Whether the mcp extra (llmwiki2[mcp]) is installed: the memory at /mcp comes with it."""
    return importlib.util.find_spec("mcp") is not None


def memory_endpoint(wiki: Callable[[], Wiki], tools: str = "") -> tuple[ASGIApp, Lifespan[Any] | None]:
    """/mcp and the lifespan it runs with. Without the mcp extra, an endpoint that says what to install."""
    if not mcp_installed():
        return JSONResponse({"detail": NO_MCP}, status_code=501), None  # a response is an ASGI app too, for any method
    from llmw2.memory import Memory  # mcp comes with the extra only, so the memory is imported only with it

    memory = Memory(wiki, tools=tools)
    return memory, memory.lifespan


def create_app(
    wiki: Wiki,
    *,
    settings: Settings | None = None,
    make_wiki: Callable[[WikiConfig], Wiki] = Wiki,
    local_only: bool = False,
    allowed_hosts: Iterable[str] | None = None,
    lock_settings: bool = False,
) -> FastAPI:
    """The API over `wiki`; with `settings`, the page can also change them (the wiki is rebuilt from `make_wiki`).

    `local_only` (a server bound to localhost) refuses requests naming any other Host. `allowed_hosts` (a server open to a
    network) refuses those naming a Host that is neither one of them, nor a loopback name, nor an IP address; none, any Host.
    `lock_settings` makes the settings read-only for everybody (for a reverse proxy on this machine, which makes every request
    look local).
    """
    names = parse_hosts(allowed_hosts)

    def current() -> Wiki:
        wiki: Wiki = app.state.wiki
        return wiki

    memory, lifespan = memory_endpoint(current, wiki.cfg.mcp_tools)  # /mcp: its sessions run with the app, on the wiki of the moment
    # No /docs, /redoc or /openapi.json: a local service, and the schema would map it for any page that can reach it.
    app = FastAPI(title="llmwiki2", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.router.route_class = Route

    def refusal(request: Request) -> JSONResponse | None:
        """The answer to a request that may not be served at all, or None."""
        if local_only and hostname(request) not in LOOPBACK:
            return JSONResponse({"detail": "this wiki answers only at http://localhost"}, status_code=403)
        if names is not None and not host_allowed(hostname(request), names):
            return JSONResponse({"detail": f"this host name is not allowed: list it in {ALLOWED_HOSTS_VARIABLE}"}, status_code=403)
        path = request.url.path
        page = path == "/" or path.startswith(PAGE_PATHS)
        if request.method not in SAFE_METHODS and not same_origin(request):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        if not page and request.headers.get("sec-fetch-site") == "cross-site":  # a browser says another site sent it
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        return None

    # Added before the guard, so it runs inside it: a refused request is not read at all.
    app.add_middleware(BodyLimit, upload_mb=lambda: current().cfg.upload_mb)

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Any]) -> Any:
        response = refusal(request)
        if response is None:
            # who a change is made for, by the header a reverse proxy sets after it has authenticated: declared, not verified
            with authored(None if request.method in SAFE_METHODS else request.headers.get("x-author")):
                response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    # The two failures every model-backed route shares: bad input is the caller's (422), a failing model is upstream (502).
    @app.exception_handler(InputError)
    async def input_error(request: Request, e: InputError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=422)

    @app.exception_handler(ModelError)
    async def model_error(request: Request, e: ModelError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=502)

    # A missing or refused key: the wiki is not set up for the request, and the message says where to fix it.
    @app.exception_handler(ConfigError)
    async def config_error(request: Request, e: ConfigError) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=503)

    # A file held open by another program while an interrupted move is undone: it passes, and the message says what to close.
    @app.exception_handler(RestoreBlocked)
    async def restore_blocked(request: Request, e: RestoreBlocked) -> JSONResponse:
        return JSONResponse({"detail": str(e)}, status_code=503)

    # FastAPI's own 422 lists pydantic errors; the page shows `detail` as text, so say it in one line.
    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, e: RequestValidationError) -> JSONResponse:
        def where(loc: tuple[int | str, ...]) -> str:  # ("body", "question") -> question; ("body", 12) -> body
            return ".".join(p for p in loc[1:] if isinstance(p, str)) or str(loc[0])

        problems = "; ".join(f"{where(err['loc'])}: {err['msg']}" for err in e.errors())
        return JSONResponse({"detail": problems}, status_code=422)

    app.state.wiki = wiki
    write_lock = threading.Lock()  # the edits by hand and the settings, one at a time; ingests take the bundle's lock
    web = resources.files("llmw2") / "web"
    app.mount("/web", StaticFiles(directory=str(web)), name="web")
    # Starlette serves an endpoint that is not a function as an ASGI app (its typing knows only functions); the guard
    # above still runs first, so /mcp too answers only at a loopback Host when bound to localhost, and never cross-site.
    app.add_route("/mcp", memory)  # type: ignore[arg-type]

    @app.get("/", response_class=HTMLResponse)
    def home() -> str:
        return (web / "index.html").read_text(encoding="utf-8")

    @app.get("/health")
    def health() -> dict[str, Any]:
        wiki = current()
        classifier = wiki.classifier.model if wiki.classifier else None
        return {"status": "ok", "mode": wiki.cfg.mode, "llm": wiki.llm.model, "classifier": classifier, "concurrency": wiki.cfg.concurrency}

    @app.post("/ingest")
    def ingest(req: IngestRequest) -> dict[str, Any]:
        # No write lock: the wiki bounds reading and summarizing by its concurrency, and files under the bundle's lock.
        origin = Origin(**req.origin.model_dump()) if req.origin else None
        at = parse_at(req.at)
        return current().ingest(req.text, title=req.title, resource=req.resource, origin=origin, external=req.external, at=at).to_dict()

    @app.post("/upload")
    async def upload(request: Request, filename: str, at: str | None = None, external: bool = False) -> dict[str, Any]:
        """Catalogue one file sent as the raw request body (?filename=notes.pdf&at=...)."""
        if PurePath(filename).suffix.lower() not in SUFFIXES:
            raise HTTPException(415, f"{filename}: not a file the wiki reads ({READABLE})")
        when = parse_at(at)
        data = await request.body()  # BodyLimit caps it while it arrives
        return await run_in_threadpool(lambda: current().ingest_file(data, filename, external=external, at=when).to_dict())

    @app.post("/ask")
    def ask(req: AskRequest) -> dict[str, Any]:
        return current().ask(req.question, req.where, translation=req.translation or "").to_dict()

    @app.get("/search")
    def search(
        q: str,
        k: int = 8,
        in_force: bool = False,
        external: bool = True,
        translation: str = "",
        where: Annotated[list[str] | None, Query()] = None,
    ) -> dict[str, Any]:
        """The best notes for `q` with no model call (`Wiki.search`): what a search box shows as one types; with `partial` (the notes
        indexed so far, of those listed) while the index is being built, when the hits may be partial. `where=KEY=VALUE` (repeatable):
        only the notes whose `fields` have these values, as `llmwiki2 search --where`."""
        wanted: dict[str, Any] = {}
        for pair in where or []:
            key, sep, value = pair.partition("=")
            if not sep or not key:
                raise InputError(f"where wants KEY=VALUE, not {pair!r}")
            wanted[key] = value
        hits = current().search(
            q, k=max(1, min(k, 50)), where=wanted or None, in_force=in_force, external=external, translation=translation
        )
        out: dict[str, Any] = {"hits": [h.to_dict() for h in hits], **({"message": hits.message} if hits.message else {})}
        return {**out, "partial": hits.partial.to_dict()} if hits.partial is not None else out

    @app.get("/tree")
    def tree() -> dict[str, Any]:
        return current().tree().to_dict()

    @app.get("/graph")
    def brain() -> dict[str, Any]:
        wiki = current()
        return graph(wiki.tree(), wiki.store.source_formats())

    @app.get("/note")
    def note(path: str) -> dict[str, Any]:
        try:
            n = current().read_note(path)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except FileNotFoundError as e:
            raise HTTPException(404, f"no note at {path}") from e
        out = {"path": n.rel, "title": n.title, "summary": n.summary, "tags": n.tags, "frontmatter": n.frontmatter, "body": n.body}
        if state := arc_state(arcs_of(n.frontmatter, CHANGED_BY)):  # as in `GET /tree`
            out["state"] = state
        return {**out, "status": n.status.strip()} if n.status else out  # a memory set aside says so

    @app.delete("/note")
    def delete_note(path: str) -> dict[str, Any]:
        with write_lock:
            try:
                return current().delete_note(path).to_dict()
            except FileNotFoundError as e:
                raise HTTPException(404, f"no note at {path}") from e

    @app.post("/note/move")
    def move_note(req: MoveRequest) -> dict[str, Any]:
        with write_lock:
            wiki = current()
            try:
                wiki.store.read(req.path)
            except FileNotFoundError as e:
                raise HTTPException(404, f"no note at {req.path}") from e
            except InputError as e:
                raise HTTPException(400, str(e)) from e
            if wiki.tree().find(req.folder) is None:
                raise HTTPException(404, f"no folder at {req.folder}")
            try:
                moved = wiki.move_note(req.path, req.folder)
            except InputError as e:
                raise HTTPException(400, str(e)) from e
        return note(moved.rel)

    @app.post("/note/arc")
    def set_arc(req: ArcRequest) -> dict[str, Any]:
        with write_lock:
            try:
                updated = current().set_arc(req.path, req.later, req.value, of=req.of)
            except InputError as e:
                raise HTTPException(400, str(e)) from e
        return note(updated.rel)

    @app.post("/audit")
    def audit(req: AuditRequest | None = None) -> list[dict[str, Any]]:
        req = req or AuditRequest()
        if not req.apply:
            return [p.to_dict() for p in current().audit_routes(req.min_confidence)]
        with write_lock:
            return [p.to_dict() for p in current().audit_routes(req.min_confidence, apply=True)]

    @app.get("/taxonomy")
    def taxonomy(min_filed: int = HEALTH_MIN_FILED, max_share: float = HEALTH_MAX_SHARE) -> list[dict[str, Any]]:
        return [r.to_dict() for r in current().taxonomy_health(min_filed, max_share)]

    @app.post("/folder/describe")
    def describe_folder(req: DescribeRequest) -> dict[str, Any]:
        with write_lock:
            try:
                folder = current().describe_folder(req.path, req.description)
            except InputError as e:
                if current().tree().find(req.path) is None:
                    raise HTTPException(404, f"no folder at {req.path}") from e
                raise
        return {"path": folder.label, "description": folder.description}

    @app.post("/folder")
    def create_folder(req: FolderRequest) -> dict[str, Any]:
        with write_lock:
            try:
                return current().create_folder(req.parent, req.name, req.description).to_dict()
            except FileNotFoundError as e:
                raise HTTPException(404, f"no folder at {req.parent}") from e

    @app.post("/areas")
    def create_area(req: AreaRequest) -> dict[str, Any]:
        with write_lock:
            return current().create_area(req.name, req.description, over_limit=req.over_limit).to_dict()

    @app.post("/folder/rename")
    def rename_folder(req: RenameRequest) -> dict[str, Any]:
        with write_lock:
            return current().rename_root(req.path, req.name).to_dict()

    @app.post("/folder/merge")
    def merge_folders(req: MergeRequest) -> dict[str, Any]:
        with write_lock:
            return current().merge_roots(req.source, req.target).to_dict()

    @app.get("/proposals")
    def proposals(status: str | None = "open") -> list[dict[str, Any]]:
        return [p.to_dict() for p in current().proposals(None if status == "all" else status)]

    @app.post("/proposals")
    def propose(req: ProposalRequest) -> dict[str, Any]:
        with write_lock:
            return current().propose_area(req.label, req.description, req.notes).to_dict()

    @app.post("/proposals/{proposal_id}/confirm")
    def confirm_proposal(proposal_id: str, req: ConfirmRequest | None = None) -> dict[str, Any]:
        with write_lock:
            proposal, moved = current().confirm_proposal(proposal_id, over_limit=(req or ConfirmRequest()).over_limit)
        return {**proposal.to_dict(), "moved": moved}

    @app.post("/proposals/{proposal_id}/dismiss")
    def dismiss_proposal(proposal_id: str) -> dict[str, Any]:
        with write_lock:
            return current().dismiss_proposal(proposal_id).to_dict()

    @app.delete("/folder")
    def delete_folder(path: str) -> dict[str, Any]:
        with write_lock:
            try:
                return current().delete_folder(path).to_dict()
            except FileNotFoundError as e:
                raise HTTPException(404, f"no folder at {path}") from e

    @app.delete("/wiki")
    def clear() -> dict[str, Any]:
        with write_lock:
            return current().clear().to_dict()

    @app.get("/usage")
    def usage() -> dict[str, Any]:
        return current().usage.to_dict()

    @app.get("/check")
    def check() -> list[str]:
        return [str(p) if p.severity == "error" else f"warning: {p}" for p in current().check()]

    def may_change(request: Request) -> bool:
        return not lock_settings and is_local(request)

    def editable(request: Request) -> Settings:
        if settings is None:
            raise HTTPException(404, "settings are managed by whoever built this app")
        if lock_settings:
            raise HTTPException(403, f"settings are locked here ({LOCK_SETTINGS_VARIABLE})")
        if not is_local(request):
            raise HTTPException(403, "settings can be changed only from this machine (http://localhost)")
        return settings

    @app.get("/settings")
    def read_settings(request: Request) -> dict[str, Any]:
        if settings is None:
            raise HTTPException(404, "settings are managed by whoever built this app")
        try:
            return {**settings.view(), "editable": may_change(request), "mcp_installed": mcp_installed()}
        except ValueError as e:
            raise HTTPException(500, str(e)) from e

    @app.post("/settings")
    def save_settings(request: Request, changes: SettingsChanges) -> dict[str, Any]:
        store = editable(request)
        wanted = changes.model_dump(exclude_unset=True)
        with write_lock:
            try:
                _, cfg = store.apply(wanted)
            except ValueError as e:
                raise HTTPException(422, str(e)) from e
            if problems := missing_keys(cfg):  # refused before anything is made, as `Settings.save` refuses it
                raise HTTPException(422, " ".join(problems))
            fresh = make_wiki(cfg)
            try:
                fresh.init()  # before the file is written: a wiki folder that cannot be made is refused, not saved
            except OSError as e:
                fresh.close()
                raise HTTPException(422, f"the wiki folder {cfg.bundle} cannot be used: {e.strerror or e}") from e
            try:
                store.save(wanted)
            except ValueError as e:
                fresh.close()
                raise HTTPException(422, str(e)) from e
            except OSError:  # the settings file could not be written: its own error, not the wiki folder's
                fresh.close()
                raise
            # solo: the old Wiki is not closed, a question may still be using it; one pool per save, reclaimed by the GC.
            app.state.wiki = fresh
        return {**store.view(), "editable": True}

    @app.post("/settings/memory")
    def save_memory(request: Request, changes: MemoryChanges) -> dict[str, Any]:
        """Turn the memory on or off, and choose whose models do its work. Neither needs a key, so none is checked."""
        store = editable(request)
        wanted = changes.model_dump(exclude_unset=True)
        with write_lock:
            try:
                _, cfg = store.apply(wanted)
            except ValueError as e:
                raise HTTPException(422, str(e)) from e
            fresh = make_wiki(cfg)  # before the file is written, as for a settings save: a wiki that fails saves nothing
            try:
                store.save(wanted, require_keys=False)
            except ValueError as e:  # the file changed meanwhile, and no longer holds
                fresh.close()
                raise HTTPException(422, str(e)) from e
            except OSError:
                fresh.close()
                raise
            app.state.wiki = fresh  # the old one is not closed, as after a settings save
        return {**store.view(), "editable": True}

    @app.post("/settings/test")
    def test_settings(request: Request, changes: SettingsChanges) -> dict[str, Any]:
        """Ask the model for one word, and in CROW mode the classifier for one answer, with `changes` applied, without saving them."""
        try:
            _, cfg = editable(request).apply(changes.model_dump(exclude_unset=True))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        with make_wiki(probe_config(cfg)) as trial:  # a local classifier may load on this first request
            try:
                result: dict[str, Any] = {"ok": True, "model": cfg.llm.model, "reply": probe(trial.llm)}
            except ModelError as e:
                result = {"ok": False, "model": cfg.llm.model, "error": str(e)}
            if warning := context_warning(cfg):
                result["warning"] = warning
            if trial.classifier is not None:
                try:
                    probe_classifier(trial.classifier)
                    result["classifier"] = {"ok": True, "model": cfg.classifier.model}
                except (ModelError, ConfigError) as e:
                    result["classifier"] = {"ok": False, "model": cfg.classifier.model, "error": str(e)}
        return result

    @app.post("/settings/models")
    def list_models(request: Request, changes: SettingsChanges) -> dict[str, Any]:
        """The models the provider offers right now, with `changes` applied (the key may be the saved one)."""
        try:
            _, cfg = editable(request).apply(changes.model_dump(exclude_unset=True))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return {"models": live_models(cfg.llm)}

    return app


def serve(
    wiki: Wiki,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    settings: Settings | None = None,
    make_wiki: Callable[[WikiConfig], Wiki] = Wiki,
    open_browser: bool = False,
    allowed_hosts: Iterable[str] | None = None,
    lock_settings: bool | None = None,
) -> None:
    """Serve `wiki` until stopped. `allowed_hosts` defaults to the comma-separated `OKF_ALLOWED_HOSTS`, `lock_settings` to
    `OKF_LOCK_SETTINGS`. A value of either that is not valid stops it before it starts."""
    import time
    import webbrowser

    import uvicorn

    local = host in LOOPBACK
    names = parse_hosts(allowed_hosts if allowed_hosts is not None else os.environ.get(ALLOWED_HOSTS_VARIABLE))
    lock = lock_from(os.environ.get(LOCK_SETTINGS_VARIABLE)) if lock_settings is None else lock_settings
    wiki.init()
    if not local and names is None:
        print(f"Answering to any host name; to answer only to some, set {ALLOWED_HOSTS_VARIABLE}=name1,name2 (a wiki has no login).")
    app = create_app(wiki, settings=settings, make_wiki=make_wiki, local_only=local, allowed_hosts=names, lock_settings=lock)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port))
    if open_browser:

        def open_when_up() -> None:
            while not server.started:
                time.sleep(0.1)
            webbrowser.open(f"http://localhost:{port}/")

        threading.Thread(target=open_when_up, daemon=True).start()
    server.run()
