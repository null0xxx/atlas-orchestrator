"""Tests for scripts/dispatchlog.py -- per-run role dispatch records (A7, #35).

Every role dispatch a host makes is recorded in the run directory with the role,
the model it actually ran on and the host's own dispatch id, so "who did what" is
read from primary evidence rather than asserted. The seam is the public
``record``/``load``/``check`` functions plus the CLI, against a real ledger made
by ``ctxstore.start_run``.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest

from scripts import ctxstore, dispatchlog

_PACKET = {
    "intent": "add subtract()", "success_criteria": ["subtract works"], "scope_paths": ["calc.py"],
    "verify_cmd": "python3 -m unittest -q", "baseline_sha": "", "debug_tokens": ["TODO"],
    "test_glob": "test_*.py", "invocation_form": "headless",
}


class _Run(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = os.path.join(self._tmp.name, ".atlas")
        self.session = "ag-0123abcd"
        self.run_id = ctxstore.start_run(self.base, self.session, dict(_PACKET))
        ctxstore.advance(self.base, self.session, "INIT")


class TestRecord(_Run):
    def test_record_appends_role_model_and_dispatch_id_to_the_active_run(self):
        dispatchlog.record(self.base, self.session, "context-scout", "flash", "6447da33-01a9", "antigravity")
        dispatchlog.record(self.base, self.session, "elite-coder", "pro", "77aa-01", "antigravity")
        records = dispatchlog.load(self.base, self.session)
        self.assertEqual([(r["seq"], r["role"], r["model"], r["tier"], r["tier_source"],
                           r["model_id"], r["model_id_reason"], r["dispatch_id"], r["host"], r["stage"])
                          for r in records],
                         [(1, "context-scout", "flash", "flash", "host-requested-tier", "unavailable",
                           dispatchlog.ANTIGRAVITY_MODEL_ID_REASON, "6447da33-01a9", "antigravity", "INIT"),
                          (2, "elite-coder", "pro", "pro", "host-requested-tier", "unavailable",
                           dispatchlog.ANTIGRAVITY_MODEL_ID_REASON, "77aa-01", "antigravity", "INIT")])
        on_disk = pathlib.Path(self.base) / self.run_id / dispatchlog.ARTIFACT
        self.assertEqual(json.loads(on_disk.read_text(encoding="utf-8")), records)

    def test_requesting_a_tier_is_never_accepted_as_concrete_model_id(self):
        for tier in dispatchlog.TIERS:
            with self.subTest(tier=tier), self.assertRaises(ValueError) as ctx:
                dispatchlog.record(self.base, self.session, "context-scout", tier, "id-" + tier,
                                   "antigravity", model_id=tier)
            self.assertIn("not proof of concrete model execution", str(ctx.exception))
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "context-scout", "flash", "id-c",
                               "antigravity", model_id="gemini-2.5-flash")
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "context-scout", "flash", "id-r",
                               "antigravity", model_id="unavailable", model_id_reason="   ")
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_no_records_reads_as_empty(self):
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_invalid_fields_are_refused_and_nothing_is_written(self):
        bad = [("not-a-role", "flash", "id1"), ("planner", "", "id1"), ("planner", "flash", ""),
               ("planner", "flash", "../escape"), ("planner", "fl\nash", "id1"),
               ("planner", "flash", "x" * 200)]
        for role, model, did in bad:
            with self.subTest(role=role, model=model, did=did), self.assertRaises(ValueError):
                dispatchlog.record(self.base, self.session, role, model, did, "antigravity")
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "planner", "flash", "id1", "not-a-host")
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_a_dispatch_id_is_recorded_once(self):
        dispatchlog.record(self.base, self.session, "planner", "pro", "id1", "antigravity")
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "security-critic", "pro", "id1", "antigravity")
        self.assertEqual(len(dispatchlog.load(self.base, self.session)), 1)

    def test_a_corrupt_record_file_fails_closed(self):
        (pathlib.Path(self.base) / self.run_id / dispatchlog.ARTIFACT).write_text('{"not": "a list"}')
        with self.assertRaises(ValueError):
            dispatchlog.load(self.base, self.session)
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "planner", "pro", "id2", "antigravity")


class TestCheck(unittest.TestCase):
    def test_check_reports_missing_fields_duplicates_and_missing_roles(self):
        good = {"seq": 1, "role": "context-scout", "model": "flash", "tier": "flash",
                "tier_source": "host-requested-tier", "model_id": "unavailable",
                "model_id_reason": dispatchlog.ANTIGRAVITY_MODEL_ID_REASON,
                "dispatch_id": "a", "host": "antigravity", "stage": "GROUNDED"}
        self.assertEqual(dispatchlog.check([good], required_roles=["context-scout"]), [])
        problems = dispatchlog.check([good, dict(good, seq=2), dict(good, seq=3, dispatch_id="b", model=""),
                                      dict(good, seq=4, dispatch_id="c", model_id="flash"),
                                      dict(good, seq=5, dispatch_id="d", model_id_reason="")],
                                     required_roles=["context-scout", "elite-coder"])
        self.assertTrue(any("duplicate dispatch_id" in p for p in problems), problems)
        self.assertTrue(any("model" in p for p in problems), problems)
        self.assertTrue(any("not proof of concrete model execution" in p for p in problems), problems)
        self.assertTrue(any("model_id_reason" in p for p in problems), problems)
        self.assertTrue(any("elite-coder" in p for p in problems), problems)


class TestCli(_Run):
    def _main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dispatchlog.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_record_show_and_check(self):
        rc, out, err = self._main(["record", self.base, self.session, "--role", "context-scout",
                                   "--model", "flash", "--dispatch-id", "abc-1", "--host", "antigravity"])
        self.assertEqual(rc, 0, err)
        self.assertIn("DISPATCH_RECORDED", out)
        rc, out, _ = self._main(["show", self.base, self.session])
        self.assertEqual((rc, json.loads(out)[0]["dispatch_id"]), (0, "abc-1"))
        self.assertEqual(self._main(["check", self.base, self.session, "--require", "context-scout"])[0], 0)
        rc, _, err = self._main(["check", self.base, self.session, "--require", "elite-coder"])
        self.assertEqual(rc, 1)
        self.assertIn("elite-coder", err)

    def test_invalid_record_exits_2(self):
        rc, _, err = self._main(["record", self.base, self.session, "--role", "nobody",
                                 "--model", "flash", "--dispatch-id", "abc-1", "--host", "antigravity"])
        self.assertEqual(rc, 2)
        self.assertIn("DISPATCH_INVALID", err)


if __name__ == "__main__":
    unittest.main()
