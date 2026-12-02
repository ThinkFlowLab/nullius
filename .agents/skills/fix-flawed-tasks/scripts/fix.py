"""The /fix-flawed-tasks skill's script: apply agreed task patches to a copy of a dataset, freeze the copy, verify it later.

    fix.py apply DATASET OUT --patches DIR [--material DIR]   copy DATASET to OUT, apply every patch (all or nothing)
    fix.py freeze OUT                                          write OUT/MANIFEST.json: file hashes, total hash, labels
    fix.py verify OUT                                          check OUT still matches its manifest

A patch is applied only if its review agreed ("review": "agree"). Every quote is checked for its shape and length;
with --material it must also be found in the file it names. Freeze needs OUT/CHECKS.json, the step 5 results, and
refuses a copy with an UNSAFE task. Standard library only; the dataset given to apply is never written to.
"""

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

LABELS = ("strict", "clarifying", "lenient", "easier", "no-fix")
ROUNDS = ("blind", "evidence-informed")
RECORDS = ("APPLIED.json", "CHECKS.json", "MANIFEST.json")
CHECK_RESULTS = ("SAFE", "UNSAFE")
# The same minimum as /find-flawed-tasks (SHORTEST_QUOTE in flags.py), so a quote that counted there is long enough here.
# fix.py asks it of every quote, not only of the longest one: each quote must justify the change on its own.
SHORTEST_QUOTE = 15


def _fail(msg):
    raise SystemExit(f"fix-flawed-tasks: {msg}")


def _read(path):
    with open(path, encoding="utf-8", newline="") as f:      # keep line endings as they are
        return f.read()


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _norm(text):
    return " ".join(str(text).split())


def load_patches(folder, material=None):
    """Read and validate every *.json patch in `folder`; one task per patch."""
    folder = Path(folder)
    if not folder.is_dir():
        _fail(f"no patch folder {folder}")
    if material is not None and not Path(material).is_dir():
        _fail(f"no material folder {material}")
    patches, seen = [], set()
    for f in sorted(folder.glob("*.json")):
        try:
            p = json.loads(_read(f))
        except ValueError as e:                                # bad JSON, or not UTF-8
            _fail(f"{f.name}: not JSON ({e})")
        task = p.get("task") if isinstance(p, dict) else None
        if not isinstance(task, str) or task in ("", ".", "..") or "/" in task or "\\" in task:
            _fail(f"{f.name}: needs a task folder name (one level, no path)")
        if p.get("label") not in LABELS:
            _fail(f"{f.name}: label must be one of {', '.join(LABELS)}")
        if p.get("round", "blind") not in ROUNDS:
            _fail(f"{f.name}: round must be one of {', '.join(ROUNDS)}")
        if p.get("review") != "agree":
            _fail(f"{f.name}: no agreed review (\"review\": \"agree\")")
        edits = p.get("edits", [])
        if not isinstance(edits, list) or any(
                not isinstance(e, dict) or not isinstance(e.get("file"), str) or not isinstance(e.get("new"), str)
                or not (e.get("old") is None or isinstance(e.get("old"), str)) for e in edits):
            _fail(f"{f.name}: edits must be a list of {{file, old (text or null), new (text)}}")
        if any("old" not in e for e in edits):
            _fail(f"{f.name}: every edit needs \"old\": the text to replace, or null for a new file")
        if (p["label"] == "no-fix") != (not edits):
            _fail(f"{f.name}: a no-fix patch has no edits, any other patch has edits")
        quotes = p.get("quotes", [])
        if not isinstance(quotes, list) or (p["label"] != "no-fix" and not quotes):
            _fail(f"{f.name}: a fix needs quotes from the material")
        for q in quotes:
            if not isinstance(q, dict) or not isinstance(q.get("file"), str) or not isinstance(q.get("text"), str):
                _fail(f"{f.name}: quotes must be a list of {{file (text), text (text)}}")
            if len(_norm(q["text"])) < SHORTEST_QUOTE:
                _fail(f"{f.name}: quote from {q['file']} is too short (under {SHORTEST_QUOTE} characters)")
            if material is not None:
                src = _inside(Path(material), q["file"], f.name)
                if not src.is_file() or _norm(q["text"]) not in _norm(_read(src)):
                    _fail(f"{f.name}: quote not found in {q['file']}")
        if task in seen:
            _fail(f"{f.name}: a second patch for {task}")
        seen.add(task)
        patches.append(p)
    if not patches:
        _fail(f"no patches in {folder}")
    return patches


def _inside(base, rel, who):
    base = base.resolve()
    target = (base / rel).resolve()
    if target == base or base not in target.parents:
        _fail(f"{who}: {rel} is outside {base.name}")
    return target


def plan(dataset, patches):
    """Work out every file's new text in memory, keyed by resolved path; fail before anything is written."""
    dataset = Path(dataset).resolve()
    out = {}
    for p in patches:
        task = _inside(dataset, p["task"], p["task"])
        if not task.is_dir() or task.parent != dataset:
            _fail(f"{p['task']}: no such task folder in the dataset")
        for e in p.get("edits", []):
            path = _inside(task, e["file"], p["task"])
            rel = path.relative_to(dataset)
            if e["old"] is None:
                if path.exists() or rel in out:
                    _fail(f"{p['task']}/{e['file']}: a new file that already exists")
                out[rel] = e["new"]
                continue
            if not path.is_file():
                _fail(f"{p['task']}/{e['file']}: no such file")
            text = out[rel] if rel in out else _read(path)
            n = text.count(e["old"]) if e["old"] else 0
            if n != 1:
                _fail(f"{p['task']}/{e['file']}: the old text occurs {n} times, not once")
            out[rel] = text.replace(e["old"], e["new"])
    return out


def apply(dataset, out, patch_dir, material=None):
    dataset, out = Path(dataset).resolve(), Path(out).resolve()
    if out.exists():
        _fail(f"{out} exists; a new round is a new copy")
    if not dataset.is_dir():
        _fail(f"no dataset folder {dataset}")
    if out == dataset or dataset in out.parents or out in dataset.parents:
        _fail("the copy must be outside the dataset, and the dataset outside the copy")
    patches = load_patches(patch_dir, material)
    new_text = plan(dataset, patches)
    previous = _records(dataset / "APPLIED.json") if (dataset / "APPLIED.json").is_file() else []
    copy = max((r.get("copy", 1) for r in previous), default=0) + 1
    # Only the copy's own records at the top are left behind; a task's files of the same name are kept.
    def top(d, names):                                   # skip record files at the dataset top level only
        return [n for n in names if n in RECORDS] if Path(d).resolve() == dataset else []
    shutil.copytree(dataset, out, ignore=top)
    for rel, text in new_text.items():
        _write(out / rel, text)
    # Every round is kept: a task fixed again in a later copy gets a second record, with the next copy number.
    record = previous + [{"task": p["task"], "label": p["label"], "round": p.get("round", "blind"), "copy": copy,
                          "edits": [e["file"] for e in p.get("edits", [])]} for p in patches]
    _write(out / "APPLIED.json", json.dumps(record, indent=1) + "\n")
    print(f"applied {len(new_text)} file changes to {sum(1 for p in patches if p.get('edits'))} tasks; "
          f"{sum(1 for p in patches if not p.get('edits'))} no-fix; copy at {out}")


def _hashes(out):
    files = {}
    manifest = Path(out) / "MANIFEST.json"
    for f in sorted(p for p in Path(out).rglob("*") if p.is_file() and p != manifest):
        files[f.relative_to(out).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    total = hashlib.sha256("".join(f"{k}\t{v}\n" for k, v in files.items()).encode()).hexdigest()
    return files, total


def _records(path):
    try:
        records = json.loads(_read(path))
    except ValueError as e:
        _fail(f"{path}: not JSON ({e})")
    if not isinstance(records, list) or any(not isinstance(r, dict) or not {"task", "label", "round"} <= set(r)
                                            for r in records):
        _fail(f"{path}: not a list of task records")
    return records


def _checks(out, fixed):
    """Read OUT/CHECKS.json, the step 5 results: every fixed task SAFE or unchecked, none UNSAFE."""
    path = out / "CHECKS.json"
    if not path.is_file():
        _fail(f"{out} has no CHECKS.json; write the step 5 results first")
    try:
        checks = json.loads(_read(path))
    except ValueError as e:
        _fail(f"{path.name}: not JSON ({e})")
    lists = ("nop_exceptions", "unchecked")
    if (not isinstance(checks, dict) or not isinstance(checks.get("results"), dict)
            or any(v not in CHECK_RESULTS for v in checks["results"].values())
            or any(not isinstance(checks.get(k), list) or not all(isinstance(t, str) for t in checks[k])
                   for k in lists)):
        _fail(f"{path.name}: needs results {{task: SAFE or UNSAFE}}, nop_exceptions [tasks] and unchecked [tasks]")
    both = sorted(set(checks["results"]) & set(checks["unchecked"]))
    if both:
        _fail(f"{path.name}: {', '.join(both)} listed both with a result and as unchecked; pick one")
    unsafe = sorted(t for t, v in checks["results"].items() if v == "UNSAFE")
    if unsafe:
        _fail(f"blocked, not frozen: UNSAFE {', '.join(unsafe)}")
    missing = sorted(set(fixed) - set(checks["results"]) - set(checks["unchecked"]))
    if missing:
        _fail(f"{path.name}: no result for fixed task {', '.join(missing)}; list it as SAFE or unchecked")
    return checks


def freeze(out):
    out = Path(out)
    if not (out / "APPLIED.json").is_file():
        _fail(f"{out} has no APPLIED.json; run apply first")
    if (out / "MANIFEST.json").exists():
        _fail(f"{out / 'MANIFEST.json'} exists; a new round is a new copy")
    tasks = {}
    for r in _records(out / "APPLIED.json"):
        tasks.setdefault(r["task"], []).append({"label": r["label"], "round": r["round"], "copy": r.get("copy", 1)})
    fixed = [t for t, rounds in tasks.items() if any(x["label"] != "no-fix" for x in rounds)]
    checks = _checks(out, fixed)
    files, total = _hashes(out)
    manifest = {"hash": total, "tasks": tasks, "checks": checks, "files": files}
    _write(out / "MANIFEST.json", json.dumps(manifest, indent=1) + "\n")
    print(f"frozen: {total}")


def verify(out):
    out = Path(out)
    if not (out / "MANIFEST.json").is_file():
        _fail(f"{out} has no MANIFEST.json; run freeze first")
    try:
        manifest = json.loads(_read(out / "MANIFEST.json"))
        manifest["files"].items()
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        _fail(f"{out / 'MANIFEST.json'}: not a manifest ({e})")
    files, total = _hashes(out)
    changed = sorted(set(files) ^ set(manifest["files"]) | {k for k in files if manifest["files"].get(k) != files[k]})
    if changed:
        _fail(f"changed since freeze: {', '.join(changed[:10])}" + (" ..." if len(changed) > 10 else ""))
    print(f"unchanged: {total}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fix.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("apply")
    a.add_argument("dataset")
    a.add_argument("out")
    a.add_argument("--patches", required=True)
    a.add_argument("--material")
    for name in ("freeze", "verify"):
        sub.add_parser(name).add_argument("out")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "apply":
            apply(args.dataset, args.out, args.patches, args.material)
        else:
            {"freeze": freeze, "verify": verify}[args.cmd](args.out)
    except (OSError, ValueError) as e:                         # unreadable files and the like: a message, not a trace
        _fail(f"{args.cmd} stopped: {e}")


if __name__ == "__main__":
    main(sys.argv[1:])
