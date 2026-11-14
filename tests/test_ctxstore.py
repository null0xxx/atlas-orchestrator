"""Unit tests for scripts.ctxstore — persistence, canonical stages, refine ledger.

Each pure/IO function gets happy + failure + boundary coverage, plus the two
atlas-orchestrator invariants: per-``run_id`` keying (runs are isolated under one base) and
a MONOTONIC refine counter read from the on-disk ledger (advance REFINE twice →
get_refine_passes == 2).
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import ctxstore

_PACKET = {
    "intent": "implement add(a, b)",
    "success_criteria": ["returns a + b", "handles negatives"],
    "scope_paths": ["add.py"],
    "verify_cmd": "python3 -m unittest",
    "baseline_sha": "deadbeef",
    "debug_tokens": ["TODO", "FIXME"],
    "test_glob": "test_*.py",
}

# The 9 fields the context schema requires (references/schemas.json).
_CONTEXT_REQUIRED = {
    "run_id": str,
    "intent": str,
    "success_criteria": list,
    "stages": dict,
    "refine_passes": int,
    "draft_ref": str,
    "verify_cmd": str,
    "scope_paths": list,
    "baseline_sha": str,
}


class CtxStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.run_id = "20260713-000000"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ---- constants --------------------------------------------------------

    def test_stages_are_canonical_and_partitioned(self) -> None:
        # Full ordered machine (PLAN §2 fact 13).
        self.assertEqual(
            ctxstore.STAGES,
            ("INIT", "INTENT_CAPTURED", "CLARIFY", "TRIAGED", "GROUNDED",
             "CODED", "VERIFIED", "REFINE", "OUTPUT"),
        )
        self.assertEqual(ctxstore.CONDITIONAL_STAGES, ("CLARIFY", "REFINE"))
        # Mandatory = STAGES minus the conditional ones, order preserved.
        self.assertEqual(
            ctxstore.MANDATORY_STAGES,
            ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED",
             "CODED", "VERIFIED", "OUTPUT"),
        )
        self.assertEqual(
            set(ctxstore.MANDATORY_STAGES) & set(ctxstore.CONDITIONAL_STAGES), set()
        )

    # ---- init_run (happy / immutability / schema shape) -------------------

    def test_init_run_writes_intent_and_full_context(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        run_dir = Path(self.base) / self.run_id
        self.assertTrue((run_dir / "intent.txt").exists())
        self.assertEqual(
            (run_dir / "intent.txt").read_text(encoding="utf-8"), _PACKET["intent"]
        )
        st = ctxstore.get_state(self.base, self.run_id)
        # Every context-schema-required field is present with the right type.
        for field, typ in _CONTEXT_REQUIRED.items():
            self.assertIn(field, st)
            self.assertIsInstance(st[field], typ)
        self.assertEqual(st["current_state"], "INIT")
        self.assertEqual(st["stages"], {})
        self.assertEqual(st["refine_passes"], 0)
        self.assertEqual(st["draft_ref"], "")
        self.assertEqual(st["success_criteria"], _PACKET["success_criteria"])
        self.assertEqual(st["verify_cmd"], _PACKET["verify_cmd"])
        self.assertEqual(st["scope_paths"], _PACKET["scope_paths"])
        self.assertEqual(st["baseline_sha"], _PACKET["baseline_sha"])
        # clarify_resolution is optional — absent at init (before CLARIFY fires).
        self.assertNotIn("clarify_resolution", st)

    def test_init_run_is_idempotent_and_intent_immutable(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        ctxstore.advance(self.base, self.run_id, "INTENT_CAPTURED")
        # Re-init with a different intent must NOT clobber captured state.
        ctxstore.init_run(self.base, self.run_id, {**_PACKET, "intent": "HIJACKED"})
        st = ctxstore.get_state(self.base, self.run_id)
        self.assertEqual(st["intent"], _PACKET["intent"])
        self.assertIn("INTENT_CAPTURED", st["stages"])
        run_dir = Path(self.base) / self.run_id
        self.assertEqual(
            (run_dir / "intent.txt").read_text(encoding="utf-8"), _PACKET["intent"]
        )

    def test_init_run_defaults_missing_packet_fields(self) -> None:
        # Boundary: an empty packet still yields a schema-shaped context.
        ctxstore.init_run(self.base, "empty", {})
        st = ctxstore.get_state(self.base, "empty")
        for field, typ in _CONTEXT_REQUIRED.items():
            self.assertIsInstance(st[field], typ)
        self.assertEqual(st["intent"], "")
        self.assertEqual(st["success_criteria"], [])

    # ---- advance (stage ledger + telemetry) -------------------------------

    def test_advance_marks_stage_logs_and_returns_state(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        returned = ctxstore.advance(self.base, self.run_id, "INTENT_CAPTURED")
        self.assertEqual(returned["current_state"], "INTENT_CAPTURED")
        self.assertEqual(returned["stages"]["INTENT_CAPTURED"]["status"], "done")
        # Exactly one telemetry line, carrying the stage.
        log = (Path(self.base) / self.run_id / "log.jsonl").read_text(encoding="utf-8")
        lines = [ln for ln in log.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual(rec["stage"], "INTENT_CAPTURED")
        self.assertEqual(rec["run_id"], self.run_id)
        self.assertIn("ts", rec)

    def test_advance_records_telemetry_extras(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        ctxstore.advance(self.base, self.run_id, "CODED", agent="coder", est_tokens=42)
        log = (Path(self.base) / self.run_id / "log.jsonl").read_text(encoding="utf-8")
        rec = json.loads([ln for ln in log.splitlines() if ln.strip()][-1])
        self.assertEqual(rec["agent"], "coder")
        self.assertEqual(rec["est_tokens"], 42)

    def test_advance_updates_merge_state_fields(self) -> None:
        # CLARIFY writes clarify_resolution atomically with the stage transition.
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        st = ctxstore.advance(
            self.base, self.run_id, "CLARIFY",
            updates={"clarify_resolution": "verify_cmd supplied by user"},
        )
        self.assertEqual(st["clarify_resolution"], "verify_cmd supplied by user")
        self.assertIn("CLARIFY", st["stages"])
        # Persisted, not just in the returned dict.
        self.assertEqual(
            ctxstore.get_state(self.base, self.run_id)["clarify_resolution"],
            "verify_cmd supplied by user",
        )

    def test_one_log_line_per_canonical_stage(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        for stage in ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED",
                      "CODED", "VERIFIED", "OUTPUT"):
            ctxstore.advance(self.base, self.run_id, stage)
        log = (Path(self.base) / self.run_id / "log.jsonl").read_text(encoding="utf-8")
        stages = [json.loads(ln)["stage"] for ln in log.splitlines() if ln.strip()]
        self.assertEqual(
            stages,
            ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED",
             "CODED", "VERIFIED", "OUTPUT"],
        )

    # ---- refine counter (MONOTONIC, ledger-derived) -----------------------

    def test_refine_counter_zero_before_any_refine(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        ctxstore.advance(self.base, self.run_id, "VERIFIED")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 0)

    def test_refine_counter_monotonic_two_passes(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        ctxstore.advance(self.base, self.run_id, "REFINE")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 1)
        st = ctxstore.advance(self.base, self.run_id, "REFINE")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 2)
        # The persisted state field mirrors the ledger count.
        self.assertEqual(st["refine_passes"], 2)

    def test_refine_counter_reads_ledger_not_state_memory(self) -> None:
        # Even if state's refine_passes is corrupted, the ledger is authoritative.
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        ctxstore.advance(self.base, self.run_id, "REFINE")
        state_path = Path(self.base) / self.run_id / "state.json"
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["refine_passes"] = 99  # tamper with model-visible state
        state_path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 1)

    def test_get_refine_passes_zero_when_no_ledger(self) -> None:
        # Boundary: no run / no log file at all → 0, not an error.
        self.assertEqual(ctxstore.get_refine_passes(self.base, "nonexistent"), 0)

    # ---- run_id keying (isolation) ----------------------------------------

    def test_runs_are_isolated_by_run_id(self) -> None:
        ctxstore.init_run(self.base, "runA", _PACKET)
        ctxstore.init_run(self.base, "runB", {**_PACKET, "intent": "other"})
        ctxstore.advance(self.base, "runA", "REFINE")
        ctxstore.advance(self.base, "runA", "REFINE")
        ctxstore.advance(self.base, "runB", "CODED")
        self.assertEqual(ctxstore.get_refine_passes(self.base, "runA"), 2)
        self.assertEqual(ctxstore.get_refine_passes(self.base, "runB"), 0)
        self.assertEqual(ctxstore.get_state(self.base, "runA")["intent"], _PACKET["intent"])
        self.assertEqual(ctxstore.get_state(self.base, "runB")["intent"], "other")
        self.assertNotIn("CODED", ctxstore.get_state(self.base, "runA")["stages"])

    # ---- artifacts + drafts ----------------------------------------------

    def test_write_read_artifact_json_and_text(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        ctxstore.write_artifact(self.base, self.run_id, "critic.json", {"verdict": "OK"})
        ctxstore.write_artifact(self.base, self.run_id, "note.txt", "hello")
        self.assertEqual(
            ctxstore.read_artifact(self.base, self.run_id, "critic.json"),
            {"verdict": "OK"},
        )
        self.assertEqual(
            ctxstore.read_artifact(self.base, self.run_id, "note.txt"), "hello"
        )

    def test_write_draft_versions_and_updates_draft_ref(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        p1 = ctxstore.write_draft(self.base, self.run_id, "v1 body")
        self.assertTrue(p1.endswith("draft.v1.md"))
        self.assertEqual(ctxstore.read_draft(self.base, self.run_id), "v1 body")
        self.assertEqual(
            ctxstore.get_state(self.base, self.run_id)["draft_ref"], "draft.v1.md"
        )
        p2 = ctxstore.write_draft(self.base, self.run_id, "v2 body")
        self.assertTrue(p2.endswith("draft.v2.md"))
        self.assertEqual(ctxstore.read_draft(self.base, self.run_id), "v2 body")
        self.assertEqual(
            ctxstore.get_state(self.base, self.run_id)["draft_ref"], "draft.v2.md"
        )

    # ---- failure modes ----------------------------------------------------

    def test_get_state_missing_run_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            ctxstore.get_state(self.base, "never-created")

    def test_read_draft_missing_raises(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        with self.assertRaises(FileNotFoundError):
            ctxstore.read_draft(self.base, self.run_id)

    def test_read_artifact_missing_raises(self) -> None:
        ctxstore.init_run(self.base, self.run_id, _PACKET)
        with self.assertRaises(FileNotFoundError):
            ctxstore.read_artifact(self.base, self.run_id, "absent.json")


class RollbackLedgerTests(unittest.TestCase):
    """Additive two-phase rollback ledger ops — pure persistence, no subprocess.

    Pins the frozen invariants (Part C): log.jsonl append-only + NEVER truncated, the
    REFINE counter stays monotonic (rollback lines carry stage=="ROLLBACK", never "REFINE"),
    intent.txt immutable, and get_refine_passes byte-for-byte unaffected by any rollback.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.run_id = "20260720-000000"
        ctxstore.init_run(self.base, self.run_id, dict(_PACKET))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _log_lines(self) -> list[str]:
        p = Path(self.base) / self.run_id / "log.jsonl"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    # ---- last_green_stage (pure) -----------------------------------------

    def test_last_green_stage_none_when_no_checkpoints(self) -> None:
        self.assertIsNone(ctxstore.last_green_stage(ctxstore.get_state(self.base, self.run_id)))

    def test_last_green_stage_picks_furthest_along_STAGES(self) -> None:
        state = {"checkpoints": {"CODED": "sha_coded", "VERIFIED": "sha_verified"}}
        # VERIFIED is further along STAGES than CODED -> the last STABLE ref, not baseline.
        self.assertEqual(ctxstore.last_green_stage(state), "VERIFIED")

    def test_last_green_stage_ignores_unknown_stage_keys(self) -> None:
        state = {"checkpoints": {"CODED": "s1", "NOT_A_STAGE": "s2"}}
        self.assertEqual(ctxstore.last_green_stage(state), "CODED")

    def test_last_green_stage_is_pure_no_disk(self) -> None:
        before = sorted(p.name for p in (Path(self.base) / self.run_id).iterdir())
        ctxstore.last_green_stage({"checkpoints": {"VERIFIED": "x"}})
        after = sorted(p.name for p in (Path(self.base) / self.run_id).iterdir())
        self.assertEqual(before, after)  # touched nothing

    # ---- rollback_to (two-phase append) ----------------------------------

    def test_rollback_intent_then_complete_updates_state(self) -> None:
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        st = ctxstore.get_state(self.base, self.run_id)
        self.assertEqual(st["rollback_pending"], {"target_sha": "sha1", "target_stage": "VERIFIED"})
        st2 = ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_complete")
        self.assertNotIn("rollback_pending", st2)
        self.assertEqual(st2["current_state"], "VERIFIED")

    def test_rollback_to_rejects_unknown_event(self) -> None:
        with self.assertRaises(ValueError):
            ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "bogus")

    def test_rollback_lines_carry_ROLLBACK_stage_not_REFINE(self) -> None:
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        rec = json.loads(self._log_lines()[-1])
        self.assertEqual(rec["stage"], "ROLLBACK")
        self.assertEqual(rec["event"], "rollback_intent")
        self.assertEqual(rec["target_sha"], "sha1")

    # ---- FROZEN-invariant pins -------------------------------------------

    def test_rollback_never_inflates_refine_counter(self) -> None:
        ctxstore.advance(self.base, self.run_id, "REFINE")
        ctxstore.advance(self.base, self.run_id, "REFINE")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 2)
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_complete")
        self.assertEqual(ctxstore.get_refine_passes(self.base, self.run_id), 2)  # monotonic, untouched

    def test_refine_advance_after_rollback_stays_monotonic(self) -> None:
        # Task-invariant (2): a rollback_to followed by a REFINE advance never LOWERS the
        # count — it keeps climbing. Pre-count is nonzero, so this is not a 0==0 vacuous pass.
        ctxstore.advance(self.base, self.run_id, "REFINE")
        ctxstore.advance(self.base, self.run_id, "REFINE")
        pre = ctxstore.get_refine_passes(self.base, self.run_id)
        self.assertEqual(pre, 2)
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_complete")
        # A genuine REFINE after the rollback advances the ledger, never resets it.
        ctxstore.advance(self.base, self.run_id, "REFINE")
        post = ctxstore.get_refine_passes(self.base, self.run_id)
        self.assertGreater(post, pre)  # strictly monotonic
        self.assertEqual(post, 3)

    def test_log_is_only_appended_never_truncated(self) -> None:
        ctxstore.advance(self.base, self.run_id, "REFINE")
        n0 = len(self._log_lines())
        b0 = (Path(self.base) / self.run_id / "log.jsonl").stat().st_size
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_complete")
        self.assertEqual(len(self._log_lines()), n0 + 2)  # only grew (line count)
        self.assertGreater((Path(self.base) / self.run_id / "log.jsonl").stat().st_size, b0)  # only grew (bytes)

    def test_intent_txt_untouched_by_rollback(self) -> None:
        p = Path(self.base) / self.run_id / "intent.txt"
        before = p.read_text(encoding="utf-8")
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        self.assertEqual(p.read_text(encoding="utf-8"), before)

    # ---- failure path: unknown target stage → sensible error, no partial write ---

    def test_rollback_to_rejects_unknown_target_stage(self) -> None:
        n0 = len(self._log_lines())
        st_before = ctxstore.get_state(self.base, self.run_id)
        with self.assertRaises(ValueError):
            ctxstore.rollback_to(self.base, self.run_id, "sha1", "NOT_A_STAGE", "rollback_intent")
        # No partial write: log untouched and no rollback_pending leaked into state.
        self.assertEqual(len(self._log_lines()), n0)
        st_after = ctxstore.get_state(self.base, self.run_id)
        self.assertNotIn("rollback_pending", st_after)
        self.assertEqual(st_after["current_state"], st_before["current_state"])

    # ---- pending_rollback (ledger-derived, torn-recovery) ----------------

    def test_pending_rollback_none_when_balanced(self) -> None:
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_intent")
        ctxstore.rollback_to(self.base, self.run_id, "sha1", "VERIFIED", "rollback_complete")
        self.assertIsNone(ctxstore.pending_rollback(self.base, self.run_id))

    def test_pending_rollback_reports_open_intent(self) -> None:
        ctxstore.rollback_to(self.base, self.run_id, "sha9", "VERIFIED", "rollback_intent")
        self.assertEqual(
            ctxstore.pending_rollback(self.base, self.run_id),
            {"target_sha": "sha9", "target_stage": "VERIFIED"},
        )

    def test_pending_rollback_skips_malformed_lines(self) -> None:
        (Path(self.base) / self.run_id / "log.jsonl").open("a", encoding="utf-8").write("not json\n")
        self.assertIsNone(ctxstore.pending_rollback(self.base, self.run_id))


class TestValidRunId(unittest.TestCase):
    def test_accepts_realistic_session_ids(self):
        for ok in ("session_cf7b23ae-885a-4ef7-9ec9-97ac841d9737", "abc123", "A-b_9"):
            with self.subTest(run_id=ok):
                self.assertTrue(ctxstore.valid_run_id(ok))

    def test_rejects_traversal_separators_and_argv_injection(self):
        for bad in ("..", "../x", "a/b", "a\\b", "", "  ", "-x", "--upload-pack=evil",
                    "a b", "a\nb", "a\x00b", "x" * 129, None, 5):
            with self.subTest(run_id=bad):
                self.assertFalse(ctxstore.valid_run_id(bad))

    def test_rejects_the_bare_current_dir_component(self):
        """Pins the ``.`` half of the bare-dot ban, which nothing else reaches.

        ``.`` matches ``_RUN_ID_RE`` (both chars are in the class, no leading ``-``),
        so only the explicit ``run_id in (".", "..")`` check rejects it — and the
        list's ``..`` entry alone leaves narrowing that check to ``("..",)`` green.
        Accepting ``.`` would silently retarget the run dir at ``.atlas/`` itself.
        """
        self.assertFalse(ctxstore.valid_run_id("."))


class TestValidRunKey(unittest.TestCase):
    """#68: the ONE run-key grammar every ledger helper shares with ``start_run``.

    A key is a single run-id token, or exactly ``<token>/tasks/<token>`` (an atlas-weave
    node). ``valid_run_id`` stays the single-component check.
    """

    def test_accepts_a_plain_token_and_a_weave_node_key(self):
        for ok in ("s", "session_cf7b23ae-885a", "r-20261114T152547Z-24a0bfb20943",
                   "s/tasks/n1", "cx-run/tasks/node-2.a"):
            with self.subTest(key=ok):
                self.assertTrue(ctxstore.valid_run_key(ok))

    def test_rejects_every_other_shape(self):
        for bad in ("s/tasks", "s/tasks/n1/x", "s/other/n1", "s/tasks/..", "s/tasks/.",
                    "../tasks/n1", "./tasks/n1", "-s/tasks/n1", "s/tasks/-n1", "sessions/tasks/n1",
                    "sessions", "", "s/", "/s/tasks/n1", "s//tasks/n1", "s/tasks/", "s/tasks/n 1",
                    "s\\tasks\\n1", "s/tasks/n1\n", "..", ".", None, 5, b"s", ["s"]):
            with self.subTest(key=bad):
                self.assertFalse(ctxstore.valid_run_key(bad))

    def test_rejects_the_session_pointer_dir_in_any_letter_case(self):
        # A case-insensitive filesystem maps `Sessions` onto `<base>/sessions/`, so the
        # reserved head is compared casefolded.
        for bad in ("Sessions", "SESSIONS", "SESSIONS/tasks/n1", "Sessions/tasks/n1",
                    "sessions/tasks/n1"):
            with self.subTest(key=bad):
                self.assertFalse(ctxstore.valid_run_key(bad))
        self.assertTrue(ctxstore.valid_run_key("sessionsx/tasks/n1"))
        self.assertTrue(ctxstore.valid_run_key("s/tasks/Sessions"))

    def test_valid_run_id_stays_single_component(self):
        self.assertTrue(ctxstore.valid_run_key("a/tasks/b"))
        self.assertFalse(ctxstore.valid_run_id("a/tasks/b"))
        self.assertFalse(ctxstore.valid_run_id("a/b"))

    def test_ctxstore_and_the_run_ledger_agree(self):
        from scripts.run_ledger import RunLedger
        for key in ("s", "s/tasks/n1", "s/tasks", "sessions/tasks/n1", "", None):
            with self.subTest(key=key):
                self.assertEqual(ctxstore.valid_run_key(key), RunLedger.valid_run_key(key))


class TestWriteArtifactConfinedNodeKey(unittest.TestCase):
    """#68: a weave node key writes into ``.atlas/<root run_id>/tasks/<node>/``, confined."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = os.path.join(self.tmp, ".atlas")
        self.sid = "sess-1"
        self.key = self.sid + "/tasks/n1"
        self.root = ctxstore.start_run(self.base, self.sid, {"intent": "weave"}, machine="weave")
        self.root_dir = Path(self.base) / self.root

    def test_lands_in_the_node_dir_of_the_root_run(self):
        ctxstore.start_run(self.base, self.key, {"intent": "node"})
        p = ctxstore.write_artifact_confined(self.base, self.key, "full_paths.json", ["a.py"])
        self.assertEqual(p, (self.root_dir / "tasks" / "n1" / "full_paths.json").resolve())
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), ["a.py"])
        self.assertFalse((self.root_dir / "full_paths.json").exists())
        self.assertFalse((Path(self.base) / self.sid).exists())

    def test_creates_the_node_dir_when_absent(self):
        p = ctxstore.write_artifact_confined(self.base, self.key, "x.txt", "ok")
        self.assertEqual(p, (self.root_dir / "tasks" / "n1" / "x.txt").resolve())

    def test_refuses_a_symlinked_tasks_dir(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(outside, "n1"))
        os.symlink(outside, self.root_dir / "tasks")
        with self.assertRaisesRegex(ValueError, "symlinked"):
            ctxstore.write_artifact_confined(self.base, self.key, "blob.txt", "PWNED")
        self.assertEqual(os.listdir(os.path.join(outside, "n1")), [])

    def test_refuses_a_symlinked_node_dir(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        (self.root_dir / "tasks").mkdir()
        os.symlink(outside, self.root_dir / "tasks" / "n1")
        with self.assertRaisesRegex(ValueError, "symlinked"):
            ctxstore.write_artifact_confined(self.base, self.key, "blob.txt", "PWNED")
        self.assertEqual(os.listdir(outside), [])

    def test_refuses_a_symlinked_root_run_dir(self):
        """Addressed by its real root id, a symlinked root run dir is refused outright."""
        moved = os.path.join(self.tmp, "moved-root")
        os.rename(self.root_dir, moved)
        os.symlink(moved, self.root_dir)
        with self.assertRaisesRegex(ValueError, "symlinked run dir"):
            ctxstore.write_artifact_confined(self.base, self.root + "/tasks/n1", "blob.txt", "PWNED")
        self.assertFalse(os.path.exists(os.path.join(moved, "tasks")))

    def test_refuses_a_symlinked_component_of_the_name(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        node = self.root_dir / "tasks" / "n1"
        node.mkdir(parents=True)
        os.symlink(outside, node / "untrusted")
        with self.assertRaisesRegex(ValueError, "symlinked"):
            ctxstore.write_artifact_confined(self.base, self.key, "untrusted/blob.txt", "PWNED")
        self.assertEqual(os.listdir(outside), [])

    def test_refuses_traversal_in_the_name_and_the_key(self):
        before = sorted(p.name for p in self.root_dir.iterdir())
        for key, name in ((self.key, "../../state.json"), (self.key, "../n2/x"),
                          (self.sid + "/tasks/..", "state.json"), ("../tasks/n1", "x"),
                          (self.sid + "/../" + self.root, "x"), ("sessions/tasks/n1", "x"),
                          (self.sid + "/tasks/n1/deeper", "x")):
            with self.subTest(key=key, name=name), self.assertRaises(ValueError):
                ctxstore.write_artifact_confined(self.base, key, name, "PWNED")
        self.assertEqual(sorted(p.name for p in self.root_dir.iterdir()), before)
        self.assertFalse((Path(self.base) / "sessions" / "tasks").exists())

    def test_containment_refuses_when_the_symlink_walk_is_defeated(self):
        """The base-anchored containment check still holds for a node key on its own."""
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(outside, "n1"))
        os.symlink(outside, self.root_dir / "tasks")
        with mock.patch.object(Path, "is_symlink", lambda self: False):
            with self.assertRaises(ValueError):
                ctxstore.write_artifact_confined(self.base, self.key, "blob.txt", "PWNED")
        self.assertEqual(os.listdir(os.path.join(outside, "n1")), [])


class TestReadArtifactConfined(unittest.TestCase):
    """#69 b Q1: the read side of ``write_artifact_confined`` -- one walk, both directions."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = os.path.join(self.tmp, ".atlas")
        self.sid = "sess-1"
        self.key = self.sid + "/tasks/n1"
        self.root = ctxstore.start_run(self.base, self.sid, {"intent": "weave"}, machine="weave")
        self.root_dir = Path(self.base) / self.root
        self.node_dir = self.root_dir / "tasks" / "n1"

    def test_reads_back_what_the_confined_writer_wrote(self):
        ctxstore.write_artifact_confined(self.base, self.key, "diff.patch", "--- a\n+++ b\n")
        ctxstore.write_artifact_confined(self.base, self.key, "full_paths.json", ["a.py"])
        self.assertEqual(ctxstore.read_artifact_confined(self.base, self.key, "diff.patch"),
                         "--- a\n+++ b\n")
        self.assertEqual(ctxstore.read_artifact_confined(self.base, self.key, "full_paths.json"),
                         ["a.py"])
        self.assertEqual(ctxstore.read_artifact_confined(self.base, self.sid, "state.json")["run_id"],
                         self.root)

    def test_an_absent_artifact_raises_oserror(self):
        with self.assertRaises(OSError):
            ctxstore.read_artifact_confined(self.base, self.key, "diff.patch")

    def test_refuses_a_symlink_at_every_component(self):
        outside = Path(self.tmp, "outside")
        (outside / "n1").mkdir(parents=True)
        (outside / "n1" / "diff.patch").write_text("PLANTED", encoding="utf-8")
        cases = {"tasks dir": (self.root_dir / "tasks", outside),
                 "node dir": (self.node_dir, outside / "n1"),
                 "artifact": (self.node_dir / "diff.patch", outside / "n1" / "diff.patch")}
        for what, (link, target) in cases.items():
            with self.subTest(component=what):
                shutil.rmtree(self.root_dir / "tasks", ignore_errors=True)
                link.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(target, link)
                with self.assertRaisesRegex(ValueError, "symlinked"):
                    ctxstore.read_artifact_confined(self.base, self.key, "diff.patch")
                os.unlink(link)

    def test_refuses_a_fifo_instead_of_waiting_on_it(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("no FIFOs on this platform")
        self.node_dir.mkdir(parents=True)
        os.mkfifo(self.node_dir / "diff.patch")
        with self.assertRaisesRegex(ValueError, "not a regular file"):
            ctxstore.read_artifact_confined(self.base, self.key, "diff.patch")

    def test_refuses_traversal_in_the_name_and_the_key(self):
        for key, name in ((self.key, "../../state.json"), (self.sid + "/tasks/..", "state.json"),
                          ("../tasks/n1", "x"), (self.key, "/etc/passwd")):
            with self.subTest(key=key, name=name), self.assertRaises(ValueError):
                ctxstore.read_artifact_confined(self.base, key, name)


class TestWriteArtifactConfined(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = os.path.join(self.tmp, ".atlas")
        ctxstore.init_run(self.base, "R", {"intent": "i", "success_criteria": [],
                                           "scope_paths": [], "verify_cmd": "",
                                           "baseline_sha": "", "debug_tokens": [],
                                           "test_glob": ""})

    def test_writes_and_reads_back(self):
        p = ctxstore.write_artifact_confined(self.base, "R", "untrusted/blob.txt", "hello")
        self.assertTrue(p.is_file())
        self.assertEqual(p.read_text(encoding="utf-8"), "hello")

    def test_refuses_traversal_out_of_the_run_dir(self):
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "R", "../../escape.txt", "x")

    def test_refuses_a_symlinked_component(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        link = os.path.join(self.base, "R", "untrusted")
        os.symlink(outside, link)
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "R", "untrusted/blob.txt", "x")
        self.assertFalse(os.path.exists(os.path.join(outside, "blob.txt")))

    def test_refuses_an_invalid_run_id(self):
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "../evil", "blob.txt", "x")

    def test_refuses_a_symlinked_run_dir(self):
        victim = os.path.join(self.tmp, "victim")
        os.makedirs(victim)
        shutil.rmtree(os.path.join(self.base, "R"))
        os.symlink(victim, os.path.join(self.base, "R"))
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "R", "untrusted/blob.txt", "PWNED")
        self.assertEqual(os.listdir(victim), [])

    def test_symlink_inside_the_run_dir_cannot_redirect_the_write(self):
        run = os.path.join(self.base, "R")
        before = open(os.path.join(run, "state.json")).read()
        os.symlink(run, os.path.join(run, "untrusted"))
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "R", "untrusted/state.json", "CLOBBERED")
        self.assertEqual(open(os.path.join(run, "state.json")).read(), before)

    def test_a_stale_tmp_sibling_does_not_wedge_the_writer(self):
        run = os.path.join(self.base, "R")
        open(os.path.join(run, "blob.txt.tmp"), "w").close()
        open(os.path.join(run, "blob.txt.%d.tmp" % os.getpid()), "w").close()
        p = ctxstore.write_artifact_confined(self.base, "R", "blob.txt", "ok")
        self.assertEqual(p.read_text(encoding="utf-8"), "ok")

    def test_empty_name_raises_value_error(self):
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "R", "", "x")

    def test_non_string_payloads_are_json_encoded(self):
        """Byte-exact pin of the non-``str`` branch: JSON, ``indent=2``, ``sort_keys``.

        Untested, ``str(data)`` would survive here and silently persist a Python
        repr (single quotes) that ``read_artifact``'s ``json.loads`` cannot parse.
        """
        p = ctxstore.write_artifact_confined(self.base, "R", "critic.json", {"b": 1, "a": 2})
        self.assertEqual(p.read_text(encoding="utf-8"), '{\n  "a": 2,\n  "b": 1\n}')

    # ---- each guard proven load-bearing ALONE (anti-masking pins) ----------
    # test_refuses_a_symlinked_run_dir above is caught by EITHER the run-dir guard
    # OR the base-anchored containment check, so deleting either one alone still
    # leaves it green. These two pins isolate them: each fails if its own guard is
    # deleted, with the other guard left intact.

    def test_a_self_referential_run_dir_symlink_is_refused_not_crashed(self):
        """Only the run-dir guard can refuse ``.atlas/R -> R``, so this pins it alone.

        The component walk cannot see the loop (``lstat`` through it fails ELOOP, an
        errno ``Path.is_symlink`` swallows as False) and containment never gets to
        judge, because ``resolve()`` raises ``RuntimeError("Symlink loop")`` first.
        Without ``if run_dir.is_symlink()`` the caller gets that raw ``RuntimeError``
        instead of the ``ValueError`` refusal the docstring promises.
        """
        shutil.rmtree(os.path.join(self.base, "R"))
        os.symlink("R", os.path.join(self.base, "R"))  # self-referential
        with self.assertRaises(ValueError):
            ctxstore.write_artifact_confined(self.base, "R", "untrusted/blob.txt", "PWNED")

    def test_containment_still_refuses_when_the_symlink_walk_is_defeated(self):
        """Defence in depth: containment is the last line if the walk loses a race.

        The walk probes each component and only THEN opens the file, so an attacker
        who plants ``untrusted -> outside`` in that window is invisible to it.
        Blinding every ``is_symlink()`` reproduces exactly that TOCTOU, and pins the
        base-anchored containment check alone: it is the only remaining guard, and
        deleting it lands ``PWNED`` outside ``.atlas``.
        """
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(self.base, "R", "untrusted"))
        with mock.patch.object(Path, "is_symlink", lambda self: False):
            with self.assertRaises(ValueError):
                ctxstore.write_artifact_confined(
                    self.base, "R", "untrusted/blob.txt", "PWNED"
                )
        self.assertFalse(os.path.exists(os.path.join(outside, "blob.txt")))

    def test_the_tmp_open_refuses_a_symlink_planted_in_the_race_window(self):
        """``O_NOFOLLOW|O_EXCL`` on the tmp open, proven load-bearing as a PAIR.

        The docstring promises both flags and nothing verified either: they are a
        REDUNDANT pair, so each survives deletion alone (a symlink at the tmp path fails
        ``ELOOP`` under ``O_NOFOLLOW`` and ``EEXIST`` under ``O_CREAT|O_EXCL``), and only
        dropping BOTH is fatal — measured, the write then follows the link and lands
        ``PWNED`` in a file outside the run dir.

        The window is real and the component walk cannot cover it: the writer unlinks any
        stale tmp sibling and only THEN opens that path, so an attacker who plants a
        symlink between the two calls is invisible to every earlier check. Patching
        ``os.open`` to plant it at exactly that moment reproduces the winning race
        deterministically; the flags are the only remaining guard.
        """
        victim = os.path.join(self.tmp, "victim.txt")
        with open(victim, "w", encoding="utf-8") as fh:
            fh.write("SAFE")
        real_open, planted = os.open, []

        def planting_open(path, flags, mode=0o777, **kwargs):
            if str(path).endswith(".tmp") and not planted:
                planted.append(str(path))
                os.symlink(victim, path)        # the attacker wins the race
            return real_open(path, flags, mode, **kwargs)

        with mock.patch("os.open", planting_open):
            with self.assertRaises(OSError):
                ctxstore.write_artifact_confined(self.base, "R", "blob.txt", "PWNED")
        self.assertTrue(planted, "the tmp open was never reached — the race is unpinned")
        with open(victim, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "SAFE")
        self.assertFalse(os.path.exists(os.path.join(self.base, "R", "blob.txt")))


if __name__ == "__main__":
    unittest.main()


class TestRunDirCli(unittest.TestCase):
    """`python3 -m scripts.ctxstore run-dir <base> <key>` (A1, #29)."""

    def _run(self, argv):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ctxstore.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_prints_the_active_run_directory_for_a_session_handle(self):
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, ".atlas")
            run_id = ctxstore.start_run(base, "sess", {"intent": "r"})
            rc, out, _ = self._run(["run-dir", base, "sess"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.strip(), str(pathlib.Path(base) / run_id))

    def test_refuses_an_unsafe_key_with_a_message(self):
        rc, out, err = self._run(["run-dir", ".atlas", "../x"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")
        self.assertIn("unsafe run key", err)

    def test_prints_the_node_directory_for_a_weave_node_key(self):
        import pathlib
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, ".atlas")
            root = ctxstore.start_run(base, "sess", {"intent": "w"}, machine="weave")
            ctxstore.start_run(base, "sess/tasks/n1", {"intent": "node"})
            rc, out, err = self._run(["run-dir", base, "sess/tasks/n1"])
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.strip(), str(pathlib.Path(base) / root / "tasks" / "n1"))

    def test_refuses_every_key_valid_run_key_refuses(self):
        # #68 refine: the CLI shares the ledger's one run-key grammar instead of its own
        # per-component check, which accepted all of these.
        for bad in ("s/other/n1", "s/tasks/n1/x", "s/tasks", "sessions/tasks/n1",
                    "Sessions", "sessions"):
            with self.subTest(key=bad):
                self.assertFalse(ctxstore.valid_run_key(bad))
                rc, out, err = self._run(["run-dir", ".atlas", bad])
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, "ctxstore: unsafe run key: %r\n" % (bad,))

    def test_wrong_arguments_print_usage(self):
        rc, _, err = self._run(["run-dir", ".atlas"])
        self.assertEqual(rc, 2)
        self.assertIn("usage:", err)

