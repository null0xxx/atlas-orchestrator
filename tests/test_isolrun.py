# tests/test_isolrun.py
"""Behaviour of the restricted runner (A9, #37).

Every restriction is judged by what a probe OBSERVED inside the very wrapper the
command runs under -- never by which primitive was selected. Proof tests run on
the real host primitives and skip LOUDLY (naming the detection reason) only where
the host cannot provide them; the evidence-gap tests simulate unavailability via
the public ``disabled`` seam and therefore always run.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from scripts import isolrun

_PY = sys.executable

# A command that tries to open a network connection; exit 0 iff it connected.
_NET_CMD = [
    _PY, "-I", "-c",
    "import socket,sys\n"
    "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
    "try:\n"
    "    s.connect(('192.0.2.1',9))\n"
    "except OSError:\n"
    "    sys.exit(7)\n"
    "sys.exit(0)\n",
]


def _write_cmd(target: str) -> list:
    """A command that writes ``target``; exit 0 iff the write succeeded."""
    return [
        _PY, "-I", "-c",
        "import sys\n"
        "try:\n"
        "    open(sys.argv[1],'w').write('x')\n"
        "except OSError:\n"
        "    sys.exit(7)\n",
        target,
    ]


_DETECTED = isolrun.detect_primitives()


def _skip_unless(name: str):
    info = _DETECTED[name]
    return unittest.skipUnless(
        info["available"],
        f"host cannot provide primitive {name!r}: {info['reason']} "
        "(the evidence-gap path is covered by TestEvidenceGap)",
    )


def _net_capable() -> tuple[bool, str]:
    if _DETECTED["bwrap"]["available"] or _DETECTED["unshare"]["available"]:
        return True, ""
    return False, ("no network-namespace primitive on this host: bwrap: "
                   f"{_DETECTED['bwrap']['reason']}; unshare: "
                   f"{_DETECTED['unshare']['reason']}")


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.allowed = tempfile.mkdtemp(prefix="isolrun-allowed-")
        self.outside = tempfile.mkdtemp(prefix="isolrun-outside-")
        self.addCleanup(shutil.rmtree, self.allowed, True)
        self.addCleanup(shutil.rmtree, self.outside, True)

    def _cli(self, argv: list) -> tuple[int, dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = isolrun.main(argv)
        text = out.getvalue()
        return rc, (json.loads(text) if text.strip() else {}), err.getvalue()


# --------------------------------------------------------------------------
# Network denial proved -- root path (in-process API) and coder path (CLI).
# --------------------------------------------------------------------------
class TestNetworkDenialProved(_TmpCase):
    def setUp(self):
        super().setUp()
        ok, why = _net_capable()
        if not ok:
            self.skipTest(why)

    def _assert_network_proved(self, res: dict) -> None:
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "proved", net)
        probe = net["probe"]
        # The probe really attempted a connection and was observed to fail.
        self.assertTrue(probe["attempts"], probe)
        self.assertTrue(all(not a["connected"] for a in probe["attempts"]), probe)
        self.assertLessEqual(set(probe["interfaces"]), {"lo"}, probe)
        self.assertIn(net["primitive"], ("bwrap", "unshare"))

    def test_root_path_network_denied_and_proved(self):
        res = isolrun.run_restricted(
            _NET_CMD, path="root", cwd=self.allowed, deny_network=True)
        self._assert_network_proved(res)
        self.assertTrue(res["isolated"])
        self.assertEqual(res["path"], "root")
        # The command itself, run under the same wrapper, could not connect.
        self.assertEqual(res["command"]["returncode"], 7, res["command"])

    def test_coder_path_network_denied_and_proved(self):
        rc, res, _ = self._cli(["--path", "coder", "--deny-network",
                                "--cwd", self.allowed, "--", *_NET_CMD])
        self._assert_network_proved(res)
        self.assertEqual(res["path"], "coder")
        self.assertEqual(rc, 7)  # all proved -> the command's own exit status


# --------------------------------------------------------------------------
# Write restriction proved -- root path (API) and coder path (CLI).
# --------------------------------------------------------------------------
@_skip_unless("bwrap")
class TestWriteRestrictionProved(_TmpCase):
    def _assert_writes_proved(self, res: dict) -> None:
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "proved", w)
        self.assertEqual(w["primitive"], "bwrap")
        probe = w["probe"]
        self.assertTrue(probe["outside"], probe)
        self.assertTrue(all(o["denied"] for o in probe["outside"]), probe)
        self.assertTrue(probe["inside"], probe)
        self.assertTrue(all(i["ok"] for i in probe["inside"]), probe)

    def test_root_path_write_outside_fails_inside_succeeds(self):
        out_target = os.path.join(self.outside, "escape.txt")
        res = isolrun.run_restricted(
            _write_cmd(out_target), path="root", cwd=self.allowed,
            allow_writes=[self.allowed])
        self._assert_writes_proved(res)
        self.assertEqual(res["command"]["returncode"], 7)
        self.assertFalse(os.path.exists(out_target))

        in_target = os.path.join(self.allowed, "ok.txt")
        res = isolrun.run_restricted(
            _write_cmd(in_target), path="root", cwd=self.allowed,
            allow_writes=[self.allowed])
        self._assert_writes_proved(res)
        self.assertEqual(res["command"]["returncode"], 0)
        self.assertTrue(os.path.exists(in_target))

    def test_coder_path_write_outside_fails_inside_succeeds(self):
        out_target = os.path.join(self.outside, "escape.txt")
        rc, res, _ = self._cli(["--path", "coder", "--allow-write", self.allowed,
                                "--cwd", self.allowed, "--", *_write_cmd(out_target)])
        self._assert_writes_proved(res)
        self.assertEqual(rc, 7)
        self.assertFalse(os.path.exists(out_target))

        in_target = os.path.join(self.allowed, "ok.txt")
        rc, res, _ = self._cli(["--path", "coder", "--allow-write", self.allowed,
                                "--cwd", self.allowed, "--", *_write_cmd(in_target)])
        self._assert_writes_proved(res)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(in_target))

    def test_both_restrictions_proved_separately(self):
        res = isolrun.run_restricted(
            [], path="coder", cwd=self.allowed, deny_network=True,
            allow_writes=[self.allowed])
        self.assertEqual(res["restrictions"]["network"]["status"], "proved")
        self.assertEqual(res["restrictions"]["writes"]["status"], "proved")
        self.assertIsNotNone(res["restrictions"]["network"]["probe"])
        self.assertIsNotNone(res["restrictions"]["writes"]["probe"])
        self.assertTrue(res["isolated"])
        self.assertEqual(res["gaps"], [])
        self.assertFalse(res["command"]["ran"])  # proofs only


# --------------------------------------------------------------------------
# Evidence gap: a missing primitive is never a pass.
# --------------------------------------------------------------------------
class TestEvidenceGap(_TmpCase):
    def test_disabled_primitive_reported_unavailable(self):
        d = isolrun.detect_primitives(disabled={"bwrap", "unshare"})
        self.assertFalse(d["bwrap"]["available"])
        self.assertFalse(d["unshare"]["available"])
        self.assertIn("disabled", d["bwrap"]["reason"])

    def test_root_path_no_primitive_is_gap_for_each_restriction(self):
        res = isolrun.run_restricted(
            [_PY, "-c", "pass"], path="root", cwd=self.allowed,
            deny_network=True, allow_writes=[self.allowed],
            disabled={"bwrap", "unshare"})
        net, w = res["restrictions"]["network"], res["restrictions"]["writes"]
        self.assertEqual(net["status"], "gap")
        self.assertEqual(w["status"], "gap")
        self.assertIn("network", net["reason"])
        self.assertIn("writes", w["reason"])
        self.assertIsNone(net["primitive"])
        self.assertFalse(res["isolated"])
        self.assertEqual(res["gaps"], ["network", "writes"])
        self.assertEqual(res["backend"], "none")
        # The command still ran, but the result is NOT presented as isolated.
        self.assertTrue(res["command"]["ran"])
        self.assertEqual(res["command"]["returncode"], 0)

    def test_coder_path_gap_exits_nonzero_even_when_command_passes(self):
        rc, res, err = self._cli(["--path", "coder", "--deny-network",
                                  "--allow-write", self.allowed,
                                  "--disable", "bwrap", "--disable", "unshare",
                                  "--cwd", self.allowed, "--", _PY, "-c", "pass"])
        self.assertEqual(rc, isolrun.EXIT_GAP)
        self.assertNotEqual(rc, 0)
        self.assertEqual(res["command"]["returncode"], 0)
        self.assertFalse(res["isolated"])
        self.assertEqual(res["gaps"], ["network", "writes"])
        self.assertIn("EVIDENCE GAP", err)
        self.assertIn("network", err)

    @_skip_unless("unshare")
    def test_without_bwrap_network_proved_but_writes_gap(self):
        res = isolrun.run_restricted(
            [], path="root", cwd=self.allowed, deny_network=True,
            allow_writes=[self.allowed], disabled={"bwrap"})
        self.assertEqual(res["backend"], "unshare")
        self.assertEqual(res["restrictions"]["network"]["status"], "proved")
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "gap")
        self.assertIn("bwrap", w["reason"])
        self.assertFalse(res["isolated"])
        self.assertEqual(res["gaps"], ["writes"])

    def test_nothing_requested_is_not_isolated(self):
        res = isolrun.run_restricted([_PY, "-c", "pass"], path="root",
                                     cwd=self.allowed)
        self.assertFalse(res["isolated"])
        self.assertEqual(res["restrictions"]["network"]["status"], "not_requested")
        self.assertEqual(res["restrictions"]["writes"]["status"], "not_requested")


# --------------------------------------------------------------------------
# The verdict comes from the probe, not from the selected primitive (rule 1.2).
# --------------------------------------------------------------------------
class TestProofIsObservedNotAssumed(_TmpCase):
    def setUp(self):
        super().setUp()
        ok, why = _net_capable()
        if not ok:
            self.skipTest(why)

    def test_wrapper_that_does_not_enforce_is_violated_not_proved(self):
        # Pretend the selected primitive wrapped the command but enforced nothing.
        with mock.patch.object(isolrun, "_wrap", lambda backend, argv, **kw: list(argv)):
            res = isolrun.run_restricted(
                [], path="root", cwd=self.allowed, deny_network=True,
                allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "violated" if res["backend"] == "bwrap" else "gap", w)
        self.assertFalse(res["isolated"])
        net = res["restrictions"]["network"]
        if net["probe"] and net["probe"]["interfaces"] == ["lo"]:
            self.skipTest("host itself has only loopback; cannot show network violation")
        self.assertEqual(net["status"], "violated", net)
        self.assertIn("network", res["gaps"])

    def test_unwrapped_probe_observes_the_forbidden_actions_succeed(self):
        probe = isolrun._run_probe([], network=True, inside=[self.allowed],
                                   outside=[self.outside], cwd=self.allowed,
                                   timeout_s=30)
        self.assertTrue(probe["ok"], probe)
        self.assertFalse(probe["writes"]["outside"][0]["denied"], probe)
        self.assertTrue(probe["writes"]["inside"][0]["ok"], probe)
        if set(probe["network"]["interfaces"]) <= {"lo"}:
            self.skipTest("host has no non-loopback interface; network half unshowable")
        self.assertFalse(probe["network"]["denied"], probe)


# --------------------------------------------------------------------------
# Input validation and process bounds.
# --------------------------------------------------------------------------
class TestValidationAndBounds(_TmpCase):
    def test_unknown_path_label_rejected(self):
        with self.assertRaises(ValueError):
            isolrun.run_restricted([], path="scout", cwd=self.allowed, deny_network=True)

    def test_missing_allowed_dir_rejected(self):
        with self.assertRaises(ValueError):
            isolrun.run_restricted([], path="root", cwd=self.allowed,
                                   allow_writes=[os.path.join(self.allowed, "nope")])

    def test_cli_usage_error_is_2(self):
        rc, _, err = self._cli(["--path", "root", "--allow-write",
                                os.path.join(self.allowed, "nope"), "--", "true"])
        self.assertEqual(rc, 2)
        self.assertTrue(err)

    def test_timeout_is_bounded_and_reported(self):
        res = isolrun.run_restricted(
            [_PY, "-c", "import time; time.sleep(30)"], path="root",
            cwd=self.allowed, timeout_s=1, disabled={"bwrap", "unshare"})
        self.assertTrue(res["command"]["timed_out"])

    def test_detect_cli_reports_primitives(self):
        rc, res, _ = self._cli(["--detect"])
        self.assertEqual(rc, 0)
        self.assertEqual(set(res), {"bwrap", "unshare"})


if __name__ == "__main__":
    unittest.main()
