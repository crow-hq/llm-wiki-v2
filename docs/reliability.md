# How we test reliability

Every figure below comes from our own runs. Most of the harness is not public yet (see [How to reproduce](#how-to-reproduce)).
Read the caveats next to each figure: they are part of the result.

## What we test and why

CROW is used as the memory of agents. Many agents write to one wiki at once, on one machine. A process can die at any moment.
So we ask five questions:

1. Does `remember` answer fast, and is the answer a promise? (The text is on disk before the call returns.)
2. If a process is killed, is every confirmed memory still there, and only once?
3. Do many agents on one wiki lose or duplicate anything?
4. After `forget` or `purge`, is the text really gone from the folder?
5. Does a search stay fast while others write, and while the index is being built?

We compare with release 1.0.5 where it can run the same test.

## Setup

- Machine: one Windows 11 laptop (AMD Ryzen 7 4800H, 16 threads, 32 GB RAM), NTFS. The 100-agent runs (section 7) used the same
  laptop, in Ubuntu 24.04 under WSL2 on ext4 (a virtual machine with 15.3 GiB, not bare metal). Other programs were running during the runs (CPU about 40% on average in the early
  simulations). We did not isolate the machine.
- Code: the 2.0.0rc1 line. Which exact build ran each test is in the table. Two runs are on a build a few changes before the last
  one.
- Models: two kinds of run.
  - **Test fakes** (the library's own test models). They make every run repeatable and free. They measure the mechanics: the
    journal, the filer, locks, the index. They do **not** measure real models, and with real models filing is slower.
  - **Real models**. A cloud writer and classifier (GLM-5.3-flash with Jev), 8 sessions in parallel, 3 repetitions. And local
    models through Ollama (LFM3 1.7B, tev1s, EmbeddingGemma 2), 3 repetitions.
- Wikis: an empty wiki ("W0"), a 5,000-note synthetic wiki ("W5k"), and a wiki of 49,979 notes filed from real Enron mails
  ("W50k", section 6).
- Simulation: each agent runs 4 sessions; each session is a new process. In the MCP arm each session starts the library's MCP
  server over stdio, as `llmwiki2 mcp` does. 50 agents means 200 sessions. In every run we check that each process loaded the
  library under test.
- Every simulation criterion was written before the first run. The ones we changed later are listed in the CHANGELOG limits
  below.

## Results

| # | Claim | Figure | Wiki | Processes | Models | Runs |
|---|---|---|---|---|---|---|
| 1 | `remember` confirmation, median | about 8 ms (8.0 to 8.5 ms), against 13.6 to 18.9 s with 1.0.5 (about 16 s) | the bench's wiki (size not recorded in the summary) | 8 MCP sessions | real, cloud | 3 runs of 2.0.0rc1, 6 of 1.0.5; median call of each run |
| 2 | Kill tests | 200 kills, 648 confirmed memories, 0 lost, 0 duplicated | test wiki (size not recorded in the summary) | 4 parallel streams | not recorded | 1 campaign of 200 kills |
| 3 | 50 agents on one wiki, over MCP | 868 confirmed writes, 0 lost, 0 duplicated, `check` with no errors (11 warnings) | W5k | 50 agents, 200 sessions, 18 killed | test fakes | 1 run |
| 4 | After forget/purge | 0 bytes of the forgotten text in any file of the folder (6,844 files scanned in the 50-agent run) | W0 and W5k | as in 2 and 3 | test fakes; also real local models on a small wiki | every simulation run |
| 5 | Search p99 while another process writes | 2,526 ms before, 47.9 ms after | a test wiki | 20 reader threads, 1 writer | none (search only) | 1 run of a micro-benchmark |
| 6 | First search and first delete in a new process on a 50,000-note wiki, index built | search 0.67 s, against 28.3 s with 1.0.5; delete 0.58 s, against 25.9 s | W50k | 1 | test stubs | 3 runs of each version; median |
| 7 | 100 agents on one wiki (Linux) | 502 confirmed memories, 24 agents killed, 0 lost, 0 duplicated, in each of 2 runs; cross-reads 610/610 and 658/658 | a new wiki | 100 agent processes | test fakes | 2 runs |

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
- The build under test is a release-candidate build before the last few changes. We checked its source in the run's metadata.

### 2. Kill tests

See [How a kill test works](#how-a-kill-test-works). On the final build, 200 kills (104 at a random instant, 96 during a write)
left 648 memories that had been confirmed to the caller. After recovery and a full drain, none was missing and none was in two
notes. No error was left open. The same test on two earlier builds gave 682 and 652 confirmed, also with none lost or duplicated.

Caveats: the count of confirmed memories changes from one campaign to the next, because the kill instants are random. After
recovery the library's `check` still printed something in 20 of the 200 kills. None of it was a new problem after recovery, but
we have not yet written up what those 20 lines are.

### 3. 50 agents on one memory

50 agents, 4 sessions each, over MCP, on a 5,000-note wiki, with kills in the MCP server processes. 868 writes were confirmed
(727 facts, 50 + 50 preferences, 41 secrets). After the drain: 0 lost, 0 duplicated, queue 0, failed 0, `check` with no errors.

Caveats:
- This cell was run on the build before the last changes. On the final build we ran 50 agents on an **empty** wiki and 30 agents
  on the 5,000-note wiki, three times each: no loss and no duplicate in any of the six runs. We did not re-run 50 agents on 5,000
  notes on the final build.
- Test fakes. The timings of this run measure the mechanics only.
- In this run 29 memories were filed in an existing folder because the limit on top-level folders allowed no new one. It loses
  nothing. It is in the run's own report.
- One run. We have not repeated this exact cell.

### 4. Forget

See [How forget is verified](#how-forget-is-verified). In every run, 0 bytes of the forgotten text in any file of the folder,
and `search` did not find it.

### 5. Search while others write

This is a micro-benchmark, not the agent simulation: 20 readers for 20 s, one writer adding a note every 0.2 s. The 99th
percentile of a search went from 2,526 ms to 47.9 ms, because readers no longer wait for the writer's lock. The 95th percentile
went from 169 to 32.8 ms.

Caveats:
- The worst search was still 2,588 ms in the run after the change (10,885 ms before). The median got slower, from 10.8 to 18.5 ms.
- One run, taken when the change was made. We did not repeat it on the final build.
- In the 50-agent run above, search p99 under write load was 341 ms (50 agents). The 1.0.5 figure we hold for the same
  test is 5,220 ms, but at 30 agents, so the two are not a like-for-like pair.

### 6. First search and first delete on a large wiki

A new process opens a 50,000-note wiki (49,979 notes filed from Enron mails) whose search index was already built, and makes one
call. The model calls are replaced by instant test stubs, so the times are the library's alone. 3 runs of each version, one new
process each, with the file system cache warm (not a cold start of the machine).

- **First search:** 0.67 s (0.64 to 0.70 s), against 28.3 s (27.5 to 29.8 s) with 1.0.5, because 1.0.5 builds its index in memory
  first. Opening the wiki adds about 0.7 s: 1.4 s against 29.1 s in all. Both versions returned 8 notes with the expected one among
  them for each of the five questions asked. The next searches of the same process took about 50 ms, against about 3.3 s.
- **First delete** (`delete_note`): 0.58 s (0.56 to 0.70 s), against 25.9 s (19.4 to 26.8 s) with 1.0.5. Each run deleted a different
  note; in every run the note was gone from the disk and no longer found by `search`.

Caveats:
- One wiki, of short notes from mails, with its index already built. On a **fresh copy with no index** the first search waits up to
  4.75 s and may be partial while the index is built; building it takes longer than in 1.0.5 (see [Known limits](#known-limits)).
- The first **answer** is not part of this figure. With `answer_sources` on (the default), the first answer of a new process on this
  wiki reads every note before it ranks the passages of their sources: ready for the model after 21.6 s (20.7 to 21.7 s), against
  28.6 s with 1.0.5, and after 0.64 s with `answer_sources` off; the later answers of the same process were ready after about 2.3 s.
  See [Known limits](#known-limits).
- Test stubs: the time of a real model comes on top, the same for both versions.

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

A power cut is not simulated: we kill the process, not the machine. We have not recorded whether the child used test fakes
or real models in this test; treat it as a test of the journal and recovery, not of the models.

## How forget is verified

Each simulated agent writes a memory with a unique secret token, later asks to forget it (`purge` over the API, `delete_note`
over MCP), and the run goes on.

At the end, a new process drains the queue and waits for the journal seals that the forget left to the filer (up to 120 s). Then
the checker reads **every file** in the wiki folder as bytes and counts the occurrences of each forgotten token. The folder
includes the notes, the journal segments, the search index and its WAL, and the vector files. The pass criterion is 0
occurrences in any file, and that `search` returns nothing for the token.

What this does and does not show:
- The check is made after the drain, not right after the call. The text can stay in the journal for up to about one second
  after a delete answers, until the filer seals the segment. The call says so in `pending: ["journal"]`.
- A process that read the note before the purge keeps its text in memory until it exits.
- The tokens are plain strings. The check does not look for paraphrases or for text a model may have copied elsewhere.
- In the simulations the models are fakes, so no real model call could have kept a copy. In a separate run with local models
  on a small wiki, 5 of 5 notes were removed and the raw text was gone.
- 1.0.5 does not know the journal. Its purge does not forget queued entries, and its delete leaves the text in the journal
  segments.

### 7. 100 agents on one folder (Linux)

100 agent processes, each with its own facts, `remember` into one new wiki folder, read their own facts and the other agents'
through `search`, and one of them `purge`s a secret. 24 agents are killed with SIGKILL in the middle of their writes and
restarted, and re-send what was not confirmed. The models are the library's test fakes, so this measures the memory (journal,
locks, filer, search, purge), not a language model. Code at commit 4508102 of the 2.0.0rc line, Ubuntu 24.04 in WSL2, ext4,
two runs from a new folder each.

| run | confirmed | killed | lost | duplicated | cross-reads found | `remember` p50 / p95 | `search` p50 / p95 | filing lag p50 / p95 | told to wait (QueueFull), retried | total time |
|---|---|---|---|---|---|---|---|---|---|---|
| 100-1 | 502 | 24 | 0 | 0 | 610 / 610 | 52.8 / 203 ms | 0.9 / 24 ms | 9.9 / 10.5 s | 120 | 27.1 s |
| 100-2 | 502 | 24 | 0 | 0 | 658 / 658 | 53.3 / 205 ms | 0.9 / 19.6 ms | 9.3 / 10.1 s | 123 | 26.2 s |

After the purge, 0 bytes of the secret were left in any of the 1,021 files of the folder, in both runs.

What this does and does not show:
- `remember` took about 53 ms at the median here, against about 8 ms in section 1: 100 processes write to one journal at
  once, against 8 sessions there. The confirmation is still a write to disk before the answer.
- At this load the queue fills: about 120 writes per run were told to wait and were retried by the agent, and none was lost.
  With 50 agents on the same machine none was told to wait, and the filing lag was about 4 to 5 s instead of about 10 s.
- WSL2 is a virtual machine whose ext4 disk is a file on NTFS. It is Linux in a VM, not Linux on bare metal.
- A process kill is not a power cut: the machine and the disk stay up.

## Known limits

From the CHANGELOG of 2.0.0rc1 and the notes after it:

- Sections that move or delete whole folders (`rename_root`, `merge_roots`, `delete_folder`, `clear`, a batch's tidy) have no
  undo. A crash in one is not covered. `check` lists what it finds.
- Each document filed costs a few more disk flushes: about +45 ms on NTFS. A forget on a small wiki is slower than in 1.0.5 by
  tens of milliseconds.
- Each journal seal writes 16 MiB of real zeros, on every system. Count it in the wear of the disk.
- `remember` waits at most 0.2 s (API) or 1 s (MCP) for a place and then says "NOT saved" with a time to retry. A single
  writer stops at 224 places of 256.
- Going back to a 1.x on the same wiki is safe only with an empty queue.
- A note deleted by a 1.x stays in the search index until the next sync.
- The parse cache trusts mtime, size, inode and ctime. On Windows a note rewritten with the same size and its old time put back
  by hand is not seen.
- Notes edited by hand show up after about a second.
- On a large wiki the first answer of a new process with `answer_sources` on (the default) reads every note, to rank the passages
  of all their sources: about 22 s on 50,000 notes (section 6). Turning it off (`OKF_ANSWER_SOURCES=false`) answers from the notes
  alone, without that read.
- The first search on a wiki with no index waits up to 4.75 s, then may be partial (even empty) while the index is built. The
  wait is a bound on the wait, not on the answer: with 30 processes opening a 5,000-note wiki together, one first search took
  6.6 s in one run of three. While the index builds, searches are slower: p95 1 to 2.8 s with 30 sessions on 5,000 notes. The
  whole build is about 1.65 times slower than 1.0.5 on 50,000 notes. `llmwiki2 index` builds it first.
- With many short processes, filing is slower than with one long server shared by all agents.
- With a local model that takes one request at a time, the first documents are filed later than in 1.0.5.
- Measured on Windows/NTFS, and on ext4 in a WSL2 virtual machine (section 7, test fakes). f2fs, eMMC, aarch64, bare-metal Linux
  and network disks are not tested. No test ran for months.
- Timings with test fakes measure the mechanics, not the models.

## How to reproduce

What you can run today, from a checkout:

```bash
uv run pytest
```

The test suite covers the journal, the undo, the filer, forget and the search index with unit tests. The kill, simulation and
timing harnesses are not in it.

What is internal today, and not published:
- the 200-kill harness (random and during-write kills, recovery, three checks);
- the agent simulation (50 agents, 4 sessions each, MCP and API arms, the ten criteria C1 to C10, the byte scan for forget);
- the timing bench against 1.0.5 and the real-model runs.

What we plan to publish: a demo of several agents on one memory in `examples/agents-demo` (not in the repository yet), with the
kill test and the byte scan so that you can run them on your own machine. Until it is out, treat the figures as ours.

You can already check two things by hand with the public tools:
- start `llmwiki2 mcp` from several clients, call `remember`, and read `status` (the queue and failed counts return to 0);
- `forget` a memory, wait for `status`, and search the wiki folder for its text with any file search.
