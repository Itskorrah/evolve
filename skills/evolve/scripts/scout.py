"""Find leads worth investigating. A lead is a reason to look, not a finding.

Each rule returns places where evidence in the source or history suggests a real
problem. Ranking weighs impact, confidence, effort and how often the surrounding
code changes, then adjusts to how each rule has fared in this project before.
"""
from __future__ import annotations

import ast
from collections import defaultdict
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from atlas import Atlas, read_text
import source

CONFIDENCE = {"high": 1.0, "medium": 0.6, "low": 0.25}
# rule: (category, impact, effort, confidence, how to confirm)
RULES = {
    "conflict-marker": ("correctness", 5, 1, "high", "Resolve the conflict and run the affected checks."),
    "swallowed-error": ("correctness", 4, 2, "medium", "Trigger the failure and see whether the caller can tell it happened."),
    "return-in-finally": ("correctness", 4, 1, "high", "Raise inside the try block and confirm that the exception disappears."),
    "mutable-default": ("correctness", 3, 1, "high", "Call it twice without the argument and compare the results."),
    "identity-literal": ("correctness", 3, 1, "high", "Compare with an equal value that is a different object."),
    "assert-tuple": ("tests", 3, 1, "high", "The assertion is always true; correct it and see whether it holds."),
    "duplicate-key": ("correctness", 3, 1, "high", "Check which of the two values was intended."),
    "no-timeout": ("correctness", 3, 1, "medium", "Point it at a server that accepts and never answers."),
    "unsafe-call": ("security", 5, 2, "medium", "Trace whether outside input can reach the argument."),
    "focused-test": ("tests", 4, 1, "high", "Remove the focus marker and run the full file."),
    "disabled-test": ("tests", 3, 2, "medium", "Enable it and see whether it still fails, and why."),
    "stub": ("product", 3, 3, "medium", "Follow the callers and check whether a user can reach it."),
    "broken-link": ("docs", 2, 1, "high", "Open the target path."),
    "missing-script": ("docs", 3, 1, "high", "Run the documented command."),
    "untested-hotspot": ("tests", 4, 3, "medium", "Write one behavioural test for the riskiest path and see what it finds."),
    "fix-magnet": ("architecture", 4, 4, "medium", "Read the past fixes and look for the shared cause."),
    "complex-function": ("architecture", 3, 3, "medium", "Pin current behaviour with tests before separating the decisions."),
    "import-cycle": ("architecture", 3, 3, "medium", "Find the edge that points the wrong way."),
    "hidden-coupling": ("architecture", 3, 3, "low", "Read recent shared commits and find the rule both files encode."),
    "duplicate-block": ("architecture", 3, 2, "medium", "Check whether the copies already differ in a way that is a bug."),
    "unused-module": ("architecture", 2, 1, "low", "Search for dynamic loading and packaging entry points before removing it."),
    "marked-debt": ("architecture", 2, 2, "low", "Check whether the note still describes a real problem."),
    "no-tests": ("tests", 5, 3, "high", "Cover the most important workflow first."),
    "no-ci": ("tooling", 3, 2, "high", "Run the existing checks on every change."),
}


def lead(rule: str, where: str, line: int | None, evidence: str, key: str, bonus: float = 0.0) -> dict:
    category, impact, effort, confidence, confirm = RULES[rule]
    digest = hashlib.sha256(f"{rule}\0{where}\0{key}".encode("utf-8", "surrogatepass")).hexdigest()
    return {"id": "L" + digest[:6], "rule": rule, "category": category, "file": where, "line": line, "evidence": evidence,
            "impact": impact, "effort": effort, "confidence": confidence, "confirm": confirm, "bonus": bonus}


def scout(atlas: Atlas) -> list[dict]:
    found = [*repository_leads(atlas), *structure_leads(atlas), *document_leads(atlas)]
    windows: dict = defaultdict(list)
    for name, facts in atlas.files.items():
        if not facts["language"]:
            continue
        text = read_text(atlas.root, name)
        if text is None:
            continue
        masked = source.mask(text, facts["language"])
        found += line_leads(name, facts, text, masked)
        tree = source.parse_python(text) if facts["language"] == "Python" else None
        if tree is not None:
            found += python_leads(name, tree)
        if not source.is_test(name):
            _shingles(name, masked, windows)
    found += duplicate_leads(windows)
    unique = {item["id"]: item for item in reversed(found)}
    return list(unique.values())


# --- Whole-repository signals ----------------------------------------------------

def repository_leads(atlas: Atlas) -> list[dict]:
    product = atlas.product()
    if not product:
        return []
    tests = [n for n, f in atlas.files.items() if f["language"] and source.is_test(n)]
    inline = any(atlas.files[n]["language"] == "Rust" and "#[cfg(test)]" in (read_text(atlas.root, n) or "") for n in product)
    found = []
    if not tests and not inline:
        found.append(lead("no-tests", ".", None, f"{len(product)} source files and no recognisable tests", "tests"))
    if not atlas.ci():
        found.append(lead("no-ci", ".", None, "No CI configuration was found", "ci"))
    return found


def structure_leads(atlas: Atlas) -> list[dict]:
    found = []
    spots = atlas.hotspots()
    for name in spots[:max(10, len(spots) // 5)]:
        facts = atlas.files[name]
        commits, fixes = atlas.commits[name], atlas.fixes[name]
        if facts["language"] in source.GRAPHED - {"Rust"} and facts["branches"] >= 8 and commits >= 2 and not atlas.tests_for({name}):
            found.append(lead("untested-hotspot", name, None, f"{commits} commits, {facts['branches']} branches, and no test imports it", "untested"))
        if fixes >= 4 and fixes / commits >= 0.4:
            found.append(lead("fix-magnet", name, None, f"{fixes} of {commits} commits read as fixes", "fixes"))
        for symbol, start, end, branches in facts["symbols"]:
            if branches >= 20 and commits >= 3:
                found.append(lead("complex-function", name, start, f"{symbol} has {branches} branches over {end - start + 1} lines in a file changed {commits} times", symbol))
    for group in atlas.cycles():
        inside = set(group)
        # A package whose __init__ re-exports its own modules is a convention, not a tangle.
        modules = [n for n in group if not n.endswith(("__init__.py", "/mod.rs", "/lib.rs"))]
        if len(modules) < 2 or any(source.is_test(n) for n in group):
            continue
        pair = next(((a, b) for a in modules for b in sorted(atlas.imports[a] & inside) if a in atlas.imports[b]), None)
        detail = f"{pair[0]} and {pair[1]} import each other" if pair else "for example " + " → ".join(modules[:3])
        found.append(lead("import-cycle", modules[0], None, f"{len(group)} files import one another; {detail}", "|".join(group)))
    for a, b, count, share in atlas.coupled()[:10]:
        if source.is_test(a) or source.is_test(b) or b in atlas.imports[a] or a in atlas.imports[b]:
            continue
        found.append(lead("hidden-coupling", a, None, f"changed with {b} in {count} commits ({share:.0%}) though neither imports the other", b))
    found += unused_leads(atlas)
    return found


def unused_leads(atlas: Atlas) -> list[dict]:
    """Only for languages whose edges are reliable, and only when nothing names the module."""
    names = [n for n in atlas.product() if atlas.files[n]["language"] in source.SCRIPTS | {"Python"} and not atlas.importers.get(n)]
    names = [n for n in names if len(PurePosixPath(n).parts) > 1 and atlas.files[n]["symbols"]
             and not re.search(r"(?:^|/)(?:index|main|app|cli|setup|manage|conf|config|__\w+__|page|layout|route|middleware|server)\.\w+$|\.config\.|\.d\.ts$|\.stories\.", n)
             and not {"scripts", "bin", "examples", "docs", "migrations", "pages", "plugins", "tools"} & set(PurePosixPath(n).parts)]
    if not names:
        return []
    # Every identifier counts, so a name used in configuration or prose keeps its module.
    stems = {part for n in names for part in re.findall(r"\w+", PurePosixPath(n).stem)}
    mentions: dict = defaultdict(set)
    for other in atlas.all:
        for word in stems.intersection(re.findall(r"\w+", read_text(atlas.root, other) or "")):
            mentions[word].add(other)
    found = []
    for name in names:
        text = read_text(atlas.root, name) or ""
        shared = set.intersection(*(mentions[w] for w in re.findall(r"\w+", PurePosixPath(name).stem)))
        if text.startswith("#!") or "__main__" in text or shared - {name}:
            continue
        found.append(lead("unused-module", name, None, "nothing imports it or mentions its name", "unused"))
    return found


# --- Documentation against reality -----------------------------------------------

def document_leads(atlas: Atlas) -> list[dict]:
    found = []
    scripts, targets = set(), set()
    for name in atlas.all:
        if PurePosixPath(name).name == "package.json":
            try:
                scripts |= set(json.loads(read_text(atlas.root, name) or "").get("scripts", {}))
            except (ValueError, AttributeError, TypeError):
                pass
        elif PurePosixPath(name).name == "Makefile":
            targets |= set(re.findall(r"^([\w.-]+)\s*:(?!=)", read_text(atlas.root, name) or "", re.M))
    for name in atlas.docs():
        text = read_text(atlas.root, name) or ""
        # Blank code so that examples are not read as links, keeping line numbers.
        prose = re.sub(r"```[\s\S]*?```|`[^`\n]*`|<!--[\s\S]*?-->", lambda m: re.sub(r"[^\n]", " ", m.group()), text)
        for match in re.finditer(r"(?<!\\)\]\(([^)\s#?]+)(?:[#?][^)\s]*)?(?:\s+\"[^\"]*\")?\)", prose):
            link = match.group(1).strip("<>")
            if re.match(r"[a-zA-Z][\w+.-]*:|//|/|\{|\$", link) or not re.search(r"\.\w+$|/", link):
                continue
            target = (atlas.root / name).parent / re.sub(r"%20", " ", link)
            if not target.exists():
                found.append(lead("broken-link", name, prose[:match.start()].count("\n") + 1, f"links to {link}, which does not exist", link))
        for match in re.finditer(r"(?:^|[`$ ])((?:npm|pnpm|yarn|bun) run|make) ([a-z][\w:.-]*)(?=\s*(?:$|`|&&|#| --))", text, re.M):
            tool, script = match.groups()
            known = targets if tool == "make" else scripts
            if known and script not in known and (tool == "make" or f"{script}" not in {"install", "test", "start"}):
                found.append(lead("missing-script", name, text[:match.start(1)].count("\n") + 1, f"documents `{tool} {script}`, which no manifest defines", script))
    return found


# --- Per-file signals ------------------------------------------------------------

FOCUSED = re.compile(r"\b(?:describe|it|test|context)\.only\s*\(|^\s*(?:fdescribe|fit)\s*\(")
DISABLED = re.compile(r"\b(?:describe|it|test)\.(?:skip|todo)\s*\(|^\s*(?:xdescribe|xit|xtest)\s*\(|@(?:unittest\.skip|pytest\.mark\.(?:skip|xfail))\b(?!If|if|Unless)"
                      r"|#\[ignore|\bt\.Skip\(|@(?:Ignore|Disabled)\b")
EMPTY_CATCH = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")
STUB = re.compile(r"\b(?:todo|unimplemented)!\s*\(|\bNotImplementedException\b|\bfatalError\(\s*\)")
STUB_TEXT = re.compile(r"""(?:throw new Error|panic|raise \w*Error|fatalError)\(?\s*f?['"`][^'"`\n]*not (?:yet )?(?:implemented|supported yet)""", re.I)
DEBT = re.compile(r"(?:#|//|/\*|\*|--)\s*(?:@\w+\s+)?(TODO|FIXME|HACK|XXX)\b[:\s(]*(.{0,90})")
UNSAFE = {
    "scripts": re.compile(r"\beval\s*\(|\bnew Function\s*\(|\bdangerouslySetInnerHTML\b|\.innerHTML\s*=(?!=)|\bexecSync\s*\(\s*`|\bexec\s*\(\s*`"),
    "PHP": re.compile(r"\b(?:eval|unserialize|shell_exec)\s*\("), "Ruby": re.compile(r"\b(?:Marshal\.load|YAML\.load)\s*[( ]"),
}


def line_leads(name: str, facts: dict, text: str, masked: str) -> list[dict]:
    found, lang, tests = [], facts["language"], source.is_test(name)
    lines, plain = text.split("\n"), masked.split("\n")
    markers = [n for n, line in enumerate(lines, 1) if re.match(r"(?:<{7} |>{7} )", line)]
    if len(markers) >= 2:
        found.append(lead("conflict-marker", name, markers[0], "contains unresolved merge conflict markers", "conflict"))
    unsafe = UNSAFE.get("scripts" if lang in source.SCRIPTS else lang)
    debt = []
    # Only a marker inside a comment counts; the same word in a string is data.
    commented = source.mask(text, lang, strings=False).split("\n") if DEBT.search(text) else plain
    for number, (line, code) in enumerate(zip(lines, plain), 1):
        if len(line) > 1000:
            continue
        excerpt = line.strip()[:110]
        if tests and FOCUSED.search(code):
            found.append(lead("focused-test", name, number, f"`{excerpt}` hides every other test in the file", excerpt))
        elif tests and DISABLED.search(code):
            found.append(lead("disabled-test", name, number, f"`{excerpt}`", excerpt))
        if not tests:
            if STUB.search(code) or (STUB_TEXT.search(line) and code.strip()):
                found.append(lead("stub", name, number, f"`{excerpt}`", excerpt))
            if unsafe and unsafe.search(code):
                found.append(lead("unsafe-call", name, number, f"`{excerpt}`", excerpt))
        note = DEBT.search(line)
        if note and note.group(1) not in commented[number - 1]:
            debt.append((number, note.group(1), note.group(2).strip(" */-")))
    if debt:
        urgent = next((d for d in debt if d[1] != "TODO"), debt[0])
        found.append(lead("marked-debt", name, urgent[0], f"{len(debt)} note(s), including {urgent[1]}: {urgent[2] or '(no text)'}", "debt", 0.25 * (urgent[1] != "TODO")))
    if lang != "Python" and not tests:
        for match in EMPTY_CATCH.finditer(masked):
            number = masked[:match.start()].count("\n") + 1
            commented = re.search(r"//|/\*", text[match.start():match.end()])
            if not commented:
                found.append(lead("swallowed-error", name, number, f"`{lines[number - 1].strip()[:110]}` discards the error", lines[number - 1].strip()))
    return found


def python_leads(name: str, tree: ast.Module) -> list[dict]:
    found, tests = [], source.is_test(name)

    def report(rule: str, node: ast.AST, evidence: str) -> None:
        found.append(lead(rule, name, node.lineno, evidence, f"{owner(node)}:{evidence}"))

    parents: dict = {}
    nodes = [tree]
    for node in nodes:  # Grows while it is read: a breadth-first walk that keeps parents.
        for child in ast.iter_child_nodes(node):
            parents[child] = node
            nodes.append(child)

    def owner(node) -> str:
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return node.name
        return "module"

    def dotted(node) -> str:
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""

    for node in nodes:
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Tuple) and node.test.elts:
            report("assert-tuple", node, "asserts a non-empty tuple, which is always true")
        if tests:
            continue
        if isinstance(node, ast.ExceptHandler):
            caught = dotted(node.type) if node.type else ""
            broad = node.type is None or caught in {"Exception", "BaseException"}
            silent = all(isinstance(s, (ast.Pass, ast.Continue)) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in node.body)
            if broad and silent and owner(node) != "__del__":
                report("swallowed-error", node, f"`except{' ' + caught if caught else ''}` in {owner(node)} discards every error")
        elif isinstance(node, ast.Try):
            for inner in (n for s in node.finalbody for n in ast.walk(s)):
                if isinstance(inner, ast.Return) and owner(inner) == owner(node):
                    report("return-in-finally", inner, f"`return` inside finally in {owner(node)} suppresses exceptions")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defaults = [d for d in [*node.args.defaults, *node.args.kw_defaults] if isinstance(d, (ast.List, ast.Dict, ast.Set))]
            arguments = [*node.args.posonlyargs, *node.args.args][-len(node.args.defaults):] if node.args.defaults else []
            defaulted = {a.arg for a, d in [*zip(arguments, node.args.defaults), *zip(node.args.kwonlyargs, node.args.kw_defaults)] if d in defaults}
            mutated = sorted(defaulted & _mutated_names(node)) if defaulted else []
            if mutated:
                report("mutable-default", node, f"{node.name}() changes its shared default for {', '.join(mutated)}")
        elif isinstance(node, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in node.ops):
            if any(isinstance(c, ast.Constant) and isinstance(c.value, (str, int, bytes, float)) and not isinstance(c.value, bool) for c in [node.left, *node.comparators]):
                report("identity-literal", node, "compares a literal with `is`")
        elif isinstance(node, ast.Dict):
            keys = [repr(k.value) for k in node.keys if isinstance(k, ast.Constant)]
            repeated = sorted({k for k in keys if keys.count(k) > 1})
            if repeated:
                report("duplicate-key", node, f"dictionary repeats the key {repeated[0]}; the first value is lost")
        elif isinstance(node, ast.Call):
            called = dotted(node.func)
            keywords = {k.arg: k.value for k in node.keywords}
            if re.fullmatch(r"requests\.(?:get|post|put|patch|delete|head|request)|(?:urllib\.request\.)?urlopen", called) and "timeout" not in keywords and None not in keywords:
                if not (called.endswith("urlopen") and len(node.args) >= 3):
                    report("no-timeout", node, f"`{called}` in {owner(node)} has no timeout and can wait forever")
            shell = keywords.get("shell")
            if isinstance(shell, ast.Constant) and shell.value is True and node.args and not isinstance(node.args[0], ast.Constant):
                report("unsafe-call", node, f"`{called}` in {owner(node)} builds a shell command at run time")
            elif called in {"eval", "exec", "pickle.load", "pickle.loads", "os.system", "yaml.load", "marshal.loads"} and node.args and not isinstance(node.args[0], ast.Constant):
                if not (called == "yaml.load" and ("Loader" in keywords or len(node.args) > 1)):
                    report("unsafe-call", node, f"`{called}` in {owner(node)} on a computed value")
        elif isinstance(node, ast.Raise) and node.exc is not None:
            raised = dotted(node.exc.func if isinstance(node.exc, ast.Call) else node.exc)
            function = next((p for p in _ancestors(node, parents) if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef))), None)
            klass = parents.get(function) if function else None
            # A method that raises NotImplementedError is usually an abstract contract.
            if raised == "NotImplementedError" and not isinstance(klass, ast.ClassDef):
                report("stub", node, f"{owner(node)} raises NotImplementedError")
    return found


def _ancestors(node, parents):
    while node in parents:
        node = parents[node]
        yield node


def _mutated_names(function: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if node.func.attr in {"append", "extend", "insert", "add", "update", "pop", "remove", "clear", "setdefault", "discard", "popitem", "sort"}:
                names.add(node.func.value.id)
        targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target] if isinstance(node, ast.AugAssign) else []
        names.update(t.value.id for t in targets if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name))
    return names


# --- Copied blocks ---------------------------------------------------------------

WINDOW = 8


def _shingles(name: str, masked: str, windows: dict) -> None:
    lines = [(n, re.sub(r"\s+", " ", line.strip())) for n, line in enumerate(masked.split("\n"), 1)]
    lines = [(n, line) for n, line in lines if len(line) > 3 and not re.match(r"(?:import|from|use|package|#include|export \{)\b", line)]
    for index in range(len(lines) - WINDOW + 1):
        block = [line for _, line in lines[index:index + WINDOW]]
        if sum(map(len, block)) >= 200 and len(set(block)) >= WINDOW - 2:
            windows[hash(tuple(block))].append((name, lines[index][0], lines[index + WINDOW - 1][0]))


def duplicate_leads(windows: dict) -> list[dict]:
    """Merge overlapping windows into one lead for each pair of locations."""
    pairs: dict = defaultdict(list)
    for places in windows.values():
        if 2 <= len(places) <= 6:
            first = places[0]
            for other in places[1:]:
                if first[0] != other[0] or other[1] > first[2]:
                    pairs[first[0], other[0]].append((first[1], first[2], other[1], other[2]))
    found = []
    for (a, b), spans in pairs.items():
        runs: list[list[int]] = []
        for start, end, other, _ in sorted(spans):
            # Extend a run only while both copies advance together.
            if runs and start <= runs[-1][1] and abs((other - start) - runs[-1][3]) <= 3:
                runs[-1][1] = max(runs[-1][1], end)
            else:
                runs.append([start, end, other, other - start])
        start, end, other, _ = max(runs, key=lambda r: r[1] - r[0])
        size = end - start + 1
        if size >= 12:
            where = f"{b}:{other}" if a != b else f"line {other}"
            found.append(lead("duplicate-block", a, start, f"{size} lines repeat at {where}", b, min(1.0, size / 60)))
    return found


# --- Ranking ---------------------------------------------------------------------

def track_record(state: dict | None, memory: dict) -> dict[str, float]:
    """How often each rule led to finished work here, starting from an even prior."""
    good, bad = defaultdict(int), defaultdict(int)
    for item in memory["dismissed"].values():
        bad[item.get("rule")] += 1
    for task in (state or {}).get("tasks", []):
        rule = task.get("rule")
        if rule and task["status"] == "complete":
            good[rule] += 1
        elif rule and task["status"] == "rejected":
            bad[rule] += 1
    return {rule: round((good[rule] + 2) / (good[rule] + bad[rule] + 2), 2) for rule in RULES}


def rank(atlas: Atlas, leads: list[dict], state: dict | None, memory: dict) -> list[dict]:
    record = track_record(state, memory)
    taken = {t.get("lead") for t in (state or {}).get("tasks", [])}
    hottest = max((atlas.heat(n) for n in atlas.product()), default=0) or 1
    ranked = []
    for item in leads:
        if item["id"] in memory["dismissed"] or item["id"] in taken:
            continue
        heat = atlas.heat(item["file"]) / hottest if item["file"] in atlas.files and atlas.files[item["file"]]["language"] else 0
        base = item["impact"] * CONFIDENCE[item["confidence"]] / item["effort"] ** 0.5
        ranked.append({**item, "score": round((base + item["bonus"]) * (1 + heat) * record[item["rule"]], 2)})
    return sorted(ranked, key=lambda x: (-x["score"], x["file"], x["line"] or 0))


def shortlist(ranked: list[dict], limit: int, per_rule: int = 3) -> list[dict]:
    """Keep one noisy rule from filling the list."""
    counts: dict = defaultdict(int)
    chosen = []
    for item in ranked:
        counts[item["rule"]] += 1
        if counts[item["rule"]] <= per_rule and len(chosen) < limit:
            chosen.append(item)
    return chosen


def render(chosen: list[dict], total: int, hidden: int) -> str:
    lines = [f"# Leads: {len(chosen)} of {total}" + (f" ({hidden} dismissed or already tasks)" if hidden else ""), "",
             "Reasons to look, not findings. Confirm one before adding it, or dismiss it with a reason.", ""]
    for item in chosen:
        where = item["file"] + (f":{item['line']}" if item["line"] else "")
        lines += [f"- **{item['id']}** {item['rule']} · {where} · score {item['score']}", f"  {item['evidence']}. Confirm: {item['confirm']}"]
    if not chosen:
        lines.append("No leads from static signals. Exercise the product's main workflows; most defects leave no trace here.")
    return "\n".join(lines)
