"""Prepare a DigitalMate version in Nullius's container installation.

One adapter entry holds several upstream lines that install differently:
the Hive product (``hive-*`` and ``release_v0.1.14``), the latest main's v3.1
server (``main-v31``) and the older release installers. Run this before a
run with ``--version``; the run itself refuses a runtime this did not mark.

    python3 prepare.py --version release_v0.1.14 --source /path/to/DigitalMate
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess

from nullius import paths, settings

settings.load(paths.settings_file())
from nullius.standard.backends import container
from nullius.standard.contract import definitions
from nullius.standard.requirements import install

# The v3.1 server's own imports are not all declared by its project metadata.
MAIN_PACKAGES = ("aiohttp==3.14.5", "jsonschema==4.26.0", "tzdata==2026.6", "websockets==15.0.1")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Fetch the same pinned commit from a local Git checkout")
    parser.add_argument("--version", help="Catalogue version, e.g. release_v0.1.14")
    args = parser.parse_args()
    definition = definitions.get("agent", "digitalmate" + ("@" + args.version if args.version else ""))
    if definition is None:
        raise SystemExit("DigitalMate is missing from the effective catalogue")
    if args.source:
        source = args.source.resolve()
        subprocess.run(["git", "-C", str(source), "cat-file", "-e",
                        definition["upstream"]["tested"] + "^{commit}"], check=True)
        # Fetch the same commit locally without changing either repo's Git config.
        index = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
        os.environ["GIT_CONFIG_COUNT"] = str(index + 1)
        os.environ[f"GIT_CONFIG_KEY_{index}"] = "url." + source.as_uri() + ".insteadOf"
        os.environ[f"GIT_CONFIG_VALUE_{index}"] = definition["upstream"]["repository"]
    image = container.base_image()
    run_in = lambda cmd, where, env=None: container.install_argv(image, where, cmd, env)
    location = Path(install.packages(definition, run_in=run_in, image=image))
    version = definition.get("_version")
    tested = definition["upstream"]["tested"]
    if version in {"hive-workspace-pr699", "hive-mcp-local", "release_v0.1.14"}:
        from hive_prepare import prepare_runtime
        try:
            with (location / "digitalmate-runtime-install.log").open("a") as log:
                def step(command):
                    subprocess.run(run_in(command, str(location), {"PIP_NO_CACHE_DIR": "1"}),
                                   env=install.install_env(), stdout=log, stderr=log, check=True)
                from hive_patch import PATCH_SHA256
                patch = PATCH_SHA256 if version == "hive-mcp-local" else None
                prepare_runtime(location, tested, step, patch)
        finally:
            install.remove_scratch(str(location))
        print("DigitalMate Hive runtime prepared:", location)
        return
    if version == "main-v31":
        marker = location / ".digitalmate-main-v31-ready"
        if marker.is_file() and marker.read_text().strip() == tested:
            print("DigitalMate main v3.1 runtime already prepared:", location)
            return
        marker.unlink(missing_ok=True)
        source = location / "src"
        python = str(location / ".venv/bin/python")
        command = ["uv", "pip", "install", "--python", python,
                   str(source), str(source / "plugins"), str(source / "server/mobile_gateway"), *MAIN_PACKAGES]
        try:
            with (location / "digitalmate-main-v31-install.log").open("a") as log:
                subprocess.run(run_in(command, str(location), {"PIP_NO_CACHE_DIR": "1"}),
                               env=install.install_env(), stdout=log, stderr=log, check=True)
        finally:
            install.remove_scratch(str(location))
        marker.write_text(tested + "\n")
        print("DigitalMate main v3.1 runtime prepared:", location)
        return
    marker = location / ".digitalmate-runtime-ready"
    if marker.exists() and marker.read_text().strip() == tested:
        print("DigitalMate runtime already prepared:", location)
        return
    runtime = location / "runtime"
    python = str(runtime / "bin/python")
    source = location / "src"
    commands = []
    # When Nullius installs root contracts, add the service as the Dockerfile does.
    if definition["install"].get("project") == ".":
        commands.append(["uv", "pip", "install", "--python", str(location / ".venv/bin/python"),
                         str(source / "harness/personal-agent/services/agent_bridge") + "[geo]"])
    commands += [
        ["uv", "venv", "--clear", "--seed", "--python", str(location / ".venv/bin/python"), str(runtime)],
        [python, str(source / "harness/personal-agent/deploy/install_runtime.py")],
    ]
    try:
        with (location / "digitalmate-runtime-install.log").open("a") as log:
            for command in commands:
                subprocess.run(run_in(command, str(location), {"PIP_NO_CACHE_DIR": "1"}),
                               env=install.install_env(), stdout=log, stderr=log, check=True)
    finally:
        install.remove_scratch(str(location))
    marker.write_text(tested + "\n")
    print("DigitalMate runtime prepared:", location)


if __name__ == "__main__":
    main()
