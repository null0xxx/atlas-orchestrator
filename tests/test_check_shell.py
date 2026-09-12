"""Behavioral test for the `make check-shell` gate (F1): it must FAIL on a
syntax-broken shell script, and it must cover scripts/*.sh."""
import os
import pathlib
import subprocess
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_MAKEFILE = _ROOT / "Makefile"


def _check_shell_command() -> str:
    """Return the real `check-shell` recipe as a runnable /bin/sh command line.

    CONTINUATION LINES ARE JOINED. This used to take `lines[i + 1]` and stop, which
    was correct while the recipe was one line and silently wrong the moment it was
    not: on 2026-09-12 the recipe grew to several `\`-continued lines and this
    returned `rc=0; shells="sh"; \` -- a fragment. The fragment happened to exit
    non-zero, so `test_broken_script_makes_gate_fail` still PASSED, for entirely
    the wrong reason. `test_the_whole_recipe_was_extracted` below exists so that
    cannot recur silently.
    """
    lines = _MAKEFILE.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if line.startswith("check-shell:"):
            start = i + 1
            break
    else:  # pragma: no cover
        raise AssertionError("no check-shell target in Makefile")

    collected = []
    for line in lines[start:]:
        if not line.startswith("\t"):      # the recipe ends at the first non-tab line
            break
        collected.append(line.lstrip("\t"))
        if not line.rstrip().endswith("\\"):
            break

    recipe = "\n".join(collected)
    if recipe.startswith("@"):
        recipe = recipe[1:]
    return recipe.replace("$$", "$")  # make-escaped $$ -> shell $


class TestCheckShellGate(unittest.TestCase):
    def setUp(self):
        self.cmd = _check_shell_command()

    def _run_in(self, tmp: str) -> int:
        return subprocess.run(
            ["sh", "-c", self.cmd], cwd=tmp, capture_output=True
        ).returncode

    def test_broken_script_makes_gate_fail(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            with open(os.path.join(tmp, "scripts", "bad.sh"), "w") as f:
                f.write("if [\n")  # unterminated test -> sh -n exit 2
            self.assertNotEqual(self._run_in(tmp), 0)

    def test_valid_scripts_pass(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "scripts"))
            with open(os.path.join(tmp, "scripts", "good.sh"), "w") as f:
                f.write("echo ok\n")
            self.assertEqual(self._run_in(tmp), 0)

    def test_recipe_covers_scripts_glob(self):
        self.assertIn("scripts/*.sh", self.cmd)
        self.assertNotIn("|| true", self.cmd)

    def test_the_whole_recipe_was_extracted(self):
        """A truncated extraction turns every test in this module into a test of a
        fragment. The fragment can still exit non-zero, so the failure is invisible
        -- which is exactly what happened before the extractor learned about
        continuations."""
        self.assertNotEqual(self.cmd.strip(), "",
                            "no recipe was extracted at all")
        self.assertFalse(self.cmd.rstrip().endswith("\\"),
                         "the extracted recipe ends in a line continuation, so it "
                         "is a fragment, not the recipe")
        self.assertIn("exit $rc", self.cmd,
                      "the recipe's final exit was not captured — every assertion "
                      "here would then be judging a partial command")

    def test_it_runs_every_installed_shell_not_just_sh(self):
        """A syntax gate is worth as much as the strictest parser it runs, and the
        host `sh` is dash, which is permissive. Killed by: narrowing the recipe
        back to a single `sh -n`."""
        for shell in ("dash", "posh", "busybox"):
            with self.subTest(shell=shell):
                self.assertIn(shell, self.cmd)


if __name__ == "__main__":
    unittest.main()
