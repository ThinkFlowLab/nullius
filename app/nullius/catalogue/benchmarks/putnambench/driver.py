"""PutnamBench's driver for the Nullius standard (JSON lines on stdin and stdout).

units    - one per file of lean4/src at the tested commit ($NULLIUS_UPSTREAM), named by the file (putnam_1993_a6), in the
           fixed order of Stevin's scripts/bench.py: the names sorted, then shuffled by random.Random(0). "The first N"
           is therefore the same prefix there and here
describe - the problem's informal text (the file's doc comment) and its Lean statement; never a proof (the upstream has
           none)
setup    - the statement goes in the prompt, as the file Stevin's benchmark gives its prover: `namespace Page` after the
           imports, the theorem's `sorry` written `by sorry`, and an answer the file leaves as `sorry` in its `_solution`
           abbrev filled from the comment under it (bench.py's `wrap`): the task is the proof, not finding the answer
score    - the last Lean block of the agent's last message is certified against the statement by a Stevin kernel
           (POST /challenges, POST /certify): the kernel's comparator holds the statement fixed, so an answer that
           changes it, keeps a `sorry` or uses another axiom is refused. An empty answer scores 0 without a kernel

The kernel is the one of a running Stevin installation: $STEVIN_HOME names its checkout (its config says the kernel's
address and token file), or $STEVIN_KERNEL_URL and $STEVIN_KERNEL_TOKEN_FILE name them directly.
"""
import hashlib
import json
import os
import random
import re
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

GLOB = "lean4/src/*.lean"
SEED = 0                                        # scripts/bench.py's default: order --seed 0
DOC = re.compile(r"/--(.*?)-/", re.S)
SOLUTION = re.compile(r"^(abbrev \w+_solution\b[^\n]*?:=)\s*sorry\s*\n--\s?([^\n]*)\n", re.M)
LAST_SORRY = re.compile(r":=\s*(?:by\s+)?sorry\s*\Z")
BLOCK = re.compile(r"```(?:lean4?|Lean)?[ \t]*\n(.*?)```", re.S)
STATEMENTS = {}


def wrap(text):
    """The upstream file as Stevin's benchmark states it (scripts/bench.py, `wrap`). Returns (lean, theorem name)."""
    text = SOLUTION.sub(lambda m: f"{m[1]} {m[2].strip()}\n", text)
    body = LAST_SORRY.sub(":= by sorry", text.rstrip())
    lines = [x for x in body.splitlines() if not x.startswith("set_option ")]
    k = max((i for i, x in enumerate(lines) if x.startswith("import ")), default=-1) + 1
    rest = lines[k:]
    while rest and not rest[0].strip():
        rest = rest[1:]
    lean = "\n".join(lines[:k] + ["", "namespace Page", ""] + rest + ["", "end Page", ""])
    m = re.search(r"^theorem\s+([^\s(:{\[]+)", lean, re.M)
    if not m:
        raise ValueError("no theorem")
    return lean, m[1]


def load():
    if not STATEMENTS:
        up = Path(os.environ["NULLIUS_UPSTREAM"])
        found = {}
        for f in up.glob(GLOB):
            lean, thm = wrap(f.read_text(encoding="utf-8"))
            m = DOC.search(lean)
            found[f.stem] = {"lean": lean, "theorem": thm, "informal": " ".join(m[1].split()) if m else ""}
        ids = sorted(found)
        random.Random(SEED).shuffle(ids)
        for i in ids:
            STATEMENTS[i] = found[i]
    return STATEMENTS


def units(dataset, setup=None):
    return {"units": list(load())}


def describe(dataset=None, **_):
    return {"units": {u: {"title": u, "text": (s["informal"] + "\n\n" if s["informal"] else "") + s["lean"]} for u, s in load().items()}}


def prompt(unit):
    s = load()[unit]
    return ("Prove this theorem in Lean 4 with Mathlib. Reply with the complete file in one ```lean block: the file "
            f"below with `sorry` replaced by your proof of `{s['theorem']}`. Keep the imports, the `namespace Page` and "
            "the statement exactly as they are, add no axiom and leave no `sorry`.\n\n"
            f"```lean\n{s['lean']}```")


def setup(unit, dir):
    return {"prompt": prompt(unit)}


def kernel():
    """(url, headers) of the Stevin kernel that certifies."""
    url, token_file = os.environ.get("STEVIN_KERNEL_URL"), os.environ.get("STEVIN_KERNEL_TOKEN_FILE")
    home = os.environ.get("STEVIN_HOME")
    if home and not (url and token_file):
        table = {}
        for name in ("endpoints.toml", "endpoints.local.toml"):
            f = Path(home).expanduser() / "config" / name
            if f.exists():
                table.update(tomllib.loads(f.read_text()).get("kernel") or {})
        url = url or table.get("url")
        if not token_file and table.get("token_file"):
            p = Path(table["token_file"]).expanduser()
            token_file = str(p if p.is_absolute() else Path(home).expanduser() / p)
    if not url:
        raise RuntimeError("no Stevin kernel: set STEVIN_HOME to a Stevin checkout, or STEVIN_KERNEL_URL")
    headers = {"Content-Type": "application/json"}
    if token_file and Path(token_file).exists():
        headers["Authorization"] = "Bearer " + Path(token_file).read_text().strip()
    return url.rstrip("/"), headers


def post(path, body, timeout=900):
    url, headers = kernel()
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": raw[:500]}


def sha16(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def frozen_as(name, challenge):
    """The name this kernel holds the statement under (agents/kernel_client.py, `frozen_as`)."""
    status, d = post("/challenges", {"name": name, "source": challenge})
    had = status == 409 and isinstance(d, dict) and d.get("challengeSha")
    if had and had != sha16(challenge.rstrip() + "\n"):
        name = f"{name}T{sha16(challenge.rstrip() + chr(10))[:12]}"
        status, d = post("/challenges", {"name": name, "source": challenge})
    if status not in (200, 409) or (status == 200 and not d.get("built")):
        raise RuntimeError(f"the kernel did not freeze {name}: HTTP {status}: {str(d)[:300]}")
    return name


def proof_of(answer):
    blocks = BLOCK.findall(answer or "")
    return (blocks[-1] if blocks else (answer or "")).strip()


def score(unit, dir, transcript, answer, setup=None, **_):
    s = load()[unit]
    proof = proof_of(answer)
    if not proof:
        return {"reward": 0.0, "passed": False, "detail": {"why": "no answer", "statement": s["lean"]}}
    if re.search(r"\bsorry\b", proof):
        return {"reward": 0.0, "passed": False, "detail": {"why": "the answer keeps a sorry", "answer": proof[-4000:]}}
    module = "N" + "".join(w.capitalize() for w in re.split(r"[^A-Za-z0-9]+", unit) if w)
    name = frozen_as(module, s["lean"])
    status, cert = post("/certify", {"name": name, "solution_source": proof + "\n", "theorem_names": [s["theorem"]]})
    if status != 200:
        raise RuntimeError(f"/certify answered HTTP {status}: {str(cert)[:300]}")
    had = (cert.get("env") or {}).get("challengeSha")
    ok = bool(cert.get("accepted")) and (not had or had == sha16(s["lean"].rstrip() + "\n"))
    return {"reward": 1.0 if ok else 0.0, "passed": ok,
            "detail": {"accepted": bool(cert.get("accepted")), "log": str(cert.get("log") or "")[-2000:],
                       "seconds": cert.get("seconds"), "answer": proof[-4000:]}}


HANDLERS = {"units": units, "describe": describe, "setup": setup, "score": score}
if __name__ == "__main__":
    for line in sys.stdin:
        try:
            req = json.loads(line)
            out = HANDLERS[req.pop("op")](**req)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(out), flush=True)
