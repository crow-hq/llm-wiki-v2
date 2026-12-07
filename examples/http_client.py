"""Integrate over HTTP from another process or another language: the library's server, called with the standard library only.

Starts the HTTP API (`llmw2.server.create_app`, the app behind `llmwiki2 serve`) on 127.0.0.1 in a background thread, on a free port,
over a model-free wiki, and then talks to it as any client would: a Python script, a shell with curl, a Node or Go service. The
requests below are plain JSON over HTTP; `urllib.request` stands in for your HTTP library. No model is called, so this needs NO API
key, and nothing leaves the machine.

    python examples/http_client.py [bundle-folder]

Without a folder it uses a temporary one. The server needs `fastapi` and `uvicorn`, which are dependencies of the package; if they are
missing the example says so and exits.
"""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llmw2 import Candidate, Folder, Note, Route, Source, StepContext, Steps, Wiki, WikiConfig

MAX_SHOWN = 110  # characters of a response body printed per request


# A wiki with no model: the summary is the first sentence of the text and every note goes under /support. A server over a wiki
# with the default steps would call a model for each document; the HTTP surface is the same either way.
def summarize(ctx: StepContext, source: Source) -> Candidate:
    summary = source.text.split(". ")[0].rstrip(".") + "."
    return Candidate(source.title or "Untitled", summary, [], source.text)


def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
    return Route(root, False, [], create=[("support", "Support documents.")])


def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
    return None


def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
    return []


STEPS = Steps(name="http-demo", summarize=summarize, route=route, match=match, relate=relate)


@dataclass
class Reply:
    """What a client sees of a response: the status code and the decoded JSON body."""

    status: int
    body: Any


class Client:
    """A minimal JSON client. A 4xx or 5xx is a normal reply here (its body says why), not an exception."""

    def __init__(self, base: str) -> None:
        self.base = base

    def call(self, method: str, path: str, payload: dict[str, Any] | None = None, *, quiet: bool = False) -> Reply:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                reply = Reply(response.status, json.loads(response.read().decode("utf-8")))
        except urllib.error.HTTPError as e:  # an error status still carries {"detail": "..."}
            reply = Reply(e.code, json.loads(e.read().decode("utf-8")))
        if not quiet:
            shown = json.dumps(reply.body, ensure_ascii=False)
            print(f"{method:6} {path}\n  -> {reply.status} {shown[:MAX_SHOWN]}{'...' if len(shown) > MAX_SHOWN else ''}")
        return reply

    def upload(self, filename: str, content: bytes) -> Reply:
        """POST /upload takes the raw file as the body, the name in the query: the way to send a file that is not JSON."""
        path = "/upload?" + urllib.parse.urlencode({"filename": filename})
        request = urllib.request.Request(self.base + path, data=content, method="POST")
        with urllib.request.urlopen(request, timeout=30) as response:
            reply = Reply(response.status, json.loads(response.read().decode("utf-8")))
        print(f"POST   {path}\n  -> {reply.status} {json.dumps(reply.body)[:MAX_SHOWN]}...")
        return reply


class RunningServer:
    """The library's server in a background thread. The socket is bound first, here, so the port is known and cannot be taken
    between choosing it and listening on it; uvicorn then serves on that very socket."""

    def __init__(self, wiki: Wiki) -> None:
        import uvicorn

        from llmw2.server import create_app

        wiki.init()
        # local_only=True is what `llmwiki2 serve` sets for a loopback host: only requests that name a loopback Host are answered.
        app = create_app(wiki, local_only=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        self.thread = threading.Thread(target=lambda: self.server.run(sockets=[self.sock]), daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> RunningServer:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:  # uvicorn sets it once it accepts connections
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the server did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True  # a clean stop: uvicorn finishes the requests in flight, then returns from run()
        self.thread.join(timeout=15)
        self.sock.close()


def main(bundle: Path | None = None) -> dict[str, Any]:
    missing = [m for m in ("fastapi", "uvicorn") if importlib.util.find_spec(m) is None]
    if missing:
        sys.exit(f"this example needs {' and '.join(missing)} (they come with the package: pip install llmwiki2)")
    bundle = bundle or Path(tempfile.mkdtemp(prefix="llmw2-http-"))
    seen: dict[str, Any] = {}
    # Leaving the block stops the server, then closes the wiki (its filer and its index files).
    with Wiki(WikiConfig(bundle=bundle, mode="classic"), steps=STEPS) as wiki, RunningServer(wiki) as server:
        print(f"serving {bundle} at {server.base}\n")
        client = Client(server.base)

        # 1. Is it up, and which models would it call? Poll this before sending work (a load balancer does the same).
        seen["health"] = client.call("GET", "/health")

        # 2. File documents. The reply is the IngestResult as JSON: the note's path, the folder, the links, the decisions.
        #    "origin" is optional: with it, sending the same id and version again returns action "unchanged" and files nothing.
        first = client.call(
            "POST",
            "/ingest",
            {
                "text": "The EX-40 pump is serviced every 12 months. Replace the seal kit at each service.",
                "title": "EX-40 pump service guide",
                "origin": {"source": "docs", "id": "ex-40", "version": "1"},
            },
        )
        seen["ingest"] = first
        seen["again"] = client.call(
            "POST",
            "/ingest",
            {
                "text": "The EX-40 pump is serviced every 12 months.",
                "title": "EX-40",
                "origin": {"source": "docs", "id": "ex-40", "version": "1"},
            },
        )
        note_path = first.body["note"]
        seen["upload"] = client.upload("ex-60-fault-codes.md", b"# EX-60 fault codes\n\nCode E7 means the flow sensor is blocked.\n")

        # 3. Search: no model call, so it is cheap enough for a search box typed key by key. Hits carry path, title, summary, rank.
        seen["search"] = client.call("GET", "/search?" + urllib.parse.urlencode({"q": "pump service seal", "k": 3}))

        # 4. Read a note by the path a hit or an ingest gave you: frontmatter (sources, id, fields) and Markdown body.
        seen["note"] = client.call("GET", "/note?" + urllib.parse.urlencode({"path": note_path}))

        # 5. Browse and verify: the folder tree, the lint (an empty list is a healthy wiki) and the token ledger.
        seen["tree"] = client.call("GET", "/tree")
        seen["check"] = client.call("GET", "/check")
        seen["usage"] = client.call("GET", "/usage")

        # 6. Errors are JSON too, {"detail": "..."} and a status that tells whose fault it is: 404 no such note, 422 bad input.
        seen["missing"] = client.call("GET", "/note?path=support/nothing-here.md")
        seen["invalid"] = client.call("POST", "/ingest", {"title": "no text"})

        # 7. /ask runs a language model. This wiki has none configured, so an integrator sees a 502 whose detail names what to set up
        #    (a key in the environment or the settings file), never a hang or a stack trace. With a model, the reply holds
        #    "text", "citations" and "notes".
        seen["ask"] = client.call("POST", "/ask", {"question": "How often is the EX-40 pump serviced?"})

        # 8. Remember and recall are MCP tools (docs/wiki/memory.md), reached at POST /mcp with an MCP client, not REST routes:
        #    over plain HTTP you file with /ingest and read with /search, /note and /ask, as above.
        # 9. Delete what you filed; links and orphaned raw copies go with it.
        seen["delete"] = client.call("DELETE", "/note?" + urllib.parse.urlencode({"path": note_path}))
    print("\nserver stopped:", not server.thread.is_alive())
    seen["stopped"] = not server.thread.is_alive()
    seen["model_calls"] = wiki.usage.llm.calls
    return seen


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
