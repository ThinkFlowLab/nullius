"""WebArena-Infinity's nop control: the app's own sanity script's loop on one task, its solver replaced by nothing.

    nop.py SCRIPT TASK_ID OUT PORT

The loop puts the seed state, applies the (empty) solver, puts the state back and runs the task's verifier, as the
oracle's run does; OUT gets {"passed", "said"}. The scripts come in three shapes, told apart by what they define."""
import importlib.util
import json
import os
import sys

script, task_id, out, port = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
spec = importlib.util.spec_from_file_location("sanity", script)
sanity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sanity)
with open(os.path.join(os.path.dirname(script), "real-tasks.json"), encoding="utf-8") as f:
    task = next(t for t in json.load(f) if t["id"] == task_id)
names = vars(sanity)


def nothing(state):
    pass


if "SOLVE_MAP" in names:                     # elation-prescriptions: a server per task, the seed state given
    names["SOLVE_MAP"][task_id] = nothing
    results = [names["run_single_task"](task, names["get_seed_state"](), port)]
elif "run_tasks" in names:                   # gmail: task ids, the seed state from data.js
    names["SOLVERS"][task_id] = nothing
    results = names["run_tasks"]([task_id], port, names["load_seed_state"]())
else:                                        # the other eleven apps
    names["SOLVERS"][task_id] = nothing
    results = names["run_tasks_sequential"]([task], port, names["generate_seed_state"]())
[(_, passed, said)] = results
with open(out, "w", encoding="utf-8") as f:
    json.dump({"passed": passed is True, "said": str(said)}, f)
