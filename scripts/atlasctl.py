"""Dry-run-first, reversible installation manager for Atlas host adapters.

Only the checkout under ``~/.local/share/atlas-orchestrator`` is owned by this
tool. Host files are links into that checkout and are created only when their
destination is absent; a user's existing file is never replaced. Claude's
configuration remains owned by its CLI, invoked only by explicit ``apply``.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = "https://github.com/null0xxx/atlas-orchestrator.git"
PLUGIN = "atlas-orchestrator@atlas-orchestrator"
SKILLS = ("atlas", "atlas-weave", "atlas-resume", "grill-me", "grilling")


def paths(home: Path) -> dict[str, str]:
    base = home / ".local" / "share" / "atlas-orchestrator"
    return {"checkout": str(base / "current"), "state": str(base / "install.json"),
            "backups": str(base / "backups"), "claude": str(home / ".claude"),
            "codex": str(home / ".codex"), "opencode": str(home / ".config" / "opencode")}


def _link_specs(home: Path, checkout: Path) -> dict[str, list[tuple[Path, Path]]]:
    return {
        "codex": [(checkout / "runtimes" / "codex" / "skill" / skill,
                   home / ".codex" / "skills" / skill) for skill in SKILLS],
        "opencode": [
            (source, home / ".config" / "opencode" / "agent" / source.name)
            for source in sorted((checkout / "runtimes" / "opencode" / "agent").glob("*.md"))
        ] + [(checkout / "runtimes" / "opencode" / "skill" / skill,
              home / ".config" / "opencode" / "skills" / skill) for skill in SKILLS],
    }


def _host_commands(checkout: Path, update: bool = False) -> dict[str, list[list[str]]]:
    return {"claude": [["claude", "plugin", "marketplace", "add", str(checkout)],
                       ["claude", "plugin", "update" if update else "install", PLUGIN]],
            "codex": [["codex", "plugin", "marketplace", "add", str(checkout)],
                      ["codex", "plugin", "add", PLUGIN]], "opencode": []}


def plan(home: Path, ref: str) -> dict[str, object]:
    """Describe installation without accessing Git, a host CLI, or disk."""
    p, checkout = paths(home), Path(paths(home)["checkout"])
    specs = _link_specs(home, checkout)
    commands = _host_commands(checkout)
    return {"repository": REPO, "ref": ref, "paths": p, "hosts": {
        host: {"commands": commands[host], "links": [
            {"source": str(source), "destination": str(destination)} for source, destination in specs.get(host, [])]}
        for host in ("claude", "codex", "opencode")},
        "rollback": "restore the previous managed Git revision from install.json", "mutates": False}


def _run(args: list[str]) -> None:
    subprocess.run(args, check=True)


def _git_output(args: list[str]) -> str:
    return subprocess.check_output(args, text=True).strip()


def _host_run(args: list[str], home: Path) -> None:
    env = os.environ.copy()
    env.update(HOME=str(home), CLAUDE_CONFIG_DIR=str(home / ".claude"))
    if args[0] == "codex":
        env["CODEX_HOME"] = str(home / ".codex")
    subprocess.run(args, check=True, env=env)


def _host_snapshot(home: Path) -> dict[Path, bytes | None]:
    # Native Claude owns its cache. Restore only the registry/settings files its
    # installation commands modify; never delete an existing cache or user tree.
    files = [home / ".claude" / name for name in
             ("settings.json", "plugins/installed_plugins.json", "plugins/known_marketplaces.json")]
    files.append(home / ".codex" / "config.toml")
    return {path: path.read_bytes() if path.exists() else None for path in files}


def _restore_files(snapshot: dict[Path, bytes | None]) -> None:
    for path, content in snapshot.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def _is_managed_link(destination: Path, source: Path) -> bool:
    return destination.is_symlink() and destination.resolve() == source.resolve()


def _validate_links(specs: dict[str, list[tuple[Path, Path]]]) -> None:
    """Fail before mutation when a user already owns a host destination."""
    missing, conflicts = [], []
    for entries in specs.values():
        for source, destination in entries:
            if not source.exists():
                missing.append(str(source))
            elif (destination.exists() or destination.is_symlink()) and not _is_managed_link(destination, source):
                conflicts.append(str(destination))
    if missing:
        raise ValueError("adapter sources missing from checkout: " + ", ".join(sorted(missing)))
    if conflicts:
        raise ValueError("refusing to overwrite existing host paths: " + ", ".join(sorted(conflicts)))


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _backup_state(state_path: Path, backups: Path) -> str | None:
    if not state_path.exists():
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup, number = backups / f"{stamp}-install.json", 1
    backups.mkdir(parents=True, exist_ok=True)
    while backup.exists():
        backup, number = backups / f"{stamp}-{number}-install.json", number + 1
    backup.write_text(state_path.read_text(encoding="utf-8"), encoding="utf-8")
    return str(backup)


def _install_links(specs: dict[str, list[tuple[Path, Path]]], installed: list[str] | None = None) -> list[str]:
    installed = installed if installed is not None else []
    for entries in specs.values():
        for source, destination in entries:
            if _is_managed_link(destination, source):
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(source, target_is_directory=source.is_dir())
            installed.append(str(destination))
    return installed


def _checkout(ref: str, checkout: Path) -> str | None:
    if not ref or ref.startswith("-"):
        raise ValueError("Git ref must be a non-option revision")
    if checkout.exists():
        if _git_output(["git", "-C", str(checkout), "status", "--porcelain"]):
            raise ValueError("managed checkout is dirty; refusing to overwrite it")
        previous = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        _run(["git", "-C", str(checkout), "fetch", "--tags", "origin"])
    else:
        previous = None
        _run(["git", "clone", "--no-checkout", REPO, str(checkout)])
    # Local branch names do not advance after fetch. Prefer the fetched remote
    # branch when it exists; tags and immutable commits retain their exact ref.
    remote = "refs/remotes/origin/" + ref
    if ref == "stable":
        tags = _git_output(["git", "-C", str(checkout), "tag", "--list", "v*", "--sort=-version:refname"]).splitlines()
        releases = [tag for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
        if not releases:
            raise ValueError("no stable release tag available; choose an explicit --ref or --channel development")
        target = "refs/tags/" + releases[0]
    else:
        try:
            subprocess.check_output(["git", "-C", str(checkout), "show-ref", "--verify", remote], stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError:
            target = ref
        else:
            target = remote
    _run(["git", "-C", str(checkout), "checkout", "--detach", target])
    return previous


def apply(home: Path, ref: str) -> dict[str, object]:
    """Explicitly install/update after all pre-existing host paths are checked."""
    p, checkout = paths(home), Path(paths(home)["checkout"])
    state_path, specs = Path(p["state"]), _link_specs(home, checkout)
    if checkout.exists():
        _validate_links(specs)
    checkout.parent.mkdir(parents=True, exist_ok=True)
    previous = _checkout(ref, checkout)
    installed: list[str] = []
    original_state = {state_path: state_path.read_bytes() if state_path.exists() else None}
    host_state = _host_snapshot(home)
    try:
        # Clone/update may introduce agents absent from the previous checkout.
        specs = _link_specs(home, checkout)
        _validate_links(specs)
        backup = _backup_state(state_path, Path(p["backups"]))
        _install_links(specs, installed)
        current = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        commands = _host_commands(checkout, update=original_state[state_path] is not None)
        state: dict[str, object] = {"checkout": str(checkout), "previous": previous, "current": current,
            "ref": ref, "backup": backup, "links": installed, "host_commands": commands, "status": "installing"}
        _write_json(state_path, state)  # durable recovery record precedes host CLI
        for host in ("claude", "codex", "opencode"):
            for command in commands[host]:
                _host_run(command, home)
        state["status"] = "installed"
        _write_json(state_path, state)
        return state
    except Exception:
        for entries in specs.values():
            for source, destination in entries:
                if str(destination) in installed and _is_managed_link(destination, source):
                    destination.unlink()
        if previous is not None:
            _run(["git", "-C", str(checkout), "checkout", "--detach", previous])
        _restore_files(host_state)
        _restore_files(original_state)
        raise


def rollback(home: Path) -> dict[str, object]:
    """Restore the prior Git revision; links retain their safe managed targets."""
    state_path = Path(paths(home)["state"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    previous = state.get("previous")
    if not previous:
        raise ValueError("no previous managed revision recorded")
    checkout = Path(paths(home)["checkout"])
    if Path(state["checkout"]) != checkout:
        raise ValueError("install state points outside the managed checkout")
    if _git_output(["git", "-C", str(checkout), "status", "--porcelain"]):
        raise ValueError("managed checkout is dirty; refusing rollback")
    old = state["current"]
    snapshot = _host_snapshot(home)
    # Links introduced by the last update must disappear when rolling back to
    # a revision where their adapter source did not yet exist.
    introduced = {destination: source for entries in _link_specs(home, checkout).values()
                  for source, destination in entries if str(destination) in state.get("links", [])
                  and _is_managed_link(destination, source)}
    removed: dict[Path, Path] = {}
    installed: list[str] = []
    try:
        _run(["git", "-C", str(checkout), "checkout", "--detach", str(previous)])
        specs = _link_specs(home, checkout)
        _validate_links(specs)
        _install_links(specs, installed)
        for host_commands in _host_commands(checkout, update=True).values():
            for command in host_commands:
                _host_run(command, home)
        for destination, source in introduced.items():
            if not source.exists() and _is_managed_link(destination, source):
                destination.unlink()
                removed[destination] = source
        state["current"], state["previous"] = previous, old
        state["links"] = installed + [str(path) for path in introduced if path not in removed]
        _write_json(state_path, state)
        return state
    except Exception:
        for entries in _link_specs(home, checkout).values():
            for source, destination in entries:
                if str(destination) in installed and _is_managed_link(destination, source):
                    destination.unlink()
        _run(["git", "-C", str(checkout), "checkout", "--detach", str(old)])
        for destination, source in removed.items():
            destination.symlink_to(source, target_is_directory=source.is_dir())
        _restore_files(snapshot)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("plan", "apply", "rollback"))
    parser.add_argument("--ref", help="explicit Git tag, commit, or branch override")
    parser.add_argument("--channel", choices=("stable", "development"), default="stable",
                        help="stable selects the latest vMAJOR.MINOR.PATCH release tag; development tracks origin/main")
    parser.add_argument("--home", default=os.path.expanduser("~"))
    args = parser.parse_args(argv)
    home = Path(args.home)
    ref = args.ref or ("main" if args.channel == "development" else "stable")
    result = plan(home, ref) if args.action == "plan" else (apply(home, ref) if args.action == "apply" else rollback(home))
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
