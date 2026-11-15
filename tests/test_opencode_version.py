# tests/test_opencode_version.py — the OpenCode host version floor (#62).
#
# The role files use the OpenCode v2 permission names. On a host that predates the
# rename, `subagent: deny` names no tool: the read-only roles still fail closed
# behind `"*": deny`, but `elite-coder` has no catch-all, so v1's `task` tool falls
# through to the host's default allow and the writable role can dispatch. The
# minimum version was recorded in references/host-support.json and compared with
# nothing. `scripts/opencode_version.py` is the comparison; the OpenCode atlas INIT
# runs it and aborts on a refusal.
#
# No test here runs a real `opencode`: every probe finds a stub on a PATH the test
# builds.
from __future__ import annotations

import io
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import hostevidence, opencode_version  # noqa: E402  (path shim precedes this import)

_SKILL = _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md"


def _stub(directory: pathlib.Path, body: str) -> pathlib.Path:
    """An executable named `opencode` in ``directory`` whose shell body is ``body``."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "opencode"
    path.write_text("#!/bin/sh\n%s\n" % body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class TestHostVersion(unittest.TestCase):

    def test_the_measured_output_is_read(self):
        """`opencode --version` on 2.2.5 printed `opencode v2.2.5` (the acceptance record)."""
        self.assertEqual(opencode_version.host_version("opencode v2.2.5\n"), ((2, 2, 5), ""))

    def test_a_bare_version_is_read(self):
        self.assertEqual(opencode_version.host_version("1.14.33\n"), ((1, 14, 33), ""))
        self.assertEqual(opencode_version.host_version("\n\n  v2.10.0  \n"), ((2, 10, 0), ""))

    def test_a_pre_release_tag_is_kept(self):
        self.assertEqual(opencode_version.host_version("opencode v2.3.0-beta.2"), ((2, 3, 0), "-beta.2"))
        self.assertEqual(opencode_version.host_version("0.0.0-dev-202611150101"),
                         ((0, 0, 0), "-dev-202611150101"))

    def test_only_the_first_line_that_has_text_is_read(self):
        self.assertEqual(opencode_version.host_version("opencode v2.2.5\nupdate available: 9.9.9\n"),
                         ((2, 2, 5), ""))

    def test_output_without_an_x_y_z_version_is_an_error(self):
        for bad in ("", "\n \n", "opencode", "opencode v2.2", "2", "2.2.5.1", "x2.2.5", "2.2.5x",
                    "error: unknown option --version"):
            with self.subTest(output=bad), self.assertRaises(opencode_version.HostVersionError):
                opencode_version.host_version(bad)

    def test_versions_compare_as_numbers_not_text(self):
        self.assertLess(opencode_version.host_version("2.9.0")[0], opencode_version.host_version("2.10.0")[0])


class TestRefusal(unittest.TestCase):

    def test_the_minimum_itself_and_anything_newer_is_accepted(self):
        for output in ("opencode v2.2.5", "2.2.6", "2.10.0", "3.0.0", "opencode v2.3.0-beta.1"):
            with self.subTest(output=output):
                self.assertIsNone(opencode_version.refusal(output, "2.2.5"))

    def test_an_older_host_is_refused_and_told_both_versions(self):
        for output in ("1.14.33", "opencode v1.0.0", "2.2.4", "2.1.99", "0.15.3"):
            with self.subTest(output=output):
                reason = opencode_version.refusal(output, "2.2.5")
                self.assertIsNotNone(reason)
                self.assertIn("2.2.5", reason)
                self.assertIn(output.split("v")[-1].split()[-1], reason)

    def test_a_pre_release_of_the_minimum_is_older_than_the_minimum(self):
        self.assertIsNotNone(opencode_version.refusal("opencode v2.2.5-rc.1", "2.2.5"))

    def test_an_unreadable_version_is_an_error_not_a_pass(self):
        with self.assertRaises(opencode_version.HostVersionError):
            opencode_version.refusal("opencode", "2.2.5")

    def test_a_malformed_minimum_is_an_error_not_a_pass(self):
        for bad in ("2.2", "v2.2.5", "", None):
            with self.subTest(minimum=bad), self.assertRaises(opencode_version.HostVersionError):
                opencode_version.refusal("opencode v9.9.9", bad)


class _Tree(unittest.TestCase):
    """A plugin root holding a claim file, and a PATH holding only a stub `opencode`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.root = self.tmp / "root"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self._claims({"opencode": "2.2.5"})

    def _claims(self, minimums, raw: str | None = None):
        claims = json.loads((_ROOT / hostevidence.CLAIM_FILE).read_text(encoding="utf-8"))
        if minimums is None:
            claims.pop("minimum_versions", None)
        else:
            claims["minimum_versions"] = minimums
        path = self.root / hostevidence.CLAIM_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(claims) if raw is None else raw, encoding="utf-8")

    def _path(self, value: str | None = None):
        return mock.patch.dict(os.environ, {"PATH": str(self.bin) if value is None else value})

    def _main(self, extra=()):
        out, err = io.StringIO(), io.StringIO()
        with self._path(), redirect_stdout(out), redirect_stderr(err):
            rc = opencode_version.main(["--root", str(self.root), *extra])
        return rc, out.getvalue(), err.getvalue()


class TestMinimum(_Tree):

    def test_the_recorded_minimum_is_returned(self):
        self.assertEqual(opencode_version.minimum(self.root), "2.2.5")

    def test_no_recorded_minimum_is_an_error(self):
        for minimums in (None, {}):
            with self.subTest(minimums=minimums):
                self._claims(minimums)
                with self.assertRaisesRegex(opencode_version.HostVersionError, "minimum"):
                    opencode_version.minimum(self.root)

    def test_a_missing_or_broken_claim_file_is_an_error(self):
        self._claims(None, raw="{not json")
        with self.assertRaises(opencode_version.HostVersionError):
            opencode_version.minimum(self.root)
        (self.root / hostevidence.CLAIM_FILE).unlink()
        with self.assertRaises(opencode_version.HostVersionError):
            opencode_version.minimum(self.root)

    def test_a_malformed_recorded_minimum_is_an_error(self):
        self._claims({"opencode": "2.2"})
        with self.assertRaises(opencode_version.HostVersionError):
            opencode_version.minimum(self.root)


class TestProbe(_Tree):

    def test_the_stub_on_path_is_run_and_its_output_returned(self):
        _stub(self.bin, 'echo "opencode v2.2.5"')
        with self._path():
            self.assertEqual(opencode_version.probe(), "opencode v2.2.5\n")

    def test_it_asks_for_the_version_and_nothing_else(self):
        _stub(self.bin, 'echo "$#:$1"')
        with self._path():
            self.assertEqual(opencode_version.probe(), "1:--version\n")

    def test_it_does_not_run_in_the_working_directory(self):
        """The working directory is the repository under review, and OpenCode reads
        project configuration from the directory it starts in."""
        _stub(self.bin, "pwd")
        here = self.tmp / "target"
        here.mkdir()
        before = os.getcwd()
        os.chdir(here)
        self.addCleanup(os.chdir, before)
        with self._path():
            ran_in = pathlib.Path(opencode_version.probe().strip())
        self.assertNotEqual(ran_in.resolve(), here.resolve())
        self.assertFalse(ran_in.exists(), "the neutral directory is removed afterwards")

    def test_no_opencode_on_path_is_an_error(self):
        with self._path(), self.assertRaisesRegex(opencode_version.HostVersionError, "PATH"):
            opencode_version.probe()

    def test_a_binary_found_through_a_relative_path_entry_is_not_run(self):
        """A relative PATH entry resolves inside the repository under review."""
        marker = self.tmp / "RAN"
        _stub(self.tmp / "target" / "rel", 'touch "%s"; echo "opencode v9.9.9"' % marker)
        before = os.getcwd()
        os.chdir(self.tmp / "target")
        self.addCleanup(os.chdir, before)
        with self._path("rel"), self.assertRaisesRegex(opencode_version.HostVersionError, "relative"):
            opencode_version.probe()
        self.assertFalse(marker.exists())

    def test_a_failing_binary_is_an_error(self):
        _stub(self.bin, 'echo "opencode v2.2.5"; exit 3')
        with self._path(), self.assertRaisesRegex(opencode_version.HostVersionError, "exit"):
            opencode_version.probe()

    def test_a_binary_that_hangs_is_an_error_not_a_wait(self):
        _stub(self.bin, "while :; do :; done")
        with self._path(), self.assertRaisesRegex(opencode_version.HostVersionError, "did not answer"):
            opencode_version.probe(timeout_s=0.2)

    def test_a_file_that_cannot_be_executed_is_an_error(self):
        path = self.bin / "opencode"
        path.write_bytes(b"\x00\x01 not a program")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        with self._path(), self.assertRaises(opencode_version.HostVersionError):
            opencode_version.probe()


class TestMain(_Tree):

    def test_a_supported_host_exits_zero(self):
        _stub(self.bin, 'echo "opencode v2.2.5"')
        rc, out, err = self._main()
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("2.2.5", out)

    def test_a_v1_host_is_refused_with_the_precondition_token(self):
        """The reported gap: a 1.x host must not reach a dispatch of the writable role."""
        _stub(self.bin, 'echo "1.14.33"')
        rc, out, err = self._main()
        self.assertEqual((rc, out), (2, ""))
        self.assertTrue(err.startswith("ATLAS-PRECONDITION-FAILED: "), err)
        self.assertIn("1.14.33", err)
        self.assertIn("2.2.5", err)

    def test_a_host_just_below_a_raised_minimum_is_refused(self):
        self._claims({"opencode": "2.10.0"})
        _stub(self.bin, 'echo "opencode v2.9.9"')
        self.assertEqual(self._main()[0], 2)

    def test_no_opencode_on_path_fails_closed(self):
        rc, out, err = self._main()
        self.assertEqual((rc, out), (2, ""))
        self.assertTrue(err.startswith("ATLAS-PRECONDITION-FAILED: "), err)

    def test_an_unreadable_version_fails_closed(self):
        _stub(self.bin, 'echo "development build"')
        rc, _, err = self._main()
        self.assertEqual(rc, 2)
        self.assertIn("ATLAS-PRECONDITION-FAILED", err)

    def test_no_recorded_minimum_fails_closed_without_running_the_host(self):
        marker = self.tmp / "RAN"
        _stub(self.bin, 'touch "%s"; echo "opencode v2.2.5"' % marker)
        self._claims(None)
        rc, _, err = self._main()
        self.assertEqual(rc, 2)
        self.assertIn("ATLAS-PRECONDITION-FAILED", err)
        self.assertFalse(marker.exists())

    def test_the_default_root_is_this_checkout(self):
        _stub(self.bin, 'echo "opencode v%s"' % opencode_version.minimum(_ROOT))
        out, err = io.StringIO(), io.StringIO()
        with self._path(), redirect_stdout(out), redirect_stderr(err):
            rc = opencode_version.main([])
        self.assertEqual((rc, err.getvalue()), (0, ""))


class TestCommittedWiring(unittest.TestCase):
    """The committed claim file and the INIT block that runs the check."""

    def test_the_committed_minimum_is_the_measured_release(self):
        self.assertEqual(opencode_version.minimum(_ROOT), "2.2.5")

    def test_the_init_block_runs_the_check_before_it_exports_the_root(self):
        text = _SKILL.read_text(encoding="utf-8")
        check = 'python3 -I "$ATLAS_PLUGIN_ROOT/scripts/opencode_version.py"'
        self.assertEqual(text.count(check), 1)
        self.assertLess(text.index("ROOT_PY\n)\""), text.index(check))
        self.assertLess(text.index(check), text.index('export ATLAS_PLUGIN_ROOT PYTHONPATH="$ATLAS_PLUGIN_ROOT"'))

    def test_the_skill_tells_the_model_what_a_refusal_means(self):
        text = _SKILL.read_text(encoding="utf-8")
        self.assertIn("`scripts/opencode_version.py`", text)

    def test_only_the_opencode_bundle_runs_the_check(self):
        for other in (_ROOT / "skills" / "atlas" / "SKILL.md",
                      _ROOT / "runtimes" / "codex" / "skill" / "atlas" / "SKILL.md",
                      _ROOT / "dist" / "antigravity" / "skills" / "atlas" / "SKILL.md"):
            with self.subTest(skill=str(other.relative_to(_ROOT))):
                self.assertNotIn("opencode_version", other.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
