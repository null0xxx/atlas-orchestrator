"""Recompute each predcov control's ``branch_line`` from its ``branch_source``.

WHY THIS EXISTS. `tests/test_predcov.py` pins one fixture per emitter (eleven since B10) against
`scripts/floorsynth.py` by ABSOLUTE line number, and separately proves each
fixture's `branch_source` text is **unique inside its function**. Those two facts
together mean the absolute number is *derivable* — and therefore that the only
thing the strict pin actually costs is a trap: any line-count-changing edit to
`floorsynth.py` breaks every one of them, with no command to fix them.

The open-defect register records the consequence. `A3` — the one item that must
land as a single commit — carries this warning: *"A line-count-changing edit
additionally requires regenerating the fixtures programmatically by
`branch_source` match — never by hand."* A regeneration that must be done
programmatically, with no program to do it, is a coupling nobody can satisfy
safely. Editing every JSON fixture by hand to chase line numbers is exactly how a pin
stops describing what it claims to.

So this is **not a loosening of the pin** — the test still asserts the exact line,
and still proves uniqueness. It is the missing half: a way to satisfy it that
cannot silently get the answer wrong.

    make predcov-controls-write

REFUSES RATHER THAN GUESSES. A fixture whose `branch_source` is absent from its
function, or present more than once, is not regenerated — it is reported and the
run fails. An ambiguous match is precisely the case where a machine "helpfully"
picking one would produce a pin that points at the wrong branch while looking
healthy.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from scripts import predcov  # noqa: E402

_TARGET = _ROOT / "scripts" / "floorsynth.py"


def function_spans(source: str) -> dict[str, tuple[int, int]]:
    return {n.name: (n.lineno, n.end_lineno)
            for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}


def locate(lines: list[str], span: tuple[int, int], needle: str) -> list[int]:
    """Every 1-based line inside `span` whose stripped text equals `needle`."""
    low, high = span
    return [n for n, text in enumerate(lines[low - 1:high], start=low)
            if text.strip() == needle]


def main(argv=None) -> int:
    source = _TARGET.read_text(encoding="utf-8")
    lines = source.splitlines()
    spans = function_spans(source)
    func_of = {stem: func for func, stem in predcov.discover_emitters()}

    changed, problems = [], []
    for stem in predcov.EMITTERS:
        path = predcov.control_path(stem) if hasattr(predcov, "control_path") else None
        control = predcov.load_control(stem)
        func = func_of.get(stem)
        if func is None or func not in spans:
            problems.append("%s: no emitting function found" % stem)
            continue
        hits = locate(lines, spans[func], control["branch_source"])
        if len(hits) != 1:
            problems.append(
                "%s: branch_source %r matches %d line(s) inside %s — refusing to guess. "
                "Either the branch was edited (update branch_source deliberately) or it is "
                "no longer unique (the pin cannot be anchored there)."
                % (stem, control["branch_source"], len(hits), func))
            continue
        if control.get("branch_line") != hits[0]:
            changed.append((stem, control.get("branch_line"), hits[0]))
            control["branch_line"] = hits[0]
            if path is None:
                path = _ROOT / "tests" / "fixtures" / "predcov_controls" / ("%s.json" % stem)
            Path(path).write_text(json.dumps(control, indent=2) + "\n", encoding="utf-8")

    for p in problems:
        print("  x %s" % p)
    for stem, old, new in changed:
        print("  %s: branch_line %s -> %s" % (stem, old, new))
    if problems:
        print("\npredcov-controls: %d fixture(s) could not be regenerated." % len(problems))
        return 1
    print("predcov-controls: %d fixture(s) updated, %d already correct."
          % (len(changed), len(predcov.EMITTERS) - len(changed)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
