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
  (`.claude-plugin/plugin.json` or `plugin.json`) whose `name` is
  `atlas-orchestrator`. Paths are resolved, so a symlinked install link is accepted
  only for what it points to.
- Every failure — missing or corrupt receipt, unknown host, invalid root — raises
  `PluginRootError`; the CLI turns it into an `ATLAS-PRECONDITION-FAILED` line and
  exit 2. There is no fallback to the working directory.
- `register` validates before it writes and replaces the receipt atomically; other
  hosts' entries are preserved.

Consumers: the OpenCode atlas INIT bootstrap reads the receipt with an isolated
interpreter (`python3 -I`), then runs `scripts/pluginroot.py check` from the resolved
root; `scripts/atlasctl.py` registers the managed checkout for OpenCode; the
Antigravity bootstrap (A7, #35) uses the same interface. Codex needs no receipt:
`scripts/codex_roles.py core` pins the root from its own file location.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time

PLUGIN_NAME = "atlas-orchestrator"
RECEIPT_DIR = "atlas-orchestrator"
RECEIPT_NAME = "plugin-roots.json"
HOSTS = ("antigravity", "claude", "codex", "opencode")


class PluginRootError(ValueError):
    """The plugin root cannot be established from a trusted install receipt."""


def receipt_path(data_home: str | os.PathLike | None = None, env=None) -> pathlib.Path:
    """Where the receipt lives: ``<data_home>/atlas-orchestrator/plugin-roots.json``.

    ``data_home`` defaults to ``$XDG_DATA_HOME``, else ``$HOME/.local/share``.
    """
    if data_home is None:
        env = os.environ if env is None else env
        xdg = env.get("XDG_DATA_HOME")
        if xdg:
            data_home = xdg
        else:
            home = env.get("HOME") or str(pathlib.Path.home())
            data_home = pathlib.Path(home) / ".local" / "share"
    return pathlib.Path(data_home) / RECEIPT_DIR / RECEIPT_NAME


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
    for manifest in (".claude-plugin/plugin.json", "plugin.json"):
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
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PluginRootError("no plugin-root receipt at %s; install Atlas for this host "
                              "or register it" % path) from exc
    except (OSError, ValueError) as exc:
        raise PluginRootError("unreadable plugin-root receipt %s: %s" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise PluginRootError("plugin-root receipt is not an object: %s" % path)
    return data


def resolve(host: str, data_home: str | os.PathLike | None = None) -> pathlib.Path:
    """The validated plugin root recorded for ``host``."""
    path = receipt_path(data_home)
    root = _load(path).get(host)
    if not isinstance(root, str) or not root:
        raise PluginRootError("no plugin root registered for host %r in %s" % (host, path))
    return validate_root(root)


def register(host: str, root: str | os.PathLike,
             data_home: str | os.PathLike | None = None) -> pathlib.Path:
    """Validate ``root`` and record it for ``host``; return the resolved root."""
    if host not in HOSTS:
        raise PluginRootError("unknown host %r" % (host,))
    resolved = validate_root(root)
    path = receipt_path(data_home)
    data = _load(path) if path.exists() else {}
    data[host] = str(resolved)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), time.time_ns()))
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return resolved


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="pluginroot", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve", help="print the validated plugin root for a host")
    r.add_argument("host")
    r.add_argument("--data-home")
    g = sub.add_parser("register", help="validate and record a plugin root for a host")
    g.add_argument("host", choices=HOSTS)
    g.add_argument("root")
    g.add_argument("--data-home")
    c = sub.add_parser("check", help="exit 0 iff ROOT is an Atlas plugin root")
    c.add_argument("root")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "resolve":
            sys.stdout.write("%s\n" % resolve(args.host, args.data_home))
        elif args.cmd == "register":
            sys.stdout.write("%s\n" % register(args.host, args.root, args.data_home))
        else:
            validate_root(args.root)
    except PluginRootError as exc:
        sys.stderr.write("ATLAS-PRECONDITION-FAILED: %s\n" % exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
