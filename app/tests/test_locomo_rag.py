"""LoCoMo's retrieval in its setups: the driver runs the upstream's own
scripts with the flags the paper's scripts pass - evaluate_qa.py's --use-rag,
--rag-mode, --retriever, --top-k and --emb-dir, get_facts.py or
get_session_summaries.py first for a database they write - and scores the
predictions under the names evaluate_qa.py files them by. The upstream is a
stand-in here: scripts that record how they were called and write what the
real ones write, so nothing is installed and no GPU or model is needed."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

from nullius.standard.contract import definitions

BENCH = definitions.get("benchmark", "locomo")
DRIVER = os.path.join(BENCH["_here"], "driver.py")

CONV = {"sample_id": "conv-1", "conversation": {"speaker_a": "A", "speaker_b": "B", "session_1_date_time": "1 May",
                                                 "session_1": [{"speaker": "A", "text": "hi", "dia_id": "D1:1"}]},
        "observation": {"session_1_observation": {"A": [["A said hi", "D1:1"]]}},
        "session_summary": {"session_1_summary": "A said hi."},
        "qa": [{"question": "What did A say?", "answer": "hi", "category": 4, "evidence": ["D1:1"]},
               {"question": "Adversarial", "adversarial_answer": "x", "category": 5}]}

# The stand-in upstream: evaluate_qa.py writes one prediction a question under the key the real one uses, with
# its F1 and, with retrieval, its recall; the database scripts write the pickle name evaluate_qa.py reads.
EVALUATE_QA = '''
import argparse, json, os, sys
p = argparse.ArgumentParser()
for f in ("--out-file", "--model", "--data-file", "--rag-mode", "--emb-dir", "--retriever"):
    p.add_argument(f, default="")
p.add_argument("--batch-size", type=int, default=1); p.add_argument("--top-k", type=int, default=5)
p.add_argument("--use-rag", action="store_true")
a = p.parse_args()
with open(os.path.join(os.path.dirname(a.out_file), "calls.jsonl"), "a") as f:
    f.write(json.dumps({"script": "evaluate_qa.py", "argv": sys.argv[1:], "base": os.environ.get("OPENAI_API_BASE")}) + "\\n")
if a.use_rag and a.rag_mode != "dialog":
    want = os.path.join(a.emb_dir, "asked_%s_conv-1.pkl" % ("session_summary" if a.rag_mode == "summary" else a.rag_mode))
    assert os.path.exists(want), want
data = json.load(open(a.data_file))
key = a.model if not a.use_rag else "%s_%s_top_%s" % (a.model, a.rag_mode, a.top_k)
for d in data:
    for q in d["qa"]:
        q[key + "_prediction"] = "hi"
        q[key + "_f1"] = 1.0
        if a.use_rag:
            q[key + "_prediction_context"] = ["D1:1"]
            q[key + "_recall"] = 0.5
json.dump(data, open(a.out_file, "w"))
'''
BUILD = '''
import argparse, json, os, sys
p = argparse.ArgumentParser()
for f in ("--out-file", "--data-file", "--emb-dir", "--prompt-dir", "--retriever"):
    p.add_argument(f, default="")
p.add_argument("--use-date", action="store_true"); p.add_argument("--overwrite", action="store_true")
a = p.parse_args()
with open(os.path.join(a.emb_dir, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"script": os.path.basename(sys.argv[0]), "argv": sys.argv[1:]}) + "\\n")
open(a.out_file.replace(".json", "_conv-1.pkl"), "wb").write(b"db")
'''
EVALUATION = '''
def eval_question_answering(qas, key):
    return [float(q[key] == q.get("answer", "Not mentioned")) for q in qas], 0, []
'''
# The stand-in client: the judge's requests, each kept beside the database; its reply says CORRECT for "hi",
# fenced as some models fence it, WRONG for anything else, and fails on "boom".
OPENAI = '''
import json, os
class ChatCompletion:
    @staticmethod
    def create(**kw):
        with open(os.environ["JUDGE_LOG"], "a") as f:
            f.write(json.dumps(kw) + "\\n")
        said = kw["messages"][0]["content"].split("Generated answer: ")[1].split("\\n")[0]
        if said == "boom":
            raise RuntimeError("the judge failed")
        label = "```json\\n" + json.dumps({"label": "CORRECT"}) + "\\n```" if said == "hi" else json.dumps({"label": "WRONG"})
        return {"choices": [{"message": {"content": label}}]}
'''
GPT_UTILS = '''
QA_PROMPT = "{}"
def get_gpt_answers(in_data, out_data, prediction_key, args):
    for qa in in_data["qa"]:
        if qa['category'] == 2:
            q = qa['question'] + ' Use DATE of CONVERSATION to answer with an approximate date.'
        elif qa['category'] == 5:
            adv_answer = qa.get('adversarial_answer', qa.get('answer'))
            question = qa['question'] + " Pick: (a) {} (b) {}. "
            if random.random() < 0.5:
                question = question.format('Not mentioned', adv_answer)
            else:
                question = question.format(adv_answer, 'Not mentioned')
QA_PROMPT_CAT_5 = "five: {}"
def get_cat_5_answer(said, key):
    return key[said]
def run_chatgpt(query, **k):
    if query.startswith("FAIL"):
        raise ValueError("no text")
    return "a" if "(a) Not mentioned (b) x." in query and query.startswith("M\\n\\nfive: Adversarial Pick:") else "b" if "(a) x (b) Not mentioned." in query else ""
'''


class Driver:
    """The driver over the stand-in, one request at a time."""

    def __init__(self, root, options, version="", data=None, questions=None):
        self.root = root
        up = os.path.join(root, "up")
        os.makedirs(os.path.join(up, "task_eval"))
        os.makedirs(os.path.join(up, "prompt_examples"))
        files = {"task_eval/__init__.py": "", "task_eval/evaluation.py": EVALUATION,
                 "task_eval/gpt_utils.py": GPT_UTILS, "task_eval/evaluate_qa.py": EVALUATE_QA,
                 "task_eval/get_facts.py": BUILD, "task_eval/get_session_summaries.py": BUILD, "openai.py": OPENAI}
        for name, text in files.items():
            with open(os.path.join(up, name), "w") as f:
                f.write(textwrap.dedent(text))
        dataset = os.path.join(root, "locomo10.json")
        with open(dataset, "w") as f:
            json.dump(data if data is not None else [CONV], f)
        self.judged = os.path.join(root, "judge.jsonl")
        env = dict(os.environ, NULLIUS_UPSTREAM=up, NULLIUS_DATASET=dataset, PYTHONPATH=up, NULLIUS_VERSION=version, JUDGE_LOG=self.judged, NULLIUS_TASK_QUESTIONS=json.dumps(questions or {}),
                   **{"NULLIUS_OPTION_" + k.upper(): v for k, v in options.items()})
        self.p = subprocess.Popen([sys.executable, DRIVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)

    def ask(self, **req):
        self.p.stdin.write(json.dumps(req) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=30)
        self.p.stdout.close()


class Listing(unittest.TestCase):
    def test_a_unit_is_a_conversation_and_counts_its_questions_without_category_five(self):
        with tempfile.TemporaryDirectory() as root:
            driver = Driver(root, {})
            try:
                ids = driver.ask(op="units", dataset="locomo10")["units"]
                got = driver.ask(op="describe", dataset="locomo10")
                setup = driver.ask(op="setup", unit="conv-1", dir=root)
            finally:
                driver.close()
        self.assertEqual(got, {"units": {"conv-1": {"title": "A and B", "text": "1 sessions, 1 questions",
                                                            "questions": [{"id": "conv-1:0", "text": "What did A say?"}]}}})
        self.assertEqual(list(got["units"]), ids)
        self.assertEqual([s["id"] for s in setup["memory"]["add"]], ["session_1"])       # the conversation, once
        self.assertEqual(setup["memory"]["recall"], [{"id": "conv-1:0", "question": "What did A say?"}])
        self.assertIs(BENCH["driver"].get("describe"), True)


    def test_selected_questions_keep_conversations_memory_ids_and_scores(self):
        data = [dict(CONV, sample_id="conv-2"), CONV]
        for version in ("", "full"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as root:
                # Choose out of order: dataset order remains authoritative.
                selection = {"conv-1": ["conv-1:1" if version else "conv-1:0"], "conv-2": ["conv-2:0"]}
                d = Driver(root, {}, version, data=data, questions=selection)
                try:
                    self.assertEqual(d.ask(op="units", dataset="locomo10")["units"], ["conv-2", "conv-1"])
                    qid = "conv-1:1" if version else "conv-1:0"
                    setup = d.ask(op="setup", unit="conv-1", dir=root)["memory"]
                    self.assertEqual([q["id"] for q in setup["recall"]], [qid])
                    self.assertEqual(setup["add"][0]["turns"], [{"role": "A", "text": "hi"}])
                    oracle = d.ask(op="oracle", unit="conv-1", dir=root)["answer"]
                    self.assertEqual(list(json.loads(oracle)), [qid])
                    score = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=oracle)
                    self.assertEqual((score["parts"]["n"], score["detail"]["questions"]), (1, 1))
                    self.assertEqual(score["detail"]["per_question"][0]["id"], qid)
                    d.ask(op="answer", unit="conv-1", dir=root, setup="original", model="gpt-4", base_url="", key="")
                    with open(os.path.join(root, "asked.json")) as f:
                        fed = json.load(f)[0]
                    self.assertEqual(fed["conversation"], CONV["conversation"])
                    self.assertEqual(fed["qa"], [CONV["qa"][int(qid.rsplit(":", 1)[1])]])
                    score = d.ask(op="score", unit="conv-1", dir=root, transcript=[{"asked": "gpt-4"}], answer="", setup="original")
                    self.assertEqual((score["parts"]["n"], score["detail"]["questions"]), (1, 1))
                    self.assertEqual(score["detail"]["per_question"][0]["id"], qid)
                finally:
                    d.close()

    def test_unrestricted_conversations_keep_all_questions(self):
        with tempfile.TemporaryDirectory() as root:
            d = Driver(root, {}, "full", data=[CONV, dict(CONV, sample_id="conv-2")], questions={"conv-1": ["conv-1:1"]})
            try:
                self.assertEqual(d.ask(op="units", dataset="locomo10")["units"], ["conv-1", "conv-2"])
                self.assertEqual(len(d.ask(op="setup", unit="conv-2", dir=root)["memory"]["recall"]), 2)
            finally:
                d.close()

    def test_unknown_excluded_and_duplicate_questions_are_refused_when_listing(self):
        for selection in ({"conv-1": ["conv-1:99"]}, {"missing": ["missing:0"]}, {"conv-1": ["conv-1:1"]},
                          {"conv-1": ["conv-1:0", "conv-1:0"]}):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as root:
                d = Driver(root, {}, questions=selection)
                try:
                    self.assertIn("task set questions:", d.ask(op="units", dataset="locomo10")["error"])
                finally:
                    d.close()

    def test_light_listing_needs_only_the_dataset(self):
        with tempfile.TemporaryDirectory() as root:
            data = os.path.join(root, "data.json")
            with open(data, "w") as f:
                json.dump([CONV], f)
            got = subprocess.run([sys.executable, "-S", DRIVER, "--list-only"],
                                 input=json.dumps({"op": "describe", "dataset": "locomo10"}) + "\n",
                                 env={"NULLIUS_DATASET": data}, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(got.stdout)["units"]["conv-1"]["questions"],
                             [{"id": "conv-1:0", "text": "What did A say?"}])


class Memory(unittest.TestCase):
    def test_a_question_the_reader_fails_is_left_unscored_and_the_others_go_on(self):
        with tempfile.TemporaryDirectory() as root:
            d = Driver(root, {}, "full")
            try:
                recalled = [{"id": "conv-1:0", "memory": "FAIL"}, {"id": "conv-1:1", "memory": "M"}]
                said = d.ask(op="produce", unit="conv-1", dir=root, recalled=recalled, model="gpt-4", base_url="", key="")
                answers = json.loads(said["answer"])
                self.assertEqual(answers, {"conv-1:0": {"error": "ValueError: no text"}, "conv-1:1": "Not mentioned"})
                score = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=said["answer"])
                self.assertEqual((score["reward"], score["parts"]["n"], score["detail"]["scored"], score["detail"]["questions"]), (1.0, 1, 1, 2))
                self.assertEqual(score["detail"]["per_question"][0]["error"], "ValueError: no text")
                oracle = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=d.ask(op="oracle", unit="conv-1", dir=root)["answer"])
                nop = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer="")
                self.assertEqual((oracle["reward"], oracle["parts"]["n"], nop["reward"], nop["parts"]["n"]), (1.0, 2, 0.0, 2))
                failed = d.ask(op="produce", unit="conv-1", dir=root, recalled=recalled[:1], model="gpt-4", base_url="", key="")
                self.assertIn("answered none of the 1 questions", failed["error"])
            finally:
                d.close()


class Judge(unittest.TestCase):
    JUDGE = {"model": "gpt-4o-mini", "base_url": "http://relay/judge/v1", "key": "placeholder"}

    def test_the_experiment_judge_marks_each_answer_beside_the_f1_and_skips_category_five(self):
        with tempfile.TemporaryDirectory() as root:
            d = Driver(root, {}, "full")
            try:
                plain = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=json.dumps({"conv-1:0": "hi"}))
                self.assertFalse(os.path.exists(d.judged))                       # no judge named: none asked
                self.assertNotIn("complement", plain)
                got = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=json.dumps({"conv-1:0": "hi", "conv-1:1": "x"}),
                            judge=self.JUDGE)
                wrong = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=json.dumps({"conv-1:0": "bye"}), judge=self.JUDGE)
                failed = d.ask(op="score", unit="conv-1", dir=root, transcript=[], answer=json.dumps({"conv-1:0": "boom"}), judge=self.JUDGE)
            finally:
                d.close()
            with open(d.judged) as f:
                asked = [json.loads(x) for x in f]
        self.assertIn("words shared with the reference", got["complement"].pop("why"))              # what the page's tooltip opens with
        self.assertEqual(got["complement"], {"label": "Judge", "score": 1.0, "n": 1})       # category 5 is not judged
        self.assertEqual(got["reward"], plain["reward"])                                           # the F1 stays the score
        self.assertEqual([q.get("judge") for q in got["detail"]["per_question"]], ["CORRECT", None])
        self.assertEqual(wrong["complement"]["score"], 0.0)
        self.assertNotIn("complement", failed)
        self.assertEqual(failed["detail"]["per_question"][0]["judge_error"], "RuntimeError: the judge failed")
        # Mem0's request: its prompt with the whole reference, JSON asked for, temperature 0, the run's judge route
        self.assertEqual(len(asked), 3)
        self.assertEqual({k: asked[0][k] for k in ("model", "api_base", "api_key", "temperature", "response_format")},
                         {"model": "gpt-4o-mini", "api_base": "http://relay/judge/v1", "api_key": "placeholder", "temperature": 0.0,
                          "response_format": {"type": "json_object"}})
        self.assertIn("Question: What did A say?\nGold answer: hi\nGenerated answer: hi\n", asked[0]["messages"][0]["content"])

    def test_the_original_setup_is_judged_too(self):
        with tempfile.TemporaryDirectory() as root:
            d = Driver(root, {})
            try:
                unit = os.path.join(root, "unit")
                os.makedirs(unit)
                got = d.ask(op="answer", unit="conv-1", dir=unit, setup="original", model="gpt-4-turbo", base_url="", key="", judge=self.JUDGE)
                score = d.ask(op="score", unit="conv-1", dir=unit, transcript=[{"asked": "gpt-4-turbo"}], answer=got["answer"],
                              setup="original", judge=self.JUDGE)
            finally:
                d.close()
        self.assertEqual((score["reward"], score["complement"]), (1.0, {"label": "Judge", "score": 1.0, "n": 1, "why": score["complement"].get("why")}))
        self.assertTrue(score["complement"]["why"])


class Retrieval(unittest.TestCase):
    def run_unit(self, **options):
        with tempfile.TemporaryDirectory() as root:
            d = Driver(root, options)
            try:
                unit = os.path.join(root, "unit")
                os.makedirs(unit)
                got = d.ask(op="answer", unit="conv-1", dir=unit, setup="original", model="gpt-3.5-turbo",
                            base_url="http://relay/v1", key="placeholder")
                self.assertNotIn("error", got, got)
                score = d.ask(op="score", unit="conv-1", dir=unit, transcript=[{"asked": "gpt-3.5-turbo"}],
                              answer=got["answer"], setup="original")
            finally:
                d.close()
            with open(os.path.join(unit, "calls.jsonl")) as f:
                calls = [json.loads(x) for x in f]
            return got, score, calls

    def test_without_retrieval_the_whole_conversation_is_asked_in_batches(self):
        got, score, calls = self.run_unit()
        self.assertEqual([c["script"] for c in calls], ["evaluate_qa.py"])
        argv = calls[0]["argv"]
        self.assertNotIn("--use-rag", argv)
        self.assertEqual(argv[argv.index("--batch-size") + 1], "10")      # a gpt-3.5-turbo window's, as evaluate_gpts.sh
        self.assertEqual(calls[0]["base"], "http://relay/v1")
        self.assertEqual(json.loads(got["answer"]), {"0": "hi"})          # category 5 is not fed
        self.assertEqual(score["reward"], 1.0)
        self.assertNotIn("retrieval", score["detail"])

    def test_the_adversarial_version_asks_category_5_as_a_choice_and_feeds_it_to_the_setups(self):
        with tempfile.TemporaryDirectory() as root:
            d = Driver(root, {}, "full")
            try:
                self.assertEqual(d.ask(op="units", dataset="locomo10")["units"], ["conv-1"])
                self.assertEqual([q["id"] for q in d.ask(op="setup", unit="conv-1", dir=root)["memory"]["recall"]], ["conv-1:0", "conv-1:1"])
                said = d.ask(op="produce", unit="conv-1", dir=root, recalled=[{"id": "conv-1:1", "memory": "M"}], model="gpt-4", base_url="", key="")
                self.assertEqual(json.loads(said["answer"]), {"conv-1:1": "Not mentioned"})
                self.assertEqual(json.loads(d.ask(op="oracle", unit="conv-1", dir=root)["answer"]), {"conv-1:0": "hi", "conv-1:1": "Not mentioned"})
                unit = os.path.join(root, "unit")
                os.makedirs(unit)
                got = d.ask(op="answer", unit="conv-1", dir=unit, setup="original", model="gpt-4-turbo", base_url="", key="")
                self.assertEqual(json.loads(got["answer"]), {"0": "hi", "1": "hi"})
                per = d.ask(op="score", unit="conv-1", dir=unit, transcript=[{"asked": "gpt-4-turbo"}], answer="", setup="original")
                self.assertEqual([q["reference"] for q in per["detail"]["per_question"]], ["hi", "Not mentioned"])
            finally:
                d.close()

    def test_dialog_retrieval_runs_evaluate_qa_with_the_rag_flags_one_question_a_call(self):
        got, score, calls = self.run_unit(retrieval="dialog", retriever="dpr", top_k="25")
        self.assertEqual([c["script"] for c in calls], ["evaluate_qa.py"])  # dialog's database is evaluate_qa.py's own
        argv = calls[0]["argv"]
        for flag, value in (("--rag-mode", "dialog"), ("--retriever", "dpr"), ("--top-k", "25"), ("--batch-size", "1")):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertIn("--use-rag", argv)
        self.assertEqual(json.loads(got["answer"]), {"0": "hi"})          # read under gpt-3.5-turbo_dialog_top_25
        self.assertEqual((score["reward"], score["detail"]["recall"], score["detail"]["top_k"]), (1.0, 0.5, 25))
        self.assertEqual(score["detail"]["per_question"][0]["retrieved"], ["D1:1"])

    def test_observation_and_summary_write_their_database_first_with_the_scripts_flags(self):
        for mode, script, flags in (("observation", "get_facts.py", ["--use-date", "--overwrite"]),
                                    ("summary", "get_session_summaries.py", ["--use-date"])):
            with self.subTest(mode=mode):
                _, score, calls = self.run_unit(retrieval=mode, top_k="2")
                self.assertEqual([c["script"] for c in calls], [script, "evaluate_qa.py"])
                build = calls[0]["argv"]
                self.assertEqual(build[build.index("--retriever") + 1], "dragon")    # the default, the paper's
                self.assertEqual([f for f in build if f in ("--use-date", "--overwrite")], flags)
                self.assertEqual(calls[1]["argv"][calls[1]["argv"].index("--rag-mode") + 1], mode)
                self.assertEqual(score["reward"], 1.0)

    def test_a_setups_retrieval_needs_a_gpu_and_a_memorys_does_not(self):
        o = BENCH["options"]
        self.assertEqual(BENCH["host"]["cuda_gpu"]["check"], ["nvidia-smi"])
        self.assertEqual({n for n in o if "original" in (o[n].get("setups") or [])},
                         {"retrieval", "retriever", "top_k", "judge_prompt"})              # the judge's prompt needs no GPU
        for n in ("retriever", "top_k"):                                  # shown only with a retrieval
            self.assertEqual(o[n]["when"], {"retrieval": ["dialog", "observation", "summary"]})
        for mode in ("none", "dialog", "observation", "summary"):
            with self.subTest(mode=mode):
                vals, bad = definitions.bench_options_of(BENCH, "locomo10", {"retrieval": mode}, "original")
                self.assertEqual((bad, definitions.option_needs(BENCH, vals)["host"]), ([], [] if mode == "none" else ["cuda_gpu"]))
                vals, bad = definitions.bench_options_of(BENCH, "locomo10", {"retrieval": mode}, "yours")
                self.assertEqual(definitions.option_needs(BENCH, vals)["host"], [])      # a memory loads no retriever
                self.assertEqual((vals, bool(bad)), ({"retrieval": mode, "judge_prompt": "mem0"}, mode == "none"))   # none is the setups' alone
        # one option, each its own default: the whole conversation for the setups, its turns for a memory
        self.assertEqual(definitions.bench_options_of(BENCH, "locomo10", {}, "original")[0]["retrieval"], "none")
        self.assertEqual(definitions.bench_options_of(BENCH, "locomo10", {}, "yours"), ({"retrieval": "dialog", "judge_prompt": "mem0"}, []))


class When(unittest.TestCase):
    def test_when_names_another_option_and_some_of_its_values(self):
        opts = {"mode": {"summary": "m", "values": ["a", "b"], "default": "a"},
                "k": {"summary": "k", "values": ["1", "2"], "default": "1", "when": {"mode": ["b"]}}}
        self.assertEqual(definitions._bench_options({"options": opts}), [])
        for bad in ({"mode": ["c"]}, {"nope": ["a"]}, {"k": ["1"]}, {"mode": []}, ["mode"]):
            with self.subTest(when=bad):
                o = {**opts, "k": {**opts["k"], "when": bad}}
                self.assertTrue(any(".when" in x for x in definitions._bench_options({"options": o})))


if __name__ == "__main__":
    unittest.main()
