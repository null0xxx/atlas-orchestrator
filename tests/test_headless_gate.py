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
from unittest import mock

from scripts import activation_contract, ctxstore, headless_gate, resume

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


class TestEmptyLoadBearing(unittest.TestCase):
    """#63: ONE emptiness rule for the three load-bearing fields. The gate's mechanical
    questions and the CLARIFY trigger's ``empty_or_missing`` are both built from it."""

    def test_a_complete_packet_has_no_empty_field(self):
        self.assertEqual(headless_gate.empty_load_bearing(_packet()), [])

    def test_each_empty_field_is_named_in_the_gates_own_order(self):
        self.assertEqual(headless_gate.LOAD_BEARING_FIELDS,
                         ("scope_paths", "success_criteria", "verify_cmd"))
        for field, empty in (("scope_paths", []), ("scope_paths", None), ("success_criteria", []),
                             ("verify_cmd", ""), ("verify_cmd", "  \t"), ("verify_cmd", None)):
            with self.subTest(field=field, empty=empty):
                self.assertEqual(headless_gate.empty_load_bearing(_packet(**{field: empty})), [field])
        self.assertEqual(
            headless_gate.empty_load_bearing(_packet(verify_cmd="", success_criteria=[], scope_paths=[])),
            list(headless_gate.LOAD_BEARING_FIELDS))

    def test_a_missing_field_is_empty_and_the_packet_is_never_mutated(self):
        packet = {"intent": "x"}
        self.assertEqual(headless_gate.empty_load_bearing(packet),
                         list(headless_gate.LOAD_BEARING_FIELDS))
        self.assertEqual(packet, {"intent": "x"})

    def test_evaluate_asks_exactly_about_the_fields_the_rule_names(self):
        """Killed by: ``evaluate`` keeping its own copy of the emptiness tests."""
        ids = {"scope_paths": "scope-paths", "success_criteria": "success-criteria",
               "verify_cmd": "verify-cmd"}
        for vc in ("python3 -m unittest", "", "   "):
            for sc in (["c"], []):
                for sp in (["a.py"], []):
                    packet = _packet(verify_cmd=vc, success_criteria=sc, scope_paths=sp)
                    with self.subTest(packet=packet):
                        asked = [q["id"] for q in headless_gate.evaluate(packet, [])["questions"]]
                        self.assertEqual(
                            asked, [ids[f] for f in headless_gate.empty_load_bearing(packet)])
        with mock.patch.object(headless_gate, "empty_load_bearing", return_value=["verify_cmd"]):
            d = headless_gate.evaluate(_packet(), [])  # a complete packet, but the rule says empty
        self.assertEqual([q["id"] for q in d["questions"]], ["verify-cmd"])

    def test_the_mechanical_questions_are_unchanged(self):
        d = headless_gate.evaluate(_packet(verify_cmd="", success_criteria=[], scope_paths=[]), [])
        self.assertEqual(d["questions"], [
            {"id": "scope-paths", "category": "scope",
             "question": "Which files or paths may this change touch?"},
            {"id": "success-criteria", "category": "acceptance",
             "question": "What observable behaviour must be true when this is done?"},
            {"id": "verify-cmd", "category": "verification",
             "question": "Which command verifies the change?"}])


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
    def test_stop_records_awaiting_input_and_questions(self):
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


class TestReviewRoundOneA4(_Run):
    def _stop(self, ambiguities, key="s"):
        d = headless_gate.evaluate(ctxstore.get_state(self.base, key), ambiguities)
        headless_gate.stop(self.base, key, d)
        return d

    def test_the_ledger_refuses_to_freeze_a_run_awaiting_input(self):
        self._stop([{"id": "q1", "category": "scope", "question": "?"}])
        with self.assertRaises(ValueError):
            ctxstore.advance(self.base, "s", "TRIAGED")
        headless_gate.answer(self.base, self.run_id, {"q1": "numbers.py"})
        ctxstore.advance(self.base, "s", "TRIAGED")

    def test_the_gate_never_reopens_a_finished_run(self):
        for st in ("TRIAGED", "GROUNDED", "CODED", "VERIFIED"):
            ctxstore.advance(self.base, "s", st)
        ctxstore.advance(self.base, "s", "OUTPUT", verdict="OK")
        d = {"decision": "stop", "questions": [{"id": "q", "category": "scope", "question": "?"}]}
        with self.assertRaises(ValueError):
            headless_gate.stop(self.base, "s", d)
        self.assertEqual(ctxstore.get_state(self.base, "s")["current_state"], "OUTPUT")

    def test_empty_answers_are_refused(self):
        self._stop([{"id": "q1", "category": "scope", "question": "?"}])
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id, {"q1": "   "})

    def test_a_stop_without_questions_is_refused(self):
        with self.assertRaises(ValueError):
            headless_gate.stop(self.base, "s", {"decision": "stop", "questions": []})

    def test_status_reports_only_known_values(self):
        ctxstore.advance(self.base, "s", "CLARIFY", updates={"clarify_status": "pwned"})
        self.assertEqual(headless_gate.status(self.base, "s"), "none")

    def test_a_stop_keeps_the_recommendation_and_the_assumptions(self):
        self._stop([{"id": "q1", "category": "scope", "question": "?", "recommendation": "numbers.py"},
                    {"id": "a1", "category": "naming", "question": "n?", "recommendation": "is_even"}])
        q = ctxstore.read_artifact(self.base, "s", "questions.json")["questions"]
        self.assertEqual(q[0]["recommendation"], "numbers.py")
        self.assertEqual(ctxstore.read_artifact(self.base, "s", "assumptions.json")[0]["assumed"], "is_even")

    def test_a_malformed_entry_is_never_dropped_silently(self):
        with self.assertRaises(ValueError):
            headless_gate.evaluate(_packet(), [{"id": "q", "category": "scope", "question": "?"}, "junk"])

    def test_answered_questions_are_never_asked_again(self):
        self._stop([{"id": "q1", "category": "permission", "question": "net?"}])
        headless_gate.answer(self.base, self.run_id, {"q1": "no"})
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "amb.json").write_text(json.dumps([{"id": "q1", "category": "permission", "question": "net?"}]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = headless_gate.main(["check", self.base, self.run_id, str(tmp / "amb.json")])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(ctxstore.read_artifact(self.base, self.run_id, "headless_gate.json"),
                         {"decision": "proceed"})

    def test_answers_to_mechanical_questions_are_folded_into_the_packet(self):
        ctxstore.advance(self.base, "s", "CLARIFY", updates={"verify_cmd": ""})
        d = self._stop([])
        self.assertEqual([q["id"] for q in d["questions"]], ["verify-cmd"])
        headless_gate.answer(self.base, self.run_id, {"verify-cmd": "python3 -m unittest -q"})
        self.assertEqual(ctxstore.get_state(self.base, self.run_id)["verify_cmd"], "python3 -m unittest -q")

    def test_a_different_session_resumes_the_answered_run_only_with_adoption(self):
        self._stop([{"id": "q1", "category": "scope", "question": "?"}])
        headless_gate.answer(self.base, self.run_id, {"q1": "numbers.py"})
        plan = resume.plan_resume(resume.scan_runs(self.base), "later")
        self.assertEqual((plan["action"], plan["candidates"][0]["foreign"]), ("choose", True))
        ctxstore.activate_run(self.base, "later", self.run_id, adopt=True)
        self.assertEqual(ctxstore.get_state(self.base, "later")["run_id"], self.run_id)
        ctxstore.advance(self.base, "later", "TRIAGED")

    def test_check_refuses_a_finished_run(self):
        for st in ("TRIAGED", "GROUNDED", "CODED", "VERIFIED"):
            ctxstore.advance(self.base, "s", st)
        ctxstore.advance(self.base, "s", "OUTPUT", verdict="OK")
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "amb.json").write_text("[]")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(headless_gate.main(["check", self.base, "s", str(tmp / "amb.json")]), 2)


class TestReviewRoundTwoA4(_Run):
    def _headless(self):
        base = self.base
        run = ctxstore.start_run(base, "h", dict(_packet(), invocation_form="headless"))
        for st in ("INIT", "INTENT_CAPTURED"):
            ctxstore.advance(base, "h", st)
        return run

    def _check(self, key, ambiguities):
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "amb.json").write_text(json.dumps(ambiguities))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = headless_gate.main(["check", self.base, key, str(tmp / "amb.json")])
        return rc, out.getvalue(), err.getvalue()

    def test_a_headless_run_cannot_freeze_without_the_gate(self):
        self._headless()
        with self.assertRaises(ValueError):
            ctxstore.advance(self.base, "h", "TRIAGED")
        self.assertEqual(self._check("h", [])[0], 0)
        ctxstore.advance(self.base, "h", "TRIAGED")

    def test_a_stop_stamp_alone_does_not_unlock_a_headless_freeze(self):
        run = self._headless()
        self.assertEqual(self._check("h", [{"id": "q1", "category": "scope", "question": "?"}])[0], 3)
        self.assertEqual(ctxstore.read_artifact(self.base, run, "headless_gate.json"), {"decision": "stop"})
        headless_gate.answer(self.base, run, {"q1": "numbers.py"})
        ctxstore.advance(self.base, "h", "TRIAGED")

    def test_clarify_status_cannot_be_cleared_without_answers(self):
        self._stop_s()
        for bad in (None, "none", "x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ctxstore.advance(self.base, "s", "CLARIFY", updates={"clarify_status": bad})
        with self.assertRaises(ValueError):
            ctxstore.advance(self.base, "s", "CLARIFY", updates={"clarify_status": "answered"})

    def _stop_s(self):
        d = headless_gate.evaluate(ctxstore.get_state(self.base, "s"),
                                   [{"id": "q1", "category": "scope", "question": "?"}])
        headless_gate.stop(self.base, "s", d)

    def test_a_run_awaiting_input_cannot_end_green(self):
        self._stop_s()
        with self.assertRaises(ValueError):
            ctxstore.advance(self.base, "s", "OUTPUT", verdict="OK")
        ctxstore.advance(self.base, "s", "OUTPUT", verdict="UNVERIFIED", cancelled=True)
        self.assertEqual(ctxstore.get_state(self.base, "s")["final_status"], "UNVERIFIED")

    def test_two_rounds_keep_every_answer(self):
        self._stop_s()
        headless_gate.answer(self.base, self.run_id, {"q1": "numbers.py"})
        rc, _, _ = self._check(self.run_id, [{"id": "q9", "category": "permission", "question": "net?"}])
        self.assertEqual(rc, 3)
        headless_gate.answer(self.base, self.run_id, {"q9": "no"})
        self.assertEqual(ctxstore.read_artifact(self.base, self.run_id, "answers.json"),
                         {"q1": "numbers.py", "q9": "no"})
        rc, _, _ = self._check(self.run_id, [{"id": "q1", "category": "scope", "question": "?"},
                                             {"id": "q9", "category": "permission", "question": "?"}])
        self.assertEqual(rc, 0)

    def test_reserved_ids_are_refused(self):
        for rid in ("scope-paths", "success-criteria", "verify-cmd"):
            with self.subTest(rid=rid), self.assertRaises(ValueError):
                headless_gate.evaluate(_packet(), [{"id": rid, "category": "permission", "question": "?"}])

    def test_scope_answers_are_paths_not_prose(self):
        ctxstore.advance(self.base, "s", "CLARIFY", updates={"scope_paths": []})
        self._stop_s()
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id,
                                 {"scope-paths": "only the file numbers.py, please", "q1": "x"})
        headless_gate.answer(self.base, self.run_id, {"scope-paths": "numbers.py, lib/a.py", "q1": "x"})
        self.assertEqual(ctxstore.get_state(self.base, self.run_id)["scope_paths"], ["numbers.py", "lib/a.py"])

    def test_a_multiline_verify_command_is_refused(self):
        ctxstore.advance(self.base, "s", "CLARIFY", updates={"verify_cmd": ""})
        self._stop_s()
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id,
                                 {"verify-cmd": "make test\nrm -rf /", "q1": "x"})

    def test_answers_that_leave_the_packet_incomplete_are_refused(self):
        ctxstore.advance(self.base, "s", "CLARIFY", updates={"verify_cmd": "", "scope_paths": []})
        self._stop_s()
        with self.assertRaises(ValueError):
            headless_gate.answer(self.base, self.run_id, {"verify-cmd": "make", "scope-paths": "a.py",
                                                          "q1": "x"} | {"verify-cmd": " "})

    def test_cli_reports_type_errors_cleanly(self):
        self._stop_s()
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "ans.json").write_text("5")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(headless_gate.main(["answer", self.base, self.run_id, str(tmp / "ans.json")]), 2)

    def test_non_string_assumed_and_recommendation_are_ignored(self):
        d = headless_gate.evaluate(_packet(), [{"id": "a", "category": "naming", "question": "?",
                                                "recommendation": ["x"]},
                                               {"id": "q", "category": "scope", "question": "?",
                                                "recommendation": {"y": 1}}])
        self.assertEqual(d["assumptions"][0]["assumed"], "")
        self.assertNotIn("recommendation", d["questions"][0])

    def test_a_symlinked_machine_marker_is_ignored(self):
        outside = pathlib.Path(self._tmp.name) / "m.json"
        outside.write_text(json.dumps({"machine": "weave"}))
        (pathlib.Path(self.base) / self.run_id / "machine.json").symlink_to(outside)
        self.assertEqual(resume.plan_resume(resume.scan_runs(self.base), "s")["kind"], "single")

    def test_a_machine_marker_after_clarify_is_ignored(self):
        for st in ("TRIAGED", "GROUNDED"):
            ctxstore.advance(self.base, "s", st)
        ctxstore.write_artifact(self.base, "s", "machine.json", {"machine": "weave"})
        self.assertEqual(resume.plan_resume(resume.scan_runs(self.base), "s")["kind"], "single")


class TestWeaveRootStop(_Run):
    def test_a_stopped_weave_root_resumes_as_a_graph_run_and_cannot_decompose(self):
        ctxstore.write_artifact(self.base, "s", "machine.json", {"machine": "weave"})
        d = headless_gate.evaluate(ctxstore.get_state(self.base, "s"),
                                   [{"id": "q1", "category": "scope", "question": "?"}])
        headless_gate.stop(self.base, "s", d)
        with self.assertRaises(ValueError):
            ctxstore.advance(self.base, "s", "DECOMPOSED")
        self.assertEqual(resume.plan_resume(resume.scan_runs(self.base), "s")["kind"], "graph")
        headless_gate.answer(self.base, self.run_id, {"q1": "numbers.py"})
        ctxstore.advance(self.base, "s", "DECOMPOSED")


class TestWeaveNodeGate(_Run):
    """#69 (c): the root's gate does not cover its nodes — each headless node run
    must pass the gate under its own key before its TRIAGED."""

    def _check(self, key, ambiguities, name):
        amb = pathlib.Path(self._tmp.name) / name
        amb.write_text(json.dumps(ambiguities))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return headless_gate.main(["check", self.base, key, str(amb)])

    def setUp(self):
        super().setUp()
        headless = dict(_packet(), invocation_form="headless")
        self.root = ctxstore.start_run(self.base, "w", headless, machine="weave")
        self.assertEqual(self._check("w", [], "root-amb.json"), 0)
        ctxstore.advance(self.base, "w", "DECOMPOSED")
        self.child = "w/tasks/n1"
        ctxstore.start_run(self.base, self.child, headless)

    def test_a_headless_node_cannot_freeze_on_its_roots_gate(self):
        root_stamp = pathlib.Path(self.base) / self.root / "headless_gate.json"
        self.assertEqual(json.loads(root_stamp.read_text())["decision"], "proceed")
        with self.assertRaisesRegex(ValueError, "never ran the headless gate"):
            ctxstore.advance(self.base, self.child, "TRIAGED")
        self.assertNotEqual(ctxstore.get_state(self.base, self.child)["current_state"], "TRIAGED")

    def test_the_node_freezes_after_its_own_gate_proceeds(self):
        self.assertEqual(self._check(self.child, [], "w-n1-ambiguities.json"), 0)
        child_dir = pathlib.Path(ctxstore.run_dir(self.base, self.child))
        self.assertEqual(child_dir, pathlib.Path(self.base) / self.root / "tasks" / "n1")
        self.assertEqual(json.loads((child_dir / "headless_gate.json").read_text())["decision"],
                         "proceed")
        ctxstore.advance(self.base, self.child, "TRIAGED")
        self.assertEqual(ctxstore.get_state(self.base, self.child)["current_state"], "TRIAGED")

    def test_a_node_gate_that_stops_keeps_the_node_frozen_out(self):
        self.assertEqual(self._check(self.child, [{"id": "q1", "category": "scope",
                                                   "question": "which file?",
                                                   "recommendation": "numbers.py"}],
                                     "w-n1-ambiguities.json"), 3)
        st = ctxstore.get_state(self.base, self.child)
        self.assertEqual(st["clarify_status"], "awaiting_input")
        with self.assertRaises(ValueError):
            ctxstore.advance(self.base, self.child, "TRIAGED")
        self.assertNotEqual(ctxstore.get_state(self.base, "w").get("clarify_status"),
                            "awaiting_input")  # the stop is the node's, not the root's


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


class TestStopRecordsTheContractRow(_Run):
    """B10 (#28): the headless CLARIFY stop records the contract's grilling SKIPPED row.

    Measured on candidate 55fdc80: a live headless run stopped at CLARIFY through
    ``headless_gate check`` and left no ``activations.json`` at all, although the
    contract makes that row mandatory for every headless run reaching CLARIFY.
    """

    _KEYS = ("skill", "stage", "role", "trigger", "status", "reason")

    def _check(self, ambiguities):
        tmp = pathlib.Path(self._tmp.name)
        (tmp / "amb.json").write_text(json.dumps(ambiguities))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = headless_gate.main(["check", self.base, "s", str(tmp / "amb.json")])
        return rc, err.getvalue()

    def _ledger(self):
        return activation_contract.load_activations(self.base, self.run_id)

    def _grilling(self, layer):
        return [e for e in self._ledger()[layer] if e.get("skill") == "grilling"]

    def test_a_stop_records_the_contract_row_under_clarify_root(self):
        rc, err = self._check([{"id": "q1", "category": "scope", "question": "which?"}])
        self.assertEqual(rc, 3, err)
        self.assertTrue((pathlib.Path(self.base) / self.run_id / "activations.json").is_file())
        (row,) = self._grilling("selected")
        self.assertEqual((row["dispatch_id"], row["role"], row["stage"], row["status"]),
                         ("clarify-root", "root", "CLARIFY", "SKIPPED"))
        self.assertEqual(row["details"]["assigned_id"], "clarify-root")
        (contract,) = activation_contract.get_contract_entries("CLARIFY", "root", interactive=False)
        self.assertEqual({k: row.get(k) for k in self._KEYS}, {k: contract.get(k) for k in self._KEYS})
        (obs,) = self._grilling("observed")
        self.assertEqual((obs["dispatch_id"], obs["role"], obs["stage"], obs["status"]),
                         ("clarify-root", "root", "CLARIFY", "SKIPPED"))
        self.assertEqual(obs["reason"], contract["reason"])
        self.assertEqual((self._grilling("loaded"), self._grilling("claimed")), ([], []))

    def test_a_proceed_decision_writes_no_grilling_row(self):
        rc, err = self._check([])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self._grilling("selected") + self._grilling("observed"), [])

    def test_resume_and_a_second_stop_never_duplicate_the_row(self):
        self.assertEqual(self._check([{"id": "q1", "category": "scope", "question": "?"}])[0], 3)
        headless_gate.answer(self.base, self.run_id, {"q1": "numbers.py"})
        self.assertEqual(self._check([{"id": "q1", "category": "scope", "question": "?"}])[0], 0)
        self.assertEqual(self._check([{"id": "q1", "category": "scope", "question": "?"},
                                      {"id": "q2", "category": "acceptance", "question": "?"}])[0], 3)
        self.assertEqual(len(self._grilling("selected")), 1)
        self.assertEqual(len(self._grilling("observed")), 1)

    def test_the_grounding_headless_branch_records_the_row_once(self):
        from scripts import grounding
        res = grounding.evaluate_clarify(self.base, "s", _packet(), is_interactive=False, has_ambiguity=True,
                                         ambiguities=[{"id": "q1", "category": "scope", "question": "?"}])
        self.assertEqual(res["decision"], "stop")
        self.assertEqual(len(self._grilling("selected")), 1)
        self.assertEqual(len(self._grilling("observed")), 1)

    def test_a_grounding_headless_proceed_writes_no_grilling_row(self):
        # Contract rows are owed only for stages the run reached; a proceed never reaches CLARIFY.
        from scripts import grounding
        res = grounding.evaluate_clarify(self.base, "s", _packet(), is_interactive=False, has_ambiguity=True,
                                         ambiguities=[{"id": "a1", "category": "naming", "question": "?",
                                                       "recommendation": "n"}])
        self.assertEqual(res["decision"], "proceed")
        self.assertEqual(self._grilling("selected") + self._grilling("observed"), [])
        self.assertEqual(ctxstore.get_state(self.base, "s")["current_state"], "INTENT_CAPTURED")

    def test_an_empty_contract_fails_closed(self):
        with mock.patch.object(activation_contract, "get_contract_entries", return_value=[]):
            self.assertFalse(headless_gate.record_headless_clarify_skip(self.base, "s"))
            rc, err = self._check([{"id": "q1", "category": "scope", "question": "?"}])
        self.assertEqual(rc, 2)
        self.assertIn("grilling", err)
        self.assertEqual(headless_gate.status(self.base, "s"), "none")
        self.assertEqual(self._grilling("selected"), [])

    def test_the_record_lands_before_the_status_flips(self):
        seen = {}
        real = ctxstore.advance

        def spy(base, key, stage, *a, **kw):
            if (kw.get("updates") or {}).get("clarify_status") == headless_gate.AWAITING:
                seen["rows"] = len(self._grilling("selected"))
            return real(base, key, stage, *a, **kw)

        with mock.patch.object(ctxstore, "advance", spy):
            self.assertEqual(self._check([{"id": "q1", "category": "scope", "question": "?"}])[0], 3)
        self.assertEqual(seen, {"rows": 1})

    def test_a_failed_record_leaves_the_run_not_awaiting_input(self):
        with mock.patch.object(activation_contract, "record_activation", return_value=False):
            rc, err = self._check([{"id": "q1", "category": "scope", "question": "?"}])
        self.assertEqual(rc, 2)
        self.assertIn("grilling", err)
        self.assertEqual(headless_gate.status(self.base, "s"), "none")
        # What a refused record leaves behind: the artifacts written before it stay, the
        # status never flips, so the run is still open and a retry overwrites them.
        self.assertEqual([q["id"] for q in ctxstore.read_artifact(self.base, "s", "questions.json")["questions"]],
                         ["q1"])
        self.assertEqual(ctxstore.get_state(self.base, "s")["current_state"], "INTENT_CAPTURED")
        rc, err = self._check([{"id": "q2", "category": "scope", "question": "?"}])
        self.assertEqual(rc, 3, err)
        self.assertEqual([q["id"] for q in ctxstore.read_artifact(self.base, "s", "questions.json")["questions"]],
                         ["q2"])
        self.assertEqual(len(self._grilling("selected")), 1)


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

    def test_weave_applies_the_gate_after_start_run_and_before_the_planner(self):
        for rel in ("skills/atlas-weave/SKILL.md", "runtimes/codex/skill/atlas-weave/SKILL.md",
                    "runtimes/opencode/skill/atlas-weave/SKILL.md"):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            section = text[text.index("### DECOMPOSED"):]
            gate = section.index("scripts.headless_gate check")
            self.assertLess(section.index("ctxstore.start_run("), gate, rel)
            self.assertLess(gate, section.index("planner", section.index("scripts.headless_gate check")), rel)
            self.assertIn("ambiguities.json", section[gate - 600:gate + 600], rel)

    def test_weave_runs_the_gate_for_every_headless_node_under_its_own_key(self):
        # #69 (c): the ledger refuses a headless node's TRIAGED until the gate ran for
        # "<session>/tasks/<node_id>", so the node-run step must say so on every host. The
        # node's ambiguities file is that node run's own scratch file (#59): the helper
        # names it after the node run inside this user's private scratch directory, so
        # another local user cannot plant "[]" (or a symlink to it) and bypass the node's
        # headless stop -- the property the fixed /tmp name lacked -- and it is outside
        # `.atlas/`, which the node's run directory was not.
        claude_like = (
            'python3 -m scripts.scratch .atlas "${SESSION}/tasks/<node_id>" ambiguities.json',
            'python3 -m scripts.headless_gate check .atlas "${SESSION}/tasks/<node_id>" '
            '"$(python3 -m scripts.scratch .atlas "${SESSION}/tasks/<node_id>" ambiguities.json)"',
        )
        wanted = {
            "skills/atlas-weave/SKILL.md": claude_like,
            "runtimes/opencode/skill/atlas-weave/SKILL.md": claude_like,
            "runtimes/codex/skill/atlas-weave/SKILL.md": (
                'core --run-id "<run-id>/tasks/<node_id>" -- -m scripts.scratch .atlas '
                '"<run-id>/tasks/<node_id>" ambiguities.json',
                'core --run-id "<run-id>/tasks/<node_id>" -- -m scripts.headless_gate check .atlas '
                '"<run-id>/tasks/<node_id>" "$(python3 -I "<plugin-root>/scripts/codex_roles.py" '
                'core --run-id "<run-id>/tasks/<node_id>" -- -m scripts.scratch .atlas '
                '"<run-id>/tasks/<node_id>" ambiguities.json)"',
            ),
        }
        for rel, (helper, cmd) in wanted.items():
            with self.subTest(skill=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                step4 = text[text.index("4. **Spawn the node runs"):text.index("5. **Collect thin receipts")]
                self.assertIn(cmd, step4)
                self.assertIn(helper, cmd)
                self.assertLess(step4.index("ctxstore.start_run"), step4.index(cmd),
                                "the helper names only a STARTED run: the node's INIT comes first")
                self.assertNotIn("<node-run-dir>", step4)
                self.assertNotIn("`.atlas/<run_id>/tasks/<node_id>/ambiguities.json`", step4)
                self.assertNotIn("/tmp/", step4)
                self.assertIn("before its TRIAGED", step4)
                after = " ".join(step4[step4.index(cmd):].split())
                self.assertIn("Exit 3: that node stops awaiting input", after)
                self.assertIn("dispatch none of its subagents", after)
                # ONE rule on a node's exit 3, matching scripts/scheduler.py: a non-"ok"
                # receipt fails the job, its dependents are never ready, independent nodes
                # keep running, and the weave ends UNVERIFIED — never "or end the weave".
                self.assertIn("The weave does not end here", after)
                self.assertIn('never `"ok"`, so `apply_receipt` marks its job FAILED', after)
                self.assertIn("a node that depends on it is never ready and is never dispatched", after)
                self.assertIn("the SCHEDULE loop continues with the remaining independent nodes", after)
                self.assertIn("The weave's final status is UNVERIFIED", after)
                self.assertIn("OUTPUT lists the node's questions", after)
                self.assertNotIn("END the weave", after)
                # The node's file is cited only by its full run-artifact placeholder: a bare
                # backticked file name is not a path under the repo root.
                self.assertNotRegex(step4, r"[`]ambiguities\.json")

    def test_resume_activates_before_folding_answers(self):
        for rel in ("skills/atlas-resume/SKILL.md", "runtimes/codex/skill/atlas-resume/SKILL.md",
                    "runtimes/opencode/skill/atlas-resume/SKILL.md"):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            single = text.index("3s+.")
            self.assertLess(single, text.index("**A run stopped for input**"), rel)

    def test_no_resume_text_still_promises_headless_unverified(self):
        for rel in ("skills/atlas-resume/SKILL.md", "runtimes/codex/skill/atlas-resume/SKILL.md",
                    "runtimes/opencode/skill/atlas-resume/SKILL.md"):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("A headless run remains UNVERIFIED", text, rel)


if __name__ == "__main__":
    unittest.main()
