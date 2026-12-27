# The web UI, the command line and the HTTP API

**The web UI** at http://localhost:8000 shows the folder tree, renders each note
(with its See-also links and sources), answers questions with clickable
citations, and shows the tokens spent by the LLM and by the classifier. Drop
text (`.txt`, `.md`), HTML (`.html`), PDF, Word (`.docx`), PowerPoint (`.pptx`), Excel (`.xlsx`) or
OpenDocument (`.odt`, `.ods`) files anywhere on the page and each one is catalogued
automatically; PDFs need a text layer (scanned PDFs need OCR first). A spreadsheet gives
one note per sheet, which describes it; its rows stay in the raw copy as CSV, and
questions get the rows they need. Old binary formats (`.doc`, `.xls`, `.ppt`) are not
read: save them as `.docx`, `.xlsx` or `.pptx`.

The wiki is plain Markdown files you can read, edit and keep in git (`./wiki`
with Docker). With Docker the CLI runs in the same image: `docker compose run --rm wiki llmwiki2 check`.
To find notes with no model call: `llmwiki2 search "burner service" -k 5` (`--where KEY=VALUE`, `--in-force`, `--no-external`, `--json`; `--in-force` omits superseded notes and `--no-external` omits external ones; `--translation "revisione caldaia"` adds the same words in the other language of a wiki in two). To build the search index before opening a large wiki to many users (after upgrading from 1.x, or on a fresh copy): `llmwiki2 index`, which returns once no search is partial. To file a note elsewhere or reword a folder's description from the terminal: `llmwiki2 move finance/pricing.md /sourcing` and `llmwiki2 describe /finance "Money in and out."`.
`llmwiki2 rebuild [folder] --yes` deletes every note and archived version (with a `folder`, every raw copy too) and files the documents again on the folders the wiki has (the documents of `folder`, or with no folder the wiki's own raw copies), with no plan and no new folder; without `--yes` it only says what it would do and exits with 2. A note the limit on top-level folders sent to the likeliest existing folder instead of a new one is marked `overflow` in its frontmatter, logged in `log.md` as "Deviated note", and listed with the root it went to and its probabilities by `sync`, `ingest` and `rebuild`.
In CROW mode, `llmwiki2 audit [--min-confidence 0.7] [--apply]` lists the notes the classifier would file in another branch today (it asks the same single choice among every folder, and proposes only a move to another branch, never deeper into the note's own folder and never up; no LLM call; it moves them only with `--apply`; `--min-confidence` is compared with that choice's top probability, a scale that has not been recalibrated), and `llmwiki2 health [--min-filed 5] [--max-share 0.3]` shows, from `log.md`, the folders that keep needing new subfolders or the LLM fallback (folders laid out by a plan or a split are not counted as new subfolders). Every new note carries a stable `id` in its frontmatter (`wiki.find_note(id)`).

**Who may reach it.** The wiki has no login: anyone who can reach the port can read, change and empty it. A server started
on `localhost` (the default) answers only requests naming a loopback `Host`, and `docker compose` publishes its port on
`127.0.0.1` only (`OKF_HOST=0.0.0.0` in `.env` opens it). A server open to a network answers any `Host` until you list the
names it answers to in `OKF_ALLOWED_HOSTS` (or `create_app(..., allowed_hosts=[...])`; loopback names and IP addresses always
work), so a hostile domain re-pointed at it cannot read it from your browser; `serve` says in one line when none is listed.
To open it to other people, put a reverse proxy that asks for a login in front of it, and have the proxy set `X-Author`. A
request a browser marks `Sec-Fetch-Site: cross-site` is refused on every route but `/` and `/web` (a link from another site
opens the page), and the settings can be changed only from this machine: a request with a `Forwarded`, `X-Forwarded-For`,
`X-Forwarded-Host` or `X-Real-IP` header counts as coming through a proxy and never changes them. A proxy on the same
machine needs more: nginx's default `proxy_pass http://127.0.0.1:8000` sends no forwarding header and rewrites `Host`, so a request through it looks local. Behind one, set `OKF_LOCK_SETTINGS=1` (or `create_app(..., lock_settings=True)`), which makes the
settings read-only for everybody, and have the proxy send the original `Host` and `X-Forwarded-For` (nginx:
`proxy_set_header Host $host; proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). Every answer carries a Content-Security-Policy that lets the page load only from
the server itself.

A parameter or a field of the body that a route does not take is ignored, and an answer that is a JSON object says so in `ignored`
("filter is not an argument of POST /ask: ignored"; a parameter of the address is named with its `?`). The answers that are lists
(`/check`, `/audit`, `/taxonomy`, `GET /proposals`) do not.

| Endpoint | What it does |
|---|---|
| `GET /` | the web UI |
| `POST /ingest` `{text, title?, resource?, origin?, at?, external?}` | file a source (an `origin` `{source, account?, id, link?, version?, modified?}` makes a repeat with the same content or version return `"unchanged"`; `external: true` for a text the user neither said nor wrote, which never changes a note that is not external; `at` sets the event day/time as `YYYY-MM-DD` at 12:00 UTC or an ISO 8601 datetime with offset, as `llmwiki2 ingest --at`); returns the note, folders created, links and token usage |
| `POST /upload?filename=…&at=…&external=…` (raw file body) | file a text, Markdown, HTML, PDF, Office or OpenDocument file (a spreadsheet: its other sheets in `parts`; `at` and `external=true` as in `POST /ingest`; a synced folder has no event day option) |
| `POST /ask` `{question, where?, translation?}` | answer with citations (`translation`: the question in the other language of a wiki in two, by which the notes are found too; `where`, field to value, restricts it to the notes whose `fields` hold them); returns the notes read and token usage |
| `GET /search?q=…&k=8` | the notes that best match a query (path, title, summary, rank, plus day and status when known), with no model call: a search box; `in_force=true` omits superseded notes and `external=false` omits external ones; `translation=…` adds the same words in the other language of a wiki in two; `where=KEY=VALUE` (repeatable) keeps only the notes whose `fields` have these values |
| `GET /tree` · `GET /note?path=…` | folder tree · one note (frontmatter and Markdown body); `pending:<id>` is a memory not filed yet, and one set aside says so in `status` |
| `GET /check` · `GET /graph` | lint problems · the wiki as nodes and links (JSON) |
| `POST /note/move` `{path, folder}` · `POST /folder/describe` `{path, description}` | move a note to another folder, links following (returns the note as `GET /note`) · change a folder's description |
| `POST /note/arc` `{path, later, value, of?}` | `value` false: the note at `path` is not amended, replaced or withdrawn by the one at `later`; true puts back an arc taken off (`Wiki.set_arc`); returns the note as `GET /note` |
| `GET /proposals?status=open\|all` · `POST /proposals` `{label, description, notes}` · `POST /proposals/{id}/confirm` `{over_limit?}` · `POST /proposals/{id}/dismiss` | the queue of top-level areas users propose · propose one · open it and move its notes · close it |
| `POST /folder` `{parent, name, description}` · `POST /areas` `{name, description, over_limit?}` · `POST /folder/rename` `{path, name}` · `POST /folder/merge` `{source, target}` | create a subfolder under `parent` · create a top-level folder, refused over `max_top_folders` unless `over_limit` · rename one · move all of one into another and delete it (links following) |
| `POST /audit` `{min_confidence?, apply?}` · `GET /taxonomy` | CROW: notes the classifier would file in another branch (moved if `apply`) · per folder and month, new subfolders and fallbacks (from the log; folders laid out by a plan or a split not counted) |
| `DELETE /note?path=…` · `DELETE /folder?path=/…` · `DELETE /wiki` | delete a note · a folder with all it holds · everything; links to them go, and raw copies no remaining note cites |
| `GET /usage` · `GET /health` | token totals per ledger and model · status |
| `GET /settings` · `POST /settings` · `POST /settings/test` · `POST /settings/models` | provider, model and key (masked) · save them · try them · fetch live models offered by the configured provider; changes from this machine only |
| `POST /mcp` | the wiki as an MCP memory (Streamable HTTP; `recall`, `remember`, `forget`, `status`, `search`, `read_note`, `rebuild`, `reply`, the area tools `create_area`, `propose_area`, `proposals`, `confirm_area`, and the tools that reorganize it: `folders`, `move_note`, `describe_folder`, `rename_area`, `merge_areas`, `delete_note`), with the `mcp` extra. Its tools work while the settings turn it on (`OKF_MCP`, or **Memory** → **Start**), and say how to turn it on otherwise; without the extra, 501 and what to install |
| `POST /settings/memory` `{mcp?, mcp_models?}` | turn the memory on or off, and choose whose models do its work; no key needed, from this machine only |
