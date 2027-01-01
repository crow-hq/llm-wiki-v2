# Configuration

The settings page and `llmwiki2 setup` cover provider, key, model, mode and
wiki folder. Everything else, and every setting in Docker (`.env`) or in the
library, comes from the environment; it wins over the settings file. A commented starter file is
[.env.example](https://github.com/crow-hq/llm-wiki-v2/blob/main/.env.example); the decision thresholds are in
[docs/wiki/crow.md](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/wiki/crow.md#thresholds).

| Variable | Default | Meaning |
|---|---|---|
| `OKF_BUNDLE` | `~/llm-wiki` for the CLI (`/data/wiki` in Docker) | wiki folder |
| `OKF_MODE` | `crow` | `crow` (a typed classifier decides, needs its key or a local server) or `classic` (the LLM decides) |
| `OKF_LLM_PROVIDER` | `openrouter` | `openrouter`, `orcarouter`, `openai`, `gemini`, `ollama` or `custom` |
| `OKF_LLM_MODEL` | the provider's default | e.g. `deepseek/deepseek-v4.1-flash` on OpenRouter and OrcaRouter |
| `OKF_LLM_BASE_URL` | the provider's | any OpenAI-compatible API (required for `custom`) |
| `OPENROUTER_API_KEY` · `ORCAROUTER_API_KEY` · `OPENAI_API_KEY` · `GEMINI_API_KEY` | — | the provider's key (`OKF_LLM_API_KEY` wins); OpenRouter's and OrcaRouter's also serve the classifier when it runs there |
| `OKF_CLASSIFIER_PROVIDER` | `openrouter` | where the CROW classifier runs, apart from the LLM: `openrouter`, `orcarouter`, `typesafe` (all Jev) or `custom` (any System One server, such as Laya on this computer; starts from the Laya thresholds preset) |
| `TYPESAFE_API_KEY` | — | the classifier's key on `typesafe` (`OKF_CLASSIFIER_API_KEY` wins) |
| `OKF_CLASSIFIER_MODEL` | `typesafe/jev-1.13` | CROW classifier, pinned |
| `OKF_LLM_REASONING` | `false` | `true` lets the model think before it answers: several times slower and costlier; off is sent to OpenRouter and OrcaRouter (the least effort for models that must think), other providers keep their model's default |
| `OKF_CLASSIFIER_TIMEOUT` | `8` | seconds per classifier call; a slow or failed call goes to the LLM (the paper ran 60) |
| `OKF_CLASSIFIER_ATTEMPTS` | `1` | tries per classifier call before the LLM decides (the paper ran 3) |
| `OKF_CLASSIFIER_BASE_URL` | the classifier provider's | System One endpoint (required for `custom`) |
| `OKF_CONFIG` | `~/.config/llm-wiki/config.json` | the settings file |
| `OKF_PROMPTS_DIR` | — | folder whose prompt files replace the packaged ones |
| `OKF_MAX_TEXT_CHARS` | `10000000` | most characters of text read from one PDF, Word, PowerPoint or OpenDocument text; a longer one is refused with an error, never cut (spreadsheets are cut, and say so). The counts of these three limits are made before the text is built and err on the high side: a file near a limit can be refused, and the error names the setting that raises it |
| `OKF_MAX_XML_MB` | `200` | most XML, once decompressed, read from one Office or OpenDocument file; one part inside it (the body of a Word or OpenDocument text) stops at 64 MiB whatever this says |
| `OKF_MAX_PAGE_CHARS` | `500000` | most text one PDF page may show: reading a page takes time that grows with the square of it (drawings, as in maps and CAD pages, do not count) |
| `OKF_UPLOAD_MB` | `25` | largest file or text the server accepts (413 above it), counted as the body arrives whether or not the request says its length |
| `OKF_LOCK_SETTINGS` | `false` | `1/0`, `true/false`, `yes/no` or `on/off`: `true` makes the settings read-only for everybody. Set it behind a reverse proxy on the same machine, which makes every request look local |
| `OKF_ALLOWED_HOSTS` | — | comma-separated host names a server open to a network answers to (`wiki.example.com,wiki.lan`; a port or a URL is reduced to its host, `*` is refused and stops the start); any other `Host` is refused with 403. Loopback names and IP addresses always work. Not set: any name is accepted, and `llmwiki2 serve` says so when it starts. `docker-compose.yml` sets it to `localhost` unless `.env` says otherwise |
| `OKF_MCP` | `false` | `true` serves the wiki as an MCP memory at `/mcp`, as **Memory** → **Start** does on the page |
| `OKF_MCP_TOOLS` | empty | the only tools the MCP memory serves, separated by commas (`search,read_note,remember,recall`); empty, all of them. `reply` is added when one of them needs it. Also `llmwiki2 mcp --tools` |
| `OKF_MCP_MODELS` | `wiki` | whose models do the memory's work: `wiki` (the ones above), `client` (the MCP client's, on its own plan) or `hybrid` (the client writes, this wiki's classifier decides) |
| `OKF_SECRET_CHECK` | `false` | with `OKF_MCP_MODELS=client`, `true` also asks the client, with the folder of a memory, whether its text holds a password, a code or a key; one that does is [set aside](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/wiki/memory.md#secrets) instead of filed |
| `OKF_CONCURRENCY` | `8` | documents read and summarized at once by `sync`, the web page, `Wiki.ingest_many` and the filer of `remember` (1 to 16); filing stays one at a time |
| `OKF_LLM_SEED` | — | a seed sent with every LLM request; providers that support it answer the same prompt the same way |
| `OKF_LLM_READ_CHARS` | by provider: `100000` on OpenRouter, OrcaRouter, OpenAI and Gemini; `16000` on Ollama (lowered when the model's `num_ctx` is smaller, about `11200` for 4096 tokens) and custom | characters one request to the LLM may hold, text and rules together (at least 8000). A source that does not fit is summarized in parts, and an incoming note that does not fit what is left of a merge call after the existing note is added to it as a section, with no model call (a new version of the note's own file replaces it instead, see `OKF_REVISIONS`) |
| `OKF_NOTE_LENGTH` | `proportional` | how long a note grows: `proportional` about a quarter of its source (at least `OKF_NOTE_CHARS`, at most 45000), `fixed` about `OKF_NOTE_CHARS` |
| `OKF_NOTE_CHARS` | `10000`, and at most half of what one request holds | the note length for `fixed`, the least for `proportional` (at least 1000): asked of the model, not enforced; a body over 1.2 times that is logged |
| `OKF_SHORT_SOURCE` | `1500` | CROW: a source with a title of its own and at most this many characters is filed as it is, with no call to the writer: its text is the note, its first sentences the summary; `0` asks the writer for every source |
| `OKF_RELATE_RARE_VALUES` | `true` | CROW: `relate` also weighs notes anywhere that share rare values with the new one; `false` disables rare-value linking (accepts `1/0`, `true/false`, `yes/no`, `on/off`) |
| `OKF_ANSWER_CONFLICTS` | `true` | CROW: the answer asks `ask/conflict` and, when the notes read disagree or one rules out what another states, hints at it (where a fact rules another out, it also weighs them before answering); `false` disables this (same values as above) |
| `OKF_ANSWER_REFUTE` | `false` | CROW, with `OKF_ANSWER_CONFLICTS`: tests whether another text rules out what the first note states, with one more word-only search. Each note is shown to the classifier with the day, the author and, when made of more sources, the words of each. One request (`ask/together`) takes the place of the reordering and the conflict question and asks this too; where it cannot go out (the MCP client's own models, a known window, one note, reordering off), `ask/conflict` and `ask/refute` are asked apart, and `ask/conflict` also of a single note made of more sources. A second, small request (`ask/refute_sentences`) goes only when a text is about to be quoted against the statement; the two are then set side by side before the question and the notes weighed first. A thing that changed with time is told from a refutation and from a disagreement: a question that asks about a time is answered with what held then, any other with what holds by the latest note and what was before. Then, in place of the two texts side by side and with no weighing, what the notes tell of it is listed by day, with at most four copies of a note made of more sources. An answer costs about a quarter more and takes from a quarter to a third longer. A light model may see contradictions that are not there; worth turning on when a note on another matter can quietly rule out what a direct note states (same values as above; has no effect when `OKF_ANSWER_CONFLICTS` is `false`) |
| `OKF_ANSWER_SOURCES` | `true` | the answer also reads the passages of the wiki's sources that best match the question, after the notes, in no more characters than the notes alone; `false` gives the notes alone (same values as above) |
| `OKF_SEARCH_PASSAGES` | `true` | each hit of a search also carries the passages of its note's sources that best match the query, word for word, with no model call; `false` gives the hits alone (same values as above) |
| `OKF_STRICT_NEW_FOLDERS` | `true` | CROW: routing opens a new subfolder only when the classifier is sure of it, else the note stays in the folder it reached; `false` allows opening a subfolder whenever routing picks `New subfolder` (same values as above) |
| `OKF_MAX_TOP_FOLDERS` | `10` | CROW: top-level folders a wiki may have (at least 1): the plan makes no more, and a note whose route would open one is filed in the likeliest existing one |
| `OKF_PLAN` | `writer` | CROW: how a batch on an empty wiki lays out its folders: `writer` is the writer's plan; `groups` makes them in code with no model call, for a small local writer (about 1B parameters or less), which plans poorly. A capable writer plans better than the groups |
| `OKF_LLM_PIN_PROVIDER` | — | OpenRouter only: comma-separated providers that may answer, in order, with no fallback (e.g. `DeepInfra,Novita`); a call fails when none is up. Ignored, with a warning, elsewhere |
| `OKF_LLM_EXTRA_BODY` | — | JSON added to every LLM request, e.g. `'{"provider":{"order":["together"]}}'` to pin fast OpenRouter providers |

Providers, the settings file and the classifier route: [docs/wiki/providers.md](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/wiki/providers.md).
Prompts, one Markdown file each: [docs/wiki/prompts.md](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/wiki/prompts.md).
