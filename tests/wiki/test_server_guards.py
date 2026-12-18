# Copyright 2026 Federico Cesarini, Marco Sassarini
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The HTTP API's guards and limits: cross-site and host checks, body sizes, schema and error mapping."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from llmw2 import Wiki, WikiConfig
from llmw2.errors import InputError, ModelError
from llmw2.server import create_app
from tests.wiki.fakes import FakeLLM
from tests.wiki.test_server import script_ingest

# -- guards --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [("post", "/ingest", {"json": {"text": "x"}}), ("post", "/ask", {"json": {"question": "x"}}),
     ("post", "/upload?filename=a.txt", {"content": b"x"})],
)
def test_another_site_cannot_write_or_ask_through_the_browser(
    client: TestClient, llm: FakeLLM, method: str, path: str, body: dict[str, Any]
) -> None:
    response = getattr(client, method)(path, headers={"origin": "https://evil.test"}, **body)

    assert (response.status_code, response.json()["detail"]) == (403, "cross-site request refused")
    assert llm.calls == []


def test_the_page_itself_and_scripts_without_origin_may_write(client: TestClient, llm: FakeLLM) -> None:
    script_ingest(llm)
    assert client.post("/ingest", json={"text": "x"}, headers={"origin": "http://testserver"}).status_code == 200
    # curl or a script sends no Origin: past the guard (415 is the upload's own answer)
    assert client.post("/upload?filename=a.png", content=b"x").status_code == 415


def test_a_local_only_app_refuses_other_host_names(classic_wiki: Wiki) -> None:
    app = create_app(classic_wiki, local_only=True)

    rebound = TestClient(app, base_url="http://evil.test:8000")  # a hostile domain re-pointed at 127.0.0.1
    assert rebound.get("/tree").status_code == 403
    assert rebound.get("/").status_code == 403
    for name in ("localhost", "127.0.0.1", "[::1]"):
        assert TestClient(app, base_url=f"http://{name}:8000").get("/tree").status_code == 200, name


def test_serve_is_local_only_when_bound_to_localhost(classic_wiki: Wiki, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from llmw2 import server

    apps: list[Any] = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: apps.append(self.config.app))
    for host in ("127.0.0.1", "0.0.0.0"):
        server.serve(classic_wiki, host=host)

    local, public = (TestClient(app, base_url="http://wiki.lan:8000") for app in apps)
    assert (local.get("/tree").status_code, public.get("/tree").status_code) == (403, 200)


@pytest.fixture
def named(classic_wiki: Wiki) -> TestClient:
    """An app open to a network that answers to `wiki.lan` only."""
    return TestClient(create_app(classic_wiki, allowed_hosts=["Wiki.LAN"]), base_url="http://wiki.lan:8000")


def test_an_app_with_allowed_hosts_refuses_other_names_and_says_which_setting(classic_wiki: Wiki) -> None:
    app = create_app(classic_wiki, allowed_hosts=["wiki.lan", " docs.lan "])

    rebound = TestClient(app, base_url="http://evil.test:8000")
    response = rebound.get("/tree")

    assert (response.status_code, "OKF_ALLOWED_HOSTS" in response.json()["detail"]) == (403, True)
    assert rebound.get("/").status_code == 403
    for name in ("wiki.lan", "WIKI.LAN", "wiki.lan.", "docs.lan", "localhost", "127.0.0.1", "[::1]", "192.168.1.20", "[fd00::5]"):
        assert TestClient(app, base_url=f"http://{name}:8000").get("/tree").status_code == 200, name


@pytest.mark.parametrize(
    "value",
    ["wiki.example.com:8443", "https://wiki.example.com/", " Wiki.Example.com ", "wiki.example.com  # a", "a.lan,wiki.example.com:80/x"],
)
def test_allowed_hosts_take_the_host_out_of_the_values_people_write(classic_wiki: Wiki, value: str) -> None:
    app = create_app(classic_wiki, allowed_hosts=value.split(",") if "," in value else [value])

    assert TestClient(app, base_url="http://wiki.example.com:8443").get("/tree").status_code == 200
    assert TestClient(app, base_url="http://evil.test").get("/tree").status_code == 403


def test_allowed_hosts_from_a_string_drop_a_trailing_comment(monkeypatch: pytest.MonkeyPatch) -> None:
    from llmw2.server import parse_hosts

    assert parse_hosts("wiki.lan, docs.lan:8000  # who may reach it") == {"wiki.lan", "docs.lan"}
    assert parse_hosts("[::1]:8000,https://Wiki.Lan/") == {"::1", "wiki.lan"}
    assert parse_hosts("  # nothing") is None
    assert parse_hosts("my_wiki,wiki.lan.") == {"my_wiki", "wiki.lan"}  # a service of docker compose, a name with its final dot


@pytest.mark.parametrize(
    ("value", "said"),
    [("*", "list the names"), ("wiki lan", "'wiki lan'"), ("*.example.com", "'*.example.com'"), ("wiki.lan,,/", "'/'"),
     ("http://", "'http://'"), ("wiki.lan:port", "'wiki.lan:port'")],
)
def test_allowed_hosts_that_are_not_host_names_stop_the_start_with_one_line(
    classic_wiki: Wiki, monkeypatch: pytest.MonkeyPatch, value: str, said: str
) -> None:
    import uvicorn

    from llmw2 import server
    from llmw2.errors import ConfigError

    monkeypatch.setattr(uvicorn.Server, "run", lambda self: pytest.fail("started"))
    monkeypatch.setenv("OKF_ALLOWED_HOSTS", value)

    with pytest.raises(ConfigError) as error:
        server.serve(classic_wiki, host="0.0.0.0")

    assert "OKF_ALLOWED_HOSTS" in str(error.value) and said in str(error.value) and "\n" not in str(error.value)


def test_an_app_without_allowed_hosts_answers_to_any_name(classic_wiki: Wiki) -> None:
    for names in (None, [], [" "]):
        app = create_app(classic_wiki, allowed_hosts=names)
        assert TestClient(app, base_url="http://anything.example").get("/tree").status_code == 200, names


def test_serve_reads_the_allowed_hosts_from_the_environment(
    classic_wiki: Wiki, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    from llmw2 import server

    apps: list[Any] = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: apps.append(self.config.app))
    server.serve(classic_wiki, host="0.0.0.0")
    said = capsys.readouterr().out
    monkeypatch.setenv("OKF_ALLOWED_HOSTS", "wiki.lan, docs.lan")
    server.serve(classic_wiki, host="0.0.0.0")
    server.serve(classic_wiki, host="127.0.0.1")

    open_to_any, listed, loopback = apps
    assert "OKF_ALLOWED_HOSTS" in said and said.count("\n") == 1  # one line, naming the setting
    assert capsys.readouterr().out == ""  # nothing to say once they are listed, or on localhost
    assert TestClient(open_to_any, base_url="http://other.test").get("/tree").status_code == 200
    assert [TestClient(listed, base_url=f"http://{n}").get("/tree").status_code for n in ("other.test", "docs.lan")] == [403, 200]
    assert TestClient(loopback, base_url="http://docs.lan").get("/tree").status_code == 403


def test_a_browser_request_marked_cross_site_is_refused_on_the_api_routes(named: TestClient) -> None:
    cross = {"sec-fetch-site": "cross-site"}

    for path in ("/tree", "/note?path=x.md", "/graph", "/search?q=x", "/health", "/settings"):
        response = named.get(path, headers=cross)
        assert (response.status_code, response.json()["detail"]) == (403, "cross-site request refused"), path


def test_a_link_from_another_site_still_opens_the_page_and_what_it_loads(named: TestClient) -> None:
    cross = {"sec-fetch-site": "cross-site"}

    assert named.get("/", headers=cross).status_code == 200
    assert named.get("/web/app.js", headers=cross).status_code == 200


@pytest.mark.parametrize("site", [None, "same-origin", "same-site", "none"])
def test_requests_that_are_not_cross_site_or_send_no_such_header_pass(named: TestClient, site: str | None) -> None:
    headers = {} if site is None else {"sec-fetch-site": site}

    assert named.get("/tree", headers=headers).status_code == 200


@pytest.mark.parametrize("path", ["/", "/tree", "/web/app.js", "/nothing"])
def test_every_answer_carries_the_security_headers(named: TestClient, path: str) -> None:
    response = named.get(path)

    policy = response.headers["content-security-policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy and "object-src 'none'" in policy
    assert "script-src" not in policy and "'unsafe-inline'" not in policy.split("style-src")[0]  # scripts come from this server only
    assert (response.headers["x-content-type-options"], response.headers["referrer-policy"]) == ("nosniff", "no-referrer")


def test_a_refused_request_carries_the_security_headers_too(classic_wiki: Wiki) -> None:
    response = TestClient(create_app(classic_wiki, local_only=True), base_url="http://evil.test").get("/tree")

    assert (response.status_code, response.headers["x-content-type-options"]) == (403, "nosniff")


def test_the_page_has_no_inline_script_or_handler_for_the_policy_to_block(client: TestClient) -> None:
    tags: list[tuple[str, dict[str, str | None]]] = []

    class Tags(HTMLParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            tags.append((tag, dict(attrs)))

    Tags().feed(client.get("/").text)

    scripts = [attributes for tag, attributes in tags if tag == "script"]
    assert scripts and all(attributes.get("src") for attributes in scripts)  # a script of this server, never inline
    assert [name for _, attributes in tags for name in attributes if name.startswith("on")] == []
    assert client.get("/web/lit.js").status_code == 200  # the one that runs before the first paint


# -- limits, schema and error mapping --------------------------------------------------------------


@pytest.fixture
def small(bundle: Path, llm: FakeLLM) -> TestClient:
    """An app whose wiki accepts request bodies up to 1 MB."""
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", upload_mb=1), llm=llm)
    wiki.init()
    return TestClient(create_app(wiki))


@pytest.mark.parametrize("path", ["/ingest", "/upload?filename=big.txt"])
def test_post_when_content_length_exceeds_upload_mb_then_413(small: TestClient, llm: FakeLLM, path: str) -> None:
    # ACT
    response = small.post(path, content=b"x" * 1_000_001, headers={"content-type": "application/json"})

    # ASSERT
    assert (response.status_code, llm.calls) == (413, [])


def test_upload_when_a_streamed_body_exceeds_upload_mb_then_413(small: TestClient, llm: FakeLLM) -> None:
    # ARRANGE
    chunks = (b"x" * 100_000 for _ in range(11))  # no Content-Length: sent chunked

    # ACT
    response = small.post("/upload?filename=big.txt", content=chunks)

    # ASSERT
    assert (response.status_code, llm.calls) == (413, [])


@pytest.mark.parametrize("path", ["/ingest", "/ask", "/folder"])
def test_a_chunked_body_over_the_limit_is_refused_on_every_route(small: TestClient, llm: FakeLLM, path: str) -> None:
    # ARRANGE: no Content-Length, as a client that streams its body sends it
    chunks = (b'{"text": "' + b"x" * 100_000 for _ in range(11))

    # ACT
    response = small.post(path, content=chunks, headers={"content-type": "application/json"})

    # ASSERT
    assert (response.status_code, response.json()["detail"], llm.calls) == (413, "too large: the limit is 1 MB", [])


def test_a_chunked_body_over_the_limit_is_refused_by_the_memory_too(bundle: Path, llm: FakeLLM) -> None:
    pytest.importorskip("mcp")
    wiki = Wiki(WikiConfig(bundle=bundle, mode="classic", upload_mb=1), llm=llm)
    wiki.init()
    chunks = (b'{"jsonrpc": "2.0", "method": "' + b"x" * 100_000 for _ in range(11))
    headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}

    with TestClient(create_app(wiki)) as client:  # the memory's sessions run with the app
        response = client.post("/mcp", content=chunks, headers=headers)

    assert response.status_code == 413 and "too large: the limit is 1 MB" in response.text  # the SDK words the body its own way


def test_a_chunked_body_within_the_limit_is_read(small: TestClient) -> None:
    chunks = (b"x" * 100_000 for _ in range(5))

    assert small.post("/upload?filename=a.png", content=chunks).status_code == 415  # past the limit: the upload's own answer


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_docs_when_requested_then_404(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(("error", "status"), [(ModelError("llm 503"), 502), (InputError("no text layer"), 422)])
def test_upload_when_the_wiki_raises_then_the_central_handler_answers(
    client: TestClient, classic_wiki: Wiki, monkeypatch: pytest.MonkeyPatch, error: Exception, status: int
) -> None:
    # ARRANGE
    def fail(*_: Any, **__: Any) -> Any:
        raise error

    monkeypatch.setattr(classic_wiki, "ingest_file", fail)

    # ACT
    response = client.post("/upload", params={"filename": "a.pdf"}, content=b"%PDF")

    # ASSERT
    assert (response.status_code, response.json()["detail"]) == (status, str(error))


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"q": 1}, "question: Field required"),
        ({"question": ["a"]}, "question: Input should be a valid string"),
    ],
    ids=["missing-field", "wrong-type"],
)
def test_ask_when_the_body_is_malformed_then_422_with_one_readable_detail(
    client: TestClient, llm: FakeLLM, body: dict[str, Any], detail: str
) -> None:
    # ACT
    response = client.post("/ask", json=body)

    # ASSERT
    assert (response.status_code, response.json()["detail"], llm.calls) == (422, detail, [])


def test_ask_when_the_body_is_not_an_object_then_422_names_the_body(client: TestClient) -> None:
    # ACT
    response = client.post("/ask", json=["When is revenue booked?"])

    # ASSERT
    assert response.status_code == 422
    assert response.json()["detail"].startswith("body: ")  # no field to name: the location falls back to the body
