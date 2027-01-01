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
embeds the notes that have no vector yet. To add one (`llmwiki2 setup` proposes a small one when Ollama runs), see [The embedder (optional)](wiki/providers.md#the-embedder-optional).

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

## From 2.1 to 2.2

Update the package where your client or server runs it and restart it, as in the first step above; no note is rewritten. The index of the
source passages changed format: the first search (or `llmwiki2 index`, to do it beforehand) makes it again from the raw copies, with no
model call. It takes a few seconds on a large wiki (about 6 s with 2,300 notes).

In a wiki with notes in two languages the MCP tools `search` and `recall` now show a field, `translation`, which the client's model fills by itself:
restart the client to see it. A client of your own that validates its calls against the schema finds it under `required`; the server still serves a
call without it. Nothing changes for a wiki in one language.

Before you use `external`, update and restart every process that uses the wiki: a 2.1 process that files what 2.2 keeps drops the
mark, and may join your own text into an external note. The same before you use `forget` or `purge` with the id of a memory set aside:
a 2.1 process does not know that form, goes on counting the memory, and could keep its text if the call was cut half way.

The same before you rename or merge areas. If a 2.2 process dies while it does, open the wiki with 2.2 before you go back to 2.1: it puts the
folder back. A 2.1 process does not know how, and throws away what 2.2 needs to do it. From 2.2 on, a version that finds the undo log of a
newer one stops, leaves the log as it is and says what to do.

A folder you sync may give fewer documents. Its `.gitignore` files now count, and `node_modules`, Python environments, marked caches and
npm's lock files (`package-lock.json`, `npm-shrinkwrap.json`) are left out even where there is no `.gitignore`. Nothing already in the wiki
goes: a document filed before is still followed. If `.gitignore` hides notes you want in the wiki, the sync names the first ones: write
`!FOLDER/**` in a `.llmwikiignore` in the folder, or use `--no-ignore`. Any other folder gives the same documents as before, except files
over the new [size limits](configuration.md) and HTML pages with no text, which are errors now; the sync may also say which types of file
it does not read.

Keys with a known form are [masked](wiki/memory.md#secrets) in what comes in and in what the memory's tools give: there is nothing to turn on.
A document that holds one, filed by 2.1, is filed again without it the next time its file changes. The copies on the disk from before still have it.

`OKF_SECRET_CHECK` is new and off: nothing changes unless you turn it on. Memories saved by 2.1 and still queued are asked about too. If
you go back to 2.1, first `forget` what was [set aside for a secret](wiki/memory.md#secrets) or have it filed.

HTML files filed by 2.1 keep their notes, written from the page's source: a sync knows them and asks no model. To have them read as 2.2
reads HTML, run `rebuild` from their folder, or change them. Your own `extract` step, if you gave one, is used as before.

## From 2.2 to 2.3

Update the package and restart what uses it, as in the first step above. No note is rewritten and no index is made again.

In CROW mode a text of at most 1,500 characters with a title of its own is now filed as it is: the note holds your words, not a
version the writer made of them, and filing it costs less. In a wiki made mostly of short notes an answer may read a little more
text. To have the writer asked for every text, as in 2.2, set `OKF_SHORT_SOURCE=0`; a smaller number keeps the rule for the shortest ones.

In CROW mode, when the notes give different accounts of the same thing the answer is asked to report them all; when one tells a
fact that rules another out, to start from what holds. In the second case it weighs the notes first, so it is a little slower and
uses more output; what it weighs is never part of the answer. `OKF_ANSWER_CONFLICTS=false` turns this off, with the hints it
comes with.

## Going back to 1.x

Possible, on the same wiki, only with an empty queue: `status` must show `queue` and `failed` at 0 (1.x does not know the
journal, so it would not file what is still waiting there). The details are in the [changelog](../CHANGELOG.md), under
"Upgrading from 1.x" in 2.0.0.
