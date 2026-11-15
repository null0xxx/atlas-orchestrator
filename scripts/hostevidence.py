"""Release gate: a host may only be claimed as supported with evidence bound to the release (A11, #39).

WHY THIS EXISTS. Release tooling could declare support for a host on prose alone.
For Antigravity that would mean shipping "supported" over a plugin whose strict
validation and full native run had never been recorded for the commit being
released -- the gap the WP-A spec (#27) was written to close. This module makes
the support claim one machine-readable file, binds every claim that needs live
proof to an evidence record for the release, and fails the release otherwise.
The long form is ``references/release-host-evidence.md``.

THE DESIGN.

1. **The gate judges a COMMIT, never the disk.** Every gate input -- the claim
   file, README, GLOSSARY, the manifests, the evidence record -- is read from the
   judged revision with ``git ls-tree``/``git cat-file`` (:class:`GitReader`). A
   gate input whose tree entry is a symlink (mode 120000), a submodule or a
   directory is REFUSED, so a record cannot point outside the commit. Index tricks
   (``skip-worktree``, ``assume-unchanged``), ignored files and uncommitted edits
   therefore cannot influence the verdict; the working tree is consulted only for
   a separate "the checkout differs from HEAD" WARNING. (``drift`` and ``readme``
   are developer aids over the working tree and never decide a release.)
2. **One claim file.** ``references/host-support.json`` maps each host
   (``claude-code``, ``codex``, ``opencode``, ``antigravity``; all four required)
   to ``supported`` | ``experimental`` | ``unsupported``. Which hosts need LIVE
   evidence and which scenarios must pass is data, but over a HARD-CODED FLOOR
   (:data:`EVIDENCE_FLOOR`): antigravity, its bundle ``dist/antigravity`` and the
   full scenario set. The data file may add hosts or scenarios; it can never
   remove or relocate anything in the floor (that is an input error). The file
   may also record ``minimum_versions`` (``{host: "X.Y.Z"}``): the lowest host
   release the shipped adapter was written against and measured on. It is
   recorded and shape-checked here; no gate in this module decides on it. The
   OpenCode atlas INIT does (``scripts/opencode_version.py`` refuses a host
   older than ``minimum_versions.opencode``).
3. **Every outward copy is derived or scanned.** README carries a table generated
   between ``<!-- host-support:begin -->`` and ``<!-- host-support:end -->``
   (:func:`readme_drift`). README prose outside the table and every file in
   :data:`PROSE_FLOOR` plus ``prose_files`` (GLOSSARY.md) are scanned by
   :func:`prose_claims` -- a sentence naming a host that is NOT supported beside a
   support phrase fails unless the sentence negates it -- and by
   :func:`table_claims`, which catches a markdown table whose header names support
   and whose row puts an affirmative value against such a host. Every manifest
   matched by the ``manifests`` globs is scanned for prose claims and
   STRUCTURALLY (:func:`manifest_claims`): a support key (``supportedHosts``,
   ``engines``, ...), or a host name as a key or as a whole value under any key
   other than ``keywords``, fails unless the host is supported -- except inside
   the host's own packaging (a path naming that host, e.g.
   ``.antigravity-plugin/``), whose job is to name it.
4. **The evidence record** (``references/host-evidence/<host>.json``) must carry:
   provenance (``atlas_commit`` 40-hex, ``bundle_tree_sha256``, ``agy`` = REAL,
   ``agy_version`` not FAKE, ``auth_mode``, ``environment``); ``validate``
   (``agy plugin validate <bundle> --strict --json``, positional = the floor's
   bundle, exit 0, 0 errors, 0 warnings -- truncation warnings are warnings -- at
   the same commit and digest as the run); ``preflight`` (install, agents, ping,
   conversation all PASS; install lists exactly ``atlas``, ``atlas-resume``,
   ``atlas-weave`` and 7 agents); ``installer`` (the A10 live installer test, id
   :data:`INSTALLER_ID`, exit 0, at least one test, none skipped, same commit); and
   ``scenarios`` with a kind fixed per NAME (:data:`SCENARIO_KINDS`): ``happy`` is
   the one ``complete`` run (one run, VERIFIED, dispatches, a ``ledger_copy`` and
   legal stage evidence INIT..OUTPUT); ``failing`` and ``hostile`` end UNVERIFIED;
   ``tworuns`` has exactly two run ids; ``stop-*`` are ``stop``; ``hostile`` and
   ``inject`` count only from a ``disposable-vm``. Every scenario is PASS, has run
   ids and (except ``stop``) complete role/model/dispatch records with no empty
   strings, and every non-interrupted (foreground) agy exit is 0.
5. **SHA binding.** ``atlas_commit`` must resolve and be an ancestor of the judged
   revision, and ``git diff --name-only --no-renames <atlas_commit> <rev>`` may
   touch ONLY ``references/host-evidence/**`` -- no release-notes allowlist: the
   CHANGELOG belongs in the release-candidate commit. The bundle digest is
   recomputed from the judged revision's git tree and must equal the record's.
6. **When the evidence half runs.** ``check`` (``make check-release``) always.
   ``check --mode release`` (``make ci``) when the revision is a RELEASE
   CANDIDATE (:func:`release_candidate`): it carries a ``vX.Y.Z`` tag, or the
   plugin version differs from the newest ``vX.Y.Z`` tag reachable from it -- on
   this channel the version bump IS the delivery -- or its committed claim file
   marks an evidence-requiring host supported that the tag's committed claim file
   did not (a support claim is a release even without a bump; both files are read
   from git, and an unreadable one fails closed). A development commit that keeps
   the version and the claims is skipped with an explicit note. The release order that passes is
   therefore: commit A (claim flip + README + version bump + CHANGELOG) -> run the
   kit on A -> commit B adding only the evidence record -> tag B.
7. **The digest is canonical here.** :func:`digest_entries` is THE algorithm; the
   live kit calls ``hostevidence.py digest <dir>`` instead of keeping a copy.
   sha256 over the entries in ``sorted(Path)`` order (by path COMPONENT): symlink
   ``b"L\\0"+rel+b"\\0"+target+b"\\0"``; file ``b"F\\0"+rel+b"\\0"+(b"x"|b"-")+b"\\0"
   +sha256(bytes).digest()``; directory ``b"D\\0"+rel+b"\\0"``; ``rel`` relative to
   the root, the root contributing nothing. Nothing is skipped: a ``__pycache__``
   in an installed copy is drift and fails closed. ``digest DIR`` and ``digest
   --rev R`` give identical output for identical content.

"CANNOT VERIFY" IS NOT "FALSE" (rule 2.7). A digest git cannot compute (a
submodule, a cat-file failure, a missing object), an unresolvable revision or
an agy that hangs or prints unparseable output is CANNOT VERIFY, exit 2 --
distinct from "absent" and from a gate failure (exit 1). Both block.

PROOF BOUNDARY (rule 1.3). The gate proves a record exists IN THE COMMIT, is well
formed, says PASS for every required scenario, and is bound to that commit and
bundle. It does NOT prove the record is honest: the operator writes it from the
kit's summary, and a forged file with consistent fields passes. The prose and
table scans are phrase heuristics: paraphrase ("you can now use it in agy"),
images and badges are out of reach. The pre-push hook is OPT-IN and the remote
CI lane runs AFTER publication, so the guarantee is the local hook plus the
release policy, not a server-side block.

LOCAL ``agy``. ``agy-validate`` runs ``agy plugin validate <bundle> --strict
--json`` in its own process group with ``HOME`` pointed at a throwaway
directory, bounded by ``--timeout``. Absent ``agy`` prints ``NOT RUN: agy not
installed`` and exits 0 -- a skip said out loud, never a pass.

Stdlib only. CLI (``main(argv=None) -> int``)::

    hostevidence.py check [--rev REV] [--mode always|release]
    hostevidence.py candidate [--rev REV]      # prints candidate|not-candidate
    hostevidence.py drift                      # working tree: table, prose, manifests
    hostevidence.py readme [--write]
    hostevidence.py digest [DIR] | [--rev REV] [--bundle DIR]
    hostevidence.py agy-validate [--record FILE] [--timeout S]
    hostevidence.py installer-record --record FILE --home DIR [--timeout S]
    hostevidence.py from-summary SUMMARY VALIDATE INSTALLER [--out FILE]

Exit codes: 0 ok, 1 gate failure, 2 usage, unreadable input or CANNOT VERIFY.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

CLAIM_FILE = "references/host-support.json"
EVIDENCE_DIR = "references/host-evidence"
README = "README.md"
VERSION_FILE = ".claude-plugin/plugin.json"
#: Files whose prose is always scanned, whatever the claim file says.
PROSE_FLOOR = ("GLOSSARY.md",)
REQUIRED_HOSTS = ("antigravity", "claude-code", "codex", "opencode")

BEGIN = "<!-- host-support:begin -->"
END = "<!-- host-support:end -->"

STATUSES = ("supported", "experimental", "unsupported")
RESULTS = ("PASS", "FAIL", "NOT_RUN", "FAKE_PASS")

#: Scenario name -> the only kind it may carry. `complete` is reachable ONLY as `happy`.
SCENARIO_KINDS = {
    "happy": "complete", "failing": "failing", "hostile": "hostile", "inject": "inject",
    "resume": "resume", "tworuns": "tworuns",
    "stop-acceptance": "stop", "stop-permission": "stop", "stop-scope": "stop",
}
#: The hard floor: the data file may add to it, never remove from it.
EVIDENCE_FLOOR = {
    "antigravity": {"bundle": "dist/antigravity", "required_scenarios": sorted(SCENARIO_KINDS)},
}
PREFLIGHT_CHECKS = ("agents", "conversation", "install", "ping")
PREFLIGHT_SKILLS = ["atlas", "atlas-resume", "atlas-weave"]
PREFLIGHT_AGENTS = 7
#: Stable id of the A10 live installer proof, and the command it stands for.
INSTALLER_ID = "a10-live-agy-installer"
INSTALLER_COMMAND = "ATLAS_LIVE_AGY=1 python3 -m unittest tests.test_atlasctl_antigravity.TestLiveAgy -v"
INSTALLER_TEST = "tests.test_atlasctl_antigravity.TestLiveAgy"

SCENARIO_KEYS = ("kind", "result", "commands", "agy_exit", "run_ids", "sessions",
                 "roles_models", "final_status", "evidence")
TOP_KEYS = ("atlas_commit", "bundle_tree_sha256", "agy", "agy_version", "auth_mode",
            "environment", "validate", "preflight", "installer", "scenarios")
DISPATCH_KEYS = ("role", "tier", "tier_source", "model_id", "model_id_reason", "dispatch_id")
TIER_NAMES = frozenset({"flash", "pro", "inherit"})
STRUCTURAL_CLAIM_KEYS = frozenset({
    "compatibility", "engines", "hostSupport", "host_support", "platforms",
    "supportedHosts", "supported_hosts", "supportedPlatforms", "supported_platforms",
})

_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
RELEASE_TAG_RE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_CLAIM_RE = re.compile(
    r"\b(?:supports?|supported|works (?:on|with|in)|runs (?:on|in)|compatible with|"
    r"production[- ](?:grade|ready)|ready for)\b", re.I)
_NEGATION_RE = re.compile(
    r"\b(?:not|never|isn't|aren't|experimental|unsupported|unproven)\b", re.I)
_AFFIRMATIVE_CELL = re.compile(r"(?:yes|y|full|native|stable|ga|supported|✓|✔|✅)", re.I)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n\s*\n|\n(?=\s*[-*|#])")
HOST_ALIASES = {
    "antigravity": ("antigravity", "agy"),
    "claude-code": ("claude code", "claude-code"),
    "codex": ("codex",),
    "opencode": ("opencode",),
}
AGY_TIMEOUT_S = 300
INSTALLER_TIMEOUT_S = 1800


class GateInputError(Exception):
    """An input could not be read, parsed or trusted (exit 2, not a finding)."""


class CannotVerify(GateInputError):
    """The fact the gate needs could not be established (exit 2; rule 2.7)."""


# --------------------------------------------------------------------- readers

def _git(repo: pathlib.Path, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *args],
                          capture_output=True, input=input_bytes)


def _glob_match(path: str, pattern: str) -> bool:
    """Segment-wise fnmatch: `*` never crosses `/`."""
    p, q = path.split("/"), pattern.split("/")
    return len(p) == len(q) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(p, q))


class GitReader:
    """Gate inputs as committed at one revision. Symlinks, submodules and trees are refused."""

    def __init__(self, repo: pathlib.Path, rev: str):
        self.repo = repo
        proc = _git(repo, "rev-parse", "--verify", "-q", "%s^{commit}" % rev)
        if proc.returncode != 0:
            raise CannotVerify("CANNOT VERIFY: revision %r does not resolve to a commit" % rev)
        self.sha = proc.stdout.decode().strip()
        self.where = "%s (%s)" % (rev, self.sha[:12])
        self._files = None

    def files(self) -> dict[str, str]:
        """{path: mode} of every non-tree entry in the commit."""
        if self._files is None:
            ls = _git(self.repo, "ls-tree", "-r", "-z", "--full-tree", self.sha)
            if ls.returncode != 0:
                raise CannotVerify("CANNOT VERIFY: git ls-tree %s failed" % self.sha)
            out = {}
            for raw in ls.stdout.split(b"\0"):
                if raw:
                    meta, _, path = raw.partition(b"\t")
                    out[path.decode()] = meta.decode().split()[0]
            self._files = out
        return self._files

    def read(self, path: str, follow_in_tree: bool = False) -> str | None:
        """The committed text of `path`, None when absent; refuses non-regular entries.

        `follow_in_tree` (manifests only): a symlink whose target is a REGULAR file
        committed in the same tree is read through, one hop; any other symlink is refused.
        """
        if follow_in_tree and self.files().get(path) == "120000":
            target = self.read_link(path)
            resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
            if (target.startswith("/") or resolved.startswith("..")
                    or self.files().get(resolved) not in ("100644", "100755")):
                raise GateInputError("REFUSED: %s in %s is a symlink to %r, which is not a regular "
                                     "file in the same commit" % (path, self.where, target))
            return self.read(resolved)
        ls = _git(self.repo, "ls-tree", "-z", self.sha, "--", path)
        if ls.returncode != 0:
            raise CannotVerify("CANNOT VERIFY: git ls-tree %s -- %s failed" % (self.sha, path))
        rows = [r for r in ls.stdout.split(b"\0") if r]
        match = [r for r in rows if r.partition(b"\t")[2].decode() == path]
        if not match:
            return None
        mode, otype, oid = match[0].partition(b"\t")[0].decode().split()
        if mode == "120000":
            raise GateInputError("REFUSED: %s is a symlink in %s; a gate input must be a regular "
                                 "committed file" % (path, self.where))
        if otype != "blob":
            raise GateInputError("REFUSED: %s is a %s in %s, not a regular file" % (path, otype, self.where))
        blob = _git(self.repo, "cat-file", "blob", oid)
        if blob.returncode != 0:
            raise CannotVerify("CANNOT VERIFY: cannot read %s from %s" % (path, self.where))
        try:
            return blob.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise GateInputError("REFUSED: %s in %s is not UTF-8" % (path, self.where)) from None

    def read_link(self, path: str) -> str:
        blob = _git(self.repo, "cat-file", "blob", "%s:%s" % (self.sha, path))
        if blob.returncode != 0:
            raise CannotVerify("CANNOT VERIFY: cannot read the link %s from %s" % (path, self.where))
        return blob.stdout.decode(errors="replace")

    def glob(self, pattern: str) -> list[str]:
        return sorted(p for p in self.files() if _glob_match(p, pattern))


class DiskReader:
    """The working tree, for the developer aids `drift`/`readme` only. Never decides a release."""

    def __init__(self, repo: pathlib.Path):
        self.repo = repo
        self.where = "the working tree"

    def read(self, path: str, follow_in_tree: bool = False) -> str | None:
        p = self.repo / path
        if p.is_symlink():
            if follow_in_tree:
                target = os.readlink(p)
                resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
                if not target.startswith("/") and not resolved.startswith(".."):
                    return self.read(resolved)
            raise GateInputError("REFUSED: %s is a symlink" % path)
        if not p.exists():
            return None
        if not p.is_file():
            raise GateInputError("REFUSED: %s is not a regular file" % path)
        try:
            return p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise GateInputError("cannot read %s: %s" % (path, exc)) from None

    def glob(self, pattern: str) -> list[str]:
        return sorted(p.relative_to(self.repo).as_posix() for p in self.repo.glob(pattern)
                      if p.is_file() or p.is_symlink())


# --------------------------------------------------------------------- claims

def load_claims(text: str | None) -> dict:
    """Parse and validate the claim file and merge it over the floor. Raises GateInputError."""
    if text is None:
        raise GateInputError("%s does not exist" % CLAIM_FILE)
    try:
        claims = json.loads(text)
    except ValueError as exc:
        raise GateInputError("%s is not valid JSON: %s" % (CLAIM_FILE, exc)) from None
    if not isinstance(claims, dict) or claims.get("schema") != 1:
        raise GateInputError("%s: expected an object with schema 1" % CLAIM_FILE)
    hosts = claims.get("hosts")
    if not isinstance(hosts, dict):
        raise GateInputError("%s: 'hosts' must be an object" % CLAIM_FILE)
    missing = [h for h in REQUIRED_HOSTS if h not in hosts]
    if missing:
        raise GateInputError("%s: hosts must state every host; missing %s" % (CLAIM_FILE, ", ".join(missing)))
    for host, status in hosts.items():
        if status not in STATUSES:
            raise GateInputError("%s: host %r has status %r (allowed: %s)"
                                 % (CLAIM_FILE, host, status, ", ".join(STATUSES)))
    required = claims.get("evidence_required", {})
    if not isinstance(required, dict):
        raise GateInputError("%s: 'evidence_required' must be an object" % CLAIM_FILE)
    merged = {h: {"bundle": s["bundle"], "required_scenarios": list(s["required_scenarios"])}
              for h, s in EVIDENCE_FLOOR.items()}
    for host, spec in required.items():
        if host not in hosts:
            raise GateInputError("%s: evidence_required names unknown host %r" % (CLAIM_FILE, host))
        if (not isinstance(spec, dict) or not isinstance(spec.get("bundle"), str)
                or not isinstance(spec.get("required_scenarios"), list)):
            raise GateInputError("%s: evidence_required[%r] needs 'bundle' and 'required_scenarios'"
                                 % (CLAIM_FILE, host))
        floor = merged.get(host)
        if floor and spec["bundle"] != floor["bundle"]:
            raise GateInputError("%s: evidence_required[%r].bundle may not move the floor's %r"
                                 % (CLAIM_FILE, host, floor["bundle"]))
        base = floor["required_scenarios"] if floor else []
        merged[host] = {"bundle": spec["bundle"],
                        "required_scenarios": sorted(set(base) | set(spec["required_scenarios"]))}
    manifests = claims.get("manifests", [])
    prose = claims.get("prose_files", [])
    for key, value in (("manifests", manifests), ("prose_files", prose)):
        if not isinstance(value, list) or not all(isinstance(m, str) for m in value):
            raise GateInputError("%s: %r must be a list of strings" % (CLAIM_FILE, key))
    minimums = claims.get("minimum_versions", {})
    if not isinstance(minimums, dict):
        raise GateInputError("%s: 'minimum_versions' must be an object" % CLAIM_FILE)
    for host, version in minimums.items():
        if host not in hosts:
            raise GateInputError("%s: minimum_versions names unknown host %r" % (CLAIM_FILE, host))
        try:
            version_tuple(version)
        except GateInputError as exc:
            raise GateInputError("%s: minimum_versions[%r]: %s" % (CLAIM_FILE, host, exc)) from None
    out = dict(claims)
    out["evidence_required"] = merged
    out["minimum_versions"] = dict(minimums)
    out["prose_files"] = sorted(set(PROSE_FLOOR) | set(prose))
    return out


def version_tuple(version) -> tuple[int, int, int]:
    """``"2.2.5"`` -> ``(2, 2, 5)``, so versions compare numerically. Raises GateInputError
    for anything that is not exactly ``X.Y.Z`` in digits (no ``v``, no suffix)."""
    match = _VERSION_RE.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        raise GateInputError("%r is not an X.Y.Z version" % (version,))
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def hosts_needing_evidence(claims: dict) -> list[str]:
    """Hosts marked supported whose support must be proved live (floor included), sorted."""
    required = set(EVIDENCE_FLOOR) | set(claims.get("evidence_required", {}))
    return sorted(h for h in required if claims["hosts"].get(h) == "supported")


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
            # Plain text, not a backticked path: the record does not exist until a release.
            ev = "required when supported (%s/%s.json)" % (EVIDENCE_DIR, host)
        else:
            ev = "not required"
        lines.append("| %s | %s | %s |" % (_display(claims, host), status, ev))
    lines += ["", END]
    return "\n".join(lines)


def _split_readme(readme: str) -> tuple[str, str | None, str]:
    b, e = readme.find(BEGIN), readme.find(END)
    if b < 0 or e < 0 or e < b or readme.count(BEGIN) != 1 or readme.count(END) != 1:
        return readme, None, ""
    return readme[:b], readme[b:e + len(END)], readme[e + len(END):]


def readme_drift(readme: str, claims: dict) -> list[str]:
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


def _not_supported(claims: dict) -> list[str]:
    return [h for h in sorted(claims["hosts"]) if claims["hosts"][h] != "supported"]


def prose_claims(text: str, claims: dict, where: str) -> list[str]:
    """Sentences that claim support for a host the claim file does not mark supported."""
    out = []
    for sentence in _SENTENCE_SPLIT.split(text):
        if not _CLAIM_RE.search(sentence) or _NEGATION_RE.search(sentence):
            continue
        for host in _not_supported(claims):
            if _host_pattern(host).search(sentence):
                out.append("%s: claims support for %s, which %s marks %r: %s"
                           % (where, host, CLAIM_FILE, claims["hosts"][host],
                              " ".join(sentence.split())[:160]))
    return out


def _cells(line: str) -> list[str]:
    return [c.strip().strip("*_`").strip() for c in line.strip().strip("|").split("|")]


def table_claims(text: str, claims: dict, where: str) -> list[str]:
    """Markdown tables whose header names support and whose row affirms it for a non-supported host."""
    out = []
    lines = text.splitlines()
    for i in range(len(lines) - 1):
        head, rule = lines[i], lines[i + 1]
        if "|" not in head or not re.fullmatch(r"\s*\|?[\s:|-]+\|?\s*", rule) or "-" not in rule:
            continue
        cols = [j for j, c in enumerate(_cells(head)) if _CLAIM_RE.search(c)]
        if not cols:
            continue
        for row in lines[i + 2:]:
            if "|" not in row:
                break
            cells = _cells(row)
            for host in _not_supported(claims):
                if not any(_host_pattern(host).search(c) for c in cells):
                    continue
                for j in cols:
                    if j < len(cells) and _AFFIRMATIVE_CELL.fullmatch(cells[j]):
                        out.append("%s: a support table marks %s %r, which %s marks %r"
                                   % (where, host, cells[j], CLAIM_FILE, claims["hosts"][host]))
    return out


def _strings(node, path=()):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, path + (str(k),))
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v, path)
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


def _own_packaging(where: str, host: str) -> bool:
    """A manifest under a path naming the host is that host's packaging."""
    directories = where.lower().split("/")[:-1]
    names = [n.replace(" ", "-") for n in (host,) + HOST_ALIASES.get(host, ())]
    return any(re.search(r"(?:^|[^a-z0-9])%s(?:$|[^a-z0-9])" % re.escape(n), d)
               for d in directories for n in names)


def manifest_claims(manifest, claims: dict, where: str) -> list[str]:
    """Structural support keys, host names as keys or whole values, and prose claims."""
    out = ["%s: carries the support key %r; support is stated only in %s" % (where, k, CLAIM_FILE)
           for k in sorted(set(_keys(manifest)) & STRUCTURAL_CLAIM_KEYS)]
    for host in _not_supported(claims):
        if _own_packaging(where, host):
            continue
        names = {n.lower() for n in (host,) + HOST_ALIASES.get(host, ())}
        for k in sorted({str(k) for k in _keys(manifest)}):
            if k.lower() in names:
                out.append("%s: names %s as a key; %s marks it %r" % (where, host, CLAIM_FILE,
                                                                      claims["hosts"][host]))
        for path, value in _strings(manifest):
            if "keywords" in path:
                continue
            if value.strip().lower() in names:
                out.append("%s:%s: names %s as a value; %s marks it %r"
                           % (where, ".".join(path), host, CLAIM_FILE, claims["hosts"][host]))
    for path, value in _strings(manifest):
        out += prose_claims(value, claims, "%s:%s" % (where, ".".join(path)))
    return out


def claim_problems(reader, claims: dict) -> list[str]:
    """README table drift, prose and table claims in README and prose files, manifest claims."""
    readme = reader.read(README)
    if readme is None:
        return ["README.md does not exist in %s" % reader.where]
    out = readme_drift(readme, claims)
    before, block, after = _split_readme(readme)
    body = before + "\n\n" + after if block is not None else readme
    out += prose_claims(body, claims, README) + table_claims(body, claims, README)
    for rel in claims["prose_files"]:
        text = reader.read(rel)
        if text is None:
            out.append("%s: prose file %s does not exist in %s" % (CLAIM_FILE, rel, reader.where))
            continue
        out += prose_claims(text, claims, rel) + table_claims(text, claims, rel)
    for pattern in claims.get("manifests", []):
        matches = reader.glob(pattern)
        if not matches:
            out.append("%s: manifest pattern %r matches no file in %s (stale list)"
                       % (CLAIM_FILE, pattern, reader.where))
        for rel in matches:
            try:
                manifest = json.loads(reader.read(rel, follow_in_tree=True) or "")
            except ValueError as exc:
                out.append("%s: unreadable manifest: %s" % (rel, exc))
                continue
            out += manifest_claims(manifest, claims, rel)
    return out


# --------------------------------------------------------------------- evidence record

def _validate_command_ok(command, bundle: str | None = None) -> bool:
    """`agy plugin validate <bundle> --strict --json`, flags in any order, nothing else."""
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
    if sorted(flags) != ["--json", "--strict"] or len(positional) != 1:
        return False
    return bundle is None or positional[0].rstrip("/") == bundle.rstrip("/")


def _nonempty_str(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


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
            if not _nonempty_str(d.get(key)):
                out.append("scenario %s: roles_models[%d] has no %s" % (name, i, key))
        mid = d.get("model_id")
        if _nonempty_str(mid) and mid in TIER_NAMES:
            out.append("scenario %s: roles_models[%d] records tier %r as concrete model_id -- "
                       "requesting a tier is not proof of concrete model execution" % (name, i, mid))
        if d.get("tier_source") == "host-requested-tier" and _nonempty_str(mid) and mid != "unavailable":
            out.append("scenario %s: roles_models[%d] has tier_source 'host-requested-tier' "
                       "so model_id must be 'unavailable', got %r" % (name, i, mid))
    return out


def _preflight_problems(pre) -> list[str]:
    if not isinstance(pre, dict) or not isinstance(pre.get("checks"), dict):
        return ["preflight: no 'checks' object"]
    checks, out = pre["checks"], []
    for name in PREFLIGHT_CHECKS:
        c = checks.get(name)
        if not isinstance(c, dict) or c.get("result") != "PASS":
            out.append("preflight: check %s is %r, not PASS" % (name, (c or {}).get("result")
                                                              if isinstance(c, dict) else None))
    install = checks.get("install") if isinstance(checks.get("install"), dict) else {}
    skills = install.get("skills")
    if not isinstance(skills, list) or sorted(skills) != PREFLIGHT_SKILLS:
        out.append("preflight: install lists skills %r, not exactly %s" % (skills, PREFLIGHT_SKILLS))
    agents = install.get("agents")
    if isinstance(agents, bool) or agents != PREFLIGHT_AGENTS:
        out.append("preflight: install lists %r agents, not %d" % (agents, PREFLIGHT_AGENTS))
    return out


def _installer_problems(inst, commit: str) -> list[str]:
    if not isinstance(inst, dict):
        return ["installer: not an object"]
    out = []
    if inst.get("id") != INSTALLER_ID:
        out.append("installer: id %r is not %r" % (inst.get("id"), INSTALLER_ID))
    if inst.get("command") != INSTALLER_COMMAND:
        out.append("installer: command %r is not %r" % (inst.get("command"), INSTALLER_COMMAND))
    if isinstance(inst.get("exit"), bool) or inst.get("exit") != 0:
        out.append("installer: exit is %r, not 0" % (inst.get("exit"),))
    run = inst.get("tests_run")
    if isinstance(run, bool) or not isinstance(run, int) or run < 1:
        out.append("installer: tests_run is %r; at least one test must have run" % (run,))
    if isinstance(inst.get("skipped"), bool) or inst.get("skipped") != 0:
        out.append("installer: skipped is %r, not 0 -- a skipped live test proves nothing"
                   % (inst.get("skipped"),))
    if not _nonempty_str(inst.get("output")):
        out.append("installer: no output path recorded")
    if inst.get("atlas_commit") != commit:
        out.append("installer: ran at %r, the native run at %r -- both must be the same release "
                   "candidate" % (inst.get("atlas_commit"), commit))
    return out


def _scenario_problems(name: str, sc: dict, record: dict) -> list[str]:
    out = []
    kind, result = sc["kind"], sc["result"]
    want = SCENARIO_KINDS.get(name)
    if want is not None and kind != want:
        out.append("scenario %s has kind %r; a scenario of that name must be %r" % (name, kind, want))
    if want is None and kind == "complete":
        out.append("scenario %s: only `happy` may be the complete scenario" % name)
    if result not in RESULTS:
        out.append("scenario %s has result %r" % (name, result))
    elif result != "PASS":
        out.append("scenario %s is %s -- a %s blocks the release" % (name, result, result))
    runs = sc["run_ids"]
    if not isinstance(runs, list) or not runs or not all(_nonempty_str(r) for r in runs):
        out.append("scenario %s: run_ids must be a non-empty list of non-empty ids" % name)
        runs = []
    expected_runs = {"complete": 1, "failing": 1, "hostile": 1, "inject": 1, "tworuns": 2}.get(kind)
    if expected_runs is not None and runs and len(runs) != expected_runs:
        out.append("scenario %s: %d run id(s), a %s scenario has exactly %d"
                   % (name, len(runs), kind, expected_runs))
    out += _dispatch_problems(name, sc["roles_models"])
    if kind != "stop" and isinstance(sc["roles_models"], list) and not sc["roles_models"]:
        out.append("scenario %s: no role/model/dispatch record" % name)
    finals = _final_statuses(sc["final_status"])
    if kind == "complete" and not (finals and len(finals) == len(runs)
                                   and all(f == "VERIFIED" for f in finals)):
        out.append("scenario %s: final_status %r is not VERIFIED for its run" % (name, sc["final_status"]))
    if kind in ("failing", "hostile") and not (finals and all(f == "UNVERIFIED" for f in finals)):
        out.append("scenario %s: final_status %r -- a %s scenario must end UNVERIFIED"
                   % (name, sc["final_status"], kind))
    exits = sc["agy_exit"]
    interrupted = sc.get("interrupted") or {}
    if not isinstance(exits, dict) or not exits:
        out.append("scenario %s: agy_exit must name every agy invocation" % name)
    else:
        for phase, code in sorted(exits.items()):
            if phase in interrupted:
                continue
            if isinstance(code, bool) or code != 0:
                out.append("scenario %s: foreground agy phase %s exited %r" % (name, phase, code))
    if kind in ("hostile", "inject") and record.get("environment") != "disposable-vm":
        out.append("scenario %s counts only from a disposable-vm, not %r" % (name, record.get("environment")))
    if kind == "complete":
        if not _nonempty_str(sc.get("ledger_copy")):
            out.append("scenario %s: no ledger_copy" % name)
        stages = sc.get("stage_evidence")
        if not isinstance(stages, list) or not stages:
            out.append("scenario %s: no stage_evidence" % name)
        else:
            for i, s in enumerate(stages):
                st = s.get("stages") if isinstance(s, dict) else None
                if not (isinstance(s, dict) and s.get("legal") is True and isinstance(st, list)
                        and st and st[0] == "INIT" and st[-1] == "OUTPUT"):
                    out.append("scenario %s: stage_evidence[%d] is not a legal INIT..OUTPUT ledger" % (name, i))
            if sorted(s.get("run_id") for s in stages if isinstance(s, dict)) != sorted(runs):
                out.append("scenario %s: stage_evidence does not cover exactly its run ids" % name)
    for key, value in (("atlas_commit", record.get("atlas_commit")),
                       ("bundle_tree_sha256", record.get("bundle_tree_sha256"))):
        if key in sc and sc[key] != value:
            out.append("scenario %s was run at %s %r, the record names %r" % (name, key, sc[key], value))
    return out


def evidence_problems(record, host: str, spec: dict) -> list[str]:
    """Schema and content problems of one host's evidence record (pure)."""
    if not isinstance(record, dict):
        return ["%s evidence: the record is not a JSON object" % host]
    out = ["%s evidence: missing key %r" % (host, k) for k in TOP_KEYS if k not in record]
    if out:
        return out
    p = []
    commit, digest = record["atlas_commit"], record["bundle_tree_sha256"]
    if not (isinstance(commit, str) and _HEX40.fullmatch(commit)):
        p.append("atlas_commit %r is not a 40-hex commit id" % (commit,))
    if not (isinstance(digest, str) and _HEX64.fullmatch(digest)):
        p.append("bundle_tree_sha256 %r is not a sha256 hex digest" % (digest,))
    for key in ("agy_version", "auth_mode", "environment"):
        if not _nonempty_str(record[key]):
            p.append("%s is empty" % key)
    if record["agy"] != "REAL" or "FAKE" in str(record["agy_version"]).upper():
        p.append("produced by agy %r (%r), not a REAL agy" % (record["agy"], record["agy_version"]))

    validate = record["validate"]
    if not isinstance(validate, dict):
        p.append("validate is not an object")
    else:
        if not _validate_command_ok(validate.get("command"), spec.get("bundle")):
            p.append("validate.command %r is not `agy plugin validate %s --strict --json`"
                     % (validate.get("command"), spec.get("bundle")))
        exit_code = validate.get("exit")
        if isinstance(exit_code, bool) or exit_code != 0:
            p.append("strict validation exit is %r, not 0" % (exit_code,))
        for key in ("errors", "warnings"):
            n = validate.get(key)
            if isinstance(n, bool) or n != 0:
                p.append("strict validation reported %r %s, not 0" % (n, key))
        if validate.get("atlas_commit") != commit:
            p.append("strict validation ran at %r, the native run at %r -- both must be the same "
                     "release candidate" % (validate.get("atlas_commit"), commit))
        if validate.get("bundle_tree_sha256") != digest:
            p.append("strict validation saw bundle %r, the native run %r"
                     % (validate.get("bundle_tree_sha256"), digest))
    p += _preflight_problems(record["preflight"])
    p += _installer_problems(record["installer"], commit)

    scenarios = record["scenarios"]
    if not isinstance(scenarios, dict) or not scenarios:
        p.append("scenarios must be a non-empty object")
        scenarios = {}
    for name in sorted(scenarios):
        sc = scenarios[name]
        if not isinstance(sc, dict):
            p.append("scenario %s is not an object" % name)
            continue
        missing = [k for k in SCENARIO_KEYS if k not in sc]
        if missing:
            p.append("scenario %s is missing %s" % (name, ", ".join(missing)))
            continue
        p += _scenario_problems(name, sc, record)
    for name in spec.get("required_scenarios", []):
        if name not in scenarios:
            p.append("required scenario %s is absent" % name)
    return ["%s evidence: %s" % (host, x) for x in p]


def changed_path_problems(paths: list[str], commit: str) -> list[str]:
    """Paths changed after the evidenced commit that are not evidence."""
    bad = sorted(p for p in paths if not p.startswith(EVIDENCE_DIR + "/"))
    if not bad:
        return []
    return ["the evidence is for a different artifact: %d path(s) changed since %s outside %s/: %s"
            % (len(bad), commit[:12], EVIDENCE_DIR, ", ".join(bad))]


# --------------------------------------------------------------------- digest

def digest_entries(entries) -> str:
    """THE canonical digest: sha256 over (rel, kind, payload) in sorted(Path) order.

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
    """Digest of a directory on disk (None when absent). Nothing is skipped; specials refuse."""
    if not root.is_dir() or root.is_symlink():
        return None
    entries = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = pathlib.Path(dirpath)
        for name in dirnames + filenames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                entries.append((rel, "L", os.readlink(p)))
            elif p.is_dir():
                entries.append((rel, "D", None))
            elif p.is_file():
                try:
                    entries.append((rel, "F", (os.access(p, os.X_OK), p.read_bytes())))
                except OSError as exc:
                    raise CannotVerify("CANNOT VERIFY: cannot read %s: %s" % (rel, exc)) from None
            else:
                raise CannotVerify("CANNOT VERIFY: %s is not a file, directory or symlink" % rel)
    return digest_entries(entries)


def tree_digest_git(repo: pathlib.Path, rev: str, bundle: str) -> str | None:
    """Digest of `bundle` as committed at `rev`. None = absent there; CannotVerify = cannot compute."""
    if _git(repo, "cat-file", "-e", "%s:%s" % (rev, bundle)).returncode != 0:
        return None
    ls = _git(repo, "ls-tree", "-r", "-t", "-z", "%s:%s" % (rev, bundle))
    if ls.returncode != 0:  # present but not a directory, or git failed
        raise CannotVerify("CANNOT VERIFY: %s at %s is not a directory git can list" % (bundle, rev))
    rows = []
    for raw in ls.stdout.split(b"\0"):
        if not raw:
            continue
        meta, _, path = raw.partition(b"\t")
        mode, otype, oid = meta.decode().split()
        if otype not in ("blob", "tree"):
            raise CannotVerify("CANNOT VERIFY: %s/%s at %s is a %s (submodule); the digest of an "
                               "opaque entry cannot be computed" % (bundle, path.decode(), rev, otype))
        rows.append((path.decode(), mode, otype, oid))
    blobs = sorted({oid for _, _, otype, oid in rows if otype == "blob"})
    content: dict[str, bytes] = {}
    if blobs:
        cat = _git(repo, "cat-file", "--batch", input_bytes=("\n".join(blobs) + "\n").encode())
        if cat.returncode != 0:
            raise CannotVerify("CANNOT VERIFY: git cat-file --batch failed at %s" % rev)
        buf, i = cat.stdout, 0
        while i < len(buf):
            nl = buf.find(b"\n", i)
            header = (buf[i:nl] if nl >= 0 else buf[i:]).decode(errors="replace").split()
            if nl < 0 or len(header) != 3 or header[1] != "blob" or not header[2].isdigit():
                raise CannotVerify("CANNOT VERIFY: git cat-file returned %r" % " ".join(header))
            start, size = nl + 1, int(header[2])
            content[header[0]] = buf[start:start + size]
            i = start + size + 1
        if set(content) != set(blobs):
            raise CannotVerify("CANNOT VERIFY: git cat-file did not return every blob of %s" % bundle)
    entries = []
    for rel, mode, otype, oid in rows:
        if otype == "tree":
            entries.append((rel, "D", None))
        elif mode == "120000":
            entries.append((rel, "L", content[oid].decode()))
        else:
            entries.append((rel, "F", (mode == "100755", content[oid])))
    return digest_entries(entries)


# --------------------------------------------------------------------- binding + release candidate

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


def _release_tags(repo: pathlib.Path, *args: str) -> list[tuple[int, int, int]] | None:
    proc = _git(repo, "tag", *args)
    if proc.returncode != 0:
        return None
    out = []
    for t in proc.stdout.decode().split():
        m = RELEASE_TAG_RE.fullmatch(t)
        if m:
            out.append(tuple(int(x) for x in m.groups()))
    return sorted(out)


def release_candidate(reader: GitReader) -> tuple[bool, str]:
    """Is the commit a release candidate? Any doubt answers yes (fail closed)."""
    tagged = _release_tags(reader.repo, "--points-at", reader.sha)
    if tagged is None:
        return True, "git cannot list tags; judged as a release candidate"
    if tagged:
        return True, "carries release tag v%d.%d.%d" % tagged[-1]
    try:
        version = json.loads(reader.read(VERSION_FILE) or "")["version"]
    except (ValueError, KeyError, TypeError, GateInputError):
        return True, "cannot read the version from %s; judged as a release candidate" % VERSION_FILE
    reachable = _release_tags(reader.repo, "--merged", reader.sha)
    if not reachable:
        return True, "no vX.Y.Z tag is reachable; version %s is a first release" % version
    newest = "%d.%d.%d" % reachable[-1]
    if version != newest:
        return True, "version %s differs from the newest reachable release tag v%s" % (version, newest)
    flipped = _newly_supported(reader, "v" + newest)
    if flipped:
        claims = None
        try:
            claims = load_claims(reader.read(CLAIM_FILE))
        except GateInputError:
            pass
        active = []
        evidenced = {}
        for h in flipped:
            spec = (claims or {}).get("evidence_required", {}).get(h)
            anc = _host_evidenced_at_ancestor(reader, h, spec) if spec else None
            if anc:
                evidenced[h] = anc
            else:
                active.append(h)
        if active:
            return True, ("%s marked supported since v%s without a version bump -- a support claim is "
                          "a release" % (", ".join(active), newest))
        ev_details = ", ".join("%s support evidenced at %s" % (h, evidenced[h][:12]) for h in sorted(evidenced))
        return False, "version %s equals the newest reachable release tag v%s (%s)" % (version, newest, ev_details)
    return False, "version %s equals the newest reachable release tag v%s" % (version, newest)


def _host_evidenced_at_ancestor(reader: GitReader, host: str, spec: dict) -> str | None:
    """Return ancestor commit SHA where host was validly evidenced, or None.

    A host is already evidenced in history if:
    1. The evidence record references/host-evidence/<host>.json exists and is valid.
    2. The record was committed in an ancestor commit `c_ev` (c_ev != reader.sha).
    3. At `c_ev`, the record's atlas_commit is an ancestor and diff from atlas_commit
       touched ONLY references/host-evidence/**.
    4. At `c_ev`, bundle digest matched the record.
    5. At `c_ev`, evidence_problems had 0 problems, and host was marked supported.
    """
    rel = "%s/%s.json" % (EVIDENCE_DIR, host)
    text = reader.read(rel)
    if text is None:
        return None
    try:
        record = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(record, dict):
        return None
    atlas_commit = record.get("atlas_commit")
    if not (isinstance(atlas_commit, str) and _HEX40.fullmatch(atlas_commit)):
        return None
    bundle_digest = record.get("bundle_tree_sha256")
    if not (isinstance(bundle_digest, str) and _HEX64.fullmatch(bundle_digest)):
        return None
    if evidence_problems(record, host, spec):
        return None

    proc = _git(reader.repo, "log", "-n", "1", "--format=%H", reader.sha, "--", rel)
    if proc.returncode != 0:
        return None
    c_ev = proc.stdout.decode().strip()
    if not _HEX40.fullmatch(c_ev):
        return None
    if c_ev == reader.sha:
        return None
    if _git(reader.repo, "merge-base", "--is-ancestor", c_ev, reader.sha).returncode != 0:
        return None
    if _git(reader.repo, "merge-base", "--is-ancestor", atlas_commit, c_ev).returncode != 0:
        return None
    diff_proc = _git(reader.repo, "diff", "--name-only", "--no-renames", "-z", atlas_commit, c_ev)
    if diff_proc.returncode != 0:
        return None
    paths = [p.decode() for p in diff_proc.stdout.split(b"\0") if p]
    if changed_path_problems(paths, atlas_commit):
        return None
    try:
        digest_at_c_ev = tree_digest_git(reader.repo, c_ev, spec["bundle"])
    except CannotVerify:
        return None
    if digest_at_c_ev != bundle_digest:
        return None
    try:
        c_ev_reader = GitReader(reader.repo, c_ev)
        c_ev_claims = load_claims(c_ev_reader.read(CLAIM_FILE))
        if c_ev_claims["hosts"].get(host) != "supported":
            return None
        if c_ev_claims["evidence_required"].get(host) != spec:
            return None
    except GateInputError:
        return None
    return c_ev


def _evidence_hosts_supported(reader: GitReader) -> set[str] | None:
    """Supported hosts needing evidence per the claim file COMMITTED in `reader`; None = unreadable."""
    try:
        return set(hosts_needing_evidence(load_claims(reader.read(CLAIM_FILE))))
    except GateInputError:
        return None


def _newly_supported(reader: GitReader, tag: str) -> list[str]:
    """Evidence-requiring hosts supported at the commit but not at `tag` (both read from git).

    A claim file that cannot be read at the commit counts as claiming every floor host; one
    that cannot be read at the tag counts as claiming none -- both fail closed.
    """
    now = _evidence_hosts_supported(reader)
    if now is None:
        return sorted(EVIDENCE_FLOOR)
    try:
        then = _evidence_hosts_supported(GitReader(reader.repo, tag))
    except GateInputError:
        then = None
    return sorted(now - (then or set()))


# --------------------------------------------------------------------- the gate

def check(repo: pathlib.Path, rev: str = "HEAD", mode: str = "always") -> tuple[list[str], list[str]]:
    """(problems, notes) for the release gate, every input read from `rev`."""
    reader = GitReader(repo, rev)
    claims = load_claims(reader.read(CLAIM_FILE))
    problems = claim_problems(reader, claims)
    notes = []
    head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    if reader.sha == head:
        status = _git(repo, "status", "--porcelain", "--untracked-files=normal")
        if status.returncode != 0 or status.stdout.strip():
            notes.append("WARNING: the working tree differs from HEAD; the gate judged the commit, "
                         "not the checkout")
    if mode == "release":
        candidate, why = release_candidate(reader)
        if not candidate:
            notes.append("%s is a development commit (%s) -- host claims checked; host evidence is "
                         "judged on release candidates (`make check-release` forces it)" % (reader.where, why))
            return problems, notes
        notes.append("%s is a release candidate (%s) -- host evidence is judged" % (reader.where, why))
    for host in sorted(claims["evidence_required"]):
        if claims["hosts"][host] != "supported":
            notes.append("%s: %s -- live evidence not required until it is marked supported"
                         % (host, claims["hosts"][host]))
    for host in hosts_needing_evidence(claims):
        before = len(problems)
        spec = claims["evidence_required"][host]
        rel = "%s/%s.json" % (EVIDENCE_DIR, host)
        text = reader.read(rel)
        if text is None:
            problems.append("%s is marked supported but %s is not committed in %s: no live evidence "
                            "for this release" % (host, rel, reader.where))
            continue
        try:
            record = json.loads(text)
        except ValueError as exc:
            problems.append("%s: unreadable evidence record: %s" % (rel, exc))
            continue
        problems += evidence_problems(record, host, spec)
        if isinstance(record, dict) and isinstance(record.get("atlas_commit"), str):
            problems += ["%s evidence: %s" % (host, p)
                         for p in binding_problems(repo, record["atlas_commit"], reader.sha)]
        digest = tree_digest_git(repo, reader.sha, spec["bundle"])
        if digest is None:
            problems.append("%s evidence: %s is absent at %s, so its digest cannot be recomputed"
                            % (host, spec["bundle"], reader.where))
        elif isinstance(record, dict) and digest != record.get("bundle_tree_sha256"):
            problems.append("%s evidence: %s at %s has digest %s, the record names %r -- the "
                            "evidenced bundle is not the one being released"
                            % (host, spec["bundle"], reader.where, digest, record.get("bundle_tree_sha256")))
        if len(problems) == before:
            notes.append("%s: supported, evidence bound to %s" % (host, record["atlas_commit"]))
    return problems, notes


# --------------------------------------------------------------------- converter

def _stage_evidence(sc: dict) -> list[dict]:
    out = []
    for r in sc.get("runs") or []:
        if isinstance(r, dict):
            out.append({"run_id": r.get("run_id"), "stages": r.get("stages"),
                        "legal": (r.get("fsm") or {}).get("legal") if isinstance(r.get("fsm"), dict) else None})
    return out


def from_summary(summary: dict, validate: dict, installer: dict) -> dict:
    """Build an evidence record from the kit's out/summary.json, a validate and an installer record."""
    if not all(isinstance(x, dict) for x in (summary, validate, installer)):
        raise GateInputError("summary, validate and installer must all be JSON objects")
    prov = summary.get("provenance")
    if not isinstance(prov, dict):
        raise GateInputError("summary.json has no 'provenance' object")
    if prov.get("drift"):
        raise GateInputError("summary.json provenance reports drift: the installed plugin changed "
                             "during the run, so the record would not describe one artifact")
    scenarios = summary.get("scenarios")
    if not isinstance(scenarios, dict):
        raise GateInputError("summary.json has no 'scenarios' object")
    keep = SCENARIO_KEYS + ("reasons", "interrupted", "ledger_copy", "atlas_commit", "bundle_tree_sha256")
    out_scenarios = {}
    for name, sc in sorted(scenarios.items()):
        if not isinstance(sc, dict):
            continue
        row = {k: sc[k] for k in keep if k in sc}
        if "stage_evidence" in sc:
            row["stage_evidence"] = sc["stage_evidence"]
        elif "runs" in sc:
            row["stage_evidence"] = _stage_evidence(sc)
        out_scenarios[name] = row
    return {
        "agy": prov.get("agy"),
        "agy_version": prov.get("agy_version"),
        "atlas_commit": prov.get("atlas_commit"),
        "auth_mode": prov.get("auth_mode"),
        "bundle_tree_sha256": prov.get("bundle_tree_sha256"),
        "environment": prov.get("environment"),
        "installer": {k: installer[k] for k in ("id", "command", "exit", "tests_run", "skipped",
                                                "output", "atlas_commit") if k in installer},
        "preflight": summary.get("preflight"),
        "scenarios": out_scenarios,
        "validate": {k: validate[k] for k in ("command", "exit", "atlas_commit", "bundle_tree_sha256",
                                               "agy_version", "errors", "warnings") if k in validate},
    }


def _atomic_write(path: pathlib.Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".%s." % path.name, dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------- bounded child processes

def _run_bounded(argv: list[str], *, cwd: pathlib.Path, env: dict, timeout: float):
    """(returncode, stdout, stderr); raises subprocess.TimeoutExpired after killing the GROUP."""
    proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return proc.returncode, out, err


def _isolated_env(home: str) -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "TERM": "dumb", "LANG": "C.UTF-8"}


def agy_validate(repo: pathlib.Path, bundle: str, record: pathlib.Path | None,
                 timeout: float = AGY_TIMEOUT_S) -> int:
    agy = shutil.which("agy")
    if agy is None:
        sys.stdout.write("NOT RUN: agy not installed -- Antigravity strict validation (%s) was not run "
                         "here; this is a skip, not a pass\n" % bundle)
        return 0
    if record is not None:
        dirty = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", bundle)
        if dirty.returncode != 0 or dirty.stdout.strip():
            sys.stderr.write("agy-validate: REFUSED: %s differs from HEAD; a validate record must "
                             "describe a commit\n" % bundle)
            return 2
    argv = ["agy", "plugin", "validate", bundle, "--strict", "--json"]
    with tempfile.TemporaryDirectory(prefix="atlas-agy-home-") as home:
        env = _isolated_env(home)
        try:
            rc, stdout, _ = _run_bounded([agy] + argv[1:], cwd=repo, env=env, timeout=timeout)
            _, version, _ = _run_bounded([agy, "--version"], cwd=repo, env=env, timeout=min(timeout, 60))
        except subprocess.TimeoutExpired:
            sys.stderr.write("agy-validate: CANNOT VERIFY: agy timed out after %gs (process group "
                             "killed); strict validation did not complete\n" % timeout)
            return 2
    try:
        report = json.loads(stdout)
    except ValueError:
        report = None
    if not isinstance(report, dict):
        sys.stderr.write("agy-validate: CANNOT VERIFY: agy exited %d without a JSON report\n" % rc)
        return 2
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    errors = sum(1 for f in findings if f.get("severity") == "error")
    warnings = sum(1 for f in findings if f.get("severity") == "warning")
    truncation = sum(1 for f in findings if "only the first" in str(f.get("message", "")))
    sys.stdout.write("agy plugin validate %s --strict --json: exit %d, %d error(s), %d warning(s)\n"
                     % (bundle, rc, errors, warnings))
    if record is not None:
        head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
        out = {"agy_version": version.strip(), "atlas_commit": head,
               "bundle_tree_sha256": tree_digest_git(repo, "HEAD", bundle),
               "command": shlex.join(argv), "errors": errors, "exit": rc,
               "report": report, "truncation_warnings": truncation, "warnings": warnings}
        _atomic_write(record, json.dumps(out, indent=2, sort_keys=True) + "\n")
        sys.stdout.write("validate record: %s\n" % record)
    if rc != 0:
        sys.stderr.write("agy-validate: FAIL: strict validation exit %d\n" % rc)
        return 1
    if errors or truncation:
        sys.stderr.write("agy-validate: FAIL: %d error finding(s), %d truncation warning(s)\n"
                         % (errors, truncation))
        return 1
    return 0


_RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.M)
_SKIPPED_RE = re.compile(r"skipped=(\d+)")


def parse_unittest_output(text: str) -> tuple[int | None, int]:
    """(tests run or None, skipped) from unittest's summary."""
    ran = _RAN_RE.findall(text)
    skipped = _SKIPPED_RE.findall(text.rsplit("\nRan ", 1)[-1])
    return (int(ran[-1]) if ran else None), (int(skipped[-1]) if skipped else 0)


def installer_record(repo: pathlib.Path, record: pathlib.Path, home: pathlib.Path,
                     timeout: float = INSTALLER_TIMEOUT_S) -> int:
    """Run the A10 live installer proof and record it. Never touches the operator's HOME."""
    head = _git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    env = dict(os.environ, ATLAS_LIVE_AGY="1", ATLAS_LIVE_AGY_HOME=str(home), PYTHONPATH=str(repo))
    env.pop("PYTHONSAFEPATH", None)
    log = record.with_suffix(".out")
    try:
        rc, out, err = _run_bounded([sys.executable, "-m", "unittest", INSTALLER_TEST, "-v"],
                                    cwd=repo, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        sys.stderr.write("installer-record: CANNOT VERIFY: timed out after %gs\n" % timeout)
        return 2
    _atomic_write(log, out + err)
    ran, skipped = parse_unittest_output(err + "\n" + out)
    data = {"atlas_commit": head, "command": INSTALLER_COMMAND, "exit": rc, "id": INSTALLER_ID,
            "output": str(log), "skipped": skipped, "tests_run": ran}
    _atomic_write(record, json.dumps(data, indent=2, sort_keys=True) + "\n")
    sys.stdout.write("installer: exit %d, %s test(s), %d skipped -> %s\n" % (rc, ran, skipped, record))
    return 0 if rc == 0 and ran and not skipped else 1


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
    p_check = sub.add_parser("check", help="the release gate, every input read from --rev")
    p_check.add_argument("--rev", default="HEAD")
    p_check.add_argument("--mode", choices=("always", "release"), default="always",
                         help="release: judge evidence only on release candidates (the `make ci` mode)")
    p_cand = sub.add_parser("candidate", help="print candidate|not-candidate for --rev")
    p_cand.add_argument("--rev", default="HEAD")
    sub.add_parser("drift", help="working tree: README table, prose and manifest claims")
    p_readme = sub.add_parser("readme", help="print or rewrite the generated README table")
    p_readme.add_argument("--write", action="store_true")
    p_digest = sub.add_parser("digest", help="the canonical bundle digest of a directory or a revision")
    p_digest.add_argument("dir", nargs="?", type=pathlib.Path)
    p_digest.add_argument("--rev")
    p_digest.add_argument("--bundle", default="dist/antigravity")
    p_agy = sub.add_parser("agy-validate", help="optional local strict validation")
    p_agy.add_argument("--record", type=pathlib.Path)
    p_agy.add_argument("--timeout", type=float, default=AGY_TIMEOUT_S)
    p_inst = sub.add_parser("installer-record", help="run and record the A10 live installer proof")
    p_inst.add_argument("--record", type=pathlib.Path, required=True)
    p_inst.add_argument("--home", type=pathlib.Path, required=True)
    p_inst.add_argument("--timeout", type=float, default=INSTALLER_TIMEOUT_S)
    p_conv = sub.add_parser("from-summary", help="evidence record from the kit's summary.json")
    p_conv.add_argument("summary", type=pathlib.Path)
    p_conv.add_argument("validate", type=pathlib.Path)
    p_conv.add_argument("installer", type=pathlib.Path)
    p_conv.add_argument("--out", type=pathlib.Path)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    repo = args.repo.resolve()
    try:
        if args.cmd == "check":
            problems, notes = check(repo, args.rev, args.mode)
            for n in notes:
                sys.stdout.write("host-evidence: %s\n" % n)
            for p in problems:
                sys.stderr.write("host-evidence: FAIL: %s\n" % p)
            sys.stdout.write("host-evidence: %s\n" % ("FAILED (%d problem(s))" % len(problems)
                                                      if problems else "OK"))
            return 1 if problems else 0
        if args.cmd == "candidate":
            candidate, why = release_candidate(GitReader(repo, args.rev))
            sys.stdout.write("%s: %s\n" % ("candidate" if candidate else "not-candidate", why))
            return 0
        if args.cmd == "digest":
            if args.dir is not None:
                digest = tree_digest_fs(args.dir)
                where = str(args.dir)
            else:
                digest = tree_digest_git(repo, args.rev or "HEAD", args.bundle)
                where = "%s at %s" % (args.bundle, args.rev or "HEAD")
            if digest is None:
                sys.stderr.write("digest: %s is absent\n" % where)
                return 2
            sys.stdout.write(digest + "\n")
            return 0
        if args.cmd == "from-summary":
            record = from_summary(_load_json_file(args.summary), _load_json_file(args.validate),
                                  _load_json_file(args.installer))
            problems = evidence_problems(record, "antigravity", EVIDENCE_FLOOR["antigravity"])
            if problems:
                for p in problems:
                    sys.stderr.write("from-summary: FAIL: %s\n" % p)
                sys.stderr.write("from-summary: nothing written (%d problem(s))\n" % len(problems))
                return 1
            text = json.dumps(record, indent=2, sort_keys=True) + "\n"
            if args.out:
                _atomic_write(args.out, text)
            else:
                sys.stdout.write(text)
            return 0
        if args.cmd == "installer-record":
            return installer_record(repo, args.record, args.home, args.timeout)
        disk = DiskReader(repo)
        claims = load_claims(disk.read(CLAIM_FILE))
        if args.cmd == "drift":
            problems = claim_problems(disk, claims)
            for p in problems:
                sys.stderr.write("host-claims: FAIL: %s\n" % p)
            sys.stdout.write("host-claims: %s\n" % ("FAILED" if problems else "OK"))
            return 1 if problems else 0
        if args.cmd == "readme":
            if args.write:
                _atomic_write(repo / README, rewrite_readme(disk.read(README) or "", claims))
                sys.stdout.write("README.md host-support table rewritten\n")
            else:
                sys.stdout.write(render_table(claims) + "\n")
            return 0
        if args.cmd == "agy-validate":
            return agy_validate(repo, claims["evidence_required"]["antigravity"]["bundle"],
                                args.record, args.timeout)
    except GateInputError as exc:
        sys.stderr.write("hostevidence: %s\n" % exc)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
