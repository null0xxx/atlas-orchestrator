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
        dispatchlog.record(self.base, self.session, "context-scout", "flash", "6447da33-01a9", "antigravity",
                           assigned_id="scout-grounded-1")
        dispatchlog.record(self.base, self.session, "elite-coder", "pro", "77aa-01", "antigravity",
                           assigned_id="coder-pass-0")
        records = dispatchlog.load(self.base, self.session)
        # B10: start_run records INIT then INTENT_CAPTURED, so that is the run's stage here.
        self.assertEqual([(r["seq"], r["role"], r["model"], r["tier"], r["tier_source"],
                           r["model_id"], r["model_id_reason"], r["dispatch_id"], r["host"], r["stage"])
                          for r in records],
                         [(1, "context-scout", "flash", "flash", "host-requested-tier", "unavailable",
                           dispatchlog.ANTIGRAVITY_MODEL_ID_REASON, "6447da33-01a9", "antigravity", "INTENT_CAPTURED"),
                          (2, "elite-coder", "pro", "pro", "host-requested-tier", "unavailable",
                           dispatchlog.ANTIGRAVITY_MODEL_ID_REASON, "77aa-01", "antigravity", "INTENT_CAPTURED")])
        on_disk = pathlib.Path(self.base) / self.run_id / dispatchlog.ARTIFACT
        self.assertEqual(json.loads(on_disk.read_text(encoding="utf-8")), records)

    def test_requesting_a_tier_is_never_accepted_as_concrete_model_id(self):
        for tier in dispatchlog.TIERS:
            with self.subTest(tier=tier), self.assertRaises(ValueError) as ctx:
                dispatchlog.record(self.base, self.session, "context-scout", tier, "id-" + tier,
                                   "antigravity", model_id=tier, assigned_id="scout-grounded-1")
            self.assertIn("not proof of concrete model execution", str(ctx.exception))
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "context-scout", "flash", "id-c",
                               "antigravity", model_id="gemini-2.5-flash", assigned_id="scout-grounded-1")
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "context-scout", "flash", "id-r",
                               "antigravity", model_id="unavailable", model_id_reason="   ",
                               assigned_id="scout-grounded-1")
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
            dispatchlog.record(self.base, self.session, "security-critic", "pro", "id1", "antigravity",
                               assigned_id="critic-security-pass-0")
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
                "dispatch_id": "a", "host": "antigravity", "stage": "GROUNDED",
                "assigned_id": "scout-grounded-1"}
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
                                   "--model", "flash", "--dispatch-id", "abc-1", "--host", "antigravity",
                                   "--assigned-id", "scout-grounded-1"])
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



_PLUGIN = pathlib.Path(__file__).resolve().parents[1]


class TestSourceAndAssignedId(_Run):
    """B10 follow-up: every host records its dispatches; each record says where its id came from."""

    def test_a_root_assigned_id_is_recorded_as_such(self):
        e = dispatchlog.record(self.base, self.session, "context-scout", "sonnet", "scout-grounded-1", "claude",
                               source="root-assigned", assigned_id="scout-grounded-1",
                               tier_source="role-definition", model_id="unavailable",
                               model_id_reason=dispatchlog.ROOT_MODEL_ID_REASON)
        self.assertEqual((e["source"], e["assigned_id"], e["dispatch_id"]),
                         ("root-assigned", "scout-grounded-1", "scout-grounded-1"))

    def test_a_host_id_keeps_the_root_assigned_id_it_joins(self):
        e = dispatchlog.record(self.base, self.session, "elite-coder", "pro", "conv-77", "antigravity",
                               source="host", assigned_id="coder-pass-0")
        self.assertEqual((e["source"], e["assigned_id"], e["dispatch_id"]), ("host", "coder-pass-0", "conv-77"))

    def test_the_default_source_is_host(self):
        e = dispatchlog.record(self.base, self.session, "context-scout", "flash", "conv-1", "antigravity",
                               assigned_id="scout-grounded-1")
        self.assertEqual((e["source"], e["assigned_id"]), ("host", "scout-grounded-1"))

    def test_root_assigned_ids_follow_the_role_rule(self):
        good = {"context-scout": "scout-grounded-2", "elite-coder": "coder-pass-1",
                "correctness-critic": "critic-spec-pass-0", "code-quality-critic": "critic-standards-pass-1",
                "security-critic": "critic-security-pass-0"}
        for role, did in good.items():
            with self.subTest(role=role):
                self.assertEqual(dispatchlog.assigned_id_ok(role, did), True)
        bad = [("context-scout", "coder-pass-0"), ("elite-coder", "coder-pass-x"), ("planner", "planner-1"),
               ("security-critic", "critic-spec-pass-0"), ("elite-coder", "pending")]
        for role, did in bad:
            with self.subTest(role=role, did=did):
                self.assertFalse(dispatchlog.assigned_id_ok(role, did))
                with self.assertRaises(ValueError):
                    dispatchlog.record(self.base, self.session, role, "opus", did, "claude",
                                       source="root-assigned", assigned_id=did)
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_invalid_source_or_mismatched_ids_are_refused(self):
        cases = [dict(source="guess", assigned_id="coder-pass-0"),
                 dict(source="root-assigned", assigned_id="coder-pass-1"),  # differs from dispatch id
                 dict(source="root-assigned"),                              # no assigned id
                 dict(source="host", assigned_id="not a token")]
        for kw in cases:
            with self.subTest(**kw):
                with self.assertRaises(ValueError):
                    dispatchlog.record(self.base, self.session, "elite-coder", "opus", "coder-pass-0", "claude", **kw)
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_the_requested_model_comes_from_the_shipped_role_definition(self):
        self.assertEqual(dispatchlog.requested_model("claude", "context-scout", _PLUGIN), "sonnet")
        self.assertEqual(dispatchlog.requested_model("claude", "elite-coder", _PLUGIN), "opus")
        economy = json.loads((_PLUGIN / "runtimes" / "codex" / "economy.json").read_text("utf-8"))
        self.assertEqual(dispatchlog.requested_model("codex", "elite-coder", _PLUGIN),
                         economy["elite-coder"]["model"])
        self.assertEqual(dispatchlog.requested_model("opencode", "elite-coder", _PLUGIN), "inherit")
        self.assertEqual(dispatchlog.requested_model("antigravity", "context-scout",
                                                     _PLUGIN / "dist" / "antigravity"), "flash")
        with self.assertRaises(ValueError):
            dispatchlog.requested_model("claude", "no-such-role", _PLUGIN)

    def test_the_cli_resolves_the_requested_model_and_marks_it_unavailable_as_concrete(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = dispatchlog.main(["record", self.base, self.session, "--role", "elite-coder",
                                   "--dispatch-id", "coder-pass-0", "--source", "root-assigned",
                                   "--assigned-id", "coder-pass-0", "--host", "claude"])
        self.assertEqual(rc, 0)
        (e,) = dispatchlog.load(self.base, self.session)
        self.assertEqual((e["model"], e["tier"], e["tier_source"], e["model_id"], e["source"]),
                         ("opus", "opus", "role-definition", "unavailable", "root-assigned"))
        self.assertEqual(e["model_id_reason"], dispatchlog.ROOT_MODEL_ID_REASON)
        self.assertEqual(dispatchlog.check([e]), [])

    def test_a_requested_model_is_never_recorded_as_the_concrete_one(self):
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "elite-coder", "opus", "coder-pass-0", "claude",
                               source="root-assigned", assigned_id="coder-pass-0",
                               tier_source="role-definition", model_id="opus")
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def _cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dispatchlog.main(["record", self.base, self.session, *argv])
        return rc, err.getvalue()

    def test_assign_derives_the_root_assigned_id_from_the_run(self):
        for argv in (["--role", "context-scout"], ["--role", "context-scout"], ["--role", "elite-coder"],
                     ["--role", "correctness-critic"], ["--role", "code-quality-critic"],
                     ["--role", "security-critic"]):
            rc, err = self._cli(*argv, "--host", "claude", "--assign")
            self.assertEqual(rc, 0, err)
        ctxstore.advance(self.base, self.session, "REFINE")
        self.assertEqual(self._cli("--role", "elite-coder", "--host", "claude", "--assign")[0], 0)
        got = [(r["role"], r["dispatch_id"], r["source"], r["assigned_id"])
               for r in dispatchlog.load(self.base, self.session)]
        self.assertEqual(got, [
            ("context-scout", "scout-grounded-1", "root-assigned", "scout-grounded-1"),
            ("context-scout", "scout-grounded-2", "root-assigned", "scout-grounded-2"),
            ("elite-coder", "coder-pass-0", "root-assigned", "coder-pass-0"),
            ("correctness-critic", "critic-spec-pass-0", "root-assigned", "critic-spec-pass-0"),
            ("code-quality-critic", "critic-standards-pass-0", "root-assigned", "critic-standards-pass-0"),
            ("security-critic", "critic-security-pass-0", "root-assigned", "critic-security-pass-0"),
            ("elite-coder", "coder-pass-1", "root-assigned", "coder-pass-1")])

    def test_assign_with_a_host_id_records_both(self):
        rc, err = self._cli("--role", "elite-coder", "--host", "antigravity", "--assign",
                            "--dispatch-id", "conv-5", "--source", "host")
        self.assertEqual(rc, 0, err)
        (r,) = dispatchlog.load(self.base, self.session)
        self.assertEqual((r["dispatch_id"], r["source"], r["assigned_id"], r["model"]),
                         ("conv-5", "host", "coder-pass-0", "pro"))

    def test_a_dispatch_id_is_required_without_assign_and_a_role_without_a_rule_cannot_assign(self):
        self.assertEqual(self._cli("--role", "elite-coder", "--host", "claude")[0], 2)
        self.assertEqual(self._cli("--role", "planner", "--host", "claude", "--assign")[0], 2)
        self.assertEqual(self._cli("--role", "elite-coder", "--host", "claude", "--assign",
                                   "--dispatch-id", "other-1", "--source", "root-assigned")[0], 2)
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_a_role_with_an_id_rule_is_never_recorded_without_its_assigned_id(self):
        for role in ("context-scout", "elite-coder", "security-critic"):
            with self.subTest(role=role):
                with self.assertRaises(ValueError):
                    dispatchlog.record(self.base, self.session, role, "flash", "conv-" + role, "antigravity")
        self.assertEqual(dispatchlog.load(self.base, self.session), [])

    def test_check_flags_an_unknown_source(self):
        e = dispatchlog.record(self.base, self.session, "context-scout", "flash", "conv-9", "antigravity",
                               assigned_id="scout-grounded-1")
        self.assertEqual(dispatchlog.check([dict(e, source="guess")]),
                         ["record 1: unknown source 'guess'"])
        legacy = {k: v for k, v in e.items() if k != "assigned_id"}
        self.assertEqual(dispatchlog.check([legacy]), ["record 1: no assigned_id for context-scout"])
        planner = dict(legacy, role="planner")
        self.assertEqual(dispatchlog.check([planner]), [])



class TestDeclaredIdRules(unittest.TestCase):
    """One declared place for every id rule: tokens, placeholders, root-owned ids, coder passes."""

    def test_the_public_dispatch_token_predicate(self):
        for ok in ("conv-1", "6447da33-01a9", "a", "coder-pass-0", "x:y.z_1"):
            with self.subTest(ok=ok):
                self.assertTrue(dispatchlog.is_dispatch_token(ok))
        for bad in ("", " ", "two words", "-lead", "../x", "x" * 129, None, 7,
                    "pending", "PENDING", "none", "None", "null", "NULL", "unknown", "Unknown", "tbd", "TBD"):
            with self.subTest(bad=bad):
                self.assertFalse(dispatchlog.is_dispatch_token(bad))

    def test_a_placeholder_is_never_recorded_as_a_dispatch(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = os.path.join(tmp.name, ".atlas")
        ctxstore.start_run(base, "ag-0123abcd", dict(_PACKET))
        for bad in ("None", "TBD", "unknown"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dispatchlog.record(base, "ag-0123abcd", "planner", "pro", bad, "antigravity")
        self.assertEqual(dispatchlog.load(base, "ag-0123abcd"), [])

    def test_the_root_owned_ids_are_declared_here(self):
        self.assertEqual(dispatchlog.ROOT_OWNED_IDS, frozenset({"clarify-root", "repro-root", "differential"}))
        for rid in dispatchlog.ROOT_OWNED_IDS:
            self.assertTrue(dispatchlog.is_declared_id(rid))
        for role, did in (("elite-coder", "coder-pass-3"), ("context-scout", "scout-grounded-1")):
            self.assertTrue(dispatchlog.is_declared_id(did))
        for bad in ("d-clarify", "repro-coder", "conv-1", "coder-pass-x"):
            with self.subTest(bad=bad):
                self.assertFalse(dispatchlog.is_declared_id(bad))

    def test_one_coder_pass_rule_with_one_set_of_bounds(self):
        self.assertEqual(dispatchlog.coder_pass_id(0), "coder-pass-0")
        self.assertEqual(dispatchlog.coder_pass_id(9999), "coder-pass-9999")
        self.assertEqual(dispatchlog.coder_pass_of("coder-pass-42"), 42)
        for bad in (-1, 10000, True, "1", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dispatchlog.coder_pass_id(bad)
        for bad in ("coder-pass-10000", "coder-pass-01", "coder-pass-", "coder-pass-1x", "critic-spec-pass-1"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    dispatchlog.coder_pass_of(bad)
                self.assertFalse(dispatchlog.assigned_id_ok("elite-coder", bad))
        self.assertTrue(dispatchlog.assigned_id_ok("elite-coder", "coder-pass-9999"))

    def test_the_role_definition_parse_is_strict(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        (root / "agents").mkdir()
        cases = {
            "no closing fence": "---\nname: elite-coder\nmodel: opus\n",
            "no frontmatter": "model: opus\n",
            "text before the fence": "intro\n---\nmodel: opus\n---\n",
            "model only in the body": "---\nname: elite-coder\n---\nmodel: opus\n",
            "empty model": "---\nmodel:\n---\n",
        }
        for why, text in cases.items():
            with self.subTest(why=why):
                (root / "agents" / "elite-coder.md").write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    dispatchlog.requested_model("claude", "elite-coder", root)
        (root / "agents" / "elite-coder.md").write_text("---\nname: elite-coder\nmodel: opus\n---\nbody\n",
                                                        encoding="utf-8")
        self.assertEqual(dispatchlog.requested_model("claude", "elite-coder", root), "opus")



class TestCriticRetryId(_Run):
    """B10 (#28): the one sanctioned critic re-dispatch is recorded under its own declared id.

    Measured on candidate 55fdc80: a rejected code-quality-critic was re-dispatched once, as
    the SKILL sanctions, but dispatches.json held only the rejected call's record.
    """

    CRITICS = (("correctness-critic", "spec"), ("code-quality-critic", "standards"),
               ("security-critic", "security"))

    def _main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dispatchlog.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def _record(self, role, *extra):
        return self._main(["record", self.base, self.session, "--role", role, "--host", "claude", *extra])

    def test_the_retry_id_form_is_declared_for_every_critic_and_nothing_else(self):
        for role, axis in self.CRITICS:
            with self.subTest(role=role):
                self.assertEqual(dispatchlog.critic_retry_id("critic-%s-pass-3" % axis),
                                 "critic-%s-pass-3-retry-1" % axis)
                self.assertTrue(dispatchlog.assigned_id_ok(role, "critic-%s-pass-0-retry-1" % axis))
                self.assertTrue(dispatchlog.is_declared_id("critic-%s-pass-0-retry-1" % axis))
                self.assertEqual(dispatchlog.retry_original("critic-%s-pass-0-retry-1" % axis),
                                 "critic-%s-pass-0" % axis)
                self.assertIsNone(dispatchlog.retry_original("critic-%s-pass-0" % axis))
        for role, did in (("code-quality-critic", "critic-standards-pass-0-retry-2"),
                          ("code-quality-critic", "critic-standards-pass-0-retry-0"),
                          ("code-quality-critic", "critic-standards-pass-0-retry"),
                          ("code-quality-critic", "critic-standards-pass-0-retry-1-retry-1"),
                          ("code-quality-critic", "critic-spec-pass-0-retry-1"),
                          ("elite-coder", "coder-pass-0-retry-1"),
                          ("context-scout", "scout-grounded-1-retry-1")):
            with self.subTest(did=did):
                self.assertFalse(dispatchlog.assigned_id_ok(role, did))
        for bad in ("coder-pass-0", "critic-standards-pass-0-retry-1", "nope"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dispatchlog.critic_retry_id(bad)

    def test_assign_retry_records_the_redispatch_under_its_own_id(self):
        self.assertEqual(self._record("code-quality-critic", "--assign")[0], 0)
        (original,) = dispatchlog.load(self.base, self.session)
        rc, out, err = self._record("code-quality-critic", "--assign", "--retry")
        self.assertEqual(rc, 0, err)
        self.assertIn("DISPATCH_RECORDED seq=2", out)
        first, retry = dispatchlog.load(self.base, self.session)
        self.assertEqual(first, original)  # history is never rewritten
        self.assertEqual((retry["role"], retry["dispatch_id"], retry["assigned_id"], retry["source"]),
                         ("code-quality-critic", "critic-standards-pass-0-retry-1",
                          "critic-standards-pass-0-retry-1", "root-assigned"))
        self.assertEqual(dispatchlog.check(dispatchlog.load(self.base, self.session)), [])

    def test_a_host_id_retry_names_the_retry_id_it_joins(self):
        self.assertEqual(self._record("security-critic", "--assign", "--dispatch-id", "h-1",
                                      "--source", "host")[0], 0)
        rc, _, err = self._record("security-critic", "--assign", "--retry", "--dispatch-id", "a329dd76b7b5016a5",
                                  "--source", "host")
        self.assertEqual(rc, 0, err)
        retry = dispatchlog.load(self.base, self.session)[-1]
        self.assertEqual((retry["dispatch_id"], retry["assigned_id"], retry["source"]),
                         ("a329dd76b7b5016a5", "critic-security-pass-0-retry-1", "host"))

    def test_an_explicit_retry_assigned_id_follows_the_same_rule(self):
        self.assertEqual(self._record("correctness-critic", "--assign")[0], 0)
        rc, _, err = self._record("correctness-critic", "--dispatch-id", "h-9",
                                  "--assigned-id", "critic-spec-pass-0-retry-1")
        self.assertEqual(rc, 0, err)
        rc, _, err = self._record("correctness-critic", "--dispatch-id", "h-10",
                                  "--assigned-id", "critic-spec-pass-0-retry-1")
        self.assertEqual(rc, 2)
        self.assertIn("retry", err)
        self.assertEqual(len(dispatchlog.load(self.base, self.session)), 2)

    def test_a_second_retry_is_refused_and_writes_nothing(self):
        self._record("code-quality-critic", "--assign")
        self.assertEqual(self._record("code-quality-critic", "--assign", "--retry")[0], 0)
        before = dispatchlog.load(self.base, self.session)
        for extra in (("--assign", "--retry"), ("--assign", "--retry", "--dispatch-id", "h-2", "--source", "host")):
            with self.subTest(extra=extra):
                rc, _, err = self._record("code-quality-critic", *extra)
                self.assertEqual(rc, 2)
                self.assertIn("DISPATCH_INVALID", err)
        self.assertEqual(dispatchlog.load(self.base, self.session), before)

    def test_a_retry_without_an_original_of_that_role_and_pass_is_refused(self):
        rc, _, err = self._record("code-quality-critic", "--assign", "--retry")
        self.assertEqual(rc, 2)
        self.assertIn("no original", err)
        self._record("correctness-critic", "--assign")  # another role's original does not count
        self.assertEqual(self._record("code-quality-critic", "--assign", "--retry")[0], 2)
        with self.assertRaises(ValueError):
            dispatchlog.record(self.base, self.session, "code-quality-critic", "opus",
                               "critic-standards-pass-0-retry-1", "claude", source="root-assigned",
                               assigned_id="critic-standards-pass-0-retry-1")
        self.assertEqual([r["role"] for r in dispatchlog.load(self.base, self.session)], ["correctness-critic"])

    def test_a_third_call_framed_as_the_original_is_refused(self):
        # MAJOR-1: h-1/pass-0, h-2/retry-1, then h-3/pass-0 must not be recorded
        self.assertEqual(self._record("code-quality-critic", "--dispatch-id", "h-1",
                                      "--assigned-id", "critic-standards-pass-0")[0], 0)
        self.assertEqual(self._record("code-quality-critic", "--dispatch-id", "h-2",
                                      "--assigned-id", "critic-standards-pass-0-retry-1")[0], 0)
        before = dispatchlog.load(self.base, self.session)
        for extra in (("--dispatch-id", "h-3", "--assigned-id", "critic-standards-pass-0"),
                      ("--assign", "--dispatch-id", "h-4", "--source", "host")):
            with self.subTest(extra=extra):
                rc, _, err = self._record("code-quality-critic", *extra)
                self.assertEqual(rc, 2)
                self.assertIn("already recorded", err)
        with self.assertRaises(ValueError):  # root-assigned: the id itself is the duplicate
            dispatchlog.record(self.base, self.session, "code-quality-critic", "opus",
                               "critic-standards-pass-0", "claude", source="root-assigned",
                               assigned_id="critic-standards-pass-0")
        self.assertEqual(dispatchlog.load(self.base, self.session), before)

    def test_a_second_root_assigned_original_is_refused_before_any_retry(self):
        self.assertEqual(self._record("security-critic", "--assign")[0], 0)
        rc, _, err = self._record("security-critic", "--assign", "--dispatch-id", "h-5", "--source", "host")
        self.assertEqual(rc, 2)
        self.assertIn("already recorded", err)
        self.assertEqual(len(dispatchlog.load(self.base, self.session)), 1)

    def test_the_same_critic_in_the_next_pass_is_a_new_id(self):
        self.assertEqual(self._record("code-quality-critic", "--dispatch-id", "h-1",
                                      "--assigned-id", "critic-standards-pass-0")[0], 0)
        self.assertEqual(self._record("code-quality-critic", "--dispatch-id", "h-2",
                                      "--assigned-id", "critic-standards-pass-1")[0], 0)

    def test_coder_and_scout_ids_keep_their_prior_uniqueness(self):
        # not tightened: a coder pass may still carry a narrower re-dispatch under a host id
        self.assertEqual(self._record("elite-coder", "--dispatch-id", "c-1", "--assigned-id", "coder-pass-0")[0], 0)
        self.assertEqual(self._record("elite-coder", "--dispatch-id", "c-2", "--assigned-id", "coder-pass-0")[0], 0)
        self.assertEqual(self._record("context-scout", "--assign")[0], 0)
        self.assertEqual(self._record("context-scout", "--assign")[0], 0)  # scout-grounded-2

    def test_retry_needs_assign_and_a_critic(self):
        self._record("elite-coder", "--assign")
        self.assertEqual(self._record("elite-coder", "--assign", "--retry")[0], 2)
        self.assertEqual(self._record("code-quality-critic", "--retry", "--dispatch-id", "h-1")[0], 2)


if __name__ == "__main__":
    unittest.main()
