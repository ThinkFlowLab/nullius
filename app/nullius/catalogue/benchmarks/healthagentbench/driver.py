"""HealthAgentBench's driver for the Nullius standard (JSON lines on stdin and stdout).

Each task is a Harbor task of the upstream at its pinned commit: ``instruction.md`` (the
prompt), ``task.toml`` (its limits), ``environment/`` (its image and, for most, a compose
file whose ``bootstrap`` service stages the data), ``tests/`` (its verifier). All of it runs
as published; only Harbor's part is done here.

units  - the dataset's tasks: ``full``, ``public`` (no credential) or one category's
setup  - the upstream's own bootstrap service, run by compose (docker's or podman's) on a copy of the task,
         its volumes bound to a folder; that folder is mounted in the unit's container
         (``mount``) where the compose file mounts each volume in the agent's service, read-only
         where it does. The image is built from the compose file's own context and Dockerfile
score  - V2 (a separate verifier): ``verify`` takes out the task's artifacts alone, which
         the image of ``tests/`` scores with no network, as Harbor does. V1 (a shared one):
         ``verify`` runs ``tests/test.sh`` in the unit's container. The X-ray verifier, of
         either, runs apart and asks the judge through the relay
oracle - the authors' solution where a task has one, else its answer key as a submission

The bootstraps download into the upstream's own ``assets/``, shared by every unit. What one
unit stages, its hidden labels included, is under the upstream's ``.nullius/`` until it is scored.
"""
import atexit
import csv
import hashlib
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

from nullius.standard.backends.container import DOCKER as ENGINE     # docker, or podman where it stands in, as the run chose

UP = os.environ["NULLIUS_UPSTREAM"]
WORK = os.path.join(UP, ".nullius")
LOGS = "/logs/verifier"
OUT = "/nullius-artifacts"
BUILD_SECONDS = 3600

# A category's tasks (V1's names after V2's), and the credentials its bootstrap reads.
CATEGORIES = {
    "xray": (("xray_report_correction_",), ("PN_USER", "PN_PASS")),
    "ct": (("ct_abnormality_",), ("HF_TOKEN",)),
    "pathology-area": (("pathology_tumor_area_selection_", "tumor_area_selection_pathology_"), ()),
    "pathology-slide": (("pathology_tumor_slide_selection_",), ()),
    "mri": (("mri_qa_",), ("REDIVIS_API_TOKEN",)),
    "data-quality": (("ehr_data_quality_",), ()),
    "ehr-qa": (("ehr_compositional_qa_",), ()),
    "event": (("ehr_event_modelling_",), ("REDIVIS_API_TOKEN",)),
    "survival": (("survival_prediction_",), ()),
    "trial-matching": (("clinical_trial_matching_",), ()),
    "ehr-to-meds": (("ehr_to_meds_",), ()),
}
ENVIRONMENTS = {"xray": "physionet", "ct": "ct-rate", "mri": "redivis", "event": "redivis"}

# The tasks' own base, as the data-quality tasks pin it, named in full for podman: here it only handles folders root wrote.
IMAGE = "docker.io/library/python:3.12-slim@sha256:090ba77e2958f6af52a5341f788b50b032dd4ca28377d2893dcf1ecbdfdfe203"

# The run gives the driver a home of its own; docker's plugins (compose) are in the user's. Podman keeps its images,
# settings and compose provider under the user's home and runtime folder: it runs with those, as Nullius's own podman does.
HOME = pwd.getpwuid(os.getuid()).pw_dir
os.environ.setdefault("DOCKER_CONFIG", os.path.join(HOME, ".docker"))
RUNTIME = f"/run/user/{os.getuid()}"
OWN = {"HOME": HOME, **({"XDG_RUNTIME_DIR": RUNTIME} if os.path.isdir(RUNTIME) else {})} if ENGINE == "podman" else {}

made = set()                                   # the staging folders of this process's units
staged = {}                                    # each unit's last staging here: a proof's oracle gets a copy of its folder


def docker(*args, seconds=600, check=True, env=None):
    env = {**(env or os.environ), **OWN} if OWN else env
    r = subprocess.run([ENGINE, *args], capture_output=True, text=True, timeout=seconds, stdin=subprocess.DEVNULL, env=env)
    if check and r.returncode:
        said = r.stderr + r.stdout
        for name in {n for _, names in CATEGORIES.values() for n in names}:
            said = said.replace(os.environ.get(name) or "\0", "[redacted]")
        raise RuntimeError(f"{ENGINE} {' '.join(args[:2])}: {said.strip()[-600:]}")
    return r


def quietly(*args):
    try:
        docker(*args, check=False)
    except subprocess.TimeoutExpired:
        pass


def category(unit):
    for name, (starts, _) in CATEGORIES.items():
        if unit.startswith(starts):
            return name
    raise ValueError(f"{unit} is of no category this driver knows")


def task(unit):
    category(unit)
    here = os.path.join(UP, "tasks", unit)
    with open(os.path.join(here, "task.toml"), "rb") as f:
        return here, tomllib.load(f)


def stage(dir):
    """The unit's staging folder: its task's copy, with the tests its bootstrap fills, and its volumes."""
    return os.path.join(WORK, hashlib.sha256(os.path.realpath(dir).encode()).hexdigest()[:16])


def project(path):
    return "nullius-hab-" + os.path.basename(path)


def forget(path):
    """A unit's staging and its compose project's tags. The bootstraps write as root, so what they wrote is removed the same way."""
    if os.path.isdir(path):
        for name in ("img", "main", "bootstrap"):         # the tags; their images stay under their kept name
            quietly("rmi", f"{project(path)}-{name}")
        shutil.rmtree(path, ignore_errors=True)
        if os.path.isdir(path):
            quietly("run", "--rm", "--network", "none", "-v", f"{path}:/gone", IMAGE, "find", "/gone", "-mindepth", "1", "-delete")
            shutil.rmtree(path, ignore_errors=True)
    made.discard(path)


def context(unit, build):
    """The agent's image: the compose file's build context without ``tests/``, its Dockerfile at the
    root, where ``image.build`` reads it. Pinned by the commit, so made once."""
    rel = os.path.join(".nullius", "images", unit)
    where = os.path.join(UP, rel)
    if not os.path.isdir(where):
        src = build["context"]
        os.makedirs(os.path.dirname(where), exist_ok=True)
        tmp = tempfile.mkdtemp(dir=os.path.dirname(where))
        shutil.copytree(src, tmp, symlinks=True, dirs_exist_ok=True, ignore=shutil.ignore_patterns("tests", "solution", "README.md"))
        shutil.copyfile(os.path.join(src, build.get("dockerfile") or "Dockerfile"), os.path.join(tmp, "Dockerfile"))
        try:
            os.rename(tmp, where)
        except OSError:                          # another unit made it first
            shutil.rmtree(tmp, ignore_errors=True)
    return rel


def bootstrap(unit, dir):
    """The unit's data staged by the upstream's own service: its image's folder, and each staged
    folder by the path it has in the agent's container."""
    here = stage(dir)
    forget(here)
    made.add(here)
    staged[unit] = here
    work = os.path.join(here, "tasks", unit)
    shutil.copytree(os.path.join(UP, "tasks", unit), work, symlinks=True)
    os.makedirs(os.path.join(UP, "assets"), exist_ok=True)
    os.symlink(os.path.join(UP, "assets"), os.path.join(here, "assets"))
    compose = os.path.join(work, "environment", "docker-compose.yaml")
    if not os.path.isfile(compose):
        return os.path.join("tasks", unit, "environment"), {}
    # what the compose files name as their env_file, empty: the credentials go by name, never into a file
    open(os.path.join(here, ".env"), "w").close()
    base = ["compose", "-p", project(here), "-f", compose]
    services = json.loads(docker(*base, "config", "--format", "json").stdout)["services"]
    main = services["main"]
    volumes = {v["source"]: v["target"] + (":ro" if v.get("read_only") else "") for v in main.get("volumes") or [] if v["type"] == "volume"}
    over = {}
    for name in volumes:
        os.makedirs(os.path.join(here, "volumes", name))
        over[name] = {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": os.path.join(here, "volumes", name)}}
    with open(os.path.join(here, "volumes.json"), "w") as f:
        json.dump({"volumes": over}, f)
    base += ["-f", os.path.join(here, "volumes.json")]
    try:
        # each image the compose file builds, kept by the task and the commit: built once
        built = {svc["image"]: f"nullius/hab-{unit.replace('_', '-')}-{name}:{os.path.basename(UP)[:12]}"
                 for name, svc in services.items() if svc.get("build")}
        if not all(docker("image", "inspect", kept, check=False).returncode == 0 for kept in built.values()):
            docker(*base, "build", seconds=BUILD_SECONDS)
            for image, kept in built.items():
                docker("tag", image, kept)
        for image, kept in built.items():
            docker("tag", kept, image)
        named = [w for n in CATEGORIES[category(unit)][1] for w in ("-e", n)]
        docker(*base, "run", "--rm", "--no-deps", "-T", *named, "bootstrap", seconds=6 * 3600)
    finally:
        quietly(*base, "down", "-v")
    # what root wrote, readable to the copies made of it
    docker("run", "--rm", "--network", "none", "-v", f"{os.path.join(here, 'volumes')}:/v", "-v", f"{work}/tests:/t", IMAGE, "chmod", "-R", "a+rX", "/v", "/t", seconds=3600)
    return context(unit, main["build"]), {os.path.relpath(os.path.join(here, "volumes", n), UP): at for n, at in volumes.items()}


def separate(t):
    return (t.get("verifier") or {}).get("environment_mode") == "separate"


def artifacts(t):
    return t.get("artifacts") or [t["metadata"]["submission_path"]]


def units(dataset):
    every = sorted(os.listdir(os.path.join(UP, "tasks")))
    if dataset == "full":
        return {"units": every}
    if dataset == "public":
        return {"units": [u for u in every if not CATEGORIES[category(u)][1]]}
    return {"units": [u for u in every if category(u) == dataset]}


def setup(unit, dir):
    here, t = task(unit)
    kind = category(unit)
    with open(os.path.join(here, "instruction.md")) as f:
        prompt = f.read().strip()
    reply = {"prompt": prompt, "environment": ENVIRONMENTS.get(kind, "task"), "agent_seconds": t["agent"]["timeout_sec"]}
    if not all(os.environ.get(n) for n in CATEGORIES[kind][1]):
        return reply                             # the run says which credential is missing
    for old in list(made):                       # a driver serves one unit at a time: what an earlier one left goes
        forget(old)
    build, data = bootstrap(unit, dir)
    env = t["environment"]
    reply["image"] = {"build": build, "memory_mb": env["memory_mb"], "cpus": env["cpus"]}
    if env.get("allow_internet"):                # V1's policy
        reply["internet"] = True
    if data:
        reply["mount"] = data
    if separate(t) or kind == "xray":
        take = f'rm -rf "{OUT}"\n' + "".join(f'mkdir -p "{OUT}{os.path.dirname(a)}"; [ -f "{a}" ] && [ ! -L "{a}" ] && cp "{a}" "{OUT}{a}"\n' for a in artifacts(t))
        reply["verify"] = {"run": ["sh", "-c", take + "true"], "collect": OUT, "seconds": 600}
    else:
        tests = os.path.relpath(os.path.join(stage(dir), "tasks", unit, "tests"), UP)
        # what the agent may have left in the verifier's logs goes before the verifier writes there
        reply["verify"] = {"copy": {tests: "/tests"}, "run": ["sh", "-c", f"rm -rf {LOGS}; exec bash /tests/test.sh"], "collect": LOGS,
                           "seconds": t["verifier"]["timeout_sec"], "network": True}
    return reply


def verifier(unit, dir, t, judge, out):
    """The task's verifier in a container of its own, given its artifacts alone: the folder its logs
    are copied into, and its exit."""
    here = stage(dir)
    name = "nullius-hab-verify-" + os.path.basename(here)
    tests = os.path.join(here, "tasks", unit, "tests")
    v = t["verifier"]
    room = v.get("environment") or t["environment"]
    # V2's verifier is the image of tests/, labels included; V1's X-ray verifier is in the task's image
    where = tests if separate(t) else os.path.join(UP, ".nullius", "images", unit)
    args, env = ["--network", "none"], dict(os.environ)
    if category(unit) == "xray":
        env.update({"CHEXPROMPT_OPENAI_API_KEY": judge["key"], "CHEXPROMPT_OPENAI_BASE_URL": judge["base_url"],
                    "CHEXPROMPT_DEPLOYMENT": judge["model"].rsplit("/", 1)[-1]})
        # the relay's route is on this machine's loopback
        args = ["--network", "host", "-e", "CHEXPROMPT_OPENAI_API_KEY", "-e", "CHEXPROMPT_OPENAI_BASE_URL", "-e", "CHEXPROMPT_DEPLOYMENT"]
    if not separate(t):
        args += ["-v", f"{tests}:/tests:ro"]
    try:
        docker("build", "-t", name, where, seconds=BUILD_SECONDS)
        docker("create", "--name", name, "--cpus", str(room["cpus"]), "--memory", f"{room['memory_mb']}m", *args, name, "bash", "/tests/test.sh", env=env)
        sent = os.path.join(out, "workspace")
        if os.path.isdir(sent):
            docker("cp", sent, f"{name}:/")
        try:
            r = docker("start", "-a", name, seconds=v["timeout_sec"], check=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"VerifierError: the verifier did not end in {v['timeout_sec']:g} s")
        with open(os.path.join(out, "test-stdout.txt"), "w") as f:
            f.write(r.stdout + r.stderr)
        logs = os.path.join(out, "task-verifier")
        os.makedirs(logs)
        docker("cp", f"{name}:{LOGS}/.", logs, check=False)
        return logs, r.returncode
    finally:
        quietly("rm", "-f", "-v", name)
        quietly("rmi", *(["--no-prune"] if ENGINE == "docker" else []), name)     # docker keeps its packages as the next build's cache


def score(unit, dir, transcript, answer, verified=None, judge=None):
    _, t = task(unit)
    if not verified:
        raise RuntimeError("VerifierError: the task's check did not run")
    out, code = verified["dir"], verified.get("exit")
    try:
        if separate(t) or category(unit) == "xray":
            out, code = verifier(unit, dir, t, judge, out)
    finally:
        try:
            forget(stage(dir))
        except subprocess.TimeoutExpired:
            pass
    detail, reward = {"exit": code}, None
    try:
        with open(os.path.join(out, "reward.txt")) as f:
            reward = float(f.read().strip())
    except (OSError, ValueError):
        try:
            with open(os.path.join(out, "reward.json")) as f:
                got = json.load(f)
            reward = float(got["reward"] if isinstance(got, dict) else got)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if reward is None:
        raise RuntimeError("VerifierError: the task's verifier wrote no reward")
    try:
        with open(os.path.join(out, "metrics.json")) as f:
            detail["metrics"] = {k: v for k, v in json.load(f).items() if isinstance(v, (int, float, str, bool))}
    except (OSError, ValueError, AttributeError):
        pass
    return {"reward": reward, "passed": reward >= 1.0, "detail": detail}


def key(unit, dir, name):
    """An answer key of ``tests/``: published with the task, or written there by its bootstrap."""
    here = stage(dir) if os.path.isdir(stage(dir)) else staged.get(unit, stage(dir))
    with open(os.path.join(here, "tasks", unit, "tests", name), newline="") as f:
        return json.load(f) if name.endswith(".json") else list(csv.DictReader(f)) if name.endswith(".csv") else f.read()


def oracle(unit, dir):
    _, t = task(unit)
    solution = os.path.join("tasks", unit, "solution")
    if os.path.isdir(os.path.join(UP, solution)):
        return {"answer": "", "solve": {"copy": {solution: "/solution"}, "run": ["bash", "/solution/solve.sh"], "seconds": t["agent"]["timeout_sec"]}}
    kind = category(unit)
    if kind == "pathology-slide":
        text = json.dumps({"tumor_slides": key(unit, dir, "task_answer_key.json")["tumor_slides"]})
    elif kind == "pathology-area":
        text = json.dumps([{"task_id": k["task_id"], "contains_tumor": k["expected_contains_tumor"],
                            "predicted_tumor_tiles": k["expected_tumor_tiles"]} for k in key(unit, dir, "task_answer_key.json")])
    elif kind == "ehr-qa":
        text = json.dumps([{"question_id": k["question_id"], "answer": k["gt_answer"]} for k in key(unit, dir, "answer_key.json")])
    elif kind == "survival":
        text = "sample_id,prediction\n" + "".join(f"{r['sample_id']},{r['observed_time_days']}\n" for r in key(unit, dir, "test_labels.csv"))
    elif kind == "data-quality":
        text = "table,_row_id\n" + "".join(f"{r['table']},{r['row_id']}\n" for r in key(unit, dir, "labels.csv"))
    elif kind == "trial-matching":
        text = key(unit, dir, "gold.txt")
    else:
        raise RuntimeError(f"the upstream gives {unit} no reference solution")
    return {"answer": "", "solve": {"write": {artifacts(t)[0]: text}, "run": ["true"], "seconds": 60}}


def end(unit, dir):
    forget(stage(dir))
    return {}


atexit.register(lambda: [forget(p) for p in list(made)])
# a driver closed while it removed them (the run gives it seconds) leaves stagings: after a day, longer
# than any unit's setup, work and score together, no run is using one
for old in os.listdir(WORK) if os.path.isdir(WORK) else ():
    path = os.path.join(WORK, old)
    if old != "images" and time.time() - os.path.getmtime(path) > 86400:
        forget(path)
HANDLERS = {"units": units, "setup": setup, "score": score, "oracle": oracle, "end": end}
for line in sys.stdin:
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except RuntimeError as e:                    # said as it is: "VerifierError: ..." keeps its kind
        out = {"error": str(e)}
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {e}"}
    print(json.dumps(out), flush=True)
