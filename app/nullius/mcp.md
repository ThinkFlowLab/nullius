# Nullius over MCP

These tools ask one Nullius server, maybe on another machine. Its files are not yours.

## Rules

- {evidence}
- {spend} `start_run` and `judge_trial` each do.
- {rate}

## The tools

- `server_info` gives the server's version and this token's scope. A `read` token cannot call `check_run`, `start_run`, `stop_run` or `judge_trial`.
- Read results with `list_jobs`, `get_job` and `get_trial`. `compare_jobs` sets jobs side by side; `get_leaderboard` ranks agents on their shared tasks.
- To run, call `check_run` on a recipe from `list_recipes` and ask the user its question. With no recipe, the user saves one in the run builder. Call `start_run` with `confirm` only after the user agrees; `get_run` follows it.
- `judge_trial` costs money; `get_judgements` reads stored answers for free.

{reading}

## Where to read more

- {terms}
- {pages}
