"""Kit for agent.history/v1: what a dated history said, asked in a new conversation that keeps it."""
from nullius.standard.protocols.jsonl import serve

UNITS = {
    "h1": {"messages": [{"text": "My sister Lea lives in Lyon.", "date": "2023/05/20 (Sat) 09:12",
                         "reply": "Noted: your sister Lea lives in Lyon."},
                        {"text": "What a sunny day it is.", "date": "2023/05/21 (Sun) 10:03", "reply": "It is lovely."}],
           "question": {"text": "In which city does my sister Lea live? Reply with the city only.", "date": "2023/06/01 (Thu) 08:00"},
           "says": ["Lyon"]},
    "h2": {"messages": [{"text": "We adopted a cat called Miso today.", "date": "2023/03/14 (Tue) 18:40",
                         "reply": "Congratulations on adopting Miso!"},
                        {"text": "I am reading a new book.", "date": "2023/04/02 (Sun) 21:15", "reply": "Enjoy it."}],
           "question": {"text": "On what date did we adopt our cat? Reply with the date only.", "date": "2023/06/01 (Thu) 08:00"},
           "says": ["2023/03/14", "03/14/2023", "14/03/2023", "2023-03-14", "March 14", "14 March", "Mar 14", "14 Mar"]},
}


def units(dataset):
    return {"units": list(UNITS)}


def setup(unit, dir):
    u = UNITS[unit]
    return {"history": {"messages": u["messages"], "question": u["question"]}}


def score(unit, dir, transcript, answer):
    asked = [t for t in transcript if t["role"] == "user"]
    told = sum(1 for t in asked if t.get("history") == "history")
    ok = told == len(UNITS[unit]["messages"]) and asked[-1].get("history") == "question" \
        and any(s.lower() in (answer or "").lower() for s in UNITS[unit]["says"])
    return {"reward": 1.0 if ok else 0.0, "passed": ok, "detail": {"told": told, "said": (answer or "")[:200]}}


serve({"units": units, "setup": setup, "score": score})
