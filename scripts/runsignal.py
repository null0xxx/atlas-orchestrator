"""PASS-only run recognizer for the DOES-IT-RUN gate (universal-floor P1, §2.1-2.2).

Pure, stdlib-only, no I/O, no LLM knowledge. Given already-captured runner output
and the *positively-identified* runner tag(s) (resolved upstream by ``langfloor``),
:func:`count` returns ``(test_count, collected)`` — the two fields the FROZEN pure
gate (``verdict.gate``) consumes as ``test_count`` / ``new_tests_collected``.

THE ONE GUARANTEE (blueprint §0): never fabricate a pass; a run that did not
genuinely pass MUST NOT return ``collected=True``. Un-confirmable → ``(0, False)``
→ the caller degrades to ``UNVERIFIED`` (the safe human gate), so a false-block is
impossible and an accidental false-pass is defeated by construction.

Invariants (each is pinned by a fixture in ``tests/test_runsignal.py``):
  * **PASS-only counting.** The count is *successes only* — go ``-json`` ``pass``
    events (never ``fail``); cargo/rspec ``total − failed``; pytest ``(\\d+)
    passed``. Because a Makefile ``test:`` may mask the exit (``go test ./... ||
    true``), ``returncode==0`` is NOT trusted here; the gate keeps it only as an
    additional AND.
  * **Structural marker required.** A bare ``N passed`` with no runner-specific
    structural corroboration counts 0 — a smoke log (``Summary: 5 passed``) must
    not pass. pytest needs ``collected N items`` / the ``platform … -- Python``
    header / an ``=+…=+`` rule line / its own undecorated ``-q`` tally line
    (``N passed in 0.00s`` — the trailing timing suffix is the load-bearing,
    hard-to-spoof signature; a session of 60 s or more adds pytest's anchored
    `` (h:mm:ss)`` duration, ``N passed in 68.10s (0:01:08)``, which is accepted
    too); unittest needs ``Ran N tests in``; go needs a
    ``-json`` test event (or a ``^--- (PASS|FAIL):`` line); etc.
  * **Broad fail_count.** ``fail_count`` counts more than the literal ``failed`` —
    pytest ``errors`` and ``no tests ran``; jest erroring/failed Test *Suites* — so
    an exit-masked ``5 passed, 2 errors`` (0 ``failed``) still fails closed.
  * **Polyglot fold — AND over tags, NEVER OR.** For multiple tags,
    ``test_count = Σ passed_count`` and ``collected := any tag passed>0 AND NO tag
    has fail_count>0``. An OR would re-open the exit-masking false-pass (R7
    COR-POLYGLOT), so a single red tag vetoes every green one.

Only stdout/stderr Tier-1 markers are read here; the JUnit-XML Tier-0 path belongs
to ``suiterun``/weave (blueprint §3, R6 CQ-4).
"""
from __future__ import annotations

import json
import re

# Shared PASS/FAIL tally extractors — ONE ``(\\d+) passed`` / ``(\\d+) failed``
# each, reused by the pytest summary line, the jest/vitest ``Tests`` line and
# every cargo ``test result:`` line. CQ-1 collapses the former duplicate
# ``_PY_PASSED_RE``/``_PASSED_NUM_RE`` (and ``_PY_FAILED_RE``/``_FAILED_NUM_RE``)
# pairs into these single constants.
_PASSED_RE = re.compile(r"(\d+) passed")
_FAILED_RE = re.compile(r"(\d+) failed")

# --- pytest -----------------------------------------------------------------
_PY_COLLECTED_RE = re.compile(r"collected (\d+) items?")     # collection line
# ``^``-anchored (MULTILINE) verbose header. pytest's real header always begins a
# line (``platform linux -- Python 3.12.0, …``), so the anchor is faithful; it also
# forces the greedy ``.*`` to start ONLY at column 0. The former un-anchored
# ``platform .* -- Python`` restarts ``.*`` from EVERY ``platform `` occurrence on a
# crafted line (``'platform '*30000`` with no ``-- Python``) → O(n^2) backtracking,
# a multi-second hang inside the verify timeout on untrusted repo stdout (SEC
# ReDoS). One start position per line → linear.
_PY_PLATFORM_RE = re.compile(r"^platform .* -- Python", re.MULTILINE)
_PY_ERRORS_RE = re.compile(r"(\d+) errors?")
_PY_NO_TESTS_RE = re.compile(r"no tests ran")

# ``-q`` (quiet) mode prints NEITHER `collected N items` NOR a platform header
# NOR an `=+…=+` rule line — only bare per-test progress dots/F/E and an
# UNDECORATED summary line, e.g. `1 passed in 0.00s` / `1 failed, 2 passed in
# 0.05s` / `1 error in 0.01s` / `no tests ran in 0.00s`. Confirmed live (G39):
# a real `python3 -m pytest -q` PASS run was reported `test_count=0` because
# none of the three markers above matched, forcing a false UNVERIFIED verdict
# on genuinely-passing code.
#
# The trailing `` in <seconds>s`` timing suffix is pytest's OWN report format
# and is the load-bearing, hard-to-spoof-by-accident signature (blueprint §0's
# whole point: a smoke-test log echoing a bare `N passed` must never fool the
# parser) — so this marker requires BOTH the leading tally (`N <word>[, N
# <word>...]`, or the literal `no tests ran`) AND the trailing timing suffix,
# matched against the FULL line (`fullmatch`), never merely "contains passed".
# A bare `N passed` anywhere in incidental output, with no timing suffix,
# still does NOT match (see the anti-spoofing fixtures in
# tests/test_runsignal.py).
#
# DURATION SUFFIX (#66). Once a session lasts 60 s or more, pytest appends
# the elapsed time as `str(timedelta)` in parentheses: `35 passed in 68.10s
# (0:01:08)`, `35 passed in 3723.45s (1:02:03)`. Before #66 the `fullmatch`
# ended at `s`, so that suffix voided the ONLY marker of a `-q` capture and an
# exit-0 suite slower than a minute counted 0 and went RED. The pattern now
# takes an OPTIONAL ` (\d+:\d{2}:\d{2})` tail, anchored at the line end like
# everything else: exactly one space, hours `\d+` (timedelta does not
# zero-pad them), minutes and seconds two digits each. It may appear only
# AFTER the timing — `35 passed (0:01:08)` and `... (0:01:08) trailing` still
# fail — so it adds no new way to open the gate. timedelta's day form,
# `(1 day, 0:00:00)`, stays UNMATCHED on purpose: a day is far beyond
# runcheck's 1500 s verify budget, so no capture the floor let finish can
# carry it, and an unrecognised line fails closed.
#
# Linear/no-ReDoS: every group boundary is a mutually-exclusive character-class
# transition (digit -> space -> lowercase letter) or a literal `", "` — there
# is no repeated group that can re-partition the SAME span two different ways
# (the classic `(a+)+` shape this module guards against elsewhere: SEC-1/
# SEC-2 above), so match/fail is O(len(line)); ``count()`` additionally bounds
# every line to ``_MAX_LINE`` before this ever runs. The duration tail keeps
# that property: it is entered only through the literal ` (`, which `s` (the
# end of the timing) cannot also consume, and holds three single-quantifier
# digit runs separated by literal `:` — no nested repetition, one way to
# partition any span.
#
# KNOWN OPEN RISK (2026-08-21, found by live G39 adversarial verification,
# round 3): this marker carries no provenance beyond its own shape. A bare
# line ANYWHERE in the captured output that happens to fullmatch `N word[, N
# word...] in Xs` — with no `collected N items`, no platform header, no rule
# line, nothing else pytest-specific nearby — is currently trusted on its own
# (`runsignal.count("3 passed in 12s\n", ("pytest",))` -> `(3, True)`,
# fabricated from a single unrelated line). Worse, when TWO such lines exist,
# the LAST one wins for extraction (matching the deliberate multi-invocation
# "last run is authoritative" design already used for rule lines) — so a
# later coincidental match can silently overwrite an earlier GENUINE pytest
# result's count (`"3 passed in 0.02s\n99 passed in 1s\n"` -> `(99, True)`,
# not `(3, True)`). Three rounds of adversarial fixing closed the
# decoupling-from-which-marker-opened-the-gate class of bug (see git history
# for this file and tests/test_runsignal.py); this is a DIFFERENT, deeper
# class — the marker's own lack of corroborating pytest-specific context
# (e.g. a preceding progress-dots line) — and remains open. Realistic
# exposure is bounded by this module's actual call site: `runcheck.run()`
# feeds `count()` the combined stdout+stderr of a task-packet-frozen
# `verify_cmd`, not adversarial external/untrusted content, so this is a
# "confused/careless verify_cmd chaining another tool" risk, not a
# prompt-injection-class one — flagged here rather than silently left
# undocumented, per this project's own "no missing lens is a clean lens"
# rule. A candidate fix (untried): require a q-summary line to be preceded
# earlier in the same output by a pytest progress-indicator line (one made
# solely of `.FEsxX` characters, optionally with a trailing `[NNN%]`).
_PY_Q_SUMMARY_RE = re.compile(
    r"(?:\d+ [a-z]+(?:, \d+ [a-z]+)*|no tests ran) in \d+(?:\.\d+)?s"
    r"(?: \(\d+:\d{2}:\d{2}\))?"
)


def _is_pytest_q_summary_line(line: str) -> bool:
    """True iff ``line`` is pytest's undecorated ``-q`` tally line — LINEAR."""
    return _PY_Q_SUMMARY_RE.fullmatch(line.rstrip()) is not None


def _is_pytest_rule_line(line: str) -> bool:
    """True iff ``line`` is pytest's ``=+…=+`` summary rule — LINEAR, no regex.

    The rule is simply "starts and ends with ``=``" (``===== 5 passed in 0.1s
    =====``). This O(len) ``startswith``/``endswith`` check REPLACES the former
    ``^=+.*=+\\s*$`` regex, whose two ``=+`` groups straddling ``.*`` backtrack
    catastrophically on a hostile ``'='*3000 + 'x'`` line an untrusted repo's
    test can print to stdout (SEC-1 ReDoS — a multi-second hang inside the verify
    timeout); a plain scan cannot backtrack. Trailing whitespace is tolerated
    (the old ``\\s*$``); a leading ``=`` at column 0 is still required (old ``^``).
    """
    stripped = line.rstrip()
    return len(stripped) >= 2 and stripped[0] == "=" and stripped[-1] == "="

# --- unittest ---------------------------------------------------------------
_UT_RAN_RE = re.compile(r"Ran (\d+) tests? in")
_UT_OK_RE = re.compile(r"^OK\b", re.MULTILINE)
_UT_FAILED_RE = re.compile(r"^FAILED\b", re.MULTILINE)
_UT_FAILCOUNT_RE = re.compile(r"(?:failures|errors)=(\d+)")

# --- go ---------------------------------------------------------------------
_GO_PASS_LINE_RE = re.compile(r"^--- PASS:", re.MULTILINE)   # plain -v fallback
_GO_FAIL_LINE_RE = re.compile(r"^--- FAIL:", re.MULTILINE)
# A package that fails to COMPILE prints no `--- FAIL:` line — only a bare
# `FAIL` summary and/or `[build failed]`; either forces fail>0 in the fallback.
_GO_FAIL_SUMMARY_RE = re.compile(r"^FAIL\b", re.MULTILINE)
_GO_BUILD_FAILED_RE = re.compile(r"\[build failed\]")
# Plain `go test ./...` (no -v/-json) prints ONLY a per-package `ok <pkg> <t>`
# pass line — no `--- PASS:` events. Counted as passes ONLY when no `--- PASS:`
# line is present, so `go test -v` output (which prints BOTH) is never
# double-counted (COR-2).
_GO_OK_PKG_RE = re.compile(r"^ok\s+\S+", re.MULTILINE)

# --- cargo ------------------------------------------------------------------
# A crate's tally lives on one `test result: ok. N passed; M failed; …` line,
# read PER-LINE with the shared linear `_PASSED_RE`/`_FAILED_RE`. The former
# `test result:[^\n]*?(\d+) passed[^\n]*?(\d+) failed` used two lazy `[^\n]*?`
# scanners that backtrack quadratically on a crafted `test result: 1 passed 1
# passed …` line carrying NO `failed` (SEC-2 ReDoS); a per-line scan with a
# length guard cannot (each single-group extractor is linear).
_CARGO_RESULT_TOKEN = "test result:"
_CARGO_LINE_MAX = 2000       # a real `test result:` line is short; cap the scan.
# A crate that fails to compile / whose harness aborts prints NO `test result:`
# line — only a compiler/cargo error; any of these forces fail>0 so a passing
# crate beside it cannot carry the run to green.
_CARGO_ERROR_RE = re.compile(
    r"error: test failed|error: could not compile|error\["
)

# --- jest -------------------------------------------------------------------
_JEST_TESTS_LINE_RE = re.compile(r"^Tests:.*$", re.MULTILINE)
_JEST_SUITES_LINE_RE = re.compile(r"^Test Suites:.*$", re.MULTILINE)

# --- vitest -----------------------------------------------------------------
# Vitest's default reporter prints a SPACE-separated summary (NO colon), which
# is what distinguishes it from jest's `Tests:`/`Test Suites:` colon form:
#          Test Files  1 passed (1)
#               Tests  5 passed (5)     (or `1 failed | 4 passed (5)`)
# `Tests\s+` cannot match jest's `Tests:` (a colon — not whitespace — follows
# `Tests`), so the two counters never collide (RC-1 keeps tags↔counters 1:1).
_VITEST_TESTS_LINE_RE = re.compile(r"^\s*Tests\s+.*$", re.MULTILINE)
_VITEST_FILES_LINE_RE = re.compile(r"^\s*Test Files\s+.*$", re.MULTILINE)

# --- mocha ------------------------------------------------------------------
_MOCHA_PASSING_RE = re.compile(r"(\d+) passing")
_MOCHA_FAILING_RE = re.compile(r"(\d+) failing")

# --- rspec ------------------------------------------------------------------
_RSPEC_RE = re.compile(r"(\d+) examples?, (\d+) failures?")
_RSPEC_ERR_OUTSIDE_RE = re.compile(r"(\d+) errors? occurred outside of examples")

# --- phpunit ----------------------------------------------------------------
_PHPUNIT_OK_RE = re.compile(r"^OK \((\d+) tests?", re.MULTILINE)
_PHPUNIT_FAIL_RE = re.compile(r"^FAILURES!", re.MULTILINE)
_PHPUNIT_TESTS_RE = re.compile(r"Tests: (\d+)")
_PHPUNIT_FAILURES_RE = re.compile(r"Failures: (\d+)")
_PHPUNIT_ERRORS_RE = re.compile(r"Errors: (\d+)")


def _last_int(regex: re.Pattern[str], text: str) -> int:
    """Return the LAST ``\\d+`` group ``regex`` matches in ``text``, else 0.

    The LAST match (not the sum) is taken because a runner prints its authoritative
    tally in the trailing summary line; an earlier stray ``N passed`` inside a
    captured log must not inflate the count.
    """
    matches = regex.findall(text)
    return int(matches[-1]) if matches else 0


def _pytest_summary_line(rule_lines: list[str], q_summary_lines: list[str]) -> str:
    """The single pytest tally line to scan for pass/fail/error counts.

    pytest prints its authoritative tally on the trailing ``=+…=+`` summary rule
    (``===== 1 failed, 4 passed in 0.1s =====`` — the LAST such rule, after any
    ``FAILURES`` / ``short test summary info`` section headers); when there is no
    rule but the gate was opened by pytest's own undecorated ``-q`` tally line
    (:data:`_PY_Q_SUMMARY_RE`), the LAST such line is used instead — the line a
    marker opens the gate FROM must be the SAME line the count is extracted
    FROM, never decoupled (a combined-output capture can carry an unrelated
    line elsewhere containing a bare tally-shaped substring, e.g. a build
    tool's own summary, and the fabricated-pass regression this guards
    against is exactly that decoupling). Scoping the tally to one identified
    line-set also stops an incidental ``…found 2 errors…`` elsewhere in the
    log from flipping a genuinely-green run to red (I1).

    REQUIRES at least one of ``rule_lines``/``q_summary_lines`` to be
    non-empty — the caller (:func:`_count_pytest`) MUST fail closed to
    ``(0, 0)`` itself when both are empty, never call this to fall back to a
    generic whole-output token scan. A capture whose gate was opened SOLELY
    by ``collected N items`` / the platform header — with NEITHER a rule line
    NOR a ``-q`` tally line anywhere in the output — has no line this
    function can attribute a tally to without re-opening exactly the
    decoupling this function exists to prevent; such a capture is itself
    anomalous (killed mid-run, timed out, truncated) and correctly degrades
    to ``UNVERIFIED``, not a regression.
    """
    if rule_lines:
        return rule_lines[-1]
    return q_summary_lines[-1]


def _count_pytest(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for pytest — PASS-only, structural-marker-gated.

    Requires a pytest structural marker: ``collected N items`` / the ``platform
    … -- Python`` header / an ``=+…=+`` rule line / pytest's own undecorated
    ``-q`` tally line (:data:`_PY_Q_SUMMARY_RE` — see its docstring); absent →
    ``(0, 0)`` so a smoke log echoing ``5 passed`` cannot pass.

    A SECOND, narrower gate then fails closed to ``(0, 0)`` whenever NEITHER a
    rule line NOR a ``-q`` tally line exists anywhere in ``output`` — i.e. the
    first gate above was opened SOLELY by ``collected N items`` and/or the
    platform header. Extraction only ever reads from a rule line or a ``-q``
    tally line (:func:`_pytest_summary_line`); with neither present there is
    no line the marker that opened the gate can be tied to, so this function
    must NOT fall through to a generic whole-output token scan — a real
    pytest run that reached far enough to print its collection line or
    platform header but never printed either kind of trailing tally is
    itself an anomalous/truncated capture (killed mid-run, timeout,
    truncated output), and ``(0, 0)`` / ``UNVERIFIED`` is the correct, safe
    read for that case, not a regression (blueprint §0: never fabricate a
    pass).

    The **passed** count is read from the trailing summary line
    (:func:`_pytest_summary_line`), so a stray ``N passed`` in incidental output
    cannot inflate it. The **fail** signal, however, is OR-ed across *every*
    ``=+…=+`` summary rule AND every undecorated ``-q`` tally line (falling back
    to that same summary line only when NEITHER kind is present): a
    multi-invocation recipe like ``pytest tests/unit; pytest tests/integration``
    whose FIRST run failed (or collected nothing) but whose LAST run passed must
    NOT report green — the ``;`` exit is the last passing command's 0, and
    reading fail from only the last line would fabricate a pass for a RED repo
    (the cardinal sin, blueprint §0). This holds identically whether that first
    run was decorated (a ``=+…=+`` rule) or ran under ``-q`` (a bare tally
    line) — the two line-kinds are mutually exclusive per physical line (one
    starts with ``=``, the other with a digit or ``no tests ran``), so folding
    both sets together never double-counts a single line. ``fail`` folds
    ``failed + errors`` per line and is forced ``> 0`` on ``no tests ran``, so
    an exit-masked ``5 passed, 2 errors`` (decorated or not) still fails closed.
    A stray ``…found 2 errors…`` that is NOT a rule/tally line is ignored (I1).
    """
    lines = output.splitlines()
    q_summary_lines = [ln for ln in lines if _is_pytest_q_summary_line(ln)]
    rule_lines = [ln for ln in lines if _is_pytest_rule_line(ln)]
    if not (
        _PY_COLLECTED_RE.search(output)
        or _PY_PLATFORM_RE.search(output)
        or rule_lines
        or q_summary_lines
    ):
        return (0, 0)
    # SECOND gate: extraction is only ever scoped to a rule line or a `-q`
    # tally line. If the FIRST gate above was opened solely by `collected N
    # items` / the platform header — i.e. neither line-kind exists anywhere
    # in `output` — there is no line to attribute a count to without falling
    # through to a generic whole-output token scan, which is exactly the
    # decoupling bug this module guards against (a combined-output capture
    # can carry an unrelated line elsewhere containing a bare tally-shaped
    # substring, e.g. a health-check or deploy-summary line, that would then
    # supply a fabricated `passed` count). Fail closed instead: a genuine
    # pytest run that never printed a rule or `-q` tally line is itself an
    # anomalous/truncated capture, and `(0, 0)` is the correct, safe read.
    if not (rule_lines or q_summary_lines):
        return (0, 0)
    # The line a marker opens the gate FROM is the SAME line (or line-set) the
    # counts are extracted FROM — never decoupled. Passing both identified
    # line-sets in keeps this function itself gate-aware instead of re-deriving
    # (and potentially diverging from) what already decided to open the gate.
    summary = _pytest_summary_line(rule_lines, q_summary_lines)
    passed = _last_int(_PASSED_RE, summary)
    fail_lines = (rule_lines + q_summary_lines) if (rule_lines or q_summary_lines) else [summary]
    fail = 0
    for line in fail_lines:
        fail += _last_int(_FAILED_RE, line) + _last_int(_PY_ERRORS_RE, line)
        if _PY_NO_TESTS_RE.search(line):
            fail = max(fail, 1)
    return (passed, fail)


def _count_unittest(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for unittest — gated on the ``Ran N tests in`` summary.

    ``OK`` → all ``N`` ran passed; ``FAILED (failures=.., errors=..)`` → ``fail`` is
    the parsed failures+errors (min 1) and ``passed = N − fail``. A ``Ran`` line
    with neither verdict (truncated) → ``(0, 0)`` (fail-closed).
    """
    if not _UT_RAN_RE.search(output):
        return (0, 0)
    ran = _last_int(_UT_RAN_RE, output)
    if _UT_FAILED_RE.search(output):
        counts = [int(n) for n in _UT_FAILCOUNT_RE.findall(output)]
        fail = max(sum(counts), 1)
        return (max(ran - fail, 0), fail)
    if _UT_OK_RE.search(output):
        return (ran, 0)
    return (0, 0)


def _count_go(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for go — ``-json`` test events (0 events → ``(0, 0)``).

    A ``pass`` is counted only at TEST level (a ``"Test"`` field present) so a
    package-level ``pass`` summary never double-counts. A ``fail``, however, is
    counted at TEST **or** PACKAGE level: a package that fails to compile emits
    ``{"Action":"fail","Package":…}`` with NO ``"Test"`` field, and dropping it
    would fabricate a pass on a masked multi-package run (C1). When no ``-json``
    event is seen, falls back to plain ``go test -v``'s ``^--- PASS:`` /
    ``^--- FAIL:`` lines, plus a bare ``FAIL`` summary / ``[build failed]`` (a
    build failure prints no ``--- FAIL:`` line). Malformed JSON lines are ignored.

    ``json.loads`` is guarded against more than ``ValueError``: an untrusted repo's
    test can print a crafted deeply-nested JSON line that passes the ``{…}`` filter
    yet overflows the decoder's recursion limit (``RecursionError``) or exhausts
    memory (``MemoryError``) — neither is a ``ValueError``, so catching only that
    would let the exception crash the deterministic DOES-IT-RUN lens on hostile
    input. All three are swallowed (mirrors ``langfloor._npm_test_script``).
    """
    passed = fail = 0
    saw_event = False
    for raw in output.splitlines():
        line = raw.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError, MemoryError):
            continue
        if not isinstance(obj, dict):
            continue
        action = obj.get("Action")
        if action == "pass" and obj.get("Test"):
            passed += 1
            saw_event = True
        elif action == "fail":                      # test-level OR package-level
            fail += 1
            saw_event = True
    # The raw-text FAIL summary / `[build failed]` check runs UNCONDITIONALLY — even
    # when json events were seen. An old Go (<1.20) mixed stream can emit a json
    # PASS event for one package while a build-failed package prints ONLY a raw
    # top-level `FAIL\tbar [build failed]` line (NO json fail event); gating this
    # behind `if not saw_event` returned (passed, 0) → a fabricated pass under a
    # masked recipe (LOW). `^FAIL` is line-anchored (MULTILINE), so on modern go —
    # where the same `FAIL\tbar` text arrives INSIDE a json `"Output"` string, not
    # at line start — it does not match, and a modern build failure already emits a
    # package-level fail event; `fail` is OR-ed via `max` (never summed), so no
    # double-count. Only a FAIL is ever ADDED here, so pass counting stays strictly
    # json-vs-plain exclusive.
    plain_fail = bool(
        _GO_FAIL_SUMMARY_RE.search(output) or _GO_BUILD_FAILED_RE.search(output)
    )
    if saw_event:
        return (passed, max(fail, 1) if plain_fail else fail)
    p = len(_GO_PASS_LINE_RE.findall(output))
    f = len(_GO_FAIL_LINE_RE.findall(output))
    # Plain `go test ./...` prints no `--- PASS:` line — only `ok <pkg>` per
    # green package; count those so a green Go repo run without -v/-json is not
    # false-degraded to UNVERIFIED (COR-2). Skipped when `--- PASS:` events exist
    # so `go test -v` (which prints BOTH) is never double-counted.
    if p == 0:
        p = len(_GO_OK_PKG_RE.findall(output))
    if plain_fail:
        f = max(f, 1)
    return (p, f)


def _count_cargo(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for cargo — summed across every ``test result:`` crate.

    A workspace prints one ``test result:`` line per crate; empty crates print a
    ``0 passed`` line. Summing (not last-line) is load-bearing so an empty crate
    printed LAST cannot zero out an earlier crate's passes. No ``test result:``
    line at all → ``(0, 0)`` (structural marker absent).

    A crate that fails to COMPILE or whose harness ABORTS prints NO ``test
    result:`` line — only a compiler/cargo error — so its failure is invisible to
    the summing loop; an ``error: test failed`` / ``error: could not compile`` /
    ``error[…]`` anywhere forces ``fail>0`` so a passing crate beside it cannot
    carry the run to green (C1).
    """
    passed = fail = 0
    for line in output.splitlines():
        if _CARGO_RESULT_TOKEN not in line or len(line) > _CARGO_LINE_MAX:
            continue
        p = _PASSED_RE.search(line)
        f = _FAILED_RE.search(line)
        if p is not None and f is not None:
            passed += int(p.group(1))
            fail += int(f.group(1))
    if _CARGO_ERROR_RE.search(output):
        fail = max(fail, 1)
    return (passed, fail)


def _count_jest(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for jest — gated on the ``Tests:`` summary line.

    ``fail`` = failed *tests* PLUS failed Test *Suites*: a suite that fails to run
    (a broken import) prints ``Test Suites: 1 failed`` while the ``Tests:`` line may
    read ``0 failed`` — counting only ``failed`` tests would false-pass, so the
    failed-suite count joins ``fail`` (R7 COR-FAILCOUNT).
    """
    tests_line = _JEST_TESTS_LINE_RE.search(output)
    if tests_line is None:
        return (0, 0)
    text = tests_line.group()
    passed = _last_int(_PASSED_RE, text)
    fail = _last_int(_FAILED_RE, text)
    suites_line = _JEST_SUITES_LINE_RE.search(output)
    if suites_line is not None:
        fail += _last_int(_FAILED_RE, suites_line.group())
    return (passed, fail)


def _count_vitest(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for vitest — gated on its space-separated ``Tests`` line.

    Vitest's default reporter prints ``Tests  N passed (M)`` (and ``K failed`` on
    failure) with NO colon, distinct from jest's ``Tests:`` — so this is a SEPARATE
    counter, kept strictly 1:1 with the ``vitest`` resolver tag (RC-1: the tag was
    positively identified upstream yet had no counter, so a ``vitest run`` repo was
    silently un-verifiable). A failed test FILE (a broken import) can leave the
    ``Tests`` line at ``0 failed`` while ``Test Files`` reads ``1 failed``; that
    failed-file count joins ``fail`` so the run fails closed (mirrors jest suites).
    """
    tests_line = _VITEST_TESTS_LINE_RE.search(output)
    if tests_line is None:
        return (0, 0)
    text = tests_line.group()
    passed = _last_int(_PASSED_RE, text)
    fail = _last_int(_FAILED_RE, text)
    files_line = _VITEST_FILES_LINE_RE.search(output)
    if files_line is not None:
        fail += _last_int(_FAILED_RE, files_line.group())
    return (passed, fail)


def _count_mocha(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for mocha — ``N passing`` / ``N failing`` (structural)."""
    m = _MOCHA_PASSING_RE.search(output)
    if m is None:
        return (0, 0)
    passed = int(m.group(1))
    f = _MOCHA_FAILING_RE.search(output)
    return (passed, int(f.group(1)) if f is not None else 0)


def _count_rspec(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for rspec — ``N examples, M failures`` (passed = N − M).

    A trailing ``, K errors occurred outside of examples`` — emitted when a spec
    file fails to load or a ``before(:suite)`` hook raises — makes rspec exit
    non-zero, but a ``bundle exec rspec || true`` recipe masks that, so the tail
    is the SOLE fail signal and MUST join ``fail`` or the run false-passes.
    ``N pending`` is NOT a failure and is deliberately left untouched.
    """
    m = _RSPEC_RE.search(output)
    if m is None:
        return (0, 0)
    examples, failures = int(m.group(1)), int(m.group(2))
    err = _RSPEC_ERR_OUTSIDE_RE.search(output)
    fail = failures + (int(err.group(1)) if err is not None else 0)
    return (max(examples - failures, 0), fail)


def _count_phpunit(output: str) -> tuple[int, int]:
    """``(passed, fail)`` for phpunit — ``OK (N tests)`` or ``FAILURES!`` block."""
    ok = _PHPUNIT_OK_RE.search(output)
    if ok is not None:
        return (int(ok.group(1)), 0)
    if _PHPUNIT_FAIL_RE.search(output):
        tests = _last_int(_PHPUNIT_TESTS_RE, output)
        fail = _last_int(_PHPUNIT_FAILURES_RE, output) + _last_int(_PHPUNIT_ERRORS_RE, output)
        fail = max(fail, 1)
        return (max(tests - fail, 0), fail)
    return (0, 0)


# --- universal untrusted-input bound (whole-class ReDoS floor) --------------
# ``output`` is untrusted test-runner stdout+stderr; every per-runner counter
# below applies regexes to it. Individual per-regex ReDoS bugs were fixed one by
# one (SEC-1/SEC-2), but a future or overlooked pattern could still
# catastrophically backtrack on a pathological line. These two caps close the
# whole class in one place, BEFORE any counting: no regex — regardless of its
# shape — can ever see a single line longer than ``_MAX_LINE`` or a total larger
# than ``_MAX_OUTPUT``, so per-line and overall work are bounded. Real runner
# summary/marker lines are short and real logs are small, so this is a strict
# no-op for every genuine capture — it only bounds anomalous, hostile input.
_MAX_LINE = 8192            # chars: cap any single line to this (real lines are short)
_MAX_OUTPUT = 2_000_000     # chars (~2MB): cap total, TAIL-preserving (summaries are last)


def _bound_untrusted(output: str) -> str:
    """Bound pathological untrusted ``output`` so no regex can backtrack, WITHOUT
    changing any result for normal (small) output.

    Two caps, defense-in-depth:

    1. **Per-line length.** Any ``\\n``-delimited line longer than ``_MAX_LINE``
       is truncated to it. A single multi-KB line is THE ReDoS vector (a greedy
       ``.*`` straddling two anchors backtracks over the whole line); real runner
       summary/marker lines are far shorter than 8KB, so truncation leaves every
       genuine line untouched while bounding any regex's per-line work.
    2. **Total size (tail-preserving).** If the per-line-capped result still
       exceeds ``_MAX_OUTPUT``, keep only the LAST ``_MAX_OUTPUT`` chars. Test
       summaries live at the END of a run's output, so the tail preserves every
       marker; a >2MB test log is already anomalous. This bounds total work even
       for a flood of many short lines.

    The result is that no downstream regex ever sees a line >``_MAX_LINE`` and
    total scanned length is <=``_MAX_OUTPUT``. ``\\n`` is the correct split unit:
    ``.`` never matches ``\\n`` and MULTILINE ``^``/``$`` anchor at ``\\n``, so a
    line between newlines is exactly the span a pattern can backtrack across.
    """
    # Fast path: an output no longer than one capped line cannot exceed either
    # bound, so return it untouched (the overwhelmingly common real case) — no
    # split, no allocation, a guaranteed no-op.
    if len(output) <= _MAX_LINE:
        return output
    bounded = "\n".join(
        ln if len(ln) <= _MAX_LINE else ln[:_MAX_LINE]
        for ln in output.split("\n")
    )
    if len(bounded) > _MAX_OUTPUT:
        bounded = bounded[-_MAX_OUTPUT:]
    return bounded


# Tag → per-runner PASS-only counter. A tag with no counter contributes nothing
# (fail-closed → the run degrades to UNVERIFIED rather than false-passing).
_COUNTERS = {
    "pytest": _count_pytest,
    "unittest": _count_unittest,
    "go test": _count_go,
    "cargo test": _count_cargo,
    "jest": _count_jest,
    "vitest": _count_vitest,
    "mocha": _count_mocha,
    "rspec": _count_rspec,
    "phpunit": _count_phpunit,
}


def count(output: str, runner_tags: tuple[str, ...]) -> tuple[int, bool]:
    """Return ``(test_count, collected)`` for ``output`` under ``runner_tags``.

    ``test_count`` is the SUM of per-tag PASS counts. ``collected`` is the polyglot
    fold — ``any tag passed>0 AND NO tag has fail_count>0`` (AND over tags, never
    OR). Empty ``runner_tags`` (unresolved runner) or empty ``output`` → ``(0,
    False)`` — the un-confirmable → UNVERIFIED degrade. A tag with no known counter
    contributes nothing, so an all-unknown set also yields ``(0, False)``.
    """
    if not runner_tags or not output:
        return (0, False)
    # Bound untrusted input ONCE up front so no per-runner regex below can
    # catastrophically backtrack, whatever its shape (whole-class ReDoS floor).
    # A strict no-op for every real (short) capture; only anomalous input moves.
    output = _bound_untrusted(output)
    total_passed = 0
    any_passed = False
    any_fail = False
    for tag in runner_tags:
        counter = _COUNTERS.get(tag)
        if counter is None:
            continue
        passed, fail = counter(output)
        total_passed += passed
        if passed > 0:
            any_passed = True
        if fail > 0:
            any_fail = True
    return (total_passed, any_passed and not any_fail)
