# Benchmarks

Measures of how the CROW filer decides, built during task 6 (stability and reproducibility of the decisions) and task 9
(a three-arm comparison on a larger corpus). They call real models and cost real money: each script prints its estimate
first, and `--dry-run` tries them for free.

## Corpora (`benchmarks/corpus/`)

| corpus | what | used for |
|---|---|---|
| `growth/` | 30 short synthetic documents (≤ 1.6k characters) for the Lumen demo wiki: existing topics, updates, ambiguous, new topics in groups; `labels.json` | stability and accuracy of the decisions on short documents |
| `t9a/`, `t9b/` | 60 short documents each (`a01-…`, `b01-…`), six simulated months of the Lumen roastery written blind from `t9-writing/` by two different models; `labels.json` merged from two blind annotators (`annotator-*.json`, rules in `t9_labels.py`); `manifest.json` gives each document its simulated month | with `growth/`, the 150 short documents of the three-arm comparison: placement, merges, new folders, folders with a single document |
| `t9-writing/` | what the writers and annotators of `t9a`/`t9b` were given: the demo tree, the facts true for every document, story A and story B (one per half), the labelling guide | rewriting or extending the halves the same way |
| `long2/` | 15 long documents (10-55 pages, up to 194k characters): several topics, a misleading native summary, revisions, a mailbox without headings; planted facts by position (`labels.json`: `facts`), written by `make_long2_corpus.py`. Some values are corrupted or contradicted on purpose | long documents: placement, merges, which facts survive into the notes |
| `deep/` | a three-level reorganisation of the demo wiki (`deep/base/`, built by `make_deep_demo.py`, no model) and 52 documents (the growth ones remapped plus 22 new, `make_deep_corpus.py`) | the routing fallback on a deep tree |
| `dup/` | a base wiki (`dup/base/`: the demo plus 66 generated notes) and 40 documents (`dup/docs/`): 15 duplicates, 10 contradictions, 10 traps (a shared value, a different subject) and 5 distractors, each paired with a note of the base; `labels.json` gives the pair, the slot, the values and, for contradictions, a question and the expected answer. Written by `make_dup_corpus.py` | See-also links between duplicates, answers that report both values of a contradiction, no false link on a trap |

The real corpora are not committed (licence and size): only the scripts that select them, the source and a pin.

| corpus | source and pin | selection |
|---|---|---|
| GitLab handbook, marketing (CC BY-SA 4.0) | https://gitlab.com/gitlab-com/content-sites/handbook, head `2c77a1f5b8c8a80cb7b5151ff11cfad84f98bfbb` | `t9_handbook_select.py`: pages first added from 2024-01-01, labels from the folder they were added in, renames as events |
| PostHog handbook (`contents/` is MIT) | https://github.com/PostHog/posthog.com, head `2c6eef5ed782311675b28993df3c70fbbcbf2372` | `posthog_select.py`: 120 pages of the handbook's folders (seed 9, at most 20 000 bytes, none at the root, no `_snippets`), labels from the folder the page is in at the head, `manifest.json` with the sha256 of every file |
| MultiEURLEX, Italian and English (CC BY 4.0) | https://huggingface.co/datasets/coastalcph/multi_eurlex, revision `d0318b7f68f43f7d77797437ce172d899254cd0f` (archive `data/multi_eurlex.tar.gz`; label names from `eurovoc_descriptors.json` of https://github.com/nlpaueb/multi-eurlex at `af2da31b54ca4272d880a46aee8dbbf346712e90`) | `eurlex_select.py`: 180 laws of the test split, the same celex ids in `eurlex-it` and `eurlex-en` (seed 9, 300 to 150 000 characters, at least a third over 20 000), labels from the first EUROVOC level-1 descriptor, `manifest.json` per language with the sha256 of every file |
| CUAD v1 contracts (CC BY 4.0) | https://zenodo.org/records/4595826, `CUAD_v1.zip`, sha256 `88b694d99007d39777fa44cd72daf8297773d285dc3eab0091ba32078888d18e` | `cuad_select.py`: 180 of the full-contract text files (seed 9, 300 to 150 000 characters, at least a third over 20 000), labels from the official contract type folder of the CUAD PDFs, `manifest.json` with the sha256 of every file |
| HMRC internal manuals (Open Government Licence v3.0) | https://www.gov.uk/hmrc-internal-manuals through the GOV.UK Content API; live source, so a local snapshot (its date and the sha256 of its files) is the pin | `hmrc_select.py`: builds the snapshot politely (2 requests a second), then 180 sections of 10 manuals (seed 9, 300 to 150 000 characters of text, at least a third over 20 000 if the snapshot has them), labels from the manual, `manifest.json` with the sha256 of every file |
| Enron mail | https://www.cs.cmu.edu/~enron/, `enron_mail_20150507.tar.gz`, sha256 `b3da1b3fe0369ec3140bb4fbce94702c33b7da810ec15d718b3fadf5cd748ca7` | `t9_enron_select.py`: one mailbox, the folders its owner made, labels from the folder |
| Enron mail, user folders across mailboxes (scale corpus) | same archive and sha256 as the Enron row above | `enron_folders_select.py`: the messages their owners filed in folders of their own (system folders left out, folders with at least 50 messages, duplicates by Message-ID or body dropped), the first N of one seeded shuffle (seed 9, N = 2 000; 1 000 is a prefix of 2 000), gold `/mailbox/folder`, `-manifest.json` with the sha256 of every file |
| Italian Wikipedia articles on diseases with an ICD-10 code (CC BY-SA 4.0, Wikipedia contributors) | live source (Wikidata SPARQL, property P494, plus the MediaWiki API of it.wikipedia.org), so the revision id and the sha256 of every article, in the manifest, are the pin | `itwiki_icd_select.py`: 600 articles of at least 1 500 characters (seed 9, at most 20% in one ICD-10 chapter, items with codes in several chapters dropped), gold `/chapter/block` of the WHO ICD-10 block list; polite download (at most one request a second, cached, resumable), stops at a block, `-manifest.json` with the article URL, revision id and sha256 of every file |
| Office and OpenDocument files (2,629: NapierOne and Common Crawl `CC-MAIN-2026-39`) | per file its sha256 and source: `office/SOURCES.md` | `office/fetch.py` fetches them; `office/measure.py` compares two versions of the readers on them, free |

## Scripts

- `stability.py` — files one or more corpora N times and reports agreement between runs and accuracy against the labels
  (`--corpus` repeated, `--only`, `--runs`, `--model`, `--concurrency`, `--base`, `--variant`, `--votes`, `--fallback-menu`,
  `--prompts`, `--keep`, `--recompute`, `--cache`, …; see its docstring).
- `note_facts.py` — which planted facts of `long2` survive into the kept wikis (recall by kind and position, beyond 100k,
  superseded values, invented numbers). Free.
- `filing_error.py` — filing errors per 150 short documents (E1-E6: wrong area, too high, new subject misfiled,
  superfluous folder, merge, out of place) from the runs of `stability.py` on `growth`, `t9a` and `t9b`, with the blind
  judgements of readers kept in `judgements/`; `cases` and `merge` add the choices of new runs. Free; see its docstring.
- `verdict.py` — the verdict between two series of runs: one-sided permutation tests on the runs (pair agreement as the
  series-mean pairwise ARI). Free.
- `replay.py` — a replay cache of model answers (`stability.py --cache llm classifier`), so a series pays only for the calls a
  variant changes.
- `ingest_parallel.py` — time and quality of `ingest_many` against the serial ingest.
- `make_long2_corpus.py`, `make_deep_demo.py`, `make_deep_corpus.py`, `make_dup_corpus.py` — generators (the corpora are
  committed; they are run only to change them; `--check` is free). `corpus_common.py` holds what they share.
- `t9_labels.py` — merges the two blind annotations of a synthetic half into one `labels.json`.
- `t9_handbook_select.py`, `t9_enron_select.py`, `posthog_select.py`, `eurlex_select.py`, `cuad_select.py`, `hmrc_select.py` — build the real corpora from their sources (above).
- `incremental.py` — files a corpus into an empty wiki with the library of its own tree, in one `ingest_many` or one `ingest`
  per document (`--mode crow|classic`, `--flow batch|single`, `--cache`, `--max-usd`, `--dry-run`; see its docstring).
- `incremental_score.py` — shape, cost and agreement with gold folders (AMI, pairwise F1) of the runs of `incremental.py`. Free.
- `retrieval.py` — CROW's `select` step on the final wiki of a run, for questions written about its documents. Costs a few calls
  per question; `--make-cases` is free.
- `growth.py` — tokens, cost and time per document of the runs of `incremental.py` as the wiki fills: slopes, blocks, fits. Free.
- `mhrag/` — MultiHop-RAG on questions never used in development: `select.py` draws the questions again from the dataset,
  `score.py` recomputes every figure of [its section](#multihop-rag-questions-never-used-in-development) from the answers and
  verdicts in `outputs.jsonl`. Free; see `mhrag/README.md`.

## Comparing with `main`: three arms, three models

A change is measured against **main classic**, **main CROW** and the **branch** (CROW), on **at least three writing models**,
and judged on all of them together: a result seen on one model alone neither promotes nor rejects a change. Run the arms
**at the same time** (providers and prices change during the day), each from its own tree:

    git worktree add --detach ../wt-main origin/main
    cp benchmarks/*.py ../wt-main/benchmarks/
    cp -r benchmarks/corpus ../wt-main/benchmarks/
    C="--corpus benchmarks/corpus/growth --corpus benchmarks/corpus/t9a --corpus benchmarks/corpus/t9b"
    for m in MODEL_1 MODEL_2 MODEL_3; do
      n=${m##*/}
      (cd ../wt-main && OKF_MODE=classic python -u benchmarks/stability.py --runs 2 --model $m $C --keep keep/main-classic-$n --out main-classic-$n.json) &
      (cd ../wt-main && OKF_MODE=crow python -u benchmarks/stability.py --runs 2 --model $m $C --keep keep/main-crow-$n --out main-crow-$n.json) &
      (OKF_MODE=crow python -u benchmarks/stability.py --runs 2 --model $m $C --keep keep/branch-crow-$n --out branch-crow-$n.json) &
    done
    wait

`verdict.py` gives the verdict between two series run on one corpus (default `growth`; `--corpus` for another), e.g.
`python benchmarks/verdict.py main-crow.json branch-crow.json`.

`stability.py` imports `llmw2` from its own tree (and exits otherwise): with an editable install of another checkout a
worktree run would measure the wrong code. For long documents use `--corpus benchmarks/corpus/long2 --keep DIR` and score
the kept wikis with `note_facts.py`. Compare costs as ratios between the arms and in **output tokens** (in the result JSON, per
operation), not in dollars alone: the price per token on OpenRouter can double between days.

On OpenRouter one model is often served by several providers, and they do not behave the same: one provider of a model
looped on merges until the output cap in our runs, while the others answered normally. Every line of the usage log
(`--keep` keeps it) records the provider; when the failures of a series gather on one provider, pin the others
for every arm (`OKF_LLM_PIN_PROVIDER` on the branch; 0.3.0 has no pin, so give main the same providers with
`OKF_LLM_EXTRA_BODY='{"provider": {"order": [...], "allow_fallbacks": false}}'`) rather than read the failures as an effect of the change.

## Incremental filing, retrieval and the PostHog corpus

`stability.py` files documents into the demo wiki and compares runs. `incremental.py` files a whole corpus into an **empty**
wiki, as a user who starts from a folder of documents would, and `incremental_score.py` and `retrieval.py` measure the result.
It uses the library's own steps and defaults, with no custom route and no prompt overrides, so it measures the code of the
tree it sits in. The two flows are the two ways to file: `--flow batch` is one `ingest_many` (the library's own windows, with
whatever it does before each), `--flow single` one `ingest` per document in the same order.

**The corpus.** The PostHog handbook has real nested folders to compare with. It is not committed (licence and size):

    git clone --filter=blob:none --no-checkout https://github.com/PostHog/posthog.com.git posthog-repo
    python benchmarks/posthog_select.py --repo posthog-repo --head 2c6eef5ed782311675b28993df3c70fbbcbf2372 --out posthog-corpus

`posthog-corpus/manifest.json` has the folder of every page (the gold) and the sha256 of every file: check it against a
rerun of the script. Any other folder of `.md` files works too; `--gold` takes `{file: folder}` or any manifest with a `docs`
list of `{file, folder}`.

**Three arms.** As above: main classic, main CROW and the branch (CROW), each from its own tree, the same models, at the same
time. The cache keeps what each arm asked, so an interrupted run goes on without paying twice, and keeps the original cost
of each call, so a rerun still reports what the run cost:

    C=$PWD/posthog-corpus R=$PWD/runs K=$PWD/cache     # absolute: the main arms run from another folder
    for m in MODEL_1 MODEL_2 MODEL_3; do
      n=${m##*/}
      for flow in batch single; do
        (cd ../wt-main && python -u benchmarks/incremental.py --corpus $C --out $R/main-classic-$flow-$n --mode classic --flow $flow --model $m --cache $K/main-classic-$n.json) &
        (cd ../wt-main && python -u benchmarks/incremental.py --corpus $C --out $R/main-crow-$flow-$n --mode crow --flow $flow --model $m --cache $K/main-crow-$n.json) &
        python -u benchmarks/incremental.py --corpus $C --out $R/branch-crow-$flow-$n --mode crow --flow $flow --model $m --cache $K/branch-crow-$n.json &
      done
    done
    wait

`--dry-run` tries any of them for free with fake models. `--limit N` keeps the first N documents; a run stops, and says so, once
the calls really made cost more than `--max-usd`. Each run folder holds `meta.json`, `docs.jsonl`, `calls.jsonl`,
`moves.jsonl` and `wiki/` (see the docstring). A document's final note is the one its ingest wrote, followed through the moves
logged after it, because folders are split and notes move after they are filed.

**Scoring.** Per model and flow, the runs of the three arms side by side, the costs as ratios of main classic:

    python benchmarks/incremental_score.py $R/*-batch-$n --gold $C/manifest.json --baseline $R/main-classic-batch-$n

It prints documents and errors, the share of notes below the first level, the largest folder, folders with one note, notes
at the root, AMI and pairwise co-location F1 against the gold, the cost per document (original cost of every call, replayed
ones included) and the cache hit rate. Reference: in the real folders, 30% of the PostHog pages sit in a folder that has
subfolders. Without gold it also gives the share of the notes in the largest folder, in folders of more than 50 notes, the
90th percentile of the notes in a folder, the deepest folder, the pool of the `match` and `relate` decisions (median, 90th
percentile, largest) and the documents whose routing was cut. `--gold-depth D` (repeatable) scores against the gold cut to its
first D levels as well, for a gold with nested folders.

**Runs that grow.** For wikis of hundreds or thousands of documents, `incremental.py` takes some more options (all work with
`--dry-run`):

    python benchmarks/incremental.py --corpus $C --out $R/grow --chunk 200 --stop-projected 1.3 --model $m
    python benchmarks/incremental.py --corpus $C --out $R/other-order --order-seed 1 --no-plan --model $m

- `--chunk N` files the documents in successive `ingest_many` of N, each on the tree the one before left, and leaves a
  snapshot `ckpt-<documents filed>/` after each (the logs so far, `moves.jsonl`, a copy of `wiki/`, and the `digest` of the wiki
  in its `meta.json`). `incremental_score.py` and `retrieval.py` read a snapshot like a run; a rerun with the same cache has the
  same digests, whatever the time says.
- `--stop-projected USD` (with `--chunk`) stops at the end of a chunk when the projected spend of the whole run, from the cost per
  document so far and its growth, is above USD. Costs here are the original ones, replayed calls included.
- `--order-seed S` files the documents in a seeded permutation instead of the name order; `--no-plan` files a batch with no plan
  of the folders (the other setting of the plan, `OKF_PLAN=groups`, is the environment's). Every replica of a run needs a
  cache of its own, or it repeats the answers of the first.
- `calls.jsonl` has, for each call, `filed` (documents filed before it, so with one document at a time the document it
  belongs to) and `phase` (`plan` for the calls that lay out folders). `meta.json` has the commit of the tree
  (`git rev-parse HEAD`), `dirty` and the hash of what differs from it, the plan setting, the pin of the provider and the
  calls per provider. A run whose `commit` is null or `dirty` is true does not name the library it measured.

`growth.py` reads such runs, or any run with a `usage.jsonl`, and prints per corpus the slope of the tokens per document over
the documents already filed (per 100), pooled over the corpora with a bootstrap interval, and with `--block N` the mean per
block with its interval and the linear and log-log fits over the blocks:

    python benchmarks/growth.py $R/C18-* $R/K18-* --block 200 --json growth.json

**Retrieval.** `retrieval.py` asks the library's `select` step, on a copy of a run's final wiki, a question for each of a
sample of its documents, and counts a hit when the document's final note is among the notes returned (also hit@1, hit@3, MRR
and the share answered through the LLM fallback; for CROW also `search@16`, the share of the questions whose note is in the 16
the search offers before the classifier reorders them: the ceiling of the rest). The questions are written by a model that
reads only the document:

    python benchmarks/retrieval.py --make-cases $C --n 60 --seed 9 --out cases.json
    python benchmarks/retrieval.py --make-cases $C --n 120 --range 0:200 --out early.json   # only the first 200 documents
    # one question per case, with benchmarks/judgements/retrieval-questions-prompt.md, into questions.json: [{id, question}]
    python benchmarks/retrieval.py --questions questions.json --cases cases.json $R/branch-crow-batch-$n $R/main-crow-batch-$n

Run it from the tree of the arm whose wikis it reads. The repository holds only the prompt: for a corpus that is not
committed, neither the questions (they quote the documents) nor the texts are, and the results name a question by its id.

## Professional corpora: laws, contracts, tax manuals

Three real professional corpora of 180 documents each, built from open sources by their selection scripts (table above):
MultiEURLEX laws in Italian and in English (the same laws in both, so the language is the only difference), CUAD contracts
and the HMRC internal manuals. Each manifest gives the reference folder of every document (the EUROVOC level-1 descriptor,
the contract type, the manual) and the sha256 of every file.

    python benchmarks/eurlex_select.py --archive multi_eurlex.tar.gz --names eurovoc_descriptors.json --out CORPORA
    python benchmarks/cuad_select.py --zip CUAD_v1.zip --out CORPORA
    python benchmarks/hmrc_select.py --snapshot hmrc-snapshot --out CORPORA

**A run with cloud models.** The writer and the classifier come from the settings (`OKF_CONFIG` pointing at a settings file
with the keys, or the `OKF_*` and `OPENROUTER_API_KEY` variables); nothing else is set, so the run measures the library's
defaults:

    export OKF_MODE=crow OKF_LLM_PROVIDER=openrouter OKF_LLM_MODEL=z-ai/glm-5.3-flash OKF_CLASSIFIER_PROVIDER=openrouter
    for c in eurlex-it eurlex-en cuad hmrc; do
      python -u benchmarks/incremental.py --corpus CORPORA/$c --out runs/branch-$c --mode crow --flow batch         --model $OKF_LLM_MODEL --cache cache/branch-$c.json --max-usd 0.5
    done
    python benchmarks/incremental_score.py runs/branch-hmrc --gold CORPORA/hmrc-manifest.json

Compare a change by running the same loop from the tree of each version (as in the three arms above) and scoring the runs
side by side. **Reference** of this branch, writer GLM 5.3 Flash and the Jev classifier, one run per corpus:

| corpus | folders | notes below the first level | largest folder | AMI | pairwise F1 |
|---|---|---|---|---|---|
| HMRC manuals | 35 | 93% | 18 | 0.674 | 0.442 |
| MultiEURLEX, Italian | 17 | 35% | 18 | 0.246 | 0.188 |
| MultiEURLEX, English | 17 | 16% | 39 | 0.237 | 0.223 |
| CUAD contracts | 12 | 6% | 29 | 0.603 | 0.441 |

The MultiEURLEX reference keeps the first of a law's EUROVOC descriptors only, so its AMI understates a tree that files a law
under another of its descriptors. The writer summarizes long sources, so the notes cover a part of each law or contract;
`omitted` lists the sections a note leaves out. One run per corpus: the share below the first level is what varies most
from one run to the next, as the plan of the folders does.

## CROW against classic on eleven corpora

The numbers of the banner at the top of the main README. Each corpus filed into an empty wiki in one batch (`--flow batch`)
twice, in CROW mode and in classic mode, from the same tree, with the same writer (GLM 5.3 Flash), seed and classifier
(Jev), one run per mode and corpus. Then 60 questions per corpus, each written blind from one document
with `judgements/retrieval-questions-prompt.md` on the cases of `retrieval.py --make-cases --n 60 --seed 9`, asked with
`retrieval.py --as-asked`: the notes each wiki would read to answer, chosen as `ask` chooses them (CROW: the wiki's search,
then the classifier reorders; classic: the LLM walks the folders).

- **Right note read**: share of the questions for which the note of the document the question was written from is among the
  notes read (at most 8). Questions with nothing to ask are left out before.
- **Seconds per document**: the time of the run over the documents filed. **LLM tokens**: input and output of the writer's
  calls per document (the classifier's apart). **Cost**: CROW's cost per document as a ratio of classic's, every call
  included (the classifier too): as the runs paid it, and with the writer's calls priced at its list price.

| corpus | documents | right note, CROW | right note, classic | seconds per document | LLM tokens per document | cost, as paid | cost, writer at list price |
|---|---|---|---|---|---|---|---|
| GitLab handbook | 151 | 100% | 78% | 18.2 vs 32.2 | 3,913 vs 11,648 | 0.99× | 0.58× |
| Synthetic personal brain (Italian) | 150 | 100% | 75% | 12.1 vs 24.7 | 2,317 vs 8,630 | 1.01× | 0.54× |
| Enron mail | 171 | 100% | 76% | 9.9 vs 19.1 | 1,700 vs 7,465 | 0.80× | 0.43× |
| HMRC manuals | 180 | 100% | 93% | 15.7 vs 23.6 | 2,830 vs 12,937 | 0.77× | 0.42× |
| MultiEURLEX, Italian | 180 | 100% | 90% | 23.3 vs 32.6 | 8,848 vs 17,146 | 1.15× | 0.72× |
| CUAD contracts | 180 | 100% | 55% | 36.8 vs 48.7 | 12,907 vs 24,487 | 0.99× | 0.69× |
| MultiEURLEX, English | 180 | 100% | 95% | 18.7 vs 26.3 | 6,487 vs 13,732 | 1.20× | 0.69× |
| PostHog handbook | 120 | 100% | 75% | 17.2 vs 28.5 | 3,736 vs 11,997 | 0.96× | 0.55× |
| Italian Wikibooks | 260 | 100% | 85% | 23.6 vs 39.1 | 5,982 vs 16,436 | 1.02× | 0.59× |
| Synthetic personal brain, larger (Italian) | 327 | 97% | 68% | 9.9 vs 22.4 | 2,080 vs 10,221 | 1.11× | 0.47× |
| Coffee corpus (`t9a` + `t9b`) | 120 | 98% | 83% | 13.5 vs 21.4 | 2,573 vs 8,557 | 1.02× | 0.56× |
| **all** | **2,019** | **99.5%** | **79.4%** | **18.0 vs 29.2** | **4,861 vs 13,227** | **1.02×** | **0.59×** |

Over the 656 questions the right note is read 99.5% of the time with CROW (95% Wilson interval 98.7 to 99.8) and 79.4% with
classic (76.2 to 82.3); the difference, +20.1 points, has a paired bootstrap interval of +16.9 to +23.3. CROW files a
document 1.62 times as fast and with 63% fewer LLM tokens. What that saves depends on the writer's price against the
classifier's: the runs paid the writer about a quarter of its list price (the cheapest providers), about what the classifier
costs per token, so the classifier's calls took what the LLM saved and the cost came out the same (1.02×); with the same
calls priced at the writer's list price CROW costs 0.59 times classic's (0.42 to 0.72 per corpus), and 0.77 and 0.82 times
with the list prices of two other writers (GLM 5.3, DeepSeek V4.1 Flash). The cost per document grows with the wiki in both
modes, as the folders and the notes to compare with grow: per 100 documents already filed, at the writer's list price, by
5.5% of classic's mean cost with CROW and 12.1% with classic; as paid, by 18% and 7%, since the classifier's calls (relevance
and links, which read more candidates as the wiki grows) are then half of CROW's cost. Classic missed 135 of the 656 questions: in 65 its walk of the folders read no note, in 70 it read other notes;
on the contracts it filed 97 of 180 in one broad folder and looked for them in the folders their names suggest. The gap in retrieval is the way each mode
picks the notes, not the wiki it built: CROW reads the 8 notes its search finds (classic reads 1.2 on average), and the
search alone (BM25, `crow.rerank` off, no model call) finds the right note 99.2% of the time on the CROW wikis and 98.9% on
the classic ones, first 92.4% and 92.1% of the time; the right note comes first with CROW's `ask` 92.4% of the time, with
classic's 72.6%. The wikis differ in their folders: against the reference folders of the ten corpora that have them, CROW's
are closer (AMI 0.53 against 0.41 on average, higher in nine). The two synthetic brains and the Italian
Wikibooks pages are not in this repository; the other corpora are built by the scripts above. Times are those of one run per mode on a shared
cloud provider, with other runs alongside in varying numbers; the summary of the source, the same work in both modes, took
a median time per output token within 0.81 to 1.09 of each other across corpora, so the load did not favour either mode.

## CROW as the wiki grows

**1,000 Enron mails** filed by their owners in their own folders (`enron_folders_select.py`, the first 1,000: 59
mailboxes, 190 folders, reference `/mailbox/folder`), in batches of 200 with a checkpoint after each (`--chunk 200`), the
same writer and classifier as above; one run per arm. Measures per document filed, in blocks of the documents already
filed (`growth.py --block`):

| documents filed | classifier tokens, CROW without the cap on candidates | CROW | classic LLM decision tokens | cost, CROW / classic (writer at list price) | right note read, CROW / classic |
|---|---|---|---|---|---|
| 0-200 | 6,500 | 5,600 | 5,375 | 0.48× | 100% / 76% |
| 200-400 | 14,300 | 9,400 | 7,229 | 0.49× | 100% / 64% |
| 400-600 | | 9,950 | 8,464 | 0.44× | 100% / 63% |
| 800-1,000 | | 10,900 | 10,190 | 0.41× | 100% / 60% |

Without the cap on the candidates of `match` and `relate` the classifier's tokens per document grew by about 4,000 every
100 documents (that run stopped at 400, its projected spend over the limit); with it they grow by about 160 every 100
documents after the first 400, half of it in routing, which the cap does not touch. The writer's tokens per document
follow the documents (classic's identical summaries rise as much); classic's decision tokens keep growing. Over the 1,000
documents CROW's cost per document rose 1.4 times, classic's 1.6 times; the ratio went from 0.48 to 0.41 and then held.
Routing at 1,000 documents, with 190 reference folders and at most 10 top-level ones: 80% of the documents by the one
choice among every folder, 4% by the LLM after the per-level walk, and 9% filed where the cap on top-level folders sent
them (14% in the last 200), against 95%, 0.7% and 2% on the eleven smaller corpora. The right note read is
for 107 questions written from the first 200 documents and asked again at each checkpoint. CROW's folders against the
reference: AMI 0.25 at 400 and at 1,000, classic 0.21 and 0.22. At the price the runs paid for the writer, CROW cost 1.15
times classic per document at 800-1,000.

**Repeated runs.** On Enron, GitLab and HMRC, two more runs of each mode (one in another filing order, `--order-seed`),
each with its own cache: CROW's folders agree more with the reference than classic's in all six pairs, CROW read the right
note for every question in every run, classic between 64% and 90%. Two runs of the same code share about half of their
See-also links: compare links on samples judged blind, not link by link.

**Without the plan.** `--no-plan` files a batch with no plan of the folders: on an empty wiki every note ends in one folder
(AMI 0 on all three corpora), at two to three times the cost; `plan="groups"` (groups made in code) gives much less even
folders than the writer's plan. The folders come from the writer's plan; the classifier files within it.

**Questions without the document's words.** The Enron questions rewritten (98 of the 107) with no name, number or rare word of the
document: the search alone puts the right note in the first three 89% of the time at 400 documents, `ask` with the
classifier's reordering 96%; at 1,000 documents 83% and 93%. The note ranked first is the search's (the reordering keeps
it), and it is right less often as the wiki grows: 85% at 200 documents, 68% at 1,000.

## Results of 0.6.0: CROW against CROW 0.5.0 and classic

The PostHog corpus above (120 pages, 30 real folders), filed into an empty wiki in one batch (`--flow batch`), with two
writing models and Jev as the classifier. Three arms: **classic** (the LLM routes, one level at a time), **CROW 0.5.0** (the
classifier walks the folders one level at a time) and **CROW 0.6.0** (one Choice among every folder, a plan of the folders
before each batch window). One run per arm and model.

What the columns measure:

- **AMI**: adjusted mutual information between the folder each page's note ends in and the page's real folder. 0 is no
  better than chance, 1 is the real tree; it does not reward many small folders.
- **F1**: pairwise co-location. For every pair of pages, are they in the same folder in the wiki and in the real tree?
  F1 of those pairs; it falls both when one folder swallows unrelated pages and when related pages are scattered.
- **Below the first level**: share of notes in a folder at depth 2 or deeper. In the real tree, 30% of the pages sit in a
  folder that has subfolders.
- **Folders** (in brackets, those with one note) and **largest folder**: notes in the biggest one.
- **Cost**: cost per document, as a ratio of classic with the same model (every call at its original cost).
- **Retrieval**: share of 60 questions, each written blind from one page, for which `select` returns that page's note among
  the 8 it reads. One question is 1.7 points.

| Model | Arm | AMI | F1 | Below the first level | Folders (one note) | Largest folder | Cost | Retrieval |
|---|---|---|---|---|---|---|---|---|
| DeepSeek v4.1 flash | classic | 0.39 | 0.33 | 42% | 40 (19) | 21 | 1 | 97% |
| | CROW 0.5.0 | 0.43 | 0.32 | 3% | 15 (3) | 35 | 0.52× | 98% |
| | **CROW 0.6.0** | **0.51** | **0.45** | 53% | 23 (2) | 16 | **0.45×** | 93% |
| GLM 5.3 flash | classic | 0.41 | 0.30 | 21% | 23 (8) | 42 | 1 | 98% |
| | CROW 0.5.0 | 0.38 | 0.29 | 0% | 11 (0) | 39 | 0.75× | 98% |
| | **CROW 0.6.0** | **0.51** | **0.42** | 29% | 17 (0) | 26 | **0.65×** | 97% |

The differences:

- **Against CROW 0.5.0.** Agreement with the real folders is higher with both models (AMI +0.07 and +0.14, F1 +0.13 with
  both) at 0.86 to 0.87 times the cost. 0.5.0 never opened a second level from an empty wiki (0% to 3% of the notes below
  the first level, the largest folder holding 35 to 39 notes); 0.6.0 puts 29% to 53% there, around the real tree's 30%.
- **Against classic.** Classic also builds a deeper tree, but with DeepSeek half of its 40 folders hold one note; 0.6.0
  agrees more with the real folders (AMI +0.11 to +0.12) at 0.45 to 0.65 times its cost.
- **Retrieval** is between 93% and 98% for every arm. The lowest, CROW 0.6.0 with DeepSeek, is 3 questions of 60 below
  0.5.0, within what one run can show; retrieval at this size is near its ceiling and tells the trees apart little.

On four corpora (the coffee corpus, Enron, the GitLab and PostHog handbooks), on an empty and a full wiki, in batches and
with single documents, CROW 0.6.0 against 0.5.0 is summarised in [docs/wiki/crow.md](../docs/wiki/crow.md#measured-with-the-flat-routing).
To run the table again: the three arms and the scoring above, with `--gold posthog-corpus/manifest.json` and
`--baseline` the classic run of the same model.

## Filing errors judged by readers

The main measure of the comparison on short documents is `filing_error.py`: errors per 150 documents, summed over six
kinds, with the LLM fallbacks beside them as a cost. Labels cannot say everything (a document filed in an unexpected
folder may still be where a reader would look for it), so the doubtful choices are judged blind by two fresh models with
the prompts of `judgements/` and stored by document and folder: a new run pays only for the choices nobody judged yet.

    python benchmarks/filing_error.py score "main classic=main-classic-{m}.json" "main crow=main-crow-{m}.json" \
        "branch=branch-crow-{m}.json" --models MODEL_1,MODEL_2,MODEL_3
    python benchmarks/filing_error.py cases judge/ branch-crow-MODEL_1.json=keep/branch-crow-MODEL_1 ...
    # two judges, separately: judge/readers.json with judgements/reader-prompt.md, judge/purity.json with purity-prompt.md
    python benchmarks/filing_error.py merge judge/ answers-1.json answers-2.json

The `not judged` column says how many choices of a run still wait for a judgement; judge them before reading the table.
The stored judgements come from blind Opus judges (two per case, a document out of place when either says so); judges
of another family give comparable numbers only once they agree with these on a sample of the stored cases.

## How much it has been tested

The line at the top of the README is counted from our run logs across library versions 0.7 to 2.0, CROW mode only
(competitors, baselines, the older classic filer, dry or mock runs, pilots and failed calls excluded):

- **Benchmarks and corpora.** LoCoMo (all 1,986 questions), LongMemEval, MultiHop-RAG and MemoryAgentBench (subsets); 11
  real-document corpora: CUAD contracts, MultiEURLEX (Italian and English) and EUR-Lex acts, HMRC internal manuals, IETF RFCs,
  PubMed Central articles, Italian Wikipedia disease pages, the GitLab and PostHog handbooks, Enron email, MultiHop-RAG news,
  LoCoMo and LongMemEval chat histories, Italian Wikibooks.
- **Document filings** (45,588): one document filed with fresh model calls by one model and configuration in one run. Filings
  replayed from a cache are not counted; a document filed again in another run counts again.
- **Model answers** (63,352): one answer written by an LLM for one question in one run and configuration, development runs
  included.
- **Distinct questions** (3,724): distinct benchmark question ids (LoCoMo 1,986, MultiHop-RAG 622, NowThen 473,
  MemoryAgentBench 400, LongMemEval 243).
- **Tokens** (3.47 billion, about 1.24 million requests): the model provider's account-wide usage over all our API keys and both workspaces, for this project's keys only (another project's key excluded). It covers everything the test runs sent to cloud models, including the judges and the baseline arms run with the same keys; local models are not in it.
- **Models** (14): the LLMs that filed documents or wrote answers, 9 cloud and 5 local.
- **Process kills** (5,800): forced terminations of the writing process, at a random moment or during a write, in 29
  campaigns of 200. One campaign, on an intermediate build, lost 390 confirmed writes; the 15 campaigns after it, the final
  code included, lost none and duplicated none.

The README rounds up with "nearly"; the exact figures are the ones above.

## MultiHop-RAG: questions never used in development

The one benchmark in this repository that is third-party, public and measured on questions we never looked at while developing
CROW. [MultiHop-RAG](https://github.com/yixuantt/MultiHop-RAG) asks questions whose answer needs several of its 609 news articles
(inference, comparison, temporal, and null questions that have no answer in the corpus).

**Questions.** 222 drawn from the 2,156 questions left once the 400 we used in development are taken out (0 overlap by id and by
text), in proportion to the four types: 71 inference, 74 comparison, 51 temporal, 26 null. `mhrag/select.py` draws them again from
the dataset with its seed; the dataset is not in this repository, only its link and the sha256 of its files in `mhrag/SHA256SUMS`.
Once drawn, these 222 count as used: the next measure draws from the 1,934 left.

**Arms.**
- **CROW:** `Wiki.ask` with the library's defaults (sources on, classifier reordering, update arcs, up to 8 notes), the wiki
  filed from the 609 articles by `Wiki.ingest` with GLM 5.3 Flash as the writer, Jev 1.13 as the classifier and bge-m3 as the
  embedder (582 notes); each question asked on the day of the last article.
- **BM25:** chunks of 1,500 characters, the best 8 by BM25, at most 24,000 characters, and a plain reader prompt that asks for
  a short answer or "Insufficient information".
- **Readers:** the same three for both arms: DeepSeek V4.1 Flash, GLM 5.3 Flash (minimal reasoning) and GPT-4o mini.
- The budget is not the same: CROW used its own default, a prompt of about 49,400 characters at the median (26,900 to 89,900),
  against about 11,300 for BM25.

**Judge.** Claude Haiku 5.5 at temperature 0 with a symmetric rubric whose prompt does not name the system; the same answer
gets the same verdict in every arm. An answerable question counts as right only if judged correct (an abstention is wrong);
a null question only if the answer abstains; an empty answer is wrong.

**Analysis, fixed before the first answer.** For each question, the mean over the three readers of (CROW right − other arm
right); a paired bootstrap 95% interval (10,000 resamples) and a two-sided sign-permutation test (10,000), seeds in `mhrag/score.py`;
Holm's correction over the plan's two primary comparisons. The plan had a second primary comparison, against another memory
library run with the same writer and readers; it showed no demonstrated difference and, as a comparison with a named product,
is not published here. An independent reviewer recomputed the primary result with their own code and drew the same 222
questions again with their own sampler.

### Result

| | DeepSeek | GLM | GPT-4o mini | mean |
|---|---|---|---|---|
| CROW `ask`, right | 82.4% | 80.6% | 82.4% | **81.8%** |
| BM25 + reader, right | 72.1% | 75.7% | 75.7% | **74.5%** |
| difference | +10.4 [+4.5, +16.2] | +5.0 [−1.4, +11.3] | +6.8 [+1.4, +12.2] | **+7.4 [+3.2, +11.7]**, p = 0.003 (Holm) |

Per reader the intervals are not corrected; with GLM the difference is not significant.

**Where the gain is** (analysis made after the run; 95% intervals by normal approximation, no test). The 196 answerable questions
split into 116 yes/no questions and 80 others:

| | CROW | BM25 | difference |
|---|---|---|---|
| yes/no (116) | 69.3% | 56.6% | +12.6 [+5.5, +19.8] |
| other answerable (80) | 94.6% | 92.1% | +2.5 [−2.9, +7.9] |
| net score (+1 right, −1 wrong, 0 abstained; a null question +1 if abstained, else −1) | | | −0.6 [−7.5, +6.3] |

CROW's `ask` almost never abstains: 7 abstentions on the 588 answerable question-reader pairs, against 113 for BM25's prompt.
Where BM25 abstained on a yes/no question, CROW answered and was right 56% of the time. So the gain is in answering instead of
abstaining, on questions where a guess earns about half the points; scored with a penalty for wrong answers, there is none.

By type (mean of the three readers): inference 98.1% against 94.8%, comparison 70.3% against 61.7%, temporal 67.3% against
51.6%, null 98.7% against 100%. (This table comes from a script written during the run, before the answers existed, with the
scorer's rules.)

### What it costs, and what goes wrong

| | DeepSeek | GLM | GPT-4o mini |
|---|---|---|---|
| confident wrong answers, CROW (of 196 answerable) | 36 (18.4%) | 36 (18.4%) | 37 (18.9%) |
| confident wrong answers, BM25 | 9 (4.6%) | 23 (11.7%) | 25 (12.8%) |
| answers to null questions that did not abstain, CROW / BM25 (of 26) | 0 / 0 | 0 / 0 | 1 / 0 |
| input / output tokens per question, CROW (reader, classifier and embedding) | 17,005 / 618 | 17,019 / 629 | 16,838 / 506 |
| input / output tokens per question, BM25 | 2,659 / 4 | 2,639 / 9 | 2,606 / 2 |
| latency p50 / p95, CROW (the whole `Wiki.ask`) | 3.5 / 6.7 s | 3.0 / 6.2 s | 3.9 / 6.2 s |
| latency p50 / p95, BM25 (retrieval and reader) | 0.6 / 0.9 s | 0.6 / 1.1 s | 0.7 / 1.0 s |

- **Cost.** A CROW answer cost 4.9 to 6.9 times a BM25 answer with the same reader, as paid (provider caching included), CROW's
  two classifier calls included. Most of it is the reader's input: the bodies of the 8 notes read, which are long on this corpus
  (about 4,800 characters each).
- **Confident wrong answers.** All of CROW's are comparison and temporal questions, 100 of 109 with a yes or no gold answer;
  many argue with the premise of the question ("The notes do not support the framing…"), which the rubric scores as wrong.
- **Empty answers.** 4 of CROW's answers with GLM were empty and counted wrong; `ask` lets them through today.
- **Search alone.** `Wiki.search` (8 hits with their passages) with the plain reader prompt and GLM answered 76.6%: level with
  BM25 (+0.9 [−5.0, +6.8]) and below CROW's `ask` (−4.1 [−9.9, +1.8]). The gain is not in the search alone.
- **Sources off.** Replaying the CROW answers with `answer_sources` off, with the library and no model call: the prompts came out
  0.1 to 0.2% shorter, since the notes take back the passages' room, and held 17% fewer of the facts the gold answers need. Not
  a cheaper setting.

### The judge, read by hand

An independent reviewer read 30 verdicts drawn in strata (CROW wrong on yes/no questions, CROW right without the gold word first,
open questions, nulls, the other arm) and agreed with 28. Of the two others, one looks wrong against CROW and one is ambiguous.
CROW's answers are long (about 1,000 to 1,200 characters at the median) and the others short, so only CROW's expose nuances to the
judge, in both directions. The reviewer's estimate: 2 to 7 verdicts of 666 would move towards CROW, which would widen the gap
over BM25, not close it.

### Limits

- One ingestion and one writer; one judge model; three readers.
- CROW ran with its own defaults, including a larger prompt than the baseline's budget.
- The gain over BM25 depends on the answer policy (answer against abstain) as much as on what is retrieved; we report the net
  score next to it for that reason.
- The outputs in `mhrag/outputs.jsonl` (one line per question, arm and reader: the answer, the verdict, tokens and latency) let anyone
  recompute every number above but three: the cost ratio (the outputs carry tokens, not prices), the replay with the sources off
  (it needs the wiki) and the hand reading of the verdicts. They carry no question or article text, which the dataset gives by
  question id; `mhrag/README.md` says how to run the scripts.

## What the repository does not score

Links between duplicates and answers to contradictions on the `dup` corpus, revisions and the real corpora were scored
by a harness that is not in the repository (the `dup` corpus is filed and asked by it, not by `stability.py`). A series
run with `--keep` saves what they read (the final wikis, the usage logs and the raw JSON), so it can be scored later.

## Known limits of the measures

- The synthetic corpora are generated. The facts of `long2` are exact strings, so a note that copies the source (a 72k note
  for a 71k document) finds them all: read `recall_headline_summarized` with `note_ratio` and `copied_share`, not
  `fact_recall` alone. A paraphrased fact ("2.9k €") counts as lost, and a value written differently ("€108.00" and "€108")
  or computed from the source (a percentage, a sum) counts as invented: check `invented_numbers` by hand against the source.
- With 5 runs per side only large effects are visible; 10+10 for decisions on the growth corpus, 4+4 at least on `long2`.
- Labels are strict: `folder_accuracy` counts a subfolder of the right folder as wrong (`folder_prefix_accuracy` does not),
  and `new_accuracy` counts any created folder, single-document ones included. CROW opens subfolders more often than
  classic, so read exact-folder accuracy next to the prefix one.
- The readers' test (a judge sees a document's title and opening and the folder tree, and picks two folders) counts strictly:
  the pick must be the document's folder, or, in the lenient count, one of its ancestors. That favours flat trees, which have
  few folders to choose among; read it next to the placement judgement, never alone.
- True retrieval saturates: on wikis of 120 to 450 notes `select` finds the right note in about 93% to 100% of the questions for
  every arm, so it separates arms only when something goes wrong, not by how well a tree is organised.
- Incremental runs are one run per arm and model, not repeated: only large differences count, and a difference seen on one
  model alone neither promotes nor rejects a change. The agreement with the gold depends on the gold being the only good
  tree: a page can be where a reader would look for it and still count as a miss.
- The labels of `t9a`/`t9b` come from two annotators; where they disagreed the document is `ambiguous` and either answer
  counts as right.
