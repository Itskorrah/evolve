from __future__ import annotations

import subprocess
import sys
import time
import unittest

from support import HELPERS, RepositoryTest
from common import EvolveError
import proof
import source

SUITE = ["--", sys.executable, "-m", "unittest", "discover", "-s", "tests"]
TEST = "import sys, unittest\nsys.path.insert(0, '.')\nfrom app import value\n\nclass T(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(value(), {})\n"


class ProveTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.init()
        self.ledger("add", "--title", "Fix", "--evidence", "wrong value", "--category", "correctness",
                    "--criterion", "regression", "--file", "app.py", "--require-proof")
        self.ledger("start", "--task", "E001")

    def prove(self, *command, extra=()):
        return self.ledger("prove", "--task", "E001", "--criterion", "regression", *extra, *(command or SUITE))

    def fix(self):
        self.write("app.py", "def value():\n    return 2\n")

    def test_check_that_fails_before_and_passes_after_is_proven(self):
        self.fix()
        self.write("tests/test_app.py", TEST.format(2))
        result, code = self.prove()
        self.assertEqual((code, result["verdict"]), (0, "proven"))
        self.assertEqual(result["carried_tests"], ["tests/test_app.py"])
        gate, _ = self.ledger("gate", "--task", "E001")
        self.assertTrue(gate["ready"])
        self.assertEqual(gate["strength"], "proven")
        self.assertEqual(self.git("worktree", "list").count(b"\n"), 1)
        self.assertEqual(list((self.root / ".evolve/scratch").iterdir()), [])

    def test_check_that_also_passes_before_is_vacuous_and_cannot_finish(self):
        self.fix()
        self.write("tests/test_app.py", TEST.format(2).replace("assertEqual(value(), 2)", "assertTrue(value())"))
        result, code = self.prove()
        self.assertEqual((code, result["verdict"], result["status"]), (1, "vacuous", "fail"))
        with self.assertRaises(EvolveError):
            self.ledger("finish", "--task", "E001", "--summary", "unproven")

    def test_an_ordinary_pass_does_not_satisfy_required_proof(self):
        self.fix()
        self.passing_check()
        gate, code = self.ledger("gate", "--task", "E001")
        self.assertEqual(code, 1)
        self.assertIn("proof required", gate["reasons"][0])

    def test_missing_interface_before_the_change_is_structural_not_proven(self):
        self.write("app.py", "def value():\n    return 1\n\ndef added():\n    return 3\n")
        self.write("tests/test_app.py", TEST.format(3).replace("value", "added"))
        result, code = self.prove()
        self.assertEqual((code, result["verdict"]), (0, "structural"))
        self.assertEqual(self.ledger("gate", "--task", "E001")[0]["strength"], "structural")

    def test_environment_failure_in_isolation_is_not_mistaken_for_proof(self):
        self.write(".gitignore", ".evolve/\nlocal_config.py\n")
        self.write("local_config.py", "setting = 1\n")
        self.fix()
        command = self.check("import sys; sys.path.insert(0, '.'); import local_config")
        result, code = self.prove(*command)
        self.assertEqual((code, result["verdict"]), (1, "inconclusive"))
        self.assertIn("--link", result["explanation"])

    def test_proof_lapses_when_its_test_is_edited(self):
        self.fix()
        self.write("tests/test_app.py", TEST.format(2))
        self.prove()
        self.write("tests/test_app.py", TEST.format(2) + "# weakened\n")
        self.passing_check()
        self.assertIn("proof required", self.ledger("gate", "--task", "E001")[0]["reasons"][0])

    def test_base_includes_uncommitted_and_untracked_work_without_touching_the_index(self):
        self.ledger("move", "--task", "E001", "--status", "rejected", "--reason", "replaced")
        self.write("app.py", "def value():\n    return 7\n")
        self.write("notes.txt", "user draft\n")
        before = self.git("status", "--porcelain")
        self.add(title="Second")
        self.ledger("start", "--task", "E002")
        self.assertEqual(before, self.git("status", "--porcelain"))
        base = self.ledger("status", "--full")[0]["tasks"][1]["base"]
        self.assertIn(b"return 7", self.git("show", f"{base}:app.py"))
        self.assertEqual(self.git("show", f"{base}:notes.txt"), b"user draft\n")
        self.assertNotIn(b"evolve", self.git("branch", "--all"))

    def test_resumed_task_keeps_its_original_base(self):
        first = self.ledger("status", "--full")[0]["tasks"][0]["base"]
        self.fix()
        self.ledger("move", "--task", "E001", "--status", "blocked", "--reason", "waiting")
        self.ledger("move", "--task", "E001", "--status", "queued", "--reason", "resumed")
        self.ledger("start", "--task", "E001")
        self.assertEqual(first, self.ledger("status", "--full")[0]["tasks"][0]["base"])

    def test_nothing_changed_is_an_actionable_error(self):
        with self.assertRaisesRegex(EvolveError, "no before and after"):
            self.prove()


class ProbeTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")
        self.write("app.py", "def value(n=5):\n    if n > 3 and n < 10:\n        return 'big'\n    return 'small'\n")

    def probe(self, assertion, *extra):
        self.write("tests/test_app.py", f"import sys, unittest\nsys.path.insert(0, '.')\nfrom app import value\nclass T(unittest.TestCase):\n    def test(self):\n{assertion}")
        return self.ledger("probe", "--task", "E001", "--max", "30", *extra, *SUITE)

    def test_weak_assertions_leave_named_survivors(self):
        before = (self.root / "app.py").read_bytes()
        result, code = self.probe("        self.assertEqual(value(5), 'big')\n")
        self.assertEqual(code, 0)
        self.assertTrue(any(s.startswith("app.py:2:") for s in result["unnoticed"]))
        self.assertEqual(before, (self.root / "app.py").read_bytes())
        self.assertTrue(any("probe" in a for a in self.ledger("gate", "--task", "E001")[0]["advice"]))
        self.assertEqual(self.probe("        self.assertEqual(value(5), 'big')\n", "--max-survivors", "0")[1], 1)

    def test_boundary_assertions_notice_every_fault(self):
        cases = {3: "small", 4: "big", 9: "big", 10: "small", 5: "big", 2: "small"}
        body = "".join(f"        self.assertEqual(value({n}), {v!r})\n" for n, v in cases.items()) + "        self.assertEqual(value(), 'big')\n"
        result, _ = self.probe(body)
        # The default argument can become 6 without any observable difference.
        self.assertEqual([s.split(":")[1] for s in result["unnoticed"]], ["1"])

    def test_a_slow_command_is_reported_instead_of_overrunning_the_budget(self):
        with self.assertRaisesRegex(EvolveError, "narrower test command"):
            self.ledger("probe", "--task", "E001", "--budget", "1", *self.check("import time; time.sleep(1.2)"))

    @unittest.skipIf(sys.platform == "win32", "Windows ends processes without a signal")
    def test_termination_removes_the_scratch_checkout(self):
        process = subprocess.Popen([sys.executable, str(HELPERS / "evolve.py"), "--project", str(self.root), "probe", "--task", "E001",
                                    *self.check("import time; time.sleep(20)")], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        scratch = self.root / ".evolve/scratch"
        deadline = time.monotonic() + 10
        while not (scratch.is_dir() and any((p / "app.py").exists() for p in scratch.iterdir())) and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)
        process.terminate()
        process.communicate(timeout=10)
        self.assertEqual(process.returncode, 130)
        self.assertEqual(list(scratch.iterdir()), [])

    def test_mutants_ignore_strings_comments_and_invalid_python(self):
        text = "x = 'a == b'  # 1 == 1\ny = f'{1 == 2}'\nz = a == b\n"
        found = proof.mutants("m.py", text, {1, 2, 3})
        self.assertNotIn(1, [m["line"] for m in found])
        self.assertIn("z = a != b", [m["became"] for m in found])
        self.assertTrue(all(source.parse_python(m["text"]) for m in found))

    def test_mutants_cover_c_like_languages_and_keep_line_endings(self):
        found = proof.mutants("m.ts", 'if (a === b && !ok) {\r\n  s = "&&"; // ||\r\n}\r\n', {1, 2, 3})
        became = {m["became"] for m in found}
        self.assertLessEqual({"if (a !== b && !ok) {", "if (a === b || !ok) {", "if (a === b && ok) {"}, became)
        self.assertEqual({m["line"] for m in found}, {1})
        self.assertTrue(all(m["text"].count("\r\n") == 3 for m in found))

    def test_sampling_spreads_over_lines_before_repeating_one(self):
        items = [{"file": "a", "line": n // 5, "text": str(n)} for n in range(50)]
        self.assertEqual(len({i["line"] for i in proof.spread(items, 10)}), 10)
        self.assertEqual(len({i["line"] for i in proof.spread(items, 4)}), 4)
        self.assertEqual(len(proof.spread(items, 500)), 50)
