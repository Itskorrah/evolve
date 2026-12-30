"""Language-aware source reading: masking, symbols, imports and test recognition.

Python is parsed. Other languages use small, conservative patterns; callers must
treat their results as leads, and `GRAPHED` says where dependency edges exist.
"""
from __future__ import annotations

import ast
from bisect import bisect_left, bisect_right
import io
from pathlib import PurePosixPath
import re
import tokenize

LANGUAGES = {".py": "Python", ".rs": "Rust", ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript",
             ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
             ".vue": "Vue", ".svelte": "Svelte", ".go": "Go", ".swift": "Swift", ".kt": "Kotlin", ".java": "Java",
             ".cs": "C#", ".cpp": "C++", ".cc": "C++", ".hpp": "C++", ".c": "C", ".h": "C", ".rb": "Ruby",
             ".php": "PHP", ".ex": "Elixir", ".exs": "Elixir", ".scala": "Scala", ".dart": "Dart", ".sh": "Shell"}
SCRIPTS = {"TypeScript", "JavaScript", "Vue", "Svelte"}
GRAPHED = {"Python", "Go", "Rust", "Java", "Kotlin", "Scala", "C", "C++", "Ruby", "PHP"} | SCRIPTS
HASH_COMMENTS = {"Ruby", "Shell", "Elixir", "PHP"}
BRANCHES = re.compile(r"\b(?:if|elif|for|while|case|catch|except|when|rescue|guard|match|switch)\b|&&|\|\||\?\?")
DEFINITIONS = {
    "scripts": r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?|class|interface|enum)\s+(\w+)|^\s*(?:export\s+)?(?:const|let)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*(?::[^=]+)?=>",
    "Go": r"^func\s+(?:\([^)]*\)\s*)?(\w+)|^type\s+(\w+)",
    "Rust": r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+|const\s+|unsafe\s+)*(?:fn|struct|enum|trait|mod)\s+(\w+)",
    "Ruby": r"^\s*(?:def|class|module)\s+([\w.?!]+)",
    "Elixir": r"^\s*(?:defp?|defmodule)\s+([\w.?!]+)",
    "typed": r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|override|open|suspend|async|sealed|data|virtual)\s+)*(?:(?:class|interface|enum|record|struct|object|protocol|extension|trait|func|fun|function|def)\s+(\w+)|[\w<>\[\],.?]+\s+(\w+)\s*\([^;]*\)\s*(?:throws\s+[\w, ]+)?\{)",
}


def language(path: str) -> str | None:
    return LANGUAGES.get(PurePosixPath(path).suffix.lower())


def is_test(path: str) -> bool:
    pure = PurePosixPath(path)
    if any(part.lower() in {"test", "tests", "__tests__", "spec", "specs", "testing", "testdata", "e2e"} for part in pure.parts[:-1]):
        return True
    name = pure.name
    return bool(re.search(r"(?:^test_|_test\.|_spec\.|\.test\.|\.spec\.|\.cy\.|^conftest\.py$)", name)
                or re.search(r"(?:Test|Tests|Spec)\.(?:java|kt|cs|swift|scala|php)$", name))


def mask(text: str, lang: str | None, strings: bool = True) -> str:
    """Blank comments (and strings) with spaces, keeping every offset and newline."""
    if lang == "Python" and strings:
        masked = _mask_python(text)
        if masked is not None:
            return masked
    blank = lambda s: re.sub(r"[^\n]", " ", s)
    quotes = [r'"""[\s\S]*?"""', r'"(?:\\.|[^"\\\n])*"']
    if lang in SCRIPTS | {"Go"}:
        quotes.append(r"`(?:\\.|[^`\\])*`")
    # A Rust lifetime or an apostrophe in prose is not an opening quote.
    quotes.append(r"'(?:\\[^\n']+|[^'\\\n])'" if lang in {"Rust", "C", "C++", "Java", "Go", "Kotlin", "C#", "Scala", "Swift"} else r"'(?:\\.|[^'\\\n])*'")
    comments = [r"/\*[\s\S]*?\*/", r"//[^\n]*"] if lang not in {"Ruby", "Shell", "Elixir", "Python"} else []
    if lang in HASH_COMMENTS or lang == "Python":
        comments.append(r"#[^\n]*")
    keep = () if strings else ("'", '"', "`")
    return re.sub("|".join(comments + quotes), lambda m: m.group() if m.group().startswith(keep) else blank(m.group()), text)


def _mask_python(text: str) -> str | None:
    hidden = {tokenize.COMMENT, tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1),
              getattr(tokenize, "FSTRING_START", -1), getattr(tokenize, "FSTRING_END", -1)}
    lines = [list(line) for line in io.StringIO(text)]
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type in hidden:
                for row in range(token.start[0] - 1, min(token.end[0], len(lines))):
                    line = lines[row]
                    begin = token.start[1] if row == token.start[0] - 1 else 0
                    end = token.end[1] if row == token.end[0] - 1 else len(line)
                    for column in range(begin, min(end, len(line))):
                        if line[column] not in "\r\n":
                            line[column] = " "
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return None
    return "".join("".join(line) for line in lines)


def parse_python(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None


def describe(path: str, text: str) -> dict:
    """Facts that depend only on this file's bytes, so they can be cached by digest."""
    lang = language(path)
    facts = {"language": lang, "lines": text.count("\n") + (not text.endswith("\n") and bool(text)),
             "branches": 0, "symbols": [], "imports": []}
    tree = parse_python(text) if lang == "Python" else None
    if tree is not None:
        # One traversal serves every fact; large repositories are mostly tree walking.
        nodes = list(ast.walk(tree))
        lines = sorted(line for node in nodes for line in _branch_lines(node))
        facts["branches"] = len(lines)
        facts["symbols"] = _python_symbols(tree, lines)
        facts["imports"] = _python_imports(nodes)
    elif lang:
        masked = mask(text, lang)
        facts["branches"] = len(BRANCHES.findall(masked))
        facts["symbols"] = _pattern_symbols(masked, lang)
        facts["imports"] = _pattern_imports(mask(text, lang, strings=False), lang)
    return facts


def _branch_lines(node: ast.AST) -> list[int]:
    """The line of each decision this node adds."""
    if isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.Assert)):
        return [node.lineno]
    if isinstance(node, ast.BoolOp):
        return [node.lineno] * (len(node.values) - 1)
    if isinstance(node, ast.comprehension):
        return [node.target.lineno]
    return [node.pattern.lineno] if isinstance(node, ast.match_case) else []


def _python_symbols(tree: ast.Module, branches: list[int]) -> list[list]:
    found = []

    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                function = not isinstance(child, ast.ClassDef)
                found.append([name, child.lineno, child.end_lineno, bisect_right(branches, child.end_lineno) - bisect_left(branches, child.lineno) if function else 0])
                if not function:
                    visit(child, name + ".")

    visit(tree, "")
    return found


def _python_imports(nodes: list[ast.AST]) -> list[str]:
    found = []
    # Imports that exist only for a type checker are not dependencies at run time.
    typing_only = {inner for node in nodes if isinstance(node, ast.If) and ast.unparse(node.test).endswith("TYPE_CHECKING")
                   for statement in node.body for inner in ast.walk(statement)}
    for node in nodes:
        if node in typing_only:
            continue
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            found.append(base)
            joint = "" if base.endswith(".") or not base else "."
            found += [f"{base}{joint}{alias.name}" for alias in node.names if alias.name != "*"]
    return sorted({name for name in found if name.strip(".")} | {name for name in found if name and not name.strip(".")})


def _pattern_symbols(masked: str, lang: str) -> list[list]:
    pattern = re.compile(DEFINITIONS["scripts" if lang in SCRIPTS else lang if lang in DEFINITIONS else "typed"])
    lines = masked.splitlines()
    starts = []
    for number, line in enumerate(lines, 1):
        match = pattern.match(line)
        name = next((g for g in match.groups() if g), None) if match else None
        if name and name not in {"if", "for", "while", "switch", "catch", "return", "else", "new"}:
            starts.append((name, number))
    # Without a parser a symbol is taken to end where the next one begins.
    ends = [start - 1 for _, start in starts[1:]] + [len(lines)]
    return [[name, start, end, len(BRANCHES.findall("\n".join(lines[start - 1:end])))]
            for (name, start), end in zip(starts, ends)]


def _pattern_imports(text: str, lang: str) -> list[str]:
    if lang in SCRIPTS:
        pattern = r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\(\s*)['"]([^'"\n]+)['"]"""
    elif lang == "Go":
        blocks = "\n".join(re.findall(r"^import\s*\(([\s\S]*?)\)", text, re.M))
        return sorted(set(re.findall(r'"([^"\n]+)"', blocks) + re.findall(r'^import\s+(?:\w+\s+)?"([^"\n]+)"', text, re.M)))
    elif lang == "Rust":
        modules = ["mod:" + name for name in re.findall(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;", text, re.M)]
        return sorted(set(modules + re.findall(r"\b((?:crate|super|self)(?:::\w+)+)", text)))
    elif lang in {"Java", "Kotlin", "Scala"}:
        pattern = r"^\s*import\s+(?:static\s+)?([\w.]+)"
    elif lang in {"C", "C++"}:
        pattern = r'^\s*#\s*include\s*"([^"\n]+)"'
    elif lang == "Ruby":
        pattern = r"""^\s*require_relative\s*\(?\s*['"]([^'"\n]+)['"]"""
    elif lang == "PHP":
        pattern = r"^\s*use\s+([\w\\]+)"
    else:
        return []
    return sorted(set(re.findall(pattern, text, re.M)))
