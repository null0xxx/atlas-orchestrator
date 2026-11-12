"""Unit tests for scripts.resume — the compaction-surviving resume decision core.

Pure: selects the graph ROOT run to resume and re-derives the schedulable state by
resetting orphaned RUNNING jobs. The .atlas disk scan / atomic writes / worktree-reset
/ atlas-resume SKILL prose are the ROOT's deferred I/O.
"""
from __future__ import annotations

import unittest

from scripts import resume


class SubrunTests(unittest.TestCase):
    def test_task_subrun_detected(self) -> None:
        self.assertTrue(resume.is_task_subrun("sess-1/tasks/n3"))
        self.assertTrue(resume.is_task_subrun("sess-1/tasks/root.2"))

    def test_root_run_is_not_subrun(self) -> None:
        self.assertFalse(resume.is_task_subrun("sess-1"))
        self.assertFalse(resume.is_task_subrun(""))
        self.assertFalse(resume.is_task_subrun("wd_abc123"))


class SelectGraphRunTests(unittest.TestCase):
    def _run(self, run_id, has_dag=True, state="SCHEDULE", mtime=0):
        return {"run_id": run_id, "has_dag": has_dag, "state": state, "mtime": mtime}

    def test_prefers_session_id_over_newer(self) -> None:
        runs = [self._run("other", mtime=99), self._run("sess-1", mtime=1)]
        self.assertEqual(resume.select_graph_run(runs, "sess-1"), "sess-1")

    def test_no_guess_when_no_session_match(self) -> None:
        # A2 (#30): pre-A2 this returned the newest by mtime ("b"); a foreign or
        # ambiguous choice is now the user's, so the helper returns None.
        runs = [self._run("a", mtime=1), self._run("b", mtime=9), self._run("c", mtime=5)]
        self.assertIsNone(resume.select_graph_run(runs, "sess-x"))

    def test_excludes_task_subruns(self) -> None:
        sub = dict(self._run("sess-1/tasks/n0", mtime=99), owner="sess-x")
        runs = [sub, self._run("sess-1", mtime=1)]
        self.assertEqual(resume.select_graph_run(runs, "sess-1"), "sess-1")
        # The sub-run is OWNED by sess-x, so only the sub-run filter keeps it out.
        self.assertEqual([c["run_id"] for c in resume.plan_resume(runs, "sess-x")["candidates"]],
                         ["sess-1"])

    def test_excludes_terminal_and_dagless(self) -> None:
        runs = [self._run("done", state="OUTPUT", mtime=99),
                self._run("no-dag", has_dag=False, mtime=98),
                self._run("live", mtime=1)]
        self.assertEqual(resume.select_graph_run(runs, "live"), "live")
        self.assertIsNone(resume.select_graph_run(runs, "sess-x"))

    def test_none_when_no_candidate(self) -> None:
        self.assertIsNone(resume.select_graph_run([], "sess-x"))
        self.assertIsNone(resume.select_graph_run(
            [self._run("d", state="DONE"), self._run("s", has_dag=False)], "sess-x"))

    def test_session_id_matching_excluded_run_falls_through(self) -> None:
        # A run whose run_id == session_id but is terminal/dag-less/sub-run is NOT a
        # candidate, so the filter beats the preference — the live run wins, never the
        # excluded session-id run.
        for excluded in (self._run("sess-1", state="OUTPUT", mtime=99),
                         self._run("sess-1", has_dag=False, mtime=99),
                         self._run("sess-1/tasks/n0", mtime=99)):
            runs = [excluded, self._run("live", mtime=1)]
            sid = excluded["run_id"]
            # A2 (#30): the excluded run is never chosen; the remaining live run belongs
            # to no session here, so it is offered as a choice, not auto-selected.
            self.assertIsNone(resume.select_graph_run(runs, sid))
            plan = resume.plan_resume(runs, sid)
            if excluded.get("state") == "OUTPUT" or "/tasks/" in sid:
                self.assertEqual([c["run_id"] for c in plan["candidates"]], ["live"])
            else:  # a DAG-less owned run is a resumable SINGLE-change run, not a graph root
                self.assertEqual(plan, {"action": "resume", "run_id": sid, "kind": "single"})


def _job(job_id, state, attempts=0, lease=None):
    j = {"job_id": job_id, "node_id": job_id, "kind": "LEAF", "deps": [],
         "attempts": attempts, "state": state}
    if lease is not None:
        j["lease"] = lease
    return j


def _dag(jobs, gas=100):
    return {"meta": {"gas_remaining": gas}, "nodes": {}, "jobs": jobs}


class ResumeTests(unittest.TestCase):
    def test_running_reset_to_pending_lease_cleared(self) -> None:
        dag = _dag([_job("j0", "RUNNING", attempts=1, lease="j0#1")])
        out = resume.resume(dag)
        rj = out["jobs"][0]
        self.assertEqual(rj["state"], "PENDING")
        self.assertNotIn("lease", rj)
        self.assertEqual(rj["attempts"], 1)  # NO attempts++ (compaction != agent failure)

    def test_no_gas_change(self) -> None:  # charge-at-dispatch: interrupted fuel not refunded
        dag = _dag([_job("j0", "RUNNING", lease="j0#0")], gas=7)
        self.assertEqual(resume.resume(dag)["meta"]["gas_remaining"], 7)

    def test_terminal_and_pending_untouched(self) -> None:
        dag = _dag([_job("d", "DONE"), _job("f", "FAILED"), _job("p", "PENDING")])
        out = resume.resume(dag)
        self.assertEqual([j["state"] for j in out["jobs"]], ["DONE", "FAILED", "PENDING"])

    def test_idempotent(self) -> None:
        dag = _dag([_job("j0", "RUNNING", lease="j0#0"), _job("d", "DONE")])
        once = resume.resume(dag)
        twice = resume.resume(once)
        self.assertEqual(once, twice)

    def test_no_job_dropped(self) -> None:
        dag = _dag([_job("a", "RUNNING", lease="a#0"), _job("b", "PENDING"), _job("c", "DONE")])
        out = resume.resume(dag)
        self.assertEqual({j["job_id"] for j in out["jobs"]}, {"a", "b", "c"})

    def test_input_not_mutated(self) -> None:
        dag = _dag([_job("j0", "RUNNING", lease="j0#0")])
        resume.resume(dag)
        self.assertEqual(dag["jobs"][0]["state"], "RUNNING")
        self.assertIn("lease", dag["jobs"][0])


class TestSelectGraphRunPrefersTheOwningSession(unittest.TestCase):
    """M4 (A1, #29): new run ids never equal the session id, so the same-session
    preference must read the recorded owner, not the run id."""

    def test_the_owning_sessions_run_beats_a_newer_foreign_one(self):
        runs = [{"run_id": "r-1", "has_dag": True, "state": "SCHEDULE", "mtime": 1, "owner": "sess-1"},
                {"run_id": "r-2", "has_dag": True, "state": "SCHEDULE", "mtime": 9, "owner": "sess-2"}]
        self.assertEqual(resume.select_graph_run(runs, "sess-1"), "r-1")

    def test_a_descriptor_without_owner_falls_back_to_legacy_identity(self):
        runs = [{"run_id": "sess-1", "has_dag": True, "state": "SCHEDULE", "mtime": 1},
                {"run_id": "r-2", "has_dag": True, "state": "SCHEDULE", "mtime": 9, "owner": "sess-2"}]
        self.assertEqual(resume.select_graph_run(runs, "sess-1"), "sess-1")

    def test_the_owned_choice_does_not_depend_on_scan_order(self):
        a = {"run_id": "r-old", "has_dag": True, "state": "SCHEDULE", "mtime": 1, "owner": "s"}
        b = {"run_id": "r-new", "has_dag": True, "state": "SCHEDULE", "mtime": 9, "owner": "s"}
        for order in ([a, b], [b, a]):
            self.assertIsNone(resume.select_graph_run(order, "s"))
            self.assertEqual([c["run_id"] for c in resume.plan_resume(order, "s")["candidates"]],
                             ["r-new", "r-old"])


class TestPlanResume(unittest.TestCase):
    """A2 (#30): resume chooses by ownership and asks when the choice is ambiguous.
    Modification time is never a selection input."""

    def _r(self, run_id, owner=None, state="CODED", has_dag=False, mtime=0):
        d = {"run_id": run_id, "state": state, "has_dag": has_dag, "mtime": mtime}
        if owner is not None:
            d["owner"] = owner
        return d

    def test_one_owned_interrupted_run_resumes(self):
        plan = resume.plan_resume([self._r("r-1", "s"), self._r("r-2", "other")], "s")
        self.assertEqual(plan, {"action": "resume", "run_id": "r-1", "kind": "single"})

    def test_two_owned_interrupted_runs_require_a_choice(self):
        plan = resume.plan_resume([self._r("r-1", "s", mtime=1), self._r("r-2", "s", mtime=9)], "s")
        self.assertEqual(plan["action"], "choose")
        self.assertEqual([c["run_id"] for c in plan["candidates"]], ["r-1", "r-2"])

    def test_none_owned_but_others_exist_requires_a_choice_with_adoption(self):
        plan = resume.plan_resume([self._r("r-9", "other")], "s")
        self.assertEqual(plan["action"], "choose")
        self.assertTrue(plan["candidates"][0]["foreign"])

    def test_nothing_resumable(self):
        plan = resume.plan_resume([self._r("r-1", "s", state="OUTPUT"),
                                   self._r("s/tasks/n1", "s")], "s")
        self.assertEqual(plan, {"action": "none"})

    def test_a_legacy_run_named_after_the_session_counts_as_owned(self):
        plan = resume.plan_resume([self._r("s"), self._r("r-2", "other")], "s")
        self.assertEqual(plan, {"action": "resume", "run_id": "s", "kind": "single"})

    def test_a_graph_root_is_reported_as_a_graph_run(self):
        plan = resume.plan_resume([self._r("r-1", "s", has_dag=True)], "s")
        self.assertEqual(plan["kind"], "graph")

    def test_mtime_never_decides(self):
        a = self._r("r-a", "s", mtime=1)
        b = self._r("r-b", "s", mtime=10 ** 12)
        for order in ([a, b], [b, a]):
            plan = resume.plan_resume(order, "s")
            self.assertEqual(plan["action"], "choose")
            self.assertEqual([c["run_id"] for c in plan["candidates"]], ["r-a", "r-b"])

    def test_select_graph_run_no_longer_guesses(self):
        runs = [self._r("r-a", "x", has_dag=True, mtime=1), self._r("r-b", "y", has_dag=True, mtime=9)]
        self.assertIsNone(resume.select_graph_run(runs, "s"))


class TestScanRuns(unittest.TestCase):
    def test_scan_reads_owner_state_and_dag_and_skips_pointers(self):
        import json
        import os
        import tempfile
        from scripts import ctxstore
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, ".atlas")
            r1 = ctxstore.start_run(base, "s", {"intent": "a"})
            ctxstore.write_artifact(base, "s", "plan.dag.json", {"jobs": []})
            ctxstore.init_run(base, "legacy", {"intent": "b"})
            runs = {r["run_id"]: r for r in resume.scan_runs(base)}
            self.assertEqual(set(runs), {r1, "legacy"})
            self.assertEqual(runs[r1]["owner"], "s")
            self.assertTrue(runs[r1]["has_dag"])
            self.assertNotIn("owner", runs["legacy"])
            self.assertNotIn("mtime", runs[r1])

    def test_cli_plan_prints_the_decision(self):
        import contextlib
        import io
        import json
        import os
        import tempfile
        from scripts import ctxstore
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, ".atlas")
            r1 = ctxstore.start_run(base, "s", {"intent": "a"})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = resume.main(["plan", base, "s"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["run_id"], r1)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(resume.main(["plan", base]), 2)


class TestWeaveResumeOwnership(unittest.TestCase):
    """A2 (#30) weave coverage: roots chosen by ownership, children never candidates."""

    def test_two_interrupted_weaves_force_a_choice_and_children_are_never_listed(self):
        import os
        import tempfile
        from scripts import ctxstore
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, ".atlas")
            w1 = ctxstore.start_run(base, "s", {"intent": "weave 1"})
            ctxstore.write_artifact(base, "s", "plan.dag.json", {"jobs": []})
            ctxstore.start_run(base, "s/tasks/n1", {"intent": "node"})
            w2 = ctxstore.start_run(base, "s", {"intent": "weave 2"})
            ctxstore.write_artifact(base, "s", "plan.dag.json", {"jobs": []})
            ctxstore.start_run(base, "other", {"intent": "theirs"})
            ctxstore.write_artifact(base, "other", "plan.dag.json", {"jobs": []})
            plan = resume.plan_resume(resume.scan_runs(base), "s")
            self.assertEqual(plan["action"], "choose")
            ids = [c["run_id"] for c in plan["candidates"]]
            self.assertEqual(sorted(ids), sorted([w1, w2]))
            self.assertTrue(all("/tasks/" not in i for i in ids))
            self.assertTrue(all(c["kind"] == "graph" for c in plan["candidates"]))


class TestReviewRoundOneA2(unittest.TestCase):
    def _base(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        import os
        return os.path.join(self._tmp.name, ".atlas")

    def _plant(self, base, name, state):
        import json
        import os
        d = os.path.join(base, name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "state.json"), "w") as fh:
            fh.write(state if isinstance(state, str) else json.dumps(state))

    def test_scan_skips_every_kind_of_junk(self):
        import os
        from scripts import ctxstore
        base = self._base()
        good = ctxstore.start_run(base, "s", {"intent": "a"})
        self._plant(base, "sessions", {"current_state": "CODED"})
        self._plant(base, "listy", [1, 2])
        self._plant(base, "badjson", "{nope")
        self._plant(base, "nostate", {"intent": "x"})
        self._plant(base, "liststate", {"current_state": ["CODED"]})
        self._plant(base, "dictstate", {"current_state": {"a": 1}})
        self._plant(base, "badowner", {"current_state": "CODED", "owner_session_id": 7})
        self._plant(base, "-bad name", {"current_state": "CODED"})
        outside = os.path.join(self._tmp.name, "outside")
        self._plant(self._tmp.name, "outside", {"current_state": "CODED"})
        os.symlink(outside, os.path.join(base, "r-symlinked"))
        runs = {r["run_id"]: r for r in resume.scan_runs(base)}
        self.assertEqual(set(runs), {good, "badowner"})
        self.assertNotIn("owner", runs["badowner"])

    def test_done_is_terminal(self):
        plan = resume.plan_resume([{"run_id": "r-1", "state": "DONE", "owner": "s"}], "s")
        self.assertEqual(plan, {"action": "none"})

    def test_a_malformed_state_never_crashes_the_plan(self):
        plan = resume.plan_resume([{"run_id": "r-1", "state": ["x"], "owner": "s"},
                                   {"run_id": "r-2", "state": "CODED", "owner": "s"}], "s")
        self.assertEqual(plan["run_id"], "r-2")

    def test_an_adopted_run_counts_as_owned_by_the_adopting_session(self):
        from scripts import ctxstore
        base = self._base()
        theirs = ctxstore.start_run(base, "other", {"intent": "a"})
        ctxstore.activate_run(base, "s", theirs, adopt=True)
        adopted = resume.adoptions(base)
        plan = resume.plan_resume(resume.scan_runs(base), "s", adopted.get("s"))
        self.assertEqual(plan, {"action": "resume", "run_id": theirs, "kind": "single"})
        # ...and the activation step agrees without asking again (one rule, N2).
        self.assertEqual(ctxstore.activate_run(base, "s", theirs), theirs)

    def test_a_pointer_without_an_adoption_record_is_not_ownership(self):
        import json
        import os
        from scripts import ctxstore
        base = self._base()
        theirs = ctxstore.start_run(base, "other", {"intent": "a"})
        ctxstore.start_run(base, "s", {"intent": "mine"})
        with open(os.path.join(base, "sessions", "s.json"), "w") as fh:
            json.dump({"session_id": "s", "active_run_id": theirs}, fh)
        self.assertEqual(resume.adoptions(base), {})
        with self.assertRaises(PermissionError):
            ctxstore.activate_run(base, "s", theirs)

    def test_the_original_owner_is_asked_after_another_session_adopted(self):
        import contextlib
        import io
        import json
        from scripts import ctxstore
        base = self._base()
        theirs = ctxstore.start_run(base, "other", {"intent": "a"})
        ctxstore.activate_run(base, "s", theirs, adopt=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            resume.main(["plan", base, "other"])
        got = json.loads(out.getvalue())
        self.assertEqual(got["action"], "choose")

    def test_cli_counts_the_session_pointer_as_ownership(self):
        import contextlib
        import io
        import json
        from scripts import ctxstore
        base = self._base()
        theirs = ctxstore.start_run(base, "other", {"intent": "a"})
        ctxstore.activate_run(base, "s", theirs, adopt=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(resume.main(["plan", base, "s"]), 0)
        self.assertEqual(json.loads(out.getvalue())["run_id"], theirs)

    def test_cli_explicit_run_selects_that_run_or_refuses(self):
        import contextlib
        import io
        import json
        from scripts import ctxstore
        base = self._base()
        a = ctxstore.start_run(base, "s", {"intent": "a"})
        b = ctxstore.start_run(base, "s", {"intent": "b"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(resume.main(["plan", base, "s", "--run", a]), 0)
        self.assertEqual(json.loads(out.getvalue()), {"action": "resume", "run_id": a, "kind": "single"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(resume.main(["plan", base, "s", "--run", "r-missing"]), 0)
        self.assertEqual(json.loads(out.getvalue())["action"], "none")
        theirs = ctxstore.start_run(base, "other", {"intent": "t"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            resume.main(["plan", base, "s", "--run", theirs])
        got = json.loads(out.getvalue())
        self.assertEqual((got["action"], got["candidates"][0]["foreign"]), ("choose", True))

    def test_ownership_rule_has_one_definition(self):
        from unittest import mock
        from scripts.run_ledger import RunLedger
        with mock.patch.object(resume, "run_owner", return_value="patched"):
            self.assertEqual(RunLedger.run_owner({}, "r"), "patched")
        self.assertEqual(RunLedger.run_owner({"owner_session_id": "x"}, "r"), resume.run_owner({"owner_session_id": "x"}, "r"))
        self.assertEqual(RunLedger.run_owner({}, "r"), "r")
        self.assertEqual(RunLedger.run_owner({"owner_session_id": 7}, "r"), "r")



class TestScanRunsWeaveStamp(unittest.TestCase):
    def test_a_weave_stamped_root_is_a_graph_run_without_machine_json(self) -> None:
        """B10: ``start_run(machine="weave")`` stamps the root's first state write, so a
        root killed before it wrote machine.json still resumes as a graph run.
        Killed by: ignoring the state's ``machine`` stamp."""
        import tempfile
        from scripts import ctxstore
        with tempfile.TemporaryDirectory() as base:
            weave = ctxstore.start_run(base, "s", {"intent": "w"}, machine="weave")
            atlas = ctxstore.start_run(base, "t", {"intent": "a"})
            runs = {r["run_id"]: r for r in resume.scan_runs(base)}
        self.assertTrue(runs[weave]["has_dag"])
        self.assertFalse(runs[atlas]["has_dag"])
