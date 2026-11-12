"""Trusted plugin-root interface — A5 (#33).

Atlas imports its own modules (`from scripts import ...`), including the FROZEN pure
gate `scripts/verdict.py`, from the PLUGIN ROOT. During a run the working directory
is the untrusted TARGET repository, so the plugin root must never be derived from it:
OpenCode's INIT used `git rev-parse --show-toplevel` in the target, which made a
target shipping `scripts/__init__.py` + `scripts/verdict.py` the "plugin root"
(W3-04). This module is the one place a host-installed plugin root is recorded and
read back.

Invariants:

- The receipt lives under the USER's data home
  (`$XDG_DATA_HOME/atlas-orchestrator/plugin-roots.json`, default
  `~/.local/share/...`), never under a target repository. It maps a host name to an
  absolute plugin root: `{"opencode": "/abs/root", ...}`.
- A root is trusted only after `validate_root`: an absolute, existing directory with
  `scripts/__init__.py`, `scripts/verdict.py` and a plugin manifest
  (`.claude-plugin/plugin.json`, `plugin.json`, or — for an `agy plugin install`
  copy — `.antigravity-plugin/plugin.json`) whose `name` is
  `atlas-orchestrator`. Paths are resolved, so a symlinked install link is accepted
  only for what it points to.
- Every failure — missing or corrupt receipt, unknown host, invalid root — raises
  `PluginRootError`; the CLI turns it into an `ATLAS-PRECONDITION-FAILED` line and
  exit 2. There is no fallback to the working directory.
- `register` validates before it writes and replaces the receipt atomically; other
  hosts' entries are preserved.

Consumers: the OpenCode atlas INIT bootstrap runs ``BOOTSTRAP_READER`` (below) with
an isolated interpreter (`python3 -I`) — it validates in-process and never executes a
file under the candidate root, because the receipt is the ONLY trust anchor and the
candidate's own code cannot vouch for itself. `scripts/atlasctl.py` registers the
managed checkout for OpenCode and the copy `agy plugin install` reports for
Antigravity (A10, #38); the Antigravity bootstrap (A7, #35) reads the receipt with the
same reader. Codex needs no receipt: `scripts/codex_roles.py env` (B10) validates its
own install with ``validate_root``, refuses an overlap the same way, and prints the same
``env_line`` with a fresh ``cx-`` id; ``core`` pins the root from its own file location.

Antigravity (A7, #35) runs ``python3 -I <installed root>/scripts/pluginroot.py env
antigravity`` — this file, from the INSTALLED copy whose skill the host loaded, never
from the target. ``env`` resolves the root through ``resolve`` (receipt, validation,
overlap refusal against the working directory and the target's toplevel, found by
walking up to a ``.git`` without running git) and additionally requires the receipt
root to BE the install it runs from, so a stale or redirected receipt is refused
rather than followed. It prints one ``ATLAS_ENV: export ...`` line (``env_line``):
on that host every shell command is a fresh shell, so each later command starts
with it. A one-line command replaced an inline heredoc of the reader because agy
1.5.2's headless permission check denied the heredoc block, which opens with a bare
shell assignment that no `command(<program>)` allow rule can name (measured
2026-11-07; the stream display truncates long commands, which first looked like the
model abbreviating it -- the host transcript shows the full block was sent).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import secrets
import shlex
import sys
import time

PLUGIN_NAME = "atlas-orchestrator"
RECEIPT_DIR = "atlas-orchestrator"
RECEIPT_NAME = "plugin-roots.json"
HOSTS = ("antigravity", "claude", "codex", "opencode")
#: The variable a host sets in every shell it runs to name the current conversation
#: (measured on agy 1.5.2: ``ANTIGRAVITY_CONVERSATION_ID`` in each ``run_command``).
HOST_SESSION_ENV = {"antigravity": "ANTIGRAVITY_CONVERSATION_ID"}
#: Plugin manifests, first match wins. ``.antigravity-plugin/plugin.json`` is the only
#: manifest in the generated Antigravity bundle and therefore in the copy
#: ``agy plugin install`` makes (A7, #35; A10, #38). ``BOOTSTRAP_READER`` below spells the
#: same tuple in the same order (it cannot import this module); every verbatim copy
#: of the reader moves with it, and tests/test_pluginroot.py pins the parity.
MANIFESTS = _MANIFESTS = (".claude-plugin/plugin.json", "plugin.json", ".antigravity-plugin/plugin.json")


class PluginRootError(ValueError):
    """The plugin root cannot be established from a trusted install receipt."""


def receipt_path(data_home: str | os.PathLike | None = None, env=None) -> pathlib.Path:
    """Where the receipt lives: ``<data_home>/atlas-orchestrator/plugin-roots.json``.

    ``data_home`` defaults to ``$XDG_DATA_HOME``, else ``$HOME/.local/share``. A
    relative ``XDG_DATA_HOME`` or ``HOME`` is IGNORED (the XDG spec says so, and a
    relative value would resolve against the untrusted working directory). With
    neither usable, ``PluginRootError`` is raised.
    """
    if data_home is None:
        env = os.environ if env is None else env
        xdg = env.get("XDG_DATA_HOME") or ""
        home = env.get("HOME") or ""
        if os.path.isabs(xdg):
            data_home = xdg
        elif os.path.isabs(home):
            data_home = pathlib.Path(home) / ".local" / "share"
        else:
            raise PluginRootError("neither XDG_DATA_HOME nor HOME is an absolute path")
    return pathlib.Path(data_home) / RECEIPT_DIR / RECEIPT_NAME


def overlaps(a: pathlib.Path, b: pathlib.Path) -> bool:
    """True iff one resolved path contains the other (or they are equal)."""
    a, b = pathlib.Path(a).resolve(), pathlib.Path(b).resolve()
    return a == b or a in b.parents or b in a.parents


def validate_root(root: str | os.PathLike) -> pathlib.Path:
    """Return the resolved root if it is an Atlas plugin root; raise otherwise."""
    raw = pathlib.Path(root)
    if not raw.is_absolute():
        raise PluginRootError("plugin root is not absolute: %s" % raw)
    resolved = raw.resolve()
    if not resolved.is_dir():
        raise PluginRootError("plugin root is not a directory: %s" % resolved)
    for rel in ("scripts/__init__.py", "scripts/verdict.py"):
        if not (resolved / rel).is_file():
            raise PluginRootError("plugin root lacks %s: %s" % (rel, resolved))
    for manifest in _MANIFESTS:
        p = resolved / manifest
        if p.is_file():
            try:
                name = json.loads(p.read_text(encoding="utf-8")).get("name")
            except (OSError, ValueError, AttributeError):
                name = None
            if name == PLUGIN_NAME:
                return resolved
            raise PluginRootError("%s does not name %s: %s" % (manifest, PLUGIN_NAME, resolved))
    raise PluginRootError("plugin root has no plugin manifest: %s" % resolved)


def _load(path: pathlib.Path) -> dict:
    try:
        if path.exists() and not path.is_file():
            raise PluginRootError("plugin-root receipt is not a regular file: %s" % path)
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PluginRootError("no plugin-root receipt at %s; install Atlas for this host "
                              "or register it" % path) from exc
    except (OSError, ValueError) as exc:
        raise PluginRootError("unreadable plugin-root receipt %s: %s" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise PluginRootError("plugin-root receipt is not an object: %s" % path)
    return data


def resolve(host: str, data_home: str | os.PathLike | None = None,
            cwd: str | os.PathLike | None = None,
            target_root: str | os.PathLike | None = None) -> pathlib.Path:
    """The validated plugin root recorded for ``host``.

    A root that overlaps the working directory (default: the current one) or the
    target repository root (when given, e.g. its git toplevel) is refused: Atlas
    never trusts a gate the target can edit. The overlap check is not optional.
    """
    path = receipt_path(data_home)
    root = _load(path).get(host)
    if not isinstance(root, str) or not root:
        raise PluginRootError("no plugin root registered for host %r in %s" % (host, path))
    resolved = validate_root(root)
    for label, other in (("working directory", os.getcwd() if cwd is None else cwd),
                         ("target repository", target_root)):
        if other and os.path.isabs(str(other)) and overlaps(resolved, pathlib.Path(other)):
            raise PluginRootError("plugin root %s overlaps the %s %s; Atlas does not review "
                                  "the checkout it runs from"
                                  % (resolved, label, pathlib.Path(other).resolve()))
    return resolved


def register(host: str, root: str | os.PathLike,
             data_home: str | os.PathLike | None = None) -> pathlib.Path:
    """Validate ``root`` and record it for ``host``; return the resolved root."""
    if host not in HOSTS:
        raise PluginRootError("unknown host %r" % (host,))
    resolved = validate_root(root)
    path = receipt_path(data_home)
    data = _load(path) if path.exists() else {}
    data[host] = str(resolved)
    _store(path, data)
    return resolved


def unregister(host: str, data_home: str | os.PathLike | None = None) -> None:
    """Drop ``host``'s entry (an installer rollback); other hosts' entries are kept.

    A missing receipt or entry is already the requested state and is left alone.
    """
    if host not in HOSTS:
        raise PluginRootError("unknown host %r" % (host,))
    path = receipt_path(data_home)
    if not path.exists():
        return
    data = _load(path)
    if host in data:
        del data[host]
        _store(path, data)


def _store(path: pathlib.Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), time.time_ns()))
    try:
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def find_toplevel(start: str | os.PathLike) -> pathlib.Path | None:
    """The nearest directory at or above ``start`` holding ``.git``; no git is run."""
    here = pathlib.Path(start).resolve()
    for d in (here, *here.parents):
        if (d / ".git").exists():
            return d
    return None


def env_line(root: str | os.PathLike, host: str, session_id: str, orig_pythonpath: str = "") -> str:
    """The shell ``export`` statement pinning the isolated Python env to ``root`` (pure)."""
    root = str(root)
    pairs = [("PYTHONSAFEPATH", "1"), ("PYTHONNOUSERSITE", "1"), ("PYTHONPATH", root),
             ("ATLAS_PLUGIN_ROOT", root), ("ATLAS_ORIG_PYTHONPATH", orig_pythonpath),
             ("ATLAS_SESSION_ID", session_id), ("ATLAS_HOST", host)]
    return "export " + " ".join("%s=%s" % (k, shlex.quote(v)) for k, v in pairs)


_SESSION_TOKEN_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")


def session_id(prefix: str, host_token: str | None) -> str:
    """``prefix`` + the host's conversation token when it is a safe 1..64-char token
    (stable for the whole conversation, so a resumed or compacted conversation keeps its
    run handle); otherwise ``prefix`` + 16 fresh hex digits."""
    if host_token and len(host_token) <= 64 and set(host_token) <= _SESSION_TOKEN_CHARS:
        return prefix + host_token
    return prefix + secrets.token_hex(8)


def installed_env(host: str, data_home=None, cwd=None, target_root=None,
                  session_prefix: str = "ag-", self_root=None, session_env: str | None = None) -> str:
    """Resolve ``host`` via the receipt, require it to be this install, return its env line."""
    cwd = os.getcwd() if cwd is None else cwd
    if target_root is None:
        target_root = find_toplevel(cwd)
    resolved = resolve(host, data_home, cwd, str(target_root) if target_root else None)
    here = pathlib.Path(self_root or pathlib.Path(__file__).resolve().parents[1]).resolve()
    if resolved != here:
        raise PluginRootError("the receipt names %s for host %r, not this install %s; "
                              "re-register this install" % (resolved, host, here))
    token = os.environ.get(session_env) if session_env else None
    return env_line(resolved, host, session_id(session_prefix, token),
                    os.environ.get("PYTHONPATH", ""))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="pluginroot", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve", help="print the validated plugin root for a host")
    r.add_argument("host")
    r.add_argument("--data-home")
    r.add_argument("--cwd", help="working directory to check for overlap (default: current)")
    r.add_argument("--target-root", help="target repository root to check for overlap")
    g = sub.add_parser("register", help="validate and record a plugin root for a host")
    g.add_argument("host", choices=HOSTS)
    g.add_argument("root")
    g.add_argument("--data-home")
    c = sub.add_parser("check", help="exit 0 iff ROOT is an Atlas plugin root")
    c.add_argument("root")
    e = sub.add_parser("env", help="print the ATLAS_ENV export line for this install")
    e.add_argument("host", choices=HOSTS)
    e.add_argument("--data-home")
    e.add_argument("--target-root", help="target repository root (default: nearest .git above cwd)")
    e.add_argument("--session-prefix", default="ag-")
    e.add_argument("--session-env", help="env var holding the host's conversation id "
                   "(default for antigravity: ANTIGRAVITY_CONVERSATION_ID)")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "env":
            session_env = args.session_env or HOST_SESSION_ENV.get(args.host)
            sys.stdout.write("ATLAS_ENV: %s\n" % installed_env(
                args.host, args.data_home, target_root=args.target_root,
                session_prefix=args.session_prefix, session_env=session_env))
        elif args.cmd == "resolve":
            sys.stdout.write("%s\n" % resolve(args.host, args.data_home, args.cwd, args.target_root))
        elif args.cmd == "register":
            sys.stdout.write("%s\n" % register(args.host, args.root, args.data_home))
        else:
            validate_root(args.root)
    except PluginRootError as exc:
        sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % exc)
        return 2
    return 0



#: The self-contained receipt reader that host bootstraps run as
#: ``python3 -I - <host> [<target repository root>] <<'ROOT_PY' ... ROOT_PY``. It mirrors receipt_path / validate_root /
#: overlaps exactly (pinned by tests/test_pluginroot.py against an env matrix), prints
#: the resolved root on success, and prints nothing (reason on stderr) on failure.
BOOTSTRAP_READER = """\
import json, os, sys
def fail(msg):
    sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\\n" % msg); raise SystemExit(2)
host = sys.argv[1]
xdg, home = os.environ.get("XDG_DATA_HOME") or "", os.environ.get("HOME") or ""
if os.path.isabs(xdg): base = xdg
elif os.path.isabs(home): base = os.path.join(home, ".local", "share")
else: fail("neither XDG_DATA_HOME nor HOME is an absolute path")
path = os.path.join(base, "atlas-orchestrator", "plugin-roots.json")
try:
    if not os.path.isfile(path): raise OSError("not a regular file")
    data = json.load(open(path, encoding="utf-8"))
except Exception as exc:
    fail("no readable plugin-root receipt at %s (%s)" % (path, exc))
root = data.get(host) if isinstance(data, dict) else None
if not isinstance(root, str) or not os.path.isabs(root): fail("no absolute %s root in %s" % (host, path))
root = os.path.realpath(root)
for rel in ("scripts/__init__.py", "scripts/verdict.py"):
    if not os.path.isfile(os.path.join(root, rel)): fail("plugin root lacks %s: %s" % (rel, root))
name = None
for m in (".claude-plugin/plugin.json", "plugin.json", ".antigravity-plugin/plugin.json"):
    if os.path.isfile(os.path.join(root, m)):
        try: name = json.load(open(os.path.join(root, m), encoding="utf-8")).get("name")
        except Exception: name = None
        break
if name != "atlas-orchestrator": fail("plugin root has no atlas-orchestrator manifest: %s" % root)
def overlap(a, b):
    return os.path.commonpath([a, b]) in (a, b)
for label, other in (("working directory", os.getcwd()),
                     ("target repository", sys.argv[2] if len(sys.argv) > 2 else "")):
    if other and os.path.isabs(other) and overlap(root, os.path.realpath(other)):
        fail("plugin root %s overlaps the %s %s" % (root, label, os.path.realpath(other)))
sys.stdout.write(root)
"""


if __name__ == "__main__":
    sys.exit(main())

