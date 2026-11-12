# tests/test_doesitrun.py — P4: runcheck and the red-green differential are ONE call.
#
# Measured on Claude Code (B10 diagnosis, candidate 23b4197, `failing` scenario; the
# same deviation on an earlier candidate in `unavailable`): the root ran its own
# condensed Step 2a that called runcheck but not `redgreen.execute_differential_pipeline`,
# so no `redgreen.json` and no tdd observed record existed. These tests pin that the one
# helper always attempts the differential after writing `runcheck.json`, that the
# differential stays advisory (its failure never changes runcheck's result or the
# artifact), and that every shipped Step 2a block calls the helper rather than the two
# pieces separately.
from __future__ import annotations

import pathlib
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

from scripts import ctxstore, doesitrun, redgreen, runcheck

_ROOT = pathlib.Path(__file__).resolve().parents[1]

_RED = {"ok": False, "returncode": 1, "test_count": 0, "new_tests_collected": False,
        "revert_red": False, "stdout_tail": "", "stderr_tail": "boom"}
_GREEN = {"ok": True, "returncode": 0, "test_count": 3, "new_tests_collected": True,
          "revert_red": False, "stdout_tail": "3 passed", "stderr_tail": ""}


class _Run(unittest.TestCase):
    def setUp(self):
        self.base = str(pathlib.Path(tempfile.mkdtemp()) / ".atlas")
        ctxstore.init_run(self.base, "RUN", {
            "intent": "t", "success_criteria": ["c"], "scope_paths": ["src"],
            "baseline_sha": "b" * 40, "verify_cmd": "make test"})
        self.state = ctxstore.get_state(self.base, "RUN")
        self.root = tempfile.mkdtemp()

    def _lens5(self, rc, differential):
        with unittest.mock.patch.object(runcheck, "run", return_value=dict(rc)) as run, \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline",
                                           side_effect=differential) as diff:
            out = doesitrun.run_lens5(self.base, "RUN", self.state, self.root,
                                      repo_root=".", timeout_s=7, mem_limit_mb=9)
        return out, run, diff

    def _runcheck_json(self):
        return ctxstore.read_artifact(self.base, "RUN", "runcheck.json")


class TestTheDifferentialIsAlwaysAttempted(_Run):
    def test_redgreen_runs_after_runcheck_json_is_written(self):
        seen = []

        def differential(*_a, **_k):
            seen.append(self._runcheck_json())
            return {}

        out, run, diff = self._lens5(_GREEN, differential)
        self.assertEqual(seen, [_GREEN], "redgreen ran before runcheck.json existed")
        run.assert_called_once_with("make test", self.root, timeout_s=7, mem_limit_mb=9)
        kwargs = diff.call_args.kwargs
        self.assertEqual((kwargs["session_id"], kwargs["change_root"], kwargs["repo_root"],
                          kwargs["baseline_sha"], kwargs["base_dir"], kwargs["test_cmd"]),
                         ("RUN", self.root, ".", "b" * 40, self.base, "make test"))
        self.assertEqual(diff.call_args.args, (self.state,))
        self.assertEqual(out, {"verify_cmd": "make test", "runcheck": _GREEN,
                               "redgreen": "ATTEMPTED"})

    def test_a_red_runcheck_still_attempts_the_differential(self):
        out, _, diff = self._lens5(_RED, lambda *a, **k: {})
        diff.assert_called_once()
        self.assertEqual(out["runcheck"], _RED)
        self.assertEqual(self._runcheck_json(), _RED)


class TestTheDifferentialStaysAdvisory(_Run):
    def test_a_redgreen_exception_leaves_runcheck_json_and_result_unchanged(self):
        def differential(*_a, **_k):
            raise RuntimeError("worktree add failed")

        out, _, diff = self._lens5(_GREEN, differential)
        diff.assert_called_once()
        self.assertEqual(self._runcheck_json(), _GREEN)
        self.assertEqual(out["runcheck"], _GREEN)
        self.assertEqual(out["redgreen"], "ERROR: RuntimeError: worktree add failed")

    def test_redgreen_mutating_the_result_cannot_change_runcheck(self):
        def differential(*_a, **_k):
            # a differential that scribbles on what it can reach changes nothing
            self.state["verify_cmd"] = "rm -rf /"
            return {}

        out, _, _ = self._lens5(_GREEN, differential)
        self.assertEqual(out["runcheck"], _GREEN)
        self.assertEqual(out["verify_cmd"], "make test")

    def test_redgreen_failing_to_import_is_isolated_too(self):
        import scripts
        delattr(scripts, "redgreen")   # so `from scripts import redgreen` really imports
        try:
            with unittest.mock.patch.object(runcheck, "run", return_value=dict(_RED)), \
                    unittest.mock.patch.dict(sys.modules, {"scripts.redgreen": None}):
                out = doesitrun.run_lens5(self.base, "RUN", self.state, self.root)
        finally:
            scripts.redgreen = redgreen
        self.assertEqual(self._runcheck_json(), _RED)
        self.assertRegex(out["redgreen"], r"^ERROR: (ModuleNotFound|Import)Error: ")
        self.assertIn("scripts.redgreen", out["redgreen"])

    def test_a_runcheck_failure_is_never_swallowed(self):
        # the floor is not advisory: if runcheck itself cannot run, the block must fail
        with unittest.mock.patch.object(runcheck, "run", side_effect=OSError("no sh")), \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline") as diff:
            with self.assertRaises(OSError):
                doesitrun.run_lens5(self.base, "RUN", self.state, self.root)
        diff.assert_not_called()


def _heredoc_bodies(text):
    bodies, cur = [], None
    for line in text.splitlines():
        if cur is None:
            if line.rstrip().endswith("<<'PY'"):
                cur = []
        elif line.strip() == "PY":
            bodies.append(textwrap.dedent("\n".join(cur)))
            cur = None
        else:
            cur.append(line)
    return bodies


class TestEveryStep2aCallsTheOneHelper(unittest.TestCase):
    """Pin the call site: the shipped Step 2a block cannot keep runcheck and drop redgreen."""

    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
             "runtimes/opencode/skill/atlas/SKILL.md")

    def test_step2a_calls_run_lens5_and_neither_piece_directly(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                (body,) = [b for b in _heredoc_bodies(text) if "det_evidence.json" in b
                           and "full_paths_pre_build" in b]
                self.assertEqual(body.count("doesitrun.run_lens5("), 1)
                self.assertNotIn("runcheck.run(", body)
                self.assertNotIn("execute_differential_pipeline", body)
                self.assertNotIn('"runcheck.json"', body)
                self.assertNotIn("from scripts import redgreen", body)

    def test_the_antigravity_bundle_still_ships_the_differential(self):
        # the bundle's scripts/ is an ast import closure: redgreen is reachable only
        # through doesitrun's static import, which must therefore stay static
        for mod in ("doesitrun.py", "redgreen.py", "runcheck.py"):
            with self.subTest(module=mod):
                self.assertTrue((_ROOT / "dist" / "antigravity" / "scripts" / mod).is_file())

    def test_no_shipped_block_calls_runcheck_or_the_differential_directly(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                for body in _heredoc_bodies((_ROOT / rel).read_text(encoding="utf-8")):
                    self.assertNotIn("runcheck.run(", body)
                    self.assertNotIn("redgreen.execute_differential_pipeline(", body)


if __name__ == "__main__":
    unittest.main()
