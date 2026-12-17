# Nullius over MCP

These tools ask one Nullius server. The server can be on another machine: its files are not yours to read.

## Rules

- {evidence}
- {spend} `start_run` and `judge_trial` each do.
- {rate}

## The tools

- `server_info` gives the server's version and this token's scope. A `read` token cannot start runs.
- To read results, call `list_jobs`, then `get_job` and `get_trial`. `compare_jobs` puts jobs side by side; `get_leaderboard` ranks the agents of the open workspace on the tasks they share.
- To run, call `list_recipes`, then `check_run`, and give its question to the user. Call `start_run` with `confirm` only after the user agrees. Follow the run with `get_run`.
- `judge_trial` costs money; `get_judgements` reads stored answers for free.

{reading}

## Where to read more

- {terms}
- {pages}
