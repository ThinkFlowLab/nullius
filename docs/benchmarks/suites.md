# Suites

Find the catalogue's [suites](../concepts.md), and write one of your own.

## Find suites

| Where | Shows |
| --- | --- |
| `nullius standard list` | Each suite under `suites:`, with its members, their pins, task counts and Leaderboard axes |
| *Benchmarks* page | The suites as cards of their own, beside the benchmarks |
| `/suites/<key>` | One suite: its members, versions and its *Leaderboard* |

## Write a suite

1. Find your user catalogue:

    ```bash title="Your catalogue folder"
    nullius paths
    ```

2. Make `suites/<key>/suite.json` in it; the folder's name is the key:

    | Field | Supply |
    | --- | --- |
    | `schema` | `nullius.suite/v1` |
    | `key` | The folder's name: lowercase letters, digits and dashes |
    | `label` | Its name, as shown |
    | `summary` | One line |
    | `versions` | By version: `tasks`, a task file beside `suite.json`, and optional `settings` |
    | `default` | One of `versions` |

3. Write each version's task file, `{"tasks": [...]}`, one entry per task:

    | Field | Supply |
    | --- | --- |
    | `benchmark` | The member benchmark's key |
    | `version` | Its pin: a catalogue version, or the commit its definition was tested at |
    | `dataset` | A dataset id of that benchmark |
    | `task` | A task id of that dataset |

4. Optional, `settings` of a version, by benchmark:

    | Setting | Supply |
    | --- | --- |
    | `setup` | The member runs its own procedure, whoever the participant, with the run's model: `model`, or `original`, which names that model as its paper does. Omitted: the participant runs it |
    | `bench_options` | The member benchmark's own options |

5. Check it: `nullius standard list` lists it, or prints `problem: suite <key>: ...` and exits 1.

!!! note "A version is frozen"
    Change its tasks or settings as a new version.

- **Overlay**: a user suite replaces the bundled one of the same key, whole folder.
- **Keys**: a benchmark's key, or `none`, is refused.
- **One pin**: a benchmark pinned twice in one task file is refused.

The bundled example: `app/nullius/catalogue/suites/dmbench/` in a source checkout.

<div class="grid cards" markdown>

- [Run a suite](../cli/run.md#a-suite)

- [A suite in the builder](../builder.md#a-suite)

- [A suite's Leaderboard](../field-guide.md#leaderboard)

- [Pages and commands](../cli/pages.md)

</div>
