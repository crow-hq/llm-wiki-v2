# The wiki on disk and OKF v0.2

The wiki's on-disk format is derived from Google's [Open Knowledge Format (OKF) v0.2](https://github.com/GoogleCloudPlatform/open-knowledge-format).

**How it relates to OKF v0.2.** A wiki written here is a conformant OKF bundle
(§11): every note has a YAML frontmatter block with a `type`, and `index.md` and
`log.md` follow §8 and §9. On top of that it adds its own conventions:

- every folder has an `index.md`, and a folder's description is its entry in the parent's index (OKF: optional indexes);
- links are relative (OKF recommends bundle-absolute `/…` links), and `check` reports broken ones;
- `log.md` is the flat list of date-grouped entries of §9, kept in the order the changes came (oldest first, the title says so: `# Wiki log (oldest first)`), different from the OKF example, which shows the newest first (§9 gives no rule on the order): a change is one line appended at the end, whatever the length of the log. The heading of a day is the date of the change, so a clock that jumped leaves headings out of order, which `check` reports as a warning. `wiki.log(limit)` gives the newest lines first. A log written by an older version of llmw2 (newest first) is turned around once, when the wiki is opened; an older version that writes into a wiki already turned around adds its lines at the top, out of order;
- `raw/` holds the sources (`type: Source`), `# See also` holds the related notes, and there is one `log.md`, at the root;
- the root holds no notes: every note is filed in a topic folder, and the first note on a new subject opens one.

A raw copy is named `YYYYMMDD-HHMMSS-title.md`, the second it was saved (UTC), and its `generated.at` has microseconds. A
`rebuild` from these copies and a `purge` keep them: a note filed again cites the same copy, so its name is when the text
arrived, and that is the order texts are filed again in (the second of the name, then `generated.at`). Only the frontmatter of a
copy is ever written again: `external` is added when the text is external, `removed` when the document is gone at its source (it stays
through a `rebuild`), and `origin`, with `title` and `resource`, follows a file of a synced folder that is moved or renamed.

What somebody else adds is kept when the wiki writes the file again: other keys in a note's frontmatter or in its `generated`, and
other lines in the frontmatter of the root `index.md` (a title, a licence). A `rebuild` makes the notes anew, without their added keys.

A note taken in as it was (`import_notes`) has the same form: its other properties are under `fields`, and its source says
`steps: {name: as-notes}`, the note being the text of that raw copy, or `steps: {name: with-notes}` when it came with the sources it
cites. By it no document is merged into the note, and `rebuild` asks first.

It does not use OKF's trust and lifecycle fields (`verified`, `status`,
`stale_after`), attested computations (§10) or the `references/` convention.
Wikis are not checked against later OKF versions.
