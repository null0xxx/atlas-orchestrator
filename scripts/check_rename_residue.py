"""Fail if the project's FORMER name survives in a live tracked file.

WHY THIS EXISTS. The v2.0.0 rename (`kimi-atlas` -> `atlas-orchestrator`) shipped
with `make ci` fully green while thirteen live files still said `kimi-atlas`, and
one of them was not cosmetic: `hooks/session-resume.sh` printed
``/kimi-atlas:atlas-resume`` -- the load-bearing manual recovery path -- a slash
command that cannot resolve under the new plugin name. A user following the
pointer the hook gave them would have hit a dead command at exactly the moment
they needed it.

Nothing caught it, and the reason is precise: `check_cc_migration_residue.py`
forbids the retired runtime's own TOKENS -- its shell variables, its fabricated
tool names, its three old built-in subagent types (that module lists them; they
are not restated here, because writing them out would trip it). It says nothing
about the project's own NAME. So the rename had no gate at all -- the whole thing
rested on one pass of human find-and-replace, which is exactly the shape of work
that misses thirteen files.

WHAT IT DOES. Two forbidden patterns, on every tracked file:

  ``kimi-atlas``   -- the former project name
  ``/kimi-atlas:`` -- the former slash-command / dispatch prefix (a subset of the
                      above, reported separately because it is the one that was
                      actually BROKEN rather than merely stale)

EXEMPTIONS, AND WHY THEY ARE RULE-BASED. Historical record must keep naming the
thing it was written about; rewriting a dated plan to match today falsifies it,
which this repo treats as its own defect class. But an open-ended allowlist of
"files that currently fail" is how a gate dies: every new miss gets appended and
the gate quietly becomes a no-op. So exemption is by RULE, not by accumulation:

  * a dated `docs/superpowers/{plans,specs}/YYYY-MM-DD-*` document
  * a dated `references/*-validation*.md` / `references/*-audit-*.md`
  * `PLAN.md`, `CHANGELOG.md` -- definitionally historical ledgers
  * `references/kimi-runtime.md`, `references/claude-agent-dispatch.md` -- docs
    ABOUT the retired runtime
  * `tests/corpus/**` and `scripts/corpusbuild.py` -- frozen fixture data; editing
    it would invalidate every recorded measurement
  * `probe/` -- recordings of experiments run against the Kimi-era runtime

and, for anything ELSE, a LINE-LEVEL admission. A live file may name the old
project only on a line that also says so out loud:

    former name · formerly · legacy name · pre-rename · RENAME-RESIDUE-OK

The marker may sit on the offending line, or on the single comment line
IMMEDIATELY ABOVE it -- because inside a multi-line expression a trailing comment
is often impossible, and a rule that cannot be obeyed gets bypassed instead. The
cost of that relaxation is bounded and worth naming: a marker comment can drift
from its target if a line is inserted between them, which would silently exempt
the wrong line. It exempts exactly one following line, never a block.

That inverts the usual failure mode. Adding an exemption is no longer a quiet
edit to a list in this file -- it is a visible, greppable claim sitting on (or
directly above) the offending line, which a reviewer sees in the diff.

SELF-EXEMPTION, AND THE BUG THAT FORCED IT. A checker cannot forbid a token it
must itself contain: this module defines the pattern, and its test module replays
the real misses to prove the gate blocks them. Both are therefore exempt by rule.

That exemption was not foreseen -- it was extracted from a live failure worth
recording, because it is the same defect class this gate exists to catch. The
gate scans ``git ls-files``. Its own two files were UNTRACKED when ``make ci``
was run, so the gate could not see them; ``ci`` went green, they were committed,
and the very next run failed on the checker's own source. A green gate proved
nothing because the thing it was asked to judge was not yet in its scope.

The rot guard matters more than the exemption: ``stale_self_exemptions()`` fails
if an exempt path no longer exists, so a rename or deletion cannot leave a silent
hole behind. ``tests/test_rename_residue.py`` is exempt WHOLESALE, and the cost is
real -- a genuine miss written into that one file would not be caught. Accepted
because the file exists solely to exercise this checker.

WHAT THIS DOES NOT COVER, stated rather than implied. `CHANGELOG.md` is exempt
wholesale, so a NEW changelog entry could name the old project as if it were
current and this gate would not notice. That is accepted: every entry is dated
and version-headed, so the file is a ledger by construction. If changelog prose
ever starts steering behaviour, this is the hole to close first.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

LEGACY_NAME = "kimi-atlas"
LEGACY_COMMAND_PREFIX = "/kimi-atlas:"

#: A line naming the old project must say, on that same line, that it is old.
ADMISSION_MARKERS: tuple[str, ...] = (
    "former name",
    "formerly",
    "legacy name",
    "pre-rename",
    "RENAME-RESIDUE-OK",
)

#: Definitionally historical ledgers.
EXEMPT_FILES: frozenset[str] = frozenset({
    "PLAN.md",
    "CHANGELOG.md",
    "references/kimi-runtime.md",
    "references/claude-agent-dispatch.md",
    "scripts/corpusbuild.py",
})

#: The checker's own source and its own test module -- a linter cannot forbid the
#: pattern it is built to define. Narrow on purpose, and guarded against rot by
#: :func:`stale_self_exemptions`.
SELF_EXEMPT: frozenset[str] = frozenset({
    "scripts/check_rename_residue.py",
    "tests/test_rename_residue.py",
})

#: Trees whose contents are recordings, fixtures, or frozen measurements.
EXEMPT_PREFIXES: tuple[str, ...] = (
    "tests/corpus/",
    "probe/",
)

_DATED_DOC_RE = re.compile(r"^docs/superpowers/(plans|specs)/\d{4}-\d{2}-\d{2}-")
_DATED_REFERENCE_RE = re.compile(
    r"^references/.*(-validation.*\.md|-audit-.*\.md)$"
)

_BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".whl", ".so",
})


def is_exempt_file(relpath: str) -> bool:
    """True iff the whole file is historical record by RULE (never by accumulation)."""
    if relpath in EXEMPT_FILES or relpath in SELF_EXEMPT:
        return True
    if any(relpath.startswith(p) for p in EXEMPT_PREFIXES):
        return True
    if _DATED_DOC_RE.match(relpath):
        return True
    if _DATED_REFERENCE_RE.match(relpath):
        return True
    return False


def stale_self_exemptions(root: Path) -> list[str]:
    """Self-exempt paths that no longer exist -- a silent hole waiting to happen.

    An exemption whose target is gone is worse than no exemption: it looks
    deliberate and protects nothing. Renaming this module without updating
    SELF_EXEMPT would re-expose its own source to its own rule; deleting the test
    module would leave an exemption covering a path anyone could later re-create.
    """
    return sorted(rel for rel in SELF_EXEMPT if not (root / rel).is_file())


def line_admits_it_is_legacy(line: str) -> bool:
    """True iff the line itself says out loud that the name it uses is the old one."""
    low = line.lower()
    return any(m.lower() in low for m in ADMISSION_MARKERS)


def scan_text(relpath: str, text: str) -> list[dict]:
    """Pure: every violating line in one file. Exempt files yield nothing."""
    if is_exempt_file(relpath):
        return []
    out: list[dict] = []
    lines = text.splitlines()
    for n, line in enumerate(lines, 1):
        if LEGACY_NAME not in line:
            continue
        if line_admits_it_is_legacy(line):
            continue
        # ...or a comment line immediately above carries the admission.
        prev = lines[n - 2] if n >= 2 else ""
        if prev.lstrip().startswith(("#", "//", "<!--", "*")) and line_admits_it_is_legacy(prev):
            continue
        out.append({
            "path": relpath,
            "line": n,
            "kind": ("dead-slash-command"
                     if LEGACY_COMMAND_PREFIX in line else "legacy-name"),
            "text": line.strip()[:160],
        })
    return out


def tracked_files(root: Path) -> list[str]:
    """`git ls-files`, falling back to a walk outside a work tree."""
    try:
        proc = subprocess.run(
            ["git", "ls-files"], cwd=str(root),
            capture_output=True, text=True, check=True,
        )
        names = [n for n in proc.stdout.splitlines() if n]
        if names:
            return names
    except (OSError, subprocess.CalledProcessError):
        pass
    return [
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts
    ]


def scan_tree(root: Path) -> list[dict]:
    findings: list[dict] = []
    for rel in tracked_files(root):
        if Path(rel).suffix.lower() in _BINARY_SUFFIXES:
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        findings.extend(scan_text(rel, text))
    return findings


def main(argv=None) -> int:
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]

    stale = stale_self_exemptions(root)
    if stale:
        print("STALE SELF-EXEMPTION: %s no longer exist(s). An exemption whose "
              "target is gone protects nothing while looking deliberate -- update "
              "SELF_EXEMPT in %s." % (", ".join(stale), Path(__file__).name))
        return 1

    findings = scan_tree(root)
    if not findings:
        n = len(tracked_files(root))
        print("No rename residue: %r appears in no live tracked file "
              "(%d file(s) scanned)." % (LEGACY_NAME, n))
        return 0

    dead = [f for f in findings if f["kind"] == "dead-slash-command"]
    print("RENAME RESIDUE: %d live line(s) still name %r."
          % (len(findings), LEGACY_NAME))
    if dead:
        print("  %d of them use %r -- a slash command that CANNOT RESOLVE under "
              "the current plugin name." % (len(dead), LEGACY_COMMAND_PREFIX))
    print()
    for f in findings:
        print("  %s:%d  [%s]\n      %s" % (f["path"], f["line"], f["kind"], f["text"]))
    print("\nEither rename it, or -- if the line is genuinely about the OLD project "
          "-- say so on that line using one of: %s" % ", ".join(ADMISSION_MARKERS))
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
