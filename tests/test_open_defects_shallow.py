# tests/test_open_defects_shallow.py — "cannot verify" is not "is fake".
#
# MEASURED. `actions/checkout@v4` clones with `fetch-depth: 1` by default, so on
# GitHub this repository has exactly ONE commit and no closure sha resolves.
# `check_open_defects` then printed:
#
#     UNBACKED CLOSURE CLAIM(S)
#       x A1: closure sha adb087bf1015 does not resolve in this repository.
#             A closure receipt must point at a real commit.
#       ... (once per item)
#
# Every one of those receipts was genuine. The gate accused twenty-odd honest
# closures of forgery, and buried the real cause — that there was nothing present
# to check them against. It ran RED on four consecutive pushes saying so, and was
# not noticed because only the LOCAL pipeline was being read.
#
# Both cases still FAIL, and that is not in question: an unverifiable ledger is not
# a passing one, and treating "cannot check" as "checked" is the false green this
# gate exists to prevent. What changed is that the two now read differently,
# because only one of them tells the operator what to do.
import os
import pathlib
import subprocess
import tempfile
import unittest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_WORKFLOW = _ROOT / ".github" / "workflows" / "check.yml"


class TestTheWorkflowGivesTheGateWhatItNeeds(unittest.TestCase):
    """Killed by: removing `fetch-depth: 0`, which is what the default was.

    The gate reads git history; the checkout decides whether there is any. That
    dependency is invisible in both files, so it is asserted here."""

    def test_the_ci_checkout_fetches_full_history(self):
        text = _WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("fetch-depth: 0", text,
                      "check.yml runs `make ci`, which verifies every closure "
                      "receipt against git history. A shallow checkout has none.")

    def test_the_reason_travels_with_the_setting(self):
        """`fetch-depth: 0` looks like a performance mistake to anyone who does not
        know why it is there, and performance mistakes get tidied away."""
        self.assertIn("check-open-defects", _WORKFLOW.read_text(encoding="utf-8"))


class TestAShallowCloneIsNotAccusedOfForgery(unittest.TestCase):
    """Killed by: deleting `repository_is_shallow`, or reporting both cases with
    the same wording."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.clone = pathlib.Path(cls._tmp.name) / "shallow"
        result = subprocess.run(
            ["git", "clone", "--quiet", "--depth", "1",
             "file://" + str(_ROOT), str(cls.clone)],
            capture_output=True, text=True)
        if result.returncode != 0:              # pragma: no cover
            raise unittest.SkipTest("could not make a shallow clone: %s"
                                    % result.stderr.strip()[:200])
        # Vacuity guard: if the clone is not actually shallow, every assertion
        # below would be testing the ordinary path while claiming otherwise.
        probe = subprocess.run(["git", "-C", str(cls.clone), "rev-parse",
                                "--is-shallow-repository"],
                               capture_output=True, text=True)
        if probe.stdout.strip() != "true":      # pragma: no cover
            raise unittest.SkipTest("clone did not come out shallow")
        # `git clone` copies the COMMITTED script. This module must exercise the
        # WORKING TREE's, or it would silently test the previous release every time
        # the gate is edited — passing while the change under test is untouched.
        (cls.clone / "scripts" / "check_open_defects.py").write_bytes(
            (_ROOT / "scripts" / "check_open_defects.py").read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self):
        env = dict(os.environ, PYTHONPATH=str(self.clone))
        env.pop("ATLAS_OPEN_DEFECTS_UPDATE", None)
        return subprocess.run(
            ["python3", "scripts/check_open_defects.py"],
            cwd=str(self.clone), env=env, capture_output=True, text=True)

    def test_it_still_fails(self):
        """Unverifiable is not passing. This is the half that must never move."""
        self.assertNotEqual(self._run().returncode, 0)

    def test_it_does_not_call_the_receipts_unbacked(self):
        out = self._run().stdout
        self.assertNotIn("UNBACKED", out)
        self.assertIn("COULD NOT BE VERIFIED", out)

    def test_it_names_the_cause_and_the_remedy(self):
        out = self._run().stdout
        self.assertIn("SHALLOW clone", out)
        self.assertIn("fetch-depth: 0", out)
        self.assertIn("NOT a claim that the receipt is false", out)


if __name__ == "__main__":
    unittest.main()
