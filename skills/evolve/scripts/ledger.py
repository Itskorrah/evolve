"""Durable tasks, evidence and gates. State records work; it never grants permission."""
from __future__ import annotations

from pathlib import Path
import re
import shlex

from common import (WORKSPACE, EvolveError, StateLock, atomic_json, changed_paths, file_hash,
                    git, load_json, load_manifest, managed_path, now, process_alive, redact, redact_argv,
                    relative_path, run_command, runner_identity, runner_stopped, snapshot,
                    store_manifest)
import worktrees

CATEGORIES = ("correctness", "security", "performance", "architecture", "product", "design",
              "tests", "dependencies", "tooling", "docs")
CONFIDENCE = {"high": 1.0, "medium": 0.6, "low": 0.25}
DELIVERY_MODES = ("local", "commit", "pr", "merge")
TASK_STATUSES = {"queued", "active", "complete", "blocked", "deferred", "rejected"}
CHECK_STATUSES = {"running", "pass", "fail", "timeout", "error", "incomplete", "interrupted"}
CRITERION = re.compile(r"[a-z][a-z0-9-]{0,63}")
STATE = WORKSPACE + "/state.json"
PROVEN = {"proven", "structural"}
STALL_LIMIT = 3


# --- Persistence -----------------------------------------------------------------

def origin(root: Path) -> list[str]:
    """Root commits identify a repository wherever it is checked out."""
    return sorted(git(root, "rev-list", "--max-parents=0", "HEAD", allow_failure=True).decode().split())


def new_state(root: Path, goal: str, delivery: str) -> dict:
    return {"version": 2, "project": str(root), "origin": origin(root), "goal": redact(goal),
            "delivery_mode": delivery, "created": now(), "baseline": recorded_snapshot(root),
            "tasks": [], "lanes": [], "concluded": None}


def read_state(root: Path) -> dict:
    path = managed_path(root, STATE)
    if not path.is_file():
        raise EvolveError("No Evolve state. Run init first.")
    state = load_json(path)
    invalid = "State version/project is invalid. Do not overwrite it; reconcile or recover a backup."
    if state.get("version") not in (1, 2) or not isinstance(state.get("tasks"), list):
        raise EvolveError(invalid)
    if state.get("project") != str(root):
        if not state.get("origin") or state["origin"] != origin(root):
            raise EvolveError(invalid + " This ledger belongs to a different repository.")
        state["project"] = str(root)
    validate_state(state)
    if state["version"] == 1:
        state = upgrade(root, state)
    return state


def upgrade(root: Path, state: dict) -> dict:
    """Version 1 kept raw output inline; keep only its tail and add the new fields."""
    state.update({"version": 2, "origin": origin(root), "lanes": [], "concluded": None, "upgraded_from": 1})
    for task in state["tasks"]:
        for check in task["checks"]:
            if "output" in check:
                check["tail"] = tail(check.pop("output"), 20)
    return state


def save_state(root: Path, state: dict) -> None:
    if state.pop("upgraded_from", None):
        backup = managed_path(root, WORKSPACE + "/state.v1.json")
        if not backup.exists():
            backup.write_bytes(managed_path(root, STATE).read_bytes())
    state["updated"] = now()
    atomic_json(managed_path(root, STATE), state)


def validate_state(state: dict) -> None:
    def need(condition) -> None:
        if not condition:
            raise EvolveError("State task/check structure is invalid. Preserve state.json and recover a verified backup; do not overwrite evidence.")

    def snap(value) -> bool:
        return (isinstance(value, dict) and isinstance(value.get("fingerprint"), str)
                and bool(re.fullmatch(r"[0-9a-f]{64}", value["fingerprint"])))

    need(isinstance(state.get("goal"), str) and state.get("delivery_mode") in DELIVERY_MODES and snap(state.get("baseline")))
    need(isinstance(state.get("lanes", []), list))
    for lane in state.get("lanes", []):
        need(isinstance(lane, dict) and all(isinstance(lane.get(k), str) for k in ("name", "task", "base", "status")))
        need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}", lane["name"]))
    identifiers = set()
    for task in state["tasks"]:
        need(isinstance(task, dict))
        identifier = task.get("id")
        need(isinstance(identifier, str) and re.fullmatch(r"E[0-9]{3,}", identifier) and identifier not in identifiers)
        identifiers.add(identifier)
        need(task.get("status") in TASK_STATUSES and task.get("category") in CATEGORIES and task.get("confidence") in CONFIDENCE)
        need(all(type(task.get(k)) is int and 1 <= task[k] <= 5 for k in ("impact", "effort", "risk")))
        need(all(isinstance(task.get(k), str) for k in ("title", "evidence")))
        for field in ("criteria", "files", "depends_on"):
            need(isinstance(task.get(field), list) and all(isinstance(x, str) for x in task[field]))
        need(task["criteria"] and len(set(task["criteria"])) == len(task["criteria"]))
        need(all(CRITERION.fullmatch(c) for c in task["criteria"]))
        for name in task["files"]:
            relative_path(name)
        need(isinstance(task.get("checks"), list) and isinstance(task.get("history"), list))
        for check in task["checks"]:
            need(isinstance(check, dict) and check.get("criterion") in task["criteria"])
            need(check.get("kind") in {"command", "observation", "proof"} and check.get("status") in CHECK_STATUSES)
            need(snap(check.get("before")) and snap(check.get("after")))
            need(check["status"] != "running" or isinstance(check.get("id"), str))
            need(check["kind"] != "proof" or check["status"] == "running" or isinstance(check.get("proof"), dict))
            for field in ("artifact", "log"):
                if check.get(field):
                    relative_path(check[field])
            if check.get("artifact"):
                need(isinstance(check.get("artifact_sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", check["artifact_sha256"]))
    for task in state["tasks"]:
        need(all(d in identifiers and d != task["id"] for d in task["depends_on"]))
    resolved, remaining = set(), list(state["tasks"])
    while remaining:
        ready = [t for t in remaining if set(t["depends_on"]) <= resolved]
        if not ready:
            raise EvolveError("State dependencies contain a cycle. Preserve the ledger and correct the recorded dependencies.")
        resolved.update(t["id"] for t in ready)
        remaining = [t for t in remaining if t["id"] not in resolved]


def recorded_snapshot(root: Path) -> dict:
    manifest: dict = {}
    current = snapshot(root, manifest=manifest)
    store_manifest(root, current["fingerprint"], manifest)
    return {"revision": current["revision"], "fingerprint": current["fingerprint"], "time": current["time"]}


def prune_manifests(root: Path, state: dict) -> None:
    keep = {state["baseline"]["fingerprint"]}
    for task in state["tasks"]:
        keep.update(c["after"]["fingerprint"] for c in task["checks"])
    folder = managed_path(root, WORKSPACE + "/manifests")
    for path in folder.glob("*.json.gz") if folder.is_dir() else ():
        if path.name.split(".")[0] not in keep:
            path.unlink(missing_ok=True)


# --- Queries ---------------------------------------------------------------------

def tail(text: str, lines: int, characters: int = 4000) -> str:
    kept = text.rstrip().splitlines()[-lines:]
    return "\n".join(kept)[-characters:]


def task_by_id(state: dict, identifier: str) -> dict:
    for task in state["tasks"]:
        if task["id"] == identifier:
            return task
    raise EvolveError(f"Unknown task: {identifier}")


def eligible(state: dict, task: dict) -> bool:
    return all(task_by_id(state, d)["status"] == "complete" for d in task["depends_on"])


def priority(task: dict) -> float:
    return round(task["impact"] * CONFIDENCE[task["confidence"]] / task["effort"], 3)


def queue(state: dict) -> list[dict]:
    tasks = [t for t in state["tasks"] if t["status"] == "queued" and eligible(state, t)]
    return sorted(tasks, key=lambda t: (-priority(t), t["risk"], t["id"]))


def latest(task: dict, criterion: str) -> dict | None:
    return next((c for c in reversed(task["checks"]) if c["criterion"] == criterion), None)


def changed_since(root: Path, fingerprint: str, current: dict) -> list[str] | None:
    """Files differing between a recorded snapshot and now; None if it was not retained."""
    old, new = load_manifest(root, fingerprint), load_manifest(root, current["fingerprint"])
    return None if old is None or new is None else changed_paths(old, new)


def named(paths: list[str], limit: int = 4) -> str:
    return ", ".join(paths[:limit]) + (f" and {len(paths) - limit} more" if len(paths) > limit else "")


def proof_of(root: Path, task: dict) -> dict | None:
    """The newest proof whose tests are still the ones that failed before the change."""
    for check in reversed(task["checks"]):
        proof = check.get("proof")
        if check["status"] == "pass" and proof and proof.get("verdict") in PROVEN and all(
                (managed_path(root, n)).is_file() and file_hash(managed_path(root, n)) == h
                for n, h in proof.get("tests", {}).items()):
            return check
    return None


def gate(root: Path, task: dict, current: dict | None = None) -> dict:
    current = current or recorded_snapshot(root)
    reasons, advice = [], []
    for criterion in task["criteria"]:
        check = latest(task, criterion)
        if check is None:
            reasons.append(f"{criterion}: no evidence")
            continue
        if check["status"] != "pass":
            reasons.append(f"{criterion}: latest result is {check['status']}")
        if check["before"]["fingerprint"] != check["after"]["fingerprint"]:
            reasons.append(f"{criterion}: command changed the source snapshot")
        if check["after"]["fingerprint"] != current["fingerprint"]:
            changed = changed_since(root, check["after"]["fingerprint"], current)
            reasons.append(f"{criterion}: evidence is stale after source changes" + (f" ({named(changed)})" if changed else ""))
        if check.get("artifact"):
            artifact = managed_path(root, check["artifact"])
            if not artifact.is_file() or file_hash(artifact) != check["artifact_sha256"]:
                reasons.append(f"{criterion}: inspected artifact is missing or changed")
    proof = proof_of(root, task)
    strength = "proven" if proof and proof["proof"]["verdict"] == "proven" else (
        "structural" if proof else ("checked" if any(c["kind"] == "command" and c["status"] == "pass" for c in task["checks"]) else "observed"))
    if task.get("require_proof") and not proof:
        reasons.append("proof required: use `prove` so a check fails on the source from before the change and passes now")
    elif not proof and task["category"] in {"correctness", "security"}:
        advice.append("No check has been shown to fail without this change. `prove` runs it against the captured base.")
    probe = (task.get("probes") or [None])[-1]
    if probe and probe["survived"]:
        advice.append(f"{len(probe['survived'])} of {probe['killed'] + len(probe['survived'])} probe mutations went unnoticed; see `probe`.")
    return {"task": task["id"], "ready": not reasons, "strength": strength, "reasons": reasons, "advice": advice,
            "snapshot": current, "limit": "Fresh evidence does not establish test adequacy or the truth of an observation."}


def stalled(task: dict, criterion: str) -> int:
    """Consecutive unsuccessful attempts at one criterion."""
    count = 0
    for check in reversed([c for c in task["checks"] if c["criterion"] == criterion]):
        if check["status"] == "pass":
            break
        count += check["status"] in {"fail", "timeout", "error"}
    return count


def slim_check(check: dict) -> dict:
    keys = ("id", "kind", "criterion", "status", "exit_code", "seconds", "log", "artifact", "detail")
    slim = {k: check[k] for k in keys if check.get(k) is not None}
    if check.get("argv"):
        slim["command"] = shlex.join(check["argv"])
    if check.get("proof"):
        slim["verdict"] = check["proof"]["verdict"]
    return slim


def slim_task(task: dict) -> dict:
    """The parts worth spending an agent's context on."""
    keys = ("id", "title", "status", "category", "impact", "effort", "risk", "confidence", "criteria",
            "files", "depends_on", "evidence", "require_proof", "lead", "summary", "delivery")
    slim = {k: task[k] for k in keys if task.get(k) not in (None, [], False)}
    slim["delivery"] = task.get("delivery")
    slim["checks"] = [slim_check(c) for c in task["checks"]]
    reason = task["history"][-1].get("reason") if task["history"] else None
    if reason:
        slim["reason"] = reason
    return slim


def receipt(task: dict) -> dict:
    """Confirm a transition without repeating what the caller just supplied."""
    keys = ("id", "title", "status", "criteria", "files", "summary", "strength")
    return {**{k: task[k] for k in keys if task.get(k)}, "delivery": task.get("delivery")}


# --- Transitions -----------------------------------------------------------------

def note(task: dict, status: str, **extra) -> None:
    task["status"] = status
    task["history"].append({"time": now(), "status": status, **extra})


def add_task(root: Path, state: dict, args) -> dict:
    criteria = list(dict.fromkeys(args.criterion))
    if any(not CRITERION.fullmatch(c) for c in criteria):
        raise EvolveError("Criteria must be lowercase labels such as regression, integration or review.")
    for path in args.file:
        relative_path(path)
    dependencies = list(dict.fromkeys(args.depends_on))
    for dependency in dependencies:
        task_by_id(state, dependency)
    if args.lead and any(t.get("lead") == args.lead for t in state["tasks"]):
        raise EvolveError(f"Lead {args.lead} already has a task.")
    task = {"id": f"E{max((int(t['id'][1:]) for t in state['tasks']), default=0) + 1:03d}",
            "title": redact(args.title), "evidence": redact(args.evidence), "category": args.category,
            "impact": args.impact, "effort": args.effort, "risk": args.risk, "confidence": args.confidence,
            "criteria": criteria, "files": list(args.file), "depends_on": dependencies,
            "require_proof": args.require_proof, "lead": args.lead, "base": None,
            "checks": [], "probes": [], "history": [], "delivery": None}
    note(task, "queued")
    state["tasks"].append(task)
    state["concluded"] = None
    return task


def start_task(root: Path, state: dict, task: dict) -> None:
    if task["status"] != "queued" or not eligible(state, task):
        raise EvolveError("Only an eligible queued task can start; complete dependencies first.")
    for other in state["tasks"]:
        if other["status"] == "active" and set(other["files"]) & set(task["files"]):
            raise EvolveError(f"Active task {other['id']} owns an overlapping file scope.")
    # Work resumed after a block keeps its original "before"; a reopened task gets a new one.
    previous = [h["status"] for h in task["history"] if h["status"] != "queued"]
    resumed = previous and previous[-1] != "complete" and worktrees.exists(root, task.get("base"))
    if not resumed:
        task["base"] = worktrees.capture(root, f"evolve: before {task['id']}", f"refs/evolve/base/{task['id']}")
    note(task, "active")
    state["concluded"] = None


def finish_task(root: Path, task: dict, summary: str) -> dict:
    if task["status"] != "active":
        raise EvolveError("Only an active task can finish.")
    result = gate(root, task)
    if not result["ready"]:
        raise EvolveError("Task cannot finish: " + "; ".join(result["reasons"]))
    task["summary"] = redact(summary)
    task["strength"] = result["strength"]
    task["verified_snapshot"] = result["snapshot"]
    note(task, "complete")
    return result


def conclude(root: Path, state: dict, reason: str) -> None:
    open_tasks = [t["id"] for t in state["tasks"] if t["status"] == "active"] + [t["id"] for t in queue(state)]
    if open_tasks:
        raise EvolveError("Cannot conclude with executable work: " + ", ".join(open_tasks) + ". Finish it, or move it with a reason.")
    state["concluded"] = {"time": now(), "reason": redact(reason), "fingerprint": recorded_snapshot(root)["fingerprint"]}


# --- Evidence --------------------------------------------------------------------

def begin(root: Path, task_id: str, criterion: str, kind: str, before: dict, statuses=("active",)) -> str:
    """Register the attempt first, so an interrupted check can never look like a pass."""
    with StateLock(root):
        state = read_state(root)
        task = task_by_id(state, task_id)
        if task["status"] not in statuses:
            raise EvolveError("Start the task before recording evidence.")
        if criterion not in task["criteria"]:
            raise EvolveError("Criterion is not registered on the task.")
        if any(c["criterion"] == criterion and c["status"] == "running" for c in task["checks"]):
            raise EvolveError("This criterion already has a running check. Wait for it or recover an abandoned attempt explicitly.")
        attempt = f"C{len(task['checks']) + 1:04d}"
        task["checks"].append({"id": attempt, "kind": kind, "criterion": criterion, "status": "running",
                               "before": before, "after": before, "time": now(), **runner_identity()})
        save_state(root, state)
    return attempt


def complete(root: Path, task_id: str, attempt: str, result: dict) -> tuple[dict, int]:
    with StateLock(root):
        state = read_state(root)
        task = task_by_id(state, task_id)
        pending = next(c for c in task["checks"] if c.get("id") == attempt)
        if pending["status"] != "running":
            raise EvolveError("Attempt was recovered/interrupted; its late result cannot supply a pass.")
        pending.update(result)
        pending["completed"] = now()
        save_state(root, state)
        prune_manifests(root, state)
        failures = stalled(task, pending["criterion"])
    view = slim_check(pending)
    if pending.get("tail"):
        view["output_tail"] = pending["tail"] if pending["status"] != "pass" else tail(pending["tail"], 3)
    if pending.get("output_truncated"):
        view["output_truncated"] = True
    if pending["before"]["fingerprint"] != pending["after"]["fingerprint"]:
        view["warning"] = "The command changed the source; rerun it against a stable tree."
    if failures >= STALL_LIMIT:
        view["advice"] = (f"{failures} consecutive failures on {pending['criterion']}. Record what was ruled out with `learn --kind pitfall`, "
                          "then test a different hypothesis or compare alternatives with `lane open`.")
    return view, 0 if pending["status"] == "pass" else 1


def write_log(root: Path, name: str, output: str) -> str:
    relative = f"{WORKSPACE}/logs/{name}.log"
    path = managed_path(root, relative)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(output, encoding="utf-8")
    return relative


def execute(root: Path, command: list[str], timeout: float, log: str, cwd: Path | None = None, **options) -> dict:
    """Run an argv; keep the full output on disk and only its tail in the ledger."""
    try:
        result = run_command(cwd or root, command, timeout, **options)
    except EvolveError as error:
        result = {"argv": redact_argv(command), "exit_code": None, "status": "error", "seconds": 0,
                  "output": redact(str(error)), "output_truncated": False}
    output = result.pop("output")
    result["log"] = write_log(root, log, output)
    result["tail"] = tail(output, 40)
    result["replayable"] = result["argv"] == list(command)
    return result


def run_check(root: Path, task_id: str, criterion: str, command: list[str], timeout: float, statuses=("active",)) -> tuple[dict, int]:
    before = recorded_snapshot(root)
    attempt = begin(root, task_id, criterion, "command", before, statuses)
    result = execute(root, command, timeout, f"{task_id}-{attempt}")
    return complete(root, task_id, attempt, {"before": before, "after": recorded_snapshot(root), "timeout": timeout, **result})


def observe(root: Path, args) -> tuple[dict, int]:
    before = recorded_snapshot(root)
    attempt = begin(root, args.task, args.criterion, "observation", before)
    try:
        artifact = managed_path(root, args.artifact)
        if not artifact.is_file():
            raise EvolveError("Observation requires an existing project-relative artifact.")
        result = {"status": args.outcome, "detail": redact(args.detail), "artifact": args.artifact,
                  "artifact_sha256": file_hash(artifact)}
    except (EvolveError, OSError) as error:
        result = {"status": "error", "detail": redact(str(error))}
    return complete(root, args.task, attempt, {**result, "before": before, "after": recorded_snapshot(root)})


def recheck(root: Path, task_id: str | None) -> tuple[dict, int]:
    """Replay recorded checks whose evidence is stale; reopen completed work that regressed."""
    if git(root, "ls-files", "--", WORKSPACE).strip():
        raise EvolveError(f"{WORKSPACE}/ is tracked by Git, so its recorded commands may not be yours. Untrack it before replaying them.")
    state = read_state(root)
    tasks = [task_by_id(state, task_id)] if task_id else [t for t in state["tasks"] if t["status"] == "complete"]
    current = recorded_snapshot(root)
    results, ran, manual, judged = [], {}, [], []
    for task in tasks:
        if task["status"] not in {"active", "complete"}:
            raise EvolveError("Only active or completed tasks have checks to replay.")
        for criterion in task["criteria"]:
            check = next((c for c in reversed(task["checks"]) if c["criterion"] == criterion and c["kind"] != "observation" and c.get("replayable")), None)
            newest = latest(task, criterion)
            if newest and newest["status"] == "pass" and newest["after"]["fingerprint"] == current["fingerprint"]:
                judged.append((task["id"], current["fingerprint"]))
                continue
            if check is None:
                if newest:
                    manual.append(f"{task['id']}/{criterion}")
                continue
            before, timeout = recorded_snapshot(root), check.get("timeout", 120)
            # A result is evidence only for the source it ran on, so an earlier replay
            # is shared only while that source is unchanged.
            key = (tuple(check["argv"]), timeout, before["fingerprint"])
            attempt = begin(root, task["id"], criterion, "command", before, ("active", "complete"))
            if key not in ran:
                result = execute(root, check["argv"], timeout, f"{task['id']}-{attempt}")
                current = recorded_snapshot(root)
                ran[key] = {"before": before, "after": current, "timeout": timeout, **result}
            view, _ = complete(root, task["id"], attempt, dict(ran[key]))
            results.append({"task": task["id"], **view})
            judged.append((task["id"], ran[key]["after"]["fingerprint"]))
    failed = sorted({r["task"] for r in results if r["status"] != "pass"})
    reopened = []
    with StateLock(root):
        state = read_state(root)
        for identifier in failed:
            task = task_by_id(state, identifier)
            if task["status"] == "complete":
                note(task, "queued", reason="Regressed: a recorded check no longer passes.")
                state["concluded"] = None
                reopened.append(identifier)
        save_state(root, state)
    # A replayed command that edits the source leaves earlier results describing old source.
    moved = sorted({identifier for identifier, seen in judged if seen != current["fingerprint"]} - set(failed))
    report = {"replayed": results, "commands_run": len(ran), "reopened": reopened, "needs_reinspection": manual}
    if moved:
        report["source_changed_during_replay"] = moved
    return report, 1 if failed or moved else 0


# --- Reconciliation and recovery -------------------------------------------------

def reconcile(root: Path, state: dict, relevant) -> dict:
    """Separate completed work the source changes could affect from unrelated drift.

    `relevant(files)` returns the files a task's outcome depends on.
    """
    current = recorded_snapshot(root)
    affected, drifted = {}, []
    for task in state["tasks"]:
        if task["status"] != "complete" or gate(root, task, current)["ready"]:
            continue
        prints = {c["after"]["fingerprint"] for c in (latest(task, n) for n in task["criteria"]) if c}
        changes = [changed_since(root, p, current) for p in prints]
        if not changes or None in changes or not task["files"]:
            affected[task["id"]] = ["evidence cannot be compared"] if None in changes or not changes else sorted(set().union(*changes))
            continue
        touched = sorted(set().union(*changes) & relevant(task["files"]))
        if touched:
            affected[task["id"]] = touched
        else:
            drifted.append(task["id"])
    return {"snapshot": current,
            "source_changed_since_baseline": current["fingerprint"] != state["baseline"]["fingerprint"],
            "active": [t["id"] for t in state["tasks"] if t["status"] == "active"],
            "completed_with_stale_evidence": sorted(affected), "affected_by": affected,
            "completed_unaffected_by_changes": drifted,
            "instruction": "Run `recheck` to replay recorded checks. This report does not rewrite history."}


def repair(root: Path, apply: bool) -> list[str]:
    """Clear only leftovers whose runner verifiably stopped on this machine."""
    actions = []
    lock = managed_path(root, WORKSPACE + "/lock")
    if lock.exists():
        try:
            record = load_json(lock)
        except EvolveError:
            record = {}
        if runner_stopped(record):
            actions.append("remove the lock left by a stopped writer")
            if apply:
                lock.unlink(missing_ok=True)
        else:
            return ["state is locked by a writer that is running or cannot be verified; confirm it stopped before removing .evolve/lock"]
    if not managed_path(root, STATE).exists():
        return actions
    state = read_state(root)
    abandoned = [(t["id"], c["id"]) for t in state["tasks"] for c in t["checks"] if c["status"] == "running" and runner_stopped(c)]
    if abandoned:
        actions.append("mark abandoned checks interrupted: " + ", ".join(f"{t}/{c}" for t, c in abandoned))
        if apply:
            with StateLock(root):
                state = read_state(root)
                for task in state["tasks"]:
                    for check in task["checks"]:
                        if (task["id"], check.get("id")) in abandoned and check["status"] == "running":
                            check.update({"status": "interrupted", "recovery_reason": "Runner process has stopped.", "completed": now()})
                save_state(root, state)
    scratch = managed_path(root, WORKSPACE + "/scratch")
    leftovers = [p for p in (scratch.iterdir() if scratch.is_dir() else ())
                 if p.name.split("-")[0].isdigit() and not process_alive(int(p.name.split("-")[0]))]
    if leftovers:
        actions.append(f"remove {len(leftovers)} leftover scratch checkout(s)")
        if apply:
            for path in leftovers:
                worktrees.remove_worktree(root, path)
    return actions
