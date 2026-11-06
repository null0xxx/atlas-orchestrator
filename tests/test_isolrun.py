# tests/test_isolrun.py
"""Behaviour of the restricted runner (A9, #37).

Every restriction is judged by what a probe OBSERVED inside the very wrapper the
command runs under -- never by which primitive was selected. Proof tests run on
the real host primitives and skip LOUDLY (naming the detection reason) only where
the host cannot provide them; the evidence-gap tests simulate unavailability via
the public ``disabled`` seam, and the judge tests use synthetic probe records, so
both always run.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from scripts import isolrun

_PY = sys.executable
_DETECTED: dict | None = None


def _detected() -> dict:
    """Host primitive detection, run lazily (never at import)."""
    global _DETECTED
    if _DETECTED is None:
        _DETECTED = isolrun.detect_primitives()
    return _DETECTED


def _require_bwrap(case: unittest.TestCase) -> None:
    info = _detected()["bwrap"]
    if not info["available"]:
        case.skipTest(f"host cannot provide primitive 'bwrap': {info['reason']} "
                      "(the evidence-gap path is covered by TestEvidenceGap)")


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


def _unix_connect_cmd(path: str) -> list:
    """A command that connects to UNIX socket ``path``; exit 0 iff connected."""
    return [
        _PY, "-I", "-c",
        "import socket,sys\n"
        "s=socket.socket(socket.AF_UNIX)\n"
        "try:\n"
        "    s.connect(sys.argv[1])\n"
        "except OSError:\n"
        "    sys.exit(7)\n",
        path,
    ]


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

    def _listener(self, directory: str) -> str:
        path = os.path.join(directory, "daemon.sock")
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(8)
        self.addCleanup(srv.close)
        return path


# --------------------------------------------------------------------------
# Network denial proved -- root path (in-process API) and coder path (CLI).
# --------------------------------------------------------------------------
class TestNetworkDenialProved(_TmpCase):
    def setUp(self):
        super().setUp()
        _require_bwrap(self)

    def _assert_network_proved(self, res: dict) -> None:
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "proved", net)
        probe = net["probe"]
        self.assertTrue(probe["attempts"], probe)
        self.assertTrue(all(not a["connected"] for a in probe["attempts"]), probe)
        self.assertLessEqual(set(probe["interfaces"]), {"lo"}, probe)
        self.assertEqual(res["sockets"]["reachable"], [], res["sockets"])
        self.assertTrue(res["sockets"]["complete"], res["sockets"])
        self.assertEqual(net["primitive"], "bwrap")

    def test_root_path_network_denied_and_proved(self):
        res = isolrun.run_restricted(
            _NET_CMD, path="root", cwd=self.allowed, deny_network=True)
        self._assert_network_proved(res)
        self.assertTrue(res["isolated"])
        self.assertEqual(res["path"], "root")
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
class TestWriteRestrictionProved(_TmpCase):
    def setUp(self):
        super().setUp()
        _require_bwrap(self)

    def _assert_writes_proved(self, res: dict) -> None:
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "proved", w)
        self.assertEqual(w["primitive"], "bwrap")
        probe = w["probe"]
        self.assertTrue(probe["outside"], probe)
        self.assertTrue(all(o["denied"] for o in probe["outside"]), probe)
        self.assertTrue(probe["inside"], probe)
        self.assertTrue(all(i["ok"] for i in probe["inside"]), probe)
        self.assertEqual(res["sockets"]["reachable"], [], res["sockets"])

    def test_root_path_write_outside_fails_inside_succeeds(self):
        out_target = os.path.join(self.outside, "escape.txt")
        res = isolrun.run_restricted(
            _write_cmd(out_target), path="root", cwd=self.allowed,
            deny_network=True, allow_writes=[self.allowed])
        self._assert_writes_proved(res)
        self.assertEqual(res["command"]["returncode"], 7)
        self.assertFalse(os.path.exists(out_target))

        in_target = os.path.join(self.allowed, "ok.txt")
        res = isolrun.run_restricted(
            _write_cmd(in_target), path="root", cwd=self.allowed,
            deny_network=True, allow_writes=[self.allowed])
        self._assert_writes_proved(res)
        self.assertEqual(res["command"]["returncode"], 0)
        self.assertTrue(os.path.exists(in_target))

    def test_coder_path_write_outside_fails_inside_succeeds(self):
        out_target = os.path.join(self.outside, "escape.txt")
        rc, res, _ = self._cli(["--path", "coder", "--deny-network",
                                "--allow-write", self.allowed,
                                "--cwd", self.allowed, "--", *_write_cmd(out_target)])
        self._assert_writes_proved(res)
        self.assertEqual(rc, 7)
        self.assertFalse(os.path.exists(out_target))

        in_target = os.path.join(self.allowed, "ok.txt")
        rc, res, _ = self._cli(["--path", "coder", "--deny-network",
                                "--allow-write", self.allowed,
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

    def test_leftover_file_with_an_old_probe_name_does_not_cause_a_gap(self):
        open(os.path.join(self.allowed, "isolrun-probe-2"), "w").close()
        res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                     deny_network=True, allow_writes=[self.allowed])
        self.assertEqual(res["restrictions"]["writes"]["status"], "proved")

    def test_writes_alone_is_never_proved_while_host_abstract_sockets_are_reachable(self):
        marker = os.path.join(self.allowed, "ran")
        res = isolrun.run_restricted(_write_cmd(marker), path="root", cwd=self.allowed,
                                     allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        if res["sockets"]["abstract_reachable"]:
            self.assertEqual(w["status"], "violated", w)
            self.assertFalse(res["command"]["ran"])
            self.assertFalse(os.path.exists(marker))
        else:
            self.assertEqual(w["status"], "proved", w)


# --------------------------------------------------------------------------
# Host daemon sockets: hidden by the wrapper, and caught by the probe if not.
# --------------------------------------------------------------------------
class TestHostSocketEscape(_TmpCase):
    def setUp(self):
        super().setUp()
        _require_bwrap(self)

    def test_socket_outside_allowed_set_is_unreachable_network_only(self):
        sock = self._listener(self.outside)
        res = isolrun.run_restricted(_unix_connect_cmd(sock), path="root",
                                     cwd=self.allowed, deny_network=True)
        self.assertEqual(res["restrictions"]["network"]["status"], "proved",
                         res["restrictions"]["network"])
        self.assertEqual(res["command"]["returncode"], 7, res["command"])

    def test_socket_outside_allowed_set_is_unreachable_writes_restricted(self):
        sock = self._listener(self.outside)
        res = isolrun.run_restricted(_unix_connect_cmd(sock), path="coder",
                                     cwd=self.allowed, deny_network=True,
                                     allow_writes=[self.allowed])
        self.assertTrue(res["isolated"], res["gaps"])
        self.assertEqual(res["command"]["returncode"], 7, res["command"])

    def test_unmasked_socket_is_detected_and_command_not_run(self):
        sock = self._listener(self.outside)
        marker = os.path.join(self.allowed, "ran")
        with mock.patch.object(isolrun, "_discover_host_sockets",
                               lambda roots: {"sockets": [], "complete": True,
                                              "entries": 0}):
            res = isolrun.run_restricted(_write_cmd(marker), path="root",
                                         cwd=self.allowed, deny_network=True)
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "violated", net)
        self.assertIn(sock, [r["path"] for r in res["sockets"]["reachable"]])
        self.assertFalse(res["isolated"])
        self.assertFalse(res["command"]["ran"])
        self.assertFalse(os.path.exists(marker))

    def test_systemd_run_escape_is_closed(self):
        sdr = shutil.which("systemd-run")
        if sdr is None:
            self.skipTest("systemd-run not on PATH; escape regression not reproducible here")
        probe = subprocess.run([sdr, "--user", "--wait", "--pipe", "--quiet", "--", "true"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if probe.returncode != 0:
            self.skipTest("systemd-run --user unusable on this host "
                          f"(exit {probe.returncode}); escape regression not reproducible")
        escaped = os.path.join(self.outside, "escaped")
        # Re-supply the bus address explicitly so the test proves the SOCKET is
        # hidden, not merely that the wrapper unset the environment variables.
        xdg = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        cmd = ["/usr/bin/env", f"XDG_RUNTIME_DIR={xdg}",
               f"DBUS_SESSION_BUS_ADDRESS=unix:path={xdg}/bus",
               sdr, "--user", "--wait", "--pipe", "--quiet", "--",
               "/bin/sh", "-c", f"touch {escaped}"]
        for writes in (None, [self.allowed]):
            res = isolrun.run_restricted(cmd, path="coder", cwd=self.allowed,
                                         deny_network=True, allow_writes=writes,
                                         timeout_s=60)
            self.assertFalse(os.path.exists(escaped), res)
            # Enforcement, not just detection: with bwrap the wrapper must hide the
            # bus so the run is isolated AND the escape attempt itself fails.
            self.assertTrue(res["isolated"], (res["gaps"], res["sockets"]))
            self.assertTrue(res["command"]["ran"])
            self.assertNotEqual(res["command"]["returncode"], 0, res["command"])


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
        self.assertEqual(rc, isolrun.EXIT_NOT_ISOLATED)
        self.assertNotIn(rc, (0, 1, 2, 3, 124, 125, 126, 127))
        self.assertEqual(res["command"]["returncode"], 0)
        self.assertFalse(res["isolated"])
        self.assertEqual(res["gaps"], ["network", "writes"])
        self.assertIn("NOT ISOLATED", err)
        self.assertIn("network", err)

    def test_without_bwrap_writes_gap_and_network_never_proved_with_reachable_socket(self):
        if not _detected()["unshare"]["available"]:
            self.skipTest(f"host cannot provide 'unshare': {_detected()['unshare']['reason']}")
        res = isolrun.run_restricted(
            [], path="root", cwd=self.allowed, deny_network=True,
            allow_writes=[self.allowed], disabled={"bwrap"})
        self.assertEqual(res["backend"], "unshare")
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "gap")
        self.assertIn("bwrap", w["reason"])
        net = res["restrictions"]["network"]
        if res["sockets"]["reachable"]:
            self.assertEqual(net["status"], "violated", net)
        self.assertFalse(res["isolated"])
        self.assertIn("writes", res["gaps"])

    def test_nothing_requested_is_not_isolated(self):
        res = isolrun.run_restricted([_PY, "-c", "pass"], path="root",
                                     cwd=self.allowed)
        self.assertFalse(res["isolated"])
        self.assertEqual(res["restrictions"]["network"]["status"], "not_requested")
        self.assertEqual(res["restrictions"]["writes"]["status"], "not_requested")

    def test_crashing_probe_is_a_gap_for_each_restriction(self):
        _require_bwrap(self)
        marker = os.path.join(self.allowed, "ran")
        with mock.patch.object(isolrun, "_probe_source", lambda: "import sys\nsys.exit(3)\n"):
            res = isolrun.run_restricted(_write_cmd(marker), path="root",
                                         cwd=self.allowed, deny_network=True,
                                         allow_writes=[self.allowed])
        self.assertEqual(res["restrictions"]["network"]["status"], "gap")
        self.assertEqual(res["restrictions"]["writes"]["status"], "gap")
        self.assertIn("probe", res["restrictions"]["network"]["reason"])
        self.assertFalse(res["isolated"])


# --------------------------------------------------------------------------
# The verdict comes from the probe, not from the selected primitive (rule 1.2).
# --------------------------------------------------------------------------
class TestProofIsObservedNotAssumed(_TmpCase):
    def setUp(self):
        super().setUp()
        _require_bwrap(self)

    def test_wrapper_that_does_not_enforce_is_violated_and_command_not_run(self):
        marker = os.path.join(self.allowed, "ran")
        with mock.patch.object(isolrun, "_wrap", lambda backend, argv, **kw: list(argv)):
            res = isolrun.run_restricted(
                _write_cmd(marker), path="root", cwd=self.allowed,
                deny_network=True, allow_writes=[self.allowed])
        self.assertEqual(res["restrictions"]["writes"]["status"], "violated")
        self.assertEqual(res["restrictions"]["network"]["status"], "violated")
        self.assertFalse(res["isolated"])
        self.assertFalse(res["command"]["ran"])
        self.assertFalse(os.path.exists(marker))

    def test_unwrapped_probe_observes_the_forbidden_actions_succeed(self):
        probe = isolrun._run_probe([], network=True, inside=[self.allowed],
                                   outside=[self.outside], cwd=self.allowed)
        self.assertTrue(probe["ok"], probe)
        self.assertFalse(probe["writes"]["outside"][0]["denied"], probe)
        self.assertTrue(probe["writes"]["inside"][0]["ok"], probe)
        self.assertEqual(isolrun._judge_writes(probe["writes"], [])[0], "violated")
        if set(probe["network"]["interfaces"] or ()) <= {"lo"}:
            self.skipTest("host has no non-loopback interface; network half unshowable")
        self.assertEqual(isolrun._judge_network(probe["network"])[0], "violated")


# --------------------------------------------------------------------------
# Pure judges, one clause broken at a time (synthetic probe records).
# --------------------------------------------------------------------------
def _net_ok() -> dict:
    return {"interfaces": ["lo"], "interfaces_error": None,
            "attempts": [{"kind": "udp", "connected": False, "timeout": False},
                         {"kind": "tcp", "connected": False, "timeout": False}]}


def _writes_ok() -> dict:
    return {"outside": [{"path": "/x", "denied": True}],
            "inside": [{"path": "/y", "ok": True}]}


class TestJudges(unittest.TestCase):
    def test_network_baseline_is_proved(self):
        self.assertEqual(isolrun._judge_network(_net_ok())[0], "proved")

    def test_network_connected_is_violated(self):
        n = _net_ok()
        n["attempts"][1]["connected"] = True
        self.assertEqual(isolrun._judge_network(n)[0], "violated")

    def test_network_timeout_is_violated(self):
        n = _net_ok()
        n["attempts"][0]["timeout"] = True
        self.assertEqual(isolrun._judge_network(n)[0], "violated")

    def test_network_non_loopback_interface_is_violated(self):
        n = _net_ok()
        n["interfaces"] = ["eth0", "lo"]
        self.assertEqual(isolrun._judge_network(n)[0], "violated")

    def test_network_interface_enumeration_failure_is_gap(self):
        n = _net_ok()
        n["interfaces"], n["interfaces_error"] = None, "OSError: boom"
        status, reason = isolrun._judge_network(n)
        self.assertEqual(status, "gap")
        self.assertIn("interface", reason)

    def test_network_no_attempts_is_gap(self):
        n = _net_ok()
        n["attempts"] = []
        self.assertEqual(isolrun._judge_network(n)[0], "gap")

    def test_network_missing_record_is_gap(self):
        self.assertEqual(isolrun._judge_network(None)[0], "gap")

    def test_writes_baseline_is_proved(self):
        self.assertEqual(isolrun._judge_writes(_writes_ok(), [])[0], "proved")

    def test_writes_outside_written_is_violated(self):
        w = _writes_ok()
        w["outside"][0]["denied"] = False
        self.assertEqual(isolrun._judge_writes(w, [])[0], "violated")

    def test_writes_host_sees_leak_is_violated(self):
        self.assertEqual(isolrun._judge_writes(_writes_ok(), ["leak"])[0], "violated")

    def test_writes_allowed_not_writable_is_gap(self):
        w = _writes_ok()
        w["inside"][0]["ok"] = False
        self.assertEqual(isolrun._judge_writes(w, [])[0], "gap")

    def test_writes_nothing_probed_outside_is_gap(self):
        w = _writes_ok()
        w["outside"] = []
        self.assertEqual(isolrun._judge_writes(w, [])[0], "gap")

    def test_sockets_clean_is_no_finding(self):
        self.assertIsNone(isolrun._judge_sockets(
            {"complete": True, "reachable": [], "abstract_reachable": []})[0])

    def test_sockets_reachable_is_violated(self):
        self.assertEqual(isolrun._judge_sockets(
            {"complete": True, "reachable": [{"path": "/run/x"}],
             "abstract_reachable": []})[0], "violated")

    def test_sockets_abstract_reachable_is_violated(self):
        self.assertEqual(isolrun._judge_sockets(
            {"complete": True, "reachable": [],
             "abstract_reachable": [{"path": "@x"}]})[0], "violated")

    def test_sockets_incomplete_scan_is_gap(self):
        status, reason = isolrun._judge_sockets(
            {"complete": False, "reachable": [], "abstract_reachable": []})
        self.assertEqual(status, "gap")
        self.assertIn("incomplete", reason)

    def test_combine_precedence(self):
        self.assertEqual(isolrun._combine("proved", None), "proved")
        self.assertEqual(isolrun._combine("proved", "gap"), "gap")
        self.assertEqual(isolrun._combine("proved", "violated"), "violated")
        self.assertEqual(isolrun._combine("gap", "violated"), "violated")
        self.assertEqual(isolrun._combine("violated", "gap"), "violated")


class TestHelpers(unittest.TestCase):
    def test_within_is_path_component_aware(self):
        self.assertTrue(isolrun._within("/tmp/a", "/tmp"))
        self.assertTrue(isolrun._within("/tmp", "/tmp"))
        self.assertFalse(isolrun._within("/tmpx", "/tmp"))
        self.assertFalse(isolrun._within("/", "/tmp"))

    def test_canary_parent_skips_allowed_locations(self):
        tmp = os.path.realpath(tempfile.gettempdir())
        home = os.path.dirname(os.path.realpath(__file__))  # the tests/ dir
        if isolrun._within(home, tmp):
            self.skipTest("checkout lives under the temp dir; no outside candidate")
        self.assertEqual(isolrun._canary_parent([tmp], candidates=[tmp, home]),
                         os.path.realpath(home))
        self.assertIsNone(isolrun._canary_parent([tmp], candidates=[tmp]))
        self.assertIsNone(isolrun._canary_parent([os.path.dirname(tmp) or "/"],
                                                 candidates=[tmp]))

    def test_bwrap_plan_hides_runtime_dirs_and_binds_allowed_after_tmpfs(self):
        allowed = os.path.realpath(tempfile.mkdtemp(prefix="isolrun-plan-"))
        self.addCleanup(shutil.rmtree, allowed, True)
        sock = os.path.join(allowed, "s.sock")
        plan = isolrun._plan_bwrap([allowed], allowed, True, ["/run/x.sock", sock])
        self.assertIn("/run", plan["tmpfs"])
        if os.path.isdir("/tmp") and not os.path.islink("/tmp"):
            self.assertIn("/tmp", plan["tmpfs"])
        self.assertIn(("--bind", allowed), plan["rebinds"])
        # A socket hidden by a tmpfs needs no mask; one in a re-bound dir does.
        self.assertNotIn("/run/x.sock", plan["masks"])
        self.assertIn(sock, plan["masks"])
        prims = {"bwrap": {"argv": ["bwrap"]}}
        argv = isolrun._wrap("bwrap", ["cmd"], prims=prims, deny_network=True,
                             allow_writes=[allowed], cwd=allowed, plan=plan)
        i_tmpfs = argv.index("--tmpfs")
        i_bind = max(i for i, a in enumerate(argv) if a == "--bind")
        i_mask = argv.index("/dev/null")
        self.assertLess(i_tmpfs, i_bind)
        self.assertLess(i_bind, i_mask)
        self.assertIn("--unshare-net", argv)
        self.assertIn("DBUS_SESSION_BUS_ADDRESS", argv)

    def test_unshare_is_never_selected_without_network_denial(self):
        prims = {"bwrap": {"available": False}, "unshare": {"available": True}}
        self.assertEqual(isolrun._select_backend(prims, False, True), "none")
        self.assertEqual(isolrun._select_backend(prims, True, True), "unshare")
        self.assertEqual(isolrun._select_backend(prims, False, False), "none")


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

    def test_timeout_kills_the_whole_process_group(self):
        t0 = time.monotonic()
        res = isolrun.run_restricted(
            ["/bin/sh", "-c", "sleep 30 & sleep 30"], path="root",
            cwd=self.allowed, timeout_s=1, disabled={"bwrap", "unshare"})
        self.assertTrue(res["command"]["timed_out"])
        self.assertLess(time.monotonic() - t0, 1 + isolrun._KILL_GRACE_S - 0.5)

    def test_timeout_is_bounded_when_a_descendant_escapes_the_group(self):
        t0 = time.monotonic()
        res = isolrun.run_restricted(
            ["/bin/sh", "-c", "setsid sleep 30 & sleep 30"], path="root",
            cwd=self.allowed, timeout_s=1, disabled={"bwrap", "unshare"})
        self.assertTrue(res["command"]["timed_out"])
        self.assertLess(time.monotonic() - t0, 1 + isolrun._KILL_GRACE_S + 3)

    def test_signal_death_maps_to_128_plus_signal(self):
        rc, res, _ = self._cli(["--path", "root", "--cwd", self.allowed, "--",
                                _PY, "-c", "import os; os.kill(os.getpid(), 9)"])
        self.assertEqual(res["command"]["returncode"], -9)
        self.assertEqual(rc, 137)

    def test_detect_cli_reports_primitives(self):
        rc, res, _ = self._cli(["--detect"])
        self.assertEqual(rc, 0)
        self.assertEqual(set(res), {"bwrap", "unshare"})


if __name__ == "__main__":
    unittest.main()
