# Your tasks

Tasks you write are one benchmark of your user catalogue, of origin Custom, run as any other.
A task is a folder. In the Playground, Save writes your edits and keeps the editor open.
Open Run setup to choose an agent and tick the tasks to run (`--units ids:A,B`).
Save any further edits before you press Run. Open last run shows the results in a new tab.

```text title="A task"
NAME/instruction.md   the agent's prompt
NAME/task.json        optional: {"title": "...", "image": "name@sha256:...", "workdir": "/abs"}
NAME/answer.txt       a verifier, at most one: the expected answer,
NAME/verify.sh          a command,
NAME/rubric.md          or what passes, judged by a model
NAME/Dockerfile       optional
NAME/data/            optional: the trial's starting files
```

```bash title="Commands"
nullius standard task example DEST
nullius standard task add <key> FOLDER [--name NAME]
nullius standard task edit <key> FOLDER [--name NAME]
nullius standard task export <key> NAME DEST
nullius standard task show <key> [NAME] [--json]
nullius standard task delete <key> NAME
nullius standard run <key> <agent> --model M [--judge-model M] [--backend container] ...
```

```bash title="Examples"
nullius standard task example ./examples
nullius standard task add my-tasks ./examples/hello
nullius standard task edit my-tasks ./examples/hello
nullius standard task export my-tasks hello ./out
nullius standard run my-tasks goose --model gpt-5-mini --judge-model gpt-5-mini --backend container
```

| Rule | Detail |
| --- | --- |
| The examples | `task example` writes three tasks to the chosen folder. In an empty Playground, expand `examples` to edit the same unsaved tasks. They are `hello` (an answer), `notes` (a rubric and data) and `boxed` (a command, a Dockerfile and data). |
| Save | With only examples, Save adds them all. When you create your own task, Save includes only the examples you edited. |
| The benchmark | `benchmarks/<key>/` in the user catalogue: its first task makes it, its last one deleted removes it, with its task sets. A key another entry, a dataset or a conformance kit has is refused. |
| Its files | `tasks/NAME/` exactly as given, `export` gives it back. `tasks.json`, `standard.json` and `benchmark.json` are written from them. Edit with this command or the Playground: a hand edit stops the run until the task is saved again. |
| A folder | Anything else is refused, with what to do; links and special files too, never followed. `edit` replaces the task whole. Tasks of an older format are refused: delete the entry and add them again. |
| A task's id | `NAME-` and eight hex digits of its files, `task.json` without its title. An edit gives a new id; jobs keep the old one's results. |
| Verifier | None: the trial is Not checked. `answer.txt`: passes when the final message is the text, spaces around it aside. `verify.sh`: passes when `sh -c` of it exits 0 in the workspace, in a container. `rubric.md`: the run's judge reads the instruction, the rubric and the final message and says pass or fail, with why; a reply that is neither is an error of the task. |
| The judge | No default: a run of a task with `rubric.md` needs `--judge-model`, the Playground's Judge. |
| `Dockerfile` | No `FROM`: a layer on the base image. Its own `FROM`: the task's own image, built from its folder. |
| `image` | The task's own image, `name@sha256:...`; a tag is asked of its registry and its digest saved, else refused. Not with a Dockerfile. |
| `workdir` | With its own image only, and needed: where the agent starts, and where `data/` lands. |
| Its own image | Needs `sh` and glibc, else a setup error before the agent starts. No CA bundle: the agent gets the base image's. |
| Agents | `agent.task/v1`; `agent.workspace/v1` too once a task has data, a command, a Dockerfile or an image. `fit` names those tasks. |
| Where | A Dockerfile, an image, and on local processes a command, need `--backend container`. `data/` or an own image runs on this machine only: hosts and Boat are refused. Only the tasks a run takes count, after `--limit` and `--shard`. |

Exit codes: 0 done, 2 a usage error or a refusal, 3 no such benchmark of your tasks or task ([Exit codes and output](exit-codes.md)).
