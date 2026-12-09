"""BenchCAD Vision2Code's driver for the Nullius standard (JSON lines on stdin and stdout).

What BenchCAD's authors decide is their code, BenchCAD-main at the tested
commit ($NULLIUS_UPSTREAM), imported, not copied: the record's ground truth
(its CadQuery program executed to STEP by their execute_cq_to_step, as their
tools/download_codegen_bench.py does), the target image (their
pipeline/prompt.py build, rendered by benchcad_core/scoring/views.py), the
working directory of their agentic sandbox (benchcad_core/sandbox.py: the
renderer as _render.py, its TOOLS_PY as tools.py, the four quadrants of
pipeline/agentic.py), the prompts, and the score: the program executed to STEP,
then their voxel IoU against the ground truth (benchcad_core/scoring/iou.py).

units  - every record of the code_gen parquet shards at the pinned dataset
         revision (their `stem`), in the shards' order
setup  - the record's ground truth and target image in the driver's cache, never
         in the workspace; the workspace gets what the sandbox seeds: target.png,
         view_0.png to view_3.png, tools.py and _render.py
score  - the program in the agent's last message (their extract_code: the first
         ```python block), executed by their execute_cq_to_step, in a throwaway
         container of the unit's image when there is one, then their
         iou_step_vs_step against the ground truth STEP. The original's: the row
         their main.py wrote to results.jsonl
oracle - the record's own CadQuery program, in a ```python block
answer - the original: their Vision2Code/main.py with configs/prod.yaml (the
         one-click runner's), on this one record (--records), the run's model by
         its name (--model); their adapter for that name finds the unit's relay
         as its SDK reads an address from the environment (OPENAI_BASE_URL,
         ANTHROPIC_BASE_URL)

Ours: fetching and checking the shards, naming the units, writing one record's
data folder as their downloader does, seeding the workspace with the sandbox's
own files, the prompt's last paragraph for an agent (its own tools and its last
message, in place of run_python and submit), and reading the files their code wrote.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
UPSTREAM = os.environ["NULLIUS_UPSTREAM"]
V2C = os.path.join(UPSTREAM, "Vision2Code")
# models/__init__.py loads a .env from the clone's root: none is read; the address and key are the relay's.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
with open(os.path.join(HERE, "data-source.json")) as f:
    SOURCE = json.load(f)

sys.path[:0] = [V2C, UPSTREAM]
with contextlib.redirect_stdout(sys.stderr):        # stdout carries the replies
    import yaml                                      # the upstream's own, for its configuration
    from benchcad_core.run_config import gen_params
    from benchcad_core.sandbox import GT_PARALLEL_SCALE, TOOLS_PY
    from benchcad_core.scoring.exec_cq import execute_cq_to_step, extract_code
    from benchcad_core.scoring.iou import iou_step_vs_step
    from pipeline.agentic import SYSTEM_SUFFIX, _quadrants
    from pipeline.prompt import USER_PROMPT
    from pipeline.prompt import build as build_prompt
    from nullius.standard.backends.container import CHECK_IMAGE, check_argv, env_tag

CONFIG = os.path.join(V2C, "configs", "prod.yaml")        # what benchcad.py, the README's command, runs
with open(CONFIG) as f:
    GEN = gen_params(yaml.safe_load(f))
EXEC_TIMEOUT = GEN["exec_timeout"]
CACHE = os.path.join(UPSTREAM, ".benchcad-data", SOURCE["revision"])
SCORE = os.environ.get("NULLIUS_OPTION_SCORE", "iou")              # main.py's --score: iou (its default) or composite

# The runner hands a driver's checks the run's base image, which has no CadQuery: a program is executed in the
# unit's own image, the dataset's environment built on that base (env_tag, the tag the run built the unit's from).
if os.environ.get(CHECK_IMAGE):
    with open(os.path.join(HERE, "standard.json")) as f:
        _DEF = json.load(f)
    _ENV = next(d["environment"] for d in _DEF["datasets"] if d["id"] == os.environ["NULLIUS_DATASET_ID"])
    os.environ[CHECK_IMAGE] = env_tag(dict(_DEF, _here=HERE), _ENV, os.environ[CHECK_IMAGE])

# The agentic sandbox's prompt says how a round is spent: its run_python and submit tools. An agent brings its
# own tools, and its answer is its last message, as a single-shot run's is. These two passages are the only
# words changed; each must be found at the tested commit, or the driver refuses to start.
ROUNDS_LINE = "You are working in a directory over {rounds} rounds, not answering in one shot."
TOOLS_PARAGRAPH = SYSTEM_SUFFIX[SYSTEM_SUFFIX.index("Work through the run_python tool."):]
if ROUNDS_LINE not in SYSTEM_SUFFIX or "call submit" not in TOOLS_PARAGRAPH:
    raise RuntimeError("the agentic sandbox's prompt changed where the driver adapts it")
AGENT_SUFFIX = SYSTEM_SUFFIX.replace(ROUNDS_LINE, "You are working in a directory, not answering in one shot.").replace(
    TOOLS_PARAGRAPH, "Work with your own tools in this directory. When you have the geometry you want scored, "
                     "end with it: your last message is the answer, the single ```python block described above.\n")


@contextlib.contextmanager
def locked(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


SHARDS = []


def shards():
    """The code_gen shards at the pinned revision, fetched once as the upstream's downloader fetches them, and checked."""
    if SHARDS:
        return SHARDS
    folder = os.path.join(CACHE, "parquet")
    done = os.path.join(folder, ".checked")
    with locked(folder + ".lock"):
        if not os.path.exists(done):
            from huggingface_hub import snapshot_download
            snap = snapshot_download(repo_id=SOURCE["repository"], repo_type="dataset", revision=SOURCE["revision"],
                                     allow_patterns=f"{SOURCE['folder']}/*.parquet", cache_dir=os.path.join(CACHE, "hub"))
            os.makedirs(folder, exist_ok=True)
            for name, digest in SOURCE["files"].items():
                src = os.path.join(snap, SOURCE["folder"], name)
                if sha256(src) != digest:
                    raise RuntimeError(f"EnvironmentSetupError: {name} differs from the pinned dataset")
                shutil.copyfile(src, os.path.join(folder, name))
            open(done, "w").close()
    SHARDS.extend(os.path.join(folder, name) for name in SOURCE["files"])
    return SHARDS


INDEX = {}


def index():
    """Each record's stem: its shard and row, in the shards' order."""
    if not INDEX:
        import pyarrow.parquet as pq
        for path in shards():
            for row, stem in enumerate(pq.read_table(path, columns=["stem"]).column("stem").to_pylist()):
                if stem in INDEX:
                    raise RuntimeError(f"the record {stem} appears twice")
                INDEX[stem] = (path, row)
    return INDEX


def units(dataset=None, setup=None, **_):
    return {"units": list(index())}


def record(unit):
    """One record as the upstream's downloader writes it: codes/<stem>.py, steps/<stem>.step (its program
    executed by execute_cq_to_step) and a records.jsonl row. Kept in the driver's cache, out of the workspace."""
    if unit not in index():
        raise ValueError(f"no record {unit}")
    data = os.path.join(CACHE, "records", unit)
    row = {"record_id": unit, "code_path": f"codes/{unit}.py", "step_path": f"steps/{unit}.step"}
    with locked(data + ".lock"):
        if not os.path.exists(os.path.join(data, "records.jsonl")):
            import pyarrow.parquet as pq
            path, n = index()[unit]
            r = pq.read_table(path, columns=["stem", "family", "code"]).slice(n, 1).to_pylist()[0]
            os.makedirs(os.path.join(data, "codes"), exist_ok=True)
            with open(os.path.join(data, row["code_path"]), "w") as f:
                f.write(r["code"])
            try:
                execute_cq_to_step(r["code"], _path(data, row["step_path"]))
            except Exception as e:
                raise RuntimeError(f"EnvironmentSetupError: the record's own program does not execute: {e}")
            row["family"] = r.get("family") or ""
            with open(os.path.join(data, "records.jsonl"), "w") as f:
                f.write(json.dumps(row) + "\n")
        with open(os.path.join(data, "records.jsonl")) as f:
            return data, json.loads(f.readline())


def _path(folder, rel):
    from pathlib import Path
    return Path(folder) / rel


def setup(unit, dir, **_):
    from PIL import Image
    data, rec = record(unit)
    with locked(os.path.join(data, "render.lock")):          # their build renders the target once, beside the STEP
        system, user_text, images = build_prompt(rec, _path(data, ""))
    target = images[0]
    quads = _quadrants(target, _path(data, "quadrants"))      # writes quadrants_seed/view_0..3.png in the cache
    shutil.copyfile(target, os.path.join(dir, "target.png"))
    for name, src in quads.items():
        shutil.copyfile(src, os.path.join(dir, name))
    with open(os.path.join(V2C, os.pardir, "benchcad_core", "scoring", "views.py")) as f:
        render = f.read()
    with open(os.path.join(dir, "_render.py"), "w") as f:
        f.write(render)
    width, height = Image.open(target).size
    with open(os.path.join(dir, "tools.py"), "w") as f:
        f.write(TOOLS_PY.replace("TARGET_WIDTH", str(width)).replace("GT_SCALE", repr(GT_PARALLEL_SCALE)))
    suffix = AGENT_SUFFIX.format(target_w=width, target_h=height, view_w=width // 2, view_h=height // 2)
    return {"prompt": system + suffix + "\n" + user_text}


# Run in the unit's image: the upstream's execute_cq_to_step, imported from its own file copied in.
CHECK = ("import json, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
         "from exec_cq import execute_cq_to_step\na = json.load(open(sys.argv[1] + '/check.json'))\n"
         "try:\n    execute_cq_to_step(a['code'], Path(a['step']), timeout=a['timeout'])\n    print(json.dumps({'ok': True}))\n"
         "except Exception as e:\n    print(json.dumps({'ok': False, 'err': type(e).__name__ + ': ' + str(e)}))\n")


def execute(dir, code, step):
    """The upstream's execute_cq_to_step: in a throwaway container of the unit's image when the run has one,
    else here, as the upstream's runner executes a model's program."""
    if not os.environ.get(CHECK_IMAGE):
        try:
            execute_cq_to_step(code, _path(step, ""), timeout=EXEC_TIMEOUT)
            return None
        except Exception as e:
            return f"{type(e).__name__}: {e}"
    here = tempfile.mkdtemp(prefix=".nullius-check-", dir=dir)
    try:
        shutil.copyfile(os.path.join(UPSTREAM, "benchcad_core", "scoring", "exec_cq.py"), os.path.join(here, "exec_cq.py"))
        with open(os.path.join(here, "check.json"), "w") as f:
            json.dump({"code": code, "step": step, "timeout": EXEC_TIMEOUT}, f)
        argv = check_argv(dir, [], ["python3", "-c", CHECK, here])
        r = subprocess.run(argv, capture_output=True, text=True, timeout=EXEC_TIMEOUT + 120)
        lines = r.stdout.strip().splitlines()
        if r.returncode != 0 or not lines:
            raise RuntimeError(f"the check's container: exit {r.returncode}: {(r.stderr or r.stdout).strip()[-300:]}")
        out = json.loads(lines[-1])
        return None if out["ok"] else out["err"]
    finally:
        shutil.rmtree(here, ignore_errors=True)


def score(unit, dir, transcript=None, answer=None, setup=None, **_):
    data, rec = record(unit)
    if setup == "original":
        return score_original(unit, dir)
    code = extract_code(answer or "")
    if not code.strip():
        return {"reward": composite(data, rec, None, "") if SCORE == "composite" else 0.0,
                "detail": {"status": "no_code", "why": "no ```python block in the last message"}}
    out = os.path.join(dir, ".nullius-score")
    os.makedirs(out, exist_ok=True)
    step = os.path.join(out, "answer.step")
    err = execute(dir, code, step)
    if err is not None or not os.path.isfile(step) or os.path.islink(step):
        return {"reward": composite(data, rec, None, code) if SCORE == "composite" else 0.0,
                "detail": {"status": "exec_fail", "err": (err or "no STEP written")[-600:], "code": code[-4000:]}}
    try:
        iou = float(iou_step_vs_step(_path(step, ""), _path(data, rec["step_path"])))
    except Exception as e:
        status, err, iou = "score_fail", f"iou_fail: {type(e).__name__}: {e}"[-600:], 0.0
    else:
        status, err = "ok", None
    detail = {"status": status, "iou": round(iou, 4), **({"err": err} if err else {}), "code": code[-4000:]}
    if SCORE != "composite":
        return {"reward": round(iou, 4), "detail": detail}
    return {"reward": round(composite(data, rec, step, code), 4),
            "detail": {**detail, "score_type": "composite"}}


def composite(data, rec, step, code):
    """The runner's --score composite: its composite_score with the record's own program and family."""
    from scoring.composite import composite_score
    with open(os.path.join(data, rec["code_path"]), errors="ignore") as f:
        gt_code = f.read()
    return float(composite_score(gt_step=_path(data, rec["step_path"]), gen_step=_path(step, "") if step else None,
                                 gen_code=code, gt_code=gt_code, family=rec.get("family", "")))


def results_row(dir, unit):
    path = os.path.join(dir, GEN_OUT, "results.jsonl")
    if not os.path.isfile(path):
        return None
    with open(path) as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                if row.get("record_id") == unit:
                    return row
    return None


with open(CONFIG) as f:
    GEN_OUT = yaml.safe_load(f)["out_dir"]                    # results_prod, relative to where main.py runs


def score_original(unit, dir):
    row = results_row(dir, unit)
    if row is None:
        raise RuntimeError(f"VerifierError: main.py wrote no result for {unit}")
    return {"reward": float(row["score"]),
            "detail": {k: row.get(k) for k in ("status", "iou", "score_type", "err", "model", "lat_s",
                                               "prompt_tokens", "completion_tokens", "reasoning_tokens")}}


def answer(unit, dir, setup, model, base_url, key, **_):
    if setup != "original":
        raise ValueError(f"BenchCAD has no {setup} setup")
    data, rec = record(unit)
    # main.py reads prod.yaml's data_dir (data) and writes its out_dir (results_prod) where it runs: the unit's folder
    mine = os.path.join(dir, "data")
    os.makedirs(os.path.join(mine, "codes"), exist_ok=True)
    os.makedirs(os.path.join(mine, "steps"), exist_ok=True)
    for rel in ("records.jsonl", rec["code_path"], rec["step_path"]):
        shutil.copyfile(os.path.join(data, rel), os.path.join(mine, rel))
    root = base_url.rstrip("/")
    env = dict(os.environ, OPENAI_BASE_URL=root, OPENAI_API_KEY=key,
               ANTHROPIC_BASE_URL=root[:-3] if root.endswith("/v1") else root, ANTHROPIC_API_KEY=key)
    argv = [sys.executable, os.path.join(V2C, "main.py"), "--config", CONFIG, "--model", model, "--records", unit, "--score", SCORE]
    logname = os.path.join(dir, "main.log")
    with open(logname, "w") as log:
        rc = subprocess.run(argv, cwd=dir, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    if rc != 0:
        with open(logname, errors="replace") as f:
            tail = [ln for ln in f.read().splitlines() if ln.strip()][-3:]
        raise RuntimeError(f"main.py exited {rc}: " + " | ".join(tail)[-600:])
    row = results_row(dir, unit)
    if row is None:
        raise RuntimeError("main.py wrote no result")
    if row.get("status") == "api_fail":
        raise RuntimeError(f"the model call failed: {(row.get('err') or '')[-600:]}")
    with open(os.path.join(dir, GEN_OUT, row["code_path"]), errors="replace") as f:
        return {"answer": f.read(), "model": model}


def oracle(unit, dir, **_):
    data, rec = record(unit)
    with open(os.path.join(data, rec["code_path"])) as f:
        return {"answer": "```python\n" + f.read().strip("\n") + "\n```"}


HANDLERS = {"units": units, "setup": setup, "score": score, "oracle": oracle, "answer": answer}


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
