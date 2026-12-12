"""Prepare a job-local DigitalMate catalogue at an operator-selected source revision."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil


def pin(directory, revision):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("expected a full lowercase DigitalMate commit SHA")
    directory.mkdir(parents=True, exist_ok=False)
    here = Path(__file__).resolve().parent
    entry = directory / "agents" / "digitalmate"
    entry.mkdir(parents=True)
    version = "main-evaluation-v1"
    for filename in ("agent.json", "proofs.json"):
        document = json.loads((here / filename).read_text())
        selected = document["versions"][version]
        document["versions"] = {version: selected}
        if filename == "agent.json":
            document["default"] = version
            selected["upstream"]["tested"] = revision
        else:
            selected["proven"] = {}
        (entry / filename).write_text(json.dumps(document, indent=2) + "\n")
    shutil.copyfile(here / "evaluation_agent.py", entry / "evaluation_agent.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dm-commit", required=True)
    parser.add_argument("--catalogue", type=Path, required=True)
    parser.add_argument("--source", type=Path, help="use an existing DM clone to fetch the selected revision")
    parser.add_argument("--catalogue-only", action="store_true", help="write the job definition without installing")
    args = parser.parse_args()
    directory = args.catalogue.resolve()
    pin(directory, args.dm_commit)
    if args.catalogue_only:
        return
    os.environ["NULLIUS_CATALOGUE"] = str(directory)
    from nullius import paths, settings
    settings.load(paths.settings_file())
    from nullius.standard.backends import container
    from nullius.standard.contract import definitions
    from nullius.standard.requirements import install

    agent = definitions.get("agent", "digitalmate@main-evaluation-v1")
    if agent["upstream"]["tested"] != args.dm_commit:
        raise ValueError("the job catalogue did not select the requested commit")
    if args.source:
        index = int(os.environ.get("GIT_CONFIG_COUNT", 0))
        os.environ.update({
            "GIT_CONFIG_COUNT": str(index + 1),
            "GIT_CONFIG_KEY_" + str(index): "url." + args.source.resolve().as_uri() + ".insteadOf",
            "GIT_CONFIG_VALUE_" + str(index): agent["upstream"]["repository"],
        })
    image = container.base_image()
    install.packages(agent, image=image, run_in=lambda cmd, where, env=None:
                     container.install_argv(image, where, cmd, env))


if __name__ == "__main__":
    main()
