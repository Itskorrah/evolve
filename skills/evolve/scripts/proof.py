"""Ask whether a check can actually notice the change it is meant to protect.

`prove` runs the same check against the captured source from before the task, with
only the tests carried over. It must fail there and pass now. `probe` makes small
faults in the changed lines and reports the ones no check notices.
"""
from __future__ import annotations

from pathlib import Path
import re
import time

from common import (EvolveError, StateLock, file_hash, managed_path, now, redact_argv,
                    relative_path, run_command)
import ledger
import source
import worktrees

# Failures that say "this code did not exist yet" rather than "this behaved wrongly".
STRUCTURAL = re.compile(
    r"ImportError|ModuleNotFoundError|AttributeError: module|SyntaxError|IndentationError|Cannot find module|ERR_MODULE_NOT_FOUND"
    r"|error TS\d+|is not exported|undefined: |cannot find (?:symbol|package|function|value|type)|unresolved import"
    r"|error\[E\d+\]|could not compile|\[build failed\]|COMPILATION ERROR|no such file or directory|No such file"
    r"|collected 0 items|no tests ran|No tests found|command not found", re.I)


def captured_changes(root: Path, task: dict) -> tuple[str, dict]:
    if not worktrees.exists(root, task.get("base")):
        raise EvolveError("This task has no captured base. `start` records one; tasks started before 1.0 can be requeued and started again.")
    current = worktrees.capture(root, f"evolve: checking {task['id']}")
    return current, worktrees.changes(root, task["base"], current)


def prove(root: Path, args, command: list[str]) -> tuple[dict, int]:
    task = ledger.task_by_id(ledger.read_state(root), args.task)
    before = ledger.recorded_snapshot(root)
    current, changed = captured_changes(root, task)
    tests = sorted(set(args.test) | {n for n in changed if source.is_test(n)})
    for name in tests:
        relative_path(name)
    product = [n for n in changed if n not in tests]
    if not product:
        raise EvolveError("Nothing but tests changed since the task started, so there is no before and after to compare.")
    attempt = ledger.begin(root, args.task, args.criterion, "proof", before)
    log = f"{args.task}-{attempt}"
    proof = {"base": task["base"], "tests": {n: file_hash(root / n) for n in tests if (root / n).is_file()}}
    result = ledger.execute(root, command, args.timeout, log)
    try:
        if result["status"] != "pass":
            proof.update(verdict="failing", explanation="The check does not pass on the current source.")
        else:
            proof.update(counterfactual(root, task["base"], current, tests, args, command, log))
    except (EvolveError, OSError) as error:
        proof.update(verdict="inconclusive", explanation=f"The comparison could not run: {error}")
    if result["status"] == "pass" and proof["verdict"] not in ledger.PROVEN:
        result["status"] = "fail"
    view, code = ledger.complete(root, args.task, attempt, {
        "before": before, "after": ledger.recorded_snapshot(root), "timeout": args.timeout, **result, "proof": proof})
    view["explanation"] = proof["explanation"]
    view["carried_tests"] = tests
    if proof.get("base_tail"):
        view["base_output_tail"] = ledger.tail(proof["base_tail"], 12, 1500)
    return view, code


def counterfactual(root: Path, base: str, current: str, tests: list[str], args, command: list[str], log: str) -> dict:
    with worktrees.scratch(root, base, args.link) as checkout:
        worktrees.overlay(root, checkout, tests)
        old = ledger.execute(root, command, args.timeout, log + "-base", cwd=checkout, env=worktrees.isolated_environment(checkout))
    record = {"base_exit": old["exit_code"], "base_status": old["status"], "base_log": old["log"], "base_tail": old["tail"]}
    if old["status"] == "pass":
        return {**record, "verdict": "vacuous", "explanation":
                "The check also passes without the change, so it does not demonstrate it. Assert the behaviour that was wrong. "
                "If the check loads an installed copy of the project instead of the checkout, run it against source paths."}
    if old["status"] != "fail":
        return {**record, "verdict": "inconclusive", "explanation": f"The check ended with {old['status']} on the earlier source, which proves nothing either way."}
    if not STRUCTURAL.search(old["tail"]):
        return {**record, "verdict": "proven", "explanation": "The check fails on the source from before this task and passes now."}
    # A broken checkout looks the same as missing code. The current source must pass in one.
    with worktrees.scratch(root, current, args.link) as checkout:
        control = run_command(checkout, command, args.timeout, env=worktrees.isolated_environment(checkout))
    if control["status"] != "pass":
        return {**record, "verdict": "inconclusive", "explanation":
                "The check cannot run in an isolated checkout even with the current source, probably because it needs ignored files. "
                "Name them with --link, for example --link .venv.", "base_tail": ledger.tail(control["output"], 12)}
    return {**record, "verdict": "structural", "explanation":
            "The earlier source could not run the check at all. That is expected for a new interface; for a defect, "
            "write a check that reaches the old behaviour and fails on its result."}


# --- Mutation probes -------------------------------------------------------------

COMMON_SWAPS = [
    (r"(?<![=!<>])==(?!=)", "!="), (r"(?<![=!])!=(?!=)", "=="), (r"<=", "<"), (r"(?<![=>-])>=(?!=)", ">"),
    (r"(?<=\s)<(?=\s)", "<="), (r"(?<=\s)>(?=\s)", ">="), (r"(?<=[\w)\]] )\+(?= [\w(\"'])", "-"),
    (r"(?<=[\w)\]] )-(?= [\w(])", "+"), (r"(?<=[\w)\]] )\*(?= [\w(])", "+"),
    (r"(?<![\w.])\d+(?![\w.])", lambda m: str(int(m.group()) + 1)),
]
C_SWAPS = [(r"===", "!=="), (r"!==", "==="), (r"&&", "||"), (r"\|\|", "&&"), (r"\btrue\b", "false"), (r"\bfalse\b", "true"),
           (r"(?<![\w)\]])!(?=[\w(])", "")]
PYTHON_SWAPS = [(r"\band\b", "or"), (r"\bor\b", "and"), (r"\bis not\b", "is"), (r"\bnot in\b", "in"), (r"\bnot (?!in\b)", ""),
                (r"\bTrue\b", "False"), (r"\bFalse\b", "True"), (r"(?<=\breturn )(?!None\b)\S.*$", "None")]


def mutants(path: str, text: str, lines: set[int]) -> list[dict]:
    """One-token faults on the chosen lines, outside strings and comments."""
    lang = source.language(path)
    if lang is None or lang == "Shell":
        return []
    masked = source.mask(text, lang).split("\n")
    original = text.split("\n")
    swaps = COMMON_SWAPS + (PYTHON_SWAPS if lang == "Python" else C_SWAPS)
    found = []
    for number in sorted(lines):
        if not 1 <= number <= len(masked) or re.match(r"\s*(?:import|from|use|package|#include)\b", masked[number - 1]):
            continue
        line = original[number - 1]
        for pattern, replacement in swaps:
            for match in re.finditer(pattern, masked[number - 1]):
                new = replacement(match) if callable(replacement) else replacement
                end = len(line.rstrip("\r")) if pattern.endswith("$") else match.end()
                changed = line[:match.start()] + new + line[end:]
                candidate = "\n".join([*original[:number - 1], changed, *original[number:]])
                if changed == line or (lang == "Python" and source.parse_python(candidate) is None):
                    continue
                found.append({"file": path, "line": number, "was": line.strip()[:160], "became": changed.strip()[:160], "text": candidate})
    return found


def spread(candidates: list[dict], limit: int) -> list[dict]:
    """Take one fault per line before a second on any line, spaced across the change."""
    groups: dict = {}
    for item in candidates:
        groups.setdefault((item["file"], item["line"]), []).append(item)
    ordered = []
    for depth in range(max(map(len, groups.values()), default=0)):
        layer = [g[depth] for g in groups.values() if depth < len(g)]
        room = limit - len(ordered)
        if len(layer) > room:
            layer = [layer[int(i * len(layer) / room)] for i in range(room)]
        ordered += layer
        if len(ordered) >= limit:
            break
    return ordered


def probe(root: Path, args, command: list[str]) -> tuple[dict, int]:
    task = ledger.task_by_id(ledger.read_state(root), args.task)
    snapshot = ledger.recorded_snapshot(root)
    current, changed = captured_changes(root, task)
    candidates = []
    for name, entry in changed.items():
        path = managed_path(root, name) if entry["status"] != "D" else None
        if path is None or source.is_test(name) or entry.get("binary") or (args.file and name not in args.file) or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="surrogateescape")
        candidates += mutants(name, text, set(worktrees.added_lines(root, task["base"], current, name)))
    chosen = spread(candidates, args.max)
    if not chosen:
        raise EvolveError("No changed product lines offer a supported mutation. Review the assertions by reading them.")
    killed, survived, started = 0, [], time.monotonic()
    with worktrees.scratch(root, current, args.link) as checkout:
        env = worktrees.isolated_environment(checkout)
        control = run_command(checkout, command, args.timeout, env=env)
        if control["status"] != "pass":
            raise EvolveError("The check does not pass in an isolated checkout of the current source, so faults cannot be judged. "
                              "It may need ignored files (--link). Output: " + ledger.tail(control["output"], 8, 800))
        limit = min(args.timeout, max(10.0, control["seconds"] * 4))
        for item in chosen:
            remaining = args.budget - (time.monotonic() - started)
            # Never start a run that the budget would cut short: that is not a noticed fault.
            if remaining < control["seconds"] * 1.2:
                break
            target = checkout / item["file"]
            original = target.read_bytes()
            target.write_bytes(item["text"].encode("utf-8", errors="surrogateescape"))
            try:
                outcome = run_command(checkout, command, min(limit, max(1.0, remaining)), env=env)
            finally:
                target.write_bytes(original)
            if outcome["status"] == "timeout" and remaining < limit:
                break
            if outcome["status"] == "pass":
                survived.append({k: item[k] for k in ("file", "line", "was", "became")})
            else:
                killed += 1
    if not killed and not survived:
        raise EvolveError(f"One run of this command takes {control['seconds']:.0f}s, so no fault fits in the {args.budget:g}s budget. "
                          "Name a narrower test command or raise --budget.")
    record = {"time": now(), "fingerprint": snapshot["fingerprint"], "argv": redact_argv(command),
              "killed": killed, "survived": survived, "available": len(candidates)}
    with StateLock(root):
        state = ledger.read_state(root)
        ledger.task_by_id(state, args.task).setdefault("probes", []).append(record)
        ledger.save_state(root, state)
    failed = args.max_survivors is not None and len(survived) > args.max_survivors
    return {"task": args.task, "tried": killed + len(survived), "seconds": round(time.monotonic() - started), "available": len(candidates), "noticed": killed, "unnoticed": [f"{m['file']}:{m['line']}: {m['was']}  →  {m['became']}" for m in survived],
            "meaning": "Each unnoticed fault is a changed line whose behaviour no check pins down. Strengthen the assertion, or confirm the fault is equivalent."
                       if survived else "The check noticed every sampled fault. This samples small faults; it is not a guarantee."}, 1 if failed else 0
