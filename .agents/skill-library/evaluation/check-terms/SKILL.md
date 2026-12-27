---
name: check-terms
description: Read a benchmark's licences at its pin and propose its definition's fields. Use on import, before labelling or sharing fixes, or to ask whether its data may be shared, changed or used commercially.
---
# Check a benchmark's terms

Read what a benchmark's code and data licences allow, at the commit each version pins, and propose the fields that
record it. You propose; a person accepts. Never run the benchmark. In data files, search for a canary line only:
read no task text.

Below, `PY` is the Python that `nullius skill check-terms` prints and `KEY` the benchmark's key. `ENTRY` is the
entry folder that is read:

- a caller gives it: a new entry's draft, or the source entry that it keeps, with its `NULLIUS_CATALOGUE`;
- else the first command prints it. An accepted diff then goes into the folder the second prints, which copies a
  bundled entry into user storage. Say so first.

```bash
PY -c 'from nullius.catalogue import catalog; print(catalog.entry_dir("KEY"))'
PY -c 'from nullius.catalogue import catalog; print(catalog.writable_dir("KEY"))'
```

## Read

At the pinned commit and where the data is hosted, read the code's and the data's licences (`LICENSE*`, the README,
the dataset card), a gate (terms or a form before the download), and a request against resharing or training on the
data (a canary line in the README, the card or the data files). Data kept in the code repository with no card: each
`LICENSE*` and README from the root down to the data's folder; a code licence silent on the data is reported as that.
Each version on another commit or repository is read there too: terms change between pins. A canary or a request
against training alone is reported and changes no field.

## Propose

One ```diff block of `ENTRY/standard.json` and `ENTRY/benchmark.json`:

- gated data, data its authors ask not to reshare, or records about real people (patients, clients):
  `units.redistribute: false`;
- terms that forbid sharing a changed copy (CC BY-ND, BY-NC-ND, "do not modify"): `units.share_changes: false`,
  and `upstream.origin` (`official` or `experiment`) in each version's own block (a file without `versions`: its
  `upstream`): validation then infers none;
- non-commercial terms: the Good to know line `For non-commercial use (LICENCE).`, such as `(CC BY-NC 4.0)`, in the
  entry's `good_to_know` and in each version's own list (a version's list replaces the entry's);
- `upstream.license` as read, the code's and the data's apart when they differ: `MIT (code), CC-BY-4.0 (data)`.

Any other condition (shared only encrypted, a form of attribution) is quoted in the report and sets no field. A
Harbor-only entry (no `standard.json`) gets the Good to know line alone.

## An experiment version under `units.share_changes: false`

The data is what the data's licence covers, by its own words (`LICENSE_DATA`, the README, the card), never by file
type: quote that scope and the paths it names. It names none: `PATH` is the whole tree. Fetch the official version's commit and the experiment's into one
clone. Each path must exist at the official commit, else stop and say which:
```bash
git -C CLONE ls-tree --name-only OFFICIAL -- PATH...
git -C CLONE diff --stat OFFICIAL EXPERIMENT -- PATH...
```
The diff prints nothing, and the two versions' `datasets` and `files` name the same `path`, `url` and `sha256`:
propose `upstream.data_unchanged: true` on that version. Otherwise list what changed and report `data changed`:
validation refuses the version, so the user removes it or keeps it local, never shared.

## Report

- Each term quoted with its place, or `none found` with the places searched.
- The diff, then `matches` when the definition already says all of it, else `differs`.

A workflow that runs this stops on `differs` until the user applies or rejects the diff, and on `data changed` until
the user removes that version.
