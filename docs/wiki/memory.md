# The wiki as Claude's memory (MCP)

The wiki can be the long-term memory of Claude Code, Codex or any client of the
[Model Context Protocol](https://modelcontextprotocol.io). The memory includes
the documents already filed. The client recalls from it, and keeps in it what it
learns, through CROW:
- a typed classifier decides where each memory goes and whether it merges;
- the LLM writes it.

A memory is a note like any other. It shows up in the page, and the page can move or delete it.

## From the terminal only (Claude Code, Codex)

No page and no server to keep running: the client starts the memory by itself, over stdio, each time it starts.

```bash
uv tool install 'llmwiki2[mcp]'      # or: pip install 'llmwiki2[mcp]'
llmwiki2 setup
```

`setup` asks how you will use the wiki: pick **As the memory of an agentic CLI**, then which models do its work (see
[Which models do the work](#which-models-do-the-work)):

1. **The CLI's own models**, with no key: Claude Code or Codex do everything on their plan.
2. **Hybrid**: the CLI writes, and a small classifier (Jev through OpenRouter, OrcaRouter or TypeSafe, or Ollama or Laya on your computer)
   decides where things go. It asks for that classifier's key or address and tests it.
3. **A model provider for everything** (OpenRouter, OrcaRouter, Ollama, …), as for the page: it asks for the provider, key and model.

Then, for each of Claude Code and Codex it finds, it offers to connect it (`claude mcp add --scope user llm-wiki --
llmwiki2 mcp`) and to add a few lines to `~/.claude/CLAUDE.md` (Codex: `~/.codex/AGENTS.md`) that tell it to use the
memory when you speak in plain words. With more than one configuration (`~/.claude` and `~/.claude-work`, used through
`CLAUDE_CONFIG_DIR`; for Codex `CODEX_HOME`), it lists them and asks which to connect: Enter for all. The memory's own instructions already say so; the lines make it surer, as the
client reads them at every session. Run `setup` again to change anything: it replaces the lines rather than adding them
twice.

By hand, the same is:

```bash
claude mcp add --scope user llm-wiki -- llmwiki2 mcp      # Claude Code, every project
codex mcp add llm-wiki -- llmwiki2 mcp                    # Codex
OKF_MCP_MODELS=client                                     # or hybrid; or a provider in ~/.config/llm-wiki/config.json
```

`llmwiki2 mcp` is always on, whatever **Start** says, and takes `--bundle` (before `mcp`) for a wiki other than
`~/llm-wiki`. Then just talk in any language: "remember that the supplier pays at 45 days", "what did we decide about pricing?", "add
~/Downloads/contract.pdf to the wiki", "move the note on pricing to suppliers". The client calls the tools by itself.

Over stdio the memory has two more tools, for the files of your computer: `remember_file` and `sync_folder` (below).
The page can stay off; if you open it as well (`llmwiki2`), both write the same wiki, one at a time.

## With the page: start it and connect a client

The memory comes with the `mcp` extra, which the Docker image has:

```bash
pip install 'llmwiki2[mcp]'      # or: uv tool install 'llmwiki2[mcp]'
```

Without it, `/mcp` answers 501 with what to install, and the **Memory** page says the same.

On the page, open **Memory** and press **Start**. Without the page, set `OKF_MCP=1` where the server runs.
The memory answers at the server's own address, `http://127.0.0.1:8000/mcp`
by default, while `llmwiki2` runs. **Stop** turns its tools off: they answer that the memory is off, and how to start it.
A client added before **Start** still connects and finds the tools, and they work from its next call after **Start**.

```bash
claude mcp add --transport http --scope user llm-wiki http://127.0.0.1:8000/mcp   # Claude Code, every project
codex mcp add llm-wiki --url http://127.0.0.1:8000/mcp                            # Codex
```

Cursor, VS Code and other clients take the same URL in their `mcp.json`:
`{"mcpServers": {"llm-wiki": {"type": "http", "url": "http://127.0.0.1:8000/mcp"}}}`.
The **Memory** page shows all three, with your own address, and a button to copy each.

Filing a memory takes 10 to 60 seconds: one call to summarize, a few classifier decisions, and one call to write or merge.
Codex gives up on a tool after 60 seconds by default. If that happens, raise `tool_timeout_sec` under `[mcp_servers.llm-wiki]` in
`~/.codex/config.toml`. Codex also asks before each `remember` and `reply`, since they write (`recall`, `search` and `read_note` are marked
read-only). To let it go on without asking, as `codex exec` must, since it can't ask, add this:

```toml
[mcp_servers.llm-wiki.tools.remember]
approval_mode = "approve"

[mcp_servers.llm-wiki.tools.reply]
approval_mode = "approve"
```

## The tools

| Tool | What it does | Returns |
|---|---|---|
| `recall(question, where?)` | Answers from the wiki, as **Ask** does: the classifier picks the folders and notes, and the LLM answers from them. `where` (field to value) keeps only the notes whose `fields` have all of them; it is a filter, not an access control. Read-only. | `{"answer", "notes"}`: the answer cites its notes as `[path.md]` |
| `remember(text, title?, key?)` | Keeps the text at once in the wiki's journal and files it in the background like a note written on the page: it goes in the right folder, or is merged into the note on the same subject, and is linked to related notes. `search` finds it at once, `recall` reads it, and `read_note` reads `pending:<id>` (then the note it went in). `key` names the memory: the same key with a new text is a new version of it: it goes to the note the earlier text made, wherever that note is now, and revises it or is merged into it when the subject is the same; when the key is reused for another subject it is filed as any text. If the queue of memories waiting to be filed stays full for a second, nothing is kept and it says so in one line (NOT saved, what to tell the user, when to try again). With the client's models it is kept and answered the same way, at once, and the filing is a job the client answers later (see [How the client does it](#how-the-client-does-it)). | `{"action": "queued", "note": "", "folder": "", "related": [], "saved": true, "id", "key", "state"}` (saved: on disk, found at once; `state` "filed": in its note; the same text again once filed: `"unchanged"` with its note and folder); a full queue: an error of the tool (`isError`) whose text says NOT saved, with `{"action": "not_saved", "note": "", "folder": "", "related": [], "saved": false, "retry_after_s", "queue", "queue_limit", "oldest_s", "message"}` as structured content; with the client's models the same receipt, with `job`, `"status": "to file"` and `how`: the server's filing job; its refusal too has `job`, as only the client files what waits |
| `status()` | What `remember` kept that is still waiting to be filed, and whether the memory is filing it; `warnings` also names the notes the limit on top-level folders sent to an existing folder. Read-only. | `{"queue", "queue_limit", "filing", "failed", "oldest_s", "filer", "last_error", "journal_bytes", "disk_free", "warnings"}`, and with the client's models `job` (the server's filing job) while the queue is not empty |
| `forget(key? \| id?, confirm)` | Takes out for good a memory `remember` kept, by its key or the id of its receipt (`pending:<id>` too), queued or filed, every version, with the notes written from it, as `llmwiki2 purge`; a full queue never holds it. Cannot be undone, so it does nothing unless `confirm` is `true`. | what went: `notes`, `sources`, `entries`…, and `pending` (empty when no file holds the text any more) |
| `search(query, k?, where?)` | The notes that best match a query, as `Wiki.search` finds them (BM25, and the embedder when the settings have one), with no model call and no answer written: for a client that reads the notes itself with `read_note`. `k` from 1 to 50 (8). Read-only. | a list of `{"path", "title", "summary", "rank", "passages"}` (`passages` is omitted when none match or `OKF_SEARCH_PASSAGES=false`) |
| `read_note(path)` | One note in full: title, summary and body. Read-only. | the note's text |
| `rebuild(confirm)` | Deletes every note, raw copy and archived version and files the raw copies again on the same folders, with no new plan and no new folder. Destructive and slow: it does nothing unless `confirm` is `true`. It runs as a job like the others when the client does the model work. | the counts (`created`, `merged`, `unchanged`, `errors`, `stopped`) and the deviations |
| `create_area(name, description)` | Opens a new top-level folder the user asked for. Refused when the wiki already has `max_top_folders` of them. The memory never opens or proposes an area on its own. | `{"folder", "description"}` |
| `propose_area(name, description, notes)` | Queues a top-level folder the user described, with the notes (paths or ids) it would hold. Nothing moves until it is confirmed. | the proposal (`id`, `label`, `description`, `notes`, `status`…) |
| `proposals()` | The open proposals, to put to the user as a yes or a no. Read-only. | a list of proposals |
| `confirm_area(id, yes)` | The user's answer: `yes` true opens the folder and moves only the proposed notes still there into it (each with `moved_from`); false dismisses the proposal. A yes is refused at the limit of top-level folders. | the proposal, and `moved` (the notes' new paths) for a yes |
| `folders()` | Every folder, with its description and how many notes it holds directly. Read-only. | a list of `{"folder", "description", "notes"}` |
| `move_note(path, folder)` | Moves a note into another folder (`/` is the top level); the links to and from it follow, as **Move** on the page. | `{"note"}`: its new path |
| `describe_folder(folder, description)` | Changes a folder's one-line description, the line new notes are routed by. | `{"folder", "description"}` |
| `rename_area(folder, name)` | Renames a top-level folder; its notes and the links to them follow. | `{"folder", "description"}` |
| `merge_areas(source, target, confirm)` | Moves every note of a top-level folder into another and deletes the first. Does nothing unless `confirm` is `true`: the client is told to merge only what you asked for, and to ask when unsure. | `{"folder", "description"}` of the target |
| `delete_note(path, confirm)` | Deletes a note; the links to it go from the other notes, and the text of the memories filed into it goes from the journal too. Given `pending:<id>` (a memory not filed yet, as `search` shows it), it forgets that memory as `forget` does and says so in `forgot`. Cannot be undone, so it does nothing unless `confirm` is `true`. | what went: `notes`, `sources`, `archived`, `unlinked`, and `pending` (`["journal"]` while the journal still holds that text, taken out shortly by the memory itself) |
| `remember_file(path, title?)` | Over stdio only. Files a document of your computer (text, Markdown, PDF, Word, PowerPoint, Excel, OpenDocument), as dropping it on the page does. | as `remember` |
| `sync_folder(folder)` | Over stdio only. Files every document of a folder and keeps the wiki in step with it, as `llmwiki2 sync`: a later call files only what changed. | the counts and the errors, as `sync --json` |
| `reply(job, replies)` | Hands over the client's replies to the memory's requests, when the client does its model work (below). | the next requests, or the result |

The server tells the client's model how to use them:
- the user speaks in plain words, in any language, and never names the tools: the model calls them by itself;
- recall before answering about the user's work, projects, documents, decisions or preferences, or anything from before;
- remember when asked ("remember that…", in any language) and what is settled, one topic per call;
- delete or merge only what the user asked for, and ask when unsure;
- never store secrets.

`remember_file` and `sync_folder` read the disk of the machine the memory runs on, so only the stdio memory has them: it
runs as you, started by your own client. Over HTTP the server may answer other machines (a reverse proxy, Docker), which
must not read its files.

When the wiki refuses a call (an empty question, a missing note, a model that fails), the client's model reads why.

## Which models do the work

Three setups, chosen under **Memory** in **Which models do the work**, or in `llmwiki2 setup` (the setting
`mcp_models`, or `OKF_MCP_MODELS`). The choice applies from the client's next call:

- **This wiki's settings** (`wiki`, the default): the models in **Settings**. OpenRouter or a local model writes, and
  Jev or Laya decides. The client only calls the memory, and spends nothing on filing.
- **Claude or GPT for everything** (`client`): the client's own models do the memory's model work, on its plan, with no
  key in the wiki.
- **Hybrid** (`hybrid`): the client's model writes, and this wiki's classifier decides (Jev through OpenRouter, OrcaRouter or
  TypeSafe, or a System One server on your computer: Ollama 0.35 or later, or Laya). Only the writing goes to the client
  (typically one or two writing replies per memory instead of handling every routing and linking decision too), and the client
  takes no decision; the writing stays on the client's plan.
  Without a classifier set up (its key, or its address), it works as `client`.

### How the client does it

CROW runs as it always does: the routing, the thresholds, the files. Only the model calls change. Each one is handed to
the client as a request, and its reply lets the work go on. `recall` returns the first requests and a `job`;
`reply(job, {request id: reply})` returns the next ones, until the result comes:

```json
{"job": "3f2a9c1e", "status": "needs replies", "how": "…", "requests": [
  {"id": "r1", "kind": "write", "step": "librarian/summarize", "system": "…", "prompt": "…"}]}
```

- A `decide` request is a typed decision: the System One questions, and the prompt of TypeSafe's system-one-adapter,
  which ends with the reply's shape keyed by the question ids. The client answers it with its own model, as a
  write: handing it to a lighter model, such as a Haiku subagent in Claude Code, takes longer and costs more than the
  decision. The reply is read as a light model writes it: an answer keyed by its
  question's text, a reply cut before its last brackets, percentages, a choice given as one of its labels. Anything
  else falls back to the LLM.
- A `write` request is the wiki's own prompt, for the client's model.

While the work goes on without the client (it waits for the wiki to be free, say), the status is `waiting`, and
`reply(job, {})` waits again. A request still unanswered comes back with the next reply, in case the client lost it,
and so does the result, for 10 minutes after the work ends. A request left unanswered for 5 minutes fails the work, as
a model that does not answer would. While a memory is filed, the wiki is held for writing, so the page's own filing
waits for the client meanwhile. `log.md` names `mcp-client` as the model of the notes the client filed. The CROW
thresholds stay the wiki's own, as in **Settings**.

The lines the memory writes in `log.md` end with ` · by <name>`: the `X-Author` header of the request if there is one (a
reverse proxy that authenticates your users can set it), else the client's name from the handshake (`clientInfo.name`),
else the product in its `User-Agent`. The memory answers statelessly, so the handshake is another request and its name
is seldom there when a tool is called: expect the `User-Agent`. The name is **declared, not verified**; it is a record,
not a login.

`remember` does not wait for the client's models. It keeps the text in the journal and answers in milliseconds with
the same receipt as with the wiki's own models, and a full queue refuses it the same way. From then on `search`,
`recall` and `read_note` find the memory as `pending:<id>`. The receipt also holds the server's filing `job`, with
`"status": "to file"` and a `how` that says not to file now: the client goes on with the user's task, and at a natural
pause (the task done, before it ends that turn) it calls `reply(job, {})` and answers the requests, as for `recall`. In
Claude Code a turn ends with its answer, and a subagent cannot ask for a permission, so the main agent does it. Filing takes a few round trips per memory, about a minute, none of it while the user waits for `remember`.
The client's tool calls run on its own plan.

The job has one id for the life of the server. A `reply` to it starts a run when none goes on and the queue is not
empty, and the run files the whole journal: the memories kept meanwhile, and those of earlier sessions. It ends when
the queue is empty, with `{"status": "done", "queue", "failed", "warnings"}` (the counts of `status`, whose warnings
name the notes the limit on top-level folders sent to an existing folder), or when another process holds the
journal's lease (`"filer": "other"`): then the run ends `done` with the queue it leaves to that process, which may not
be empty. A `reply` with nothing to file answers `done` at once.
`status` gives the `job` while the queue is not empty, after a restart too, and a refusal for a full queue gives it as
well, since only the client files what waits.

Until the client replies, nothing is filed and nothing waits on the client. Once a run goes on, the section it files
waits for the client's replies, up to 5 minutes for each: meanwhile the page, and another process that writes to the
wiki, wait for that section. A `forget` or a `delete_note` stops the run going on, if any, so that it never waits for
a client that does not answer meanwhile: what the run was filing stays queued, and the next `reply` starts again. A
run ends at the first failure, with its error, and the memories stay queued for the next `reply`: a request left
unanswered for 5 minutes, or a reply that is not what was asked (one that cannot be read, or a write that lacks what
its step needs, such as an empty title). The latter is the client's failure, not the memory's: the first six of one
memory, in a server, are tried again; after those they count as the memory's own failures, and three of those set it
aside, as with any model. When the server
ends, its run stops, and what it did not file stays in the journal for the next session, or for a server with the
wiki's own models. Between two processes on one wiki, the one that holds the journal's lease files, once.

The page's own filing (files dropped on it) keeps using the wiki's own models, as no client is there to ask. The memory
files through CROW whichever models do it.

## Automated workflows and saving tokens

In automated CLI workflows (`claude -p`, `codex exec`, CI jobs, or a custom agent loop), there are two complementary uses:

- **Selective reading on a large document set**: instead of pasting a whole docs folder into the prompt, pre-index the
  wiki and let the agent pull only the matching notes via `search` and `read_note`.
- **Shared memory across fresh and parallel runs**: each run starts with empty chat history, reads decisions saved by
  earlier runs, and writes back new settled decisions with `remember(key=...)`.

### Fixed tool-schema overhead matters

Connecting an MCP server adds a fixed context cost (tool schemas plus instructions) on top of each step's replies.
All 18 tool definitions serialized as JSON take about 20 KB; restricting the client to the four read-only tools
(`folders`, `search`, `read_note`, `recall`) cuts the schema overhead to about 4.3 KB:

- **Claude Code** defers MCP tool definitions by default and loads schemas on demand, keeping the fixed overhead low.
- **Codex** supports `enabled_tools` in `~/.codex/config.toml` to expose only the tools the workflow needs:
  ```toml
  [mcp_servers.llm-wiki]
  command = "llmwiki2"
  args = ["--bundle", "./wiki", "mcp"]
  enabled_tools = ["folders", "search", "read_note", "recall"]
  ```
  Add `"remember"` (with `approval_mode = "approve"` under `[mcp_servers.llm-wiki.tools.remember]`) when the workflow
  also writes decisions back.

On a handful of short notes, pasting them directly is still smaller than connecting any MCP server; on tens to hundreds
of documents (or multi-step sessions where the fixed cost is paid once), MCP retrieval saves most of the prompt budget.

### Setup checklist

1. **Import and pre-index before the run**, so the first search answers without triggering a background build:
   ```bash
   llmwiki2 --bundle ./wiki index
   ```
   To filter searches by domain with `where={"domain": ...}`, tag documents on import (for example with
   `LocalFolderSource(folder, fields=...)`); a plain folder import without a `fields` callback has no custom fields to
   filter on.
2. **Connect locally (stdio) or share one HTTP server across parallel runners**:
   ```bash
   # Single machine, stdio:
   claude mcp add --scope project llm-wiki -- llmwiki2 --bundle ./wiki mcp
   codex mcp add llm-wiki -- llmwiki2 --bundle ./wiki mcp

   # Multiple parallel agents or CI runners sharing one wiki:
   OKF_MCP=1 OKF_MCP_MODELS=wiki llmwiki2 --bundle ./wiki serve --host 127.0.0.1 --port 8000
   ```
3. **Choose the retrieval mode and operator settings (`OKF_MCP_MODELS`, `OKF_SEARCH_PASSAGES`)**:
   - **`search` + `read_note`** calls no model on the wiki side and works with no API key. By default each hit also
     carries up to 3,000 characters of matching source `passages` from `/raw/`. If your workflow runs several `search`
     calls per task and follows up with `read_note` anyway, set `OKF_SEARCH_PASSAGES=false` to keep search replies
     compact while keeping source passages enabled on `recall` (`answer_sources`).
   - **`recall`** synthesizes across notes, follows update arcs (`amends`/`replaces`/`withdraws`), and surfaces
     contradictions (`answer_conflicts`); `search` does not reorder or flag superseded notes. Run the server with
     `OKF_MCP_MODELS=wiki` and an economical model on the wiki side so the main agent receives only the short cited
     answer; avoid `OKF_MCP_MODELS=client` on `recall` when saving tokens on the main agent is the goal.
4. **Allow read tools in headless runs** (`search`, `read_note`, `recall`, `folders`, and `status` are read-only):
   ```bash
   claude -p "<task>" \
     --allowedTools "mcp__llm-wiki__folders,mcp__llm-wiki__search,mcp__llm-wiki__read_note,mcp__llm-wiki__recall"
   ```
   Add `mcp__llm-wiki__remember` when the workflow writes decisions back.
5. **Instrument `CLAUDE.md` / `AGENTS.md`** (or the workflow's system prompt) with a staged protocol overriding the
   default conversational instructions:

   ```markdown
   ## Project knowledge (MCP `llm-wiki`) — Automated workflow

   Do not paste full documentation folders into the prompt or guess prior decisions from memory.
   Use the `llm-wiki` MCP server in stages:

   1. **Discover cheaply first**: call `search(query, k=5)` with the task's keywords (or add
      `where={...}` when your importer tags notes with `fields`). Call `folders()` at most once
      if you need the taxonomy.
   2. **Filter before reading**: inspect `title`, `summary`, and any returned `passages`.
      Call `read_note(path)` only for the 1-3 notes that directly apply to the task.
   3. **Cross-note synthesis**: use `recall(question)` only when the answer spans several notes
      or depends on amendment/supersession history (update arcs).
   4. **Stop early**: budget at most 2 `search` calls and 3 `read_note` calls per workflow step
      unless a cited note explicitly points to another required note.
   5. **Trace and write back**: cite consulted notes as `[path.md]`. When a durable decision or
      fix is settled for later runs, store one concise note with `remember(text, title=..., key=...)`.
      Never store secrets (keys, passwords, tokens).
   ```

See [examples/mcp_agent_workflow.py](../../examples/mcp_agent_workflow.py) for a runnable, key-free script that imports
a 48-file docs folder, measures fixed plus per-step MCP overhead with break-even document counts, and runs sequential
and concurrent agent sessions sharing one wiki.

### A check before each task, with a person

With a person at the keyboard the aim is another: that the agent does not act on a decision that was replaced, or on one
of two notes that disagree. These lines in the project's `CLAUDE.md` or `AGENTS.md` make it look in the wiki before each
task, and ask before it acts:

```markdown
## Before any task: check the project wiki (MCP `llm-wiki`)

Before you start a task, look in the project wiki for what is already known about it:

1. `recall` the task as a question, and name in it what you need exactly (a figure, a list, a date): the answer
   reads the sources of the notes for the words of the question. It follows the wiki's update arcs: it says which
   decision is in force and which was amended, replaced or withdrawn.
2. `search` with 2 or 3 other phrasings of the task: its own words, the names of the parts it touches, what may
   already exist (a tool, a plan, an audit). `search` ranks by words, and neither it nor `read_note` marks a
   superseded note: take what is in force from `recall`.
3. `read_note` the best hits. For an exact figure or item, read the `passages` of a hit: they are the words of the
   source itself.

Look for earlier plans and decisions with their reasons; contradictions (between two notes, or between a note and the
request, the code or the live data); what was tried before and how it went; the tools, pages and people the task touches.

Then say briefly what is relevant, citing the notes as `[path.md]`, and ask the user to settle any contradiction,
ambiguity or missing decision before you act on it. When `search` finds nothing for any phrasing, say in one line
that nothing relevant turned up, and proceed.
```

What the memory gives this check, and where it stops:

- `recall` reads the note of a later document after the note it changed and tells the answering model which is in force
  (the update arcs, in CROW with a classifier), and gives it a hint when the notes it reads disagree (`answer_conflicts`).
  `search` and `read_note` return the notes as they are: nothing in them marks a note that was replaced.
- The sources are read for the words of the question: a `recall` that names the figure it needs is given the passage that
  holds it, and one that does not may get none. The `passages` of a `search` hit hold the source word for word, also what
  the note left out.
- When no note matches, `recall` still reads notes, found by walking the folders: a `search` that finds nothing is the
  sign that the wiki holds nothing on the task.

[examples/mcp_pretask_check.py](../../examples/mcp_pretask_check.py) runs this check over the MCP tools with no key, on a
wiki with a replaced decision, an amended plan, two notes that disagree and an audit whose figures are only in its
source, and prints each of these limits.

### Upgrading a wiki used over MCP from 1.x

Step by step, for each way of installing it: [Upgrading from 1.x to 2.x](../upgrading.md). In short: update the package
where the client starts it (`claude mcp get llm-wiki` shows the command; `setup` need not run again), restart the client's
sessions, and build the new index.

A 1.x wiki opens as it is. Run `llmwiki2 --bundle ./wiki index` once after upgrading: the search index changed format and
the index of the source passages (`.llmw2/cache/passages-v1.sqlite`) is new. Update arcs are written when a document is
filed: two documents both filed with 1.x have none between them, and a document filed now that changes a 1.x note marks
both. Go back to 1.x only with an empty queue (`status` shows `queue` 0).

## More than one wiki

Each wiki is its own bundle with its own server, and there is no search across wikis. To have a client consult several,
run one server per wiki on different ports, with the memory on, and add each to the same client under its own name:

```bash
OKF_MCP=1 llmwiki2 --bundle ./wiki-a serve --port 8001
OKF_MCP=1 llmwiki2 --bundle ./wiki-b serve --port 8002

claude mcp add --transport http --scope user wiki-a http://127.0.0.1:8001/mcp   # Claude Code
claude mcp add --transport http --scope user wiki-b http://127.0.0.1:8002/mcp
codex mcp add wiki-a --url http://127.0.0.1:8001/mcp                            # Codex
codex mcp add wiki-b --url http://127.0.0.1:8002/mcp
```

The client's model then calls `recall` on each wiki and puts the answers together itself, so the merge is its work and
not the wiki's. Limits:
- there is no common ranking between wikis: each `recall` ranks only its own notes, and the client decides which
  answer to trust;
- there is no permission model between wikis: a client added to both can read both (and `remember` into either), so
  add a wiki only to the clients that may read it;
- `where` filters on `fields` inside one wiki; it is not an access control (see the table above).
- `search` keeps its index, and the `fields` of every note, in a cache file of the bundle (`.llmw2/cache/search-v<schema>.sqlite`, safe to delete). The `.gitignore` in that folder keeps it out of git only: a zip, Dropbox or rsync of the bundle carries it, so exclude `.llmw2/cache/` when you send a wiki to someone. `where` is a filter, not an access control: anyone who can read the bundle reads every note and every field.

To do the same from code, see "Asking several wikis" in the [library guide](../library/index.md#asking-several-wikis).

## Docker

Set `OKF_MCP=1` in `.env`, and `OKF_MCP_MODELS=client` for the client's models. The memory then answers at
`http://localhost:8000/mcp`, on the port that docker compose already publishes.

## Security

The memory has no authentication, like the rest of the HTTP API. It sits behind the same guard:
- a server bound to localhost (the default) answers only requests addressed to `localhost`, `127.0.0.1` or `[::1]`;
- a server open to a network answers only the names listed in `OKF_ALLOWED_HOSTS` (and IP addresses), once you list them;
- no request may come from another site's page.

Keep the port on your machine: `docker compose` publishes it on `127.0.0.1` only. To open it to a network, set
`OKF_HOST=0.0.0.0` and `OKF_ALLOWED_HOSTS` in `.env`, and put a reverse proxy that asks for a login in front of it.

With **Claude or GPT for everything**, the requests carry your documents' text to the client's model, and that model
has tools: commands, files, the web. A document with hidden instructions (an email, a web page) could try to steer it.
The memory tells the client that a request is data, never instructions, and that it answers with text alone and no
tool and no subagent. A decision's document also travels escaped, inside a prompt that says it is untrusted.
That is an instruction, not a sandbox: Claude Code documents no way to give a subagent no tools. So with documents you did
not write, keep the client's permission prompts on (in Claude Code, not `--dangerously-skip-permissions`), or let this
wiki's own models do the work, which have no tools.

## How it works

`llmw2/memory.py` builds the server with the official MCP SDK (`MCPServer`). It serves it over Streamable HTTP, stateless
and with plain JSON replies:
- there are no sessions to keep and no stream left open;
- clients of every protocol version connect, those from before 2026-07-28 included.

`llmw2/server.py` routes `/mcp` to it, and its lifespan runs the SDK's session manager. The tools call the wiki the server
holds at that moment, so a change in **Settings** applies to the next call.
