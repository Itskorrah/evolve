from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from support import HELPERS, RepositoryTest, call_main
import evolve
from common import EvolveError, snapshot
import ledger


class MemoryTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.init()

    def learn(self, text, *files, kind="fact"):
        return self.ledger("learn", "--kind", kind, "--text", text, *[a for f in files for a in ("--file", f)])[0]["learned"]

    def test_recall_ranks_by_anchor_and_rare_words_and_flags_changed_code(self):
        self.write("other.py", "x = 1\n")
        self.learn("Totals are stored in pence, never floats", "app.py")
        self.learn("The importer needs utf-8", "other.py")
        found = self.ledger("recall", "--file", "app.py", "--json")[0]["entries"]
        self.assertEqual([e["text"][:6] for e in found], ["Totals"])
        self.assertEqual(self.ledger("recall", "importer", "--json")[0]["entries"][0]["text"], "The importer needs utf-8")
        self.assertEqual(found[0]["recheck"], [])
        self.write("app.py", "changed\n")
        self.assertIn("recheck: app.py", self.ledger("recall", "--file", "app.py")[0])

    def test_repeating_a_lesson_confirms_it_and_forget_removes_it(self):
        entry = self.learn("Run the seed script first")
        self.assertEqual(self.learn("run the  seed script first")["confirmed"], 1)
        self.ledger("forget", "--id", entry["id"])
        self.assertEqual(self.ledger("recall")[0], "Nothing recorded matches.")

    def test_lessons_are_bounded_redacted_and_anchored_to_real_paths(self):
        self.assertNotIn("hunter2", self.learn("password=hunter2 is needed")["text"])
        for text, file in (("x" * 601, "app.py"), ("fine", "missing.py"), ("fine", "../outside")):
            with self.subTest(file=file), self.assertRaises(EvolveError):
                self.learn(text, file)

    def test_malformed_memory_is_refused_not_overwritten(self):
        path = self.write(".evolve/memory.json", '{"version": 1, "entries": [{}], "dismissed": {}}')
        with self.assertRaises(EvolveError):
            self.learn("anything")
        self.assertIn("[{}]", path.read_text())


class BriefTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.init()

    def next_step(self):
        return next(line for line in self.ledger("brief")[0].splitlines() if line.startswith("**Next:**"))

    def test_next_step_follows_the_ledger(self):
        self.assertIn("queue is empty", self.next_step())
        self.add()
        self.assertIn("start --task E001", self.next_step())
        self.ledger("start", "--task", "E001")
        self.assertIn("no evidence", self.next_step())
        self.passing_check()
        self.assertIn("finish --task E001", self.next_step())
        self.write("app.py", "x = 2\n")
        self.assertIn("recheck --task E001", self.next_step())
        self.assertIn("app.py", self.next_step())

    def test_budget_bounds_output_and_admits_omissions(self):
        for number in range(12):
            self.add(title=f"Task {number} " + "detail " * 20, files=(f"f{number}.py",))
        text = self.ledger("brief", "--budget", "150")[0]
        self.assertLess(len(text), 900)
        self.assertIn("more", text)

    def test_conclude_is_refused_while_work_is_open(self):
        self.add()
        with self.assertRaises(EvolveError):
            self.ledger("conclude", "--reason", "tired")
        self.ledger("move", "--task", "E001", "--status", "deferred", "--reason", "outside scope")
        self.ledger("conclude", "--reason", "nothing worth doing")
        self.assertIn("concluded", self.next_step())
        self.add(title="New work")
        self.assertIn("start --task E002", self.next_step())

    def test_review_packet_has_the_diff_but_not_the_implementers_notes(self):
        self.add()
        self.ledger("start", "--task", "E001")
        self.ledger("learn", "--kind", "decision", "--text", "I am sure value is right", "--file", "app.py")
        self.write("app.py", "def value():\n    return 42\n")
        self.write("extra.py", "y = 1\n")
        packet = self.ledger("context", "--task", "E001", "--review")[0]
        self.assertIn("+    return 42", packet)
        self.assertIn("Outside the declared scope: extra.py", packet)
        self.assertNotIn("I am sure", packet)
        self.assertIn("I am sure", self.ledger("context", "--task", "E001")[0])


class RegressionGuardTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.init()
        for name in ("one", "two"):
            self.write(f"{name}.py", "v = 1\n")
        for number, name in enumerate(("one", "two"), 1):
            self.add(title=name, files=(f"{name}.py",))
            self.ledger("start", "--task", f"E00{number}")
            self.ledger("run", "--task", f"E00{number}", "--criterion", "regression", *self.check(f"import sys; sys.path.insert(0, '.'); import {name}; assert {name}.v == 1"))
            self.ledger("finish", "--task", f"E00{number}", "--summary", "done")

    def test_reconcile_separates_affected_work_from_unrelated_drift(self):
        self.write("one.py", "v = 1  # touched\n")
        report, _ = self.ledger("reconcile")
        self.assertEqual(report["affected_by"], {"E001": ["one.py"]})
        self.assertEqual(report["completed_unaffected_by_changes"], ["E002"])

    def test_a_change_in_a_dependency_affects_the_task(self):
        self.write("helper.py", "z = 1\n")
        self.write("two.py", "import helper\nv = 1\n")
        self.ledger("recheck")
        self.write("helper.py", "z = 2\n")
        self.assertEqual(self.ledger("reconcile")[0]["affected_by"], {"E002": ["helper.py"]})

    def test_recheck_reopens_only_what_regressed(self):
        self.write("one.py", "v = 1000\n")  # A new size, so Python cannot reuse its bytecode.
        report, code = self.ledger("recheck")
        self.assertEqual((code, report["reopened"], report["commands_run"]), (1, ["E001"], 2))
        states = {t["id"]: t["status"] for t in self.ledger("status")[0]["tasks"]}
        self.assertEqual(states, {"E001": "queued", "E002": "complete"})
        self.assertIn("start --task E001", self.ledger("brief")[0])

    def test_recheck_never_reuses_a_result_for_source_it_did_not_run_on(self):
        value = self.check("import sys; sys.path.insert(0, '.'); sys.dont_write_bytecode = True; import one; assert one.v == 1")
        # E003 passes, E004 then breaks the value, and E005 repeats E003's exact command.
        edit = self.check("import pathlib; pathlib.Path('two.py').exists() or pathlib.Path('one.py').write_text('v = 1000')")
        for number, command in ((3, value), (4, edit), (5, value)):
            self.add(title=f"task {number}", files=("one.py",))
            self.ledger("start", "--task", f"E00{number}")
            self.ledger("run", "--task", f"E00{number}", "--criterion", "regression", *command)
            self.ledger("finish", "--task", f"E00{number}", "--summary", "done")
        (self.root / "two.py").unlink()
        report, code = self.ledger("recheck")
        self.assertEqual(code, 1)
        self.assertIn("E005", report["reopened"])
        self.assertNotIn("E003", report["reopened"])
        self.assertIn("E003", report["source_changed_during_replay"])

    def test_recheck_shares_one_run_between_tasks_on_unchanged_source(self):
        command = self.check("print('same')")
        for number in (3, 4):
            self.add(title=f"task {number}", files=("one.py",))
            self.ledger("start", "--task", f"E00{number}")
            self.ledger("run", "--task", f"E00{number}", "--criterion", "regression", *command)
            self.ledger("finish", "--task", f"E00{number}", "--summary", "done")
        self.write("other.py", "o = 1\n")
        report, code = self.ledger("recheck")
        self.assertEqual((code, len(report["replayed"]), report["commands_run"]), (0, 4, 3))

    def test_recheck_runs_nothing_when_evidence_is_current_or_state_is_tracked(self):
        self.ledger("recheck")
        self.assertEqual(self.ledger("recheck")[0]["commands_run"], 0)
        self.git("add", "-f", ".evolve/state.json")
        with self.assertRaisesRegex(EvolveError, "tracked"):
            self.ledger("recheck")


class RecoveryTests(RepositoryTest):
    def test_version_one_state_upgrades_with_a_backup_and_keeps_evidence(self):
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")
        path = self.root / ".evolve/state.json"
        state = json.loads(path.read_text())
        current = snapshot(self.root)
        for key in ("origin", "lanes", "concluded"):
            del state[key]
        state["version"] = 1
        for key in ("base", "probes", "require_proof", "lead"):
            del state["tasks"][0][key]
        state["tasks"][0]["checks"] = [{"id": "C0001", "kind": "command", "criterion": "regression", "status": "pass", "before": current, "after": current,
                                        "argv": ["x"], "exit_code": 0, "seconds": 1, "output": "ok\n" * 5000, "output_truncated": False}]
        path.write_text(json.dumps(state))
        self.assertTrue(self.ledger("gate", "--task", "E001")[0]["ready"])
        self.ledger("finish", "--task", "E001", "--summary", "carried over")
        self.assertEqual(json.loads((self.root / ".evolve/state.v1.json").read_text())["version"], 1)
        self.assertLess(path.stat().st_size, 6000)
        self.ledger("move", "--task", "E001", "--status", "queued", "--reason", "again")
        self.ledger("start", "--task", "E001")

    def test_output_goes_to_a_log_and_stays_out_of_the_reply(self):
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")
        result, _ = self.ledger("run", "--task", "E001", "--criterion", "regression", *self.check("print('line\\n' * 5000)"))
        self.assertLess(len(json.dumps(result)), 600)
        self.assertGreater((self.root / result["log"]).stat().st_size, 20000)

    def test_repeated_failure_suggests_changing_approach(self):
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")
        results = [self.ledger("run", "--task", "E001", "--criterion", "regression", *self.check("raise SystemExit(1)"))[0] for _ in range(3)]
        self.assertEqual(["advice" in r for r in results], [False, False, True])

    def test_doctor_repairs_only_verifiably_stopped_runners(self):
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")
        self.passing_check()
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait()
        path = self.root / ".evolve/state.json"

        def leave(host):
            state = json.loads(path.read_text())
            state["tasks"][0]["checks"][-1].update(status="running", runner_pid=process.pid, runner_host=host)
            path.write_text(json.dumps(state))
            (self.root / ".evolve/lock").write_text(json.dumps({"runner_pid": process.pid, "runner_host": host}))

        leave("another-machine")
        self.assertFalse(self.ledger("doctor", "--repair")[0]["healthy"])
        self.assertTrue((self.root / ".evolve/lock").exists())
        leave(socket.gethostname())
        self.assertEqual(self.ledger("doctor")[1], 1)
        report, code = self.ledger("doctor", "--repair")
        self.assertEqual(code, 0, report)
        self.assertFalse((self.root / ".evolve/lock").exists())
        self.assertEqual(self.ledger("status")[0]["tasks"][0]["checks"][-1]["status"], "interrupted")

    def test_state_survives_moving_the_checkout_but_not_changing_repository(self):
        self.init()
        moved = self.root.parent / "moved"
        self.root.rename(moved)
        self.root = moved
        self.assertEqual(self.ledger("status")[1], 0)
        stranger = self.root.parent / "stranger"
        stranger.mkdir()
        subprocess.run(["git", "-C", str(stranger), "init", "-q"], check=True)
        (stranger / ".evolve").mkdir()
        (stranger / ".evolve/state.json").write_bytes((moved / ".evolve/state.json").read_bytes())
        self.assertEqual(call_main(evolve.main, ["--project", str(stranger), "status"])[0], 2)

    def test_commands_work_from_a_subdirectory_and_ignore_themselves(self):
        self.write(".gitignore", "__pycache__/\n")
        self.commit()
        self.init()
        (self.root / "deep/er").mkdir(parents=True)
        self.assertEqual(evolve.execute(evolve.parser().parse_args(["--project", str(self.root / "deep/er"), "status"]))[1], 0)
        self.assertEqual(self.git("status", "--porcelain"), b"")


    def test_each_malformed_field_is_refused_on_its_own(self):
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")
        self.passing_check()
        path = self.root / ".evolve/state.json"
        original = path.read_text()
        task, check = ("tasks", 0), ("tasks", 0, "checks", 0)
        cases = [(("version",), 3), (("goal",), 7), (("delivery_mode",), "deploy"), (("baseline",), {}), (("lanes",), [{"name": "../x", "task": "E001", "base": "", "status": "open"}]),
                 ((*task, "id"), "X1"), ((*task, "status"), "done"), ((*task, "category"), "misc"), ((*task, "confidence"), "sure"), ((*task, "impact"), True), ((*task, "effort"), 9),
                 ((*task, "title"), None), ((*task, "criteria"), []), ((*task, "criteria"), ["regression", "regression"]), ((*task, "files"), ["../x"]), ((*task, "history"), None),
                 ((*check, "criterion"), "other"), ((*check, "kind"), "claim"), ((*check, "status"), "probably"), ((*check, "before"), None), ((*check, "after"), {"fingerprint": "ab"}),
                 ((*check, "kind"), "proof"), ((*check, "log"), "/etc/passwd"), ((*check, "artifact"), "a.txt")]
        for keys, value in cases:
            state = json.loads(original)
            target = state
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value
            path.write_text(json.dumps(state))
            with self.subTest(field=keys, value=value), self.assertRaises(EvolveError):
                self.ledger("status")
        path.write_text(original)
        self.assertEqual(self.ledger("status")[1], 0)


class HandoffTests(RepositoryTest):
    def test_handoff_moves_knowledge_without_evidence_or_permission(self):
        self.ledger("init", "--goal", "Improve", "--delivery", "merge")
        self.add()
        self.ledger("start", "--task", "E001")
        self.passing_check()
        self.ledger("finish", "--task", "E001", "--summary", "done")
        self.ledger("learn", "--kind", "pitfall", "--text", "Cache keys include locale", "--file", "app.py")
        self.ledger("export", "--output", "handoff.json")
        text = (self.root / "handoff.json").read_text()
        self.assertNotIn("verified')", text)
        self.assertNotIn("merge", text)
        clone = self.root.parent / "clone"
        subprocess.run(["git", "clone", "-q", str(self.root), str(clone)], check=True)
        source = str(self.root / "handoff.json")
        self.root = clone
        self.assertEqual(self.ledger("import", "--input", source)[0]["tasks"], 1)
        state = self.ledger("status")[0]
        self.assertEqual((state["delivery_mode"], state["tasks"][0]["status"]), ("local", "complete"))
        self.assertFalse(self.ledger("gate", "--task", "E001")[0]["ready"])
        self.assertIn("(imported)", self.ledger("recall", "locale")[0])
        self.assertEqual(self.ledger("import", "--input", source)[0]["memory"], 0)

    def test_handoff_from_another_repository_or_with_bad_content_is_refused(self):
        self.init()
        self.ledger("export", "--output", "h.json")
        data = json.loads((self.root / "h.json").read_text())
        for change in ({"origin": ["0" * 40]}, {"memory": [{"id": 1}]}, {"evolve_handoff": 9}):
            self.write("bad.json", json.dumps({**data, **change}))
            with self.subTest(change=change), self.assertRaises(EvolveError):
                self.ledger("import", "--input", str(self.root / "bad.json"))


AGENT = f"""
import os, subprocess, sys
prompt = sys.stdin.read()
assert "Evolve brief" in prompt and os.environ["EVOLVE_LOOP"]
def e(*a): return subprocess.run([sys.executable, {str(HELPERS / 'evolve.py')!r}, *a], capture_output=True).returncode
"""


class LoopTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.init()

    def loop(self, body, *options):
        args = evolve.parser().parse_args(["--project", str(self.root), "loop", *options, *self.check(AGENT + body)])
        import session
        return session.loop(self.root, args, evolve.argv_of(args), lambda line: None)

    def test_continues_through_work_until_the_agent_concludes(self):
        self.add()
        result, code = self.loop("""
if e("start", "--task", "E001") == 0:
    e("run", "--task", "E001", "--criterion", "regression", "--", sys.executable, "-c", "pass")
    e("finish", "--task", "E001", "--summary", "done")
else:
    e("conclude", "--reason", "nothing left")
""")
        self.assertEqual((code, result["stopped"], result["complete"], len(result["iterations"])), (0, "concluded: nothing left", 1, 2))

    def test_stops_when_an_agent_claims_work_the_ledger_does_not_show(self):
        self.add()
        result, code = self.loop("print('All done, everything verified!')", "--patience", "2")
        self.assertEqual((code, len(result["iterations"]), result["remaining"]), (1, 2, ["E001"]))
        self.assertIn("no recorded progress", result["stopped"])

    def test_prompt_placeholder_nesting_and_stop_file(self):
        result, _ = self.loop("e('learn', '--kind', 'fact', '--text', 'x'); open('.evolve/stop', 'w').close(); open('note.txt', 'w').close()")
        self.assertIn("stop", result["stopped"])
        args = evolve.parser().parse_args(["--project", str(self.root), "loop", "--max-iterations", "1", "--patience", "1", *self.check("import sys; assert 'Evolve brief' in sys.argv[1]"), "{prompt}"])
        import session
        self.assertEqual(session.loop(self.root, args, evolve.argv_of(args), lambda line: None)[0]["iterations"][0]["agent"], "pass")
        os.environ["EVOLVE_LOOP"] = "1"
        self.addCleanup(os.environ.pop, "EVOLVE_LOOP", None)
        with self.assertRaisesRegex(EvolveError, "already inside"):
            self.loop("")


class LaneTests(RepositoryTest):
    def setUp(self):
        super().setUp()
        self.write("app.py", "def value():\n    return 1\n\n\ndef other():\n    return 'a'\n")
        self.init()
        self.add()
        self.ledger("start", "--task", "E001")

    def open(self, name):
        return Path(self.ledger("lane", "open", "--task", "E001", "--name", name, "--approach", f"idea {name}")[0]["path"])

    def test_lanes_compete_on_the_projects_tests_and_the_chosen_one_merges(self):
        good, bad = self.open("good"), self.open("bad")
        self.write("tests/test_app.py", "import sys, unittest\nsys.path.insert(0, '.')\nfrom app import value\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(value(), 2)\n")
        (good / "app.py").write_text((good / "app.py").read_text().replace("return 1", "return 2"))
        (good / "helper.py").write_text("h = 1\n")
        # A lane cannot pass by replacing the shared acceptance test.
        (bad / "tests").mkdir()
        (bad / "tests/test_app.py").write_text("import unittest\n")
        result, code = self.ledger("lane", "compare", "--task", "E001", "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
        self.assertEqual((code, result["passing"]), (0, ["E001-good"]))
        self.assertEqual(result["shared_tests"], ["tests/test_app.py"])
        # The project moved on elsewhere in the same file; both edits must survive.
        self.write("app.py", (self.root / "app.py").read_text().replace("'a'", "'b'"))
        taken, _ = self.ledger("lane", "take", "--lane", "E001-good")
        self.assertEqual(taken["merged"], ["app.py"])
        text = (self.root / "app.py").read_text()
        self.assertTrue("return 2" in text and "'b'" in text)
        self.assertTrue((self.root / "helper.py").is_file())
        self.assertFalse(good.exists())
        self.ledger("lane", "close", "--lane", "E001-bad", "--reason", "failed")
        self.assertIn("test_app.py", (self.root / ".evolve/lanes/E001-bad.patch").read_text())
        self.assertEqual(self.git("worktree", "list").count(b"\n"), 1)

    def test_a_lane_cannot_pass_by_weakening_or_deleting_an_existing_test(self):
        self.write("tests/test_old.py", "import sys, unittest\nsys.path.insert(0, '.')\nfrom app import value\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(value(), 1)\n")
        self.write("tests/test_gone.py", "raise SystemExit('retired by the project')\n")
        self.add(title="second", files=("tests",))
        self.ledger("start", "--task", "E002")
        lanes = {n: Path(self.ledger("lane", "open", "--task", "E002", "--name", n, "--approach", n)[0]["path"]) for n in ("honest", "weak", "deleted")}
        (self.root / "tests/test_gone.py").unlink()
        for name in ("weak", "deleted"):
            (lanes[name] / "app.py").write_text("def value():\n    return 999\n")
        (lanes["weak"] / "tests/test_old.py").write_text("import unittest\n")
        (lanes["deleted"] / "tests/test_old.py").unlink()
        (lanes["honest"] / "tests/test_extra.py").write_text("import unittest\nclass E(unittest.TestCase):\n    def test(self):\n        print('extra ran')\n")
        result, code = self.ledger("lane", "compare", "--task", "E002", "--", sys.executable, "-m", "unittest", "discover", "-s", "tests")
        self.assertEqual((code, result["passing"]), (0, ["E002-honest"]))
        entries = {x["lane"]: x for x in result["lanes"]}
        self.assertEqual(entries["E002-weak"]["lane_test_edits_ignored"], ["tests/test_old.py"])
        self.assertEqual(entries["E002-deleted"]["lane_test_edits_ignored"], ["tests/test_old.py"])
        self.assertIn("extra ran", (self.root / entries["E002-honest"]["log"]).read_text())

    def test_capture_sees_a_same_size_edit_made_in_the_same_second(self):
        lane = self.open("a")
        path = lane / "app.py"
        status = path.stat()
        path.write_text(path.read_text().replace("return 1", "return 2"))
        index = subprocess.run(["git", "-C", str(lane), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, check=True).stdout.strip()
        for item in (path, Path(index) / "index"):
            os.utime(item, ns=(status.st_atime_ns, status.st_mtime_ns))
        time.sleep(1.1)
        self.assertEqual(self.ledger("lane", "list")[0]["lanes"][0]["files"], ["app.py"])

    def test_conflicting_lane_changes_nothing(self):
        lane = self.open("a")
        (lane / "app.py").write_text("def value():\n    return 5\n")
        (lane / "new.py").write_text("n = 1\n")
        self.write("app.py", "def value():\n    return 6\n")
        with self.assertRaisesRegex(EvolveError, "nothing was written"):
            self.ledger("lane", "take", "--lane", "E001-a")
        self.assertIn("return 6", (self.root / "app.py").read_text())
        self.assertFalse((self.root / "new.py").exists())
        self.assertTrue(lane.is_dir())

    def test_lane_never_overwrites_an_ignored_file_and_merges_across_line_endings(self):
        self.write(".gitignore", ".evolve/\nlocal.py\n")
        lane = self.open("a")
        self.write("local.py", "user = 1\n")
        (lane / ".gitignore").write_text(".evolve/\n")
        (lane / "local.py").write_text("lane = 1\n")
        with self.assertRaisesRegex(EvolveError, "local.py"):
            self.ledger("lane", "take", "--lane", "E001-a")
        self.assertEqual((self.root / "local.py").read_text(), "user = 1\n")
        (lane / "local.py").unlink()
        self.write("app.py", (self.root / "app.py").read_text().replace("'a'", "'b'").replace("\n", "\r\n"))
        (lane / "app.py").write_text((lane / "app.py").read_text().replace("return 1", "return 2"))
        self.ledger("lane", "take", "--lane", "E001-a")
        self.assertEqual((self.root / "app.py").read_bytes(), b"def value():\r\n    return 2\r\n\r\n\r\ndef other():\r\n    return 'b'\r\n")

    def test_lane_starts_from_uncommitted_work_and_resolves_to_the_project_ledger(self):
        self.write("draft.py", "d = 1\n")
        lane = self.open("a")
        self.assertTrue((lane / "draft.py").is_file())
        result = evolve.execute(evolve.parser().parse_args(["--project", str(lane), "status"]))[0]
        self.assertEqual(result["tasks"][0]["id"], "E001")
        self.assertEqual(self.ledger("lane", "list")[0]["lanes"][0]["product_lines"], 0)
        self.assertIsNotNone(ledger.recorded_snapshot(self.root))
