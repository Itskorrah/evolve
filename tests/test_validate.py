from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import unittest

from support import PACK_ROOT
import validate


class DocumentationTests(unittest.TestCase):
    def problems(self, text):
        return validate.check_commands(text, validate.command_options())

    def test_wrong_commands_and_options_are_reported_wherever_they_appear(self):
        for text in ("```sh\nevolve finsh --task E001\n```", "Use `evolve add --titel x`.", "`evolve lane open --task E001 --nme y`",
                     "`move --status blocked --raeson x`", '```sh\npython3 "$EVOLVE_ROOT/scripts/evolve.py" init --gaol "x"\n```',
                     "```sh\nevolve add --title x \\\n  --wrong y\n```"):
            with self.subTest(text=text):
                self.assertEqual(len(self.problems(text)), 1)

    def test_real_commands_and_other_tools_are_accepted(self):
        for text in ("`evolve prove --task E001 --criterion x -- pytest --lf`", "`git rm --cached x`", "`evolve` is a skill", "`evolve <command> --help`",
                     '`evolve learn --kind fact --text "use --force never"`', "```sh\nevolve recheck   # --not-an-option\n```", "`evolve lane list`"):
            with self.subTest(text=text):
                self.assertEqual(self.problems(text), [])

    def test_version_drift_broken_links_and_syntax_fail_the_package(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace).resolve() / "pack"
            shutil.copytree(PACK_ROOT, root, ignore=shutil.ignore_patterns(".git", ".evolve", "__pycache__"))
            self.assertEqual(validate.validate(root), [])
            plugin = root / ".claude-plugin/plugin.json"
            plugin.write_text(plugin.read_text(encoding="utf-8").replace(validate.PACK_VERSION, "9.9.9"), encoding="utf-8")
            (root / "docs/new.md").write_text("[gone](missing.md)\n", encoding="utf-8")
            (root / "scripts/bad.py").write_text("def (\n", encoding="utf-8")
            errors = "\n".join(validate.validate(root))
            for expected in ("Versions disagree", "Broken link", "Python syntax"):
                self.assertIn(expected, errors)


if __name__ == "__main__":
    unittest.main()
