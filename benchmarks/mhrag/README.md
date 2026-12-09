# MultiHop-RAG: questions never used in development

Every MultiHop-RAG figure quoted in the main README can be recomputed from the files in this folder. Python 3.11, standard
library only, no network, no model call.

[MultiHop-RAG](https://github.com/yixuantt/MultiHop-RAG) is a third-party, public benchmark of questions whose answer needs
several of 609 news articles (types: inference, comparison, temporal, and null questions with no answer in the corpus). We drew
222 of its 2,556 questions, none of which was used while developing CROW, and compared CROW's `Wiki.ask` with BM25 plus a plain
reader prompt, with the same three readers for both arms (DeepSeek V4.1 Flash, GLM 5.3 Flash, GPT-4o mini). A seventh run
answers with CROW's `Wiki.search` hits (passages included) and the plain reader prompt, with GLM only.

## Files

| file | what it is |
|---|---|
| `select.py` | draws the 222 questions again from the dataset and checks them against `questions.json` |
| `questions.json` | the 222 question ids (index into `MultiHopRAG.json`), their type, and whether the gold answer is a plain yes or no (the flag used by the yes/no split) |
| `dev-ids.json` | the 400 ids used in development, excluded from the draw |
| `outputs.jsonl` | one line per (arm, reader, question): the answer, the judge's verdict, empty and error flags, tokens in and out, latency in ms, and the prompt or context size in characters. 1,554 lines: arms `crow` and `bm25` with three readers, `crowsearch` with `glm` |
| `score.py` | recomputes every figure from `questions.json` and `outputs.jsonl`; prints them and writes `score-results.json` |
| `SHA256SUMS` | sha256 of the dataset files |

The tokens of a `crow` line are those of the whole call chain behind that answer (reader, classifier and embedding calls); those
of a `bm25` line are the reader's. Latency is the whole `Wiki.ask` for `crow`, and retrieval plus reader for the others.

## The dataset

It is not redistributed here. Download `MultiHopRAG.json` and `corpus.json` from https://github.com/yixuantt/MultiHop-RAG and
check them with `sha256sum -c SHA256SUMS` from the folder that holds them (the first line of that file is a comment).

## Run

```
python select.py PATH/TO/MultiHopRAG.json    # checks the dataset's sha256, draws the 222 ids, compares with questions.json
python score.py                              # prints every figure, writes score-results.json
```

`select.py` draws with seed 20261205: quotas proportional to the four types over the whole file (71 inference, 74 comparison,
51 temporal, 26 null), then a draw without replacement per type, excluding the ids in `dev-ids.json` and any question whose text
equals a development question's (2,156 remain). It exits with an error if the draw differs from `questions.json`.

## Scoring rules

- An answerable question is right when the judge's verdict is `CORRECT`; a null question is right when the verdict is `ABSTAIN`.
- An empty answer (verdict `EMPTY`) or an error is wrong.
- The judge was a model at temperature 0 with a symmetric rubric whose prompt does not name the system; the same answer gets the
  same verdict in every arm. The verdicts are in `outputs.jsonl`; the judge itself is not run by these scripts.
- Primary result: for each question, the mean over the three readers of (CROW right minus BM25 right); a paired bootstrap 95%
  interval (10,000 resamples, seed 20261206) and a two-sided sign-permutation p-value (10,000, seed 20261207). Holm-Bonferroni
  adjusted across the two planned primary comparisons (`min(1, 2 * p)`), reported next to the raw p-value.
- The yes/no split and the net score (+1 right, -1 wrong, 0 abstained; a null question +1 if abstained, else -1) are descriptive
  and use a normal-approximation interval (mean plus or minus 1.96 standard errors), without a test.

## What is not here

Cost figures, the ingestion of the corpus into CROW's wiki, the replay with `answer_sources` off, and the independent audit of
30 verdicts are not recomputable from these files. The answers are the models' own; where they quote the articles, the quotes
are short.

The code in this folder is AGPL-3.0-or-later. The MultiHop-RAG dataset is published under ODC-BY 1.0 (Open Data Commons Attribution
License 1.0; the upstream repository carries no separate LICENSE file), and the underlying news articles remain subject to their
publishers' copyright and are not redistributed here.
