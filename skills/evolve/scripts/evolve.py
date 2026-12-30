#!/usr/bin/env python3
"""Evolve: understand a repository, choose work, prove it, remember it and continue.

Commands that only read print Markdown, or JSON with --json. Commands that record
print JSON. Exit codes: 0 success, 1 a check or gate failed, 2 invalid input.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys

from common import WORKSPACE, EvolveError, StateLock, git, managed_path, now, project_root, redact, relative_path
import ledger

VERSION = "1.0.0"
EPILOG = """typical session:
  brief                      where things stand and the next step
  map, scout, impact         understand the code and find work
  add, start, context        choose a task and load its working set
  run, prove, probe          check it, show the check notices it, look for gaps
  gate, finish               close it on current evidence
  learn, recheck, conclude   keep the lesson, guard past work, stop honestly
"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="evolve", description=__doc__, epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", default=".", help="Any directory in the repository (default: working directory)")
    p.add_argument("--version", action="version", version=f"evolve {VERSION}")
    commands = p.add_subparsers(dest="action", required=True, metavar="command")

    def command(name: str, text: str, **kwargs) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=text, description=text, **kwargs)

    def executes(sub: argparse.ArgumentParser, timeout: float = 120, links: bool = False) -> None:
        sub.add_argument("--timeout", type=float, default=timeout, help="Seconds allowed for one execution")
        if links:
            sub.add_argument("--link", action="append", default=[], help="Ignored path an isolated checkout needs, such as .venv")
        sub.add_argument("command", nargs=argparse.REMAINDER, help="-- followed by the exact command")

    # Session
    init = command("init", "Create the ledger; never replaces an existing one")
    init.add_argument("--goal", required=True)
    init.add_argument("--delivery", choices=ledger.DELIVERY_MODES, default="local", help="Records the user's permission; does not grant it")
    brief = command("brief", "Summarise state, gaps, lessons and the next step")
    brief.add_argument("--budget", type=int, default=1200, help="Approximate tokens")
    end = command("conclude", "Record that nothing worth doing remains; refused while work is open")
    end.add_argument("--reason", required=True)
    loop = command("loop", "Run a fresh agent process per iteration until work ends or stops moving")
    loop.add_argument("--max-iterations", type=int, default=10)
    loop.add_argument("--patience", type=int, default=2, help="Stop after this many iterations without recorded progress")
    loop.add_argument("--budget", type=int, default=1200, help="Approximate tokens of brief per iteration")
    loop.add_argument("--prompt", help="Replace the standard continuation prompt")
    executes(loop, 3600)
    doctor = command("doctor", "Check the ledger and clean up after interrupted runs")
    doctor.add_argument("--repair", action="store_true")
    export = command("export", "Write a portable handoff without logs, commands or permissions")
    export.add_argument("--output", required=True)
    load = command("import", "Load a handoff into this checkout")
    load.add_argument("--input", required=True)

    # Understanding
    overview = command("map", "Describe structure, checks and hotspots")
    overview.add_argument("--files", action="store_true", help="List included and excluded files instead")
    overview.add_argument("--max-files", type=int, default=20000)
    impact = command("impact", "Show what depends on files, and which tests reach them")
    impact.add_argument("file", nargs="*", help="Defaults to uncommitted changes")
    impact.add_argument("--task", help="Use everything changed since this task started")
    scout = command("scout", "Rank leads worth investigating")
    scout.add_argument("--limit", type=int, default=10)
    scout.add_argument("--category", choices=ledger.CATEGORIES)
    scout.add_argument("--rule", help="Show every lead from one rule")
    for sub in (overview, impact, scout):
        sub.add_argument("--json", action="store_true")
    dismiss = command("dismiss", "Drop a lead for good and lower its rule's rank here")
    dismiss.add_argument("--lead", required=True)
    dismiss.add_argument("--reason", required=True)
    context = command("context", "Load a task's working set, or a packet for an independent reviewer")
    context.add_argument("--task", required=True)
    context.add_argument("--budget", type=int, default=1500, help="Approximate tokens")
    context.add_argument("--review", action="store_true", help="Include the diff and leave out the implementer's notes")

    # Tasks
    status = command("status", "List tasks and the outcome of their checks")
    status.add_argument("--full", action="store_true", help="Include raw snapshots and history")
    command("next", "Show the highest-ranked eligible task")
    command("reconcile", "Find completed work that source changes may have affected")
    add = command("add", "Register a task with evidence and named criteria")
    add.add_argument("--title")
    add.add_argument("--evidence")
    add.add_argument("--category", choices=ledger.CATEGORIES)
    for field in ("impact", "effort", "risk"):
        add.add_argument("--" + field, type=int, choices=range(1, 6))
    add.add_argument("--confidence", choices=ledger.CONFIDENCE)
    add.add_argument("--criterion", action="append", required=True)
    add.add_argument("--file", action="append", default=[])
    add.add_argument("--depends-on", action="append", default=[])
    add.add_argument("--require-proof", action="store_true", help="Refuse to finish without a check shown to fail before the change")
    add.add_argument("--lead", help="Fill unspecified fields from a scout lead you confirmed")
    for name, text in (("start", "Capture the source as it is now and begin"), ("gate", "Report what still blocks completion")):
        command(name, text).add_argument("--task", required=True)
    finish = command("finish", "Complete a task whose criteria all have current evidence")
    finish.add_argument("--task", required=True)
    finish.add_argument("--summary", required=True)
    move = command("move", "Requeue, defer, block or reject a task with a reason")
    move.add_argument("--task", required=True)
    move.add_argument("--status", choices=("queued", "blocked", "deferred", "rejected"), required=True)
    move.add_argument("--reason", required=True)
    delivery = command("delivery", "Record separately verified delivery; does not perform Git actions")
    delivery.add_argument("--task", required=True)
    delivery.add_argument("--status", choices=("local", "committed", "pr", "merged"), required=True)
    delivery.add_argument("--ref", required=True)

    # Evidence
    for name, text in (("run", "Run a command as evidence for a criterion"),
                       ("prove", "Also run it on the source from before the task, where it must fail")):
        sub = command(name, text)
        sub.add_argument("--task", required=True)
        sub.add_argument("--criterion", required=True)
        if name == "prove":
            sub.add_argument("--test", action="append", default=[], help="Changed file to carry back that is not recognised as a test")
        executes(sub, links=name == "prove")
    probe = command("probe", "Inject small faults into changed lines and list those no check notices")
    probe.add_argument("--task", required=True)
    probe.add_argument("--file", action="append", default=[], help="Limit to these changed files")
    probe.add_argument("--max", type=int, default=12, help="Faults to try")
    probe.add_argument("--budget", type=float, default=90, help="Seconds for the whole probe; keep it below your tool's time limit")
    probe.add_argument("--max-survivors", type=int, help="Exit 1 when more faults than this go unnoticed")
    executes(probe, links=True)
    observe = command("observe", "Record an inspected local artifact, not automated proof")
    observe.add_argument("--task", required=True)
    observe.add_argument("--criterion", required=True)
    observe.add_argument("--artifact", required=True)
    observe.add_argument("--detail", required=True)
    observe.add_argument("--outcome", choices=("pass", "fail"), required=True)
    recheck = command("recheck", "Replay stale checks; reopen completed work that regressed")
    recheck.add_argument("--task", help="Default: every completed task")
    recover = command("recover-check", "Mark an abandoned check interrupted after verifying its runner has stopped")
    recover.add_argument("--task", required=True)
    recover.add_argument("--criterion", required=True)
    recover.add_argument("--reason", required=True)
    command("bench", "Collect or compare benchmark samples; see bench --help", add_help=False).add_argument("rest", nargs=argparse.REMAINDER)

    # Memory
    learn = command("learn", "Keep one lesson for later sessions, anchored to the files it is about")
    learn.add_argument("--kind", choices=("fact", "decision", "pitfall", "command", "preference"), required=True)
    learn.add_argument("--text", required=True)
    learn.add_argument("--file", action="append", default=[])
    learn.add_argument("--task")
    recall = command("recall", "Find lessons by file or words")
    recall.add_argument("query", nargs="*")
    recall.add_argument("--file", action="append", default=[])
    recall.add_argument("--limit", type=int, default=8)
    recall.add_argument("--json", action="store_true")
    command("forget", "Remove a lesson that is wrong").add_argument("--id", required=True)

    # Lanes
    lane = command("lane", "Isolate parallel work or compete alternative solutions")
    lanes = lane.add_subparsers(dest="lane_action", required=True, metavar="action")
    opening = lanes.add_parser("open", help="Create an isolated checkout for a task")
    opening.add_argument("--task", required=True)
    opening.add_argument("--name", required=True)
    opening.add_argument("--approach", help="The idea this lane tests")
    opening.add_argument("--link", action="append", default=[], help="Ignored path the checkout needs, such as .venv")
    lanes.add_parser("list", help="Show lanes and the size of their changes")
    comparing = lanes.add_parser("compare", help="Judge every open lane by the same command and project tests")
    comparing.add_argument("--task", required=True)
    executes(comparing, links=True)
    for name, text in (("take", "Merge a lane into the working tree, or change nothing"), ("close", "Remove a lane and keep its patch")):
        sub = lanes.add_parser(name, help=text)
        sub.add_argument("--lane", required=True)
        if name == "close":
            sub.add_argument("--reason", required=True)
    return p


def argv_of(args: argparse.Namespace) -> list[str]:
    return args.command[1:] if args.command[:1] == ["--"] else args.command


def positive(args: argparse.Namespace, *names: str) -> None:
    if any(getattr(args, n) < 1 for n in names):
        raise EvolveError(f"{', '.join('--' + n.replace('_', '-') for n in names)} must be positive.")


def execute(args: argparse.Namespace) -> tuple[dict | str, int]:
    root = project_root(args.project)
    group = next(g for g in (session, understanding, evidence, tasks) if args.action in g.commands)
    return group(root, args)


def handles(*names: str):
    def mark(function):
        function.commands = names
        return function
    return mark


@handles("init", "brief", "conclude", "loop", "doctor", "export", "import", "learn", "recall", "forget", "lane")
def session(root, args) -> tuple[dict | str, int]:
    import lanes
    import memory
    import session as work

    if args.action == "init":
        with StateLock(root):
            if managed_path(root, ledger.STATE).exists():
                return {"created": False, "state": view(ledger.read_state(root))}, 0
            state = ledger.new_state(root, args.goal, args.delivery)
            ledger.save_state(root, state)
        return {"created": True, "state": view(state)}, 0
    if args.action == "brief":
        positive(args, "budget")
        return work.brief(root, ledger.read_state(root), args.budget), 0
    if args.action == "conclude":
        with StateLock(root):
            state = ledger.read_state(root)
            ledger.conclude(root, state, args.reason)
            ledger.save_state(root, state)
        return {"concluded": state["concluded"]}, 0
    if args.action == "loop":
        positive(args, "max_iterations", "patience", "budget")
        return work.loop(root, args, argv_of(args), lambda line: print(line, file=sys.stderr, flush=True))
    if args.action == "doctor":
        return work.doctor(root, args.repair)
    if args.action == "export":
        return work.export(root, args.output), 0
    if args.action == "import":
        return work.import_handoff(root, args.input), 0
    if args.action == "lane":
        if args.lane_action == "open":
            return lanes.open_lane(root, args), 0
        if args.lane_action == "list":
            return lanes.listing(root, ledger.read_state(root)), 0
        if args.lane_action == "compare":
            return lanes.compare(root, args, argv_of(args))
        return (lanes.take(root, args.lane) if args.lane_action == "take" else lanes.close(root, args.lane, redact(args.reason))), 0
    if args.action == "recall":
        for name in args.file:
            relative_path(name)
        found = memory.recall(root, memory.load(root), " ".join(args.query), args.file, args.limit)
        return ({"entries": found} if args.json else "\n".join(memory.render(found)) or "Nothing recorded matches."), 0
    with StateLock(root):
        data = memory.load(root)
        if args.action == "learn":
            result = memory.learn(root, data, args.kind, args.text, args.file, args.task)
        else:
            result = next((e for e in data["entries"] if e["id"] == args.id), None)
            if result is None:
                raise EvolveError(f"No entry {args.id}.")
            data["entries"].remove(result)
        memory.save(root, data)
    return {"forgotten" if args.action == "forget" else "learned": {**result, "anchors": sorted(result["anchors"])}}, 0


@handles("map", "impact", "scout", "dismiss", "context")
def understanding(root, args) -> tuple[dict | str, int]:
    import atlas as maps
    import memory
    import scout as leads
    import session as work
    import worktrees

    state = ledger.read_state(root) if managed_path(root, ledger.STATE).exists() else None
    if args.action == "context":
        positive(args, "budget")
        state = state or ledger.read_state(root)
        return work.context(root, state, ledger.task_by_id(state, args.task), args.budget, args.review), 0
    if args.action == "map":
        positive(args, "max_files")
        chart = maps.Atlas.load(root, args.max_files, history=not args.files)
        if args.files:
            return {"files": chart.all, "excluded": chart.excluded, "limit": "A file list is not audit coverage."}, 0
        data = maps.overview(chart)
        return (data if args.json else maps.render_overview(data, root.name)), 0
    chart = maps.Atlas.load(root)
    if args.action == "impact":
        names = args.file
        for name in names:
            relative_path(name)
        if args.task:
            task = ledger.task_by_id(state or ledger.read_state(root), args.task)
            if not worktrees.exists(root, task.get("base")):
                raise EvolveError("This task has not started, so nothing has changed since then.")
            names = [*names, *worktrees.changes(root, task["base"], worktrees.capture(root, "evolve: impact"))]
        elif not names:
            head = git(root, "rev-parse", "--verify", "-q", "HEAD", allow_failure=True).decode().strip()
            if not head:
                raise EvolveError("Name the files; there is no commit to compare with.")
            tracked = git(root, "diff", "--name-only", "-z", "HEAD") + git(root, "ls-files", "-z", "--others", "--exclude-standard")
            names = [n for n in map(os.fsdecode, tracked.split(b"\0")) if n and not n.startswith(WORKSPACE + "/")]
        data = maps.impact(chart, names)
        return (data if args.json else maps.render_impact(data)), 0
    notes = memory.load(root)
    every = leads.scout(chart)
    if args.action == "dismiss":
        item = next((x for x in every if x["id"] == args.lead), None)
        if item is None:
            raise EvolveError(f"No current lead {args.lead}.")
        with StateLock(root):
            notes = memory.load(root)
            notes["dismissed"][args.lead] = {"rule": item["rule"], "file": item["file"], "reason": redact(args.reason), "time": now()}
            memory.save(root, notes)
        return {"dismissed": args.lead, **notes["dismissed"][args.lead]}, 0
    positive(args, "limit")
    if args.rule and args.rule not in leads.RULES:
        raise EvolveError("Unknown rule. Rules: " + ", ".join(leads.RULES))
    ranked = leads.rank(chart, every, state, notes)
    hidden = len(every) - len(ranked)
    ranked = [x for x in ranked if (not args.category or x["category"] == args.category) and (not args.rule or x["rule"] == args.rule)]
    chosen = leads.shortlist(ranked, args.limit, args.limit if args.rule else 3)
    return ({"leads": chosen, "total": len(ranked), "hidden": hidden} if args.json else leads.render(chosen, len(ranked), hidden)), 0


@handles("run", "prove", "probe", "observe", "recheck", "bench")
def evidence(root, args) -> tuple[dict | str, int]:
    import proof

    if args.action == "run":
        return ledger.run_check(root, args.task, args.criterion, argv_of(args), args.timeout)
    if args.action == "prove":
        return proof.prove(root, args, argv_of(args))
    if args.action == "probe":
        positive(args, "max", "budget")
        return proof.probe(root, args, argv_of(args))
    if args.action == "observe":
        return ledger.observe(root, args)
    return ledger.recheck(root, args.task)


@handles("status", "next", "reconcile", "add", "start", "gate", "finish", "move", "delivery", "recover-check")
def tasks(root, args) -> tuple[dict | str, int]:
    if args.action in {"status", "next", "reconcile", "gate"}:
        state = ledger.read_state(root)
        if args.action == "status":
            return (state if args.full else view(state)), 0
        if args.action == "next":
            waiting = ledger.queue(state)
            return {"next": ledger.slim_task(waiting[0]) if waiting else None,
                    "active": [t["id"] for t in state["tasks"] if t["status"] == "active"]}, 0
        if args.action == "gate":
            result = ledger.gate(root, ledger.task_by_id(state, args.task))
            return result, 0 if result["ready"] else 1
        from atlas import Atlas
        return ledger.reconcile(root, state, Atlas.load(root, history=False).relevant), 0
    item = lead_for(root, args) if args.action == "add" else None
    with StateLock(root):
        state = ledger.read_state(root)
        if args.action == "add":
            task = ledger.add_task(root, state, args)
            if item:
                task["rule"] = item["rule"]
        else:
            task = ledger.task_by_id(state, args.task)
            if args.action == "start":
                ledger.start_task(root, state, task)
            elif args.action == "finish":
                ledger.finish_task(root, task, args.summary)
            elif args.action == "move":
                ledger.note(task, args.status, reason=redact(args.reason))
            elif args.action == "delivery":
                if task["status"] != "complete":
                    raise EvolveError("Record delivery only for a completed task.")
                task["delivery"] = {"status": args.status, "ref": redact(args.ref), "time": now(),
                                    "limit": "Recorded by the operator; verify remote status using the hosting tools."}
            else:
                pending = [c for c in task["checks"] if c["criterion"] == args.criterion and c["status"] == "running"]
                if not pending:
                    raise EvolveError("No running attempt for this criterion.")
                for check in pending:
                    check.update({"status": "interrupted", "recovery_reason": redact(args.reason), "completed": now()})
        ledger.save_state(root, state)
    result = ledger.receipt(task)
    if args.action == "finish":
        result["next"] = "Keep what a later session would otherwise rediscover: `learn --kind pitfall|decision|fact --text ... --file ...`."
    return result, 0


def lead_for(root, args) -> dict | None:
    """Fill what the operator left out from the lead they confirmed."""
    item = None
    if args.lead:
        from atlas import Atlas
        import scout as leads
        item = next((x for x in leads.scout(Atlas.load(root)) if x["id"] == args.lead), None)
        if item is None:
            raise EvolveError(f"No current lead {args.lead}.")
        args.title = args.title or f"{item['rule']} in {item['file']}"
        args.evidence = args.evidence or f"{item['file']}{':' + str(item['line']) if item['line'] else ''} {item['evidence']}"
        args.category = args.category or item["category"]
        args.impact, args.effort = args.impact or item["impact"], args.effort or item["effort"]
        args.confidence = args.confidence or item["confidence"]
        if not args.file and item["file"] != ".":
            args.file = [item["file"]]
    if not (args.title and args.evidence and args.category):
        raise EvolveError("Give --title, --evidence and --category, or --lead for a confirmed lead.")
    for field in ("impact", "effort", "risk"):
        setattr(args, field, getattr(args, field) or 3)
    args.confidence = args.confidence or "high"
    return item


def view(state: dict) -> dict:
    keys = ("goal", "delivery_mode", "baseline", "concluded")
    return {**{k: state[k] for k in keys if state.get(k)}, "tasks": [ledger.slim_task(t) for t in state["tasks"]],
            **({"lanes": state["lanes"]} if state["lanes"] else {})}


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments[:1] == ["bench"]:
        import bench
        return bench.main(arguments[1:])
    try:
        result, code = execute(parser().parse_args(arguments))
        text = result if isinstance(result, str) else json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        try:
            print(text)
        except UnicodeEncodeError:
            print(text.encode("ascii", "backslashreplace").decode("ascii"))
        return code
    except (EvolveError, OSError) as error:
        print(json.dumps({"error": redact(str(error))}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"error": "Interrupted. `doctor --repair` clears any check left running."}), file=sys.stderr)
        return 130


def interrupt(*unused) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    # Hosts end slow commands with SIGTERM. Unwind, so children and checkouts are cleaned up.
    signal.signal(signal.SIGTERM, interrupt)
    sys.exit(main())
