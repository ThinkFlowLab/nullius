"""Launch the installed DigitalMate ACP client with the deployment's search provider."""
import os
import sys


def supplied(option):
    return any(argument == option or argument.startswith(option + "=") for argument in sys.argv[1:])


if __name__ == "__main__":
    command = [sys.executable, "-m", "dm_evaluation.acp", *sys.argv[1:],
               "--search-provider", os.environ["DM_EVALUATION_SEARCH_PROVIDER"]]
    if not supplied("--evidence"):
        command.extend(["--evidence", os.path.expanduser("~/.dm-evaluation")])
    if not supplied("--turn-seconds") and os.environ.get("DM_EVALUATION_TURN_SECONDS"):
        command.extend(["--turn-seconds", os.environ["DM_EVALUATION_TURN_SECONDS"]])
    os.execv(sys.executable, command)
