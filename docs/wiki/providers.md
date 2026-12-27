# Providers

The wiki talks to two kinds of model. The **LLM** writes notes, merges, folder
names and answers, through any OpenAI-compatible `/chat/completions` endpoint:
no SDK and no gateway, so changing provider or model is a setting. The
**classifier** takes the decisions in CROW mode ([crow.md](crow.md)) through the
System One API. Each model's calls are counted in their own token ledger.

## Where settings come from

Later sources win:

1. defaults;
2. the settings file `~/.config/llm-wiki/config.json` (`$XDG_CONFIG_HOME`, or
   any file named by `OKF_CONFIG`), written by the web page's **Settings** and
   by `llmwiki2 setup`, readable by its owner only;
3. `OKF_*` variables and the provider's key variable (and a `.env` file in the
   current folder, for the CLI: see below);
4. `--bundle` and `--mode` on the command line.

The CLI and `llmwiki2 serve` read all four. `Wiki.from_env()` reads only the
environment: a program using the library is configured by that program. A
field set by the environment or a flag shows as locked on the settings page.

From `.env` the CLI takes only those variables, says on the terminal which it
read and from where, and leaves out `OKF_CONFIG` and an address
(`OKF_LLM_BASE_URL` and the others) that would receive a key of your
environment: a folder you got from someone else must not choose where your keys
go. It can still choose the model and the server your text goes to: the line on
the terminal names that server, so read it, or delete the `.env`, before you use
the wiki in such a folder. `llmwiki2 mcp` reads no `.env`, because the client starts it in whatever
folder it is working in: set its variables in the client's configuration of the
server, or use the settings file.

Any web page you visit can send requests to a server on your machine, so the
server refuses every cross-site request that changes something (a browser
always says where a request comes from; curl and scripts are not affected),
and a server bound to localhost, the default, answers only requests addressed
to `localhost`, `127.0.0.1` or `[::1]` (against DNS rebinding).

The settings page can change settings only from the machine the server runs
on: requests must come from a loopback address, name a loopback host (against
DNS rebinding) and, from a browser, be same-origin (against other sites posting
to it). Behind Docker every request comes from outside the container, so the
page shows the settings from `.env` without changing them. Behind a reverse proxy on the same machine every request looks
local (nginx's default `proxy_pass http://127.0.0.1:8000` sends no forwarding header and rewrites `Host`, so a request through it looks local): set `OKF_LOCK_SETTINGS=1` and nobody can change the settings from the page,
and have the proxy send the original `Host` and `X-Forwarded-For`. Keys are never sent
back to the page, only their last four characters.

Each model keeps, per provider, its key, model and address: switching the LLM
to a local server and back to OpenRouter brings back the OpenRouter key and
model (they wait under `"remembered"` in the settings file). A key only ever goes
to the provider it was saved for, and is dropped when its server address
changes. This holds when `OKF_LLM_PROVIDER` or `OKF_CLASSIFIER_PROVIDER` names
another provider than the file: the wiki uses what was saved for that one, the
page and `setup` save for it, and the file goes on naming its own. It holds too
when `OKF_LLM_BASE_URL`, `OKF_CLASSIFIER_BASE_URL` or `OKF_EMBEDDER_BASE_URL`
names another address: give that server's key in the environment as well
(`OKF_LLM_API_KEY` and the others), or type it on the page or in `setup` while the
variable is set, and it is kept with that address, in place of the key and address
the file had for that provider. An OpenRouter or OrcaRouter key saved for
either model serves both, at that router's own address.

Settings that leave a needed key out are refused, saying which key and where it
goes: the LLM's when its provider takes one (OpenRouter, OrcaRouter, OpenAI, Gemini), and in
CROW mode the classifier's unless it runs on a local server. The same message
stops an ingest or a question when a key is still missing (an older settings
file), or when the classifier's provider refuses its key: the wiki never falls
back to classic mode without saying so. Slow or failing classifier calls still
fall back to the LLM, one decision at a time.

## The LLM

| Variable | Default | Meaning |
|---|---|---|
| `OKF_LLM_PROVIDER` | `openrouter` | a preset below, or `custom` |
| `OKF_LLM_MODEL` | the provider's first model | as the provider names it |
| `OKF_LLM_BASE_URL` | the provider's | required for `custom` |
| `OKF_LLM_API_KEY` | the provider's key variable | Bearer token; wins over the provider's variable |
| `OKF_LLM_TEMPERATURE` | `0.1` | |
| `OKF_LLM_SEED` | — | sent with every request when set |
| `OKF_LLM_PIN_PROVIDER` | — | OpenRouter only, comma-separated: only these providers answer, in order, with no fallback |
| `OKF_LLM_TIMEOUT` | `120` | seconds per request |
| `OKF_LLM_READ_CHARS` | by provider | characters one request may hold, text and rules together (at least 8000): 100000 on OpenRouter, OrcaRouter, OpenAI and Gemini, 16000 on custom. On Ollama, when it is not set, the wiki reads the model's `num_ctx` once as it opens (`/api/show`) and lowers the 16000 default when a call at 16000 would not fit at about 3.5 characters a token (about 11200 for 4096 tokens; from 8192 on, or when unknown, it stays 16000). Longer sources are read in parts. Set by hand with Ollama, the model's `num_ctx` must hold it: testing the model in the settings page warns when it is smaller |
| `OKF_LLM_EXTRA_BODY` | — | JSON merged into every request, e.g. OpenRouter provider pinning |

| Provider | Base URL | Key variable | Default model |
|---|---|---|---|
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | `deepseek/deepseek-v4.1-flash` |
| `orcarouter` | `https://api.orcarouter.ai/v1` | `ORCAROUTER_API_KEY` | `deepseek/deepseek-v4.1-flash` |
| `openai` | `https://api.openai.com/v1` | `OPENAI_API_KEY` | `gpt-6-luna` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` | `gemini-3.8-flash` |
| `ollama` | `http://localhost:11434/v1` | none | `gemma4` |
| `custom` | `OKF_LLM_BASE_URL` | `OKF_LLM_API_KEY`, if it wants one | `OKF_LLM_MODEL` |

`custom` covers every other OpenAI-compatible server: vLLM, LM Studio,
llama.cpp's server, a gateway such as LiteLLM or Bifrost if you run one.
Presets live in `PROVIDERS` in `src/llmw2/config.py`; adding one is one line.
Their models are only defaults and suggestions: the settings page also lists
the models the provider offers right now (`GET {base_url}/models`).

The client sends `POST {base_url}/chat/completions` (up to 3 attempts on 408,
429, 500, 502-504, 529) and asks once more if a JSON reply does not validate.
Costs are recorded when the provider reports them in the `usage` block, as
OpenRouter does, and OrcaRouter when asked: the wiki sends it the header
`X-OrcaRouter-Include-Cost`. `--max-cost` counts only the costs reported.

### OrcaRouter

One [OrcaRouter](https://www.orcarouter.ai) key serves both models:

```bash
export OKF_LLM_PROVIDER=orcarouter OKF_CLASSIFIER_PROVIDER=orcarouter ORCAROUTER_API_KEY=sk-orca-...
```

Set both providers: with the first alone the classifier stays on OpenRouter and
needs a key there, and CROW mode says so and does not start without it.
`llmwiki2 setup` and the settings page put the classifier on OrcaRouter too,
when it has no key where it is.

The default model is the same as on OpenRouter. `orcarouter/auto` picks a model
for each request, which has its price: the notes of one wiki may be written by
different models, in different styles; the cost of a request is known only after
it; the same document may not be filed twice in the same way. In `by_model` it
is one line, `llm:orcarouter/auto`, and the usage log says in `answered_by`
which model answered.

Thinking is turned off with `reasoning_effort: none`, and asked at the least of
a model that refuses that. A model may ignore it without saying so
(`google/gemini-3.8-flash` does there): its thinking is then paid on every
call, so look at the output tokens of a model that is not among the suggestions.
With `orcarouter/auto`, once a model has refused it, every later request asks for
the least instead, whichever model answers, until the wiki is opened again.

**Output cap.** Every call the steps make through `ctx.ask_json` and `ctx.ask_text` carries
a limit on the reply (`max_tokens`; `max_completion_tokens` on OpenAI): 3 times the length
asked for at 3.5 characters a token, at least 1024 tokens, so a note of `note_chars` 10000 may
take 8572. With `note_length` `proportional` (`OKF_NOTE_LENGTH`, the default; `fixed` keeps the old cap) the note
of a long source is about a quarter of it, at least `note_chars` and at most what a call holds (45000), and
the caps of `summarize_combine` and `merge` follow it. The one-call summary of a source longer than `note_chars` takes its length from the
source instead, since a summary needs no cap below its source. A model that may think (reasoning on, or a provider with no switch to turn it off)
gets 32000 more tokens, since thinking counts against the limit. A reply cut at the limit is
asked once more, shorter, and a second cut fails the source with a `ModelError`. A provider that
refuses the field (a vLLM whose context is too small, say) is asked again without it, and
later requests leave it out. The limit is not part of the decision hash. A limit set in
`OKF_LLM_EXTRA_BODY` (`max_tokens` or `max_completion_tokens`) wins. Known limit: 3.5 characters a
token fits Latin-script text; Chinese, Japanese or Korean text, or a model that escapes non-ASCII
characters in JSON, takes more tokens a character, and a long note may be cut: lift the limit
with `extra_body`.

## The classifier (CROW), through the System One API

`Classifier.ask` sends `{"model", "state", "questions"}` to
`POST {OKF_CLASSIFIER_BASE_URL}/systemone` and gets typed answers, no text: a
*choice* (probabilities and a confidence) or a *noul* (probability that a yes/no
statement holds).

| Variable | Default | Meaning |
|---|---|---|
| `OKF_CLASSIFIER_PROVIDER` | `openrouter` | `openrouter`, `orcarouter`, `typesafe` or `custom`, whatever the LLM's provider is |
| `OKF_CLASSIFIER_BASE_URL` | the provider's | System One endpoint (required for `custom`) |
| `OKF_CLASSIFIER_MODEL` | `typesafe/jev-1.13` | Pinned, because thresholds are calibrated per model version |
| `OKF_CLASSIFIER_API_KEY` | the provider's variable | Used when set. Otherwise `OPENROUTER_API_KEY` on `openrouter`, `ORCAROUTER_API_KEY` on `orcarouter`, `TYPESAFE_API_KEY` on `typesafe`. |
| `OKF_CLASSIFIER_TIMEOUT` | `8` | seconds per request; a slower decision is dropped and the LLM takes it |
| `OKF_CLASSIFIER_ATTEMPTS` | `1` | tries per decision before the LLM takes it |
| `OKF_CLASSIFIER_STATE_CHARS` | `6000` | Size of the compact state each decision reads |
| `OKF_CLASSIFIER_REQUEST_CHARS` | `90000` | Size limit for state plus questions per request. Noul questions are split into batches to fit. |

With OpenRouter or OrcaRouter as the provider of both, one key serves both models. The
settings page sets the classifier's provider, address, model and key under
**Advanced**, and remembers them per provider as it does the LLM's.

| `OKF_CLASSIFIER_PROVIDER` | Endpoint | Key |
|---|---|---|
| `openrouter` (default) | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` or `OKF_CLASSIFIER_API_KEY` |
| `orcarouter` | `https://api.orcarouter.ai/v1` | `ORCAROUTER_API_KEY` or `OKF_CLASSIFIER_API_KEY` |
| `typesafe` | `https://api.typesafe.ai/v1` | `TYPESAFE_API_KEY` or `OKF_CLASSIFIER_API_KEY` |
| `custom` (any System One server, such as Laya on this computer: `LAYA_PORT=8001 laya-serve`, the wiki takes 8000) | `OKF_CLASSIFIER_BASE_URL`, the URL under which it serves `/systemone` (Laya: `http://127.0.0.1:8001/v1`) | `OKF_CLASSIFIER_API_KEY`, if it needs one (Laya: only with `LAYA_API_KEY`) |

A `custom` classifier starts from the Laya thresholds preset ([crow.md](crow.md#thresholds))
(another model merges at `tau_cons` 0.7, set for small classifiers on Ollama), and its model from
`typed-decisions`, the Laya checkpoint that preset was measured on;
`auto` lets Laya pick its English or multilingual checkpoint per note.

Ollama (0.35 or later) serves `/systemone` too: use `custom` with `http://localhost:11434/v1`.
A classifier model may ship with a small context (`tev1:4b` has about 2000 tokens), and Ollama
refuses a longer request instead of cutting it, so those decisions go to the LLM. Give the model a
context of at least 8192 tokens with a Modelfile (`FROM tev1:4b` and `PARAMETER num_ctx 8192`, then
`ollama create tev1-8k -f Modelfile`); the model's own `num_ctx` wins over `OLLAMA_CONTEXT_LENGTH`.

The settings page edits each model's parameters too: the LLM's temperature, timeout and characters per call,
the classifier's timeout, attempts, note text read and request size (the variables above),
kept per provider like its key and model.

Keep the same model version on every route (thresholds belong to it); if an
endpoint rejects the `typesafe/` prefix, set the bare id in `OKF_CLASSIFIER_MODEL`.

## The embedder (optional)

`Wiki.search`, and `ask` in CROW mode, can also go by meaning. Without an embedder they use BM25 alone.

**When it is worth it.** BM25 finds a note by its words, so it does well when questions use the words of the notes and on a
small wiki. An embedder helps when questions use other words than the notes, on large wikis, and **in one memory for many projects,
customers or people**, where dozens of notes say nearly the same thing and those of the others come first. If you keep such a memory,
turn it on, but [label the notes by project](memory.md#one-memory-for-several-projects) first: that costs nothing and does more
whenever the question can say the project. It does little for a short rule asked for in words that never say what the rule is about.
It does not know which of two versions of a fact is in force: when a later note changed something without saying so, both come up more
often, and the earlier one may come first. The hits carry the `day` of each note and its `status`, and `in_force` leaves out the notes
known to be superseded. The MultiHop-RAG figures in the README were measured with one (bge-m3).

**What it costs.** A hosted one is paid per note, and again if you change its model or document prefix. A local one through Ollama
costs time and memory: EmbeddingGemma 2 takes about half a GB, bge-m3 0.7 GB on a graphics card or 1.2 GB of RAM without one. The notes are
embedded once, in minutes for a few thousand notes on a graphics card; for every thousand without one, in about ten minutes with
EmbeddingGemma 2 and up to twenty with bge-m3. Each search then
waits for the model to read the query, a few hundredths of a second (about a tenth without a card), and a few seconds when Ollama
has to load the model again. While Ollama is not running, the searches go by words alone and say so, and the notes saved meanwhile are
embedded when it is back.

**A recommended start: let `setup` do it.** With [Ollama](https://ollama.com) installed and running:

```bash
llmwiki2 setup     # asks "Search by meaning too?": Enter takes the model it proposes
llmwiki2 index     # once, so that the notes are embedded before the first search instead of during it
```

It proposes EmbeddingGemma 2 (`embeddinggemma-2:270m`, by Google, Apache 2.0): a download of 304 MB, in over 100 languages. In our tests with
similar contracts, people and manuals in one memory it found the right note among the first eight nearly as often as bge-m3, which is four
times its size. To use another, answer 2 and give one of these:

- a model's name in Ollama (`bge-m3`, `qwen3-embedding:0.6b`): it is downloaded if it is not there;
- the path of a `.gguf` file: Ollama keeps a copy of it, under a name that starts with `llmwiki2-`;
- the address of a server with an OpenAI-style `/embeddings` endpoint (`http://localhost:1234/v1`), then its model. For one that asks for a key,
  set `OKF_EMBEDDER_API_KEY`.

`setup` tests the model before it saves it, and writes the prefixes that EmbeddingGemma, Qwen3-Embedding and nomic-embed-text want when the
model's name says it is one of them; for any other, see the table below. If your wiki has an embedder already, it asks nothing and changes nothing.

It keeps the choice in the settings file (`~/.config/llm-wiki/config.json`; it is read by the page, the CLI and the memory an MCP client
starts), under `"embedder"`: take that out to turn it off, or to have `setup` ask again. A server is better set by its
environment, which wins over the file:

```bash
ollama pull bge-m3 && export OKF_EMBEDDER_PROVIDER=ollama OKF_EMBEDDER_MODEL=bge-m3 && llmwiki2 index && llmwiki2 serve
```

| Variable | Default | Meaning |
|---|---|---|
| `OKF_EMBEDDER_PROVIDER` | none | `openai`: any server with `POST {base_url}/embeddings` (OpenAI, a gateway, vLLM, LM Studio, llama.cpp); `ollama`: `POST {base_url}/api/embed` |
| `OKF_EMBEDDER_BASE_URL` | the provider's | `https://api.openai.com/v1` for `openai` (include `/v1`), `http://localhost:11434` for `ollama` (without `/v1`) |
| `OKF_EMBEDDER_MODEL` | none | required with a provider |
| `OKF_EMBEDDER_API_KEY` | none | optional bearer key |
| `OKF_EMBEDDER_TIMEOUT` | 60 | seconds per request |
| `OKF_EMBEDDER_QUERY_PREFIX` | none | put as is before each query it embeds: the instruction the model wants for a query (table below) |
| `OKF_EMBEDDER_DOCUMENT_PREFIX` | none | put as is before each note's text it embeds; changing it embeds every note again |
| `OKF_EMBEDDER_FUSION` | `rrf` | how the notes by words and by meaning make one list: `rrf` (Reciprocal Rank Fusion of the first 100 of each list, or `k` when larger, with k = 60, the first note of each list always among the ones returned), or `slots` (the `k - 1` nearest by meaning, then the best by words: the order of before) |

The texts go 16 to a request; Ollama's request asks to truncate a text longer than the model's window. The settings file
takes the same keys in an `embedder` object. A callable passed as `Wiki(..., embedder=)` wins over these settings, and gets
the prefixes too.

### Prefixes for common models

Many embedders are trained with an instruction before the query, and some with another before the text they index; without
it they find a little less (Qwen3-Embedding's card says 1 to 5 %). The library knows no model: it puts the two prefixes
before the texts as they are written, with nothing added, and none by default. From the models' cards:

| Model | `query_prefix` | `document_prefix` |
|---|---|---|
| bge-small/base/large-en-v1.5 | `Represent this sentence for searching relevant passages: ` | none |
| bge-m3 | none | none |
| Qwen3-Embedding (0.6B, 4B, 8B) | `Instruct: Given a web search query, retrieve relevant passages that answer the query` + a line break + `Query:` | none |
| EmbeddingGemma, EmbeddingGemma 2 | `task: search result \| query: ` | `title: none \| text: ` |
| nomic-embed-text (v1, v1.5) | `search_query: ` | `search_document: ` |
| multilingual-e5, e5-v2 | `query: ` | `passage: ` |
| multilingual-e5-large-instruct | `Instruct: Given a web search query, retrieve relevant passages that answer the query` + a line break + `Query: ` | none |

Mind the space at the end: in `.env` put the value in quotes (`OKF_EMBEDDER_QUERY_PREFIX="search_query: "`), or the space is
lost. A line break (Qwen3) does not fit on a line of `.env`: write it in the settings file, as `\n` in its JSON.

The query prefix costs nothing to change: only the queries are embedded with it. The document prefix is part of the text each
vector was made from, so its key in `.llmw2/cache/embeddings.sqlite` holds it: with another document prefix (or none) the next
search embeds every note again, which on a large wiki takes as long as the first time and, with a hosted embedder, is paid
again; the vectors of the old prefix are then dropped. Set it before the first search, or when you change the model anyway.

The prefixes are a setting of the embedder, chosen to match the model's training convention. A wiki whose notes are embedded
already can set only the query prefix, which embeds no note again.

## Everything on your computer, with small models

The library runs with no cloud at all: a writer, a classifier and, if you want search by meaning, an embedder, all
served by Ollama on your machine. Nothing leaves the computer and nothing is paid; the price is time and some quality.

- **What to install.** Ollama 0.35 or later. A writer model small enough for your graphics card; a typed classifier
  served at `/systemone` (give it a context of at least 8192 tokens, as above); an embedder if you want `search` and
  `ask` to go by meaning. Set the writer with `OKF_LLM_PROVIDER=ollama`, the classifier with `custom` and
  `http://localhost:11434/v1`, the embedder with `OKF_EMBEDDER_PROVIDER=ollama`.
- **What to expect.** Small models fit in a few GB of graphics memory; on the processor alone everything works, several
  times slower. A small writer writes plainer notes than a large one, and copies more of the source.
- **Give the top-level folders yourself.** A small writer plans a tree poorly and a small classifier files poorly among
  many folders, so on an empty wiki create the main areas first (**Areas** on the page, or `Wiki.create_area`: see
  [Your own top-level areas](../library/index.md#your-own-top-level-areas)), with a description each, and let the
  classifier file into them.
- **Settings made for small writers** ([library guide](../library/index.md#configuration)): `plan = "groups"` lays out
  a batch in code instead of asking the writer for a plan; `llm.note_steps` writes a note in short steps that code
  checks; `llm.note_language` keeps the note in the language of the source. Try them on a sample of your documents and
  keep what helps: they are off by default because a strong writer does better without them.
- **The answer reads the sources too: `answer_sources`.** On by default, with every provider: the answer reads the passages of the
  wiki's sources that match the question best, so it sees the words a note summarised, and the whole is never longer than the notes
  alone, in characters nor in pieces. `OKF_ANSWER_SOURCES=false` gives the notes alone. The hits of a search carry the passages of
  their note's sources too (`search_passages`, `OKF_SEARCH_PASSAGES=false` to leave them out): with no model call, but a client
  model that reads them finds less of its prompt in the provider's cache.
- **The window is kept.** The wiki reads the model's window (`num_ctx`) as it opens and keeps every answer's prompt within it: the notes
  are composed again in a smaller room when a prompt would not fit, and no model is called with one that cannot. Nothing to set.
- **Reasoning before the answer: `answer_reasoning`.** An option, off: the model writes its reasoning first, so the answer takes more
  output and more time, and a small reader did worse with it. Try it on the model in use.
- **Match and relate apart, with a small classifier.** By default `match` and `relate` share one classifier request for a
  new note (`crow.joint_match_relate`): it reduces calls with a hosted classifier, while a small local server may not gain time
  from combining them. You can disable it with `OKF_JOINT_MATCH_RELATE=false` and compare on a sample of your documents.
- **A short reply for the routing fallback.** When the classifier is unsure where a note goes, the writer picks the
  folder with a short JSON reply. A small local writer may ramble in that reply's `reasoning` up to the cap of a
  decision, which only costs time: `crow.fallback_reply_tokens` (`OKF_FALLBACK_REPLY_TOKENS`) caps it, for example at
  400 tokens. A reply cut there is asked once more, shorter, and if it is cut again the classifier's best path decides.
  Leave it unset with a hosted writer: some providers reason at length in that reply, and there a reply cut twice stops
  the ingest.
- **One request at a time: `concurrency` 1 for `remember`.** The filer of `remember` prepares the next entries ahead
  (`concurrency` 8 by default), which pays when the models answer several requests at once. An Ollama server that handles one
  request at a time (`OLLAMA_NUM_PARALLEL=1`) queues those preparations ahead of the routing of the first entries, delaying
  when early entries finish filing. With `OKF_CONCURRENCY=1`, nothing is prepared ahead so each entry completes promptly in turn.
  `ingest` and `sync` file one document at a time in any case.
- **Build the search index before many users search.** After upgrading from 1.x, or on a copy without `.llmw2/cache`, the
  first search builds the index in the background and searches are slower and may be partial until it is done; run
  `llmwiki2 index` first (it returns when the index is whole and, with an embedder, the notes' vectors are made).
- **Check the result.** Ask a few questions whose answers you know, and look at where the notes went before filing
  everything.

## Token accounting

`UsageTracker` keeps two ledgers, `llm` (writing) and `classifier` (deciding),
each with `calls`, `input_tokens`, `output_tokens`, `missing`, `total_tokens`,
and the same split per model under `by_model` (`"llm:<model>"`,
`"classifier:<model>"`). Tokens come from the response's `usage` block:
`prompt_tokens`/`completion_tokens` for the LLM, `input_tokens`/`output_tokens`
for the classifier.

| Where | Scope |
|---|---|
| `result.usage` on `IngestResult` and `Answer` (the `"usage"` field of `POST /ingest` and `POST /ask`) | that one ingest or question |
| `wiki.usage`, `GET /usage` | all calls since the process started |
| CLI, on stderr after `ingest` and `ask` | one line, e.g. `llm 4 calls 9,812 in / 1,204 out \| classifier 3 calls 2,950 in / 0 out` |
| `OKF_USAGE_LOG=<file>` | one JSON line per call: `ts`, `kind`, `model`, `op`, `input_tokens`, `output_tokens`, `seconds`, `cost_usd`, `cached_tokens`, `provider`, `temperature`, `seed`, `finish_reason` (`stop`, `length`, ...; the LLM only), and `answered_by` when OrcaRouter answers with another model |

- `op` is the prompt name for LLM calls (e.g. `librarian/route`), and the step
  for classifier calls (`route`, `match`, `consolidate`, `relate`,
  `retrieve_note`).
- One call is one successful HTTP response: a re-asked JSON reply counts twice,
  and Noul questions split into batches count once per batch.
- `missing` counts calls whose response had no `usage` block (for example, a
  gateway or local server that omits it). They count 0 tokens and log a warning,
  so when `missing` is above 0 the token totals are a lower bound.
- With Docker, `docker-compose.yml` sets `OKF_USAGE_LOG` to `.usage.jsonl` in
  the wiki folder.
