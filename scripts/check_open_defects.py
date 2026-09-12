"""Freeze the declared open-defect population so it can only shrink.

WHY THIS EXISTS. This repository knows about a lot of open work, and every bit of
it lives in PROSE. Three separate documents each carry their own list:

    docs/superpowers/plans/2026-07-31-open-defect-surface.md   A1-A9 (+ R/C)
    docs/superpowers/plans/2026-07-19-skills-era-hardening-analysis.md  D1-D7
    AGENTS.md                                                  pending decisions

Nothing counts them. Nothing notices when the count goes UP. The A-series is the
sharpest example: a 13-agent sweep produced 39 surviving findings, collapsed them
into nine buildable units, and then the work pivoted to the migration -- so A1 is
DONE and A2-A9 have sat "ready" ever since, analysed and planned and never
executed. That is not a scheduling problem, it is a VISIBILITY problem: an item
nobody counts is an item nobody closes.

WHAT THIS DOES. It is a RATCHET, not a gate. It parses the declared registries,
compares the live population against `.open-defects-baseline.txt`, and fails when:

  * an item appears that the baseline does not carry (the population GREW), or
  * a baseline entry no longer appears in its source document (an item vanished
    without being closed through the baseline), or
  * an item's identity drifted (its title changed under the same id).

Closing an item is therefore a deliberate two-step act -- fix it, then regenerate
the baseline -- and the diff shows the count going down. Growth is equally
visible, which is the half a to-do list never gives you.

    ATLAS_OPEN_DEFECTS_UPDATE=1 python3 scripts/check_open_defects.py

PROOF BOUNDARY, stated rather than implied. This proves DECLARATION AGREEMENT: the
items the documents declare match the items the baseline froze. It does NOT prove
that the declared set is complete. The source sweep says so itself -- *"This is a
lower bound, not a total. Twice in the preceding session a census said 'three
sites' and the true counts were five and four."* Identifying an undeclared defect
remains human work; this mechanism only guarantees that once identified, it cannot
quietly disappear or quietly multiply.

A `closed` STATE MUST CARRY A CLOSURE RECEIPT. The first version let `closed` be a
bare word, and a 6-lens challenge measured what that was worth: `sed -i
's/\topen\t/\tclosed\t/' .open-defects-baseline.txt` -- no env var, no code change --
printed *"16 item(s), 0 still open"*, exited 0, and left the whole suite green. A
ratchet whose terminal state is one `sed` away is not a proof, and the plan that
rested on it said "zero declared-open items, with the ratchet as the proof". That
sentence was false when written.

So `closed` is no longer a state, it is a CLAIM WITH EVIDENCE: the baseline must
carry `closed:<git-sha>`, the sha must resolve in this repository, and that
commit's message must name the item's id. Closing something now requires a commit
that says what it closed -- which is the artefact a reader can actually check.
This does not prove the fix is correct; nothing here could. It proves a human
action exists behind the word, which is exactly the property `sed` bypassed.

STATE LIVES IN THE BASELINE, NEVER IN THE DATED DOCUMENT. The first version read
each item's state out of its source document's STATUS table, which would have made
closing an item mean editing a dated plan. This repo forbids exactly that --
``tests/test_version_consistency.py``: *"Historical prose -- docs/superpowers/plans/**
written at a point in time -- must go on naming the versions they were written
about. Rewriting those to match today would falsify the record, which this repo
treats as a defect in its own right."* So a dated document is the source of an
item's IDENTITY (id, title) and nothing else; its state is owned by
``.open-defects-baseline.txt``, edited there when the item is actually closed.
Regeneration preserves the states already recorded and defaults a newly-declared
item to open. Both invariants hold: the dated record stays untouched, and the
ratchet still counts down.

PARSING IS FAIL-LOUD ON PURPOSE. Each registry has a named, asserted table shape.
If a document's structure changes, the parser RAISES rather than returning fewer
rows -- a silent under-count would turn this ratchet into decoration, which is the
exact failure mode it exists to prevent.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
BASELINE = _ROOT / ".open-defects-baseline.txt"

#: Registries and the minimum row count each must yield. A registry that parses
#: to fewer rows than this has changed shape and is a parser bug, not good news.
REGISTRIES = {
    "A": (Path("docs/superpowers/plans/2026-07-31-open-defect-surface.md"), 9),
    "RC": (Path("docs/superpowers/plans/2026-07-31-open-defect-surface.md"), 9),
    "D": (Path("docs/superpowers/plans/2026-07-19-skills-era-hardening-analysis.md"), 7),
}

#: R/C: the sweep's research items and evidence contradictions. They were declared
#: in the same document as A1-A9 and left OUTSIDE the count, which is how the
#: counter reached "0 still open" while **R1 — the item the sweep itself calls
#: "Highest harm in the set; remedy NOT ready"** — was untouched. A denominator that
#: excludes the worst item is not a denominator. Found by re-analysis after the A/D
#: series closed; C1 in that set then led straight to the frozen-packet hole
#: (v4.1.0), which no list carried at all.
#:
#: They are bold-prefixed paragraphs, not table rows, so they need their own reader.
_RC_ROW = re.compile(r"^\*\*(?P<id>[RC]\d+) [\u2014-] (?P<title>[^*]+?)\.?\*\*")


def parse_rc_series(text: str) -> list[dict]:
    out, seen = [], set()
    for line in text.splitlines():
        m = _RC_ROW.match(line)
        if not m or m.group("id") in seen:
            continue
        seen.add(m.group("id"))
        out.append({"id": m.group("id"), "title": _norm(m.group("title"))})
    return out


#: Each registry is bound to its CANONICAL TABLE HEADER, not merely to a row shape.
#: This is not fussiness -- the first version matched on row shape alone and
#: double-counted every D item, because that document carries TWO tables keyed by
#: the same ids: the registry (`| ID | Location | Defect | Minimal fix |`) and a
#: separate execution plan (`| Step | Files touched | ... |`). A ratchet that
#: reports 23 items when 16 exist is not a ratchet. Binding to the header makes
#: the parse exact AND fail-loud: change the header and the row count drops below
#: the declared minimum, which raises rather than under-reporting.
_A_HEADER = "| | Unit | State |"
_D_HEADER = "| ID | Location | Defect | Minimal fix |"

_A_ROW = re.compile(
    r"^\|\s*(?P<mark>[^|]*?)\s*\|\s*\*\*(?P<id>A\d+)\*\*\s*[\u2014-]\s*(?P<title>[^|]+?)\s*\|\s*(?P<state>[^|]+?)\s*\|"
)
_D_ROW = re.compile(
    r"^\|\s*(?P<id>D\d+)\s*\|\s*(?P<where>[^|]+?)\s*\|\s*(?P<title>[^|]+?)\s*\|"
)


def _rows_under(text: str, header: str):
    """Yield the body lines of the ONE table introduced by `header`.

    Stops at the first line that is not a table row, so a later table keyed by the
    same ids cannot leak in.
    """
    lines = text.splitlines()
    norm = lambda s: re.sub(r"\s+", " ", s).strip()
    for i, line in enumerate(lines):
        if norm(line) != norm(header):
            continue
        for body in lines[i + 2:]:          # skip the |---|---| separator
            if not body.lstrip().startswith("|"):
                return
            yield body
        return


def _norm(s: str) -> str:
    """Collapse whitespace and strip markdown emphasis so titles compare stably."""
    return re.sub(r"\s+", " ", s.replace("`", "").replace("**", "").replace("*", "")).strip()


def parse_a_series(text: str) -> list[dict]:
    out = []
    for line in _rows_under(text, _A_HEADER):
        m = _A_ROW.match(line)
        if not m:
            continue
        out.append({
            "id": m.group("id"),
            "title": _norm(m.group("title")),
            "open": "DONE" not in _norm(m.group("state")).upper(),
        })
    return out


def parse_d_series(text: str) -> list[dict]:
    out = []
    for line in _rows_under(text, _D_HEADER):
        m = _D_ROW.match(line)
        if not m:
            continue
        out.append({"id": m.group("id"), "title": _norm(m.group("title")), "open": True})
    return out


_PARSERS = {"A": parse_a_series, "D": parse_d_series, "RC": parse_rc_series}


def collect(root: Path = _ROOT) -> list[dict]:
    """Every declared item, across every registry. Fail-loud on shape drift."""
    items: list[dict] = []
    for series, (rel, minimum) in sorted(REGISTRIES.items()):
        path = root / rel
        if not path.is_file():
            raise SystemExit(
                "open-defects: registry %s is missing. If it moved, update REGISTRIES; "
                "do NOT let the population silently drop to zero." % rel
            )
        rows = _PARSERS[series](path.read_text(encoding="utf-8"))
        if len(rows) < minimum:
            raise SystemExit(
                "open-defects: %s parsed %d row(s), expected at least %d. The table "
                "shape changed -- fix the parser. A silent under-count turns this "
                "ratchet into decoration." % (rel, len(rows), minimum)
            )
        for r in rows:
            r["source"] = str(rel)
            r.pop("open", None)        # identity only -- state belongs to the baseline
            items.append(r)
    return items


def identity(item: dict) -> str:
    """The part a dated document owns: who this item is, never how it is going."""
    return "%s\t%s\t%s" % (item["id"], item["source"], item["title"])


def render(items: list[dict], states: dict[str, str] | None = None) -> list[str]:
    """One stable, sorted, tab-separated line per item: id, state, source, title."""
    states = states or {}
    return sorted(
        "%s\t%s\t%s\t%s" % (i["id"], states.get(identity(i), "open"), i["source"], i["title"])
        for i in items
    )


_CLOSED_RE = re.compile(r"^closed:(?P<sha>[0-9a-f]{7,40})$")


def repository_is_shallow(root: Path = _ROOT) -> bool:
    """True when this clone has a truncated history.

    WHY THIS FUNCTION EXISTS, measured. `actions/checkout@v4` clones with
    ``fetch-depth: 1`` by default, so on GitHub the working tree has exactly ONE
    commit and NO closure sha resolves. This gate then reported every single
    receipted closure as *"does not resolve ... A closure receipt must point at a
    real commit"* -- accusing twenty-odd honest receipts of being forged, and
    burying the real cause, which is that there is nothing here to check them
    against. It ran red on four consecutive pushes saying that.

    "I cannot verify this" and "this is fake" are different findings and must read
    differently. Both still FAIL -- an unverifiable ledger is not a passing one,
    and treating "cannot check" as "checked" is the false green this whole file
    exists to prevent -- but only one of them tells the operator what to do.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-shallow-repository"],
            capture_output=True, text=True,
        )
    except OSError:
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def verify_closure(state: str, item_id: str, root: Path = _ROOT) -> str | None:
    """Return an error string if a `closed:<sha>` claim is not backed. None = OK.

    Three things must hold: the state is spelled `closed:<sha>`, the sha resolves
    in this repository, and that commit's message names the item. Anything less and
    the word `closed` is just a word -- which is the hole a `sed` walked through.
    """
    if state == "open":
        return None
    m = _CLOSED_RE.match(state)
    if not m:
        return ("%s: state %r is neither 'open' nor 'closed:<git-sha>'. A bare "
                "'closed' carries no evidence and is refused." % (item_id, state))
    sha = m.group("sha")
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", "-1", "--format=%H%n%B", sha],
            capture_output=True, text=True,
        )
    except OSError as exc:
        return "%s: cannot run git to verify %s (%s)" % (item_id, sha, exc)
    if proc.returncode != 0:
        if repository_is_shallow(root):
            return ("%s: closure sha %s cannot be checked -- this is a SHALLOW "
                    "clone, so the history the receipt points into is not present. "
                    "This is NOT a claim that the receipt is false; it is a refusal "
                    "to pass without checking. Fetch the full history "
                    "(`git fetch --unshallow`, or `fetch-depth: 0` on "
                    "actions/checkout) and run again." % (item_id, sha))
        return ("%s: closure sha %s does not resolve in this repository. A closure "
                "receipt must point at a real commit." % (item_id, sha))
    body = proc.stdout
    if item_id not in body:
        return ("%s: commit %s exists but its message never names %s. The receipt "
                "must say what it closed, or it is not a receipt."
                % (item_id, sha, item_id))
    return None


def baseline_states(lines: list[str]) -> dict[str, str]:
    """Recover `identity -> state` from a frozen baseline, so states survive regen."""
    out = {}
    for l in lines:
        parts = l.split("\t")
        if len(parts) == 4:
            out["%s\t%s\t%s" % (parts[0], parts[2], parts[3])] = parts[1]
    return out


def load_baseline() -> list[str]:
    if not BASELINE.is_file():
        return []
    return [l for l in BASELINE.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")]


def write_baseline(lines: list[str], open_count: int) -> None:
    header = (
        "# Frozen open-defect population. Generated by scripts/check_open_defects.py.\n"
        "# A RATCHET: this list may shrink, never grow. Regenerate ONLY after closing\n"
        "# an item (or after deliberately accepting a new one):\n"
        "#     ATLAS_OPEN_DEFECTS_UPDATE=1 python3 scripts/check_open_defects.py\n"
        "# Open items at this baseline: %d\n" % open_count
    )
    BASELINE.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    items = collect()
    frozen = load_baseline()
    states = baseline_states(frozen)
    live = render(items, states)
    open_now = sum(1 for l in live if l.split("\t")[1] == "open")

    # Every non-open state must be a backed closure receipt, checked on EVERY run --
    # not only on regeneration, because the bypass was an edit to the frozen file.
    receipt_errors = []
    for l in live:
        parts = l.split("\t")
        err = verify_closure(parts[1], parts[0])
        if err:
            receipt_errors.append(err)
    if receipt_errors:
        # The HEADER has to be as honest as the lines under it. On a shallow clone
        # every receipt is unverifiable and none is unbacked, and shouting
        # "UNBACKED CLOSURE CLAIM(S)" there accuses twenty honest receipts of
        # forgery while hiding the real cause -- which is exactly what this gate did
        # on four consecutive CI runs before anyone read the output.
        shallow = repository_is_shallow()
        if shallow:
            print("CLOSURE RECEIPTS COULD NOT BE VERIFIED\n")
        else:
            print("UNBACKED CLOSURE CLAIM(S)\n")
        for e in receipt_errors:
            print("  x %s" % e)
        if shallow:
            print("\nThis is a refusal to pass without checking, NOT a finding that "
                  "the receipts are false. Nothing is being alleged about them: the "
                  "history they point into is simply absent from this clone. Run "
                  "`git fetch --unshallow`, or set `fetch-depth: 0` on "
                  "actions/checkout, and run again.")
        else:
            print("\nA closed item must carry `closed:<git-sha>` whose commit names "
                  "it. Marking something closed by editing this file is exactly the "
                  "bypass this check exists to refuse.")
        return 1

    if os.environ.get("ATLAS_OPEN_DEFECTS_UPDATE") == "1":
        write_baseline(live, open_now)
        print("open-defects: baseline regenerated — %d item(s), %d still open."
              % (len(live), open_now))
        return 0

    if not frozen:
        print("open-defects: no baseline yet. Create it with "
              "ATLAS_OPEN_DEFECTS_UPDATE=1 python3 scripts/check_open_defects.py")
        return 1

    appeared = [l for l in live if l not in frozen]
    vanished = [l for l in frozen if l not in live]
    if not appeared and not vanished:
        print("open-defects: population unchanged — %d item(s), %d still open."
              % (len(live), open_now))
        return 0

    print("OPEN-DEFECT POPULATION DRIFT\n")
    for l in appeared:
        print("  + %s" % l)
    for l in vanished:
        print("  - %s" % l)
    print(
        "\nA '+' means the declared population GREW or an item's identity changed; a '-'\n"
        "means a frozen item is no longer declared. Either way the baseline no longer\n"
        "describes the repository. If the change is intended — you closed something, or\n"
        "you are deliberately accepting new work — regenerate:\n"
        "    ATLAS_OPEN_DEFECTS_UPDATE=1 python3 scripts/check_open_defects.py\n"
        "and let the diff show the count moving."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
