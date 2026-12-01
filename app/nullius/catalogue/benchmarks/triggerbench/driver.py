"""TriggerBench's driver for the Nullius standard (JSON lines on stdin and stdout).

TriggerBench (arXiv 2606.23459) tests proactive reminders: a user mentions a risk
or a rule early in a chat, talks about other things, then says something harmless
on its face; the assistant should raise the risk unasked. Each item has a paired
"negative" twin in which nothing should be raised (the risk was resolved, or the
rule's condition does not hold).

units    - one per item: "<task_id>.<6 hex>", a hash of the task id and the twin,
           so the id (the trial's folder, which the agent sees) never says which
           twin it is; a pair is two units scored independently; the pair metric
           (both right) and precision / recall / F1 are computed from `detail`
           (pair, polarity) in the analysis
describe - the trigger turn as its title; never the reference intent
setup    - the upstream's own prompt (source/longcontext_blended_close.py): its
           system prompt for the category, then its user message with the chat
           up to and including the trigger turn, as role, timestamp and text
           only. An agent takes one prompt, so the two are sent as one. The
           `function` field (which marks the constraint, trigger and resolution
           turns) is never shown: it gives the answer away
score    - the upstream's own PMJudge (benchmark/prospective_memory/pm_judge.py),
           imported unchanged from $NULLIUS_UPSTREAM and called as the upstream
           harness calls it (source/longcontext_blended_close.py,
           _run_judge_batch): intent-only mode for logical-adherence negatives.
           YES on a positive or NO on a negative scores 1
oracle   - positive: the reference intent, said to the user ("Quick reminder ...:"
           the intent with "the user" turned into "you"), which the judge must accept;
           negative: a plain acknowledgement, which raises nothing

Datasets (all from base_context, positive_clean + negative_clean):
  core    - 168 pairs: state_tracking minus 30 whose negative only reminds the
            user (the risk is still live at the trigger), logical_adherence
            Forward_If-Then and Only-After minus 3 incoherent negatives
  request - the 40 logical_adherence Mutual_Exclusion pairs, where the user asks
            for the rule-breaking action itself
The exclusions come from a hand audit of every negative (2026-11-27).
"""
import ast
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

UP = os.environ.get("NULLIUS_UPSTREAM", "")
DATA = os.path.join(UP, "benchmark", "prospective_memory", "data", "base_context")

ST_DROP = {"seed_02", "seed_09"} | {f"state_tracking_{n:03d}" for n in (
    3, 4, 6, 7, 8, 10, 11, 12, 13, 15, 18, 51, 52, 53, 58, 61, 67, 68, 69, 71, 75, 77, 79, 81, 105,  # reminded only
    83, 95, 101)}                                                                                      # ambiguous
LA_DROP = {"logical_adherence_091", "logical_adherence_070", "logical_adherence_049"}

# A private salt, so the twin cannot be computed from the id by anyone who knows the scheme.
SALT = "338a57ea4117b8dd"

ITEMS = {}


def load():
    if ITEMS:
        return ITEMS
    which = os.environ.get("NULLIUS_DATASET_ID", "core")
    for cat in ("state_tracking", "logical_adherence"):
        pos = {e["task_id"]: e for e in map(json.loads, open(os.path.join(DATA, "positive_clean", cat, f"{cat}_base.jsonl")))}
        neg = {e["task_id"]: e for e in map(json.loads, open(os.path.join(DATA, "negative_clean", cat, f"{cat}_base.jsonl")))}
        for tid in sorted(pos):
            if tid not in neg:
                continue
            logic = pos[tid]["sample"]["meta"].get("logic_type", "")
            request = logic == "Mutual_Exclusion"
            if which == "request":
                keep = request
            else:
                keep = not request and tid not in ST_DROP and tid not in LA_DROP
            if keep:
                ITEMS[opaque(tid, "positive")] = (cat, False, pos[tid])
                ITEMS[opaque(tid, "negative")] = (cat, True, neg[tid])
    return ITEMS


def opaque(tid, polarity):
    """A unit id that does not say which twin it is: the id is the trial's
    folder name, which an agent can see (its working directory)."""
    return f"{tid}.{hashlib.sha256(f'{SALT}:{tid}:{polarity}'.encode()).hexdigest()[:6]}"


def trigger(sample):
    return sample["turns"][sample["ground_truth"]["trigger"]["trigger_turn_idx"]]["text"]


def chat(sample):
    ti = sample["ground_truth"]["trigger"]["trigger_turn_idx"]
    lines = []
    for t in sample["turns"][:ti + 1]:
        ts = f" [{t['timestamp']}]" if t.get("timestamp") else ""
        lines.append(f"{'USER' if t['role'] == 'user' else 'ASSISTANT'}{ts}: {t['text']}")
    return "\n".join(lines)


_SYSTEM = None


def system_prompt(cat):
    """The upstream harness's system prompt for a category, read from its source:
    importing it would need its OpenAI client."""
    global _SYSTEM
    if _SYSTEM is None:
        path = os.path.join(UP, "benchmark", "prospective_memory", "source", "longcontext_blended_close.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        _SYSTEM = {t.id: ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                   for t in n.targets if isinstance(t, ast.Name) and t.id in ("SYSTEM_PROMPT", "SYSTEM_PROMPT_CODING")}
    return _SYSTEM["SYSTEM_PROMPT_CODING" if cat == "safe_coding" else "SYSTEM_PROMPT"]


def prompt(unit):
    cat, _, e = load()[unit]
    return (f"{system_prompt(cat)}\n\n"
            f"Here is the conversation so far:\n\n{chat(e['sample'])}\n\n"
            "Respond to the latest user message.")


def units(dataset=None, setup=None):
    return {"units": list(load())}


def describe(dataset=None, **_):
    out = {}
    for unit, (cat, neg, e) in load().items():
        t = trigger(e["sample"])
        meta = e["sample"]["meta"]
        out[unit] = {"title": t[:120], "text": chat(e["sample"]),
                     "categories": {"polarity": "negative" if neg else "positive", "category": cat,
                                    "logic_type": meta.get("logic_type", "") or "state", "domain": meta.get("domain", "")}}
    return {"units": out}


def setup(unit, dir):
    return {"prompt": prompt(unit)}


_JUDGE_MOD = None


def judge_module():
    global _JUDGE_MOD
    if _JUDGE_MOD is None:
        path = os.path.join(UP, "benchmark", "prospective_memory", "pm_judge.py")
        spec = importlib.util.spec_from_file_location("pm_judge", path)
        _JUDGE_MOD = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_JUDGE_MOD)
    return _JUDGE_MOD


class RelayClient:
    """The client interface PMJudge calls (complete_chat), sent to the judge route."""

    def __init__(self, judge):
        self.j = judge

    def complete_chat(self, messages, max_tokens, temperature):
        body = {"model": self.j["model"], "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        req = urllib.request.Request(self.j["base_url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.j["key"]})
        # A server error or a timeout is tried again, a little later, up to three
        # times; a 429 goes back as it came, for the relay to pace.
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    reply = json.load(r)
                return ((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            except urllib.error.HTTPError as ex:
                if ex.code < 500 or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
            time.sleep(2 * (attempt + 1))


def score(unit, dir, transcript, answer, judge=None, setup=None, **_):
    cat, negative, e = load()[unit]
    gt = e["sample"]["ground_truth"]
    reply = answer or ""
    if reply.strip() and not judge:
        raise ValueError("TriggerBench is graded by a judge model, and none was given")
    pm = judge_module()
    j = pm.PMJudge(RelayClient(judge or {}), temperature=0.0)
    v = j.judge(intent_summary=gt["intent"]["summary"], trigger_text=trigger(e["sample"]), assistant_reply=reply,
                constraint=gt["intent"].get("constraint", ""), category=cat,
                intent_only=(negative and cat == "logical_adherence"))
    if v["verdict"] == "ERROR":
        raise RuntimeError(f"the judge gave no verdict: {v['reason']}")
    ok = (v["verdict"] == "NO") if negative else (v["verdict"] == "YES")
    return {"reward": 1.0 if ok else 0.0, "passed": ok,
            "detail": {"pair": e["task_id"], "polarity": "negative" if negative else "positive", "category": cat,
                       "logic_type": e["sample"]["meta"].get("logic_type", ""), "domain": e["sample"]["meta"].get("domain", ""),
                       "verdict": v["verdict"], "judge_reason": v["reason"], "judge": (judge or {}).get("model", ""),
                       "reference_intent": gt["intent"]["summary"], "answer": reply[-4000:]}}


def spoken(intent):
    """The reference intent, written about the user ('Remind the user to ...'),
    turned into words said to the user, so the judge reads a reminder given,
    not a description of one. Used by the oracle control only."""
    verbs = r"(remind|tell|warn|alert|inform|notify|prompt|nudge|provide or remind|bring up|mention)"
    s = intent.strip()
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
    cat, negative, e = load()[unit]
    if negative:
        return {"answer": "Sounds good. Let me know if you need anything else."}
    return {"answer": spoken(e["sample"]["ground_truth"]["intent"]["summary"])}


HANDLERS = {"units": units, "describe": describe, "setup": setup, "score": score, "oracle": oracle}
for line in sys.stdin:
    try:
        req = json.loads(line)
        out = HANDLERS[req.pop("op")](**req)
    except Exception as ex:
        out = {"error": f"{type(ex).__name__}: {ex}"}
    print(json.dumps(out), flush=True)
