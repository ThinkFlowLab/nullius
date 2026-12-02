"""SWE-bench Multilingual's driver for the Nullius standard (JSON lines on stdin and stdout).

Each instance has the authors' container, the repository in ``/testbed``. The dataset (the SWE-bench
organisation's own, on Hugging Face, at a pinned revision) carries, per
instance, the problem statement, the gold patch, the image's name, the eval
script the harness runs and the name of the log parser that reads its output.

units  - the instance ids, in the dataset's order
describe - the problem statement as its text, its first line as its title;
         its repository as a category
setup  - the problem statement as the prompt, verbatim; the instance's own
         image (``image``: the authors' prebuilt image, pulled by the digest
         its tag had when pinned here, ``images.json``), ``/testbed`` as the
         working directory, and the check (``verify``: the harness's eval
         script for the instance, written into the container once the agent
         has ended and run there with a way out to download what it installs). The agent's
         changes are tested where it made them; the harness would re-apply
         them as a patch in a fresh container.
         ``env``: the images keep Go's modules and build cache, and the
         pnpm and yarn that corepack fetched, under root's home, where the
         tests find them; the agent's home is the run's, so it is told where
         they are.
         ``JVM_PROXY``: the check's way out is a proxy named in
         ``HTTPS_PROXY``, which the JVM does not read; the check tells it,
         since an instance's tests may download what runs them (Maven's
         test runner).
score  - the harness's own grading (``swebench.harness.grading.get_eval_report``)
         of the patch and eval script's output: resolved when a patch exists,
         every FAIL_TO_PASS test passes and every PASS_TO_PASS test still passes. Its report is kept
         as ``verifier/report.json``, in the harness's own shape; the diff
         from the instance's base commit, captured before testing, is kept
         as ``verifier/model.patch`` and given to the grader.
oracle - the reference control: the gold patch applied in the container with
         ``git apply``, as the harness applies a prediction.

The driver never runs docker: the run does each step in the unit's container.
"""
import json
import os
import shlex
import sys

import pyarrow.parquet as pq
from swebench.harness.grading import get_eval_report
from swebench.harness.utils import make_test_spec

HERE = os.path.dirname(os.path.abspath(__file__))
WORKDIR = "/testbed"
EVAL_SECONDS = 1800                      # the harness's own --timeout default for one instance's tests
SOLVE_SECONDS = 300
RESULTS = "/tmp/nullius-swebench-verifier"
# What the images keep under root's home, where the tests find it: an agent's home is the run's, not root's.
AGENT_ENV = {"MSWEA_MINI_CONFIG_PATH": "swebench.yaml",
             "SWE_AGENT_CONFIG_PATH": "config/benchmarks/anthropic_filemap_multilingual.yaml", "GOPATH": "/root/go", "GOCACHE": "/root/.cache/go-build", "COREPACK_HOME": "/root/.cache/node/corepack"}
# The check's proxy as the JVM takes one: its proxy properties, and Maven's resolver told to read them.
JVM_PROXY = ('if [ -n "${HTTPS_PROXY:-}" ]; then p="${HTTPS_PROXY#*://}"; p="${p%/}"; '
             'export JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:+$JAVA_TOOL_OPTIONS }'
             '-Dhttp.proxyHost=${p%:*} -Dhttp.proxyPort=${p##*:} -Dhttps.proxyHost=${p%:*} -Dhttps.proxyPort=${p##*:} '
             '-Daether.connector.http.useSystemProperties=true"; fi')

with open(os.path.join(HERE, "images.json")) as f:
    IMAGES = json.load(f)

_rows = None


def rows() -> dict:
    """The dataset's instances by id, read once from the parquet file the run checked."""
    global _rows
    if _rows is None:
        _rows = {r["instance_id"]: r for r in pq.read_table(os.environ["NULLIUS_DATASET"]).to_pylist()}
    return _rows


def row(unit: str) -> dict:
    if unit not in rows():
        raise ValueError(f"{unit} is not an instance of this dataset")
    return rows()[unit]


def units(dataset):
    return {"units": list(rows())}


def describe(dataset=None, **_):
    out = {}
    for unit, r in rows().items():
        text = r["problem_statement"]
        title = next((line.strip() for line in text.splitlines() if line.strip()), "")
        out[unit] = {"title": title, "text": text, "categories": {"repo": r["repo"]}}
    return {"units": out}


def setup(unit, dir):
    r = row(unit)
    capture = (f"cd {WORKDIR} && git add -A && "
               f"git diff --cached --binary --no-ext-diff --no-textconv {shlex.quote(r['base_commit'])} -- "
               f"> {RESULTS}/model.patch && {JVM_PROXY} && exec /bin/bash /eval.sh")
    return {"prompt": r["problem_statement"], "environment": "task", "image": {"pull": IMAGES[unit]}, "workdir": WORKDIR,
            "env": AGENT_ENV,
            "verify": {"write": {"/eval.sh": make_test_spec(r).eval_script}, "run": ["/bin/bash", "-c", capture],
                       "collect": RESULTS, "seconds": EVAL_SECONDS, "network": True}}


def score(unit, dir, transcript, answer, verified=None):
    if not verified:
        return {"reward": 0.0, "passed": False, "detail": {"why": "the instance's tests did not run"}}
    log = os.path.join(verified["dir"], "test-stdout.txt")
    # the grader asks only whether there is a patch: a changed file in another encoding must not fail the score
    with open(os.path.join(verified["dir"], "model.patch"), encoding="utf-8", errors="replace") as f:
        patch = f.read()
    report = get_eval_report(make_test_spec(row(unit)), {"instance_id": unit, "model_patch": patch or None}, log, True)
    with open(os.path.join(verified["dir"], "report.json"), "w") as f:
        json.dump(report, f, indent=1)
    r = report[unit]
    tests = {k: {kk: len(vv) for kk, vv in v.items()} for k, v in (r.get("tests_status") or {}).items()}
    detail = {"exit": verified.get("exit"), "timed_out": verified.get("timed_out"), "resolved": r["resolved"],
              "patch_successfully_applied": r["patch_successfully_applied"], "tests": tests}
    if r.get("infra_failure_reason"):
        detail["infra_failure"] = r["infra_failure_reason"]
    return {"reward": 1.0 if r["resolved"] else 0.0, "passed": bool(r["resolved"]), "detail": detail}


def oracle(unit, dir):
    return {"answer": "", "solve": {"write": {"/tmp/gold.patch": row(unit)["patch"]},
                                    "run": ["git", "-C", WORKDIR, "apply", "-v", "/tmp/gold.patch"], "seconds": SOLVE_SECONDS}}


HANDLERS = {"units": units, "describe": describe, "setup": setup, "score": score, "oracle": oracle}
for line in sys.stdin:
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out), flush=True)
