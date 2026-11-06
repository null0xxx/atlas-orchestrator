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

    def _lines(self, run_id):
        p = pathlib.Path(self.base) / run_id / "hooks.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def _unattributed(self, sid):
        p = pathlib.Path(self.base) / "sessions" / ("%s.unattributed.jsonl" % sid)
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
        root = ctxstore.start_run(self.base, "s", {"intent": "weave"})
        child = ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "node"})
        telemetry_route.expect(self.base, "s", "s/tasks/n1")
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart",
                                           "session_id": "s", "agent_id": "ag-c"}, {})
        d, why = telemetry_route.route(self.base, {"hook_event_name": "SubagentStop",
                                                   "session_id": "s", "agent_id": "ag-c"})
        self.assertEqual(d, os.path.join(self.base, child))
        self.assertNotEqual(pathlib.Path(d).name, root)

    def test_two_outstanding_expectations_make_a_start_unattributable(self):
        ctxstore.start_run(self.base, "s", {"intent": "weave"})
        ctxstore.start_run(self.base, "s/tasks/n1", {"intent": "a"})
        ctxstore.start_run(self.base, "s/tasks/n2", {"intent": "b"})
        telemetry_route.expect(self.base, "s", "s/tasks/n1")
        telemetry_route.expect(self.base, "s", "s/tasks/n2")
        telemetry_route.ingest(self.base, {"hook_event_name": "SubagentStart",
                                           "session_id": "s", "agent_id": "ag-x"}, {})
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
        telemetry_route.ingest(self.base, {"session_id": "s"}, {"kind": "tool_call", "n": 2})
        un = self._unattributed("s")
        self.assertEqual((un[0]["record"]["n"], un[0]["reason"]), (2, "ambiguous-session"))
        self.assertEqual([l["n"] for l in self._lines(run)], [1])


class TestHookUsesTheRouter(_Base):
    def _run_hook(self, event):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.pop("KIMI_ATLAS_NO_HOOK", None)
        return subprocess.run(["sh", str(_HOOK)], input=json.dumps(event), env=env,
                              capture_output=True, text=True)

    def test_the_hook_never_selects_by_mtime(self):
        text = _HOOK.read_text(encoding="utf-8")
        self.assertNotIn("-nt", text)
        self.assertIn("telemetry_route.py", text)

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
        before = {n: (pathlib.Path(self.base) / run / n).read_bytes()
                  for n in ("state.json",)}
        self._run_hook({"hook_event_name": "PostToolUse", "tool_name": "Bash", "session_id": "s",
                        "cwd": str(self.cwd)})
        after = {n: (pathlib.Path(self.base) / run / n).read_bytes() for n in before}
        self.assertEqual(before, after)
        self.assertFalse((pathlib.Path(self.base) / run / "log.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
