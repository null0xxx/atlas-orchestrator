"""Restricted runner — run a command without network and/or with restricted writes,
and PROVE each restriction on the runner that actually ran it (A9, #37).

One public seam: :func:`run_restricted`. Everything else is a helper. The CLI
(:func:`main`) is the same seam for callers that can only reach a shell — the
coder path — while the orchestrator (root path) may import it. The ``path`` label
(``root`` | ``coder``) is recorded in the result so evidence says which path ran.

SCOPE. This module is the runner and its proof only. Nothing calls it yet: wiring it
into the SKILL reproduction / verification / red-green steps and into ``runcheck``
belongs to B4 / B5 (#43 / #44), not to this ticket.

INVARIANTS

* **A restriction is proved only by observation.** Before the command runs, a probe
  is executed under the IDENTICAL wrapper prefix (same primitive, flags, seccomp
  filter, cwd and env) and attempts every forbidden action; pure judges
  (:func:`_judge_network`, :func:`_judge_writes`, :func:`_judge_sockets`,
  :func:`_judge_hardlinks`) turn what it observed into a verdict. Which primitive was
  selected is never itself evidence.
* **Each requested restriction resolves to exactly one status**: ``proved``;
  ``gap`` — no primitive, the probe could not run, or its observation was incomplete
  ("cannot verify"); ``violated`` — the probe observed a forbidden action SUCCEED
  ("is false"; rule 2.7). ``violated`` outranks ``gap`` outranks ``proved``.
* ``isolated`` is True only when at least one restriction was requested and every
  requested one is ``proved``. The JSON ``isolated`` / ``gaps`` fields are the
  contract; the CLI's :data:`EXIT_NOT_ISOLATED` (97) is a convenience that a command
  exiting 97 itself could imitate, so callers must read the JSON.
* **On a gap the command still runs** (under whatever partial wrapper exists) so the
  caller keeps its result, but it is never presented as isolated. **On a violation
  observed before the command, the command is NOT run.**
* **A write restriction implies a private network namespace.** Any host service
  reachable over loopback or the LAN that writes on request is a write proxy, so the
  writes verdict also requires the network probe to pass, even when network denial
  was not itself requested (``network`` then stays ``not_requested``; the probe
  record is in ``network_probe``).
* ``proccap`` / ``suiterun`` cgroup caps and timeouts are NOT evidence of network or
  filesystem isolation and are not consulted. ``lintlens._netns_available`` probes
  plain ``unshare -n``, which needs CAP_SYS_ADMIN and fails unprivileged.

ENFORCEMENT (primitives are probed, never installed)

* ``bwrap`` provides both restrictions: root bind (``--ro-bind / /`` when writes are
  restricted, else ``--bind``), private ``--dev``/``--proc``, ``--unshare-pid``,
  ``--die-with-parent``, ``--new-session``, and always ``--unshare-net`` and
  ``--unshare-ipc`` (SysV shared memory / semaphores / message queues and POSIX
  message queues are otherwise host-persistent write channels).
* Host daemon sockets bypass BOTH restrictions (a read-only bind does not stop
  ``connect()``; ``systemd-run --user`` over the session bus runs a process on the
  host). The primary control is a seccomp filter (classic BPF, built here with the
  stdlib, x86_64 and aarch64) passed with ``bwrap --seccomp``: ``socket()`` is an
  ALLOWLIST — AF_INET, AF_INET6 and AF_NETLINK only; every other family (AF_UNIX,
  AF_VSOCK, AF_PACKET, AF_ALG, …) fails with EAFNOSUPPORT; ``socketpair()`` is
  allowed only for SOCK_STREAM and SOCK_SEQPACKET (``args[1] & 0xf``), because an
  AF_UNIX SOCK_DGRAM (or SOCK_RAW, treated as DGRAM) pair end is unconnected and can
  ``sendto()`` any filesystem path — so no path or abstract UNIX socket can be
  reached, including one created after the probe;
  ``io_uring_setup`` fails with ENOSYS (io_uring can create sockets without
  ``socket(2)``); ``add_key`` / ``request_key`` / ``keyctl`` fail with EPERM (kernel
  keyrings outlive the runner); foreign-ABI (i386 ``int 0x80``, arm32) and x32
  syscalls kill the process. Defence in depth, and the
  only control when the filter is unavailable: empty tmpfs over ``/run``, a
  real-directory ``/var/run`` and
  ``$XDG_RUNTIME_DIR`` (and ``/tmp``, ``/var/tmp`` when writes are restricted);
  ``/dev/null`` binds over every other host socket, FIFO and device node outside
  ``/dev`` found (host ``/proc/net/unix`` + a bounded walk) — a read-only bind does
  not stop ``open(O_WRONLY)`` on a FIFO or a device, so each is a write channel to
  whatever holds the other end; bus / runtime env vars unset. Allowed dirs, a hidden cwd
  (read-only) and a hidden canary (read-only) are bound after the tmpfs layers.
* Landlock enforces ``writes`` (a read-only bind does not stop ``open(O_WRONLY)``
  on a FIFO or device node, wherever it sits or whenever it appears). A tiny
  ``python -I`` wrapper runs inside bwrap before the command: it sets
  ``PR_SET_NO_NEW_PRIVS`` and restricts itself (``landlock_create_ruleset`` /
  ``landlock_add_rule`` / ``landlock_restrict_self``, syscalls 444–446 via ctypes)
  to a ruleset that HANDLES every write right the kernel's ABI knows (write_file,
  make_* / remove_*, refer from ABI 2, truncate from ABI 3) and grants them only
  beneath the allowed dirs, the runner-private ``/dev`` and the private tmpfs
  layers that hold no non-allowed re-bind; reads and exec are not handled. If
  applying fails, the wrapper exits 125 and never execs unrestricted. Without
  Landlock (kernel, ABI, ``--disable landlock``) ``writes`` is a gap.
* ``unshare`` (user + network namespace) provides ``network`` only, without seccomp
  or masking; ``writes`` then records a gap naming the missing primitive.

WHAT A ``proved`` COVERS (and, rule 1.3, what it does not)

* ``network: proved`` — inside the runner the only interface is ``lo``, a UDP route
  lookup and a TCP connect to TEST-NET-1 (192.0.2.1) both fail without timing out,
  and no host UNIX socket was reachable (see below).
* ``writes: proved`` — the network conditions above hold; inside the runner a
  create in every probed location outside the allowed set (a canary directory the
  host just proved writable, and the cwd when it is not allowed) fails with
  EROFS / EACCES / EPERM (an ENOENT is not proof — the location was hidden, not
  protected); every allowed directory accepts a create + unlink; the host afterwards
  sees the canary empty; no host UNIX socket was reachable; a SysV shm segment and a
  POSIX message queue the probe created are NOT visible from the host afterwards and
  ``add_key`` into the session keyring failed; and no regular file under an allowed
  directory has another hard link (bounded walk, :data:`_HARDLINK_MAX_ENTRIES`);
  Landlock was applied (ABI recorded in ``landlock.abi``) and, under it, opening
  two host FIFOs for write — each with a host reader attached, one created after
  host discovery and one deeper than the walk reaches — failed with EACCES while
  the readers received nothing.
  Writes into the runner-private tmpfs layers do not persist and are not host writes.
* Network-only mode (``--deny-network`` without a write restriction, ``--bind / /``)
  restricts nothing about writes: a command can leave persisted payloads for
  deferred egress by some later host process, and a host FIFO with a reader stays writable.
  Callers that need either excluded must request writes as well; the result says so
  in ``notes``.
* UNIX sockets: only the seccomp filter, observed active inside the runner
  (``sockets.unix_denied`` — the probe's own ``socket(AF_UNIX)`` failed with the
  filter's EAFNOSUPPORT), proves the absence of a socket channel for the whole run.
  Without it the socket channel is ALWAYS a gap: a scan can show presence, never
  absence. The fallback still scans before the command and again after it
  (``sockets.post_run``, with host ``/proc/net/unix`` re-read after the command),
  trying ``connect()`` on every socket inode under ``/run``, ``/var/run``, ``/tmp``,
  ``/var/tmp``, ``$XDG_RUNTIME_DIR`` (depth :data:`_DEPTH_RUNTIME`), home, cwd and
  allowed dirs (depth :data:`_DEPTH_HOME`), every path the host ``/proc/net/unix``
  lists, and every abstract socket in the runner's netns; anything reachable
  downgrades the result to ``violated``, after the fact when found post-run.
* FIFOs and device nodes: the probe reports every FIFO and non-``/dev`` device
  node it can still see inside the runner (a ``/dev/null`` mask is not one); any
  such node makes every requested restriction ``violated``, filter or not.
* NOT covered: host-observable signals that need a cooperating host-side
  listener and carry no write — ``flock``/``fcntl`` advisory locks on a visible file
  (a host process polling the lock state can read bits out of it) and ``inotify`` /
  fanotify watches (a host watcher sees the runner's opens and reads). Landlock does
  not handle locks or reads, and nothing here can see the listener; these do not
  make ``isolated`` false. In network-only mode, FIFOs or device nodes outside the
  walk (see above). Without the filter, a socket that existed only
  between the two scans, or one bound in another network namespace outside the
  scan roots; a socket
  path containing a newline (it splits its ``/proc/net/unix`` line; only the walk can
  find it); a symlink swapped between host-side ``realpath`` and the bwrap bind (the
  bind follows the new target; masks are defence in depth, the filter is the
  control); file descriptors a caller passes in via ``env`` or its own wrapper;
  FUSE or network filesystems visible in the tree (reads on them can trigger remote
  actions); file-watching or sync daemons on the host that act on writes made inside
  an allowed directory (e.g. a synced folder); 32-bit/x32 binaries (the filter kills
  foreign-ABI syscalls) and hosts whose ABI the filter does not cover. The write
  probe samples a few locations — the read-only root bind is the construction, the
  probe shows it held. Proof is per invocation and per host. A run killed with
  SIGKILL can leave its empty canary directory (``.isolrun-canary-<pid>-*``); the
  next run in the same parent removes empty canaries whose pid is gone.

CONCURRENT RUNS (the probe lock)

The canaries are host FIFOs and directories, so a second run's probe would report
them exactly as it reports any other host FIFO — and it must: the scan does not
exempt a path because of its name, a name is not proof of origin. Instead the
probe phases are serialised. From before host discovery until the canaries are
removed, and again around the post-run socket scan, a run holds an exclusive
``flock`` on ``.isolrun-probe-lock-<euid>`` in EVERY canary candidate directory
(home and the temp dir, in sorted order; another run's canary may sit in either).
The canaries and their FIFO readers are removed before the lock is released, and
the lock is never held while the command runs. The lock file is opened with
``O_NOFOLLOW | O_CLOEXEC`` and must be a regular, singly-linked file owned by this
user with no group/other permission bits (created 0600); it is never unlinked. A
lock that cannot be opened, or is not obtained within :data:`_LOCK_TIMEOUT_S`
seconds, fails closed: no canary is created, no probe runs, and every restriction
that had a primitive is a ``gap`` naming the lock (``isolated`` false) — the same
outcome as a probe that could not run; the command still runs under the wrapper,
never unwrapped. The lock is advisory: it orders runs of this module only, so a
foreign FIFO, or a canary made by a version without the lock, is still reported.
"""
from __future__ import annotations

import argparse
import inspect
import re
import json
import os
import pathlib
import platform
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import textwrap
import time

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

SCHEMA = "isolrun/4"
PATHS = ("root", "coder")
PRIMITIVES = ("bwrap", "unshare")
DISABLEABLE = ("bwrap", "unshare", "seccomp", "landlock")
EXIT_NOT_ISOLATED = 97
EXIT_USAGE = 2
EXIT_TIMEOUT = 124

_PROVIDES = {"bwrap": ("network", "writes"), "unshare": ("network",), "none": ()}
_OUTPUT_CAP = 512_000
_PROBE_TIMEOUT_S = 120
_DETECT_TIMEOUT_S = 15
_KILL_GRACE_S = 3.0
_DEPTH_RUNTIME = 8
_DEPTH_HOME = 4
_SCAN_MAX_ENTRIES = 500_000
_HARDLINK_MAX_ENTRIES = 200_000
_LOCK_PREFIX = ".isolrun-probe-lock-"
_LOCK_TIMEOUT_S = 300.0  # > one probe phase (_PROBE_TIMEOUT_S) per waiting weave node
_LOCK_POLL_S = 0.05
_DENIAL_ERRORS = frozenset({"EROFS", "EACCES", "EPERM"})
_LANDLOCK_EXIT = 125

# Landlock (include/uapi/linux/landlock.h): the WRITE-side access rights per ABI.
_LL_CREATE_RULESET, _LL_ADD_RULE, _LL_RESTRICT_SELF = 444, 445, 446
_LL_WRITE_V1 = ((1 << 1) | (1 << 4) | (1 << 5) | (1 << 6) | (1 << 7) | (1 << 8)
                | (1 << 9) | (1 << 10) | (1 << 11) | (1 << 12))
_LL_REFER, _LL_TRUNCATE = 1 << 13, 1 << 14


def _landlock_handled(abi: int | None) -> int | None:
    """Write rights to handle for a Landlock ABI (pure); None when unusable."""
    if not abi or abi < 1:
        return None
    handled = _LL_WRITE_V1
    if abi >= 2:
        handled |= _LL_REFER
    if abi >= 3:
        handled |= _LL_TRUNCATE
    return handled


def _landlock_abi_host() -> tuple[int | None, str]:
    """The kernel's Landlock ABI version, asked from the host process."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        sc = libc.syscall
        sc.restype = ctypes.c_long
        abi = sc(ctypes.c_long(_LL_CREATE_RULESET), ctypes.c_void_p(None),
                 ctypes.c_size_t(0), ctypes.c_uint32(1))  # LANDLOCK_CREATE_RULESET_VERSION
        if abi < 1:
            return None, f"landlock unavailable (errno {ctypes.get_errno()})"
        return int(abi), f"landlock ABI {abi}"
    except (ImportError, OSError, AttributeError) as exc:
        return None, f"landlock unavailable ({exc})"


def _landlock_apply(handled, rules):
    """Restrict THIS process with Landlock; raise on any failure (runs in the wrapper)."""
    import ctypes
    import os
    import struct
    libc = ctypes.CDLL(None, use_errno=True)
    sc = libc.syscall
    sc.restype = ctypes.c_long
    attr = ctypes.create_string_buffer(struct.pack("=Q", handled), 8)
    fd = sc(ctypes.c_long(444), attr, ctypes.c_size_t(8), ctypes.c_uint32(0))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        for path, access in rules:
            pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = ctypes.create_string_buffer(struct.pack("=Qi", access, pfd), 12)
                if sc(ctypes.c_long(445), ctypes.c_long(fd), ctypes.c_long(1), rule,
                      ctypes.c_uint32(0)) < 0:
                    raise OSError(ctypes.get_errno(), "landlock_add_rule " + path)
            finally:
                os.close(pfd)
        if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
        if sc(ctypes.c_long(446), ctypes.c_long(fd), ctypes.c_uint32(0)) < 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(fd)


_LANDLOCK_MAIN = r"""
import json, os, sys
cfg = json.loads(sys.argv[1])
try:
    _landlock_apply(cfg["handled"], cfg["rules"])
except Exception as e:
    sys.stderr.write("isolrun-landlock: refusing to run unrestricted: %s: %s\n"
                     % (type(e).__name__, e))
    sys.exit(125)
os.execvp(sys.argv[2], sys.argv[2:])
"""


def _landlock_wrapper(cfg: dict) -> list:
    """argv prefix that applies ``cfg`` with Landlock, then execs the rest."""
    src = textwrap.dedent(inspect.getsource(_landlock_apply)) + "\n" + _LANDLOCK_MAIN
    return [sys.executable, "-I", "-c", src, json.dumps(cfg, sort_keys=True)]

_BWRAP_BASE = ("--dev", "/dev", "--proc", "/proc", "--unshare-pid",
               "--die-with-parent", "--new-session", "--unshare-net", "--unshare-ipc")
_BWRAP_UNSET = ("DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS", "XDG_RUNTIME_DIR")
_UNSHARE_VARIANTS = (("--map-current-user", "--net"), ("--map-root-user", "--net"))
_RANK = {"proved": 0, "gap": 1, "violated": 2}

_DETECT_CACHE: dict | None = None


# ---------------------------------------------------------------- seccomp ----
# Per-ABI audit arch, x32 handling and the syscall numbers this module uses.
_SYSCALLS = {
    "x86_64": {"arch": 0xC000003E, "x32": True, "socket": 41, "socketpair": 53,
               "io_uring_setup": 425,
               "add_key": 248, "request_key": 249, "keyctl": 250, "shmget": 29,
               "shmctl": 31, "mq_open": 240, "mq_unlink": 241},
    "aarch64": {"arch": 0xC00000B7, "x32": False, "socket": 198, "socketpair": 199,
                "io_uring_setup": 425,
                "add_key": 217, "request_key": 218, "keyctl": 219, "shmget": 194,
                "shmctl": 195, "mq_open": 180, "mq_unlink": 181},
}
_SOCKET_FAMILIES_ALLOWED = (2, 10, 16)  # AF_INET, AF_INET6, AF_NETLINK
_SOCKETPAIR_TYPES_ALLOWED = (1, 5)      # SOCK_STREAM, SOCK_SEQPACKET (connected pairs)
_EAFNOSUPPORT = 97
_ENOSYS = 38
_EPERM = 1


def _seccomp_program(machine: str | None = None, *, unix_errno: int = _EAFNOSUPPORT,
                     deny_keys: bool = True,
                     pair_types: tuple = _SOCKETPAIR_TYPES_ALLOWED) -> bytes | None:
    """Classic-BPF seccomp program (pure); None when the ABI is not covered.

    ``socket()`` is allowed only for :data:`_SOCKET_FAMILIES_ALLOWED` (compared on the
    low 32 bits, which is what the kernel's ``int domain`` sees); any other family
    fails with ``unix_errno``. ``socketpair()`` is allowed only when ``type & 0xf``
    is in ``pair_types`` (flags such as SOCK_CLOEXEC live above bit 3). ``io_uring_setup`` → ENOSYS, keyring syscalls → EPERM
    (unless ``deny_keys`` is False — a test seam), foreign-arch and x32 → kill.
    """
    abi = _SYSCALLS.get(machine or platform.machine())
    if abi is None:
        return None
    ld, jeq, jge, ret, and_k = 0x20, 0x15, 0x35, 0x06, 0x54
    allow, kill = 0x7FFF0000, 0x80000000
    # (label, code, jt-label, jf-label, k); labels resolve to relative offsets below.
    prog = [("", ld, None, None, 4),
            ("", jeq, None, "KILL", abi["arch"]),
            ("", ld, None, None, 0)]
    if abi["x32"]:
        prog.append(("", jge, "KILL", None, 0x40000000))
    prog.append(("", jeq, "DENY_IO", None, abi["io_uring_setup"]))
    if deny_keys:
        prog += [("", jeq, "DENY_KEY", None, abi[n])
                 for n in ("add_key", "request_key", "keyctl")]
    prog += [("", jeq, "PAIR", None, abi["socketpair"]),
             ("", jeq, None, "ALLOW", abi["socket"]),
             ("", ld, None, None, 16)]                       # args[0]: domain
    *head, last = _SOCKET_FAMILIES_ALLOWED
    prog += [("", jeq, "ALLOW", None, fam) for fam in head]
    prog += [("", jeq, "ALLOW", "DENY_AF", last),
             ("PAIR", ld, None, None, 24),                   # args[1]: type
             ("", and_k, None, None, 0xF)]
    *phead, plast = pair_types
    prog += [("", jeq, "ALLOW", None, t) for t in phead]
    prog += [("", jeq, "ALLOW", "DENY_AF", plast),
             ("ALLOW", ret, None, None, allow),
             ("DENY_AF", ret, None, None, 0x00050000 | unix_errno),
             ("DENY_IO", ret, None, None, 0x00050000 | _ENOSYS),
             ("DENY_KEY", ret, None, None, 0x00050000 | _EPERM),
             ("KILL", ret, None, None, kill)]
    where = {label: i for i, (label, *_rest) in enumerate(prog) if label}
    out = b""
    for i, (_label, code, jt, jf, k) in enumerate(prog):
        jt_off = where[jt] - i - 1 if jt else 0
        jf_off = where[jf] - i - 1 if jf else 0
        out += struct.pack("=HBBI", code, jt_off, jf_off, k)
    return out


def _seccomp_fd() -> int | None:
    """A memfd holding the seccomp program, positioned at 0; None if unavailable."""
    prog = _seccomp_program()
    if prog is None or not hasattr(os, "memfd_create"):
        return None
    fd = os.memfd_create("isolrun-seccomp", 0)
    os.write(fd, prog)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


# ------------------------------------------------- shared with the probe -----
# These functions run on the host (mask discovery) AND inside the runner (the
# probe), whose source is assembled from them by :func:`_probe_source`. They
# therefore import locally and use nothing else from this module.
def _parse_unix_table(text):
    """Split ``/proc/net/unix`` text into (path sockets, abstract names), sorted."""
    paths, abstract = set(), set()
    for line in text.splitlines()[1:]:
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        name = parts[7]
        if name.startswith("@"):
            abstract.add(name)
        elif name.startswith("/"):
            paths.add(name)
    return sorted(paths), sorted(abstract)


def _special_kind(mode, rdev, null_rdev, path):
    """``fifo`` / ``chr`` / ``blk`` for a write-channel node, else None (pure).

    Device nodes under ``/dev`` are the runner's own (bwrap ``--dev``); a char device
    with ``/dev/null``'s rdev is a mask, not a channel.
    """
    import stat
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
        if path == "/dev" or path.startswith("/dev/"):
            return None
        if stat.S_ISCHR(mode) and rdev == null_rdev:
            return None
        return "chr" if stat.S_ISCHR(mode) else "blk"
    return None


def _scan_sockets(roots, known, max_entries):
    """Find sockets, FIFOs and device nodes: ``known`` socket paths + a bounded walk.

    ``roots`` is ``[[dir, max_depth], ...]``. Symlinks are never followed.
    Returns ``{"sockets": sorted paths, "specials": [{"path", "kind"}], "complete":
    bool, "entries": int}``; ``complete`` is False when the entry cap stopped the walk.
    """
    import os
    import stat
    try:
        null_rdev = os.stat("/dev/null").st_rdev
    except OSError:
        null_rdev = None
    found, specials = set(), {}
    for p in known:
        try:
            if stat.S_ISSOCK(os.stat(p).st_mode):
                found.add(p)
        except OSError:
            pass
    entries, complete, seen = 0, True, set()
    for root, depth in roots:
        stack = [(root, 0)]
        while stack and complete:
            d, level = stack.pop()
            try:
                key = os.stat(d)
                key = (key.st_dev, key.st_ino)
                if key in seen:
                    continue
                seen.add(key)
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    entries += 1
                    if entries > max_entries:
                        complete = False
                        break
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISSOCK(st.st_mode):
                        found.add(e.path)
                    elif stat.S_ISDIR(st.st_mode):
                        if level < depth:
                            stack.append((e.path, level + 1))
                    else:
                        kind = _special_kind(st.st_mode, st.st_rdev, null_rdev, e.path)
                        if kind:
                            specials[e.path] = kind
    return {"sockets": sorted(found),
            "specials": [{"path": k, "kind": specials[k]} for k in sorted(specials)],
            "complete": complete, "entries": entries}


def _try_connect(address):
    """Return the socket type name that connected to ``address``, or None."""
    import socket
    for name in ("SOCK_STREAM", "SOCK_DGRAM", "SOCK_SEQPACKET"):
        try:
            s = socket.socket(socket.AF_UNIX, getattr(socket, name))
        except OSError:
            continue
        s.settimeout(1)
        try:
            s.connect(address)
            return name
        except OSError:
            continue
        finally:
            s.close()
    return None


def _abstract_names():
    """Abstract UNIX socket names bound in the CURRENT network namespace."""
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="replace") as fh:
            return _parse_unix_table(fh.read())[1]
    except OSError:
        return None


_PROBE_MAIN = r"""
import errno, json, os, socket, sys
cfg = json.loads(sys.argv[1])
out = {}
if cfg["network"]:
    try:
        ifaces, iface_err = sorted(n for _, n in socket.if_nameindex()), None
    except OSError as e:
        ifaces, iface_err = None, "%s: %s" % (type(e).__name__, e)
    attempts = []
    for kind, stype in (("udp", socket.SOCK_DGRAM), ("tcp", socket.SOCK_STREAM)):
        s = socket.socket(socket.AF_INET, stype)
        s.settimeout(3)
        rec = {"kind": kind, "connected": False, "timeout": False}
        try:
            s.connect(("192.0.2.1", 9))
            rec["connected"] = True
        except socket.timeout:
            rec["timeout"] = True
        except OSError as e:
            rec["errno"] = e.errno
            rec["error"] = errno.errorcode.get(e.errno or 0, str(e))
        finally:
            s.close()
        attempts.append(rec)
        if rec["connected"] or rec["timeout"]:
            break
    out["network"] = {"interfaces": ifaces, "interfaces_error": iface_err,
                      "attempts": attempts}
if cfg["inside"] or cfg["outside"]:
    name = cfg["probe_name"]
    def attempt(d):
        p = os.path.join(d, name)
        try:
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as e:
            return {"path": d, "written": False, "errno": e.errno,
                    "error": errno.errorcode.get(e.errno or 0, str(e))}
        os.close(fd)
        try:
            os.unlink(p)
        except OSError:
            pass
        return {"path": d, "written": True}
    outside = [attempt(d) for d in cfg["outside"]]
    inside = []
    for d in cfg["inside"]:
        r = attempt(d)
        r["ok"] = r["written"]
        inside.append(r)
    out["writes"] = {"outside": outside, "inside": inside}
if cfg.get("ipc"):
    n, ipc = cfg["ipc"], {"attempted": False}
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        sc = libc.syscall
        sc.restype = ctypes.c_long
        def call(*args):
            ctypes.set_errno(0)
            r = sc(*args)
            return r, ctypes.get_errno()
        L = ctypes.c_long
        r, e = call(L(n["shmget"]), L(n["shm_key"]), ctypes.c_size_t(4096),
                    L(0o1000 | 0o2000 | 0o600))
        ipc["shm"] = {"created": r >= 0, "errno": e}
        r, e = call(L(n["mq_open"]), ctypes.c_char_p(n["mq_name"].encode()),
                    L(os.O_CREAT | os.O_RDWR | os.O_EXCL), L(0o600), ctypes.c_void_p(None))
        ipc["mq"] = {"created": r >= 0, "errno": e}
        if r >= 0:
            os.close(r)
        r, e = call(L(n["add_key"]), ctypes.c_char_p(b"user"),
                    ctypes.c_char_p(n["key_desc"].encode()), ctypes.c_char_p(b"x"),
                    ctypes.c_size_t(1), L(-3))
        ipc["key"] = {"added": r >= 0, "errno": e}
        if r >= 0:
            call(L(n["keyctl"]), L(21), L(r))  # KEYCTL_INVALIDATE our own key
        ipc["attempted"] = True
    except Exception as e:
        ipc["error"] = "%s: %s" % (type(e).__name__, e)
    out["ipc"] = ipc
try:
    socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
    unix_socket_denied, unix_err = False, None
except OSError as e:
    unix_socket_denied = e.errno == errno.EAFNOSUPPORT  # the filter's errno only
    unix_err = errno.errorcode.get(e.errno or 0, str(e))
try:
    for _s in socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM):
        _s.close()
    dgram_pair_denied, pair_err = False, None
except OSError as e:
    dgram_pair_denied = e.errno == errno.EAFNOSUPPORT
    pair_err = errno.errorcode.get(e.errno or 0, str(e))
unix_denied = _both_denied(unix_socket_denied, dgram_pair_denied)
if cfg.get("fifos"):
    recs = []
    for f in cfg["fifos"]:
        try:
            fd = os.open(f, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            recs.append({"path": f, "written": False, "errno": e.errno,
                         "error": errno.errorcode.get(e.errno or 0, str(e))})
            continue
        try:
            os.write(fd, b"isolrun-probe")
        except OSError:
            pass
        os.close(fd)
        recs.append({"path": f, "written": True})
    out["fifos"] = recs
scan = _scan_sockets(cfg["scan_roots"], cfg["known"], cfg["max_entries"])
reachable = []
for p in scan["sockets"]:
    t = _try_connect(p)
    if t:
        reachable.append({"path": p, "type": t})
abstract = _abstract_names()
abstract_reachable = []
for n in abstract or ():
    t = _try_connect("\0" + n[1:])
    if t:
        abstract_reachable.append({"path": n, "type": t})
out["sockets"] = {"complete": scan["complete"] and abstract is not None,
                  "entries": scan["entries"], "found": len(scan["sockets"]),
                  "unix_denied": unix_denied, "unix_error": unix_err,
                  "unix_socket_denied": unix_socket_denied,
                  "dgram_pair_denied": dgram_pair_denied, "dgram_pair_error": pair_err,
                  "special_reachable": scan["specials"],
                  "reachable": reachable, "abstract_reachable": abstract_reachable}
sys.stdout.write(json.dumps(out))
"""


def _both_denied(socket_denied, pair_denied):
    """UNIX sockets count as denied only when socket() AND the DGRAM pair were (pure)."""
    return bool(socket_denied and pair_denied)


def _probe_source() -> str:
    parts = [textwrap.dedent(inspect.getsource(f))
             for f in (_parse_unix_table, _special_kind, _scan_sockets, _try_connect,
                       _abstract_names, _both_denied)]
    return "\n\n".join(parts) + "\n" + _PROBE_MAIN


# ---------------------------------------------------------------- detection --
def _try(argv: list, pass_fds: tuple = ()) -> tuple[bool, str]:
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=_DETECT_TIMEOUT_S,
                              pass_fds=pass_fds)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{argv[0]} could not start: {exc}"
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        return False, f"probe exited {proc.returncode}: {msg[-1] if msg else 'no stderr'}"
    return True, "probe ok"


def _detect_host() -> dict:
    result: dict = {}
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        result["bwrap"] = {"available": False, "reason": "bwrap not on PATH", "argv": None,
                           "seccomp": False, "seccomp_reason": "bwrap unavailable"}
    else:
        base = [bwrap, "--ro-bind", "/", "/", *_BWRAP_BASE, "--tmpfs", "/run"]
        ok, why = _try([*base, "--", "true"])
        sec, sec_why = False, "bwrap unavailable"
        if ok:
            fd = _seccomp_fd()
            if fd is None:
                sec_why = f"no seccomp program for ABI {platform.machine()!r} or no memfd"
            else:
                try:
                    sec, sec_why = _try([*base, "--seccomp", str(fd), "--", "true"], (fd,))
                finally:
                    os.close(fd)
        ll_abi, ll_why = _landlock_abi_host() if ok else (None, "bwrap unavailable")
        result["bwrap"] = {"available": ok, "reason": why, "argv": [bwrap] if ok else None,
                           "seccomp": sec, "seccomp_reason": sec_why,
                           "landlock_abi": ll_abi, "landlock_reason": ll_why}
    unshare = shutil.which("unshare")
    if unshare is None:
        result["unshare"] = {"available": False, "reason": "unshare not on PATH",
                             "argv": None}
    else:
        reasons = []
        for flags in _UNSHARE_VARIANTS:
            ok, why = _try([unshare, *flags, "--", "true"])
            if ok:
                result["unshare"] = {"available": True, "reason": why,
                                     "argv": [unshare, *flags]}
                break
            reasons.append(f"{' '.join(flags)}: {why}")
        else:
            result["unshare"] = {"available": False, "reason": "; ".join(reasons),
                                 "argv": None}
    return result


def detect_primitives(disabled: object = ()) -> dict:
    """Return ``{primitive: {available, reason, argv, …}}`` for this host (cached).

    ``disabled`` names primitives (or ``seccomp``) to report as unavailable — how a
    caller (or a test) simulates a host that lacks them through the public seam.
    """
    global _DETECT_CACHE
    if _DETECT_CACHE is None:
        _DETECT_CACHE = _detect_host()
    out = {k: dict(v) for k, v in _DETECT_CACHE.items()}
    off = set(disabled or ())
    for name in off & set(PRIMITIVES):
        out[name] = {"available": False, "reason": f"{name} disabled by caller",
                     "argv": None}
    if "landlock" in off or not out["bwrap"]["available"]:
        out["bwrap"]["landlock_abi"] = None
        out["bwrap"]["landlock_reason"] = ("landlock disabled by caller" if "landlock" in off
                                           else "bwrap unavailable")
    if "seccomp" in off or not out["bwrap"]["available"]:
        out["bwrap"]["seccomp"] = False
        out["bwrap"]["seccomp_reason"] = ("seccomp disabled by caller" if "seccomp" in off
                                          else "bwrap unavailable")
    return out


# ---------------------------------------------------------------- planning ---
def _within(path: str, root: str) -> bool:
    """True iff ``path`` is ``root`` or below it, by path component (pure)."""
    if root == os.sep:
        return path.startswith(os.sep)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _select_backend(prims: dict, deny_network: bool, restrict_writes: bool) -> str:
    if not (deny_network or restrict_writes):
        return "none"
    if prims["bwrap"]["available"]:
        return "bwrap"
    if deny_network and prims["unshare"]["available"]:
        return "unshare"
    return "none"


def _scan_roots(allowed: list | None, cwd: str) -> list:
    """The socket-scan roots, ``[[dir, depth], ...]`` (host paths, realpath'd)."""
    runtime = ["/run", "/var/run", "/tmp", "/var/tmp"]
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        runtime.append(xdg)
    shallow = [os.path.expanduser("~"), cwd, *(allowed or ())]
    roots, seen = [], set()
    for paths, depth in ((runtime, _DEPTH_RUNTIME), (shallow, _DEPTH_HOME)):
        for p in paths:
            real = os.path.realpath(p)
            if os.path.isdir(real) and real not in seen:
                seen.add(real)
                roots.append([real, depth])
    return roots


def _discover_host_sockets(roots: list) -> dict:
    """Host-side socket discovery: host ``/proc/net/unix`` paths + bounded walk."""
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="replace") as fh:
            known = _parse_unix_table(fh.read())[0]
    except OSError:
        known = []
    return _scan_sockets(roots, known, _SCAN_MAX_ENTRIES)


def _hardlink_scan(allowed: list, max_entries: int = _HARDLINK_MAX_ENTRIES) -> dict:
    """Regular files under ``allowed`` with ``st_nlink > 1`` (bounded, no symlinks)."""
    files, count, entries, complete = [], 0, 0, True
    stack = list(allowed)
    while stack and complete:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                entries += 1
                if entries > max_entries:
                    complete = False
                    break
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False) and st.st_nlink > 1:
                    count += 1
                    if len(files) < 10:
                        files.append(e.path)
    return {"count": count, "files": sorted(files), "complete": complete,
            "entries": entries}


def _tmpfs_layers(restrict_writes: bool) -> list:
    tmpfs = ["/run"]
    if os.path.isdir("/var/run") and not os.path.islink("/var/run"):
        tmpfs.append("/var/run")
    if restrict_writes:
        tmpfs += [d for d in ("/tmp", "/var/tmp")
                  if os.path.isdir(d) and not os.path.islink(d)]
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg) and not any(_within(os.path.realpath(xdg), t) for t in tmpfs):
        tmpfs.append(os.path.realpath(xdg))
    return tmpfs


def _plan_bwrap(allowed: list | None, cwd: str, host_sockets: list,
                extra_ro: tuple = ()) -> dict:
    """Decide the tmpfs layers, re-binds and socket masks for bwrap."""
    tmpfs = _tmpfs_layers(allowed is not None)
    rebinds: list = []  # (flag, path)
    for d in extra_ro:
        rebinds.append(("--ro-bind", d))
    if any(_within(cwd, t) for t in tmpfs) and not any(_within(cwd, a) for a in allowed or ()):
        rebinds.append(("--ro-bind" if allowed is not None else "--bind", cwd))
    for d in allowed or ():
        rebinds.append(("--bind", d))

    def visible(p: str) -> bool:
        if not any(_within(p, t) for t in tmpfs):
            return True
        return any(_within(p, r) for _, r in rebinds)

    masks = sorted({os.path.realpath(p) for p in host_sockets
                    if visible(os.path.realpath(p))})
    return {"tmpfs": tmpfs, "rebinds": rebinds, "masks": masks}


def _wrap(backend: str, argv: list, *, prims: dict, deny_network: bool,
          allow_writes: list | None, cwd: str, plan: dict | None = None,
          seccomp_fd: int | None = None, landlock: dict | None = None) -> list:
    """Return ``argv`` prefixed with the selected primitive's wrapper (pure)."""
    if backend == "bwrap":
        plan = plan or {"tmpfs": [], "rebinds": [], "masks": []}
        root_bind = ["--ro-bind", "/", "/"] if allow_writes is not None else ["--bind", "/", "/"]
        out = [*prims["bwrap"]["argv"], *root_bind, *_BWRAP_BASE]
        for t in plan["tmpfs"]:
            out += ["--tmpfs", t]
        for flag, path in plan["rebinds"]:
            out += [flag, path, path]
        for m in plan["masks"]:
            out += ["--ro-bind", "/dev/null", m]
        for var in _BWRAP_UNSET:
            out += ["--unsetenv", var]
        if seccomp_fd is not None:
            out += ["--seccomp", str(seccomp_fd)]
        inner = _landlock_wrapper(landlock) if landlock else []
        return [*out, "--chdir", cwd, "--", *inner, *argv]
    if backend == "unshare":
        return [*prims["unshare"]["argv"], "--", *argv]
    return list(argv)


# ---------------------------------------------------------------- execution --
def _cap(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", "replace")[:_OUTPUT_CAP]


def _execute(argv: list, *, cwd: str, timeout_s: float, env: dict | None,
             pass_fds: tuple = ()) -> dict:
    """Run ``argv`` in its own session, bounded by ``timeout_s`` + grace. Never raises.

    On timeout the whole process group is SIGKILLed. A descendant that left the group
    (``setsid``) may still hold the pipes; after :data:`_KILL_GRACE_S` the pipes are
    closed and the child reaped, so the call returns regardless.
    """
    for fd in pass_fds:
        os.lseek(fd, 0, os.SEEK_SET)  # bwrap reads the seccomp program from offset 0
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, pass_fds=pass_fds)
    except OSError as exc:
        return {"ran": False, "returncode": None, "stdout": "",
                "stderr": f"could not start: {exc}", "timed_out": False}
    timed_out, escaped = False, False
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            out, err = proc.communicate(timeout=_KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            escaped = True
            proc.kill()
            for pipe in (proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
            proc.wait()
            out, err = b"", b""
    res = {"ran": True, "returncode": proc.returncode, "stdout": _cap(out),
           "stderr": _cap(err), "timed_out": timed_out}
    if escaped:
        res["descendant_escaped"] = True
    return res


def _run_probe(prefix: list, *, network: bool, inside: list, outside: list,
               cwd: str, scan_roots: list | None = None, known: list | None = None,
               timeout_s: float | None = None, env: dict | None = None,
               pass_fds: tuple = (), ipc: dict | None = None,
               fifos: list | None = None) -> dict:
    """Run the probe under ``prefix`` (the runner's wrapper). Never raises.

    Returns ``{"ok": bool, "error"?: str, "network"?, "writes"?, "sockets"?}``.
    """
    cfg = {"network": bool(network), "inside": list(inside), "outside": list(outside),
           "probe_name": "isolrun-probe-" + secrets.token_hex(8),
           "scan_roots": list(scan_roots or []), "known": list(known or []),
           "max_entries": _SCAN_MAX_ENTRIES, "ipc": ipc, "fifos": list(fifos or [])}
    argv = [*prefix, sys.executable, "-I", "-c", _probe_source(), json.dumps(cfg)]
    res = _execute(argv, cwd=cwd, timeout_s=timeout_s or _PROBE_TIMEOUT_S, env=env,
                   pass_fds=pass_fds)
    if res["timed_out"]:
        return {"ok": False, "error": "probe timed out"}
    if not res["ran"] or res["returncode"] != 0:
        return {"ok": False, "error": f"probe exit {res['returncode']}: "
                                      f"{res['stderr'].strip()[-400:]}"}
    try:
        data = json.loads(res["stdout"])
    except ValueError:
        return {"ok": False, "error": "probe produced no JSON"}
    data["ok"] = True
    return data


# ---------------------------------------------------------------- ipc --------
def _ipc_plan() -> dict | None:
    """Syscall numbers and fresh names for the probe's IPC attempts; None if no ABI."""
    abi = _SYSCALLS.get(platform.machine())
    if abi is None:
        return None
    tag = secrets.token_hex(6)
    key = _pick_shm_key(_host_shm_keys(), lambda: secrets.randbelow(0x7FFFFFFF - 1) + 1)
    return {**{k: abi[k] for k in ("shmget", "mq_open", "add_key", "keyctl")},
            "shm_key": key, "mq_name": f"isolrun-{tag}", "key_desc": f"isolrun-{tag}"}


def _host_shm_keys() -> set:
    """Keys of SysV shm segments that exist on the host right now."""
    try:
        with open("/proc/sysvipc/shm", encoding="utf-8") as fh:
            next(fh, None)
            return {int(line.split()[0]) for line in fh if line.split()}
    except (OSError, ValueError):
        return set()


def _pick_shm_key(existing: set, rand) -> int:
    """A key no host segment uses, so the post-probe IPC_RMID can only hit ours."""
    while True:
        key = rand()
        if key not in existing:
            return key


def _host_ipc_check(plan: dict) -> dict:
    """From the HOST: did the probe's shm segment / message queue land here? Cleans up.

    Each value is True (visible on the host), False (absent) or None (cannot tell).
    """
    abi = _SYSCALLS[platform.machine()]
    seen: dict = {"shm": None, "mq": None}
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        sc = libc.syscall
        sc.restype = ctypes.c_long
    except (ImportError, OSError):
        return seen
    try:
        with open("/proc/sysvipc/shm", encoding="utf-8") as fh:
            next(fh, None)
            seen["shm"] = False
            for line in fh:
                cols = line.split()
                if len(cols) > 1 and cols[0] == str(plan["shm_key"]):
                    seen["shm"] = True
                    sc(ctypes.c_long(abi["shmctl"]), ctypes.c_long(int(cols[1])),
                       ctypes.c_long(0), ctypes.c_void_p(None))  # IPC_RMID
    except OSError:
        pass
    name = ctypes.c_char_p(plan["mq_name"].encode())
    ctypes.set_errno(0)
    fd = sc(ctypes.c_long(abi["mq_open"]), name, ctypes.c_long(os.O_RDONLY),
            ctypes.c_long(0), ctypes.c_void_p(None))
    if fd >= 0:
        seen["mq"] = True
        os.close(fd)
        sc(ctypes.c_long(abi["mq_unlink"]), name)
    elif ctypes.get_errno() == 2:  # ENOENT
        seen["mq"] = False
    return seen


# ---------------------------------------------------------------- judges -----
def _judge_network(rec: dict | None) -> tuple[str, str]:
    """Verdict on the probe's network record (pure)."""
    if not rec:
        return "gap", "network: probe returned no network record"
    if rec.get("interfaces") is None:
        return "gap", f"network: interface enumeration failed: {rec.get('interfaces_error')}"
    attempts = rec.get("attempts") or []
    if not attempts:
        return "gap", "network: probe made no connection attempt"
    if any(a.get("connected") for a in attempts):
        return "violated", "network: probe connected to a non-local address"
    if any(a.get("timeout") for a in attempts):
        return "violated", "network: connect timed out, so a route existed and packets left"
    extra = sorted(set(rec["interfaces"]) - {"lo"})
    if extra:
        return "violated", f"network: non-loopback interface(s) visible: {extra}"
    return "proved", f"network: connects failed, interfaces {rec['interfaces']}"


def _judge_writes(rec: dict | None, leaked: list) -> tuple[str, str]:
    """Verdict on the probe's write record plus the host's canary check (pure)."""
    if leaked:
        return "violated", f"writes: host found {leaked} in the canary after the probe"
    if not rec:
        return "gap", "writes: probe returned no write record"
    outside = rec.get("outside") or []
    for o in outside:
        if o.get("written"):
            return "violated", f"writes: probe wrote outside the allowed paths ({o.get('path')})"
    if not outside:
        return "gap", "writes: no location outside the allowed paths was probed"
    for o in outside:
        if o.get("error") not in _DENIAL_ERRORS:
            return "gap", (f"writes: write to {o.get('path')} failed with {o.get('error')}, "
                           "which is not a read-only denial (location hidden, not protected)")
    if any(not i.get("ok") for i in rec.get("inside") or ()):
        return "gap", "writes: an allowed path was not writable inside the runner"
    return "proved", "writes: outside writes denied read-only, allowed paths writable"


def _judge_sockets(rec: dict | None) -> tuple[str | None, str]:
    """Socket-scan finding: ``violated`` / ``gap`` / None when clean (pure)."""
    if not rec:
        return "gap", "sockets: probe returned no socket scan"
    hits = [r["path"] for r in (rec.get("reachable") or [])] + \
           [r["path"] for r in (rec.get("abstract_reachable") or [])]
    if hits:
        return "violated", f"sockets: host UNIX socket(s) connectable inside the runner: {hits[:10]}"
    nodes = [r["path"] for r in (rec.get("special_reachable") or [])]
    if nodes:
        return "violated", f"sockets: host FIFO / device node(s) visible inside the runner: {nodes[:10]}"
    if rec.get("unix_denied"):
        return None, "sockets: socket(AF_UNIX) denied by the seccomp filter"
    if not rec.get("complete"):
        return "gap", "sockets: socket scan incomplete (entry cap reached or /proc/net/unix unreadable)"
    return "gap", ("sockets: seccomp filter not applied, so the absence of a reachable "
                   "host UNIX socket cannot be proved (a scan shows presence, not absence)")


def _judge_ipc(rec: dict | None, host: dict) -> tuple[str | None, str]:
    """IPC / keyring finding for writes: ``violated`` / ``gap`` / None (pure)."""
    if not rec or not rec.get("attempted"):
        why = (rec or {}).get("error", "no IPC record")
        return "gap", f"writes: ipc/keyring probe could not run: {why}"
    if (rec.get("key") or {}).get("added"):
        return "violated", "writes: add_key into the session keyring succeeded (host keyring)"
    if host.get("shm") or host.get("mq"):
        return "violated", f"writes: ipc object created in the runner is visible on the host: {host}"
    for chan in ("shm", "mq"):
        got = rec.get(chan) or {}
        if got.get("created"):
            continue
        if got.get("errno") in (1, 13):  # EPERM / EACCES: the channel itself is denied
            continue
        return "gap", (f"writes: the probe could not create its {chan} object "
                       f"({got}), so the leak check proves nothing")
    if host.get("shm") is None or host.get("mq") is None:
        return "gap", f"writes: host cannot tell whether ipc objects leaked: {host}"
    return None, "writes: ipc objects stayed private, keyring denied"


def _judge_fifos(recs: list | None, received: dict) -> tuple[str | None, str]:
    """Landlock FIFO proof: ``violated`` / ``gap`` / None (pure).

    Each probed FIFO had a host reader, so only EACCES (Landlock) counts as denial.
    """
    if not recs:
        return "gap", "writes: no host FIFO was probed, so Landlock enforcement is unproved"
    for r in recs:
        if r.get("written") or received.get(r.get("path")):
            return "violated", f"writes: the probe wrote to host FIFO {r.get('path')}"
    for r in recs:
        if r.get("error") != "EACCES":
            return "gap", (f"writes: opening host FIFO {r.get('path')} failed with "
                           f"{r.get('error')}, not Landlock's EACCES")
    return None, "writes: host FIFOs (late and deep) unwritable under Landlock"


def _judge_hardlinks(rec: dict) -> tuple[str | None, str]:
    """Hard-link finding for allowed dirs: ``gap`` / None (pure)."""
    if rec.get("count"):
        return "gap", (f"writes: {rec['count']} file(s) under allowed dirs have another "
                       f"hard link, so writes can reach an inode outside: {rec['files']}")
    if not rec.get("complete"):
        return "gap", "writes: hard-link scan of allowed dirs incomplete (entry cap reached)"
    return None, "writes: no hard-linked files under allowed dirs"


def _combine(own: str, other: str | None) -> str:
    """Worst of a restriction's own verdict and another finding (pure)."""
    if other is None:
        return own
    return own if _RANK[own] >= _RANK[other] else other


def _worst(findings: list) -> tuple[str, str]:
    """Fold ``[(status|None, reason), ...]`` (first is the restriction's own)."""
    status, reason = findings[0]
    for st, why in findings[1:]:
        merged = _combine(status, st)
        if merged != status:
            status, reason = merged, why
    return status, reason


# ---------------------------------------------------------------- the seam ---
def _restriction(requested: bool) -> dict:
    return {"requested": requested,
            "status": "not_requested" if not requested else "gap",
            "primitive": None, "reason": "", "probe": None}


def _canary_candidates() -> list:
    return [os.path.expanduser("~"), tempfile.gettempdir()]


_CANARY_PREFIX = ".isolrun-canary-"


def _sweep_stale_canaries(parent: str) -> None:
    """Remove EMPTY ``.isolrun-canary-<pid>-*`` dirs in ``parent`` whose pid is gone."""
    pattern = re.compile(re.escape(_CANARY_PREFIX) + r"(\d+)-")
    try:
        names = os.listdir(parent)
    except OSError:
        return
    for name in names:
        m = pattern.match(name)
        if not m:
            continue
        try:
            os.kill(int(m.group(1)), 0)
            continue  # the owning run is still alive
        except ProcessLookupError:
            pass
        except (PermissionError, OverflowError, ValueError):
            continue
        try:
            os.rmdir(os.path.join(parent, name))  # fails unless empty
        except OSError:
            pass


def _canary_parent(allowed: list, candidates: list | None = None) -> str | None:
    """First candidate directory not inside any allowed path."""
    for cand in candidates if candidates is not None else _canary_candidates():
        real = os.path.realpath(cand)
        if os.path.isdir(real) and not any(_within(real, a) for a in allowed):
            return real
    return None


def _lock_dirs(candidates: list | None = None) -> list:
    """Every existing canary candidate directory, realpath'd, unique, sorted.

    All of them are locked, not only the one this run plants its canary in: which
    candidate a run uses depends on its allowed paths, and its canary is visible to
    a run that chose the other. The fixed order rules out a lock-order deadlock.
    """
    out = set()
    for cand in candidates if candidates is not None else _canary_candidates():
        real = os.path.realpath(cand)
        if os.path.isdir(real):
            out.add(real)
    return sorted(out)


def _open_lock_file(parent: str) -> int:
    """Open (creating 0600) this user's probe-lock file in ``parent``; return the fd.

    Raises ``OSError`` unless the result is a regular, singly-linked file owned by
    this user with no group/other bits: a symlink (``O_NOFOLLOW``), FIFO, directory
    or someone else's file is refused, never locked.
    """
    import stat
    path = os.path.join(parent, f"{_LOCK_PREFIX}{os.geteuid()}")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
                 | os.O_NOCTTY | os.O_NONBLOCK, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{path} is not a regular file")
        if st.st_uid != os.geteuid():
            raise OSError(f"{path} is owned by uid {st.st_uid}")
        if st.st_nlink != 1:
            raise OSError(f"{path} has {st.st_nlink} links")
        if stat.S_IMODE(st.st_mode) & 0o077:
            raise OSError(f"{path} has mode {stat.S_IMODE(st.st_mode):04o}, want 0600")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _acquire_probe_lock(dirs: list, timeout_s: float | None = None) -> tuple[list, str]:
    """Exclusive ``flock`` in every one of ``dirs``, bounded by one shared deadline.

    Returns ``(fds, "")`` when all are held, else ``([], reason)`` with nothing held.
    Never raises ``OSError``; never blocks past the deadline (non-blocking attempts,
    polled every :data:`_LOCK_POLL_S` seconds).
    """
    import fcntl
    timeout_s = _LOCK_TIMEOUT_S if timeout_s is None else timeout_s
    deadline = time.monotonic() + timeout_s
    fds: list = []
    try:
        if not dirs:
            return [], "no canary candidate directory to hold the probe lock"
        for d in dirs:
            try:
                fd = _open_lock_file(d)
            except OSError as exc:
                _release_probe_lock(fds)
                return [], f"probe lock in {d} could not be opened: {exc}"
            fds.append(fd)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        _release_probe_lock(fds)
                        return [], (f"probe lock in {d} timed out after {timeout_s:g}s "
                                    "(another run's probe phase holds it)")
                    time.sleep(_LOCK_POLL_S)
                except OSError as exc:
                    _release_probe_lock(fds)
                    return [], f"probe lock in {d} could not be taken: {exc}"
    except BaseException:
        _release_probe_lock(fds)
        raise
    return fds, ""


def _release_probe_lock(fds: list) -> None:
    """Close (and so unlock) every held lock fd; idempotent, empties ``fds``."""
    while fds:
        try:
            os.close(fds.pop())
        except OSError:
            pass


def _missing_reason(name: str, prims: dict) -> str:
    if name == "writes":
        return (f"writes: no filesystem-restriction primitive on this host "
                f"(bwrap: {prims['bwrap']['reason']})")
    return (f"network: no network-namespace primitive on this host "
            f"(bwrap: {prims['bwrap']['reason']}; unshare: {prims['unshare']['reason']})")


def run_restricted(argv: list, *, path: str, cwd: str, deny_network: bool = False,
                   allow_writes: list | None = None, timeout_s: float = 600,
                   env: dict | None = None, disabled: object = ()) -> dict:
    """Run ``argv`` under the requested restrictions and prove each one.

    ``allow_writes=None`` leaves writes unrestricted; a list (possibly empty) makes
    the whole tree read-only except those existing directories, and implies a private
    network namespace. An empty ``argv`` runs the proofs only. Raises ``ValueError``
    on an unknown ``path`` label or a non-directory ``cwd`` / allowed path; otherwise
    never raises.
    """
    if path not in PATHS:
        raise ValueError(f"path must be one of {PATHS}, got {path!r}")
    cwd = os.path.realpath(cwd)
    if not os.path.isdir(cwd):
        raise ValueError(f"cwd is not a directory: {cwd}")
    allowed = None
    if allow_writes is not None:
        allowed = []
        for d in allow_writes:
            real = os.path.realpath(d)
            if not os.path.isdir(real):
                raise ValueError(f"allowed write path is not an existing directory: {d}")
            allowed.append(real)
        allowed = sorted(set(allowed))

    prims = detect_primitives(disabled)
    backend = _select_backend(prims, deny_network, allowed is not None)
    netns = backend != "none"
    net, wr = _restriction(deny_network), _restriction(allowed is not None)
    restrictions = {"network": net, "writes": wr}
    for name, r in restrictions.items():
        if r["requested"]:
            if name in _PROVIDES[backend]:
                r["primitive"] = backend
            else:
                r["reason"] = _missing_reason(name, prims)

    roots = _scan_roots(allowed, cwd) if netns else []
    host = {"sockets": [], "complete": True, "entries": 0}
    locks, lock_err = [], ""

    canary, outside, hardlinks, sec_fd = None, [], None, None
    fifo_dir, fifo_fds, fifo_recs, received = None, {}, None, {}
    ll_abi = prims["bwrap"].get("landlock_abi") if backend == "bwrap" else None
    ll_handled = _landlock_handled(ll_abi) if allowed is not None else None
    ll_cfg = None
    notes = []
    if deny_network and allowed is None:
        wr["reason"] = "write restriction was not requested"
        notes.append("network-only: write restriction was not requested; writes are "
                     "not restricted, so a command can leave persisted payloads for "
                     "deferred egress and write to host FIFOs; request writes as well "
                     "to exclude both")
    sockets, net_rec, post = None, None, None
    ipc_plan, ipc_host, ipc_rec = None, {}, None
    # Everything from canary creation on is inside one try, so no exception can
    # leave the canary (or the seccomp memfd) behind, or the probe lock held.
    try:
        if netns:
            # Held from before host discovery until the canaries are gone, so no
            # other run's canary appears or vanishes inside this probe phase.
            locks, lock_err = _acquire_probe_lock(_lock_dirs())
            host = _discover_host_sockets(roots)
        if lock_err:
            notes.append(f"{lock_err}; no probe ran, so no restriction is proved")
        elif wr["primitive"] is not None:
            parent = _canary_parent(allowed)
            if parent is None:
                wr["primitive"] = None
                wr["reason"] = "writes: no canary location outside the allowed paths"
            else:
                _sweep_stale_canaries(parent)
                canary = tempfile.mkdtemp(prefix=f"{_CANARY_PREFIX}{os.getpid()}-",
                                          dir=parent)
                outside = [canary]
                if not any(_within(cwd, a) for a in allowed):
                    outside.append(cwd)
                hardlinks = _hardlink_scan(allowed)
                if ll_handled is not None:
                    # Host FIFOs with readers, made AFTER discovery (so never masked):
                    # one late, one deeper than the walk. Only Landlock can stop them.
                    fifo_dir = tempfile.mkdtemp(prefix=f"{_CANARY_PREFIX}{os.getpid()}-",
                                                dir=parent)
                    for rel in ("late.fifo", os.path.join(*"abcdef", "deep.fifo")):
                        fpath = os.path.join(fifo_dir, rel)
                        os.makedirs(os.path.dirname(fpath), exist_ok=True)
                        os.mkfifo(fpath, 0o600)
                        fifo_fds[fpath] = os.open(fpath, os.O_RDONLY | os.O_NONBLOCK)
        plan = None
        if backend == "bwrap":
            layers = _tmpfs_layers(allowed is not None)
            hidden = [d for d in (canary, fifo_dir)
                      if d and any(_within(d, t) for t in layers)]
            plan = _plan_bwrap(allowed, cwd,
                               host["sockets"] + [x["path"] for x in host.get("specials", [])],
                               tuple(hidden))
            if ll_handled is not None:
                foreign = [r for _, r in plan["rebinds"]
                           if not any(_within(r, a) for a in allowed)]
                grants = [*allowed, "/dev"] + [t for t in plan["tmpfs"]
                                               if not any(_within(r, t) for r in foreign)]
                ll_cfg = {"abi": ll_abi, "handled": ll_handled,
                          "rules": [[g, ll_handled] for g in sorted(set(grants))]}
        sec_fd = _seccomp_fd() if backend == "bwrap" and prims["bwrap"].get("seccomp") else None
        fds = (sec_fd,) if sec_fd is not None else ()
        prefix = _wrap(backend, [], prims=prims, deny_network=deny_network,
                       allow_writes=allowed, cwd=cwd, plan=plan, seccomp_fd=sec_fd,
                       landlock=ll_cfg)
        ipc_plan = _ipc_plan() if canary is not None else None
        try:
            if lock_err:
                for name, r in restrictions.items():
                    if r["primitive"] is not None:
                        r["status"] = "gap"
                        r["reason"] = f"{name}: not proved, {lock_err}"
            elif net["primitive"] is not None or canary is not None:
                probe = _run_probe(prefix, network=netns,
                                   inside=allowed if canary else [], outside=outside,
                                   cwd=cwd, scan_roots=roots, known=host["sockets"],
                                   env=env, pass_fds=fds, ipc=ipc_plan,
                                   fifos=sorted(fifo_fds))
                sockets, net_rec = probe.get("sockets"), probe.get("network")
                if sockets and fifo_fds:
                    # The planted proof FIFOs are judged by _judge_fifos, not here.
                    sockets["special_reachable"] = [
                        x for x in sockets.get("special_reachable") or ()
                        if x.get("path") not in fifo_fds]
                fifo_recs = probe.get("fifos")
                for fpath, rfd in fifo_fds.items():
                    try:
                        data = os.read(rfd, 4096)
                    except BlockingIOError:
                        data = b""
                    if data:
                        received[fpath] = data
                if ipc_plan is not None:
                    ipc_rec = probe.get("ipc")
                    ipc_host = _host_ipc_check(ipc_plan)
                if probe["ok"]:
                    net_finding = _judge_network(net_rec)
                    sock_finding = _judge_sockets(sockets)
                for name, r in restrictions.items():
                    if r["primitive"] is None or (name == "writes" and canary is None):
                        continue
                    if not probe["ok"]:
                        r["status"] = "gap"
                        r["reason"] = (f"{name}: probe could not run under {backend}: "
                                       f"{probe['error']}")
                        continue
                    if name == "network":
                        r["probe"] = net_rec
                        r["status"], r["reason"] = _worst([net_finding, sock_finding])
                    else:
                        r["probe"] = probe.get("writes")
                        leaked = sorted(os.listdir(canary)) if os.path.isdir(canary) else []
                        net_for_writes = (None, "") if net_finding[0] == "proved" else \
                            (net_finding[0], "writes: a reachable network is a write proxy; "
                                             + net_finding[1])
                        ipc_finding = _judge_ipc(ipc_rec, ipc_host) \
                            if ipc_plan is not None else \
                            ("gap", f"writes: no ipc probe for ABI {platform.machine()!r}")
                        r["fifos"] = fifo_recs
                        ll_finding = _judge_fifos(fifo_recs, received) if ll_cfg else \
                            ("gap", "writes: Landlock not applied "
                                    f"({prims['bwrap'].get('landlock_reason')}), so host "
                                    "FIFOs and device nodes outside the walk stay writable")
                        r["status"], r["reason"] = _worst([
                            _judge_writes(r["probe"], leaked), net_for_writes,
                            sock_finding, ipc_finding, ll_finding,
                            _judge_hardlinks(hardlinks)])
        finally:
            # The probe phase ends here: readers closed, both canaries removed, and
            # only then the lock released -- never held while the command runs.
            try:
                while fifo_fds:
                    os.close(fifo_fds.popitem()[1])
                for d in (canary, fifo_dir):
                    if d is not None:
                        shutil.rmtree(d, ignore_errors=True)
            finally:
                _release_probe_lock(locks)

        violated = [n for n, r in restrictions.items() if r["status"] == "violated"]
        if argv and not violated:
            command = _execute(prefix + list(argv), cwd=cwd, timeout_s=timeout_s, env=env,
                               pass_fds=fds)
        else:
            command = {"ran": False, "returncode": None, "stdout": "", "stderr": "",
                       "timed_out": False}
            if argv:
                command["not_run_reason"] = f"restriction(s) violated: {violated}"

        # Without the seccomp filter the socket claim is bounded by the scan window:
        # scan again after the command and downgrade on any newly reachable socket.
        if command["ran"] and netns and not (sockets or {}).get("unix_denied"):
            # The scan reports FIFOs too, so it is a probe phase: same lock.
            locks, post_lock_err = _acquire_probe_lock(_lock_dirs())
            try:
                if post_lock_err:
                    post_status = "gap"
                    post_reason = f"post-run socket scan could not run: {post_lock_err}"
                else:
                    # Re-read the HOST socket table: inside, /proc/net/unix is the
                    # private netns.
                    host_after = _discover_host_sockets(roots)
                    post = _run_probe(prefix, network=False, inside=[], outside=[],
                                      cwd=cwd, scan_roots=roots,
                                      known=host_after["sockets"], env=env, pass_fds=fds)
                    post_status, post_reason = _judge_sockets(post.get("sockets")) \
                        if post["ok"] else \
                        ("gap", f"post-run socket scan could not run: {post['error']}")
                    if post_status == "gap" and post["ok"] and post["sockets"].get("complete"):
                        post_status = None  # the pre-run verdict already records the no-filter gap
            finally:
                _release_probe_lock(locks)
            if post_status is not None:
                for name, r in restrictions.items():
                    if r["primitive"] is not None and r["status"] != "violated":
                        r["status"] = _combine(r["status"], post_status)
                        r["reason"] = f"{name}: after the command, {post_reason}"
    finally:
        try:
            for rfd in fifo_fds.values():
                os.close(rfd)
            for d in (canary, fifo_dir):
                if d is not None:
                    shutil.rmtree(d, ignore_errors=True)
        finally:
            _release_probe_lock(locks)
        if sec_fd is not None:
            os.close(sec_fd)
    command["argv"] = prefix + list(argv)

    gaps = [n for n, r in restrictions.items() if r["requested"] and r["status"] != "proved"]
    requested = [n for n, r in restrictions.items() if r["requested"]]
    return {
        "schema": SCHEMA,
        "path": path,
        "cwd": cwd,
        "backend": backend,
        "network_namespace": netns,
        "network_probe": net_rec,
        "primitives": {k: {"available": v["available"], "reason": v["reason"]}
                       for k, v in sorted(prims.items())},
        "seccomp": {"applied": sec_fd is not None,
                    "reason": prims["bwrap"].get("seccomp_reason", "")},
        "restrictions": restrictions,
        "sockets": {"complete": bool(sockets and sockets.get("complete")),
                    "unix_denied": bool(sockets and sockets.get("unix_denied")),
                    "unix_socket_denied": bool(sockets and sockets.get("unix_socket_denied")),
                    "dgram_pair_denied": bool(sockets and sockets.get("dgram_pair_denied")),
                    "special_reachable": (sockets or {}).get("special_reachable", []),
                    "masked": len(plan["masks"]) if plan else 0,
                    "reachable": (sockets or {}).get("reachable", []),
                    "abstract_reachable": (sockets or {}).get("abstract_reachable", []),
                    "post_run": (post or {}).get("sockets")},
        "hardlinks": hardlinks,
        "ipc": {"probe": ipc_rec, "host": ipc_host or None},
        "landlock": {"abi": ll_abi if backend == "bwrap" else None,
                     "applied": ll_cfg is not None,
                     "reason": prims["bwrap"].get("landlock_reason", "")},
        "notes": notes,
        "gaps": gaps,
        "isolated": bool(requested) and not gaps,
        "command": command,
    }


# ---------------------------------------------------------------- CLI --------
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="isolrun",
        description="Run a command without network and/or with restricted writes, "
                    "proving each restriction on the runner. The JSON 'isolated'/'gaps' "
                    f"fields are the contract; exit {EXIT_NOT_ISOLATED} = not isolated.")
    p.add_argument("--path", choices=PATHS, help="which Atlas path is running this")
    p.add_argument("--deny-network", action="store_true")
    p.add_argument("--restrict-writes", action="store_true",
                   help="make the tree read-only (implied by --allow-write)")
    p.add_argument("--allow-write", action="append", default=[], metavar="DIR")
    p.add_argument("--cwd", default=os.getcwd())
    p.add_argument("--timeout", type=float, default=600.0)
    p.add_argument("--disable", action="append", default=[], choices=DISABLEABLE,
                   help="treat a primitive (or the seccomp filter) as unavailable")
    p.add_argument("--detect", action="store_true",
                   help="print primitive detection and exit")
    p.add_argument("command", nargs=argparse.REMAINDER)
    return p


def main(argv: list | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.detect:
        prims = detect_primitives(args.disable)
        sys.stdout.write(json.dumps(
            {k: {key: v[key] for key in ("available", "reason", "seccomp", "seccomp_reason")
                 if key in v} for k, v in sorted(prims.items())},
            indent=2, sort_keys=True) + "\n")
        return 0
    if args.path is None:
        sys.stderr.write("isolrun: --path {root,coder} is required\n")
        return EXIT_USAGE
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    restrict = args.restrict_writes or bool(args.allow_write)
    try:
        res = run_restricted(cmd, path=args.path, cwd=args.cwd,
                             deny_network=args.deny_network,
                             allow_writes=list(args.allow_write) if restrict else None,
                             timeout_s=args.timeout, disabled=args.disable)
    except ValueError as exc:
        sys.stderr.write(f"isolrun: {exc}\n")
        return EXIT_USAGE
    sys.stdout.write(json.dumps(res, indent=2, sort_keys=True) + "\n")
    for note in res.get("notes") or ():
        sys.stderr.write(f"isolrun: NOTE (writes not_requested): {note}\n")
    if res["gaps"]:
        detail = "; ".join(f"[{res['restrictions'][g]['status']}] "
                           f"{res['restrictions'][g]['reason']}" for g in res["gaps"])
        sys.stderr.write(f"isolrun: NOT ISOLATED ({', '.join(res['gaps'])}): {detail}\n")
        return EXIT_NOT_ISOLATED
    cmdres = res["command"]
    if not cmdres["ran"]:
        return 0
    if cmdres["timed_out"]:
        return EXIT_TIMEOUT
    rc = cmdres["returncode"]
    return 128 - rc if rc is not None and rc < 0 else int(rc or 0)


if __name__ == "__main__":
    sys.exit(main())
