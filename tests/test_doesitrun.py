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
import textwrap
import unittest
import unittest.mock

from scripts import ctxstore, doesitrun, redgreen, runcheck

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
                               "redgreen": "ATTEMPTED"})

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


def _heredoc_bodies(text):
    bodies, cur = [], None
    for line in text.splitlines():
        if cur is None:
            if line.rstrip().endswith("<<'PY'"):
                cur = []
        elif line.strip() == "PY":
            bodies.append(textwrap.dedent("\n".join(cur)))
            cur = None
        else:
            cur.append(line)
    return bodies


class TestEveryStep2aCallsTheOneHelper(unittest.TestCase):
    """Pin the call site: the shipped Step 2a block cannot keep runcheck and drop redgreen."""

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

    def test_the_antigravity_bundle_still_ships_the_differential(self):
        # the bundle's scripts/ is an ast import closure: redgreen is reachable only
        # through doesitrun's static import, which must therefore stay static
        for mod in ("doesitrun.py", "redgreen.py", "runcheck.py"):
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
                       "python3 -m scripts.runcheck --cmd"):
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
