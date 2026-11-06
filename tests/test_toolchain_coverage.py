# tests/test_toolchain_coverage.py — a green run must not quietly mean a smaller run.
#
# MEASURED, twice, an hour apart, on the same host and the same commit:
#
#     make ci -> Ran 2297 tests ... OK (skipped=14)
#     make ci -> Ran 2297 tests ... OK (skipped=4)
#
# Ten tests stopped running and the output said `OK` both times. The ten were the
# live-tool proofs — `syntaxlens` against a real `php` and a real `ruby`, `runcheck`
# against a real `pytest` — i.e. exactly the tests that prove the claims hardest to
# prove any other way. A suite that reports the same word whether or not it checked
# a lens is reporting its own mood.
#
# `skipUnless(which(tool))` is RIGHT for a contributor: nobody should be forced to
# install PHP to fix a typo. It is WRONG for the gate that decides a release, which
# is where the project asserts that these lenses work. So the toolchain is declared
# here, and its absence is:
#
#   * a printed note locally — informational, never a failure;
#   * a FAILURE when `ATLAS_REQUIRE_TOOLCHAIN=1`, which `.github/workflows/check.yml`
#     sets after installing each tool explicitly.
#
# Installing them explicitly in the workflow, rather than relying on the runner
# image's defaults, is deliberate: an image that quietly drops PHP would otherwise
# reproduce this exact defect at the one place it matters most. This project has
# already been bitten once by a test that depended on the world not changing
# (`test_at_least_one_discovered_shell_rejects_pipefail`); the lesson is to own the
# dependency, not to hope for it.
import os
import shutil
import subprocess
import sys
import unittest

#: Every optional tool a `skipUnless` in this suite gates on, with the lens it
#: proves. Adding a tool-gated test WITHOUT adding it here is the hole this module
#: closes, so `test_no_tool_gate_is_undeclared` scans for that.
DECLARED_TOOLCHAIN = {
    "php": "syntaxlens — non-Python SYNTAX floor (lens 5c)",
    "ruby": "syntaxlens — non-Python SYNTAX floor (lens 5c)",
    "go": "syntaxlens — the Go dispatcher",
    "gofmt": "syntaxlens — non-Python SYNTAX floor (lens 5c)",
    "node": "runcheck — a real non-Python runner end to end (lens 5)",
    "bash": "syntaxlens — the shell dispatcher",
    "busybox": "init-env portability — a second POSIX sh to run the hook under",
    "posh": "init-env portability — the only shell left that rejects `set -o pipefail`",
    "git": "difftool / presnap / rollback — every git-object proof in the suite",
    "make": "predcov — the report-only recipe, invoked as the operator invokes it",
    "systemd-run": "runcheck — the live cgroup memory cap",
    "agy": "hostbundle — Antigravity's own strict validator on the generated bundle",
}

#: The subset the RELEASE gate must have, installed explicitly by
#: `.github/workflows/check.yml` rather than inherited from the runner image.
#:
#: `systemd-run` is deliberately NOT here. A usable systemd user session is not
#: something a CI container reliably has, and requiring it would manufacture a red
#: on honest infrastructure — the failure mode this project treats as its worst.
#: Its absence still prints the coverage note, so the loss is visible rather than
#: silent, which is the whole point of this module.
#:
#: `agy` is NOT here either: local and hosted CI without Antigravity must report
#: its strict validation as NOT RUN and pass (#34); the evidence is recorded where
#: `agy` exists, never inferred where it does not.
REQUIRED_IN_CI = frozenset(DECLARED_TOOLCHAIN) - {"systemd-run", "agy"}

REQUIRED = os.environ.get("ATLAS_REQUIRE_TOOLCHAIN") == "1"


def _pytest_available() -> bool:
    """`python3 -m pytest` in a subprocess, exactly as `runcheck` invokes it."""
    try:
        return subprocess.run([sys.executable, "-m", "pytest", "--version"],
                              capture_output=True).returncode == 0
    except OSError:
        return False


def _missing(only_required: bool = False) -> dict[str, str]:
    names = REQUIRED_IN_CI if only_required else set(DECLARED_TOOLCHAIN)
    absent = {t: why for t, why in DECLARED_TOOLCHAIN.items()
              if t in names and not shutil.which(t)}
    if not _pytest_available():
        absent["pytest"] = "runcheck — real pytest -q parsing end to end (lens 5)"
    return absent


class TestTheRunCheckedWhatItClaimsTo(unittest.TestCase):
    def test_every_declared_tool_is_present_or_the_loss_is_stated(self):
        absent = _missing(only_required=REQUIRED)
        if not absent:
            return
        report = "\n".join("  - %s: %s" % (t, why) for t, why in sorted(absent.items()))
        message = ("%d declared tool(s) absent, so that many live proofs did NOT "
                   "run in this pass:\n%s\n" % (len(absent), report))
        if REQUIRED:
            self.fail(message + "\nATLAS_REQUIRE_TOOLCHAIN=1 is set, so this is a "
                                "FAILURE: the gate that decides a release may not "
                                "pass while the lenses it certifies went unchecked.")
        # Locally this is information, not a verdict — a contributor fixing a typo
        # should not have to install PHP. It goes to stderr so it survives the
        # unittest runner's own buffering and is visible in `make ci` output.
        print("\nTOOLCHAIN COVERAGE NOTE — " + message, file=sys.stderr)

    def test_no_tool_gate_is_undeclared(self):
        """A `skipUnless(shutil.which("x"))` anywhere in this suite must name a tool
        this module declares. Otherwise the next tool-gated test reintroduces the
        silent coverage loss, and this module would report full coverage while ten
        more proofs sat out."""
        import pathlib
        import re
        root = pathlib.Path(__file__).resolve().parent
        gated, undeclared = set(), {}
        for path in sorted(root.glob("test_*.py")):
            if path.name == pathlib.Path(__file__).name:
                continue
            for m in re.finditer(r'shutil\.which\(\s*["\']([A-Za-z0-9_.+-]+)["\']',
                                 path.read_text(encoding="utf-8")):
                tool = m.group(1)
                gated.add(tool)
                if tool not in DECLARED_TOOLCHAIN:
                    undeclared.setdefault(tool, []).append(path.name)
        self.assertTrue(gated, "no tool gates found at all — the scan lost its "
                               "anchor and this assertion is vacuous")
        self.assertEqual(
            undeclared, {},
            "tool gate(s) not declared in DECLARED_TOOLCHAIN: %s. Declare them, or "
            "their absence silently shrinks a passing run." % undeclared)


if __name__ == "__main__":
    unittest.main()
