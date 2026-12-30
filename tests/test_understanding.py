from __future__ import annotations

import json
import unittest

from support import RepositoryTest
from atlas import Atlas, impact
from common import EvolveError
import scout
import source


class SourceTests(unittest.TestCase):
    def test_masking_keeps_offsets_and_hides_strings_and_comments(self):
        cases = {"Python": "a = '''x\n==''' # ==\nb == 1\n", "TypeScript": "a = `x\n==`; // ==\nb == 1\n", "Rust": "fn f<'a>(x: &'a str) { x == \"==\" } /* == */\n"}
        for lang, text in cases.items():
            with self.subTest(lang=lang):
                masked = source.mask(text, lang)
                self.assertEqual(len(masked), len(text))
                self.assertEqual([i for i, c in enumerate(text) if c == "\n"], [i for i, c in enumerate(masked) if c == "\n"])
                self.assertEqual(masked.count("=="), 1)

    def test_recognises_tests_across_conventions(self):
        for name in ("tests/a.py", "pkg/test_a.py", "a_test.go", "src/a.test.ts", "src/__tests__/a.js", "src/AppTest.java", "spec/a_spec.rb"):
            self.assertTrue(source.is_test(name), name)
        for name in ("src/latest.py", "contest.py", "src/attestation.ts", "testimonials.js", "src/Contest.java"):
            self.assertFalse(source.is_test(name), name)


class AtlasTests(RepositoryTest):
    def edges(self, files):
        for name, text in files.items():
            self.write(name, text)
        atlas = Atlas.load(self.root)
        return atlas, {(a, b) for a, targets in atlas.imports.items() for b in targets}

    def test_python_absolute_relative_src_and_sibling_imports(self):
        _, edges = self.edges({
            "src/pkg/__init__.py": "", "src/pkg/core.py": "from . import util\nfrom .sub.deep import x\nimport json\n", "src/pkg/util.py": "",
            "src/pkg/sub/__init__.py": "", "src/pkg/sub/deep.py": "from ..util import y\n", "tests/test_core.py": "from pkg.core import run\n",
            "tools/a.py": "import b\n", "tools/b.py": "", "src/pkg/typed.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .core import run\n"})
        self.assertLessEqual({("src/pkg/core.py", "src/pkg/util.py"), ("src/pkg/core.py", "src/pkg/sub/deep.py"), ("src/pkg/sub/deep.py", "src/pkg/util.py"),
                              ("tests/test_core.py", "src/pkg/core.py"), ("tools/a.py", "tools/b.py")}, edges)
        self.assertNotIn(("src/pkg/typed.py", "src/pkg/core.py"), edges)

    def test_script_go_rust_java_and_c_imports(self):
        _, edges = self.edges({
            "web/package.json": "{}", "web/src/app.ts": "import { a } from './lib/a.js'\nexport * from '@/lib'\nimport x from 'lodash'\n// import './ghost'\n",
            "web/src/ghost.ts": "", "web/src/lib/a.ts": "", "web/src/lib/index.ts": "", "packages/ui/package.json": '{"name": "@acme/ui"}', "packages/ui/src/index.ts": "",
            "web/src/page.tsx": "const ui = require('@acme/ui')\n", "test/root.js": "require('..')\n", "index.js": "",
            "go.mod": "module example.com/m\n", "cmd/main.go": 'package main\nimport (\n\t"fmt"\n\t"example.com/m/store"\n)\n', "store/store.go": "package store\n", "store/store_test.go": "package store\n",
            "crate/src/lib.rs": "mod parse;\nuse crate::net::Client;\n", "crate/src/parse.rs": "", "crate/src/net/mod.rs": "",
            "java/com/acme/App.java": "import com.acme.util.Text;\n", "java/com/acme/util/Text.java": "", "c/main.c": '#include "util/io.h"\n#include <stdio.h>\n', "c/util/io.h": ""})
        self.assertLessEqual({("web/src/app.ts", "web/src/lib/a.ts"), ("web/src/app.ts", "web/src/lib/index.ts"), ("web/src/page.tsx", "packages/ui/src/index.ts"),
                              ("test/root.js", "index.js"), ("cmd/main.go", "store/store.go"), ("store/store_test.go", "store/store.go"), ("crate/src/lib.rs", "crate/src/parse.rs"),
                              ("crate/src/lib.rs", "crate/src/net/mod.rs"), ("java/com/acme/App.java", "java/com/acme/util/Text.java"), ("c/main.c", "c/util/io.h")}, edges)
        self.assertNotIn(("web/src/app.ts", "web/src/ghost.ts"), edges)

    def test_impact_reports_dependants_tests_history_and_docs(self):
        self.write("svc.py", "import app\n")
        self.write("top.py", "import svc\n")
        self.write("tests/test_svc.py", "import svc\n")
        self.write("README.md", "See app.py for details.\n")
        for number in range(4):
            self.write("app.py", f"x = {number}\n")
            self.write("schema.sql.py", f"y = {number}\n")
            self.commit(f"fix: step {number}")
        data = impact(Atlas.load(self.root), ["app.py"])
        self.assertEqual(data["dependants"], ["svc.py", "top.py"])
        self.assertEqual(data["direct"], ["svc.py"])
        self.assertEqual(data["tests"], ["tests/test_svc.py"])
        self.assertEqual(data["usually_changes_with"][0]["file"], "schema.sql.py")
        self.assertEqual(data["docs"], ["README.md"])

    def test_excludes_credentials_generated_files_and_symlinks(self):
        self.write("vendor/a.py", "raise RuntimeError")
        self.write(".env", "secret=never-read")
        self.git("add", "-f", "vendor", ".env")
        data, _ = self.ledger("map", "--files")
        self.assertIn("app.py", data["files"])
        self.assertEqual(set(data["excluded"]), {"vendor/a.py", ".env"})
        self.assertNotIn("never-read", json.dumps(data))
        limited, _ = self.ledger("map", "--files", "--max-files", "1")
        self.assertIn("file limit", limited["excluded"].values())

    def test_reading_the_map_does_not_create_state_and_the_cache_follows_edits(self):
        self.ledger("map")
        self.assertFalse((self.root / ".evolve").exists())
        self.init()
        self.assertEqual(Atlas.load(self.root).files["app.py"]["symbols"][0][0], "value")
        self.assertTrue((self.root / ".evolve/cache/facts.json").is_file())
        self.write("app.py", "def renamed():\n    pass\n")
        self.assertEqual(Atlas.load(self.root).files["app.py"]["symbols"][0][0], "renamed")
        (self.root / ".evolve/cache/facts.json").write_text("{broken")
        self.assertEqual(Atlas.load(self.root).files["app.py"]["symbols"][0][0], "renamed")

    def test_commands_come_from_declared_scripts(self):
        self.write("package.json", '{"scripts": {"test": "x", "lint": "y", "postinstall": "z"}}')
        self.write("pnpm-lock.yaml", "")
        self.write("Makefile", "check:\n\ttrue\n")
        found = [c for c, _ in Atlas.load(self.root).commands()]
        self.assertLessEqual({"pnpm run test", "pnpm run lint", "make check"}, set(found))
        self.assertFalse(any("postinstall" in c for c in found))


class ScoutTests(RepositoryTest):
    def leads(self, **files):
        for name, text in files.items():
            self.write(name.replace("__", "/").replace("_DOT_", "."), text)
        found = scout.scout(Atlas.load(self.root))
        return {(x["rule"], x["file"], x["line"]) for x in found}

    def test_python_faults_are_reported_and_lookalikes_are_not(self):
        found = self.leads(bad_DOT_py="""import requests
def add(x, seen=[]):
    seen.append(x)
def quiet():
    try:
        add(1)
    except Exception:
        pass
def lost():
    try:
        return 1
    finally:
        return 2
def same(x):
    return x is 'a'
D = {'a': 1, 'a': 2}
requests.get('http://localhost')
def later():
    raise NotImplementedError
""", good_DOT_py="""import requests
def read(x, seen=[]):
    return x in seen
def narrow():
    try:
        read(1)
    except KeyError:
        pass
def same(x):
    return x is None or x is True
requests.get('http://localhost', timeout=3)
class Base:
    def later(self):
        raise NotImplementedError
""")
        self.assertEqual({(r, l) for r, f, l in found if f == "bad.py"}, {
            ("mutable-default", 2), ("swallowed-error", 7), ("return-in-finally", 13), ("identity-literal", 15), ("duplicate-key", 16), ("no-timeout", 17), ("stub", 19)})
        self.assertFalse([x for x in found if x[1] == "good.py"])

    def test_script_tests_docs_and_copies(self):
        block = "".join(f"  const total{n} = compute{n}(input, {n}) * factor{n};\n" for n in range(14))
        found = self.leads(**{
            "a_DOT_ts": f"export function a() {{\n{block}}}\ntry {{ go() }} catch (e) {{}}\n// FIXME: wrong for zero\n",
            "b_DOT_ts": f"export function b() {{\n{block}}}\ntry {{ go() }} catch (e) {{ /* expected */ }}\nconst s = '// TODO: text';\n",
            "a_DOT_test_DOT_ts": "it.only('x', () => {})\nit.skip('y', () => {})\n",
            "README_DOT_md": "[ok](a.ts) [gone](docs/missing.md)\n\n```\n[example](nope.md)\nnpm run ship\nnpm run lint\n```\n",
            "package_DOT_json": '{"scripts": {"lint": "x"}}'})
        rules = {(r, f) for r, f, _ in found}
        self.assertLessEqual({("swallowed-error", "a.ts"), ("marked-debt", "a.ts"), ("duplicate-block", "a.ts"), ("focused-test", "a.test.ts"), ("disabled-test", "a.test.ts"),
                              ("broken-link", "README.md"), ("missing-script", "README.md")}, rules)
        self.assertFalse(rules & {("swallowed-error", "b.ts"), ("marked-debt", "b.ts")})
        self.assertEqual(len([1 for r, _, _ in found if r in {"broken-link", "missing-script"}]), 2)

    def test_dismissal_is_permanent_and_lowers_the_rule(self):
        self.init()
        self.leads(a_DOT_py="# TODO: one\nx = 1\n", b_DOT_py="# TODO: two\ny = 1\n")
        first, _ = self.ledger("scout", "--rule", "marked-debt", "--json")
        self.assertEqual(first["total"], 2)
        self.ledger("dismiss", "--lead", first["leads"][0]["id"], "--reason", "intentional")
        second, _ = self.ledger("scout", "--rule", "marked-debt", "--json")
        self.assertEqual([x["id"] for x in second["leads"]], [first["leads"][1]["id"]])
        self.assertLess(second["leads"][0]["score"], first["leads"][1]["score"])
        self.write("a.py", "\n\n# TODO: one\nx = 1\n")
        self.assertEqual(self.ledger("scout", "--rule", "marked-debt", "--json")[0]["total"], 1)

    def test_confirmed_lead_becomes_a_task_once(self):
        self.init()
        self.leads(a_DOT_py="def f(x, s=[]):\n    s.append(x)\n")
        lead = self.ledger("scout", "--rule", "mutable-default", "--json")[0]["leads"][0]
        self.ledger("add", "--lead", lead["id"], "--criterion", "regression")
        task = self.ledger("status")[0]["tasks"][0]
        self.assertEqual((task["files"], task["category"], task["lead"]), (["a.py"], "correctness", lead["id"]))
        self.assertEqual(self.ledger("scout", "--rule", "mutable-default", "--json")[0]["total"], 0)
        with self.assertRaises(EvolveError):
            self.ledger("add", "--lead", lead["id"], "--criterion", "regression")

    def test_import_cycles_name_the_pair(self):
        self.leads(a_DOT_py="import b\n", b_DOT_py="import a\n")
        lead = self.ledger("scout", "--rule", "import-cycle", "--json")[0]["leads"][0]
        self.assertIn("a.py and b.py import each other", lead["evidence"])
