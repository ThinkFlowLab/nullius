"""Point the VM's existing chat services at the unit's simulator relay."""
import base64
import json
import shlex
import sys


def configure(env, route):
    # A systemd drop-in survives the upstream runner's API-key injection.
    settings = "[Service]\n" + "".join(
        "Environment=" + json.dumps(f"{key}={value}") + "\n"
        for key, value in (("OPENAI_API_KEY", route["key"]),
                           ("LLM_BASE_URL", route["base_url"]), ("LLM_MODEL", route["model"])))
    encoded = base64.b64encode(settings.encode()).decode()
    script = "set -eu\n"
    for service in ("mypcbench-buzzchat", "mypcbench-workbuzz"):
        folder = f"/etc/systemd/system/{service}.service.d"
        script += (f"test -f /etc/systemd/system/{service}.service\n"
                   f"mkdir -p {folder}\n"
                   f"echo {encoded} | base64 -d > {folder}/nullius.conf\n")
    script += "systemctl daemon-reload\nsystemctl restart mypcbench-buzzchat mypcbench-workbuzz\n"
    reply = env._execute_shell("sudo bash -c " + shlex.quote(script))
    if reply.get("returncode") != 0:
        raise RuntimeError("chat services did not accept the simulator route")


if __name__ == "__main__":
    from env import MyPCBenchEnv
    env = MyPCBenchEnv(container_name=sys.argv[1], backend="docker")
    env._start_container()
    env._wait_for_ready()
    with open(sys.argv[2], encoding="utf-8") as f:
        configure(env, json.load(f))
