"""What earlier sessions learned, anchored to the code it describes.

An entry is a note from a previous session: evidence to weigh, never an instruction
or a permission. When an anchored file changes, the entry is marked for rechecking
instead of being silently trusted or dropped.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import math
from pathlib import Path, PurePosixPath
import re

from common import WORKSPACE, EvolveError, atomic_json, file_hash, load_json, managed_path, now, redact, relative_path

KINDS = ("fact", "decision", "pitfall", "command", "preference")
MEMORY = WORKSPACE + "/memory.json"
MAX_TEXT = 600


def load(root: Path) -> dict:
    path = managed_path(root, MEMORY)
    if not path.is_file():
        return {"version": 1, "entries": [], "dismissed": {}}
    data = load_json(path)
    entries, dismissed = data.get("entries"), data.get("dismissed")
    if data.get("version") != 1 or not isinstance(entries, list) or not isinstance(dismissed, dict) or not all(map(valid, entries)) \
            or not all(isinstance(v, dict) and isinstance(v.get("reason"), str) for v in dismissed.values()):
        raise EvolveError("memory.json is invalid. Preserve it and restore a backup, or move it aside to start again.")
    return data


def valid(entry) -> bool:
    if not (isinstance(entry, dict) and entry.get("kind") in KINDS and isinstance(entry.get("anchors"), dict)
            and all(isinstance(entry.get(k), str) for k in ("id", "text", "time"))):
        return False
    try:
        return all(isinstance(h, str) and bool(relative_path(n)) for n, h in entry["anchors"].items())
    except EvolveError:
        return False


def save(root: Path, data: dict) -> None:
    atomic_json(managed_path(root, MEMORY), data)


def anchor(root: Path, name: str) -> str:
    path = managed_path(root, name)
    return file_hash(path) if path.is_file() else "absent"


def learn(root: Path, data: dict, kind: str, text: str, files: list[str], task: str | None = None, origin: str = "session") -> dict:
    text = redact(" ".join(text.split()))
    if not text or len(text) > MAX_TEXT:
        raise EvolveError(f"Keep one lesson to 1–{MAX_TEXT} characters. Split separate lessons; link longer material by path.")
    for name in files:
        if origin == "session" and not managed_path(root, name).exists():
            raise EvolveError(f"Anchor does not exist: {name}")
    # The same lesson learned twice is confirmation, not a second entry.
    identifier = "M" + hashlib.sha256(text.casefold().encode()).hexdigest()[:6]
    entry = next((e for e in data["entries"] if e["id"] == identifier), None)
    if entry is None:
        entry = {"id": identifier, "kind": kind, "text": text, "anchors": {}, "time": now(), "confirmed": 0, "origin": origin}
        data["entries"].append(entry)
    else:
        entry["confirmed"] = entry.get("confirmed", 0) + 1
        entry["time"] = now()
    entry["kind"] = kind
    entry["anchors"].update({name: anchor(root, name) for name in files})
    if task:
        entry["task"] = task
    return entry


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())
            if w not in {"the", "and", "for", "with", "that", "this", "from", "are", "not", "but", "when", "use", "has", "was"}}


def recall(root: Path, data: dict, query: str = "", files=(), limit: int = 8) -> list[dict]:
    """Rank entries by shared anchors, then by rare words in common with the query."""
    files, wanted = set(files), words(query)
    folders = {str(PurePosixPath(f).parent) for f in files} - {"."}
    texts = {e["id"]: words(e["text"] + " " + " ".join(e["anchors"])) for e in data["entries"]}
    frequency = Counter(w for t in texts.values() for w in t)
    ranked = []
    for order, entry in enumerate(data["entries"]):
        anchors = set(entry["anchors"])
        score = 5.0 * len(anchors & files) + 1.5 * bool({str(PurePosixPath(a).parent) for a in anchors} & folders)
        score += sum(1 + math.log(len(texts) / frequency[w]) for w in texts[entry["id"]] & wanted)
        if (files or wanted) and score < 1:
            continue
        changed = sorted(n for n, digest in entry["anchors"].items() if anchor(root, n) != digest)
        score += 0.3 * min(entry.get("confirmed", 0), 5) + 0.5 * (entry["kind"] in {"pitfall", "preference"}) - (1.0 if changed else 0)
        ranked.append((-score, -order, {**entry, "recheck": changed}))
    return [entry for _, _, entry in sorted(ranked, key=lambda r: r[:2])[:limit]]


def render(entries: list[dict]) -> list[str]:
    lines = []
    for entry in entries:
        where = f" [{', '.join(list(entry['anchors'])[:3])}]" if entry["anchors"] else ""
        flag = f" (recheck: {', '.join(entry['recheck'][:3])} changed since)" if entry.get("recheck") else ""
        flag += " (imported)" if entry.get("origin") == "imported" else ""
        lines.append(f"- {entry['id']} {entry['kind']}: {entry['text']}{where}{flag}")
    return lines
