# Prove a benchmark

Two controls and two driver checks per dataset, recorded in the benchmark's proofs.

```bash title="Prove"
nullius standard prove <benchmark>[@version] [--dataset D] [--units FILE] [--limit N] [-j N] \
    [--judge-model M] [--provider P] [--jobs DIR] [--stamp STAMP] [--shard I/N] [--launch LAUNCH] [--remove-images] [--from-run]
```

| Check | Passes when |
| --- | --- |
| `nop` | Nothing passes, or every score at the floor (`expect`) |
| `oracle` | Everything passes, or every score at the ceiling (`expect`) |
| `units` | Two drivers give the same unique ids, as many as declared |
| `leak` | After `setup`, the oracle's answer is in neither prompt nor workspace; references under 12 characters skipped, counted |

| Flag | Does |
| --- | --- |
| `--dataset` | One dataset (default: each) |
| `--units FILE` | One id per line, as [run](run.md#a-list-of-units); controls and leak on those ids, stability on all; choose `--dataset` when several exist |
| `--limit` | The first N units; fewer never replaces more |
| `--judge-model`, `--provider` | The judge and its provider |
| `--jobs`, `--stamp` | Control jobs' directory (default `jobs_standard/`) and time stamp |
| `--shard I/N`, `--launch` | Controls and leak on that shard, units on all; recorded as `shard` |
| `--remove-images` | Remove each image the proof pulls or builds after its unit, so the oracle pulls it again; by default they stay |
| `--from-run` | Started by Nullius: `OPENAI_API_KEY` only, saved settings unread |

Selected evidence goes under `proven.<dataset>.selections`, keyed by its selection,
limit and shard. Each check records the file name, SHA-256, listed ids and selected
ids in dataset order. Nonredistributable ids and file names are omitted, keeping
the digest and selected count. A selected pass or failure never changes the
corresponding dataset proof. A later dataset proof keeps selected evidence.
The page's **Run control checks** takes the same units file path on the app's machine.
`--job CONTROL=DIR` with `--units` requires that job to cover exactly those ids.

Passes go under the version's `proven.<dataset>` in [proofs.json](../standard.md#what-is-proven), fails under `proven.<dataset>.failed`. `prove KEY@NAME` proves a version; `run KEY nop` runs one control ([Run a benchmark](run.md)).

<div class="grid cards" markdown>

- [The standard](../standard.md#controls-and-proofs)

    The record.

- [Conform an agent or a Module](conform.md)

    The other side of a proof.

</div>
