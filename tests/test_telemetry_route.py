"""Tests for scripts/telemetry_route.py — A3 (#31), telemetry attribution.

Events attach to a run by dispatch (a subagent's agent id bound to the run that
dispatched it) or, failing that, by session — and only when exactly one unfinished
run is owned by the session and the event falls within that run's lifetime.
Everything else is recorded as unattributed, never guessed. The pre-A3 hook picked
the newest state.json by mtime, so a late event from one run could land in another.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

from scripts import ctxstore, telemetry_route

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_HOOK = _ROOT / "hooks" / "telemetry.sh"


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cwd = pathlib.Path(self._tmp.name)
        self.base = str(self.cwd / ".atlas")

    #: The two events ``start_run`` itself writes for an atlas run or node (B10).
    _START_EVENTS = [("stage_transition", "INIT"), ("stage_transition", "INTENT_CAPTURED")]

    def _lines(self, run_id):
        """The run's hooks.jsonl lines after start_run's OWN leading INIT/INTENT_CAPTURED
        events (B10) -- only that exact leading pair is skipped, so any other
        ``stage_transition`` line (say, one a router regression wrote) stays visible."""
        p = pathlib.Path(self.base) / run_id / "hooks.jsonl"
        lines = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        head = [(l.get("kind"), (l.get("payload") or {}).get("stage")) for l in lines[:2]]
        return lines[2:] if head == self._START_EVENTS else lines

    def _unattributed(self, sid):
        p = pathlib.Path(self.base) / "sessions" / ("%s.telemetry" % sid) / "unattributed.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class TestRoute(_Base):
    def test_one_unfinished_owned_run_receives_the_event(self):
        run = ctxstore.start_run(self.base, "s", {"intent": "a"})
        d, why = telemetry_route.route(self.base, {"session_id": "s"})
        self.assertEqual((pathlib.Path(d).name, why), (run, "session"))

    def test_two_unfinished_runs_in_one_session_are_ambiguous(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        ctxstore.start_run(self.base, "s", {"intent": "b"})
        d, why = telemetry_route.route(self.base, {"session_id": "s"})
        self.assertIsNone(d)
        self.assertEqual(why, "ambiguous-session")

    def test_an_event_older_than_the_only_unfinished_run_is_not_its(self):
        old = ctxstore.start_run(self.base, "s", {"intent": "a"})
        for st in ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED"):
            ctxstore.advance(self.base, "s", st)
        ctxstore.advance(self.base, "s", "OUTPUT", verdict="OK")
        new = ctxstore.start_run(self.base, "s", {"intent": "b"})
        created = ctxstore.get_state(self.base, new)["created_ts"]
        import calendar
        before = _iso(calendar.timegm(time.strptime(created, "%Y-%m-%dT%H:%M:%SZ")) - 60)
        d, why = telemetry_route.route(self.base, {"session_id": "s", "timestamp": before})
        self.assertIsNone(d)
        self.assertEqual(why, "outside-run-lifetime")
        self.assertNotEqual(old, new)

    def test_a_late_subagent_event_follows_its_dispatching_run(self):
        old = ctxstore.start_run(self.base, "s", {"intent": "a"})
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart",
                                           "session_id": "s", "agent_id": "ag-1"}, {"kind": "x"})
        new = ctxstore.start_run(self.base, "s", {"intent": "b"})
        d, why = telemetry_route.route(self.base, {"hook_event_name": "SubagentStop",
                                                   "session_id": "s", "agent_id": "ag-1"})
        self.assertEqual((pathlib.Path(d).name, why), (old, "dispatch"))
        self.assertNotEqual(pathlib.Path(d).name, new)

    def test_parallel_sessions_never_cross(self):
        a = ctxstore.start_run(self.base, "sa", {"intent": "a"})
        b = ctxstore.start_run(self.base, "sb", {"intent": "b"})
        da, _ = telemetry_route.route(self.base, {"session_id": "sa"})
        db, _ = telemetry_route.route(self.base, {"session_id": "sb"})
        self.assertEqual((pathlib.Path(da).name, pathlib.Path(db).name), (a, b))

    def test_no_session_id_is_unattributed(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        self.assertEqual(telemetry_route.route(self.base, {}), (None, "no-session"))

    def test_a_legacy_run_named_after_the_session_still_routes(self):
        ctxstore.init_run(self.base, "s", {"intent": "legacy"})
        d, why = telemetry_route.route(self.base, {"session_id": "s"})
        self.assertEqual((pathlib.Path(d).name, why), ("s", "session"))

    def test_a_finished_run_receives_no_session_event(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        ctxstore.advance(self.base, "s", "OUTPUT", verdict="OK")
        self.assertEqual(telemetry_route.route(self.base, {"session_id": "s"}),
                         (None, "no-unfinished-run"))

    def test_a_weave_child_dispatch_binds_to_the_expected_child(self):
        root = ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        child = ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "node"})
        telemetry_route.expect(self.base, "s", "s/tasks/n1", "elite-coder")
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart",
                                           "session_id": "s", "agent_id": "ag-c",
                                           "agent_type": "elite-coder"}, {})
        d, why = telemetry_route.route(self.base, {"hook_event_name": "SubagentStop",
                                                   "session_id": "s", "agent_id": "ag-c"})
        self.assertEqual(d, os.path.join(self.base, child))
        self.assertNotEqual(pathlib.Path(d).name, root)

    def test_two_outstanding_expectations_make_a_start_unattributable(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "a"})
        ctxstore.start_run(self.base, "s/tasks/n2", {"intent": "b"})
        telemetry_route.expect(self.base, "s", "s/tasks/n1", "elite-coder")
        telemetry_route.expect(self.base, "s", "s/tasks/n2", "elite-coder")
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart",
                                           "session_id": "s", "agent_id": "ag-x",
                                           "agent_type": "elite-coder"}, {})
        d, why = telemetry_route.route(self.base, {"hook_event_name": "SubagentStop",
                                                   "session_id": "s", "agent_id": "ag-x"})
        self.assertIsNone(d)
        self.assertEqual(why, "ambiguous-dispatch")

    def test_unsafe_ids_are_refused(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        self.assertEqual(telemetry_route.route(self.base, {"session_id": "../x"})[0], None)
        self.assertEqual(telemetry_route.route(
            self.base, {"session_id": "s", "agent_id": "../../etc"})[1], "session")


class TestIngest(_Base):
    def test_ingest_writes_to_the_run_or_the_unattributed_sink(self):
        run = ctxstore.start_run(self.base, "s", {"intent": "a"})
        telemetry_route.ingest(self.base, {"session_id": "s"}, {"kind": "tool_call", "n": 1})
        self.assertEqual([l["n"] for l in self._lines(run)], [1])
        ctxstore.start_run(self.base, "s", {"intent": "b"})
        telemetry_route.ingest(self.base, {"session_id": "s"},
                               {"kind": "tool_call", "n": 2, "event": "PostToolUse",
                                "payload": {"untrusted_output": "secret"}})
        un = self._unattributed("s")
        self.assertEqual((un[0]["event"], un[0]["reason"]), ("PostToolUse", "ambiguous-session"))
        self.assertNotIn("secret", json.dumps(un))
        self.assertEqual([l["n"] for l in self._lines(run)], [1])


class TestReviewRoundOneA3(_Base):
    def _start(self, agent, sid="s", role="elite-coder"):
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart",
                                           "session_id": sid, "agent_id": agent,
                                           "agent_type": role}, {})

    def _where(self, agent, sid="s"):
        return telemetry_route.route(self.base, {"hook_event_name": "SubagentStop",
                                                 "session_id": sid, "agent_id": agent})

    def test_a_parallel_batch_never_binds_a_leftover_to_a_sibling(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        for n in ("n1", "n2", "n3"):
            ctxstore.start_run(self.base, "s/tasks/%s" % n, {"intent": n})
            telemetry_route.expect(self.base, "s", "s/tasks/%s" % n, "elite-coder")
        for a in ("a1", "a2", "a3"):
            self._start(a)
        self.assertEqual([self._where(a)[1] for a in ("a1", "a2", "a3")],
                         ["ambiguous-dispatch"] * 3)

    def test_sequential_node_dispatches_each_bind_to_the_node(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        child = ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "n1"})
        for a, role in (("scout", "context-scout"), ("coder", "elite-coder"),
                        ("critic", "correctness-critic")):
            telemetry_route.expect(self.base, "s", "s/tasks/n1", role)
            self._start(a, role=role)
            self.assertEqual(self._where(a)[0], os.path.join(self.base, child))

    def test_main_thread_events_during_a_node_phase_are_not_credited_to_the_root(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "n1"})
        self.assertEqual(telemetry_route.route(self.base, {"session_id": "s"}),
                         (None, "weave-node-phase"))

    def test_a_stale_expectation_from_an_earlier_root_is_dropped(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "n1"})
        telemetry_route.expect(self.base, "s", "s/tasks/n1", "elite-coder")
        ctxstore.advance(self.base, "s/tasks/n1", "OUTPUT", verdict="OK")
        ctxstore.advance(self.base, "s", "OUTPUT", verdict="OK")
        new = ctxstore.start_run(self.base, "s", {"intent": "next"})
        self._start("first")
        self.assertEqual(self._where("first"), (os.path.join(self.base, new), "dispatch"))

    def test_an_adopted_run_receives_the_adopting_sessions_events(self):
        rb = ctxstore.start_run(self.base, "sb", {"intent": "b"})
        ra = ctxstore.start_run(self.base, "sa", {"intent": "a"})
        ctxstore.activate_run(self.base, "sb", ra, adopt=True)
        d, why = telemetry_route.route(self.base, {"session_id": "sb"})
        self.assertEqual((d, why), (None, "ambiguous-session"))  # sb drives RB and RA
        ctxstore.advance(self.base, rb, "OUTPUT", verdict="OK")
        self.assertEqual(telemetry_route.route(self.base, {"session_id": "sb"})[0],
                         os.path.join(self.base, ra))
        # sa owns RA but sb adopted it: sa no longer drives it while that adoption stands.
        self.assertEqual(telemetry_route.route(self.base, {"session_id": "sa"}),
                         (None, "no-unfinished-run"))

    def test_a_planted_binding_to_another_sessions_run_is_refused(self):
        theirs = ctxstore.start_run(self.base, "other", {"intent": "x"})
        ctxstore.start_run(self.base, "s", {"intent": "mine"})
        d = pathlib.Path(self.base) / "sessions" / "s.telemetry"
        d.mkdir(parents=True)
        (d / "agents.json").write_text(json.dumps({"ag": theirs}))
        self.assertEqual(self._where("ag"), (None, "dispatch-not-driven"))

    def test_concurrent_starts_lose_no_binding(self):
        import sys
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        script = _ROOT / "scripts" / "telemetry_route.py"
        procs = [subprocess.Popen([sys.executable, "-I", str(script), "ingest", self.base],
                                  stdin=subprocess.PIPE, text=True)
                 for _ in range(8)]
        for i, pr in enumerate(procs):
            pr.stdin.write(json.dumps({"event": {"hook_event_name": "SubagentStart",
                                                 "session_id": "s", "agent_id": "ag%d" % i},
                                       "record": {}}))
            pr.stdin.close()
        for pr in procs:
            pr.wait(timeout=30)
        agents = json.loads((pathlib.Path(self.base) / "sessions" / "s.telemetry"
                             / "agents.json").read_text())
        self.assertEqual(sorted(agents), sorted("ag%d" % i for i in range(8)))

    def test_a_repository_with_no_runs_of_this_session_is_not_logged(self):
        pathlib.Path(self.base).mkdir()
        telemetry_route.ingest(self.base, {"session_id": "s"}, {"event": "PostToolUse"})
        self.assertFalse((pathlib.Path(self.base) / "sessions").exists())

    def test_symlinked_targets_are_never_followed(self):
        run = ctxstore.start_run(self.base, "s", {"intent": "a"})
        outside = self.cwd / "outside.jsonl"
        outside.write_text("")
        hooks = pathlib.Path(self.base) / run / "hooks.jsonl"
        hooks.unlink(missing_ok=True)   # start_run's own stage events (B10)
        hooks.symlink_to(outside)
        telemetry_route.ingest(self.base, {"session_id": "s"}, {"n": 1})
        self.assertEqual(outside.read_text(), "")

    def test_a_symlinked_session_dir_is_refused(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        ctxstore.start_run(self.base, "s", {"intent": "b"})
        elsewhere = self.cwd / "elsewhere"
        elsewhere.mkdir()
        (pathlib.Path(self.base) / "sessions" / "s.telemetry").symlink_to(elsewhere)
        telemetry_route.ingest(self.base, {"session_id": "s"}, {"n": 1})
        self.assertEqual(list(elsewhere.iterdir()), [])
        with self.assertRaises(ValueError):
            telemetry_route.expect(self.base, "s", "s", "elite-coder")

    def test_unsafe_keys_and_ids(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        for bad in ("..", "s/../x", "s/x/n1", "sessions"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                telemetry_route.expect(self.base, "s", bad, "elite-coder")
        with self.assertRaises(ValueError):
            telemetry_route.expect(self.base, "s", "s", "../role")
        self.assertEqual(telemetry_route.route(self.base, {"session_id": ".."})[1], "no-session")

    def test_timestamp_formats(self):
        p = telemetry_route._parse_ts
        self.assertEqual(p("2026-01-01T00:00:00Z"), p("2026-01-01T01:00:00+01:00"))
        self.assertEqual(p("2026-01-01T00:00:00.123456789Z"), p("2026-01-01T00:00:00Z"))
        self.assertEqual(p("1767225600"), 1767225600.0)
        self.assertEqual(p(1767225600000), 1767225600.0)
        for junk in (10 ** 400, "nonsense", True, None):
            self.assertIsNone(p(junk))

    def test_cli_main(self):
        import contextlib
        import io
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(telemetry_route.main(["expect", self.base, "s", "s", "elite-coder"]), 0)
            self.assertEqual(telemetry_route.main(["expect", self.base, "s", "../x", "elite-coder"]), 1)
            self.assertEqual(telemetry_route.main(["bogus"]), 2)
        self.assertIn("usage:", err.getvalue())


class TestReviewRoundTwoA3(_Base):
    def _start(self, agent, role, sid="s"):
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart", "session_id": sid,
                                           "agent_id": agent, "agent_type": role}, {})

    def _where(self, agent, sid="s"):
        return telemetry_route.route(self.base, {"hook_event_name": "SubagentStop",
                                                 "session_id": sid, "agent_id": agent})

    def test_a_declaration_that_never_started_cannot_capture_another_role(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/A", {"intent": "a"})
        telemetry_route.expect(self.base, "s", "s/tasks/A", "elite-coder")
        self._start("integ", "integration-critic")
        self.assertEqual(self._where("integ"), (None, "ambiguous-dispatch"))
        self.assertEqual(self._lines(ctxstore.active_run_id(self.base, "s") + "/tasks/A"), [])

    def test_one_stale_declaration_never_blocks_later_starts_forever(self):
        root = ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/A", {"intent": "a"})
        ctxstore.start_run(self.base, "s/tasks/B", {"intent": "b"})
        telemetry_route.expect(self.base, "s", "s/tasks/A", "elite-coder")
        telemetry_route.expect(self.base, "s", "s/tasks/B", "elite-coder")   # B never starts
        ctxstore.advance(self.base, "s/tasks/B", "OUTPUT", verdict="UNVERIFIED")
        self._start("a-coder", "elite-coder")
        self.assertEqual(self._where("a-coder")[0], os.path.join(self.base, root, "tasks", "A"))

    def test_expired_declarations_are_dropped(self):
        from unittest import mock
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/A", {"intent": "a"})
        telemetry_route.expect(self.base, "s", "s/tasks/A", "elite-coder")
        with mock.patch.object(telemetry_route.time, "time",
                               return_value=time.time() + telemetry_route.EXPECT_TTL_S + 5):
            self._start("late", "elite-coder")
        self.assertEqual(self._where("late"), (None, "ambiguous-dispatch"))

    def test_an_undeclared_start_during_a_node_phase_is_never_the_roots(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        ctxstore.start_run(self.base, "s/tasks/A", {"intent": "a"})
        self._start("u1", "elite-coder")
        self.assertEqual(self._where("u1"), (None, "ambiguous-dispatch"))

    def test_a_stranger_session_leaves_no_state(self):
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        self._start("g0", "elite-coder", sid="stranger")
        self.assertFalse((pathlib.Path(self.base) / "sessions" / "stranger.telemetry").exists())

    def test_symlinked_tasks_and_base_are_never_written_through(self):
        root = ctxstore.start_run(self.base, "s", {"intent": "weave"}, machine="weave")
        outside = self.cwd / "outside"
        (outside / "A").mkdir(parents=True)
        (outside / "A" / "state.json").write_text(json.dumps({"current_state": "CODED"}))
        (pathlib.Path(self.base) / root / "tasks").symlink_to(outside)
        d = pathlib.Path(self.base) / "sessions" / "s.telemetry"
        d.mkdir(parents=True)
        (d / "agents.json").write_text(json.dumps({"ag": root + "/tasks/A"}))
        telemetry_route.ingest(self.base, {"session_id": "s", "agent_id": "ag"}, {"n": 1})
        self.assertFalse((outside / "A" / "hooks.jsonl").exists())
        other = self.cwd / "other"
        other.mkdir()
        link = self.cwd / "linked-atlas"
        link.symlink_to(pathlib.Path(self.base))
        self.assertEqual(telemetry_route.ingest(str(link), {"session_id": "s"}, {"n": 2}), "no-base")

    def test_concurrent_binds_lose_nothing_even_when_slow(self):
        import threading
        from unittest import mock
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        real = telemetry_route._read_json

        def slow(path):
            data = real(path)
            time.sleep(0.02)
            return data

        with mock.patch.object(telemetry_route, "_read_json", side_effect=slow):
            threads = [threading.Thread(target=self._start, args=("ag%d" % i, "elite-coder"))
                       for i in range(8)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
        agents = json.loads((pathlib.Path(self.base) / "sessions" / "s.telemetry"
                             / "agents.json").read_text())
        self.assertEqual(len(agents), 8)

    def test_the_unattributed_sink_is_capped(self):
        from unittest import mock
        ctxstore.start_run(self.base, "s", {"intent": "a"})
        ctxstore.start_run(self.base, "s", {"intent": "b"})
        with mock.patch.object(telemetry_route, "UNATTRIBUTED_CAP_BYTES", 200):
            for i in range(20):
                telemetry_route.ingest(self.base, {"session_id": "s"},
                                       {"event": "PostToolUse", "tool_name": "x" * 1000})
        p = pathlib.Path(self.base) / "sessions" / "s.telemetry" / "unattributed.jsonl"
        self.assertLess(p.stat().st_size, 600)


class TestHookUsesTheRouter(_Base):
    def _run_hook(self, event):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.pop("KIMI_ATLAS_NO_HOOK", None)
        return subprocess.run(["sh", str(_HOOK)], input=json.dumps(event), env=env,
                              capture_output=True, text=True)

    def test_the_hook_never_selects_by_mtime(self):
        text = _HOOK.read_text(encoding="utf-8")
        self.assertNotIn("-nt", text)
        self.assertIn('python3 -I "$ROOT/scripts/telemetry_route.py"', text)

    def test_a_late_event_from_an_old_run_is_not_written_to_the_new_one(self):
        old = ctxstore.start_run(self.base, "s", {"intent": "a"})
        self._run_hook({"hook_event_name": "SubagentStart", "session_id": "s",
                        "agent_id": "ag-1", "cwd": str(self.cwd)})
        new = ctxstore.start_run(self.base, "s", {"intent": "b"})
        r = self._run_hook({"hook_event_name": "SubagentStop", "session_id": "s", "agent_id": "ag-1",
                            "last_assistant_message": "done", "cwd": str(self.cwd)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._lines(new), [])
        self.assertTrue(any(l.get("event") == "SubagentStop" for l in self._lines(old)))

    def test_the_hook_routes_a_root_tool_call_to_the_sessions_run(self):
        run = ctxstore.start_run(self.base, "s", {"intent": "a"})
        r = self._run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash", "session_id": "s",
                            "cwd": str(self.cwd), "tool_response": {"stdout": "ok"}})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([l["kind"] for l in self._lines(run)], ["tool_call"])

    def test_gate_inputs_are_untouched_by_telemetry(self):
        """Telemetry stays advisory: the hook never writes state.json or log.jsonl."""
        run = ctxstore.start_run(self.base, "s", {"intent": "a"})
        # B10: start_run itself writes log.jsonl (INIT, INTENT_CAPTURED); the hook must
        # leave both gate inputs byte-identical.
        before = {n: (pathlib.Path(self.base) / run / n).read_bytes()
                  for n in ("state.json", "log.jsonl")}
        self._run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash", "session_id": "s",
                        "cwd": str(self.cwd)})
        after = {n: (pathlib.Path(self.base) / run / n).read_bytes() for n in before}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
