# Using llmw2 as a library

Everything the web page and the command line do is a method of one object,
`Wiki`. This guide covers the public API; how to replace parts of the ingest
and ask flows is in [steps.md](steps.md), and runnable programs are in
[examples/](../../examples/).

## Install

```bash
pip install llmwiki2
```

The HTTP API and the web page come with it.

## Examples

Every program in [examples/](../../examples/) takes an optional bundle folder (`python examples/<name>.py [bundle-folder]`)
and uses a temporary one without it. Those that need no key stand in for the models with small classes of their own, or use
steps that call none; the tests run them.

| File | What it shows | Key |
|---|---|---|
| `quickstart.py` | ingest a text and ask a question | needed |
| `multi_pass_summarize.py` | a custom `summarize` step that calls the LLM several times | needed |
| `custom_select.py` | your own `select` and `answer` steps, filtering on `fields` | no |
| `labeled_dataset.py` | a labelled dataset filed with no model: the labels become the folders | no |
| `sync_connector.py` | a `SourceConnector` over an in-memory drive, kept in step with `sync` | no |
| `agent_memory.py` | `remember`, `Receipt`, the queue's `status`, `drain`, a second `Wiki` on the same folder, forgetting, `QueueFull` and `FilerError` | no |
| `search_no_model.py` | `build_index`, `search` with no model, `Hit` and its passages, `where=`, an embedder, a fresh process | no |
| `custom_providers.py` | your own `LLM`, `Classifier`, embedder and classifier answer cache in CROW mode | no |
| `errors_and_budget.py` | a spending cap, `estimate`, and each error an integrator handles | no |
| `areas_and_moves.py` | areas, rename, merge, move, delete, proposals and `check` | no |
| `batch_report.py` | `Item`, `ingest_many`, `BatchReport`, versions with `Origin`, `redact` | no |
| `update_arcs.py` | the `amends` and `replaces` arcs and the value in force | no |
| `http_client.py` | the HTTP API called from a standard-library client, on 127.0.0.1 | no |
| `mcp_agent_workflow.py` | autonomous MCP workflows: imported docs folder with full fixed+step context accounting, plus shared memory across fresh and parallel runs | no |
| `mcp_pretask_check.py` | the check an agent makes in the wiki before a task, over MCP: what is in force after a replaced decision, notes that disagree, exact figures from the sources, and where `search` and `read_note` stop | no |

## Configuration

`WikiConfig` is a pydantic model. Build it yourself, or read it from the
environment:

```python
from pathlib import Path
from llmw2 import Wiki, WikiConfig

cfg = WikiConfig.from_env(bundle=Path("./wiki"))            # OKF_* variables and the provider's key variable
cfg = WikiConfig(bundle=Path("./wiki"), mode="classic")      # or by hand
wiki = Wiki.from_env(bundle=Path("./wiki"))                  # the same as Wiki(WikiConfig.from_env(...))
```

`from_env` reads only the environment (and the keyword overrides you give it),
not the settings file of the CLI. The variables are listed in
[configuration.md](../configuration.md) and in [providers.md](../wiki/providers.md).
The fields you will touch most:

| Field | Default | Meaning |
|---|---|---|
| `bundle` | required | the wiki folder |
| `mode` | `crow` | `crow` needs a classifier and its key; `classic` lets the LLM decide |
| `summarize` | `True` | `False` files each source verbatim |
| `max_depth` | `4` | deepest folder level the librarian may reach or create |
| `max_top_folders` | `10` | CROW: top-level folders a wiki may have (`OKF_MAX_TOP_FOLDERS`, at least 1): `plan` and `plan_groups` make no more, and a note whose route would open one is filed in the likeliest existing one |
| `max_links` | `5` | See-also links added per ingest |
| `max_notes` | `8` | notes read per question in classic mode |
| `concurrency` | `8` | documents prepared at once by `ingest_many`, `sync`, the server and the filer of `remember` (1 to 16; `OKF_CONCURRENCY`) |
| `classifier.cache` | `False` | keep the classifier's answers in the bundle (`OKF_CLASSIFIER_CACHE`); see [The classifier's answer cache](#the-classifiers-answer-cache) |
| `llm.note_language` | `False` | for small local writers that ignore "write in the language of the source": the prompts that write a note end with a line naming the source's language (Italian, French, German, Spanish or Portuguese; found by function words, no model call) when it is not English (`OKF_LLM_NOTE_LANGUAGE`) |
| `llm.note_steps` | `False` | for small local writers (leave it off with a strong writer, whose single call writes more useful notes): `summarize` (and the final write of a long source) asks for the note body as plain text, then for its title, summary and tags from the body, instead of one JSON reply; falls back to the single call if the body is empty or the second reply is invalid; a body in another language than the source, or with a URL, e-mail address, path, code span or identifier the source does not have (after restoring a near-identical one in place), or a quotation of four words or more the source does not have, is asked for once more with another seed (one retry per note) and is the source text if it fails again; the body prompt lists up to 15 such strings of the source; tags of the prompt and an outer code fence are stripped, repeated sections removed; the metadata call sees the document's own heading and the source's proper names, and a title that carries an id from the file name, is cut, or misspells a name of the source is repaired or replaced by the heading or the file name; a summary in another language than the source becomes the first sentence of the body's first line of prose (`OKF_LLM_NOTE_STEPS`) |
| `llm.note_copy_words` | `0` | with `llm.note_steps`: a source of fewer words than this is kept as the note's body, with no body call, and only its title, summary and tags are asked for; `0` writes every body (`OKF_LLM_NOTE_COPY_WORDS`) |
| `llm.note_copy_parts` | `False` | with `llm.note_steps`: a source too long for one call is kept as the note's body instead of being written from notes on its parts (a small writer combines them losing much), and only its title, summary and tags are asked for (`OKF_LLM_NOTE_COPY_PARTS`) |
| `llm.seed` | none | a seed sent with every request (`OKF_LLM_SEED`); providers that support it answer the same prompt the same way |
| `llm.pin_provider` | none | OpenRouter only (`OKF_LLM_PIN_PROVIDER`, comma-separated): the providers that may answer, in order, with no fallback to others. Another provider logs a warning and ignores it. `llm.extra_body["provider"]` wins |
| `note_length` | `proportional` | how long a note grows (`OKF_NOTE_LENGTH`): `proportional` about a quarter of its source, `fixed` about `note_chars`; see [Note length](#note-length-proportional-or-fixed) |
| `short_source` | `1500` | CROW: a source with a title of its own and at most this many characters is its own note, with no call to the writer (`OKF_SHORT_SOURCE`); merges are still written by it. `0` asks the writer for every source |
| `relate_rare_values` | `True` | CROW: `relate` also weighs notes that share rare values (`OKF_RELATE_RARE_VALUES`); `False` disables rare-value linking |
| `answer_conflicts` | `True` | CROW: when the notes read disagree, or one rules out what another states, the answer is asked with a hint (`OKF_ANSWER_CONFLICTS`). For different accounts of the same thing the hint asks to report them all; for a fact that rules another out, to start from what holds, and the answer is a little slower because it weighs the notes first. The weighing is in a section that is not given (`researcher/answer_weigh`, an override of it too). `False` disables hint and weighing |
| `answer_refute` | `False` | CROW, requires `answer_conflicts` (`OKF_ANSWER_REFUTE`): the answer also tries to refute what the first note states (at most three sentences) with other notes, including those a word-only search for the statement's own words adds (never external or superseded notes), and another part of the first note. Each note is shown to the classifier with the day, the author and, when made of more sources, the words of each. Where CROW reorders the notes, one request (`ask/together`) takes the place of `retrieve_note`, `ask/conflict` and `ask/refute`; where it cannot go out (the MCP client's own models, a known window, one note, reordering off, a `select` step of your own), they are asked apart, and `ask/conflict` also of a single note made of more sources, so that note can get the open hint. How the notes stand to each other is asked too, so that two people who disagree are not taken for one note ruling out another. When the contrast is not open and a text rules the statement out, both notes of the pair are kept among those read when they fit, a small request (`ask/refute_sentences`) picks at most three sentences of the text that decide, the statement and those are set side by side before the question, the answer gets a hint to check whether both can hold, and it weighs the notes first (`researcher/answer_weigh`). A thing that changed with time is told from a refutation and from a disagreement: a question that asks about a time is answered with what held then, any other with what holds by the latest note and what was before. Then, in place of the two texts side by side and with no weighing, what the notes tell of it is listed by day, with at most four copies of a note made of more sources. An answer costs about a quarter more and takes from a quarter to a third longer. It may flag a contradiction where there is none, a light model more often, so try it on the model in use. Worth turning on in wikis where an indirect fact in another note can overturn what a direct note states; has no effect when `answer_conflicts` is `False` |
| `answer_sources` | `True` | the answer reads passages of the sources of the wiki's notes too (`OKF_ANSWER_SOURCES`): passages of whole lines of their raw copies, at most 600 characters each, 6,000 and 20 in all (the latest copy of each origin; a spreadsheet's rows have their own way in), ranked by their BM25 on the question over the passages of every copy the wiki's notes cite (of the notes `where` keeps), each read under the first note that cites its copy (the notes read, then the others found, then the rest of the wiki) with a line that gives the day of its source ("Source excerpt (2023-07-15):"; a note that is its only source opens with that line, with the source's author too when it has one); a passage of a note not read comes under its title and summary, so a fact a note left out is read even when the note is not found. The notes take the room the passages leave, and the whole is never longer than the notes alone, in characters, nor in pieces of words (about the tokens): the lines before the passages and the instructions another option adds are paid by the passages; a note the answer would read whole is never left out for them. In the prompt the passages come after the notes (the notes read whole, then those read in part, then the passages under the path of their note, the best note last), so that a provider's prompt cache reuses more of its start. The passages are ranked on what the question asks (its lines with a question mark, without the instructions around them); the model reads the question whole. A question that names a set of sources by a date, or a single source by a field at the head of its text ("Source: …"), reads a passage of each of them first, when they are at most 20 and no more than half of the sources (months in English, or in Italian in full; none when a month the question names is part of no date read, so a date not read with precision never reads a wider set). Where the passages are, the counts of their words, and hashed per-note/per-copy stamps for `said` and `latest_raws` validation are kept in an index file of the bundle (`.llmw2/cache/passages-v1.sqlite`, shared by every process; never plaintext text, paths, or titles): a raw copy is split and counted once, when it is saved, and again only when its file changes; a copy purged leaves it. `llmwiki2 index` makes it and primes what each note says of its copies; without it each answer or search gives it at most 4.75 seconds of work to do and, until it is whole, reads the copies of the notes it found (a fallback in the trace). When the search index is complete, `ask` validates hashed per-note metadata against `SearchIndex` without loading the whole wiki tree, loading only the selected notes and the notes of winning passages; when the search index is partial or absent, it falls back cleanly to loading the tree. A raw copy that cannot be read is left out and traced. When the index file fails (locked past its wait, a full disk, an I/O error), the answer and the search read the copies of the notes found instead, with a log line (a fallback in the trace). The passages go through `redact`. A custom `Steps.answer` receives the notes with their passages. It may show an old value after the current one in a note that grows. `False`: the notes alone |
| `search_passages` | `True` | each hit of `search` also carries in `passages` at most 3,000 characters of the sources its note cites, word for word (`OKF_SEARCH_PASSAGES`): the passages of its raw copies that match the query best by BM25 over those copies, none its note already says, as `answer_sources` reads them, from the same index, through `redact`. No model call; the hits keep their order. `search(..., passages=N)` asks N characters for one search. A client model that reads the hits reads about as many characters as with whole notes, but a provider's prompt cache reuses less of them. `False`: the hits alone |
| `answer_reasoning` | `False` | the answer's prompt ends with the instruction `researcher/answer_reason` (`OKF_ANSWER_REASONING`; an override of it too): the model reasons first between `<reasoning>` and `</reasoning>`, then answers, and only the answer after the reasoning is given (in `Answer.text`, its citations from it). A reply that holds nothing but its reasoning (never closed, or cut by the output cap, which stays that of an answer) gives "The notes were read, but no answer was written after the reasoning." and the decision `answer_reasoning` as a fallback. Where `answer_conflicts` asks to weigh the notes, that instruction takes the place of this one. More output and slower answers: an option to try on the model in use, not for small local readers |
| `crow.rerank` | `True` | CROW: after `ask` finds its notes with the search (`search`'s own ranking), the classifier reorders all but the first (`OKF_RERANK`, or `crow_rerank` in the settings); `False` reads them in the search's order and asks the classifier nothing. When the search finds no note at all (no embedder, and no word in common with any note), the LLM walks the folders as in classic mode instead, and the decision `select` is recorded with `fallback`. Turn it off for a small local classifier on a wiki where the reordering does not help |
| `crow.fallback_reply_tokens` | none | CROW: the output cap, in tokens, of the reply of the routing fallback, the call where the writer picks a folder when the classifier is unsure (`OKF_FALLBACK_REPLY_TOKENS`, or `crow_fallback_reply_tokens` in the settings); none keeps the cap of a decision. For a small local writer that rambles in the reply's `reasoning`: a cap such as 400 stops it sooner. A reply cut at the cap is asked once more, shorter; cut again, on Ollama the classifier's best path decides, while with any other provider the ingest stops. Leave it unset with a hosted writer: some providers reason at length there |
| `strict_new_folders` | `True` | CROW: a new subfolder only when the classifier is sure of it (`OKF_STRICT_NEW_FOLDERS`); `False` allows opening a subfolder whenever routing picks `New subfolder` |
| `link_scope` | `wiki` | the See-also links code adds (`relate`, and the notes that share rare values): `wiki` between any notes; `root` only between notes of the same top-level folder; `folder` only between notes of the same folder (`OKF_LINK_SCOPE`). With `root` (or `folder`), a note that changes area (or folder) (`move_note`, a folder moved or merged, `confirm_proposal`) loses the entries that no longer fit, from both notes, and a folder closed to automatic filing gives and gets none. See [Keeping areas apart](#keeping-areas-apart) |
| `overflow_folder` | none | CROW: the label of a folder of the wiki (`"/inbox"`, `OKF_OVERFLOW_FOLDER`) that takes a note when routing cannot open a new top-level folder (the limit `max_top_folders` is reached), in place of the likeliest existing one; the note is marked as a deviated note. A folder that does not exist logs a warning and the note goes where it would have. See [Keeping areas apart](#keeping-areas-apart) |
| `plan` | `writer` | CROW: how a batch on an empty wiki lays out its folders (`OKF_PLAN`): `writer` is the writer's `plan`; `groups` makes them in code with no model call, for a small local writer (about 1B parameters or less), which plans poorly. A capable writer plans better than the groups |
| `embedder` | none | the embedder of `search` and `ask`: `provider` (`openai` for any `/embeddings` server, or `ollama`), `base_url`, `model`, `api_key`, `timeout`, `query_prefix` and `document_prefix` (the instruction a model wants before a query and before a note's text, none by default; see [the providers' guide](../wiki/providers.md#prefixes-for-common-models)), `fusion` (`rrf`, the default, or `slots`) (`OKF_EMBEDDER_*`); see [Search without a model](#search-without-a-model) |
| `llm`, `classifier`, `crow`, `embedder` | | the models and the CROW thresholds |

### Note length: proportional or fixed

Both read a long source to the end, in parts when it does not fit one call; they differ only in
how long the note they write may be. On a source shorter than about four times `note_chars`
(40000 characters by default) the two are the same note at the same cost.

- `proportional` (the default): a note of about a quarter of its source, at least `note_chars`,
  at most 45000. More of a long document reaches the note, the part past the first 100k
  characters above all. It costs more on long sources.
- `fixed`: a note of about `note_chars`, whatever the source. Cheaper on long sources, and the
  note stays short to read; much of what sits deep in a long document is lost.

Measured on 15 documents of 10 to 55 pages (up to 198k characters), CROW, across three writing models,
going from `fixed` to `proportional`:

| | change, across the three models |
|---|---|
| facts of the source found in the note | +0.07 to +0.12 (on a 0 to 1 scale) |
| facts found past the first 100k characters | +0.20 to +0.86 |
| cost of filing the long documents | +6% to +43% |

The spread comes from the models, which write notes of different lengths; the price itself depends
on the model and the provider you choose. The cost of a short document does not change with `note_length`, and the cost per document
grows little with the wiki: the same documents filed into a wiki of 150 notes instead of 23
cost about 1.2 times as much each, with the same number of model calls.

## Wiki

```python
wiki = Wiki(cfg)                                  # builds the LLM (and in CROW mode the classifier) from cfg
wiki = Wiki(cfg, llm=my_llm, classifier=my_clf)   # or take them ready; both must share one UsageTracker
wiki = Wiki(cfg, steps=my_steps)                  # or replace steps: see steps.md
wiki = Wiki(cfg, author="ada")                    # who the changes are made for, in log.md (below)
```

`llm` and `classifier` are instances of `llmw2.models.llm.LLM` and `llmw2.models.classifier.Classifier` (both exported by
`llmw2`), or subclasses of them: override `LLM.chat(messages, *, op="", json_mode=False, max_tokens=None)` and
`Classifier.ask(state, questions, *, op="")` to call any other service, or a stand-in in a test. Their configurations,
`LLMConfig` and `ClassifierConfig`, are imported from `llmw2.config`; call `self.usage.check()` and `self.usage.record(...)`
as the real clients do, so that the spending cap and the usage report keep working. `examples/custom_providers.py` is this in
full, with no key.

Without `steps`, `cfg.mode` picks the classic or the CROW set. No key is read
until a model is called, so a wiki whose steps call no model works with none
(see `examples/labeled_dataset.py`).

`Wiki(cfg, redact=...)` takes a function from text to text for the texts the wiki derives from a document and repeats outside
the note's body; see [Hiding data in derived texts](#hiding-data-in-derived-texts).

`Wiki` is a context manager: leaving the block closes the models' connections
(or call `wiki.close()`).

**Who changed what.** Every method that changes the wiki (`ingest`, `ingest_file`, `ingest_many`, `rebuild`,
`mark_removed`, `purge`, `create_folder`, `create_area`, `describe_folder`, `move_note`, `set_arc`, `propose_area`, `confirm_proposal`,
`dismiss_proposal`, `rename_root`, `merge_roots`, `delete_note`, `delete_folder`, `clear`, `audit_routes(apply=True)`,
and `sources.sync`) takes an optional `author=`, and `Wiki(cfg, author=...)` sets the default. Each line it writes in
`log.md` then ends with ` · by <author>` (one line of at most 60 characters, without `*`, `[`, `]`, `(` or `)`); the
call's author wins over the wiki's, and it holds for that call only, so threads that share one `Wiki` (the HTTP server's)
never mix theirs. Without an author the log is written as before. The author is **declared, not verified**: there is
no authentication, no signature and no field in the notes, `log.md` is the record. The CLI declares the login name, the
HTTP API the `X-Author` header and the MCP memory the client's name; behind a reverse proxy that authenticates your users,
have it set `X-Author`, and the log then says who, as far as the proxy does. A request that carries a `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host` or `X-Real-IP`
header never changes the settings, but nginx's default `proxy_pass http://127.0.0.1:8000` sends no forwarding header and rewrites `Host`, so a request through it looks local: behind a proxy on the same machine set `OKF_LOCK_SETTINGS=1`
(`create_app(..., lock_settings=True)`: the settings are read-only for everybody), and have the proxy send the original
`Host` and `X-Forwarded-For` (nginx: `proxy_set_header Host $host; proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`).
When the server is open to a network, list the names it answers to in `OKF_ALLOWED_HOSTS` (`allowed_hosts=` of `create_app`).

| Method | What it does |
|---|---|
| `init()` | create the bundle (`index.md`, `log.md`, `raw/`) if missing; ingest does it too |
| `ingest(text, *, title, resource, origin, fields, author, at)` | file a text; returns an `IngestResult`. `at` (a datetime with a time zone, `InputError` without) is when what the text tells of happened: it is kept in the raw copy (`event_at`, `event_day`) and is the day of an update arc. A version of a document of an earlier day than the one its note has is cited and changes nothing in the note: a day set too far ahead by mistake therefore keeps the later versions out until that text is purged; `author` is who the change is made for, at the end of its `log.md` lines |
| `ingest_file(data, filename, *, resource, origin, fields, author, at)` | the same for the bytes of a text, Markdown, HTML, PDF, Word, PowerPoint, Excel or OpenDocument file (the `extract` step reads it); the file name gives the title. A spreadsheet is filed one note per sheet: the first sheet's result, the others in its `parts` |
| `ingest_many(items, *, concurrency, on_result, plan, author)` | file a batch, preparing several documents at once; returns a `BatchReport` (see below) |
| `rebuild(items, *, concurrency, on_result, imported=False)` | file the documents again on the folders the wiki has (see below); returns a `BatchReport`. Cannot be undone. `check_rebuild(items, imported=False)` raises the `InputError` it would raise for the imported notes, and does nothing else |
| `raw_items()` | the wiki's own raw copies as `Item`s for `rebuild`: an origin from its latest copy, a copy with no origin once per text (its latest), in the order they arrived |
| `ask(question, where=None, *, at=None, translation="")` | answer from the notes, found by `search` (the first 16, reordered by the CROW classifier unless `crow.rerank` is off) and read up to `crow.k`; when `search` finds nothing, the LLM navigates the folders as in classic mode; returns an `Answer`. `where` (a dict, field to value) restricts it to the notes whose `fields` hold all of them, compared as text; a field that is a list holds a value when one of its items is equal to it. `at` is when the question is asked (a datetime with a time zone, or a date). `translation`: the question in the other language of a wiki in two, by which the notes are found too ([Notes in two languages](#notes-in-two-languages)) |
| `search(query, k=8, where=None, passages=None, in_force=False, external=True, translation="")` | the best `k` notes, with no model call of the library; returns `Hits`, a list of `Hit` (`path`, `title`, `summary`, `rank`, `passages`) with `partial` set while the index is being built. `where` restricts it as in `ask`; `passages` is the number of characters of source passages each hit may carry (`0` for none; 3,000 when not given and `search_passages` is on); `in_force=True` omits fully superseded notes and `external=False` omits external notes and pending entries before the top-`k` cut; `translation` is for a wiki with notes in two languages ([below](#notes-in-two-languages)); an empty query raises `InputError`; see [Search without a model](#search-without-a-model) |
| `languages()` | the languages the notes are written in, by their English names, from the search index and with no model; see [Notes in two languages](#notes-in-two-languages) |
| `build_index()` | build the search index and return once it is whole (with an embedder, the notes' vectors too). `llmwiki2 index` runs it: see [Search without a model](#search-without-a-model) |
| `remember(text, *, title, key, fields, author, at, external, timeout)` | keep a text now and file it in the background; returns a `Receipt` once the entry is on the disk, before any model is called; see [Agent memory from Python](#agent-memory-from-python) |
| `drain(timeout=None)` | return when every entry written before the call is filed; `TimeoutError` after `timeout` seconds, `FilerError` when an attempt to file fails, an entry was given up, the queue waits for the files of a purge that cannot be deleted yet, or nobody can file |
| `status()` | where the queue is, as a dict: `queue`, `queue_limit`, `filing`, `failed`, `oldest_s`, `filer`, `last_error`, `journal_bytes`, `disk_free`, `warnings`; it does not scan the wiki |
| `receipt(ident)` | the `Receipt` of the entry with that id (`Receipt.id`), or `None` when the journal no longer holds it |
| `read_note(path)` | the `Note` at a bundle path, or at a `pending:<id>` that `search` or `ask` gave for an entry not filed yet; `FileNotFoundError` when there is none |
| `find_note(note_id)` | the `Note` with this stable `id`, or `None` |
| `plan(documents, counts=None, *, author)` | lay out the folders a batch of (title, text) documents needs, with one LLM call; returns the folders made. `ingest_many` does it unless `plan=False` |
| `plan_groups(documents, seen=None, made=None, *, author)` | the same in code, with no model call, for `plan = "groups"`; returns the folder label of each document, by index |
| `audit_routes(min_confidence, apply=False, *, author)` | the notes the CROW classifier would file in another folder today, as `RouteProposal`s; with `apply=True` it moves them |
| `taxonomy_health(min_filed, max_share)` | per folder and month of `log.md`: notes filed, subfolders opened and fallbacks, flagged when too many; no model |
| `tree()` | the folder tree, read from disk: `Folder` objects with `.notes` and `.subfolders` |
| `create_folder(parent, name, description, *, routable=True)` | make a folder by hand; `parent` is `"/"` or `"/finance"`. With `routable=False` it is closed to automatic filing |
| `set_routable(path, value)` | close (`False`) or open (`True`) a folder to automatic filing; see [Keeping areas apart](#keeping-areas-apart) |
| `move_note(path, folder)` · `move_notes(moves)` · `describe_folder(path, description)` | move a note to another folder (its links, and links to it, are rewritten; archived copies follow) · move many, as (note, folder) pairs, in one pass · change a folder's one-line description |
| `set_arc(path, later, value, *, of)` | with `value` false, say that the note at `path` is not amended, replaced or withdrawn by the one at `later`; true puts it back; see [Update arcs](#update-arcs) |
| `delete_note(path)` · `delete_folder(path)` · `clear()` | delete; links to what goes are removed, and so are raw copies no remaining note cites and the archived versions of the notes deleted; `clear()` also removes the sync cursors, so the next `sync` files every document again |
| `check()` | lint the bundle; a list of problems (OKF conformance, index drift, broken links), each with a `severity`: `"error"`, or `"warning"` for what is a mark of the wiki's history (log days out of order after a clock jump). `llmwiki2 check` exits with 1 for errors only |
| `log(limit=50)` | the last `limit` lines of `log.md`, newest first, read from the end of the file |
| `usage` | token totals so far (a property): `wiki.usage.to_dict()` |
| `origin(key)` · `mark_removed(key)` · `purge(key, *, dry_run)` | see below |

`fields` is a dict of your own data. The core does not interpret it; it reaches the
steps as `ctx.source.fields` and is written to the note as `fields:` in its frontmatter (laid over the note's own when merged)
([steps.md](steps.md#fields)). You choose the keys and the values (`{"team": "ops"}`, `{"project": "x"}`).

A document is never merged into a note when their `fields` have a key in common with different values: it is filed as a
new note, or merged into another note that agrees. The rule holds for any key and needs no setting; for a new version of a document (the same origin key) only the `fields` you gave count, and on a conflict the document goes the usual way. A note without `fields`
never conflicts, and neither do `fields` with different keys. `where` in `ask` is a filter on what is read, not an access
control: the page, the See-also links and `index.md` show every note.

An `ingest` with an `origin` whose content (or `version`) was already filed
returns `action == "unchanged"` and calls no model.

```python
result = wiki.ingest("Acme refunds orders within 30 days of delivery.", title="Refund policy")
print(result.action, result.note, result.folder, result.created_folders, result.related)

answer = wiki.ask("How long do customers have to ask for a refund?")
print(answer.text, answer.citations)
```

### Agent memory from Python

`remember` is the call an agent makes to keep something: it returns as soon as the entry is on the disk, and a filer in the
background files it. A `Receipt` says where the entry is: `id`, `key`, `at`, `event_at`, `state` (`"queued"`, `"filing"`, `"filed"`,
`"failed"` or `"forgotten"`) and `note` (the note's path once filed, else `None`); `wait(timeout=None)` returns the record of the
filing, or raises `FilerError` / `TimeoutError`.

```python
receipt = wiki.remember("The pump P-7 is serviced every 90 days.", title="Pump P-7 service", key="pump-p7")
print(receipt.state, wiki.status()["queue"])      # saved: search already finds it as pending:<id>
wiki.drain(timeout=60)                            # return when everything written so far is filed
print(receipt.state, receipt.note)                # "filed", the note's path
try:
    wiki.remember("...")
except QueueFull as full:                         # NOT saved: try again after full.retry_after_s
    print(full.reason, full.queue, full.queue_limit)
```

`QueueFull`, `FailedBacklog`, `DiskFull` and `FilerError` are in the [Errors](#errors) table. The queue, the journal and the
memory tools of the MCP server are in [the memory guide](../wiki/memory.md); `examples/agent_memory.py` runs all of this with no key.

A text the user neither said nor wrote (a web page, a mail, the output of a tool) is given with `external=True`, to `remember`,
`ingest` or `ingest_file`, or to `sync(wiki, source, external=True)` for every document of a source (from the command line `--external` on `ingest`
and `sync`; over HTTP and MCP see [the HTTP API](../http-api.md) and [the memory guide](../wiki/memory.md)). The wiki cannot tell by
itself; whoever calls it can. A sync that finds a document unchanged does not file it again, so declaring it later does not mark it; one that was filed as external stays so when it changes, also in a sync without `external=True`. What the code does with it, whatever a model answers:

- it is never merged into a note that is not external, nor revises one, marks one as replaced or adds a link to one; and a text of the
  user's is never merged into an external note;
- `key="pump-p7"` with `external=True` names the memory `external:pump-p7` (the receipt says so), not a new version of `pump-p7`;
- its note is found and cited as any other, and marked where it is read: `Note.external`, `Hit.external`, `Answer.external` (the cited
  notes that are external, named in a last line of the answer too) and a line in the prompt of the answer. When the answer cites none of
  them, `Answer.external` and that line name the external notes read that have a number, a code or an address of the answer, or a short
  answer whole, which no other note read has. The words are compared as they are written: the same value in another form is missed.

One limit: if an agent saves back, as its own text, an answer that cites an external note, the mark is lost.

Three more things are done for every text, declared or not. A key whose form says what it is becomes `[masked]`
([Secrets](../wiki/memory.md#secrets)). The characters that no screen shows and a model reads are left out of what comes
in, and of what the MCP tools give: the letters of the Unicode tags (but in a flag), three or more characters of no width in a row, the
marks that show a text in reverse. And the text that a web page or a Word document hides is marked `[hidden on the page]`
([HTML pages](steps.md#html-pages)), so that the model that writes the note can say so: in our trial the notes that gave a hidden false
statement as a fact fell by more than half. An HTML comment in a Markdown file is still read as text.

That keeps the user's notes as they were. It does not make an answer safe: the model that writes it reads the mark, and may believe
the text all the same. A text given without `external` is filed as in the versions before, and nothing says it can be trusted.

### Results

`IngestResult`: `action` (`"created"`, `"merged"` or `"unchanged"`), `note`
(bundle path, where the note is when the ingest returns, also when the split of its folder moved it), `note_id` (the
note's stable id, which a later move does not change: `Wiki.find_note` finds it again), `title`, `folder`,
`created_folders`, `related` (paths of the See-also links), `decisions` (the trace of who decided what, and with what
confidence) and `usage` (the tokens spent by this ingest).

`Answer`: `text`, `citations` (the notes cited in the text, as `[path.md]`),
`notes` (every note given to the answering model), `decisions`, `usage`, `titles` (each cited path to the note's title when
the answer was written), `external` (the notes behind the answer that hold a text given as `external`, see above) and `partial` (a sentence when the search ran while the index was still being built, else `None`).
Both have `to_dict()`.

`Hit`: `path`, `title`, `summary`, `rank` (1 is the first), `day` (`"YYYY-MM-DD"` from the latest source's event day), `status` (when superseded, partly superseded or amended, with the later note's path and date), `external` and `passages` (a tuple of passages of the sources the note cites, best first; empty when `search_passages` is off); empty fields are omitted from `to_dict()`. `search` returns `Hits`, a list of `Hit` whose `partial` is set while the
search index is being built, else `None`.

### Search without a model

`wiki.search("refund deadline", k=3)` returns the best notes for a query, with no call to a language model and nothing
run at ingest. Each note is read whole (title, summary and body, without its See also section) and ranked by BM25;
notes with none of the query's words are left out. The words of a note are counted once and kept while its text is
the same, so a search at thousands of notes reads only the lists of the query's words. A query that quotes something
(text in double quotes, «», “” or backticks) or holds a code-like token (`AB-1001`, `getUser`, `v2.1`) brings first the
notes that hold it, unless it is in more than 3 of the best 16.

#### Notes in two languages

The search goes by the words of the notes, so a question in Italian misses a note in English. In a wiki with notes in two languages
give the words in both, `query` in one and `translation` in the other:

```python
wiki.search("disdetta contratto fornitore", translation="supplier contract termination")
```

It is one search with the words of both, as many notes as before and no model call of the library; which argument holds which language does
not matter. `ask` takes it too, `wiki.ask(question, translation=...)`: the notes are found and chosen by both, and the answer is to `question`,
in its language. A note too long to be read whole is cut around the words of both, and the passages of the sources and the rows of a sheet
that the answer reads beside the notes are ranked by both too.

Over MCP the client translates: `search` and `recall` show it the field, with the names of the two languages, only when `languages()` finds
exactly two (once the index is built: a client that listed the tools before sees it at the next listing), with an embedder or without. A
wiki in one language, or in three, lists the same tools as without the field. In a wiki in more than two languages pass the
words of the one you need.

If you write a client: where the field is shown, the schema lists it under `required`, since models leave an optional field empty. The
server does not insist: a call without `translation`, or with an empty one, is served as a plain search.

`languages()` goes by the common words of Italian, English, French, German, Spanish and Portuguese, on a sample of 400 notes, external ones
included, and counts a language with at least 5 notes and 5% of the sample. Known limits: a note that is mostly code may be taken for
English, and one in Danish, Dutch or Catalan for one of the six. A term the client translates badly, or leaves out, is not found.

Give `Wiki` an `embedder` and the search also goes by meaning, and so does `ask` in CROW mode, which finds its notes with
this search (without one, a question that shares no word with any note is answered by the LLM walking the folders, as in
classic mode). Set it in the configuration (`OKF_EMBEDDER_PROVIDER=ollama`, `OKF_EMBEDDER_MODEL=...`, plus
`OKF_EMBEDDER_BASE_URL` and `OKF_EMBEDDER_API_KEY` if needed; `openai` is any server with `/embeddings`) and the
command line, the server and the memory MCP use it; or pass a callable, which wins. A callable is any callable from a list of texts to a list of
vectors (the library has no model, provider or dependency for it), and it is called with the query and with the notes
that have no vector yet, 64 texts at a time. A note is embedded as its title, its summary and the first 3000
characters of its body. The result is Reciprocal Rank Fusion (`embedder.fusion = "rrf"`, the default): each of the first 100 notes by
BM25 and the first 100 by cosine (the first `k` when `k` is larger) scores 1 / (60 + its rank) in each list that holds it, and
the sums rank them (at the same sum, the note met first going down the two lists side by side, the one by meaning first), and the first note of each list is always among the `k` returned. `embedder.fusion = "slots"` (`OKF_EMBEDDER_FUSION=slots`) is the earlier order: the `k - 1` nearest notes by cosine, then the best by BM25 if it is not among them, then the next nearest to fill up to `k`; no note twice, no threshold, no weights.

The cosine of the query with every note is a sum in Python by default, which grows with the notes and the size of the vectors:
about a second a search at 10,000 notes of 1,024 dimensions. Install the extra `fast` (`pip install 'llmwiki2[fast]'`, numpy)
and the vectors are held in a numpy matrix, kept up to date as notes change, and scored at once; the results are the same notes
in the same order (the float32 product picks the candidates, ranked again in float64 from the same values, and by the Python sum
itself where two cosines are within 1e-12). The vectors take about the memory they take in Python (float32, in blocks of 4,096
rows, the rows of notes gone taken again), plus numpy itself. Without numpy nothing changes.

```python
wiki = Wiki(cfg, embedder=lambda texts: my_model.encode(texts))
for hit in wiki.search("how long do customers have to ask for a refund?", k=3, where={"team": "ops"}):
    print(hit.rank, hit.path, hit.title, hit.summary)
```

The vectors are kept in `.llmw2/cache/embeddings.sqlite` of the bundle, under the hash of the embedder's model and the note's text, so a search
embeds only the notes that are new or changed; the vectors of text that no longer exists are dropped. A vector of
another size than the query's is embedded again. When the embedder is the one built from the configuration, the key includes its model, so changing the
model embeds the notes again (the vectors of the old model are dropped). A `document_prefix` is part of the key too, so changing
it embeds the notes again as well; a `query_prefix` changes only the query's vector. An embedder you pass as a callable has no
known model: if you change it for one with the same vector size, delete the file. `wiki.clear()` deletes it.

The words of the notes are kept in `.llmw2/cache/search-v<schema>.sqlite`. When that file is not built whole (a fresh copy of a
wiki, an upgrade that changed its format, a file lost), the first search builds it in the background, one process of the machine
at a time; until it is done a search waits a few seconds at most and then answers from the notes indexed so far, and says so
(`Hits.partial`). Before opening a large wiki to many users, run `llmwiki2 index` (exit code 0 once the index is whole) or
`wiki.build_index()` (it returns once the index is whole; `OSError` when the file cannot be written); from then on no search is
partial. It is the same build, so it waits for one already
running in another process and goes on from what a stopped one wrote. With an embedder it also embeds the notes that have no
vector yet, last, so that the first search embeds its query alone; without one it embeds nothing. A search still embeds the notes
written since. When the embedder fails, the indexes are done all the same and `build_index()` raises `ModelError` (the command
says the vectors were not made and exits with 1); the searches make them. While the embedder does not answer, a search finds the notes by
their words alone and says so: `Hits.words_alone`, `message` in `Answer`, over HTTP and in the MCP tools, and a line in the `warnings` of
`status`. It is asked again after a minute, and the notes written meanwhile get their vectors then. A damaged file of vectors is put aside and made again.

### Asking several wikis

Wikis are separate and there is no search across them. To ask several, ask each and compose the answers yourself:

```python
from pathlib import Path
from llmw2 import Wiki, WikiConfig

bundles = {"north": Path("wiki-north"), "south": Path("wiki-south")}
question = "What is the refund policy?"

answers = {}
for name, bundle in bundles.items():
    with Wiki(WikiConfig(bundle=bundle)) as wiki:
        answers[name] = wiki.ask(question)

# Show them side by side, each with its own citations
for name, a in answers.items():
    print(f"## {name}\n{a.text}\ncited: {a.citations}\n")

# Or compose one answer with your own LLM, keeping the wiki of each citation
context = "\n\n".join(f"[{name}] {a.text}" for name, a in answers.items())
```

Citations are note paths inside one bundle, so keep the wiki's name next to them. Limits: no common ranking
between wikis, no permission model between them (whoever can open a bundle can ask it), and `where` filters on
`fields` inside one wiki and is not an access control. To give an MCP client several wikis, see
[More than one wiki](../wiki/memory.md#more-than-one-wiki).

## Your own top-level areas

By default the librarian lays out the top-level folders itself. To give your own, make them with `create_folder`
before the first sync. The description is required: the classifier routes by it.

```python
for name, description in [("finance", "Budgets, invoices and forecasts."), ("people", "Hiring, contracts and reviews.")]:
    if wiki.tree().find(f"/{name}") is None:      # idempotent: run it at every start
        wiki.create_folder("/", name, description)
```

Folders made by hand count in `max_top_folders`. Set it to the number of your areas and the wiki is closed: no top-level
folder is opened, the plan is told the areas are fixed, and a note whose route would open one goes to the area the
classifier finds likeliest. A higher value leaves it open to as many more. `delete_folder` deletes the notes in the
folder too. For different permissions per area, keep one wiki per domain.

### Managing the areas

The wiki never opens or proposes an area by itself: proposals come from you, and `deviations` (the notes the limit sent to
the likeliest area) helps you compose them.

```python
proposal = wiki.propose_area("suppliers", "Who we buy from: contracts and prices.", ["finance/acme-terms.md", note_id])
wiki.proposals()                      # the open ones; proposals("confirmed") and proposals(None) for the rest
wiki.confirm_proposal(proposal.id)    # (proposal, paths of the notes moved); or wiki.dismiss_proposal(proposal.id)
wiki.rename_root("/finance", "money")
wiki.merge_roots("/legal", "/contracts")
```

- `propose_area(label, description, notes)` validates and queues a `Proposal` (`id`, `label`, `description`, `notes`: stable
  note ids, `origin`: `"user"`, `created`, `status`). Notes are given by id or by path. The queue is the file
  `.llmw2/proposals.json` of the wiki: it survives between syncs and reopening, and `clear()` empties it. Nothing moves.
- `confirm_proposal(id, *, over_limit=False)` creates the root, counted in `max_top_folders`: `InputError` when the wiki
  already has that many, unless `over_limit`. It moves only the proposed notes still in the wiki, writing `moved_from` (the
  folder they came from) in their frontmatter and dropping their `overflow` mark. No rebuild, no other note touched,
  one "Confirmed area" line in `log.md`. `propose_area` writes a "Proposed area" line and `dismiss_proposal(id)` closes a proposal with a "Dismissed proposal" line, changing nothing else.
- `create_area(name, description, *, over_limit=False)` is `create_folder("/", ...)` refused over the limit.
- `rename_root(path, new_name)` renames a top-level folder with its notes; `merge_roots(source, target)` moves every note
  of one root into another (subfolders keep their structure, one both have is merged), each note with `moved_from`, and
  deletes the source. Links to and from the notes follow, descriptions stay, one `log.md` line each.

The same operations are in the CLI (`llmwiki2 proposals`, `proposals add LABEL --description … NOTE…`, `proposals confirm ID
[--over-limit]`, `proposals dismiss ID`, `rename-root`, `merge-roots`), the HTTP API (`GET/POST /proposals`,
`POST /proposals/{id}/confirm` and `/dismiss`, `POST /areas`, `POST /folder/rename`, `POST /folder/merge`), the page's **Areas** section
(no proposing from the page) and the memory's tools.

### Keeping areas apart

Three settings and one folder property keep a wiki's areas (its top-level folders) from mixing.

- `link_scope="root"` keeps the See-also links code adds inside one top-level folder. The candidates of `relate` (the notes of
  the folders routing visited, and those that share rare values with the new note) are the notes of its own area; when a
  note changes area (`move_note`, a folder moved or merged, `merge_roots`, `confirm_proposal`) the entries that no longer
  fit are removed from both notes, and from any note that linked to it alone. Links between notes that did not move are
  left as they are. To reorganize, move the notes with `move_notes([(note, folder), ...])`: the entries are judged once,
  after all the moves, so two linked notes that end in the same area stay linked; moved one by one with `move_note`, the
  first move already cuts the link to a note that has not moved yet. The default `wiki` is the behaviour before the setting.
  `link_scope="folder"` is narrower: links only between notes of the same folder, for a wiki whose subfolders must not
  point at each other (one per client, one per case); a note moved to another folder, in its area or not, loses its entries.
- A folder can be closed to automatic filing: `create_folder(..., routable=False)` or `set_routable(path, False)`. It is
  kept as a hidden file, `.closed`, in the folder, so it follows the folder when it is renamed or moved and the OKF layout
  is unchanged. A closed folder, and the folders below it, are no option of the routing (CROW's and classic), are not shown to
  `plan` nor joined by `plan_groups`, give no notes to merge into, and their notes are not proposed by `audit_routes`. A new
  folder never takes the name of a closed sibling (the librarian adds a number). With `link_scope="root"`, a closed area
  gives and gets no automatic link. A person or the code can still file there: `move_note` works, and so does an
  `overflow_folder` that names it. If every top-level folder is closed and none can be opened, the ingest stops with a
  `StepError` that says so.
- `overflow_folder` names where a note goes when routing cannot open a top-level folder because the limit is reached. It is
  marked like any deviated note (`overflow: {declared: 1.0, at}` in its frontmatter, a "Deviated note" line in `log.md`,
  `declared` in the entries of `BatchReport.deviations`), and no classifier call is made to choose it. Together with a
  closed folder it gives the notes the wiki is unsure of a place of their own, which a person then empties with `move_note` or
  `propose_area`.

### Sections a note leaves out

A note written from a source (created, merged or revised) is compared with it in code, with no model call. The Markdown
headings of the source (lines from `#` to `###`, code blocks left out) are looked up in the body of the note: a heading none of
whose words of four letters or more is in the body is omitted. When there are any, the note's frontmatter has
`omitted: [heading, ...]`, the texts of the headings in the order of the source, at most 20; when there are none, the field
is absent. A heading with no word of four letters is not judged. Words are compared whole and without case, so the field
is a hint, not proof: a section summarized under other words is listed. A merge keeps the headings that earlier sources left
out and the merged note still leaves out; a revision starts again from the new source. The field changes neither the body nor
its hash, and an app can show it ("sections not in this note") or open the source at those headings.

### Update arcs

In CROW with a classifier, a document filed may amend, replace or withdraw the document of an earlier note. Code picks the notes it
may change, at most 10 (those whose sources it names, then those that share rare values with it), and CROW's `match` asks about
each in its own request: two questions a candidate. A server that takes fewer questions in a request than it then holds (64 for the
local classifier, 16 for some hosted ones) gets them in more requests, each with the document's state (the classifier keeps the limit
a refusal names and sends no request over it again): with many candidates the match of a document takes more classifier requests and
tokens than without them. The frontmatter of the notes keeps the answers
above 0.6:

- `changes: [{note, type, title, on}]` on the note of the later document, `changed_by: [{note, type, title, on}]` on the earlier
  one; `type` is `amends`, `replaces` or `withdraws`, `on` the day of the later document;
- `changed_by` with the note itself, `of` and `of_title` when the later document was merged into the note of the earlier one;
- `checked_on`: the day of the latest document recorded that names the note's sources, was checked against it and does not change it, written
  only in a wiki that has an arc, only when it is later than the day the note has, and only by a document that names the sources of at
  most 3 notes (a candidate found by rare values alone is not rewritten; a document that names more is about them, not a later
  version of them).

The keys are optional: a note without them reads as before, and a wiki without an arc is never rewritten. Moving a note keeps the
arcs that name it pointing at it; deleting one drops them. The answer reads the notes of the later documents after the notes they
changed, in the room the notes have (a note left out of it is not read, nor cited), and each note with arcs with a status line after
its summary ("Status: superseded: …", "Changes: …", or, with `checked_on` alone, which later documents were checked and that none
was found to change it); the line is in the
answer's prompt only, never in `Note.full_text` nor in what the ingestion reads.

A note that a later one replaces or withdraws is "superseded", and `in_force=True` leaves it out, also when a document merged into it had
changed it before. It is "partly superseded" when the document that replaced its text was merged into it, or was merged after the note was
replaced: it then holds newer text too.

The classifier can be wrong, and a note marked superseded by mistake misleads whoever reads it. The page shows the state in the catalogue, among
the notes a search found and on the note, where a person takes a wrong arc off with **Not so**; in code, `wiki.set_arc(path, later, False)`
(`of`, the raw copy of the earlier document, for an arc inside one note). The entry stays in both notes with `type: removed` and `was`, its
type before: every reader leaves it out, and the arc is not written again when a new version of the later document is filed into the same note,
even if that version does replace the earlier one. **Put back** on the page, or `set_arc(path, later, True)`, undoes it. A `rebuild` makes the
notes anew and asks the classifier again.

Arcs can also be written by hand, like any key of the frontmatter. To make an earlier note the one that counts over a later
one (a signed version and a later draft, say), take the automatic arc out of both notes first (`changes` on the later note,
`changed_by` on the earlier one), then write the reverse: `changed_by` on the draft, `changes` on the signed note. A note whose
`changed_by` still holds a `replaces` or `withdraws` entry reads as superseded, so leaving the automatic arc in marks both notes
superseded.

### Hiding data in derived texts

`Wiki(cfg, redact=fn)` takes a function from text to text of yours (a pattern matcher, a list of names, a model). The wiki
passes through it the texts it derives from a document and repeats outside the note's body, before they are written: the
note's title and summary (so also its file name, its lines in `index.md`, its entries in the See-also lists of other notes and
the lines of `log.md`), and the names and descriptions of the folders a plan, a split or a new subfolder makes. The body of a
note is never passed to it, nor the text a person gives (`create_folder`, `describe_folder`, `propose_area`), nor the
document's own title kept in `sources`. A title the function empties becomes "Untitled". A function that raises stops the
filing. Notes written before it was given are not changed. Without it, nothing changes.

## Upgrading: removed settings

`crow.tau_fold`, `crow.tau_ret` and `crow.retrieval_beam` (`OKF_TAU_FOLD`, `OKF_TAU_RET`, `OKF_RETRIEVAL_BEAM`, and
`crow_tau_fold` and the like in a settings file) no longer exist: `ask` finds its notes with the search and `crow.rerank`
and `crow.k` tune the rest. `source_chars` no longer exists either: `llm.read_chars`
(`OKF_LLM_READ_CHARS`) sets the characters one prompt may hold. In the environment, a settings file or a mapping they are
ignored with one `DeprecationWarning`, so an old setup keeps starting; delete them. Code that reads them from the
configuration (`cfg.source_chars`, `cfg.crow.tau_fold`) raises `AttributeError`. The full list of changes is in the [CHANGELOG](../../CHANGELOG.md).

## Compatibility

From 1.0.0 llmw2 follows [semantic versioning](https://semver.org). Covered, so that a change to it needs a new major version:

- the names in `llmw2.__all__`, and their documented methods, arguments, fields and results;
- the `Steps` API and its ten signatures ([steps.md](steps.md));
- the `WikiConfig` fields, their `OKF_*` variables and the keys of the settings file;
- the command line's commands, options and exit codes, the HTTP endpoints and their JSON, the MCP tools and their arguments;
- the layout of a wiki on disk: notes, frontmatter keys, `index.md`, the kinds of line in `log.md`, `raw/`,
  `.llmw2/proposals.json` and the sync cursors.

Not covered, and free to change in a minor release:

- the text of the prompts (their names and placeholders are covered, since `OKF_PROMPTS_DIR` overrides depend on them);
- the default and suggested models and the provider presets (a model can be retired by its provider: the defaults then change);
- the CROW thresholds, their presets and the caps on candidates;
- which notes a step chooses and what a model writes;
- decision names and trace texts, and the wording of the lines of `log.md`;
- the cache files under `.llmw2/cache/` (deleting them is always safe);
- the files under `.llmw2/journal/`: the undo log of the write in progress, which the next process to open the wiki uses to put it back as it was if the writer died, and the paths that restore left alone (`check` reports them); a `.gitignore` there keeps them out of git;
- every module, class, function or attribute that `llmw2` does not export and these guides do not name: `WikiStore`
  (`wiki.store`), the modules under `llmw2.agents`, `llmw2.bundle` and `llmw2.models` (import their types from `llmw2`),
  except the step functions of `llmw2.agents.steps_classic` and `llmw2.agents.steps_crow` that [steps.md](steps.md) names
  for writing a step set: their names and signatures are covered.

Paths follow the kind of thing they name: a note is `finance/alpha.md`, a folder `/finance`, a raw copy `/raw/...`.

A deprecated name keeps working for at least one minor release, with a `DeprecationWarning`, and is removed only in the next
major version. A setting that is removed is ignored with a warning, never an error.

## Filing many documents

```python
from llmw2 import Item

report = wiki.ingest_many(
    [Item("minutes.pdf", data=pdf_bytes), Item("notes.md", text="…"), Item("big.pdf", fetch=lambda: download("big.pdf"))],
    concurrency=4,                                            # default: cfg.concurrency
    on_result=lambda item, result: print(item.filename, result),
)
for item, result in report.results:
    print(item.filename, result if isinstance(result, Exception) else result.action)
print(report.not_done, report.stopped)
```

An `Item` is a `filename` (it decides the file type and gives the title), the content in **exactly one** of
`text`, `data` (bytes) or `fetch` (a function returning the bytes, called on a worker thread), and optionally
`origin`, `resource` and `fields` as in `ingest_file`. Anything else raises `InputError` when the item is made.

The batch is put in order: oldest `origin.modified` first (items without one last), then `filename`. Up to
`concurrency` documents are prepared at once: fetch, extract, the check for "unchanged" and `summarize`. They
are filed one by one, in that order, each on the tree as the previous one left it, so with `concurrency=1` the
result is the same as calling `ingest_file` for each in turn. Which steps run in parallel is in
[steps.md](steps.md#what-runs-where).

`BatchReport`:

- `results`: `(item, result)` in the order they were filed. `result` is an `IngestResult`, an `InputError` for
  a document that cannot be read, or a `ReplyInvalid` for one whose model replies stayed unusable after the retry
  (the batch goes on; two `ReplyInvalid` in a row stop it, as the model's fault).
- `not_done`: the items that were not filed because the batch stopped.
- `stopped`: why it stopped, `None` if it did not.
- `deviations`: the notes the limit on top-level folders sent to the likeliest existing one instead of a new one, each
  `{"note", "root", "p_none", "p_root"}` (the probabilities are `None` when the folder's words chose, not the
  classifier). `to_dict()` carries them as `deviated` (the count) and `deviations`, only when there are any. The same note has `overflow:
  {p_none, p_root, at}` in its frontmatter, `IngestResult.overflow` has the probabilities, and `log.md` has a "Deviated
  note" line for it: no note is filed in another folder than the one routed to without one of these.

A failure that is not the document's (a model that keeps failing, a `StepError`) stops the batch: nothing new is
started, the documents already being prepared finish, those before the failed one are filed, and the rest are in
`not_done`. A failure while filing stops it at once, and the item that failed is in `not_done` too. Running the
same batch again files what is left (an item with an `origin` that was filed is `"unchanged"`).
`on_result(item, result)` is called after each item is filed or fails.

## Taking in notes that exist already

A folder whose Markdown files are notes already (an Obsidian vault, another OKF wiki) needs no writer: `import_notes` takes them as
they are, with their folders, links, properties and days, and calls no model. The folder is only read. While the wiki has imported
notes, `rebuild` refuses to run, since a model would write them again; `imported=True` (`--imported`) makes it go on: see [Rebuild](#rebuild).

```python
from pathlib import Path
from llmw2 import import_notes

report = import_notes(wiki, Path("~/Documents/Vault").expanduser())   # or into="/people/anna", external=True, routable=True
print(report.created, report.links, report.broken_links, report.errors)
```

On the command line it is `llmwiki2 sync FOLDER --as-notes` (`--into /folder`, `--external`, `--open`), over MCP `sync_folder(folder,
as_notes=true)`.

**Where they go.** In one folder of the wiki, `into` or a new one with the name of the folder. It is closed to automatic filing, unless
`routable=True`, or `into` is a folder that is open: then later documents are filed there too, each in a note of its own. No document is
ever merged into an imported note or revises it: its text stays as somebody wrote it. A later document that amends or relates to one of
them can still add an update arc or a See also entry to the note here, never to the file in the folder: they are what tells
`ask` which of the two is in force. Moving notes, merging areas and the split of an open folder that grew change where the note is and its
links, not what it says.

**What becomes what.**

| in the folder | in the wiki |
|---|---|
| `[[Note]]`, `[[Note\|text]]`, `[[Note#Heading]]`, `[[Note#^block]]`, `![[Note]]`, `[text](A%20note.md)`, a link by an alias | a Markdown link to that note. Of more notes with the name, first the one in the same folder or below, then the one with the shortest path (counted in `ambiguous_links`) |
| a link to no note | left as written, and counted in `broken_links`; a Markdown one gets a space, `[text] (gone.md)`, and is text |
| a link or an embed of an image, a PDF, a canvas | left as written, and counted in `attachments` |
| `title`, `description`, `tags` and `#tags` in the text | the title (else the file's name), the summary (else the start of the first paragraph), the tags |
| every other property | `fields`, as text: `where={"status": "open"}` finds it |
| `date`, or a file name that starts with a day (`2026-05-08`) | the day of the note, shown by `search` |
| properties that cannot be read | text at the start of the note, counted in `broken_properties` |
| code, callouts, queries, block marks | the same text |
| the whole file | its raw copy, properties included |

Import another wiki whole, from its root: a part of it has no such `index.md`, and its own index files are taken as notes, with no
external mark. A folder whose `index.md` has `okf_version` is read as an OKF wiki: the descriptions of its folders, the raw copies
its notes cite and their update arcs come too. Its `log.md`, its archive, its raw copies no note cites and its cursors do not.

**What is lost.** Images, PDFs, canvases and other files are not copied (counted in `skipped`), so an image is no
longer shown. An embedded note becomes a link to it. A query block (Dataview) is text and is not run. A link inside a
property stays text, and a search by words does not read the properties, aliases included (`where` does). The titles
of Markdown links and the ids of the notes of another wiki are not kept (an id goes under `fields`). Windows line ends
become `\n`. A code block made by indentation alone is not recognised, and a link in it is rewritten. Hidden files and
folders (`.obsidian`, `.trash`) and symbolic links are not looked at.

**Again.** The same call brings what changed: a file changed is written again in its note, which keeps its place, its id and its earlier
version in the archive; a file renamed keeps its note; a file deleted leaves its note, counted in `removed`. A note changed here (its
text, title, summary, tags or fields) is not written over: when its file changes too, it is listed in `errors` and left as it is. With nothing changed, nothing
is written. A search does not look at the folder: import it again to see what changed there.

**Whose words.** Without `external=True` the notes are taken for the user's own, as `sync` takes a folder. Give it for
a folder somebody else wrote: every note is then marked external, also at the next imports without the flag (see [Agent memory from
Python](#agent-memory-from-python)), signs nothing and carries no day still to come, and the folders are not described
with that wiki's words. What a file says of itself never counts for more: `verified`, `status`, `generated` or
`external: false` go under `fields` and give the note nothing, an `id` is not taken over, and an update arc holds only
between notes of the same folder. No note that was in the wiki before is changed.

Everything is written in one transaction, so an import that fails or is killed leaves the wiki as it was. While it runs, a minute or two
for 2,000 notes, the other writers wait.

## Keeping a wiki in step with a source

`sync` files the changes a connector reports and remembers where it stopped, so
the next run only sees what changed:

```python
from pathlib import Path
from llmw2 import LocalFolderSource, sync

report = sync(wiki, LocalFolderSource(Path("~/OneDrive")), concurrency=4)   # default: cfg.concurrency
print(report.to_dict())   # created, merged, unchanged, removed, skipped, errors, stopped
```

`LocalFolderSource` reads every file of a type the wiki reads under a folder (Office's `~$` lock files excepted), and leaves out:

- what the `.gitignore` files of the folder and of its subfolders leave out, by git's rules. A `.gitignore` above the folder, git's
  global one and `.git/info/exclude` are not read, and git is never run: for a subfolder of a repository, give what is missing yourself;
- `node_modules`, Python environments (`pyvenv.cfg`), caches marked by a `CACHEDIR.TAG`, `package-lock.json` and
  `npm-shrinkwrap.json`. No other name counts: `vendor` or `build` may be folders of documents;
- what a `.llmwikiignore` in the folder, or in a subfolder, leaves out, in the lines of a `.gitignore`: `data/` leaves a folder out. It
  holds for every sync, whoever starts it, `--as-notes` too. For a folder you cannot write in, give the same lines in Python:
  `LocalFolderSource(folder, exclude=["data/"])`.

A `.llmwikiignore` also takes back what the `.gitignore` files hide, as its lines come after all of theirs: `!private/**` takes back all
that is in `private`, and `!private/docs/` only that folder, even when `private/` is left out whole (git alone would not). A line that
does not say the path, such as `!README.md`, takes back nothing inside a folder left out. `ignore=False` (`--no-ignore`) reads all that
`.gitignore` hides, and what the second point leaves out, which nothing else takes back.

A file the wiki already holds is never left out: it is still followed, and its note never goes because a rule changed; `purge` it to stop.
When it is gone from where the rules leave files out, or a file left out has its name, or its time and size, it is only marked as removed,
also with `purge_removed`: a text too many rather than a note lost. So a `docs/README.md` or an `index.md` you deleted stays when an
`out/README.md` or another `index.md` is left out: `report.warnings` says that its text is still in the wiki, why, and the `purge` command
that deletes it. A new file at the path of one marked as removed is new, and left out like any other.
Limit: a file taken from a folder not left out, or whose own folder changed its name too, that is both renamed and edited between two
syncs counts as deleted, and `purge_removed` purges it.
`report.passed_over` says how many files were left out and why (`gitignore`, `dependencies`, `exclude` for `.llmwikiignore`), those of a
type the wiki does not read by suffix (`types`), the first `notes` among what `.gitignore` hides, and how many are `followed` all the
same. Look before paying: `llmwiki2 sync FOLDER --estimate` counts the documents by folder, and no `.gitignore` leaves out test data
kept in git. With `--as-notes` only `.llmwikiignore` counts.

For a repository of code, keep in the wiki its documents, the decisions and the reasons behind them, not summaries of the code: an agent
that can search the files finds what the code says there, and a summary grows old.

A file moved or renamed with the same text costs no model call, other than what an `extract` step of your own makes: its note stays, with
the new path. A copy, or a file edited too, is
filed as new (where the rules leave files out it is not filed, and the note stays, marked). So is a renamed
spreadsheet, also with the same sheets: its sheets are paid for again. Renamed where the rules leave files out, it stays marked as
removed and is no longer followed.

A changed file is known by its time and size. One replaced by another of the same time and size, as from an archive that fixes the dates,
is not seen, and the report does not say it: save it again or `touch` it, and the next sync reads it.

Of the raw copies, a sync reads those written since the one before, to know which files that the rules leave out the wiki already holds.
One you put in `raw/` by hand with an older time, as `cp -p` or `rsync -a` do, is seen only when a file taken before is no longer
listed: `touch` it to have it read.

A
connector for anything else is any object with:

- `name` and `account` (strings: they identify the source in origin keys and in the cursor file);
- `changes(cursor: str | None) -> ChangeBatch`, what changed since the cursor (`None`: everything);
- `fetch(change: Change) -> bytes`, the content of an item.

A `Change` is `kind` (`"upsert"` or `"remove"`), `origin`, `filename` and, if you give them, `fields` (the document's, passed on
by `sync`). `LocalFolderSource(folder, fields=lambda rel: {"team": rel.parts[0]})` sets them from each file's path relative
to the folder. A removal with `held` (why, in a few words) is only marked, also with `purge_removed`. A
`ChangeBatch` is `changes`, `cursor` (opaque: you get it back next time) and
`more` (`True` to be asked again at once). The cursor is kept in
`.llmw2/sync/` inside the wiki. See `examples/sync_connector.py`.

A connector with thousands of items should page: return a page of changes with `more=True` and, as its `cursor`, the
state after that page. `sync` saves the cursor after each page it files, so a run that stops resumes at the first page
not finished and does at most one page again. `LocalFolderSource` does this with pages of 200 changes: its cursor is the
listing with the pages handed over applied, and asked from it, it gives the next page. A cursor saved by an earlier
version still reads. A page given twice in a row with `more=True` stops the sync, and `report.stopped` names the source:
asking again would never end.

**From a service's delta API.** Most services (Microsoft Graph, Google Drive, Dropbox) offer a delta or changes call
that returns what changed since a token, in pages. That maps straight onto `changes`:
- the `cursor` is the service's own delta token, as a string: `changes(None)` starts the listing, `changes(token)` asks
  for what changed since it;
- each page the service returns is one `ChangeBatch`, whose `cursor` is the token to continue from and whose `more` is
  `True` while the service says there are more pages;
- an item that is new or edited is `Change("upsert", Origin(name, account, item_id, version=...), filename)`, and an
  item the service reports as deleted is `Change("remove", Origin(name, account, item_id), filename)`;
- `fetch(change)` downloads the bytes of one item, and `fields` carries what you want filterable on the document.

`examples/sync_connector.py` is this in full over an in-memory drive (it keeps its own state as the cursor instead of a
token); it needs no key.

**Folders synced by a desktop client.** OneDrive, SharePoint (through OneDrive), Google Drive and Dropbox keep a copy
of their files in an ordinary folder on your computer, and `LocalFolderSource` over that folder already works. That is
the source, though, and not the wiki: do not put the wiki's own bundle in such a folder while a batch writes (the
client can change or round the files' times the batch follows). The source can be there; the bundle should not.

**Why there are no ready connectors for those services.** Each needs an OAuth app, an account or tenant to test with, and
upkeep as the service changes, so they are left to whoever runs them; the protocol above is what to implement.

An `Origin(source, account, id, link=None, version=None, modified=None)` says
where an original lives. Its `key` (`"source:account:id"`) ties together the
raw copies, the notes and the original. `wiki.origin(key)` gives an
`OriginRecord` (the latest raw copy a note cites, its hash and version, and the
notes), or `None`. `wiki.mark_removed(key)` records that the original is gone
at its source: the raw copy is marked and its notes stay. `sync(..., purge_removed=True)`
(`llmwiki2 sync --purge-removed`) purges those documents instead (see Purge).

Each page of changes is filed as one `ingest_many` batch: the last change of
each origin counts, removals go first, and an item whose `version` is already
filed is not fetched. An item that cannot be read (a type that is not
supported, a scanned PDF) goes into `report.errors` and the sync goes on. A
document whose model replies stayed unusable goes into `report.errors` too and
the rest of its page is filed; then the sync stops at the end of that page
(`report.stopped` says so) without saving its cursor, so the next run retries
that document alone. Any other model failure stops it: `sync` returns the report so far with `report.stopped`
set (`llmwiki2 sync` prints it and exits with 2), the cursor stays at the last
finished page, and the next run resumes there without paying again for what was
filed. A missing classifier key raises `ConfigError`; a missing key of the writing model is a `ModelError`, and stops the sync like
any other model failure. The same stop is how `max_cost` ends a sync.

`SyncReport` has the same `deviations` (and `deviated` in `to_dict()`, when there are any), and `warnings`: (path, reason) of the
folders the source passed over and of the documents marked and not purged, in `to_dict()` only when there are any.

### Capping and estimating a sync

`sync(wiki, connector, max_cost=5.0)` (`llmwiki2 sync FOLDER --max-cost 5`) caps what one sync spends, in dollars and in
the cost the provider reports (OpenRouter and OrcaRouter do; Ollama reports none, so a cap never stops a local model). Before every
request to a model, the writer's and the classifier's, retries included, the tracker compares the spending of the sync
with the cap, and once it is reached the request is not sent: `SpendingCap` (a `WikiError`, not a `ModelError`, so no
fallback of a step takes it for a failing model) stops the sync. The report comes back with `stopped` saying "spending
cap", the cursor stays at the last page finished, and a later run (with or without a cap) resumes there without paying
again for what was filed. An answer served from the classifier's cache costs nothing and is never blocked. Without
`max_cost` nothing is checked. The same works for any block of calls: `with wiki.tracker.limit(5.0): ...`. A cap counts and stops only the calls
made inside its block (in its thread and the lanes a batch starts), so other work on the same wiki, such as the
server's answers, is neither counted nor stopped. `wiki.tracker.spent()` is the cost so far.

A document is never filed half way: the cap is not checked while one is being filed (its route, match, links, split), and
it is checked before the next one starts. A document still being prepared (summarized) or a window being planned when the
cap is reached is not filed, and the next run does it again. So the cap is passed by at most the calls in flight in the
`concurrency` lanes plus the calls of the filing of one document (a document being filed is finished, its split included).
A sync takes back, when it ends, the folders its plans made that are still empty (a folder with a note, or one that was there
before, stays): after a stop the next run plans on the tree it would have found had this one never run; `log.md` has a "Removed
folder" line for each. A page of changes is read and planned whole before its first document is filed, so a cap under that
cost files nothing, and each run would pay it again: `stopped` then says "nothing was filed" and what reading and planning
the page cost so far. In the measures, planning a page of 150 documents cost about as much as filing 20 to 25 documents, an
order of magnitude and not a price: give the first sync a cap of at least that many documents' worth, plus what filing the
page costs; after it, `estimate` gives the cost per document.

Every sync, finished or stopped, adds a line to `.llmw2/sync/history.jsonl` of the wiki (one file for the wiki, not for a
connector): the documents it filed (created and merged) and what it spent. `estimate(wiki, connector)`
(`llmwiki2 sync FOLDER --estimate`) lists the connector's changes from the saved cursor without fetching or filing
anything, and returns `{"documents": n, "est_cost": ..., "basis": ...}`: `n` is the documents a sync would file (the ones
already filed at their version do not count), and `est_cost` is `n` times the mean cost per document of the history, or
`None` with `basis` "no history" before the first sync: cap the first one with `max_cost`. The estimate tends to be too low,
more so as the wiki grows (the first sync costs less per document than the ones after it): in the measures the ratio of
the estimate to the real cost went from about 0.7 to 1.3, up to about a third under. Set `--max-cost` to about 1.5 times
the estimate, not to the estimate. Each sync's cost in the history is that of the sync's own calls, not of other work on
the same tracker.

### The classifier's answer cache

With `classifier.cache` on (`OKF_CLASSIFIER_CACHE=true`; off by default), the classifier keeps every answer in
`.llmw2/cache/classifier.sqlite` of the bundle, under the sha256 of the request: the classifier's address and model,
the state and the questions. Only hashes and answers are stored, never the text of a document or an error, and a
request that was answered before costs no call. The report counts those answers as `served` in the classifier's usage
(`wiki.tracker.snapshot()`, and `by_op`), not as calls, with no tokens and no cost. The file is SQLite in WAL mode:
threads and processes of one machine share it. `wiki.clear()` deletes it; `rebuild` keeps it, since a rebuild is what
reuses it.

The cache pays when the same questions come back: a rebuild on the same folders, a sync resumed after a stop (the
documents already prepared), and an audit repeated on the same notes. It freezes the classifier's answers, so a second
rebuild takes the decisions of the first, without the service's own variation. It does not pay on a sync of new
documents: each one is a state never asked before, so every request goes out. Nothing expires; delete the file to
start over.

The backend is any object with two methods, so a store shared by several machines can stand in for the file. Give the
classifier your own when you build the wiki:

```python
import json

import redis
from llmw2 import LLM, Classifier, UsageTracker, Wiki, WikiConfig

class RedisCache:                       # get(key) -> answers or None; put(key, answers)
    def __init__(self, url: str) -> None:
        self.db = redis.Redis.from_url(url)

    def get(self, key: str):
        value = self.db.get(f"clf:{key}")
        return json.loads(value) if value else None

    def put(self, key: str, answers) -> None:
        self.db.set(f"clf:{key}", json.dumps(answers))

cfg = WikiConfig(bundle="wiki")
tracker = UsageTracker()
wiki = Wiki(cfg, classifier=Classifier(cfg.classifier, tracker, cache=RedisCache("redis://localhost")),
            llm=LLM(cfg.llm, tracker))
```

The library ships no Redis code and no dependency on it.

### Rebuild

`wiki.rebuild(items)` files documents again on the folders the wiki has. Every note, archived version and sync cursor
is deleted (of a synced folder's cursor the names of its files stay, with their times and sizes); the folders stay with their descriptions. No `plan` is made, and the folders are fixed: no folder is created
or split, a score under `tau_path` files the note in the best path's folder without asking the model where, and a note that
would open a top-level folder goes to the likeliest existing one (listed in `deviations`), or opens it when none is open to filing, also over `max_top_folders`. It cannot be undone; a rebuild
that stops (`report.stopped`) leaves the notes filed so far, and running it again starts over.

Give it the documents themselves, or `wiki.raw_items()` to use the wiki's own raw copies.

- With `raw_items()` the raw copy of a text stays and its new note cites it, so a rebuild that stops, or is killed, loses no
  text. The texts are filed in the order they had arrived, so what was said later still has the last word, and a text filed
  again is neither merged into a note that holds a later one nor marked as replacing it. Of the copies `raw_items()` read,
  those not among the items go (older versions of a document, a text said twice, an item you took out). A text that arrived
  after that read is filed too; one forgotten meanwhile is not, and the report says so. A copy that cannot be read stays,
  and the report names it.
- With documents of your own (a folder, or the items of another wiki) every raw copy is deleted and new ones are saved:
  what is only in the wiki is lost. When a rebuild from a folder stops, run it again from the same folder: it still takes the files that the
  wiki held and `.gitignore` hides now, except those you purged or whose notes you deleted since. The files that the folder
  lists are all filed again, also when you deleted their notes.

Notes taken in with `import_notes` would be written again by the model from their raw copies, with other words, folders, links and
properties, outside the folder of the import, and what was changed in them here would be lost. A note that came with its sources is
written again from those: the words that were only in the note are lost. So `rebuild` raises `InputError` when the
wiki has some, says how many and touches nothing; `imported=True` (`--imported`) goes on. After it, importing the folder again asks for
`into` and makes every note a second time. When some are external, it can only be done from the wiki's own copies: in a folder nothing says that their
words are not the user's. Over MCP it always refuses.

A note with no raw copy (written by hand) cannot be made again. Without `--yes`, the command says how many
there are and, for a folder, how many of the wiki's texts are not in it. With no document to file again (no item, or a
wiki that has no raw copy) `rebuild` deletes nothing, and `report.stopped` says so. A document that was external before the rebuild stays
external, also when it is given again as a file with no `external`: it is known by its origin or by its text. The documents
keep their origins, and the mark of those gone at their source, so a `sync` of the same folder after a rebuild that finished files
nothing again. It marks as removed the files
gone since the last sync before the rebuild, and only marks them, also with `purge_removed`: `report.warnings` names those to `purge`
yourself. Of a file whose text a stopped rebuild had not filed yet that `sync` says
nothing: only its raw copy, if it is still there, is marked. This holds for `LocalFolderSource`; the cursor of a connector of your own is deleted, so what is gone at its source around a
rebuild is not found.
`llmwiki2 rebuild [folder] --yes` does it from the terminal.

### Purge

`wiki.purge(key)` takes a document out of the wiki for good, with everything written from it, and returns a `Purged`
report (`None` if no raw copy has the key). It deletes the document's raw copies (a spreadsheet's sheets, `<key>#<sheet>`,
with it), their archived versions and every note that cites one of them. A note fused from several documents is deleted
whole, and the other documents it held are filed again from their own raw copies, the way `rebuild` files them (no plan, on
the folders there are, none made or split; the raw copies stay). The links to the deleted notes go from the other notes (as in `delete_note`)
and from their archived versions, with the title and the summary a See-also entry holds,
index.md is written again, and the lines of log.md that name a deleted note or raw copy keep their verb and author and say
`[purged]` in place of the title, path and link. One `Purged` line is added, with the author and without the document's
title (a short hash of the key stands for it). `wiki.check()` is empty afterwards. The journal is cleaned just
after the call: an empty `check()` does not show that the text is gone from it, `Purged.pending` and `status()` do. `dry_run=True` only reports what would go.

A folder that filing the document made (its name and description were written from it) goes too, with its entry in the index of
its parent and the lines of log.md that name it, once no note is left in it or below it: `Purged.folders` lists them, in a dry
run as in the real one, and the other documents of a fused note are then filed again on the folders that remain. The folder is
removed in the same step as the notes, so a crash undoes both or finishes both. Files a file manager leaves (`.DS_Store`,
`Thumbs.db`, `desktop.ini`, `._*`) do not keep it. Filing marks the folder it makes with a hidden `.filed` file that holds a hash of
the folder's path and description, no word of them. A folder stays when a person made it (`create_folder`, `create_area`; also the
folders a plan or a split makes), when a person described, renamed, moved, closed, reopened or merged into it, or edited its line in
the parent's index.md (the hash no longer fits), when it holds a note of another document or any file that is not a note, and when
an earlier version made it: the wiki did not record who made a folder then, so none of them is removed. A note a person moved away
leaves the folder behind, empty.

The text never waits on a folder. If the system will not delete one (another program holds it open, its read-only mark stays),
the purge still commits: the files in it are deleted, its entries in the index and the log are gone, and the empty folder is
named in `Purged.left`. Its name may be words of the document: delete it by hand, at once, as the wiki lists it again like any
empty folder when it files another document. What stays may still carry words of the
document: the description of a folder that holds other notes, and the name and description of a folder made by an earlier version.
`Purged.described` lists the folders that held a deleted note and stay: replace their descriptions with `describe_folder`.
`llmwiki2 purge KEY` prints the folders it deleted (or, without `--yes`, would delete), those that stay with a description that may
come from the document, with the command that changes it (`llmwiki2 describe`), and those it could not remove.

While a program holds a file of the wiki, or an interrupted write cannot be undone yet, the purge is kept, not refused: `remember`'s
entries are forgotten at once, the files go in the background later, and `Purged.held` says what it waits for and what to do. The
same document given again before they are gone is refused (`NoteChanged`; the next `sync` files it), as it would go with them. The same text
under another name or origin is another document, as after any purge: it is filed, and stays.

The guarantee that no phrase of the document survives, paraphrased ones included, lies in how it is done, not in a check
on the text: nothing is rewritten "to take the document out". Everything written from it is deleted, and what it shared a
note with is written again from its own raw copy. If filing the others again stops (a model failing), the report has
`stopped` and `errors`; their raw copies stay, cited by no note, and a `rebuild` files them (a `sync` does not).
When the purge is completed in the background there is no report: `check` names those copies. The classifier cache
(`classifier.cache`) holds hashes and labels, never text, and is not touched (a label there may be the name of a folder removed). Over MCP, `forget(key=..., confirm=True)`
exposes the same operation with explicit confirmation. `llmwiki2 purge KEY --yes` does it from the terminal (exit 3 when something is still pending; without `--yes` it says what it would delete and exits
with 2); the key is the one the raw copies carry in their `origin`.

What `remember` kept goes with the same call: the key is the receipt's (`Receipt.key`: the key given to `remember`, or
`text:<sha256 of the text>` without one), and the entries of the journal with that key are forgotten, queued, filed or given
up (their receipts say `forgotten`). The journal keeps a tombstone with the hash of the key, never the key. The journal's
cleanup (sealing and zeroing segments) runs asynchronously in the filer holding the journal lease (or on `Wiki.close()` when no
filer runs), so `Purged.pending` always includes `"journal"` on return when a journal exists; it may also include `"files"`,
`"undo"`, or `"index"` if another writer or reader held those resources past the purge wait (`"undo"` also stands for
`.llmw2/journal/conflicts`, which may name the note). Once the filer finishes, the text
of the document is in no file of the wiki's folder (blocks kept by disk firmware are out of reach of files and are not promised), with one
exception: `Purged.aside` lists the folders `.llmw2/journal/aside-*`, which keep the images of a write that was interrupted and could not be
undone whole, as it went through a link out of the wiki, or renamed a folder that is a link. They may hold the text, and what you need to put other notes right:
look at them, then delete them by hand.

`wiki.purge("pending:<id>")` of an entry given up takes out that entry alone: it is in no note, and the notes of its key stay.
A purge interrupted by a crash is completed by the next process that files, or by the next purge of any key. The vectors of texts no
longer in the wiki go with the purge. `status()` says how many purges are not complete.

Keeping documents for a time only is left to the caller, in a few lines. This recipe reads `wiki.store`, which is
internal (no public method lists the origin keys or gives the source's `modified` date), so it may need a change in a
minor release:

```python
from datetime import UTC, datetime, timedelta

limit = (datetime.now(UTC) - timedelta(days=365)).isoformat()
for key in wiki.store.origin_keys(""):  # every origin key
    record = wiki.origin(key)
    if record and (modified := wiki.store.read_raw(record.raw)[0]["origin"].get("modified")) and modified < limit:
        wiki.purge(key, author="retention")
```

## Errors

Everything llmw2 raises on purpose is a `WikiError`:

| Error | Also a | When |
|---|---|---|
| `InputError` | `ValueError` | an empty source or question, an unreadable file type, invalid settings |
| `ConfigError` | `ValueError` | a broken settings file or environment variable |
| `ModelError` | `RuntimeError` | a model endpoint failed or answered something unusable (`.status` is the HTTP status, if any); a missing key is one |
| `ReplyInvalid` | `ModelError` | the model answered, but nothing usable for one request even after a retry (invalid JSON, no content, a reply cut at the limit): the document's failure, not the endpoint's |
| `StepError` | | a step returned something the flow cannot take (`.step` names it); see [steps.md](steps.md#what-the-core-checks) |
| `SpendingCap` | | the cap of `sync(max_cost=...)` or of `with wiki.tracker.limit(...)` was reached: no model is called any more. Not a `ModelError`, so no step's fallback takes it for a failing model; what was filed stays, and the next run goes on |
| `NoteChanged` | `InputError` | a note changed on disk while a document was being filed, so the store did not overwrite it, or a purge of that document still has files to delete. Nothing is written for that document: file it again |
| `QueueFull` | | `remember` found the queue full and no room came before `timeout`: not saved. `.queue`, `.queue_limit`, `.oldest_s`, `.retry_after_s` and `.reason` (`"full"`, `"share"`, `"busy"` or `"stall"`) say when to try again |
| `FailedBacklog` | `QueueFull` | entries given up fill the queue and no room will come by waiting: not saved. `status()` warns as they accumulate and names the first five, `read_note("pending:<id>")` shows each and what to give `remember` with its text to have it filed, and `purge("pending:<id>")` deletes that one alone and frees its place |
| `DiskFull` | `OSError` | the disk of the wiki has less room than filing needs, or a write failed for lack of room: nothing was acknowledged. Free space and try again |
| `FilerError` | | the filer failed on an entry, gave one up, waits for the files of a purge that cannot be deleted yet, or nobody files what is queued (`drain`, `Receipt.wait`, `Receipt.state`): read the message, then `status()`; open the wiki with models and call `drain()` when no filer runs |

`create_folder` also raises `FileNotFoundError` for a parent that does not
exist.
