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
import platform
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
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


def _require_landlock(case: unittest.TestCase) -> None:
    _require_bwrap(case)
    info = _detected()["bwrap"]
    if not info.get("landlock_abi"):
        case.skipTest(f"host cannot provide landlock: {info.get('landlock_reason')}")


def _fake_prims(landlock_abi=8) -> dict:
    """Detection result for a host WITH bwrap, used with a mocked probe (no exec)."""
    return {"bwrap": {"available": True, "reason": "mock", "argv": ["/nonexistent/bwrap"],
                      "seccomp": False, "seccomp_reason": "mock",
                      "landlock_abi": landlock_abi, "landlock_reason": "mock"},
            "unshare": {"available": False, "reason": "mock", "argv": None}}


def _canned_probe(prefix, **kw) -> dict:
    """A probe that observed a fully isolated runner (for seam tests; never execs)."""
    out = {"ok": True,
           "network": {"interfaces": ["lo"], "interfaces_error": None,
                       "attempts": [{"kind": "udp", "connected": False, "timeout": False},
                                    {"kind": "tcp", "connected": False, "timeout": False}]},
           "sockets": {"complete": True, "unix_denied": True, "reachable": [],
                       "abstract_reachable": [], "special_reachable": []}}
    if kw.get("inside") or kw.get("outside"):
        out["writes"] = {"outside": [{"path": d, "written": False, "error": "EROFS"}
                                     for d in kw["outside"]],
                         "inside": [{"path": d, "ok": True} for d in kw["inside"]]}
        out["fifos"] = [{"path": f, "written": False, "error": "EACCES"}
                        for f in kw.get("fifos") or ()]
    if kw.get("ipc"):
        out["ipc"] = {"attempted": True, "shm": {"created": True}, "mq": {"created": True},
                      "key": {"added": False, "errno": 1}}
    return out


def _lock_name() -> str:
    return f"{isolrun._LOCK_PREFIX}{os.geteuid()}"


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
        "try:\n"
        "    s=socket.socket(socket.AF_UNIX)\n"
        "    s.connect(sys.argv[1])\n"
        "except OSError:\n"
        "    sys.exit(7)\n",
        path,
    ]


def _bpf_eval(prog: bytes, arch: int, nr: int, arg0: int, arg1: int = 0) -> tuple:
    """Interpret the seccomp program for one syscall (ld abs / and / jeq / jge / ret)."""
    data = struct.pack("=iIQ6Q", nr, arch, 0, arg0, arg1, 0, 0, 0, 0)
    ins = [struct.unpack("=HBBI", prog[i:i + 8]) for i in range(0, len(prog), 8)]
    pc, acc = 0, 0
    for _ in range(len(ins) + 1):
        code, jt, jf, k = ins[pc]
        if code == 0x20:
            acc = struct.unpack_from("=I", data, k)[0]
            pc += 1
        elif code == 0x54:
            acc &= k
            pc += 1
        elif code in (0x15, 0x35):
            hit = acc == k if code == 0x15 else acc >= k
            pc += 1 + (jt if hit else jf)
        elif code == 0x06:
            action = k & 0xFFFF0000
            if action == 0x7FFF0000:
                return ("allow", 0)
            if action == 0x00050000:
                return ("errno", k & 0xFFFF)
            if k == 0x80000000:
                return ("kill", 0)
            return ("other", k)
        else:
            raise AssertionError(f"unexpected BPF opcode {code:#x} at {pc}")
    raise AssertionError("BPF program did not return")


def _within_tmp(path: str) -> bool:
    tmp = os.path.realpath(tempfile.gettempdir())
    return path.startswith(tmp + os.sep) and ".isolrun-canary-" in path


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
        self.assertTrue(all(not o["written"] and o["error"] == "EROFS"
                            for o in probe["outside"]), probe)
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

    def test_writes_only_runs_in_a_private_network_namespace(self):
        # A host network service that writes on request is a write proxy, so a write
        # restriction implies a network namespace, which the probe then proves.
        marker = os.path.join(self.allowed, "ran")
        res = isolrun.run_restricted(_write_cmd(marker), path="root", cwd=self.allowed,
                                     allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "proved", w)
        self.assertEqual(res["restrictions"]["network"]["status"], "not_requested")
        self.assertTrue(res["network_namespace"])
        self.assertEqual(res["network_probe"]["interfaces"], ["lo"])
        self.assertEqual(res["sockets"]["abstract_reachable"], [])
        self.assertTrue(os.path.exists(marker))

    def test_hidden_cwd_outside_allowed_set_is_probed_and_read_only(self):
        res = isolrun.run_restricted([], path="root", cwd=self.outside,
                                     allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "proved", w)
        cwd_rec = [o for o in w["probe"]["outside"] if o["path"] == os.path.realpath(self.outside)]
        self.assertEqual(len(cwd_rec), 1, w["probe"])
        self.assertEqual(cwd_rec[0]["error"], "EROFS", cwd_rec)

    def test_canary_on_a_tmpfs_layer_is_rebound_read_only(self):
        tmp = os.path.realpath(tempfile.gettempdir())
        with mock.patch.object(isolrun, "_canary_candidates", lambda: [tmp]):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "proved", w)
        canary = [o for o in w["probe"]["outside"] if _within_tmp(o["path"])]
        self.assertTrue(canary, w["probe"])
        self.assertEqual(canary[0]["error"], "EROFS", canary)  # never ENOENT

    def test_hardlink_in_allowed_dir_is_a_named_gap(self):
        src = os.path.join(self.outside, "shared.txt")
        with open(src, "w") as fh:
            fh.write("x")
        os.link(src, os.path.join(self.allowed, "linked.txt"))
        res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                     deny_network=True, allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "gap", w)
        self.assertIn("hard link", w["reason"])
        self.assertEqual(res["restrictions"]["network"]["status"], "proved")

    def test_host_side_leak_check_end_to_end(self):
        real = isolrun._run_probe

        def leaky(prefix, **kw):
            out = real(prefix, **kw)
            for d in kw.get("outside") or ():
                if os.path.basename(d).startswith(".isolrun-canary-"):
                    open(os.path.join(d, "leak"), "w").close()
            return out
        with mock.patch.object(isolrun, "_run_probe", leaky):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "violated", w)
        self.assertIn("canary", w["reason"])


class TestLoopbackWriteProxy(_TmpCase):
    """N1: a host TCP service that writes on request must be unreachable."""

    def setUp(self):
        super().setUp()
        _require_bwrap(self)
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.srv.settimeout(0.2)
        self.port = self.srv.getsockname()[1]
        self.stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        self.addCleanup(self._shutdown)

    def _serve(self):
        while not self.stop:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                continue
            with conn:
                target = conn.recv(4096).decode()
                with open(target, "w") as fh:
                    fh.write("proxied")

    def _shutdown(self):
        self.stop = True
        self.thread.join(2)
        self.srv.close()

    def test_writes_violated_when_the_network_namespace_is_missing(self):
        # Pretend bwrap forgot --unshare-net: the write claim must fall with it.
        if "--unshare-net" not in isolrun._BWRAP_BASE:
            self.fail("bwrap base flags lost --unshare-net")
        base = tuple(f for f in isolrun._BWRAP_BASE if f != "--unshare-net")
        with mock.patch.object(isolrun, "_BWRAP_BASE", base):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         allow_writes=[self.allowed])
        if set(res["network_probe"]["interfaces"]) <= {"lo"}:
            self.skipTest("host has only loopback; a missing netns is unobservable")
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "violated", w)
        self.assertIn("write proxy", w["reason"])

    def test_writes_only_cannot_reach_a_loopback_write_proxy(self):
        target = os.path.join(self.outside, "proxied.txt")
        cmd = [_PY, "-I", "-c",
               "import socket,sys\n"
               "try:\n"
               "    s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),timeout=3)\n"
               "    s.sendall(sys.argv[2].encode()); s.close()\n"
               "except OSError:\n"
               "    sys.exit(7)\n",
               str(self.port), target]
        for path in ("root", "coder"):
            res = isolrun.run_restricted(cmd, path=path, cwd=self.allowed,
                                         allow_writes=[self.allowed])
            self.assertEqual(res["restrictions"]["writes"]["status"], "proved", res)
            self.assertEqual(res["command"]["returncode"], 7, res["command"])
            time.sleep(0.3)
            self.assertFalse(os.path.exists(target))


_EXEC_CODE = (
    "import ctypes, mmap, sys\n"
    "m = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)\n"
    "m.write(bytes.fromhex(sys.argv[1]))\n"
    "f = ctypes.CFUNCTYPE(ctypes.c_long)(ctypes.addressof(ctypes.c_char.from_buffer(m)))\n"
    "print(f())\n")
_INT80_GETPID = "b814000000cd80c3"     # mov eax,20 ; int 0x80 ; ret
_X32_GETPID = "b8270000400f05c3"       # mov eax,0x40000027 ; syscall ; ret
_SIGSYS_RCS = (-signal.SIGSYS, 128 + signal.SIGSYS)


class TestSeccompLive(_TmpCase):
    """Live checks of the filter inside the real runner (x86_64 only)."""

    def setUp(self):
        super().setUp()
        _require_bwrap(self)
        if not _detected()["bwrap"].get("seccomp"):
            self.skipTest(f"seccomp filter unavailable: {_detected()['bwrap'].get('seccomp_reason')}")
        if platform.machine() != "x86_64":
            self.skipTest(f"live ABI probes are written for x86_64, host is {platform.machine()}")

    def _host_control(self, hexcode: str) -> None:
        r = subprocess.run([_PY, "-I", "-c", _EXEC_CODE, hexcode], capture_output=True,
                           timeout=30)
        if r.returncode != 0:
            self.skipTest(f"host cannot execute this ABI unfiltered (exit {r.returncode}); "
                          "nothing to compare against")

    def _in_runner(self, hexcode: str) -> dict:
        return isolrun.run_restricted([_PY, "-I", "-c", _EXEC_CODE, hexcode], path="coder",
                                      cwd=self.allowed, deny_network=True,
                                      allow_writes=[self.allowed])["command"]

    def test_int80_i386_syscall_is_killed(self):
        self._host_control(_INT80_GETPID)
        cmd = self._in_runner(_INT80_GETPID)
        self.assertIn(cmd["returncode"], _SIGSYS_RCS, cmd)

    def test_x32_syscall_is_killed(self):
        self._host_control(_X32_GETPID)
        cmd = self._in_runner(_X32_GETPID)
        self.assertIn(cmd["returncode"], _SIGSYS_RCS, cmd)

    def test_io_uring_setup_is_enosys(self):
        code = ("import ctypes, sys\n"
                "libc = ctypes.CDLL(None, use_errno=True)\n"
                "buf = ctypes.create_string_buffer(120)\n"
                "r = libc.syscall(ctypes.c_long(425), ctypes.c_long(1), buf)\n"
                "print(r, ctypes.get_errno())\n")
        res = isolrun.run_restricted([_PY, "-I", "-c", code], path="root", cwd=self.allowed,
                                     deny_network=True, allow_writes=[self.allowed])
        self.assertEqual(res["command"]["stdout"].split(), ["-1", "38"], res["command"])

    def test_socketpair_dgram_denied_stream_allowed_in_runner(self):
        code = ("import socket\n"
                "a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM); print('stream ok')\n"
                "for t in (socket.SOCK_DGRAM, socket.SOCK_RAW):\n"
                "    try:\n"
                "        socket.socketpair(socket.AF_UNIX, t); print('pair', t, 'ok')\n"
                "    except OSError as e:\n"
                "        print('pair', int(t), 'errno', e.errno)\n")
        res = isolrun.run_restricted([_PY, "-I", "-c", code], path="root", cwd=self.allowed,
                                     deny_network=True, allow_writes=[self.allowed])
        self.assertEqual(res["command"]["stdout"].split("\n")[:3],
                         ["stream ok", "pair 2 errno 97", "pair 3 errno 97"], res["command"])
        self.assertTrue(res["sockets"]["dgram_pair_denied"], res["sockets"])

    def test_unix_denied_requires_dgram_socketpair_denial(self):
        real = isolrun._seccomp_program
        with mock.patch.object(isolrun, "_seccomp_program",
                               lambda machine=None: real(machine, pair_types=(1, 2, 3, 5))):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        self.assertFalse(res["sockets"]["dgram_pair_denied"])
        self.assertFalse(res["sockets"]["unix_denied"])
        self.assertFalse(res["isolated"])

    def test_unix_denied_requires_the_filter_errno(self):
        real = isolrun._seccomp_program
        with mock.patch.object(isolrun, "_seccomp_program",
                               lambda machine=None: real(machine, unix_errno=1)):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        # socket(AF_UNIX) failed with EPERM, not the filter's EAFNOSUPPORT: not proof.
        self.assertFalse(res["sockets"]["unix_socket_denied"], res["sockets"])
        self.assertFalse(res["sockets"]["unix_denied"])
        self.assertFalse(res["isolated"])


class TestIpcChannels(_TmpCase):
    """MAJOR-1: SysV shm, POSIX mqueue and keyrings are host-persistent channels."""

    def setUp(self):
        super().setUp()
        _require_bwrap(self)

    def test_both_mode_ipc_and_keyrings_do_not_reach_the_host(self):
        for path in ("root", "coder"):
            res = isolrun.run_restricted([], path=path, cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
            ipc = res["ipc"]
            self.assertTrue(ipc["probe"]["attempted"], ipc)
            self.assertEqual(ipc["host"], {"shm": False, "mq": False}, ipc)
            if res["seccomp"]["applied"]:
                self.assertFalse(ipc["probe"]["key"]["added"], ipc)
                self.assertEqual(ipc["probe"]["key"]["errno"], 1, ipc)
            self.assertEqual(res["restrictions"]["writes"]["status"], "proved",
                             res["restrictions"]["writes"])

    def test_missing_ipc_namespace_is_violated(self):
        base = tuple(f for f in isolrun._BWRAP_BASE if f != "--unshare-ipc")
        self.assertNotEqual(base, isolrun._BWRAP_BASE, "bwrap base lost --unshare-ipc")
        with mock.patch.object(isolrun, "_BWRAP_BASE", base):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "violated", w)
        self.assertIn("ipc", w["reason"])
        self.assertTrue(res["ipc"]["host"]["shm"] or res["ipc"]["host"]["mq"], res["ipc"])

    def test_keyring_reachable_is_violated(self):
        if not _detected()["bwrap"].get("seccomp"):
            self.skipTest("seccomp unavailable; keyring denial cannot be compared")
        real = isolrun._seccomp_program
        with mock.patch.object(isolrun, "_seccomp_program",
                               lambda machine=None: real(machine, deny_keys=False)):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        if not res["ipc"]["probe"]["key"]["added"]:
            self.skipTest(f"add_key fails here even unfiltered: {res['ipc']['probe']['key']}")
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "violated", w)
        self.assertIn("keyring", w["reason"])


_DGRAM_SEND = [
    _PY, "-I", "-c",
    "import socket,sys\n"
    "try:\n"
    "    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)\n"
    "    a.sendto(b'escaped-via-socketpair', sys.argv[1])\n"
    "except OSError:\n"
    "    sys.exit(7)\n",
]


class TestDatagramSocketpairEscape(_TmpCase):
    """MAJOR-A: an unconnected AF_UNIX DGRAM socketpair end can sendto() any path."""

    def setUp(self):
        super().setUp()
        _require_bwrap(self)
        if not _detected()["bwrap"].get("seccomp"):
            self.skipTest(f"seccomp filter unavailable: {_detected()['bwrap'].get('seccomp_reason')}")

    def test_late_host_dgram_socket_receives_nothing(self):
        for path, writes in (("coder", [self.allowed]), ("root", None)):
            target = os.path.join(self.allowed if writes else self.outside, f"dg-{path}.sock")
            real = isolrun._run_probe
            holder = []

            def probe_then_bind(prefix, **kw):
                out = real(prefix, **kw)
                if not holder:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                    s.bind(target)
                    s.settimeout(1.5)
                    holder.append(s)
                return out
            with mock.patch.object(isolrun, "_run_probe", probe_then_bind):
                res = isolrun.run_restricted([*_DGRAM_SEND, target], path=path,
                                             cwd=self.allowed, deny_network=True,
                                             allow_writes=writes)
            sock = holder[0]
            self.addCleanup(sock.close)
            try:
                got = sock.recv(100)
            except OSError:
                got = b""
            self.assertEqual(got, b"", (path, res["command"]))
            self.assertEqual(res["command"]["returncode"], 7, res["command"])
            self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))


class TestFifoEscape(_TmpCase):
    """MAJOR-B: a read-only bind does not stop open(O_WRONLY) on a FIFO."""

    def setUp(self):
        super().setUp()
        _require_bwrap(self)
        self.fifo = os.path.join(self.outside, "pipe")
        os.mkfifo(self.fifo)
        self.rfd = os.open(self.fifo, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, self.rfd)
        self.cmd = [_PY, "-I", "-c",
                    "import os,sys\n"
                    "try:\n"
                    "    fd=os.open(sys.argv[1], os.O_WRONLY | os.O_NONBLOCK)\n"
                    "    os.write(fd, b'written-through-fifo')\n"
                    "except OSError:\n"
                    "    sys.exit(7)\n", self.fifo]

    def _drained(self) -> bytes:
        try:
            return os.read(self.rfd, 100)
        except BlockingIOError:
            return b""

    def test_fifo_in_read_only_cwd_and_network_only_mode_is_masked(self):
        for writes in ([self.allowed], None):
            res = isolrun.run_restricted(self.cmd, path="root", cwd=self.outside,
                                         deny_network=True, allow_writes=writes)
            self.assertEqual(self._drained(), b"", res["command"])
            self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))
            self.assertIn(os.path.realpath(self.fifo),
                          [a for a in res["command"]["argv"]])

    def test_unmasked_fifo_is_detected_and_command_not_run(self):
        real_plan = isolrun._plan_bwrap

        def no_masks(*a, **kw):
            plan = real_plan(*a, **kw)
            plan["masks"] = []
            return plan
        with mock.patch.object(isolrun, "_plan_bwrap", no_masks):
            res = isolrun.run_restricted(self.cmd, path="coder", cwd=self.outside,
                                         deny_network=True, allow_writes=[self.allowed])
        self.assertEqual(self._drained(), b"")
        self.assertFalse(res["command"]["ran"])
        self.assertIn(os.path.realpath(self.fifo),
                      [x["path"] for x in res["sockets"]["special_reachable"]])
        for name in ("network", "writes"):
            self.assertEqual(res["restrictions"][name]["status"], "violated")


class TestCanaryCleanup(_TmpCase):
    def test_exception_after_canary_creation_leaves_no_canary(self):
        # Runs on every host: detection is mocked so the canary IS created.
        parent = tempfile.mkdtemp(prefix="isolrun-cparent-")
        self.addCleanup(shutil.rmtree, parent, True)
        created = []
        real_mkdtemp = tempfile.mkdtemp

        def spy_mkdtemp(*a, **kw):
            d = real_mkdtemp(*a, **kw)
            created.append(d)
            return d
        with mock.patch.object(isolrun, "detect_primitives", lambda disabled=(): _fake_prims()), \
                mock.patch.object(isolrun.tempfile, "mkdtemp", spy_mkdtemp), \
                mock.patch.object(isolrun, "_canary_candidates", lambda: [parent]), \
                mock.patch.object(isolrun, "_plan_bwrap",
                                  mock.Mock(side_effect=RuntimeError("boom"))), \
                mock.patch.object(isolrun, "_wrap", mock.Mock(side_effect=RuntimeError("boom"))):
            with self.assertRaises(RuntimeError):
                isolrun.run_restricted([], path="root", cwd=self.allowed,
                                       deny_network=True, allow_writes=[self.allowed])
        self.assertTrue([d for d in created if os.path.dirname(d) == parent],
                        "the canary was never created, so this guard proved nothing")
        self.assertEqual(os.listdir(parent), [_lock_name()])  # the lock file stays

    def test_canary_name_carries_the_pid(self):
        parent = tempfile.mkdtemp(prefix="isolrun-cparent-")
        self.addCleanup(shutil.rmtree, parent, True)
        seen = []
        real = isolrun._run_probe

        def spy(prefix, **kw):
            seen.extend(kw.get("outside") or ())
            return real(prefix, **kw)
        with mock.patch.object(isolrun, "_canary_candidates", lambda: [parent]), \
                mock.patch.object(isolrun, "_run_probe", spy):
            isolrun.run_restricted([], path="root", cwd=self.allowed,
                                   deny_network=True, allow_writes=[self.allowed],
                                   disabled={"bwrap", "unshare"})
            isolrun.run_restricted([], path="root", cwd=self.allowed,
                                   deny_network=True, allow_writes=[self.allowed])
        canaries = [os.path.basename(p) for p in seen if os.path.dirname(p) == parent]
        if _detected()["bwrap"]["available"]:
            self.assertTrue(canaries, seen)
        for name in canaries:
            self.assertTrue(name.startswith(f".isolrun-canary-{os.getpid()}-"), name)
        self.assertEqual(os.listdir(parent), [_lock_name()])  # the lock file stays


# --------------------------------------------------------------------------
# Issue #71: concurrent probe phases must not see each other's canary FIFOs.
# --------------------------------------------------------------------------
class TestConcurrentProbePhases(_TmpCase):
    """Live, with the canaries in ``$HOME`` (visible and scanned), as in real use.

    ``$HOME`` is a private directory on the real home's filesystem for the length of
    the test, so runs of an older, lock-less version elsewhere on the machine (their
    canaries sit in the real home) cannot decide the outcome.
    """

    def setUp(self):
        super().setUp()
        _require_landlock(self)  # the FIFO canaries exist only with Landlock
        home = os.path.realpath(os.path.expanduser("~"))
        tmp = os.path.realpath(tempfile.gettempdir())
        if not os.path.isdir(home) or not os.access(home, os.W_OK) \
                or home == tmp or home.startswith(tmp + os.sep):
            self.skipTest("no writable home outside the temp dir to hold the canaries")
        self.parent = tempfile.mkdtemp(prefix="isolrun-home-", dir=home)
        self.addCleanup(shutil.rmtree, self.parent, True)
        patcher = mock.patch.dict(os.environ, {"HOME": self.parent})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(isolrun._canary_candidates()[0], self.parent)

    def _run(self, allowed: str) -> dict:
        return isolrun.run_restricted(
            [_PY, "-I", "-c", "import time; time.sleep(0.3)"], path="root",
            cwd=self.outside, deny_network=True, allow_writes=[allowed])

    def test_concurrent_calls_all_run_their_command(self):
        workers = 3  # atlas-weave runs up to three nodes at once
        dirs = [tempfile.mkdtemp(prefix="isolrun-allowed-") for _ in range(workers)]
        for d in dirs:
            self.addCleanup(shutil.rmtree, d, True)
        solo = self._run(dirs[0])
        want = {n: r["status"] for n, r in solo["restrictions"].items()}
        self.assertNotIn("violated", want.values(), solo["restrictions"])
        for _ in range(2):
            results, errors = [None] * workers, []
            barrier = threading.Barrier(workers)

            def work(i):
                try:
                    barrier.wait(30)
                    results[i] = self._run(dirs[i])
                except BaseException as exc:  # surfaced below, never swallowed
                    errors.append(repr(exc))
            threads = [threading.Thread(target=work, args=(i,)) for i in range(workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(300)
            self.assertEqual(errors, [])
            for res in results:
                self.assertIsNotNone(res)
                self.assertTrue(res["command"]["ran"], res["command"])
                self.assertEqual(res["command"]["returncode"], 0, res["command"])
                self.assertEqual({n: r["status"] for n, r in res["restrictions"].items()},
                                 want, res["restrictions"])
                self.assertEqual(res["sockets"]["special_reachable"], [])
        left = [n for n in os.listdir(self.parent) if n.startswith(".isolrun-canary-")]
        self.assertEqual(left, [])

    def test_foreign_fifo_named_like_a_canary_is_still_violated(self):
        # A name is not proof of origin: a FIFO in a directory that LOOKS like a live
        # run's canary is reported exactly like any other host FIFO.
        fake = os.path.join(self.parent, f".isolrun-canary-{os.getppid()}-foreign")
        os.mkdir(fake)
        fifo = os.path.join(fake, "late.fifo")
        os.mkfifo(fifo)
        real_plan = isolrun._plan_bwrap

        def no_masks(*a, **kw):  # as if it appeared after host discovery
            plan = real_plan(*a, **kw)
            plan["masks"] = []
            return plan
        with mock.patch.object(isolrun, "_plan_bwrap", no_masks):
            res = self._run(self.allowed)
        self.assertFalse(res["command"]["ran"], res["command"])
        self.assertIn(os.path.realpath(fifo),
                      [x["path"] for x in res["sockets"]["special_reachable"]])
        for name in ("network", "writes"):
            self.assertEqual(res["restrictions"][name]["status"], "violated")
        self.assertFalse(res["isolated"])


class TestProbeLock(_TmpCase):
    """Issue #71 seam tests: mocked detection and probe, so they run on every host."""

    def setUp(self):
        super().setUp()
        self.parent = tempfile.mkdtemp(prefix="isolrun-cparent-")
        self.addCleanup(shutil.rmtree, self.parent, True)
        self.lock = os.path.join(self.parent, _lock_name())
        self.probe = mock.Mock(side_effect=_canned_probe)
        self.execute = mock.Mock(return_value={
            "ran": True, "returncode": 0, "stdout": "", "stderr": "", "timed_out": False})
        for name, repl in (("detect_primitives", lambda disabled=(): _fake_prims()),
                           ("_canary_candidates", lambda: [self.parent]),
                           ("_run_probe", self.probe), ("_execute", self.execute)):
            patcher = mock.patch.object(isolrun, name, repl)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, argv=("true",), **kw) -> dict:
        kw.setdefault("allow_writes", [self.allowed])
        return isolrun.run_restricted(list(argv), path="root", cwd=self.allowed,
                                      deny_network=True, **kw)

    def _assert_fails_closed(self, res: dict, needle: str) -> None:
        self.probe.assert_not_called()
        self.assertFalse(res["isolated"], res["restrictions"])
        self.assertEqual(sorted(res["gaps"]), ["network", "writes"])
        for name in ("network", "writes"):
            r = res["restrictions"][name]
            self.assertEqual(r["status"], "gap", r)
            self.assertIn(needle, r["reason"])
        self.assertTrue(any(needle in n for n in res["notes"]), res["notes"])
        # Same outcome as a probe that could not run: wrapped, never unwrapped.
        self.assertEqual(self.execute.call_count, 1)
        self.assertEqual(self.execute.call_args.args[0][0], "/nonexistent/bwrap")
        self.assertEqual([n for n in os.listdir(self.parent)
                          if n.startswith(".isolrun-canary-")], [])

    def _held(self) -> bool:
        import fcntl
        fd = os.open(self.lock, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    def test_lock_file_is_private_regular_and_released_after_the_run(self):
        res = self._run()
        self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))
        st = os.lstat(self.lock)
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode) & 0o077, 0)
        self.assertFalse(self._held())

    def test_lock_is_held_during_the_probe_and_not_during_the_command(self):
        seen = {}

        def probe(prefix, **kw):
            seen["probe"] = self._held()
            seen["canaries"] = [n for n in os.listdir(self.parent)
                                if n.startswith(".isolrun-canary-")]
            return _canned_probe(prefix, **kw)

        def execute(argv, **kw):
            seen["command"] = self._held()
            seen["left"] = [n for n in os.listdir(self.parent)
                            if n.startswith(".isolrun-canary-")]
            return self.execute.return_value
        self.probe.side_effect = probe
        self.execute.side_effect = execute
        res = self._run()
        self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))
        self.assertEqual(len(seen["canaries"]), 2, seen)  # write canary + FIFO canary
        self.assertIs(seen["probe"], True)
        self.assertIs(seen["command"], False)
        self.assertEqual(seen["left"], [])  # both canaries gone before the command

    def test_lock_is_released_when_the_probe_phase_raises(self):
        self.probe.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self._run()
        self.assertFalse(self._held())
        self.assertEqual(os.listdir(self.parent), [_lock_name()])

    def test_symlinked_lock_file_is_refused_and_fails_closed(self):
        target = os.path.join(self.outside, "victim")
        with open(target, "w") as fh:
            fh.write("untouched")
        os.symlink(target, self.lock)
        res = self._run()
        self._assert_fails_closed(res, "could not be opened")
        self.assertTrue(os.path.islink(self.lock))
        with open(target) as fh:
            self.assertEqual(fh.read(), "untouched")
        os.unlink(self.lock)
        os.symlink(os.path.join(self.outside, "absent"), self.lock)  # dangling
        self.probe.reset_mock()
        self.execute.reset_mock()
        self._assert_fails_closed(self._run(), "could not be opened")
        self.assertFalse(os.path.exists(os.path.join(self.outside, "absent")))

    def test_non_regular_shared_or_hard_linked_lock_file_is_refused(self):
        def fifo():
            os.mkfifo(self.lock)

        def directory():
            os.mkdir(self.lock)

        def loose():
            with open(self.lock, "w"):
                pass
            os.chmod(self.lock, 0o644)

        def linked():
            with open(self.lock, "w"):
                pass
            os.chmod(self.lock, 0o600)
            os.link(self.lock, os.path.join(self.outside, "alias"))
        for make in (fifo, directory, loose, linked):
            with self.subTest(make.__name__):
                make()
                with self.assertRaises(OSError):
                    os.close(isolrun._open_lock_file(self.parent))
                fds, reason = isolrun._acquire_probe_lock([self.parent], 0.2)
                self.assertEqual(fds, [])
                self.assertIn("could not be opened", reason)
                if os.path.isdir(self.lock):
                    os.rmdir(self.lock)
                else:
                    os.unlink(self.lock)

    def test_lock_timeout_fails_closed_then_recovers(self):
        import fcntl
        holder = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        with mock.patch.object(isolrun, "_LOCK_TIMEOUT_S", 0.3):
            start = time.monotonic()
            res = self._run()
            waited = time.monotonic() - start
        self.assertGreaterEqual(waited, 0.3)
        self.assertLess(waited, 30)
        self._assert_fails_closed(res, "timed out after 0.3s")
        fcntl.flock(holder, fcntl.LOCK_UN)
        self.probe.reset_mock()
        res = self._run()
        self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))

    def test_waiter_gets_the_lock_once_the_holder_lets_go(self):
        import fcntl
        holder = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        timer = threading.Timer(0.4, fcntl.flock, (holder, fcntl.LOCK_UN))
        timer.start()
        self.addCleanup(timer.cancel)
        res = self._run()
        timer.join()
        self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))
        self.assertEqual(self.probe.call_count, 1)

    def test_every_candidate_directory_is_locked_in_sorted_order(self):
        other = tempfile.mkdtemp(prefix="isolrun-cparent-")
        self.addCleanup(shutil.rmtree, other, True)
        gone = os.path.join(self.outside, "no-such-dir")
        want = sorted(os.path.realpath(d) for d in (self.parent, other))
        self.assertEqual(isolrun._lock_dirs([other, self.parent, gone, other]), want)
        fds, reason = isolrun._acquire_probe_lock(want, 5)
        try:
            self.assertEqual((len(fds), reason), (2, ""))
            again, why = isolrun._acquire_probe_lock(want, 0.2)
            self.assertEqual(again, [])
            self.assertIn("timed out", why)
        finally:
            isolrun._release_probe_lock(fds)
        self.assertEqual(fds, [])
        self.assertEqual(isolrun._acquire_probe_lock([], 0.2)[0], [])

    def test_post_run_scan_takes_the_lock_and_gaps_without_it(self):
        import fcntl
        seen = []

        def probe(prefix, **kw):
            seen.append(self._held())
            out = _canned_probe(prefix, **kw)
            out["sockets"]["unix_denied"] = False  # no filter: a post-run scan follows
            return out
        self.probe.side_effect = probe
        res = self._run()
        self.assertEqual(seen, [True, True])
        self.assertIsNotNone(res["sockets"]["post_run"])
        self.assertFalse(self._held())

        def execute(argv, **kw):  # another run takes the lock while the command runs
            holder = os.open(self.lock, os.O_RDWR)
            self.addCleanup(os.close, holder)
            fcntl.flock(holder, fcntl.LOCK_EX)
            return self.execute.return_value
        self.execute.side_effect = execute
        del seen[:]
        with mock.patch.object(isolrun, "_LOCK_TIMEOUT_S", 0.3):
            res = self._run()
        self.assertEqual(seen, [True])  # the post-run probe never ran
        self.assertIsNone(res["sockets"]["post_run"])
        self.assertFalse(res["isolated"])
        for name in ("network", "writes"):
            r = res["restrictions"][name]
            self.assertEqual(r["status"], "gap", r)
            self.assertIn("post-run socket scan could not run", r["reason"])


class TestGuardsWithoutBwrap(_TmpCase):
    """MINOR-2: guard logic exercised through seams, so it runs on every host."""

    def test_unix_denied_needs_both_socket_and_dgram_pair(self):
        self.assertTrue(isolrun._both_denied(True, True))
        self.assertFalse(isolrun._both_denied(True, False))
        self.assertFalse(isolrun._both_denied(False, True))

    def test_host_fifos_are_passed_to_the_masks(self):
        fifo = os.path.join(self.allowed, "pipe")
        os.mkfifo(fifo)
        seen = []
        real = isolrun._plan_bwrap

        def spy(allowed, cwd, host_paths, extra_ro=()):
            seen.extend(host_paths)
            return real(allowed, cwd, host_paths, extra_ro)
        with mock.patch.object(isolrun, "detect_primitives", lambda disabled=(): _fake_prims()), \
                mock.patch.object(isolrun, "_plan_bwrap", spy), \
                mock.patch.object(isolrun, "_run_probe", _canned_probe):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        self.assertIn(os.path.realpath(fifo), seen)
        self.assertIn(os.path.realpath(fifo), res["command"]["argv"])

    def test_missing_landlock_is_a_writes_gap_on_any_host(self):
        with mock.patch.object(isolrun, "detect_primitives",
                               lambda disabled=(): _fake_prims(landlock_abi=None)), \
                mock.patch.object(isolrun, "_run_probe", _canned_probe):
            res = isolrun.run_restricted([], path="coder", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "gap", w)
        self.assertIn("landlock", w["reason"].lower())
        self.assertFalse(res["isolated"])
        self.assertFalse(res["landlock"]["applied"])
        self.assertEqual(res["restrictions"]["network"]["status"], "proved")

    def test_landlock_present_and_probe_clean_is_proved_through_the_seam(self):
        with mock.patch.object(isolrun, "detect_primitives", lambda disabled=(): _fake_prims()), \
                mock.patch.object(isolrun, "_run_probe", _canned_probe):
            res = isolrun.run_restricted([], path="coder", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        self.assertEqual(res["restrictions"]["writes"]["status"], "proved",
                         res["restrictions"]["writes"])
        self.assertEqual(res["landlock"]["abi"], 8)
        self.assertTrue(res["landlock"]["applied"])
        wrapper = res["command"]["argv"]
        self.assertIn("--", wrapper)
        self.assertTrue(any("landlock" in a for a in wrapper), "no landlock wrapper in argv")

    def test_fifo_probe_result_is_wired_into_the_writes_verdict(self):
        cases = ((lambda f: {"path": f, "written": True}, "violated"),
                 (lambda f: {"path": f, "written": False, "error": "ENXIO"}, "gap"))
        for make, expected in cases:
            def probe(prefix, _make=make, **kw):
                out = _canned_probe(prefix, **kw)
                if "fifos" in out:
                    out["fifos"] = [_make(f) for f in kw.get("fifos") or ()]
                return out
            with mock.patch.object(isolrun, "detect_primitives",
                                   lambda disabled=(): _fake_prims()), \
                    mock.patch.object(isolrun, "_run_probe", probe):
                res = isolrun.run_restricted([], path="coder", cwd=self.allowed,
                                             deny_network=True, allow_writes=[self.allowed])
            w = res["restrictions"]["writes"]
            self.assertEqual(w["status"], expected, w)
            self.assertIn("FIFO", w["reason"])
            self.assertFalse(res["isolated"])

    def test_network_only_result_carries_the_deferred_egress_note(self):
        with mock.patch.object(isolrun, "detect_primitives", lambda disabled=(): _fake_prims()), \
                mock.patch.object(isolrun, "_run_probe", _canned_probe):
            rc, res, err = self._cli(["--path", "root", "--deny-network", "--cwd", self.allowed])
        self.assertEqual(rc, 0)
        self.assertTrue(res["isolated"])
        self.assertEqual(res["restrictions"]["writes"]["status"], "not_requested")
        self.assertFalse(res["restrictions"]["writes"]["requested"])
        self.assertIn("write restriction was not requested", res["restrictions"]["writes"]["reason"])
        notes = " ".join(res["notes"])
        self.assertIn("write restriction was not requested", notes)
        self.assertIn("persisted", notes)
        self.assertIn("request writes", notes)
        self.assertIn("isolrun: NOTE (writes not_requested):", err)
        self.assertIn("write restriction was not requested", err)
        self.assertFalse(res["landlock"]["applied"])


class TestLandlockJudges(unittest.TestCase):
    def test_handled_rights_follow_the_abi(self):
        v1, v2, v3 = (isolrun._landlock_handled(n) for n in (1, 2, 3))
        for bit in (1 << 1, 1 << 10):                       # WRITE_FILE, MAKE_FIFO
            self.assertTrue(v1 & bit)
        self.assertFalse(v1 & (1 << 13))
        self.assertTrue(v2 & (1 << 13))                      # REFER
        self.assertFalse(v2 & (1 << 14))
        self.assertTrue(v3 & (1 << 14))                      # TRUNCATE
        self.assertFalse(v3 & ((1 << 0) | (1 << 2) | (1 << 3)))  # exec / read never handled
        self.assertEqual(isolrun._landlock_handled(8), v3)
        self.assertIsNone(isolrun._landlock_handled(None))
        self.assertIsNone(isolrun._landlock_handled(0))

    def test_fifo_judge(self):
        ok = [{"path": "/a", "written": False, "error": "EACCES"}]
        self.assertIsNone(isolrun._judge_fifos(ok, {})[0])
        self.assertEqual(isolrun._judge_fifos(
            [{"path": "/a", "written": True}], {})[0], "violated")
        self.assertEqual(isolrun._judge_fifos(ok, {"/a": b"x"})[0], "violated")
        status, reason = isolrun._judge_fifos(
            [{"path": "/a", "written": False, "error": "ENXIO"}], {})
        self.assertEqual(status, "gap")
        self.assertIn("ENXIO", reason)
        self.assertEqual(isolrun._judge_fifos([], {})[0], "gap")
        self.assertEqual(isolrun._judge_fifos(None, {})[0], "gap")


class TestLandlockFifoEscape(_TmpCase):
    """MAJOR-1: deep and late host FIFOs must be unwritable (Landlock), proved live."""

    def setUp(self):
        super().setUp()
        _require_landlock(self)
        self.readers = []

    def _reader(self, path: str) -> int:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.mkfifo(path)
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        return fd

    @staticmethod
    def _drain(fd: int) -> bytes:
        try:
            return os.read(fd, 100)
        except BlockingIOError:
            return b""

    def _cmd(self, path: str) -> list:
        return [_PY, "-I", "-c",
                "import os,sys,time\n"
                "for _ in range(50):\n"
                "    if os.path.exists(sys.argv[1]): break\n"
                "    time.sleep(0.1)\n"
                "try:\n"
                "    fd=os.open(sys.argv[1], os.O_WRONLY | os.O_NONBLOCK)\n"
                "    os.write(fd, b'written-through-fifo')\n"
                "except OSError as e:\n"
                "    print(e.errno); sys.exit(7)\n", path]

    def test_fifo_beyond_the_walk_depth_receives_nothing(self):
        deep = os.path.join(self.outside, "d1", "d2", "d3", "d4", "d5", "deep.fifo")
        fd = self._reader(deep)
        for path in ("root", "coder"):
            res = isolrun.run_restricted(self._cmd(deep), path=path, cwd=self.outside,
                                         deny_network=True, allow_writes=[self.allowed])
            self.assertEqual(self._drain(fd), b"", res["command"])
            self.assertEqual(res["command"]["returncode"], 7, res["command"])
            self.assertEqual(res["command"]["stdout"].strip(), "13")   # EACCES
            self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))
            self.assertGreaterEqual(res["landlock"]["abi"], 1)
            self.assertTrue(res["landlock"]["applied"])

    def test_fifo_created_after_the_scan_receives_nothing(self):
        late = os.path.join(self.outside, "late.fifo")
        holder = []
        real = isolrun._run_probe

        def probe_then_mkfifo(prefix, **kw):
            out = real(prefix, **kw)
            if not holder:
                holder.append(self._reader(late))
            return out
        with mock.patch.object(isolrun, "_run_probe", probe_then_mkfifo):
            res = isolrun.run_restricted(self._cmd(late), path="coder", cwd=self.outside,
                                         deny_network=True, allow_writes=[self.allowed])
        self.assertTrue(holder)
        self.assertEqual(self._drain(holder[0]), b"", res["command"])
        self.assertEqual(res["command"]["returncode"], 7, res["command"])
        self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))

    def test_probe_proves_late_and_deep_fifos_are_eacces(self):
        res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                     deny_network=True, allow_writes=[self.allowed])
        fifos = res["restrictions"]["writes"]["fifos"]
        self.assertEqual(len(fifos), 2, fifos)
        self.assertTrue(all(f["error"] == "EACCES" and not f["written"] for f in fifos), fifos)
        self.assertTrue(any(f["path"].count(os.sep) - os.path.dirname(fifos[0]["path"]).count(os.sep) >= 0
                            for f in fifos))
        self.assertEqual(res["restrictions"]["writes"]["status"], "proved")

    def test_disabled_landlock_is_gap_and_cli_97(self):
        rc, res, err = self._cli(["--path", "coder", "--deny-network", "--allow-write",
                                  self.allowed, "--disable", "landlock", "--cwd", self.allowed])
        self.assertEqual(rc, isolrun.EXIT_NOT_ISOLATED)
        self.assertEqual(res["restrictions"]["writes"]["status"], "gap")
        self.assertIn("landlock", res["restrictions"]["writes"]["reason"].lower())
        self.assertFalse(res["isolated"])

    def test_wrapper_failing_to_apply_never_execs_unrestricted(self):
        marker = os.path.join(self.allowed, "ran")
        with mock.patch.object(isolrun, "_landlock_handled", lambda abi: 1 << 62):
            res = isolrun.run_restricted(_write_cmd(marker), path="root", cwd=self.allowed,
                                         deny_network=True, allow_writes=[self.allowed])
        w = res["restrictions"]["writes"]
        self.assertEqual(w["status"], "gap", w)
        self.assertIn("probe", w["reason"])
        self.assertNotEqual(res["command"]["returncode"], 0, res["command"])
        self.assertIn("isolrun-landlock", res["command"]["stderr"])
        self.assertFalse(os.path.exists(marker))


class TestDocumentedBoundaries(unittest.TestCase):
    def test_not_covered_names_cooperating_host_signals_and_network_only(self):
        doc = " ".join(isolrun.__doc__.split())
        nc = doc[doc.index("NOT covered"):]
        for term in ("flock", "inotify", "cooperating"):
            self.assertIn(term, nc, term)
        self.assertIn("persisted payloads", doc)
        self.assertIn("Landlock", doc)


class TestIsolationFloorLane(unittest.TestCase):
    """MINOR-3: a CI lane that installs bwrap and fails (never skips) without it."""

    def test_lane_installs_asserts_runs_and_rejects_primitive_skips(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".github", "workflows", "isolation-floor.yml"),
                  encoding="utf-8") as fh:
            wf = fh.read()
        for needle in ("apt-get install -y bubblewrap",
                       "kernel.apparmor_restrict_unprivileged_userns=0",
                       "bwrap --unshare-all --ro-bind / / true",
                       "python3 -m unittest tests.test_isolrun -v",
                       "skipped"):
            self.assertIn(needle, wf, needle)
        self.assertIn("isolation-floor.yml", open(os.path.join(root, "AGENTS.md"),
                                                  encoding="utf-8").read())


class TestLateSocket(_TmpCase):
    """N2: a host socket created AFTER the probe must not be reachable."""

    def setUp(self):
        super().setUp()
        _require_bwrap(self)

    def _late(self, directory: str):
        real = isolrun._run_probe
        made = []

        def probe_then_spawn(prefix, **kw):
            out = real(prefix, **kw)
            if not made:
                made.append(self._listener(directory))
            return out
        return made, mock.patch.object(isolrun, "_run_probe", probe_then_spawn)

    def _home_dir(self) -> str:
        d = tempfile.mkdtemp(prefix=".isolrun-late-", dir=os.path.expanduser("~"))
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def test_late_socket_is_unreachable_under_seccomp(self):
        if not _detected()["bwrap"].get("seccomp"):
            self.skipTest(f"seccomp filter unavailable: {_detected()['bwrap'].get('seccomp_reason')}")
        for writes, directory in ((None, self.outside), ([self.allowed], self._home_dir())):
            made, patch = self._late(directory)
            sock = os.path.join(directory, "daemon.sock")
            with patch:
                res = isolrun.run_restricted(_unix_connect_cmd(sock), path="coder",
                                             cwd=self.allowed, deny_network=True,
                                             allow_writes=writes)
            self.assertTrue(made)
            self.assertTrue(res["sockets"]["unix_denied"], res["sockets"])
            self.assertTrue(res["isolated"], (res["gaps"], res["restrictions"]))
            self.assertEqual(res["command"]["returncode"], 7, res["command"])

    def test_without_seccomp_the_socket_claim_is_a_gap(self):
        res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                     deny_network=True, allow_writes=[self.allowed],
                                     disabled={"seccomp"})
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "gap", net)
        self.assertIn("seccomp", net["reason"])
        w = res["restrictions"]["writes"]
        # Without the filter the keyring is open too, which outranks the socket gap.
        self.assertIn(w["status"], ("gap", "violated"), w)
        if res["ipc"]["probe"]["key"]["added"]:
            self.assertEqual(w["status"], "violated", w)
        self.assertFalse(res["isolated"])

    def test_deep_late_socket_without_seccomp_is_found_by_host_rediscovery(self):
        deep = os.path.join(self.outside, *"abcdefghi")
        os.makedirs(deep)
        made, patch = self._late(deep)
        sock = os.path.join(deep, "daemon.sock")
        with patch:
            res = isolrun.run_restricted(_unix_connect_cmd(sock), path="root",
                                         cwd=self.allowed, deny_network=True,
                                         disabled={"seccomp"})
        self.assertTrue(made)
        self.assertEqual(res["command"]["returncode"], 0)  # it connected (no filter)
        reach = [r["path"] for r in res["sockets"]["post_run"]["reachable"]]
        self.assertIn(sock, reach)
        self.assertEqual(res["restrictions"]["network"]["status"], "violated")

    def test_late_socket_without_seccomp_is_caught_by_the_post_run_scan(self):
        made, patch = self._late(self.outside)
        sock = os.path.join(self.outside, "daemon.sock")
        with patch:
            res = isolrun.run_restricted(_unix_connect_cmd(sock), path="root",
                                         cwd=self.allowed, deny_network=True,
                                         disabled={"seccomp"})
        self.assertTrue(made)
        self.assertFalse(res["sockets"]["unix_denied"])
        self.assertEqual(res["command"]["returncode"], 0)  # it did connect
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "violated", net)
        self.assertIn("after the command", net["reason"])
        self.assertFalse(res["isolated"])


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
                                         cwd=self.allowed, deny_network=True,
                                         disabled={"seccomp"})
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "violated", net)
        self.assertIn(sock, [r["path"] for r in res["sockets"]["reachable"]])
        self.assertFalse(res["isolated"])
        self.assertFalse(res["command"]["ran"])
        self.assertFalse(os.path.exists(marker))

    def test_socket_known_only_from_host_table_is_probed(self):
        deep = os.path.join(self.outside, *"123456789")
        os.makedirs(deep)
        sock = self._listener(deep)  # deeper than the runtime walk reaches
        real_plan = isolrun._plan_bwrap

        def no_masks(*a, **kw):
            plan = real_plan(*a, **kw)
            plan["masks"] = []
            return plan
        with mock.patch.object(isolrun, "_plan_bwrap", no_masks):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True, disabled={"seccomp"})
        self.assertIn(sock, [r["path"] for r in res["sockets"]["reachable"]])
        self.assertEqual(res["restrictions"]["network"]["status"], "violated")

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

    def test_probe_timeout_is_a_gap_named_as_timeout(self):
        _require_bwrap(self)
        with mock.patch.object(isolrun, "_probe_source",
                               lambda: "import time\ntime.sleep(30)\n"), \
                mock.patch.object(isolrun, "_PROBE_TIMEOUT_S", 1):
            res = isolrun.run_restricted([], path="root", cwd=self.allowed,
                                         deny_network=True)
        net = res["restrictions"]["network"]
        self.assertEqual(net["status"], "gap")
        self.assertIn("timed out", net["reason"])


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
        self.assertTrue(probe["writes"]["outside"][0]["written"], probe)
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
    return {"outside": [{"path": "/x", "written": False, "error": "EROFS"}],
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
        w["outside"][0] = {"path": "/x", "written": True}
        self.assertEqual(isolrun._judge_writes(w, [])[0], "violated")

    def test_writes_outside_failing_with_enoent_is_not_proof(self):
        w = _writes_ok()
        w["outside"][0]["error"] = "ENOENT"
        status, reason = isolrun._judge_writes(w, [])
        self.assertEqual(status, "gap")
        self.assertIn("ENOENT", reason)

    def test_writes_outside_eacces_and_eperm_are_proof(self):
        for err in ("EACCES", "EPERM"):
            w = _writes_ok()
            w["outside"][0]["error"] = err
            self.assertEqual(isolrun._judge_writes(w, [])[0], "proved")

    def test_hardlink_judge(self):
        self.assertIsNone(isolrun._judge_hardlinks({"count": 0, "files": [], "complete": True})[0])
        self.assertEqual(isolrun._judge_hardlinks(
            {"count": 1, "files": ["/a"], "complete": True})[0], "gap")
        self.assertEqual(isolrun._judge_hardlinks(
            {"count": 0, "files": [], "complete": False})[0], "gap")

    def test_sockets_unix_denied_is_no_finding_even_if_scan_incomplete(self):
        self.assertIsNone(isolrun._judge_sockets(
            {"complete": False, "unix_denied": True, "reachable": [],
             "abstract_reachable": []})[0])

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

    def test_sockets_clean_is_no_finding_only_with_the_filter(self):
        self.assertIsNone(isolrun._judge_sockets(
            {"complete": True, "unix_denied": True, "reachable": [],
             "abstract_reachable": []})[0])

    def test_sockets_clean_scan_without_the_filter_is_a_gap(self):
        status, reason = isolrun._judge_sockets(
            {"complete": True, "unix_denied": False, "reachable": [],
             "abstract_reachable": []})
        self.assertEqual(status, "gap")
        self.assertIn("seccomp", reason)

    def test_ipc_judge(self):
        clean = {"attempted": True, "key": {"added": False},
                 "shm": {"created": True}, "mq": {"created": True}}
        host = {"shm": False, "mq": False}
        self.assertIsNone(isolrun._judge_ipc(clean, host)[0])
        for chan in ("shm", "mq"):
            vacuous = {**clean, chan: {"created": False, "errno": 28}}
            status, reason = isolrun._judge_ipc(vacuous, host)
            self.assertEqual(status, "gap", chan)
            self.assertIn(chan, reason)
            # Denied outright (e.g. Landlock refusing the mqueue create) is no channel.
            for denied in (1, 13):
                self.assertIsNone(isolrun._judge_ipc(
                    {**clean, chan: {"created": False, "errno": denied}}, host)[0])
        self.assertEqual(isolrun._judge_ipc({"attempted": True, "key": {"added": True}},
                                            host)[0], "violated")
        self.assertEqual(isolrun._judge_ipc(clean, {"shm": True, "mq": False})[0], "violated")
        self.assertEqual(isolrun._judge_ipc(clean, {"shm": False, "mq": True})[0], "violated")
        self.assertEqual(isolrun._judge_ipc(clean, {"shm": None, "mq": False})[0], "gap")
        self.assertEqual(isolrun._judge_ipc({"attempted": False, "error": "x"}, host)[0], "gap")
        self.assertEqual(isolrun._judge_ipc(None, host)[0], "gap")

    def test_sockets_reachable_is_violated(self):
        self.assertEqual(isolrun._judge_sockets(
            {"complete": True, "reachable": [{"path": "/run/x"}],
             "abstract_reachable": []})[0], "violated")

    def test_special_files_reachable_is_violated_even_with_the_filter(self):
        status, reason = isolrun._judge_sockets(
            {"complete": True, "unix_denied": True, "reachable": [],
             "abstract_reachable": [], "special_reachable": [{"path": "/w/fifo"}]})
        self.assertEqual(status, "violated")
        self.assertIn("/w/fifo", reason)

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
        plan = isolrun._plan_bwrap([allowed], allowed, ["/run/x.sock", sock])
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

    def test_unix_table_parse_keeps_paths_with_spaces(self):
        text = ("Num       RefCount Protocol Flags    Type St Inode Path\n"
                "0000: 00000002 00000000 00010000 0001 01 1 /tmp/a b/c.sock\n"
                "0000: 00000002 00000000 00010000 0001 01 2 @abstract name\n"
                "0000: 00000002 00000000 00000000 0002 01 3\n")
        paths, abstract = isolrun._parse_unix_table(text)
        self.assertEqual(paths, ["/tmp/a b/c.sock"])
        self.assertEqual(abstract, ["@abstract name"])

    def test_special_kind_classification(self):
        null = os.stat("/dev/null").st_rdev
        kind = isolrun._special_kind
        self.assertEqual(kind(stat.S_IFIFO | 0o600, 0, null, "/home/u/f"), "fifo")
        self.assertEqual(kind(stat.S_IFCHR | 0o600, 1234, null, "/home/u/c"), "chr")
        self.assertEqual(kind(stat.S_IFBLK | 0o600, 1234, null, "/home/u/b"), "blk")
        self.assertIsNone(kind(stat.S_IFCHR | 0o666, null, null, "/home/u/masked"))
        self.assertIsNone(kind(stat.S_IFCHR | 0o666, 1234, null, "/dev/tty"))
        self.assertIsNone(kind(stat.S_IFREG | 0o600, 0, null, "/home/u/r"))

    def test_scan_reports_fifos(self):
        d = tempfile.mkdtemp(prefix="isolrun-fifo-")
        self.addCleanup(shutil.rmtree, d, True)
        os.mkfifo(os.path.join(d, "f"))
        found = isolrun._scan_sockets([[d, 1]], [], 1000)
        self.assertEqual([x["path"] for x in found["specials"]], [os.path.join(d, "f")])
        self.assertEqual(found["specials"][0]["kind"], "fifo")

    def test_shm_key_avoids_existing_segments(self):
        draws = iter([5, 6, 7])
        self.assertEqual(isolrun._pick_shm_key({5, 6}, lambda: next(draws)), 7)

    def test_stale_canary_sweep_removes_only_dead_empty_own_dirs(self):
        parent = tempfile.mkdtemp(prefix="isolrun-sweep-")
        self.addCleanup(shutil.rmtree, parent, True)
        done = subprocess.run(["true"])
        dead = subprocess.Popen(["true"])
        dead.wait()
        mk = lambda name: os.makedirs(os.path.join(parent, name)) or os.path.join(parent, name)
        stale = mk(f".isolrun-canary-{dead.pid}-aaaa")
        live = mk(f".isolrun-canary-{os.getpid()}-bbbb")
        full = mk(f".isolrun-canary-{dead.pid}-cccc")
        open(os.path.join(full, "x"), "w").close()
        other = mk(f".isolrun-canaryX-{dead.pid}-dddd")
        legacy = mk(".isolrun-canary-zzzzzzzz")
        isolrun._sweep_stale_canaries(parent)
        self.assertFalse(os.path.exists(stale))
        for kept in (live, full, other, legacy):
            self.assertTrue(os.path.exists(kept), kept)
        self.assertEqual(done.returncode, 0)

    def test_try_connect_reaches_datagram_sockets(self):
        d = tempfile.mkdtemp(prefix="isolrun-dg-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "dg.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.bind(p)
        self.addCleanup(s.close)
        self.assertEqual(isolrun._try_connect(p), "SOCK_DGRAM")

    def test_home_depth_scan_reaches_nested_sockets(self):
        d = tempfile.mkdtemp(prefix="isolrun-depth-")
        self.addCleanup(shutil.rmtree, d, True)
        nested = os.path.join(d, "a", "b")
        os.makedirs(nested)
        s = socket.socket(socket.AF_UNIX)
        s.bind(os.path.join(nested, "s.sock"))
        self.addCleanup(s.close)
        found = isolrun._scan_sockets([[d, isolrun._DEPTH_HOME]], [], 10_000)
        self.assertIn(os.path.join(nested, "s.sock"), found["sockets"])
        self.assertTrue(found["complete"])
        shallow = isolrun._scan_sockets([[d, 0]], [], 10_000)
        self.assertEqual(shallow["sockets"], [])

    def test_seccomp_program_unknown_abi_is_none(self):
        self.assertIsNone(isolrun._seccomp_program("mips"))

    def test_seccomp_program_verdicts_x86_64(self):
        prog = isolrun._seccomp_program("x86_64")
        arch = 0xC000003E
        run = lambda nr, a0=0, a=arch, a1=0: _bpf_eval(prog, a, nr, a0, a1)
        self._common_verdicts(run, socket_nr=41, add_key=248, request_key=249,
                              keyctl=250, getpid=39, socketpair_nr=53)
        self.assertEqual(run(0x40000000), ("kill", 0))               # x32 lower bound
        self.assertEqual(run(0x3FFFFFFF), ("allow", 0))
        self.assertEqual(run(39, a=0x40000003), ("kill", 0))         # i386 (int 0x80)
        self.assertEqual(run(39 | 0x40000000), ("kill", 0))          # x32
        self.assertEqual(run(41 | 0x40000000, 1), ("kill", 0))       # x32 socket

    def test_seccomp_program_verdicts_aarch64(self):
        prog = isolrun._seccomp_program("aarch64")
        arch = 0xC00000B7
        run = lambda nr, a0=0, a=arch, a1=0: _bpf_eval(prog, a, nr, a0, a1)
        self._common_verdicts(run, socket_nr=198, add_key=217, request_key=218,
                              keyctl=219, getpid=172, socketpair_nr=199)
        self.assertEqual(run(172, a=0x40000028), ("kill", 0))        # arm32 compat

    def _common_verdicts(self, run, *, socket_nr, add_key, request_key, keyctl, getpid,
                         socketpair_nr):
        self.assertEqual(run(getpid), ("allow", 0))
        cloexec, nonblock = 0x80000, 0x800
        for typ in (1, 5, 1 | cloexec, 5 | nonblock):                 # STREAM, SEQPACKET
            self.assertEqual(run(socketpair_nr, 1, a1=typ), ("allow", 0), hex(typ))
        for typ in (2, 3, 2 | cloexec, 3 | nonblock, 4, 10, 0):       # DGRAM, RAW, RDM, …
            self.assertEqual(run(socketpair_nr, 1, a1=typ), ("errno", 97), hex(typ))
        for fam in (2, 10, 16):                                       # INET, INET6, NETLINK
            self.assertEqual(run(socket_nr, fam), ("allow", 0), fam)
            self.assertEqual(run(socket_nr, fam | (1 << 32)), ("allow", 0), fam)
        for fam in (1, 17, 40, 38, 0, 0xFFFF):                       # UNIX PACKET VSOCK ALG ...
            self.assertEqual(run(socket_nr, fam), ("errno", 97), fam)
        self.assertEqual(run(socket_nr, 1 | (1 << 32)), ("errno", 97))
        self.assertEqual(run(425), ("errno", 38))                    # io_uring_setup
        for nr in (add_key, request_key, keyctl):
            self.assertEqual(run(nr), ("errno", 1), nr)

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

    def test_cli_timeout_exits_124(self):
        rc, res, _ = self._cli(["--path", "root", "--cwd", self.allowed, "--timeout", "1",
                                "--", _PY, "-c", "import time; time.sleep(30)"])
        self.assertTrue(res["command"]["timed_out"])
        self.assertEqual(rc, 124)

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
