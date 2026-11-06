"""Tests for scripts/headless_gate.py — A4 (#32), the headless stop rule.

A headless run has no human to ask. It may continue on a recorded assumption only
when the open question cannot change the outcome (naming, style, an equivalent
implementation, test placement). When the question concerns SCOPE, ACCEPTANCE
behaviour, a required PERMISSION, or the change has no verification command, the run
stops at CLARIFY with ``awaiting_input`` and a questions artifact, before any worktree
exists, and resumes the same run once answers are supplied.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

from scripts import ctxstore, headless_gate, resume

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _packet(**kw):
    p = {"intent": "add is_even", "success_criteria": ["is_even(2) is True"],
         "scope_paths": ["numbers.py"], "verify_cmd": "python3 -m unittest", "baseline_sha": ""}
    p.update(kw)
    return p


class TestEvaluate(unittest.TestCase):
    def test_a_clear_task_proceeds_with_no_questions(self):
        d = headless_gate.evaluate(_packet(), [])
        self.assertEqual(d, {"decision": "proceed", "questions": [], "assumptions": []})

    def test_scope_acceptance_and_permission_ambiguity_each_stop(self):
        for cat in ("scope", "acceptance", "permission"):
            with self.subTest(category=cat):
                d = headless_gate.evaluate(_packet(), [{"id": "q1", "category": cat,
                                                       "question": "which?", "recommendation": "x"}])
                self.assertEqual(d["decision"], "stop")
                self.assertEqual([q["id"] for q in d["questions"]], ["q1"])

    def test_outcome_neutral_ambiguity_proceeds_with_recorded_assumptions(self):
        for cat in ("naming", "style", "implementation", "test-placement"):
            with self.subTest(category=cat):
                d = headless_gate.evaluate(_packet(), [{"id": "a1", "category": cat,
                                                       "question": "name?", "recommendation": "is_even"}])
                self.assertEqual(d["decision"], "proceed")
                self.assertEqual(d["assumptions"],
                                 [{"id": "a1", "category": cat, "question": "name?", "assumed": "is_even"}])

    def test_a_code_change_without_verify_cmd_stops(self):
        d = headless_gate.evaluate(_packet(verify_cmd=""), [])
        self.assertEqual(d["decision"], "stop")
        self.assertEqual(d["questions"][0]["category"], "verification")

    def test_empty_scope_or_criteria_are_mechanical_stops(self):
        self.assertEqual(headless_gate.evaluate(_packet(scope_paths=[]), [])["questions"][0]["category"], "scope")
        self.assertEqual(headless_gate.evaluate(_packet(success_criteria=[]), [])["questions"][0]["category"],
                         "acceptance")

    def test_an_unknown_category_is_treated_as_blocking(self):
        d = headless_gate.evaluate(_packet(), [{"id": "q", "category": "mystery", "question": "?"}])
        self.assertEqual(d["decision"], "stop")

    def test_malformed_ambiguities_are_refused(self):
        with self.assertRaises(ValueError):
            headless_gate.evaluate(_packet(), [{"category": "scope"}])
        with self.assertRaises(ValueError):
            headless_gate.evaluate(_packet(), [{"id": "a", "category": "scope", "question": "?"},
                                               {"id": "a", "category": "style", "question": "?"}])


class _Run(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = pathlib.Path(self._tmp.name) / "target"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "numbers.py").write_text("x = 1\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-qm", "init"], check=True)
        self.base = str(self.repo / ".atlas")
        self.run_id = ctxstore.start_run(self.base, "s", _packet())
        for st in ("INIT", "INTENT_CAPTURED"):
            ctxstore.advance(self.base, "s", st)

    def _tree(self):
        return subprocess.run(["git", "-C", str(self.repo), "status", "--porcelain", "--", ".",
                               ":!.atlas"], capture_output=True, text=True).stdout


class TestStopAndResume(_Run):
    def test_stop_records_awaiting_input_and_questions_without_a_worktree(self):
        d = headless_gate.evaluate(_packet(), [{"id": "q1", "category": "scope",
                                                "question": "which module?", "recommendation": "numbers.py"}])
        headless_gate.stop(self.base, "s", d)
        st = ctxstore.get_state(self.base, "s")
        self.assertEqual((st["current_state"], st["clarify_status"]), ("CLARIFY", "awaiting_input"))
        q = ctxstore.read_artifact(self.base, "s", "questions.json")
        self.assertEqual([x["id"] for x in q["questions"]], ["q1"])
        self.assertFalse((pathlib.Path(self.base) / self.run_id / "worktree").exists())
        self.assertEqual(self._tree(), "")
        self.assertEqual(headless_gate.status(self.base, "s"), "awaiting_input")

    def test_stopping_a_proceed_decision_is_refused(self):
        with self.assertRaises(ValueError):
            headless_gate.stop(self.base, "s", headless_gate.evaluate(_packet(), []))

    def test_answers_resume_the_same_run_without_reasking(self):
        d = headless_gate.evaluate(_packet(), [{"id": "q1", "category": "permission",
                                                "question": "network?", "recommendation": "no"}])
        headless_gate.stop(self.base, "s", d)
        plan = resume.plan_resume(resume.scan_runs(self.base), "s")
        self.assertEqual(plan["run_id"], self.run_id)
        headless_gate.answer(self.base, self.run_id, {"q1": "no network"})
        self.assertEqual(headless_gate.status(self.base, self.run_id), "answered")
        self.assertEqual(ctxstore.read_artifact(self.base, self.run_id, "answers.json"), {"q1": "no network"})
        self.assertEqual(ctxstore.get_state(self.base, self.run_id)["current_state"], "CLARIFY")
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id, {"q1": "again"})

    def test_incomplete_or_unknown_answers_are_refused(self):
        d = headless_gate.evaluate(_packet(), [{"id": "q1", "category": "scope", "question": "?"},
                                               {"id": "q2", "category": "acceptance", "question": "?"}])
        headless_gate.stop(self.base, "s", d)
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id, {"q1": "a"})
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id, {"q1": "a", "q2": "b", "zz": "c"})
        self.assertEqual(headless_gate.status(self.base, self.run_id), "awaiting_input")


class TestCli(_Run):
    def _main(self, argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = headless_gate.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_evaluate_and_stop_via_files(self):
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "amb.json").write_text(json.dumps([{"id": "q1", "category": "scope", "question": "?"}]))
        rc, out, _ = self._main(["check", self.base, "s", str(tmp / "amb.json")])
        self.assertEqual(rc, 3)
        self.assertEqual(json.loads(out)["decision"], "stop")
        self.assertEqual(headless_gate.status(self.base, "s"), "awaiting_input")

    def test_check_proceeds_and_lists_assumptions(self):
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "amb.json").write_text(json.dumps([{"id": "a", "category": "naming", "question": "?",
                                                   "recommendation": "n"}]))
        rc, out, _ = self._main(["check", self.base, "s", str(tmp / "amb.json")])
        self.assertEqual(rc, 0)
        self.assertEqual(ctxstore.get_state(self.base, "s")["current_state"], "INTENT_CAPTURED")
        self.assertEqual(ctxstore.read_artifact(self.base, "s", "assumptions.json")[0]["assumed"], "n")


class TestSkillsWireTheGate(unittest.TestCase):
    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
             "runtimes/opencode/skill/atlas/SKILL.md")

    def test_every_host_runs_the_gate_in_headless_clarify(self):
        for rel in self.HOSTS:
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("scripts.headless_gate check", text, rel)
            self.assertNotIn("output UNVERIFIED before TRIAGED", text, rel)

    def test_resume_folds_answers_on_every_host(self):
        for rel in ("skills/atlas-resume/SKILL.md", "runtimes/codex/skill/atlas-resume/SKILL.md",
                    "runtimes/opencode/skill/atlas-resume/SKILL.md"):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("awaiting_input", text, rel)

    def test_weave_applies_the_gate_before_any_child(self):
        for rel in ("skills/atlas-weave/SKILL.md", "runtimes/codex/skill/atlas-weave/SKILL.md",
                    "runtimes/opencode/skill/atlas-weave/SKILL.md"):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("scripts.headless_gate check", text, rel)


if __name__ == "__main__":
    unittest.main()
