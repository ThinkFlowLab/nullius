"""Write a run's failure analysis from a shell: the task flags the trial page's User judge tab writes, and
their import, copy and acceptance.

    nullius flags list        <root> <job id> [--json]
    nullius flags set         <root> <job id> <task> --kind flawed|ambiguous --category C [--evidence E] [--pending [--by NAME]]
    nullius flags accept      <root> <job id> (<task> | --all-pending)
    nullius flags remove      <root> <job id> <task>
    nullius flags copy        <root> <from job id> <to job id>
    nullius flags import      <root> <job id> --from FILE [--prefix P] [--by NAME]
    nullius flags feasibility <root> <job id>

``<root>`` is anything ``nullius runs`` reads. A task is named as the job names it (its ``task_base``, the name
``nullius runs show`` prints); a standard task also by its raw unit, and only so when two units share a name. A
flag set here is accepted at once, unless ``--pending`` (a flag an agent proposes); a flag copied, imported or read
from the feasibility controls is pending until a person accepts it, and never replaces an accepted one. Each change
writes only the job's ``failure-analysis.json``. Exit codes are those of ``docs/cli/exit-codes.md``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict

from nullius.runs import failure_analysis as fa, feasibility, parse

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_INVALID = 4

# the feasibility verdicts that say the task, not the agent, is at fault
FEASIBILITY = {feasibility.TASK_BROKEN: "task broken", feasibility.REFERENCE_REJECTED: "reference rejected",
               feasibility.UNEXPECTED_REWARD: "unexpected reward"}


def _jobs(root):
    if not os.path.isdir(root):
        print(f"no such directory: {root}", file=sys.stderr)
        return None
    return parse.load_all([root])


def _job(jobs, job_id, root):
    """The job of that id, or its exit code: not found, or ambiguous when two jobs under *root* share it."""
    found = [j for j in jobs if j.job_id == job_id]
    if not found:
        known = ", ".join(j.job_id for j in jobs) or "none"
        print(f"no job named {job_id!r} under {root} (jobs there: {known})", file=sys.stderr)
        return EXIT_NOT_FOUND
    if len(found) > 1:
        print(f"ambiguous job id {job_id!r}: {', '.join(j.dir for j in found)}", file=sys.stderr)
        return EXIT_INVALID
    return found[0]


def _task(job, name):
    """Say why *name* is no task of the job (``fa.named``)."""
    units = sorted({fa.name_of(fa.task_of(t)) for t in job.trials if t.task_base == name})
    print(f"{name!r} names {len(units)} tasks in {job.job_id}: {', '.join(units)}" if units
          else f"no task named {name!r} in {job.job_id}", file=sys.stderr)


def _list(job, args) -> int:
    a = fa.load(job.dir)
    if args.json:
        print(json.dumps({"job": job.job_id, "labels": {k: asdict(v) for k, v in sorted(a.labels.items())},
                          "flags": {k: fa.record(v) for k, v in sorted(a.flags.items())}}, indent=1, ensure_ascii=False))
        return EXIT_OK
    tasks = {key: task for task, (key, flag) in fa.slots(job, a.flags).items() if flag}    # each flag's own task
    versions = fa.flag_versions(job, fa.for_job(job, a).flags)
    rows = []
    for task, f in sorted(a.flags.items()):
        inert = f.task_version is not None and versions.get(tasks.get(task, task)) != f.task_version
        rows.append((task, f.kind, f.category, f.status + (" (another version)" if inert else ""), f.by))
    for trial, lab in sorted(a.labels.items()):
        rows.append((trial, "label", lab.label, lab.note, lab.by))
    # columns padded to their widest cell, the last one left as it is
    widths = [max((len(r[i]) for r in rows), default=0) for i in range(4)]
    for r in rows:
        print(("  ".join(cell.ljust(w) for cell, w in zip(r, widths)) + "  " + r[4]).rstrip())
    return EXIT_OK


def _report(verb, done, unknown=(), skipped=(), wider=()):
    print(f"{verb} {len(done)}")
    for name in unknown:
        print(f"not in the job: {name}", file=sys.stderr)
    for name in wider:
        print(f"would also cover another version: {name}", file=sys.stderr)
    for name in skipped:
        print(f"kept, already accepted: {name}", file=sys.stderr)


def run(args) -> int:
    jobs = _jobs(args.root)
    if jobs is None:
        return EXIT_NOT_FOUND
    job = _job(jobs, args.job_id, args.root)
    if isinstance(job, int):
        return job
    if args.action == "list":
        return _list(job, args)
    by = fa.who()

    if args.action == "accept" and args.task and args.all_pending:
        print("accept takes a task or --all-pending, not both", file=sys.stderr)
        return EXIT_USAGE
    if args.action in ("set", "remove") or (args.action == "accept" and not args.all_pending):
        if not args.task:
            print(f"{args.action} needs a task" + (" or --all-pending" if args.action == "accept" else ""),
                  file=sys.stderr)
            return EXIT_USAGE
        saved = fa.load(job.dir).flags
        task = fa.named(job).get(args.task)
        if task is None and not (args.action == "remove" and args.task in saved):   # a saved name is removed as given
            _task(job, args.task)
            return EXIT_NOT_FOUND
        key, flag = fa.slots(job, saved).get(task, (args.task, None))    # where the task's flag is saved, and the flag
        if args.action == "remove" and flag is None and args.task in saved:    # no task's own: removed as it was saved
            task, key = None, args.task
        args.task = args.task if task is None else fa.name_of(task)

    if args.action == "set":
        if args.by and not args.pending:
            print("--by names who proposes a flag: it goes with --pending", file=sys.stderr)
            return EXIT_USAGE
        proposer = args.by or by
        source = f"proposed:{proposer}" if args.pending else "person"
        got = fa.update(job.dir, lambda a: fa.put_flag(a, job, task, args.kind, args.category, by=proposer,
                                                       evidence=args.evidence or "", source=source))
        if got is None:
            print(f"kept, already accepted: {args.task}", file=sys.stderr)
        else:
            if flag is not None and flag.status == "pending":
                print(f"replaced the pending flag from {flag.source}: {args.task}", file=sys.stderr)
            print(f"flagged {args.task} {args.kind}" + (", pending" if args.pending else ""))
    elif args.action == "accept":
        if not args.all_pending and flag is None:
            print(f"no flag on {args.task}", file=sys.stderr)
            return EXIT_NOT_FOUND

        def accept(a):
            # a pending flag under a name two tasks share is on neither, a unit's whose trials are gone on none: it waits
            held = {k for k, flag in fa.slots(job, a.flags).values() if flag}
            unsure = {t.task_base for t in job.trials} - held
            names = sorted(t for t, f in a.flags.items() if f.status == "pending" and t not in unsure
                           and (not f.unit or t in held)) if args.all_pending else [key]
            for name in names:
                a.accept(name, by=by)
            return names
        _report("accepted", fa.update(job.dir, accept))
    elif args.action == "remove":
        if isinstance(task, tuple) and flag is None:        # a unit never answers for a flag under a name it shares
            print(f"no flag on {args.task}", file=sys.stderr)
            return EXIT_NOT_FOUND
        fa.update(job.dir, lambda a: a.remove_flag(key))
        print(f"removed {args.task}")
    elif args.action == "copy":
        target = _job(jobs, args.to_job_id, args.root)
        if isinstance(target, int):
            return target
        if target is job:
            print("copy needs two different jobs", file=sys.stderr)
            return EXIT_USAGE
        if job.dataset and target.dataset and job.dataset != target.dataset:
            print(f"{job.job_id} ran {job.dataset}, {target.job_id} ran {target.dataset}: not copied", file=sys.stderr)
            return EXIT_INVALID
        source = fa.load(job.dir)
        _report(f"copied to {target.job_id}, pending:", *fa.update(target.dir, lambda a: fa.copy_flags(source, a, job, target, by=by)))
    elif args.action == "import":
        try:
            with open(args.from_file, encoding="utf-8") as fh:
                raw = json.load(fh)
        except OSError as e:
            print(f"cannot read {args.from_file}: {e}", file=sys.stderr)
            return EXIT_NOT_FOUND
        except ValueError as e:
            print(f"{args.from_file} is not JSON: {e}", file=sys.stderr)
            return EXIT_INVALID
        records = raw.get("flags") if isinstance(raw, dict) else raw
        if not isinstance(records, list):
            print(f"{args.from_file} holds no list of flags", file=sys.stderr)
            return EXIT_INVALID
        source = "import:" + os.path.basename(args.from_file)
        _report("imported, pending:", *fa.update(job.dir, lambda a: fa.import_flags(
            a, job, records, source=source, by=args.by or by, prefix=args.prefix)))
    elif args.action == "feasibility":
        report = feasibility.report(job, jobs)
        if not report.executed:
            print(f"no nop or oracle control found for {job.job_id}", file=sys.stderr)
            return EXIT_NOT_FOUND
        controls = {j.job_id: {t.trial_name: t for t in j.trials}
                    for c in report.executed for j in jobs if j.job_id == c.job_id and j is not job}
        mine, ran = fa.across(job), fa.identities(job)    # a row is this job's task when the job ran that exact task
        other = set()                        # rows a control's own trial ran at another version than this job's
        checksum = {}                        # each row's version: the one its controls' own trials recorded
        for r in report.rows:
            here = {fa.version_of(t) for t in ran[mine[r.key]][r.key]} - {None} if r.key in mine else set()
            sides = (controls.get(s.job_id, {}).get(s.trial_name) for s in (r.nop, r.oracle))
            sides = {fa.version_of(t) for t in sides if t is not None} - {None}
            if len(sides) > 1 or here and sides - here:
                other.add(r.key)
                print(("controls ran different versions: " if len(sides) > 1 else "control ran another version: ") + r.task_base,
                      file=sys.stderr)
            elif sides:                      # known: the import refuses it where no trial here recorded it
                checksum[r.key] = sides.pop()
        rows = [r for r in report.rows if r.verdict in FEASIBILITY and r.key not in other]
        records = [{"task": r.task_base, "identity": r.key, "kind": "flawed", "category": FEASIBILITY[r.verdict],
                    "evidence": r.why, "task_version": checksum.get(r.key)} for r in rows if r.key in mine]
        added, unknown, skipped, wider = fa.update(job.dir, lambda a: fa.import_flags(
            a, job, records, source="import:feasibility", by=by))
        _report("imported, pending:", added, [r.task_base for r in rows if r.key not in mine] + unknown, skipped, wider)
    return EXIT_OK


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nullius flags", description="Write a run's task flags.",
                                epilog="exit codes: 0 done, 2 usage, 3 not found, 4 invalid input")
    sub = p.add_subparsers(dest="action", required=True)
    for name, helptext in (("list", "show the run's flags and labels"), ("set", "flag a task: accepted at once, or pending with --pending"),
                           ("accept", "accept a pending flag"), ("remove", "remove a task's flag"),
                           ("copy", "copy accepted flags to another run of the same dataset, as pending"),
                           ("import", "import flags from a file, as pending"),
                           ("feasibility", "import the feasibility controls' task verdicts, as pending")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("root")
        s.add_argument("job_id")
        if name in ("set", "accept", "remove"):
            s.add_argument("task", nargs="?" if name == "accept" else None)
        if name == "list":
            s.add_argument("--json", action="store_true")
        if name == "set":
            s.add_argument("--kind", required=True, choices=fa.KINDS)
            s.add_argument("--category", required=True)
            s.add_argument("--evidence")
            s.add_argument("--pending", action="store_true",
                           help="wait for a person to accept it: for a flag an agent proposes")
            s.add_argument("--by", help="who proposes it, e.g. the agent's name (with --pending)")
        if name == "accept":
            s.add_argument("--all-pending", action="store_true")
        if name == "copy":
            s.add_argument("to_job_id")
        if name == "import":
            s.add_argument("--from", dest="from_file", required=True)
            s.add_argument("--prefix", default="")
            s.add_argument("--by", help="who proposes the flags, e.g. the skill's name")
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return run(args)
    except fa.FailureAnalysisError as e:
        print(str(e), file=sys.stderr)
        return EXIT_INVALID


if __name__ == "__main__":
    sys.exit(main())
