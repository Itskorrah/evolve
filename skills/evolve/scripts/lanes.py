"""Isolated implementation lanes: parallel work, or competing answers to one problem.

A lane is a detached checkout of the project as it stood when the lane opened,
uncommitted work included. Nothing reaches the project until `take` merges it, and
a merge that conflicts changes nothing.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import tempfile

from common import WORKSPACE, EvolveError, StateLock, git, managed_path, now, run_command
import ledger
import source
import worktrees


def folder(root: Path, name: str) -> Path:
    return managed_path(root, f"{WORKSPACE}/lanes/{name}")


def find(state: dict, name: str) -> dict:
    lane = next((x for x in state["lanes"] if x["name"] == name and x["status"] == "open"), None)
    if lane is None:
        raise EvolveError(f"No open lane named {name}.")
    return lane


def open_lane(root: Path, args) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,40}", args.name):
        raise EvolveError("Lane names use letters, digits and hyphens.")
    name = f"{args.task}-{args.name}"
    with StateLock(root):
        state = ledger.read_state(root)
        if ledger.task_by_id(state, args.task)["status"] != "active":
            raise EvolveError("Start the task before opening lanes for it.")
        if any(x["name"] == name for x in state["lanes"]):
            raise EvolveError(f"Lane {name} was already used. Choose another name.")
        base = worktrees.capture(root, f"evolve: lane {name}", f"refs/evolve/lane/{name}")
        path = worktrees.add_worktree(root, f"{WORKSPACE}/lanes/{name}", base, args.link)
        lane = {"name": name, "task": args.task, "base": base, "status": "open", "approach": args.approach, "created": now()}
        state["lanes"].append(lane)
        ledger.save_state(root, state)
    return {"lane": name, "path": str(path), "approach": args.approach,
            "instruction": "Edit only inside this path. Compare lanes with `lane compare`, then `lane take` the one worth keeping."}


def contents(root: Path, lane: dict) -> tuple[str, dict]:
    path = folder(root, lane["name"])
    if not path.is_dir():
        raise EvolveError(f"The checkout for {lane['name']} is missing. Close the lane and open another.")
    commit = worktrees.capture(path, f"evolve: result of {lane['name']}", workspace=root)
    return commit, worktrees.changes(root, lane["base"], commit)


def size(changed: dict) -> dict:
    product = {n: c for n, c in changed.items() if not source.is_test(n)}
    return {"files": sorted(changed), "product_lines": sum(c["added"] + c["removed"] for c in product.values()),
            "test_lines": sum(c["added"] + c["removed"] for n, c in changed.items() if n not in product)}


def listing(root: Path, state: dict) -> dict:
    return {"lanes": [{"lane": x["name"], "task": x["task"], "status": x["status"], "approach": x.get("approach"),
                       **({"path": str(folder(root, x["name"])), **size(contents(root, x)[1])}
                          if x["status"] == "open" and folder(root, x["name"]).is_dir() else {})} for x in state["lanes"]]}


def compare(root: Path, args, command: list[str]) -> tuple[dict, int]:
    """Judge every lane by the same command and the same project tests."""
    state = ledger.read_state(root)
    chosen = [x for x in state["lanes"] if x["task"] == args.task and x["status"] == "open"]
    if not chosen:
        raise EvolveError("This task has no open lanes.")
    task = ledger.task_by_id(state, args.task)
    # The project's tests, old and new, replace each lane's own copies, so no lane can
    # pass by weakening or deleting one. Tests that only a lane has stay in that lane.
    current = worktrees.capture(root, "evolve: comparing lanes")
    shared = [n for n, c in worktrees.changes(root, task["base"], current).items() if source.is_test(n) and c["status"] != "D"]
    results = []
    for lane in chosen:
        commit, changed = contents(root, lane)
        dropped = {n for n, c in worktrees.changes(root, lane["base"], current).items() if c["status"] == "D"}
        restored = [n for n, c in worktrees.changes(root, commit, current).items()
                    if source.is_test(n) and (c["status"] != "D" or n in dropped)]
        with worktrees.scratch(root, commit, args.link) as checkout:
            worktrees.overlay(root, checkout, restored)
            outcome = run_command(checkout, command, args.timeout, env=worktrees.isolated_environment(checkout))
        log = ledger.write_log(root, f"lane-{lane['name']}", outcome["output"])
        entry = {"lane": lane["name"], "approach": lane.get("approach"), "status": outcome["status"], "seconds": outcome["seconds"],
                 **size(changed), "log": log}
        overruled = sorted(set(restored) & set(changed))
        if overruled:
            entry["lane_test_edits_ignored"] = overruled
        if outcome["status"] != "pass":
            entry["output_tail"] = ledger.tail(outcome["output"], 12, 1500)
        results.append(entry)
    results.sort(key=lambda r: (r["status"] != "pass", r["product_lines"]))
    passing = [r["lane"] for r in results if r["status"] == "pass"]
    return {"task": args.task, "shared_tests": shared, "lanes": results, "passing": passing,
            "limit": "Ordered by result, then by smaller change. Size and speed do not decide correctness or maintainability; read the candidates."}, 0 if passing else 1


def take(root: Path, name: str) -> dict:
    """Merge a lane's changes into the project's working tree, all or nothing."""
    with StateLock(root):
        state = ledger.read_state(root)
        lane = find(state, name)
        commit, changed = contents(root, lane)
        if not changed:
            raise EvolveError("The lane has no changes to take.")
        here = worktrees.changes(root, lane["base"], worktrees.capture(root, "evolve: before taking a lane"))
        writes, copies, conflicts = {}, [], []
        path = folder(root, name)
        for file, entry in changed.items():
            managed_path(root, file)
            if file not in here:
                # A file Git ignores here is invisible to the comparison but still the user's.
                (conflicts if entry["status"] == "A" and (root / file).exists() else copies).append(file)
                continue
            merged = merge(root, lane["base"], file, path) if entry["status"] == here[file]["status"] == "M" and not entry["binary"] else None
            if merged is None:
                conflicts.append(file)
            else:
                writes[file] = merged
        if conflicts:
            raise EvolveError("The lane and the project changed the same content; nothing was written. Combine by hand: "
                              + ", ".join(f"{WORKSPACE}/lanes/{name}/{f}" for f in conflicts))
        worktrees.overlay(path, root, copies)
        for file, data in writes.items():
            (root / file).write_bytes(data)
        lane.update(status="taken", closed=now())
        ledger.save_state(root, state)
        retire(root, lane, commit)
    return {"taken": name, "files": sorted(changed), "merged": sorted(writes),
            "next": "The change is in the working tree, uncommitted. Record checks against the integrated source."}


def merge(root: Path, base: str, file: str, lane: Path) -> bytes | None:
    """Three-way merge that ignores line-ending differences and keeps the project's own."""
    versions = [(root / file).read_bytes(), git(root, "cat-file", "blob", f"{base}:{file}"), (lane / file).read_bytes()]
    windows = versions[0].count(b"\r\n") * 2 > versions[0].count(b"\n")
    with tempfile.TemporaryDirectory(dir=root / WORKSPACE) as temporary:
        paths = [Path(temporary) / name for name in ("project", "base", "lane")]
        for path, data in zip(paths, versions):
            path.write_bytes(data.replace(b"\r\n", b"\n"))
        result = subprocess.run(["git", "merge-file", "-p", *map(str, paths)], capture_output=True, check=False)
    if result.returncode:
        return None
    return result.stdout.replace(b"\n", b"\r\n") if windows else result.stdout


def retire(root: Path, lane: dict, commit: str | None) -> None:
    """Remove the checkout but keep its patch, so a rejected idea can be revisited."""
    if commit:
        managed_path(root, f"{WORKSPACE}/lanes/{lane['name']}.patch").write_bytes(worktrees.patch(root, lane["base"], commit))
    path = folder(root, lane["name"])
    if path.exists():
        for link in (p for p in path.iterdir() if p.is_symlink()):
            link.unlink()
    worktrees.remove_worktree(root, path)
    git(root, "update-ref", "-d", f"refs/evolve/lane/{lane['name']}", allow_failure=True)


def close(root: Path, name: str, reason: str) -> dict:
    with StateLock(root):
        state = ledger.read_state(root)
        lane = find(state, name)
        commit = contents(root, lane)[0] if folder(root, name).is_dir() else None
        retire(root, lane, commit)
        lane.update(status="closed", closed=now(), reason=reason)
        ledger.save_state(root, state)
    return {"closed": name, "reason": reason, "patch": f"{WORKSPACE}/lanes/{name}.patch" if commit else None}
