"""Repository intelligence: structure, dependency edges, history and change impact.

Nothing here executes project code. Parsed facts are cached by content digest under
.evolve/cache, so refreshing after an edit costs one file, not the repository.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import math
from pathlib import Path, PurePosixPath
import re
import time

from common import WORKSPACE, atomic_json, file_hash, git, load_json, managed_path, repository_files
import source

EXCLUDED_PARTS = {".git", ".evolve", "node_modules", "target", "dist", "build", "vendor", "third_party",
                  "__pycache__", ".venv", "venv", ".next", ".cache", "coverage"}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}
MANIFESTS = {"package.json", "Cargo.toml", "pyproject.toml", "requirements.txt", "setup.py", "go.mod", "Package.swift",
             "Gemfile", "pom.xml", "build.gradle", "build.gradle.kts", "composer.json", "mix.exs", "pubspec.yaml", "CMakeLists.txt"}
INSTRUCTIONS = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "CONTRIBUTING.md"}
SECONDARY = {"example", "examples", "docs", "doc", "samples", "demo", "demos", "benchmarks"}
DOCS = {".md", ".mdx", ".rst", ".adoc"}
FIX = re.compile(r"\b(?:fix(?:e[sd])?|bug|hotfix|regression|crash|revert|broken)\b", re.I)
MAX_BYTES = 1_000_000
FACTS_VERSION = 1  # Raise when source.describe changes.


def classify(root: Path, name: str) -> str | None:
    """Why a file is left out of analysis, or None to include it."""
    path = PurePosixPath(name)
    if set(path.parts) & EXCLUDED_PARTS:
        return "generated, dependency or working-state directory"
    if path.name == ".env" or path.name.startswith(".env.") or path.suffix.lower() in SENSITIVE_SUFFIXES:
        return "potential credentials; contents not read"
    if (root / name).is_symlink():
        return "symlink; target not followed"
    if not (root / name).is_file():
        return "missing/non-file"
    if re.search(r"\.min\.(?:js|css)$|\.(?:lock|map|snap)$|(?:^|/)package-lock\.json$|\.pb\.go$|_pb2\.py$", name):
        return "generated file"
    return None


def read_text(root: Path, name: str) -> str | None:
    """Text contents, or None for binary or oversized files."""
    path = managed_path(root, name)
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data[:8192] else data.decode("utf-8", errors="replace")


class Atlas:
    """Facts about one source state. Build with `Atlas.load`."""

    def __init__(self, root: Path, limit: int = 20000):
        self.root = root
        self.files: dict[str, dict] = {}
        self.excluded: dict[str, str] = {}
        self.all: list[str] = []
        self.imports: dict[str, set[str]] = defaultdict(set)
        self.importers: dict[str, set[str]] = defaultdict(set)
        self.commits: Counter = Counter()
        self.fixes: Counter = Counter()
        self.together: Counter = Counter()
        self.history_commits = 0
        self.shallow = False
        self.limit = limit

    @classmethod
    def load(cls, root: Path, limit: int = 20000, history: bool = True, cache: bool = True) -> Atlas:
        atlas = cls(root, limit)
        atlas._read_files(cache)
        atlas._connect()
        if history:
            atlas._read_history()
        return atlas

    def _read_files(self, cache: bool) -> None:
        path = managed_path(self.root, WORKSPACE + "/cache/facts.json")
        # Reading the map must not create a ledger, so only an initialised project is cached.
        cache = cache and managed_path(self.root, WORKSPACE).is_dir()
        known = {}
        if cache and path.is_file():
            try:
                stored = load_json(path)
                known = stored["facts"] if stored.get("version") == FACTS_VERSION else {}
            except Exception:
                known = {}  # A damaged cache is only a slower run.
        kept, fresh = {}, False
        for name in repository_files(self.root):
            reason = classify(self.root, name)
            if reason is None and len(self.files) >= self.limit:
                reason = "file limit"
            if reason:
                self.excluded[name] = reason
                continue
            self.all.append(name)
            facts = {"language": source.language(name), "lines": 0, "branches": 0, "symbols": [], "imports": []}
            if facts["language"]:
                key = f"{file_hash(self.root / name)}{PurePosixPath(name).suffix}"
                if key not in known:
                    text = read_text(self.root, name)
                    known[key], fresh = (source.describe(name, text) if text is not None else facts), True
                kept[key] = facts = known[key]
            self.files[name] = facts
        if cache and (fresh or len(kept) != len(known)):
            atomic_json(path, {"version": FACTS_VERSION, "facts": kept})

    # --- Dependency edges ---

    def _connect(self) -> None:
        resolver = Resolver(self)
        for name, facts in self.files.items():
            for target in resolver.targets(name, facts):
                if target != name:
                    self.imports[name].add(target)
                    self.importers[target].add(name)

    @staticmethod
    def _reach(edges: dict[str, set[str]], start: set[str]) -> dict[str, int]:
        distance = {name: 0 for name in start}
        frontier = list(start)
        while frontier:
            following = []
            for name in frontier:
                for other in edges.get(name, ()):
                    if other not in distance:
                        distance[other] = distance[name] + 1
                        following.append(other)
            frontier = following
        return {n: d for n, d in distance.items() if n not in start}

    def dependants(self, names: set[str]) -> dict[str, int]:
        return self._reach(self.importers, names)

    def dependencies(self, names: set[str]) -> dict[str, int]:
        return self._reach(self.imports, names)

    def tests_for(self, names: set[str]) -> list[str]:
        """Tests that reach these files through imports, nearest first; then by name."""
        reached = {n: d for n, d in self.dependants(names).items() if source.is_test(n)}
        reached.update({n: 0 for n in names if source.is_test(n)})
        stems = {re.sub(r"\W|_", "", PurePosixPath(n).stem.lower()) for n in names} - {"index", "main", "init", "mod", ""}
        for name, facts in self.files.items():
            if name not in reached and facts["language"] and source.is_test(name):
                stem = re.sub(r"tests?|spec|\W|_", "", PurePosixPath(name).stem.lower())
                if stem in stems:
                    reached[name] = 9
        return sorted(reached, key=lambda n: (reached[n], n))

    def relevant(self, names) -> set[str]:
        """Everything a change to these files is built on or checked by."""
        scope = {n for n in names}
        tests = set(self.tests_for(scope & self.files.keys()))
        return scope | tests | set(self.dependencies((scope | tests) & self.files.keys()))

    def cycles(self) -> list[list[str]]:
        """Strongly connected groups of product files, found iteratively (Tarjan)."""
        index, low, on, stack, groups = {}, {}, set(), [], []
        for origin in self.files:
            if origin in index:
                continue
            work = [(origin, iter(sorted(self.imports.get(origin, ()))))]
            index[origin] = low[origin] = len(index)
            stack.append(origin)
            on.add(origin)
            while work:
                node, edges = work[-1]
                for other in edges:
                    if other not in index:
                        index[other] = low[other] = len(index)
                        stack.append(other)
                        on.add(other)
                        work.append((other, iter(sorted(self.imports.get(other, ())))))
                        break
                    if other in on:
                        low[node] = min(low[node], index[other])
                else:
                    work.pop()
                    if work:
                        low[work[-1][0]] = min(low[work[-1][0]], low[node])
                    if low[node] == index[node]:
                        cut = stack.index(node)
                        group, stack[cut:] = stack[cut:], []
                        on.difference_update(group)
                        if len(group) > 1:
                            groups.append(sorted(group))
        return groups

    # --- History ---

    def _read_history(self) -> None:
        self.shallow = git(self.root, "rev-parse", "--is-shallow-repository", allow_failure=True).strip() == b"true"
        raw = git(self.root, "log", "--no-merges", "--no-renames", "--since=24.months", "-n", "4000", "--name-only", "-z",
                  "--format=%x01%s%x02", allow_failure=True, timeout=120).decode("utf-8", errors="replace")
        for record in raw.split("\x01")[1:]:
            subject, _, names = record.partition("\x02")
            touched = [n for n in map(str.strip, names.split("\0")) if n in self.files]
            self.history_commits += 1
            self.commits.update(touched)
            if FIX.search(subject):
                self.fixes.update(touched)
            # Sweeping commits say nothing about which files belong together.
            code = sorted(n for n in touched if self.files[n]["language"])
            if 1 < len(code) <= 15:
                self.together.update((a, b) for i, a in enumerate(code) for b in code[i + 1:])

    def coupled(self, minimum: int = 4, ratio: float = 0.6) -> list[tuple[str, str, int, float]]:
        found = []
        for (a, b), count in self.together.items():
            share = count / max(self.commits[a], self.commits[b])
            if count >= minimum and share >= ratio:
                found.append((a, b, count, share))
        return sorted(found, key=lambda x: (-x[2], -x[3], x[0]))

    def companions(self, names: set[str]) -> list[tuple[str, int, int]]:
        """Files that usually change with these but are not among them."""
        found: dict[str, tuple[int, int]] = {}
        for (a, b), count in self.together.items():
            for inside, outside in ((a, b), (b, a)):
                if inside in names and outside not in names and count >= 3 and count / self.commits[inside] >= 0.5:
                    found[outside] = max(found.get(outside, (0, 0)), (count, self.commits[inside]))
        return sorted(((n, c, t) for n, (c, t) in found.items()), key=lambda x: (-x[1], x[0]))

    def product(self) -> list[str]:
        return [n for n, f in self.files.items() if f["language"] and f["language"] != "Shell" and not source.is_test(n)]

    def heat(self, name: str) -> float:
        """Where change, branching and past faults meet. Relative, not a quality score."""
        commits = self.commits[name]
        faults = 1 + (self.fixes[name] / commits if commits else 0)
        if SECONDARY & set(PurePosixPath(name).parts[:-1]):
            faults *= 0.25  # Samples matter less than what ships.
        return round(math.log1p(commits) * math.log1p(self.files[name]["branches"]) * faults, 2)

    def hotspots(self) -> list[str]:
        return sorted((n for n in self.product() if self.heat(n) > 0), key=lambda n: (-self.heat(n), n))

    # --- Project commands ---

    def commands(self) -> list[tuple[str, str]]:
        """Likely checks with where they were declared. Inspect a script before running it."""
        found = []
        for name in self.all:
            path = PurePosixPath(name)
            if len(path.parts) > 3 or path.name not in MANIFESTS | {"Makefile", "justfile", "tox.ini", "noxfile.py"}:
                continue
            where = "" if len(path.parts) == 1 else f"cd {path.parent} && "
            text = read_text(self.root, name) or ""
            if path.name == "package.json":
                try:
                    scripts = json.loads(text).get("scripts", {})
                except (ValueError, AttributeError):
                    scripts = {}
                siblings = {str(path.parent / n) if where else n: tool for n, tool in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"))}
                tool = next((t for n, t in siblings.items() if (self.root / n).is_file()), "npm")
                found += [(f"{where}{tool} run {s}", name) for s in scripts
                          if re.match(r"(?:test|lint|build|check|type-?check|e2e|format)(?::|$)", s)]
            elif path.name in {"Makefile", "justfile"}:
                tool = "make" if path.name == "Makefile" else "just"
                found += [(f"{where}{tool} {t}", name) for t in re.findall(r"^(test|check|lint|build|ci|typecheck)\s*:", text, re.M)]
            elif path.name == "pyproject.toml" and re.search(r"pytest", text):
                found.append((where + "python -m pytest", name))
            elif path.name == "Cargo.toml":
                found.append((where + "cargo test", name))
            elif path.name == "go.mod":
                found.append((where + "go test ./...", name))
            elif path.name in {"pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "mix.exs", "Package.swift", "pubspec.yaml", "tox.ini"}:
                tool = {"pom.xml": "mvn test", "Gemfile": "bundle exec rake", "mix.exs": "mix test", "Package.swift": "swift test",
                        "pubspec.yaml": "dart test", "tox.ini": "tox"}.get(path.name, "gradle test")
                found.append((where + tool, name))
        if not any("pytest" in c or "tox" in c for c, _ in found) and any(source.is_test(n) and f["language"] == "Python" for n, f in self.files.items()):
            uses = any(source.is_test(n) and "pytest" in f["imports"] for n, f in self.files.items())
            found.append(("python -m pytest" if uses else "python -m unittest discover", "inferred from Python tests"))
        return list(dict.fromkeys(found))

    def ci(self) -> list[str]:
        return [n for n in self.all if n.startswith(".github/workflows/")
                or PurePosixPath(n).name in {".gitlab-ci.yml", "Jenkinsfile", "azure-pipelines.yml"} or n == ".circleci/config.yml"]

    def docs(self) -> list[str]:
        return [n for n in self.all if PurePosixPath(n).suffix.lower() in DOCS]


class Resolver:
    """Turn import text into repository paths. Unresolved imports are external."""

    def __init__(self, atlas: Atlas):
        self.root, self.files = atlas.root, atlas.files
        self.directories = defaultdict(list)
        self.suffixes = defaultdict(list)
        self.modules = defaultdict(set)
        self.packages, self.go_modules = {}, []
        for name in self.files:
            path = PurePosixPath(name)
            self.directories[str(path.parent)].append(name)
            if self.files[name]["language"] in {"Java", "Kotlin", "Scala", "PHP", "C", "C++"}:
                for depth in range(1, len(path.parts) + 1):
                    self.suffixes["/".join(path.parts[-depth:])].append(name)
            if path.suffix == ".py":
                self._index_python(name, path)
            if path.name == "package.json":
                try:
                    title = json.loads(read_text(self.root, name) or "").get("name")
                except (ValueError, AttributeError):
                    title = None
                if isinstance(title, str):
                    self.packages[title] = path.parent
            if path.name == "go.mod":
                match = re.search(r"^module\s+(\S+)", read_text(self.root, name) or "", re.M)
                if match:
                    self.go_modules.append((match.group(1), path.parent))

    def _index_python(self, name: str, path: PurePosixPath) -> None:
        parts = list(path.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        package = path.parent
        while str(package) != "." and str(package / "__init__.py") in self.files:
            package = package.parent
        depth = 0 if str(package) == "." else len(package.parts)
        for start in {0, depth}:
            if parts[start:]:
                self.modules[".".join(parts[start:])].add(name)

    def targets(self, name: str, facts: dict) -> set[str]:
        lang = facts["language"]
        method = {"Python": self._python, "Go": self._go, "Rust": self._rust, "Ruby": self._ruby}.get(lang)
        if lang in source.SCRIPTS:
            method = self._script
        elif lang in {"Java", "Kotlin", "Scala", "PHP", "C", "C++"}:
            method = self._suffix
        found = set()
        if method:
            for item in facts["imports"]:
                found.update(method(PurePosixPath(name), item))
        if lang == "Go" and name.endswith("_test.go"):
            found.update(n for n in self.directories[str(PurePosixPath(name).parent)] if n.endswith(".go") and not n.endswith("_test.go"))
        return found

    def _first(self, *candidates) -> list[str]:
        return next(([n] for n in (str(PurePosixPath(c)) for c in candidates) if n in self.files), [])

    def _python(self, path: PurePosixPath, item: str) -> list[str]:
        if item.startswith("."):
            level = len(item) - len(item.lstrip("."))
            base = path.parent
            for _ in range(level - 1):
                base = base.parent
            target = base.joinpath(*[p for p in item[level:].split(".") if p])
            return self._first(target.with_suffix(".py") if item.strip(".") else target / "__init__.py", target / "__init__.py")
        local = path.parent.joinpath(*item.split("."))
        found = self._first(f"{local}.py", local / "__init__.py")
        matches = self.modules.get(item, set())
        return found or (sorted(matches) if len(matches) == 1 else [])

    def _script(self, path: PurePosixPath, item: str) -> list[str]:
        if item.startswith("."):
            return self._script_file(_normal(path.parent / item))
        if item[:2] in {"@/", "~/"}:
            parents = [p for p in path.parents if str(p / "package.json") in self.files] or [PurePosixPath(".")]
            return self._script_file(_normal(parents[0] / "src" / item[2:])) or self._script_file(_normal(parents[0] / item[2:]))
        parts = item.split("/")
        title = "/".join(parts[:2] if item.startswith("@") else parts[:1])
        if title in self.packages:
            base, rest = self.packages[title], item[len(title):].strip("/")
            return next((f for p in ([base / rest, base / "src" / rest] if rest else [base / "src", base]) if (f := self._script_file(_normal(p)))), [])
        return []

    def _script_file(self, target: str) -> list[str]:
        endings = (".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
        # TypeScript sources commonly import "./x.js" for x.ts.
        stem = re.sub(r"\.[mc]?jsx?$", "", target)
        return self._first(target, *[stem + e for e in endings], *[f"{target}{e}" for e in endings], *[f"{target}/index{e}" for e in endings])

    def _go(self, path: PurePosixPath, item: str) -> list[str]:
        for module, folder in self.go_modules:
            if item == module or item.startswith(module + "/"):
                directory = _normal(folder / item[len(module):].strip("/"))
                return [n for n in self.directories.get(directory, []) if n.endswith(".go") and not n.endswith("_test.go")]
        return []

    def _rust(self, path: PurePosixPath, item: str) -> list[str]:
        own = path.parent if path.stem in {"mod", "lib", "main"} else path.parent / path.stem
        if item.startswith("mod:"):
            return self._first(own / f"{item[4:]}.rs", own / item[4:] / "mod.rs")
        head, *rest = item.split("::")
        crate = next((p for p in path.parents if str(p / "lib.rs") in self.files or str(p / "main.rs") in self.files), path.parent)
        base = {"crate": crate, "self": own, "super": own.parent}[head]
        while rest and rest[0] == "super":
            base, rest = base.parent, rest[1:]
        return self._first(*[c for n in range(len(rest), 0, -1) for c in (base.joinpath(*rest[:n - 1], f"{rest[n - 1]}.rs"), base.joinpath(*rest[:n], "mod.rs"))])

    def _ruby(self, path: PurePosixPath, item: str) -> list[str]:
        target = _normal(path.parent / item)
        return self._first(target, target + ".rb")

    def _suffix(self, path: PurePosixPath, item: str) -> list[str]:
        if path.suffix in {".c", ".cc", ".cpp", ".h", ".hpp"}:
            local = self._first(_normal(path.parent / item))
            matches = self.suffixes.get(item, [])
            return local or (matches if len(matches) == 1 else [])
        target = item.replace("\\", "/").replace(".", "/") + path.suffix
        for start in range(max(1, target.count("/"))):
            matches = self.suffixes.get("/".join(target.split("/")[start:]), [])
            if len(matches) == 1:
                return matches
        return []


def _normal(path: PurePosixPath) -> str:
    parts: list[str] = []
    for part in path.parts:
        if part == "..":
            if not parts:
                return "../outside"
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts) or "."


# --- Reports ---------------------------------------------------------------------

def overview(atlas: Atlas, limit: int = 12) -> dict:
    languages = Counter()
    for facts in atlas.files.values():
        if facts["language"]:
            languages[facts["language"]] += facts["lines"]
    areas = defaultdict(lambda: {"files": 0, "lines": 0, "commits": 0})
    for name in atlas.product():
        parts = PurePosixPath(name).parts
        area = areas["/".join(parts[:2]) if len(parts) > 2 else parts[0] if len(parts) > 1 else "."]
        area["files"] += 1
        area["lines"] += atlas.files[name]["lines"]
        area["commits"] += atlas.commits[name]
    spots = []
    for name in atlas.hotspots()[:limit]:
        facts = atlas.files[name]
        spots.append({"file": name, "heat": atlas.heat(name), "commits": atlas.commits[name], "fixes": atlas.fixes[name],
                      "branches": facts["branches"], "lines": facts["lines"], "dependants": len(atlas.dependants({name})),
                      "tests": len(atlas.tests_for({name}))})
    central = sorted(((len(atlas.importers[n]), n) for n in atlas.product() if atlas.importers.get(n)), key=lambda x: (-x[0], x[1]))
    return {
        "files": len(atlas.files), "excluded": len(atlas.excluded),
        "languages": dict(languages.most_common(8)),
        "no_dependency_graph": sorted(set(languages) - source.GRAPHED - {"Shell"}),
        "history": {"commits": atlas.history_commits, "shallow": atlas.shallow},
        "commands": [{"command": c, "declared_in": w} for c, w in atlas.commands()],
        "instructions": [n for n in atlas.all if PurePosixPath(n).name in INSTRUCTIONS][:8],
        "manifests": [n for n in atlas.all if PurePosixPath(n).name in MANIFESTS][:12], "ci": atlas.ci()[:8],
        "tests": sum(source.is_test(n) for n, f in atlas.files.items() if f["language"]),
        "areas": dict(sorted(areas.items(), key=lambda x: (-x[1]["lines"], x[0]))[:limit]),
        "hotspots": spots, "central": [{"file": n, "imported_by": c} for c, n in central[:6]],
        "cycles": len(atlas.cycles()),
    }


def render_overview(data: dict, name: str) -> str:
    lines = [f"# Map of {name}", ""]
    total = sum(data["languages"].values()) or 1
    lines.append(f"{data['files']} files ({data['excluded']} excluded), {data['tests']} test files. "
                 + ", ".join(f"{k} {100 * v // total}%" for k, v in data["languages"].items()))
    history = data["history"]
    lines.append(f"History: {history['commits']} commits in 24 months" + (" (shallow clone, so churn is understated)" if history["shallow"] else ""))
    for label, key in (("Instructions", "instructions"), ("Manifests", "manifests"), ("CI", "ci")):
        lines.append(f"{label}: " + (", ".join(data[key]) or "none found"))
    if data["no_dependency_graph"]:
        lines.append("No dependency edges for: " + ", ".join(data["no_dependency_graph"]))
    lines += ["", "## Candidate checks (inspect before running)"]
    lines += [f"- `{c['command']}` — {c['declared_in']}" for c in data["commands"][:12]] or ["- none found"]
    lines += ["", "## Areas"] + [f"- {k}: {v['files']} files, {v['lines']} lines, {v['commits']} file changes" for k, v in data["areas"].items()]
    if data["hotspots"]:
        lines += ["", "## Hotspots (change × branching × past fixes)", "", "| File | Heat | Commits | Fixes | Branches | Dependants | Tests |", "| --- | --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {s['file']} | {s['heat']} | {s['commits']} | {s['fixes']} | {s['branches']} | {s['dependants']} | {s['tests'] or '**0**'} |" for s in data["hotspots"]]
    if data["central"]:
        lines += ["", "Most imported: " + ", ".join(f"{c['file']} ({c['imported_by']})" for c in data["central"])]
    if data["cycles"]:
        lines.append(f"Import cycles: {data['cycles']} (see `scout`)")
    return "\n".join(lines)


def impact(atlas: Atlas, names: list[str]) -> dict:
    scope = set(names)
    known = scope & atlas.files.keys()
    reached = {n: d for n, d in atlas.dependants(known).items() if not source.is_test(n)}
    mentions = []
    for doc in atlas.docs():
        text = read_text(atlas.root, doc) or ""
        if doc not in scope and any(n in text or (len(PurePosixPath(n).name) > 8 and PurePosixPath(n).name in text) for n in known):
            mentions.append(doc)
    return {"files": sorted(scope), "unknown": sorted(scope - known),
            "dependants": sorted(reached, key=lambda n: (reached[n], n)), "direct": sorted(n for n, d in reached.items() if d == 1),
            "tests": atlas.tests_for(known),
            "usually_changes_with": [{"file": n, "together": c, "of": t} for n, c, t in atlas.companions(known)][:8],
            "docs": mentions[:8],
            "blind": sorted({atlas.files[n]["language"] for n in known if atlas.files[n]["language"] and atlas.files[n]["language"] not in source.GRAPHED})}


def render_impact(data: dict, limit: int = 15) -> str:
    def listing(title: str, items: list[str], empty: str) -> list[str]:
        more = [f"- … {len(items) - limit} more"] if len(items) > limit else []
        return [f"## {title} ({len(items)})", *([f"- {i}" for i in items[:limit]] or [f"- {empty}"]), *more, ""]

    direct = set(data["direct"])
    lines = ["# Impact of " + (", ".join(data["files"][:8]) or "no changes") + (" …" if len(data["files"]) > 8 else ""), ""]
    lines += listing("Dependants", [n + ("" if n in direct else " (indirect)") for n in data["dependants"]], "none found")
    lines += listing("Tests that reach it", data["tests"], "none found. Nothing in the suite imports this code.")
    if data["usually_changes_with"]:
        lines += listing("Usually changes with", [f"{c['file']} ({c['together']} of {c['of']} commits)" for c in data["usually_changes_with"]], "")
    if data["docs"]:
        lines += listing("Mentioned in", data["docs"], "")
    if data["unknown"]:
        lines.append("Not in the map: " + ", ".join(data["unknown"][:8]))
    if data["blind"]:
        lines.append("No dependency edges are available for " + ", ".join(data["blind"]) + ".")
    return "\n".join(lines).rstrip()
