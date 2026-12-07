# The web UI, the command line and the HTTP API

**The web UI** at http://localhost:8000 shows the folder tree, renders each note
(with its See-also links and sources), answers questions with clickable
citations, and shows the tokens spent by the LLM and by the classifier. Drop
text (`.txt`, `.md`), PDF, Word (`.docx`), PowerPoint (`.pptx`), Excel (`.xlsx`) or
OpenDocument (`.odt`, `.ods`) files anywhere on the page and each one is catalogued
automatically; PDFs need a text layer (scanned PDFs need OCR first). A spreadsheet gives
one note per sheet, which describes it; its rows stay in the raw copy as CSV, and
questions get the rows they need. Old binary formats (`.doc`, `.xls`, `.ppt`) are not
read: save them as `.docx`, `.xlsx` or `.pptx`.

The wiki is plain Markdown files you can read, edit and keep in git (`./wiki`
with Docker). With Docker the CLI runs in the same image: `docker compose run --rm wiki llmwiki2 check`.
To find notes with no model call: `llmwiki2 search "burner service" -k 5` (`--where KEY=VALUE`, `--json`). To build the search index before opening a large wiki to many users (after upgrading from 1.x, or on a fresh copy): `llmwiki2 index`, which returns once no search is partial. To file a note elsewhere or reword a folder's description from the terminal: `llmwiki2 move finance/pricing.md /sourcing` and `llmwiki2 describe /finance "Money in and out."`.
`llmwiki2 rebuild [folder] --yes` deletes every note, raw copy and archived version and files the documents again on the folders the wiki has (the documents of `folder`, or with no folder the wiki's own raw copies), with no plan and no new folder; without `--yes` it only says what it would do and exits with 2. A note the limit on top-level folders sent to the likeliest existing folder instead of a new one is marked `overflow` in its frontmatter, logged in `log.md` as "Deviated note", and listed with the root it went to and its probabilities by `sync`, `ingest` and `rebuild`.
In CROW mode, `llmwiki2 audit [--min-confidence 0.7] [--apply]` lists the notes the classifier would file in another branch today (it asks the same single choice among every folder, and proposes only a move to another branch, never deeper into the note's own folder and never up; no LLM call; it moves them only with `--apply`; `--min-confidence` is compared with that choice's top probability, a scale that has not been recalibrated), and `llmwiki2 health [--min-filed 5] [--max-share 0.3]` shows, from `log.md`, the folders that keep needing new subfolders or the LLM fallback (folders laid out by a plan or a split are not counted as new subfolders). Every new note carries a stable `id` in its frontmatter (`wiki.find_note(id)`).

| Endpoint | What it does |
|---|---|
| `GET /` | the web UI |
| `POST /ingest` `{text, title?, resource?, origin?}` | file a source (an `origin` `{source, account?, id, link?, version?, modified?}` makes a repeat with the same content or version return `"unchanged"`); returns the note, folders created, links and token usage |
| `POST /upload?filename=…` (raw file body) | file a text, Markdown, PDF, Office or OpenDocument file (a spreadsheet: its other sheets in `parts`) |
| `POST /ask` `{question, where?}` | answer with citations (`where`, field to value, restricts it to the notes whose `fields` hold them); returns the notes read and token usage |
| `GET /search?q=…&k=8` | the notes that best match a query (path, title, summary, rank), with no model call: a search box |
| `GET /tree` · `GET /note?path=…` | folder tree · one note (frontmatter and Markdown body) |
| `GET /check` · `GET /graph` | lint problems · the wiki as nodes and links (JSON) |
| `POST /note/move` `{path, folder}` · `POST /folder/describe` `{path, description}` | move a note to another folder, links following (returns the note as `GET /note`) · change a folder's description |
| `GET /proposals?status=open\|all` · `POST /proposals` `{label, description, notes}` · `POST /proposals/{id}/confirm` `{over_limit?}` · `POST /proposals/{id}/dismiss` | the queue of top-level areas users propose · propose one · open it and move its notes · close it |
| `POST /folder` `{parent, name, description}` · `POST /areas` `{name, description, over_limit?}` · `POST /folder/rename` `{path, name}` · `POST /folder/merge` `{source, target}` | create a subfolder under `parent` · create a top-level folder, refused over `max_top_folders` unless `over_limit` · rename one · move all of one into another and delete it (links following) |
| `POST /audit` `{min_confidence?, apply?}` · `GET /taxonomy` | CROW: notes the classifier would file in another branch (moved if `apply`) · per folder and month, new subfolders and fallbacks (from the log; folders laid out by a plan or a split not counted) |
| `DELETE /note?path=…` · `DELETE /folder?path=/…` · `DELETE /wiki` | delete a note · a folder with all it holds · everything; links to them go, and raw copies no remaining note cites |
| `GET /usage` · `GET /health` | token totals per ledger and model · status |
| `GET /settings` · `POST /settings` · `POST /settings/test` · `POST /settings/models` | provider, model and key (masked) · save them · try them · fetch live models offered by the configured provider; changes from this machine only |
| `POST /mcp` | the wiki as an MCP memory (Streamable HTTP; `recall`, `remember`, `forget`, `status`, `search`, `read_note`, `rebuild`, `reply`, the area tools `create_area`, `propose_area`, `proposals`, `confirm_area`, and the tools that reorganize it: `folders`, `move_note`, `describe_folder`, `rename_area`, `merge_areas`, `delete_note`), with the `mcp` extra. Its tools work while the settings turn it on (`OKF_MCP`, or **Memory** → **Start**), and say how to turn it on otherwise; without the extra, 501 and what to install |
| `POST /settings/memory` `{mcp?, mcp_models?}` | turn the memory on or off, and choose whose models do its work; no key needed, from this machine only |
