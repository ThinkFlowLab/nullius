"""ARC-AGI-2's driver for the Nullius standard (JSON lines on stdin and stdout).

The upstream is ARC Prize's testing harness, arc-agi-benchmarking, at the pinned
commit ($NULLIUS_UPSTREAM), installed with its own lock file: its loader, its
prompt, its parser, its runner and its scorer are imported or run, never copied.
The tasks live in another repository, ARC-AGI-2, pinned in data-source.json.

data   - the harness's README clones ARC-AGI-2 beside it; here that repository
         is fetched once at its pinned commit, beside the upstream, and its
         data/evaluation folder checked against the digest data-source.json
         records (each file's name and sha256, in name order)
units  - an agent's: one per test input, <task>_<index> from 0, tasks in name
         order as the harness's batch runner lists them. The harness builds one
         prompt per test input, so a task with several is several units.
         The original setup's: one per task, the harness's own unit
setup  - the harness's own prompt for the test input (prompt_manager's
         convert_task_pairs_to_prompt over its own loaders' pairs), unchanged
score  - an agent's: the last message saved as the harness saves one attempt,
         read by its Attempt schema (whose validator runs its parser) and checked
         by its ARCScorer.score_task against the task; 1 when the grid is right.
         The original's: the submission file main.py wrote, scored by the same
         ARCScorer: the share of the task's test inputs solved by one of its attempts
oracle - the test input's own output grid, written as the prompt writes a
         training output
answer - a setup's: the harness's main.py, run as its README runs one task
         (--data_dir, --config, --task_id, --save_submission_dir), with
         --num_attempts from the option of that name; its retries are its own default.
         original: --config is one of the harness's own model configurations, by
         its name in models.yml, which holds every setting of the call; none is
         written here. model: the README's way to add a model, a configuration
         entry in models_private.yml, the git-ignored file its loader reads
         beside models.yml: the configuration standard.json's runs_as names,
         every setting kept, its model_name the model chosen; the temperature
         option is that entry's temperature.
         Either way the configuration's adapter finds the unit's relay as its
         SDK reads an address from the environment (OpenAI's OPENAI_BASE_URL,
         Anthropic's ANTHROPIC_BASE_URL), and the relay's word in the key
         variable the configuration names. Its log, its raw API log and its
         submission stay in the unit's folder
preflight - a setup's: the first request the harness's own adapter sends for
         that configuration, on a one-line prompt, cut at its SDK's transport

Ours: fetching and checking the data, naming the units, the filler fields of an
agent's attempt record (no usage, no cost: it came from no adapter), the model
setup's entry (runs_as's, another model_name), and reading the files the harness wrote.
"""
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import warnings
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
UPSTREAM = os.environ["NULLIUS_UPSTREAM"]
DATASET = os.environ.get("NULLIUS_DATASET_ID", "")
# main.py loads a .env from any folder above it. None is read here, by main.py or this process: the
# address and the key are the relay's, and a .env could select Anthropic's workload identity, past the relay.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
with open(os.path.join(HERE, "data-source.json")) as f:
    SOURCE = json.load(f)

with contextlib.redirect_stdout(sys.stderr):        # stdout carries the replies
    import yaml                                      # the harness's own, for its configuration file
    import arc_agi_benchmarking
    from arc_agi_benchmarking import utils
    from arc_agi_benchmarking.prompts.prompt_manager import convert_task_pairs_to_prompt
    from arc_agi_benchmarking.schemas import ARCTask, BenchmarkedTaskResults
    from arc_agi_benchmarking.scoring.scoring import ARCScorer
    from pydantic import ValidationError

PACKAGE = os.path.dirname(os.path.abspath(arc_agi_benchmarking.__file__))
NUM_ATTEMPTS = os.environ.get("NULLIUS_OPTION_NUM_ATTEMPTS")      # an original run's; unset, main.py's own default
TEMPERATURE = os.environ.get("NULLIUS_OPTION_TEMPERATURE", "default")
# The adapters whose SDK reads its address from the environment, by the provider a configuration
# names: the variable, and whether the address keeps the relay's /v1 (Anthropic's SDK adds its own).
ADDRESS = {"openai": ("OPENAI_BASE_URL", True), "anthropic": ("ANTHROPIC_BASE_URL", False)}
SUBMISSIONS = "submission"                          # in the unit's folder: what main.py saves


@contextlib.contextmanager
def locked(path):
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def digest(folder):
    """A folder's files as one sha256: each file's name and its sha256, in name order."""
    h = hashlib.sha256()
    for name in sorted(os.listdir(folder)):
        with open(os.path.join(folder, name), "rb") as f:
            h.update(name.encode() + b"\0" + hashlib.sha256(f.read()).digest())
    return h.hexdigest()


FOLDER = []


def data_dir():
    """The dataset's task folder: the data repository at its pinned commit, fetched once and checked."""
    if FOLDER:
        return FOLDER[0]
    if DATASET not in SOURCE["datasets"]:
        raise ValueError(f"no dataset {DATASET}")
    own, repo, rev = SOURCE["datasets"][DATASET], SOURCE["repository"], SOURCE["revision"]
    root = os.path.join(UPSTREAM, ".arc-agi-2-data", rev)
    done = os.path.join(root, ".fetched")
    if not os.path.exists(done):
        os.makedirs(os.path.dirname(root), exist_ok=True)
        with locked(root + ".lock"):
            if not os.path.exists(done):
                shutil.rmtree(root, ignore_errors=True)      # a fetch that broke halfway
                os.makedirs(root)
                for cmd in (["git", "init", "--quiet"], ["git", "fetch", "--quiet", "--depth", "1", repo, rev],
                            ["git", "checkout", "--quiet", "FETCH_HEAD"]):
                    try:
                        rc = subprocess.run(cmd, cwd=root, stdout=sys.stderr, stderr=sys.stderr,
                                            env=dict(os.environ, GIT_TERMINAL_PROMPT="0")).returncode
                    except OSError as e:
                        raise RuntimeError(f"EnvironmentSetupError: the tasks need git on this machine: {e}")
                    if rc != 0:
                        raise RuntimeError(f"EnvironmentSetupError: could not fetch the tasks, {repo} at {rev[:12]}: "
                                           f"git {cmd[1]} exited {rc}")
                open(done, "w").close()
    folder = os.path.join(root, own["folder"])
    if digest(folder) != own["sha256"]:
        raise RuntimeError(f"EnvironmentSetupError: {repo} at {rev[:12]}: {own['folder']} is not the folder its sha256 names")
    FOLDER.append(folder)
    return folder


def tasks():
    """The task ids, in name order: as the harness's batch runner lists a data folder."""
    return sorted(name[:-5] for name in os.listdir(data_dir()) if name.endswith(".json"))


def test_inputs(task):
    return utils.get_test_pairs_from_task(data_dir(), task)      # the harness's loader: each test pair, its output too


def units(dataset, setup=None):
    if setup:
        return {"units": tasks()}
    found = [f"{task}_{k}" for task in tasks() for k in range(len(test_inputs(task)))]
    if (len(tasks()), len(found)) != (SOURCE["datasets"][DATASET]["tasks"], SOURCE["datasets"][DATASET]["units"]):
        raise ValueError(f"{len(tasks())} tasks and {len(found)} test inputs, not those data-source.json records")
    return {"units": found}


def split(unit):
    task, _, k = unit.rpartition("_")
    if task not in tasks() or not k.isdigit() or int(k) >= len(test_inputs(task)):
        raise ValueError(f"no test input {unit}")
    return task, int(k)


def setup(unit, dir):
    task, k = split(unit)
    folder = data_dir()
    return {"prompt": convert_task_pairs_to_prompt(utils.get_train_pairs_from_task(folder, task),
                                                   utils.get_test_input_from_task(folder, task)[k])}


def oracle(unit, dir):
    task, k = split(unit)
    return {"answer": json.dumps(test_inputs(task)[k].output)}


def attempt_record(task, k, text):
    """A reply as the harness saves one attempt. The fields its schema requires hold nothing:
    the reply came from no adapter, so it has no model, usage or cost of the harness's."""
    now = datetime.now(timezone.utc).isoformat()
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
             "completion_tokens_details": {"reasoning_tokens": 0, "accepted_prediction_tokens": 0, "rejected_prediction_tokens": 0}}
    return {"answer": text, "metadata": {"model": "", "provider": "", "start_timestamp": now, "end_timestamp": now, "choices": [],
                                         "kwargs": {}, "usage": usage, "task_id": task, "pair_index": k,
                                         "cost": {"prompt_cost": 0.0, "completion_cost": 0.0, "total_cost": 0.0}}}


SCORER = []


def scorer():
    if not SCORER:
        SCORER.append(ARCScorer(task_dir=data_dir(), submission_dir=data_dir()))     # its solutions: the task files
    return SCORER[0]


def scored(task, saved):
    """A task's saved attempts read and scored as the harness's scorer does a submission file
    (score_task_from_file): its Attempt schema reads each grid with its own parser, its
    score_task marks each attempt right or wrong. Its ScoringResult, and the attempts marked."""
    results = BenchmarkedTaskResults(test_pairs=saved)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")              # its warnings for an attempt left empty, which it scores 0
        result = ARCScorer.score_task(ARCTask.from_dict(scorer().solutions[task]), results)
    return result, results


def score(unit, dir, transcript, answer, setup=None, **_):
    if setup:
        return score_task(unit, dir)
    task, k = split(unit)
    expected = json.dumps(test_inputs(task)[k].output)
    said = (answer or "")[-4000:]
    try:
        _, results = scored(task, [{"attempt_1": attempt_record(task, k, answer or "")}])
    except ValidationError as e:                     # its parser found no grid, or its schema refused what it found
        why = "; ".join(str(x.get("msg")) for x in e.errors())[:300]
        return {"reward": 0.0, "group": task, "detail": {"grid": None, "expected": expected, "unread": why, "answer": said,
                                          "dataset_revision": SOURCE["revision"]}}
    attempt = results[0][0]
    return {"reward": 1.0 if attempt.correct else 0.0, "group": task,
            "detail": {"grid": json.dumps(attempt.answer), "expected": expected, "answer": said,
                       "dataset_revision": SOURCE["revision"]}}


PUBLISHED, SERVED_AS = {}, {}                       # the harness's models.yml by name; standard.json's served_as


def published(name):
    """One of the harness's own configurations, by its name in models.yml, when a run here can
    serve it: its adapter's SDK reads its address from the environment (ADDRESS), it names the
    variable its key is read from and no address of its own, so that its client finds the unit's
    relay; and the model it names is the one standard.json has the relay send for it."""
    if not PUBLISHED:
        with open(os.path.join(HERE, "standard.json")) as f:
            SERVED_AS.update(json.load(f)["setups"]["original"].get("served_as") or {})
        with open(os.path.join(PACKAGE, "models.yml")) as f:
            PUBLISHED.update({m["name"]: m for m in yaml.safe_load(f)["models"]})
    entry = PUBLISHED.get(name)
    if entry is None:
        raise RuntimeError(f"EnvironmentSetupError: the harness's models.yml has no configuration {name}")
    sent = SERVED_AS.get(name, name)
    wrong = [said for said, bad in ((f"its provider is {entry.get('provider')}", entry.get("provider") not in ADDRESS),
                                    ("it names no variable for its key", not entry.get("api_key_env")),
                                    ("it names an address of its own", bool(entry.get("base_url"))),
                                    (f"it asks {entry.get('model_name')}, and standard.json sends {sent}", entry.get("model_name") != sent))
             if bad]
    if wrong:
        raise RuntimeError(f"EnvironmentSetupError: the harness's configuration {name} cannot run through the relay: " + "; ".join(wrong))
    return entry


def config_for(model):
    """The model setup's configuration, as config_of gives one: an entry in the harness's
    models_private.yml, written once for a model and a temperature. It is the configuration
    standard.json's runs_as names in models.yml, every setting as published, with the model
    chosen as its model_name."""
    with open(os.path.join(HERE, "standard.json")) as f:
        runs_as = json.load(f)["setups"]["model"]["runs_as"]
    entry = {k: v for k, v in published(runs_as).items() if k != "name"}      # a copy: models.yml's stays as read
    entry["model_name"] = model
    if TEMPERATURE != "default":
        entry["temperature"] = float(TEMPERATURE)
    mark = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:8]
    name = "nullius-" + re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-") + "-" + mark
    path = os.path.join(PACKAGE, "models_private.yml")
    with locked(path + ".lock"):
        held = {"models": []}
        if os.path.exists(path):
            with open(path) as f:
                held = yaml.safe_load(f) or held
        if not any(m.get("name") == name for m in held.get("models") or []):
            held.setdefault("models", []).append(dict(name=name, **entry))
            with open(path + ".new", "w") as f:
                yaml.safe_dump(held, f, sort_keys=False)
            os.replace(path + ".new", path)                  # a reader finds the old file or the new, never half of one
    return name, entry["provider"], entry["api_key_env"]


def config_of(setup, model):
    """A setup's configuration: (main.py's --config, the provider it names, the variable its key is read
    from). The published configuration asked for, or the model setup's own entry."""
    if setup not in ("original", "model"):
        raise ValueError(f"ARC-AGI-2 has no {setup} setup")
    if setup == "model":
        return config_for(model)
    entry = published(model)
    return model, entry["provider"], entry["api_key_env"]


def through_relay(provider, key_env, base_url, key):
    """What points a configuration's SDK at the unit's relay (its base URL ends in /v1): the relay's
    word in the key variable its adapter reads, the address where its SDK reads one."""
    variable, v1 = ADDRESS[provider]
    return {key_env: key, variable: base_url if v1 else base_url.removesuffix("/v1")}


HARNESS = []


def adapter_of(provider):
    """The adapter main.py runs for a provider: its own table, from main.py loaded as a module."""
    if not HARNESS:
        spec = importlib.util.spec_from_file_location("arc_agi_benchmarking_main", os.path.join(UPSTREAM, "main.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        HARNESS.append(module)
    return HARNESS[0].PROVIDER_ADAPTERS[provider]


def preflight(participant, model, roles, setup=None, **_):
    """A setup's first request, as the harness's own adapter sends it for the run's configuration,
    captured with no network: its SDK's transport is cut at send. The prompt is one line."""
    if participant != "setup" or "agent" not in roles:
        return {"requests": []}
    from unittest.mock import patch
    import httpx

    class Captured(BaseException):                   # past the adapter's own handlers
        def __init__(self, request):
            self.request = {"role": "agent", "path": request.url.raw_path.decode(), "body": json.loads(request.content),
                            "headers": {k: v for k, v in request.headers.items() if k in ("anthropic-beta", "anthropic-version")}}

    def send(client, request, **kw):
        raise Captured(request)

    config, provider, key_env = config_of(setup, model)
    with patch.dict(os.environ, through_relay(provider, key_env, "http://127.0.0.1:9/v1", "nullius-relay")), \
            patch.object(httpx.Client, "send", send):
        try:
            adapter_of(provider)(config).make_prediction("Compatibility check. Reply OK.")
        except Captured as captured:
            return {"requests": [captured.request]}
    raise RuntimeError(f"the harness's adapter sent no request for {config}")


def answer(unit, dir, setup, model, base_url, key, **_):
    config, provider, key_env = config_of(setup, model)
    if unit not in tasks():
        raise ValueError(f"no task {unit}")
    out = os.path.join(dir, SUBMISSIONS)
    argv = [sys.executable, os.path.join(UPSTREAM, "main.py"), "--data_dir", data_dir(), "--config", config,
            "--task_id", unit, "--save_submission_dir", out] + (["--num_attempts", NUM_ATTEMPTS] if NUM_ATTEMPTS else [])
    logname = os.path.join(dir, "main.log")
    with open(logname, "w") as log:
        rc = subprocess.run(argv, cwd=dir, env=dict(os.environ, **through_relay(provider, key_env, base_url, key)),
                            stdout=log, stderr=subprocess.STDOUT).returncode
    if rc != 0:
        with open(logname, errors="replace") as f:
            tail = [ln for ln in f.read().splitlines() if ln.strip()][-3:]
        raise RuntimeError(f"main.py exited {rc}: " + " | ".join(tail)[-600:])
    with open(os.path.join(out, unit + ".json")) as f:
        saved = json.load(f)
    grids = {str(k): {name: (a or {}).get("answer") for name, a in pair.items()} for k, pair in enumerate(saved)}
    return {"answer": json.dumps(grids), "model": model}


def score_task(unit, dir):
    """The original's task: the harness's own score of the submission main.py wrote."""
    with open(os.path.join(dir, SUBMISSIONS, unit + ".json")) as f:
        saved = json.load(f)
    result, results = scored(unit, saved)
    word = lambda a: "no grid" if a is None else "right" if a.correct else "wrong"
    solved = sum(1 for pair in results if any(a is not None and a.correct for a in pair))
    return {"reward": result.score,
            "detail": {"solved": f"{solved} of {len(saved)} test inputs",
                       "answers": {f"Test input {k + 1}": ", ".join(word(a) for a in pair) for k, pair in enumerate(results)},
                       "dataset_revision": SOURCE["revision"]}}


HANDLERS = {"units": units, "setup": setup, "score": score, "oracle": oracle, "answer": answer, "preflight": preflight}


def main():
    for line in sys.stdin:
        try:
            req = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
