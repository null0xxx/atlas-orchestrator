# tests/test_run_identity.py — A1 (#29): one request, one run; the session only
# OWNS runs, it never IS one.
#
# Before A1 the run id WAS the session id, so a new `/atlas` request in a session
# that still held an interrupted run was absorbed into that run (W3-03), and an
# identical retry after a finished run was a silent no-op with no refine budget
# (W3-07). `RunLedger.start_run` now mints a fresh `run_id` per request, records
# the `owner_session_id`, and points the session's ACTIVE handle at it, so every
# `ctxstore.*(".atlas", "$ATLAS_SESSION_ID", ...)` site keeps addressing the run
# the current request started — while earlier runs stay where they were, byte for
# byte. Legacy run directories (run id == session id) keep resolving as before.
import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from scripts import activation_contract, ctxstore, dispatchlog
from scripts.run_ledger import RunLedger

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _packet(intent, baseline="aaa"):
    return {"intent": intent, "success_criteria": ["a"], "scope_paths": ["."],
            "verify_cmd": "true", "baseline_sha": baseline}


def _snapshot(directory: pathlib.Path) -> dict:
    return {str(p.relative_to(directory)): p.read_bytes()
            for p in sorted(directory.rglob("*")) if p.is_file()}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = os.path.join(self._tmp.name, ".atlas")
        self.sid = "session-abc"

    def finish(self, key):
        for stage in ("INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED",
                      "VERIFIED", "OUTPUT"):
            ctxstore.advance(self.base, key, stage)


class TestEachRequestGetsItsOwnRun(_Base):
    def test_start_run_mints_a_run_id_distinct_from_the_session(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet("review 1"))
        self.assertNotEqual(run_id, self.sid)
        self.assertTrue(ctxstore.valid_run_id(run_id))
        st = ctxstore.get_state(self.base, self.sid)
        self.assertEqual(st["run_id"], run_id)
        self.assertEqual(st["owner_session_id"], self.sid)
        self.assertEqual(ctxstore.active_run_id(self.base, self.sid), run_id)
        self.assertTrue((pathlib.Path(self.base) / run_id / "state.json").is_file())

    def test_a_new_request_beside_an_interrupted_run_leaves_it_untouched(self):
        first = ctxstore.start_run(self.base, self.sid, _packet("review 1"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        ctxstore.write_artifact(self.base, self.sid, "context.json", {"k": 1})
        first_dir = pathlib.Path(self.base) / first
        before = _snapshot(first_dir)

        second = ctxstore.start_run(self.base, self.sid, _packet("review 2", "bbb"))

        self.assertNotEqual(first, second)
        self.assertEqual(_snapshot(first_dir), before)
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "review 2")
        self.assertEqual(ctxstore.get_state(self.base, first)["intent"], "review 1")
        self.assertEqual(ctxstore.get_state(self.base, first)["current_state"],
                         "INTENT_CAPTURED")

    def test_an_identical_retry_after_a_finished_run_is_a_fresh_run(self):
        first = ctxstore.start_run(self.base, self.sid, _packet("review 1"))
        self.finish(self.sid)
        ctxstore.advance(self.base, self.sid, "REFINE")
        second = ctxstore.start_run(self.base, self.sid, _packet("review 1"))
        self.assertNotEqual(first, second)
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.sid), 0)
        # B10: a fresh run comes back with its intent captured, and nothing of the first.
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["current_state"], "INTENT_CAPTURED")
        log = pathlib.Path(ctxstore.run_dir(self.base, self.sid), "log.jsonl").read_text()
        self.assertEqual([json.loads(ln)["stage"] for ln in log.splitlines()],
                         ["INIT", "INTENT_CAPTURED"])

    def test_run_ids_never_collide_within_one_session(self):
        ids = {ctxstore.start_run(self.base, self.sid, _packet("r%d" % i))
               for i in range(20)}
        self.assertEqual(len(ids), 20)

    def test_an_unsafe_session_id_is_refused(self):
        for bad in ("../x", "", ".", "a/b", "-x"):
            with self.assertRaises(ValueError):
                ctxstore.start_run(self.base, bad, _packet("r"))


class TestLegacyRunsKeepResolving(_Base):
    def test_a_legacy_directory_is_owned_by_its_own_id(self):
        ctxstore.init_run(self.base, self.sid, _packet("legacy"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        st = ctxstore.get_state(self.base, self.sid)
        self.assertEqual(ctxstore.run_owner(st, self.sid), self.sid)
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))
        self.assertEqual(ctxstore.run_dir(self.base, self.sid),
                         str(pathlib.Path(self.base) / self.sid))

    def test_a_new_request_beside_a_legacy_interrupted_run_leaves_it_untouched(self):
        ctxstore.init_run(self.base, self.sid, _packet("legacy"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        legacy_dir = pathlib.Path(self.base) / self.sid
        before = _snapshot(legacy_dir)
        new = ctxstore.start_run(self.base, self.sid, _packet("new"))
        self.assertEqual(_snapshot(legacy_dir), before)
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["run_id"], new)
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "new")

    def test_owner_of_a_new_run_is_its_session(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet("r"))
        self.assertEqual(ctxstore.run_owner(ctxstore.get_state(self.base, run_id), run_id),
                         self.sid)


class TestTheActivePointerIsNotTrustedBlindly(_Base):
    def _pointer(self):
        return pathlib.Path(self.base) / "sessions" / ("%s.json" % self.sid)

    def test_a_pointer_naming_an_unsafe_run_id_is_ignored(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        self._pointer().write_text(json.dumps({"active_run_id": "../../etc"}))
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))

    def test_a_symlinked_pointer_is_ignored(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet("r"))
        real = pathlib.Path(self._tmp.name) / "elsewhere.json"
        real.write_text(json.dumps({"active_run_id": run_id}))
        self._pointer().unlink()
        self._pointer().symlink_to(real)
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))

    def test_a_pointer_to_a_symlinked_run_dir_is_ignored(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        target = pathlib.Path(self._tmp.name) / "outside"
        target.mkdir()
        (pathlib.Path(self.base) / "r-planted").symlink_to(target)
        self._pointer().write_text(json.dumps({"active_run_id": "r-planted"}))
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))

    def test_a_symlinked_sessions_dir_is_ignored_on_read(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet("r"))
        sessions = pathlib.Path(self.base) / "sessions"
        moved = pathlib.Path(self._tmp.name) / "sessions-elsewhere"
        sessions.rename(moved)
        sessions.symlink_to(moved)
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))
        self.assertNotEqual(ctxstore.run_dir(self.base, self.sid),
                            str(pathlib.Path(self.base) / run_id))

    def test_the_reserved_name_is_never_a_session_or_a_run(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        with self.assertRaises(ValueError):
            ctxstore.start_run(self.base, "sessions", _packet("r"))
        self.assertIsNone(ctxstore.active_run_id(self.base, "sessions"))
        self._pointer().write_text(json.dumps({"active_run_id": "sessions"}))
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))

    def test_the_reserved_name_is_refused_in_any_letter_case(self):
        # On a case-insensitive filesystem `Sessions` IS the pointer directory, so the
        # reserved-name guard compares casefolded (#68 refine).
        r1 = ctxstore.start_run(self.base, self.sid, _packet("r"))
        ctxstore.start_run(self.base, "%s/tasks/n1" % self.sid, _packet("node"))
        for name in ("Sessions", "SESSIONS", "sesSions"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    ctxstore.start_run(self.base, name, _packet("r"))
                with self.assertRaises(ValueError):
                    ctxstore.start_run(self.base, "%s/tasks/n1" % name, _packet("node"))
                with self.assertRaises(ValueError):
                    ctxstore.activate_run(self.base, name, r1)
                with self.assertRaises(ValueError):
                    ctxstore.activate_run(self.base, self.sid, name)
                self.assertFalse(
                    (pathlib.Path(self.base) / "sessions" / ("%s.json" % name)).exists())
        self.assertEqual(ctxstore.active_run_id(self.base, self.sid), r1)


    def test_confined_artifact_writes_still_work_through_the_session_handle(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet("r"))
        p = ctxstore.write_artifact_confined(self.base, self.sid, "x.json", {"a": 1})
        self.assertEqual(p.parent.name, run_id)


class TestStartRunValidatesBeforeWriting(_Base):
    """validate -> write: a refused start leaves no orphan run behind."""

    def _runs(self):
        return sorted(p.name for p in pathlib.Path(self.base).glob("r-*"))

    def test_a_symlinked_sessions_dir_refuses_without_creating_a_run(self):
        pathlib.Path(self.base).mkdir(parents=True)
        elsewhere = pathlib.Path(self._tmp.name) / "elsewhere"
        elsewhere.mkdir()
        (pathlib.Path(self.base) / "sessions").symlink_to(elsewhere)
        with self.assertRaises(ctxstore.SessionPointerError):
            ctxstore.start_run(self.base, self.sid, _packet("r"))
        self.assertEqual(self._runs(), [])
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_symlinked_run_base_refuses_without_creating_a_run(self):
        elsewhere = pathlib.Path(self._tmp.name) / "elsewhere"
        elsewhere.mkdir()
        pathlib.Path(self.base).symlink_to(elsewhere)
        with self.assertRaises(ctxstore.SessionPointerError):
            ctxstore.start_run(self.base, self.sid, _packet("r"))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_an_unsafe_session_id_creates_nothing(self):
        with self.assertRaises(ValueError):
            ctxstore.start_run(self.base, "../x", _packet("r"))
        self.assertFalse(pathlib.Path(self.base).exists())

    def test_a_pointer_path_that_is_a_directory_refuses(self):
        (pathlib.Path(self.base) / "sessions" / ("%s.json" % self.sid)).mkdir(parents=True)
        with self.assertRaises(ctxstore.SessionPointerError):
            ctxstore.start_run(self.base, self.sid, _packet("r"))
        self.assertEqual(self._runs(), [])


class TestFinalStatusIsPersisted(_Base):
    def test_output_with_ok_records_verified(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        for stage in ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED"):
            ctxstore.advance(self.base, self.sid, stage)
        ctxstore.advance(self.base, self.sid, "OUTPUT", verdict="OK")
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["final_status"], "VERIFIED")

    def test_output_with_unverified_records_unverified(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        ctxstore.advance(self.base, self.sid, "OUTPUT", verdict="UNVERIFIED", cancelled=True)
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["final_status"], "UNVERIFIED")

    def test_output_without_a_known_verdict_records_unverified(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        ctxstore.advance(self.base, self.sid, "OUTPUT", verdict="something-else")
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["final_status"], "UNVERIFIED")


class TestWeaveRootAndChildren(_Base):
    def test_children_get_distinct_ids_and_record_their_root(self):
        root = ctxstore.start_run(self.base, self.sid, _packet("weave"))
        ctxstore.init_run(self.base, "%s/tasks/n1" % self.sid, _packet("node 1"))
        ctxstore.init_run(self.base, "%s/tasks/n2" % self.sid, _packet("node 2"))
        c1 = ctxstore.get_state(self.base, "%s/tasks/n1" % self.sid)
        c2 = ctxstore.get_state(self.base, "%s/tasks/n2" % self.sid)
        self.assertEqual(c1["run_id"], "%s/tasks/n1" % root)
        self.assertEqual(c2["run_id"], "%s/tasks/n2" % root)
        self.assertNotEqual(c1["run_id"], root)
        self.assertEqual(c1["parent_run_id"], root)
        self.assertEqual(c1["owner_session_id"], self.sid)
        self.assertTrue((pathlib.Path(self.base) / root / "tasks" / "n1" / "state.json").is_file())

    def test_a_new_request_beside_an_interrupted_weave_leaves_it_and_its_children(self):
        root = ctxstore.start_run(self.base, self.sid, _packet("weave"))
        ctxstore.init_run(self.base, "%s/tasks/n1" % self.sid, _packet("node 1"))
        ctxstore.advance(self.base, "%s/tasks/n1" % self.sid, "INTENT_CAPTURED")
        weave_dir = pathlib.Path(self.base) / root
        before = _snapshot(weave_dir)
        new_root = ctxstore.start_run(self.base, self.sid, _packet("weave 2"))
        self.assertNotEqual(new_root, root)
        self.assertEqual(_snapshot(weave_dir), before)
        self.assertFalse(ctxstore.run_dir(self.base, "%s/tasks/n1" % self.sid)
                         .startswith(str(weave_dir)))


class TestWeaveNodeInitThroughStartRun(_Base):
    """B1: the inner atlas INIT of a weave node calls start_run with the node key;
    that must create the child under the root and must NEVER move the pointer."""

    def test_start_run_on_a_node_key_creates_the_child_and_keeps_the_pointer(self):
        root = ctxstore.start_run(self.base, self.sid, _packet("weave"))
        child = ctxstore.start_run(self.base, "%s/tasks/n1" % self.sid, _packet("node 1"))
        self.assertEqual(child, "%s/tasks/n1" % root)
        self.assertEqual(ctxstore.active_run_id(self.base, self.sid), root)
        st = ctxstore.get_state(self.base, "%s/tasks/n1" % self.sid)
        self.assertEqual((st["run_id"], st["parent_run_id"], st["owner_session_id"]),
                         (child, root, self.sid))
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "weave")

    def test_a_node_key_with_an_unsafe_component_is_refused(self):
        ctxstore.start_run(self.base, self.sid, _packet("weave"))
        with self.assertRaises(ValueError):
            ctxstore.start_run(self.base, "%s/../x" % self.sid, _packet("node"))

    def test_a_child_addressed_by_its_real_root_id_records_parent_and_owner(self):
        root = ctxstore.start_run(self.base, self.sid, _packet("weave"))
        ctxstore.init_run(self.base, "%s/tasks/n2" % root, _packet("node 2"))
        st = ctxstore.get_state(self.base, "%s/tasks/n2" % root)
        self.assertEqual((st["parent_run_id"], st["owner_session_id"]), (root, self.sid))


class TestNodeLedgerHelpersAcceptTheNodeKey(_Base):
    """#68: every ledger helper accepts the node key ``start_run`` creates.

    A started weave node used to end with no dispatch records, no activation
    record and no changed-path list, because each of those writers guarded with the
    single-component ``valid_run_id``. Each must now land in the node's own directory
    under its root run and leave the root run's own ledger alone.
    """

    def setUp(self):
        super().setUp()
        self.root = ctxstore.start_run(self.base, self.sid, _packet("weave"), machine="weave")
        self.key = "%s/tasks/n1" % self.sid
        ctxstore.start_run(self.base, self.key, _packet("node 1"))
        self.root_dir = pathlib.Path(self.base) / self.root
        self.node_dir = self.root_dir / "tasks" / "n1"

    def _entry(self):
        return {"skill": "tdd", "stage": "CODED", "role": "elite-coder",
                "dispatch_id": "coder-pass-0", "trigger": "feature default",
                "status": "SELECTED", "details": {"assigned_id": "coder-pass-0"}}

    def test_dispatchlog_record_lands_in_the_node_dir(self):
        entry = dispatchlog.record(self.base, self.key, "context-scout", "flash", "d-1",
                                   "antigravity", assigned_id="scout-grounded-1")
        self.assertEqual((entry["seq"], entry["stage"]), (1, "INTENT_CAPTURED"))
        on_disk = json.loads((self.node_dir / dispatchlog.ARTIFACT).read_text(encoding="utf-8"))
        self.assertEqual([r["dispatch_id"] for r in on_disk], ["d-1"])
        self.assertEqual(dispatchlog.load(self.base, self.key), on_disk)
        self.assertFalse((self.root_dir / dispatchlog.ARTIFACT).exists())
        self.assertEqual(dispatchlog.load(self.base, self.sid), [])

    def test_root_dispatches_json_is_untouched_by_a_node_record(self):
        dispatchlog.record(self.base, self.sid, "planner", "pro", "root-1", "antigravity")
        before = (self.root_dir / dispatchlog.ARTIFACT).read_bytes()
        dispatchlog.record(self.base, self.key, "planner", "pro", "node-1", "antigravity")
        self.assertEqual((self.root_dir / dispatchlog.ARTIFACT).read_bytes(), before)
        self.assertEqual([r["dispatch_id"] for r in dispatchlog.load(self.base, self.key)], ["node-1"])

    def test_dispatchlog_cli_records_for_a_started_node(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dispatchlog.main(["record", self.base, self.key, "--role", "context-scout",
                                   "--host", "claude", "--assign"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("DISPATCH_RECORDED", out.getvalue())
        self.assertTrue((self.node_dir / dispatchlog.ARTIFACT).is_file())
        self.assertFalse((self.root_dir / dispatchlog.ARTIFACT).exists())

    def test_activation_record_and_load_round_trip_for_a_node(self):
        self.assertTrue(activation_contract.record_activation(
            self.base, self.key, "selected", self._entry()))
        ledger = activation_contract.load_activations(self.base, self.key)
        self.assertEqual([e["dispatch_id"] for e in ledger["selected"]], ["coder-pass-0"])
        self.assertEqual((ledger["loaded"], ledger["claimed"], ledger["observed"]), ([], [], []))
        self.assertTrue((self.node_dir / "activations.json").is_file())
        self.assertFalse((self.root_dir / "activations.json").exists())
        self.assertEqual(activation_contract.load_activations(self.base, self.sid)["selected"], [])

    def test_activation_helpers_still_refuse_a_malformed_key(self):
        for key in ("%s/tasks/n1/x" % self.sid, "%s/jobs/n1" % self.sid, "%s/tasks/.." % self.sid,
                    "sessions/tasks/n1", "../tasks/n1"):
            with self.subTest(key=key):
                self.assertFalse(activation_contract.record_activation(
                    self.base, key, "selected", self._entry()))
                self.assertEqual(activation_contract.load_activations(self.base, key)["selected"], [])

    def test_full_paths_json_lands_in_the_node_dir(self):
        p = ctxstore.write_artifact_confined(self.base, self.key, "full_paths.json", ["calc.py"])
        self.assertEqual(p, (self.node_dir / "full_paths.json").resolve())
        self.assertEqual(ctxstore.read_artifact(self.base, self.key, "full_paths.json"), ["calc.py"])
        self.assertFalse((self.root_dir / "full_paths.json").exists())

    def test_downgrade_final_status_accepts_a_finished_node(self):
        self.finish(self.key)
        st = ctxstore.downgrade_final_status(self.base, self.key, "evidence missing", "stop")
        self.assertEqual(st["final_status"], "UNVERIFIED")
        on_disk = json.loads((self.node_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["final_status_override"]["by"], "stop")
        self.assertNotIn("final_status_override", ctxstore.get_state(self.base, self.sid))

    def test_downgrade_final_status_refuses_a_malformed_key(self):
        self.finish(self.key)
        for key in ("%s/tasks/n1/x" % self.sid, "%s/other/n1" % self.sid, "%s/tasks" % self.sid):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "unsafe run_id"):
                ctxstore.downgrade_final_status(self.base, key, "r", "w")

    def _plant_finished_node_outside(self):
        """Move the finished node out of the run dir and return ``(outside, its bytes)``.

        ``outside`` is a tasks-shaped directory holding ``n1/`` with a terminal
        state file: what a planted symlink would have to lead to for the downgrade
        to write there (#68 S1).
        """
        self.finish(self.key)
        outside = pathlib.Path(self._tmp.name, "outside")
        outside.mkdir()
        os.rename(self.root_dir / "tasks", outside / "tasks")
        return outside / "tasks", _snapshot(outside)

    def test_downgrade_refuses_a_symlinked_tasks_dir_and_writes_nothing_outside(self):
        planted, before = self._plant_finished_node_outside()
        os.symlink(planted, self.root_dir / "tasks")
        with self.assertRaisesRegex(ValueError, "symlinked run dir"):
            ctxstore.downgrade_final_status(self.base, self.key, "evidence missing", "stop")
        self.assertEqual(_snapshot(planted.parent), before)
        self.assertNotIn("final_status_override", ctxstore.get_state(self.base, self.sid))

    def test_downgrade_refuses_a_symlinked_node_dir_and_writes_nothing_outside(self):
        planted, before = self._plant_finished_node_outside()
        (self.root_dir / "tasks").mkdir()
        os.symlink(planted / "n1", self.root_dir / "tasks" / "n1")
        with self.assertRaisesRegex(ValueError, "symlinked run dir"):
            ctxstore.downgrade_final_status(self.base, self.key, "evidence missing", "stop")
        self.assertEqual(_snapshot(planted.parent), before)

    def test_downgrade_refuses_a_symlinked_root_run_dir(self):
        """Addressed by the real root id, a symlinked root run dir is refused outright."""
        self.finish(self.key)
        moved = pathlib.Path(self._tmp.name, "moved-root")
        os.rename(self.root_dir, moved)
        os.symlink(moved, self.root_dir)
        before = _snapshot(moved)
        with self.assertRaisesRegex(ValueError, "symlinked run dir"):
            ctxstore.downgrade_final_status(self.base, self.root + "/tasks/n1", "r", "w")
        self.assertEqual(_snapshot(moved), before)

    def test_downgrade_refuses_a_symlinked_event_log_before_writing_state(self):
        self.finish(self.key)
        outside = pathlib.Path(self._tmp.name, "planted.jsonl")
        outside.write_text("", encoding="utf-8")
        hooks = self.node_dir / "hooks.jsonl"
        hooks.unlink(missing_ok=True)
        os.symlink(outside, hooks)
        state_before = (self.node_dir / "state.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "symlinked path component"):
            ctxstore.downgrade_final_status(self.base, self.key, "r", "w")
        self.assertEqual(outside.read_text(encoding="utf-8"), "")
        self.assertEqual((self.node_dir / "state.json").read_bytes(), state_before)

    def test_downgrade_refuses_an_event_log_symlinked_after_the_walk(self):
        """A symlink planted at the event log after the confined walk still gets nothing.

        The walk passes on a regular path; the swap lands between it and the append,
        which is what a concurrent writer in the run dir could do. The O_NOFOLLOW open
        refuses it before the state write, so neither file changes.
        """
        self.finish(self.key)
        outside = pathlib.Path(self._tmp.name, "planted.jsonl")
        outside.write_text("", encoding="utf-8")
        hooks = self.node_dir / "hooks.jsonl"
        hooks.unlink(missing_ok=True)
        state_before = (self.node_dir / "state.json").read_bytes()
        walk = RunLedger._confined_artifact

        def walk_then_swap(base, run_id, name):
            path = walk(base, run_id, name)
            if name == "hooks.jsonl":
                os.symlink(outside, path)
            return path

        with mock.patch.object(RunLedger, "_confined_artifact", staticmethod(walk_then_swap)), \
                self.assertRaises(OSError):
            ctxstore.downgrade_final_status(self.base, self.key, "r", "w")
        self.assertEqual(outside.read_text(encoding="utf-8"), "")
        self.assertEqual((self.node_dir / "state.json").read_bytes(), state_before)


class TestResumeActivatesTheSelectedRun(_Base):
    """M1/M2: resuming a run that is not the session's newest must address THAT run."""

    def test_resuming_an_older_interrupted_run_never_writes_into_the_newer_one(self):
        r1 = ctxstore.start_run(self.base, self.sid, _packet("first"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        r2 = ctxstore.start_run(self.base, self.sid, _packet("second"))
        self.finish(self.sid)
        r2_before = _snapshot(pathlib.Path(self.base) / r2)
        self.assertEqual(ctxstore.activate_run(self.base, self.sid, r1), r1)
        ctxstore.write_artifact(self.base, self.sid, "context.json", {"k": 1})
        ctxstore.advance(self.base, self.sid, "TRIAGED")
        self.assertEqual(_snapshot(pathlib.Path(self.base) / r2), r2_before)
        self.assertEqual(ctxstore.get_state(self.base, r1)["current_state"], "TRIAGED")
        self.assertTrue((pathlib.Path(self.base) / r1 / "context.json").is_file())

    def test_a_legacy_run_stays_reachable_after_a_later_request(self):
        ctxstore.init_run(self.base, self.sid, _packet("legacy"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        legacy_dir = pathlib.Path(self.base) / self.sid
        new = ctxstore.start_run(self.base, self.sid, _packet("new"))
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["run_id"], new)
        ctxstore.activate_run(self.base, self.sid, self.sid)
        self.assertEqual(ctxstore.run_dir(self.base, self.sid), str(legacy_dir))
        self.assertEqual(ctxstore.get_state(self.base, self.sid)["intent"], "legacy")

    def test_activating_a_finished_run_is_refused(self):
        r1 = ctxstore.start_run(self.base, self.sid, _packet("first"))
        self.finish(self.sid)
        ctxstore.start_run(self.base, self.sid, _packet("second"))
        with self.assertRaises(ValueError):
            ctxstore.activate_run(self.base, self.sid, r1)

    def test_activating_another_sessions_run_needs_explicit_adoption(self):
        other = ctxstore.start_run(self.base, "other-session", _packet("theirs"))
        with self.assertRaises(PermissionError):
            ctxstore.activate_run(self.base, self.sid, other)
        self.assertEqual(ctxstore.activate_run(self.base, self.sid, other, adopt=True), other)
        self.assertEqual(ctxstore.get_state(self.base, other)["owner_session_id"], "other-session")

    def test_activating_a_missing_or_unsafe_run_is_refused(self):
        for bad in ("r-missing", "../x", "a/b"):
            with self.assertRaises(ValueError):
                ctxstore.activate_run(self.base, self.sid, bad)


class TestLedgerLinesCarryTheRealRunId(_Base):
    """m1: two runs in one session must not share a run_id in their primary logs."""

    def test_log_lines_record_the_resolved_run_id(self):
        r1 = ctxstore.start_run(self.base, self.sid, _packet("a"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        r2 = ctxstore.start_run(self.base, self.sid, _packet("b"))
        ctxstore.advance(self.base, self.sid, "INTENT_CAPTURED")
        ids = {r: {rec["run_id"] for rec in ctxstore._iter_log_records(self.base, r)}
               for r in (r1, r2)}
        self.assertEqual(ids, {r1: {r1}, r2: {r2}})


class TestReviewRoundTwo(_Base):
    """Findings from the 88f0e04 verification review."""

    def test_a_pointer_to_a_symlinked_run_dir_with_state_is_ignored(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        target = pathlib.Path(self._tmp.name) / "outside"
        target.mkdir()
        (target / "state.json").write_text("{}")
        (pathlib.Path(self.base) / "r-planted").symlink_to(target)
        (pathlib.Path(self.base) / "sessions" / ("%s.json" % self.sid)).write_text(
            json.dumps({"active_run_id": "r-planted"}))
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))

    def test_a_pointer_naming_a_nested_path_is_ignored(self):
        ctxstore.start_run(self.base, self.sid, _packet("r"))
        nested = pathlib.Path(self.base) / "a" / "b"
        nested.mkdir(parents=True)
        (nested / "state.json").write_text("{}")
        (pathlib.Path(self.base) / "sessions" / ("%s.json" % self.sid)).write_text(
            json.dumps({"active_run_id": "a/b"}))
        self.assertIsNone(ctxstore.active_run_id(self.base, self.sid))

    def test_activate_refuses_a_symlinked_run_dir(self):
        target = pathlib.Path(self._tmp.name) / "outside"
        target.mkdir()
        (target / "state.json").write_text(json.dumps({"current_state": "INIT",
                                                        "owner_session_id": self.sid}))
        pathlib.Path(self.base).mkdir(parents=True)
        (pathlib.Path(self.base) / "r-planted").symlink_to(target)
        with self.assertRaises(ValueError):
            ctxstore.activate_run(self.base, self.sid, "r-planted")

    def test_activate_refuses_a_symlinked_pointer_dir(self):
        r1 = ctxstore.start_run(self.base, self.sid, _packet("a"))
        sessions = pathlib.Path(self.base) / "sessions"
        moved = pathlib.Path(self._tmp.name) / "s2"
        sessions.rename(moved)
        sessions.symlink_to(moved)
        with self.assertRaises(ctxstore.SessionPointerError):
            ctxstore.activate_run(self.base, self.sid, r1)

    def test_activate_refuses_a_non_object_state(self):
        pathlib.Path(self.base, "r-odd").mkdir(parents=True)
        pathlib.Path(self.base, "r-odd", "state.json").write_text("[]")
        with self.assertRaises(ValueError):
            ctxstore.activate_run(self.base, self.sid, "r-odd")

    def test_activate_refuses_an_unsafe_session(self):
        r1 = ctxstore.start_run(self.base, self.sid, _packet("a"))
        with self.assertRaises(ValueError):
            ctxstore.activate_run(self.base, "../x", r1)

    def test_a_node_key_needs_an_existing_root(self):
        with self.assertRaises(ValueError):
            ctxstore.start_run(self.base, "%s/tasks/n1" % self.sid, _packet("node"))
        self.assertFalse((pathlib.Path(self.base) / self.sid).exists())

    def test_a_node_key_refuses_a_symlinked_base(self):
        elsewhere = pathlib.Path(self._tmp.name) / "elsewhere"
        elsewhere.mkdir()
        pathlib.Path(self.base).symlink_to(elsewhere)
        with self.assertRaises(ctxstore.SessionPointerError):
            ctxstore.start_run(self.base, "%s/tasks/n1" % self.sid, _packet("node"))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_the_reserved_name_is_not_a_node_root(self):
        with self.assertRaises(ValueError):
            ctxstore.start_run(self.base, "sessions/tasks/n1", _packet("node"))


def _executed(rel):
    """The SKILL at ``rel`` as a run executes it: each ``scripts.atlasrun`` command line
    followed by the body of the step it runs (#60 moved the heredocs into the driver)."""
    from tests.test_atlasrun import expanded_skill
    return expanded_skill((_ROOT / rel).read_text(encoding="utf-8"))


class TestOrchestratorSkillsStartARunPerRequest(unittest.TestCase):
    """Pin the call site: every host's /atlas INIT uses start_run, and no INIT
    block tells the model to absorb a new request into a resumable run."""

    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
             "runtimes/opencode/skill/atlas/SKILL.md")

    def test_init_calls_start_run(self):
        from tests.test_atlasrun import step_commands
        for rel in self.HOSTS:
            text = _executed(rel)
            # the `freeze` step, run with the session handle (or a node key) as its run key
            self.assertIn('ctxstore.start_run(".atlas", run, packet)', text, rel)
            self.assertNotIn("ctxstore.init_run(", text, rel)
            cmds = dict(step_commands((_ROOT / rel).read_text(encoding="utf-8")))
            key = '"<run-id>"' if "/codex/" in rel else '"$ATLAS_SESSION_ID"'
            self.assertIn("scripts.atlasrun freeze %s " % key, cmds["freeze"], rel)

    def test_init_no_longer_resumes_instead_of_starting(self):
        for rel in self.HOSTS:
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("If a resumable run exists, do NOT restart", text, rel)

    def test_worktree_is_keyed_by_the_run_not_the_session(self):
        for rel in self.HOSTS:
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("git worktree add -B atlas/$ATLAS_SESSION_ID", text, rel)


    def test_weave_output_records_its_verdict(self):
        for rel in ("skills/atlas-weave/SKILL.md", "runtimes/codex/skill/atlas-weave/SKILL.md",
                    "runtimes/opencode/skill/atlas-weave/SKILL.md"):
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn('ctxstore.advance(".atlas","${SESSION}","OUTPUT", verdict=status)', text, rel)

    def test_resume_activates_the_selected_run_on_every_host(self):
        for rel in ("skills/atlas-resume/SKILL.md", "runtimes/codex/skill/atlas-resume/SKILL.md",
                    "runtimes/opencode/skill/atlas-resume/SKILL.md",
                    "runtimes/antigravity/skill/atlas-resume/SKILL.md"):
            text = _executed(rel)
            self.assertIn('ctxstore.activate_run(".atlas", run, run_id, adopt=adopt)', text, rel)
            self.assertIn("scripts.atlasrun activate ", text, rel)

    def test_resume_never_adopts_without_explicit_consent(self):
        for rel in ("skills/atlas-resume/SKILL.md", "runtimes/codex/skill/atlas-resume/SKILL.md",
                    "runtimes/opencode/skill/atlas-resume/SKILL.md",
                    "runtimes/antigravity/skill/atlas-resume/SKILL.md"):
            text = _executed(rel)
            self.assertNotIn("adopt = owner != ", text, rel)
            self.assertIn('adopt = len(argv) > 2 and argv[2] == "--adopt-confirmed"', text, rel)
            # ...and no shipped command line carries the flag: only the user's yes adds it
            raw = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual([ln for ln in raw.splitlines()
                              if "scripts.atlasrun activate" in ln and "--adopt-confirmed" in ln], [], rel)

    def test_node_worktree_branch_includes_the_root_run(self):
        for rel in self.HOSTS:
            text = (_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn('-B "atlas/$(basename "$RUN_DIR")"', text, rel)
            self.assertIn('-B "atlas/$(printf %s "${RUN_DIR#.atlas/}" | tr / -)"', text, rel)

    def test_codex_run_dir_sites_use_the_core_wrapper(self):
        text = (_ROOT / "runtimes/codex/skill/atlas/SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn('$(python3 -m scripts.ctxstore run-dir', text)
        self.assertIn('codex_roles.py" core --run-id "<run-id>" -- -m scripts.ctxstore run-dir .atlas "<run-id>"', text)


if __name__ == "__main__":
    unittest.main()
