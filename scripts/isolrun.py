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
  is executed under the IDENTICAL wrapper prefix (same primitive, same flags, same
  cwd, same env) and attempts every forbidden action; the pure judges
  (:func:`_judge_network`, :func:`_judge_writes`, :func:`_judge_sockets`) turn what it
  observed into a verdict. Which primitive was selected is never itself evidence.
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
  the command is NOT run** — a runner observed to leak does not get untrusted code.
* ``proccap`` / ``suiterun`` cgroup caps and timeouts are NOT evidence of network or
  filesystem isolation and are not consulted. ``lintlens._netns_available`` probes
  plain ``unshare -n``, which needs CAP_SYS_ADMIN and fails unprivileged.

ENFORCEMENT (primitives are probed, never installed)

* ``bwrap`` provides both restrictions. Root bind (``--ro-bind / /`` when writes are
  restricted, else ``--bind``), private ``--dev``/``--proc``, ``--unshare-pid``,
  ``--die-with-parent``, ``--new-session``, ``--unshare-net`` when network is denied.
  Host daemon sockets are a bypass of BOTH restrictions (a read-only bind does not
  stop ``connect()``; e.g. ``systemd-run --user`` over the session bus runs a process
  on the host, outside every namespace), so the wrapper hides them: empty tmpfs over
  ``/run`` (and a real-directory ``/var/run``) and over ``$XDG_RUNTIME_DIR``; over
  ``/tmp`` and ``/var/tmp`` too when writes are restricted; every remaining host
  socket it can find (``/proc/net/unix`` of the host network namespace plus a bounded
  walk of the scan roots) is covered by a ``/dev/null`` bind; the bus / runtime
  environment variables are unset. Allowed write dirs (and the cwd, read-only, if a
  tmpfs hid it) are bound AFTER the tmpfs layers so they stay visible.
* ``unshare`` (user + network namespace) provides ``network`` only and cannot hide
  sockets; ``writes`` then records a gap naming the missing primitive, and any socket
  the probe reaches makes ``network`` violated.

WHAT A ``proved`` COVERS (and, rule 1.3, what it does not)

* ``network: proved`` — inside the runner the only interface is ``lo``, a UDP route
  lookup and a TCP connect to TEST-NET-1 (192.0.2.1) both fail without timing out,
  and the socket scan below completed and reached nothing.
* ``writes: proved`` — inside the runner a create in a canary directory the HOST just
  proved writable (outside the allowed set) fails, every allowed directory accepts a
  create + unlink, the host afterwards still sees the canary empty, and the socket
  scan completed and reached nothing. Writes into the runner-private tmpfs layers
  (``/tmp``, ``/var/tmp``, ``/run``, ``/dev``) are allowed and do not persist; they
  are not writes to the host.
* The socket scan tries ``connect()`` on every socket inode found under ``/run``,
  ``/var/run``, ``/tmp``, ``/var/tmp`` and ``$XDG_RUNTIME_DIR`` (depth
  :data:`_DEPTH_RUNTIME`), the home directory, cwd and allowed dirs (depth
  :data:`_DEPTH_HOME`), every path socket the host's ``/proc/net/unix`` lists, and
  every abstract socket visible in the runner's network namespace; more than
  :data:`_SCAN_MAX_ENTRIES` entries makes the scan incomplete, which is a gap.
* NOT covered: a socket bound inside ANOTHER network namespace (so absent from the
  host ``/proc/net/unix``) that sits outside the scan roots or below the depth bound;
  a socket created after the scan; an abstract name containing NUL bytes (rendered
  ambiguously by ``/proc/net/unix``); file descriptors a caller passes in ``env`` or
  via its own wrapper. The write probe samples one canary location — the read-only
  root bind is the construction, the probe shows it held. Proof is per invocation and
  per host; another host or kernel must be proved again.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import pathlib
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

SCHEMA = "isolrun/2"
PATHS = ("root", "coder")
PRIMITIVES = ("bwrap", "unshare")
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

_BWRAP_BASE = ("--dev", "/dev", "--proc", "/proc", "--unshare-pid",
               "--die-with-parent", "--new-session")
_BWRAP_UNSET = ("DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS", "XDG_RUNTIME_DIR")
_UNSHARE_VARIANTS = (("--map-current-user", "--net"), ("--map-root-user", "--net"))
_RANK = {"proved": 0, "gap": 1, "violated": 2}

_DETECT_CACHE: dict | None = None


# ------------------------------------------------- shared with the probe -----
# These three functions run on the host (mask discovery) AND inside the runner
# (the probe), whose source is assembled from them by :func:`_probe_source`. They
# therefore import locally and use nothing else from this module.
def _scan_sockets(roots, known, max_entries):
    """Find socket inodes: ``known`` paths plus a bounded walk of ``roots``.

    ``roots`` is ``[[dir, max_depth], ...]``. Symlinks are never followed.
    Returns ``{"sockets": sorted paths, "complete": bool, "entries": int}``;
    ``complete`` is False when the entry cap stopped the walk.
    """
    import os
    import stat
    found = set()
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
                    elif stat.S_ISDIR(st.st_mode) and level < depth:
                        stack.append((e.path, level + 1))
    return {"sockets": sorted(found), "complete": complete, "entries": entries}


def _try_connect(address):
    """Return the socket type name that connected to ``address``, or None."""
    import socket
    for name in ("SOCK_STREAM", "SOCK_DGRAM", "SOCK_SEQPACKET"):
        s = socket.socket(socket.AF_UNIX, getattr(socket, name))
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
    names = set()
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="replace") as fh:
            next(fh, None)
            for line in fh:
                parts = line.split()
                if len(parts) > 7 and parts[7].startswith("@"):
                    names.add(parts[7])
    except OSError:
        return None
    return sorted(names)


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
    outside = []
    for d in cfg["outside"]:
        r = attempt(d)
        r["denied"] = not r["written"]
        outside.append(r)
    inside = []
    for d in cfg["inside"]:
        r = attempt(d)
        r["ok"] = r["written"]
        inside.append(r)
    out["writes"] = {"outside": outside, "inside": inside}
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
                  "reachable": reachable, "abstract_reachable": abstract_reachable}
sys.stdout.write(json.dumps(out))
"""


def _probe_source() -> str:
    parts = [textwrap.dedent(inspect.getsource(f))
             for f in (_scan_sockets, _try_connect, _abstract_names)]
    return "\n\n".join(parts) + "\n" + _PROBE_MAIN


# ---------------------------------------------------------------- detection --
def _try(argv: list) -> tuple[bool, str]:
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=_DETECT_TIMEOUT_S)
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
        result["bwrap"] = {"available": False, "reason": "bwrap not on PATH", "argv": None}
    else:
        ok, why = _try([bwrap, "--ro-bind", "/", "/", *_BWRAP_BASE, "--tmpfs", "/run",
                        "--unshare-net", "--", "true"])
        result["bwrap"] = {"available": ok, "reason": why, "argv": [bwrap] if ok else None}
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
    """Return ``{primitive: {available, reason, argv}}`` for this host (probe cached).

    ``disabled`` names primitives to report as unavailable — how a caller (or a
    test) simulates a host that lacks them through the public seam.
    """
    global _DETECT_CACHE
    if _DETECT_CACHE is None:
        _DETECT_CACHE = _detect_host()
    out = {k: dict(v) for k, v in _DETECT_CACHE.items()}
    for name in set(disabled or ()):
        if name in out:
            out[name] = {"available": False, "reason": f"{name} disabled by caller",
                         "argv": None}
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
    known = []
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="replace") as fh:
            next(fh, None)
            for line in fh:
                parts = line.split()
                if len(parts) > 7 and parts[7].startswith("/"):
                    known.append(parts[7])
    except OSError:
        pass
    return _scan_sockets(roots, sorted(set(known)), _SCAN_MAX_ENTRIES)


def _plan_bwrap(allowed: list | None, cwd: str, deny_network: bool,
                host_sockets: list) -> dict:
    """Decide the tmpfs layers, re-binds and socket masks for bwrap (pure-ish)."""
    tmpfs = ["/run"]
    if os.path.isdir("/var/run") and not os.path.islink("/var/run"):
        tmpfs.append("/var/run")
    if allowed is not None:
        tmpfs += [d for d in ("/tmp", "/var/tmp")
                  if os.path.isdir(d) and not os.path.islink(d)]
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg) and not any(_within(os.path.realpath(xdg), t) for t in tmpfs):
        tmpfs.append(os.path.realpath(xdg))
    rebinds: list = []  # (flag, path)
    if not deny_network and os.path.isdir("/run/systemd/resolve"):
        rebinds.append(("--ro-bind", "/run/systemd/resolve"))  # DNS stub config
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
          allow_writes: list | None, cwd: str, plan: dict | None = None) -> list:
    """Return ``argv`` prefixed with the selected primitive's wrapper (pure)."""
    if backend == "bwrap":
        plan = plan or {"tmpfs": [], "rebinds": [], "masks": []}
        root_bind = ["--ro-bind", "/", "/"] if allow_writes is not None else ["--bind", "/", "/"]
        out = [*prims["bwrap"]["argv"], *root_bind, *_BWRAP_BASE]
        if deny_network:
            out.append("--unshare-net")
        for t in plan["tmpfs"]:
            out += ["--tmpfs", t]
        for flag, path in plan["rebinds"]:
            out += [flag, path, path]
        for m in plan["masks"]:
            out += ["--ro-bind", "/dev/null", m]
        for var in _BWRAP_UNSET:
            out += ["--unsetenv", var]
        return [*out, "--chdir", cwd, "--", *argv]
    if backend == "unshare":
        return [*prims["unshare"]["argv"], "--", *argv]
    return list(argv)


# ---------------------------------------------------------------- execution --
def _cap(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", "replace")[:_OUTPUT_CAP]


def _execute(argv: list, *, cwd: str, timeout_s: float, env: dict | None) -> dict:
    """Run ``argv`` in its own session, bounded by ``timeout_s`` + grace. Never raises.

    On timeout the whole process group is SIGKILLed. A descendant that left the group
    (``setsid``) may still hold the pipes; after :data:`_KILL_GRACE_S` the pipes are
    closed and the child reaped, so the call returns regardless.
    """
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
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
               timeout_s: float = _PROBE_TIMEOUT_S, env: dict | None = None) -> dict:
    """Run the probe under ``prefix`` (the runner's wrapper). Never raises.

    Returns ``{"ok": bool, "error"?: str, "network"?, "writes"?, "sockets"?}``.
    """
    cfg = {"network": bool(network), "inside": list(inside), "outside": list(outside),
           "probe_name": "isolrun-probe-" + secrets.token_hex(8),
           "scan_roots": list(scan_roots or []), "known": list(known or []),
           "max_entries": _SCAN_MAX_ENTRIES}
    argv = [*prefix, sys.executable, "-I", "-c", _probe_source(), json.dumps(cfg)]
    res = _execute(argv, cwd=cwd, timeout_s=timeout_s, env=env)
    if not res["ran"] or res["timed_out"] or res["returncode"] != 0:
        why = "timed out" if res["timed_out"] else f"exit {res['returncode']}"
        return {"ok": False, "error": f"probe {why}: {res['stderr'].strip()[-400:]}"}
    try:
        data = json.loads(res["stdout"])
    except ValueError:
        return {"ok": False, "error": "probe produced no JSON"}
    data["ok"] = True
    return data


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
    if any(not o.get("denied") for o in rec.get("outside") or ()):
        return "violated", "writes: probe wrote outside the allowed paths"
    if not rec.get("outside"):
        return "gap", "writes: no location outside the allowed paths was probed"
    if any(not i.get("ok") for i in rec.get("inside") or ()):
        return "gap", "writes: an allowed path was not writable inside the runner"
    return "proved", "writes: outside write denied, allowed paths writable"


def _judge_sockets(rec: dict | None) -> tuple[str | None, str]:
    """Socket-scan finding: ``violated`` / ``gap`` / None when clean (pure)."""
    if not rec:
        return "gap", "sockets: probe returned no socket scan"
    hits = [r["path"] for r in (rec.get("reachable") or [])] + \
           [r["path"] for r in (rec.get("abstract_reachable") or [])]
    if hits:
        return "violated", f"sockets: host UNIX socket(s) connectable inside the runner: {hits[:10]}"
    if not rec.get("complete"):
        return "gap", "sockets: socket scan incomplete (entry cap reached or /proc/net/unix unreadable)"
    return None, "sockets: none reachable"


def _combine(own: str, sockets: str | None) -> str:
    """Worst of the restriction's own verdict and the socket finding (pure)."""
    if sockets is None:
        return own
    return own if _RANK[own] >= _RANK[sockets] else sockets


# ---------------------------------------------------------------- the seam ---
def _restriction(requested: bool) -> dict:
    return {"requested": requested,
            "status": "not_requested" if not requested else "gap",
            "primitive": None, "reason": "", "probe": None}


def _canary_parent(allowed: list, candidates: list | None = None) -> str | None:
    """First candidate directory not inside any allowed path (home, then tmp)."""
    if candidates is None:
        candidates = [os.path.expanduser("~"), tempfile.gettempdir()]
    for cand in candidates:
        real = os.path.realpath(cand)
        if os.path.isdir(real) and not any(_within(real, a) for a in allowed):
            return real
    return None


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
    the whole tree read-only except those existing directories. An empty ``argv``
    runs the proofs only. Raises ``ValueError`` on an unknown ``path`` label or a
    non-directory ``cwd`` / allowed path; otherwise never raises.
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
    net, wr = _restriction(deny_network), _restriction(allowed is not None)
    restrictions = {"network": net, "writes": wr}
    for name, r in restrictions.items():
        if r["requested"]:
            if name in _PROVIDES[backend]:
                r["primitive"] = backend
            else:
                r["reason"] = _missing_reason(name, prims)

    roots = _scan_roots(allowed, cwd) if backend != "none" else []
    host = _discover_host_sockets(roots) if backend != "none" else \
        {"sockets": [], "complete": True, "entries": 0}
    plan = _plan_bwrap(allowed, cwd, deny_network, host["sockets"]) \
        if backend == "bwrap" else None
    prefix = _wrap(backend, [], prims=prims, deny_network=deny_network,
                   allow_writes=allowed, cwd=cwd, plan=plan)

    canary = None
    if wr["primitive"] is not None:
        parent = _canary_parent(allowed)
        if parent is None:
            wr["primitive"] = None
            wr["reason"] = "writes: no canary location outside the allowed paths"
        else:
            canary = tempfile.mkdtemp(prefix=".isolrun-canary-", dir=parent)
    sockets = None
    try:
        if net["primitive"] is not None or canary is not None:
            probe = _run_probe(prefix, network=net["primitive"] is not None,
                               inside=allowed if canary else [],
                               outside=[canary] if canary else [],
                               cwd=cwd, scan_roots=roots, known=host["sockets"],
                               env=env)
            sockets = probe.get("sockets")
            sock_status, sock_reason = _judge_sockets(sockets) if probe["ok"] else (None, "")
            for name, r in restrictions.items():
                if r["primitive"] is None or (name == "writes" and canary is None):
                    continue
                if not probe["ok"]:
                    r["status"] = "gap"
                    r["reason"] = f"{name}: probe could not run under {backend}: {probe['error']}"
                    continue
                if name == "network":
                    r["probe"] = probe.get("network")
                    own, reason = _judge_network(r["probe"])
                else:
                    r["probe"] = probe.get("writes")
                    leaked = sorted(os.listdir(canary)) if os.path.isdir(canary) else []
                    own, reason = _judge_writes(r["probe"], leaked)
                r["status"] = _combine(own, sock_status)
                r["reason"] = reason if r["status"] == own else f"{name}: {sock_reason}"
    finally:
        if canary is not None:
            shutil.rmtree(canary, ignore_errors=True)

    violated = [n for n, r in restrictions.items() if r["status"] == "violated"]
    if argv and not violated:
        command = _execute(prefix + list(argv), cwd=cwd, timeout_s=timeout_s, env=env)
    else:
        command = {"ran": False, "returncode": None, "stdout": "", "stderr": "",
                   "timed_out": False}
        if argv:
            command["not_run_reason"] = f"restriction(s) violated: {violated}"
    command["argv"] = prefix + list(argv)

    gaps = [n for n, r in restrictions.items() if r["requested"] and r["status"] != "proved"]
    requested = [n for n, r in restrictions.items() if r["requested"]]
    return {
        "schema": SCHEMA,
        "path": path,
        "cwd": cwd,
        "backend": backend,
        "primitives": {k: {"available": v["available"], "reason": v["reason"]}
                       for k, v in sorted(prims.items())},
        "restrictions": restrictions,
        "sockets": {"complete": bool(sockets and sockets.get("complete")),
                    "masked": len(plan["masks"]) if plan else 0,
                    "reachable": (sockets or {}).get("reachable", []),
                    "abstract_reachable": (sockets or {}).get("abstract_reachable", [])},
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
    p.add_argument("--disable", action="append", default=[], choices=PRIMITIVES,
                   help="treat a primitive as unavailable")
    p.add_argument("--detect", action="store_true",
                   help="print primitive detection and exit")
    p.add_argument("command", nargs=argparse.REMAINDER)
    return p


def main(argv: list | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.detect:
        prims = detect_primitives(args.disable)
        sys.stdout.write(json.dumps(
            {k: {"available": v["available"], "reason": v["reason"]}
             for k, v in sorted(prims.items())}, indent=2, sort_keys=True) + "\n")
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
