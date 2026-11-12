"""Dry-run-first, reversible installation manager for Atlas host adapters.

Only the checkout under ``~/.local/share/atlas-orchestrator`` is owned by this
tool. Host files are links into that checkout and are created only when their
destination is absent; a user's existing file is never replaced. Claude's
configuration remains owned by its CLI, invoked only by explicit ``apply``.

Antigravity (A10, #38) is installed NATIVELY: ``agy plugin install
<checkout>/dist/antigravity``, so the install appears in ``agy plugin list`` and
the plugin-root receipt names the copy agy reports. Releases up to v4.9.0 made a
bare symlink at that same destination, which agy neither lists nor installs over
(measured, agy 1.5.2: "refusing symlinked destination"). That symlink is moved
into a recorded backup -- never deleted -- only after ``scripts/ownership.py``
proves Atlas made it; an unproven path is left exactly as found, reported as
unowned, and the command exits 3 while the other selected hosts still install.
Rollback restores the previous state (the symlink, a previous native copy, or
nothing), and an apply whose bundle equals the installed copy changes nothing.

Naming: "install receipt" / ``state_path`` is
``~/.local/share/atlas-orchestrator/install.json`` (what the ownership proof
reads); "root receipt" / ``root_receipt`` is
``~/.local/share/atlas-orchestrator/plugin-roots.json`` (A5).
The Antigravity record is journalled into the install receipt before the symlink
moves. Restores are decided from the FILESYSTEM (what the destination and the
backup hold), never from how far an earlier run got, so they are idempotent and
safe after a crash. A restore that set anything aside or did not finish is kept
in the install receipt under ``antigravity_recovery`` (on top of the receipt that
is true for the restored HEAD), and the next ``apply``/``rollback`` finishes it.

B10 installer fixes. Codex is installed through its native plugin ONLY (no
``~/.codex/skills`` links: with both, Codex listed every Atlas skill twice). The
install receipt records the hosts an apply covered (``hosts``) and ``rollback`` acts
on those alone. A rollback journals every move, link and unlink before making it
(``_RollbackJournal``) and undoes them all if any later step fails, so it either
completes or leaves the install exactly as it was; an interrupted one is undone and
retried by the next ``apply``/``rollback`` (``_reconcile``).
"""
from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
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
from scripts import ownership, pluginroot  # noqa: E402


REPO = "https://github.com/null0xxx/atlas-orchestrator.git"
PLUGIN = "atlas-orchestrator@atlas-orchestrator"
#: The only skills Atlas publishes on any host (B9, #48). The old vendored catalogue
#: and the native ``grill-me``/``grilling`` overrides are gone; an install made before
#: B9 is migrated by the receipt-proven prune below, never by name.
SKILLS = ("atlas", "atlas-weave", "atlas-resume")
AGY_PLUGIN = "atlas-orchestrator"
AGY_BUNDLE = ("dist", "antigravity")
EXIT_UNOWNED = 3
#: Stamped into every install receipt this version writes; data only (releases up
#: to v4.9.0 wrote none). It does NOT gate the legacy anchor: the fixed Antigravity
#: destination is provable with ANY fully valid receipt (B1), except while a
#: standing refusal (``antigravity.action == "blocked"`` naming the path) is
#: recorded -- then only ``apply --adopt-antigravity-link`` lifts it (NEW-A).
RECEIPT_FORMAT = 2


def paths(home: Path) -> dict[str, str]:
    base = home / ".local" / "share" / "atlas-orchestrator"
    return {"checkout": str(base / "current"), "state": str(base / "install.json"),
            "backups": str(base / "backups"), "claude": str(home / ".claude"),
            "codex": str(home / ".codex"), "opencode": str(home / ".config" / "opencode"),
            "antigravity": str(home / ".gemini" / "config" / "plugins" / "atlas-orchestrator")}


def _link_specs(home: Path, checkout: Path, workspace: Path | None = None) -> dict[str, list[tuple[Path, Path]]]:
    specs = {
        # Codex (B10 fix): the native plugin (`codex plugin add`, below) is the ONE route.
        # It copies the whole checkout into ~/.codex/plugins/cache/... and lists each skill
        # as `atlas-orchestrator:<name>` with its pluginId; it re-copies on every `plugin
        # add`, even at an unchanged version (measured, codex-cli 0.167.0-alpha.4.1). Links
        # in ~/.codex/skills/ made every Atlas skill appear a second time (pluginId null),
        # so none are made; an older install's links are pruned under ownership proof.
        "codex": [],
        "opencode": [
            (source, home / ".config" / "opencode" / "agent" / source.name)
            for source in sorted((checkout / "runtimes" / "opencode" / "agent").glob("*.md"))
        ] + [(checkout / "runtimes" / "opencode" / "skill" / skill,
              home / ".config" / "opencode" / "skills" / skill) for skill in SKILLS
             if (checkout / "runtimes" / "opencode" / "skill" / skill).exists()],
        # The global Antigravity plugin is a native agy install (see
        # _antigravity_preflight), not a link; only the opt-in workspace link remains.
        "antigravity": [],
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


def _skill_summary(checkout: Path) -> dict[str, int]:
    """Host-visible Atlas skills the inspected checkout ships (B9: only the three)."""
    shipped = {host: sorted(skill for skill in SKILLS
                            if (checkout / "runtimes" / host / "skill" / skill / "SKILL.md").is_file())
               for host in ("codex", "opencode")}
    return {"codex_plugin_skills": len(shipped["codex"]),
            "opencode_skill_links": len(shipped["opencode"]),
            "skills": shipped["opencode"]}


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
            specs = {host: [(source.relative_to(checkout), destination) for source, destination in pairs]
                     for host, pairs in _link_specs(home, checkout, workspace).items()}
            return specs, {"state": "verified", "revision": _git_output(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"]), **_skill_summary(checkout)}
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        return None, {"state": "deferred", "reason": str(detail).strip(),
                      "codex_plugin_skills": "unknown", "opencode_skill_links": "unknown",
                      "skills": "unknown"}


def _plan_readiness(specs: dict[str, list[tuple[Path, Path]]], home: Path,
                    workspace: Path | None = None,
                    replaceable: set[str] = frozenset()) -> dict[str, object]:
    """Report destination conflicts without requiring projected sources to exist yet.

    ``replaceable`` are destinations holding a proven-owned copy that the prune step
    moves into the backup before linking (B9); they are not conflicts.
    """
    conflicts = []
    for entries in specs.values():
        for source, destination in entries:
            if not _safe_destination(destination, home, workspace):
                conflicts.append(str(destination) + " (unowned parent path)")
            elif str(destination) in replaceable:
                continue
            elif (destination.exists() or destination.is_symlink()) and not (
                    _is_managed_link(destination, source) or _is_adoptable_atlas_link(destination, source)):
                conflicts.append(str(destination))
    return {"state": "ready" if not conflicts else "blocked", "conflicts": sorted(conflicts)}


def plan(home: Path, ref: str, repository: str | None = None,
         hosts: tuple[str, ...] | None = None,
         workspace: Path | None = None, adopt: bool = False) -> dict[str, object]:
    """Describe a target ref without mutating the user's managed checkout or hosts."""
    p, checkout = paths(home), Path(paths(home)["checkout"])
    repository = repository or REPO
    selected = _selected_hosts(hosts)
    inspected, source_summary = _plan_source(home, ref, repository, workspace)
    specs: dict[str, list[tuple[Path, Path]]] = {}
    if inspected is not None:
        # The inspection root is intentionally temporary. Sources in the preview
        # are spelled as apply will spell them below the managed checkout.
        specs = {host: [(checkout / source, destination) for source, destination in pairs]
                 for host, pairs in inspected.items() if host in selected}
    prune_preflight = _prune_preflight(home, selected, checkout)
    new_dest_strs = {str(destination) for host, pairs in specs.items()
                     if host in selected for _, destination in pairs}
    if inspected is not None:
        prune_removals, prune_unowned, prune_reasons = _prune_partition(
            prune_preflight["proofs"], new_dest_strs)
        prune_status = "failed" if prune_unowned else "ok"
    else:
        # Without the target's link set nothing can be called obsolete or replaceable.
        prune_removals, prune_unowned, prune_reasons, prune_status = [], [], {}, "deferred"
    # A failed prune step moves nothing, so its owned copies stay in the way.
    replaceable = set(prune_removals) if prune_status == "ok" else set()
    readiness = (_plan_readiness(specs, home, workspace, replaceable=replaceable)
                 if inspected is not None else {"state": "deferred", "conflicts": []})
    commands = _host_commands(checkout, update=Path(p["state"]).exists())
    hosts_view: dict[str, dict[str, object]] = {
        host: {"commands": commands[host], "link_state": readiness["state"], "links": [
            {"source": str(source), "destination": str(destination)} for source, destination in specs.get(host, [])]}
        for host in selected}

    for host in selected:
        if host in ("codex", "opencode"):
            hroot = home / (".codex" if host == "codex" else ".config/opencode")
            hrem = [p for p in prune_removals if ownership._inside(Path(p), hroot)]
            hun = [p for p in prune_unowned if ownership._inside(Path(p), hroot)]
            hosts_view[host]["prune"] = {
                "removals": hrem,
                "unowned": hun,
                "reasons": {p: prune_reasons[p] for p in hrem + hun if p in prune_reasons},
            }
    if "antigravity" in hosts_view:
        native = _antigravity_preflight(home, workspace, adopt=adopt)
        native["command"] = ["agy", "plugin", "install", str(checkout.joinpath(*AGY_BUNDLE))]
        hosts_view["antigravity"]["native"] = native
    return {"repository": repository, "ref": ref, "paths": p, "source": source_summary,
            "deployment": readiness, "hosts": hosts_view,
            "prune": {"removals": prune_removals, "unowned": prune_unowned,
                      "reasons": prune_reasons, "status": prune_status},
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
        # Codex refuses a CODEX_HOME that does not exist (measured, 0.167), and since
        # the B10 fix Atlas makes no link that would have created it.
        (home / ".codex").mkdir(parents=True, exist_ok=True)
    subprocess.run(args, check=True, env=env)


def _host_output(args: list[str], home: Path) -> str:
    """Run a host CLI under ``home`` and return its stdout (read-only queries)."""
    env = os.environ.copy()
    env.update(HOME=str(home), CLAUDE_CONFIG_DIR=str(home / ".claude"))
    return subprocess.run(args, check=True, env=env, text=True,
                          stdout=subprocess.PIPE).stdout


def _agy_entry(home: Path) -> dict[str, object] | None:
    """The ``agy plugin list --json`` entry for Atlas, or None when agy lists none."""
    listed = json.loads(_host_output(["agy", "plugin", "list", "--json"], home) or "[]")
    if not isinstance(listed, list):
        raise ValueError("agy plugin list --json did not return a list")
    for entry in listed:
        if isinstance(entry, dict) and entry.get("name") == AGY_PLUGIN:
            return entry
    return None


class AntigravityRestoreError(ValueError):
    """The Antigravity destination could not be returned to its recorded state.

    Raised BEFORE anything is changed when the evidence to restore from is gone
    (for example the backup no longer holds the recorded symlink), or after a
    move failed. The record stays in the install receipt under
    ``antigravity_recovery`` so ``apply`` or ``rollback`` can finish it later.
    """


class AntigravityUntouchedError(ValueError):
    """The destination changed after its proof; it was left (or put back) as found.

    Nothing of Atlas's is at the destination or in the backup, so there is nothing
    to restore -- a restore would otherwise read the user's path as damage.
    """


#: Record actions that changed (or will change) the Antigravity destination.
_AGY_MUTATING = ("install", "migrate-symlink", "update")


def _antigravity_destination(home: Path) -> Path:
    return Path(paths(home)["antigravity"])


def _record_part(record: dict[str, object], key: str) -> dict[str, object]:
    value = record.get(key)
    if not isinstance(value, dict):
        raise ValueError("install.json Antigravity record has no %r object" % key)
    return value


def _recorded_links(state_path: Path) -> list[str]:
    """``links`` of the install receipt, read tolerantly (the proof judges validity)."""
    try:
        value = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    links = value.get("links") if isinstance(value, dict) else None
    return [item for item in links if isinstance(item, str)] if isinstance(links, list) else []


def _antigravity_host_roots(home: Path, workspace: Path | None,
                            recorded: list[str] | tuple[str, ...] = ()) -> tuple[Path, ...]:
    """Every directory an Atlas receipt may legitimately record a link under.

    A workspace link recorded by an earlier ``apply --workspace OTHER`` is not
    evidence against the receipt: exactly that link's own ``.agents`` directory is
    admitted, so the receipt is not declared suspicious for it. The global
    destination still needs its own proof (``ownership.prove``).
    """
    roots = [home / ".claude", home / ".codex", home / ".config" / "opencode", home / ".gemini"]
    if workspace is not None:
        roots.append(workspace / ".agents")
    for item in recorded:
        link = Path(item)
        if link.is_absolute() and link.parts[-3:] == (".agents", "plugins", AGY_PLUGIN):
            roots.append(link.parent.parent)
    return tuple(dict.fromkeys(roots))


def _tree_digest(root: Path) -> str:
    """Content identity of a plugin tree: relative paths, kinds, bytes, link targets."""
    digest = hashlib.sha256()
    for path in [root] + sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix().encode()
        if path.is_symlink():
            digest.update(b"L" + rel + b"\0" + os.readlink(path).encode() + b"\0")
        elif path.is_dir():
            digest.update(b"D" + rel + b"\0")
        else:
            digest.update(b"F" + rel + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _blocked_record(state_path: Path, destination: Path) -> dict[str, object] | None:
    """The receipt's standing refusal of ``destination``, if any (NEW-A)."""
    receipt = _load_state(state_path) or {}
    record = receipt.get("antigravity")
    if (isinstance(record, dict) and record.get("action") == "blocked"
            and str(destination) in (record.get("unowned") or [])):
        return record
    return None


def _antigravity_preflight(home: Path, workspace: Path | None = None,
                           adopt: bool = False) -> dict[str, object]:
    """Classify the Antigravity destination BEFORE anything is mutated.

    Must run while the managed checkout is still at the revision the install
    receipt records: the ownership proof compares the two. Read-only (plan calls
    it); the only process it may start is ``agy plugin list --json``.

    A refusal PERSISTS (NEW-A): once an apply refused the destination as unowned,
    its receipt records ``antigravity: {action: blocked, unowned: [...]}`` and the
    fixed-destination anchor is withheld -- a later receipt being valid is not
    consent. Only ``adopt`` (``apply --adopt-antigravity-link``) lifts it; the rest
    of the proof still applies and the move is recorded ``adopted_by_flag``.
    """
    destination = _antigravity_destination(home)
    state_path = Path(paths(home)["state"])
    record: dict[str, object] = {"destination": str(destination), "owned": [], "unowned": [],
                                 "conflicts": [], "reasons": {}}

    def refuse(kind: str, reason: str) -> dict[str, object]:
        record.update({"action": "blocked", kind: [str(destination)],
                       "reasons": {str(destination): reason}})
        return record
    if not _safe_destination(destination, home):
        return refuse("conflicts", "unowned parent path")
    if destination.is_symlink():
        blocked = _blocked_record(state_path, destination)
        if blocked is not None and not adopt:
            first = str(blocked.get("first_reason")
                        or (blocked.get("reasons") or {}).get(str(destination), ""))
            record["first_reason"] = first
            return refuse("unowned", "refused by an earlier apply: %s; the refusal stands until "
                          "you confirm the link is Atlas's own: re-run with "
                          "--adopt-antigravity-link" % first)
        proof = ownership.prove(
            destination, state_path, managed_root=paths(home)["checkout"],
            host_roots=_antigravity_host_roots(home, workspace, _recorded_links(state_path)),
            # B1: every release up to v4.9.0 rewrote `links` on each apply, and any
            # later apply of any host (A10 included) writes a receipt without this
            # link. Atlas's own fixed destination is therefore offered unless an
            # earlier refusal stands (above); the rest of the proof (valid receipt,
            # HEAD, managed root, no symlinked parent, strict resolution inside the
            # checkout) still applies.
            legacy_paths=(destination,))
        if not proof.owned:
            record["first_reason"] = proof.reason
            return refuse("unowned", proof.reason)
        record.update(action="migrate-symlink", owned=[str(destination)],
                      reasons={str(destination): proof.reason})
        if blocked is not None:
            record["adopted_by_flag"] = True
        return record
    if not destination.exists():
        record["action"] = "install"
        return record
    if destination.is_dir():
        try:
            entry = _agy_entry(home)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            return refuse("conflicts", "cannot confirm with agy plugin list: %s" % exc)
        if entry is not None and Path(str(entry.get("path", ""))) == destination:
            record["action"] = "update"
            return record
    return refuse("conflicts", "exists and is not an agy-installed %s plugin" % AGY_PLUGIN)


def _antigravity_backup_dir(backups: Path, label: str = "antigravity") -> Path:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate, number = backups / ("%s-%s" % (stamp, label)), 1
    while candidate.exists() or candidate.is_symlink():
        candidate, number = backups / ("%s-%d-%s" % (stamp, number, label)), number + 1
    return candidate


def _prune_backup_dir(backups: Path) -> Path:
    return _antigravity_backup_dir(backups, label="prune")


#: A proof reason that says the RECEIPT proves nothing (as opposed to "this path is
#: not Atlas's"). Such a path is listed as unowned and fails the prune step.
_RECEIPT_PROBLEM = ("missing receipt", "suspicious receipt")


def _known_atlas_skills(checkout: Path) -> set[str]:
    """Skill names the PRE-apply checkout may have installed, to list as candidates.

    Read from the managed checkout BEFORE ``apply`` moves it. A checkout older than B9
    (#48) still carries the retired catalogue's registry and adapter tree; their names
    let a host entry that no receipt records still be LISTED (for example as unowned
    when the receipt is missing). A name never proves ownership: ``ownership.prove``
    decides every candidate, and an unrecorded entry is never moved.
    """
    skills = set(SKILLS)
    registry = checkout / "references" / "skill-registry.json"
    if registry.is_file():
        try:
            data = json.loads(registry.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("skills"), list):
                for item in data["skills"]:
                    if isinstance(item, dict) and isinstance(item.get("name"), str):
                        skills.add(item["name"])
        except (OSError, ValueError):
            pass
    for host in ("codex", "opencode"):
        for tree in ("catalogue", "skill"):
            root = checkout / "runtimes" / host / tree
            if root.is_dir():
                skills.update(entry.name for entry in root.iterdir() if entry.is_dir())
    return skills


def _copy_receipt_marker(path: Path) -> dict[str, str] | None:
    """``{path, sha256}`` of the copy installer's receipt, or None when unreadable."""
    try:
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    except OSError:
        return None


def _consumed_copy_receipt(state_path: Path, copy_receipt: Path) -> dict[str, str] | None:
    """The marker when an earlier successful apply already migrated THIS copy receipt.

    A copy installation is migrated once: the apply whose prune step ran on a valid
    copy receipt records its ``{path, sha256}`` under ``prune.copy_receipt``. After
    that the receipt names a revision the managed checkout has left, so it would read
    as suspicious on every later apply and fail it for ever, although it has nothing
    left to prove. A receipt with the same bytes is therefore skipped; a changed one
    (the copy installer ran again) is judged in full. Rollback restores the pre-apply
    install receipt, which carries no marker, so the copies it restores are provable.
    """
    state = _load_state(state_path)
    marker = _copy_receipt_marker(copy_receipt)
    if not state or state.get("status") != "installed" or marker is None:
        return None
    recorded = state.get("prune", {}).get("copy_receipt") if isinstance(state.get("prune"), dict) else None
    return marker if recorded == marker else None


def _prune_preflight(home: Path, selected: tuple[str, ...], checkout: Path) -> dict[str, object]:
    state_path = Path(paths(home)["state"])
    copy_receipt = home / ".local" / "share" / "atlas-orchestrator" / "opencode-install.json"
    host_roots = (home / ".claude", home / ".codex", home / ".config" / "opencode",
                  home / ".local" / "share" / "atlas-orchestrator")
    known_skills = _known_atlas_skills(checkout)
    consumed = _consumed_copy_receipt(state_path, copy_receipt) if "opencode" in selected else None
    use_copy_receipt = "opencode" in selected and consumed is None and copy_receipt.is_file()

    candidates: list[Path] = []
    receipt_problems: dict[str, str] = {}

    if "codex" in selected:
        codex_root = home / ".codex"
        codex_skills = codex_root / "skills"
        for item in _recorded_links(state_path):
            p = Path(item)
            if ownership._inside(p, codex_root) and p not in candidates:
                candidates.append(p)
        if codex_skills.is_dir():
            for entry in codex_skills.iterdir():
                if entry.name in known_skills and entry not in candidates:
                    candidates.append(entry)

    if "opencode" in selected:
        opencode_root = home / ".config" / "opencode"
        opencode_skills = opencode_root / "skills"
        opencode_agent = opencode_root / "agent"
        opencode_agents = opencode_root / "agents"
        for item in _recorded_links(state_path):
            p = Path(item)
            if ownership._inside(p, opencode_root) and p not in candidates:
                candidates.append(p)
        if use_copy_receipt:
            try:
                cval = json.loads(copy_receipt.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cval = {}
            if isinstance(cval, dict):
                for key in ("skills", "agents"):
                    entries = cval.get(key, [])
                    for s in entries if isinstance(entries, list) else []:
                        if isinstance(s, dict) and isinstance(s.get("path"), str):
                            sp = Path(s["path"])
                            if sp not in candidates:
                                candidates.append(sp)
        if opencode_skills.is_dir():
            for entry in opencode_skills.iterdir():
                if entry.name in known_skills and entry not in candidates:
                    candidates.append(entry)
        known_agents = set()
        for adir in (checkout / "runtimes" / "opencode" / "agent", checkout / "agents"):
            if adir.is_dir():
                known_agents.update(entry.name for entry in adir.glob("*.md"))
        for adir in (opencode_agent, opencode_agents):
            if adir.is_dir():
                for entry in adir.iterdir():
                    if entry.name.endswith(".md") and entry.name in known_agents and entry not in candidates:
                        candidates.append(entry)

    proofs: dict[str, ownership.Proof] = {}
    for candidate in candidates:
        if not (candidate.exists() or candidate.is_symlink()):
            continue
        cand_str = str(candidate)
        proof = None
        if ownership._inside(candidate, home / ".codex"):
            proof = ownership.prove(candidate, state_path, managed_root=checkout, host_roots=host_roots)
        elif ownership._inside(candidate, home / ".config" / "opencode") or ownership._inside(candidate, home / ".local" / "share" / "atlas-orchestrator"):
            if use_copy_receipt:
                proof = ownership.prove(candidate, copy_receipt, managed_root=checkout, host_roots=host_roots)
                if not proof.owned and not proof.reason.startswith(_RECEIPT_PROBLEM) and state_path.is_file():
                    link_proof = ownership.prove(candidate, state_path, managed_root=checkout, host_roots=host_roots)
                    if link_proof.owned:
                        proof = link_proof
            else:
                proof = ownership.prove(candidate, state_path, managed_root=checkout, host_roots=host_roots)
        if proof is not None:
            proofs[cand_str] = proof
            if proof.reason.startswith(_RECEIPT_PROBLEM):
                receipt_problems[cand_str] = proof.reason

    copy_marker = consumed or (_copy_receipt_marker(copy_receipt) if use_copy_receipt else None)
    return {
        "proofs": proofs,
        "receipt_problems": receipt_problems,
        "host_roots": host_roots,
        "copy_receipt": copy_marker,
    }


def _prune_partition(proofs: dict[str, ownership.Proof],
                     new_dest_strs: set[str]) -> tuple[list[str], list[str], dict[str, str]]:
    """Split the preflight proofs into (removals, unowned, reasons). Pure over the proofs.

    - removals: OWNED paths that this release does not link (obsolete -- the old
      catalogue, the retired overrides, copied agents), plus an owned COPY (a real
      file or directory, never a symlink) at a destination this release links: the
      copy installer's native copies, replaced by links (B9, #48).
    - unowned: paths whose receipt proves nothing (missing or suspicious). Any of them
      fails the prune step, and then nothing at all is moved.
    - a link at a destination this release links is the link installer's business
      (kept, or refused as a conflict) and is not judged here; every other unowned
      path is not Atlas's and is kept, with its reason.
    """
    removals: list[str] = []
    unowned: list[str] = []
    reasons: dict[str, str] = {}
    for path, proof in proofs.items():
        candidate = Path(path)
        if path in new_dest_strs and (candidate.is_symlink() or not candidate.exists()):
            continue
        reasons[path] = proof.reason
        if proof.owned:
            removals.append(path)
        elif proof.reason.startswith(_RECEIPT_PROBLEM):
            unowned.append(path)
    return removals, unowned, reasons


def _prune_execute(home: Path, selected: tuple[str, ...], new_dest_strs: set[str],
                   preflight: dict[str, object], backups: Path) -> dict[str, object]:
    proofs: dict[str, ownership.Proof] = preflight.get("proofs", {})
    removal_strs, unowned, reasons = _prune_partition(proofs, new_dest_strs)
    removals = [Path(p) for p in removal_strs]

    if unowned:
        return {
            "status": "failed",
            "removed": [],
            "unowned": unowned,
            "reasons": reasons,
            "backup": None,
        }

    record: dict[str, object] = {"status": "ok", "removed": [], "unowned": [],
                                 "reasons": reasons, "backup": None}
    if preflight.get("copy_receipt"):
        # The copy installation is migrated by this apply (see _consumed_copy_receipt).
        record["copy_receipt"] = preflight["copy_receipt"]
    if not removals:
        return record

    backup_dir = _prune_backup_dir(backups)
    backup_dir.mkdir(parents=True, exist_ok=True)
    manifest_entries = []
    removed_paths = []
    manifest_file = backup_dir / "manifest.json"

    for path in removals:
        if not (path.exists() or path.is_symlink()):
            continue
        dest_backup = backup_dir / path.name
        counter = 1
        while dest_backup.exists() or dest_backup.is_symlink():
            dest_backup = backup_dir / f"{path.name}-{counter}"
            counter += 1
        is_sym = path.is_symlink()
        _move(path, dest_backup)
        removed_paths.append(str(path))
        manifest_entries.append({
            "original": str(path),
            "backup": str(dest_backup),
            "is_symlink": is_sym,
        })
        _write_json(manifest_file, {
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            "removals": manifest_entries,
        })

    record.update(removed=removed_paths, backup=str(backup_dir))
    return record


def _prune_restore(prune_record: dict[str, object] | None, move=None) -> list[str]:
    """Put the entries a prune step moved back where they were; return their paths.

    ``move`` performs every rename (default ``_move``); rollback passes its journal's
    ``move`` so each rename is recorded BEFORE it happens and can be undone.
    """
    move = move or _move
    if not isinstance(prune_record, dict) or not prune_record.get("backup"):
        return []
    backup_dir = Path(str(prune_record["backup"]))
    manifest_file = backup_dir / "manifest.json"
    if not manifest_file.is_file():
        return []
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    restored: list[str] = []
    for item in manifest.get("removals", []):
        orig = Path(item["original"])
        backup = Path(item["backup"])
        is_sym = item.get("is_symlink", False)
        if not (backup.exists() or backup.is_symlink()):
            continue
        orig.parent.mkdir(parents=True, exist_ok=True)
        if orig.exists() or orig.is_symlink():
            if is_sym and orig.is_symlink():
                try:
                    if os.readlink(orig) == os.readlink(backup):
                        restored.append(str(orig))
                        continue
                except OSError:
                    pass
            aside = backup_dir / f"conflict-{orig.name}"
            cnt = 1
            while aside.exists() or aside.is_symlink():
                aside = backup_dir / f"conflict-{cnt}-{orig.name}"
                cnt += 1
            move(orig, aside)
        move(backup, orig)
        restored.append(str(orig))
    return restored


class _RollbackJournal:
    """Append-only record of every filesystem change one rollback makes (B10 fix).

    Each entry is written and fsync'd BEFORE its change, so after a failure or a
    SIGKILL the journal lists every change that may have happened, and
    :func:`_undo_journal` returns the filesystem to its pre-rollback state from it.
    Three kinds: ``move`` (a rename, never a delete), ``link`` (a symlink this rollback
    created) and ``unlink`` (a symlink this rollback removed, with its target so it can
    be re-made). Right after making a link, a ``link-identity`` entry records its
    ``(st_dev, st_ino, st_ctime_ns)``: the undo removes only that very link, never a
    same-target replacement. The inode number alone is NOT an identity: ext4 hands the
    freed inode of a just-unlinked symlink to the next one created (measured: 200 of 200
    unlink/re-make pairs on ext4, 0 on tmpfs), so a replacement made after the unlink
    would match it. The change time tells them apart once the filesystem's timestamp has
    ticked between the two creations; a replacement made inside one tick of the original
    (nanoseconds to a jiffy on ext4 with large inodes; a whole second on ext4 with
    128-byte inodes or any other 1-second-timestamp filesystem)
    is indistinguishable and is treated as ours. A ``ctime_ns`` that is present but not
    an int makes the journal unreadable. A journal written before ``ctime_ns`` was
    recorded compares ``(st_dev, st_ino)`` only. (Killed between the two writes, only
    the target string identifies it.)
    An ``undone`` entry, written AFTER an undo step, names the entry it reversed, so an
    undo that is itself interrupted resumes where it stopped. The file is created
    (empty) BEFORE the ``rolling-back`` install receipt names it, so a missing journal
    always means a lost one. Journals of completed rollbacks stay in ``backups/`` and
    accumulate, as the other backups do; nothing reads them again.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def create(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "xb") as handle:
            os.fsync(handle.fileno())

    def record(self, entry: dict[str, object]) -> int:
        """Append ``entry``; return its 1-based line number (its index)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a+b") as handle:
            handle.seek(0)
            data = handle.read()
            if data and not data.endswith(b"\n"):
                # A write a crash cut short (its change never ran): drop the torn
                # tail first, so it cannot run into this entry's line.
                data = data[:data.rfind(b"\n") + 1]
                handle.truncate(len(data))
            handle.write((json.dumps(entry, sort_keys=True) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        return data.count(b"\n") + 1

    def move(self, source: Path, destination: Path) -> None:
        self.record({"op": "move", "from": str(source), "to": str(destination)})
        _move(source, destination)

    def link(self, destination: Path, source: Path) -> None:
        index = self.record({"op": "link", "path": str(destination), "target": str(source)})
        destination.symlink_to(source, target_is_directory=source.is_dir())
        made = os.lstat(destination)
        self.record({"op": "link-identity", "index": index, "dev": made.st_dev,
                     "ino": made.st_ino, "ctime_ns": made.st_ctime_ns})

    def unlink(self, destination: Path) -> None:
        self.record({"op": "unlink", "path": str(destination),
                     "target": os.readlink(destination), "directory": destination.is_dir()})
        destination.unlink()


_JOURNAL_KEYS = {"move": ("from", "to"), "link": ("path", "target"),
                 "unlink": ("path", "target")}


def _read_journal(path: Path) -> list[tuple[int, dict[str, str]]]:
    """The journal's changes not yet undone, as ``(index, entry)`` in write order.

    Every entry ends with a newline, written last, so a tail without one is a write
    the crash cut short (its change never ran) and is dropped; any complete line
    that is not an entry is refused, and nothing is undone."""
    try:
        text = path.read_bytes().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return []
    lines = text.split("\n")[:-1]  # the last piece is "" or a torn tail
    changes: list[tuple[int, dict[str, str]]] = []
    undone: set[int] = set()
    identity: dict[int, tuple[int, ...]] = {}
    for number, line in enumerate(lines, 1):
        try:
            entry = json.loads(line)
            op = entry.get("op") if isinstance(entry, dict) else None
            if op == "undone" and isinstance(entry.get("index"), int):
                undone.add(entry["index"])
                continue
            if op == "link-identity" and all(isinstance(entry.get(k), int)
                                             for k in ("index", "dev", "ino")):
                if "ctime_ns" in entry:
                    # present but malformed is unreadable, never the weaker (dev, ino) check
                    ctime = entry["ctime_ns"]
                    if not isinstance(ctime, int) or isinstance(ctime, bool):
                        raise ValueError("not a journal entry")
                    identity[entry["index"]] = (entry["dev"], entry["ino"], ctime)
                else:  # a journal written before ctime_ns was recorded
                    identity[entry["index"]] = (entry["dev"], entry["ino"])
                continue
            keys = _JOURNAL_KEYS.get(op)
            if keys is None or not all(isinstance(entry.get(key), str) for key in keys):
                raise ValueError("not a journal entry")
        except ValueError:
            raise ValueError("rollback journal %s is unreadable at line %d; nothing was undone"
                             % (path, number)) from None
        changes.append((number, entry))
    return [(index, dict(entry, identity=list(identity[index])) if index in identity else entry)
            for index, entry in changes if index not in undone]


def _undo_journal(path: Path) -> None:
    """Undo the journalled changes, newest first, each decided from the FILESYSTEM.

    Resumable: every reversed change is marked ``undone`` in the journal, and the one
    in flight when a crash hit is recognised from the filesystem (already reversed, or
    never made), so running this again finishes the job. Nothing is deleted except a
    symlink this same rollback created. A state that matches neither side stops the
    undo with ``ValueError`` before anything older is touched; the journal is kept.
    """
    journal = _RollbackJournal(path)
    for index, entry in reversed(_read_journal(path)):
        op = entry["op"]
        if op == "move":
            source, destination = Path(entry["from"]), Path(entry["to"])
            there, back = os.path.lexists(destination), os.path.lexists(source)
            if there and not back:
                source.parent.mkdir(parents=True, exist_ok=True)
                _move(destination, source)
            elif not (back and not there):  # back-and-not-there: never made, or reversed
                raise ValueError("cannot undo the move of %s to %s: %s; nothing older was "
                                 "undone" % (source, destination,
                                             "both exist" if there else "neither exists"))
        else:
            link, target = Path(entry["path"]), entry["target"]
            is_ours = link.is_symlink() and os.readlink(link) == target
            if op == "link" and is_ours and "identity" in entry:
                made = os.lstat(link)
                # a legacy two-field identity compares (dev, ino) only
                is_ours = ([made.st_dev, made.st_ino, made.st_ctime_ns][:len(entry["identity"])]
                           == entry["identity"])
                if not is_ours:
                    raise ValueError("cannot undo the link %s: it is not the link this "
                                     "rollback made (replaced, or its metadata changed, "
                                     "since); move it aside and the next apply or "
                                     "rollback finishes the undo" % link)
            if op == "link" and is_ours:
                link.unlink()
            elif op == "link" and os.path.lexists(link):
                raise ValueError("cannot undo the link %s: it no longer points to %s"
                                 % (link, target))
            elif op == "unlink" and not os.path.lexists(link):
                link.symlink_to(target, target_is_directory=bool(entry.get("directory")))
            elif op == "unlink" and not is_ours:
                raise ValueError("cannot re-make the link %s: the path is occupied" % link)
        journal.record({"op": "undone", "index": index})


def _antigravity_prepare(home: Path, checkout: Path, preflight: dict[str, object],
                         root_receipt: Path,
                         prior: dict[str, object] | None = None,
                         pre_revision: str | None = None) -> dict[str, object]:
    """Decide, without mutating, what apply will do; the record is journalled first.

    ``prior`` is the previous apply's record. When this apply changes nothing it is
    carried forward -- with the revision that preceded the migration -- so apply,
    apply, rollback still undoes the migration and the code it served.
    """
    bundle = checkout.joinpath(*AGY_BUNDLE)
    record = dict(preflight, bundle=str(bundle), root=None, pre_revision=pre_revision,
                  previous={"kind": "absent", "backup": None})
    try:
        previous_root = json.loads(root_receipt.read_text(encoding="utf-8")).get("antigravity")
    except (OSError, ValueError, AttributeError):
        previous_root = None
    record["receipt_previous"] = previous_root if isinstance(previous_root, str) else None
    if record["action"] == "blocked":
        return record
    if not (bundle / ".antigravity-plugin" / "plugin.json").is_file():
        raise ValueError("the selected ref has no Antigravity bundle at %s" % bundle)
    destination = Path(str(record["destination"]))
    backups = Path(paths(home)["backups"])
    if record["action"] == "migrate-symlink":
        if not destination.is_symlink():
            # Swapped between the proof and now (the backup of the receipt and the
            # Git update ran in between): nothing of Atlas's to move.
            raise AntigravityUntouchedError("%s changed after its ownership was proven; "
                                            "nothing was moved" % destination)
        record["previous"] = {"kind": "symlink", "target": os.readlink(destination),
                              "resolved": str(destination.resolve(strict=True)),
                              "backup": str(_antigravity_backup_dir(backups) / AGY_PLUGIN)}
    elif record["action"] == "update":
        digest = _tree_digest(destination)
        if digest == _tree_digest(bundle):
            root = str(destination.resolve())
            if prior is not None and prior.get("action") in _AGY_MUTATING and prior.get("root") == root:
                return dict(prior, carried_forward=True)
            record.update(action="unchanged", root=root,
                          previous={"kind": "native", "backup": None, "digest": digest})
        else:
            record["previous"] = {"kind": "native", "digest": digest,
                                  "backup": str(_antigravity_backup_dir(backups) / AGY_PLUGIN)}
    return record


def _antigravity_register(root_receipt: Path, root: str | None) -> None:
    data_home = root_receipt.parent.parent
    if root is None:
        pluginroot.unregister("antigravity", data_home=data_home)
        return
    try:
        pluginroot.register("antigravity", root, data_home=data_home)
    except pluginroot.PluginRootError:
        # A previous root that no longer validates must not stay trusted.
        pluginroot.unregister("antigravity", data_home=data_home)


def _move(source: Path, destination: Path) -> None:
    """Rename ``source`` to an ABSENT ``destination``; never deletes, never merges."""
    if destination.exists() or destination.is_symlink():
        raise ValueError("refusing to move %s onto existing %s" % (source, destination))
    try:
        os.rename(source, destination)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise ValueError("cannot move %s to %s: they are on different filesystems; put "
                             "%s on the same filesystem as %s and retry"
                             % (source, destination, destination.parent, source.parent)) from exc
        raise


def _is_recorded_link(path: Path, previous: dict[str, object]) -> bool:
    try:
        return path.is_symlink() and os.readlink(path) == previous.get("target")
    except OSError:
        return False


def _antigravity_recheck(home: Path, destination: Path, previous: dict[str, object]) -> None:
    """M2: the path about to be moved must still be the link the proof judged."""
    try:
        same = (_safe_destination(destination, home) and _is_recorded_link(destination, previous)
                and str(destination.resolve(strict=True)) == previous["resolved"])
    except OSError:
        same = False
    if not same:
        raise AntigravityUntouchedError("%s changed after its ownership was proven; nothing was moved"
                         % destination)


def _antigravity_execute(home: Path, record: dict[str, object], root_receipt: Path) -> None:
    """Move the proven symlink to its backup (or copy the native tree), then install.

    The record (with the backup path) is already journalled in install.json. A
    restore never trusts how far this got: it reads the destination and the
    backup off the filesystem (``_antigravity_restore``).
    """
    destination = Path(str(record["destination"]))
    previous = _record_part(record, "previous")
    if previous["backup"] is not None:
        backup = Path(str(previous["backup"]))
        backup.parent.mkdir(parents=True, exist_ok=False)
        if previous["kind"] == "symlink":
            _antigravity_recheck(home, destination, previous)
            _move(destination, backup)
            # Verify what was ACTUALLY moved; a swap after the recheck is put back.
            if not _is_recorded_link(backup, previous):
                _move(backup, destination)
                raise AntigravityUntouchedError("%s changed while it was being moved; it was put back and "
                                 "nothing was installed" % destination)
        else:
            shutil.copytree(destination, backup, symlinks=True)
    _host_run(["agy", "plugin", "install", str(record["bundle"])], home)
    entry = _agy_entry(home)
    reported = Path(str(entry.get("path", ""))) if entry else None
    if reported != destination or destination.is_symlink() or not destination.is_dir():
        raise ValueError("agy did not report %s installed at %s (reported: %s)"
                         % (AGY_PLUGIN, destination, reported))
    root = str(pluginroot.validate_root(destination))
    pluginroot.register("antigravity", root, data_home=root_receipt.parent.parent)
    record["root"] = root


def _set_aside(home: Path, record: dict[str, object], destination: Path) -> None:
    """Move whatever occupies ``destination`` into the backups, then deregister it.

    ``agy plugin uninstall`` runs only AFTER the move, with the destination
    absent, so it drops agy's registry entry without deleting the copy (measured,
    agy 1.5.2, isolated HOME: exit 0, ``~/.gemini/config/import_manifest.json``
    cleared). Its
    failure is recorded, not fatal: the filesystem is what the restore restores.
    """
    if not (destination.exists() or destination.is_symlink()):
        return
    aside = _antigravity_backup_dir(Path(paths(home)["backups"]), "antigravity-set-aside")
    aside.mkdir(parents=True)
    _move(destination, aside / AGY_PLUGIN)
    record["set_aside"] = list(record.get("set_aside") or []) + [str(aside / AGY_PLUGIN)]
    try:
        _host_run(["agy", "plugin", "uninstall", AGY_PLUGIN], home)
    except (OSError, subprocess.CalledProcessError) as exc:
        record["warnings"] = list(record.get("warnings") or []) + [
            "agy plugin uninstall failed (agy may still list %s): %s" % (AGY_PLUGIN, exc)]


def _antigravity_restore(home: Path, record: dict[str, object]) -> None:
    """Return the Antigravity destination to the state ``record`` found it in.

    Decided from the FILESYSTEM, never from how far an earlier run got, so it is
    idempotent and safe after a crash at any point:

    - ``symlink``: done if the destination already is the recorded link. Otherwise
      the backup must still hold that link -- if it does not, nothing is touched
      and ``AntigravityRestoreError`` is raised (no uninstall first). Whatever
      occupies the destination is set aside, then the backup is moved back.
    - ``native``: done if the destination's tree digest is the recorded one;
      otherwise the backup must carry that digest and is reinstalled with agy.
    - ``absent``: whatever occupies the destination is set aside.

    Nothing is deleted. Set-aside paths are recorded in ``record["set_aside"]``.
    """
    destination = Path(str(record["destination"]))
    previous = _record_part(record, "previous")
    kind = previous.get("kind")
    backup = Path(str(previous["backup"])) if previous.get("backup") else None
    try:
        if kind == "symlink":
            if _is_recorded_link(destination, previous):
                return
            if backup is None or not _is_recorded_link(backup, previous):
                raise AntigravityRestoreError(
                    "the backup %s no longer holds the recorded symlink to %s; nothing was "
                    "changed -- restore it there, then run rollback again"
                    % (backup, previous.get("target")))
            _set_aside(home, record, destination)
            _move(backup, destination)
        elif kind == "native":
            if (destination.is_dir() and not destination.is_symlink()
                    and _tree_digest(destination) == previous.get("digest")):
                return
            if backup is None or not backup.is_dir() or _tree_digest(backup) != previous.get("digest"):
                raise AntigravityRestoreError(
                    "the backup %s no longer holds the previous Antigravity copy; nothing was "
                    "changed" % backup)
            _host_run(["agy", "plugin", "install", str(backup)], home)
            if not (destination.is_dir() and _tree_digest(destination) == previous.get("digest")):
                raise AntigravityRestoreError("agy did not reinstall the previous copy at %s"
                                              % destination)
        elif kind == "absent":
            _set_aside(home, record, destination)
        else:
            raise ValueError("install.json Antigravity record has unknown kind %r" % (kind,))
    except AntigravityRestoreError:
        raise
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise AntigravityRestoreError("Antigravity restore incomplete for %s: %s; the record "
                                      "is kept in install.json" % (destination, exc)) from exc


ABANDON_FLAG = "--abandon-antigravity-recovery"


def _restore_or_explain(home: Path, record: dict[str, object]) -> None:
    try:
        _antigravity_restore(home, record)
    except AntigravityRestoreError as exc:
        raise AntigravityRestoreError(
            "%s. To stop retrying this restore (nothing is deleted; the record is kept and "
            "marked abandoned) run: atlasctl rollback %s" % (exc, ABANDON_FLAG)) from exc


def _reconcile(home: Path, workspace: Path | None = None,
               abandon: bool = False) -> dict[str, object] | None:
    """Make the install receipt and the filesystem agree before any new work.

    Run at the start of every ``apply`` and ``rollback``. Three journals can be
    left by a run that died (SIGKILL, power loss) or failed half way:

    - ``status: installing`` -- an apply was interrupted. The Antigravity
      destination is restored from the FILESYSTEM (``_antigravity_restore``), Git
      goes back to the journalled pre-apply revision, and the pre-apply receipt
      (the copy ``_backup_state`` made before anything moved) is put back with the
      restore record under ``antigravity_recovery``. Returns that receipt.
    - ``status: rolling-back`` -- a rollback was interrupted; it is finished
      (rollback is idempotent) and its result returned.
    - an unresolved ``antigravity_recovery`` -- an in-process restore that could
      not finish; it is retried. Returns None (nothing else was pending).

    ``abandon`` marks the Antigravity part void instead of retrying it: nothing is
    deleted, the record is kept with ``abandoned: true``, and Git and the receipt
    are still reconciled.
    """
    state_path = Path(paths(home)["state"])
    state = _load_state(state_path)
    if state is None:
        return None
    status = state.get("status")
    if status == "installing":
        if isinstance(state.get("prune"), dict):
            _prune_restore(state["prune"])
        record = state.get("antigravity")
        if not (isinstance(record, dict) and record.get("action") in _AGY_MUTATING
                and not record.get("carried_forward")):
            record = None
        if record is not None:
            if abandon:
                record = dict(record, abandoned=True)
            else:
                _restore_or_explain(home, record)
                _antigravity_register(_root_receipt_path(home),
                                      record.get("receipt_previous") if isinstance(
                                          record.get("receipt_previous"), str) else None)
        checkout = Path(paths(home)["checkout"])
        previous = state.get("previous")
        if isinstance(previous, str) and checkout.exists():
            _run(["git", "-C", str(checkout), "checkout", "--detach", previous])
        base = _load_state(Path(str(state["backup"]))) if state.get("backup") else None
        journal = dict(base) if base else {"status": "interrupted-install",
                                           "checkout": str(checkout)}
        if record is not None:
            journal["antigravity_recovery"] = dict(record, resolved=True,
                                                   error="interrupted apply")
        _write_json(state_path, journal)
        return journal
    if status == "rolling-back":
        pre = _load_state(Path(str(state.get("rollback_from") or "")))
        if pre is None:
            raise ValueError("an interrupted rollback left %s without its pre-rollback copy "
                             "(%s); restore it from the backups directory"
                             % (state_path, state.get("rollback_from")))
        # B10 fix: first return to the PRE-rollback state -- undo every journalled move
        # and link, and put Git back where the rollback found it -- then run the rollback
        # again from there. A journal that cannot be undone raises and stays in place.
        journal = state.get("rollback_journal")
        if journal is not None:
            if not (isinstance(journal, str) and Path(journal).is_file()):
                raise ValueError("an interrupted rollback left %s naming its rollback journal "
                                 "%s, which is missing; nothing was changed. Put the journal "
                                 "back from the backups directory (%s) and run rollback again"
                                 % (state_path, journal, paths(home)["backups"]))
            _undo_journal(Path(journal))
        head = state.get("rollback_head")
        checkout = Path(paths(home)["checkout"])
        if isinstance(head, str) and (checkout / ".git").exists():
            _run(["git", "-C", str(checkout), "checkout", "--detach", head])
        _write_json(state_path, pre)
        return rollback(home, workspace=workspace)
    record = state.get("antigravity_recovery")
    if isinstance(record, dict) and not record.get("resolved"):
        if abandon:
            record["abandoned"] = True
        else:
            _restore_or_explain(home, record)
        record["resolved"] = True
        _write_json(state_path, state)
        return state if abandon else None
    return None


def _antigravity_rollback(home: Path, record: dict[str, object], state: dict[str, object]) -> None:
    """Undo the Antigravity change the last apply recorded, receipt included.

    Marks the record ``rolled-back`` so a repeated rollback (which swaps the Git
    revisions back) does not re-run it; re-apply to migrate again.
    """
    _antigravity_restore(home, record)
    destination = Path(str(record["destination"]))
    previous = _record_part(record, "previous")
    prior = record.get("receipt_previous")
    if previous["kind"] == "native" and destination.is_dir() and not prior:
        prior = str(destination.resolve())
    _antigravity_register(_root_receipt_path(home), prior if isinstance(prior, str) else None)
    if previous["kind"] == "symlink" and destination.is_symlink():
        links = list(state.get("links") or [])
        state["links"] = links + [str(destination)] if str(destination) not in links else links
    state["antigravity"] = dict(record, action="rolled-back")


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


def _validate_links(specs: dict[str, list[tuple[Path, Path]]], home: Path, workspace: Path | None = None,
                    replaceable: set[str] = frozenset(),
                    reasons: dict[str, str] | None = None) -> None:
    """Fail before mutation when a user already owns a host destination.

    ``replaceable`` destinations hold a proven-owned copy the prune step moves first;
    ``reasons`` maps a destination to a note appended to its conflict, so a refusal
    says why the existing path is still in the way.
    """
    missing, conflicts = [], []
    for entries in specs.values():
        for source, destination in entries:
            if not _safe_destination(destination, home, workspace):
                conflicts.append(str(destination) + " (unowned parent path)")
            elif not source.exists():
                missing.append(str(source))
            elif str(destination) in replaceable:
                continue
            elif (destination.exists() or destination.is_symlink()) and not (
                _is_managed_link(destination, source) or _is_adoptable_atlas_link(destination, source)):
                note = (reasons or {}).get(str(destination))
                conflicts.append(str(destination) + (" (%s)" % note if note else ""))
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


def _install_links(specs: dict[str, list[tuple[Path, Path]]], installed: list[str] | None = None,
                   link=None) -> list[str]:
    """Create each missing link; ``link(destination, source)`` makes it (rollback journals)."""
    installed = installed if installed is not None else []
    for entries in specs.values():
        for source, destination in entries:
            if _is_managed_link(destination, source) or _is_adoptable_atlas_link(destination, source):
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            if link is None:
                destination.symlink_to(source, target_is_directory=source.is_dir())
            else:
                link(destination, source)
            installed.append(str(destination))
    return installed


def _target_of(ref: str, checkout: Path) -> str:
    """The revision ``ref`` names in an already fetched ``checkout``."""
    # Local branch names do not advance after fetch. Prefer the fetched remote
    # branch when it exists; tags and immutable commits retain their exact ref.
    remote = "refs/remotes/origin/" + ref
    if ref == "stable":
        tags = _git_output(["git", "-C", str(checkout), "tag", "--list", "v*", "--sort=-version:refname"]).splitlines()
        releases = [tag for tag in tags if re.fullmatch(r"v\d+\.\d+\.\d+", tag)]
        if not releases:
            raise ValueError("no stable release tag available; choose an explicit --ref or --channel development")
        return "refs/tags/" + releases[0]
    try:
        subprocess.check_output(["git", "-C", str(checkout), "show-ref", "--verify", remote], stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        return ref
    return remote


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
    _run(["git", "-C", str(checkout), "checkout", "--detach", _target_of(ref, checkout)], quiet)
    return previous


def _noop_apply(home: Path, ref: str, selected: tuple[str, ...], workspace: Path | None,
                adopt: bool) -> dict[str, object] | None:
    """The current receipt when ``apply`` would change NOTHING, else None.

    A healthy installation is never moved by a re-run: when the managed checkout is
    clean and already at the revision ``ref`` names, every selected host's links are
    already in place, OpenCode's and Antigravity's plugin roots are already
    registered, and the installed Antigravity copy already equals the bundle, apply
    writes nothing -- no receipt, no backup, no move, no agy install. The only
    mutation on this path is ``git fetch`` into the managed clone's refs.
    """
    state_path = Path(paths(home)["state"])
    checkout = Path(paths(home)["checkout"])
    state = _load_state(state_path)
    if not state or state.get("status") != "installed" or state.get("ref") != ref:
        return None
    recovery = state.get("antigravity_recovery")
    if isinstance(recovery, dict) and not recovery.get("resolved"):
        return None
    if not (checkout / ".git").exists() or not ref or ref.startswith("-"):
        return None
    try:
        if _git_output(["git", "-C", str(checkout), "status", "--porcelain"]):
            return None
        head = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        _run(["git", "-C", str(checkout), "fetch", "--tags", "origin"], True)
        target = _git_output(["git", "-C", str(checkout), "rev-parse",
                              _target_of(ref, checkout) + "^{commit}"])
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None
    if target != head or state.get("current") != head:
        return None
    for host, entries in _link_specs(home, checkout, workspace).items():
        if host not in selected:
            continue
        for source, destination in entries:
            if not source.exists() or not (_is_managed_link(destination, source)
                                           or _is_adoptable_atlas_link(destination, source)):
                return None
    root_receipt = _root_receipt_path(home)
    registered = _load_state(root_receipt) or {}
    if "opencode" in selected and registered.get("opencode") != str(checkout.resolve()):
        return None
    if "antigravity" in selected:
        preflight = _antigravity_preflight(home, workspace, adopt=adopt)
        if preflight.get("action") != "update":
            # Early exit only (equivalent mutant, argued): any other action makes
            # _antigravity_prepare return a record that is neither `unchanged` nor
            # carried forward, or raise, so the check below would return None too;
            # this one just spares the digest walk.
            return None
        prior = state.get("antigravity")
        try:
            record = _antigravity_prepare(home, checkout, preflight, root_receipt,
                                          prior if isinstance(prior, dict) else None,
                                          pre_revision=head)
        except (OSError, ValueError):
            return None
        if not (record.get("action") == "unchanged" or record.get("carried_forward")):
            # Equivalent mutant, argued: any other record has root None, so the
            # registration check below fails too; kept as the stated reason. The
            # repair of a tampered copy is pinned by
            # test_a_tampered_installed_copy_is_repaired_not_skipped.
            return None
        if registered.get("antigravity") != record.get("root"):
            return None
    prune_eval = _prune_preflight(home, selected, checkout)
    specs = _link_specs(home, checkout, workspace)
    new_dest_strs = {str(destination) for host, pairs in specs.items()
                     if host in selected for _, destination in pairs}
    removals, unowned, _ = _prune_partition(prune_eval["proofs"], new_dest_strs)
    if removals or unowned:
        return None
    return state


def _root_receipt_path(home: Path) -> Path:
    """The plugin-root receipt the host bootstraps will read for ``home``.

    For the real home this is ``pluginroot.receipt_path()`` (``$XDG_DATA_HOME`` when
    absolute), so writer and reader agree; a scoped ``--home`` gets its own
    ``<home>/.local/share``, never the operator's real receipt.
    """
    if home.resolve() == Path.home().resolve():
        return pluginroot.receipt_path()
    return pluginroot.receipt_path(home / ".local" / "share")


def _load_state(state_path: Path) -> dict[str, object] | None:
    """The install receipt as an object, or None when absent/unreadable (never raises)."""
    try:
        value = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _keep_recovery(state_path: Path, base: dict[str, object] | None,
                   record: dict[str, object], resolved: bool, error: str) -> None:
    """Journal an Antigravity restore that left something to report.

    ``base`` is the receipt that is TRUE for the checkout after the failure (its
    ``current`` matches the restored HEAD), so the receipt stays valid for the
    next ownership proof; the restore record rides along as
    ``antigravity_recovery`` and ``apply``/``rollback`` finish it if unresolved.
    """
    journal = dict(base) if base else {"status": "antigravity-restore-incomplete"}
    journal["antigravity_recovery"] = dict(record, resolved=resolved, error=error)
    _write_json(state_path, journal)


def apply(home: Path, ref: str, repository: str | None = None,
          hosts: tuple[str, ...] | None = None,
          workspace: Path | None = None, adopt: bool = False) -> dict[str, object]:
    """Explicitly install/update after all pre-existing host paths are checked.

    Journal order (NEW-C): the pre-apply receipt is copied to the backups, then an
    ``installing`` journal naming the pre-apply revision is written, and only then
    does Git move. A run killed at any later point is reconciled by the next
    ``apply`` or ``rollback`` (``_reconcile``).
    """
    repository = repository or REPO
    selected = _selected_hosts(hosts)
    p, checkout = paths(home), Path(paths(home)["checkout"])
    state_path, specs = Path(p["state"]), {host: values for host, values in
        _link_specs(home, checkout, workspace).items() if host in selected}
    for managed in (checkout, state_path, Path(p["backups"])):
        if not _safe_destination(managed, home):
            raise ValueError("refusing managed path through unowned parent: " + str(managed))
    _reconcile(home, workspace)  # NEW-1/NEW-C/NEW-D: finish anything left half done
    _validate_destination_parents(specs, home, workspace)
    unchanged = _noop_apply(home, ref, selected, workspace, adopt)
    if unchanged is not None:
        # Nothing of ours changes; the native host CLIs still get their update call.
        commands = _host_commands(checkout, update=True)
        for host in selected:
            for command in commands[host]:
                _host_run(command, home)
        try:
            recorded: tuple[str, ...] = _recorded_hosts(unchanged)
        except ValueError:
            recorded = ()
        added = [host for host in selected if host not in recorded]
        if added:
            # A host whose install needs no Atlas file (Codex since the B10 fix) makes
            # this a no-op, but the receipt must still name it, or a later rollback
            # would skip that host's commands. Only the receipt is rewritten.
            recorded_commands = unchanged.get("host_commands")
            unchanged = dict(unchanged, hosts=list(recorded) + added, host_commands=dict(
                recorded_commands if isinstance(recorded_commands, dict) else {},
                **{host: commands[host] for host in added}))
            _write_json(state_path, unchanged)
        return unchanged
    installed: list[str] = []
    root_receipt = _root_receipt_path(home)
    original_state = {path: path.read_bytes() if path.exists() else None
                      for path in (state_path, root_receipt)}
    original_receipt = _load_state(state_path)
    host_state = _host_snapshot(home)
    previous: str | None = None
    created_checkout = not checkout.exists()
    # The ownership proof compares the install receipt with the checkout as it is
    # NOW, so it runs before _checkout moves HEAD.
    preflight = (_antigravity_preflight(home, workspace, adopt=adopt)
                 if "antigravity" in selected else None)
    prune_preflight = _prune_preflight(home, selected, checkout)
    prior = (original_receipt or {}).get("antigravity")
    prior_agy = prior if isinstance(prior, dict) else None
    agy: dict[str, object] | None = None
    agy_started = False
    prune_record: dict[str, object] | None = None
    state: dict[str, object] = {}
    try:
        checkout.parent.mkdir(parents=True, exist_ok=True)
        backup = _backup_state(state_path, Path(p["backups"]))
        head_now = (_git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
                    if (checkout / ".git").exists() else None)
        _write_json(state_path, {"checkout": str(checkout), "previous": head_now,
                                 "backup": backup, "status": "installing",
                                 "receipt_format": RECEIPT_FORMAT})  # intent, before Git moves
        previous = _checkout(ref, checkout, repository)
        # Clone/update may introduce agents absent from the previous checkout.
        specs = {host: values for host, values in _link_specs(home, checkout, workspace).items()
                 if host in selected}
        new_dest_strs = {str(destination) for host, pairs in specs.items()
                         if host in selected for _, destination in pairs}
        replaceable, _, proof_reasons = _prune_partition(prune_preflight["proofs"], new_dest_strs)
        notes = {path: "not proven Atlas-owned: " + reason for path, reason in proof_reasons.items()
                 if not prune_preflight["proofs"][path].owned}
        _validate_links(specs, home, workspace, replaceable=set(replaceable), reasons=notes)
        if preflight is not None:
            agy = _antigravity_prepare(home, checkout, preflight, root_receipt, prior_agy,
                                       pre_revision=previous)
        elif prior_agy is not None and prior_agy.get("action") == "blocked":
            agy = prior_agy  # NEW-A: a standing refusal survives other-host applies

        prune_record = _prune_execute(home, selected, new_dest_strs, prune_preflight, Path(p["backups"]))
        # Strictly, now that owned copies have moved: anything still in the way fails
        # the apply, and the handler below puts the pruned entries back. A failed prune
        # step moves nothing, so a provable copy it would have replaced is still here.
        if prune_record["status"] == "failed":
            notes.update({path: "proven Atlas-owned but kept: the prune step failed on "
                          + ", ".join(prune_record["unowned"]) for path in replaceable})
        _validate_links(specs, home, workspace, reasons=notes)
        _install_links(specs, installed)
        if "opencode" in selected:
            # A5 (#33): the OpenCode INIT reads its plugin root from this receipt,
            # never from the target repository's working directory.
            pluginroot.register("opencode", checkout, data_home=root_receipt.parent.parent)
        current = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
        commands = {host: commands for host, commands in _host_commands(
            checkout, update=original_state[state_path] is not None).items() if host in selected}
        state.update({"checkout": str(checkout), "previous": previous, "current": current,
            "ref": ref, "backup": backup, "links": installed, "host_commands": commands,
            "hosts": list(selected), "status": "installing",
            "receipt_format": RECEIPT_FORMAT, "prune": prune_record})
        # Resolved recovery records are NOT carried forward: once a later apply
        # succeeds they are history (the copy under backups/ keeps them). An
        # unresolved one cannot reach here -- _reconcile finished it or raised.
        if agy is not None:
            state["antigravity"] = agy  # journalled BEFORE any Antigravity mutation (M3)
        _write_json(state_path, state)  # durable recovery record precedes host CLI
        for host in selected:
            for command in commands[host]:
                _host_run(command, home)
        if agy is not None and agy["action"] in _AGY_MUTATING and not agy.get("carried_forward"):
            agy_started = True
            _antigravity_execute(home, agy, root_receipt)
        elif agy is not None and agy.get("root"):
            # Unchanged (or carried forward): keep the receipt naming the installed copy.
            try:
                registered = json.loads(root_receipt.read_text(encoding="utf-8")).get("antigravity")
            except (OSError, ValueError, AttributeError):
                registered = None
            if registered != agy["root"]:
                _antigravity_register(root_receipt, str(agy["root"]))
        state["status"] = "installed"
        _write_json(state_path, state)
        return state
    except Exception as exc:
        incomplete: AntigravityRestoreError | None = None
        if prune_record is not None:
            _prune_restore(prune_record)
        if agy_started and agy is not None and not isinstance(exc, AntigravityUntouchedError):
            try:
                _antigravity_restore(home, agy)
            except AntigravityRestoreError as err:  # keep restoring the rest
                incomplete = err
        for entries in specs.values():
            for source, destination in entries:
                if str(destination) in installed and _is_managed_link(destination, source):
                    destination.unlink()
        if previous is not None:
            _run(["git", "-C", str(checkout), "checkout", "--detach", previous])
        _restore_files(host_state)
        if agy_started and agy is not None and (incomplete is not None or agy.get("set_aside")):
            # M1/NEW-1: the pre-apply receipt is put back (its `current` is the HEAD
            # just restored) WITH the restore record: never lose a backup or a
            # set-aside path, never leave a receipt that disagrees with HEAD.
            _restore_files({path: content for path, content in original_state.items()
                            if path != state_path})
            _keep_recovery(state_path, original_receipt, agy, incomplete is None, str(exc))
            if created_checkout and checkout.exists():
                # A first install that failed: the fresh clone goes to the backups
                # (recorded), so a corrected retry starts clean. Never rmtree here.
                parked = _antigravity_backup_dir(Path(p["backups"]), "failed-clone")
                parked.mkdir(parents=True)
                _move(checkout, parked / checkout.name)
                journal = _load_state(state_path) or {}
                journal["failed_clone"] = str(parked / checkout.name)
                _write_json(state_path, journal)
            sys.stderr.write("atlasctl: Antigravity restore %s; moved aside (not deleted): %s; "
                             "recorded in %s under antigravity_recovery\n"
                             % ("complete" if incomplete is None else "INCOMPLETE",
                                ", ".join(agy.get("set_aside") or []) or "nothing", state_path))
            if incomplete is not None:
                raise incomplete from exc
            raise
        _restore_files(original_state)
        if created_checkout and checkout.exists():
            # The target was validated under the managed root above and was
            # created by this transaction. Never leave a half-cloned checkout
            # that would make a corrected retry look like a dirty install.
            shutil.rmtree(checkout)
        raise


def _recorded_hosts(state: dict[str, object]) -> tuple[str, ...]:
    """The hosts the last apply covered: ``hosts`` (B10 fix), else ``host_commands``' keys.

    Every receipt atlasctl ever wrote carries ``host_commands`` keyed by the selected
    hosts, so an older receipt still names them. One that names neither is refused
    before anything moves: rolling back hosts nobody installed is the defect.
    """
    hosts = state.get("hosts")
    if not isinstance(hosts, list):
        commands = state.get("host_commands")
        hosts = list(commands) if isinstance(commands, dict) else None
    if hosts is None or not all(isinstance(host, str) for host in hosts):
        raise ValueError("install.json records no installed hosts (neither `hosts` nor "
                         "`host_commands`); refusing to roll back")
    return _selected_hosts(tuple(hosts))


def rollback(home: Path, workspace: Path | None = None,
             abandon: bool = False) -> dict[str, object]:
    """Restore the prior Git revision for the hosts the last apply covered.

    Only the hosts the install receipt records are touched (B10 fix): their links and
    their native update commands; a host that was never installed is not run, so its
    CLI need not exist. If an apply or rollback was interrupted, finishing THAT is the
    rollback: its result is returned and nothing further is undone (``_reconcile``).
    Journal order (NEW-D): the pre-rollback receipt is copied to the backups and a
    ``rolling-back`` journal pointing at it is written before Git moves, so the
    receipt and HEAD can never be left disagreeing.

    Atomic (B10 fix): every move, link and unlink is first written to a
    ``_RollbackJournal``. A failure undoes all of them, newest first, and puts Git, the
    host settings and the receipt back, so the install is exactly as before the
    rollback and nothing is deleted. If the undo itself cannot finish, the
    ``rolling-back`` receipt is kept and the next ``apply``/``rollback`` finishes it.
    """
    state_path = Path(paths(home)["state"])
    resumed = _reconcile(home, workspace, abandon)
    if resumed is not None:
        return resumed
    if abandon:
        raise ValueError("nothing to abandon: %s records no unresolved Antigravity recovery"
                         % state_path)
    text = state_path.read_text(encoding="utf-8")
    state, pre_state = json.loads(text), json.loads(text)
    hosts = _recorded_hosts(state)
    previous = state.get("previous")
    agy = state.get("antigravity")
    if (isinstance(agy, dict) and agy.get("action") in _AGY_MUTATING and agy.get("carried_forward")
            and isinstance(agy.get("pre_revision"), str)):
        # m2: apply, apply, rollback returns to the revision before the migration.
        # Only a carried-forward record needs this: for a record made by the last
        # apply itself, pre_revision IS that apply's `previous` (both come from
        # _checkout's return value), so the branch would change nothing.
        previous = agy["pre_revision"]
    if not previous:
        raise ValueError("no previous managed revision recorded")
    checkout = Path(paths(home)["checkout"])
    if Path(state["checkout"]) != checkout:
        raise ValueError("install state points outside the managed checkout")
    if _git_output(["git", "-C", str(checkout), "status", "--porcelain"]):
        raise ValueError("managed checkout is dirty; refusing rollback")
    old = state["current"]
    # NEW-2: a failed rollback returns Git to where it ACTUALLY was, never to a
    # revision read from the journal.
    head_before = _git_output(["git", "-C", str(checkout), "rev-parse", "HEAD"])
    snapshot = _host_snapshot(home)
    # Links introduced by the last update must disappear when rolling back to
    # a revision where their adapter source did not yet exist.
    introduced = {destination: source
                  for host, entries in _link_specs(home, checkout, workspace).items() if host in hosts
                  for source, destination in entries if str(destination) in state.get("links", [])
                  and _is_managed_link(destination, source)}
    removed: dict[Path, Path] = {}
    installed: list[str] = []
    journalled = False
    journal: _RollbackJournal | None = None
    try:
        backups = Path(paths(home)["backups"])
        rollback_from = _backup_state(state_path, backups)
        journal = _RollbackJournal(_antigravity_backup_dir(backups, "rollback-journal.jsonl"))
        journal.create()  # before the receipt names it: a missing journal means a lost one
        _write_json(state_path, dict(pre_state, status="rolling-back", rollback_from=rollback_from,
                                     rollback_head=head_before, rollback_journal=str(journal.path)))
        journalled = True
        _run(["git", "-C", str(checkout), "checkout", "--detach", str(previous)])
        restored_paths: list[str] = []
        if isinstance(state.get("prune"), dict):
            restored_paths = _prune_restore(state["prune"], move=journal.move)
        restored_set = set(restored_paths)
        specs = {host: pairs for host, pairs in _link_specs(home, checkout, workspace).items()
                 if host in hosts}
        filtered_specs = {}
        for host, pairs in specs.items():
            filtered_pairs = []
            for source, destination in pairs:
                if str(destination) in restored_set and destination.is_dir() and not destination.is_symlink():
                    continue
                filtered_pairs.append((source, destination))
            filtered_specs[host] = filtered_pairs
        _validate_links(filtered_specs, home, workspace)
        _install_links(filtered_specs, installed, link=journal.link)
        commands = _host_commands(checkout, update=True)
        for host in hosts:
            for command in commands[host]:
                _host_run(command, home)
        for destination, source in introduced.items():
            if not source.exists() and _is_managed_link(destination, source):
                journal.unlink(destination)
                removed[destination] = source
        state["current"], state["previous"] = previous, old
        restored_symlinks = [p for p in restored_paths if Path(p).is_symlink()]
        state["links"] = sorted(set(installed + [str(path) for path in introduced if path not in removed] + restored_symlinks))
        base = _load_state(Path(str(pre_state["backup"]))) if pre_state.get("backup") else None
        if base and "prune" in base:
            state["prune"] = base["prune"]
        else:
            state.pop("prune", None)
        if "antigravity" in hosts and isinstance(agy, dict) and agy.get("action") in _AGY_MUTATING:
            _antigravity_rollback(home, agy, state)
        _write_json(state_path, state)
        return state
    except Exception as exc:
        undo_error: Exception | None = None
        if journal is not None:
            try:
                _undo_journal(journal.path)
            except (OSError, ValueError) as err:
                undo_error = err
        _run(["git", "-C", str(checkout), "checkout", "--detach", head_before])
        _restore_files(snapshot)
        if undo_error is not None:
            # The `rolling-back` receipt (with rollback_head and the journal) stays:
            # the next apply or rollback finishes the undo, then retries (_reconcile).
            raise ValueError("rollback failed (%s) and its changes could not all be undone: "
                             "%s; the journal %s is kept; once the path that error names "
                             "is resolved, the next apply or rollback finishes undoing it"
                             % (exc, undo_error, journal.path)) from exc
        if isinstance(exc, AntigravityRestoreError) and isinstance(agy, dict):
            # The pre-rollback receipt is true for head_before; add the restore
            # record so nothing moved is lost.
            _keep_recovery(state_path, pre_state, agy, False, str(exc))
        elif journalled:
            _write_json(state_path, pre_state)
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
    parser.add_argument("--adopt-antigravity-link", action="store_true",
                        help="apply/plan: I confirm this symlink is Atlas's own; move it into a "
                             "recorded backup (lifts an earlier refusal of "
                             "~/.gemini/config/plugins/atlas-orchestrator)")
    parser.add_argument(ABANDON_FLAG, action="store_true",
                        help="rollback: stop retrying an Antigravity restore that cannot finish "
                             "(nothing is deleted; the record is kept, marked abandoned)")
    args = parser.parse_args(argv)
    home = Path(args.home)
    workspace = Path(args.workspace) if args.workspace else None
    ref = args.ref or ("main" if args.channel == "development" else "stable")
    selected = tuple(args.hosts) if args.hosts else None
    extra: dict[str, object] = {"workspace": workspace} if workspace else {}
    if args.adopt_antigravity_link and args.action in ("plan", "apply"):
        extra["adopt"] = True
    try:
        if args.action == "plan":
            result = plan(home, ref, args.repo, selected, **extra)
        elif args.action == "apply":
            result = apply(home, ref, args.repo, selected, **extra)
        else:
            if args.abandon_antigravity_recovery:
                extra["abandon"] = True
            result = rollback(home, **extra)
    except FileNotFoundError as exc:  # a host CLI (e.g. agy) is not on PATH
        sys.stderr.write("atlasctl: required program not found: %s\n"
                         % (exc.filename or exc))
        return 2
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        # ValueError includes PluginRootError and AntigravityRestoreError.
        sys.stderr.write("atlasctl: %s\n" % exc)
        return 2
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    agy = (result.get("antigravity") if args.action == "apply"
           and "antigravity" in _selected_hosts(selected) else None)
    if isinstance(agy, dict) and (agy.get("unowned") or agy.get("conflicts")):
        # The prune step failed: nothing was moved, the other hosts are installed.
        reasons = agy.get("reasons") or {}
        for path in list(agy.get("unowned") or []) + list(agy.get("conflicts") or []):
            sys.stderr.write("atlasctl: Antigravity path left in place (not proven Atlas-owned): "
                             "%s: %s\n" % (path, reasons.get(path, "")))
        return EXIT_UNOWNED
    prune = result.get("prune") if args.action == "apply" else None
    if isinstance(prune, dict) and (prune.get("status") == "failed" or prune.get("unowned")):
        reasons = prune.get("reasons") or {}
        for path in prune.get("unowned") or []:
            sys.stderr.write("atlasctl: path left in place (not proven Atlas-owned): %s: %s\n"
                             % (path, reasons.get(path, "")))
        return EXIT_UNOWNED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
