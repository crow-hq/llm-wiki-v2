# Customizing the steps

The flow of an ingest and of a question is fixed. The decisions and the
writing inside it are steps: ten functions, each with a set signature, that you
can replace one by one. Classic mode and CROW mode are two ready-made sets of
them (`CLASSIC`, `CROW`).

The core owns the order of the steps, the lock on the wiki and every write to
disk. Inside a step anything goes: no model, one call, many calls, a rule, a
web service. The core checks what a step returns and stops with `StepError`
before using it.

The API of `Steps`, the ten signatures and the data classes below is stable.

## The two flows

```
ingest:  extract* → summarize → route → (name_folder) → match → consolidate → merge | write → relate → link, index, log
ask:     select → answer
```

`*` `extract` only runs for `ingest_file` (and for the `data` and `fetch` items of `ingest_many`), which turn the bytes of a file into text.

In CROW mode the `Wiki` adds two things around this flow that are not steps: before a batch window of documents is filed (`ingest_many`, `sync`), a plan of the folders they need, and after a document filed alone, a split of its folder if it has grown (see [Writing a step set](#writing-a-step-set)).

### What runs where

`ingest_many` (and the server, and `sync`) prepare several documents at once, each on a thread of its own:

- `extract` and `summarize` run in parallel, on different threads, for different documents. They must be thread-safe: no shared state without a lock of yours. They do not receive the tree, so they do not need the wiki's lock.
- The others (`route`, `name_folder`, `match`, `consolidate`, `merge`, `relate`) run one document at a time, under the wiki's lock, on a tree read just before. They never overlap, and can rely on that. A memory filed with an MCP client's models may run them more than once: each request to the client is made with the lock let go, then the steps run again from the first with the replies so far, and what the earlier run wrote is undone. A step of yours that writes outside the wiki sees each run. `select` and `answer` belong to a question and take no lock.
- In CROW mode `ingest_many` takes the documents in windows of 50. Per window it reads them, plans the folders when two or more are to be filed, then runs `summarize` in parallel and files them one at a time. The tree `route` receives can therefore have more folders than the last document left, and after a document filed alone it can change again (a split).

Each document gets its own `StepContext`, so `ctx.decisions` and `ctx.source` are never shared. With `concurrency` 1 everything runs one document after the other, as in a plain loop of `ingest_file`.

```
                        text ──► summarize ──► route ──► match ──► consolidate ──┐
                                   Candidate    Route     Note|None      bool     │
                                                  │                              │
                       Route.new, no create:      │            yes: merge ──► update the note
                       name_folder ──► new folder ┘            no:  write a new note
                                                                       │
                                  relate ──► See-also links, index, log ◄┘

   a new version (an origin key a note cites): revise ──► update the note        (route and match skipped)
                                  refused ──► consolidate ──► yes: merge | no: the flow above

   question ──► select ──► answer
                list[Note]   str, citing [path.md]
```

- `name_folder` runs only when the route says `new`, gives no `create`, and its folder can still have subfolders (depth below `max_depth`). CROW's `route` asks for it only when the per-level routing opens a folder.
- `consolidate` and `merge` run only when `match` found a note.
- A document whose origin key a note already cites (a new version) goes to that note, in whatever folder it is, before `route`: `revisions = "replace"` revises it; if that refuses, `consolidate` decides on the note (`yes`: `merge`; `no`: `route` and `match` as for any document). `route` and `match` are not asked for the note found, unless the revision and `consolidate` both refuse. A note in a closed folder, or whose `fields` conflict with the document's own (`Source.fields`), is not taken.
- `relate` runs only when there is another note to relate to.
- `answer` is skipped when `select` returns no notes: the answer is then a fixed "no relevant notes" text.

## The ten steps

Every step takes a `StepContext` first. The output is checked as shown; a bad
output raises `StepError` naming the step.

| Step | Signature | Checked |
|---|---|---|
| `extract` | `(ctx, data: bytes, filename: str) -> str` | a `str` |
| `summarize` | `(ctx, source: Source) -> Candidate` | a `Candidate`; non-empty title; `tags` a list of `str`; `fields` a dict that YAML can write |
| `route` | `(ctx, root: Folder, cand: Candidate) -> Route` | a `Route` whose `folder` and `candidates` are folders of this tree; `create` valid (see [Route.create](#routecreate)) |
| `name_folder` | `(ctx, parent: Folder, cand: Candidate) -> tuple[str, str]` | `(name, description)`, two `str`, the name not empty |
| `match` | `(ctx, pool: list[Note], cand: Candidate) -> Note \| None` | `None` or one of the notes of `pool`, the object itself |
| `consolidate` | `(ctx, note: Note, cand: Candidate) -> bool` | a `bool` |
| `merge` | `(ctx, note: Note, source: Source) -> NoteDraft` | a `NoteDraft`, checked like a `Candidate` |
| `relate` | `(ctx, note: Note, others: list[Note]) -> list[Note]` | notes of `others`, not `note` itself |
| `select` | `(ctx, root: Folder, question: str) -> list[Note]` | notes of the wiki |
| `answer` | `(ctx, question: str, notes: list[Note]) -> str` | a `str` |

What each one is for:

- `extract`: the text of a file. The default reads text, Markdown, PDF, and Word, PowerPoint and OpenDocument text as Markdown (`bundle/formats.py`), and HTML pages too (`bundle/htmltext.py`, see [HTML pages](#html-pages)): a slide is `## Title (slide N)`, so the summary slide of a long deck can count as its own summary; tables of contents and slide numbers are left out, fill-in lines become `___`. Spreadsheets do not reach it: each sheet is a source of its own, a line naming it, a `Caption:` line for the title rows above its header, and its rows as CSV (`bundle/sheets.py`); `summarize`, `merge` and revisions read its first rows only (`sheets.brief`), and the researcher adds the rows a question needs to the sheet's note.
- `summarize`: the note an ingest would write. The default asks the LLM once, or, for a source longer than `read_chars` less 6000 characters, takes notes on each block of it and writes the note from them (a call that fails fails the step, and the calls already made are lost). With `summarize=False` in the config it keeps the source as it is. In CROW mode the default is not called for a source of at most `short_source` characters (1,500) with a title of its own: the source is the note.
- `route`: where the note goes, and which folders to look in for a note to merge with. The default for CROW is one classifier Choice among every folder of the tree (and `None of these`); only an empty tree, `None of these` or a classifier error go on to the per-level routing, which may open a folder. The classic default walks the tree one level at a time.
- `name_folder`: the name and one-line description of a new folder.
- `match`: an existing note on the same subject, if any.
- `consolidate`: `True` to merge into the matched note, `False` to write a new one beside it.
- `merge`: the rewritten note, given the matched note and the incoming source. The default merges note into note: it reads `ctx.candidate` as the incoming note (without a candidate, a step of yours calling it on its own, the source). When that does not fit what is left of `read_chars` after the existing note, no model is asked: the incoming body is added to the note as a section headed by its title, and the tags are joined (the Librarian then revises the note instead, when the source is a new version of the note's own file and `revisions = "replace"`). If the draft is unchanged, or keeps fewer than half of the new codes, numbers and names (`incoming_values`) of the incoming text, it asks once more with `librarian/merge_source`, which reads the source.
- `relate`: the notes the new one should link to. The core keeps at most `max_links` of them.
- `select`: the notes to read for a question.
- `answer`: the answer text. To be listed in `Answer.citations`, cite a selected note as `[path.md]`. With `answer_sources` on (the default in 2.0), the notes passed to `answer` also carry matching passages from their raw copies (and notes included only for their source passages appear with their title, summary and passages); with `OKF_ANSWER_SOURCES=false` it receives the notes alone.

Notes and folders are objects of the tree the core loaded for this operation;
return those, not copies. `Note` has `rel` (its bundle path), `title`,
`summary`, `tags`, `body`, `frontmatter` and `folder`. `Folder` has `name`,
`label` (`"/finance/pricing"`), `description`, `notes`, `subfolders`, `depth`
and `walk()`, `find(path)`, `subfolder(name)`, `all_notes()`, `ancestors()`.

### Data

```python
@dataclass
class Source:      # what is being ingested
    text: str; title: str | None; resource: str | None; origin: Origin | None; fields: dict[str, Any]

@dataclass
class Candidate:   # the note an ingest would write
    title: str; summary: str; tags: list[str]; body: str; fields: dict[str, Any]; state: str = ""

@dataclass
class Route:       # where it goes
    folder: Folder; new: bool; candidates: list[Folder]; create: list[tuple[str, str]]

class NoteDraft(BaseModel):   # a merged note
    title: str; summary: str; tags: list[str]; body: str; fields: dict[str, Any]
```

### Candidate.state

The text the routing decisions read. The classic `summarize` fills it with a deterministic
digest of the source (`Source.title` and `Source.text`): the text whole if it fits in
`OKF_CLASSIFIER_STATE_CHARS`, else its own summary or introduction, the list of its
sections and the opening of each (or passages at even offsets when it has no headings).
Headings are the Markdown `#` lines; a text without any is read as flat text, as a PDF
gives it, where numbered lines (`1.2`, `Art. 3`), lines in capitals and short isolated lines
are headings. A summary's subsections belong to it.
Unlike `title`, `summary` and `body`, which the LLM writes anew on every run, it does not
change between runs, so the summary's wording no longer moves the routing.

`ctx.route_state(cand)` returns `cand.state` when it is not empty; else the same digest
built from `ctx.source`; else the compact title, summary and body. CROW `route` reads it.
`match`, `consolidate` and `relate` still read the compact state.

A custom `summarize` may fill it with what it knows better than the core, for example a
patent step with the abstract and the first claim taken from `Source.fields`. The core
never interprets `fields`: it only passes them on. It must be a `str`.

### StepContext

The first argument of every step. It holds `llm`, `classifier` (`None` in classic
mode), `prompts`, `cfg` (the `WikiConfig`), `source` (the source being ingested; `None` while asking and
inside `extract`), `candidate` (the note `summarize` wrote from it, set before `route`; `None` while asking, inside `extract` and `summarize`, and when a step is called outside an ingest) and `decisions` (the trace that ends up in `IngestResult.decisions`
and `Answer.decisions`). It has no access to the store: a step reads the tree it
is given.

| Member | Use |
|---|---|
| `ask_json(prompt, schema, *, reply_chars=None, max_tokens=None, language_of=None, **values)` | render a packaged prompt (`"librarian/route"`) and get the LLM's JSON as a pydantic `schema`; `note_chars` is filled in for you, so a prompt that embeds `shared/note_rules` works. `reply_chars` is about how long the reply should be (default `effective_note_chars`): it sets the output cap (3 times that, in tokens at 3.5 characters each, at least 1024), a reply cut by it is asked once more, shorter, and a second cut raises `ModelError`. `max_tokens` sets the output cap directly in tokens (free of the 1024 floor; giving both `reply_chars` and `max_tokens` raises `ValueError`). None of these keyword arguments is a prompt value |
| `ask_text(prompt, *, reply_chars=None, keep_cut=False, **values)` | the same, for a plain-text reply; with `keep_cut`, a reply cut by the cap is returned as written, not asked again |
| `window` | `int \| None`: while asking on a model whose context window is known (such as Ollama's `num_ctx`), `ask_text` raises `PromptOverWindow` instead of sending an answer prompt that exceeds it, letting the researcher shrink the notes and retry (`None` disables the guard) |
| `llm.complete(system, user, op=...)` · `llm.json(...)` | a model call with your own text; uncapped unless you pass `max_tokens` (see `reply_tokens` in `llmw2.models.llm`) |
| `decide(step, decider, choice, confidence=None, ...)` | add an entry to the trace |
| `can_create(folder)` · `children(folder)` | respect `max_depth` |
| `route_state(cand)` | the text a routing decision reads (see [Candidate.state](#candidatestate)) |
| `need_classifier(step)` | the classifier, or `StepError` if there is none |

Model calls made through `ctx.llm` and `ctx.classifier` are counted in the
usage like the core's own (`wiki.usage` and, for `ingest` and `ask`, the result's `usage`; for an
ingest, that includes the calls of a custom `extract`).

## Writing a step set

Start from a ready-made set and replace what you need:

```python
from dataclasses import replace
from llmw2 import CLASSIC, Candidate, Source, StepContext, Steps, Wiki, WikiConfig

def summarize(ctx: StepContext, source: Source) -> Candidate:
    return Candidate(source.title or "Untitled", source.text[:150], [], source.text)

steps = replace(CLASSIC, name="verbatim", summarize=summarize)   # or build Steps(...): every step defaults to classic
wiki = Wiki(WikiConfig(bundle="./wiki", mode="classic"), steps=steps)
```

Give the set a `name`: it is recorded in every note it writes (see
[Provenance](#provenance)). Parameters of a step go in a closure or a
`functools.partial`; the signature stays the same.

```python
from functools import partial

def summarize_n(n: int, ctx: StepContext, source: Source) -> Candidate: ...
steps = replace(CLASSIC, summarize=partial(summarize_n, 150))
```

### HTML pages

A `.html` or `.htm` file is read by the code, with no model and no package: a line for each block, headings with `#`, lists, table rows with
`|`, code as it is, in the encoding of the page. A link to the web or to a mail address keeps it, `[text](https://…)`, in a line
that has other text too; in a heading and in a line of links alone, as a menu is, it keeps its text only, and so does any other link. The
`alt` of an image is not read, so a link around an image alone goes with its address. A text saved under such a name, with no end tag and
no `<p>`, `<br>` or the like, stays as it is.

Only what is never text goes: scripts, styles, templates and comments. **The text that the page hides is read too**, by a tag or by a style
sheet: tabs and answers that open with a click are content. A hidden text is also how a page speaks to a model with no person seeing it, so
a block with one begins with `[hidden on the page]` when its own tag hides it: the attribute `hidden`, or a `style` with `display:none`,
`visibility:hidden`, `font-size:0`, `opacity:0` or a place off the screen. What a style sheet hides, or a text in the colour of the page,
is not marked, and a page written on purpose can end the mark early: it is a help, not a barrier. In a Word document the mark is on what is formatted as hidden text. For pages that others wrote use `external=True`, which
keeps them apart from the user's own notes.

On the 181 web pages of the [article extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark) the text has 1.80
million characters and the source 31.3 million, 17.4 times as many; the median page shrinks 13.4 times. Of the 136,505 words of the articles 2 are
lost. About half of the words that are read are not the article's: menus, footers, other titles of the page.

Menus and footers stay as well: in doubt no text is lost. To have the article alone, give the job to a package made for it.
With [trafilatura](https://trafilatura.readthedocs.io) (it is not a dependency: install it yourself):

```python
from dataclasses import replace

import trafilatura
from llmw2 import CROW, InputError, StepContext, Wiki, WikiConfig
from llmw2.bundle.htmltext import decode

def extract(ctx: StepContext, data: bytes, filename: str) -> str:
    if not filename.lower().endswith((".html", ".htm")):
        return CROW.extract(ctx, data, filename)
    text = trafilatura.extract(decode(data), output_format="markdown", include_links=True)
    if not text:
        raise InputError(f"{filename}: no article found")
    return text

wiki = Wiki(WikiConfig(bundle="./wiki"), steps=replace(CROW, name="articles", extract=extract))
```

### Reusing the ready-made steps

The classic and CROW functions are plain functions in `llmw2.agents.steps_classic`
and `llmw2.agents.steps_crow` with the same signatures. A step of yours can call
one and adjust the result. For example, CROW's route with your own rule when
it is not sure, or a summary with a field added:

```python
from llmw2 import Route
from llmw2.agents import steps_classic, steps_crow

def route(ctx, root, cand):
    chosen = steps_crow.route(ctx, root, cand)          # the classifier decides…
    if chosen.folder.is_root:                           # …and a rule takes over where it gave nothing
        return Route(root, False, [], create=[("inbox", "Not yet sorted.")])
    return chosen

def summarize(ctx, source):
    cand = steps_classic.summarize(ctx, source)
    cand.fields["kind"] = "memo"
    return cand
```

CROW steps need `ctx.classifier`: a wiki in classic mode has none, and they
raise `StepError`.

### Folders made outside the steps

In CROW mode the `Wiki` makes and fills folders itself, whatever `route` is, even a
custom one:

- **plan**: before each batch window of `ingest_many` (and so `sync`), when two or more of its
  documents are to be filed. An empty wiki gets its folders from the documents' titles and
  openings; a wiki that has folders gets only the new ones (`plan_more`: it never renames,
  moves or re-describes a folder, and moves no note). With `plan` set to `groups` (`OKF_PLAN`; default `writer`, the model's plan),
  a batch that began on a wiki with no folders is planned by groups instead (`plan_groups`, in code): the
  documents of a group go to its folder without calling `route`, which sees only the others.
- **split**: after a document filed alone (`ingest`, `ingest_file`, a window with one document),
  when its folder holds 12 or more notes directly and a new multiple of 12 since the last attempt:
  it opens subfolders and moves notes into them (links follow).

So a custom `route` receives a tree that can grow between documents, and a note it
placed in a folder can be moved down by a later split. Plan, plan_more and split are not
steps and cannot be replaced one by one: they live in `Wiki`, their window (50) and limit
(12) are constants of `wiki.py`, and there is no switch to turn them off. Their prompts
(`librarian/plan`, `librarian/plan_more`, `librarian/split`) can be overridden like any
other (see [prompts](../wiki/prompts.md)). Classic mode runs none of them.

### Fields

`Source.fields` is a dict of your own data, given to `wiki.ingest(..., fields=...)`.
The core does not interpret it; steps read it as `ctx.source.fields`. The
document's fields are written to its note's frontmatter under `fields:` (a new
note), and laid over the note's existing ones when it is merged; a step can add
more in `Candidate.fields` or `NoteDraft.fields`. A document is never merged into a
note with a different value for a key they share; for a new version of a document (the same origin key) only the fields
you gave (`Source.fields`) count, not those a step added. Values
must be something YAML can write (strings, numbers, booleans, lists, dicts).
A later `select` can read it back as `note.frontmatter["fields"]`.

### Route.create

A route normally names a folder, and `new=True` asks `name_folder` for a new
subfolder of it. CROW's `route` with the Choice among every folder always returns
`create` empty and `new` False: only its per-level routing, when it decides, opens a folder. When your step already knows the whole path, say it in
`create`: one `(name, description)` per level below `route.folder`.

```python
Route(root, False, [], create=[("Animals", "Notes on animals."), ("Mammals", "Mammals."), ("Dogs", "Dog breeds.")])
```

The core walks the levels from `route.folder`. A level whose name has the same
slug as an existing subfolder is reused (its description is left alone);
otherwise it is created. The note goes in the last level, and `name_folder` is
not called. `IngestResult.created_folders` lists the levels actually created.

`create` is checked before anything is written. These raise `StepError("route", ...)`:
`new=True` together with `create`; `create` not a list of `(str, str)` tuples;
a name with no letters or digits; and a path deeper than `max_depth`
(`route.folder.depth + len(create) > cfg.max_depth`: an error, not a truncation).

**The match pool.** The notes `match` sees are those of `route.candidates` plus
`route.folder`, whether or not `create` is used. A folder that `create` has just
made is empty, and the pool does not include it. So with `create`, put in
`candidates` the folders whose notes should be matched and related. For a
folder that may already exist, look it up in the tree:

```python
def route(ctx, root, cand):
    existing = root.find("/animals/mammals/dogs")
    return Route(root, False, [existing] if existing else [], create=[...])
```

`relate` is given the pool plus the other notes of the folder the note ended up in.

## What the core checks

A step's output is checked as soon as it is returned. A bad output raises
`StepError`, a `WikiError` whose message starts with the step's name (`.step`
holds it), **before anything is written**: no note, no folder, no raw copy, no
log entry. The wiki is as it was.

The exception is `relate`. Its output can only be checked once the note exists,
so a bad answer raises after the note is written: the note and its raw copy stay,
but there are no links and no log entry. Fix the step; the note can be kept or
removed with `wiki.delete_note`.

Other things worth knowing:

- Errors raised by your own code, or by a model, are not wrapped: they go up as they are.
- A custom `select` is **not** cut to `max_notes` by the core. Return as many as the answer should read (the default steps limit themselves).
- `extract` only runs for `ingest_file`. `ingest` takes text.
- An ingest whose `origin` is unchanged returns `"unchanged"` before any step runs.
- `Route(new=True)` is ignored where the folder is already at `max_depth`.

## Provenance

Every note written or merged records which step set did it, under its
`sources:` entry: `steps: {name, hash}`. The log line of the ingest says it too
(`from /raw/… (patents-v2 3f9a1c0e, deepseek/deepseek-v4-flash)`, and
`, via DeepInfra,Novita` when providers are pinned).

The hash (`decision_hash(steps, cfg, prompts)`) is 8 hex characters of a sha256
over what decides where a note goes:

- the **source code of the ten functions** (`steps.hash`, which on its own is still the hash of the code);
- the text of every prompt, as the prompts folder in use resolves it (`OKF_PROMPTS_DIR` over the packaged ones);
- the writing model, the classifier model (CROW mode only), `temperature`, `seed` and `pin_provider`;
- the CROW thresholds, beams and `k`, `max_depth`, `max_links`, `mode` and `summarize`.

Keys, addresses, timeouts, attempts, sizes, concurrency and the usage log do not
change it. It is best effort: it does not see

- what a step calls apart from prompts: helper functions;
- values closed over by a closure or bound by `functools.partial` (`partial(summarize_n, 150)` and `partial(summarize_n, 300)` hash the same: a `partial` counts as the function it wraps);
- a function whose source Python cannot read (built in a shell, or compiled): it counts by module and name.

Change the `name` when such a change matters to you.

## Examples

All in [examples/](../../examples/) (see the full table of all 15 runnable examples in [index.md](index.md#examples)). The ones focused on custom steps:

- `labeled_dataset.py`: `summarize` and `route` read `Source.fields`; `Route.create` builds the category folders (no key).
- `custom_select.py`: `select` filters on a note's `fields`; a custom `answer` (no key).
- `sync_connector.py`: a small `SourceConnector`, with `candidates` so an edited document merges (no key).
- `areas_and_moves.py`, `batch_report.py`, `agent_memory.py`, `errors_and_budget.py`: model-free `Steps` exercising areas, batches, the journal queue and error paths (no key).
- `multi_pass_summarize.py`: a step that calls the LLM three times (needs a key).
- `quickstart.py`: ingest and ask (needs a key).
