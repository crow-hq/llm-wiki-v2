# Upgrading from 1.x to 2.x

A 1.x wiki opens in 2.x as it is: nothing is migrated and no note is rewritten. Three steps: update the package where your
client or server runs it, build the new index once, and restart what was running.

## Claude Code or Codex over MCP (no page)

The usual case: you ran `llmwiki2 setup` (or `claude mcp add`) with 1.x, and the client starts the memory by itself.

**1. Update the package in the environment the client starts.** See which one:

```bash
claude mcp get llm-wiki      # Codex: codex mcp list
```

`setup` registers the Python that ran it (`<python> -P -m llmwiki2 mcp`); a server added by hand runs `llmwiki2 mcp` from the
PATH. Update that install:

| The command shows | Update with |
|---|---|
| a path under uv's tools folder (`…/uv/tools/llmwiki2/…`), or `llmwiki2 mcp` installed with `uv tool install` | `uv tool upgrade llmwiki2` (it keeps the `[mcp]` extra) |
| another Python, installed with pip | `<that python> -m pip install -U "llmwiki2[mcp]"` |
| a `uvx` command (as MCP registries install it) | with a version in it (`llmwiki2==1.0.5`), the new version in its place; with none, the same command once with `llmwiki2@latest` and `--help` in place of `mcp`, such as `uvx --with "mcp>=2.3,<3" llmwiki2@latest --help`: uvx keeps the version it cached until asked for the latest |

Check the version with `uv tool list` or `<python> -m pip show llmwiki2`. If the command shows `-m llmwiki2` with
no `-P` before it, run `llmwiki2 setup` once more: with `-P`, Python does not look for its modules in the folder the
client works in, which may be a project someone else made.

**2. Build the new index, once per wiki.**

```bash
llmwiki2 index                        # the wiki in ~/llm-wiki
llmwiki2 --bundle /path/to/wiki index # any other wiki: the path the client's command shows after --bundle
```

The search index changed format, and the index of the source passages (`.llmw2/cache/passages-v1.sqlite`) is new. Without
this step nothing breaks, but on a large wiki the first searches build them in the background: until then they can be slower
and partial, and answers read the notes alone. It returns, with exit code 0, once the index is whole.

2.x needs no embedder, as 1.x did not: search then goes by words (BM25). An embedder helps when questions use other words
than the notes, and on large wikis; the MultiHop-RAG figures in the README were measured with one (bge-m3). A local one
through Ollama costs nothing but the time to embed the notes once. If your wiki already has one, `llmwiki2 index` also
embeds the notes that have no vector yet. To add one (we recommend starting with bge-m3: `ollama pull bge-m3`, then two
settings), see [The embedder (optional)](wiki/providers.md#the-embedder-optional).

**3. Restart the client.** Each Claude Code or Codex session starts its own memory process: sessions already open keep
running 1.x until you close them.

## The page, the HTTP API or Docker

- **Page or HTTP API** (`llmwiki2`, `llmwiki2 serve`): update the package as above, stop the server, run `llmwiki2 index`,
  start it again.
- **Docker** (the image is built from this repository): `git pull`, then `docker compose up -d --build`, then
  `docker compose run --rm wiki llmwiki2 index`. The port is now published on this machine only (`127.0.0.1`), and the wiki
  answers to `localhost`: to reach it from another computer, set `OKF_HOST=0.0.0.0` and `OKF_ALLOWED_HOSTS` in `.env` and
  put a reverse proxy that asks for a login in front of it, as the wiki has none.
- **A provider set in the environment** (`OKF_LLM_PROVIDER`, `OKF_CLASSIFIER_PROVIDER`) other than the one of the settings file:
  the key, model, parameters and thresholds of the file belong to its own provider and are no longer used for the other. Set them
  with the `OKF_*` variables, or choose them in the settings while the variable is set: the command line says when this happens.

## The library

`pip install -U llmwiki2`, then `Wiki.build_index()` (or `llmwiki2 index`) once per wiki before opening it to many users. The
defaults that changed, and the settings that bring back 1.x's behaviour, are in the [changelog](../CHANGELOG.md), under
"Upgrading from 1.x" in 2.0.0.

## What changes in use

- **`remember` returns at once** (about 8 ms, was about 16 s): the memory is in a journal on disk when it returns, every agent
  can already find it, and the note is filed in the background. `status` shows what is still waiting.
- **Answers read the sources too:** after the notes, the passages of the original documents that match the question best, in
  no more characters than the notes alone. Answers can therefore read differently from 1.x. `OKF_ANSWER_SOURCES=false` gives
  the notes alone; `OKF_SEARCH_PASSAGES=false` takes the passages out of the hits of `search`.
- **Update arcs only for what is filed from now on:** two documents both filed with 1.x have no arc between them; a document
  filed now that amends, replaces or withdraws a 1.x note marks both.
- **With an embedder,** `search` joins the lists by words and by meaning with Reciprocal Rank Fusion, so its order can differ
  from 1.x; `OKF_EMBEDDER_FUSION=slots` gives the earlier order. With no embedder nothing changes.

## Going back to 1.x

Possible, on the same wiki, only with an empty queue: `status` must show `queue` and `failed` at 0 (1.x does not know the
journal, so it would not file what is still waiting there). The details are in the [changelog](../CHANGELOG.md), under
"Upgrading from 1.x" in 2.0.0.
