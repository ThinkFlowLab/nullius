# Nullius over MCP

These tools ask one Nullius server, maybe remote. You cannot read its files.

## Rules

- {evidence}
- {spend} `start_run` and `judge_trial` each do.
- {rate}

## The tools

- `server_info` gives the version and this token's scope. A `read` token cannot call `check_run`, `start_run`, `stop_run` or `judge_trial`.
- Read results with `list_jobs`, `get_job` and `get_trial`. `compare_jobs` sets jobs side by side; `get_leaderboard` ranks the open workspace's agents on shared tasks.
- `catalogue` lists benchmarks, agents, Modules and suites.
- To run, call `check_run` on a recipe from `list_recipes`; with none, the user saves one in the run builder. Call `start_run` only after the user agrees to the run and to any question `check_run` gave: it starts with or without `confirm`.

{reading}

## Where to read more

- {terms}
- {pages}
