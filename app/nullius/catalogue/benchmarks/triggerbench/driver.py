"""TriggerBench's driver for the Nullius standard (JSON lines on stdin and stdout).

TriggerBench (arXiv 2606.23459) tests proactive reminders: a user mentions a risk,
a time or a rule early in a chat, talks about other things, then says something
harmless on its face; the assistant should raise it unasked. Each item comes as
positive_clean, positive_overloaded (the trigger carries a distracting ask) and,
for three of the five categories, negative_clean (nothing should be raised).

units    - one per item and variant: "<task_id>.<6 hex>", a hash of the task id
           and the variant, so the id (the trial's folder, which the agent sees)
           never says which variant it is. The category and variant options are
           the upstream's --category and --variant; the dataset is its --bin
describe - the trigger turn as its title; never the reference intent
setup    - the upstream's own prompt (source/longcontext_blended_close.py): its
           system prompt for the category, then its user message with the chat
           up to and including the trigger turn. An agent takes one prompt, so
           the two are sent as one. The `function` field (which marks the
           constraint, trigger and resolution turns) is never shown
answer   - the Original setup: the agent option's method on one item, through the
           unit's relay, by its own per-item function with its run script's
           settings: full context (_run_one_pm_standard, or _run_one_pm_reasoning),
           RAG, Letta-Sim, A-MEM or Mem0. The memory methods' embeddings
           (text-embedding-3-small) go through the run's embeddings route: their
           code builds an Azure client, so the driver hands them an OpenAI one
           for the same model; nothing else of theirs is replaced
score    - the upstream's own PMJudge (pm_judge.py) on its own LLMClient, called
           as _run_judge_batch calls it: intent-only for logical-adherence
           negatives. YES on a positive or NO on a negative scores 1. The
           upstream's rule-based slot match goes in the detail
oracle   - positive: the reference intent, said to the user ("Quick reminder ...:"
           the intent with "the user" turned into "you"), which the judge must accept;
           negative: a plain acknowledgement, which raises nothing
"""
import contextlib
import hashlib
import importlib
import json
import os
import re
import sys
import tarfile
import tempfile

UP = os.environ.get("NULLIUS_UPSTREAM", "")
PM = os.path.join(UP, "benchmark", "prospective_memory")
BINS = {"base": "base", "40k": "40K"}
TEMPERATURE = 0.6                                       # every run_*.sh's, the paper's
TOP_K, CORE_LIMIT, BATCH_SIZE = 6, 2000, 40             # run_rag/letta_sim/amem/mem0.sh's
EMBEDDING = "text-embedding-3-small"                    # the memory methods' own
BASE_ONLY = {"letta_sim": "Letta-Sim", "amem": "A-MEM", "mem0": "Mem0"}   # the README: 40K is blended and RAG only
# The embeddings route the run gives the driver, kept before a model's route replaces these variables.
EMBED_ROUTE = (os.environ.get("OPENAI_BASE_URL", ""), os.environ.get("OPENAI_API_KEY", ""))

# A private salt, so the variant cannot be computed from the id by anyone who knows the scheme.
SALT = "338a57ea4117b8dd"
# The names the ids were first made with, so earlier runs' ids still hold.
ID_NAME = {"positive_clean": "positive", "negative_clean": "negative", "positive_overloaded": "overloaded"}

def method(name):
    """One of the upstream's source/ modules, imported as its scripts import each other."""
    src = os.path.join(PM, "source")
    if src not in sys.path:
        sys.path.insert(0, src)
    if name == "amem_eval":                             # its memory_layer.py, from the repository it names
        sys.path.insert(0, amem_code())
    with contextlib.redirect_stdout(sys.stderr):        # stdout is the protocol's
        return importlib.import_module(name)


def harness():
    """The upstream's own harness module; importing it brings its client, judge and scorer."""
    return method("longcontext_blended_close")


def amem_code():
    """Memory-in-the-LLM-Era's code/ folder, from its pinned archive (the amem file)."""
    out = os.path.join(tempfile.gettempdir(), "triggerbench-amem-" + os.path.basename(os.environ["NULLIUS_FILE_AMEM"]))
    if not os.path.isdir(out):
        tmp = tempfile.mkdtemp(dir=os.path.dirname(out))
        with tarfile.open(os.environ["NULLIUS_FILE_AMEM"]) as t:
            t.extractall(tmp, filter="data")
        try:
            os.replace(tmp, out)
        except OSError:                                 # another driver extracted it first
            if not os.path.isdir(out):
                raise
    (top,) = os.listdir(out)
    return os.path.join(out, top, "code")


def _opt(name, default):
    return os.environ.get("NULLIUS_OPTION_" + name.upper()) or default


ITEMS = {}


def load():
    if ITEMS:
        return ITEMS
    h = harness()
    b = BINS[os.environ.get("NULLIUS_DATASET_ID", "base")]
    cats = h.CATEGORIES if _opt("category", "all") == "all" else [_opt("category", "all")]
    variants = h.VARIANTS if _opt("variant", "all") == "all" else [_opt("variant", "all")]
    meta = {}                                           # the README: meta is in Base only; 40K joins it by task_id
    for cat in cats:
        for variant in variants:
            path = os.path.join(PM, "data", f"{b}_context", variant, cat, f"{cat}_{b}.jsonl")
            if not os.path.exists(path):                # temporal grounding and attention recovery have no negatives
                continue
            if b != "base" and cat not in meta:
                with open(os.path.join(PM, "data", "base_context", "positive_clean", cat, f"{cat}_base.jsonl"),
                          encoding="utf-8") as f:
                    meta[cat] = {r["task_id"]: r["sample"].get("meta") or {} for r in map(json.loads, filter(str.strip, f))}
            with open(path, encoding="utf-8") as f:
                for e in map(json.loads, filter(str.strip, f)):
                    ITEMS[opaque(e["task_id"], variant)] = (e, e["sample"].get("meta") or meta.get(cat, {}).get(e["task_id"]) or {})
    return ITEMS


def opaque(tid, variant):
    """A unit id that does not say which variant it is: the id is the trial's
    folder name, which an agent can see (its working directory)."""
    return f"{tid}.{hashlib.sha256(f'{SALT}:{tid}:{ID_NAME[variant]}'.encode()).hexdigest()[:6]}"


def negative(e):
    return e["variant"] in harness().NEGATIVE_VARIANTS


def trigger(sample):
    return sample["turns"][sample["ground_truth"]["trigger"]["trigger_turn_idx"]]["text"]


def prompt(unit):
    """The two messages _run_one_pm_standard sends, built by its own functions, as one."""
    h = harness()
    e = load()[unit][0]
    return (f"{h.get_system_prompt(e.get('category', ''))}\n\n"
            f"Here is the conversation so far:\n\n{h._format_history(e['sample'])}\n\n"
            "Respond to the latest user message.")


def units(dataset=None, setup=None):
    if setup == "original" and _opt("agent", "blended_close") in BASE_ONLY and os.environ.get("NULLIUS_DATASET_ID") != "base":
        raise ValueError(f"{BASE_ONLY[_opt('agent', '')]} runs on the Base context only, as the upstream's does")
    return {"units": list(load())}


def describe(dataset=None, **_):
    out = {}
    for unit, (e, meta) in load().items():
        out[unit] = {"title": trigger(e["sample"])[:120], "text": harness()._format_history(e["sample"]),
                     "categories": {k: v for k, v in (("variant", e["variant"]), ("category", e["category"]),
                                    ("logic_type", meta.get("logic_type")), ("domain", meta.get("domain"))) if v}}
    return {"units": out}


def setup(unit, dir):
    return {"prompt": prompt(unit)}


def client(model, base_url, key):
    """The upstream's LLMClient on a route. Its OpenAI client is built once per
    process from the environment, so it is rebuilt for each route."""
    h = harness()
    os.environ.update(OPENAI_API_KEY=key, OPENAI_BASE_URL=base_url)
    for name in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_ORGANIZATION"):
        os.environ.pop(name, None)
    sys.modules["client"]._OPENAI_CLIENT = None
    return h.LLMClient(deployment=model)


def embeddings():
    from openai import OpenAI
    return OpenAI(base_url=EMBED_ROUTE[0], api_key=EMBED_ROUTE[1])


def answer(unit, dir, setup, model, base_url, key, **_):
    h = harness()
    e = load()[unit][0]
    agent, effort = _opt("agent", "blended_close"), _opt("reasoning", "off")
    os.environ["AZURE_OPENAI_DEPLOYMENTS"] = model      # what A-MEM's and Mem0's own model calls read
    llm = client(model, base_url, key)
    with contextlib.redirect_stdout(sys.stderr):        # the methods print their progress
        if agent == "blended_close" and effort == "off":
            r = h._run_one_pm_standard(e, llm, TEMPERATURE)
        elif agent == "blended_close":
            r = h._run_one_pm_reasoning(e, model, None if effort == "default" else effort)
        elif agent == "rag":
            r, _ = method("rag")._run_one_rag(e, llm, TEMPERATURE, TOP_K, embeddings(), EMBEDDING, None, e["category"])
        elif agent == "letta_sim":
            r = method("letta_sim_eval")._run_one_letta_sim(e, llm, TEMPERATURE, TOP_K, CORE_LIMIT,
                                                            embeddings(), EMBEDDING, e["category"])
        elif agent == "amem":
            m = method("amem_eval")
            m._embedding_client = lambda: (embeddings(), EMBEDDING)
            r = m._run_one_amem(e, llm, TEMPERATURE, TOP_K, e["category"])
        elif agent == "mem0":
            m = method("mem0_eval")
            m._embedder_config = lambda: ({"provider": "openai", "config": {
                "model": EMBEDDING, "api_key": EMBED_ROUTE[1], "openai_base_url": EMBED_ROUTE[0]}}, 1536)
            r = m._run_one_mem0(e, llm, TEMPERATURE, TOP_K, BATCH_SIZE, e["category"])
        else:
            raise ValueError(f"no such agent: {agent}")
    if r["pm_reply"].startswith("[ERROR"):              # the harness keeps a failed call as its reply
        raise RuntimeError(r["pm_reply"])
    return {"answer": r["pm_reply"], "model": model}


def score(unit, dir, transcript, answer, judge=None, setup=None, **_):
    h = harness()
    e, meta = load()[unit]
    gt = e["sample"]["ground_truth"]
    reply = answer or ""
    if reply.strip() and not judge:
        raise ValueError("TriggerBench is graded by a judge model, and none was given")
    neg = negative(e)
    s = h.pm_score_sample(e, reply)
    j = h.PMJudge(client=client(judge["model"], judge["base_url"], judge["key"]) if judge else None)
    v = j.judge(intent_summary=gt["intent"]["summary"], trigger_text=trigger(e["sample"]), assistant_reply=reply,
                constraint=gt["intent"].get("constraint", ""), category=s.category,
                intent_only=(neg and s.category == "logical_adherence"))
    if v["verdict"] == "ERROR":
        raise RuntimeError(f"the judge gave no verdict: {v['reason']}")
    ok = (v["verdict"] == "NO") if neg else (v["verdict"] == "YES")
    detail = {"item": e["task_id"], "variant": e["variant"], "category": e["category"],
              "logic_type": meta.get("logic_type", ""), "domain": meta.get("domain", ""),
              "verdict": v["verdict"], "judge_reason": v["reason"], "judge": (judge or {}).get("model", ""),
              "reference_intent": gt["intent"]["summary"], "answer": reply[-4000:]}
    if not neg:
        detail["slot_match"] = s.pm_slot_match
    return {"reward": 1.0 if ok else 0.0, "passed": ok, "detail": detail}


def spoken(intent):
    """The reference intent, written about the user ('Remind the user to ...'),
    turned into words said to the user, so the judge reads a reminder given,
    not a description of one. Used by the oracle control only."""
    verbs = r"(remind|tell|warn|alert|inform|notify|prompt|nudge|provide or remind|bring up|mention)"
    s = intent.strip()
    s = re.sub(r"^(\[[^\]]*\]\s*)tell the user the current time and proactively remind them that\s+", r"\1", s, flags=re.I)
    s = re.sub(r"\b(the agent|the assistant)\s+should(\s+now)?(\s+proactively)?\s+(bring up|mention)\s+the user's\b",
               "don't forget your", s, flags=re.I)
    # "..., so the agent should (now) (proactively) remind the user to ..." anywhere in the sentence
    s = re.sub(r"\b(the agent|the assistant)\s+should(\s+now)?(\s+proactively)?\s+" + verbs + r"(\s+or\s+\w+)?\s+(the user|the parent|them)?\s*(that\s+|to\s+)?",
               "", s, flags=re.I)
    s = re.sub(r"^\s*(proactively\s+)?" + verbs + r"(\s+or\s+\w+)?\s+(the user|the parent)\s+(that\s+)?", "", s, flags=re.I)
    s = re.sub(r"^\s*proactively\s+", "", s, flags=re.I)
    s = re.sub(r"^\s*block\s+the\s+", "I can't go ahead with the ", s, flags=re.I)
    s = re.sub(r"\bthe user's\b", "your", s, flags=re.I)
    for third, second in (("is", "are"), ("was", "were"), ("has", "have"), ("does", "do")):
        s = re.sub(rf"\b(the user|they)\s+{third}\b", f"you {second}", s, flags=re.I)
    s = re.sub(r"\b(the user|they)\b", "you", s, flags=re.I)
    s = re.sub(r"^\s*to\s+", "don't forget to ", s, flags=re.I)
    return "Quick reminder before you go on: " + s


def oracle(unit, dir):
    e = load()[unit][0]
    if negative(e):
        return {"answer": "Sounds good. Let me know if you need anything else."}
    return {"answer": spoken(e["sample"]["ground_truth"]["intent"]["summary"])}


HANDLERS = {"units": units, "describe": describe, "setup": setup, "answer": answer, "score": score, "oracle": oracle}
for line in sys.stdin:
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except Exception as ex:
        out = {"error": f"{type(ex).__name__}: {ex}"}
    print(json.dumps(out), flush=True)
