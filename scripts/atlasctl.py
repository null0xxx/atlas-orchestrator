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
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):  # `python3 scripts/atlasctl.py`: make `scripts` importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import pluginroot  # noqa: E402


REPO = "https://github.com/null0xxx/atlas-orchestrator.git"
PLUGIN = "atlas-orchestrator@atlas-orchestrator"
SKILLS = ("atlas", "atlas-weave", "atlas-resume", "grill-me", "grilling")
CATALOGUE_PACKAGES = 116
CATALOGUE_SKILLS = 153


def paths(home: Path) -> dict[str, str]:
    base = home / ".local" / "share" / "atlas-orchestrator"
    return {"checkout": str(base / "current"), "state": str(base / "install.json"),
            "backups": str(base / "backups"), "claude": str(home / ".claude"),
            "codex": str(home / ".codex"), "opencode": str(home / ".config" / "opencode"),
            "antigravity": str(home / ".gemini" / "config" / "plugins" / "atlas-orchestrator")}


def _link_specs(home: Path, checkout: Path, workspace: Path | None = None) -> dict[str, list[tuple[Path, Path]]]:
    catalogue = checkout / "runtimes" / "opencode" / "catalogue"
    specs = {
        "codex": [(checkout / "runtimes" / "codex" / "skill" / skill,
                   home / ".codex" / "skills" / skill) for skill in SKILLS],
        "opencode": [
            (source, home / ".config" / "opencode" / "agent" / source.name)
            for source in sorted((checkout / "runtimes" / "opencode" / "agent").glob("*.md"))
        ] + [(checkout / "runtimes" / "opencode" / "skill" / skill,
              home / ".config" / "opencode" / "skills" / skill) for skill in SKILLS]
        + ([(entry, home / ".config" / "opencode" / "skills" / entry.name)
            for entry in sorted(catalogue.iterdir())
            if entry.is_dir() and entry.name not in {"grill-me", "grilling"}]
           if catalogue.is_dir() else []),
        "antigravity": [
            (checkout, home / ".gemini" / "config" / "plugins" / "atlas-orchestrator")
        ],
    }
    if workspace is not None:
        specs["antigravity"].append(
            (checkout, workspace / ".agents" / "plugins" / "atlas-orchestrator")
        )
    return specs


def _host_commands(checkout: Path, update: bool = False) -> dict[str, list[list[str]]]:
    return {"claude": [["claude", "plugin", "marketplace", "add", str(checkout)],
                       ["claude", "plugin", "update" if update else "install", PLUGIN]],
            "codex": [["codex", "plugin", "marketplace", "add", str(checkout)],
                      ["codex", "plugin", "add", PLUGIN]], "opencode": [],
            "antigravity": []}


def _selected_hosts(hosts: tuple[str, ...] | None) -> tuple[str, ...]:
    normalized = []
    if hosts:
        for host in hosts:
            if host in ("agy", "antigravity"):
                normalized.append("antigravity")
            else:
                normalized.append(host)
    selected = tuple(normalized) if hosts is not None else ("claude", "codex", "opencode")
    invalid = set(selected) - {"claude", "codex", "opencode", "antigravity"}
    if invalid:
        raise ValueError("unknown hosts: " + ", ".join(sorted(invalid)))
    return tuple(dict.fromkeys(selected))


def _catalogue_summary(checkout: Path) -> dict[str, int]:
    """Describe host-visible entries without confusing roots with nested skills."""
    root = checkout / "runtimes" / "opencode" / "catalogue"
    packages = sorted(entry for entry in root.iterdir() if entry.is_dir())
    replacements = {"grill-me", "grilling"}
    generated = [entry for entry in packages if entry.name not in replacements]
    entries = list(root.rglob("SKILL.md"))
    replaced_entries = [root / name / "SKILL.md" for name in replacements]
    if (len(packages) != CATALOGUE_PACKAGES or len(entries) != CATALOGUE_SKILLS
            or len(generated) != CATALOGUE_PACKAGES - len(replacements)
            or not all(entry.is_file() for entry in replaced_entries)):
        raise ValueError("catalogue tree has unexpected package or skill counts")
    return {"package_roots": len(packages), "generated_root_links": len(generated),
            "native_root_links": len(SKILLS), "opencode_skill_root_links": len(generated) + len(SKILLS),
            "discovered_skill_entries": len(entries) - len(replaced_entries) + len(SKILLS),
            "nested_skill_entries": len(entries) - len(packages)}


def _plan_source(home: Path, ref: str, repository: str,
                 workspace: Path | None = None) -> tuple[dict[str, list[tuple[Path, Path]]] | None, dict[str, object]]:
    """Inspect the requested ref in an owned temporary checkout.

    A managed checkout may be an older ref, dirty, or absent.  Previewing from it
    would make a plan describe a different release than apply.  This temporary
    checkout is the only filesystem mutation made by plan and is removed before
    returning; host homes and installer state remain untouched.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="atlasctl-plan-") as directory:
            checkout = Path(directory) / "checkout"
            _checkout(ref, checkout, repository, quiet=True)
            _validate_catalogue(checkout)
            specs = {host: [(source.relative_to(checkout), destination) for source, destination in pairs]
                     for host, pairs in _link_specs(home, checkout, workspace).items()}
            return specs, {"state": "verified", "revision": _git_output(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"]), **_catalogue_summary(checkout)}
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        return None, {"state": "deferred", "reason": str(detail).strip(),
                      "generated_root_links": "unknown", "opencode_skill_root_links": "unknown",
                      "discovered_skill_entries": "unknown", "nested_skill_entries": "unknown"}


def _plan_readiness(specs: dict[str, list[tuple[Path, Path]]], home: Path,
                    workspace: Path | None = None) -> dict[str, object]:
    """Report destination conflicts without requiring projected sources to exist yet."""
    conflicts = []
    for entries in specs.values():
        for source, destination in entries:
            if not _safe_destination(destination, home, workspace):
                conflicts.append(str(destination) + " (unowned parent path)")
            elif (destination.exists() or destination.is_symlink()) and not (
                    _is_managed_link(destination, source) or _is_adoptable_atlas_link(destination, source)):
                conflicts.append(str(destination))
    return {"state": "ready" if not conflicts else "blocked", "conflicts": sorted(conflicts)}


def plan(home: Path, ref: str, repository: str | None = None,
         hosts: tuple[str, ...] | None = None,
         workspace: Path | None = None) -> dict[str, object]:
    """Describe a target ref without mutating the user's managed checkout or hosts."""
    p, checkout = paths(home), Path(paths(home)["checkout"])
    repository = repository or REPO
    selected = _selected_hosts(hosts)
    inspected, catalogue = _plan_source(home, ref, repository, workspace)
    specs: dict[str, list[tuple[Path, Path]]] = {}
    if inspected is not None:
        # The inspection root is intentionally temporary. Sources in the preview
        # are spelled as apply will spell them below the managed checkout.
        specs = {host: [(checkout / source, destination) for source, destination in pairs]
                 for host, pairs in inspected.items() if host in selected}
    readiness = (_plan_readiness(specs, home, workspace) if inspected is not None else
                 {"state": "deferred", "conflicts": []})
    commands = _host_commands(checkout, update=Path(p["state"]).exists())
    return {"repository": repository, "ref": ref, "paths": p, "catalogue": catalogue,
            "deployment": readiness, "hosts": {
        host: {"commands": commands[host], "link_state": readiness["state"], "links": [
            {"source": str(source), "destination": str(destination)} for source, destination in specs.get(host, [])]}
        for host in selected},
        "rollback": "restore the previous managed Git revision from install.json", "mutates": False}


def _run(args: list[str], quiet: bool = False) -> None:
    subprocess.run(args, check=True, text=quiet,
                   stdout=subprocess.DEVNULL if quiet else None,
                   stderr=subprocess.PIPE if quiet else None)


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
    """Accept an existing link only when it resolves to this managed checkout.

    The literal link spelling is intentionally not constrained: absolute and
    relative links made by previous Atlas releases are both valid. The resolved
    target, however, must be the exact expected adapter, never merely a path
    that happens to share a final basename.
    """
    try:
        # ``strict=False`` is necessary during rollback: an adapter introduced
        # by the newer checkout has a dangling source after checkout moves back,
        # and that exact managed link is the one we must remove.
        return destination.is_symlink() and destination.resolve() == source.resolve()
    except OSError:
        return False


def _is_adoptable_atlas_link(destination: Path, source: Path) -> bool:
    """Recognise a legacy Atlas native link without claiming arbitrary links.

    Releases before atlasctl used repository or plugin-cache roots, so their
    resolved target cannot equal today's managed checkout. The complete runtime
    path and a real SKILL.md prove the link is one of the five Atlas identities;
    a same-named user directory never qualifies.
    """
    if not destination.is_symlink():
        return False
    try:
        target = destination.resolve(strict=True)
    except OSError:
        return False
    parts = target.parts
    signature = ("runtimes", "opencode", "skill", destination.name)
    if target.is_dir() and (target / "SKILL.md").is_file() and any(
        parts[index:index + 4] == signature for index in range(len(parts) - 3)
    ):
        return True
    if destination.name == "atlas-orchestrator" and target.is_dir() and (target / "plugin.json").is_file():
        return True
    return False


def _safe_destination(destination: Path, home: Path, workspace: Path | None = None) -> bool:
    """Reject an adapter destination reached through an unowned parent link."""
    target_root = None
    roots = (home, workspace) if workspace is not None else (home,)
    for root in roots:
        try:
            destination.relative_to(root)
            target_root = root
            break
        except ValueError:
            continue
    if target_root is None:
        return False
    parent = destination.parent
    while parent != target_root:
        if parent.is_symlink():
            return False
        parent = parent.parent
    return not target_root.is_symlink()


def _validate_links(specs: dict[str, list[tuple[Path, Path]]], home: Path, workspace: Path | None = None) -> None:
    """Fail before mutation when a user already owns a host destination."""
    missing, conflicts = [], []
    for entries in specs.values():
        for source, destination in entries:
            if not _safe_destination(destination, home, workspace):
                conflicts.append(str(destination) + " (unowned parent path)")
            elif not source.exists():
                missing.append(str(source))
            elif (destination.exists() or destination.is_symlink()) and not (
                _is_managed_link(destination, source) or _is_adoptable_atlas_link(destination, source)):
                conflicts.append(str(destination))
    if missing:
        raise ValueError("adapter sources missing from checkout: " + ", ".join(sorted(missing)))
    if conflicts:
        raise ValueError("refusing to overwrite existing host paths: " + ", ".join(sorted(conflicts)))


def _validate_destination_parents(specs: dict[str, list[tuple[Path, Path]]], home: Path, workspace: Path | None = None) -> None:
    bad = [str(destination) for entries in specs.values() for _, destination in entries
           if not _safe_destination(destination, home, workspace)]
    if bad:
        raise ValueError("refusing unowned parent paths: " + ", ".join(sorted(bad)))


def _write_json(path: Path, value: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix="." + path.name + ".", delete=False) as handle:
        handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
        temporary = Path(handle.name)
    try:
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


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
            if _is_managed_link(destination, source) or _is_adoptable_atlas_link(destination, source):
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(source, target_is_directory=source.is_dir())
            installed.append(str(destination))
    return installed


def _validate_catalogue(checkout: Path) -> None:
    """Refuse a modern checkout whose tracked adapter catalogue is incomplete."""
    if not (checkout / "references" / "skill-registry.json").is_file():
        return  # minimal historical fixture/legacy checkout; no catalogue contract existed.
    for host in ("codex", "opencode"):
        root = checkout / "runtimes" / host / "catalogue"
        receipt = root / ".atlas-catalogue.json"
        try:
            value = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("missing or unreadable %s catalogue receipt: %s" % (host, exc)) from exc
        if value.get("package_count") != CATALOGUE_PACKAGES or value.get("expanded_skill_count") != CATALOGUE_SKILLS:
            raise ValueError("invalid %s catalogue receipt counts" % host)
        if len([entry for entry in root.iterdir() if entry.is_dir()]) != CATALOGUE_PACKAGES:
            raise ValueError("incomplete %s catalogue package tree" % host)
        if len(list(root.rglob("SKILL.md"))) != CATALOGUE_SKILLS:
            raise ValueError("incomplete %s catalogue skill tree" % host)


def _checkout(ref: str, checkout: Path, repository: str | None = None,
              quiet: bool = False) -> str | None:
    repository = repository or REPO
    if not ref or ref.startswith("-"):
        raise ValueError("Git ref must be a non-option revision")
    if checkout.exists():
        if _git_output(["git", "-C", str(checkout), "status", "--porcelain"]):
            raise ValueError("managed checkout is dirty; refusing to overwrite it")
        previous = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        _run(["git", "-C", str(checkout), "fetch", "--tags", "origin"], quiet)
    else:
        previous = None
        _run(["git", "clone", "--no-checkout", repository, str(checkout)], quiet)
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
    _run(["git", "-C", str(checkout), "checkout", "--detach", target], quiet)
    return previous


def _receipt_path(home: Path) -> Path:
    """The plugin-root receipt the host bootstraps will read for ``home``.

    For the real home this is ``pluginroot.receipt_path()`` (``$XDG_DATA_HOME`` when
    absolute), so writer and reader agree; a scoped ``--home`` gets its own
    ``<home>/.local/share``, never the operator's real receipt.
    """
    if home.resolve() == Path.home().resolve():
        return pluginroot.receipt_path()
    return pluginroot.receipt_path(home / ".local" / "share")


def apply(home: Path, ref: str, repository: str | None = None,
          hosts: tuple[str, ...] | None = None,
          workspace: Path | None = None) -> dict[str, object]:
    """Explicitly install/update after all pre-existing host paths are checked."""
    repository = repository or REPO
    selected = _selected_hosts(hosts)
    p, checkout = paths(home), Path(paths(home)["checkout"])
    state_path, specs = Path(p["state"]), {host: values for host, values in
        _link_specs(home, checkout, workspace).items() if host in selected}
    for managed in (checkout, state_path, Path(p["backups"])):
        if not _safe_destination(managed, home):
            raise ValueError("refusing managed path through unowned parent: " + str(managed))
    _validate_destination_parents(specs, home, workspace)
    if checkout.exists():
        _validate_links(specs, home, workspace)
    installed: list[str] = []
    receipt = _receipt_path(home)
    original_state = {path: path.read_bytes() if path.exists() else None
                      for path in (state_path, receipt)}
    host_state = _host_snapshot(home)
    previous: str | None = None
    created_checkout = not checkout.exists()
    try:
        checkout.parent.mkdir(parents=True, exist_ok=True)
        previous = _checkout(ref, checkout, repository)
        _validate_catalogue(checkout)
        # Clone/update may introduce agents absent from the previous checkout.
        specs = {host: values for host, values in _link_specs(home, checkout, workspace).items()
                 if host in selected}
        _validate_links(specs, home, workspace)
        backup = _backup_state(state_path, Path(p["backups"]))
        _install_links(specs, installed)
        if "opencode" in selected:
            # A5 (#33): the OpenCode INIT reads its plugin root from this receipt,
            # never from the target repository's working directory.
            pluginroot.register("opencode", checkout, data_home=receipt.parent.parent)
        current = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        commands = {host: commands for host, commands in _host_commands(
            checkout, update=original_state[state_path] is not None).items() if host in selected}
        state: dict[str, object] = {"checkout": str(checkout), "previous": previous, "current": current,
            "ref": ref, "backup": backup, "links": installed, "host_commands": commands, "status": "installing"}
        _write_json(state_path, state)  # durable recovery record precedes host CLI
        for host in selected:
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
        if created_checkout and checkout.exists():
            # The target was validated under the managed root above and was
            # created by this transaction. Never leave a half-cloned checkout
            # that would make a corrected retry look like a dirty install.
            shutil.rmtree(checkout)
        raise


def rollback(home: Path, workspace: Path | None = None) -> dict[str, object]:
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
    introduced = {destination: source for entries in _link_specs(home, checkout, workspace).values()
                  for source, destination in entries if str(destination) in state.get("links", [])
                  and _is_managed_link(destination, source)}
    removed: dict[Path, Path] = {}
    installed: list[str] = []
    try:
        _run(["git", "-C", str(checkout), "checkout", "--detach", str(previous)])
        specs = _link_specs(home, checkout, workspace)
        _validate_links(specs, home, workspace)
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
        for entries in _link_specs(home, checkout, workspace).values():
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
    parser.add_argument("--workspace", default=None,
                        help="optional workspace directory for project-local plugins (e.g. Antigravity)")
    parser.add_argument("--repo", default=REPO,
                        help="Git repository URL or local path (default: official Atlas repository)")
    parser.add_argument("--hosts", nargs="+", choices=("claude", "codex", "opencode", "antigravity", "agy"),
                        help="limit apply/plan to these hosts")
    args = parser.parse_args(argv)
    home = Path(args.home)
    workspace = Path(args.workspace) if args.workspace else None
    ref = args.ref or ("main" if args.channel == "development" else "stable")
    selected = tuple(args.hosts) if args.hosts else None
    if args.action == "plan":
        result = plan(home, ref, args.repo, selected, workspace=workspace) if workspace else plan(home, ref, args.repo, selected)
    elif args.action == "apply":
        result = apply(home, ref, args.repo, selected, workspace=workspace) if workspace else apply(home, ref, args.repo, selected)
    else:
        result = rollback(home, workspace=workspace) if workspace else rollback(home)
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
