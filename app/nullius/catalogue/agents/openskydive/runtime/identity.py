import json
from pathlib import Path


class Mismatch(Exception):
    pass


def manifest(install):
    return json.loads((Path(install) / "runtime" / "manifest.json").read_text(encoding="utf-8"))


def check(install, desktop_runtime_json):
    ours, theirs = manifest(install), desktop_runtime_json
    if isinstance(theirs, (str, bytes)):
        theirs = json.loads(theirs)
    if theirs.get("schema") != ours["schema"] or theirs.get("platform") != ours["platform"]:
        raise Mismatch("the desktop's runtime is of another kind than the participant's")
    for name in ("ref", "tree", "patches", "id"):
        if theirs.get("driver", {}).get(name) != ours["driver"][name]:
            raise Mismatch(f"the desktop's driver differs from the participant's: {name}")
    return ours["driver"]["id"]
