from __future__ import annotations
import json
import os
import re
import shlex
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import codex_roles, ctxstore, hostbundle, pluginroot

class TestCodexRoles(unittest.TestCase):
    def test_read_only_critic_is_os_sandboxed_and_has_no_nesting(self):
        cmd=codex_roles.command("security-critic", "/tmp/review")
        self.assertIn("read-only",cmd); self.assertIn("agents.enabled=false",cmd)
        self.assertIn("features.plugins=false",cmd); self.assertIn("--ignore-user-config",cmd)
    def test_coder_is_workspace_write(self): self.assertIn("workspace-write", codex_roles.command("elite-coder","/tmp/review"))
    def test_model_and_effort_are_optional_user_choices(self):
        cmd=codex_roles.command("elite-coder","/tmp/r","model-x","high")
        self.assertEqual(cmd[cmd.index("-m")+1],"model-x"); self.assertIn('model_reasoning_effort="high"',cmd)
    def test_unknown_role_fails_closed(self):
        with self.assertRaises(ValueError): codex_roles.command("invented","/tmp/r")
    def test_effort_below_medium_is_rejected(self):
        for effort in ("none", "minimal", "low"):
            with self.subTest(effort=effort), self.assertRaisesRegex(ValueError, "medium or higher"):
                codex_roles.command("elite-coder", "/tmp/r", effort=effort)


# --------------------------------------------------------------------------- B10 bootstrap
# Measured defect (Codex CLI, candidate dd27652): every /atlas run aborted at INIT with
# "$ATLAS_SESSION_ID is empty" because the binding told the model to record a UUID run id
# and no command minted one. `codex_roles.py env` now mints it, in code.

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "codex_roles.py"
_ENV_RE = re.compile(r"\AATLAS_ENV: (export .+)\n\Z")


def _fake_root(base: Path, name: str = "plugin root") -> Path:
    """A minimal directory pluginroot.validate_root accepts (the space tests quoting)."""
    root = base / name
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "__init__.py").write_text("")
    (root / "scripts" / "verdict.py").write_text("")
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "atlas-orchestrator"}))
    return root


def _parse_export(line: str) -> dict[str, str]:
    words = shlex.split(line)
    if words[0] != "export":
        raise AssertionError(line)
    return dict(w.split("=", 1) for w in words[1:])


def _clean_env() -> dict[str, str]:
    """The caller's env without any PYTHON*, ATLAS_* or CODEX_THREAD_ID value."""
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("PYTHON", "ATLAS_")) and k != "CODEX_THREAD_ID"}


class TestCodexEnvBootstrap(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.root = _fake_root(self.tmp)
        self.target = self.tmp / "target"
        (self.target / ".git").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_success_line_shape_and_quoting(self):
        line = codex_roles.bootstrap_env(self.root, cwd=self.target,
                                         environ={"PYTHONPATH": "/target's own"})
        self.assertTrue(line.startswith("export PYTHONSAFEPATH=1 PYTHONNOUSERSITE=1 "), line)
        env = _parse_export(line)
        self.assertEqual(list(env), ["PYTHONSAFEPATH", "PYTHONNOUSERSITE", "PYTHONPATH",
                                     "ATLAS_PLUGIN_ROOT", "ATLAS_ORIG_PYTHONPATH",
                                     "ATLAS_SESSION_ID", "ATLAS_HOST"])
        self.assertEqual(env["PYTHONPATH"], str(self.root))
        self.assertEqual(env["ATLAS_PLUGIN_ROOT"], str(self.root))
        self.assertEqual(env["ATLAS_ORIG_PYTHONPATH"], "/target's own")
        self.assertEqual(env["ATLAS_HOST"], "codex")
        self.assertRegex(env["ATLAS_SESSION_ID"], r"\Acx-[0-9a-f]{16}\Z")
        self.assertTrue(ctxstore.valid_run_id(env["ATLAS_SESSION_ID"]))

    def test_already_recorded_orig_pythonpath_wins(self):
        line = codex_roles.bootstrap_env(self.root, cwd=self.target, environ={
            "PYTHONPATH": str(self.root), "ATLAS_ORIG_PYTHONPATH": "/orig"})
        self.assertEqual(_parse_export(line)["ATLAS_ORIG_PYTHONPATH"], "/orig")

    def test_each_call_mints_a_fresh_id(self):
        ids = {_parse_export(codex_roles.bootstrap_env(self.root, cwd=self.target, environ={}))
               ["ATLAS_SESSION_ID"] for _ in range(5)}
        self.assertEqual(len(ids), 5)

    def test_codex_thread_id_gives_a_stable_id(self):
        thread = "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
        ids = {_parse_export(codex_roles.bootstrap_env(
            self.root, cwd=self.target, environ={"CODEX_THREAD_ID": thread}))["ATLAS_SESSION_ID"]
            for _ in range(3)}
        self.assertEqual(ids, {"cx-" + thread})
        self.assertTrue(ctxstore.valid_run_id("cx-" + thread))

    def test_absent_or_unsafe_thread_id_falls_back_to_fresh_hex(self):
        for environ in ({}, {"CODEX_THREAD_ID": ""}, {"CODEX_THREAD_ID": "a/../b"},
                        {"CODEX_THREAD_ID": "x" * 65}, {"CODEX_THREAD_ID": "has space"},
                        {"CODEX_THREAD_ID": "q'uote"}):
            with self.subTest(environ=environ):
                a, b = (_parse_export(codex_roles.bootstrap_env(
                    self.root, cwd=self.target, environ=environ))["ATLAS_SESSION_ID"]
                    for _ in range(2))
                self.assertRegex(a, r"\Acx-[0-9a-f]{16}\Z")
                self.assertNotEqual(a, b)

    def test_cli_reads_the_thread_id_from_its_environment(self):
        env = dict(_clean_env(), CODEX_THREAD_ID="thread-123")
        r = subprocess.run([sys.executable, "-I", str(_SCRIPT), "env"], cwd=self.target,
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(_parse_export(_ENV_RE.match(r.stdout).group(1))["ATLAS_SESSION_ID"],
                         "cx-thread-123")

    def test_root_overlapping_cwd_or_target_is_refused(self):
        with self.assertRaisesRegex(pluginroot.PluginRootError, "overlaps the working directory"):
            codex_roles.bootstrap_env(self.root, cwd=self.root / "scripts", environ={})
        with self.assertRaisesRegex(pluginroot.PluginRootError, "overlaps the target repository"):
            codex_roles.bootstrap_env(self.root, cwd=self.target, target_root=self.tmp, environ={})
        # Default target root: the nearest .git above cwd, found without running git.
        (self.tmp / "elsewhere").mkdir()
        (self.tmp / ".git").mkdir()
        with self.assertRaisesRegex(pluginroot.PluginRootError, "overlaps the target repository"):
            codex_roles.bootstrap_env(self.root, cwd=self.tmp / "elsewhere", environ={})

    def test_invalid_root_is_refused(self):
        (self.root / "scripts" / "verdict.py").unlink()
        with self.assertRaisesRegex(pluginroot.PluginRootError, "lacks scripts/verdict.py"):
            codex_roles.bootstrap_env(self.root, cwd=self.target, environ={})
        with self.assertRaisesRegex(pluginroot.PluginRootError, "not absolute"):
            codex_roles.bootstrap_env("relative/root", cwd=self.target, environ={})

    def test_cli_prints_one_env_line_for_its_own_install(self):
        r = subprocess.run([sys.executable, "-I", str(_SCRIPT), "env"], cwd=self.target,
                           env=_clean_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        m = _ENV_RE.match(r.stdout)
        self.assertIsNotNone(m, r.stdout)
        self.assertEqual(_parse_export(m.group(1))["ATLAS_PLUGIN_ROOT"], str(_REPO))

    def test_cli_failure_prints_no_env_line(self):
        # From inside the plugin checkout itself: the root overlaps the cwd.
        r = subprocess.run([sys.executable, "-I", str(_SCRIPT), "env"], cwd=_REPO / "scripts",
                           env=_clean_env(), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertTrue(r.stderr.startswith("ATLAS-PRECONDITION-FAILED: "), r.stderr)
        self.assertIn("overlaps", r.stderr)


class TestCodexCoreRunId(unittest.TestCase):
    def test_flag_env_and_agreement(self):
        self.assertEqual(codex_roles.core_run_id("cx-1", {}), "cx-1")
        self.assertEqual(codex_roles.core_run_id(None, {"ATLAS_SESSION_ID": "cx-2"}), "cx-2")
        self.assertEqual(codex_roles.core_run_id("cx-2", {"ATLAS_SESSION_ID": "cx-2"}), "cx-2")

    def test_empty_and_contradicting_ids_are_refused(self):
        for flag, env in ((None, {}), ("", {}), ("", {"ATLAS_SESSION_ID": ""})):
            with self.subTest(flag=flag, env=env), \
                    self.assertRaisesRegex(pluginroot.PluginRootError, "is empty"):
                codex_roles.core_run_id(flag, env)
        with self.assertRaisesRegex(pluginroot.PluginRootError, "never mint a second id"):
            codex_roles.core_run_id("cx-other", {"ATLAS_SESSION_ID": "cx-run"})

    def test_weave_node_key_of_the_exported_session_is_accepted(self):
        env = {"ATLAS_SESSION_ID": "cx-run"}
        self.assertEqual(codex_roles.core_run_id("cx-run/tasks/n1", env), "cx-run/tasks/n1")
        self.assertEqual(codex_roles.core_run_id("cx-run/tasks/node-2.a", env), "cx-run/tasks/node-2.a")
        # No export (legacy caller): a well-formed node key is still accepted.
        self.assertEqual(codex_roles.core_run_id("s1/tasks/n1", {}), "s1/tasks/n1")

    def test_foreign_or_malformed_node_keys_are_refused(self):
        env = {"ATLAS_SESSION_ID": "cx-run"}
        for flag in ("cx-other/tasks/n1", "cx-run/tasks/", "cx-run/tasks/..", "cx-run/tasks/n1/x",
                     "cx-run/jobs/n1", "cx-run/tasks/-n1", "cx-run//tasks/n1", "cx-run/tasks/n 1",
                     "/cx-run/tasks/n1", "cx-runx/tasks/n1"):
            with self.subTest(flag=flag), self.assertRaises(pluginroot.PluginRootError):
                codex_roles.core_run_id(flag, env)
        for flag in ("../x", "a/b", "s1/tasks/..", "-x"):
            with self.subTest(flag=flag, export=False), self.assertRaises(pluginroot.PluginRootError):
                codex_roles.core_run_id(flag, {})
        with self.assertRaisesRegex(pluginroot.PluginRootError, "not a safe run id"):
            codex_roles.core_run_id(None, {"ATLAS_SESSION_ID": "../escape"})

    def test_a_node_key_under_the_reserved_pointer_dir_is_refused(self):
        """#68: ``_node_key`` is the shared run-key grammar, so it refuses exactly the node
        keys ``start_run`` refuses -- including one rooted at the session-pointer dir."""
        for env in ({"ATLAS_SESSION_ID": "sessions"}, {}):
            with self.subTest(env=env), self.assertRaises(pluginroot.PluginRootError):
                codex_roles.core_run_id("sessions/tasks/n1", env)

    def test_cli_empty_id_never_starts_the_core(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "ran"
            r = subprocess.run([sys.executable, "-I", str(_SCRIPT), "core", "--run-id", "", "--",
                                "-c", "open(%r, 'w').close()" % str(marker)],
                               env=_clean_env(), capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 2)
            self.assertTrue(r.stderr.startswith("ATLAS-PRECONDITION-FAILED: "), r.stderr)
            self.assertFalse(marker.exists())

    def test_cli_takes_the_exported_id_when_flag_omitted(self):
        env = dict(_clean_env(), ATLAS_SESSION_ID="cx-exported")
        r = subprocess.run([sys.executable, "-I", str(_SCRIPT), "core", "--", "-c",
                            "import os; assert os.environ['ATLAS_SESSION_ID'] == 'cx-exported'; "
                            "assert os.environ['ATLAS_HOST'] == 'codex'"],
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


def _rendered(skill: str) -> str:
    """The Codex SKILL.md exactly as hostbundle renders it (the call site that ships)."""
    profile = hostbundle.load_profile(hostbundle.default_profile_path("codex"))
    files = hostbundle.build(_REPO, profile)
    return files["runtimes/codex/skill/%s/SKILL.md" % skill].decode("utf-8")


class TestRenderedCodexBindingBootstraps(unittest.TestCase):
    BOOTSTRAP = 'python3 -I "<plugin-root>/scripts/codex_roles.py" env'

    def test_every_codex_skill_runs_the_bootstrap_and_invents_no_id(self):
        for skill in ("atlas", "atlas-weave", "atlas-resume"):
            with self.subTest(skill=skill):
                text = _rendered(skill)
                self.assertEqual(text, (_REPO / "runtimes/codex/skill" / skill / "SKILL.md")
                                 .read_text(encoding="utf-8"), "committed bundle is stale")
                binding = text[text.index("## Codex host bindings"):]
                binding = binding[:binding.index("`run_codex_role(")]
                self.assertIn(self.BOOTSTRAP, binding)
                self.assertIn("**Begin EVERY later shell command**", binding)
                self.assertIn("ATLAS-PRECONDITION-FAILED", binding)
                self.assertNotIn("UUID", text)
                self.assertNotIn("Shell exports do not survive", text)

    def test_atlas_bootstraps_before_the_resume_check(self):
        text = _rendered("atlas")
        self.assertLess(text.index(self.BOOTSTRAP), text.index("**Resume check FIRST.**"))

    def test_codex_init_guard_comment_names_the_codex_bootstrap(self):
        """The Codex reader must be sent to the Codex bootstrap, never to another host's
        mechanism. #60: the guard is one shared step, so its source names no host's
        mechanism wrongly, and the Codex text around the command names its own."""
        from tests.test_atlasrun import step_source
        block = _init_guard_block(_rendered("atlas"))
        self.assertIn("codex_roles.py", block)
        for where in (block, step_source("init-check")):
            self.assertNotIn("uuidgen", where)
            self.assertNotIn("platform-facts", where)
        text = _rendered("atlas")
        init = text[text.index("**Resume check FIRST.**"):text.index("- **Record `baseline_sha`**")]
        self.assertNotIn("uuidgen", init)
        self.assertNotIn("SessionStart", init)
        self.assertIn("`codex_roles.py env` printed at INIT", init)

    def test_weave_names_the_node_run_id_separately_from_the_session(self):
        text = _rendered("atlas-weave")
        self.assertNotIn("<outer-id>", text)
        self.assertIn('core --run-id "$ATLAS_SESSION_ID/tasks/<node-id>"', text)
        self.assertEqual(len(_weave_node_commands(text)), 1)


class TestRenderedCodexBindingRoleSeparation(unittest.TestCase):
    """B10 (candidate 23b4197): an INCOMPLETE coder and a role child that could not start
    its sandbox left the root improvising -- it wrote the change itself with apply_patch and
    one run ended VERIFIED on code no coder wrote. Every Codex binding now forbids that."""

    def _binding(self, skill: str) -> str:
        text = _rendered(skill)
        start = text.index("## Codex host bindings")
        return text[start:text.index("`run_codex_role(", start)]

    def _runner(self, skill: str) -> str:
        text = _rendered(skill)
        start = text.index("`run_codex_role(role=..., prompt=...)` below denotes")
        return text[start:text.index("\n\n", start)]

    def test_every_codex_binding_forbids_root_authored_changes(self):
        for skill in ("atlas", "atlas-weave", "atlas-resume"):
            with self.subTest(skill=skill):
                binding = " ".join(self._binding(skill).split())
                self.assertIn("**Only roles write the change (binding, B10).**", binding)
                self.assertIn("NEVER author source or test content under `review_root` or in "
                              "the target repository", binding)
                self.assertIn("`apply_patch`", binding)
                # The root's own prescribed operations stay allowed (review finding 4).
                for exempt in ("`git worktree add`", "checkpoint", "`git reset --hard`",
                               "reproduction", "`.atlas/` ledger"):
                    self.assertIn(exempt, binding)
                self.assertNotIn("NEVER write, create or edit a file", binding)
                self.assertIn("`STATUS: INCOMPLETE`", binding)
                self.assertIn("ends the pass UNVERIFIED or forces a REFINE pass", binding)
                self.assertIn("never redo the role's work yourself", binding)

    def test_every_codex_runner_names_the_sandbox_precondition_abort(self):
        for skill in ("atlas", "atlas-weave", "atlas-resume"):
            with self.subTest(skill=skill):
                runner = " ".join(self._runner(skill).split())
                self.assertIn("a nonzero exit is a failed role", runner)
                self.assertIn("`ATLAS-PRECONDITION-FAILED`", runner)
                self.assertIn("terminal abort", runner)

    def test_rule_is_codex_only(self):
        for host in ("claude", "opencode"):
            profile = hostbundle.load_profile(hostbundle.default_profile_path(host))
            for path, data in hostbundle.build(_REPO, profile).items():
                if path.endswith("SKILL.md"):
                    with self.subTest(host=host, path=path):
                        self.assertNotIn(b"Only roles write the change", data)


def _weave_node_commands(text: str) -> list[str]:
    """The backticked node-scoped ``core`` example the rendered weave binding ships."""
    return re.findall(r'`(python3 -I "\$ATLAS_PLUGIN_ROOT/scripts/codex_roles\.py" core '
                      r'--run-id "\$ATLAS_SESSION_ID/tasks/<node-id>" -- [^`]+)`', text)


#: How the Codex binding launches the INIT guard since #60: the `init-check` step of the
#: one driver, through the `core` wrapper, with the session id in argv.
_INIT_GUARD_TAIL = '-- -m scripts.atlasrun init-check "$ATLAS_SESSION_ID"'


def _init_guard_block(text: str) -> str:
    """The INIT resume-check command as shipped (one line: the step, run by the wrapper)."""
    lines = text.splitlines()
    (line,) = [line for line in lines if "codex_roles.py" in line
               and line.rstrip().endswith(_INIT_GUARD_TAIL)]
    return line.strip() + "\n"


class TestCodexInitGuardEndToEnd(unittest.TestCase):
    """The INIT guard run exactly as the binding instructs, one fresh shell per call."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.target = Path(self._tmp.name).resolve() / "target"
        (self.target / ".git").mkdir(parents=True)
        self.block = _init_guard_block(_rendered("atlas"))

    def tearDown(self):
        self._tmp.cleanup()

    def _bash(self, script: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-c", script], cwd=self.target, env=_clean_env(),
                              capture_output=True, text=True, timeout=120)

    def _export(self) -> str:
        boot = self._bash('python3 -I "%s" env' % _SCRIPT)
        self.assertEqual(boot.returncode, 0, boot.stderr)
        return _ENV_RE.match(boot.stdout).group(1)

    def _as_instructed(self) -> str:
        return (self.block.replace("<plugin-root>", "$ATLAS_PLUGIN_ROOT")
                .replace("<run-id>", "$ATLAS_SESSION_ID"))

    def test_bootstrapped_guard_passes(self):
        ok = self._bash(self._export() + "\n" + self._as_instructed())
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertNotIn("ATLAS-PRECONDITION-FAILED", ok.stdout + ok.stderr)
        self.assertEqual(ok.stdout.strip(), "NONE")

    def test_measured_old_form_is_refused_by_the_wrapper(self):
        # The command the model ran on candidate dd27652: no export, the id expanded
        # from an empty shell. Since B10 the `core` wrapper refuses the empty
        # --run-id itself (ATLAS-PRECONDITION-FAILED, rc 2) BEFORE the guard step
        # runs; the guard's own empty-id refusal is pinned by the next test.
        self.assertIn(_INIT_GUARD_TAIL, self.block)
        old = self._bash(self.block.replace("<plugin-root>", str(_REPO))
                         .replace('"<run-id>"', '"${ATLAS_SESSION_ID:-}"')
                         .replace('init-check "$ATLAS_SESSION_ID"', 'init-check "${ATLAS_SESSION_ID:-}"'))
        self.assertEqual(old.returncode, 2)
        self.assertIn("ATLAS-PRECONDITION-FAILED", old.stdout + old.stderr)

    def test_weave_node_call_as_shipped_reaches_the_core(self):
        """The rendered weave node example, after the export line: `core` accepts the
        node key and the child runs; a foreign session's node key is refused."""
        cmd = _weave_node_commands(_rendered("atlas-weave"))[0]
        export = self._export()
        node = self._bash(export + "\n" + cmd.replace("<node-id>", "n1"))
        self.assertNotIn("ATLAS-PRECONDITION-FAILED", node.stderr)
        self.assertNotIn("contradicts", node.stderr)
        sid = _parse_export(export)["ATLAS_SESSION_ID"]
        self.assertIn("%s/tasks/n1" % sid, node.stdout + node.stderr)
        foreign = self._bash(export + "\n" + cmd.replace("<node-id>", "n1").replace(
            '--run-id "$ATLAS_SESSION_ID/tasks/n1"', '--run-id "cx-foreign/tasks/n1"'))
        self.assertEqual(foreign.returncode, 2)
        self.assertIn("ATLAS-PRECONDITION-FAILED", foreign.stderr)

    def test_node_dash_c_site_addresses_the_node_key(self):
        """A rendered `core ... -c "...'$ATLAS_SESSION_ID'..."` site (the GROUNDED
        dispatch marker), applied inside a node exactly as the weave override says:
        `<run-id>` -> `$ATLAS_SESSION_ID/tasks/<node-id>` and the `-c` code takes the
        literal node key. Its marker must land in the NODE run dir, never the root's."""
        weave = _rendered("atlas-weave")
        self.assertIn("A double-quoted `-c \"...\"` code string counts as Python source", weave)
        lines = _rendered("atlas").splitlines()
        i = next(n for n, line in enumerate(lines) if "'stage': 'GROUNDED'" in line
                 and "ctxevents.record(ctxstore.run_dir('.atlas', '$ATLAS_SESSION_ID')" in line)
        site = "\n".join(lines[i - 1:i + 2])
        self.assertIn('core --run-id "<run-id>" -- -c', site)
        export = self._export()
        sid = _parse_export(export)["ATLAS_SESSION_ID"]
        node = sid + "/tasks/n1"
        as_instructed = (textwrap.dedent(site).replace("<plugin-root>", "$ATLAS_PLUGIN_ROOT")
                         .replace('"<run-id>"', '"$ATLAS_SESSION_ID/tasks/n1"')
                         .replace("'$ATLAS_SESSION_ID'", "'%s'" % node))
        atlas = self.target / ".atlas"
        (atlas / sid / "tasks" / "n1").mkdir(parents=True)   # root run + its node run
        r = self._bash(export + "\n" + as_instructed.replace("|| true", ""))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((atlas / sid / "tasks" / "n1" / "hooks.jsonl").is_file(),
                        sorted(str(p) for p in atlas.rglob("*")))
        self.assertFalse((atlas / sid / "hooks.jsonl").exists(),
                         "the node's marker landed in the root run dir")
        # The pre-fix reading (shell expands the -c string) addresses the ROOT run.
        (atlas / sid / "tasks" / "n1" / "hooks.jsonl").unlink()
        old = (textwrap.dedent(site).replace("<plugin-root>", "$ATLAS_PLUGIN_ROOT")
               .replace('"<run-id>"', '"$ATLAS_SESSION_ID/tasks/n1"').replace("|| true", ""))
        self.assertEqual(self._bash(export + "\n" + old).returncode, 0)
        self.assertTrue((atlas / sid / "hooks.jsonl").is_file())

    def test_guard_itself_still_refuses_an_empty_argv_id(self):
        self.assertIn(_INIT_GUARD_TAIL, self._as_instructed())
        guard = self._as_instructed().replace('init-check "$ATLAS_SESSION_ID"', 'init-check ""')
        r = self._bash(self._export() + "\n" + guard)
        self.assertEqual(r.returncode, 2)
        self.assertIn("ATLAS-PRECONDITION-FAILED: $ATLAS_SESSION_ID is empty", r.stdout)
        # the wrapper exports ATLAS_HOST=codex, so the step names Codex's own mechanism
        self.assertIn("INIT-stage export did not provide a run id", r.stdout)
        self.assertNotIn("SessionStart hook", r.stdout)


# --------------------------------------------------------------------------- B10 observability
# Measured (B10, Codex): role children ran `--ephemeral`, so no child rollout existed and no
# per-process acceptance proof (tool inventory, sandbox policy) was possible. The opt-in keeps
# the rollout; the default is unchanged.

class TestRoleTranscriptOptIn(unittest.TestCase):
    MSG = json.dumps({"dimensions": dict.fromkeys(
        ("CORRECTNESS", "CODE-QUALITY", "SECURITY", "TEST-ADEQUACY", "DOES-IT-RUN",
         "REQUIREMENTS-COVERAGE"), "yes"), "defects": [], "verdict": "OK"})

    def _argv(self, env_value):
        """The argv run_role hands the child, under ``ATLAS_CODEX_ROLE_TRANSCRIPTS=env_value``."""
        from unittest.mock import patch
        seen = []

        def child(args, **kwargs):
            seen.append(list(args))
            Path(args[args.index("--output-last-message") + 1]).write_text(self.MSG)
            stream = "".join(json.dumps(x) + "\n" for x in (
                {"type": "thread.started", "thread_id": "t"},
                {"type": "item.completed", "item": {
                    "id": "c1", "type": "command_execution", "command": "ls",
                    "aggregated_output": "", "exit_code": 0, "status": "completed"}},
                {"type": "turn.completed", "usage": {}}))
            return subprocess.CompletedProcess(args, 0, stream, "")

        env = dict(os.environ)
        env.pop(codex_roles.KEEP_TRANSCRIPT_ENV, None)
        if env_value is not None:
            env[codex_roles.KEEP_TRANSCRIPT_ENV] = env_value
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, env, clear=True), \
                patch("scripts.codex_roles.subprocess.run", side_effect=child):
            codex_roles.run_role("security-critic", root, "packet", model="m-x", effort="high")
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_the_variable_name_is_the_documented_one(self):
        self.assertEqual(codex_roles.KEEP_TRANSCRIPT_ENV, "ATLAS_CODEX_ROLE_TRANSCRIPTS")

    def test_command_defaults_to_ephemeral(self):
        """Killed by: flipping the parameter default."""
        self.assertIn("--ephemeral", codex_roles.command("security-critic", "/tmp/r"))

    def test_command_opt_out_drops_only_ephemeral(self):
        """Killed by: dropping or reordering anything else along with the flag."""
        for role in ("security-critic", "elite-coder"):
            with self.subTest(role=role):
                on = codex_roles.command(role, "/tmp/r", "m-x", "high")
                off = codex_roles.command(role, "/tmp/r", "m-x", "high", ephemeral=False)
                self.assertNotIn("--ephemeral", off)
                self.assertEqual([a for a in on if a != "--ephemeral"], off)
                self.assertEqual(on.count("--ephemeral"), 1)

    def test_run_role_is_ephemeral_by_default(self):
        """Killed by: an inverted env test (``!= "1"`` → ``== "1"``)."""
        self.assertIn("--ephemeral", self._argv(None))

    def test_run_role_opt_in_keeps_the_transcript(self):
        """Killed by: run_role ignoring the variable."""
        on = self._argv(None)
        off = self._argv("1")
        self.assertNotIn("--ephemeral", off)
        # Nothing else changes; the temp review root (-C) and the scratch
        # --output-last-message path differ per call, so both are normalised.
        def norm(argv):
            argv = list(argv)
            for flag in ("-C", "--output-last-message"):
                argv[argv.index(flag) + 1] = "<%s>" % flag
            return argv
        self.assertEqual([a for a in norm(on) if a != "--ephemeral"], norm(off))

    def test_only_the_exact_value_1_opts_in(self):
        """Killed by: a truthiness test (``"0"``/``"false"``/empty would keep transcripts)."""
        for value in ("", "0", "false", "yes", "true", " 1"):
            with self.subTest(value=value):
                self.assertIn("--ephemeral", self._argv(value))


class TestRoleChildNoUserInput(unittest.TestCase):
    """Every Codex role child is a headless worker that RETURNS its result; it never asks.

    Measured (B10 Codex ``unavailable`` phase on 62cba8e): the root, launched with the two
    switches below, offered no ``request_user_input``; all nine role children, launched by
    ``run_role`` with neither, listed ``functions.request_user_input`` in their rollout
    ``world_state``. A root-owned ``[feature_requirements]`` pin did not remove it, and the
    root's ``-c`` flags never reach a child (``--ignore-user-config``, separate process). The
    literals are written out here on purpose: a test that read them from the module would
    pass a wrong value.
    """
    SWITCHES = ("features.default_mode_request_user_input=false",
                "tools.experimental_request_user_input.enabled=false")
    #: The pre-existing child switches; the fix must leave every one of them in place.
    EXISTING = ('approval_policy="never"', "agents.enabled=false", "features.apps=false",
                "features.plugins=false", "features.multi_agent=false",
                "features.multi_agent_v2=false", "features.hooks=false")
    SANDBOX = {"read-only": codex_roles.READ_ONLY, "workspace-write": {"elite-coder"}}
    CRITIC = TestRoleTranscriptOptIn.MSG
    SCOUT = json.dumps({"repo_mode": "git", "relevant_files": [], "conventions": [],
                        "constraints": [], "entry_points": [], "conflicts": [],
                        "untrusted_excerpts": [], "index": []})

    def _check(self, argv, role):
        values = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
        shown = [v for v in values if not v.startswith("developer_instructions=")]
        for switch in self.SWITCHES + self.EXISTING:
            with self.subTest(role=role, switch=switch):
                self.assertEqual(values.count(switch), 1, shown)
                self.assertEqual(argv.count(switch), 1, shown)
        # No second, contradicting setting of either key (e.g. a later ``=true``).
        for key in ("default_mode_request_user_input", "experimental_request_user_input"):
            with self.subTest(role=role, key=key):
                self.assertEqual(len([v for v in values if v.split("=", 1)[0].endswith(key)
                                      or v.split("=", 1)[0].endswith(key + ".enabled")]), 1, shown)
        # Position, as the CHANGELOG states: right after ``features.hooks=false``, in this order.
        h = argv.index("features.hooks=false")
        with self.subTest(role=role, check="position"):
            self.assertEqual(argv[h + 1:h + 5], ["-c", self.SWITCHES[0], "-c", self.SWITCHES[1]], shown)
        sandbox = argv[argv.index("-s") + 1]
        self.assertIn(role, self.SANDBOX[sandbox])
        return sandbox

    def test_command_carries_the_switches_for_every_role_and_sandbox(self):
        """Killed by: dropping either switch; ``=true``; adding them only for READ_ONLY roles."""
        seen = set()
        for role in sorted(codex_roles.ROLES):
            for ephemeral in (True, False):
                for extra in ((), ("m-x", "high")):
                    argv = codex_roles.command(role, "/tmp/review", *extra, ephemeral=ephemeral)
                    seen.add(self._check(argv, role))
        self.assertEqual(seen, {"read-only", "workspace-write"})

    def test_cli_printed_command_carries_the_switches(self):
        """The argv the CLI prints (no ``--packet``). Killed by: dropping either switch; ``=true``;
        adding them only for READ_ONLY roles."""
        import io
        from unittest.mock import patch
        for role in sorted(codex_roles.ROLES):
            with self.subTest(role=role), patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(codex_roles.main([role, "--review-root", "/tmp"]), 0)
                self._check(json.loads(out.getvalue()), role)

    def _run_role_argv(self, role, env_value):
        from unittest.mock import patch
        seen = []
        message = {"planner": json.dumps({"nodes": {}}), "context-scout": self.SCOUT,
                   "elite-coder": "STATUS: DONE"}.get(role, self.CRITIC)

        def child(args, **kwargs):
            seen.append(list(args))
            Path(args[args.index("--output-last-message") + 1]).write_text(message)
            stream = "".join(json.dumps(x) + "\n" for x in (
                {"type": "thread.started", "thread_id": "t"},
                {"type": "item.completed", "item": {
                    "id": "c1", "type": "command_execution", "command": "ls",
                    "aggregated_output": "", "exit_code": 0, "status": "completed"}},
                {"type": "turn.completed", "usage": {}}))
            return subprocess.CompletedProcess(args, 0, stream, "")

        env = dict(os.environ)
        env.pop(codex_roles.KEEP_TRANSCRIPT_ENV, None)
        if env_value is not None:
            env[codex_roles.KEEP_TRANSCRIPT_ENV] = env_value
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, env, clear=True), \
                patch("scripts.codex_roles.subprocess.run", side_effect=child):
            self.assertEqual(codex_roles.run_role(role, root, "packet", model="m-x",
                                                  effort="high"), message)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_run_role_executes_the_switches_for_every_role(self):
        """The argv the child is actually started with, default (ephemeral) lane.

        Killed by: dropping either switch; ``=true``; adding them only for READ_ONLY roles.
        """
        seen = set()
        for role in sorted(codex_roles.ROLES):
            argv = self._run_role_argv(role, None)
            self.assertIn("--ephemeral", argv)
            seen.add(self._check(argv, role))
        self.assertEqual(seen, {"read-only", "workspace-write"})

    def test_run_role_transcript_opt_in_keeps_the_switches(self):
        """The opt-in transcript lane (the one the B10 kit measured) carries them too.

        Killed by: tying the switches to ``ephemeral`` (e.g. emitting them only with it).
        """
        for role in sorted(codex_roles.ROLES):
            argv = self._run_role_argv(role, "1")
            self.assertNotIn("--ephemeral", argv)
            self._check(argv, role)


if __name__ == "__main__":
    unittest.main()
