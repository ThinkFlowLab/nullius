"""WebVoyager's judge on one task's folder: the upstream's evaluation/auto_eval.py auto_eval_by_gpt4v, as its main
calls it for each task folder, with a client on the judge's route.

    auto_eval_one.py UPSTREAM TASK_DIR OUT SCREENSHOTS [MODEL BASE_URL KEY]

OUT gets {"result": 1, 0 or None, "said": the judge's reply}. Without a model the client is None: auto_eval returns
0 for a folder with no ANSWER before it asks anything. Its own retries are kept: it asks again until it has a reply."""
import contextlib
import importlib.util
import io
import json
import os
import sys


class Tee(io.StringIO):
    """What auto_eval prints, kept for the judge's reply and passed on at once: a judge that never answers leaves its
    retries in the log."""

    def write(self, text):
        sys.__stdout__.write(text)
        sys.__stdout__.flush()
        return super().write(text)

up, task_dir, out, screenshots = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
model, base_url, key = (sys.argv[5:8] if len(sys.argv) > 5 else (None, None, None))
spec = importlib.util.spec_from_file_location("auto_eval", os.path.join(up, "evaluation", "auto_eval.py"))
auto_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auto_eval)
client = auto_eval.OpenAI(api_key=key, base_url=base_url) if model else None
printed = Tee()
with contextlib.redirect_stdout(printed):
    result = auto_eval.auto_eval_by_gpt4v(task_dir, client, model, screenshots)
lines = printed.getvalue().splitlines()
# auto_eval prints the judge's reply after the user message it sent, then "Auto_eval_res: ..."
said = ""
if model and "Auto_eval_res: " + str(result) in lines:
    end = len(lines) - 1 - lines[::-1].index("Auto_eval_res: " + str(result))
    start = next((i + 1 for i in range(end - 1, -1, -1) if lines[i].startswith("{'role': 'user'")), end)
    said = "\n".join(lines[start:end]).strip()
with open(out, "w", encoding="utf-8") as f:
    json.dump({"result": result, "said": said}, f)
