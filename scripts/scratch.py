"""Run-keyed scratch paths -- the one rule for every file the root writes and reads back.

WHAT IT IS. Foreign text (the user's request, a subagent's returned message, bytes copied
out of the target) reaches the interpreter as a file, never as source (SAFE-2 / C1). The
root writes that file with its native write tool and hands the PATH to a script. This
module answers one question for every such file: *which path?*

    python3 -m scripts.scratch <base> <run key> <what> [<what> ...]   # one path per line
    python3 -m scripts.scratch --new <what>                           # before the run exists

WHY (#59). The paths used to be ``/tmp/atlas-$ATLAS_SESSION_ID-<what>`` -- named after the
SESSION handle. Since A1 (#29) a session owns several runs, and atlas-weave drives up to
three node runs side by side under one handle, so two runs, or two parallel nodes, wrote
and read back the same coder report and the same raw critic output.

INVARIANTS.

* **Keyed by the run.** ``<run key>`` is whatever the caller already holds -- the session
  handle, a run id, or a weave node key ``<handle>/tasks/<node>``. It is resolved through
  the ledger (``RunLedger.resolve_run_dir``) to the run directory it addresses, and the
  path is named after THAT: ``<root run id>`` or ``<root run id>+tasks+<node>``. ``+`` is
  outside the run-id alphabet and ``<what>`` holds no ``-``, so the name is injective.
* **Only for a started run.** A key that resolves to no run directory with a
  ``state.json`` is refused: before ``start_run`` a handle names nothing (or the
  session's previous run), and a path named after it would be keyed by the session.
  The one file written before its run exists -- the task packet -- takes a fresh,
  unguessable name from ``--new`` instead; every call returns a different one.
* **Outside ``.atlas/`` and outside the review root.** ``.atlas/`` is coder-writable in
  interactive mode. The files live under the system temporary directory, and a temporary
  directory inside the working tree is never used.
* **Not another user's to plant.** A name in world-writable ``/tmp`` can be pre-created,
  or pointed elsewhere with a symlink, by any local user. Every path is therefore inside
  ``<tmp>/atlas-scratch-<uid>/``: created ``0700``, and on every call required to be a
  real directory (never a symlink) owned by this user, checked on an ``O_NOFOLLOW`` file
  descriptor. One this user left group- or world-accessible is closed again; anything
  else is refused, never worked around.
* **Names only.** The helper creates the directory and nothing in it; the file is the
  root's to write. A refusal prints nothing on stdout (exit 2), so a ``$(...)`` around
  the command yields an empty path and the step that reads it fails instead of reading
  some other file.

Stdlib only. ``file_name`` is pure and ``run_identity`` only reads the ledger; both take
every input as an argument. ``scratch_root`` and ``temp_base`` are the thin I/O hands, and
``scratch_paths`` is the one function that puts them together -- the command line and the
one-name ``scratch_path`` are that function.
"""
from __future__ import annotations

import os
import pathlib
import re
import secrets
import stat
import sys
import tempfile

_PLUGIN_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:  # CLI shim: `python3 scripts/scratch.py ...`
    sys.path.insert(0, str(_PLUGIN_ROOT))

from scripts.run_ledger import RunLedger  # noqa: E402

#: The private per-user directory under the temporary directory: ``atlas-scratch-<uid>``.
ROOT_PREFIX = "atlas-scratch-"
#: Opens the name of a file written before its run exists. ``+`` cannot occur in a run key.
NEW_MARK = "new+"
#: ``<what>``: one file name, no separator, no ``-`` or ``+`` (they delimit the run key).
_WHAT_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._]{0,63}\Z")

USAGE = ("usage: python3 -m scripts.scratch <base> <run key> <what> [<what> ...]\n"
         "       python3 -m scripts.scratch --new <what>\n")


class ScratchError(ValueError):
    """A scratch path that must not be handed out; the message says why."""


def _what(what) -> str:
    if not isinstance(what, str) or what in (".", "..") or not _WHAT_RE.match(what):
        raise ScratchError("unsafe scratch name %r: one file name of letters, digits, '.' "
                           "and '_', starting with a letter or digit" % (what,))
    return what


def run_identity(base: str, key) -> str:
    """The run ``key`` addresses, as ``<run id>`` or ``<run id>/tasks/<node>`` (a reader).

    ``key`` is a session handle, a run id or a weave node key. Raises ``ScratchError``
    for an unsafe key and for a key under which no run has started.
    """
    if not RunLedger.valid_run_key(key):
        raise ScratchError("unsafe run key %r" % (key,))
    run_dir = RunLedger.resolve_run_dir(base, key)
    try:
        identity = run_dir.relative_to(pathlib.Path(base)).as_posix()
    except ValueError as exc:                      # cannot happen for a valid key
        raise ScratchError("run key %r resolves outside %s" % (key, base)) from exc
    if not RunLedger.valid_run_key(identity):
        raise ScratchError("run key %r resolves to an unsafe run %r" % (key, identity))
    walk = pathlib.Path(base)
    for part in identity.split("/"):
        walk = walk / part
        if walk.is_symlink():
            raise ScratchError("run directory component %s is a symlink" % walk)
    if not (run_dir / "state.json").is_file():
        raise ScratchError("no run has started under %r (no state.json in %s); a file "
                           "written before its run exists takes its path from --new"
                           % (key, run_dir))
    return identity


def file_name(identity: str, what: str) -> str:
    """``atlas-<run>-<what>`` for a run identity (pure). ``/`` in the identity becomes ``+``."""
    return "atlas-%s-%s" % (identity.replace("/", "+"), _what(what))


def _inside(path: str, tree: str) -> bool:
    return path == tree or path.startswith(tree.rstrip(os.sep) + os.sep)


def temp_base(cwd=None, candidates=None) -> pathlib.Path:
    """The temporary directory scratch files live under (a reader).

    The first of ``candidates`` (default: the system temporary directory, then ``/tmp``)
    that is an absolute, existing directory NOT inside ``cwd`` -- the target tree, which
    holds ``.atlas/`` and, in interactive mode, is the review root itself.
    """
    here = os.path.realpath(os.getcwd() if cwd is None else str(cwd))
    if candidates is None:
        candidates = (tempfile.gettempdir(), "/tmp")
    for cand in candidates:
        if not os.path.isabs(str(cand)):
            continue
        real = os.path.realpath(str(cand))
        if os.path.isdir(real) and not _inside(real, here):
            return pathlib.Path(real)
    raise ScratchError("no temporary directory outside the working tree %s" % here)


def scratch_root(tmp_root=None, *, uid: int | None = None) -> pathlib.Path:
    """This user's private scratch directory, created if absent and verified (I/O).

    ``uid`` is the user the directory must belong to (default: the effective user).
    Raises ``ScratchError`` when it is not a real directory of that user.
    """
    uid = os.geteuid() if uid is None else uid
    base = pathlib.Path(tmp_root) if tmp_root is not None else temp_base()
    root = base / ("%s%d" % (ROOT_PREFIX, uid))
    try:
        os.mkdir(root, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise ScratchError("cannot create the scratch directory %s: %s" % (root, exc)) from exc
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise ScratchError("scratch directory %s is not a directory this user can open "
                           "(a symlink or a plain file is refused): %s" % (root, exc)) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise ScratchError("scratch directory %s is not a directory" % root)
        if st.st_uid != uid:
            raise ScratchError("scratch directory %s belongs to another user (uid %d)"
                               % (root, st.st_uid))
        if stat.S_IMODE(st.st_mode) != 0o700:
            os.fchmod(fd, 0o700)
    except OSError as exc:
        raise ScratchError("cannot secure the scratch directory %s: %s" % (root, exc)) from exc
    finally:
        os.close(fd)
    return root


def scratch_paths(base: str, key, whats, *, tmp_root=None) -> list[str]:
    """The scratch path of each ``<what>`` for one run key, in order (I/O).

    THE rule: every SKILL site reaches it through ``main``, which calls this and nothing
    else. The run identity is resolved once and every name is validated BEFORE the
    directory is touched, so a refused call creates nothing.
    """
    identity = run_identity(base, key)
    names = [file_name(identity, what) for what in whats]
    if not names:
        return []
    root = scratch_root(tmp_root)
    return [str(root / name) for name in names]


def scratch_path(base: str, key, what: str, *, tmp_root=None) -> str:
    """The scratch path for (run key, what): ``scratch_paths`` for one name (I/O)."""
    return scratch_paths(base, key, [what], tmp_root=tmp_root)[0]


def new_path(what: str, *, tmp_root=None) -> str:
    """A fresh scratch path for a file written BEFORE its run exists (the task packet)."""
    name = "atlas-%s%s-%s" % (NEW_MARK, secrets.token_hex(8), _what(what))
    return str(scratch_root(tmp_root) / name)


def main(argv=None) -> int:
    """CLI: print the scratch path for each ``<what>``; exit 2 (nothing on stdout) on refusal."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args[:1] == ["--new"]:
            if len(args) != 2:
                raise ScratchError(USAGE.rstrip())
            paths = [new_path(args[1])]
        else:
            if len(args) < 3:
                raise ScratchError(USAGE.rstrip())
            paths = scratch_paths(args[0], args[1], args[2:])
    except ScratchError as exc:
        sys.stderr.write("scratch: %s\n" % exc)
        return 2
    sys.stdout.write("".join(path + "\n" for path in paths))
    return 0


if __name__ == "__main__":
    sys.exit(main())
