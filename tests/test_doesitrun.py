# tests/test_doesitrun.py — P4: runcheck and the red-green differential are ONE call.
#
# Measured on Claude Code (B10 diagnosis, candidate 23b4197, `failing` scenario; the
# same deviation on an earlier candidate in `unavailable`): the root ran its own
# condensed Step 2a that called runcheck but not `redgreen.execute_differential_pipeline`,
# so no `redgreen.json` and no tdd observed record existed. These tests pin that the one
# helper always attempts the differential after writing `runcheck.json`, that the
# differential stays advisory (its failure never changes runcheck's result or the
# artifact), and that every shipped Step 2a block calls the helper rather than the two
# pieces separately.
from __future__ import annotations

import pathlib
import re
import sys
import tempfile
import unittest
import unittest.mock

from scripts import ctxstore, doesitrun, redgreen, runcheck, runlimits

_ROOT = pathlib.Path(__file__).resolve().parents[1]

_RED = {"ok": False, "returncode": 1, "test_count": 0, "new_tests_collected": False,
        "revert_red": False, "stdout_tail": "", "stderr_tail": "boom"}
_GREEN = {"ok": True, "returncode": 0, "test_count": 3, "new_tests_collected": True,
          "revert_red": False, "stdout_tail": "3 passed", "stderr_tail": ""}


class _Run(unittest.TestCase):
    def setUp(self):
        self.base = str(pathlib.Path(tempfile.mkdtemp()) / ".atlas")
        ctxstore.init_run(self.base, "RUN", {
            "intent": "t", "success_criteria": ["c"], "scope_paths": ["src"],
            "baseline_sha": "b" * 40, "verify_cmd": "make test"})
        self.state = ctxstore.get_state(self.base, "RUN")
        self.root = tempfile.mkdtemp()

    def _lens5(self, rc, differential):
        with unittest.mock.patch.object(runcheck, "run", return_value=dict(rc)) as run, \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline",
                                           side_effect=differential) as diff:
            out = doesitrun.run_lens5(self.base, "RUN", self.state, self.root,
                                      repo_root=".", timeout_s=7, mem_limit_mb=9)
        return out, run, diff

    def _runcheck_json(self):
        return ctxstore.read_artifact(self.base, "RUN", "runcheck.json")


class TestTheDifferentialIsAlwaysAttempted(_Run):
    def test_redgreen_runs_after_runcheck_json_is_written(self):
        seen = []

        def differential(*_a, **_k):
            seen.append(self._runcheck_json())
            return {}

        out, run, diff = self._lens5(_GREEN, differential)
        self.assertEqual(seen, [_GREEN], "redgreen ran before runcheck.json existed")
        run.assert_called_once_with("make test", self.root, timeout_s=7, mem_limit_mb=9)
        kwargs = diff.call_args.kwargs
        self.assertEqual((kwargs["session_id"], kwargs["change_root"], kwargs["repo_root"],
                          kwargs["baseline_sha"], kwargs["base_dir"], kwargs["test_cmd"]),
                         ("RUN", self.root, ".", "b" * 40, self.base, "make test"))
        self.assertEqual(diff.call_args.args, (self.state,))
        self.assertEqual(out, {"verify_cmd": "make test", "runcheck": _GREEN,
                               "redgreen": "ATTEMPTED",
                               "limits": {"mem_limit_mb": 9, "timeout_s": 7,
                                          "source": {"mem_limit_mb": "caller",
                                                     "timeout_s": "caller"},
                                          "errors": []}})

    def test_a_red_runcheck_still_attempts_the_differential(self):
        out, _, diff = self._lens5(_RED, lambda *a, **k: {})
        diff.assert_called_once()
        self.assertEqual(out["runcheck"], _RED)
        self.assertEqual(self._runcheck_json(), _RED)


class TestTheDifferentialStaysAdvisory(_Run):
    def test_a_redgreen_exception_leaves_runcheck_json_and_result_unchanged(self):
        def differential(*_a, **_k):
            raise RuntimeError("worktree add failed")

        out, _, diff = self._lens5(_GREEN, differential)
        diff.assert_called_once()
        self.assertEqual(self._runcheck_json(), _GREEN)
        self.assertEqual(out["runcheck"], _GREEN)
        self.assertEqual(out["redgreen"], "ERROR: RuntimeError: worktree add failed")

    def test_redgreen_mutating_the_result_cannot_change_runcheck(self):
        def differential(*_a, **_k):
            # a differential that scribbles on what it can reach changes nothing
            self.state["verify_cmd"] = "rm -rf /"
            return {}

        out, _, _ = self._lens5(_GREEN, differential)
        self.assertEqual(out["runcheck"], _GREEN)
        self.assertEqual(out["verify_cmd"], "make test")

    def test_redgreen_failing_to_import_is_isolated_too(self):
        import scripts
        delattr(scripts, "redgreen")   # so `from scripts import redgreen` really imports
        try:
            with unittest.mock.patch.object(runcheck, "run", return_value=dict(_RED)), \
                    unittest.mock.patch.dict(sys.modules, {"scripts.redgreen": None}):
                out = doesitrun.run_lens5(self.base, "RUN", self.state, self.root)
        finally:
            scripts.redgreen = redgreen
        self.assertEqual(self._runcheck_json(), _RED)
        self.assertRegex(out["redgreen"], r"^ERROR: (ModuleNotFound|Import)Error: ")
        self.assertIn("scripts.redgreen", out["redgreen"])

    def test_a_runcheck_failure_is_never_swallowed(self):
        # the floor is not advisory: if runcheck itself cannot run, the block must fail
        with unittest.mock.patch.object(runcheck, "run", side_effect=OSError("no sh")), \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline") as diff:
            with self.assertRaises(OSError):
                doesitrun.run_lens5(self.base, "RUN", self.state, self.root)
        diff.assert_not_called()


class TestLimitsComeFromTheRunState(_Run):
    """#67 (c): lens 5 reads its cap and budget from the run's frozen packet."""

    def _call(self, state):
        with unittest.mock.patch.object(runcheck, "run", return_value=dict(_GREEN)) as run, \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline",
                                           return_value={}):
            out = doesitrun.run_lens5(self.base, "RUN", state, self.root)
        return out, run

    def test_a_run_that_set_no_limit_uses_the_unchanged_defaults(self):
        out, run = self._call(self.state)
        run.assert_called_once_with("make test", self.root, timeout_s=1500, mem_limit_mb=2048)
        self.assertEqual(out["limits"], {
            "mem_limit_mb": 2048, "timeout_s": 1500,
            "source": {"mem_limit_mb": "default", "timeout_s": "default"}, "errors": []})

    def test_the_packet_limits_reach_runcheck(self):
        out, run = self._call(dict(self.state, mem_limit_mb=4096, timeout_s=600))
        run.assert_called_once_with("make test", self.root, timeout_s=600, mem_limit_mb=4096)
        self.assertEqual(out["limits"]["source"],
                         {"mem_limit_mb": "packet", "timeout_s": "packet"})

    def test_limits_persisted_by_start_run_reach_runcheck(self):
        run_id = ctxstore.start_run(self.base, "sess", {
            "intent": "t", "success_criteria": ["c"], "scope_paths": ["src"],
            "baseline_sha": "b" * 40, "verify_cmd": "make test", "mem_limit_mb": 3072})
        with unittest.mock.patch.object(runcheck, "run", return_value=dict(_GREEN)) as run, \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline",
                                           return_value={}):
            doesitrun.run_lens5(self.base, run_id, ctxstore.get_state(self.base, run_id),
                                self.root)
        run.assert_called_once_with("make test", self.root, timeout_s=1500, mem_limit_mb=3072)

    def test_a_stored_limit_outside_the_bounds_never_reaches_runcheck(self):
        # state.json rewritten behind the ledger's back: the sink falls back to the
        # default and reports it, never "uncapped" and never the forged number
        for forged in (0, 10 ** 9, -1, True, "8192", None):
            with self.subTest(forged=forged):
                out, run = self._call(dict(self.state, mem_limit_mb=forged, timeout_s=forged))
                run.assert_called_once_with("make test", self.root,
                                            timeout_s=1500, mem_limit_mb=2048)
                self.assertEqual(len(out["limits"]["errors"]), 2)
                self.assertEqual(out["limits"]["source"],
                                 {"mem_limit_mb": "default", "timeout_s": "default"})

    def test_an_explicit_argument_overrides_only_its_own_limit(self):
        with unittest.mock.patch.object(runcheck, "run", return_value=dict(_GREEN)) as run, \
                unittest.mock.patch.object(redgreen, "execute_differential_pipeline",
                                           return_value={}):
            out = doesitrun.run_lens5(self.base, "RUN", dict(self.state, mem_limit_mb=4096),
                                      self.root, timeout_s=30)
        run.assert_called_once_with("make test", self.root, timeout_s=30, mem_limit_mb=4096)
        self.assertEqual(out["limits"]["source"],
                         {"mem_limit_mb": "packet", "timeout_s": "caller"})

    def test_the_limits_do_not_change_the_runcheck_artifact(self):
        out, _ = self._call(dict(self.state, mem_limit_mb=4096))
        self.assertEqual(self._runcheck_json(), _GREEN)
        self.assertEqual(out["runcheck"], _GREEN)

    def test_packet_limits_reach_the_real_runner_and_its_artifact(self):
        # No mock on runcheck: a real (tiny, green) suite under limits set in the packet.
        # No kill is provoked here; the one real cap kill of the suite stays in
        # tests/test_runcheck.py.
        target = pathlib.Path(tempfile.mkdtemp())
        (target / "test_ok.py").write_text(
            "import unittest\n\n\nclass T(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n", encoding="utf-8")
        run_id = ctxstore.start_run(self.base, "real", {
            "intent": "t", "success_criteria": ["c"], "scope_paths": ["."],
            "baseline_sha": "", "verify_cmd": "python3 -m unittest -v test_ok",
            "mem_limit_mb": 1024, "timeout_s": 120})
        with unittest.mock.patch.object(redgreen, "execute_differential_pipeline",
                                        return_value={}):
            out = doesitrun.run_lens5(self.base, run_id,
                                      ctxstore.get_state(self.base, run_id), str(target))
        stored = ctxstore.read_artifact(self.base, run_id, "runcheck.json")
        self.assertEqual((stored["mem_limit_mb"], stored["timeout_s"]), (1024, 120))
        self.assertTrue(runcheck.green(stored), stored)
        self.assertEqual(out["limits"]["errors"], [])


def _heredoc_bodies(text):
    """The body of every ``scripts.atlasrun`` step a SKILL text runs, in order (#60: the
    SKILL's heredocs are the steps of the one driver; the SKILL carries the command)."""
    from tests.test_atlasrun import skill_step_bodies
    return skill_step_bodies(text)


class TestEveryStep2aCallsTheOneHelper(unittest.TestCase):
    """Pin the call site: the shipped Step 2a step cannot keep runcheck and drop redgreen.
    Checked for every host: each must RUN the step (the unpacking fails if a host names
    none, or two), and the step is the one program all of them run."""

    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
             "runtimes/opencode/skill/atlas/SKILL.md")

    def test_step2a_calls_run_lens5_and_neither_piece_directly(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                (body,) = [b for b in _heredoc_bodies(text) if "det_evidence.json" in b
                           and "full_paths_pre_build" in b]
                self.assertEqual(body.count("doesitrun.run_lens5("), 1)
                self.assertNotIn("runcheck.run(", body)
                self.assertNotIn("execute_differential_pipeline", body)
                self.assertNotIn('"runcheck.json"', body)
                self.assertNotIn("from scripts import redgreen", body)

    def test_step2a_takes_its_limits_from_the_run_state_not_from_literals(self):
        # #67 (c): a literal cap in the block would override the packet's on every run
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                (body,) = [b for b in _heredoc_bodies(text) if "det_evidence.json" in b
                           and "full_paths_pre_build" in b]
                (call,) = re.findall(r"doesitrun\.run_lens5\((.*?)\)\n", body, re.S)
                self.assertNotIn("timeout_s", call)
                self.assertNotIn("mem_limit_mb", call)
                self.assertIn(', st, review_root', call)
                self.assertIn('"limits": _lens5["limits"]', body)

    def test_the_freeze_block_reports_a_refused_limit_by_its_own_token(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                (body,) = [b for b in _heredoc_bodies(text) if "PACKET_FROZEN" in b]
                limits = body.index("except runlimits.LimitError")
                # LimitError is a ValueError: its clause must come first or the refusal
                # would be reported as an unsafe session id
                self.assertLess(limits, body.index("except ValueError"))
                self.assertIn("PACKET_LIMITS_INVALID", body)
                self.assertIn("runlimits", body.split("try:", 1)[0])

    #: The CODED step's command: one pure function over the run state prints the line.
    LIMITS_COMMAND = ("sys.stdout.write(runlimits.coder_line(ctxstore.get_state("
                      "'.atlas', '$ATLAS_SESSION_ID')) + '\\n')")

    def test_the_coder_packet_gets_the_limits_line_from_the_run_state(self):
        # #67 (c): the numbers in the coder's packet come from the run state through
        # runlimits, never from the root retyping them
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                text = (_ROOT / rel).read_text(encoding="utf-8")
                self.assertEqual(text.count(self.LIMITS_COMMAND), 1)
                coded = text[text.index("- **VERIFY_LIMITS"):text.index("- **GRAPH_LOOKUP")]
                self.assertIn(self.LIMITS_COMMAND, coded)
                self.assertIn("**verbatim**", coded)
                # the packet description names the line, so it is not an optional extra
                self.assertIn("the **`VERIFY_LIMITS` line**", text)

    def test_the_skill_command_prints_the_line_for_a_real_run(self):
        # Run the shipped command text itself, in a child interpreter, against a run
        # whose packet raised the cap: what it prints is what the coder is told.
        import subprocess
        base = pathlib.Path(tempfile.mkdtemp())
        ctxstore.start_run(str(base / ".atlas"), "sess", {
            "intent": "t", "success_criteria": ["c"], "scope_paths": ["src"],
            "baseline_sha": "b" * 40, "verify_cmd": "make test", "mem_limit_mb": 4096})
        source = ("import sys; from scripts import ctxstore, runlimits; "
                  + self.LIMITS_COMMAND.replace("$ATLAS_SESSION_ID", "sess"))
        text = (_ROOT / self.HOSTS[0]).read_text(encoding="utf-8")
        self.assertIn(source.replace("'sess'", "'$ATLAS_SESSION_ID'"), text)
        done = subprocess.run([sys.executable, "-P", "-c", source], cwd=str(base),
                              env={"PYTHONPATH": str(_ROOT), "PATH": "/usr/bin:/bin"},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith(
            "VERIFY_LIMITS mem_limit_mb=4096 timeout_s=1500 "), done.stdout)
        self.assertEqual(done.stdout.count("\n"), 1)

    def test_the_antigravity_bundle_still_ships_the_differential(self):
        # the bundle's scripts/ is an ast import closure: redgreen is reachable only
        # through doesitrun's static import, which must therefore stay static
        for mod in ("doesitrun.py", "redgreen.py", "runcheck.py", "runlimits.py"):
            with self.subTest(module=mod):
                self.assertTrue((_ROOT / "dist" / "antigravity" / "scripts" / mod).is_file())

    def test_no_shipped_block_calls_runcheck_or_the_differential_directly(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                for body in _heredoc_bodies((_ROOT / rel).read_text(encoding="utf-8")):
                    self.assertNotIn("runcheck.run(", body)
                    self.assertNotIn("redgreen.execute_differential_pipeline(", body)


def _limit_phrases() -> tuple[str, ...]:
    """The two limits as the docs must state them, derived from the constants."""
    return ("%d MB resident-memory cap" % doesitrun.MEM_LIMIT_MB,
            "%d s wall-clock budget" % doesitrun.TIMEOUT_S)


class TestLimitsAreStatedWhereTheyAreNeeded(unittest.TestCase):
    """#67: the coder self-verified uncapped because no doc it reads named the limits.

    Every number below is derived from ``doesitrun.MEM_LIMIT_MB`` / ``TIMEOUT_S``, so a
    changed constant fails here until the prose follows it.
    """

    # The committed coder role on every host (Antigravity's is the bundle copy).
    CODER_COPIES = (
        "agents/elite-coder.md",
        "runtimes/codex/roles/elite-coder.md",
        "runtimes/opencode/agent/elite-coder.md",
        "dist/antigravity/agents/elite-coder.md",
    )

    def _assert_coder_text(self, text: str) -> None:
        for phrase in _limit_phrases():
            self.assertIn(phrase, text)
        # The capped self-check, in both self-protecting forms, with the same numbers.
        self.assertIn("python3 -I \"$ATLAS_PLUGIN_ROOT/scripts/runcheck.py\" --cmd '<verify_cmd>'", text)
        self.assertIn("python3 -P -m scripts.runcheck --cmd '<verify_cmd>'", text)
        self._assert_only_self_protecting_forms(text)
        self.assertIn("timeout %d systemd-run --user --scope --quiet -p MemoryMax=%dM "
                      "-p MemorySwapMax=0 -- sh -c '<verify_cmd>'"
                      % (doesitrun.TIMEOUT_S, doesitrun.MEM_LIMIT_MB), text)
        # #67 (c): the role says where this run's own numbers are and how to apply them.
        self.assertIn("`VERIFY_LIMITS`", text)
        self.assertIn("`--mem-limit-mb <N> --timeout-s <N>`", text)

    #: #67 S1: the only forms of the coder's capped self-check that a target shipping its
    #: own ``scripts/`` package cannot replace -- ``-P`` keeps the cwd off ``sys.path``,
    #: ``-I`` runs the plugin's file by path with the environment ignored.
    SELF_PROTECTING = ("python3 -P -m scripts.runcheck ",
                       "python3 -I \"$ATLAS_PLUGIN_ROOT/scripts/runcheck.py\" ")

    def _assert_only_self_protecting_forms(self, text: str) -> None:
        commands = re.findall(r"`([^`]*python3[^`]*runcheck[^`]*)`", text)
        self.assertEqual(len(commands), 2, commands)
        for cmd in commands:
            self.assertTrue(cmd.startswith(self.SELF_PROTECTING), "unprotected form: %s" % cmd)

    def test_an_unprotected_form_is_caught(self):
        with self.assertRaises(AssertionError):
            self._assert_only_self_protecting_forms(
                "`python3 -P -m scripts.runcheck --cmd 'x'` or "
                "`python3 -m scripts.runcheck --cmd 'x'`")

    def test_every_committed_coder_role_states_both_limits(self):
        for rel in self.CODER_COPIES:
            with self.subTest(copy=rel):
                self._assert_coder_text((_ROOT / rel).read_text(encoding="utf-8"))

    def test_every_host_render_of_the_coder_role_states_both_limits(self):
        # From the template, through each host's own profile — not the committed
        # files — so a host added later is covered without editing this list.
        from scripts import hostbundle
        hosts = hostbundle._all_hosts(_ROOT)
        self.assertLessEqual({"claude", "codex", "opencode", "antigravity"}, set(hosts))
        for host in hosts:
            with self.subTest(host=host):
                files = hostbundle.build(
                    _ROOT, hostbundle.load_profile(hostbundle.default_profile_path(host)))
                coder = [rel for rel in files if rel.endswith("elite-coder.md")]
                self.assertEqual(len(coder), 1, coder)
                self._assert_coder_text(files[coder[0]].decode("utf-8"))

    def test_skill_timeout_section_documents_both_limits_and_the_cap_kill(self):
        text = (_ROOT / "skills" / "atlas" / "SKILL.md").read_text(encoding="utf-8")
        start = text.index("## Timeout handling")
        section = text[start:text.index("\n## ", start + 1)]
        for phrase in _limit_phrases():
            self.assertIn(phrase, section)
        self.assertIn("MemoryMax=%dM" % doesitrun.MEM_LIMIT_MB, section)
        for needle in ('cap_exceeded: "memory"', "`-15`", "EMPTY", '"oom_kill"',
                       '"heuristic"', "PROBABLY", "**not by retrying**",
                       "`timed_out: true`", "`returncode: 124`",
                       "python3 -m scripts.runcheck --cmd",
                       # #67 (c): the per-run fields, their bounds and the refusal token
                       "`mem_limit_mb`", "`timeout_s`", "PACKET_LIMITS_INVALID",
                       "%d-%d MB" % runlimits.BOUNDS["mem_limit_mb"],
                       "%d-%d s" % runlimits.BOUNDS["timeout_s"]):
            self.assertIn(needle, section)

    def test_every_host_render_of_the_skill_documents_the_limits(self):
        from scripts import hostbundle
        for host in hostbundle._all_hosts(_ROOT):
            with self.subTest(host=host):
                files = hostbundle.build(
                    _ROOT, hostbundle.load_profile(hostbundle.default_profile_path(host)))
                atlas = b"".join(body for rel, body in files.items()
                                 if "/atlas/" in rel and rel.endswith(".md")).decode("utf-8")
                for phrase in _limit_phrases():
                    self.assertIn(phrase, atlas)
                self.assertIn('cap_exceeded: "memory"', atlas)


if __name__ == "__main__":
    unittest.main()
