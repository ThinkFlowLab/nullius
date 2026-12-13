"""Launch the installed DigitalMate ACP client with the deployment's search provider."""
import os
import sys


if __name__ == "__main__":
    command = [sys.executable, "-m", "dm_evaluation.acp", *sys.argv[1:],
               "--search-provider", os.environ["DM_EVALUATION_SEARCH_PROVIDER"]]
    if "--evidence" not in sys.argv:
        command.extend(["--evidence", os.path.expanduser("~/.dm-evaluation")])
    if "--turn-seconds" not in sys.argv and os.environ.get("DM_EVALUATION_TURN_SECONDS"):
        command.extend(["--turn-seconds", os.environ["DM_EVALUATION_TURN_SECONDS"]])
    os.execv(sys.executable, command)
