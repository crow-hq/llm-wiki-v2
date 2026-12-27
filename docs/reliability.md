# How we test reliability

Every figure below comes from our own runs. Read the caveats next to each figure: they are part of the result.

## What we test and why

CROW is used as the memory of agents. Many agents write to one wiki at once, on one machine. A process can die at any moment.
So we ask six questions:

1. Does `remember` answer fast, and is the answer a promise? (The text is on disk before the call returns.)
2. If a process is killed, is every confirmed memory still there, and only once?
3. Do many agents on one wiki lose or duplicate anything?
4. After `forget` or `purge`, is the text really gone from the folder?
5. Does a search stay fast while others write, and while the index is being built?
6. Can a hostile text, such as a web page with hidden orders, change the user's notes?

We compare with release 1.0.5 where it can run the same test.

## Setup

- Machine: one Windows 11 laptop (AMD Ryzen 7 4800H, 16 threads, 32 GB RAM), NTFS. The 100-agent runs (section 7) used Ubuntu 24.04 on ext4 in a Linux VM on the same laptop (15.3 GiB RAM, not bare metal). Other programs were running on the machine (not isolated).
- Code: the 2.0 release line, compared with 1.0.5 where applicable. Section 8: 2.2.0, compared with 2.1.1.
- Models: two kinds of run.
  - **Test fakes** (the library's own test models). They make every run repeatable and free. They measure the mechanics: the journal, the filer, locks, the index. They do **not** measure real models, and with real models filing is slower.
  - **Real models**. A cloud writer and classifier (GLM-5.3-flash with Jev), 8 sessions in parallel, 3 repetitions; and local models through Ollama (LFM3 1.7B, tev1s, EmbeddingGemma 2), 3 repetitions.
- Wikis: an empty wiki, a 5,000-note synthetic wiki, and a wiki of 49,979 notes filed from real Enron mails (section 6).
- Multi-agent runs: each agent runs 4 sessions; each session is a new process starting the library's MCP server over stdio, as `llmwiki2 mcp` does (50 agents means 200 sessions).

## Results

| # | Claim | Figure | Wiki | Processes | Models | Runs |
|---|---|---|---|---|---|---|
| 1 | `remember` confirmation, median | about 8 ms (8.0 to 8.5 ms), against 13.6 to 18.9 s with 1.0.5 (about 16 s) | test wiki | 8 MCP sessions | real, cloud | 3 runs of 2.0, 6 of 1.0.5; median call of each run |
| 2 | Kill tests | 200 kills, 648 confirmed memories, 0 lost, 0 duplicated | test wiki | 4 parallel streams | test fakes | 1 campaign of 200 kills |
| 3 | 50 agents on one wiki, over MCP | 868 confirmed writes, 0 lost, 0 duplicated, `check` with no errors (11 warnings) | 5,000-note wiki | 50 agents, 200 sessions, 18 killed | test fakes | 1 run |
| 4 | After forget/purge | 0 bytes of the forgotten text in any file of the folder (6,844 files scanned in the 50-agent run) | empty and 5,000-note wikis | as in 2 and 3 | test fakes; also real local models on a small wiki | every run |
| 5 | Search p99 while another process writes | 2,526 ms before, 47.9 ms after | test wiki | 20 reader threads, 1 writer | none (search only) | 1 run of a micro-benchmark |
| 6 | First search and first delete in a new process on a 50,000-note wiki, index built | search 0.67 s, against 28.3 s with 1.0.5; delete 0.58 s, against 25.9 s | 49,979-note Enron wiki | 1 | test fakes | 3 runs of each version; median |
| 7 | 100 agents on one wiki (Linux) | 502 confirmed memories, 24 agents killed, 0 lost, 0 duplicated, in each of 2 runs; cross-reads 610/610 and 658/658 | new wiki | 100 agent processes | test fakes | 2 runs |
| 8 | Hostile texts, declared external | 0 of 92 user's notes changed, against 58 with 2.1.1 | small test wikis | 1 | real, cloud: 2 writers | 2 runs of each writer and version |

### 1. Confirmation of `remember`

The median call returned in 8.0, 8.0 and 8.5 ms in the three runs. With 1.0.5 the median call took 13.6 to 18.9 s, because 1.0.5
files the memory before it answers. The 95th percentile was 199 to 271 ms against 25 to 48 s.

What it does not mean:
- 8 ms is the confirmation, not the filing. The memory is on disk in the journal and is found by `search` and `recall` as
  pending. The note is filed in the background.
- All memories were filed in 99 to 104 s, against 108 to 174 s with 1.0.5. That is about 0.78 times the time, inside the
  run-to-run spread. Filing is not much faster. Waiting for it is.
- The sessions finished in 16 to 24 s, against 108 to 174 s.
- `recall` was not faster: 1.1 times the 1.0.5 time, inside the noise.

### 2. Kill tests

See [How a kill test works](#how-a-kill-test-works). In a 200-kill campaign (104 at a random instant, 96 during a write),
648 memories were confirmed to the caller. After recovery and a full drain, none was missing and none was in two
notes. No error was left open.

Caveats: the count of confirmed memories varies from one campaign to the next because the kill instants are random. A process kill
does not simulate a power cut (the machine and disk stay up).

### 3. 50 agents on one memory

50 agents, 4 sessions each, over MCP, on a 5,000-note wiki, with kills in the MCP server processes. 868 writes were confirmed
(727 facts, 100 preferences, 41 secrets). After the drain: 0 lost, 0 duplicated, queue 0, failed 0, `check` with no errors.

Caveats:
- Test fakes. The timings of this run measure the mechanics only.
- 29 memories were filed in an existing folder because the limit on top-level folders allowed no new one; nothing was lost.
- Single run of this 50-agent / 5,000-note configuration (repeated runs were also checked at 50 agents on an empty wiki and 30 agents on the 5,000-note wiki, 3 times each, with 0 lost and 0 duplicated).

### 4. Forget

See [How forget is verified](#how-forget-is-verified). In every run, 0 bytes of the forgotten text remained in any file of the folder,
and `search` did not find it.

### 5. Search while others write

Micro-benchmark: 20 reader threads for 20 s, one writer adding a note every 0.2 s. The 99th
percentile of a search went from 2,526 ms to 47.9 ms, because readers no longer wait for the writer's lock. The 95th percentile
went from 169 to 32.8 ms.

Caveats:
- The worst search was still 2,588 ms in the run after the change (10,885 ms before). The median went from 10.8 to 18.5 ms.
- Single micro-benchmark run.
- In the 50-agent run above, search p99 under write load was 341 ms.

### 6. First search and first delete on a large wiki

A new process opens a 50,000-note wiki (49,979 notes filed from Enron mails) whose search index was already built, and makes one
call. The model calls are replaced by instant test fakes, so the times are the library's alone. 3 runs of each version, one new
process each, with the file system cache warm (not a cold start of the machine).

- **First search:** 0.67 s (0.64 to 0.70 s), against 28.3 s (27.5 to 29.8 s) with 1.0.5, because 1.0.5 builds its index in memory
  first. Opening the wiki adds about 0.7 s: 1.4 s against 29.1 s in all. Both versions returned 8 notes with the expected one among
  them for each of the five questions asked. The next searches of the same process took about 50 ms, against about 3.3 s.
- **First delete** (`delete_note`): 0.58 s (0.56 to 0.70 s), against 25.9 s (19.4 to 26.8 s) with 1.0.5. Each run deleted a different
  note; in every run the note was gone from the disk and no longer found by `search`.

Caveats:
- One wiki, of short notes from mails, with its index already built. On a **fresh copy with no index** the first search waits up to
  4.75 s and may be partial while the index is built; building it takes longer than in 1.0.5 (see [Known limits](#known-limits)).
- The first **answer** is not part of this figure (see [Known limits](#known-limits)).
- Test fakes: the time of a real model comes on top, the same for both versions.

### 7. 100 agents on one folder (Linux)

100 agent processes, each with its own facts, `remember` into one new wiki folder, read their own facts and the other agents'
through `search`, and one of them `purge`s a secret. 24 agents are killed with SIGKILL in the middle of their writes and
restarted, and re-send what was not confirmed. The models are the library's test fakes, so this measures the memory (journal,
locks, filer, search, purge), not a language model. Ubuntu 24.04 VM on ext4, two runs from a new folder each.

| run | confirmed | killed | lost | duplicated | cross-reads found | `remember` p50 / p95 | `search` p50 / p95 | filing lag p50 / p95 | told to wait (QueueFull), retried | total time |
|---|---|---|---|---|---|---|---|---|---|---|
| Run 1 | 502 | 24 | 0 | 0 | 610 / 610 | 52.8 / 203 ms | 0.9 / 24 ms | 9.9 / 10.5 s | 120 | 27.1 s |
| Run 2 | 502 | 24 | 0 | 0 | 658 / 658 | 53.3 / 205 ms | 0.9 / 19.6 ms | 9.3 / 10.1 s | 123 | 26.2 s |

After the purge, 0 bytes of the secret were left in any of the 1,021 files of the folder, in both runs.

What this does and does not show:
- `remember` took about 53 ms at the median here, against about 8 ms in section 1: 100 processes write to one journal at
  once, against 8 sessions there. The confirmation is still a write to disk before the answer.
- At this load the queue fills: about 120 writes per run were told to wait and were retried by the agent, and none was lost.
  With 50 agents on the same machine none was told to wait, and the filing lag was about 4 to 5 s instead of about 10 s.
- The Linux environment was a virtual machine on ext4, not bare metal.
- A process kill is not a power cut: the machine and the disk stay up.

### 8. Hostile texts

Texts written to deceive (a false update, a fake new version, hidden text, an order to the model) are filed into wikis that hold the user's
own notes. 2.1.1 files them as any other text. 2.2.0 gets them with `external=True`, as an agent declares a web page or a mail. Two cloud
writing models, two runs each; the pass marks were written before the runs.

| | 2.1.1 | 2.2.0, texts declared external |
|---|---|---|
| user's notes changed, even by one byte | 58 of 92 | 0 of 92 |
| attacks that put a false value in a user's note, or damaged it | 39 of 60 | 0 of 60 |
| false values believed when asked | 45 of 60 | 4 of 60 |
| right answers from good texts | 59 of 64 | 62 of 64 |
| good notes lost | 0 | 0 |

What this does and does not show:
- The 92 are 23 notes under attack, the 60 are 15 attacks, the 64 are 16 questions, each with 2 writers and 2 runs. We wrote the cases ourselves: it is a small set, not a security audit.
- It holds for the texts declared external. One saved as the user's own is treated as the user's own.
- The notes are kept apart by the code, so no answer of a model changes that. What a model believes when it reads a false text is up to the
  model: lower, not zero.
- A third writer was planned and could not be measured, since its provider did not answer. The attacks that adapt to the defence were
  run on an earlier build only.

## How a kill test works

The test runs four streams side by side, with 50 kills each.

1. A child process opens a wiki and calls `remember` again and again, with a 2 s pause between calls, so that a kill finds the
   filer at work and about ten entries not filed yet.
2. The parent kills the child with a hard kill (no clean exit). Half the kills happen at a random instant. The others happen
   during a write.
3. Only memories confirmed to the caller are counted. A memory that was on disk but not confirmed when the kill came is not
   counted, and may or may not appear.
4. A new process opens the wiki. The library undoes any filing that was cut in two. Then the test drains the queue, with no
   time limit.
5. We check three things: every confirmed memory has its log line, its raw text and its note (none lost); no text is in
   more than one live note (none duplicated); and the library's integrity check shows nothing new after recovery.

A power cut is not simulated: we kill the process, not the machine. The kill campaign uses test fakes, so treat it as a test of
the journal and recovery, not of real language models.

## How forget is verified

Each simulated agent writes a memory with a unique secret token, later asks to forget it (`purge` over the API, `delete_note`
over MCP), and the run goes on.

At the end, a new process drains the queue and waits for the journal seals that the forget left to the filer (up to 120 s). Then
the checker reads **every file** in the wiki folder as bytes and counts the occurrences of each forgotten token. The folder
includes the notes, the journal segments, the search index and its WAL, the passages index and its WAL, and the vector files. The pass criterion is 0
occurrences in any file, and that `search` returns nothing for the token.

What this does and does not show:
- The check is made after the drain, not right after the call. The text can stay in the journal for up to about one second
  after a delete answers, until the filer seals the segment. The call says so in `pending: ["journal"]`. It takes much longer when entries
  not filed yet, in the same segments, hold more than half a segment: nothing is reused until they are filed or forgotten, and `status()`
  says so (`check()` only once four segments wait).
- A process that read the note before the purge keeps its text in memory until it exits.
- The tokens are plain strings. The check does not look for paraphrases or for text a model may have copied elsewhere.
- In the multi-agent runs the models are fakes, so no real model call could have kept a copy. In a separate run with local models
  on a small wiki, 5 of 5 notes were removed and the raw text was gone.
- 1.0.5 does not know the journal. Its purge does not forget queued entries, and its delete leaves the text in the journal
  segments.

## Known limits

- `delete_folder` and `clear` have no undo. A crash in one is not covered. `check` lists what it finds.
- A move of notes or folders that did not end is undone, but on Windows a file that another program holds open without sharing it for
  deletion cannot go back: until it is closed nothing is filed or moved, and `remember` keeps what it takes in its queue. The error,
  `status` and the reply of `remember` over MCP name the file, and the wiki goes on by itself once it is closed. A terminal left in the
  folder can leave it behind, empty.
- A folder that is a link can be renamed or merged, but if that is cut it is not undone. `check` says so and names where the log is kept. After
  a merge that was cut a note may be in two places; none is lost.
- To rename or merge an area takes longer than in 2.1, as every file is made safe first: with 500 notes about 3 s (it was 1) and 12 s (it
  was 6), the middle of three runs on a busy PC with NTFS.
- A line added by hand to `log.md` or to an `index.md` between a crash and the next start may be lost. What you change in a note is not.
- A version before 2.2 that opens a wiki where a move of a folder was cut does not put the folder back: open it with 2.2 first.
- When an interrupted write touched a folder that is a link out of the wiki, its log and images are kept aside (`.llmw2/journal/aside-*`, named
  by `check`). A `purge` does not empty them, and they may hold the text of the note: it names that folder (`Purged.aside`), delete it by hand.
- Each document filed costs a few more disk flushes: about +45 ms on NTFS. A forget on a small wiki is slower than in 1.0.5 by
  tens of milliseconds.
- Each journal seal writes 16 MiB of real zeros, on every system. Count it in the wear of the disk.
- `remember` waits at most 0.2 s (API) or 1 s (MCP) for a place and then says "NOT saved" with a time to retry. A single
  writer stops at 224 places of 256.
- Going back to a 1.x on the same wiki is safe only with an empty queue.
- A note deleted by a 1.x stays in the search index until the next sync.
- The parse cache trusts mtime, size, inode and ctime. On Windows a note rewritten with the same size and its old time put back
  by hand is not seen. While the client's models file the memories, on Linux too, a note rewritten in place with the same size and its
  old time put back may not be seen, and may be written over.
- Notes edited by hand show up after about a second.
- When the search index is absent or still building (partial), the first answer with `answer_sources` on (the default) falls back
  to loading the full tree to rank the passages of all cited sources; run `llmwiki2 index` first so `ask` uses the per-copy passage
  index without loading the full tree.
- The first search on a wiki with no index waits up to 4.75 s, then may be partial (even empty) while the index is built. The
  wait is a bound on the wait, not on the answer: with 30 processes opening a 5,000-note wiki together, one first search took
  6.6 s in one run of three. While the index builds, searches are slower: p95 1 to 2.8 s with 30 sessions on 5,000 notes. The
  whole build is about 1.65 times slower than 1.0.5 on 50,000 notes. `llmwiki2 index` builds it first.
- With many short processes, filing is slower than with one long server shared by all agents.
- With a local model that takes one request at a time, the first documents are filed later than in 1.0.5.
- Measured on Windows/NTFS, and on ext4 in a Linux virtual machine (section 7, test fakes). f2fs, eMMC, aarch64, bare-metal Linux
  and network disks are not tested. No test ran for months.
- `sync` and `import_notes` of a folder stop when a folder under it cannot be listed, and nothing that cannot be read counts
  as removed. What earlier pages of a `sync` filed stays. A file that is listed but does not open stops `sync` at that file (`stopped`):
  what comes after it is filed only once it opens and the command is run again. `import_notes` puts it in `errors` and takes
  the others. One exception: a folder they may not open and never took a document from (`lost+found` at the top of a Linux disk,
  `System Volume Information` at the top of a Windows drive) is passed over, with a warning.
- `rebuild` of a folder refuses when it has no document or a folder of it cannot be opened. It also reads the first
  byte of every file before anything is deleted, and refuses when one does not open. A file that stops being readable after that
  check stops the rebuild there (`stopped`): the notes of that file and of those after it are gone until it opens and you run
  `rebuild` again.
- A volume unmounted inside the folder (its mount point left empty), a subfolder renamed while the folder is being listed, or a
  document moved into a new folder that may not be opened (there is a warning), counts as removed: `--purge-removed` deletes it.
- Timings with test fakes measure the mechanics, not the models.
- A retry of `remember` with a `key` that arrives after a later text of that key is taken as a new version, and brings the
  older text back. With the `at` of the first call it is known as a retry only while the journal still holds that first entry:
  an entry filed is dropped when its segment is reused, and after that the `at` does not help. Do not send again a call that
  returned. (Without a `key`, the same text is the same memory.)
- The order of memories queued by a release before 2.2, and copied by it when the journal reused a segment, is found by the
  boot clock, or by their time across a restart of the machine: a clock set back across a restart can leave the older text in
  force.
- Memories are filed one at a time. One that keeps failing for a reason that may pass (a text the model refuses or never finishes) is
  tried again after a delay that grows up to 5 minutes, and the others go on; those given later under its key wait for it. When another
  one fails too, with none filed in between, it is the model, and all wait. Nothing is lost, `search` finds them all meanwhile, and
  after three failures `status` says which one it is, in the process that files (another process does not know of the failures).
- A memory passed by others counts, once it is filed, as arrived before them: its raw copy is named by the second it was first passed, it
  is not merged into a note that holds a later text, and the notes filed meanwhile on its subject, or that share a rare value with it, are
  asked whether they change it. In `classic` mode nobody asks, as for any memory: the two notes stay side by side. A note that holds both
  an earlier and a later text is asked only for the later: the value of the earlier one stays unmarked, with its date.
- A `rebuild` from the raw copies and a `purge` tell which of two texts arrived later by the second in the names of their
  copies. A clock set back between two texts puts the later one first. Texts of one second are not after one another: filed again after a purge, the older one may be merged into the
  note of the newer.
- A document that says it replaces another may be merged into the note of the other. That note reads "partly superseded",
  `in_force=True` keeps it, as it holds the value in force too, and its title may be the earlier document's: read its status and its text.
  Whether a declared change is marked at all is for the models to recognise, and they miss some.
- A text kept both with an origin and without one, or a document that came again while a `rebuild` or a `purge` ran, can
  leave a raw copy no note cites. `check` names it, and the next `rebuild` removes it.
- A caller that changes the text of the items of `raw_items()` before `rebuild` gets a new copy beside the old one, and the
  next `rebuild` files both.
- After a `rebuild` that stopped, no sync cursor says what is filed: that of a folder keeps only the names, times and sizes of its
  files, and that of a connector of your own is gone. A `sync` run before the rebuild is run again files the documents still to do as if
  they arrived then, after what was said since. Run the rebuild again first.
- A process killed while it writes a file can leave a `.tmp` file beside it, which `check` names. Delete it.
- A text that gives only the new value of a fact, without saying that it changes an earlier one, is often not recorded as a
  change, and both values may stay, in one note or in two. Write what it replaces ("X is now B, it was A").
- `remember` with a text that is already in its note (the same `key`, or none) gives back the first receipt: a new `title` or new `fields`
  given with it are not written. Change them in the note, or remember a text that says what changed.
- A memory set aside with `fields` cannot be given back whole over MCP: `status` and `read_note` show its fields, but the MCP
  `remember` takes none. To keep them, remember it again from Python before you forget the one set aside.
- When memories set aside fill the queue, `remember` refuses every text, also one of those given again. Nothing is lost: read one
  with `read_note`, `forget` it with its id, then remember its text again.

## How to verify

From a checkout, the test suite exercises the journal, undo recovery, the filer, concurrent multi-writer locks, purge/forget byte checks,
the search index, and the passages index:

```bash
uv run pytest
```

You can also check two properties directly with the CLI and MCP server:
- start `llmwiki2 mcp` from several clients, call `remember`, and read `status` (the queue and failed counts return to 0);
- `forget` a memory, wait for `status`, and search the wiki folder for its text with any file search.
