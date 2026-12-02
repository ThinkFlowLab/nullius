"""SimpleQA's driver for the Nullius standard (JSON lines on stdin and stdout).

What SimpleQA's authors decide - which models they ask and how, the grader's
prompt, the sampler that asks it, how its reply is read, what counts as
correct - is their code, simple-evals at the tested commit ($NULLIUS_UPSTREAM),
imported, not copied. It needs pandas and the openai package, so the driver
runs in the environment of its own that standard.json declares (driver.install).

units     - one per row of the test set, named by its row number ("0001"): the
            data has no ids
describe  - the question as its title and text, its topic and answer type from
            the row's metadata; never its answer
setup     - the question alone is the prompt, as SimpleQAEval sends it to a
            sampler; the workspace stays empty
answer    - the original and model setups: the question asked once through the
            unit's relay, as SimpleQAEval asks a sampler, by the sampler
            simple_evals.py builds for the model's name (its --model): that row
            of its models table, evaluated from its own source. A model of the
            run's choice is asked by the row its Asked as option names
score     - the upstream's own evaluation of one question, SimpleQAEval.__call__,
            with the answer handed over as the sampler it evaluates (Said): its
            grade_sample fills GRADER_TEMPLATE and asks the judge through the
            grading sampler simple_evals.py builds, on the unit's judge route,
            and reads the grade; its score, whether the grade is CORRECT, is the
            reward
oracle    - the reference control: the row's answer field, the gold target
preflight - each role's first request, made by the same samplers on a made-up
            question and caught before it is sent

Ours: reading the pinned copy of the test set (the same pandas call as the
upstream's constructor, which is not run: it downloads the file again from its
address at every start, and nothing pins it), the row numbers, Said, reading
simple_evals.py's models table and grading sampler from its source, keeping the
judge's reply for the trial, and the endpoint variables the OpenAI client reads.

The gold target is never in the prompt or the workspace: it is read from the
dataset only when the score is taken.
"""
import ast
import importlib
import json
import os
import sys
import warnings

import pandas

PROTOCOL, sys.stdout = sys.stdout, sys.stderr      # the upstream prints (its metrics, its retries): stdout is the protocol's

UP = os.environ["NULLIUS_UPSTREAM"].rstrip("/")
# The repository is a package with relative imports and a types.py of its own: it is imported by its
# folder's name from its parent, never with its own folder on the path, where its types.py would hide Python's.
sys.path.append(os.path.dirname(UP))


def upstream(module):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)     # its common.py writes \s in plain strings: forty lines of the log at every start
        return importlib.import_module(os.path.basename(UP) + "." + module)        # as published


simpleqa = upstream("simpleqa_eval")
upstream_types = upstream("types")
# simple_evals.py is read, never imported: it imports every eval of the repository and their packages, and its
# models table and grading sampler are local names of its main().
with open(os.path.join(UP, "simple_evals.py"), encoding="utf-8") as f:
    MAIN = ast.parse(f.read())
ROWS = {}
QUESTION = "Compatibility check. Reply OK."        # what preflight asks: never a question of the test set


def rows():
    """The test set as SimpleQAEval's constructor reads it - pandas.read_csv, a dict per row - from the
    pinned copy, each row under its number."""
    if not ROWS:
        df = pandas.read_csv(os.environ["NULLIUS_DATASET"])
        ROWS.update((f"{n:04d}", row.to_dict()) for n, (_, row) in enumerate(df.iterrows(), 1))
    return ROWS


def assigned(name, kind):
    """The expression simple_evals.py's main() assigns to a name."""
    for node in ast.walk(MAIN):
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == [name] and isinstance(node.value, kind):
            return node.value
    raise RuntimeError(f"simple_evals.py no longer assigns {name} where the driver reads it")


def built(expression, base_url, key):
    """An expression of simple_evals.py that builds a sampler, evaluated as that file would - each name it uses
    bound as the file imports it - on a route: its samplers make their client as OpenAI(), which reads both variables."""
    os.environ["OPENAI_BASE_URL"], os.environ["OPENAI_API_KEY"] = base_url, key
    names = {n.id for n in ast.walk(expression) if isinstance(n, ast.Name)}
    bound = {alias.asname or alias.name: getattr(upstream(node.module), alias.name)
             for node in MAIN.body if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module
             for alias in node.names if (alias.asname or alias.name) in names}
    return eval(compile(ast.Expression(expression), "simple_evals.py", "eval"), bound)


def row_sampler(setup, model, base_url, key):
    """The sampler simple_evals.py builds for a model's name, as its --model does: that row of its models table.
    The original's model is asked as itself. A model of the run's choice (the model setup, which is told the
    row it runs as) is asked as the row its Asked as option names, when it names one."""
    if setup not in ("original", "model"):
        raise ValueError(f"SimpleQA has no {setup} setup")
    name = os.environ.get("NULLIUS_OPTION_ASKED_AS", "default")
    if setup == "original" and name not in ("default", model):
        raise ValueError(f"{model} is a listed model, asked as itself: leave Asked as at default, or choose Any of your "
                         f"choice (the model setup) to ask a model as {name}")
    table = assigned("models", ast.Dict)
    table = {ast.literal_eval(k): v for k, v in zip(table.keys, table.values)}
    name = model if name == "default" else name
    if name not in table:
        raise ValueError(f"simple_evals.py has no model {name}")
    try:
        return built(table[name], base_url, key)
    except ImportError as e:                         # a row whose sampler needs a package the environment has not
        raise ValueError(f"simple_evals.py asks {name} with a package the driver's environment has not: {e}") from None


def ask(sampler, question):
    """One question, as SimpleQAEval.__call__ asks its sampler: alone, in one user message."""
    return sampler([sampler._pack_message(content=question, role="user")])


class Said(upstream_types.SamplerBase):
    """What was answered, as the sampler SimpleQAEval evaluates: asked the question, it says the answer."""

    def __init__(self, text):
        self.text = text

    def _pack_message(self, role, content):
        return {"role": str(role), "content": content}

    def __call__(self, message_list):
        return upstream_types.SamplerResponse(response_text=self.text, actual_queried_message_list=message_list,
                                              response_metadata={})


class Heard(upstream_types.SamplerBase):
    """The upstream's grading sampler, unchanged, its reply kept: the trial's evidence beside the score."""
    reply = None

    def __init__(self, sampler):
        self.sampler = sampler

    def _pack_message(self, **message):
        return self.sampler._pack_message(**message)

    def __call__(self, message_list):
        self.reply = self.sampler(message_list)
        return self.reply


def graded(examples, base_url, key):
    """SimpleQAEval over these rows, without its constructor (see the docstring), its grader the grading sampler
    simple_evals.py builds: the judge's route sends the run's judge model in the place of the one it names."""
    evaluation = simpleqa.SimpleQAEval.__new__(simpleqa.SimpleQAEval)
    evaluation.examples = examples
    evaluation.grader_model = Heard(built(assigned("grading_sampler", ast.Call), base_url, key))
    return evaluation


GRADES = dict(zip(("is_correct", "is_incorrect", "is_not_attempted"), simpleqa.CHOICE_STRINGS))   # its metrics, its words


def units(dataset, setup=None):
    return {"units": list(rows())}


def describe(dataset=None, **_):
    out = {}
    for unit, row in rows().items():
        about = ast.literal_eval(row["metadata"])      # the row's own tags: {'topic': ..., 'answer_type': ..., 'urls': [...]}
        out[unit] = {"title": " ".join(row["problem"].split()), "text": row["problem"],
                     "categories": {"topic": str(about["topic"]), "answer_type": str(about["answer_type"])}}
    return {"units": out}


def setup(unit, dir, **_):
    return {"prompt": rows()[unit].get("problem", "")}


def answer(unit, dir, setup, model, base_url, key, **_):
    """The original and model setups: one question, asked as SimpleQAEval.__call__ asks its sampler. The answer
    is the reply as that loop hands it to its grader, whose template formats it: a reply with no content, which
    the o-series sampler returns unchecked, reads None there, and is graded as that."""
    reply = ask(row_sampler(setup, model, base_url, key), rows()[unit].get("problem", ""))
    return {"answer": "{}".format(reply.response_text), "model": model}


def score(unit, dir, transcript, answer, judge=None, setup=None, **_):
    if not judge:
        raise ValueError("SimpleQA is graded by a judge model, and none was given")
    row = rows()[unit]
    evaluation = graded([row], judge["base_url"], judge["key"])
    result = evaluation(Said(answer or ""))
    grade = next(word for metric, word in GRADES.items() if result.metrics[metric])
    return {"reward": float(result.score), "passed": bool(result.score),
            "detail": {"grade": grade, "judge": judge["model"], "judge_said": evaluation.grader_model.reply.response_text,
                       "expected": str(row["answer"]), "answer": (answer or "")[-4000:]}}


def oracle(unit, dir):
    return {"answer": str(rows()[unit]["answer"])}


def preflight(participant, model, roles, setup=None, **_):
    """Each role's first request as the upstream's own sampler makes it, on a made-up question, with no
    network: the client's send is cut, so nothing leaves. A setup's model is asked as answer asks it, the judge
    as grade_sample asks it; an agent's own request is not the upstream's, and is left unchecked."""
    import httpx
    from unittest.mock import patch

    class Captured(BaseException):                   # not an Exception: the samplers retry those without end
        def __init__(self, request):
            self.request = {"path": request.url.raw_path.decode(), "body": json.loads(request.content)}

    def send(client, request, **kw):
        raise Captured(request)

    nowhere = ("http://127.0.0.1:9/v1", "nullius-relay")
    asks = {"judge": lambda: graded([], *nowhere).grade_sample(QUESTION, "OK", "OK")}
    if participant == "setup":
        asks["agent"] = lambda: ask(row_sampler(setup, model, *nowhere), QUESTION)
    requests = []
    with patch.object(httpx.Client, "send", send):
        for role in roles:
            if role not in asks:
                continue
            try:
                asks[role]()
            except Captured as captured:
                requests.append(dict(captured.request, role=role))
            else:
                raise RuntimeError(f"{role}: the upstream's sampler returned without a request")
    return {"requests": requests}


HANDLERS = {"units": units, "describe": describe, "setup": setup, "answer": answer, "score": score, "oracle": oracle,
            "preflight": preflight}
for line in sys.stdin:
    if not line.strip():
        continue
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except Exception as e:
        out = {"error": f"{type(e).__name__}: {e}"}
    PROTOCOL.write(json.dumps(out) + "\n")
    PROTOCOL.flush()
