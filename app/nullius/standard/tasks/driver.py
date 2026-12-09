"""The driver of every Custom benchmark, a person's own tasks, shipped once so that no entry holds code:
``python3 -m nullius.standard.tasks.driver``.

It reads ``$NULLIUS_DATASET``, the entry's ``tasks.json``, ``{"format": 1, "tasks": [TASK, ...], "data": {NAME: {files,
bytes}}}``, and the files beside it. The tasks store (:mod:`.store`) writes it; a TASK is:

``name``         the person's short name for it
``id``           the unit id, ``NAME-xxxxxxxx``: eight hex digits of :func:`digest`
``title``        what listings show; not in the digest
``instruction``  the task's text, the agent's prompt
``verifier``     ``null``: not checked; ``{"answer": TEXT}``: passes when the final message is TEXT, surrounding
                 whitespace stripped; ``{"command": TEXT}``: passes when ``sh -c TEXT`` exits 0 in the workspace
``data``         folder names: ``files/data/NAME``, copied fresh into each trial's workspace as ``NAME``
``environment``  ``null``: the base image; ``{"dockerfile": "env/NAME.Dockerfile"}``: a layer on it, the entry's
                 environment named after the task; ``{"build": "files/image/NAME"}``: the task's own image, that
                 folder's Dockerfile with its own FROM; ``{"pull": "name@sha256:..."}``: its own image, by digest.
                 An own image is the entry's environment ``own``
``workdir``      with an own image: where the agent starts; a data folder lands at ``WORKDIR/NAME``

A command verifier never runs on this machine: in its own image it is the image's ``verify``, otherwise a
throwaway container of the unit's image with no network (``container.check_argv``), which the runner provides
on the container backend, and on Boat for an entry whose ``score.runs_code`` is true. Elsewhere such a unit is not
run.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess

from nullius import ondisk
from nullius.standard.backends import container
from nullius.standard.protocols.jsonl import serve

FORMAT = 1                     # of tasks.json and of the digest: another number is another identity
OWN = "own"                    # the entry's environment of the tasks with an own image
CHECK_SECONDS = 540            # a command verifier's limit: inside the score request's default 600 s


class EnvironmentSetupError(RuntimeError):
    pass


class VerifierError(RuntimeError):
    pass


def read(path: str) -> tuple:
    """(the entry's folder, its tasks by unit id) from its ``tasks.json``."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("format") != FORMAT:
        raise ValueError(f"{path}: format {doc.get('format')!r}, this driver reads {FORMAT}")
    return os.path.dirname(os.path.abspath(path)), {t["id"]: t for t in doc["tasks"]}


def digest(task: dict, here: str) -> str:
    """The sha256 of what a task asks and how it is checked: its instruction, verifier, the content of its data
    folders, its environment (a Dockerfile's bytes, an own image's folder, a reference), its working directory
    and :data:`FORMAT`. Never its name or title. ``here``: the entry's folder."""
    env = task.get("environment") or {}
    software = ({"dockerfile": ondisk.sha256_of(container.within(here, env["dockerfile"]))} if "dockerfile" in env
                else {"build": container.own_context(container.within(here, env["build"]))} if "build" in env else env)
    what = {"format": FORMAT, "instruction": task["instruction"], "verifier": task.get("verifier"),
            "data": {n: container.own_context(container.within(here, f"files/data/{n}")) for n in task.get("data") or []},
            "environment": software, "workdir": task.get("workdir")}
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()


def unit_id(task: dict, here: str) -> str:
    return f"{task['name']}-{digest(task, here)[:8]}"


def handlers(here: str, tasks: dict) -> dict:
    def units(dataset=None, **_):
        return {"units": list(tasks)}

    def describe(dataset=None, **_):
        return {"units": {u: {"title": t.get("title") or t["name"], "text": t["instruction"],
                              "categories": {"verifier": next(iter(t.get("verifier") or ()), "none"),
                                             "environment": next(iter(t.get("environment") or ()), "base")}}
                          for u, t in tasks.items()}}

    def setup(unit, dir, **_):
        t = tasks[unit]
        if unit_id(t, here) != unit:
            raise EnvironmentSetupError("not run: the task changed after it was saved; save it again")
        env, command = t.get("environment") or {}, (t.get("verifier") or {}).get("command")
        reply = {"prompt": t["instruction"]}
        if "build" in env or "pull" in env:
            reply.update(environment=OWN, image={k: env[k] for k in ("build", "pull") if k in env}, workdir=t["workdir"])
            inside = {f"files/data/{n}": f"{t['workdir'].rstrip('/')}/{n}" for n in t.get("data") or []}
            if inside:                                       # copied in as root: opened to the image's own user
                reply["prepare"] = {"copy": inside, "run": ["chmod", "-R", "a+rwX", *inside.values()]}
            if command is not None:
                reply["verify"] = {"run": ["sh", "-c", command], "seconds": CHECK_SECONDS}
            return reply
        if command is not None and not os.environ.get(container.CHECK_IMAGE):
            raise EnvironmentSetupError("not run: a command verifier needs the container backend (--backend container)")
        if "dockerfile" in env:
            reply["environment"] = t["name"]
        for n in t.get("data") or []:
            dest = os.path.join(dir, n)
            shutil.copytree(container.within(here, f"files/data/{n}"), dest, symlinks=True)
            for d, _dirs, files in os.walk(dest):              # the agent's to change, whatever the source's modes
                for p in [d, *(os.path.join(d, f) for f in files)]:
                    if not os.path.islink(p):
                        os.chmod(p, os.stat(p).st_mode | stat.S_IWUSR | (stat.S_IXUSR if p == d else 0))
        return reply

    def score(unit, dir, transcript=None, answer=None, verified=None, **_):
        t = tasks[unit]
        verifier = t.get("verifier") or {}
        if "answer" in verifier:
            ok = (answer or "").strip() == verifier["answer"].strip()
            return {"reward": float(ok), "passed": ok, "detail": {"expected": verifier["answer"], "said": (answer or "")[:2000]}}
        if "command" not in verifier:
            return {"checked": False, "detail": {}}
        if verified is None:
            verified = _check(here, t, dir, verifier["command"])
        ok = verified.get("exit") == 0 and not verified.get("timed_out")
        return {"reward": float(ok), "passed": ok,
                "detail": {"exit": verified.get("exit"), "output": (verified.get("output") or "")[-2000:]}}

    return {"units": units, "describe": describe, "setup": setup, "score": score}


def _check(here: str, task: dict, dir: str, command: str) -> dict:
    """A command verifier in a throwaway container of the unit's image: the base, or the task's layer on it."""
    if not os.environ.get(container.CHECK_IMAGE):
        raise VerifierError("a command verifier runs in a container: run on the container backend")
    image = None
    if "dockerfile" in (task.get("environment") or {}):
        with open(os.path.join(here, "standard.json"), encoding="utf-8") as f:
            bench = dict(json.load(f), _here=here)
        image = container.env_tag(bench, task["name"], os.environ[container.CHECK_IMAGE])
    argv = container.check_argv(dir, [], ["timeout", str(CHECK_SECONDS), "sh", "-c", command], image=image)
    try:
        r = subprocess.run(argv, cwd=dir, capture_output=True, text=True, timeout=CHECK_SECONDS + 30)
    except subprocess.TimeoutExpired:
        return {"exit": None, "timed_out": True, "output": ""}
    return {"exit": r.returncode, "timed_out": r.returncode == 124, "output": r.stdout + r.stderr}


def main() -> None:
    here, tasks = read(os.environ["NULLIUS_DATASET"])
    serve(handlers(here, tasks))


if __name__ == "__main__":
    main()
