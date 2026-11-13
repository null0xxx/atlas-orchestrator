"""Install-lifecycle half of the four-host migration acceptance (B10, #49; B10a-d, #51-#54).

WHAT THIS PROVES, PER HOST (Claude Code, Codex, OpenCode, Antigravity), with the REAL host
CLIs but without a single agent or model turn:

1. ``clean-install``: a fresh install in an isolated HOME, made by the candidate's own
   ``scripts/atlasctl.py``, shows exactly ``atlas``, ``atlas-resume`` and ``atlas-weave``
   from Atlas in the HOST's own inventory (``claude plugin details``, Codex ``skills/list``
   over ``codex app-server``, ``opencode --server <loopback> api skill.list``, ``agy plugin list
   --json``), each exactly once; the inventory is also fed to
   ``scripts/runtime_discovery.py`` where that validator applies (Codex, OpenCode).
2. ``upgrade``: a REAL v4.10.0 install -- made by v4.10.0's own installer from a ``git
   worktree`` of tag ``v4.10.0`` -- upgraded by the candidate's installer removes only
   proven-owned entries; seeded user skills, host settings and a separately installed
   upstream Matt Pocock plugin are byte-identical before and after (sha256 trees).
   OpenCode also gets ``upgrade-copy-receipt``: the copy installer's receipt
   (``opencode-install.json``), modelled on ``tests/test_atlasctl_catalogue_migration.py``.
3. ``upstream-coexistence``: with the upstream plugin installed separately (built from
   ``references/upstream-skills/`` in the shape the host expects), the host shows exactly
   one definition per upstream name; statically, the installed Atlas copy's
   ``references/upstream-skills`` equals the candidate's pinned ``provenance.json``.
4. ``rollback``: a second candidate apply changes nothing (sha256 tree of HOME outside the
   named host-volatile paths), then ``atlasctl rollback`` returns to v4.10.0 with the user
   set byte-identical and the v4.10.0 Atlas inventory back.

The four fixture scenarios (scoped task, failing check, unavailable capability,
interrupted-then-resumed run) need agent runs: this harness records them ``OWNER-VM``, never
PASS. ``matrix`` fills those rows from the owner-VM fixture records of the SAME Atlas commit
(``owner-vm/<short sha>/<host>.json``, written by the live kit); a record for any other commit
is never used, and a host without one stays ``OWNER-VM`` with the reason named.

GUARDS (each pinned by ``tests/test_host_acceptance.py`` and killed by a mutation):

* :func:`refusal` is an ALLOWLIST of install/list/inspect/validate argv per host CLI.
  Every host tool on the harness PATH is a generated wrapper that applies it before it
  execs the real binary, so a model turn is refused even when an installer, not the
  harness, asks for it (exit :data:`REFUSED_EXIT`, logged).
* :func:`safe_home` refuses the operator's real home, a work dir that contains it, and
  anything outside the work dir. Every command runs with exactly :data:`ENV_KEYS` as its
  whole environment -- the semantics of ``env -i``, passed as ``Popen(env=...)`` so no value
  is ever on an argv (HOME and XDG dirs inside the temp HOME, ``PATH`` = wrappers +
  ``/usr/bin:/bin``; ``~/.local/bin`` is never on it).

PROOF BOUNDARY (rule 1.3). The harness proves what the host CLIs REPORT and what the
filesystem HOLDS in a temporary HOME on this machine. It does not prove that an agent run
loads the pinned upstream copy (OWNER-VM), that a host's runtime agrees with its own
listing, or anything about IDE/desktop variants. Where a host offers no non-model,
non-authenticated inventory, the host half is NOT_RUN with that reason and only an
emulation of the host's documented scan is offered as evidence -- labelled as such.
OpenCode 2.2.5's ``--standalone api skill.list`` is NOT such an inventory: its private server
answers the first request right after "location services booted", before the skill plugins
(``opencode.config.skill``, ``opencode.config.compatibility``) have run their transforms, so
it returns an empty list -- without even the builtin skills (measured; they load ~0.3-1 s
later). The harness therefore starts ``opencode serve --hostname 127.0.0.1 --port 0`` with a
fresh per-run server password (generated here, never a user credential; no prompt, no model)
and polls ``skill.list`` through the host's own client, ``opencode --server URL api
skill.list``, until one seeded sentinel per plugin source is listed and two consecutive
snapshots agree (:meth:`Runner.opencode_skill_list`). The OpenCode emulated scan stays, as
evidence beside the host inventory.
Records redact the temp paths (``$WORK``, ``$HOME``) and secret-shaped values.

CLI::

    host_acceptance.py run --out DIR --tool claude=PATH --tool codex=PATH \\
        --tool opencode=PATH --tool agy=PATH [--hosts ...] [--candidate REV] [--work DIR]
    host_acceptance.py matrix --out DIR      # regenerate matrix.md from DIR/<host>.json
                                             # + DIR/owner-vm/<short sha>/<host>.json

Stdlib only. Exit codes: 0 records written, 2 usage or setup failure.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import pathlib
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOSTS = ("claude-code", "codex", "opencode", "antigravity")
#: host -> (the CLI the host is driven by, the atlasctl --hosts name)
HOST_TOOL = {"claude-code": "claude", "codex": "codex", "opencode": "opencode", "antigravity": "agy"}
ATLASCTL_HOST = {"claude-code": "claude", "codex": "codex", "opencode": "opencode",
                 "antigravity": "antigravity"}
DISPLAY = {"claude-code": "Claude Code", "codex": "Codex", "opencode": "OpenCode",
           "antigravity": "Antigravity CLI"}
STATUSES = ("PASS", "FAIL", "NOT_RUN", "OWNER-VM")
ATLAS_SKILLS = ("atlas", "atlas-resume", "atlas-weave")
ATLAS_PLUGIN = "atlas-orchestrator@atlas-orchestrator"
BASELINE_TAG = "v4.10.0"
UPSTREAM_PLUGIN = "mattpocock-skills"
UPSTREAM_MARKETPLACE = "mattpocock-skills-local"
REFUSED_EXIT = 97
CONTROL_SKILL = "acceptance-control"
#: OpenCode only: a second sentinel in the PROJECT ``.agents/skills``, read by the
#: compatibility plugin in one atomic pass with the home ``.agents/skills`` (which is the
#: protected upstream snapshot and is never written). Listed => that source has loaded.
CONTROL_SKILL_COMPAT = "acceptance-control-compat"
#: Seconds the served OpenCode inventory may take to list every sentinel (measured: <= 1.1 s).
OPENCODE_READY_DEADLINE = 30.0
OPENCODE_POLL_INTERVAL = 0.25
ENV_KEYS = ("HOME", "PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "LANG")
COMMAND_KEYS = ("argv", "excerpt", "exit", "stdout_sha256", "timed_out", "via")
EXCERPT = 400

CRITERIA = (
    ("clean-install", "Clean install discovers exactly atlas, atlas-weave, atlas-resume from Atlas"),
    ("upgrade", "Upgrade from v4.10.0 removes only proven-owned entries; user set byte-identical"),
    ("upgrade-copy-receipt", "OpenCode: upgrade from the copy-installer receipt"),
    ("upstream-coexistence", "Upstream plugin installed separately: one definition per name; pinned copy"),
    ("rollback", "Rollback to v4.10.0 succeeds; a second apply changes nothing"),
)
FIXTURES = (
    ("fixture-scoped-task", "one successful scoped task"),
    ("fixture-failing-check", "one failing check"),
    ("fixture-unavailable-capability", "one unavailable-capability case"),
    ("fixture-interrupted-resume", "one interrupted-then-resumed run"),
)

# --------------------------------------------------------------------------- argv allowlist
_ALLOWED = {
    "claude": (("--version",), ("plugin", "marketplace", "add"), ("plugin", "marketplace", "list"),
               ("plugin", "install"), ("plugin", "details"), ("plugin", "list"),
               ("plugin", "uninstall"), ("plugin", "update"), ("plugin", "validate")),
    "codex": (("--version",), ("plugin", "marketplace", "add"), ("plugin", "marketplace", "list"),
              ("plugin", "add"), ("plugin", "list"), ("plugin", "remove")),
    "opencode": (("--version",), ("--standalone", "api", "agent.list"), ("--standalone", "debug", "agents"),
                 ("--standalone", "debug", "config"), ("debug", "paths")),
    "agy": (("--version",), ("plugin", "install"), ("plugin", "list"), ("plugin", "uninstall"),
            ("plugin", "validate"), ("agents",)),
}
#: Exact argv (after the tool) allowed with nothing appended: the read-only inventory RPC.
_EXACT = {"codex": (("app-server", "--stdio"),),
          # the loopback v2 API server, no prompt; the harness sends it only skill.list
          "opencode": (("serve", "--hostname", "127.0.0.1", "--port", "0"),)}
#: ``--server <URL>`` is allowed only for a loopback URL and exactly these argv tails.
_LOOPBACK_URL = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}")
_SERVER_API = {"opencode": (("api", "skill.list"),)}
_MODEL_TOKENS = frozenset({"-p", "--print", "--prompt", "--prompt-interactive", "-i", "exec", "e",
                           "run", "review", "resume", "fork", "acp", "serve", "--continue",
                           "--conversation", "--input-format"})


def refusal(argv: list[str]) -> str | None:
    """None when ``argv`` is an allowed install/list/inspect command; else the reason."""
    if not argv:
        return "empty argv"
    tool = os.path.basename(argv[0])
    rest = tuple(argv[1:])
    if tool not in _ALLOWED:
        return "not an allowed host CLI: %s" % tool
    if rest in _EXACT.get(tool, ()):
        return None
    if (len(rest) >= 2 and rest[0] == "--server" and _LOOPBACK_URL.fullmatch(rest[1])
            and rest[2:] in _SERVER_API.get(tool, ())):
        return None
    bad = sorted(set(rest) & _MODEL_TOKENS)
    if bad:
        return "model-turn argument %s refused" % ", ".join(bad)
    for prefix in _ALLOWED[tool]:
        if rest[:len(prefix)] == prefix:
            return None
    return "%s %s is not an install, list, inspect or validate command" % (tool, " ".join(rest))


def safe_home(home: pathlib.Path, work: pathlib.Path) -> pathlib.Path:
    """``home`` resolved, or ValueError when it could reach the operator's real config."""
    real = pathlib.Path.home().resolve()
    work = work.resolve()
    resolved = home.resolve()
    if real == work or real.is_relative_to(work):
        raise ValueError("work dir %s contains the real home" % work)
    # The real home itself, or any parent of it, is then refused by the containment check
    # below: such a HOME inside the work dir would put the real home inside the work dir,
    # which the first check already refuses (a separate clause was an equivalent mutant).
    if resolved == work or not resolved.is_relative_to(work):
        raise ValueError("HOME %s is not inside the work dir %s" % (resolved, work))
    return resolved


# --------------------------------------------------------------------------- pure core
_SECRET = re.compile(r"(?i)\b(token|password|passwd|api[_-]?key|secret)(\s*[:=]\s*)(\S+)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def redact(text: str, subs: list[tuple[str, str]]) -> str:
    for old, new in subs:
        if old:
            text = text.replace(old, new)
    return _SECRET.sub(lambda m: m.group(1) + m.group(2) + "REDACTED", _ANSI.sub("", text))


def parse_trailing_json(text: str):
    """The JSON document atlasctl prints after any host CLI output (indent=2, top-level object)."""
    starts = [0] if text.startswith("{") else []
    starts += [m.start() + 1 for m in re.finditer(r"\n\{\n", text)]
    for start in starts:
        try:
            return json.loads(text[start:])
        except ValueError:
            continue
    raise ValueError("no trailing JSON object in output")


_COMPONENT = re.compile(r"^\s*([A-Z][A-Za-z ]*?) \((\d+)\)\s*(.*)$")


def parse_claude_details(text: str) -> dict[str, list[str]]:
    """Skills and agents from ``claude plugin details``; the listed count must match."""
    lines = text.splitlines()
    out: dict[str, list[str]] = {}
    i = 0
    while i < len(lines):
        m = _COMPONENT.match(lines[i])
        if m and m.group(1) in ("Skills", "Agents"):
            body, j = m.group(3), i + 1
            while j < len(lines) and lines[j].strip() and not _COMPONENT.match(lines[j]):
                body += " " + lines[j].strip()
                j += 1
            names = [n.strip() for n in body.split(",") if n.strip()]
            if len(names) != int(m.group(2)):
                raise ValueError("claude plugin details lists %s %s but names %d"
                                 % (m.group(2), m.group(1), len(names)))
            out[m.group(1).lower()] = names
            i = j
            continue
        i += 1
    if "skills" not in out:
        raise ValueError("no Skills line in claude plugin details output")
    out.setdefault("agents", [])
    return out


def judge_atlas_names(names: list[str]) -> tuple[str, str]:
    """PASS iff the Atlas-owned definitions are exactly the three skills, each once."""
    dupes = sorted({n for n in names if names.count(n) > 1})
    missing = sorted(set(ATLAS_SKILLS) - set(names))
    extra = sorted(set(names) - set(ATLAS_SKILLS))
    if not (dupes or missing or extra):
        return "PASS", "Atlas definitions are exactly %s" % ", ".join(ATLAS_SKILLS)
    parts = []
    if dupes:
        parts.append("duplicate %s (%d definitions in all)" % (", ".join(dupes), len(names)))
    if missing:
        parts.append("missing %s" % ", ".join(missing))
    if extra:
        parts.append("extra Atlas-owned %s" % ", ".join(extra[:12]) + (" (+%d more)" % (len(extra) - 12)
                                                                        if len(extra) > 12 else ""))
    return "FAIL", "; ".join(parts)


def judge_upstream_unique(defs: list[dict], upstream: list[str]) -> tuple[str, str, dict[str, int]]:
    counts = {name: sum(1 for d in defs if d["name"] == name) for name in sorted(upstream)}
    bad = {n: c for n, c in counts.items() if c != 1}
    if not bad:
        return "PASS", "one definition each for %d upstream names" % len(counts), counts
    detail = []
    for name, count in sorted(bad.items()):
        sources = sorted({str(d.get("source")) for d in defs if d["name"] == name})
        detail.append("%s x%d (%s)" % (name, count, ", ".join(sources) or "none"))
    return "FAIL", "upstream names not defined exactly once: " + "; ".join(detail), counts


def tree_digests(root: pathlib.Path, skip: tuple[str, ...] = ()) -> dict[str, str]:
    """rel path -> 'D' | 'L:<target>' | 'F:<sha256>'; symlinks are never followed."""
    out: dict[str, str] = {}
    if not (root.is_dir() and not root.is_symlink()):
        return out

    def skipped(rel: str) -> bool:
        return any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in skip)
    for dirpath, dirnames, filenames in os.walk(root):
        here = pathlib.Path(dirpath)
        for name in sorted(dirnames + filenames):
            path = here / name
            rel = path.relative_to(root).as_posix()
            if skipped(rel):
                if name in dirnames:
                    dirnames.remove(name)
                continue
            if path.is_symlink():
                out[rel] = "L:" + os.readlink(path)
                if name in dirnames:
                    dirnames.remove(name)
            elif path.is_dir():
                out[rel] = "D"
            else:
                try:
                    out[rel] = "F:" + hashlib.sha256(path.read_bytes()).hexdigest()
                except OSError as exc:
                    out[rel] = "E:" + exc.__class__.__name__
    return out


def tree_sha256(digests: dict[str, str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(digests):
        h.update(rel.encode() + b"\0" + digests[rel].encode() + b"\0")
    return h.hexdigest()


def tree_diff(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    return {"added": sorted(set(after) - set(before)),
            "changed": sorted(k for k in set(before) & set(after) if before[k] != after[k]),
            "removed": sorted(set(before) - set(after))}


def judge_pinned_copy(installed_root: pathlib.Path, pinned: bytes) -> tuple[str, str, dict]:
    """PASS iff the installed ``references/upstream-skills`` is byte-for-byte the pinned copy.

    The installed ``provenance.json`` must equal the candidate's (never self-certifying),
    and every file it lists must match its recorded size and sha256.
    """
    ref = installed_root / "references" / "upstream-skills"
    prov = ref / "provenance.json"
    evidence = {"pinned_provenance_sha256": hashlib.sha256(pinned).hexdigest(),
                "installed_root": str(installed_root)}
    try:
        data = prov.read_bytes()
    except OSError:
        return "FAIL", "installed copy has no references/upstream-skills/provenance.json", evidence
    evidence["installed_provenance_sha256"] = hashlib.sha256(data).hexdigest()
    if data != pinned:
        return "FAIL", "installed provenance.json differs from the candidate's pinned one", evidence
    records = json.loads(pinned).get("files", [])
    mismatches = []
    for item in records:
        try:
            body = (ref / item["path"]).read_bytes()
        except OSError:
            mismatches.append(item["path"] + " (missing)")
            continue
        if len(body) != item.get("bytes") or hashlib.sha256(body).hexdigest() != item.get("sha256"):
            mismatches.append(item["path"])
    evidence["files_checked"] = len(records)
    if mismatches or not records:
        return "FAIL", "pinned files differ: %s" % (", ".join(mismatches) or "none listed"), evidence
    return "PASS", "%d pinned files match provenance.json" % len(records), evidence


_ORDER = {"FAIL": 0, "NOT_RUN": 1, "OWNER-VM": 2, "PASS": 3}


def combine(statuses: list[str]) -> str:
    return min(statuses, key=_ORDER.__getitem__) if statuses else "NOT_RUN"


def make_check(check_id: str, host: str, criterion: str, status: str, reason: str,
               commands: list[dict] | tuple = (), evidence: dict | None = None) -> dict:
    if status not in STATUSES:
        raise ValueError("unknown status %r" % status)
    return {"id": check_id, "host": host, "criterion": criterion, "status": status,
            "reason": " ".join(reason.split()), "commands": [{k: c.get(k) for k in COMMAND_KEYS} for c in commands],
            "evidence": evidence or {}}


def _frontmatter_name(path: pathlib.Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.match(r"\A---\n(.*?)\n---", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if line.startswith("name:"):
                return line.split(":", 1)[1].strip().strip("'\"") or None
    return None


def opencode_scan(home: pathlib.Path, cwd: pathlib.Path) -> list[dict]:
    """EMULATION of OpenCode 2.2.5's skill scan (``SkillScan.scan`` as shipped): global
    config ``skill``/``skills``, ``~/.claude/skills``, ``~/.agents/skills`` and the project
    ``.opencode``/``.claude``/``.agents`` equivalents; a directory holding ``SKILL.md`` is one
    skill (not descended), dot directories are skipped, depth <= 6. Evidence only."""
    roots = [home / ".config" / "opencode" / "skill", home / ".config" / "opencode" / "skills",
             home / ".claude" / "skills", home / ".agents" / "skills"]
    for base in (".opencode", ".claude", ".agents"):
        roots += [cwd / base / "skill", cwd / base / "skills"]
    records = []
    for root in roots:
        queue = [(root, 0)]
        while queue:
            directory, depth = queue.pop(0)
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                continue
            skill = directory / "SKILL.md"
            if skill.is_file():
                records.append({"name": _frontmatter_name(skill) or directory.name,
                                "location": str(skill), "source": str(root)})
                continue
            if depth < 6:
                queue += [(e, depth + 1) for e in entries if e.is_dir() and not e.name.startswith(".")]
    return records


# --------------------------------------------------------------------------- I/O hands
@dataclass
class Context:
    work: pathlib.Path
    repo: pathlib.Path
    candidate: str
    baseline: str
    candidate_src: pathlib.Path
    baseline_src: pathlib.Path
    tools: dict[str, str]
    python: str = "/usr/bin/python3"
    upstream: pathlib.Path | None = None
    versions: dict[str, str] = field(default_factory=dict)

    def subs(self, home: pathlib.Path | None = None) -> list[tuple[str, str]]:
        pairs = []
        if home is not None:
            pairs.append((str(home), "$HOME"))
        pairs += [(str(self.candidate_src), "$CANDIDATE_SRC"), (str(self.baseline_src), "$BASELINE_SRC"),
                  (str(self.work), "$WORK"), (str(self.repo), "$ATLAS_REPO"),
                  (str(pathlib.Path.home()), "~")]
        return pairs


_WRAPPER = '''#!{python} -I
import json, os, signal, subprocess, sys
sys.path.insert(0, {root!r})
from scripts.host_acceptance import refusal, REFUSED_EXIT
REAL, TOOL = {real!r}, {tool!r}
argv = [TOOL] + sys.argv[1:]


def log(entry):
    path = os.environ.get("ATLAS_ACCEPT_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\\n")


why = refusal(argv)
if why:
    log({{"argv": argv, "exit": REFUSED_EXIT, "refused": why}})
    sys.stderr.write("host_acceptance guard: refused: %s\\n" % why)
    sys.exit(REFUSED_EXIT)
proc = subprocess.Popen([REAL] + sys.argv[1:])


def forward(sig, _frame):
    try:
        proc.send_signal(sig)
    except ProcessLookupError:
        pass


for _sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(_sig, forward)
rc = proc.wait()
log({{"argv": argv, "exit": rc, "refused": None}})
sys.exit(rc if rc >= 0 else 128 - rc)
'''


def write_wrappers(ctx: Context) -> pathlib.Path:
    """One guarded wrapper per available host tool in ``<work>/bin``; nothing else is there."""
    bin_dir = ctx.work / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for tool, real in sorted(ctx.tools.items()):
        if tool not in _ALLOWED:
            raise ValueError("unknown host tool %r" % tool)
        path = bin_dir / tool
        path.write_text(_WRAPPER.format(python=ctx.python, root=str(ROOT), real=real, tool=tool))
        path.chmod(0o755)
    return bin_dir


#: what a recorded loopback URL becomes: the port is random per run, the record is not.
PORT_PLACEHOLDER = "http://127.0.0.1:$PORT"


def skill_key(row: dict) -> str | None:
    """The one key a ``skill.list`` row is known by: its name, else its id, else None.

    Readiness, ``skill_list_names`` and the definitions judged all use it, so a sentinel is
    never "listed" under one key and judged under another."""
    return row.get("name") or row.get("id") or None


def skill_ids(data: list) -> list[str]:
    """The sorted keys of the rows that have one (a keyless row is never "None")."""
    return sorted(k for k in (skill_key(d) for d in data if isinstance(d, dict)) if k)


def skill_list_ready(prev_ids: list[str] | None, ids: list[str], sentinels: tuple[str, ...]) -> bool:
    """Every sentinel is listed AND the previous poll listed the same set.

    OpenCode's skill sources load one plugin transform at a time and partial snapshots
    were measured, so one snapshot holding the sentinels is not yet a settled inventory."""
    return prev_ids is not None and set(sentinels) <= set(ids) and sorted(ids) == sorted(prev_ids)


def _unport(text: str, url: str | None) -> str:
    return text.replace(url, PORT_PLACEHOLDER) if url else text


def _pump_lines(stream, lines: queue.Queue) -> None:
    """Reader thread: the server's stdout lines into ``lines``; ``None`` at EOF."""
    try:
        for raw in stream:
            lines.put(raw.decode("utf-8", "replace"))
    finally:
        lines.put(None)


def _await_loopback_url(lines: queue.Queue, end: float) -> str | None:
    """The first ``http://127.0.0.1:PORT`` the server prints before ``end``; None on EOF/timeout."""
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return None
        try:
            line = lines.get(timeout=remaining)
        except queue.Empty:
            return None
        if line is None:
            return None
        m = re.search(_LOOPBACK_URL.pattern + r"(?![0-9])", line)
        if m:
            return m.group(0)


def _stop_group(proc: subprocess.Popen, grace: float = 10.0) -> bool:
    """SIGTERM, then SIGKILL, the server's whole process group until it is gone; reap ``proc``.

    True when the harness stopped a server that was still running (an intentional stop)."""
    running = proc.poll() is None
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        until = time.monotonic() + wait
        gone = False
        while time.monotonic() < until:
            proc.poll()  # reap our own child, or it stays a group member as a zombie
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                gone = True
                break
            time.sleep(0.02)
        if gone:
            break
    proc.wait()
    return running


class Runner:
    """Commands for ONE check, in ONE temp HOME, each with an explicit minimal environment."""

    def __init__(self, ctx: Context, label: str):
        self.ctx = ctx
        self.home = safe_home(ctx.work / "homes" / label, ctx.work)
        self.home.mkdir(parents=True, exist_ok=True)
        self.bin = write_wrappers(ctx)
        self.log = ctx.work / "logs" / (label + ".jsonl")
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self._seen = 0
        self.cwd = self.home / "project"
        self.cwd.mkdir(exist_ok=True)

    def env(self) -> dict[str, str]:
        h = self.home
        return {"HOME": str(h), "PATH": "%s:/usr/bin:/bin" % self.bin,
                "XDG_CONFIG_HOME": str(h / ".config"), "XDG_DATA_HOME": str(h / ".local" / "share"),
                "XDG_CACHE_HOME": str(h / ".cache"), "XDG_STATE_HOME": str(h / ".local" / "state"),
                "CODEX_HOME": str(h / ".codex"), "CLAUDE_CONFIG_DIR": str(h / ".claude"),
                "LANG": "C.UTF-8", "ATLAS_ACCEPT_LOG": str(self.log)}

    def _exec(self, argv: list[str], timeout: float, via: str, cwd: pathlib.Path | None,
              extra_env: dict[str, str] | None = None) -> dict:
        env = dict(self.env(), **(extra_env or {}))
        record = {"argv": [redact(a, self.ctx.subs(self.home)) for a in argv], "via": via,
                  "timed_out": False, "exit": None}
        try:
            # ``env=`` is the WHOLE environment (the semantics of ``env -i``), and the values
            # stay off every argv: an ``env -i K=V`` line is readable in /proc/PID/cmdline.
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, cwd=str(cwd or self.cwd),
                                    start_new_session=True, env=env)
        except OSError as exc:
            record.update(stdout_sha256=None, excerpt="cannot start: %s" % exc, raw_stdout="")
            return record
        try:
            out, err = proc.communicate(timeout=timeout)
            record["exit"] = proc.returncode
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            record["timed_out"] = True
        text = out.decode("utf-8", "replace")
        tail = (text[-EXCERPT:] + ("\n[stderr] " + err.decode("utf-8", "replace")[-EXCERPT:] if err else ""))
        record.update(stdout_sha256=hashlib.sha256(out).hexdigest(),
                      excerpt=redact(tail, self.ctx.subs(self.home)), raw_stdout=text,
                      raw_stderr=err.decode("utf-8", "replace"))
        return record

    def available(self, tool: str) -> bool:
        return tool in self.ctx.tools

    def run(self, argv: list[str], timeout: float = 300, cwd: pathlib.Path | None = None,
            extra_env: dict[str, str] | None = None) -> dict:
        why = refusal(argv)
        if why:
            raise ValueError("host_acceptance refuses to run %r: %s" % (argv, why))
        record = self._exec(argv, timeout, "harness", cwd, extra_env)
        self.nested()  # the wrapper logged this same command: attribute it once, to the harness
        return record

    def installer(self, src: pathlib.Path, action: str, host: str, ref: str | None = None,
                  timeout: float = 900) -> tuple[dict, dict | None]:
        if action not in ("plan", "apply", "rollback"):
            raise ValueError("unknown atlasctl action %r" % action)
        argv = [self.ctx.python, "-I", str(src / "scripts" / "atlasctl.py"), action,
                "--home", str(self.home)]
        if action != "rollback":
            argv += ["--repo", str(self.ctx.repo), "--hosts", ATLASCTL_HOST[host]]
            if ref:
                argv += ["--ref", ref]
        record = self._exec(argv, timeout, "atlasctl", None)
        try:
            parsed = parse_trailing_json(record.get("raw_stdout", ""))
        except ValueError:
            parsed = None
        return record, parsed

    def opencode_skill_list(self, tool: str, sentinels: tuple[str, ...], deadline: float | None = None,
                            interval: float | None = None) -> tuple[list[dict], list | None, str]:
        """OpenCode's own ``skill.list`` from a loopback server, once its skill plugins loaded.

        Returns ``(records, data, reason)``: the command records (the server first), the
        listed skills (``None`` when not judgeable) and why not. Ready means every sentinel is
        listed AND the id set equals the previous poll's -- the plugin sources load one
        transform at a time, and partial snapshots were measured (:func:`skill_list_ready`).
        The whole call, the wait for the first ``http://127.0.0.1:PORT`` the server prints
        included (:func:`_await_loopback_url`; EOF ends that wait), is bounded by ``deadline``.

        The server password is generated here and reaches only the server and the client
        through their environments (``Popen(env=...)``, never an argv); records keep argv and
        stdout excerpts, never the environment. Records are deterministic: the random port
        is recorded as ``$PORT`` and no poll count is kept. The server's process group is always stopped and reaped (a finally
        block), and the wrapper's late log line for it is drained, so a later
        :meth:`nested` never reports it. A stop by the harness is recorded as such
        (``exit`` None, "intentional stop"); a server that exited by itself keeps its status."""
        deadline = OPENCODE_READY_DEADLINE if deadline is None else deadline
        interval = OPENCODE_POLL_INTERVAL if interval is None else interval
        password = secrets.token_urlsafe(24)
        argv = [tool, "serve", "--hostname", "127.0.0.1", "--port", "0"]
        why = refusal(argv)
        if why:
            raise ValueError("host_acceptance refuses to run %r: %s" % (argv, why))
        env = dict(self.env(), OPENCODE_SERVER_PASSWORD=password)
        serve = {"argv": list(argv), "via": "harness", "timed_out": False, "exit": None,
                 "stdout_sha256": None, "excerpt": ""}
        records = [serve]
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, cwd=str(self.cwd), start_new_session=True,
                                    env=env)
        except OSError as exc:
            serve["excerpt"] = "cannot start: %s" % exc
            return records, None, serve["excerpt"]
        lines: queue.Queue = queue.Queue()
        reader = threading.Thread(target=_pump_lines, args=(proc.stdout, lines), daemon=True)
        reader.start()
        end = time.monotonic() + deadline
        url, data, reason, stopped, polls = None, None, "", False, []
        try:
            url = _await_loopback_url(lines, end)
            if url is None:
                reason = "the server reported no loopback URL within %.1fs" % deadline
            else:
                polls, data, reason = self._poll_skill_list(tool, url, password, sentinels, end,
                                                            interval, proc)
        finally:
            stopped = _stop_group(proc)
            reader.join(5)
            proc.stdout.close()
            self.nested()  # the serve wrapper logs at exit: attributed to the record above
        status = proc.returncode
        listening = "listening on %s; " % PORT_PLACEHOLDER if url else ""
        if stopped:
            serve["excerpt"] = ("%sstopped by the harness (SIGTERM) when the inventory ended -- an "
                                "intentional stop (process status %s)" % (listening, status))
        else:
            serve["exit"] = status
            serve["excerpt"] = "%sthe server exited by itself with status %s" % (listening, status)
            if data is None:
                reason = "the server exited (status %s) before the skills were listed" % status
        for rec in polls:
            rec["argv"] = [_unport(a, url) for a in rec["argv"]]
            rec["excerpt"] = _unport(rec["excerpt"], url)
        return records + polls, data, _unport(reason, url)

    def _poll_skill_list(self, tool: str, url: str, password: str, sentinels: tuple[str, ...],
                         end: float, interval: float, proc: subprocess.Popen
                         ) -> tuple[list[dict], list | None, str]:
        """Poll until ready (see :meth:`opencode_skill_list`); the accepted or last poll record."""
        previous: list[str] | None = None
        last = None
        while time.monotonic() < end and proc.poll() is None:
            rec = self.run([tool, "--server", url, "api", "skill.list"],
                           timeout=max(1.0, min(20.0, end - time.monotonic())),
                           extra_env={"OPENCODE_PASSWORD": password})
            last = rec
            try:
                data = json.loads(rec["raw_stdout"]).get("data") if rec["exit"] == 0 else None
            except (ValueError, AttributeError):
                data = None
            if isinstance(data, list):
                ids = skill_ids(data)
                if skill_list_ready(previous, ids, sentinels):
                    rec["excerpt"] = "listed: %s" % ", ".join(ids)
                    return [rec], data, ""
                previous = ids
            time.sleep(interval)
        return [last] if last is not None else [], None, (
            "sentinels %s not stably listed within the deadline (last listing: %s)"
            % (", ".join(sentinels), ", ".join(previous or []) or "none"))

    def nested(self) -> list[dict]:
        """Host commands the wrappers saw since the last call (incl. those atlasctl ran)."""
        try:
            lines = self.log.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        new, self._seen = lines[self._seen:], len(lines)
        out = []
        for line in new:
            entry = json.loads(line)
            out.append({"argv": [redact(a, self.ctx.subs(self.home)) for a in entry["argv"]],
                        "exit": entry["exit"], "refused": entry.get("refused"),
                        "stdout_sha256": None, "timed_out": False, "via": "wrapper",
                        "excerpt": "refused: %s" % entry["refused"] if entry.get("refused") else ""})
        return out


# --------------------------------------------------------------------------- host inventories
def _inside(path: str | None, roots: list[pathlib.Path]) -> bool:
    if not path:
        return False
    try:
        real = pathlib.Path(path).resolve()
    except (OSError, RuntimeError):
        return False
    return any(real.is_relative_to(r.resolve()) for r in roots if r.exists())


def _managed(home: pathlib.Path) -> pathlib.Path:
    return home / ".local" / "share" / "atlas-orchestrator" / "current"


class Inventory:
    def __init__(self):
        self.defs: list[dict] = []
        self.commands: list[dict] = []
        self.problem: tuple[str, str] | None = None  # (status, reason) when not judgeable
        self.evidence: dict = {}
        self.atlas_roots: list[str] = []
        self.rows: list[dict] = []  # Codex skills/list rows, for the validator only


def inventory(runner: Runner, host: str) -> Inventory:
    inv = Inventory()
    home = runner.home
    tool = HOST_TOOL[host]
    if host == "claude-code":
        rec = runner.run([tool, "plugin", "list", "--json"])
        inv.commands.append(rec)
        try:
            plugins = json.loads(rec["raw_stdout"]) if rec["exit"] == 0 else None
        except ValueError:
            plugins = None
        if not isinstance(plugins, list):
            inv.problem = ("FAIL", "claude plugin list --json failed or was not a list")
            return inv
        for plugin in plugins:
            pid = plugin.get("id", "")
            name = pid.split("@", 1)[0]
            det = runner.run([tool, "plugin", "details", name])
            inv.commands.append(det)
            try:
                parsed = parse_claude_details(det["raw_stdout"])
            except ValueError as exc:
                inv.problem = ("FAIL", "claude plugin details %s: %s" % (name, exc))
                return inv
            atlas = pid == ATLAS_PLUGIN
            # A directory marketplace is READ FROM ITS FOLDER (measured, 2.1.319: "nothing to
            # update ... edits take effect at the next session"); the cache copy is then stale.
            roots = [r for r in (plugin.get("readFromFolder"), plugin.get("installPath")) if r]
            if atlas:
                inv.atlas_roots += roots[:1]
                inv.evidence["atlas_agents"] = parsed["agents"]
            inv.evidence.setdefault("plugins", []).append(
                {"id": pid, "version": plugin.get("version"), "skills": len(parsed["skills"]),
                 "installPath": redact(str(plugin.get("installPath")), runner.ctx.subs(home)),
                 "readFromFolder": redact(str(plugin.get("readFromFolder")), runner.ctx.subs(home))})
            for skill in parsed["skills"]:
                inv.defs.append({"name": skill, "display": "%s:%s" % (name, skill), "source": pid,
                                 "location": roots[0] if roots else None, "atlas": atlas})
    elif host == "codex":
        from scripts import runtime_discovery
        record = {"argv": ["codex", "app-server", "--stdio", "(initialize, skills/list)"],
                  "via": "harness", "timed_out": False}
        try:
            rows = runtime_discovery.codex_list(str(runner.bin / "codex"), runner.cwd, runner.env())
            record.update(exit=0, stdout_sha256=hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
                          excerpt="%d cwd row(s)" % len(rows))
        except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
            record.update(exit=None, stdout_sha256=None, excerpt=redact(str(exc), runner.ctx.subs(home)))
            inv.commands.append(record)
            inv.problem = ("FAIL", "Codex skills/list failed: %s" % record["excerpt"])
            return inv
        inv.commands.append(record)
        inv.rows = rows
        cache = home / ".codex" / "plugins" / "cache" / "atlas-orchestrator"
        for row in rows:
            for skill in row.get("skills", []):
                display = skill.get("name", "")
                path = skill.get("path")
                atlas = skill.get("pluginId") == ATLAS_PLUGIN or _inside(path, [_managed(home), cache])
                if skill.get("pluginId") == ATLAS_PLUGIN and path:
                    inv.atlas_roots.append(str(pathlib.Path(path).parents[4]))
                inv.defs.append({"name": display.split(":", 1)[-1], "display": display,
                                 "source": skill.get("pluginId") or skill.get("scope"),
                                 "location": path, "atlas": atlas, "scope": skill.get("scope"),
                                 "enabled": skill.get("enabled")})
        inv.atlas_roots = sorted(set(inv.atlas_roots))
    elif host == "opencode":
        records, data, why = runner.opencode_skill_list(tool, (CONTROL_SKILL, CONTROL_SKILL_COMPAT))
        inv.commands.extend(records)
        agents = runner.run([tool, "--standalone", "debug", "agents"])
        inv.commands.append(agents)
        try:
            inv.evidence["agents"] = sorted(a.get("id") for a in json.loads(agents["raw_stdout"]))
        except (ValueError, TypeError, AttributeError):
            inv.evidence["agents"] = None
        inv.atlas_roots = [str(_managed(home))]
        if not isinstance(data, list):
            inv.problem = ("FAIL", "opencode serve + api skill.list: %s" % redact(why, runner.ctx.subs(home)))
            return inv
        inv.evidence["skill_list_names"] = skill_ids(data)
        for d in data:
            if not isinstance(d, dict) or not skill_key(d):
                continue
            loc = d.get("location") or d.get("path")
            inv.defs.append({"name": skill_key(d), "display": d.get("name"),
                             "source": "opencode", "location": loc, "atlas": _inside(loc, [_managed(home)])})
    elif host == "antigravity":
        rec = runner.run([tool, "plugin", "list", "--json"])
        inv.commands.append(rec)
        try:
            listed = json.loads(rec["raw_stdout"]) if rec["exit"] == 0 else None
        except ValueError:
            listed = None
        if not isinstance(listed, list):
            inv.problem = ("FAIL", "agy plugin list --json failed or was not a list")
            return inv
        for entry in listed:
            atlas = entry.get("name") == "atlas-orchestrator"
            if atlas and entry.get("path"):
                inv.atlas_roots.append(entry["path"])
            for skill in entry.get("skills") or []:
                inv.defs.append({"name": skill, "display": skill, "source": entry.get("name"),
                                 "location": entry.get("path"), "atlas": atlas})
        inv.evidence["plugins"] = [{"name": e.get("name"), "version": e.get("version"),
                                    "skills": e.get("skills"), "agents": len(e.get("agents") or [])}
                                   for e in listed]
    for d in inv.defs:
        if d.get("location"):
            d["location"] = redact(str(d["location"]), runner.ctx.subs(home))
    return inv


def _defs_view(defs: list[dict]) -> list[dict]:
    return sorted(({k: d.get(k) for k in ("name", "display", "source", "atlas")} for d in defs),
                  key=lambda d: (d["name"] or "", str(d["source"])))


# --------------------------------------------------------------------------- fixtures
def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def seed_control(home: pathlib.Path, host: str) -> None:
    if host == "opencode":
        _write(home / ".config" / "opencode" / "skills" / CONTROL_SKILL / "SKILL.md",
               "---\nname: %s\ndescription: acceptance control skill\n---\nControl.\n" % CONTROL_SKILL)
        _write(home / "project" / ".agents" / "skills" / CONTROL_SKILL_COMPAT / "SKILL.md",
               "---\nname: %s\ndescription: acceptance control skill\n---\nControl.\n" % CONTROL_SKILL_COMPAT)


#: host -> (files seeded BEFORE the v4.10.0 install, files seeded after it)
def _user_seed(home: pathlib.Path, host: str) -> tuple[dict, dict]:
    skill = "---\nname: user-custom\ndescription: the user's own skill\n---\nMine.\n"
    if host == "claude-code":
        return ({home / ".claude" / "settings.json": json.dumps({"env": {"USER_SETTING": "1"}}, indent=2) + "\n"},
                {home / ".claude" / "skills" / "user-custom" / "SKILL.md": skill,
                 home / ".claude" / "CLAUDE.md": "user memory\n"})
    if host == "codex":
        return ({home / ".codex" / "config.toml": 'model_reasoning_summary = "concise"\n'},
                {home / ".codex" / "skills" / "user-custom" / "SKILL.md": skill,
                 home / ".codex" / "AGENTS.md": "user agents notes\n"})
    if host == "opencode":
        return ({home / ".config" / "opencode" / "opencode.json": '{"theme": "user-choice"}\n'},
                {home / ".config" / "opencode" / "skills" / "user-custom" / "SKILL.md": skill,
                 home / ".config" / "opencode" / "agent" / "user-agent.md": "---\ndescription: mine\n---\nx\n"})
    return ({home / ".gemini" / "GEMINI.md": "user memory\n"},
            {home / ".gemini" / "skills" / "user-custom" / "SKILL.md": skill})


def _protected(home: pathlib.Path, host: str, ctx: Context) -> dict[str, pathlib.Path]:
    """The user set that must stay byte-identical: user files, host settings, upstream plugin."""
    pre, post = _user_seed(home, host)
    out = {str(p.relative_to(home)): p for p in list(pre) + list(post)}
    out = {k: (p.parent if p.name == "SKILL.md" else p) for k, p in out.items()}
    upstream = {"claude-code": home / ".claude" / "plugins" / "cache" / UPSTREAM_MARKETPLACE,
                "codex": home / ".codex" / "plugins" / "cache" / UPSTREAM_MARKETPLACE,
                "opencode": home / ".agents" / "skills",
                "antigravity": home / ".gemini" / "config" / "plugins" / UPSTREAM_PLUGIN}[host]
    out["upstream:installed"] = upstream
    if ctx.upstream is not None:
        out["upstream:source"] = ctx.upstream
    return out


def _snapshot(paths: dict[str, pathlib.Path]) -> dict[str, dict[str, str]]:
    snap = {}
    for label, path in sorted(paths.items()):
        if path.is_file() and not path.is_symlink():
            snap[label] = {"": "F:" + hashlib.sha256(path.read_bytes()).hexdigest()}
        else:
            snap[label] = tree_digests(path)
    return snap


def _snap_diff(before: dict, after: dict) -> dict[str, dict]:
    out = {}
    for label in sorted(set(before) | set(after)):
        d = tree_diff(before.get(label, {}), after.get(label, {}))
        if any(d.values()):
            out[label] = d
    return out


def upstream_names(ctx: Context) -> list[str]:
    prov = json.loads((ctx.candidate_src / "references" / "upstream-skills" / "provenance.json").read_text())
    return sorted(s["name"] for s in prov["skills"])


def build_upstream(ctx: Context) -> pathlib.Path:
    """A local Matt Pocock Skills v1.3.2 plugin from the pinned 7-skill subset, in the
    manifest shape of each host (Claude, Codex and Antigravity read the same tree)."""
    dest = ctx.work / "upstream" / UPSTREAM_PLUGIN
    if dest.is_dir():
        return dest
    src = ctx.candidate_src / "references" / "upstream-skills"
    for name in upstream_names(ctx):
        shutil.copytree(src / name, dest / "skills" / name)
    shutil.copy2(src / "LICENSE", dest / "LICENSE")
    desc = "Matt Pocock Skills v1.3.2 (local acceptance copy of the pinned subset)"
    manifest = {"name": UPSTREAM_PLUGIN, "version": "1.3.2", "description": desc,
                "author": {"name": "Matt Pocock"}, "license": "MIT"}
    _write(dest / ".claude-plugin" / "plugin.json", json.dumps(manifest, indent=2) + "\n")
    _write(dest / ".claude-plugin" / "marketplace.json", json.dumps(
        {"name": UPSTREAM_MARKETPLACE, "owner": {"name": "local"},
         "plugins": [{"name": UPSTREAM_PLUGIN, "source": "./", "description": desc}]}, indent=2) + "\n")
    _write(dest / ".codex-plugin" / "plugin.json", json.dumps(dict(manifest, skills=["./skills/"]), indent=2) + "\n")
    _write(dest / ".agents" / "plugins" / "marketplace.json", json.dumps(
        {"name": UPSTREAM_MARKETPLACE, "plugins": [{
            "name": UPSTREAM_PLUGIN, "source": {"source": "local", "path": "."},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Developer Tools"}]}, indent=2) + "\n")
    _write(dest / ".antigravity-plugin" / "plugin.json", json.dumps(manifest, indent=2) + "\n")
    ctx.upstream = dest
    return dest


def install_upstream(runner: Runner, host: str) -> list[dict]:
    ctx = runner.ctx
    up = build_upstream(ctx)
    ctx.upstream = up
    tool = HOST_TOOL[host]
    if host == "claude-code":
        return [runner.run([tool, "plugin", "marketplace", "add", str(up)]),
                runner.run([tool, "plugin", "install", "%s@%s" % (UPSTREAM_PLUGIN, UPSTREAM_MARKETPLACE)])]
    if host == "codex":
        return [runner.run([tool, "plugin", "marketplace", "add", str(up)]),
                runner.run([tool, "plugin", "add", "%s@%s" % (UPSTREAM_PLUGIN, UPSTREAM_MARKETPLACE)])]
    if host == "antigravity":
        return [runner.run([tool, "plugin", "install", str(up)])]
    for name in upstream_names(ctx):  # OpenCode: the cross-host skills dir it scans
        shutil.copytree(up / "skills" / name, runner.home / ".agents" / "skills" / name)
    return []


# --------------------------------------------------------------------------- checks
def _missing(host: str, criterion: str, ctx: Context) -> dict | None:
    tool = HOST_TOOL[host]
    if tool not in ctx.tools:
        return make_check("%s/%s" % (host, criterion), host, criterion, "NOT_RUN",
                          "host CLI not installed: %s" % tool)
    return None


def _sub(name: str, status: str, reason: str) -> dict:
    return {"name": name, "status": status, "reason": " ".join(reason.split())}


def _why(rec: dict) -> str:
    """exit status plus the last stderr line of a failed command (or nothing when it passed)."""
    if rec.get("exit") == 0:
        return "exit 0"
    lines = [l for l in (rec.get("raw_stderr") or "").splitlines() if l.strip()]
    return "exit %s: %s" % (rec.get("exit"), lines[-1] if lines else rec.get("excerpt", "")[-200:])


def _finish(check_id: str, host: str, criterion: str, subs: list[dict],
            commands: list[dict], evidence: dict) -> dict:
    status = combine([s["status"] for s in subs])
    reason = "; ".join("%s: %s %s" % (s["name"], s["status"], s["reason"]) for s in subs
                       if s["status"] != "PASS") or "; ".join("%s: PASS" % s["name"] for s in subs)
    evidence = dict(evidence, subchecks=subs)
    return make_check(check_id, host, criterion, status, reason, commands, evidence)


def _validator(runner: Runner, host: str, inv: Inventory, emulated: list[dict] | None = None) -> dict:
    """Feed the inventory to the candidate's scripts/runtime_discovery.py (Codex, OpenCode)."""
    ctx = runner.ctx
    if host == "codex":
        if not inv.atlas_roots:
            return _sub("runtime_discovery", "FAIL", "no Atlas plugin row to name a trusted root")
        payload = {"result": {"data": inv.rows}}
        root = inv.atlas_roots[0]
    else:
        payload = [{"name": r["name"], "location": r["location"]} for r in (emulated or [])]
        root = str(_managed(runner.home))
    path = runner.home.parent / ("%s-inventory.json" % runner.home.name)
    path.write_text(json.dumps(payload))
    rec = runner._exec([ctx.python, "-I", str(ctx.candidate_src / "scripts" / "runtime_discovery.py"),
                        "codex" if host == "codex" else "opencode", "--input", str(path),
                        "--installed-root", root], 120, "validator", None)
    inv.commands.append(rec)
    if rec["exit"] == 0:
        return _sub("runtime_discovery" + ("" if host == "codex" else " (emulated inventory)"),
                    "PASS", rec["excerpt"].strip()[:200])
    last = (rec.get("raw_stderr") or "").strip().splitlines()[-1:] or ["exit %s" % rec["exit"]]
    return _sub("runtime_discovery" + ("" if host == "codex" else " (emulated inventory)"),
                "FAIL", redact(last[0], ctx.subs(runner.home)))


def _host_inventory_subs(runner: Runner, host: str, inv: Inventory) -> list[dict]:
    subs = []
    if inv.problem:
        subs.append(_sub("host inventory", *inv.problem))
    else:
        status, reason = judge_atlas_names([d["name"] for d in inv.defs if d["atlas"]])
        subs.append(_sub("host inventory", status, reason))
    if host == "codex" and not inv.problem:
        subs.append(_validator(runner, host, inv))
    if host == "opencode":
        emulated = opencode_scan(runner.home, runner.cwd)
        for r in emulated:
            r["atlas"] = _inside(r["location"], [_managed(runner.home)])
        status, reason = judge_atlas_names([r["name"] for r in emulated if r["atlas"]])
        subs.append(_sub("emulated OpenCode scan (evidence, not host inventory)", status, reason))
        subs.append(_validator(runner, host, inv, emulated))
        roles = sorted(p.stem for p in (runner.ctx.candidate_src / "runtimes" / "opencode" / "agent").glob("*.md"))
        listed = inv.evidence.get("agents") or []
        lacking = [r for r in roles if r not in listed]
        subs.append(_sub("opencode debug agents", "FAIL" if lacking else "PASS",
                         "missing roles %s" % lacking if lacking else "all %d Atlas roles listed" % len(roles)))
    return subs


def check_clean_install(ctx: Context, host: str) -> dict:
    criterion = "clean-install"
    missing = _missing(host, criterion, ctx)
    if missing:
        return missing
    runner = Runner(ctx, "%s-clean" % host)
    seed_control(runner.home, host)
    commands: list[dict] = []
    rec, result = runner.installer(ctx.candidate_src, "apply", host, ref=ctx.candidate)
    nested = runner.nested()
    commands += [rec] + nested
    subs = [_sub("atlasctl apply", "PASS" if rec["exit"] == 0 else "FAIL", "exit %s" % rec["exit"]),
            _only_own_host(nested, host, "atlasctl apply")]
    evidence: dict = {}
    if rec["exit"] == 0:
        inv = inventory(runner, host)
        subs += _host_inventory_subs(runner, host, inv)
        evidence["definitions"] = _defs_view(inv.defs)
        evidence.update(inv.evidence)
        if host == "antigravity" and inv.atlas_roots:
            val = runner.run(["agy", "plugin", "validate", inv.atlas_roots[0], "--strict", "--json"])
            inv.commands.append(val)
            try:
                findings = json.loads(val["raw_stdout"]).get("findings", [])
                errors = sum(1 for f in findings if f.get("severity") == "error")
                warnings = sum(1 for f in findings if f.get("severity") == "warning")
                ok = val["exit"] == 0 and errors == 0 and warnings == 0
                subs.append(_sub("agy plugin validate --strict", "PASS" if ok else "FAIL",
                                 "exit %s, %d errors, %d warnings" % (val["exit"], errors, warnings)))
            except (ValueError, AttributeError):
                subs.append(_sub("agy plugin validate --strict", "FAIL", "unparseable output"))
        commands += inv.commands + runner.nested()
    return _finish("%s/%s" % (host, criterion), host, criterion, subs, commands, evidence)


#: HOME paths written by the HOST CLIs themselves on every invocation (logs, caches,
#: sessions, backups, Git's FETCH_HEAD of a noop apply). Excluded from the "a second apply
#: changes nothing" tree and listed in each record, never silently.
VOLATILE = (".cache", ".local/state", ".local/share/opencode", ".claude/backups", ".claude.json",
            ".codex/.tmp", ".codex/log", ".codex/sessions", ".codex/cache", ".codex/models_cache.json",
            ".codex/state_5.sqlite", ".codex/state_5.sqlite-shm", ".codex/state_5.sqlite-wal",
            ".codex/*.sqlite", ".codex/*.sqlite-shm", ".codex/*.sqlite-wal",
            ".codex/installation_id", ".codex/version.json",
            ".gemini/antigravity-cli", ".gemini/config/.migrated", ".gemini/config/projects",
            ".local/share/atlas-orchestrator/current/.git", "project")
#: Host-managed Atlas trees: the host CLI (never Atlas) replaces these on update.
HOST_ATLAS_TREES = (".claude/plugins", ".codex/plugins/cache/atlas-orchestrator",
                    ".gemini/config/plugins/atlas-orchestrator", ".local/share/atlas-orchestrator")


def _rel(path: str, home: pathlib.Path) -> str:
    try:
        return pathlib.Path(path).relative_to(home).as_posix()
    except ValueError:
        return path


def _under(rel: str, prefixes) -> bool:
    return any(rel == p or rel.startswith(p.rstrip("/") + "/") or ("*" in p and fnmatch.fnmatch(rel, p))
               for p in prefixes)


def _receipt_paths(home: pathlib.Path) -> set[str]:
    data = home / ".local" / "share" / "atlas-orchestrator"
    paths: set[str] = set()
    for name in ("install.json", "opencode-install.json"):
        try:
            value = json.loads((data / name).read_text())
        except (OSError, ValueError):
            continue
        paths.update(x for x in value.get("links", []) if isinstance(x, str))
        for key in ("skills", "agents"):
            paths.update(e["path"] for e in value.get(key, []) if isinstance(e, dict) and "path" in e)
        agy = value.get("antigravity")
        if isinstance(agy, dict):
            paths.add(str(home / ".gemini" / "config" / "plugins" / "atlas-orchestrator"))
    return paths


def _judge_removals(home: pathlib.Path, result: dict | None, receipt_paths: set[str],
                    before: dict, after: dict) -> list[dict]:
    subs = []
    prune = (result or {}).get("prune") or {}
    removed = list(prune.get("removed") or [])
    unowned = list(prune.get("unowned") or [])
    unproven = sorted(p for p in removed if p not in receipt_paths)
    subs.append(_sub("prune removed only receipt-listed entries",
                     "FAIL" if unproven or unowned or prune.get("status") not in ("ok", None) else "PASS",
                     "%d removed into backup, %d unowned%s" % (len(removed), len(unowned),
                     ("; not in any receipt: %s" % [_rel(p, home) for p in unproven]) if unproven else "")))
    backup = prune.get("backup")
    if removed:
        try:
            manifest = json.loads((pathlib.Path(backup) / "manifest.json").read_text())
            recorded = {e["original"] for e in manifest.get("removals", [])}
        except (OSError, ValueError, TypeError):
            recorded = set()
        gap = sorted(set(removed) - recorded)
        subs.append(_sub("every removal recorded in the backup manifest", "FAIL" if gap else "PASS",
                         "missing %s" % gap[:5] if gap else "%d recorded" % len(recorded)))
    removed_rel = [_rel(p, home) for p in removed]
    stray = sorted(r for r in tree_diff(before, after)["removed"]
                   if not _under(r, removed_rel) and not _under(r, HOST_ATLAS_TREES) and not _under(r, VOLATILE))
    subs.append(_sub("nothing else disappeared from HOME", "FAIL" if stray else "PASS",
                     "vanished: %s" % stray[:10] if stray else "only pruned entries and host-managed Atlas trees"))
    return subs


def _home_tree(home: pathlib.Path) -> dict[str, str]:
    tree = tree_digests(home, skip=tuple(v for v in VOLATILE if "*" not in v))
    return {k: v for k, v in tree.items() if not _under(k, [v for v in VOLATILE if "*" in v])}


def _foreign(commands: list[dict], host: str) -> list[str]:
    """Host CLI calls an installer made for a host it was not asked to touch."""
    return sorted({" ".join(c["argv"][:4]) for c in commands
                   if c.get("via") == "wrapper" and os.path.basename(c["argv"][0]) != HOST_TOOL[host]})


def _only_own_host(commands: list[dict], host: str, step: str) -> dict:
    foreign = _foreign(commands, host)
    return _sub("%s invoked only %s" % (step, HOST_TOOL[host]), "FAIL" if foreign else "PASS",
                "also ran: %s" % foreign if foreign else "no other host CLI started")


def _inventory_sub(runner, host, label):
    inv = inventory(runner, host)
    if inv.problem:
        return inv, _sub(label, *inv.problem)
    status, reason = judge_atlas_names([d["name"] for d in inv.defs if d["atlas"]])
    return inv, _sub(label, status, reason)


def run_lifecycle(ctx: Context, host: str) -> list[dict]:
    """v4.10.0 install -> upstream plugin -> candidate upgrade -> second apply -> rollback."""
    ids = {c: "%s/%s" % (host, c) for c in ("upgrade", "upstream-coexistence", "rollback")}
    missing = _missing(host, "upgrade", ctx)
    if missing:
        return [make_check(ids[c], host, c, "NOT_RUN", missing["reason"]) for c in ids]
    runner = Runner(ctx, "%s-lifecycle" % host)
    home = runner.home
    seed_control(home, host)  # OpenCode: its inventory is ready only once these are listed
    pre, post = _user_seed(home, host)
    for path, text in pre.items():
        _write(path, text)
    cmds: dict[str, list[dict]] = {c: [] for c in ids}
    ev: dict[str, dict] = {c: {} for c in ids}

    old, _ = runner.installer(ctx.baseline_src, "apply", host, ref=BASELINE_TAG)
    cmds["upgrade"] += [old] + runner.nested()
    if old["exit"] != 0:
        reason = "v4.10.0 installer failed (exit %s): %s" % (old["exit"], old["excerpt"][-200:])
        return [make_check(ids[c], host, c, "FAIL", reason, cmds["upgrade"]) for c in ids]
    cmds["upgrade"] += install_upstream(runner, host) + runner.nested()
    for path, text in post.items():
        _write(path, text)
    inv_old, _ = _inventory_sub(runner, host, "v4.10.0 inventory")
    cmds["upgrade"] += inv_old.commands
    up_names = upstream_names(ctx)
    old_atlas = sorted(d["name"] for d in inv_old.defs if d["atlas"])
    ev["upgrade"]["v4.10.0_atlas_definitions"] = {"count": len(old_atlas), "names_sha256":
                                                  hashlib.sha256("\n".join(old_atlas).encode()).hexdigest()}
    ev["upstream-coexistence"]["before_upgrade"] = judge_upstream_unique(inv_old.defs, up_names)[2]
    protected = _protected(home, host, ctx)
    snap0 = _snapshot(protected)
    receipt = _receipt_paths(home)
    home0 = _home_tree(home)

    plan, plan_result = runner.installer(ctx.candidate_src, "plan", host, ref=ctx.candidate)
    cmds["upgrade"] += [plan]
    if plan_result:
        ev["upgrade"]["plan_prune"] = {"status": (plan_result.get("prune") or {}).get("status"),
                                       "removals": len((plan_result.get("prune") or {}).get("removals") or []),
                                       "unowned": len((plan_result.get("prune") or {}).get("unowned") or [])}
    new, result = runner.installer(ctx.candidate_src, "apply", host, ref=ctx.candidate)
    nested = runner.nested()
    cmds["upgrade"] += [new] + nested
    subs = [_sub("candidate atlasctl apply", "PASS" if new["exit"] == 0 else "FAIL",
                 redact(_why(new), ctx.subs(home))),
            _only_own_host(nested, host, "candidate apply")]
    snap1 = _snapshot(protected)
    home1 = _home_tree(home)
    diff = _snap_diff(snap0, snap1)
    subs.append(_sub("user files, settings and upstream plugin byte-identical",
                     "FAIL" if diff else "PASS",
                     "changed: %s" % sorted(diff) if diff else "%d protected trees, sha256 %s"
                     % (len(snap0), tree_sha256({k: tree_sha256(v) for k, v in snap1.items()}))))
    ev["upgrade"]["protected_diff"] = diff
    ev["upgrade"]["protected_trees"] = {k: tree_sha256(v) for k, v in snap1.items()}
    subs += _judge_removals(home, result, receipt, home0, home1)
    inv_new, sub = _inventory_sub(runner, host, "post-upgrade host inventory")
    cmds["upgrade"] += inv_new.commands
    subs.append(sub)
    if host == "codex" and not inv_new.problem:
        subs.append(_validator(runner, host, inv_new))
    if host == "opencode":
        emulated = opencode_scan(home, runner.cwd)
        atlas_e = [r["name"] for r in emulated if _inside(r["location"], [_managed(home)])]
        status, reason = judge_atlas_names(atlas_e)
        subs.append(_sub("emulated OpenCode scan (evidence, not host inventory)", status, reason))
    agy = (result or {}).get("antigravity")
    if host == "antigravity":
        action = agy.get("action") if isinstance(agy, dict) else None
        ok = action in ("migrate-symlink", "install", "update", "unchanged") and not (agy or {}).get("unowned")
        subs.append(_sub("v4.10.0 symlink handled under ownership proof", "PASS" if ok else "FAIL",
                         "action %s, unowned %s" % (action, (agy or {}).get("unowned"))))
        ev["upgrade"]["antigravity"] = {k: (agy or {}).get(k) for k in ("action", "owned", "unowned", "conflicts")}
        ev["upgrade"]["antigravity"] = json.loads(redact(json.dumps(ev["upgrade"]["antigravity"]), ctx.subs(home)))
    if result:
        prune = result.get("prune") or {}
        ev["upgrade"]["prune"] = {"status": prune.get("status"), "removed": sorted(
            _rel(p, home) for p in prune.get("removed") or []), "unowned": prune.get("unowned")}
    ev["upgrade"]["definitions_after"] = _defs_view([d for d in inv_new.defs if d["atlas"]])
    checks = [_finish(ids["upgrade"], host, "upgrade", subs, cmds["upgrade"], ev["upgrade"])]

    # ---- upstream coexistence (same HOME, after the upgrade)
    csubs = []
    if inv_new.problem:
        csubs.append(_sub("one definition per upstream name (host inventory)", *inv_new.problem))
        if host == "opencode":
            emulated = opencode_scan(home, runner.cwd)
            st, rs, counts = judge_upstream_unique(emulated, up_names)
            csubs.append(_sub("one definition per upstream name (emulated OpenCode scan, evidence)", st, rs))
            ev["upstream-coexistence"]["emulated_counts"] = counts
    else:
        st, rs, counts = judge_upstream_unique(inv_new.defs, up_names)
        csubs.append(_sub("one definition per upstream name (host inventory)", st, rs))
        ev["upstream-coexistence"]["after_upgrade"] = counts
    pinned = (ctx.candidate_src / "references" / "upstream-skills" / "provenance.json").read_bytes()
    roots = sorted(set(inv_new.atlas_roots)) or [str(_managed(home))]
    for root in roots:
        st, rs, pe = judge_pinned_copy(pathlib.Path(root), pinned)
        pe["installed_root"] = redact(pe["installed_root"], ctx.subs(home))
        csubs.append(_sub("pinned upstream copy in %s (static)" % redact(root, ctx.subs(home)), st, rs))
        ev["upstream-coexistence"].setdefault("pinned", []).append(pe)
    ev["upstream-coexistence"]["owner_vm"] = ("that an Atlas RUN loads this pinned copy with matching "
                                              "hashes needs an agent run: OWNER-VM")
    checks.append(_finish(ids["upstream-coexistence"], host, "upstream-coexistence", csubs,
                          cmds["upstream-coexistence"], ev["upstream-coexistence"]))

    # ---- second apply, then rollback
    rsubs = []
    again, _ = runner.installer(ctx.candidate_src, "apply", host, ref=ctx.candidate)
    nested = runner.nested()
    cmds["rollback"] += [again] + nested
    rsubs.append(_only_own_host(nested, host, "second apply"))
    home2 = _home_tree(home)
    d2 = tree_diff(home1, home2)
    rsubs.append(_sub("second apply exit 0", "PASS" if again["exit"] == 0 else "FAIL", "exit %s" % again["exit"]))
    rsubs.append(_sub("second apply changes nothing (HOME sha256 tree)", "FAIL" if any(d2.values()) else "PASS",
                      "diff %s" % {k: v[:8] for k, v in d2.items() if v} if any(d2.values())
                      else "tree %s" % tree_sha256(home2)))
    ev["rollback"]["volatile_excluded"] = list(VOLATILE)
    back, back_result = runner.installer(ctx.candidate_src, "rollback", host)
    nested = runner.nested()
    cmds["rollback"] += [back] + nested
    rsubs.append(_only_own_host(nested, host, "atlasctl rollback"))
    rsubs.append(_sub("atlasctl rollback", "PASS" if back["exit"] == 0 else "FAIL",
                      redact(_why(back), ctx.subs(home))))
    try:
        head = subprocess.run(["git", "-C", str(_managed(home)), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        head = None
    rsubs.append(_sub("managed checkout back at v4.10.0", "PASS" if head == ctx.baseline else "FAIL",
                      "HEAD %s" % head))
    snap2 = _snapshot(protected)
    d3 = _snap_diff(snap0, snap2)
    rsubs.append(_sub("user set byte-identical after rollback", "FAIL" if d3 else "PASS",
                      "changed: %s" % sorted(d3) if d3 else "unchanged"))
    home3 = _home_tree(home)
    lost = sorted(r for r in tree_diff(home0, home3)["removed"] if not _under(r, HOST_ATLAS_TREES))
    rsubs.append(_sub("every pre-upgrade HOME entry restored", "FAIL" if lost else "PASS",
                      "still missing: %s" % lost[:10] if lost else "none missing"))
    inv_back, _ = _inventory_sub(runner, host, "post-rollback inventory")
    cmds["rollback"] += inv_back.commands
    if inv_back.problem or inv_old.problem:
        rsubs.append(_sub("v4.10.0 Atlas inventory restored", *(inv_back.problem or inv_old.problem)))
    else:
        back_atlas = sorted(d["name"] for d in inv_back.defs if d["atlas"])
        rsubs.append(_sub("v4.10.0 Atlas inventory restored", "PASS" if back_atlas == old_atlas else "FAIL",
                          "%d definitions, %d before the upgrade" % (len(back_atlas), len(old_atlas))))
    checks.append(_finish(ids["rollback"], host, "rollback", rsubs, cmds["rollback"], ev["rollback"]))
    return checks


def _git(*args: str, cwd: pathlib.Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, check=True,
                          capture_output=True, text=True).stdout.strip()


def run_copy_receipt(ctx: Context) -> dict:
    """OpenCode: upgrade from the out-of-repository copy installer's receipt, then rollback."""
    host, criterion = "opencode", "upgrade-copy-receipt"
    missing = _missing(host, criterion, ctx)
    if missing:
        return missing
    runner = Runner(ctx, "opencode-copy")
    home = runner.home
    checkout = _managed(home)
    _git("clone", "-q", "--no-checkout", str(ctx.repo), str(checkout))
    _git("-C", str(checkout), "checkout", "-q", "--detach", ctx.baseline)
    pre, post = _user_seed(home, host)
    for path, text in list(pre.items()) + list(post.items()):
        _write(path, text)
    skills, agents = home / ".config" / "opencode" / "skills", home / ".config" / "opencode" / "agents"
    _write(skills / "grilling" / "SKILL.md", "---\nname: grilling\n---\nThe user's own grilling.\n")
    files, entries = [], []

    def copy(source: pathlib.Path, dest: pathlib.Path, kind: str, key: str = "skills") -> None:
        if source.is_dir():
            shutil.copytree(source, dest)
            written = sorted(p for p in dest.rglob("*") if p.is_file())
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            written = [dest]
        for p in written:
            data = p.read_bytes()
            files.append({"path": str(p), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
        entry = {"id": dest.name.removesuffix(".md"), "path": str(dest)}
        if key == "skills":
            entry["kind"] = kind
        entries.append((key, entry))
    for name in ATLAS_SKILLS:
        copy(checkout / "runtimes/opencode/skill" / name, skills / name, "native")
    catalogue = checkout / "runtimes/opencode/catalogue"
    for package in sorted(catalogue.iterdir()):
        if package.is_dir() and package.name not in ("grill-me", "grilling"):
            copy(package, skills / package.name, "catalogue")
    nested = catalogue / "gitlab-cli-skills"
    for item in sorted(nested.iterdir()) if nested.is_dir() else []:
        if (item / "SKILL.md").is_file() and not (skills / item.name).exists():
            copy(item, skills / item.name, "gitlab-shim")
    for role in sorted((checkout / "runtimes/opencode/agent").glob("*.md")):
        copy(role, agents / role.name, "", key="agents")
    receipt = {"schema": 1, "name": "atlas-orchestrator-opencode-copy",
               "installed_at": "2026-11-06T12:57:55+00:00",
               "source": {"checkout": str(checkout), "revision": ctx.baseline, "describe": BASELINE_TAG,
                          "dirty": False},
               "config_root": str(home / ".config" / "opencode"), "skills_root": str(skills),
               "agents_root": str(agents), "skills": [e for k, e in entries if k == "skills"],
               "agents": [e for k, e in entries if k == "agents"], "files": files,
               "skipped": [{"id": "grill-me", "reason": "existing Superpowers skill kept"},
                           {"id": "grilling", "reason": "existing Superpowers skill kept"}]}
    _write(home / ".local/share/atlas-orchestrator/opencode-install.json", json.dumps(receipt))
    # The user edited one copied skill: it is no longer provably Atlas's and must stay.
    edited = skills / "code-mentor" / "SKILL.md"
    if edited.is_file():
        edited.write_text(edited.read_text() + "\nmy local edit\n")
    install_upstream(runner, host)
    protected = _protected(home, host, ctx)
    protected["user-edited copy"] = edited.parent
    protected["user grilling"] = skills / "grilling"
    snap0 = _snapshot(protected)
    receipt_paths = _receipt_paths(home)
    copies_before = tree_digests(skills, skip=("user-custom", "grilling", "code-mentor"))
    home0 = _home_tree(home)
    commands: list[dict] = []
    rec, result = runner.installer(ctx.candidate_src, "apply", host, ref=ctx.candidate)
    commands += [rec] + runner.nested()
    subs = [_sub("candidate atlasctl apply", "PASS" if rec["exit"] == 0 else "FAIL",
                 redact(_why(rec), ctx.subs(home)))]
    home1 = _home_tree(home)
    d1 = _snap_diff(snap0, _snapshot(protected))
    subs.append(_sub("user files, edited copy, user grilling, upstream byte-identical",
                     "FAIL" if d1 else "PASS", "changed: %s" % sorted(d1) if d1 else "unchanged"))
    subs += _judge_removals(home, result, receipt_paths, home0, home1)
    links = sorted(p.name for p in skills.iterdir() if p.is_symlink())
    subs.append(_sub("the three native copies replaced by links", "PASS" if links == list(ATLAS_SKILLS) else "FAIL",
                     "links %s" % links))
    emulated = opencode_scan(home, runner.cwd)
    status, reason = judge_atlas_names([r["name"] for r in emulated if _inside(r["location"], [_managed(home)])])
    subs.append(_sub("emulated OpenCode scan (evidence, not host inventory)", status, reason))
    again, _ = runner.installer(ctx.candidate_src, "apply", host, ref=ctx.candidate)
    commands += [again] + runner.nested()
    d2 = tree_diff(home1, _home_tree(home))
    subs.append(_sub("second apply changes nothing", "FAIL" if any(d2.values()) or again["exit"] != 0 else "PASS",
                     "exit %s, diff %s" % (again["exit"], {k: v[:8] for k, v in d2.items() if v})))
    back, _ = runner.installer(ctx.candidate_src, "rollback", host)
    nested = runner.nested()
    commands += [back] + nested
    subs.append(_only_own_host(nested, host, "atlasctl rollback"))
    copies_after = tree_digests(skills, skip=("user-custom", "grilling", "code-mentor"))
    dc = tree_diff(copies_before, copies_after)
    subs.append(_sub("rollback restores every copied entry byte-identical",
                     "FAIL" if back["exit"] != 0 or any(dc.values()) else "PASS",
                     "%s; copied-entry diff %s" % (redact(_why(back), ctx.subs(home)),
                                                  {k: v[:5] for k, v in dc.items() if v})))
    prune = (result or {}).get("prune") or {}
    evidence = {"copied_entries": len(receipt["skills"]) + len(receipt["agents"]),
                "removed": len(prune.get("removed") or []), "unowned": prune.get("unowned"),
                "kept_reasons": {_rel(p, home): r for p, r in sorted((prune.get("reasons") or {}).items())
                                 if p not in (prune.get("removed") or [])}}
    return _finish("opencode/%s" % criterion, host, criterion, subs, commands, evidence)


def owner_vm_checks(host: str) -> list[dict]:
    return [make_check("%s/%s" % (host, crit), host, crit, "OWNER-VM",
                       "%s needs an agent run with the four activation layers recorded; see "
                       "owner-vm-runs.md" % text) for crit, text in FIXTURES]


# --------------------------------------------------------------------------- records
def host_criteria(host: str) -> list[str]:
    crits = [c for c, _ in CRITERIA if c != "upgrade-copy-receipt" or host == "opencode"]
    return crits + [c for c, _ in FIXTURES]


def build_record(host: str, atlas_commit: str, baseline_commit: str, tools: dict, checks: list[dict]) -> dict:
    criteria = {}
    for crit in host_criteria(host):
        mine = [c for c in checks if c["criterion"] == crit]
        status = combine([c["status"] for c in mine]) if mine else "NOT_RUN"
        reason = ("no check recorded" if not mine else
                  " | ".join(c["reason"] for c in mine if c["status"] != "PASS") or "all checks PASS")
        criteria[crit] = {"status": status, "reason": reason, "checks": [c["id"] for c in mine]}
    return {"schema": 1, "kind": "b10-install-lifecycle", "host": host, "atlas_commit": atlas_commit,
            "baseline": {"tag": BASELINE_TAG, "commit": baseline_commit}, "tools": tools,
            "harness": "scripts/host_acceptance.py", "environment": {
                "env": "env -i with %s; PATH = $WORK/bin (guarded wrappers) + /usr/bin:/bin" % ", ".join(ENV_KEYS),
                "model_turns": "none: every host command passes scripts/host_acceptance.refusal"},
            "criteria": criteria, "checks": sorted(checks, key=lambda c: c["id"])}


OWNER_VM_DIR = "owner-vm"
OWNER_VM_KIND = "b10-owner-vm-fixtures"
#: The only statuses an owner-VM record may carry: it exists to REPLACE the OWNER-VM placeholder.
OWNER_VM_RECORD_STATUSES = ("PASS", "FAIL", "NOT_RUN")
SHORT_SHA = 7


def owner_vm_path(commit: str, host: str) -> str:
    """The ONE place an owner-VM fixture record for ``commit`` may live, relative to the matrix."""
    return "%s/%s/%s.json" % (OWNER_VM_DIR, commit[:SHORT_SHA], host)


def load_owner_vm(out: pathlib.Path, commit: str) -> dict[str, tuple[str, str]]:
    """host -> (relative path, raw text) for each owner-VM record at ``commit``'s own path.

    Only ``owner-vm/<short commit>/<host>.json`` is read: a record under any other commit's
    directory is never looked at (#49 same-SHA). Contents are judged by :func:`judge_owner_vm`.
    """
    found = {}
    for host in HOSTS:
        rel = owner_vm_path(commit, host)
        if (out / rel).is_file():
            found[host] = (rel, (out / rel).read_text(encoding="utf-8"))
    return found


def judge_owner_vm(host: str, commit: str, rel: str | None, raw: str | None) -> tuple[dict | None, str]:
    """(usable criteria or None, why). Fail-closed: a record is used only if it is valid JSON of
    kind :data:`OWNER_VM_KIND`, names this ``host``, names EXACTLY this full ``commit`` and gives
    every fixture a status from :data:`OWNER_VM_RECORD_STATUSES` (never OWNER-VM itself); anything
    else leaves the host's rows OWNER-VM."""
    short = commit[:SHORT_SHA]
    if raw is None:
        return None, "no owner-VM record at %s" % short
    try:
        rec = json.loads(raw)
    except ValueError:
        return None, "owner-VM record %s is not valid JSON" % rel
    if not isinstance(rec, dict) or rec.get("kind") != OWNER_VM_KIND:
        return None, "owner-VM record %s is not of kind %s" % (rel, OWNER_VM_KIND)
    if rec.get("host") != host:
        return None, "owner-VM record %s names host %r, not %r" % (rel, rec.get("host"), host)
    if rec.get("atlas_commit") != commit:
        return None, ("owner-VM record %s names Atlas commit %s, not %s; no owner-VM record at %s"
                      % (rel, rec.get("atlas_commit"), commit, short))
    criteria = rec.get("criteria") if isinstance(rec.get("criteria"), dict) else {}
    used = {}
    for crit, _ in FIXTURES:
        entry = criteria.get(crit)
        if not isinstance(entry, dict) or entry.get("status") not in OWNER_VM_RECORD_STATUSES:
            return None, "owner-VM record %s has no valid status for %s" % (rel, crit)
        used[crit] = {"status": entry["status"], "reason": str(entry.get("reason") or "")}
    return used, "owner-VM record %s at %s" % (rel, commit)


def render_matrix(records: dict[str, dict], owner_vm: dict[str, tuple[str, str]] | None = None) -> str:
    """Render matrix.md. Install-lifecycle rows come from ``records``; the four fixture rows come
    from ``owner_vm`` (see :func:`load_owner_vm`) when :func:`judge_owner_vm` accepts the host's
    record for the SAME commit, otherwise they stay the install record's OWNER-VM placeholder."""
    commits = {r["atlas_commit"] for r in records.values()}
    if len(commits) != 1:
        raise ValueError("records name different Atlas commits: %s" % sorted(commits))
    commit = commits.pop()
    short = commit[:SHORT_SHA]
    owner_vm = owner_vm or {}
    hosts = [h for h in HOSTS if h in records]
    titles = dict(CRITERIA + FIXTURES)
    fixtures = {c for c, _ in FIXTURES}
    judged = {}
    for h in hosts:
        rel, raw = owner_vm.get(h, (None, None))
        used, why = judge_owner_vm(h, commit, rel, raw)
        judged[h] = (used, rel if used is not None else None, why)
    pending = [h for h in HOSTS if h not in records or judged[h][0] is None]
    one_sha = "yes" if not pending else "no"
    lines = ["# B10 install-lifecycle acceptance matrix", "",
             "Atlas commit `%s` (baseline `%s`). Generated by `scripts/host_acceptance.py matrix` from "
             "the per-host records in this directory; each cell links to its record. Fixture rows come "
             "from the owner-VM record of the same commit (`owner-vm/%s/<host>.json`) when one exists; "
             "a record for any other commit is never used. OWNER-VM cells need agent runs, see "
             "[the owner VM run plan](owner-vm-runs.md)." % (commit, BASELINE_TAG, short), "",
             "All four host rows use one Atlas SHA (#49): **%s**. %s" % (
                 one_sha, "Every row of every host is at `%s`." % short if not pending else
                 "Install-lifecycle rows are at `%s`; fixture rows not yet at `%s`: %s." % (
                     short, short, ", ".join(DISPLAY[h] for h in pending))), "",
             "| Criterion | " + " | ".join(DISPLAY[h] for h in hosts) + " |",
             "| --- | " + " | ".join("---" for _ in hosts) + " |"]
    for crit in [c for c, _ in CRITERIA + FIXTURES]:
        cells = []
        for h in hosts:
            used, rel, _ = judged[h]
            if crit in fixtures and used is not None:
                cells.append("[%s](%s)" % (used[crit]["status"], rel))
                continue
            entry = records[h]["criteria"].get(crit)
            cells.append("n/a" if entry is None else "[%s](%s.json)" % (entry["status"], h))
        lines.append("| %s | %s |" % (titles[crit], " | ".join(cells)))
    lines += ["", "## Fixture-row sources", ""]
    for h in hosts:
        used, _, why = judged[h]
        lines.append("- **%s**: %s" % (DISPLAY[h], why if used is not None else "OWNER-VM: " + why))
    lines += ["", "## Reasons for cells that are not PASS", ""]
    for h in hosts:
        used = judged[h][0]
        merged = dict(records[h]["criteria"])
        if used is not None:
            merged.update(used)
        for crit, entry in sorted(merged.items()):
            if entry["status"] not in ("PASS", "OWNER-VM"):
                lines.append("- **%s / %s** (%s): %s" % (DISPLAY[h], crit, entry["status"],
                                                        entry["reason"].replace("|", "/")))
    lines += ["", "## Tool versions", ""]
    for h in hosts:
        tools = records[h].get("tools") or {}
        lines.append("- %s: %s" % (DISPLAY[h], ", ".join("%s %s" % kv for kv in sorted(tools.items())) or "n/a"))
    return "\n".join(lines) + "\n"


def write_json(path: pathlib.Path, value) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _versions(ctx: Context) -> dict[str, str]:
    runner = Runner(ctx, "versions")
    out = {}
    for tool in sorted(ctx.tools):
        rec = runner.run([tool, "--version"], timeout=60)
        out[tool] = (rec.get("raw_stdout") or "").strip().splitlines()[0] if rec["exit"] == 0 and rec.get(
            "raw_stdout", "").strip() else "unknown (exit %s)" % rec["exit"]
        with open(ctx.tools[tool], "rb") as fh:
            out[tool + "_sha256"] = hashlib.file_digest(fh, "sha256").hexdigest()
    out["git"] = _git("--version")
    out["python3"] = subprocess.run([ctx.python, "--version"], capture_output=True, text=True).stdout.strip()
    return out


def run(args) -> int:
    repo = pathlib.Path(_git("rev-parse", "--show-toplevel", cwd=ROOT))
    candidate = _git("rev-parse", args.candidate + "^{commit}", cwd=repo)
    baseline = _git("rev-parse", BASELINE_TAG + "^{commit}", cwd=repo)
    tools = {}
    for item in args.tool or []:
        name, _, path = item.partition("=")
        if name not in _ALLOWED or not path:
            sys.stderr.write("host_acceptance: bad --tool %r\n" % item)
            return 2
        if os.access(path, os.X_OK):
            tools[name] = str(pathlib.Path(path).resolve())
    work = pathlib.Path(tempfile.mkdtemp(prefix="b10-accept-", dir=args.work))
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    trees = {"candidate": work / "src-candidate", "baseline": work / "src-baseline"}
    _git("worktree", "add", "--detach", str(trees["candidate"]), candidate, cwd=repo)
    _git("worktree", "add", "--detach", str(trees["baseline"]), baseline, cwd=repo)
    try:
        ctx = Context(work=work, repo=repo, candidate=candidate, baseline=baseline,
                      candidate_src=trees["candidate"], baseline_src=trees["baseline"], tools=tools,
                      python=args.python)
        safe_home(work / "homes" / "probe", work)
        ctx.versions = _versions(ctx)
        build_upstream(ctx)
        for host in args.hosts:
            sys.stderr.write("host_acceptance: %s\n" % host)
            checks = [check_clean_install(ctx, host)] + run_lifecycle(ctx, host)
            if host == "opencode":
                checks.append(run_copy_receipt(ctx))
            checks += owner_vm_checks(host)
            tool = HOST_TOOL[host]
            tool_versions = {k: v for k, v in ctx.versions.items() if k.startswith(tool) or k in ("git", "python3")}
            record = build_record(host, candidate, baseline, tool_versions, checks)
            # Final pass: no temp path or secret-shaped value leaves the work dir.
            record = json.loads(redact(json.dumps(record), ctx.subs()))
            write_json(out / ("%s.json" % host), record)
    finally:
        for tree in trees.values():
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=str(repo),
                           capture_output=True)
        if not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)
    return matrix(out)


def matrix(out: pathlib.Path) -> int:
    records = {}
    for host in HOSTS:
        path = out / ("%s.json" % host)
        if path.is_file():
            records[host] = json.loads(path.read_text(encoding="utf-8"))
    if not records:
        sys.stderr.write("host_acceptance: no records in %s\n" % out)
        return 2
    commit = next(iter(records.values()))["atlas_commit"]
    try:
        text = render_matrix(records, load_owner_vm(out, commit))
    except ValueError as exc:
        sys.stderr.write("host_acceptance: %s\n" % exc)
        return 2
    path = out / "matrix.md"
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    sys.stdout.write("host_acceptance: wrote %s\n" % (out / "matrix.md"))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--tool", action="append", help="NAME=PATH for claude, codex, opencode, agy")
    r.add_argument("--hosts", nargs="+", choices=HOSTS, default=list(HOSTS))
    r.add_argument("--candidate", default="HEAD")
    r.add_argument("--work", default=None)
    r.add_argument("--python", default="/usr/bin/python3")
    r.add_argument("--keep-work", action="store_true")
    m = sub.add_parser("matrix")
    m.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "matrix":
        return matrix(pathlib.Path(args.out))
    try:
        return run(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.stderr.write("host_acceptance: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
