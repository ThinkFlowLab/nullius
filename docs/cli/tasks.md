# Your tasks

Tasks you write are one benchmark of your user catalogue, of origin Custom, run as any other.
In the app, the Playground tab writes them and runs the ticked ones (`--units ids:A,B`); Run saves the task being edited first.

```bash title="Commands"
nullius standard task add <key> NAME --instruction TEXT|@FILE [--title T] [--answer TEXT | --command TEXT] \
    [--data NAME[=PATH]]... [--dockerfile FILE | --image REF] [--workdir DIR]
nullius standard task edit <key> NAME [the same fields] [--no-verifier] [--no-data] [--no-image]
nullius standard task show <key> [NAME] [--json]
nullius standard task delete <key> NAME
nullius standard units <key> --dataset <key>
nullius standard run <key> <agent> --model M [--backend container] ...
```

```bash title="Examples"
nullius standard task add my-tasks hello --instruction "Reply with one word: hello" --answer hello
nullius standard task add my-tasks notes --instruction @prompt.txt --data notes=./notes --command "test -s notes/sum.txt"
nullius standard task edit my-tasks hello --answer "hello there"
nullius standard run my-tasks goose --model gpt-5-mini --backend container
```

| Rule | Detail |
| --- | --- |
| The benchmark | `benchmarks/<key>/` in the user catalogue: its first task makes it, its last one deleted removes it, with its task sets. A key another entry, a dataset or a conformance kit has is refused. |
| Its files | `tasks.json`; `standard.json` and `benchmark.json` written from it. Edit them with this command only: a hand edit stops the run until the task is saved again. |
| A task's id | `NAME-` and eight hex digits of its instruction, verifier, data, Dockerfile or image and working directory. An edit gives a new id; jobs keep the old one's results. The title is not in it. |
| Verifier | None: the trial is Not checked. `--answer`: passes when the final message is the text, spaces around it aside. `--command`: passes when `sh -c TEXT` exits 0 in the workspace, in a container. |
| `--data NAME=PATH` | Copies the folder in, refusing links and special files, and records its files and bytes. Each trial gets a fresh copy in its workspace as `NAME`. A name is the benchmark's: tasks that name it share it, and taking it in again changes their ids too. `NAME` alone names one already in. |
| `--dockerfile` | No `FROM`: a layer on the base image. Its own `FROM`: the task's own image, built from the Dockerfile alone. |
| `--image` | The task's own image, `name@sha256:...`; a tag is asked of its registry and its digest saved, else refused. |
| `--workdir` | With its own image, needed: where the agent starts, and where data lands as `DIR/NAME`. |
| Its own image | Needs `sh` and glibc, else a setup error before the agent starts. No CA bundle: the agent gets the base image's. |
| Agents | `agent.task/v1`; `agent.workspace/v1` too once a task has data, a command, a Dockerfile or an image. `fit` names those tasks. |
| Where | A Dockerfile, an image, and on local processes a command, need `--backend container`. Data or an own image runs on this machine only: hosts and Boat are refused. Only the tasks a run takes count, after `--limit` and `--shard`. |

Exit codes: 0 done, 2 a usage error or a refusal, 3 no such benchmark of your tasks or task ([Exit codes and output](exit-codes.md)).
