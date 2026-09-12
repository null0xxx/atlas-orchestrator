"""Every `make ci` target must still work under the environment this plugin exports.

THE DEFECT, found 2026-09-12. `hooks/init-env.sh` exports `PYTHONSAFEPATH=1`
session-wide — deliberately, to close the cwd door on `sys.path` (the v1.5.1
hijack). `make predcov` invoked `python3 -m scripts.predcov`, which *needs* the cwd
on `sys.path`. So inside an atlas session the target raised
`ModuleNotFoundError`, and `-@ … || true` swallowed it: **`make ci` stayed green
while `predcov` produced no report at all.**

That is the repository's own named disease. `test_init_env_hook`'s docstring:
*"FAILING rather than skipping is deliberate: a silent skip is how the original
outage survived a green `make check-shell` for its whole lifetime."* Here the
silent skip was in a different target and survived just as quietly.

WHAT THIS PINS. Not the fix — the *property*: a target that must import the repo's
own package states `PYTHONPATH` itself rather than relying on an ambient sys.path
the plugin deliberately removes. A report-only target may decline to block; it may
never be invisible when it fails.
"""
from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_MAKEFILE = _ROOT / "Makefile"

#: Recipes that import the repo's own package. `python3 -m scripts.<mod>` and
#: `from scripts import …` both resolve through sys.path, which PYTHONSAFEPATH
#: strips the cwd from.
_NEEDS_PACKAGE = re.compile(r"python3\s+-m\s+scripts\.")


def _recipe_lines() -> list[str]:
    return [l for l in _MAKEFILE.read_text(encoding="utf-8").splitlines()
            if l.startswith("\t")]


class TestPackageImportingRecipesSetTheirOwnPath(unittest.TestCase):

    def test_every_dash_m_scripts_recipe_states_PYTHONPATH(self):
        offenders = [l.strip() for l in _recipe_lines()
                     if _NEEDS_PACKAGE.search(l) and "PYTHONPATH=" not in l]
        self.assertEqual(
            offenders, [],
            "these recipes import `scripts.` but rely on the cwd being on sys.path, "
            "which this plugin's own PYTHONSAFEPATH=1 removes:\n  " + "\n  ".join(offenders),
        )

    def test_at_least_one_such_recipe_exists(self):
        """Guard the guard: an empty sweep must not read as a pass."""
        self.assertTrue([l for l in _recipe_lines() if _NEEDS_PACKAGE.search(l)])


class TestItActuallyRunsUnderThatEnvironment(unittest.TestCase):
    """The structural pin above is cheap; this is the one that cannot be fooled."""

    def _run(self, target: str) -> subprocess.CompletedProcess:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "PYTHONSAFEPATH": "1"}
        return subprocess.run(["make", target], cwd=str(_ROOT), env=env,
                              capture_output=True, text=True, timeout=600)

    def test_predcov_produces_a_report_under_PYTHONSAFEPATH(self):
        """Killed by: reverting to `python3 -m scripts.predcov` without PYTHONPATH —
        which exits 0 and prints nothing but an import error."""
        proc = self._run("predcov")
        blob = proc.stdout + proc.stderr
        self.assertNotIn("ModuleNotFoundError", blob,
                         "predcov cannot import the repo's package under PYTHONSAFEPATH=1")
        self.assertIn("predicate coverage", blob,
                      "predcov exited without producing its report — the exact silent "
                      "skip this module exists to catch")
