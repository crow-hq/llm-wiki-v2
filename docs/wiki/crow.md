# CROW mode

CROW (F. Cesarini and M. Sassarini, *CROW: Classifier-Routed Organization of LLM
Wikis*, 2026, [doi:10.5281/zenodo.22898752](https://doi.org/10.5281/zenodo.22898752))
separates deciding from writing: a typed classifier (TypeSafe Jev, over the
System One API) takes every filing and retrieval decision by scoring fixed
options, and the LLM only writes notes, merges, folder names and answers. Each
classifier decision has a threshold, and when the classifier is not confident
enough, or fails, that step goes back to the LLM. Both modes run the same
pipeline and write the same kind of wiki, because `CROW` replaces only the decision
steps of `CLASSIC` (see [customizable steps](../library/steps.md)). It is the default; `OKF_MODE=classic` or `--mode classic` lets the LLM take the
decisions instead. The classifier runs on OpenRouter unless you choose another: with OpenRouter as provider
of both one key serves both, and so with OrcaRouter; otherwise `llmwiki2 setup` and the settings page ask for one (or switch to classic).

## Who decides what

The **ingest** steps (`Librarian.ingest`) are listed below. Prompt names are
under `src/llmw2/agents/prompts/`.

| Step | Classic decider | CROW decider | Primitive | Threshold | Fallback |
|---|---|---|---|---|---|
| 0 summarize | LLM `librarian/summarize`. A source longer than one call (`OKF_LLM_READ_CHARS` less 6000 characters for the prompt) is read in parts: `librarian/summarize_part` takes notes on each block of it, in turn, and `librarian/summarize_combine` writes the note from them. A quotation of the note (and of its summary) the source does not have loses its quotation marks, in code (`quote_unquoted` in the decisions); so does one of a merged note the existing note and the source do not have. | same LLM step, but for a source of at most `short_source` characters (`OKF_SHORT_SOURCE`, 1,500; `0` for none) with a title of its own, which is the note's text with no call (its first sentences are the summary; a title that is a file name gives way to the heading the text opens with; a spreadsheet sheet and a custom `summarize` step are not concerned). `OKF_SUMMARIZE=false` files every source verbatim. | - | - | - |
| 1 route | LLM `librarian/route`, one level at a time | `classifier/route_direct`: one Choice among every folder of the tree (the option is the folder's path, its text the folder's description) and `None of these`. The folder with the highest probability is the route. If that probability is under `tau_route` and another folder ranks second, that folder's branch joins the folders step 2 looks in. When one request cannot hold every folder (255 options for Jev, or the `request_chars` of a classifier with a smaller context), the options are the folders a BM25 ranking against the note puts first, as many as fit (decision `route_cut`); `None of these` is always offered. In an empty wiki, on `None of these` or on a classifier error the per-level routing decides (`route_direct` in the decisions). The per-level routing is `classifier/route` at each level. Options are the subfolders, `Here` (not at the root, which holds no notes: in an empty wiki `New subfolder` is the one way and nothing is asked), `New subfolder` (below `OKF_MAX_DEPTH`) and `None of these` (not at the root). A path's score is the geometric mean of its edge probabilities. With `votes` above 1, a level whose confidence is within `vote_band` of `tau_route`, or whose top two options are closer than that, is asked `votes` times and the averaged answer decides; if the best path then scores within `vote_band` of `tau_path`, the beam runs once more with every level averaged. With `strict_new_folders` (the default) a `New subfolder` under `tau_route` cannot end a path: its probability goes to `Here` (at the root the other options are renormalised) and the adjusted probabilities rank the options, score the edge and, with the answer's confidence, decide how many are kept; `Here` and `New subfolder` are asked as "the folder's description covers the note" and "neither the description nor a subfolder covers it". `strict_new_folders = false` (`OKF_STRICT_NEW_FOLDERS`) keeps open per-level routing and its prompt, `classifier/route_open`. A document of a group (`plan_groups`, with `plan` set to `groups`) is not routed: it goes to its group's folder (decision `route` by `code`). | Choice | `tau_route` (second branch of the pool; per-level routing); `beam`, `tau_path`, `votes`, `vote_band` (per-level routing only) | On a classifier error, the per-level routing. In it, LLM `librarian/route_fallback`, when no path finishes or the best score is below `tau_path`. Its menu is the folders the classifier visited; with `fallback_menu` set to `tree` (an extension of the paper, as `relate` is) it also lists the other folders of the wiki, up to 8000 characters, the visited ones first. On error, LLM `librarian/route`; with a writer on Ollama, a `route_fallback` reply that stays invalid sends the note where the classifier's best path ended, or to a new top-level folder (decision `route` by `code`). An LLM that picks the root opens a new folder there instead. It may name a folder the classifier did not visit; a path that does not exist yet (`/finance/pricing` with no `pricing`) opens a new subfolder in the deepest folder of it that does. |
| 2 relevance | LLM `librarian/find_match` | `classifier/note_relevance`: one Noul per note in the candidate folders, batched. At most 24 notes are asked about: those of the folder the document was routed to first, then the others ranked by BM25 on their text against the document's (decision `match_cut`), so the request stops growing with the wiki. The best note wins if its probability is above `tau_ing`. | Noul | `tau_ing` | Below `tau_ing`: no match. On error, LLM `librarian/find_match`. |
| 3 consolidation | LLM `librarian/consolidate` | `classifier/consolidate`: a Choice between `Modify` and `New note`. It reads the source state (as routing does) when the source is at most twice `note_chars` long, else the candidate's compact form. The note is merged only if the choice is `Modify` with confidence at least `tau_cons`. | Choice | `tau_cons` | When unsure, a new note is written. On error, LLM `librarian/consolidate`. |
| write | LLM `librarian/merge` or `librarian/name_folder`. A merge reads the existing note and the incoming note (the candidate that step 0 wrote, with the source's title and location), not the whole source; what does not fit in the call is cut and logged. If the draft is unchanged, or drops more than half of the new codes, numbers and names of the incoming text, the merge is asked once more from the source with `librarian/merge_source`. | same LLM step | - | - | - |
| relate | LLM `librarian/relate` | `classifier/relate`: one Noul per candidate. Links go to notes above `tau_link`, at most `OKF_MAX_LINKS` (5). | Noul | `tau_link` | On error, LLM `librarian/relate`. |

In step 2, the candidate folders are the chosen folder and its ancestors, plus the
second folder's ancestors when the top probability is under `tau_route`. After the
per-level routing they are every folder on the finished beam paths. In classic mode,
and after a route fallback, they are the chosen folder and its ancestors.

The LLM lays out the folders; the classifier files the notes in them. Three LLM
calls that are not steps (they live in `Wiki`, see [customizable steps](../library/steps.md))
make the folders in CROW mode, and with `plan` set to `groups` groups made in code:

- **`plan`** (`librarian/plan`) lays out the folders of an empty wiki from the titles and
  openings of a batch window of documents, down to three levels (never below `OKF_MAX_DEPTH`):
  broad areas, and a subfolder only for a subject that at least two of the documents share.
  A folder gets two subfolders or more, or none: a single one would leave the rest of its
  area's notes in the parent.
- **`plan_more`** (`librarian/plan_more`) does the same for a wiki that has folders, with
  the existing ones in view: it adds only new folders, and never renames, moves or
  re-describes one. It moves no note.
- **Groups** (`Wiki.plan_groups`, no model call) replace `plan` when `plan` is `groups`
  (`OKF_PLAN`; the default is `writer`, the model's own plan), on a
  wiki that had no folders when the batch began: the documents of a window that share a
  subject (TF-IDF over their whole text, cosine similarity, average-linkage clustering) are
  grouped; a group goes to the folder whose notes' sources it resembles, or else to a new
  top-level folder named after the two words that weigh most in its documents and described
  by the titles of its first three. Its documents are filed there without routing; a
  document in no group is routed as usual. A small writer plans a tree poorly, and a small
  classifier routes poorly among many folders: set `groups` for a small local writer (about 1B
  parameters or less). A capable writer plans better than the groups do, on any provider.
- **`split`** (`librarian/split`) runs after a document filed alone, when its folder holds
  12 notes directly (then 24, 36 and so on). It opens subfolders for the subjects that at
  least two of those notes share and moves those notes into them; notes that share nothing
  stay.

A batch of more than one window plans every window before filing the first. No note exists
yet, so a plan is shown how full each folder would be: the folder BM25 ranks first for each
document of the windows already planned (its title and opening against the folders' names
and descriptions, no model call). When a batch ends, finished or stopped, the folders its
plans made that are still empty are removed ("Removed folder" in `log.md`); a folder with a
note, or one that was there before, stays.

A batch that finished then tidies the folders its plans made, the deepest first, with no model
call. A folder below the top level with one note and no subfolder gives the note to the folder
above (links and archived copies follow, a "Moved" line in `log.md`) and is removed. A top-level
folder with no note of its own and a single subfolder, which a plan made too, takes that
subfolder's notes and subfolders, and the subfolder is removed; the top-level folder keeps its
name and description. Folders that were there before the batch, those routing made and
top-level folders with one note stay; a stopped batch does not tidy.

Jev then assigns every note to a folder with the one Choice above. The batch window
(50 documents), the split limit (12 notes) and the plan's limits are constants of
the code, not settings, and there is no switch for them: all three run in CROW mode
whatever the steps, and not in classic mode.

The **retrieval** steps (`Researcher.ask` = `select` then `answer`):

| Step | Classic decider | CROW decider | Primitive | Threshold | Fallback |
|---|---|---|---|---|---|
| note finding | LLM `researcher/navigate`. It opens folders from a frontier, at most `OKF_MAX_STEPS` (12), and stops once it has `OKF_MAX_NOTES` (8) notes, or says it is done after selecting at least one (a "done" with nothing selected only closes that folder). | `Wiki.search` (BM25, and the embedder if there is one) finds 16 notes, with no model call. The tree is walked only when the search finds nothing (see Fallback). | none (code) | - | when the search finds no note (no embedder, and no word in common with any note), the LLM navigates the folders as the classic step does (`select` with `fallback: true`) |
| note reordering | same `navigate` call, which also selects notes | `classifier/retrieval_note`: the search's first note stays first; one batched Noul for each of the other 15 (the note's title, summary and the 600-character passage of its body that best matches the question by BM25) reorders them. The first `k` are read. Off with `rerank`: the search's order. | Noul | `rerank`, `k` | the search's order, on error |
| answer | LLM `researcher/answer`, citing `[path.md]`, from the notes read within `read_chars` (in code, `answer_room`: whole in their order while they fit, the rest in part, by their title, summary, opening and the passages nearest to the question); a quotation the notes read do not have loses its quotation marks, in code (`quote_unquoted`) | same LLM step | - | - | - |

## Thresholds

| Setting | Env var | Jev | Laya | Rule in the code |
|---|---|---|---|---|
| `tau_route` | `OKF_TAU_ROUTE` | 0.6 | 0.6 | If the top probability of the Choice among every folder is below this, the match pool also takes the second folder's branch. In the per-level routing: if Choice confidence is below this, keep the top `beam` options instead of 1 |
| `tau_path` | `OKF_TAU_PATH` | 0.5 | 0.65 | If the best path score is below this, the LLM routes |
| `tau_ing` | `OKF_TAU_ING` | 0.5 | 0.45 | Best note probability must be above this to count as a match |
| `tau_cons` | `OKF_TAU_CONS` | 0.6 | 0.26 (0.7 for a model that is not Laya's) | `Modify` confidence must be at least this to merge |
| `tau_link` | `OKF_TAU_LINK` | 0.6 | 0.5 | Relatedness must be above this to add a See-also link |
| `votes` | `OKF_VOTES` | 1 | 1 | Per-level routing only: classifier calls averaged on a borderline decision (1: off). The Choice among every folder is asked once |
| `vote_band` | `OKF_VOTE_BAND` | 0.05 | 0.05 | Routing: how close to `tau_route`, `tau_path` or a tie between two options counts as borderline |
| `fallback_menu` | `OKF_FALLBACK_MENU` | visited | visited | Routing fallback: folders the LLM chooses among, `visited` (those the classifier explored) or `tree` (those and the rest of the wiki); `tree` is an extension of the paper |
| `beam` | `OKF_BEAM` | 2 | 2 | Ingestion: paths kept per uncertain routing step |
| `k` | `OKF_K` | 8 | 5 | CROW retrieval: notes passed to the answer |
| `rerank` | `OKF_RERANK` | true | true | CROW retrieval: the classifier reorders the search's notes after the first; `false` keeps the search's order, with no classifier call. For a small local classifier, on a wiki where the reordering does not help |
| `joint_match_relate` | `OKF_JOINT_MATCH_RELATE` | true | true | Ingestion: for a new note, `match` asks the See-also questions of `relate` in its own request (one classifier call less per new note, the same decisions); `false` asks them apart, two requests. With a local classifier it saves calls but not time |
| `fallback_reply_tokens` | `OKF_FALLBACK_REPLY_TOKENS` | none | none | Routing fallback: the output cap, in tokens, of the writer's reply (none: the cap of a decision). For a small local writer, such as 400; a reply cut twice lets the classifier's best path decide on Ollama and stops the ingest with any other provider |
| `max_notes` | `OKF_MAX_NOTES` | 8 | 8 | Classic retrieval: notes read per question (CROW reads `k`) |

The batch window (`PLAN_BATCH`, 50), the split limit (`SPLIT_AT`, 12) and the plan's
limits (`PLAN_*`: three levels, a 220-character opening per document) are constants
in `wiki.py`, not thresholds you can set. The top-level folders a wiki may have are
`max_top_folders` (`OKF_MAX_TOP_FOLDERS`, 10).

**Where a note goes when no folder can be opened.** With `overflow_folder` (`OKF_OVERFLOW_FOLDER`, a folder label such as
`/inbox`) set to a folder of the wiki, a note whose route would open a top-level folder over the limit goes there instead of
to the likeliest one, with no classifier call, marked `overflow: {declared: 1.0, at}`; a folder that does not exist logs a
warning and the likeliest root takes the note. A folder closed to automatic filing (`create_folder(..., routable=False)`,
`set_routable`) is never offered to the routing or the plan, and with `link_scope` (`OKF_LINK_SCOPE`) `root` the See-also links code adds
stay in one top-level folder. See the [library guide](../library/index.md#keeping-areas-apart).

**Notes the limit deviated.** A note filed in the likeliest existing top-level folder because its route would open one over the
limit (in a rebuild, because no folder is opened at all) is never silent: its frontmatter has `overflow: {p_none, p_root, at}`
(the classifier's probabilities for None of these and for that folder; only `at` when the folder's words chose), `log.md` has
a "Deviated note" line, and the reports of `ingest`, `sync` and `rebuild` and the MCP `remember` list it with the root.

**Your own top-level areas.** Make them with `create_folder` before the first sync, each with a description (the
classifier routes by it); run `if wiki.tree().find("/finance") is None: wiki.create_folder("/", "finance", "...")`
at every start to keep it idempotent. Folders made by hand count in `max_top_folders`: set it to the number of your
areas and the wiki is closed (`plan` is told the top-level areas are fixed, no new one is opened, a note whose route would
open one goes to the likeliest area); a higher value leaves it open. `delete_folder` deletes the notes in it. For
different permissions, use one wiki per domain.

The wiki never opens or proposes an area by itself: proposals come from you, and the notes listed as deviated help you
compose them. `Wiki.propose_area(label, description, notes)` queues a top-level folder with the notes it would hold (kept in
`.llmw2/proposals.json`; nothing moves); `confirm_proposal(id)` opens it, counted in `max_top_folders` (refused at the limit
unless `over_limit=True`), and moves into it only the proposed notes still there, each with `moved_from` and without its
`overflow` mark, with no rebuild and no other note touched; `dismiss_proposal(id)` closes it. `rename_root(path, new_name)`
and `merge_roots(source, target)` rename a top-level folder and fold one into another, links following. They are also
`llmwiki2 proposals`, `rename-root` and `merge-roots`, endpoints of the API, the **Areas** section of the page and, from chat,
the memory tools `create_area`, `propose_area`, `proposals` and `confirm_area(id, yes)`. See the
[library guide](../library/index.md).

Each classifier starts from a preset: Jev's on OpenRouter, OrcaRouter and TypeSafe, Laya's on a
`custom` server. The settings page
shows them under **Advanced → Decision thresholds**, fills in the preset when you choose the
classifier, and keeps what you change for that classifier; a variable above wins over both.
Laya's `typed-decisions` checkpoint, its default model, answers with flatter probabilities
than Jev. Measured on 25 sample notes, it never picks `New subfolder` and scores the
routes it gets wrong at 0.61 at most, so with Jev's 0.5 an undecided note goes where
the classifier leans; at 0.65 the LLM routes it instead. It answers `Modify` to almost every
consolidation, with a confidence of 0.23–0.40 for a real follow-up and at most 0.25 for a
related but distinct note, hence 0.26. A `custom` model that is not one of Laya's checkpoints
(a small classifier on Ollama, such as tev1) merges at 0.7, the value it was measured with.

**Answer cache.** `classifier.cache` (`OKF_CLASSIFIER_CACHE`, off by default) keeps the classifier's answers in the bundle
(`.llmw2/cache/classifier.sqlite`), under a hash of the request; only hashes and answers are stored. A repeated request is
served from the file and shown as `served` in the usage, with no call and no cost. It pays on a rebuild, on a sync resumed
after a stop and on a repeated audit, and it freezes the answers, so a second rebuild decides as the first did. It does not
pay on a sync of new documents, whose requests have never been asked. See the [library guide](../library/index.md).

A Choice's confidence is computed by the library from the probabilities, the same way on
every server, on the scale the thresholds are calibrated on; the confidence a server sends is
ignored, since servers disagree on what it means. One set of thresholds therefore works on
a hosted API, a Laya server or Ollama alike.

The ingestion thresholds are the paper's package defaults, never calibrated. The retrieval
values are the ones the paper calibrated on its corpus (§8.4): with 0.5, most right notes
scored below the threshold before their (good) ranking could act, so CROW fell back to LLM
navigation in 79% of questions. With thresholds this low the beam, not the threshold, bounds
exploration. They are still a starting point. As the paper advises, calibrate the
thresholds on a labelled sample of **your own** wiki, and set them again whenever
the classifier model version changes. This is why `OKF_CLASSIFIER_MODEL` is
pinned to `typesafe/jev-1.13`. Choice confidence says how concentrated the
answer is, not whether it is right. With Docker, put these variables in `.env`.

## Calibrating with `result.decisions`

Every `IngestResult` and `Answer` carries a list of `Decision(step, decider,
choice, confidence, fallback)`. You can read it from
`llmwiki2 ingest --json`, `llmwiki2 ask --json`, or the replies of
`POST /ingest` and `POST /ask`.

| `step` | `choice` | `confidence` holds | Calibrates |
|---|---|---|---|
| `route` | `"/folder"`: the folder the Choice among every folder picked | its probability, with the other folders' in `scores` | `tau_route` (second branch of the pool) |
| `route_direct` | `None of these`, or `error` with `fallback: true`; the per-level routing's own decisions follow | the probability of `None of these` | |
| `route_cut` | the options kept when BM25 cut them to what a request holds | | |
| `route_step` | per-level routing: options kept at one level, ending ` (n votes)` when averaged over n calls | Choice confidence (the mean when averaged) | `tau_route` |
| `route` | per-level routing: `"/folder (Here)"` or `"/folder (New subfolder)"` | path score (`fallback: true` when the LLM chose) | `tau_path` |
| `split` | `"/folder: k opened"`, or `"/folder: error"` with `fallback: true` (a document filed alone) | | |
| `match` | note path, or `none` | best note probability | `tau_ing` |
| `match_cut`, `relate_cut` | `"K of N notes, by BM25"` (relate: `by match probability, then BM25` when `match` scored them): the candidates kept when there were more than 24; the notes that share rare values are never cut | | |
| `consolidate` | `modify` or `new` | Choice confidence | `tau_cons` |
| `select` | `"the search found no note: the LLM navigates the folders"`, `fallback: true` (followed by the classic `navigate` decisions) | | |
| `relate`, `retrieve_note` | the paths chosen (`retrieve_note`: every note after the first, reordered) | per-item probabilities in `scores` | `tau_link` |
| `answer_room` | `"L of N notes left out, C read in part: R of S characters"`: the notes found did not all fit in what the answer's prompt holds (`read_chars` less the instructions and the question); none when they fit | | `read_chars` |
| `answer_room`, as a fallback | `"prompt over the window by about N tokens: C characters less"` or `"no prompt fits the window of W tokens: no answer"`: the model's window is known (Ollama's `num_ctx`) and the bound of the prompt's tokens did not fit in it, so its notes were composed again in a smaller room (up to eight times), or, with the question and the template alone over the window, no model was called | | |
| `answer_room`, as a fallback | `"the prompt took N tokens of the window of W: the model may have cut its start"`, fallback: the answer's prompt came to within 64 tokens of the window by the tokens the model reported (Ollama cuts a prompt over its window in silence; with a prompt cache the count may be lower, so it may stay quiet) | | |

A `route` decision is the Choice among every folder's when its choice is a plain path, and the per-level
routing's when it ends in `(Here)` or `(New subfolder)`. `plan` and `plan_more` are not per document: they
are traced in `log.md` (the "Created folder" lines of the folders they make end `, by plan` or
`, by plan_more`) and in the logs of `logging`.

To calibrate:

1. Label a sample of sources: the right folder, whether each matches an
   existing note, and whether it should be merged.
2. Ingest the sample into a **copy** of the wiki (ingesting writes files) and
   collect the decisions.
3. For each step, pick the lowest threshold at which the accepted decisions are
   right as often as you need. Set it with the matching `OKF_TAU_*` variable.

For retrieval, write one question per sampled document, take the note that cites it as the right note, and
compare the rank of that note with `OKF_RERANK` on and off; set `k` to the smallest count that holds the right note,
and check on held-out questions, and again when the classifier version changes or the wiki grows.

## Good to know

- **Revisions replaced in place (the default; extends the preprint's flow).** With `revisions = "replace"`
  (`OKF_REVISIONS`, the default; `merge` keeps the preprint's merge), a step is inserted between consolidate and merge
  (`agents/revisions.py`). Code checks that the source revises the one document the note cites: the body was written
  by code alone (`generated.body_hash`, which every note now carries), every cited source is a raw copy of the same
  document (same normalized title and file name), and the source contains the latest copy (8-word shingles; in Chinese and
  Japanese, written with no spaces, each character counts as a word). In
  CROW one typed question (`revise/identity`) asks whether the changes replace the subject of the document; a
  failure or a `ModelError` means the usual merge. If the guard passes, the note is not merged: its body goes to
  `.archive/` (hidden from the tree), the frontmatter gets `previous_version`, and the new body is the summary of the
  source, a "Changes from the previous version" section (each changed value with "previously ...") and a "From the
  previous version" section with the sentences that still hold (CROW asks `revise/still_holds` for each). A new version of a
  document the wiki already holds (the same origin key, read from the note's `sources`) does not wait for the match: the
  note that cites the earlier copy is taken before the route, in whatever folder it is, and the check above is made on it; if it
  refuses, `consolidate` decides on that note (merge, or the usual route and match). When
  the merge can only add the text as a section (a local writer's invalid reply, a draft that copies the prompt, a text that
  does not fit the call), the check is made once more: the copy may then differ more, but it must come from the same file
  (the same origin key, or the same resource for a document with none). A note in a closed folder, or one whose
  `fields` conflict with the fields the caller gave, is left to the usual way. The
  researcher, when a selected note has `previous_version` and the question asks about the past (`ask/historical`),
  reads the archived copy after the note, may cite it, and is told to answer with the earlier value
  (`HISTORY_HINT`, added to the question). Whenever the researcher passes two or more notes to the answer, two typed
  questions in one request (`ask/conflict`) read the passage of each note closest to the question and ask whether the notes
  disagree (above 0.4) and whether one tells something that makes the direct answer of another impossible (above 0.3). Either
  way the question gets a hint (after the history hint), of the kind the two probabilities say: when the first is above the
  second by more than 0.35 the contrast is open (`OPEN_HINT`: report every account, with who gives it, and declare none right);
  else a fact rules another out (`EXCLUDED_HINT`: begin with what holds and say from which fact it follows). (With
  `answer_refute`, below, the kind is weighed otherwise.) With
  either hint, the sentences of the notes closest to the question are set out by day, with who says them and no verdict, right
  before the question (in code, when the prompt has room; not for external notes, nor when archived versions are read). When a
  fact rules another out, the answer is also asked, after the question, to weigh the notes first (`researcher/answer_weigh`), in
  a section that is not given (not with an answer step of your own, nor when archived versions are read); a reply with nothing but
  that section is asked once more without the instruction. `answer_conflicts = false` (`OKF_ANSWER_CONFLICTS`) skips the
  questions and the hints (leaving the answer prompt unchanged).
  With `answer_refute = true` (`OKF_ANSWER_REFUTE`, off by default, and active only when `answer_conflicts` is on), the answer
  also tries to refute what the first note states, with one more word-only search. Each note is shown to the classifier with
  the day and author of its source; of a note made of more
  sources, the paragraph of each of its latest four raw copies (the latest of each origin) closest to the question, oldest first (its body instead, when it was edited by hand, when it is of more sources and was not generated, or no copy can be read). Where CROW
  reorders the notes, one request (`ask/together`) takes the place of `retrieve_note`, `ask/conflict` and `ask/refute`: which
  texts help, whether they disagree, how they stand to each other, and which text makes the statement impossible. It is asked
  of all the notes the search found. Where it cannot go out (the MCP client's own models, a model whose window is known, one
  note, reordering off, a `select` step of your own, archived versions to read, a custom answer step or a template that keeps
  the question in place, notes too long for half of the classifier's `request_chars`), `ask/conflict` and `ask/refute` are asked apart after the notes are chosen, and `ask/conflict` is
  also asked of a single note made of more sources, so that note can get `OPEN_HINT`. With the option on, which hint the
  contrast gets is weighed from the two probabilities and from how the notes stand (they can all be true, people give
  different accounts, a fact rules one out, the thing has changed), so that two people who disagree are not taken for one
  note ruling out another. Where one request asks and one author wrote all the texts that help, on more than one day, the contrast is open only if
  different accounts are the likeliest: else the thing has changed when "changed" is the likeliest, and a fact rules one out
  when it is not. The statement is at most three sentences of the first non-external note that share most words with
  the question (table headers left out). Set against it are the other notes, those a word-only search for the statement's
  words adds (no embedder call), and another part of the first note. External notes and superseded notes never refute
  anything (and external notes are never the statement). When a text scores above the threshold, the contrast is not open and
  the text is more than one sentence, a second, small request (`ask/refute_sentences`) asks about its sentences one by one,
  and at most three sentences that decide are quoted (the whole text on an error); with the MCP client's own models each is a
  request the client answers. Then both notes of the pair are kept among the notes read when they fit, the statement and the
  text are set side by side before the question, the question gets a firm or careful hint depending on the score, and the
  answer weighs the notes first (`researcher/answer_weigh`); `EXCLUDED_HINT` is not used then. With no refutation to show (no
  score above the threshold, no pair to show, archived versions read), the answer is composed for its contrast alone. The two
  texts, their hint and the weighing go together or not at all (none with a custom answer step or a template that keeps the
  question in place, when archived versions are read, or when the prompt has no room for the pair). A thing that changed with time is told from a refutation and from a disagreement: when the
  accounts are not open and "changed" is the likeliest way the notes stand, the `conflict` decision is `changed`. Its hint is
  `CHANGED_HINT`: a question that asks about a time of its own (a day, a period, before, at first) is answered with what held
  then, any other with what the latest note tells and with what was before. There is no weighing, and what the notes tell of it is listed by day, with who says each, in at most four
  times the characters of one text (260 characters a line when the lines are too many for that): the two notes of a refutation and at most two others that differ, from the notes the answer
  reads, or with no text ruling the statement out the notes whose sentences would be set out. A note made of more sources gives a
  line for each of at most four of its raw copies (the latest of each origin), the paragraph closest to the question and to
  what differs; a piece of a judged text is added as the paragraph of a copy that holds half of its words, else as it is with no
  day, and when a copy cannot be read the paragraph of the note is added with no day. When only one note is read, the decision
  stays `changed` only with its list: with fewer than two lines (a note of one source that nothing rules out), a copy that cannot
  be read, no room for the list, or an answer step that cannot show it, the decision is `none` and the prompt is that of
  `none`. With two notes or more and no list, the hint goes alone. A pair shown as a refutation is also told to weigh the time each text speaks of when "changed" is
  likelier than "ruled_out".
  An error of
  `ask/together` keeps the order of the search and adds no hint. The `refute` decision records the path chosen, its score and
  the score of each text. With the option on, an answer costs about a quarter more and takes from a quarter to a
  third longer, and a light model may see contradictions that are not there; turn it on when a wiki often holds indirect facts in other notes
  that can rule out what a direct note states. In classic mode these checks are absent: code decides alone.
- **Update arcs (an extension).** When a document is filed, `match` also asks, in the same request, whether it amends, replaces or
  withdraws the notes whose sources it names or that share rare values with it (`classifier/update`, a Noul and a Choice each, at
  most 10 notes). Above 0.6 the code writes `changes` and `changed_by` in the frontmatter of both notes (`checked_on` on the
  others whose sources it names, only once the wiki has an arc and when it names those of at most 3 notes). At answer time the researcher reads, in code, the notes of the
  later documents after the notes they changed, inside the room of the notes, and a status line for each note with arcs; no LLM
  call is added. See the library guide, "Update arcs".
- **`relate` extends the preprint.** See-also links were outside the preprint;
  the paper describes them. The candidates also include up to 10 notes anywhere in the wiki
  that share rare values (codes, amounts, dates, names held by few notes) with the note, skipping notes that
  already have 12 See-also links; that is an extension of the paper. `relate_rare_values = false`
  (`OKF_RELATE_RARE_VALUES`) leaves them out (using only folder candidates).
- **Routing audit and taxonomy health (extensions, never automatic).** `wiki.audit_routes(min_confidence=0.7, apply=False)`
  (`llmwiki2 audit`, `POST /audit`) asks every note of the tree the same Choice among every folder as `route`, on the same
  state (`route_state`), never the LLM and never the per-level routing, and lists the notes whose top folder is not their
  own with a probability of at least `min_confidence`. That probability is the Choice's top probability, a scale the 0.7
  has not been recalibrated for. A folder below the note's own, or above it, is not a proposal: going deeper is a
  tidy-up, not a misroute (it was most of the wrong proposals measured), and going up would undo a plan or a split. So a
  proposal is only a move to another branch. A Choice that ends in "None of these", or fails, gives no proposal. It makes
  no LLM call, only classifier calls, and moves notes (with `move_note`) only with `apply`. `wiki.taxonomy_health()` (`llmwiki2 health`, `GET /taxonomy`) reads `log.md` alone, no model: per folder and
  month, the notes filed (Created, Merged, Revised lines), the "Created folder" lines under the folder and the lines
  ending `, routed by fallback` (the librarian writes that when the LLM fallback chose the folder). A folder laid
  out by `plan`, `plan_more` or `split` (its "Created folder" line ends `, by plan`, `, by plan_more` or `, by split`)
  is not counted as a new subfolder. A row is flagged when
  at least `min_filed` (5) notes were filed and (new subfolders + fallbacks) / filed is over `max_share` (0.3): a folder
  that keeps needing subfolders or the LLM, so its description or the thresholds deserve a look.
- **Batches are filed in windows of 50.** `ingest_many` (and so `sync`) takes the documents in windows of 50 and, per
  window, reads them, plans the folders (`plan`, or `plan_more` on a wiki that has folders; groups with `plan` set to
  `groups`, on a wiki that had no folders when the batch began) when two or more are to be filed, then summarizes and
  files them in order. A plan that fails (a model error, a reply that is no plan) is
  logged as a warning and the window goes on with the folders there are. A window with one document to file (the
  rest unchanged) makes no plan and goes as a single document.
- **Removals.** A document removed at its source is marked, its notes stay (`mark_removed`); `purge` (or `sync --purge-removed`) deletes it with its raw copies, archived versions and notes, and files the other documents of a fused note again from their raw copies on the same folders. The phrases of the document are gone because everything written from it is deleted, not because a check looked for them.
- **A batch is one session of the store.** `ingest_many` (so `sync` and `rebuild`) reads the tree whole once and then, per
  document, only the folders whose modification time changed (and `raw/`, and the index of origins, the same way), so the
  library's time per document stays almost the same as the wiki grows. What this means for hands and other programs: a
  note edited, added or moved by hand while a batch runs is respected, never overwritten. A note added or moved is seen
  by the next document; the content of a note edited in place counts for routing and comparisons from the next batch.
  The store writes a note only if its file is as it read or wrote it: the See-also links, the refresh of titles in
  See-also entries and the rewriting of links read the file again and apply to what is there. A document that must merge
  into a note changed in the meantime is not filed (no raw copy, no note): it is a `NoteChanged` result, counted as
  `conflicts` in the batch report and listed in the errors of a sync, and the next run files it. Rare values for `relate`
  are an inverted index kept between documents. `log.md` gets each line appended at the end (oldest first), a store keeps the last "Split" of each folder after reading the log once, so the log costs a line per change however long it is.
  The session follows the files' modification times, so do not put the bundle in a folder a client synchronizes
  (OneDrive, Dropbox, Google Drive) or on a network disk while a batch writes: those can change or round the times.
  The source can be there; the bundle should not (see "Keeping a wiki in step with a source" in the [library guide](../library/index.md)).
- **Split only after single documents.** `ingest`, `ingest_file` (each sheet of a spreadsheet counts as one), the
  server's `/ingest` and `/upload`, and a window with one document: when the document is created or merged in a folder
  that is at the first or second level (not the root, and only where its subfolders stay within `max_depth`) and holds 12 notes or more directly, with a multiple of 12 not tried
  yet, `split` gets one attempt. A window of several documents never splits: its plan has laid the folders out. The
  attempt is written in `log.md` as a "Split" line (`at 12 notes, 2 opened: ...`) also when it opens nothing or fails,
  and a new `Wiki` on the same bundle reads it, so it does not try again at that multiple, only at the next. A folder
  that is renamed or moved, or a deleted `log.md`, gets one more attempt. A failed split never fails the ingest.
- **Folders are created lazily.** A `New subfolder` route creates the folder,
  named by the LLM with `librarian/name_folder`, only when a new note is written
  into it. If step 3 merges instead, no folder is created, so a merge never
  leaves an empty folder.
- **A classifier outage never fails an ingest or a question** (the LLM must
  still be reachable). Any `ModelError` (HTTP failure after `OKF_CLASSIFIER_ATTEMPTS` tries, default 1, or a
  malformed answer) is logged as a warning and the classic LLM version of that
  hook decides. In the decisions, that step's `decider` is `llm`. A failed route
  also records `choice: "error"`, and a failed retrieval records
  `step: "select"`, both with `fallback: true`.
- **Route reads a deterministic state**, built from the source text and not from the
  LLM's summary, which differs on every run. A text that fits in
  `OKF_CLASSIFIER_STATE_CHARS` is read whole. A longer one is read as its own summary (or
  introduction), the list of its sections and the opening of each; without headings, as
  passages at even offsets. A custom `summarize` may set `Candidate.state` itself.
  For a source longer than twice `note_chars` the route reads sections and openings only, not the native summary (the
  state is still deterministic; `steps_crow.routing_state`), unless `summarize` set the state.
  **Limit (sources up to twice `note_chars`; longer ones skip the native summary):** the state of a source leads with its own summary (up to 40% of it),
  so a summary that misrepresents the document misleads the route. In a benchmark, a laboratory manual
  whose executive summary dwelt on customer complaints went to `/customers` in
  half the runs or more. The summary is still used, because a faithful one is the best
  short description of a long text.
- **The other decisions read a compact state**, not the full source: the title, the
  summary and the opening passage, up to `OKF_CLASSIFIER_STATE_CHARS` (6000).
  Consolidation also adds the existing note, up to half of
  `OKF_CLASSIFIER_REQUEST_CHARS`. For retrieval, the state is the question.

Known classifier weaknesses:

- **Literal reading.** It matches the wording of folder descriptions and note
  summaries, so vague descriptions route poorly. Keep them specific.
- **Numbers and dates.** It is less reliable at comparing figures, or at telling
  which of two dated statements is newer. That is why the merge text is written
  by the LLM and why an unsure consolidation becomes a new note.
- **Long, irrelevant state.** Extra text lowers accuracy. That is why decisions
  read the compact state instead of the whole source.

## Benchmarks

For corpus definitions, evaluation scripts, and reproducible benchmark results comparing CROW and classic mode as well as MultiHop-RAG, see [benchmarks/README.md](../../benchmarks/README.md).
