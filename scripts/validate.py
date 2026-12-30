#!/usr/bin/env python3
"""Validate structure, metadata, versions, links, Python syntax and documented commands."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from install import PACK_VERSION, SKILLS

SCRIPTS = Path(__file__).resolve().parent.parent / "skills/evolve/scripts"


def command_options() -> dict[str, set[str]]:
    """Every real command, such as "lane open", with the options it accepts."""
    sys.path.insert(0, str(SCRIPTS))
    import evolve

    found = {}

    def visit(parser: argparse.ArgumentParser, prefix: str) -> None:
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    found[prefix + name] = {o for a in child._actions for o in a.option_strings}
                    visit(child, prefix + name + " ")

    visit(evolve.parser(), "")
    return found


def documented_commands(text: str) -> list[str]:
    """Code that invokes the tool: `evolve x`, evolve.py x, or a bare `x --option`."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, re.S)
    lines = [line for block in blocks for line in re.sub(r"\\\n\s*", " ", block).splitlines()]
    prose = re.sub(r"```.*?```", "", text, flags=re.S)
    spans = [" ".join(span.split()) for span in re.findall(r"`([^`]+)`", prose)]
    called = [m.group(1) for line in lines + spans if (m := re.match(r"\s*(?:evolve|\S*python3?\s+\S*evolve\.py\"?)\s+(.+)", line))]
    return called + [span for span in spans if re.match(r"[a-z-]+(?: [a-z]+)? --[a-z]", span)]


def check_commands(text: str, options: dict[str, set[str]]) -> list[str]:
    errors = []
    for call in documented_commands(text):
        call = re.split(r"\s#|\s--\s", call + " ")[0]
        parts = re.sub(r"^--project \S+ ", "", call).split()
        name = next((n for n in (" ".join(parts[:2]), parts[0]) if n in options), None) if parts else None
        if name is None:
            # A bare span may belong to another tool; a call to evolve may not.
            if re.match(r"[a-z]", call) and f"evolve {call.strip()}" in " ".join(text.split()):
                errors.append(f"unknown command: evolve {call.strip()}")
            continue
        unknown = [o for o in re.findall(r"(?<!\S)--[a-z][a-z-]*", re.sub(r'"[^"]*"', "", call)) if o not in options[name]]
        if unknown and name != "bench":
            errors.append(f"{name} has no option {', '.join(unknown)}")
    return errors


def validate(root: Path) -> list[str]:
    errors = []
    for name in SKILLS:
        folder = root / "skills" / name
        entry = folder / "SKILL.md"
        if not entry.is_file():
            errors.append(f"Missing entrypoint: {name}")
            continue
        content = entry.read_text(encoding="utf-8")
        match = re.match(r"\A---\n(.*?)\n---\n", content, re.S)
        if not match:
            errors.append(f"Invalid frontmatter: {name}")
            continue
        header = match.group(1)
        if not re.search(rf"^name: {re.escape(name)}$", header, re.M):
            errors.append(f"Name does not match folder: {name}")
        if not re.search(r"^description: .{30,}$", header, re.M):
            errors.append(f"Missing discriminating description: {name}")
        ui = folder / "agents/openai.yaml"
        if not ui.is_file():
            errors.append(f"Missing UI metadata: {name}")
        else:
            metadata = ui.read_text(encoding="utf-8")
            if f"${name}" not in metadata:
                errors.append(f"Default prompt must invoke ${name}")
            short = re.search(r'  short_description: "(.+)"', metadata)
            if not short or not 25 <= len(short.group(1)) <= 64:
                errors.append(f"UI short description must be 25–64 characters: {name}")
    versions = {"scripts/install.py": PACK_VERSION}
    program = root / "skills/evolve/scripts/evolve.py"
    if program.is_file():
        match = re.search(r'^VERSION = "([^"]+)"', program.read_text(encoding="utf-8"), re.M)
        versions["skills/evolve/scripts/evolve.py"] = match.group(1) if match else "missing"
    plugin = root / ".claude-plugin/plugin.json"
    if plugin.is_file():
        try:
            versions[".claude-plugin/plugin.json"] = json.loads(plugin.read_text(encoding="utf-8")).get("version")
        except ValueError:
            pass  # Reported with the other JSON files.
    if len(set(versions.values())) > 1:
        errors.append("Versions disagree: " + ", ".join(f"{k} {v}" for k, v in versions.items()))
    options = command_options()
    for path in root.rglob("*"):
        if any(part in {".git", "__pycache__", ".evolve"} for part in path.relative_to(root).parts):
            continue
        if path.is_symlink():
            errors.append(f"Pack source must not contain symlinks: {path.relative_to(root)}")
        if not path.is_file():
            continue
        if path.suffix == ".py":
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except (SyntaxError, UnicodeError) as error:
                errors.append(f"Python syntax: {path.relative_to(root)}: {error}")
        if path.suffix == ".json":
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                errors.append(f"Invalid JSON: {path.relative_to(root)}")
        if path.suffix != ".md":
            continue
        text = path.read_text(encoding="utf-8")
        errors += [f"Documentation: {path.relative_to(root)}: {problem}" for problem in check_commands(text, options)]
        for link in re.findall(r"\[[^\]]*\]\(([^\s)]+)\)", text):
            if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", link) or link.startswith("#"):
                continue
            target = (path.parent / link.split("#")[0]).resolve()
            if root.resolve() not in target.parents and target != root.resolve():
                errors.append(f"Link escapes pack: {path.relative_to(root)} → {link}")
            elif not target.exists():
                errors.append(f"Broken link: {path.relative_to(root)} → {link}")
    return errors


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    args = p.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(json.dumps({"valid": False, "errors": ["Package root does not exist."]}))
        return 1
    errors = validate(root)
    print(json.dumps({"valid": not errors, "skills": len(SKILLS), "errors": errors}, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
