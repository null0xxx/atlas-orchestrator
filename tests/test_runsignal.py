"""Unit tests for scripts/runsignal.py — the PASS-only run recognizer.

Task-3 acceptance bar (universal-floor P1, blueprint §2.1-2.2, §0). Every case
below is a captured-real-output fixture that pins THE ONE GUARANTEE: ``count``
never returns ``collected=True`` for a run that did not genuinely pass.

The rules under test (spec §2.1):
  * **PASS-only counting** — successes only (go ``-json`` ``pass`` events; cargo/
    rspec ``total − failed``; pytest ``(\\d+) passed``); a ``|| true``-masked exit
    is NOT a pass signal.
  * **Structural marker required** — a bare ``N passed`` with no pytest structural
    corroboration (``collected N items`` / the ``platform … -- Python`` header /
    an ``=+…=+`` rule) counts 0 (a smoke log must not pass).
  * **fail_count is broad** — pytest ``errors`` and ``no tests ran``; jest/mocha
    erroring/failed Test *Suites* — not only ``failed`` (a ``pytest || true`` with
    ``5 passed, 2 errors`` must NOT pass).
  * **Polyglot fold** — ``test_count = Σ passed``; ``collected := any tag
    passed>0 AND NO tag has fail_count>0`` (AND over tags, NEVER OR).
"""
import time
import unittest

from scripts import langfloor, runsignal


# --- Real captured tool-output fixtures ------------------------------------

# pytest -q, verbose collection line + short summary.
PYTEST_COLLECTED = "collected 5 items\n5 passed in 1s"
# pytest -q bare summary — the `=+…=+` rule IS the structural marker.
PYTEST_Q_RULE = "===== 5 passed in 0.1s ====="
# A smoke/build log that merely echoes "5 passed" — no pytest structure.
PYTEST_SMOKE = "Summary: 5 passed in 3.2s"
# A stray deploy line echoing "5 passed" — no pytest structural marker → count 0.
PYTEST_STRAY_PASSED = "deploying 5 passed"
# `5 passed, 3 failed` WITH a `collected N items` marker (exit-masked mixed run).
PYTEST_MIXED_FAILED = "collected 8 items\n5 passed, 3 failed in 0.20s"
# A pytest collection error: nothing collected, one import/collection error.
PYTEST_COLLECT_ERROR = "collected 0 items / 1 error"
# Broken imports: `5 passed, 2 errors` under `pytest || true` (exit masked).
PYTEST_ERRORS_MASKED = (
    "platform linux -- Python 3.12.1, pytest-7.4.4, pluggy-1.3.0\n"
    "collected 7 items\n\n"
    "===== 5 passed, 2 errors in 0.50s ====="
)
# The `platform … -- Python` header as the sole structural marker.
PYTEST_PLATFORM_HEADER = (
    "platform linux -- Python 3.12.1, pytest-8.0.0, pluggy-1.4.0\n"
    "rootdir: /repo\n"
    "5 passed in 0.30s"
)
# All-failed pytest run (structure present, zero passes).
PYTEST_ALL_FAILED = (
    "platform linux -- Python 3.12.1, pytest-7.4.4\n"
    "collected 3 items\n\n"
    "===== 3 failed in 0.20s ====="
)
# pytest that collected nothing.
PYTEST_NO_TESTS = "===== no tests ran in 0.01s ====="
# A genuinely-green pytest run with a stray `N errors` in incidental output (a
# linter/plugin line) ABOVE the summary. Scanning the whole capture would fold
# that `2 errors` into fail_count and flip green→red (I1, false-UNVERIFIED); only
# the `=+…=+` summary line carries the authoritative tally.
PYTEST_INCIDENTAL_ERRORS = (
    "collected 5 items\n"
    "...found 2 errors and auto-fixed them...\n"
    "===== 5 passed in 0.10s ====="
)
# The masked `5 passed, 2 errors` veto — the errors ARE on the summary/tally line,
# so it must STILL fail closed even after summary-scoping (I1 guard).
PYTEST_ERRORS_ON_SUMMARY = "collected 5 items\n5 passed, 2 errors in 0.5s"
# Multi-invocation recipe `pytest tests/unit; pytest tests/integration` where the
# FIRST run FAILED (`1 failed, 3 passed`) and the LAST passed (`3 passed`). Reading
# fail from the LAST `=…=` rule alone reports GREEN for a repo whose unit tests are
# RED (the `;` exit is the last passing command's 0) — the cardinal sin (blueprint
# §0). fail MUST be OR-ed across ALL pytest rule lines; passed stays the last rule.
PYTEST_TWO_RULES_FIRST_FAILED = (
    "===== 1 failed, 3 passed in 0.2s =====\n"
    "===== 3 passed in 0.1s ====="
)
# A single `=…=` rule carrying an exit-masked `5 passed, 2 errors` — the errors are
# ON the rule line, so the multi-rule fold must STILL fail closed on it.
PYTEST_RULE_ERRORS_MASKED = "===== 5 passed, 2 errors in 0.5s ====="

# --- `pytest -q` (G39 live bug): NEITHER `collected N items` NOR the platform
# header NOR an `=+…=+` rule appears — only a bare progress line + the
# undecorated tally. Captured live via a real `python3 -m pytest -q` run
# against a genuinely passing test (pytest 9.1.1): the dot-progress line THEN
# the bare `1 passed in 0.00s` summary, with no other structure at all.
PYTEST_Q_ONLY_PASS = (
    ".                                                                        [100%]\n"
    "1 passed in 0.00s"
)
# `pytest -q` with a failure — same undecorated shape (`N failed, M passed in
# Xs`), no rule line at all, exercising the NEW marker's fail path directly.
PYTEST_Q_ONLY_FAILED = "F.\n1 failed, 2 passed in 0.05s"
# An incidental line containing bare "passed" with NO ` in <seconds>s` timing
# suffix — the anti-spoofing property this marker must preserve (blueprint
# §0): the load-bearing signature is the trailing timing suffix, not the word
# "passed" by itself. Must still count 0 (unrecognized).
PYTEST_Q_NO_TIMING_SUFFIX = "1 passed"
# `pytest -q` collecting NOTHING — captured live (`python3 -m pytest -q` over
# an empty directory): the undecorated `no tests ran in Xs` shape.
PYTEST_Q_NO_TESTS_RAN = "no tests ran in 0.00s"
# Multi-invocation `pytest -q tests/unit; pytest -q tests/integration` where
# the FIRST run FAILED and the LAST PASSED — both undecorated (`-q`), no rule
# lines at all. Mirrors PYTEST_TWO_RULES_FIRST_FAILED's guard, but for the NEW
# marker: fail must be OR-ed across every undecorated tally line, never just
# the last one, or a red first run under `-q` would fabricate a green verdict.
PYTEST_TWO_Q_SUMMARIES_FIRST_FAILED = (
    "1 failed, 3 passed in 0.2s\n"
    "3 passed in 0.1s"
)
# Multi-invocation `pytest -q tests/unit; pytest -q tests/integration` where
# the FIRST run collected NOTHING (`no tests ran`) and the LAST PASSED — both
# undecorated. `no tests ran` is a forced-fail signal per invocation and must
# be OR-ed the same way a failed tally line is, or this fabricates a pass.
PYTEST_Q_NO_TESTS_THEN_PASSED = (
    "no tests ran in 0.00s\n"
    "3 passed in 0.01s"
)
# Cross-line fabricated-pass regression (adversarial-review finding): the
# `-q` marker only requires SOME line in `output` to match `_PY_Q_SUMMARY_RE`
# to open the gate — it must NOT let `_pytest_summary_line` fall through to a
# generic reversed/last-line-with-a-tally-substring scan over the WHOLE
# output, because that scan can land on a totally unrelated line. Here the
# q-summary marker is `3 collections in 2s` (an unrelated build-tool line that
# happens to fullmatch the `-q` tally shape), while a separate, unrelated
# `5 passed` substring sits on an earlier, non-summary line. Neither line is
# genuinely pytest's own summary, so this must stay `(0, False)` — never a
# fabricated `(5, True)`.
PYTEST_CROSS_LINE_FABRICATED_PASS = (
    "Health check: 5 passed all validations, continuing rollout.\n"
    "3 collections in 2s\n"
)
# Second adversarial probe, same shape: an unrelated deploy-summary line
# supplies the incidental `N passed` substring, and an unrelated build-tool
# `N modules in Ns` line supplies the q-summary-shaped marker.
PYTEST_CROSS_LINE_FABRICATED_PASS_2 = (
    "12 modules in 3s\n"
    "Deploy summary: 7 passed review, proceeding.\n"
)
# Third adversarial probe: an unrelated lint-summary line supplies the
# incidental `N passed` substring, and an unrelated `N files in Ns` build-tool
# line supplies the q-summary-shaped marker.
PYTEST_CROSS_LINE_FABRICATED_PASS_3 = (
    "Linting: 9 passed with warnings only.\n"
    "5 files in 1s\n"
)
# Fourth adversarial probe (round-3 verifier finding): the gate is opened
# SOLELY by `collected N items` — NEITHER a rule line NOR a q-summary-shaped
# line exists anywhere in the output — while an unrelated health-check line
# supplies an incidental `N passed` substring. Before the round-3 fix
# `_pytest_summary_line` fell through to the generic reversed/last-line-with-
# a-tally-substring scan whenever rule_lines/q_summary_lines were BOTH empty,
# letting this unrelated line fabricate a pass. Must stay `(0, False)`.
PYTEST_COLLECTED_ONLY_FABRICATED_PASS = (
    "collected 3 items\n"
    "Health check: 5 passed all validations, continuing rollout.\n"
)
# Fifth adversarial probe, same shape but opened by the platform header
# instead of `collected N items`.
PYTEST_PLATFORM_ONLY_FABRICATED_PASS = (
    "platform linux -- Python 3.12.0, pytest-7.4.0\n"
    "Deploy summary: 7 passed review, proceeding.\n"
)

# unittest -v summary lines.
UNITTEST_OK = "Ran 7 tests in 0.2s\nOK"
UNITTEST_FAILED = (
    "F..\n"
    "======================================================================\n"
    "FAIL: test_x (tests.test_mod.T)\n"
    "----------------------------------------------------------------------\n"
    "Ran 3 tests in 0.1s\n\n"
    "FAILED (failures=1)"
)
UNITTEST_EMPTY = "Ran 0 tests in 0.0s\nOK"

# go test -json: newline-delimited JSON test events (3 passing).
GO_JSON_3_PASS = "\n".join([
    '{"Time":"2024-01-01T00:00:00Z","Action":"start","Package":"example/foo"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"example/foo","Test":"TestA"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"example/foo","Test":"TestA","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"example/foo","Test":"TestB"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"example/foo","Test":"TestB","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"example/foo","Test":"TestC"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"example/foo","Test":"TestC","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"example/foo","Elapsed":0.02}',
])
# go test -json with no test-level events (empty package, [no test files]).
GO_JSON_0_TESTS = "\n".join([
    '{"Time":"2024-01-01T00:00:00Z","Action":"start","Package":"example/foo"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"output","Package":"example/foo","Output":"no test files"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"skip","Package":"example/foo","Elapsed":0}',
])
# go test -json with 2 pass + 1 fail test events.
GO_JSON_2P_1F = "\n".join([
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"example/foo","Test":"TestA"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"example/foo","Test":"TestA","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"example/foo","Test":"TestB"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"example/foo","Test":"TestB","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"example/foo","Test":"TestC"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"fail","Package":"example/foo","Test":"TestC","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"fail","Package":"example/foo","Elapsed":0.02}',
])
# Plain `go test -v` (non-json) — the `^--- PASS:` fallback path.
GO_PLAIN_V = (
    "=== RUN   TestAdd\n"
    "--- PASS: TestAdd (0.00s)\n"
    "=== RUN   TestSub\n"
    "--- PASS: TestSub (0.00s)\n"
    "PASS\n"
    "ok  \texample/foo\t0.002s"
)
# go test -json under a masked exit (`go test -json ./... || true`): package ex/a
# passes but package ex/b FAILS TO COMPILE — a package-level `fail` event with NO
# `Test` field. Dropping it fabricates a pass (C1); the package-level fail vetoes.
GO_JSON_MIXED_PKG_FAIL = "\n".join([
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"ex/a","Test":"TestA"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"ex/a","Test":"TestA","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"ex/a","Elapsed":0.02}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"fail","Package":"ex/b"}',
])
# Plain `go test ./...` where a package fails to BUILD — no `--- FAIL:` line, only
# a bare `FAIL` summary + `[build failed]`. The broadened fallback reads it as a
# fail (C1) so the passing package cannot carry the run to green.
GO_PLAIN_BUILD_FAILED = (
    "=== RUN   TestAdd\n"
    "--- PASS: TestAdd (0.00s)\n"
    "ok  \texample/a\t0.002s\n"
    "# example/b\n"
    "./b_test.go:3:1: undefined: Foo\n"
    "FAIL\texample/b [build failed]\n"
)

# cargo test: three per-crate summaries, the empty crate LAST (so a naive
# last-line parse would read 0 passed — this pins the SUM across crates).
CARGO_TWO_CRATE = (
    "   Compiling foo v0.1.0\n"
    "     Running unittests src/lib.rs\n\n"
    "running 5 tests\n"
    "test tests::a ... ok\n"
    "test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
    "     Running tests/integration.rs\n\n"
    "running 0 tests\n"
    "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
    "     Running tests/empty.rs\n\n"
    "running 0 tests\n"
    "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n"
)
CARGO_FAILED = (
    "running 3 tests\n"
    "test result: FAILED. 2 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s\n"
)
# cargo workspace under a masked exit: crate `foo` passes (a real `test result:`
# line) but crate `bar` FAILS TO COMPILE — no `test result:` line for bar, only
# `error[...]` + `error: could not compile`. The compile error MUST veto (C1) or
# `(5, True)` fabricates a pass.
CARGO_COMPILE_ERROR = (
    "   Compiling foo v0.1.0\n"
    "     Running unittests src/lib.rs\n\n"
    "running 5 tests\n"
    "test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
    "   Compiling bar v0.1.0\n"
    "error[E0425]: cannot find value `baz` in this scope\n"
    " --> bar/src/lib.rs:2:5\n"
    "error: could not compile `bar` (lib test) due to 1 previous error\n"
)
# A crate whose test harness ABORTS mid-run (a panic/segfault in the test
# process) prints `error: test failed` with NO `test result:` line; a passing
# crate beside it must not carry the whole run to green (C1).
CARGO_HARNESS_ABORT = (
    "running 5 tests\n"
    "test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s\n\n"
    "     Running tests/aborts.rs\n"
    "error: test failed, to rerun pass `-p bar --test aborts`\n"
)

# jest: a failed Test SUITE (broken import) but the Tests line reads 0 failed.
JEST_SUITE_FAILED = (
    "FAIL src/broken.test.js\n"
    "  ● Test suite failed to run\n\n"
    "Test Suites: 1 failed, 1 total\n"
    "Tests:       5 passed, 0 failed, 5 total\n"
    "Snapshots:   0 total\n"
    "Time:        1.2s"
)
JEST_CLEAN = (
    "Test Suites: 1 passed, 1 total\n"
    "Tests:       5 passed, 5 total\n"
    "Snapshots:   0 total\n"
    "Time:        0.9s"
)

# vitest default reporter: SPACE-separated `Tests`/`Test Files` (no colon).
VITEST_PASS = (
    " Test Files  1 passed (1)\n"
    "      Tests  5 passed (5)\n"
    "   Start at  10:00:00\n"
    "   Duration  1.00s\n"
)
# A vitest run with a failed test: the `Tests` line carries `1 failed | 4 passed`.
VITEST_FAIL = (
    " Test Files  1 failed (1)\n"
    "      Tests  1 failed | 4 passed (5)\n"
    "   Duration  1.10s\n"
)
# A vitest run whose test FILE fails to load (broken import): `Tests` reads
# `0 failed` but `Test Files  1 failed` is the sole fail signal — must NOT pass.
VITEST_FILE_FAILED = (
    " Test Files  1 failed (1)\n"
    "      Tests  0 passed (0)\n"
)

# A crafted deeply-nested JSON line passes the `{…}` filter but overflows the JSON
# decoder's recursion limit: `json.loads` raises RecursionError (NOT ValueError),
# which — caught only by `except ValueError` — would propagate uncaught out of
# count()/runcheck.run() and CRASH the deterministic DOES-IT-RUN lens on an
# untrusted go repo (SEC). The widened except must swallow it and continue.
GO_JSON_RECURSION_BOMB = "benign go log\n" + '{"a":' * 100000 + "1" + "}" * 100000

# Plain `go test ./...` (no -v/-json): only `ok <pkg> <t>` package-pass lines.
GO_PLAIN_OK_PKGS = "ok  \texample/foo\t0.002s\nok  \texample/bar\t0.003s"
# Plain `go test ./...` where one package builds-fails: an `ok` beside a bare
# `FAIL … [build failed]` (no `--- PASS:`/`--- FAIL:`) — the FAIL must veto (COR-2).
GO_PLAIN_OK_PLUS_BUILD_FAIL = "ok example/a\nFAIL example/b [build failed]"
# Old Go (<1.20) MIXED stream: package `foo` emits a json PASS event while a
# build-failed package prints ONLY a raw top-level `FAIL\tbar [build failed]`
# line — NO json fail event. Gating the plain-text FAIL check behind
# `if not saw_event` returns (1, True) → a FABRICATED pass under a masked recipe;
# the UNCONDITIONAL plain-text check vetoes (LOW correctness).
GO_JSON_PLUS_RAW_BUILD_FAIL = "\n".join([
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"foo","Test":"TestA"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"foo","Test":"TestA","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"foo","Elapsed":0.02}',
    "FAIL\tbar [build failed]",
])
# Modern Go (>=1.20): the same `FAIL\tbar [build failed]` text arrives INSIDE a
# json `"Output"` string (ONE physical line beginning with `{`), alongside a
# package-level `fail` event. The `^FAIL` (MULTILINE) anchor does NOT match the
# embedded text, and `fail` is OR-ed (max, never summed) — so the unconditional
# plain-text check adds NO double-count; the package fail event alone vetoes.
GO_JSON_MODERN_BUILD_FAIL = "\n".join([
    '{"Time":"2024-01-01T00:00:00Z","Action":"run","Package":"foo","Test":"TestA"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"foo","Test":"TestA","Elapsed":0.01}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"pass","Package":"foo","Elapsed":0.02}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"output","Package":"bar","Output":"FAIL\\tbar [build failed]\\n"}',
    '{"Time":"2024-01-01T00:00:00Z","Action":"fail","Package":"bar"}',
])

MOCHA_PASS = "  5 passing (20ms)"
MOCHA_FAIL = "  4 passing (18ms)\n  1 failing"
RSPEC_PASS = "Finished in 0.02 seconds\n5 examples, 0 failures"
RSPEC_FAIL = "Finished in 0.02 seconds\n5 examples, 2 failures"
# A spec file failed to load / a before(:suite) hook raised — rspec exits non-zero
# but a `|| true` recipe masks it; the `errors occurred outside of examples` tail
# is the ONLY fail signal (0 failures). Must NOT false-pass.
RSPEC_ERR_OUTSIDE = (
    "An error occurred while loading ./spec/broken_spec.rb.\n"
    "Finished in 0.008 seconds\n"
    "3 examples, 0 failures, 1 error occurred outside of examples"
)
# Pending examples are NOT failures — this genuine pass must stay collected.
RSPEC_PENDING = "Finished in 0.02 seconds\n5 examples, 0 failures, 2 pending"
PHPUNIT_OK = "OK (5 tests, 12 assertions)"
PHPUNIT_FAIL = "FAILURES!\nTests: 5, Assertions: 12, Failures: 2."

# Polyglot output: pytest fully passing AND a go fail event in one capture.
POLYGLOT_PYTEST_GO_FAIL = (
    "collected 5 items\n\n"
    "===== 5 passed in 0.42s =====\n"
    + GO_JSON_2P_1F
)
POLYGLOT_PYTEST_GO_PASS = (
    "collected 5 items\n\n"
    "===== 5 passed in 0.42s =====\n"
    + GO_JSON_3_PASS
)


class TestPytest(unittest.TestCase):
    def test_collected_plus_passed(self):
        self.assertEqual(runsignal.count(PYTEST_COLLECTED, ("pytest",)), (5, True))

    def test_q_equals_rule_is_structural(self):
        self.assertEqual(runsignal.count(PYTEST_Q_RULE, ("pytest",)), (5, True))

    def test_platform_header_is_structural(self):
        self.assertEqual(runsignal.count(PYTEST_PLATFORM_HEADER, ("pytest",)), (5, True))

    def test_smoke_log_has_no_structure(self):
        # `Summary: 5 passed in 3.2s` — no pytest structural marker → count 0.
        self.assertEqual(runsignal.count(PYTEST_SMOKE, ("pytest",)), (0, False))

    def test_errors_masked_under_or_true(self):
        # `5 passed, 2 errors` + a collected marker → errors join fail_count.
        self.assertEqual(runsignal.count(PYTEST_ERRORS_MASKED, ("pytest",)), (5, False))

    def test_all_failed(self):
        self.assertEqual(runsignal.count(PYTEST_ALL_FAILED, ("pytest",)), (0, False))

    def test_no_tests_ran(self):
        self.assertEqual(runsignal.count(PYTEST_NO_TESTS, ("pytest",)), (0, False))

    def test_stray_passed_line_has_no_structure(self):
        # `deploying 5 passed` — a stray non-structural line → count 0.
        self.assertEqual(runsignal.count(PYTEST_STRAY_PASSED, ("pytest",)), (0, False))

    def test_mixed_passed_and_failed_with_marker(self):
        # `5 passed, 3 failed` + a `collected N items` marker → failed vetoes.
        count, collected = runsignal.count(PYTEST_MIXED_FAILED, ("pytest",))
        self.assertFalse(collected)

    def test_collection_error(self):
        # `collected 0 items / 1 error` — the error joins fail_count → not collected.
        self.assertEqual(runsignal.count(PYTEST_COLLECT_ERROR, ("pytest",)), (0, False))

    def test_incidental_errors_off_summary_are_ignored(self):
        # I1: a stray `2 errors` ABOVE the summary must NOT flip a green run to red.
        self.assertEqual(
            runsignal.count(PYTEST_INCIDENTAL_ERRORS, ("pytest",)), (5, True)
        )

    def test_errors_on_summary_line_still_veto(self):
        # I1 guard: `5 passed, 2 errors` ON the tally line still fails closed.
        _, collected = runsignal.count(PYTEST_ERRORS_ON_SUMMARY, ("pytest",))
        self.assertFalse(collected)

    def test_multi_rule_first_run_failed_vetoes(self):
        # Regression guard (blueprint §0): a `pytest unit; pytest integration`
        # capture whose FIRST `=…=` rule FAILED and whose LAST rule PASSED must NOT
        # report GREEN — fail is OR-ed across EVERY rule line, passed is the last.
        self.assertEqual(
            runsignal.count(PYTEST_TWO_RULES_FIRST_FAILED, ("pytest",)), (3, False)
        )

    def test_single_rule_masked_errors_still_veto(self):
        # The multi-rule fold must not regress the single masked rule: a lone
        # `=… 5 passed, 2 errors …=` rule still fails closed.
        _, collected = runsignal.count(PYTEST_RULE_ERRORS_MASKED, ("pytest",))
        self.assertFalse(collected)

    def test_q_mode_pass_is_now_structural(self):
        # G39 bug fix: `pytest -q`'s undecorated summary line (`N passed in
        # Xs`) is its OWN structural marker — no `collected`/platform/rule
        # needed. Before the fix this real captured output counted (0, False).
        self.assertEqual(runsignal.count(PYTEST_Q_ONLY_PASS, ("pytest",)), (1, True))

    def test_q_mode_failed_is_counted_and_not_collected(self):
        # `1 failed, 2 passed in 0.05s`, no rule line — the new marker's fail
        # path must still veto a genuinely red `-q` run.
        count, collected = runsignal.count(PYTEST_Q_ONLY_FAILED, ("pytest",))
        self.assertEqual(count, 2)
        self.assertFalse(collected)

    def test_q_mode_summary_without_timing_suffix_stays_unstructured(self):
        # Anti-spoofing (blueprint §0): a bare `N passed` with no ` in <secs>s`
        # timing suffix must NOT be treated as pytest's own structural marker,
        # proving the fix does not weaken the existing spoofing defense.
        self.assertEqual(
            runsignal.count(PYTEST_Q_NO_TIMING_SUFFIX, ("pytest",)), (0, False)
        )

    def test_q_mode_no_tests_ran_stays_unverified(self):
        # A pure `-q` run collecting nothing degrades to UNVERIFIED (0, False)
        # both before and after the fix — never a fabricated pass.
        self.assertEqual(runsignal.count(PYTEST_Q_NO_TESTS_RAN, ("pytest",)), (0, False))

    def test_multi_q_summary_first_run_failed_vetoes(self):
        # Regression guard for the NEW marker (mirrors
        # test_multi_rule_first_run_failed_vetoes for decorated rules): a
        # `pytest -q unit; pytest -q integration` capture whose FIRST
        # undecorated tally line FAILED and whose LAST PASSED must NOT report
        # GREEN — fail is OR-ed across every undecorated tally line.
        self.assertEqual(
            runsignal.count(PYTEST_TWO_Q_SUMMARIES_FIRST_FAILED, ("pytest",)),
            (3, False),
        )

    def test_q_no_tests_ran_then_later_pass_still_vetoes(self):
        # A first `-q` invocation collecting NOTHING followed by a second that
        # passes must NOT report green — "no tests ran" is a forced-fail
        # signal per invocation, OR-ed the same way a failed line is.
        count, collected = runsignal.count(
            PYTEST_Q_NO_TESTS_THEN_PASSED, ("pytest",)
        )
        self.assertFalse(collected)

    def test_cross_line_fabricated_pass_stays_unverified(self):
        # Adversarial-review regression (the fabricated-pass finding): the -q
        # marker opening the gate must not decouple from WHICH line the passed
        # count is read from. Before the fix this returned (5, True) — a
        # fabricated pass from a wholly unrelated pair of lines, neither of
        # which is pytest's own summary.
        self.assertEqual(
            runsignal.count(PYTEST_CROSS_LINE_FABRICATED_PASS, ("pytest",)),
            (0, False),
        )
        self.assertEqual(
            runsignal.count(PYTEST_CROSS_LINE_FABRICATED_PASS_2, ("pytest",)),
            (0, False),
        )
        self.assertEqual(
            runsignal.count(PYTEST_CROSS_LINE_FABRICATED_PASS_3, ("pytest",)),
            (0, False),
        )

    def test_collected_or_platform_only_gate_fails_closed(self):
        # Round-3 adversarial-review regression: when the gate is opened
        # SOLELY by `collected N items` and/or the platform header — with
        # NEITHER a rule line NOR a q-summary line present anywhere in the
        # output — extraction must NOT fall through to a generic
        # whole-output token scan. Before the round-3 fix both of these
        # returned a fabricated (5, True) / (7, True).
        self.assertEqual(
            runsignal.count(PYTEST_COLLECTED_ONLY_FABRICATED_PASS, ("pytest",)),
            (0, False),
        )
        self.assertEqual(
            runsignal.count(PYTEST_PLATFORM_ONLY_FABRICATED_PASS, ("pytest",)),
            (0, False),
        )


class TestPytestQDurationSuffix(unittest.TestCase):
    """#66: pytest's ``-q`` tally gains `` (h:mm:ss)`` once a session lasts 60 s.

    pytest formats the timing as ``in 68.10s (0:01:08)`` when the session is a
    minute or longer (``str(timedelta)``, so hours are NOT zero-padded and grow
    without bound). Before the fix the ``-q`` marker's ``fullmatch`` ended at
    ``s``, so every suite slower than a minute lost its only structural marker:
    an exit-0 run reported ``test_count=0`` and degraded to a RED floor.

    Every expected value below is a literal taken from pytest's own report
    format, never recomputed from the grammar under test.
    """

    def _count(self, line):
        return runsignal.count(line, ("pytest",))

    def test_sub_minute_summary_still_counts(self):
        # Control: the form that always worked must keep working.
        self.assertEqual(self._count("35 passed in 59.99s"), (35, True))

    def test_exactly_one_minute_summary_counts(self):
        self.assertEqual(self._count("35 passed in 60.00s (0:01:00)"), (35, True))

    def test_multi_hour_summary_counts(self):
        # Hours are `\d+`: one digit here, unpadded, exactly as timedelta prints.
        self.assertEqual(self._count("35 passed in 3723.45s (1:02:03)"), (35, True))

    def test_double_digit_hours_count(self):
        self.assertEqual(self._count("35 passed in 36000.00s (10:00:00)"), (35, True))

    def test_suffix_after_progress_line_counts(self):
        # The shape a real `pytest -q` capture has: progress dots, then the tally.
        self.assertEqual(
            self._count(".......\n7 passed in 75.20s (0:01:15)\n"), (7, True)
        )

    def test_trailing_whitespace_after_suffix_is_tolerated(self):
        # The marker matches `line.rstrip()`, as for the sub-minute form.
        self.assertEqual(self._count("35 passed in 68.10s (0:01:08)  \r"), (35, True))

    def test_failed_summary_with_suffix_matches_its_sub_minute_form(self):
        # A RED run must stay red at any duration: same (passed, collected) as
        # the identical tally under a minute — the failure is SEEN, not skipped.
        slow = self._count("1 failed, 34 passed in 68.10s (0:01:08)")
        self.assertEqual(slow, self._count("1 failed, 34 passed in 8.10s"))
        self.assertEqual(slow, (34, False))

    def test_no_tests_ran_with_suffix_matches_its_sub_minute_form(self):
        slow = self._count("no tests ran in 61.00s (0:01:01)")
        self.assertEqual(slow, self._count("no tests ran in 1.00s"))
        self.assertEqual(slow, (0, False))

    def test_slow_red_first_invocation_vetoes_later_green_one(self):
        # Fail-closed across invocations: before the fix the slow FAILED tally
        # was invisible, so the later green line alone yielded (3, True) — a
        # fabricated pass on a multi-invocation recipe whose first run failed.
        self.assertEqual(
            self._count("1 failed, 3 passed in 61.00s (0:01:01)\n3 passed in 0.10s"),
            (3, False),
        )

    def test_suffix_without_timing_is_not_a_marker(self):
        # Anti-spoofing: the `in <secs>s` timing stays load-bearing; the
        # duration suffix alone is not pytest's signature.
        self.assertEqual(self._count("35 passed (0:01:08)"), (0, False))

    def test_text_after_suffix_is_not_a_marker(self):
        # The suffix is anchored: fullmatch still has to reach the line's end.
        self.assertEqual(
            self._count("35 passed in 68.10s (0:01:08) trailing"), (0, False)
        )

    def test_malformed_suffixes_are_not_markers(self):
        # Minutes and seconds are exactly two digits; one space, no other
        # separator; the parenthesised form is required in full.
        for line in (
            "35 passed in 68.10s (0:1:08)",
            "35 passed in 68.10s (0:01:8)",
            "35 passed in 68.10s (0:01)",
            "35 passed in 68.10s (:01:08)",
            "35 passed in 68.10s  (0:01:08)",
            "35 passed in 68.10s(0:01:08)",
            "35 passed in 68.10s (0:01:08",
            "35 passed in 68.10s (0:01:08)(0:01:08)",
            "35 passed in 68.10s (0:01:08) (0:01:08)",
        ):
            with self.subTest(line=line):
                self.assertEqual(self._count(line), (0, False))

    def test_day_form_stays_unmatched(self):
        # timedelta's `1 day, 0:00:00` form is far beyond runcheck's 1500 s
        # budget, so a capture carrying it cannot come from a run the floor let
        # finish; it stays unrecognised (fail closed), as documented.
        self.assertEqual(
            self._count("35 passed in 86400.00s (1 day, 0:00:00)"), (0, False)
        )


class TestUnittest(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(runsignal.count(UNITTEST_OK, ("unittest",)), (7, True))

    def test_failed_is_not_collected(self):
        count, collected = runsignal.count(UNITTEST_FAILED, ("unittest",))
        self.assertFalse(collected)

    def test_empty_suite(self):
        self.assertEqual(runsignal.count(UNITTEST_EMPTY, ("unittest",)), (0, False))


class TestGo(unittest.TestCase):
    def test_json_three_pass_events(self):
        self.assertEqual(runsignal.count(GO_JSON_3_PASS, ("go test",)), (3, True))

    def test_json_zero_test_events(self):
        self.assertEqual(runsignal.count(GO_JSON_0_TESTS, ("go test",)), (0, False))

    def test_json_two_pass_one_fail(self):
        count, collected = runsignal.count(GO_JSON_2P_1F, ("go test",))
        self.assertEqual(count, 2)
        self.assertFalse(collected)

    def test_plain_verbose_fallback(self):
        self.assertEqual(runsignal.count(GO_PLAIN_V, ("go test",)), (2, True))

    def test_json_package_level_fail_vetoes(self):
        # C1: ex/a passes, ex/b is a package-level `fail` (build failure, no `Test`).
        count, collected = runsignal.count(GO_JSON_MIXED_PKG_FAIL, ("go test",))
        self.assertEqual(count, 1)
        self.assertFalse(collected)

    def test_plain_build_failed_fallback_vetoes(self):
        # C1: a bare `FAIL … [build failed]` (no `--- FAIL:`) counts as a fail.
        _, collected = runsignal.count(GO_PLAIN_BUILD_FAILED, ("go test",))
        self.assertFalse(collected)

    def test_plain_ok_pkg_lines_count_as_passes(self):
        # COR-2: plain `go test ./...` (no -v/-json) prints only `ok <pkg>` per
        # green package; those must count so a green Go repo is not UNVERIFIED.
        self.assertEqual(runsignal.count(GO_PLAIN_OK_PKGS, ("go test",)), (2, True))

    def test_plain_ok_pkg_with_build_fail_vetoes(self):
        # COR-2: an `ok` package beside a `FAIL … [build failed]` stays RED.
        count, collected = runsignal.count(GO_PLAIN_OK_PLUS_BUILD_FAIL, ("go test",))
        self.assertEqual(count, 1)
        self.assertFalse(collected)

    def test_deeply_nested_json_line_does_not_crash(self):
        # SEC: a recursion-bomb JSON line must be swallowed (RecursionError is not
        # a ValueError) so the lens degrades to UNVERIFIED instead of crashing.
        self.assertEqual(
            runsignal.count(GO_JSON_RECURSION_BOMB + "\n", ("go test",)), (0, False)
        )

    def test_json_pass_plus_raw_build_fail_vetoes(self):
        # LOW: old Go (<1.20) — foo emits a json pass event while a build-failed
        # package prints ONLY a raw `FAIL\tbar [build failed]` line (no json fail
        # event). The plain-text FAIL check now runs UNCONDITIONALLY (not gated on
        # `not saw_event`), so it vetoes instead of fabricating a green run.
        count, collected = runsignal.count(GO_JSON_PLUS_RAW_BUILD_FAIL, ("go test",))
        self.assertEqual(count, 1)
        self.assertFalse(collected)

    def test_modern_json_build_fail_not_double_counted(self):
        # The `^FAIL` anchor matches only a raw TOP-LEVEL FAIL line; modern go's
        # `FAIL\tbar` lives inside a json `"Output"` string (line starts with `{`)
        # beside a package-level fail event. count stays the single foo pass and
        # the run is vetoed — no double-count from the unconditional plain check.
        count, collected = runsignal.count(GO_JSON_MODERN_BUILD_FAIL, ("go test",))
        self.assertEqual(count, 1)
        self.assertFalse(collected)


class TestCargo(unittest.TestCase):
    def test_two_crate_sum_empty_last(self):
        self.assertEqual(runsignal.count(CARGO_TWO_CRATE, ("cargo test",)), (5, True))

    def test_failed_crate(self):
        count, collected = runsignal.count(CARGO_FAILED, ("cargo test",))
        self.assertFalse(collected)

    def test_compile_error_crate_vetoes(self):
        # C1: a passing crate beside a crate that fails to COMPILE → NOT collected.
        count, collected = runsignal.count(CARGO_COMPILE_ERROR, ("cargo test",))
        self.assertEqual(count, 5)
        self.assertFalse(collected)

    def test_harness_abort_vetoes(self):
        # C1: `error: test failed` with no `test result:` line for the aborted crate.
        _, collected = runsignal.count(CARGO_HARNESS_ABORT, ("cargo test",))
        self.assertFalse(collected)


class TestJest(unittest.TestCase):
    def test_failed_suite_masks_zero_failed_tests(self):
        count, collected = runsignal.count(JEST_SUITE_FAILED, ("jest",))
        self.assertEqual(count, 5)
        self.assertFalse(collected)

    def test_clean_pass(self):
        self.assertEqual(runsignal.count(JEST_CLEAN, ("jest",)), (5, True))


class TestMochaRspecPhpunit(unittest.TestCase):
    def test_mocha_pass(self):
        self.assertEqual(runsignal.count(MOCHA_PASS, ("mocha",)), (5, True))

    def test_mocha_fail(self):
        _, collected = runsignal.count(MOCHA_FAIL, ("mocha",))
        self.assertFalse(collected)

    def test_rspec_pass(self):
        self.assertEqual(runsignal.count(RSPEC_PASS, ("rspec",)), (5, True))

    def test_rspec_fail(self):
        count, collected = runsignal.count(RSPEC_FAIL, ("rspec",))
        self.assertEqual(count, 3)
        self.assertFalse(collected)

    def test_rspec_error_outside_examples_is_not_a_pass(self):
        # `3 examples, 0 failures, 1 error occurred outside of examples` — the
        # load error is the SOLE fail signal; must NOT fabricate a pass.
        _, collected = runsignal.count(RSPEC_ERR_OUTSIDE, ("rspec",))
        self.assertFalse(collected)

    def test_rspec_pending_stays_collected(self):
        # `5 examples, 0 failures, 2 pending` — pending is not a failure.
        self.assertEqual(runsignal.count(RSPEC_PENDING, ("rspec",)), (5, True))

    def test_phpunit_ok(self):
        self.assertEqual(runsignal.count(PHPUNIT_OK, ("phpunit",)), (5, True))

    def test_phpunit_fail(self):
        _, collected = runsignal.count(PHPUNIT_FAIL, ("phpunit",))
        self.assertFalse(collected)


class TestPolyglotFold(unittest.TestCase):
    def test_pytest_pass_go_fail_is_and_not_or(self):
        # AND over tags: a red go event vetoes the green pytest → NOT collected.
        _, collected = runsignal.count(POLYGLOT_PYTEST_GO_FAIL, ("pytest", "go test"))
        self.assertFalse(collected)

    def test_pytest_pass_go_pass_sums(self):
        count, collected = runsignal.count(POLYGLOT_PYTEST_GO_PASS, ("pytest", "go test"))
        self.assertEqual(count, 8)  # 5 pytest + 3 go
        self.assertTrue(collected)


class TestVitest(unittest.TestCase):
    """RC-1: the `vitest` resolver tag now has a matching PASS-only counter."""

    def test_pass(self):
        self.assertEqual(runsignal.count(VITEST_PASS, ("vitest",)), (5, True))

    def test_failed_test_is_not_collected(self):
        count, collected = runsignal.count(VITEST_FAIL, ("vitest",))
        self.assertEqual(count, 4)
        self.assertFalse(collected)

    def test_failed_test_file_masks_zero_failed_tests(self):
        # `Test Files  1 failed` is the sole fail signal (Tests line reads 0).
        _, collected = runsignal.count(VITEST_FILE_FAILED, ("vitest",))
        self.assertFalse(collected)

    def test_jest_summary_is_not_read_as_vitest(self):
        # jest's `Tests:` colon form must NOT satisfy vitest's space-only marker.
        self.assertEqual(runsignal.count(JEST_CLEAN, ("vitest",)), (0, False))


class TestResolverCounterParity(unittest.TestCase):
    """RC-1: resolver tags and runsignal counters are kept in STRICT 1:1."""

    def test_every_resolvable_tag_has_a_counter_and_vice_versa(self):
        resolver_tags = {tag for _pat, tag in langfloor._DIRECT_TAG_PATTERNS}
        self.assertEqual(resolver_tags, set(runsignal._COUNTERS))


class TestSharedTallyExtractors(unittest.TestCase):
    """CQ-1: the duplicate `(\\d+) passed`/`(\\d+) failed` compiles are collapsed."""

    def test_single_source_constants_exist_and_duplicates_are_gone(self):
        self.assertTrue(hasattr(runsignal, "_PASSED_RE"))
        self.assertTrue(hasattr(runsignal, "_FAILED_RE"))
        # The former duplicate names must not reappear.
        self.assertFalse(hasattr(runsignal, "_PY_PASSED_RE"))
        self.assertFalse(hasattr(runsignal, "_PY_FAILED_RE"))
        self.assertFalse(hasattr(runsignal, "_PASSED_NUM_RE"))
        self.assertFalse(hasattr(runsignal, "_FAILED_NUM_RE"))


class TestReDoSHardening(unittest.TestCase):
    """SEC-1/SEC-2: hostile runner output must parse in linear time, not hang.

    An untrusted repo's test can print an adversarial line to stdout that a
    backtracking regex scans in seconds — a DoS inside the verify timeout. The
    per-line linear recognizers must dispatch these in well under 0.5s.
    """

    _BUDGET_S = 0.5

    def test_pytest_rule_redos_line_is_linear(self):
        # `'='*3000 + 'x'`: the old `^=+.*=+\s*$` backtracks catastrophically.
        hostile = "collected 1 items\n" + ("=" * 3000 + "x")
        start = time.perf_counter()
        result = runsignal.count(hostile, ("pytest",))
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, self._BUDGET_S, f"pytest ReDoS: {elapsed:.3f}s")
        # The line is NOT a `=+…=+` rule (ends in `x`) → not a fabricated pass.
        self.assertEqual(result, (0, False))

    def test_cargo_result_redos_line_is_linear(self):
        # `'test result: ' + '1 passed '*10000` (no `failed`): the old two lazy
        # `[^\n]*?` scanners backtrack quadratically hunting a `failed` that
        # never comes.
        hostile = "test result: " + "1 passed " * 10000
        start = time.perf_counter()
        runsignal.count(hostile, ("cargo test",))
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, self._BUDGET_S, f"cargo ReDoS: {elapsed:.3f}s")

    def test_pytest_platform_redos_line_is_linear(self):
        # `'platform '*30000` (NO `-- Python`): the old un-anchored
        # `platform .* -- Python` restarts the greedy `.*` from EVERY `platform `
        # occurrence → O(n^2). The `^`-anchored MULTILINE form has ONE start
        # position (column 0) on this single crafted line → linear.
        hostile = "platform " * 30000
        start = time.perf_counter()
        result = runsignal.count(hostile, ("pytest",))
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, self._BUDGET_S, f"pytest platform ReDoS: {elapsed:.3f}s")
        # No `-- Python` and no other structural marker → not a fabricated pass.
        self.assertEqual(result, (0, False))

    def test_real_platform_header_still_structural(self):
        # The `^`-anchor must not break the genuine pytest header (which sits at
        # column 0) — it is the sole structural marker for this capture.
        self.assertEqual(
            runsignal.count(PYTEST_PLATFORM_HEADER, ("pytest",)), (5, True)
        )

    def test_pytest_q_summary_direct_redos_probe_is_linear(self):
        # Exercises the NEW `-q` marker regex directly (bypassing count()'s
        # global `_bound_untrusted` cap) at the WORST-CASE line length it could
        # ever see in production (`_MAX_LINE`), with the required timing
        # suffix withheld so a full match-failure search is forced to the very
        # end of the line. No repeated group can re-partition the same span
        # two different ways (each `(?:, \d+ [a-z]+)*` iteration is anchored
        # by a literal `", "`), so failure must resolve in linear time even at
        # this length.
        hostile = ("1 a, " * (runsignal._MAX_LINE // 5 + 1))[: runsignal._MAX_LINE]
        start = time.perf_counter()
        result = runsignal._is_pytest_q_summary_line(hostile)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, self._BUDGET_S, f"pytest -q direct ReDoS: {elapsed:.3f}s")
        self.assertFalse(result)

    def test_pytest_q_duration_suffix_redos_probes_are_linear(self):
        # #66 added an optional `` (\d+:\d{2}:\d{2})`` tail. Each probe is a
        # `_MAX_LINE`-long line that drives the matcher deep into that tail and
        # then withholds what it needs, forcing a full failure search: a
        # 8 KB hour field with no `:`, a long tally body whose suffix never
        # closes, and an over-long timing number before an unclosed suffix.
        # The tail has no nested repetition and opens on a literal `" ("`, so
        # each must still resolve in linear time.
        cap = runsignal._MAX_LINE
        # Whole `1 a, ` units only: a body cut mid-unit (`... 1 a, 1`) breaks the
        # tally a few characters in, so the matcher never reaches the suffix the
        # probe exists to exercise. The positive control below proves it does.
        unit = "1 a, "
        body = unit * ((cap - 40) // len(unit))
        closed = body + "1 a in 61.00s (0:01:01)"
        self.assertLessEqual(len(closed), cap)
        self.assertTrue(runsignal._is_pytest_q_summary_line(closed),
                        "positive control: probe 2's body + a CLOSED suffix must match, "
                        "or the probe never reaches the suffix")
        hostiles = (
            ("1 passed in 60.00s (" + "9" * cap)[:cap],
            closed[:-1],                              # the same line, suffix unclosed
            ("1 passed in " + "9" * cap)[: cap - 20] + "s (0:01:0",
        )
        for hostile in hostiles:
            with self.subTest(head=hostile[:24]):
                # Never longer than count() would ever hand the matcher.
                self.assertLessEqual(len(hostile), cap)
                start = time.perf_counter()
                result = runsignal._is_pytest_q_summary_line(hostile)
                elapsed = time.perf_counter() - start
                self.assertLess(elapsed, self._BUDGET_S,
                                f"pytest -q suffix ReDoS: {elapsed:.3f}s")
                self.assertFalse(result)


class TestUniversalUntrustedBound(unittest.TestCase):
    """Whole-class ReDoS floor: ``_bound_untrusted`` caps every untrusted line.

    Individual per-regex ReDoS bugs were fixed one by one; this single input
    normalizer at the top of ``count`` closes the class so a future/overlooked
    regex cannot hang the harness on a pathological line — while remaining a
    strict no-op for every real (short) capture.
    """

    _BUDGET_S = 0.5

    def test_bound_truncates_long_line_keeps_short_intact(self):
        # A `'x'*100000` line is truncated to `_MAX_LINE`; the short lines around
        # it pass through byte-for-byte.
        bounded = runsignal._bound_untrusted("ok\n" + "x" * 100000 + "\ntail")
        lines = bounded.split("\n")
        self.assertEqual(lines[0], "ok")
        self.assertEqual(len(lines[1]), runsignal._MAX_LINE)
        self.assertEqual(lines[1], "x" * runsignal._MAX_LINE)
        self.assertEqual(lines[2], "tail")

    def test_bound_is_noop_for_normal_output(self):
        # THE guarantee: the normalizer must not alter any genuine capture, so
        # counting results are unchanged. Every result-bearing fixture is short.
        for fixture in (
            PYTEST_COLLECTED, PYTEST_ERRORS_MASKED, GO_JSON_3_PASS, GO_PLAIN_V,
            CARGO_TWO_CRATE, JEST_CLEAN, VITEST_PASS, MOCHA_PASS, RSPEC_PASS,
            PHPUNIT_OK, POLYGLOT_PYTEST_GO_PASS,
        ):
            self.assertEqual(runsignal._bound_untrusted(fixture), fixture)

    def test_five_mb_middle_blob_keeps_tail_summary_and_is_fast(self):
        # A 5MB blob wedged BETWEEN the collection marker and the summary. The
        # per-line cap shrinks the blob to `_MAX_LINE`, so the pytest summary
        # ('5 passed') survives and the count is unchanged — fast, not a hang.
        hostile = "collected 5 items\n" + "A" * 5_000_000 + "\n5 passed in 0.1s"
        start = time.perf_counter()
        result = runsignal.count(hostile, ("pytest",))
        elapsed = time.perf_counter() - start
        self.assertEqual(result, (5, True))
        self.assertLess(elapsed, self._BUDGET_S, f"5MB blob: {elapsed:.3f}s")

    def test_crafted_pathological_line_through_count_is_linear(self):
        # A 1MB single line of a ReDoS-classic shape (`(=+ )+`-bait) fed through
        # the full count() path. The normalizer caps it to `_MAX_LINE` before any
        # regex runs, so even an overlooked backtracking pattern sees <=8192
        # chars. Must return fast and safe (never a fabricated pass).
        hostile = "= " * 500_000
        start = time.perf_counter()
        result = runsignal.count(hostile, ("pytest",))
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, self._BUDGET_S, f"universal ReDoS: {elapsed:.3f}s")
        self.assertEqual(result, (0, False))

    def test_total_size_cap_is_tail_preserving(self):
        # A flood of many short lines summing >`_MAX_OUTPUT`: the total cap keeps
        # the LAST `_MAX_OUTPUT` chars, so the trailing summary survives.
        flood = ("noise\n" * 400_000) + "===== 5 passed in 0.1s ====="
        self.assertGreater(len(flood), runsignal._MAX_OUTPUT)
        bounded = runsignal._bound_untrusted(flood)
        self.assertLessEqual(len(bounded), runsignal._MAX_OUTPUT)
        self.assertTrue(bounded.endswith("===== 5 passed in 0.1s ====="))
        self.assertEqual(runsignal.count(flood, ("pytest",)), (5, True))


class TestDegradeToUnverified(unittest.TestCase):
    def test_empty_tags(self):
        self.assertEqual(runsignal.count("anything", ()), (0, False))

    def test_empty_output(self):
        self.assertEqual(runsignal.count("", ("pytest",)), (0, False))

    def test_unknown_tag(self):
        self.assertEqual(runsignal.count(PYTEST_COLLECTED, ("gradle",)), (0, False))


if __name__ == "__main__":
    unittest.main()
