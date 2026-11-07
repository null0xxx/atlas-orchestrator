"""Release gate: a host may only be claimed as supported with evidence bound to the release (A11, #39).

WHY THIS EXISTS. Release tooling could declare support for a host on prose alone.
For Antigravity that would mean shipping "supported" over a plugin whose strict
validation and full native run had never been recorded for the commit being
released -- the exact gap the WP-A spec (#27) was written to close. This module
makes the support claim one machine-readable file, binds every claim that needs
live proof to an evidence record for the release commit, and fails the release
otherwise.

THE DESIGN (decided for A11; `references/release-host-evidence.md` is the long form).

1. **One claim file.** ``references/host-support.json`` maps each host
   (``claude-code``, ``codex``, ``opencode``, ``antigravity``) to
   ``supported`` | ``experimental`` | ``unsupported``. Nothing else in the
   repository may state a support level. Which hosts need LIVE evidence when
   supported is data too (``evidence_required``: the bundle directory and the
   scenarios that must pass), so adding a host is an edit to that file, not code.
2. **Every outward copy is derived or scanned.** ``README.md`` carries a table
   generated from the claim file between ``<!-- host-support:begin -->`` and
   ``<!-- host-support:end -->``; :func:`readme_drift` fails when it differs.
   README prose outside the table and every string in the manifests named by the
   claim file's ``manifests`` globs are scanned by :func:`prose_claims`: a
   sentence naming a host that is NOT ``supported`` beside a support phrase
   ("supports", "supported on", "works with", "compatible with",
   "production-grade", ...) fails unless the same sentence negates it. A manifest
   may not carry a structural support key (``supportedHosts``, ``engines``, ...).
   The existence of a host's manifest and a host name as a ``keyword`` are
   packaging, not a support claim: an ``.antigravity-plugin/plugin.json`` is what
   lets the host LOAD the plugin, and says nothing about how well it runs.
3. **Evidence record.** For each host that is ``supported`` AND listed in
   ``evidence_required`` there must be ``references/host-evidence/<host>.json``
   with ``atlas_commit`` (40-hex), ``bundle_tree_sha256``, ``agy_version``,
   ``auth_mode``, ``environment``, ``validate`` ``{command, exit, atlas_commit,
   bundle_tree_sha256}`` -- exit 0, command ``agy plugin validate [<bundle>]
   --strict --json``, and bound to the SAME commit and bundle digest as the run,
   so strict validation and the native run are proved on one release candidate --
   and ``scenarios``: name -> ``{kind, result, commands, agy_exit, run_ids,
   sessions, roles_models:[{role, model, dispatch_id}], final_status, evidence}``.
   At least one ``complete`` scenario must PASS with non-empty ``run_ids``,
   ``final_status`` VERIFIED and a complete dispatch record; every scenario named
   in ``required_scenarios`` (the A8 set) must be present and PASS; a NOT_RUN or
   FAIL anywhere blocks; a per-scenario ``atlas_commit``/``bundle_tree_sha256``
   (the live kit emits both) must equal the record's.
4. **SHA binding.** ``atlas_commit`` must resolve and be an ancestor of (or equal
   to) ``HEAD``; ``git diff --name-only --no-renames <atlas_commit> HEAD`` may
   touch only ``references/host-evidence/**`` and the release-notes allowlist
   (``CHANGELOG.md``) -- any other path means the evidence is for a different
   artifact, and the gate names it. The digest of the bundle directory is then
   recomputed FROM HEAD'S GIT TREE (never the working tree) with the live kit's
   algorithm and must equal ``bundle_tree_sha256``. While evidence is required the
   working tree must also be clean, because the gate reads the claim, README and
   record from disk and a release is a commit, not a checkout.
5. **Pure core, thin hands.** Schema, drift, prose and path-allowlist judgments
   are pure functions of their inputs; git and the filesystem are touched only by
   the ``*_git``/``*_fs`` hands, :func:`check` and :func:`main`.
6. **Where it runs.** ``make check-release`` = ``check-release-discipline`` (the
   tagged-predecessor rule, unchanged) + ``check``. ``make ci`` runs ``check
   --when-tagged``: claims and drift ALWAYS, the evidence half only when HEAD
   carries a ``v*`` tag. The release policy runs ``make ci`` after tagging, so
   every release commit is judged in full on every lane, while development commits
   after a supported release do not turn ``ci`` permanently red (once a host
   needing evidence is supported, every later code commit fails the evidence half
   by design -- rule 2.2). ``.githooks/pre-push`` runs ``check-release`` for every
   ``v*`` tag it publishes. ``make ci`` also runs ``agy-validate`` (below).

THE DIGEST (must stay byte-compatible with the live kit's ``tree_digest``).
sha256 over the bundle's entries in ``sorted(Path)`` order -- i.e. by path
COMPONENTS, not by string -- each contributing, with ``rel`` the POSIX path
relative to the bundle root: symlink ``b"L\\0"+rel+b"\\0"+target+b"\\0"``; file
``b"F\\0"+rel+b"\\0"+(b"x" if executable else b"-")+b"\\0"+sha256(bytes).digest()``;
directory ``b"D\\0"+rel+b"\\0"``. The root itself contributes nothing.

PROOF BOUNDARY (rule 1.3). The gate proves a record EXISTS, is well formed, says
PASS for the required scenarios, and is bound to this commit and this bundle. It
does NOT prove the record is honest: the record is written by the release
operator from the kit's ``out/summary.json``, and a forged file with consistent
fields passes. Its value is that a support claim can no longer be made by
editing prose, and that evidence cannot silently go stale across a code change.
"Cannot verify" (an ``atlas_commit`` absent from a shallow clone) and "is false"
(a non-ancestor) are reported as different findings (rule 2.7); both fail.

LOCAL ``agy``. ``agy-validate`` runs ``agy plugin validate <bundle> --strict
--json`` with ``HOME`` pointed at a throwaway directory, so the operator's own
host configuration is never read or written. Where ``agy`` is absent it prints
``NOT RUN: agy not installed`` and exits 0 -- a skip, said out loud, never a pass.

Stdlib only. CLI (``main(argv=None) -> int``)::

    hostevidence.py check [--when-tagged]  # the release gate against HEAD (exit 0/1)
    hostevidence.py drift            # README table + prose + manifest claims only
    hostevidence.py readme [--write] # print / rewrite the generated README table
    hostevidence.py digest [--rev REV] [--bundle DIR]
    hostevidence.py agy-validate [--record FILE]
    hostevidence.py from-summary SUMMARY.json VALIDATE.json [--out FILE]

Exit codes: 0 ok, 1 gate failure, 2 usage or unreadable input.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

CLAIM_FILE = "references/host-support.json"
EVIDENCE_DIR = "references/host-evidence"
README = "README.md"
#: Files outside the evidence directory that may change after the evidenced
#: commit without invalidating it: release notes, which describe the release and
#: are not part of the shipped artifact.
RELEASE_NOTES_ALLOWLIST = frozenset({"CHANGELOG.md"})

BEGIN = "<!-- host-support:begin -->"
END = "<!-- host-support:end -->"

STATUSES = ("supported", "experimental", "unsupported")
RESULTS = ("PASS", "FAIL", "NOT_RUN")
SCENARIO_KEYS = ("kind", "result", "commands", "agy_exit", "run_ids", "sessions",
                 "roles_models", "final_status", "evidence")
TOP_KEYS = ("atlas_commit", "bundle_tree_sha256", "agy_version", "auth_mode",
            "environment", "validate", "scenarios")
DISPATCH_KEYS = ("role", "model", "dispatch_id")
#: A manifest key that would state a support level outside the claim file.
STRUCTURAL_CLAIM_KEYS = frozenset({
    "compatibility", "engines", "hostSupport", "host_support", "platforms",
    "supportedHosts", "supported_hosts", "supportedPlatforms", "supported_platforms",
})

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_CLAIM_RE = re.compile(
    r"\b(?:supports?|supported|works (?:on|with|in)|runs (?:on|in)|compatible with|"
    r"production[- ](?:grade|ready)|ready for)\b", re.I)
_NEGATION_RE = re.compile(
    r"\b(?:not|never|isn't|aren't|experimental|unsupported|unproven)\b", re.I)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n\s*\n|\n(?=\s*[-*|#])")
#: Names a host goes by in prose; a host absent here is matched by its key.
HOST_ALIASES = {
    "antigravity": ("antigravity", "agy"),
    "claude-code": ("claude code",),
    "codex": ("codex",),
    "opencode": ("opencode",),
}


class GateInputError(Exception):
    """An input could not be read or parsed at all (exit 2, not a finding)."""


# --------------------------------------------------------------------- claims

def load_claims(text: str) -> dict:
    """Parse and validate the claim file. Raises GateInputError on any defect."""
    try:
        claims = json.loads(text)
    except ValueError as exc:
        raise GateInputError("%s is not valid JSON: %s" % (CLAIM_FILE, exc)) from None
    if not isinstance(claims, dict) or claims.get("schema") != 1:
        raise GateInputError("%s: expected an object with schema 1" % CLAIM_FILE)
    hosts = claims.get("hosts")
    if not isinstance(hosts, dict) or not hosts:
        raise GateInputError("%s: 'hosts' must be a non-empty object" % CLAIM_FILE)
    for host, status in hosts.items():
        if status not in STATUSES:
            raise GateInputError("%s: host %r has status %r (allowed: %s)"
                                 % (CLAIM_FILE, host, status, ", ".join(STATUSES)))
    required = claims.get("evidence_required", {})
    if not isinstance(required, dict):
        raise GateInputError("%s: 'evidence_required' must be an object" % CLAIM_FILE)
    for host, spec in required.items():
        if host not in hosts:
            raise GateInputError("%s: evidence_required names unknown host %r" % (CLAIM_FILE, host))
        if (not isinstance(spec, dict) or not isinstance(spec.get("bundle"), str)
                or not isinstance(spec.get("required_scenarios"), list)):
            raise GateInputError("%s: evidence_required[%r] needs 'bundle' and 'required_scenarios'"
                                 % (CLAIM_FILE, host))
    manifests = claims.get("manifests", [])
    if not isinstance(manifests, list) or not all(isinstance(m, str) for m in manifests):
        raise GateInputError("%s: 'manifests' must be a list of glob strings" % CLAIM_FILE)
    return claims


def hosts_needing_evidence(claims: dict) -> list[str]:
    """Hosts marked supported whose support must be proved live, sorted."""
    return sorted(h for h in claims.get("evidence_required", {})
                  if claims["hosts"].get(h) == "supported")


def _display(claims: dict, host: str) -> str:
    return claims.get("display_names", {}).get(host, host)


def render_table(claims: dict) -> str:
    """The README block, markers included. Deterministic: hosts in sorted order."""
    lines = [BEGIN,
             "<!-- generated from %s by `python3 scripts/hostevidence.py readme --write`;"
             " do not edit by hand -->" % CLAIM_FILE,
             "",
             "| Host | Support | Live evidence |",
             "| --- | --- | --- |"]
    for host in sorted(claims["hosts"]):
        status = claims["hosts"][host]
        if host in claims.get("evidence_required", {}):
            ev = "required when supported: `%s/%s.json`" % (EVIDENCE_DIR, host)
        else:
            ev = "not required"
        lines.append("| %s | %s | %s |" % (_display(claims, host), status, ev))
    lines += ["", END]
    return "\n".join(lines)


def _split_readme(readme: str) -> tuple[str, str | None, str]:
    """(before, block-or-None, after). None when the markers are absent or broken."""
    b, e = readme.find(BEGIN), readme.find(END)
    if b < 0 or e < 0 or e < b or readme.count(BEGIN) != 1 or readme.count(END) != 1:
        return readme, None, ""
    return readme[:b], readme[b:e + len(END)], readme[e + len(END):]


def readme_drift(readme: str, claims: dict) -> list[str]:
    """Problems with the generated README table (empty list = in sync)."""
    _, block, _ = _split_readme(readme)
    if block is None:
        return ["README.md: the host-support table markers are missing or duplicated "
                "(run `python3 scripts/hostevidence.py readme --write`)"]
    if block != render_table(claims):
        return ["README.md: the host-support table differs from %s "
                "(run `python3 scripts/hostevidence.py readme --write`)" % CLAIM_FILE]
    return []


def rewrite_readme(readme: str, claims: dict) -> str:
    before, block, after = _split_readme(readme)
    if block is None:
        raise GateInputError("README.md: host-support markers are missing or duplicated")
    return before + render_table(claims) + after


def _host_pattern(host: str) -> re.Pattern:
    names = HOST_ALIASES.get(host, (host,))
    return re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in names), re.I)


def prose_claims(text: str, claims: dict, where: str) -> list[str]:
    """Sentences that claim support for a host the claim file does not mark supported."""
    out = []
    unsupported = [h for h in sorted(claims["hosts"]) if claims["hosts"][h] != "supported"]
    for sentence in _SENTENCE_SPLIT.split(text):
        if not _CLAIM_RE.search(sentence) or _NEGATION_RE.search(sentence):
            continue
        for host in unsupported:
            if _host_pattern(host).search(sentence):
                out.append("%s: claims support for %s, which %s marks %r: %s"
                           % (where, host, CLAIM_FILE, claims["hosts"][host],
                              " ".join(sentence.split())[:160]))
    return out


def _strings(node, path=""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, "%s.%s" % (path, k) if path else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, "%s[%d]" % (path, i))
    elif isinstance(node, str):
        yield path, node


def _keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _keys(v)


def manifest_claims(manifest, claims: dict, where: str) -> list[str]:
    """Structural support keys, or prose claims in any string value."""
    out = ["%s: carries the support key %r; support is stated only in %s" % (where, k, CLAIM_FILE)
           for k in sorted(set(_keys(manifest)) & STRUCTURAL_CLAIM_KEYS)]
    for path, value in _strings(manifest):
        out += prose_claims(value, claims, "%s:%s" % (where, path))
    return out


# --------------------------------------------------------------------- evidence record

def _validate_command_ok(command) -> bool:
    """`agy plugin validate [<bundle>] --strict --json`, flags in any order, nothing else."""
    if not isinstance(command, str):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if argv[:3] != ["agy", "plugin", "validate"]:
        return False
    rest = argv[3:]
    flags = [a for a in rest if a.startswith("-")]
    positional = [a for a in rest if not a.startswith("-")]
    return sorted(flags) == ["--json", "--strict"] and len(positional) <= 1


def _final_statuses(value) -> list:
    if isinstance(value, list):
        return value
    return [] if value is None else [value]


def _dispatch_problems(name: str, roles_models) -> list[str]:
    if not isinstance(roles_models, list):
        return ["scenario %s: roles_models must be a list" % name]
    out = []
    for i, d in enumerate(roles_models):
        if not isinstance(d, dict):
            out.append("scenario %s: roles_models[%d] is not an object" % (name, i))
            continue
        for key in DISPATCH_KEYS:
            if not (isinstance(d.get(key), str) and d[key].strip()):
                out.append("scenario %s: roles_models[%d] has no %s" % (name, i, key))
    return out


def evidence_problems(record, host: str, spec: dict) -> list[str]:
    """Schema and content problems of one host's evidence record (pure)."""
    if not isinstance(record, dict):
        return ["%s evidence: the record is not a JSON object" % host]
    out = ["%s evidence: missing key %r" % (host, k) for k in TOP_KEYS if k not in record]
    if out:
        return out
    commit, digest = record["atlas_commit"], record["bundle_tree_sha256"]
    if not (isinstance(commit, str) and _HEX40.fullmatch(commit)):
        out.append("%s evidence: atlas_commit %r is not a 40-hex commit id" % (host, commit))
    if not (isinstance(digest, str) and _HEX64.fullmatch(digest)):
        out.append("%s evidence: bundle_tree_sha256 %r is not a sha256 hex digest" % (host, digest))
    for key in ("agy_version", "auth_mode", "environment"):
        if not (isinstance(record[key], str) and record[key].strip()):
            out.append("%s evidence: %s is empty" % (host, key))

    validate = record["validate"]
    if not isinstance(validate, dict):
        out.append("%s evidence: validate is not an object" % host)
    else:
        if not _validate_command_ok(validate.get("command")):
            out.append("%s evidence: validate.command %r is not `agy plugin validate --strict --json`"
                       % (host, validate.get("command")))
        exit_code = validate.get("exit")
        if isinstance(exit_code, bool) or exit_code != 0:
            out.append("%s evidence: strict validation exit is %r, not 0" % (host, exit_code))
        if validate.get("atlas_commit") != commit:
            out.append("%s evidence: strict validation ran at %r, the native run at %r -- both must be "
                       "the same release candidate" % (host, validate.get("atlas_commit"), commit))
        if validate.get("bundle_tree_sha256") != digest:
            out.append("%s evidence: strict validation saw bundle %r, the native run %r"
                       % (host, validate.get("bundle_tree_sha256"), digest))

    scenarios = record["scenarios"]
    if not isinstance(scenarios, dict) or not scenarios:
        return out + ["%s evidence: scenarios must be a non-empty object" % host]
    complete_ok = False
    for name in sorted(scenarios):
        sc = scenarios[name]
        if not isinstance(sc, dict):
            out.append("%s evidence: scenario %s is not an object" % (host, name))
            continue
        missing = [k for k in SCENARIO_KEYS if k not in sc]
        if missing:
            out.append("%s evidence: scenario %s is missing %s" % (host, name, ", ".join(missing)))
            continue
        result = sc["result"]
        if result not in RESULTS:
            out.append("%s evidence: scenario %s has result %r" % (host, name, result))
        elif result != "PASS":
            out.append("%s evidence: scenario %s is %s -- a %s blocks the release"
                       % (host, name, result, result))
        out += ["%s evidence: %s" % (host, p) for p in _dispatch_problems(name, sc["roles_models"])]
        for key, want in (("atlas_commit", commit), ("bundle_tree_sha256", digest)):
            if key in sc and sc[key] != want:
                out.append("%s evidence: scenario %s was run at %s %r, the record names %r"
                           % (host, name, key, sc[key], want))
        if not isinstance(sc["run_ids"], list):
            out.append("%s evidence: scenario %s run_ids is not a list" % (host, name))
        if (sc["kind"] == "complete" and result == "PASS" and isinstance(sc["run_ids"], list)
                and sc["run_ids"] and isinstance(sc["roles_models"], list) and sc["roles_models"]
                and not _dispatch_problems(name, sc["roles_models"])):
            finals = _final_statuses(sc["final_status"])
            if finals and all(f == "VERIFIED" for f in finals):
                complete_ok = True
    if not complete_ok:
        out.append("%s evidence: no `complete` scenario PASSED with run ids, final_status VERIFIED "
                   "and a complete role/model/dispatch record" % host)
    for name in spec.get("required_scenarios", []):
        if name not in scenarios:
            out.append("%s evidence: required scenario %s is absent" % (host, name))
    return out


def changed_path_problems(paths: list[str], commit: str) -> list[str]:
    """Paths changed after the evidenced commit that are not evidence or release notes."""
    bad = sorted(p for p in paths
                 if not p.startswith(EVIDENCE_DIR + "/") and p not in RELEASE_NOTES_ALLOWLIST)
    if not bad:
        return []
    return ["the evidence is for a different artifact: %d path(s) changed since %s outside %s/ "
            "and the release notes: %s" % (len(bad), commit[:12], EVIDENCE_DIR, ", ".join(bad))]


# --------------------------------------------------------------------- digest

def digest_entries(entries) -> str:
    """sha256 over (rel, kind, payload) entries in the kit's sorted(Path) order.

    kind 'L' payload = link target (str); 'F' payload = (executable: bool, data: bytes);
    'D' payload = None.
    """
    h = hashlib.sha256()
    for rel, kind, payload in sorted(entries, key=lambda e: tuple(e[0].split("/"))):
        r = rel.encode()
        if kind == "L":
            h.update(b"L\0" + r + b"\0" + payload.encode() + b"\0")
        elif kind == "F":
            executable, data = payload
            h.update(b"F\0" + r + b"\0" + (b"x" if executable else b"-") + b"\0"
                     + hashlib.sha256(data).digest())
        elif kind == "D":
            h.update(b"D\0" + r + b"\0")
        else:
            raise ValueError("unknown entry kind %r" % kind)
    return h.hexdigest()


def tree_digest_fs(root: pathlib.Path) -> str | None:
    """The kit's digest of a directory on disk (None when it is not a directory)."""
    if not root.is_dir():
        return None
    entries = []
    for p in root.rglob("*"):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            entries.append((rel, "L", os.readlink(p)))
        elif p.is_file():
            entries.append((rel, "F", (os.access(p, os.X_OK), p.read_bytes())))
        elif p.is_dir():
            entries.append((rel, "D", None))
    return digest_entries(entries)


def _git(repo: pathlib.Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, input=input_bytes)


def tree_digest_git(repo: pathlib.Path, rev: str, bundle: str) -> str | None:
    """The kit's digest of `bundle` as committed at `rev` (None when it is absent there)."""
    ls = _git(repo, "ls-tree", "-r", "-t", "-z", "%s:%s" % (rev, bundle))
    if ls.returncode != 0:
        return None
    rows = []
    for raw in ls.stdout.split(b"\0"):
        if not raw:
            continue
        meta, _, path = raw.partition(b"\t")
        mode, otype, oid = meta.decode().split()
        rows.append((path.decode(), mode, otype, oid))
    blobs = [oid for _, _, otype, oid in rows if otype == "blob"]
    content: dict[str, bytes] = {}
    if blobs:
        cat = _git(repo, "cat-file", "--batch", input_bytes=("\n".join(blobs) + "\n").encode())
        if cat.returncode != 0:
            return None
        buf, i = cat.stdout, 0
        while i < len(buf):
            nl = buf.index(b"\n", i)
            oid, _, size = buf[i:nl].decode().split()
            start = nl + 1
            content[oid] = buf[start:start + int(size)]
            i = start + int(size) + 1
    entries = []
    for rel, mode, otype, oid in rows:
        if otype == "tree":
            entries.append((rel, "D", None))
        elif mode == "120000":
            entries.append((rel, "L", content[oid].decode()))
        elif otype == "blob":
            entries.append((rel, "F", (mode == "100755", content[oid])))
        else:  # a submodule: the kit would see an opaque directory; refuse to guess
            return None
    return digest_entries(entries)


# --------------------------------------------------------------------- binding (git hand)

def binding_problems(repo: pathlib.Path, commit: str, rev: str = "HEAD") -> list[str]:
    """atlas_commit must resolve, be an ancestor of `rev`, and differ only in evidence paths."""
    if not (isinstance(commit, str) and _HEX40.fullmatch(commit)):
        return ["atlas_commit %r is not a 40-hex commit id" % (commit,)]
    if _git(repo, "rev-parse", "--verify", "-q", "%s^{commit}" % commit).returncode != 0:
        return ["CANNOT VERIFY: atlas_commit %s does not resolve in this clone (a shallow or "
                "partial clone cannot bind evidence; fetch full history)" % commit]
    anc = _git(repo, "merge-base", "--is-ancestor", commit, rev)
    if anc.returncode == 1:
        return ["atlas_commit %s is not an ancestor of %s: the evidence is for a different "
                "line of history" % (commit, rev)]
    if anc.returncode != 0:
        return ["CANNOT VERIFY: git merge-base failed: %s" % anc.stderr.decode(errors="replace").strip()]
    diff = _git(repo, "diff", "--name-only", "--no-renames", "-z", commit, rev)
    if diff.returncode != 0:
        return ["CANNOT VERIFY: git diff failed: %s" % diff.stderr.decode(errors="replace").strip()]
    paths = [p.decode() for p in diff.stdout.split(b"\0") if p]
    return changed_path_problems(paths, commit)


# --------------------------------------------------------------------- the gate

def _read(repo: pathlib.Path, rel: str) -> str:
    try:
        return (repo / rel).read_text(encoding="utf-8")
    except OSError as exc:
        raise GateInputError("cannot read %s: %s" % (rel, exc)) from None


def claim_problems(repo: pathlib.Path, claims: dict) -> list[str]:
    """README table drift, README prose claims and manifest claims (no git, no evidence)."""
    readme = _read(repo, README)
    out = readme_drift(readme, claims)
    before, block, after = _split_readme(readme)
    out += prose_claims(before + "\n\n" + after if block is not None else readme, claims, README)
    for pattern in claims.get("manifests", []):
        matches = sorted(p for p in repo.glob(pattern) if p.is_file())
        if not matches:
            out.append("%s: manifest pattern %r matches no file (stale list)" % (CLAIM_FILE, pattern))
        for path in matches:
            rel = path.relative_to(repo).as_posix()
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                out.append("%s: unreadable manifest: %s" % (rel, exc))
                continue
            out += manifest_claims(manifest, claims, rel)
    return out


def release_tags_at_head(repo: pathlib.Path) -> list[str] | None:
    """`v*` tags pointing at HEAD; None when git cannot answer (never read as "no tags")."""
    proc = _git(repo, "tag", "--points-at", "HEAD", "--list", "v*")
    if proc.returncode != 0:
        return None
    return sorted(t for t in proc.stdout.decode().split() if t)


def check(repo: pathlib.Path, when_tagged: bool = False) -> tuple[list[str], list[str]]:
    """(problems, notes) for the whole release gate against HEAD.

    `when_tagged` is the `make ci` mode: the evidence half runs only when HEAD
    carries a `v*` release tag (release-policy runs `make ci` AFTER tagging), so
    `ci` judges every release commit and stays green between releases.
    """
    rev = "HEAD"
    claims = load_claims(_read(repo, CLAIM_FILE))
    problems = claim_problems(repo, claims)
    notes = []
    if when_tagged:
        tags = release_tags_at_head(repo)
        if tags is None:
            return problems + ["CANNOT VERIFY: git could not list the tags at HEAD"], notes
        if not tags:
            notes.append("HEAD carries no v* release tag -- host claims checked, host evidence "
                         "is judged on release commits only (`make check-release` forces it)")
            return problems, notes
        notes.append("HEAD is release %s -- host evidence is judged" % ", ".join(tags))
    for host in sorted(claims["hosts"]):
        status = claims["hosts"][host]
        if host in claims.get("evidence_required", {}) and status != "supported":
            notes.append("%s: %s -- live evidence not required until it is marked supported"
                         % (host, status))
    needed = hosts_needing_evidence(claims)
    if needed:
        status = _git(repo, "status", "--porcelain", "--untracked-files=normal")
        if status.returncode != 0 or status.stdout.strip():
            problems.append("the working tree is not clean; host evidence binds a COMMIT, so commit "
                            "or remove these first:\n%s" % status.stdout.decode(errors="replace").rstrip())
    for host in needed:
        before = len(problems)
        spec = claims["evidence_required"][host]
        rel = "%s/%s.json" % (EVIDENCE_DIR, host)
        if not (repo / rel).is_file():
            problems.append("%s is marked supported but %s does not exist: no live evidence for "
                            "this release" % (host, rel))
            continue
        try:
            record = json.loads((repo / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append("%s: unreadable evidence record: %s" % (rel, exc))
            continue
        found = evidence_problems(record, host, spec)
        problems += found
        if isinstance(record, dict) and isinstance(record.get("atlas_commit"), str):
            problems += ["%s evidence: %s" % (host, p) for p in binding_problems(repo, record["atlas_commit"], rev)]
        digest = tree_digest_git(repo, rev, spec["bundle"])
        if digest is None:
            problems.append("%s evidence: %s is absent at %s, so its digest cannot be recomputed"
                            % (host, spec["bundle"], rev))
        elif isinstance(record, dict) and digest != record.get("bundle_tree_sha256"):
            problems.append("%s evidence: %s at %s has digest %s, the record names %r -- the "
                            "evidenced bundle is not the one being released"
                            % (host, spec["bundle"], rev, digest, record.get("bundle_tree_sha256")))
        if len(problems) == before:
            notes.append("%s: supported, evidence bound to %s" % (host, record["atlas_commit"]))
    return problems, notes


# --------------------------------------------------------------------- converter

def from_summary(summary: dict, validate: dict) -> dict:
    """Build an evidence record from the live kit's out/summary.json plus a validate record."""
    if not isinstance(summary, dict) or not isinstance(validate, dict):
        raise GateInputError("summary and validate must both be JSON objects")
    prov = summary.get("provenance") or {}
    scenarios = summary.get("scenarios")
    if not isinstance(scenarios, dict):
        raise GateInputError("summary.json has no 'scenarios' object")
    keep = SCENARIO_KEYS + ("reasons", "ledger_copy", "atlas_commit", "bundle_tree_sha256")
    record = {
        "agy_version": prov.get("agy_version"),
        "atlas_commit": prov.get("atlas_commit"),
        "auth_mode": prov.get("auth_mode"),
        "bundle_tree_sha256": prov.get("bundle_tree_sha256"),
        "environment": prov.get("environment"),
        "scenarios": {name: {k: sc[k] for k in keep if k in sc}
                      for name, sc in sorted(scenarios.items()) if isinstance(sc, dict)},
        "validate": {k: validate[k] for k in ("command", "exit", "atlas_commit", "bundle_tree_sha256",
                                               "agy_version", "errors", "warnings") if k in validate},
    }
    if prov.get("drift"):
        raise GateInputError("summary.json provenance reports drift: the installed plugin changed "
                             "during the run, so the record would not describe one artifact")
    return record


# --------------------------------------------------------------------- agy (optional, local)

def agy_validate(repo: pathlib.Path, bundle: str, record: pathlib.Path | None) -> int:
    agy = shutil.which("agy")
    if agy is None:
        sys.stdout.write("NOT RUN: agy not installed -- Antigravity strict validation (%s) was not run "
                         "here; this is a skip, not a pass\n" % bundle)
        return 0
    if record is not None:
        dirty = _git(repo, "status", "--porcelain", "--untracked-files=normal", "--", bundle)
        if dirty.returncode != 0 or dirty.stdout.strip():
            sys.stderr.write("agy-validate: %s differs from HEAD; a validate record must describe a "
                             "commit\n" % bundle)
            return 2
    with tempfile.TemporaryDirectory(prefix="atlas-agy-home-") as home:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home,
               "TERM": "dumb", "LANG": "C.UTF-8"}
        argv = ["agy", "plugin", "validate", bundle, "--strict", "--json"]
        proc = subprocess.run([agy] + argv[1:], cwd=str(repo), env=env, capture_output=True,
                              text=True, timeout=300)
        version = subprocess.run([agy, "--version"], env=env, capture_output=True, text=True,
                                 timeout=60).stdout.strip()
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        report = None
    findings = (report or {}).get("findings") or []
    errors = sum(1 for f in findings if isinstance(f, dict) and f.get("severity") == "error")
    warnings = sum(1 for f in findings if isinstance(f, dict) and f.get("severity") == "warning")
    sys.stdout.write("agy plugin validate %s --strict --json: exit %d, %d error(s), %d warning(s)\n"
                     % (bundle, proc.returncode, errors, warnings))
    if record is not None:
        head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
        out = {"agy_version": version, "atlas_commit": head,
               "bundle_tree_sha256": tree_digest_git(repo, "HEAD", bundle),
               "command": shlex.join(argv), "errors": errors, "exit": proc.returncode,
               "report": report, "warnings": warnings}
        record.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        sys.stdout.write("validate record: %s\n" % record)
    return 0 if proc.returncode == 0 else 1


# --------------------------------------------------------------------- CLI

def _load_json_file(path: pathlib.Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateInputError("cannot read %s: %s" % (path, exc)) from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="hostevidence.py", description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=pathlib.Path, default=_ROOT, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check", help="the release gate against HEAD")
    p_check.add_argument("--when-tagged", action="store_true",
                         help="judge host evidence only when HEAD carries a v* tag (the `make ci` mode)")
    sub.add_parser("drift", help="README table, README prose and manifest claims only")
    p_readme = sub.add_parser("readme", help="print or rewrite the generated README table")
    p_readme.add_argument("--write", action="store_true")
    p_digest = sub.add_parser("digest", help="the kit-compatible bundle digest at a revision")
    p_digest.add_argument("--rev", default="HEAD")
    p_digest.add_argument("--bundle", default="dist/antigravity")
    p_agy = sub.add_parser("agy-validate", help="optional local strict validation")
    p_agy.add_argument("--record", type=pathlib.Path)
    p_conv = sub.add_parser("from-summary", help="evidence record from the kit's summary.json")
    p_conv.add_argument("summary", type=pathlib.Path)
    p_conv.add_argument("validate", type=pathlib.Path)
    p_conv.add_argument("--out", type=pathlib.Path)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    repo = args.repo.resolve()
    try:
        if args.cmd == "check":
            problems, notes = check(repo, when_tagged=args.when_tagged)
            for n in notes:
                sys.stdout.write("host-evidence: %s\n" % n)
            for p in problems:
                sys.stderr.write("host-evidence: FAIL: %s\n" % p)
            sys.stdout.write("host-evidence: %s\n" % ("FAILED (%d problem(s))" % len(problems)
                                                      if problems else "OK"))
            return 1 if problems else 0
        claims = load_claims(_read(repo, CLAIM_FILE))
        if args.cmd == "drift":
            problems = claim_problems(repo, claims)
            for p in problems:
                sys.stderr.write("host-claims: FAIL: %s\n" % p)
            sys.stdout.write("host-claims: %s\n" % ("FAILED" if problems else "OK"))
            return 1 if problems else 0
        if args.cmd == "readme":
            if args.write:
                (repo / README).write_text(rewrite_readme(_read(repo, README), claims), encoding="utf-8")
                sys.stdout.write("README.md host-support table rewritten\n")
            else:
                sys.stdout.write(render_table(claims) + "\n")
            return 0
        if args.cmd == "digest":
            digest = tree_digest_git(repo, args.rev, args.bundle)
            if digest is None:
                sys.stderr.write("digest: %s is absent at %s\n" % (args.bundle, args.rev))
                return 2
            sys.stdout.write(digest + "\n")
            return 0
        if args.cmd == "agy-validate":
            bundle = claims.get("evidence_required", {}).get("antigravity", {}).get("bundle",
                                                                                   "dist/antigravity")
            return agy_validate(repo, bundle, args.record)
        if args.cmd == "from-summary":
            record = from_summary(_load_json_file(args.summary), _load_json_file(args.validate))
            text = json.dumps(record, indent=2, sort_keys=True) + "\n"
            if args.out:
                args.out.write_text(text, encoding="utf-8")
            else:
                sys.stdout.write(text)
            host = "antigravity"
            spec = claims.get("evidence_required", {}).get(host, {})
            for p in evidence_problems(record, host, spec):
                sys.stderr.write("from-summary: WARNING: %s\n" % p)
            return 0
    except GateInputError as exc:
        sys.stderr.write("hostevidence: %s\n" % exc)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
