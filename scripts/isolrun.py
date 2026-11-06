"""Restricted runner — run a command without network and/or with restricted writes,
and PROVE each restriction on the runner that actually ran it (A9, #37).

One public seam: :func:`run_restricted`. Everything else is a helper. The CLI
(:func:`main`) is the same seam for callers that can only reach a shell — the
coder path — while the orchestrator (root path) may import it. The ``path`` label
(``root`` | ``coder``) is recorded in the result so evidence says which path ran.

INVARIANTS

* **A restriction is proved only by observation.** Before the command runs, a probe
  is executed under the IDENTICAL wrapper prefix (same primitive, same flags, same
  cwd, same env) and attempts each forbidden action. ``proved`` means the probe was
  observed to fail at it: for ``network``, a UDP route lookup and a TCP connect to a
  TEST-NET-1 address (192.0.2.1, RFC 5737) both raise ``OSError`` *and* the only
  interface visible is ``lo``; for ``writes``, creating a file in a canary directory
  the HOST just proved writable fails, every allowed directory accepts a create +
  unlink, and the host afterwards still sees the canary empty. Which primitive was
  selected is never itself evidence.
* **A missing primitive is an evidence gap, never a pass.** Each requested
  restriction resolves to exactly one of ``proved`` / ``gap`` (no primitive, or the
  probe could not run — "cannot verify") / ``violated`` (the probe observed the
  forbidden action SUCCEED — "is false"; rule 2.7). ``isolated`` is True only when at
  least one restriction was requested and every requested one is ``proved``; the CLI
  exits :data:`EXIT_GAP` whenever any requested restriction is not proved, even if
  the command itself passed.
* **The command still runs on a gap** (under whatever partial wrapper exists) so the
  caller keeps its result; it is simply never presented as isolated.
* ``proccap`` / ``suiterun`` cgroup caps and timeouts are NOT evidence of network or
  filesystem isolation and are not consulted here. ``lintlens._netns_available``
  probes plain ``unshare -n``, which needs CAP_SYS_ADMIN and fails unprivileged;
  this module uses a user namespace (``unshare --map-current-user --net`` or
  ``--map-root-user``) or ``bwrap``, and proves the result either way.

PRIMITIVES (probed, never installed)

* ``bwrap`` — ``--ro-bind / /`` + ``--bind <allowed> <allowed>`` for writes,
  ``--unshare-net`` for network, plus ``--dev``/``--proc``/``--unshare-pid``/
  ``--die-with-parent``/``--new-session``. Provides both restrictions.
* ``unshare`` — user + network namespace. Provides ``network`` only; ``writes`` then
  records a gap naming the missing filesystem primitive.

PROOF BOUNDARY (rule 1.3) — what a ``proved`` does NOT establish:

* A network namespace does not stop ``connect()`` on a filesystem UNIX socket that is
  visible in the bind-mounted tree (e.g. a container-engine or D-Bus socket); the
  read-only bind does not stop that either. ``network: proved`` means no IP route
  and no non-loopback interface, nothing more.
* The write probe samples one canary location outside the allowed set; the
  restriction is by construction (whole tree read-only), the probe shows that
  construction held on this host at this moment. ``/dev`` (bwrap ``--dev``) and
  ``/proc`` are runner-private and not part of the claim.
* Proof is per invocation, per host. A different host or kernel must be proved again.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

SCHEMA = "isolrun/1"
PATHS = ("root", "coder")
PRIMITIVES = ("bwrap", "unshare")
EXIT_GAP = 3
EXIT_USAGE = 2
EXIT_TIMEOUT = 124

_PROVIDES = {"bwrap": ("network", "writes"), "unshare": ("network",), "none": ()}
_OUTPUT_CAP = 512_000
_PROBE_TIMEOUT_S = 30
_DETECT_TIMEOUT_S = 15

_BWRAP_BASE = ("--dev", "/dev", "--proc", "/proc", "--unshare-pid",
               "--die-with-parent", "--new-session")
_UNSHARE_VARIANTS = (("--map-current-user", "--net"), ("--map-root-user", "--net"))

# The probe runs as ``python -I -c _PROBE_SRC <json-config>`` under the wrapper.
_PROBE_SRC = r"""
import errno, json, os, socket, sys
cfg = json.loads(sys.argv[1])
out = {}
if cfg["network"]:
    try:
        ifaces = sorted(n for _, n in socket.if_nameindex())
    except OSError:
        ifaces = []
    attempts, connected = [], False
    for kind, stype in (("udp", socket.SOCK_DGRAM), ("tcp", socket.SOCK_STREAM)):
        s = socket.socket(socket.AF_INET, stype)
        s.settimeout(3)
        try:
            s.connect(("192.0.2.1", 9))
            attempts.append({"kind": kind, "connected": True})
            connected = True
        except socket.timeout:
            attempts.append({"kind": kind, "connected": False, "error": "timeout"})
            connected = True  # a timeout means a route existed and packets left
        except OSError as e:
            attempts.append({"kind": kind, "connected": False, "errno": e.errno,
                             "error": errno.errorcode.get(e.errno or 0, str(e))})
        finally:
            s.close()
        if connected:
            break
    out["network"] = {"interfaces": ifaces, "attempts": attempts,
                      "denied": (not connected) and set(ifaces) <= {"lo"}}
if cfg["writes"]:
    name = "isolrun-probe-%d" % os.getpid()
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
sys.stdout.write(json.dumps(out))
"""

_DETECT_CACHE: dict | None = None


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
        ok, why = _try([bwrap, "--ro-bind", "/", "/", *_BWRAP_BASE,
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


def _reset_cache() -> None:
    """Test hook: forget the cached host detection."""
    global _DETECT_CACHE
    _DETECT_CACHE = None


# ---------------------------------------------------------------- wrapping ---
def _select_backend(prims: dict, deny_network: bool, restrict_writes: bool) -> str:
    if not (deny_network or restrict_writes):
        return "none"
    if prims["bwrap"]["available"]:
        return "bwrap"
    if deny_network and prims["unshare"]["available"]:
        return "unshare"
    return "none"


def _wrap(backend: str, argv: list, *, prims: dict, deny_network: bool,
          allow_writes: list | None, cwd: str) -> list:
    """Return ``argv`` prefixed with the selected primitive's wrapper (pure)."""
    if backend == "bwrap":
        root_bind = ["--ro-bind", "/", "/"] if allow_writes is not None else ["--bind", "/", "/"]
        binds: list = []
        for d in allow_writes or ():
            binds += ["--bind", d, d]
        net = ["--unshare-net"] if deny_network else []
        return [*prims["bwrap"]["argv"], *root_bind, *_BWRAP_BASE, *net, *binds,
                "--chdir", cwd, "--", *argv]
    if backend == "unshare":
        return [*prims["unshare"]["argv"], "--", *argv]
    return list(argv)


def _cap(data: bytes | None) -> str:
    text = (data or b"").decode("utf-8", "replace")
    return text[:_OUTPUT_CAP]


def _execute(argv: list, *, cwd: str, timeout_s: float, env: dict | None) -> dict:
    """Run ``argv`` in its own session; kill the whole group on timeout. Never raises."""
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as exc:
        return {"ran": False, "returncode": None, "stdout": "",
                "stderr": f"could not start: {exc}", "timed_out": False}
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        out, err = proc.communicate()
    return {"ran": True, "returncode": proc.returncode, "stdout": _cap(out),
            "stderr": _cap(err), "timed_out": timed_out}


def _run_probe(prefix: list, *, network: bool, inside: list, outside: list,
               cwd: str, timeout_s: float = _PROBE_TIMEOUT_S,
               env: dict | None = None) -> dict:
    """Run the probe under ``prefix`` (the runner's wrapper). Never raises.

    Returns ``{"ok": bool, "error"?: str, "network"?: {...}, "writes"?: {...}}``.
    """
    cfg = {"network": bool(network), "writes": bool(inside or outside),
           "inside": list(inside), "outside": list(outside)}
    argv = [*prefix, sys.executable, "-I", "-c", _PROBE_SRC, json.dumps(cfg)]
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


# ---------------------------------------------------------------- verdicts ---
def _restriction(requested: bool) -> dict:
    return {"requested": requested,
            "status": "not_requested" if not requested else "gap",
            "primitive": None, "reason": "", "probe": None}


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _canary_parent(allowed: list) -> str | None:
    for cand in (tempfile.gettempdir(), os.path.expanduser("~")):
        real = os.path.realpath(cand)
        if os.path.isdir(real) and not any(_within(real, a) for a in allowed):
            return real
    return None


def _missing_reason(name: str, backend: str, prims: dict) -> str:
    if name == "writes":
        return (f"writes: no filesystem-restriction primitive on this host "
                f"(bwrap: {prims['bwrap']['reason']})")
    return (f"network: no network-namespace primitive on this host "
            f"(bwrap: {prims['bwrap']['reason']}; unshare: {prims['unshare']['reason']})")


def _judge_network(r: dict, probe: dict, backend: str) -> None:
    r["probe"] = probe.get("network")
    if not probe["ok"] or r["probe"] is None:
        r["status"], r["reason"] = "gap", f"network: probe could not run under {backend}: {probe.get('error')}"
    elif r["probe"]["denied"]:
        r["status"], r["reason"] = "proved", f"network: connect failed under {backend}; interfaces {r['probe']['interfaces']}"
    else:
        r["status"], r["reason"] = "violated", f"network: probe reached a route under {backend}"


def _judge_writes(r: dict, probe: dict, backend: str, canary: str) -> None:
    r["probe"] = probe.get("writes")
    leaked = sorted(os.listdir(canary)) if os.path.isdir(canary) else []
    if not probe["ok"] or r["probe"] is None:
        r["status"], r["reason"] = "gap", f"writes: probe could not run under {backend}: {probe.get('error')}"
    elif leaked or not all(o["denied"] for o in r["probe"]["outside"]):
        r["status"], r["reason"] = "violated", f"writes: probe wrote outside the allowed paths under {backend}"
    elif not all(i["ok"] for i in r["probe"]["inside"]):
        r["status"], r["reason"] = "gap", f"writes: an allowed path was not writable under {backend}"
    else:
        r["status"], r["reason"] = "proved", f"writes: outside write denied, allowed paths writable under {backend}"


# ---------------------------------------------------------------- the seam ---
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
    net = _restriction(deny_network)
    wr = _restriction(allowed is not None)
    restrictions = {"network": net, "writes": wr}

    for name, r in restrictions.items():
        if r["requested"]:
            if name in _PROVIDES[backend]:
                r["primitive"] = backend
            else:
                r["reason"] = _missing_reason(name, backend, prims)

    prefix = _wrap(backend, [], prims=prims, deny_network=deny_network,
                   allow_writes=allowed, cwd=cwd)
    probe_net = net["primitive"] is not None
    canary = None
    if wr["primitive"] is not None:
        parent = _canary_parent(allowed)
        if parent is None:
            wr["primitive"] = None
            wr["reason"] = "writes: no canary location outside the allowed paths"
        else:
            canary = tempfile.mkdtemp(prefix="isolrun-canary-", dir=parent)
    try:
        if probe_net or canary is not None:
            probe = _run_probe(prefix, network=probe_net,
                               inside=allowed if canary else [],
                               outside=[canary] if canary else [],
                               cwd=cwd, env=env)
            if probe_net:
                _judge_network(net, probe, backend)
            if canary is not None:
                _judge_writes(wr, probe, backend, canary)
    finally:
        if canary is not None:
            shutil.rmtree(canary, ignore_errors=True)

    if argv:
        command = _execute(prefix + list(argv), cwd=cwd, timeout_s=timeout_s, env=env)
    else:
        command = {"ran": False, "returncode": None, "stdout": "", "stderr": "",
                   "timed_out": False}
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
        "gaps": gaps,
        "isolated": bool(requested) and not gaps,
        "command": command,
    }


# ---------------------------------------------------------------- CLI --------
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="isolrun",
        description="Run a command without network and/or with restricted writes, "
                    "proving each restriction on the runner (exit 3 = evidence gap).")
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
        detail = "; ".join(res["restrictions"][g]["reason"] for g in res["gaps"])
        sys.stderr.write(f"isolrun: EVIDENCE GAP ({', '.join(res['gaps'])}) — "
                         f"result is NOT isolated: {detail}\n")
        return EXIT_GAP
    cmdres = res["command"]
    if not cmdres["ran"]:
        return 0
    if cmdres["timed_out"]:
        return EXIT_TIMEOUT
    rc = cmdres["returncode"]
    return 128 - rc if rc is not None and rc < 0 else int(rc or 0)


if __name__ == "__main__":
    sys.exit(main())
