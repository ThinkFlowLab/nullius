# Task flags

The flags the trial page's User judge tab writes, from a shell. See [User judge](../field-guide.md#user-judge).

```bash title="The flag commands"
nullius flags list        <root> <job id> [--json]
nullius flags set         <root> <job id> <task> --kind flawed|ambiguous --category C [--evidence E] [--pending [--by NAME]]
nullius flags accept      <root> <job id> (<task> | --all-pending)
nullius flags remove      <root> <job id> <task>
nullius flags copy        <root> <from job id> <to job id>
nullius flags import      <root> <job id> --from FILE [--prefix P] [--by NAME]
nullius flags feasibility <root> <job id>
```

A task is named as `nullius runs show` prints it. When two units of a standard run share that name, name the unit itself. A flag saved under such a name is on neither unit: `accept --all-pending` leaves it, `remove` takes its saved name.

A flag from `set` counts at once. One from `set --pending`, `copy`, `import` or `feasibility` waits for `accept`, and never replaces an accepted flag. A flag from `copy` or `feasibility`, or an imported record with an `identity`, goes to the exact task it names: a run that holds that unit at several versions takes it only when it covers that version's trials alone, else it `would also cover another version`. A record's `task_version` is the checksum its trial recorded: a run whose trials of that task recorded another is `not in the job`. `import --by` names who proposes the flags; without it, the person running the import. Exit codes: `0` done, `2` usage, `3` not found, `4` invalid input.
