"""Unit tests for scripts/proccap.py — the extracted memory-cap + subprocess backend.

Task-1 acceptance bar (universal-floor P1):
  * ``proccap.ran_the_build`` is a BROAD superset did-a-build-run recall.
  * ``proccap._is_cap_start_failure`` preserves the FROZEN guard flow while now
    consulting ``ran_the_build`` instead of the retired parse-based term.
  * the pure cap-wrapper mechanics (``_build_wrapper``/``_wrap_command``) are
    byte-equivalent to the versions that used to live in ``runcheck``.
"""
import os
import unittest

from scripts import proccap


class TestRanTheBuild(unittest.TestCase):
    """Broad, command-agnostic did-a-build-run recall (a documented superset)."""

    def test_pytest_collected_marker(self):
        self.assertTrue(proccap.ran_the_build("collected 5 items"))

    def test_pytest_collected_singular(self):
        # Superset of the retired recognizer: `collected 1 item` still matches.
        self.assertTrue(proccap.ran_the_build("collected 1 item"))

    def test_unittest_ran_marker(self):
        self.assertTrue(proccap.ran_the_build("Ran 5 tests in 1s"))

    def test_pytest_short_summary_passed_failed(self):
        # The R7 COR-RANBUILD pin: this MUST be True.
        self.assertTrue(proccap.ran_the_build("2 passed, 3 failed in 1s"))

    def test_pytest_errors_marker(self):
        self.assertTrue(proccap.ran_the_build("5 passed, 2 errors in 0.5s"))

    def test_go_pass_line_marker(self):
        self.assertTrue(proccap.ran_the_build("--- PASS: TestX"))

    def test_go_fail_line_marker(self):
        self.assertTrue(proccap.ran_the_build("--- FAIL: TestY (0.00s)"))

    def test_unittest_verbose_ok_line(self):
        self.assertTrue(proccap.ran_the_build("ok\tsome/pkg\t0.01s"))

    def test_cargo_test_result_marker(self):
        self.assertTrue(proccap.ran_the_build("test result: ok. 5 passed"))

    def test_jest_tests_marker(self):
        self.assertTrue(proccap.ran_the_build("Tests: 5 passed, 0 failed"))

    def test_mocha_passing_marker(self):
        self.assertTrue(proccap.ran_the_build("3 passing (12ms)"))

    def test_rspec_examples_marker(self):
        self.assertTrue(proccap.ran_the_build("5 examples, 0 failures"))

    def test_non_test_output_is_false(self):
        self.assertFalse(proccap.ran_the_build("deploying done"))

    def test_empty_output_is_false(self):
        self.assertFalse(proccap.ran_the_build(""))


class TestIsCapStartFailure(unittest.TestCase):
    """FROZEN guard flow, now backed by ran_the_build (Task-1 (a)-(d))."""

    def test_a_none_backend_is_never_a_start_failure(self):
        res = {"launched": False, "returncode": 127, "timed_out": False, "stderr": ""}
        self.assertFalse(proccap._is_cap_start_failure(proccap._BACKEND_NONE, res))

    def test_b_not_launched_is_start_failure(self):
        res = {"launched": False, "returncode": 127, "timed_out": False, "stderr": ""}
        self.assertTrue(proccap._is_cap_start_failure(proccap._BACKEND_CGROUP, res))
        self.assertTrue(proccap._is_cap_start_failure(proccap._BACKEND_ULIMIT, res))

    def test_c_scope_error_but_build_ran_is_not_a_start_failure(self):
        # cgroup + rc!=0 + not-timed_out + systemd scope diagnostic on stderr, BUT
        # output that DID run -> NO re-run (the dangerous double-execute branch).
        res = {
            "launched": True, "returncode": 1, "timed_out": False,
            "stdout": "collected 5 items",
            "stderr": "Failed to start transient scope unit: denied",
        }
        self.assertFalse(proccap._is_cap_start_failure(proccap._BACKEND_CGROUP, res))

    def test_d_scope_error_with_no_build_signal_is_a_start_failure(self):
        # Same guard, empty (non-run) output -> genuine cap-start failure -> True.
        res = {
            "launched": True, "returncode": 1, "timed_out": False,
            "stdout": "",
            "stderr": "Failed to start transient scope unit: denied",
        }
        self.assertTrue(proccap._is_cap_start_failure(proccap._BACKEND_CGROUP, res))

    def test_genuine_test_failure_is_not_a_start_failure(self):
        res = {
            "launched": True, "returncode": 1, "timed_out": False,
            "stdout": "", "stderr": "AssertionError: 2 != 3",
        }
        self.assertFalse(proccap._is_cap_start_failure(proccap._BACKEND_CGROUP, res))

    def test_timeout_is_not_a_start_failure(self):
        res = {
            "launched": True, "returncode": 124, "timed_out": True,
            "stdout": "", "stderr": "Failed to start transient scope unit",
        }
        self.assertFalse(proccap._is_cap_start_failure(proccap._BACKEND_CGROUP, res))

    def test_oom_build_failed_to_allocate_is_not_a_start_failure(self):
        res = {
            "launched": True, "returncode": 1, "timed_out": False,
            "stdout": "", "stderr": "terminate: Failed to allocate 512MB",
        }
        self.assertFalse(proccap._is_cap_start_failure(proccap._BACKEND_CGROUP, res))


class TestBuildWrapper(unittest.TestCase):
    """Pure argv construction is byte-equivalent to the pre-extraction version."""

    def test_cgroup_backend_argv(self):
        argv = proccap._build_wrapper("pytest -q", 2048, "cgroup")
        self.assertEqual(argv[0], "systemd-run")
        self.assertIn("--scope", argv)
        self.assertIn("MemoryMax=2048M", argv)
        self.assertEqual(argv[-3:], ["sh", "-c", "pytest -q"])
        self.assertNotIn("ulimit -v", " ".join(argv))

    def test_cgroup_backend_denies_swap(self):
        # Regression guard: without MemorySwapMax=0 a process that exceeds
        # MemoryMax on a host with swap headroom simply swaps instead of
        # being killed, so the cap silently fails to enforce a hard limit
        # (see the module docstring; confirmed live via
        # probe/probe_runcheck_memcap.sh: a 200 MB workload against a 50 MB
        # MemoryMax-only cap returned ok=True, the same cap plus
        # MemorySwapMax=0 killed it with rc=137). This is a HOST-INDEPENDENT
        # structural pin — it fires on every host regardless of swap
        # configuration, unlike the live enforcement test below.
        argv = proccap._build_wrapper("pytest -q", 2048, "cgroup")
        self.assertIn("MemorySwapMax=0", argv)
        # Both -p flags must be their own argv pair, not merged into one.
        self.assertEqual(argv.count("-p"), 2)
        self.assertIn("MemoryMax=2048M", argv)

    def test_ulimit_backend_argv(self):
        argv = proccap._build_wrapper("pytest", 512, "ulimit")
        self.assertEqual(argv[0], "sh")
        self.assertIn("ulimit -v 524288", argv[2])
        self.assertIn("|| true", argv[2])
        self.assertIn("pytest", argv[2])

    def test_none_backend_argv(self):
        self.assertEqual(proccap._build_wrapper("pytest", 512, "none"), ["sh", "-c", "pytest"])

    def test_zero_is_uncapped_for_every_backend(self):
        for backend in ("cgroup", "ulimit", "none", "bogus"):
            self.assertEqual(
                proccap._build_wrapper("pytest", 0, backend), ["sh", "-c", "pytest"]
            )

    def test_unknown_backend_fails_open_uncapped(self):
        self.assertEqual(
            proccap._build_wrapper("pytest", 512, "bogus"), ["sh", "-c", "pytest"]
        )


class TestWrapCommand(unittest.TestCase):
    """The legacy shim equals the ulimit backend of _build_wrapper."""

    def test_shim_matches_ulimit_backend(self):
        self.assertEqual(
            proccap._wrap_command("pytest", 512),
            proccap._build_wrapper("pytest", 512, "ulimit"),
        )


class TestBuildWrapperArgv(unittest.TestCase):
    """The argv-list variant (future nativefloor): same wrappers, no shell parsing of cmd."""

    def test_none_when_uncapped_runs_argv_directly(self):
        self.assertEqual(
            proccap._build_wrapper_argv(["node", "--check", "a.js"], 0, "cgroup"),
            ["node", "--check", "a.js"],
        )

    def test_none_backend_runs_argv_directly(self):
        self.assertEqual(
            proccap._build_wrapper_argv(["ruby", "-cw", "a.rb"], 2048, "none"),
            ["ruby", "-cw", "a.rb"],
        )

    def test_cgroup_argv_prepends_systemd_run_without_a_shell(self):
        argv = proccap._build_wrapper_argv(["node", "--check", "a.js"], 2048, "cgroup")
        self.assertEqual(argv[0], "systemd-run")
        self.assertIn("MemoryMax=2048M", argv)
        self.assertEqual(argv[-3:], ["node", "--check", "a.js"])
        # No `sh -c` string interpolation of the workload.
        self.assertNotIn("-c", argv[:5])

    def test_cgroup_argv_denies_swap(self):
        # Same host-independent structural pin as
        # TestBuildWrapper.test_cgroup_backend_denies_swap, for the argv-list
        # (nativefloor) variant.
        argv = proccap._build_wrapper_argv(["node", "--check", "a.js"], 2048, "cgroup")
        self.assertIn("MemorySwapMax=0", argv)
        self.assertEqual(argv.count("-p"), 2)

    def test_ulimit_argv_passes_argv_as_positional_params(self):
        argv = proccap._build_wrapper_argv(["node", "--check", "a b.js"], 512, "ulimit")
        self.assertEqual(argv[0], "sh")
        self.assertIn("ulimit -v 524288", argv[2])
        # The workload elements are separate argv, never spliced into the script.
        self.assertIn("node", argv)
        self.assertIn("a b.js", argv)
        self.assertNotIn("a b.js", argv[2])


class TestDetectMemBackend(unittest.TestCase):
    """proccap owns its own probe/cache seam (patched at the proccap level)."""

    def setUp(self):
        proccap._reset_mem_backend_cache()
        self.addCleanup(proccap._reset_mem_backend_cache)

    def test_returns_a_valid_backend(self):
        self.assertIn(proccap._detect_mem_backend(), ("cgroup", "ulimit", "none"))

    def test_prefers_cgroup(self):
        orig = proccap._probe_cgroup_backend
        proccap._probe_cgroup_backend = lambda: True  # type: ignore[assignment]
        self.addCleanup(setattr, proccap, "_probe_cgroup_backend", orig)
        proccap._reset_mem_backend_cache()
        self.assertEqual(proccap._detect_mem_backend(), "cgroup")

    def test_falls_back_to_ulimit(self):
        orig_cg = proccap._probe_cgroup_backend
        orig_ul = proccap._probe_ulimit_backend
        proccap._probe_cgroup_backend = lambda: False  # type: ignore[assignment]
        proccap._probe_ulimit_backend = lambda: True   # type: ignore[assignment]
        self.addCleanup(setattr, proccap, "_probe_cgroup_backend", orig_cg)
        self.addCleanup(setattr, proccap, "_probe_ulimit_backend", orig_ul)
        proccap._reset_mem_backend_cache()
        self.assertEqual(proccap._detect_mem_backend(), "ulimit")

    def test_degrades_to_none(self):
        orig_cg = proccap._probe_cgroup_backend
        orig_ul = proccap._probe_ulimit_backend
        proccap._probe_cgroup_backend = lambda: False  # type: ignore[assignment]
        proccap._probe_ulimit_backend = lambda: False  # type: ignore[assignment]
        self.addCleanup(setattr, proccap, "_probe_cgroup_backend", orig_cg)
        self.addCleanup(setattr, proccap, "_probe_ulimit_backend", orig_ul)
        proccap._reset_mem_backend_cache()
        self.assertEqual(proccap._detect_mem_backend(), "none")

    def test_result_is_cached(self):
        orig = proccap._probe_cgroup_backend
        calls = {"n": 0}

        def _probe():
            calls["n"] += 1
            return True

        proccap._probe_cgroup_backend = _probe  # type: ignore[assignment]
        self.addCleanup(setattr, proccap, "_probe_cgroup_backend", orig)
        proccap._reset_mem_backend_cache()
        proccap._detect_mem_backend()
        proccap._detect_mem_backend()
        self.assertEqual(calls["n"], 1)


import os, sys, textwrap
class TestLaunchEnv(unittest.TestCase):
    def _py(self, body):
        # a tiny python program that prints selected env keys; argv-only, no shell
        return [sys.executable, "-c", body]

    def test_env_none_inherits_parent(self):
        os.environ["PROCCAP_MARKER"] = "inherited"
        try:
            res = proccap._launch_and_wait(
                self._py("import os,sys;sys.stdout.write(os.environ.get('PROCCAP_MARKER',''))"),
                cwd=os.getcwd(), timeout_s=30)   # env omitted -> None -> inherit
            self.assertEqual(res["returncode"], 0)
            self.assertEqual(res["stdout"], "inherited")
        finally:
            del os.environ["PROCCAP_MARKER"]

    def test_env_dict_replaces_parent(self):
        os.environ["PROCCAP_MARKER"] = "inherited"
        try:
            res = proccap._launch_and_wait(
                self._py("import os,sys;sys.stdout.write('M='+os.environ.get('PROCCAP_MARKER','<none>'))"),
                cwd=os.getcwd(), timeout_s=30,
                env={"PATH": os.environ.get("PATH", "")})   # explicit env WITHOUT the marker
            self.assertEqual(res["returncode"], 0)
            self.assertEqual(res["stdout"], "M=<none>")   # marker did NOT leak into the child
        finally:
            del os.environ["PROCCAP_MARKER"]


class TestTargetEnv(unittest.TestCase):
    """``target_env`` — the one definition of a child environment for TARGET code."""

    def test_defaults_to_os_environ_minus_the_switch(self):
        old = os.environ.get("PYTHONSAFEPATH")
        os.environ["PYTHONSAFEPATH"] = "1"
        try:
            self.assertNotIn("PYTHONSAFEPATH", proccap.target_env())
        finally:
            if old is None:
                os.environ.pop("PYTHONSAFEPATH", None)
            else:
                os.environ["PYTHONSAFEPATH"] = old

    def test_default_call_does_not_mutate_os_environ(self):
        """The default (impure) path copies too — it must not strip the parent's own
        switch, which would silently disarm the plugin's isolation for the rest of
        the process."""
        old = os.environ.get("PYTHONSAFEPATH")
        os.environ["PYTHONSAFEPATH"] = "1"
        try:
            proccap.target_env()
            self.assertEqual(os.environ.get("PYTHONSAFEPATH"), "1")
        finally:
            if old is None:
                os.environ.pop("PYTHONSAFEPATH", None)
            else:
                os.environ["PYTHONSAFEPATH"] = old

    def test_absent_switch_is_not_an_error(self):
        self.assertEqual(proccap.target_env({"PATH": "/bin"}), {"PATH": "/bin"})

    def test_empty_base_yields_empty_env(self):
        self.assertEqual(proccap.target_env({}), {})

    def test_every_declared_plugin_only_key_is_stripped(self):
        """``base`` is a LITERAL, never a comprehension over the tuple under test:
        a base derived from ``_PLUGIN_ONLY_ENV`` shrinks with the mutation that
        empties it and can no longer fail. The subset assertion is the second half
        of the pin — declaring a NEW plugin-only key without extending this literal
        fails here rather than shipping an unexercised strip."""
        base = {"PYTHONSAFEPATH": "1", "PYTHONNOUSERSITE": "1", "KEEP": "yes"}
        self.assertTrue(set(proccap._PLUGIN_ONLY_ENV).issubset(base))
        self.assertEqual(proccap.target_env(base), {"KEEP": "yes"})

    def test_the_user_site_switch_is_stripped_so_a_pip_user_toolchain_still_runs(self):
        """``PYTHONNOUSERSITE`` is exported session-wide by ``hooks/init-env.sh``
        to close the ``usercustomize``-at-startup channel for the PLUGIN's own
        interpreters. Inheriting it would break any target whose toolchain was
        installed with ``pip install --user`` — its dependencies live in exactly
        the directory the switch suppresses — which is the same false-RED class
        as the ``PYTHONSAFEPATH`` strip beside it, and it fires on every run
        rather than only a hostile one."""
        got = proccap.target_env({"PYTHONNOUSERSITE": "1", "PATH": "/usr/bin"})
        self.assertNotIn("PYTHONNOUSERSITE", got)
        self.assertEqual(got, {"PATH": "/usr/bin"})

    def test_plugin_only_env_is_pinned_literally(self):
        """Pinned by literal, not derived -- a test that iterates the tuple it
        pins shrinks with the mutation and cannot fail. ORDER IS PART OF THE PIN
        only incidentally; what matters is that dropping either name here is a
        failure rather than a silently narrowed strip."""
        self.assertEqual(proccap._PLUGIN_ONLY_ENV,
                         ("PYTHONSAFEPATH", "PYTHONNOUSERSITE"))


class TestTargetEnvRestoresTheTargetsOwnPythonPath(unittest.TestCase):
    """``PYTHONPATH`` is restored from ``ATLAS_ORIG_PYTHONPATH``.

    ``hooks/init-env.sh`` pins the SESSION's ``PYTHONPATH`` to the plugin root
    alone, which is the plugin's own import isolation. That pinned value must
    NOT be what a TARGET's build runs under: a monorepo wiring its own
    ``PYTHONPATH`` through ``.envrc`` would lose it and go RED for a reason
    unrelated to its code, and there is no per-command escape because
    ``suiterun.run_suite`` synthesises its command from
    ``langfloor.resolve_runner_tag``. The hook therefore parks the original
    under ``ATLAS_ORIG_PYTHONPATH`` and this seam hands it back.

    Every one of the THREE states of ``ATLAS_ORIG_PYTHONPATH`` is pinned below
    rather than left to be inferred from the two obvious ones, and the ABSENT
    state's two halves get a test each (the count in this sentence has been
    wrong before -- it said FOUR while the seam decides three, and
    ``tests/test_init_env_hook.py`` said three at the same time -- so it is the
    first thing to check when adding one). The dangerous state is the ABSENT
    variable -- the hook never ran, or its single write was torn before the
    handoff line -- where the only correct behaviour is not to touch
    ``PYTHONPATH`` at all: inventing one the caller never had and destroying one
    it did have are both this function fabricating the target's environment.

    These are pure-``base`` calls on purpose (no ``os.environ``), so they say
    nothing about whether the hook itself writes the variable; that is
    ``tests/test_init_env_hook.py``'s job, and the two halves only mean
    something together. The end-to-end behavioural proof, with an armed
    control, is ``tests/test_syspath_isolation.py``'s
    ``TestTargetKeepsItsOwnPythonPath``.
    """

    def test_a_non_empty_original_replaces_the_pinned_plugin_root(self):
        got = proccap.target_env({"PYTHONPATH": "/plugin/root",
                                  "ATLAS_ORIG_PYTHONPATH": "/opt/mono/src",
                                  "PATH": "/usr/bin"})
        self.assertEqual(got["PYTHONPATH"], "/opt/mono/src")
        self.assertEqual(got["PATH"], "/usr/bin")

    def test_the_handoff_variable_is_never_visible_to_the_target(self):
        """It is a private hook->seam channel. Leaving it in the child's env
        would publish an attacker-steerable value under a second name and
        invite target code to read a variable this plugin owns."""
        for original in ("/opt/mono/src", ""):
            with self.subTest(original=original):
                got = proccap.target_env({"PYTHONPATH": "/plugin/root",
                                          "ATLAS_ORIG_PYTHONPATH": original})
                self.assertNotIn("ATLAS_ORIG_PYTHONPATH", got)

    def test_an_empty_original_removes_pythonpath_rather_than_emptying_it(self):
        """PRESENT-and-EMPTY: the hook RAN and the ambient value was unset or
        empty (it cannot tell those apart, and CPython does not either --
        measured on 3.12.3, ``PYTHONPATH=`` and unset give a byte-identical
        ``sys.path``). The key is REMOVED rather than set to ``""`` so nothing
        downstream testing ``"PYTHONPATH" in env`` is misled.

        NOT "the child looks like the no-plugin case EXACTLY", which is what
        this said and is true only for the ambient-UNSET half: had the ambient
        value been PRESENT-and-empty, a no-plugin child would have seen
        ``PYTHONPATH`` present-and-empty while this one sees it absent. The
        property actually kept for both is ``sys.path`` equivalence."""
        got = proccap.target_env({"PYTHONPATH": "/plugin/root",
                                  "ATLAS_ORIG_PYTHONPATH": "",
                                  "PATH": "/usr/bin"})
        self.assertNotIn("PYTHONPATH", got)
        self.assertEqual(got, {"PATH": "/usr/bin"})

    def test_an_absent_handoff_leaves_an_existing_pythonpath_untouched(self):
        """ABSENT, the dangerous state, first half: no hook ever ran (or its
        write was torn before the handoff line), so there is no recorded
        original. DESTROYING the caller's ``PYTHONPATH`` here would break every
        bare ``python3 -m scripts.<mod>`` run outside a Claude Code session."""
        base = {"PYTHONPATH": "/whatever/the/caller/had", "PATH": "/usr/bin"}
        self.assertEqual(proccap.target_env(base), base)

    def test_an_absent_handoff_does_not_invent_a_pythonpath(self):
        """ABSENT, second half. Fabricating an empty or plugin-rooted
        ``PYTHONPATH`` for a caller that had none is the same defect in the
        opposite direction, and it is the one a naive
        ``env["PYTHONPATH"] = env.pop(..., "")`` introduces."""
        got = proccap.target_env({"PATH": "/usr/bin"})
        self.assertNotIn("PYTHONPATH", got)
        self.assertEqual(got, {"PATH": "/usr/bin"})

    def test_restoration_survives_alongside_the_switch_strip(self):
        """The edits are independent and must ALL land in one call -- a target
        that keeps ``PYTHONSAFEPATH`` false-REDs just as surely as one that keeps
        ``PYTHONNOUSERSITE`` or loses its own ``PYTHONPATH``. ``base`` here is
        the exact shape ``hooks/init-env.sh`` leaves a live session in, so a fix
        that closes one of the three by reopening another fails here rather than
        showing up as three green single-key tests."""
        got = proccap.target_env({"PYTHONSAFEPATH": "1",
                                  "PYTHONNOUSERSITE": "1",
                                  "ATLAS_PLUGIN_ROOT": "/plugin/root",
                                  "PYTHONPATH": "/plugin/root",
                                  "ATLAS_ORIG_PYTHONPATH": "/opt/mono/src"})
        self.assertEqual(got, {"ATLAS_PLUGIN_ROOT": "/plugin/root",
                               "PYTHONPATH": "/opt/mono/src"})

    def test_a_restored_value_is_taken_verbatim(self):
        """Not split, not filtered, not made absolute. Whatever the user's own
        environment held is what their build had before this plugin existed, and
        this seam is not the place to second-guess it -- the plugin's own
        isolation is the PINNED session value, which is unaffected."""
        for original in ("/a:/b", ".", ":", "rel/dir", "a::b", "~/tilde",
                         "/opt/x:.:/opt/y"):
            with self.subTest(original=original):
                got = proccap.target_env({"PYTHONPATH": "/plugin/root",
                                          "ATLAS_ORIG_PYTHONPATH": original})
                self.assertEqual(got["PYTHONPATH"], original)

    def test_the_callers_mapping_is_never_mutated(self):
        """The no-mutation pin, extended to the two new writes: an in-place
        implementation would silently rewrite ``os.environ`` on the default
        path and repoint the PLUGIN's own imports at the target's tree."""
        base = {"PYTHONPATH": "/plugin/root",
                "ATLAS_ORIG_PYTHONPATH": "/opt/mono/src",
                "PYTHONSAFEPATH": "1"}
        snapshot = dict(base)
        proccap.target_env(base)
        self.assertEqual(base, snapshot)

    def test_default_call_does_not_mutate_os_environ(self):
        old = {k: os.environ.get(k) for k in ("PYTHONPATH",
                                              "ATLAS_ORIG_PYTHONPATH")}
        os.environ["PYTHONPATH"] = "/plugin/root"
        os.environ["ATLAS_ORIG_PYTHONPATH"] = "/opt/mono/src"
        try:
            got = proccap.target_env()
            self.assertEqual(got["PYTHONPATH"], "/opt/mono/src")
            self.assertNotIn("ATLAS_ORIG_PYTHONPATH", got)
            self.assertEqual(os.environ["PYTHONPATH"], "/plugin/root")
            self.assertEqual(os.environ["ATLAS_ORIG_PYTHONPATH"],
                             "/opt/mono/src")
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_the_handoff_variable_name_is_pinned_literally(self):
        """Pinned by literal, never derived: ``hooks/init-env.sh`` writes this
        exact name and cannot import this module to agree with it, so a rename
        on either side is a SILENT break -- the hook keeps writing, this seam
        keeps not finding, and every target build quietly runs on the plugin
        root again. ``tests/test_init_env_hook.py`` pins the same literal from
        the shell side."""
        self.assertEqual(proccap._ORIG_PYTHONPATH, "ATLAS_ORIG_PYTHONPATH")


class TestBoundedDrainAndScopeTeardown(unittest.TestCase):
    """S9: ``timeout_s`` must actually bound the run. At v1.5.1 the post-kill
    drain was a bare ``communicate()`` — a descendant that called ``setsid``
    left the process group, kept the inherited pipe open, and blocked the
    drain (measured: 45.1 s against a 3 s bound; ``sleep infinity`` made it
    unbounded). This fires on HONEST repos — any build that daemonises. The
    wall-clock assertion is an ABSOLUTE two-backend budget (fold T5-F3):
    cgroup + teardown returns promptly after the kill; ulimit/none is
    grace-bound — both must stay far below the old 45 s."""

    _TIMEOUT_S = 3
    # Absolute budget covering both backends: timeout + grace + slack. Still
    # kills the 45 s / unbounded defect by a wide margin.
    _WALL_BUDGET_S = 20

    def _fixture_cmd(self, pidfile, via_systemd_run=False):
        # Backgrounds a setsid descendant that holds the inherited stdout pipe
        # open, then hangs the leader so the timeout path triggers.
        #
        # ``systemd-run``'s own command-line handling unescapes "$$" to a
        # literal "$" (systemd.service(5)'s specifier syntax: "$$" is how a
        # literal dollar sign survives, same as "%%" for a literal percent) —
        # this happens BEFORE the wrapped shell ever runs, so a single literal
        # "$$" meant for the shell's own PID variable never reaches it intact.
        # Doubling to "$$$$" survives systemd's one round of unescaping and
        # leaves a genuine "$$" for the shell to expand. Measured directly:
        # ``systemd-run --user --scope -- sh -c 'echo $$'`` prints a bare "$";
        # with "$$$$" it prints a real pid.
        dollar_pid = "$$$$" if via_systemd_run else "$$"
        return (
            "setsid sh -c 'echo %s > %s; exec sleep 30' >&1 & "
            "echo early-output; sleep 30" % (dollar_pid, pidfile)
        )

    def _drive(self, argv, cwd):
        import time as _time
        start = _time.monotonic()
        res = proccap._launch_and_wait(argv, cwd, self._TIMEOUT_S)
        return res, _time.monotonic() - start

    def test_setsid_descendant_cannot_block_the_drain(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = os.path.join(tmp, "setsid.pid")
            cmd = self._fixture_cmd(pidfile)
            res, wall = self._drive(["sh", "-c", cmd], tmp)
            self.assertLess(wall, self._WALL_BUDGET_S,
                            "the drain must be bounded (was 45 s / unbounded)")
            self.assertTrue(res["timed_out"])
            self.assertEqual(res["returncode"], 124)

    def test_scope_teardown_kills_the_descendant_and_preserves_output(self):
        # cgroup backend only: the named transient scope's teardown SIGKILLs
        # the setsid descendant (session changes, cgroup doesn't), the pipe
        # EOFs, and the drain returns the early output promptly.
        if proccap._detect_mem_backend() != proccap._BACKEND_CGROUP:
            self.skipTest("cgroup backend unavailable on this host")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = os.path.join(tmp, "setsid.pid")
            cmd = self._fixture_cmd(pidfile, via_systemd_run=True)
            argv = proccap._build_wrapper(cmd, 2048, proccap._BACKEND_CGROUP)
            res, wall = self._drive(argv, tmp)
            self.assertLess(wall, self._WALL_BUDGET_S)
            self.assertTrue(res["timed_out"])
            self.assertIn("early-output", res["stdout"])
            with open(pidfile, encoding="ascii") as fh:
                descendant = int(fh.read().strip())
            # The teardown SIGKILL is asynchronous with respect to reaping —
            # poll for the descendant's death instead of racing a single check.
            import time as _time
            deadline = _time.monotonic() + 5
            alive = True
            while _time.monotonic() < deadline:
                try:
                    os.kill(descendant, 0)
                except (ProcessLookupError, PermissionError, OSError):
                    alive = False
                    break
                _time.sleep(0.05)
            self.assertFalse(alive, "the setsid descendant did NOT survive")

    def test_clean_run_is_byte_identical(self):
        # The regression guard (plan Step 6): the changed path is reached only
        # on timeout. A normal command must be identical before and after.
        res = proccap._launch_and_wait(["sh", "-c", "echo out; echo err >&2; exit 3"], ".", 30)
        self.assertEqual(
            (res["stdout"], res["stderr"], res["returncode"], res["timed_out"]),
            ("out\n", "err\n", 3, False),
        )

    def test_honest_long_build_completes(self):
        # THE false-RED pin (review, X3b survivor): an honest build longer than
        # the drain grace but within timeout_s must COMPLETE — the grace may
        # only ever bound the post-kill drain, never the build itself. Any
        # min(timeout_s, grace)-style mutant manufactures a RED here.
        res = proccap._launch_and_wait(["sh", "-c", "sleep 10; echo done"], ".", 30)
        self.assertFalse(res["timed_out"])
        self.assertEqual(res["returncode"], 0)
        self.assertEqual(res["stdout"], "done\n")


class TestScopeUnitInjection(unittest.TestCase):
    """T5-F2: the teardown only ever kills a unit WE named at launch — never
    an unvalidated/discovered cgroup (the leader's own /proc cgroup was
    observed to point at the CALLER's cgroup on systemd 255)."""

    def test_injects_a_unique_named_unit_into_systemd_run_argv(self):
        argv = proccap._build_wrapper("make test", 2048, proccap._BACKEND_CGROUP)
        injected, unit = proccap._inject_scope_unit(argv)
        self.assertIsNotNone(unit)
        self.assertTrue(unit.startswith("atlas-proccap-"))
        self.assertEqual(injected[0], "systemd-run")
        self.assertIn("--unit=" + unit, injected)
        # The original argv tail is preserved verbatim after the insertion.
        self.assertEqual(injected[2:], argv[1:])
        injected2, unit2 = proccap._inject_scope_unit(argv)
        self.assertNotEqual(unit, unit2)  # unique per launch

    def test_non_systemd_argv_is_untouched(self):
        argv = ["sh", "-c", "make test"]
        injected, unit = proccap._inject_scope_unit(argv)
        self.assertEqual(injected, argv)
        self.assertIsNone(unit)

    def test_teardown_tolerates_missing_and_none(self):
        proccap._teardown_transient_scope(None)                      # no-op
        proccap._teardown_transient_scope("atlas-proccap-0-999999")  # absent path: silent

    def test_teardown_refuses_a_non_conforming_unit_name(self):
        # Defense in depth (review Minor-3): a name we did not construct must
        # never resolve outside system.slice — refused BEFORE any file is read.
        import builtins
        from unittest import mock
        opened = []
        real_open = builtins.open
        with mock.patch("builtins.open",
                        side_effect=lambda *a, **k: opened.append(a) or real_open(*a, **k)):
            proccap._teardown_transient_scope("../x")
            proccap._teardown_transient_scope("atlas-proccap-../../x")
            proccap._teardown_transient_scope("user-0.slice")
            # Whole-branch Minor-1: a CONFORMING-PREFIX traversal — the shape
            # only fullmatch (never match) rejects.
            proccap._teardown_transient_scope("atlas-proccap-1-2/../x")
        self.assertEqual(opened, [], "a non-conforming unit name reached the filesystem")


class TestMemorySwapCapEnforcement(unittest.TestCase):
    """Live regression guard for the swap-porous memory cap (this defect).

    Without ``MemorySwapMax=0``, a cgroup scope that exceeds ``MemoryMax`` on
    a host with swap headroom simply swaps instead of being killed, so the
    cap silently fails to enforce a hard limit — confirmed live via
    ``probe/probe_runcheck_memcap.sh``: a 200 MB workload against a 50 MB
    ``MemoryMax``-only cap returned ``ok=True`` (not killed); the identical
    cap plus ``MemorySwapMax=0`` killed it (``rc=137``). This drives the SAME
    production ``_build_wrapper()`` / ``_launch_and_wait()`` path
    ``runcheck.run()`` uses for lens 5 — not a reimplementation — so an edit
    that ever drops ``MemorySwapMax=0`` from :func:`proccap._build_wrapper`
    makes ``test_build_wrapper_cgroup_kills_the_hog`` below fail (the hog
    would complete instead of being killed).

    LIMITS (documented per this suite's live/environment-dependent test
    convention — see ``TestBoundedDrainAndScopeTeardown`` above, which
    ``self.skipTest``s when the cgroup backend is unavailable): this is a
    live systemd cgroup test and is skipped when the cgroup backend, or a
    real host with swap headroom to fall into, is unavailable. It can only
    prove the regression is CAUGHT on a host with swap to fall into — on a
    genuinely swapless host even the OLD ``MemoryMax``-only cap would
    correctly kill the workload (there is nowhere to swap to), so this live
    test could not distinguish the fixed wrapper from the buggy one there.
    The host-independent guard that fires on every host regardless of swap
    configuration is the structural pin in
    ``TestBuildWrapper.test_cgroup_backend_denies_swap`` /
    ``TestBuildWrapperArgv.test_cgroup_argv_denies_swap`` above.
    """

    _HOG_MB = 200
    _CAP_MB = 50

    @staticmethod
    def _swap_free_mb() -> int:
        try:
            with open("/proc/meminfo", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("SwapFree:"):
                        return int(line.split()[1]) // 1024
        except (OSError, ValueError, IndexError):
            pass
        return 0

    # OPT-IN. These two tests are the only thing in the suite that deliberately
    # drives a real cgroup to a kernel OOM kill. On a desktop that is visible:
    # `gsd-housekeeping` turns every memcg OOM under user@<uid>.service into an
    # "Application Stopped -- Device memory is nearly full" popup, which is
    # simply WRONG here (measured: 30 GiB RAM, 23 GiB available, swap at 56 KiB;
    # the kill was CONSTRAINT_MEMCG against this suite's own 50 MB cap, not
    # device memory). Running them on every `make test` trains the user to
    # dismiss a notification that would matter if it were ever real.
    #
    # WHAT OPT-IN COSTS, stated rather than glossed: the code-level regression
    # -- dropping MemorySwapMax=0 from proccap._build_wrapper -- stays fully
    # pinned on every host by TestBuildWrapper.test_cgroup_backend_denies_swap
    # and TestBuildWrapperArgv.test_cgroup_argv_denies_swap, which assert on the
    # argv and kill nothing. What is no longer checked by default is one level
    # lower: that systemd and the kernel on THIS host still honour that argv.
    # That is a platform-behaviour change, not a code change, so it belongs in a
    # deliberate run -- not in the default suite.
    #
    #     ATLAS_LIVE_MEMCAP=1 python3 -m unittest tests.test_proccap
    _OPT_IN_ENV = "ATLAS_LIVE_MEMCAP"

    def setUp(self):
        if os.environ.get(self._OPT_IN_ENV) != "1":
            self.skipTest(
                "live OOM-kill test is opt-in: it drives a real kernel memcg OOM, "
                "which the desktop reports as a (false) low-memory alert. The "
                "code-level regression stays pinned by the host-independent "
                "structural tests. Run with %s=1 to exercise the real kill."
                % self._OPT_IN_ENV
            )
        if proccap._detect_mem_backend() != proccap._BACKEND_CGROUP:
            self.skipTest("cgroup backend unavailable on this host")
        if self._swap_free_mb() < self._HOG_MB:
            self.skipTest(
                "insufficient host swap headroom to exercise the swap-porous path"
            )

    def _hog_cmd(self, tmp_dir: str) -> str:
        # Byte-identical shape to probe/probe_runcheck_memcap.sh's hog.py:
        # allocate then TOUCH every page (an untouched bytearray can stay
        # lazily-zero and never actually charge RSS).
        hog = os.path.join(tmp_dir, "hog.py")
        with open(hog, "w", encoding="ascii") as fh:
            fh.write(
                "b = bytearray(%d * 1024 * 1024)\n"
                "for i in range(0, len(b), 4096):\n"
                "    b[i] = 1\n"
                "print('ALLOCATED_OK', len(b))\n" % self._HOG_MB
            )
        return f"python3 {hog}"

    def test_memorymax_alone_lets_the_hog_swap_through(self):
        # Pins the BUG this defect fixes: the raw MemoryMax-only scope (no
        # MemorySwapMax) does NOT kill a workload that exceeds it, on a host
        # with swap headroom — it swaps instead. This is a control: it shows
        # the chosen hog/cap sizing genuinely exercises the swap-porous path
        # on THIS host, so the next test's kill is meaningful evidence of the
        # fix rather than an accident of sizing.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self._hog_cmd(tmp)
            argv = [
                "systemd-run", "--user", "--scope", "--quiet",
                "-p", f"MemoryMax={self._CAP_MB}M",
                "--", "sh", "-c", cmd,
            ]
            res = proccap._launch_and_wait(argv, tmp, timeout_s=30)
            self.assertEqual(
                res["returncode"], 0,
                "expected the swap-porous MemoryMax-only cap to NOT kill the "
                "hog on a host with swap headroom (this is the bug, not the fix)",
            )

    def test_build_wrapper_cgroup_kills_the_hog(self):
        # THE FIX, exercised through the production _build_wrapper() output:
        # MemoryMax + MemorySwapMax=0 kills the identical workload the raw
        # MemoryMax-only scope above let swap through.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cmd = self._hog_cmd(tmp)
            argv = proccap._build_wrapper(cmd, self._CAP_MB, proccap._BACKEND_CGROUP)
            res = proccap._launch_and_wait(argv, tmp, timeout_s=30)
            self.assertNotEqual(
                res["returncode"], 0,
                "the hog must be KILLED (MemorySwapMax=0), not allowed to "
                "swap past MemoryMax",
            )
            self.assertNotIn("ALLOCATED_OK", res["stdout"])


# A real scope's memory.events.local, captured on systemd 259 right after the #67
# recipe (four fork-pool workers, 128 MB cap) was killed by the scope's own limit.
_EVENTS_KILLED = ("low 0\nhigh 0\nmax 310\noom 13\noom_kill 4\noom_group_kill 0\n"
                  "sock_throttled 0\n")
# The same file of a scope whose process was killed by its PARENT slice's 64 MB limit
# (measured): an OOM kill the scope's own limit did not cause.
_EVENTS_KILLED_NOT_OURS = ("low 0\nhigh 0\nmax 0\noom 0\noom_kill 1\noom_group_kill 0\n"
                           "sock_throttled 0\n")
_EVENTS_CLEAN = ("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n"
                 "sock_throttled 0\n")


class TestMemoryEventCount(unittest.TestCase):
    """#67: the pure ``memory.events`` parser. ``None`` means UNKNOWN, never zero."""

    def test_positive_counters_are_read(self):
        self.assertEqual(proccap._memory_event_count(_EVENTS_KILLED, "oom_kill"), 4)
        self.assertEqual(proccap._memory_event_count(_EVENTS_KILLED, "oom"), 13)
        self.assertEqual(proccap._memory_event_count("oom_kill 1", "oom_kill"), 1)
        self.assertEqual(proccap._memory_event_count("oom_kill 1\n", "oom_kill"), 1)

    def test_zero_counter_is_zero_not_unknown(self):
        self.assertEqual(proccap._memory_event_count(_EVENTS_CLEAN, "oom_kill"), 0)
        self.assertEqual(proccap._memory_event_count(_EVENTS_CLEAN, "oom"), 0)
        self.assertEqual(proccap._memory_event_count("oom_kill 0", "oom_kill"), 0)

    def test_keys_match_exactly(self):
        # ``oom`` must not read the ``oom_kill``/``oom_group_kill`` lines, nor they it.
        self.assertIsNone(proccap._memory_event_count("oom_kill 4\noom_group_kill 2", "oom"))
        self.assertIsNone(proccap._memory_event_count("oom 3\noom_group_kill 2", "oom_kill"))
        self.assertEqual(proccap._memory_event_count(_EVENTS_KILLED_NOT_OURS, "oom"), 0)

    def test_empty_and_malformed_texts_are_unknown(self):
        for text in ("", "\n", "oom_kill", "oom_kill ", "oom_kill x", "oom_kill -1",
                     "oom_kill 1 2", "oom_kill  1", "oom_kill\t1", "oom_kill 1.0",
                     "oom_kill ١",                      # a non-ASCII digit
                     "oom_kill 1\noom_kill 2",                # duplicated key
                     "oom_group_kill 3", "low 0\nhigh 0\n",   # no oom_kill line
                     None, b"oom_kill 1", 1):
            with self.subTest(text=text):
                self.assertIsNone(proccap._memory_event_count(text, "oom_kill"))


class TestScopeCgroupPath(unittest.TestCase):
    """S1: the scope is bound through OUR child's ``/proc/<pid>/cgroup`` (pure)."""

    UNIT = "atlas-proccap-1-2"
    PATH = "/user.slice/user-1000.slice/user@1000.service/app.slice/atlas-proccap-1-2.scope"

    def test_our_scope_is_accepted(self):
        self.assertEqual(proccap._scope_cgroup_path("0::%s\n" % self.PATH, self.UNIT), self.PATH)
        self.assertEqual(proccap._scope_cgroup_path("0::/atlas-proccap-1-2.scope", self.UNIT),
                         "/atlas-proccap-1-2.scope")

    def test_everything_else_is_refused(self):
        for text in (
            # Before systemd-run moved itself: the CALLER's cgroup (measured).
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-x-7472.scope\n",
            # The scope already removed: the kernel marks it so (measured).
            "0::%s (deleted)\n" % self.PATH,
            "0::/x/atlas-proccap-1-3.scope\n",           # another launch's unit
            "0::/x/atlas-proccap-1-2.scope/child\n",     # below the scope
            "0::/x/../atlas-proccap-1-2.scope\n",        # traversal
            "0::/x/./atlas-proccap-1-2.scope\n",
            "0::/x//atlas-proccap-1-2.scope\n",
            "0::x/atlas-proccap-1-2.scope\n",            # not absolute
            "0::/\n", "0::\n", "",
            "1:name=systemd:%s\n" % self.PATH,           # a v1 line is not the unified one
            "0::%s\n0::%s\n" % (self.PATH, self.PATH),   # more than one unified entry
            None, b"0::/atlas-proccap-1-2.scope",
        ):
            with self.subTest(text=text):
                self.assertIsNone(proccap._scope_cgroup_path(text, self.UNIT))

    def test_a_unit_we_did_not_mint_is_refused(self):
        for unit in (None, "", "../x", "atlas-proccap-1-2/../x", "user@1000.service"):
            with self.subTest(unit=unit):
                self.assertIsNone(proccap._scope_cgroup_path("0::/%s.scope" % unit, unit))


class TestKilledBySignal(unittest.TestCase):
    def test_signal_deaths(self):
        for rc in (-9, -15, 137, 143, 129, 192):
            with self.subTest(rc=rc):
                self.assertTrue(proccap._killed_by_signal(rc))

    def test_ordinary_exits_are_not_signals(self):
        for rc in (0, 1, 2, 124, 127, 128, 193, 255, None, "137", True):
            with self.subTest(rc=rc):
                self.assertFalse(proccap._killed_by_signal(rc))


class TestCapKillVerdict(unittest.TestCase):
    """#67: ``(cap_exceeded, cap_evidence)`` from one finished run (pure)."""

    def _verdict(self, *, capped=True, events=None, unit_oom_killed=False, rc=-15,
                 timed_out=False, stdout="", stderr=""):
        def count(key):
            return None if events is None else proccap._memory_event_count(events, key)
        return proccap._cap_kill_verdict(capped, count("oom"), count("oom_kill"),
                                         unit_oom_killed, rc, timed_out, stdout, stderr)

    def test_own_limit_and_a_kill_is_a_confirmed_memory_kill(self):
        for rc, err in ((-15, ""), (137, "Killed\n"), (1, "MemoryError\n")):
            with self.subTest(rc=rc):
                self.assertEqual(self._verdict(events=_EVENTS_KILLED, rc=rc, stderr=err),
                                 ("memory", "oom_kill"))
        self.assertEqual(self._verdict(events="oom 1\noom_kill 1"), ("memory", "oom_kill"))

    def test_an_oom_kill_without_the_own_limit_is_never_confirmed(self):
        # C1: a host-wide or ancestor-slice OOM kill raises oom_kill but not oom.
        for text in (_EVENTS_KILLED_NOT_OURS, "oom 0\noom_kill 1",
                     "oom_kill 1",                # oom line missing: own limit unknown
                     "oom x\noom_kill 1"):        # oom line malformed: unknown too
            with self.subTest(text=text):
                verdict = self._verdict(events=text, rc=1, stderr="worker died\n")
                self.assertNotEqual(verdict[1], "oom_kill")
                self.assertEqual(verdict, ("memory", "heuristic"))

    def test_zero_kill_counter_is_never_a_cap_kill(self):
        # Even the exact fallback signature (signal, both pipes empty), and even a
        # systemd Result=oom-kill, is overruled by a counter read at exit as 0.
        for text in (_EVENTS_CLEAN, "oom_kill 0", "oom 2\noom_kill 0"):
            with self.subTest(text=text):
                self.assertEqual(self._verdict(events=text, rc=-15), (None, None))
                self.assertEqual(self._verdict(events=text, rc=-15, unit_oom_killed=True),
                                 (None, None))
                self.assertEqual(self._verdict(events=text, rc=124, timed_out=True),
                                 (None, None))

    def test_unknown_counter_falls_back_to_probable(self):
        for text in (None, "", "oom_kill x"):
            with self.subTest(text=text):
                self.assertEqual(self._verdict(events=text, rc=-15), ("memory", "heuristic"))
                self.assertEqual(self._verdict(events=text, rc=137), ("memory", "heuristic"))
                # systemd's Result=oom-kill is probable too — oomd and ancestor kills set it.
                self.assertEqual(self._verdict(events=text, rc=1, stderr="x",
                                               unit_oom_killed=True),
                                 ("memory", "heuristic"))

    def test_signature_fallback_needs_signal_and_two_empty_pipes_and_no_timeout(self):
        for kwargs in ({"rc": 1}, {"rc": 2}, {"rc": -15, "stdout": "."},
                       {"rc": 137, "stderr": "Killed\n"},
                       {"rc": 124, "timed_out": True},
                       {"rc": 124, "timed_out": True, "unit_oom_killed": True}):
            with self.subTest(**kwargs):
                self.assertEqual(self._verdict(**kwargs), (None, None))

    def test_no_claim_without_a_memory_cap_or_with_exit_zero(self):
        self.assertEqual(self._verdict(capped=False, events=_EVENTS_KILLED), (None, None))
        self.assertEqual(self._verdict(capped=False, rc=-15, unit_oom_killed=True),
                         (None, None))
        self.assertEqual(self._verdict(events=_EVENTS_KILLED, rc=0), (None, None))

    def test_timed_out_run_is_a_cap_kill_only_when_confirmed(self):
        self.assertEqual(self._verdict(events=_EVENTS_KILLED, rc=124, timed_out=True),
                         ("memory", "oom_kill"))
        self.assertEqual(self._verdict(events=_EVENTS_KILLED_NOT_OURS, rc=124,
                                       timed_out=True), (None, None))


class _ProcAndScope:
    """A fake ``/proc/<pid>/cgroup`` plus scope directories under a temp cgroup root."""

    PID = 4242
    UNIT = "atlas-proccap-1-2"

    def __init__(self, test, tmp):
        from unittest import mock
        self.tmp = tmp
        self.root = os.path.join(tmp, "cgroup")
        self.proc_cgroup = os.path.join(tmp, "proc-cgroup")
        self.write_proc("0::/user.slice/app.slice/caller.scope\n")
        real_open = os.open
        proc_path = "/proc/%d/cgroup" % self.PID

        def fake_open(path, flags, *args, **kwargs):
            return real_open(self.proc_cgroup if path == proc_path else path, flags,
                             *args, **kwargs)

        for patcher in (mock.patch.object(proccap, "_CGROUP_ROOT", self.root),
                        mock.patch.object(proccap.os, "open", side_effect=fake_open)):
            patcher.start()
            test.addCleanup(patcher.stop)

    def write_proc(self, text):
        with open(self.proc_cgroup, "w", encoding="ascii") as fh:
            fh.write(text)

    def make_scope(self, rel, events):
        """Create ``<root>/<rel>`` with a ``memory.events.local`` holding ``events``."""
        scope = os.path.join(self.root, rel)
        os.makedirs(scope, exist_ok=True)
        self.rewrite(scope, events)
        return scope

    @staticmethod
    def rewrite(scope, events):
        with open(os.path.join(scope, "memory.events.local"), "w", encoding="ascii") as fh:
            fh.write(events)

    def watch(self):
        return proccap._ScopeOomWatch(self.UNIT, self.PID)


class TestScopeOomWatch(unittest.TestCase):
    """The watcher binds to OUR child, keeps the largest counters, and never raises."""

    REAL = "user.slice/app.slice/atlas-proccap-1-2.scope"

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fx = _ProcAndScope(self, tmp.name)

    def _bound(self, events):
        scope = self.fx.make_scope(self.REAL, events)
        self.fx.write_proc("0::/%s\n" % self.REAL)
        return self.fx.watch(), scope

    def test_binds_only_once_the_child_is_in_its_scope(self):
        scope = self.fx.make_scope(self.REAL, "oom 0\noom_kill 0\n")
        watch = self.fx.watch()
        watch.sample()                      # still in the caller's cgroup
        self.assertFalse(watch.located())
        self.assertTrue(watch.locating())
        self.fx.write_proc("0::/%s\n" % self.REAL)
        watch.sample()
        self.assertTrue(watch.located())
        self.assertEqual(watch.scope_dir(), scope)
        watch.sample(final=True)
        self.assertEqual(watch.close(), (0, 0))

    def test_a_decoy_the_workload_planted_is_never_read(self):
        # S1: a same-named directory elsewhere in the delegated subtree, which a
        # depth-first search would reach FIRST, holding a forged counter.
        decoy = self.fx.make_scope("a.slice/atlas-proccap-1-2.scope", "oom 9\noom_kill 9\n")
        watch, scope = self._bound("oom 0\noom_kill 0\n")
        watch.sample()
        watch.sample(final=True)
        self.assertEqual(watch.scope_dir(), scope)
        self.assertNotEqual(watch.scope_dir(), decoy)
        self.assertEqual(watch.close(), (0, 0))      # the decoy's 9s never counted

    def test_a_decoy_alone_is_never_bound(self):
        # Our child never reached a scope of its own name: nothing is bound, even
        # though a same-named decoy exists. The counter stays UNKNOWN.
        self.fx.make_scope("a.slice/atlas-proccap-1-2.scope", "oom 0\noom_kill 0\n")
        watch = self.fx.watch()
        watch.sample()
        watch.sample(final=True)
        self.assertFalse(watch.located())
        self.assertEqual(watch.close(), (None, None))

    def test_a_positive_count_read_at_any_time_wins(self):
        watch, scope = self._bound("oom 0\noom_kill 0\n")
        watch.sample()
        self.assertTrue(watch.located())
        self.fx.rewrite(scope, "oom 2\noom_kill 3\n")
        watch.sample()
        self.fx.rewrite(scope, "garbage\n")          # the final read fails: 2/3 still stand
        watch.sample(final=True)
        self.assertEqual(watch.close(), (2, 3))
        self.assertFalse(watch.located())

    def test_a_zero_counts_only_when_it_is_the_final_read(self):
        from unittest import mock
        watch, _scope = self._bound("oom 0\noom_kill 0\n")
        watch.sample()
        watch.sample(final=True)
        self.assertEqual(watch.close(), (0, 0))      # read at exit and said 0: no kill
        # MEASURED: mid-run samples read 0, the scope was gone before the read at
        # exit. That is UNKNOWN, never "0", or the fallback could not say "probably".
        watch, _scope = self._bound("oom 0\noom_kill 0\n")
        watch.sample()
        with mock.patch.object(proccap.os, "pread", side_effect=OSError(19, "No such device")):
            watch.sample(final=True)
        self.assertEqual(watch.close(), (None, None))
        watch, _scope = self._bound("oom 0\noom_kill 0\n")
        watch.sample()                               # no final read taken at all
        self.assertEqual(watch.close(), (None, None))

    def test_an_oom_kill_read_without_the_own_limit_stays_unconfirmed(self):
        watch, scope = self._bound(_EVENTS_KILLED_NOT_OURS)
        watch.sample()
        watch.sample(final=True)
        self.assertEqual(watch.close(), (0, 1))

    def test_read_errors_are_swallowed(self):
        from unittest import mock
        watch, _scope = self._bound("oom 1\noom_kill 2\n")
        watch.sample()
        # The scope removed under an open fd reads ENODEV (measured).
        with mock.patch.object(proccap.os, "pread", side_effect=OSError(19, "No such device")):
            watch.sample()
            watch.sample(final=True)
        self.assertEqual(watch.close(), (1, 2))

    def test_locate_failure_of_any_kind_never_raises(self):
        from unittest import mock
        # The child's /proc entry is gone (already reaped) or unreadable.
        os.unlink(self.fx.proc_cgroup)
        watch = self.fx.watch()
        watch.sample()
        watch.sample(final=True)
        self.assertEqual(watch.close(), (None, None))
        # The scope directory has no memory.events.local (e.g. a pre-5.2 kernel).
        self.fx.write_proc("0::/%s\n" % self.REAL)
        os.makedirs(os.path.join(self.fx.root, self.REAL))
        watch = self.fx.watch()
        watch.sample()
        self.assertFalse(watch.located())
        self.assertEqual(watch.close(), (None, None))
        with mock.patch.object(proccap, "_scope_cgroup_path", side_effect=RuntimeError("boom")):
            watch = self.fx.watch()
            watch.sample(final=True)
            self.assertEqual(watch.close(), (None, None))

    def test_a_unit_or_pid_we_did_not_get_is_never_looked_up(self):
        from unittest import mock
        with mock.patch.object(proccap, "_scope_cgroup_path") as parse:
            for unit, pid in (("../x", 4242), ("atlas-proccap-1-2/../x", 4242),
                              ("user-0.slice", 4242), ("", 4242),
                              ("atlas-proccap-1-2", 0), ("atlas-proccap-1-2", -1),
                              ("atlas-proccap-1-2", True), ("atlas-proccap-1-2", None)):
                watch = proccap._ScopeOomWatch(unit, pid)
                self.assertFalse(watch.locating())
                watch.sample()
                self.assertEqual(watch.close(), (None, None))
        parse.assert_not_called()

    def test_locating_stops_after_the_window(self):
        from unittest import mock
        with mock.patch.object(proccap, "_scope_cgroup_path") as parse:
            watch = self.fx.watch()
            watch._locate_until = 0.0     # the window has passed
            self.assertFalse(watch.locating())
            watch.sample()
        parse.assert_not_called()


class TestFindScopeWalkIsBounded(unittest.TestCase):
    """S1: the teardown's fallback search visits at most ``_SCOPE_WALK_MAX_DIRS``."""

    def test_a_scope_past_the_bound_is_not_reached(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as root:
            # One chain, so the visit count to the scope does not depend on the
            # order the filesystem lists siblings in: root, a, b, c, then the scope.
            os.makedirs(os.path.join(root, "a", "b", "c", "atlas-proccap-1-2.scope"))
            with mock.patch.object(proccap, "_CGROUP_ROOT", root):
                self.assertTrue(proccap._find_scope_cgroup_procs("atlas-proccap-1-2")
                                .endswith("a/b/c/atlas-proccap-1-2.scope/cgroup.procs"))
                with mock.patch.object(proccap, "_SCOPE_WALK_MAX_DIRS", 3):
                    self.assertIsNone(proccap._find_scope_cgroup_procs("atlas-proccap-1-2"))


class TestTeardownUsesTheBoundScope(unittest.TestCase):
    def test_a_bound_scope_dir_is_used_instead_of_the_search(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            scope = os.path.join(tmp, "atlas-proccap-1-2.scope")
            os.makedirs(scope)
            with open(os.path.join(scope, "cgroup.procs"), "w", encoding="ascii") as fh:
                fh.write("777\n")
            with mock.patch.object(proccap, "_find_scope_cgroup_procs") as find, \
                    mock.patch.object(proccap.os, "kill") as kill:
                proccap._teardown_transient_scope("atlas-proccap-1-2", scope)
            find.assert_not_called()
            kill.assert_called_once_with(777, proccap.signal.SIGKILL)

    def test_a_bound_dir_of_another_name_falls_back_to_the_search(self):
        from unittest import mock
        with mock.patch.object(proccap, "_find_scope_cgroup_procs", return_value=None) as find, \
                mock.patch.object(proccap.os, "kill") as kill:
            proccap._teardown_transient_scope("atlas-proccap-1-2", "/x/atlas-proccap-1-3.scope")
        find.assert_called_once_with("atlas-proccap-1-2")
        kill.assert_not_called()


class _SystemctlCase(unittest.TestCase):
    def _with_run(self, **kwargs):
        import subprocess
        from unittest import mock
        if "side_effect" in kwargs:
            return mock.patch.object(proccap.subprocess, "run", side_effect=kwargs["side_effect"])
        done = subprocess.CompletedProcess([], kwargs.get("rc", 0), stdout=kwargs.get("out", ""))
        return mock.patch.object(proccap.subprocess, "run", return_value=done)


class TestUnitResultIsOomKill(_SystemctlCase):
    """The race fallback: systemd's ``Result=oom-kill`` on our failed scope."""

    def test_oom_kill_result_is_true(self):
        with self._with_run(out="oom-kill\n") as run:
            self.assertIs(proccap._unit_result_is_oom_kill("atlas-proccap-1-2"), True)
        argv = run.call_args[0][0]
        self.assertEqual(argv[:4], ["systemctl", "--user", "show", "--property=Result"])
        self.assertEqual(argv[-1], "atlas-proccap-1-2.scope")
        self.assertEqual(run.call_args[1]["timeout"], proccap._SYSTEMCTL_TIMEOUT_S)

    def test_any_other_result_is_false(self):
        for out, rc in (("success\n", 0), ("exit-code\n", 0), ("signal\n", 0), ("", 0),
                        ("oom-kill\n", 1), ("oom-kill-ish\n", 0)):
            with self.subTest(out=out, rc=rc), self._with_run(out=out, rc=rc):
                self.assertIs(proccap._unit_result_is_oom_kill("atlas-proccap-1-2"), False)

    def test_failures_to_ask_are_swallowed(self):
        import subprocess
        for exc in (FileNotFoundError("systemctl"), subprocess.TimeoutExpired("systemctl", 5)):
            with self.subTest(exc=type(exc).__name__), self._with_run(side_effect=exc):
                self.assertIs(proccap._unit_result_is_oom_kill("atlas-proccap-1-2"), False)

    def test_a_unit_we_did_not_name_is_never_queried(self):
        with self._with_run(out="oom-kill\n") as run:
            for unit in (None, "", "../x", "user@1000.service", "atlas-proccap-1-2 --all"):
                self.assertIs(proccap._unit_result_is_oom_kill(unit), False)
        run.assert_not_called()


class TestResetFailedScope(_SystemctlCase):
    """Item A: only the unit THIS launch named is reset, bounded, never raising."""

    def test_resets_exactly_the_named_unit(self):
        with self._with_run(rc=0) as run:
            proccap._reset_failed_scope("atlas-proccap-1-2")
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0],
                         ["systemctl", "--user", "reset-failed", "atlas-proccap-1-2.scope"])
        self.assertEqual(run.call_args[1]["timeout"], proccap._SYSTEMCTL_TIMEOUT_S)
        self.assertNotIn("shell", run.call_args[1])

    def test_a_unit_we_did_not_name_or_a_pattern_is_never_reset(self):
        with self._with_run(rc=0) as run:
            for unit in (None, "", "atlas-proccap-*", "atlas-proccap-1-*", "../x",
                         "user@1000.service", "atlas-proccap-1-2 --all"):
                proccap._reset_failed_scope(unit)
        run.assert_not_called()

    def test_failures_are_swallowed(self):
        import subprocess
        for exc in (FileNotFoundError("systemctl"), subprocess.TimeoutExpired("systemctl", 5),
                    PermissionError("denied")):
            with self.subTest(exc=type(exc).__name__), self._with_run(side_effect=exc):
                self.assertIsNone(proccap._reset_failed_scope("atlas-proccap-1-2"))
        with self._with_run(rc=1):      # "not loaded": a unit that did not fail
            self.assertIsNone(proccap._reset_failed_scope("atlas-proccap-1-2"))


class _FakeProc:
    """A Popen stand-in whose ``communicate`` finishes after ``slices`` timeouts."""

    args = ["systemd-run"]

    def __init__(self, slices):
        self.slices = slices
        self.timeouts = []

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        if self.slices > 0:
            self.slices -= 1
            import subprocess
            raise subprocess.TimeoutExpired(self.args, timeout)
        return "out", "err"


class _ExitedProc:
    """A Popen stand-in for a child that has already exited with ``returncode``."""

    args = ["systemd-run"]
    pid = 0

    def __init__(self, returncode):
        self.returncode = returncode

    def communicate(self, timeout=None):
        return "", ""


class _FakeWatch:
    """Locating until the first sample, located after it."""

    def __init__(self, locating=True, located=False):
        self._locating, self._located = locating, located
        self.samples = 0
        self.finals = 0

    def locating(self):
        return self._locating

    def located(self):
        return self._located

    def sample(self, final=False):
        self.samples += 1
        self.finals += bool(final)
        self._locating, self._located = False, True


class TestCommunicateWatched(unittest.TestCase):
    def test_without_a_watch_it_is_one_plain_call(self):
        proc = _FakeProc(0)
        self.assertEqual(proccap._communicate_watched(proc, 30, None), ("out", "err"))
        self.assertEqual(proc.timeouts, [30])

    def test_samples_between_slices_and_right_after_exit(self):
        proc, watch = _FakeProc(3), _FakeWatch()
        self.assertEqual(proccap._communicate_watched(proc, 30, watch), ("out", "err"))
        self.assertEqual(watch.samples, 4)          # three slices + the exit read
        self.assertEqual(watch.finals, 1)           # only the exit read is final
        # The short locate slice until the scope is bound, the sampling slice after.
        self.assertEqual(proc.timeouts, [proccap._SCOPE_LOCATE_POLL_S]
                         + [proccap._SCOPE_POLL_S] * 3)

    def test_a_scope_never_found_falls_back_to_one_bounded_call(self):
        proc, watch = _FakeProc(0), _FakeWatch(locating=False, located=False)
        proccap._communicate_watched(proc, 30, watch)
        self.assertEqual(len(proc.timeouts), 1)
        self.assertLessEqual(proc.timeouts[0], 30)
        self.assertEqual(watch.samples, 0)

    def test_the_wall_clock_bound_is_kept(self):
        import subprocess
        import time as _time

        class _Hang(_FakeProc):
            def communicate(self, timeout=None):
                _time.sleep(timeout)
                raise subprocess.TimeoutExpired(self.args, timeout)

        start = _time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            proccap._communicate_watched(_Hang(0), 0.6, _FakeWatch(locating=False, located=True))
        self.assertLess(_time.monotonic() - start, 3)


class TestLaunchAndWaitCapFields(unittest.TestCase):
    def test_uncapped_run_reports_no_cap_kill(self):
        res = proccap._launch_and_wait(["sh", "-c", "kill -TERM $$"], ".", 30)
        self.assertEqual(res["returncode"], -15)
        self.assertIsNone(res["cap_exceeded"])      # signal + empty pipes, but no cap
        self.assertIsNone(res["cap_evidence"])

    def test_a_workload_cannot_claim_a_cap_the_wrapper_did_not_set(self):
        # #67 Q1: the pure predicate, judged on plain argv lists. Only systemd-run's own
        # options (before `--`) may set a cap; the workload's text cannot claim one.
        unit = "atlas-proccap-1-2"
        capped = ["systemd-run", "--user", "--scope", "-p", "MemoryMax=64M", "--", "true"]
        self.assertTrue(proccap._is_memory_capped(capped, unit))
        for argv in (["systemd-run", "--user", "--scope", "--quiet", "--",
                      "MemoryMax=1M", "sh", "-c", "kill -TERM $$"],          # after `--`
                     ["systemd-run", "--user", "--scope", "-p", "CPUQuota=50%", "--", "true"]):
            with self.subTest(argv=argv):
                self.assertFalse(proccap._is_memory_capped(argv, unit))
        # no unit was minted: nothing is capped, whatever the argv says
        self.assertFalse(proccap._is_memory_capped(capped, None))
        # no `--` at all: every argument is systemd-run's own option
        self.assertTrue(proccap._is_memory_capped(["systemd-run", "-p", "MemoryMax=1M"], unit))
        self.assertFalse(proccap._is_memory_capped([], unit))

    def test_a_minted_unit_without_memorymax_is_not_watched_or_judged(self):
        # The wiring: the scope gets a minted unit, but the cap is named only in the
        # workload's text, so the launch never treats the run as capped.
        from unittest import mock
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--",
                "MemoryMax=1M", "sh", "-c", "kill -TERM $$"]
        with mock.patch.object(proccap, "_ScopeOomWatch") as watch, \
                mock.patch.object(proccap, "_unit_result_is_oom_kill") as unit_result, \
                mock.patch.object(proccap, "_reset_failed_scope"), \
                mock.patch.object(proccap.subprocess, "Popen",
                                  side_effect=lambda *a, **k: _ExitedProc(-15)):
            res = proccap._launch_and_wait(argv, ".", 30)
        self.assertEqual(res["returncode"], -15)
        self.assertIsNone(res["cap_exceeded"])
        watch.assert_not_called()
        unit_result.assert_not_called()

    def _capped(self, unit_result, returncode=-15):
        from unittest import mock
        argv = proccap._build_wrapper("true", 64, proccap._BACKEND_CGROUP)
        calls = []
        with mock.patch.object(proccap, "_unit_result_is_oom_kill",
                               side_effect=lambda u: calls.append(("result", u)) or unit_result), \
                mock.patch.object(proccap, "_reset_failed_scope",
                                  side_effect=lambda u: calls.append(("reset", u))), \
                mock.patch.object(proccap.subprocess, "Popen",
                                  side_effect=lambda *a, **k: _ExitedProc(returncode)):
            res = proccap._launch_and_wait(argv, ".", 30)
        return res, calls

    def test_a_capped_launch_is_watched_and_reported(self):
        # The wiring: an unknown counter on a signal death with empty pipes, or
        # systemd's Result=oom-kill, is a PROBABLE kill — never a confirmed one.
        res, _calls = self._capped(unit_result=False)
        self.assertEqual((res["cap_exceeded"], res["cap_evidence"]), ("memory", "heuristic"))
        res, _calls = self._capped(unit_result=True, returncode=1)
        self.assertEqual((res["cap_exceeded"], res["cap_evidence"]), ("memory", "heuristic"))

    def test_the_launch_resets_only_its_own_unit_after_the_evidence(self):
        # Item A: the unit THIS launch named, once, after systemd's record was read.
        res, calls = self._capped(unit_result=True, returncode=1)
        self.assertEqual([kind for kind, _u in calls], ["result", "reset"])
        units = {u for _kind, u in calls}
        self.assertEqual(len(units), 1)
        self.assertTrue(proccap._is_our_unit(units.pop()))
        # A clean exit asks systemd nothing about the result but still resets.
        res, calls = self._capped(unit_result=True, returncode=0)
        self.assertEqual([kind for kind, _u in calls], ["reset"])
        self.assertIsNone(res["cap_exceeded"])

    def test_an_uncapped_launch_resets_nothing(self):
        from unittest import mock
        with mock.patch.object(proccap, "_reset_failed_scope") as reset:
            proccap._launch_and_wait(["sh", "-c", "exit 3"], ".", 30)
        reset.assert_called_once_with(None)     # no unit named: a no-op by contract
        with mock.patch.object(proccap.subprocess, "run") as run:
            proccap._reset_failed_scope(None)
        run.assert_not_called()

    def test_launch_failure_carries_the_cap_fields(self):
        res = proccap._launch_and_wait(["/nonexistent/atlas-no-such-binary"], ".", 30)
        self.assertFalse(res["launched"])
        self.assertIsNone(res["cap_exceeded"])
        self.assertIsNone(res["cap_evidence"])

    def test_capped_clean_failure_is_not_a_cap_kill(self):
        if proccap._detect_mem_backend() != proccap._BACKEND_CGROUP:
            self.skipTest("cgroup backend unavailable on this host")
        argv = proccap._build_wrapper("echo out; exit 3", 256, proccap._BACKEND_CGROUP)
        res = proccap._launch_and_wait(argv, ".", 30)
        self.assertEqual((res["returncode"], res["stdout"]), (3, "out\n"))
        self.assertIsNone(res["cap_exceeded"])


if __name__ == "__main__":
    unittest.main()
