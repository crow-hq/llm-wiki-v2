# The library: sync connectors, classifier cache, areas and steps

The guide to the whole library is [docs/library/index.md](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/library/index.md).

To keep the wiki in step with a source, hand `sync` a connector. Each document
keeps its `Origin` (where the original lives), so an unchanged file costs no model
call and a deleted one is marked in the raw copy while its notes stay:

```python
from pathlib import Path
from llmw2 import LocalFolderSource, sync

report = sync(wiki, LocalFolderSource(Path("~/OneDrive")))   # a folder, e.g. one rclone keeps in sync
print(report.to_dict())                                      # created, merged, unchanged, removed, skipped, errors
```

A connector for another service is any object with `name`, `account`,
`changes(cursor) -> ChangeBatch` and `fetch(change) -> bytes` (`SourceConnector`);
the cursor of the last sync is kept in `.llmw2/sync/` inside the wiki. A folder is handed over in pages of 200 changes and the
cursor is saved after each page, so a sync of thousands of documents that stops resumes where its last page ended.

For a wiki you rebuild or audit often, `classifier.cache` (`OKF_CLASSIFIER_CACHE=true`) keeps the classifier's answers in the
bundle, as hashes and answers only: a rebuild, a resumed sync or a repeated audit then asks it nothing it was asked before. It
does not save anything on a sync of new documents. See the [library guide](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/library/index.md).

**Your own top-level areas.** Make them with `create_folder` before the first sync, each with a description (the
classifier routes by it); to keep it idempotent, `if wiki.tree().find("/finance") is None: wiki.create_folder("/", "finance", "...")`.
Folders made by hand count in `max_top_folders`: set it to the number of your areas and the wiki is closed (no new
top-level folder, the notes go to the likeliest area); a higher value leaves it open. `delete_folder` deletes the notes
in it. For different permissions, use one wiki per domain.

The wiki never opens or proposes an area by itself: proposals come from you, and the list of deviated notes helps you
compose them. `propose_area(label, description, notes)` queues one (the notes by id or path; the queue is kept in the
wiki, in `.llmw2/proposals.json`, and nothing moves yet), `proposals()` lists the open ones, `dismiss_proposal(id)` closes one,
and `confirm_proposal(id, *, over_limit=False)` opens the root (counted in the limit: refused when the wiki has as many, unless
`over_limit`) and moves into it only the proposed notes still there, each with `moved_from` (the folder it came from) and
without its `overflow` mark, with no rebuild and no other note touched. `rename_root(path, new_name)` renames a top-level
folder and `merge_roots(source, target)` moves all of one into another and deletes it; links follow, descriptions stay,
and each is one line of `log.md`. The same from the terminal (`llmwiki2 proposals [add|confirm|dismiss]`, `rename-root`,
`merge-roots`), the HTTP API and the **Areas** page (create an area, confirm or dismiss the open proposals, rename, merge;
proposals are added through the API, the CLI or the memory, not from the page), and from chat with the memory tools
`create_area`, `propose_area`, `proposals` and `confirm_area(id, yes)`.

Every step of the ingest and ask flows (summarize, route, match, merge, select, answer…)
is a function you can replace: with a rule, several model calls or a service of
your own, while the core keeps checking and writing. The guide to the whole
library is in [docs/library/](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/library/index.md),
the steps in [docs/library/steps.md](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/library/steps.md),
and runnable programs, some with no key, in [examples/](https://github.com/crow-hq/llm-wiki-v2/tree/main/examples).
From 1.0.0 the library follows semantic versioning; what that covers and what it does not is in the
[Compatibility](https://github.com/crow-hq/llm-wiki-v2/blob/main/docs/library/index.md#compatibility) section of the guide.
