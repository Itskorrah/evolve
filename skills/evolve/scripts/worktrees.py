"""Capture, compare and isolate source states without touching the user's index or branches.

A capture is an ordinary Git commit object holding the complete visible working tree,
uncommitted and untracked files included. It is what makes "before" reproducible.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import shutil
import tempfile

from common import WORKSPACE, EvolveError, ensure_workspace, git, managed_path, relative_path

IDENTITY = {"GIT_AUTHOR_NAME": "evolve", "GIT_AUTHOR_EMAIL": "evolve@localhost.invalid",
            "GIT_COMMITTER_NAME": "evolve", "GIT_COMMITTER_EMAIL": "evolve@localhost.invalid"}


def capture(root: Path, message: str, ref: str | None = None, workspace: Path | None = None) -> str:
    """Record the working tree of `root` as a commit; optionally keep it with a private ref."""
    folder = ensure_workspace(workspace or root)
    with tempfile.TemporaryDirectory(prefix="index-", dir=folder) as temporary:
        index = Path(temporary) / "index"
        existing = Path(os.fsdecode(git(root, "rev-parse", "--git-path", "index").strip()))
        existing = existing if existing.is_absolute() else root / existing
        if existing.is_file():
            # Keep the timestamp: Git compares it with file times to catch an edit made in
            # the same second as the index. A newer copy would hide a same-size edit.
            shutil.copy2(existing, index)
        env = {"GIT_INDEX_FILE": str(index)}
        git(root, "-c", "advice.addEmbeddedRepo=false", "-c", "core.safecrlf=false", "add", "-A", "--", ".",
            env=env, timeout=300)  # .evolve ignores itself.
        tree = git(root, "write-tree", env=env).decode().strip()
    head = git(root, "rev-parse", "--verify", "-q", "HEAD", allow_failure=True).decode().strip()
    parents = ["-p", head] if head else []
    commit = git(root, "commit-tree", tree, *parents, "-m", message, env=IDENTITY).decode().strip()
    if ref:
        git(root, "update-ref", ref, commit)
    return commit


def exists(root: Path, commit: str | None) -> bool:
    return bool(commit) and bool(git(root, "rev-parse", "--verify", "-q", f"{commit}^{{commit}}", allow_failure=True).strip())


def changes(root: Path, old: str, new: str) -> dict[str, dict]:
    """Paths that differ between two captures, with status and line counts."""
    fields = [os.fsdecode(f) for f in git(root, "diff", "--no-renames", "--name-status", "-z", old, new).split(b"\0") if f]
    result = {name: {"status": status, "added": 0, "removed": 0} for status, name in zip(fields[::2], fields[1::2])}
    for line in git(root, "diff", "--no-renames", "--numstat", "-z", old, new).split(b"\0"):
        if line:
            added, removed, name = line.split(b"\t", 2)
            entry = result[os.fsdecode(name)]
            entry["binary"] = added == b"-"
            entry["added"], entry["removed"] = (0, 0) if added == b"-" else (int(added), int(removed))
    return result


def added_lines(root: Path, old: str, new: str, path: str) -> list[int]:
    lines = []
    for line in git(root, "diff", "--no-renames", "--no-color", "--no-ext-diff", "-U0", old, new, "--", path).split(b"\n"):
        if line.startswith(b"@@"):
            start, _, count = line.split(b" ")[2][1:].partition(b",")
            lines += range(int(start), int(start) + int(count or 1))
    return lines


def patch(root: Path, old: str, new: str, paths: tuple[str, ...] = ()) -> bytes:
    return git(root, "diff", "--no-renames", "--no-color", "--no-ext-diff", "--binary", old, new, "--", *paths)


def add_worktree(root: Path, relative: str, commit: str, links: list[str] = ()) -> Path:
    path = managed_path(root, relative)
    if path.exists():
        raise EvolveError(f"{relative} already exists.")
    ensure_workspace(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    git(root, "worktree", "add", "--detach", "--quiet", str(path), commit, timeout=300)
    for link in links:
        source, target = managed_path(root, link), path / relative_path(link)
        if not source.exists():
            remove_worktree(root, path)
            raise EvolveError(f"--link path does not exist: {link}")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(source, target_is_directory=source.is_dir())
    return path


def remove_worktree(root: Path, path: Path) -> None:
    git(root, "worktree", "remove", "--force", str(path), allow_failure=True)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    git(root, "worktree", "prune", allow_failure=True)


@contextmanager
def scratch(root: Path, commit: str, links: list[str] = ()):
    """A disposable checkout nested in the project, so ancestor dependency lookup still works."""
    name = f"{os.getpid()}-{secrets.token_hex(4)}"
    path = add_worktree(root, f"{WORKSPACE}/scratch/{name}", commit, links)
    try:
        yield path
    finally:
        remove_worktree(root, path)


def isolated_environment(path: Path) -> dict:
    """Make an isolated Python checkout win over an editable install of the original."""
    entries = [str(p) for p in (path / "src", path) if p.is_dir()]
    if os.environ.get("PYTHONPATH"):
        entries.append(os.environ["PYTHONPATH"])
    return {"PYTHONPATH": os.pathsep.join(entries), "PYTHONDONTWRITEBYTECODE": "1"}


def overlay(source: Path, target: Path, paths: list[str]) -> None:
    """Make each path in `target` match `source`, including deletions and symlinks."""
    for name in paths:
        origin, destination = source / relative_path(name), target / relative_path(name)
        if destination.is_symlink() or destination.is_file():
            destination.unlink()
        if origin.is_symlink():
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(os.readlink(origin))
        elif origin.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, destination)
