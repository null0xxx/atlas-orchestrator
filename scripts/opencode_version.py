"""OpenCode host version floor: the atlas INIT refuses a host older than the recorded minimum (#62).

WHY THIS EXISTS. The OpenCode role files use the v2 permission names (``shell``,
``subagent``; see ``scripts/opencode_roles.py``). On a host that predates the
rename those keys name no tool. The read-only roles still fail closed there,
because their maps open with ``"*": deny``. ``elite-coder`` carries no catch-all,
so its ``subagent: deny`` denies nothing on such a host: v1's ``task`` tool falls
through to the host's default allow, and the one writable role can dispatch
subagents, which its role text says it cannot. The minimum version was recorded
in ``references/host-support.json`` and compared with nothing. This module is the
comparison.

WHERE IT RUNS. The OpenCode atlas INIT block runs
``python3 -I "$ATLAS_PLUGIN_ROOT/scripts/opencode_version.py"`` once the plugin
root has been read from the install receipt, and before it exports that root. A
refusal leaves the run without a plugin root, which is the state the INIT already
aborts on. ``atlas-weave`` and ``atlas-resume`` run the same INIT block.

INVARIANTS.

* Fail closed. The run is refused when the host is older than the minimum, and
  equally when the answer cannot be established: no ``opencode`` on ``PATH``, a
  binary that fails, hangs or prints no ``X.Y.Z`` version, a claim file that is
  missing or malformed, or no minimum recorded for OpenCode. Each prints one
  ``ATLAS-PRECONDITION-FAILED:`` line on stderr and exits 2.
* The minimum has one source: ``minimum_versions.opencode`` in the claim file,
  read through :func:`scripts.hostevidence.load_claims` (the same shape check the
  release gate applies). It is read BEFORE the host is asked, so a tree without a
  minimum never runs the binary.
* Versions compare as numbers (``2.10.0`` is newer than ``2.9.0``). A pre-release
  of the minimum itself (``2.2.5-rc.1`` against ``2.2.5``) is older than it; a
  pre-release of a later version is accepted.
* The binary is the ``opencode`` found on ``PATH`` and must resolve to an absolute
  path: a relative ``PATH`` entry resolves inside the working directory, which
  during a run is the repository under review. It is started in an empty
  temporary directory for the same reason (OpenCode reads project configuration
  from the directory it starts in), with ``--version`` as its only argument.

PROOF BOUNDARY. This reads what the ``opencode`` on ``PATH`` reports. That is the
host the session runs when OpenCode was started from ``PATH``; it is not read from
the running process, so a session started from a different binary than the one on
``PATH`` is judged by the one on ``PATH``. The output shapes accepted are the one
measured on 2.2.5 (``opencode v2.2.5``, the acceptance record under
``references/host-evidence/acceptance``) and a bare ``X.Y.Z``. Nothing here runs
OpenCode in the tests: they put a stub on ``PATH``. The check is a step of the
INIT block the orchestrating model executes, like the plugin-root check beside
it; it stops an atlas run, not a role file dispatched by hand outside one.

Stdlib only. CLI: ``python3 -I scripts/opencode_version.py [--root DIR]``; exit 0
the host meets the minimum, 2 it does not or that cannot be established.
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import hostevidence  # noqa: E402  (path shim precedes this import)

HOST = "opencode"
BINARY = "opencode"
PROBE_TIMEOUT_S = 30
#: ``X.Y.Z`` with an optional ``v`` and an optional pre-release tag, standing alone:
#: not the tail of a longer word or number, and not followed by a fourth component.
_VERSION_RE = re.compile(r"(?<![\w.])v?(\d+)\.(\d+)\.(\d+)(-[0-9A-Za-z][0-9A-Za-z.-]*)?(?![\w.])")


class HostVersionError(Exception):
    """The host's version, or the minimum to compare it with, cannot be established."""


def host_version(output: str) -> tuple[tuple[int, int, int], str]:
    """``opencode --version`` output -> ``((X, Y, Z), pre-release tag or "")``.

    Only the first line that has text is read. Raises :class:`HostVersionError`
    when it holds no ``X.Y.Z`` version.
    """
    first = next((line.strip() for line in output.splitlines() if line.strip()), "")
    found = _VERSION_RE.search(first)
    if found is None:
        raise HostVersionError("`%s --version` printed no X.Y.Z version (first line: %r)" % (BINARY, first))
    return (int(found.group(1)), int(found.group(2)), int(found.group(3))), found.group(4) or ""


def refusal(output: str, minimum: str) -> str | None:
    """Why a host that printed ``output`` is below ``minimum``; ``None`` when it is not.

    Raises :class:`HostVersionError` when either side cannot be read: an answer
    that cannot be compared is never a pass.
    """
    try:
        floor = hostevidence.version_tuple(minimum)
    except hostevidence.GateInputError as exc:
        raise HostVersionError("the recorded minimum is unusable: %s" % exc) from None
    found, tag = host_version(output)
    if found > floor or (found == floor and not tag):
        return None
    return ("this OpenCode is %d.%d.%d%s, older than %s, the minimum this port supports: its role "
            "files use the OpenCode v2 permission names, which an older host does not apply. "
            "Upgrade OpenCode" % (found + (tag, minimum)))


def minimum(root: pathlib.Path) -> str:
    """The minimum OpenCode version recorded in ``root``'s claim file."""
    path = pathlib.Path(root) / hostevidence.CLAIM_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise HostVersionError("cannot read %s: %s" % (path, exc)) from None
    try:
        recorded = hostevidence.load_claims(text)["minimum_versions"].get(HOST)
    except hostevidence.GateInputError as exc:
        raise HostVersionError(str(exc)) from None
    if recorded is None:
        raise HostVersionError("%s records no minimum version for %s" % (hostevidence.CLAIM_FILE, HOST))
    return recorded


def probe(timeout_s: float = PROBE_TIMEOUT_S) -> str:
    """What the ``opencode`` on ``PATH`` prints for ``--version`` (the I/O hand)."""
    found = shutil.which(BINARY)
    if found is None:
        raise HostVersionError("no `%s` on PATH, so the host's version cannot be read" % BINARY)
    if not os.path.isabs(found):
        raise HostVersionError("`%s` resolves through a relative PATH entry (%s); it is not run" % (BINARY, found))
    with tempfile.TemporaryDirectory(prefix="atlas-opencode-version-") as neutral:
        try:
            done = subprocess.run([found, "--version"], cwd=neutral, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, errors="replace", timeout=timeout_s)
        except subprocess.TimeoutExpired:
            raise HostVersionError("`%s --version` did not answer within %g s" % (found, timeout_s)) from None
        except OSError as exc:
            raise HostVersionError("`%s --version` could not be run: %s" % (found, exc)) from None
    if done.returncode != 0:
        raise HostVersionError("`%s --version` failed (exit %d)" % (found, done.returncode))
    return done.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refuse an OpenCode host older than the recorded minimum.")
    parser.add_argument("--root", type=pathlib.Path, default=_ROOT,
                        help="plugin root holding %s (default: this install)" % hostevidence.CLAIM_FILE)
    args = parser.parse_args(argv)
    try:
        floor = minimum(args.root)
        output = probe()
        reason = refusal(output, floor)
    except HostVersionError as exc:
        reason = str(exc)
    else:
        if reason is None:
            sys.stdout.write("opencode-version: %s meets the minimum %s\n"
                             % (output.strip().splitlines()[0], floor))
            return 0
    sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % reason)
    return 2


if __name__ == "__main__":
    sys.exit(main())
