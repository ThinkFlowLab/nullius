"""The driver of every Custom benchmark, a person's own tasks, shipped once so that no entry holds code:
``python3 -m nullius.standard.tasks.driver``.

A task is a folder, ``tasks/NAME/`` of the entry (:mod:`.store` writes it, and says what each file is):
``instruction.md``, the agent's prompt; ``task.json``, its title, image and working directory; at most one verifier,
``answer.txt``, ``verify.sh`` or ``rubric.md``; a ``Dockerfile``; ``data/``, the trial's starting files.

It reads ``$NULLIUS_DATASET``, the entry's ``tasks.json``, the index the store derives from the folders:
``{"format": 2, "tasks": [{name, id, title, verifier, environment, image?, workdir?, data}, ...]}``, ``id`` being
``NAME-`` and eight hex digits of :func:`digest`, ``verifier`` one of ``none``, ``answer``, ``command``, ``rubric``,
``environment`` one of ``base``, ``dockerfile`` (a layer on the base image, the entry's environment named after the
task), ``build`` (its own image from its Dockerfile, the folder its context) or ``pull`` (its own image by digest).
An own image is the entry's environment ``own``; its data lands in its working directory.

A command verifier never runs on this machine: in its own image it is the image's ``verify``, otherwise a
throwaway container of the unit's image with no network (``container.check_argv``), which the runner provides
on the container backend, and on Boat for an entry whose ``score.runs_code`` is true. Elsewhere such a unit is not
run. A rubric is judged by the run's judge model on the unit's judge route; a reply that is not a pass or a fail is
an error of the unit, never a fail.
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import urllib.request

from nullius import ondisk
from nullius.standard.backends import container
from nullius.standard.protocols.jsonl import serve

FORMAT = 2                     # of tasks.json and of the digest: another number is another identity
OWN = "own"                    # the entry's environment of the tasks with an own image
CHECK_SECONDS = 540            # a command verifier's limit: inside the score request's default 600 s
VERIFIER = {"answer": "answer.txt", "command": "verify.sh", "rubric": "rubric.md"}
JUDGE_SECONDS = 300
JUDGE = ("You judge an AI agent's answer to a task against a rubric. Reply with PASS or FAIL first, "
         "then one sentence saying why.")


class EnvironmentSetupError(RuntimeError):
    pass


class VerifierError(RuntimeError):
    pass


def read(path: str) -> tuple:
    """(the entry's folder, its tasks by unit id) from its ``tasks.json``."""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if doc.get("format") != FORMAT:
        raise ValueError(f"{path}: format {doc.get('format')!r}, this Nullius reads {FORMAT}: add the tasks again")
    return os.path.dirname(os.path.abspath(path)), {t["id"]: t for t in doc["tasks"]}


def digest(folder: str) -> str:
    """The sha256 of a task's folder: every file's bytes by its path in it, ``task.json`` without its title, and
    :data:`FORMAT`. Never its name or title."""
    files, said = {}, None
    for d, dirs, names in os.walk(folder):
        dirs.sort()
        for n in sorted(names):
            rel = os.path.relpath(os.path.join(d, n), folder)
            if rel == "task.json":
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    said = {k: v for k, v in json.load(f).items() if k != "title"}
            else:
                files[rel] = ondisk.sha256_of(os.path.join(d, n))
    what = {"format": FORMAT, "task": said or {}, "files": files}
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()


def unit_id(name: str, folder: str) -> str:
    return f"{name}-{digest(folder)[:8]}"


def _text(folder: str, name: str) -> str:
    with open(container.within(folder, name), encoding="utf-8") as f:
        return f.read()


def handlers(here: str, tasks: dict) -> dict:
    def folder(t):
        return container.within(here, f"tasks/{t['name']}")

    def units(dataset=None, **_):
        return {"units": list(tasks)}

    def describe(dataset=None, **_):
        return {"units": {u: {"title": t.get("title") or t["name"], "text": _text(folder(t), "instruction.md"),
                              "categories": {"verifier": t["verifier"], "environment": t["environment"]}}
                          for u, t in tasks.items()}}

    def setup(unit, dir, **_):
        t = tasks[unit]
        if unit_id(t["name"], folder(t)) != unit:
            raise EnvironmentSetupError("not run: the task changed after it was saved; save it again")
        command = _text(folder(t), VERIFIER["command"]) if t["verifier"] == "command" else None
        reply = {"prompt": _text(folder(t), "instruction.md")}
        data = os.path.join(folder(t), "data")
        if t["environment"] in ("build", "pull"):
            reply.update(environment=OWN, workdir=t["workdir"],
                         image={"build": f"tasks/{t['name']}"} if t["environment"] == "build" else {"pull": t["image"]})
            if t["data"]["files"]:                           # copied in as root: opened to the image's own user
                inside = [f"{t['workdir'].rstrip('/')}/{n}" for n in sorted(os.listdir(data))]
                reply["prepare"] = {"copy": {f"tasks/{t['name']}/data": t["workdir"]}, "run": ["chmod", "-R", "a+rwX", *inside]}
            if command is not None:
                reply["verify"] = {"run": ["sh", "-c", command], "seconds": CHECK_SECONDS}
            return reply
        if command is not None and not os.environ.get(container.CHECK_IMAGE):
            raise EnvironmentSetupError("not run: a command verifier needs the container backend (--backend container)")
        if t["environment"] == "dockerfile":
            reply["environment"] = t["name"]
        if t["data"]["files"]:
            shutil.copytree(data, dir, symlinks=True, dirs_exist_ok=True)
            for d, _dirs, files in os.walk(dir):             # the agent's to change, whatever the source's modes
                for p in [d, *(os.path.join(d, f) for f in files)]:
                    if not os.path.islink(p):
                        os.chmod(p, os.stat(p).st_mode | stat.S_IWUSR | (stat.S_IXUSR if p == d else 0))
        return reply

    def score(unit, dir, transcript=None, answer=None, verified=None, judge=None, **_):
        t = tasks[unit]
        if t["verifier"] == "none":
            return {"checked": False, "detail": {}}
        text = _text(folder(t), VERIFIER[t["verifier"]])
        if t["verifier"] == "answer":
            ok = (answer or "").strip() == text.strip()
            return {"reward": float(ok), "passed": ok, "detail": {"expected": text.strip(), "said": (answer or "")[:2000]}}
        if t["verifier"] == "rubric":
            verdict, why = _judged(judge, _text(folder(t), "instruction.md"), text, answer or "")
            ok = verdict == "pass"
            return {"reward": float(ok), "passed": ok, "detail": {"verdict": verdict, "why": why}}
        if verified is None:
            verified = _check(here, t, dir, text)
        ok = verified.get("exit") == 0 and not verified.get("timed_out")
        return {"reward": float(ok), "passed": ok,
                "detail": {"exit": verified.get("exit"), "output": (verified.get("output") or "")[-2000:]}}

    return {"units": units, "describe": describe, "setup": setup, "score": score}


def _judged(judge, instruction: str, rubric: str, answer: str) -> tuple:
    """(``pass`` or ``fail``, the judge's sentence why): the run's judge asked, OpenAI-compatible chat, on its route."""
    if not judge:
        raise VerifierError("a model as judge needs the run's judge model: name one (--judge-model)")
    asked = f"Task instruction:\n{instruction}\n\nRubric:\n{rubric}\n\nThe agent's final answer:\n{answer}"
    body = {"model": judge["model"], "messages": [{"role": "system", "content": JUDGE}, {"role": "user", "content": asked}]}
    req = urllib.request.Request(judge["base_url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + judge["key"]})
    with urllib.request.urlopen(req, timeout=JUDGE_SECONDS) as r:
        content = json.load(r)["choices"][0]["message"]["content"]
    said = "".join(p.get("text", "") for p in content if isinstance(p, dict)) if isinstance(content, list) else str(content or "")
    m = re.match(r"[\W_]*(pass|fail)\b[\W_]*(.*)", said.strip(), re.I | re.S)
    if not m:
        raise VerifierError(f"the judge's reply is not a pass or a fail: {said.strip()[:200]!r}")
    return m.group(1).lower(), " ".join(m.group(2).split())[:500]


def _check(here: str, task: dict, dir: str, command: str) -> dict:
    """A command verifier in a throwaway container of the unit's image: the base, or the task's layer on it."""
    if not os.environ.get(container.CHECK_IMAGE):
        raise VerifierError("a command verifier runs in a container: run on the container backend")
    image = None
    if task["environment"] == "dockerfile":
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
