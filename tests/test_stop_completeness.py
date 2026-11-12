"""Tests for scripts/stop_completeness.py and its Claude Code Stop hook (B10, #28, #51-#54).

Two live failures (Claude Code 2.1.319, candidate dd27652) are reproduced as fixture
transcripts in the measured shapes (a ``type: "user"`` record carrying
``<command-name>/atlas-orchestrator:atlas</command-name>``, its ``isMeta`` skill body,
assistant ``tool_use`` and user ``tool_result`` records):

* ``failing``: atlas invoked, no ``.atlas/`` ledger -> the stop is BLOCKED;
* ``unavailable``: run at OUTPUT ``VERIFIED``, ``tdd`` selected for coder-pass-0, no
  ``redgreen`` record -> an advisory ``observed`` row, no block, ``state.json`` untouched.

Every legitimate stop is pinned silent, the loop bound and ``stop_hook_active`` path are
pinned, and hook-internal errors are pinned fail-open. The call site is pinned too: the
real ``hooks/stop-completeness.sh`` is executed, and so is the exact command string
``hooks/hooks.json`` registers under ``Stop``.
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import activation_contract, ctxstore, dispatchlog  # noqa: E402
from scripts import stop_completeness as sc  # noqa: E402

_HOOK = _ROOT / "hooks" / "stop-completeness.sh"
_MANIFEST = _ROOT / "hooks" / "hooks.json"
_SID = "255a7a9d-2b91-47b8-be0c-57748b477260"
_PAST = "2000-01-01T00:00:00.000Z"
_FUTURE = "2999-01-01T00:00:00.000Z"
_REQUEST = ("Add a subtract(a, b) function to calc.py. verify_cmd: python3 -m unittest -q "
            "success: subtract(5, 3) == 2 scope: calc.py, test_calc.py invocation: headless")


# --------------------------------------------------------------------------- fixture builders
def _slash(cwd: str, args: str = _REQUEST, skill: str = "atlas", ts: str = _PAST,
           uuid: str = "inv-1") -> list[dict]:
    """The two records a ``/atlas-orchestrator:<skill>`` prompt writes (measured shape)."""
    text = ("<command-message>atlas-orchestrator:%s</command-message>\n"
            "<command-name>/atlas-orchestrator:%s</command-name>\n"
            "<command-args>%s</command-args>" % (skill, skill, args))
    return [
        {"type": "user", "uuid": uuid, "timestamp": ts, "cwd": cwd, "sessionId": _SID,
         "isSidechain": False, "message": {"role": "user", "content": text}},
        {"type": "user", "uuid": uuid + "-meta", "timestamp": ts, "cwd": cwd, "isMeta": True,
         "isSidechain": False, "message": {"role": "user", "content": [
             {"type": "text", "text": "Base directory for this skill: /x/skills/atlas\n\n"
              "<command-name>/atlas-orchestrator:atlas</command-name> ATLAS-PRECONDITION-FAILED"}]}},
    ]


def _bash(cwd: str, command: str, output: str, n: int = 1) -> list[dict]:
    return [
        {"type": "assistant", "uuid": "a%d" % n, "timestamp": _PAST, "cwd": cwd, "isSidechain": False,
         "message": {"role": "assistant", "content": [
             {"type": "tool_use", "id": "toolu_%d" % n, "name": "Bash", "input": {"command": command}}]}},
        {"type": "user", "uuid": "r%d" % n, "timestamp": _PAST, "cwd": cwd, "isSidechain": False,
         "message": {"role": "user", "content": [
             {"tool_use_id": "toolu_%d" % n, "type": "tool_result", "content": output,
              "is_error": False}]}},
    ]


def _final(cwd: str, text: str) -> list[dict]:
    return [{"type": "assistant", "uuid": "final", "timestamp": _PAST, "cwd": cwd, "isSidechain": False,
             "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}]


def _write_transcript(path: pathlib.Path, records: list[dict]) -> str:
    noise = [{"type": "queue-operation", "operation": "enqueue", "sessionId": _SID,
              "content": "/atlas-orchestrator:atlas " + _REQUEST},
             {"type": "attachment", "attachment": {"type": "skill_listing"}}]
    path.write_text("".join(json.dumps(r) + "\n" for r in noise + records), encoding="utf-8")
    return str(path)


def _start(cwd: str, packet_extra: dict | None = None, sid: str = _SID) -> tuple[str, str]:
    base = os.path.join(cwd, ".atlas")
    packet = {"intent": _REQUEST, "success_criteria": ["subtract(5, 3) == 2"],
              "scope_paths": ["calc.py"], "verify_cmd": "python3 -m unittest -q"}
    packet.update(packet_extra or {})
    return base, ctxstore.start_run(base, sid, packet)


def _advance_all(base: str, run: str, stages, verdict: str = "OK") -> None:
    for s in stages:
        if s == "OUTPUT":
            ctxstore.advance(base, run, s, verdict=verdict)
        else:
            ctxstore.advance(base, run, s)


_FULL = ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED", "CODED", "VERIFIED", "OUTPUT")


def _payload(transcript: str, cwd: str, active: bool = False) -> dict:
    return {"session_id": _SID, "transcript_path": transcript, "cwd": cwd,
            "hook_event_name": "Stop", "stop_hook_active": active, "permission_mode": "default"}


def _run_hook(payload, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("KIMI_ATLAS_NO_HOOK", None)
    env.update(env_extra or {})
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(["sh", str(_HOOK)], input=data, capture_output=True, text=True,
                          env=env, timeout=60)


def _record(cwd: str) -> dict:
    p = pathlib.Path(cwd, ".atlas", "sessions", _SID + sc.RECORD_DIR_SUFFIX, sc.RECORD_NAME)
    return json.loads(p.read_text(encoding="utf-8"))


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._td.name)
        self.cwd = str(self.tmp / "target")
        os.mkdir(self.cwd)
        self.transcript = self.tmp / "session.jsonl"

    def tearDown(self):
        self._td.cleanup()


# --------------------------------------------------------------------------- detection (pure)
class TestFindInvocation(unittest.TestCase):
    def test_slash_command_in_the_measured_shape(self):
        inv = sc.find_invocation(_slash("/t"))
        self.assertEqual((inv["skill"], inv["via"], inv["uuid"], inv["cwd"]),
                         ("atlas", "slash", "inv-1", "/t"))
        self.assertEqual(inv["args"], _REQUEST)
        self.assertFalse(inv["precondition_failed"])

    def test_bare_and_weave_and_resume_names(self):
        for skill in ("atlas-weave", "atlas-resume"):
            self.assertEqual(sc.find_invocation(_slash("/t", skill=skill))["skill"], skill)
        bare = [{"type": "user", "uuid": "u", "message": {"content": "<command-name>/atlas</command-name>"}}]
        self.assertEqual(sc.find_invocation(bare)["skill"], "atlas")

    def test_skill_tool_use(self):
        rec = {"type": "assistant", "uuid": "a", "timestamp": _PAST, "cwd": "/t", "message": {"content": [
            {"type": "tool_use", "name": "Skill", "input": {"skill": "atlas-orchestrator:atlas",
                                                          "args": "fix it"}}]}}
        inv = sc.find_invocation([rec])
        self.assertEqual((inv["skill"], inv["via"], inv["args"]), ("atlas", "tool", "fix it"))

    def test_unrelated_skills_and_text_never_count(self):
        recs = [
            {"type": "user", "uuid": "u", "message": {"content": "<command-name>/review</command-name>"}},
            {"type": "user", "uuid": "v", "message": {"content": "please use /atlas-orchestrator:atlas"}},
            {"type": "assistant", "uuid": "a", "message": {"content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": "code-review"}}]}},
        ] + _bash("/t", "cat x", "<command-name>/atlas-orchestrator:atlas</command-name>")
        self.assertIsNone(sc.find_invocation(recs))

    def test_meta_skill_body_and_sidechain_are_ignored(self):
        recs = _slash("/t")[1:]  # the isMeta body alone
        recs.append({"type": "user", "isSidechain": True, "uuid": "s",
                     "message": {"content": "<command-name>/atlas-orchestrator:atlas</command-name>"}})
        self.assertIsNone(sc.find_invocation(recs))

    def test_last_invocation_wins(self):
        recs = _slash("/t", uuid="first") + _slash("/t", skill="atlas-resume", uuid="second")
        self.assertEqual(sc.find_invocation(recs)["uuid"], "second")

    def test_precondition_abort_only_from_a_tool_result_after_the_invocation(self):
        before = _bash("/t", "x", "ATLAS-PRECONDITION-FAILED: early", n=9)
        self.assertFalse(sc.find_invocation(before + _slash("/t"))["precondition_failed"])
        after = _slash("/t") + _bash("/t", "python3 - ...", "ATLAS-PRECONDITION-FAILED: import isolation")
        self.assertTrue(sc.find_invocation(after)["precondition_failed"])

    def test_ping(self):
        self.assertTrue(sc.is_ping(sc.find_invocation(_slash("/t", args="ping"))))
        self.assertTrue(sc.is_ping(sc.find_invocation(_slash("/t", args="  "))))
        self.assertFalse(sc.is_ping(sc.find_invocation(_slash("/t"))))
        self.assertFalse(sc.is_ping(sc.find_invocation(_slash("/t", skill="atlas-resume", args=""))))


class TestRunBinding(unittest.TestCase):
    def test_run_created_before_the_invocation_is_not_bound(self):
        inv = {"skill": "atlas", "timestamp": "2026-11-11T23:17:05.369Z"}
        self.assertFalse(sc.run_is_bound(inv, {"created_ts": "2026-11-11T23:15:01Z"}))
        self.assertTrue(sc.run_is_bound(inv, {"created_ts": "2026-11-11T23:17:05Z"}))
        self.assertTrue(sc.run_is_bound(inv, {"created_ts": "2026-11-11T23:17:31Z"}))

    def test_resume_is_never_time_bound(self):
        inv = {"skill": "atlas-resume", "timestamp": _FUTURE}
        self.assertTrue(sc.run_is_bound(inv, {"created_ts": "2026-11-11T23:15:01Z"}))

    def test_unparsable_stamps_cannot_prove_staleness(self):
        self.assertTrue(sc.run_is_bound({"skill": "atlas", "timestamp": "garbage"}, {"created_ts": "x"}))


class TestDecide(unittest.TestCase):
    inc = {"verdict": "incomplete", "kind": "no-ledger", "missing": ["x"]}

    def test_pass_is_silent(self):
        self.assertEqual(sc.decide({"verdict": "pass"}, None, "u", False), "silent")

    def test_bounded(self):
        self.assertEqual(sc.decide(self.inc, None, "u", False), "block")
        self.assertEqual(sc.decide(self.inc, {"invocation_uuid": "u", "blocks": 1}, "u", True), "block")
        self.assertEqual(sc.decide(self.inc, {"invocation_uuid": "u", "blocks": sc.MAX_BLOCKS}, "u", True),
                         "release")
        self.assertEqual(sc.decide(self.inc, {"invocation_uuid": "u", "outcome": "INCOMPLETE",
                                              "blocks": sc.MAX_BLOCKS}, "u", False), "released")

    def test_a_new_invocation_resets_the_count(self):
        self.assertEqual(sc.decide(self.inc, {"invocation_uuid": "old", "blocks": 9,
                                              "outcome": "INCOMPLETE"}, "new", False), "block")


# --------------------------------------------------------------------------- hook (real script)
class TestLiveFailureFailing(_Tmp):
    """Live failure 1: the skill loaded, the model made the change itself, no ledger."""

    def _transcript(self):
        recs = (_slash(self.cwd)
                + _bash(self.cwd, "echo SID=$ATLAS_SESSION_ID && cat calc.py", "SID=%s" % _SID, 1)
                + _bash(self.cwd, "git worktree add ... && python3 -m unittest -q", "OK", 2)
                + _final(self.cwd, "I did not run atlas's full state machine. Change made."))
        return _write_transcript(self.transcript, recs)

    def test_blocks_with_a_reason_naming_the_missing_ledger(self):
        res = _run_hook(_payload(self._transcript(), self.cwd))
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("run ledger", out["reason"])
        self.assertIn("ctxstore.start_run", out["reason"])
        rec = _record(self.cwd)
        self.assertEqual((rec["blocks"], rec["outcome"], rec["kind"], rec["invocation_uuid"]),
                         (1, "BLOCKED", "no-ledger", "inv-1"))

    def test_loop_is_bounded_then_released_as_incomplete_once(self):
        t = self._transcript()
        first = json.loads(_run_hook(_payload(t, self.cwd)).stdout)
        second = json.loads(_run_hook(_payload(t, self.cwd, active=True)).stdout)
        self.assertEqual((first["decision"], second["decision"]), ("block", "block"))
        third = _run_hook(_payload(t, self.cwd, active=True))
        msg = json.loads(third.stdout)
        self.assertNotIn("decision", msg)
        self.assertIn("INCOMPLETE", msg["systemMessage"])
        self.assertIn("UNVERIFIED", msg["systemMessage"])
        rec = _record(self.cwd)
        self.assertEqual((rec["outcome"], rec["final_status"], rec["blocks"]),
                         ("INCOMPLETE", "UNVERIFIED", sc.MAX_BLOCKS))
        # Later stops (e.g. ordinary turns after an abandoned run) stay silent.
        for active in (False, True):
            again = _run_hook(_payload(t, self.cwd, active=active))
            self.assertEqual((again.returncode, again.stdout), (0, ""))

    def test_stop_hook_active_never_blocks_without_a_persisted_count(self):
        t = self._transcript()
        atlas = pathlib.Path(self.cwd, ".atlas")
        atlas.mkdir()
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, atlas / "sessions")  # the record can never be written
        res = _run_hook(_payload(t, self.cwd, active=True))
        self.assertEqual(res.returncode, 0)
        self.assertNotIn("decision", json.loads(res.stdout))
        self.assertEqual(list(elsewhere.iterdir()), [])
        # Without stop_hook_active the host's own flag bounds it: one block is allowed.
        self.assertEqual(json.loads(_run_hook(_payload(t, self.cwd)).stdout)["decision"], "block")

    def test_a_new_invocation_gets_its_own_budget(self):
        t = self._transcript()
        for active in (False, True, True):
            _run_hook(_payload(t, self.cwd, active=active))
        recs = (_slash(self.cwd) + _final(self.cwd, "done")
                + _slash(self.cwd, uuid="inv-2") + _final(self.cwd, "done again"))
        t2 = _write_transcript(self.tmp / "s2.jsonl", recs)
        out = json.loads(_run_hook(_payload(t2, self.cwd)).stdout)
        self.assertEqual(out["decision"], "block")
        self.assertEqual(_record(self.cwd)["invocation_uuid"], "inv-2")

    def test_a_previous_requests_finished_run_does_not_vouch_for_this_one(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, _FULL)
        recs = _slash(self.cwd, ts=_FUTURE) + _final(self.cwd, "done")
        res = _run_hook(_payload(_write_transcript(self.transcript, recs), self.cwd))
        self.assertEqual(json.loads(res.stdout)["decision"], "block")
        self.assertIsNone(_record(self.cwd)["run_id"])

    def test_the_invocation_cwd_is_used_when_the_session_cwd_moved(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, _FULL)
        moved = self.tmp / "worktree"
        moved.mkdir()
        res = _run_hook(_payload(self._transcript(), str(moved)))
        self.assertEqual((res.returncode, res.stdout), (0, ""))


class TestLiveFailureUnavailable(_Tmp):
    """Live failure 2: OUTPUT VERIFIED, tdd selected for coder-pass-0, redgreen never ran."""

    def _run_to_output(self, with_redgreen: bool) -> tuple[str, str]:
        base, run = _start(self.cwd)
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED"))
        activation_contract.record_coder_dispatch(base, run, 0, host="claude")
        _advance_all(base, run, ("CODED", "VERIFIED"))
        if with_redgreen:
            ctxstore.write_artifact(base, run, "redgreen.json", {"differential": "claimed-only"})
            self.assertTrue(activation_contract.record_activation(base, run, "observed", {
                "skill": "tdd", "dispatch_id": dispatchlog.DIFFERENTIAL_ID, "role": "root",
                "status": "MISSING", "reason": "runtime-crash",
                "details": {"differential": "claimed-only"}}))
        _advance_all(base, run, ("OUTPUT",))
        return base, run

    def _hook(self):
        recs = _slash(self.cwd) + _final(self.cwd, "VERIFIED")
        return _run_hook(_payload(_write_transcript(self.transcript, recs), self.cwd))

    def test_records_the_missing_observation_advisorily_without_blocking(self):
        base, run = self._run_to_output(with_redgreen=False)
        state_path = pathlib.Path(base, run, "state.json")
        before = state_path.read_bytes()
        res = self._hook()
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        self.assertEqual(state_path.read_bytes(), before)  # verdict/final_status untouched
        self.assertEqual(ctxstore.get_state(base, run)["final_status"], "VERIFIED")
        rows = [e for e in activation_contract.load_activations(base, run)["observed"]
                if e.get("skill") == "tdd"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "EVIDENCE_MISSING")
        self.assertEqual(rows[0]["dispatch_id"], dispatchlog.DIFFERENTIAL_ID)
        self.assertEqual(rows[0]["details"]["coder_dispatch"], "coder-pass-0")
        self.assertEqual(rows[0]["details"]["recorded_by"], sc.RECORDED_BY)
        self.assertFalse(pathlib.Path(base, "sessions", _SID + sc.RECORD_DIR_SUFFIX).exists())
        # Idempotent across repeated stops.
        self._hook()
        rows = [e for e in activation_contract.load_activations(base, run)["observed"]
                if e.get("skill") == "tdd"]
        self.assertEqual(len(rows), 1)

    def test_a_redgreen_record_means_nothing_is_added(self):
        base, run = self._run_to_output(with_redgreen=True)
        before = pathlib.Path(base, run, "activations.json").read_bytes()
        res = self._hook()
        self.assertEqual((res.returncode, res.stdout), (0, ""))
        self.assertEqual(pathlib.Path(base, run, "activations.json").read_bytes(), before)

    def test_gap_rule_counts_one_redgreen_record_per_selected_pass(self):
        sel = lambda p: {"skill": "tdd", "status": "SELECTED", "role": "elite-coder",  # noqa: E731
                         "details": {"assigned_id": "coder-pass-%d" % p}}
        obs = {"skill": "tdd", "dispatch_id": "differential"}
        ours = {"skill": "tdd", "dispatch_id": "differential", "details": {"recorded_by": sc.RECORDED_BY}}
        acts = {"selected": [sel(0), sel(1)], "observed": [obs, ours]}
        self.assertEqual(sc.tdd_observation_gaps({}, acts), [1])
        self.assertEqual(sc.tdd_observation_gaps({}, {"selected": [], "observed": []}), [])


class TestIncompleteRuns(_Tmp):
    def _hook(self, active=False, skill="atlas"):
        recs = _slash(self.cwd, skill=skill) + _final(self.cwd, "done")
        return _run_hook(_payload(_write_transcript(self.transcript, recs), self.cwd, active))

    def test_run_stopped_before_output_blocks_naming_the_remaining_stages(self):
        base, run = _start(self.cwd, {"invocation_form": "headless"})
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED"))
        ctxstore.write_artifact_atomic(base, run, "headless_gate.json", '{"decision": "proceed"}')
        _advance_all(base, run, ("TRIAGED", "GROUNDED", "CODED"))
        out = json.loads(self._hook().stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("VERIFIED, OUTPUT", out["reason"])
        self.assertIn("stopped at CODED", out["reason"])

    def test_released_incomplete_run_gets_a_run_scoped_record(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED"))
        for active in (False, True):
            self.assertEqual(json.loads(self._hook(active).stdout)["decision"], "block")
        self.assertIn("systemMessage", json.loads(self._hook(True).stdout))
        art = ctxstore.read_artifact(base, run, sc.RUN_ARTIFACT)
        self.assertEqual((art["outcome"], art["final_status"], art["run_id"]),
                         ("INCOMPLETE", "UNVERIFIED", run))
        st = ctxstore.get_state(base, run)
        self.assertNotIn("final_status", st)  # state.json is never written by the hook
        self.assertEqual(st["current_state"], "INTENT_CAPTURED")

    def test_verified_with_a_skipped_mandatory_stage_blocks(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED", "TRIAGED", "CODED", "VERIFIED", "OUTPUT"))
        out = json.loads(self._hook().stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("GROUNDED", out["reason"])
        self.assertIn("Do NOT call ctxstore.advance", out["reason"])

    def test_weave_root_before_output_blocks(self):
        base, run = _start(self.cwd)
        ctxstore.write_artifact(base, run, "machine.json", {"machine": "weave"})
        ctxstore.advance(base, run, "DECOMPOSED")
        self.assertEqual(json.loads(self._hook(skill="atlas-weave").stdout)["decision"], "block")


class TestLegitimateStopsAreSilent(_Tmp):
    def _silent(self, recs, cwd=None):
        res = _run_hook(_payload(_write_transcript(self.transcript, recs), cwd or self.cwd))
        self.assertEqual((res.returncode, res.stdout), (0, ""), res.stderr)

    def test_ordinary_session_is_a_noop_and_creates_nothing(self):
        recs = [{"type": "user", "uuid": "u", "message": {"content": "hello"}}] + _final(self.cwd, "hi")
        self._silent(recs)
        self.assertFalse(pathlib.Path(self.cwd, ".atlas").exists())

    def test_ping(self):
        self._silent(_slash(self.cwd, args="ping") + _final(self.cwd, "atlas-orchestrator loaded OK"))
        self.assertFalse(pathlib.Path(self.cwd, ".atlas").exists())

    def test_precondition_abort(self):
        self._silent(_slash(self.cwd) + _bash(self.cwd, "python3 - ...",
                                              "ATLAS-PRECONDITION-FAILED: $ATLAS_SESSION_ID is empty"))

    def test_headless_run_parked_awaiting_input(self):
        base, run = _start(self.cwd, {"invocation_form": "headless", "verify_cmd": ""})
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED"))
        amb = self.tmp / "amb.json"
        amb.write_text("[]", encoding="utf-8")
        from scripts import headless_gate
        with redirect_stdout(io.StringIO()):
            self.assertEqual(headless_gate.main(["check", base, _SID, str(amb)]), 3)
        self.assertEqual(ctxstore.get_state(base, run)["clarify_status"], "awaiting_input")
        self._silent(_slash(self.cwd) + _final(self.cwd, "questions"))

    def test_interactive_clarify_round(self):
        base, run = _start(self.cwd, {"invocation_form": "interactive"})
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED", "CLARIFY"))
        self._silent(_slash(self.cwd) + _final(self.cwd, "1. Which name? (recommend: subtract)"))

    def test_interactive_pre_code_approval_gate(self):
        base, run = _start(self.cwd, {"invocation_form": "interactive"})
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED"))
        ctxstore.write_artifact(base, run, "plan.md", "plan")
        self._silent(_slash(self.cwd) + _final(self.cwd, "Approve / Adjust plan / Cancel"))

    def test_user_cancelled_run(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED"))
        ctxstore.advance(base, run, "OUTPUT", verdict="UNVERIFIED", cancelled=True)
        self._silent(_slash(self.cwd) + _final(self.cwd, "cancelled"))

    def test_run_at_output_with_final_status(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, _FULL)
        self._silent(_slash(self.cwd) + _final(self.cwd, "VERIFIED"))

    def test_unverified_output_with_a_gap_claims_no_success(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, ("INIT", "INTENT_CAPTURED", "TRIAGED", "CODED", "VERIFIED", "OUTPUT"),
                     verdict="UNVERIFIED")
        self._silent(_slash(self.cwd) + _final(self.cwd, "UNVERIFIED"))

    def test_weave_root_at_output(self):
        base, run = _start(self.cwd)
        ctxstore.write_artifact(base, run, "machine.json", {"machine": "weave"})
        for s in ("DECOMPOSED", "BUDGETED", "INTEGRATE", "AGGREGATE"):
            ctxstore.advance(base, run, s)
        ctxstore.advance(base, run, "OUTPUT", verdict="OK")
        self._silent(_slash(self.cwd, skill="atlas-weave") + _final(self.cwd, "VERIFIED"))

    def test_resume_with_nothing_to_resume(self):
        self._silent(_slash(self.cwd, skill="atlas-resume", args="") + _final(self.cwd, "nothing to resume"))

    def test_resume_of_an_older_finished_run(self):
        base, run = _start(self.cwd)
        _advance_all(base, run, _FULL)
        self._silent(_slash(self.cwd, skill="atlas-resume", ts=_FUTURE) + _final(self.cwd, "VERIFIED"))


class TestFailOpen(_Tmp):
    def test_garbage_inputs_exit_zero_silently(self):
        for payload in ("not json", "[1, 2]", "", json.dumps({"transcript_path": 7}),
                        json.dumps(_payload(str(self.tmp), self.cwd)),          # a directory
                        json.dumps(_payload(str(self.tmp / "absent"), self.cwd)),
                        json.dumps(dict(_payload("x", self.cwd), hook_event_name="SubagentStop"))):
            with self.subTest(payload=payload[:40]):
                res = _run_hook(payload)
                self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_internal_error_fails_open_in_process(self):
        t = _write_transcript(self.transcript, _slash(self.cwd))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sc, "evaluate", side_effect=RuntimeError("boom")), \
                mock.patch("sys.stdin", io.StringIO(json.dumps(_payload(t, self.cwd)))), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(sc.main(["hook"]), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("boom", err.getvalue())

    def test_missing_python_fails_open(self):
        import shutil
        t = _write_transcript(self.transcript, _slash(self.cwd))
        bin_dir = self.tmp / "bin"  # sh and dirname only: no python3 on PATH
        bin_dir.mkdir()
        for tool in ("sh", "dirname"):
            os.symlink(shutil.which(tool), bin_dir / tool)
        res = _run_hook(_payload(t, self.cwd), {"PATH": str(bin_dir)})
        self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_opt_out_escape(self):
        t = _write_transcript(self.transcript, _slash(self.cwd))
        res = _run_hook(_payload(t, self.cwd), {"KIMI_ATLAS_NO_HOOK": "1"})
        self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_hostile_cwd_module_is_never_imported(self):
        pathlib.Path(self.cwd, "json.py").write_text("raise SystemExit('hijacked')\n", encoding="utf-8")
        scripts_dir = pathlib.Path(self.cwd, "scripts")
        scripts_dir.mkdir()
        (scripts_dir / "__init__.py").write_text("", encoding="utf-8")
        (scripts_dir / "ctxstore.py").write_text("raise SystemExit('hijacked')\n", encoding="utf-8")
        t = _write_transcript(self.transcript, _slash(self.cwd))
        env = {"PYTHONPATH": self.cwd}
        res = subprocess.run(["sh", str(_HOOK)], input=json.dumps(_payload(t, self.cwd)),
                             capture_output=True, text=True, cwd=self.cwd,
                             env=dict(os.environ, **env), timeout=60)
        self.assertEqual(json.loads(res.stdout)["decision"], "block")
        self.assertFalse((scripts_dir / "__pycache__").exists())

    def test_cli_usage_is_fail_open(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(sc.main([]), 0)


class TestRegistration(_Tmp):
    """Pin the call site: hooks.json's Stop command, executed as registered."""

    def _stop_commands(self) -> list[str]:
        manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
        return [h.get("command", "") for e in manifest["hooks"].get("Stop", []) for h in e.get("hooks", [])]

    def test_stop_registers_exactly_the_completeness_hook(self):
        self.assertEqual(self._stop_commands(), ['sh "$CLAUDE_PLUGIN_ROOT/hooks/stop-completeness.sh"'])
        self.assertTrue(os.access(_HOOK, os.X_OK))

    def test_the_registered_command_blocks_the_failing_shape(self):
        t = _write_transcript(self.transcript, _slash(self.cwd) + _final(self.cwd, "done"))
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=str(_ROOT))
        env.pop("KIMI_ATLAS_NO_HOOK", None)
        res = subprocess.run(["sh", "-c", self._stop_commands()[0]], input=json.dumps(_payload(t, self.cwd)),
                             capture_output=True, text=True, cwd=self.cwd, env=env, timeout=60)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout)["decision"], "block")

    def test_other_hosts_manifests_do_not_register_it(self):
        for rel in ("hooks.json", "dist/antigravity/hooks.json"):
            with self.subTest(manifest=rel):
                self.assertNotIn("stop-completeness", (_ROOT / rel).read_text(encoding="utf-8"))
        self.assertNotIn("stop-completeness",
                         (_ROOT / "runtimes" / "antigravity" / "runtime.json").read_text(encoding="utf-8"))

    def test_module_never_imports_the_gate_entry_points(self):
        import ast
        tree = ast.parse((_ROOT / "scripts" / "stop_completeness.py").read_text(encoding="utf-8"))
        used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                and isinstance(n.value, ast.Name) and n.value.id == "verdict"}
        self.assertEqual(used, {"missing_stages"})  # never gate / merge / final_status
        calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertNotIn("print", calls)


if __name__ == "__main__":
    unittest.main()
