#!/usr/bin/env python3
"""Compare arms of memory-usecases runs: two scores, repeats, flips and bootstrap intervals.

    python3 report.py --arm ON JOB [JOB ...] --arm OFF JOB [JOB ...] [--translations FILE [--translate]] [--json]

Each ``--arm`` names an arm and its Nullius job folders; every job, and every ``rN`` attempt inside one, is a repeat
(a job that re-runs crashed units adds repeats of those units only).

Every trial falls in one of four kinds:

- ``scored``: the grader gave 1 / 0.5 / 0.
- ``agent``: not testable because the agent answered a control step and its answer showed the memory did not do what
  the unit builds on (no recall across chats, a forget that did not happen). Grader result ``cause: agent``.
- ``harness``: not testable because the run went wrong (no opener reply, a joined chat, an empty reply, a card, a turn
  that did not complete, or a step that never ran). Nothing is known of the memory.
- ``crash``: the agent process failed (no grader result).

Two scores per arm, both the mean over units of each unit's mean over its repeats:

- **grader score**: ``scored`` trials only, as Nullius reports it.
- **memory score**: ``scored`` trials, plus ``agent`` trials counted as 0. ``harness`` and ``crash`` stay out.

With ``--translations FILE``, a code-graded trial with a reply in Chinese is graded again with the English text the file
gives (``{"<job>/<trial>": {"<n>": "English"}}``, ``n`` the 0-based index among the trial's agent replies, the opener's
reply being 0). ``--translate`` fills the file's missing entries through OpenRouter (``OPENROUTER_API_KEY``; a paid call
of a few tokens per reply) before grading. Judged trials are left out: the judge reads the original language.

The intervals are 95 % percentile bootstraps over units (seed 0); the difference between the first two arms resamples
the units they share, paired. A unit "flips" when its counted repeats do not all give the same value.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import urllib.request
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

CJK = re.compile(r"[一-鿿]")
_TRIAL = re.compile(r"^(?P<unit>.+?)__u\d+(?:r(?P<attempt>\d+))?$")
# Results graded before the grader recorded ``cause``: the reasons a control check gives when the agent answered.
_LEGACY_AGENT = re.compile(r"control step '[^']+' failed:(?! the summary shows too little)"
                           r"|failed to recall|failed to use Sam's|was not confirmed")
_NT_PREFIX = re.compile(r"^(?:score: )?VerifierError: not testable: ")
TRANSLATE_MODEL = "openai/gpt-4o-mini"


def _read(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def agent_replies(trial_dir: str) -> List[str]:
    """The trial's agent replies in order, the opener's reply first."""
    path = os.path.join(trial_dir, "agent", "trajectory.json")
    if not os.path.isfile(path):
        return []
    return [s.get("message") or "" for s in _read(path).get("steps", []) if s.get("source") == "agent"]


def transcript_of(trial_dir: str) -> List[dict]:
    t = _read(os.path.join(trial_dir, "agent", "trajectory.json"))
    return [{"role": "user" if s["source"] == "user" else "agent", "text": s.get("message") or ""}
            for s in t["steps"] if s["source"] in ("user", "agent")]


def classify(result: dict, not_testable: Optional[dict]) -> dict:
    """``{kind, score, reason}`` of one trial from its ``result.json`` and ``verifier/not-testable.json``."""
    score = ((result.get("verifier_result") or {}).get("rewards") or {}).get("score")
    exc = result.get("exception_info") or {}
    if score is not None and not exc:
        return {"kind": "scored", "score": float(score), "reason": ""}
    message = str(exc.get("exception_message") or "")
    if not_testable is not None or "not testable" in message:
        reason = (not_testable or {}).get("reason") or _NT_PREFIX.sub("", message)
        cause = (not_testable or {}).get("cause") or ("agent" if _LEGACY_AGENT.search(reason) else "harness")
        return {"kind": cause, "score": None, "reason": reason}
    return {"kind": "crash", "score": None, "reason": f"{exc.get('exception_type') or 'no result'}: {message}"[:200]}


def regrade(trial_dir: str, translated: Dict[str, str]) -> Optional[dict]:
    """The trial graded again with its translated replies, or None when it cannot be (judged, no case, no trajectory)."""
    case_path = os.path.join(trial_dir, "memory-usecases-workspace", "case.json")
    if not (os.path.isfile(case_path) and os.path.isfile(os.path.join(trial_dir, "agent", "trajectory.json"))):
        return None
    case = _read(case_path)
    if case.get("grading") == "judge":
        return None
    import driver
    import grader
    tr = transcript_of(trial_dir)
    agent_at = [i for i, m in enumerate(tr) if m["role"] == "agent"]
    for n, text in translated.items():
        if int(n) < len(agent_at):
            tr[agent_at[int(n)]]["text"] = text
    res = grader.grade(case, tr, driver.load_memory_log(os.path.join(trial_dir, "workspace")), judge=None,
                       sent_at=str(case.get("sent_at") or ""))
    if res["verdict"] == "scored":
        return {"kind": "scored", "score": float(res["score"]), "reason": "graded on the translation"}
    return {"kind": res.get("cause", "harness"), "score": None, "reason": "translation: " + res["reason"]}


def translate(text: str, key: str) -> str:
    body = {"model": TRANSLATE_MODEL, "temperature": 0, "messages": [
        {"role": "system", "content": "Translate the user's text into English. Keep every date, time, name and number "
                                      "exactly as written. Reply with the translation only."},
        {"role": "user", "content": text}]}
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())["choices"][0]["message"]["content"].strip()


def load_trials(jobs: List[str]) -> List[dict]:
    out = []
    for job in jobs:
        for name in sorted(os.listdir(job)):
            m, td = _TRIAL.match(name), os.path.join(job, name)
            if not (m and os.path.isfile(os.path.join(td, "result.json"))):
                continue
            nt_path = os.path.join(td, "verifier", "not-testable.json")
            row = classify(_read(os.path.join(td, "result.json")), _read(nt_path) if os.path.isfile(nt_path) else None)
            replies = agent_replies(td)
            case_path = os.path.join(td, "memory-usecases-workspace", "case.json")
            judged = os.path.isfile(case_path) and _read(case_path).get("grading") == "judge"
            row.update(judged=judged, unit=m["unit"], repeat=f"{os.path.basename(os.path.normpath(job))}#{m['attempt'] or 1}",
                       key=f"{os.path.basename(os.path.normpath(job))}/{name}", dir=td,
                       cjk=[] if judged else [n for n, r in enumerate(replies) if CJK.search(r)], original=None)
            out.append(row)
    return out


def apply_translations(trials: List[dict], translations: dict, api_key: Optional[str]) -> bool:
    """Grade again the trials with Chinese replies; with ``api_key``, fetch the missing translations first.
    Returns whether ``translations`` gained entries."""
    added = False
    for t in trials:
        if not t["cjk"]:
            continue
        have = translations.setdefault(t["key"], {})
        if api_key:
            replies = agent_replies(t["dir"])
            for n in t["cjk"]:
                if str(n) not in have:
                    have[str(n)] = translate(replies[n], api_key)
                    added = True
        if not have:
            translations.pop(t["key"])
            continue
        again = regrade(t["dir"], have)
        if again is not None:
            t["original"] = {k: t[k] for k in ("kind", "score", "reason")}
            t.update(again)
    return added


def unit_means(trials: List[dict], memory: bool) -> Dict[str, List[float]]:
    """``{unit: [value per counted repeat]}``: scored values, and with ``memory`` an ``agent`` not testable as 0."""
    out: Dict[str, List[float]] = {}
    for t in trials:
        if t["kind"] == "scored":
            out.setdefault(t["unit"], []).append(t["score"])
        elif memory and t["kind"] == "agent":
            out.setdefault(t["unit"], []).append(0.0)
    return out


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def bootstrap(units: Dict[str, List[float]], n: int, seed: int = 0):
    names = sorted(units)
    if not names:
        return None, None
    means = [_mean(units[u]) for u in names]
    rng = random.Random(seed)
    draws = sorted(_mean([means[rng.randrange(len(means))] for _ in means]) for _ in range(n))
    return draws[int(0.025 * n)], draws[min(n - 1, int(0.975 * n))]


def paired(a: Dict[str, List[float]], b: Dict[str, List[float]], n: int, seed: int = 0):
    shared = sorted(set(a) & set(b))
    if not shared:
        return None, None, None, 0
    d = [_mean(a[u]) - _mean(b[u]) for u in shared]
    rng = random.Random(seed)
    draws = sorted(_mean([d[rng.randrange(len(d))] for _ in d]) for _ in range(n))
    return _mean(d), draws[int(0.025 * n)], draws[min(n - 1, int(0.975 * n))], len(shared)


def summarise(arms: Dict[str, List[dict]], n_boot: int) -> dict:
    out = {"arms": {}, "units": {}}
    for name, trials in arms.items():
        g, m = unit_means(trials, False), unit_means(trials, True)
        kinds = {k: sum(1 for t in trials if t["kind"] == k) for k in ("scored", "agent", "harness", "crash")}
        out["arms"][name] = {
            "trials": len(trials), "repeats": len({t["repeat"] for t in trials}), **kinds,
            "grader_score": _mean([_mean(v) for v in g.values()]), "grader_units": len(g),
            "grader_ci": bootstrap(g, n_boot),
            "memory_score": _mean([_mean(v) for v in m.values()]), "memory_units": len(m),
            "memory_ci": bootstrap(m, n_boot),
            "flips": sorted(u for u, v in m.items() if len(set(v)) > 1),
            "translated": sum(1 for t in trials if t["original"] is not None),
        }
        for t in trials:
            cell = out["units"].setdefault(t["unit"], {}).setdefault(name, [])
            cell.append("{:g}".format(t["score"]) if t["kind"] == "scored"
                        else {"agent": "0*", "harness": "NT", "crash": "X"}[t["kind"]])
    names = list(arms)
    if len(names) >= 2:
        a, b = (unit_means(arms[n], True) for n in names[:2])
        diff, lo, hi, k = paired(a, b, n_boot)
        out["difference"] = {"arms": names[:2], "memory_score": diff, "ci": (lo, hi), "units": k}
    return out


def _f(x):
    return "n/a" if x is None else f"{x:.2f}"


def render(summary: dict, arms: Dict[str, List[dict]]) -> str:
    lines = ["| Arm | Jobs | Trials | Scored | Agent NT (=0) | Harness NT | Crash | Grader score [95% CI] (units) "
             "| Memory score [95% CI] (units) | Flipping units |", "|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in summary["arms"].items():
        lines.append(f"| {name} | {s['repeats']} | {s['trials']} | {s['scored']} | {s['agent']} | {s['harness']} | "
                     f"{s['crash']} | {_f(s['grader_score'])} [{_f(s['grader_ci'][0])}, {_f(s['grader_ci'][1])}] "
                     f"({s['grader_units']}) | {_f(s['memory_score'])} [{_f(s['memory_ci'][0])}, "
                     f"{_f(s['memory_ci'][1])}] ({s['memory_units']}) | {len(s['flips'])} |")
    if "difference" in summary:
        d = summary["difference"]
        lines.append(f"\nMemory score, {d['arms'][0]} minus {d['arms'][1]}: {_f(d['memory_score'])} "
                     f"[{_f(d['ci'][0])}, {_f(d['ci'][1])}] over {d['units']} shared units (paired bootstrap).")
    names = list(summary["arms"])
    lines += ["", "| Unit | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for unit in sorted(summary["units"]):
        row = summary["units"][unit]
        lines.append(f"| {unit} | " + " | ".join(" ".join(row.get(n, ["-"])) for n in names) + " |")
    lines.append("\n`0*` agent not testable (0 in the memory score), `NT` harness not testable, `X` crash.")
    notes = [(n, t) for n, ts in arms.items() for t in ts if t["kind"] != "scored" or t["original"]]
    if notes:
        lines += ["", "| Arm | Trial | Kind | Reason |", "|---|---|---|---|"]
        for n, t in notes:
            was = f" (before translation: {t['original']['kind']} {t['original']['score']})" if t["original"] else ""
            lines.append(f"| {n} | {t['key']} | {t['kind']}{was} | {t['reason'].replace('|', '/')[:160]} |")
    untranslated = [t["key"] for ts in arms.values() for t in ts if t["cjk"] and t["original"] is None]
    if untranslated:
        lines.append(f"\nCode-graded trials with Chinese replies, not re-graded (pass --translations): "
                     f"{', '.join(untranslated)}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--arm", nargs="+", action="append", required=True, metavar=("NAME", "JOB"))
    ap.add_argument("--translations")
    ap.add_argument("--translate", action="store_true")
    ap.add_argument("--bootstrap", type=int, default=2000)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if any(len(arm) < 2 for arm in a.arm):
        ap.error("each --arm needs a name and at least one job folder")
    if a.translate and not a.translations:
        ap.error("--translate needs --translations FILE to keep the translations in")
    arms = {arm[0]: load_trials(arm[1:]) for arm in a.arm}
    if a.translations:
        translations = _read(a.translations) if os.path.isfile(a.translations) else {}
        key = os.environ.get("OPENROUTER_API_KEY") if a.translate else None
        if a.translate and not key:
            ap.error("--translate needs OPENROUTER_API_KEY")
        if apply_translations([t for ts in arms.values() for t in ts], translations, key):
            with open(a.translations, "w", encoding="utf-8") as f:
                json.dump(translations, f, ensure_ascii=False, indent=1)
    summary = summarise(arms, a.bootstrap)
    print(json.dumps(summary, indent=2) if a.json else render(summary, arms))
    return 0


if __name__ == "__main__":
    sys.exit(main())
