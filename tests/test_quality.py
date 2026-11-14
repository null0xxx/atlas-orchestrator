"""Unit tests for scripts/quality.py (enforce_critic_schema + lint_deliverable)."""
import json
import os
import pathlib
import tempfile
import unittest

from scripts import quality


def _well_formed_critic(verdict="OK", defects=None):
    dims = {d: "no" for d in quality._DIMENSIONS}
    return {"dimensions": dims, "defects": defects or [], "verdict": verdict}


def _defect(category="CORRECTNESS", severity="HIGH"):
    return {
        "id": "D1",
        "category": category,
        "severity": severity,
        "location": "foo.py:1",
        "fix": "fix it",
    }


class TestEnforceCriticSchema(unittest.TestCase):
    # ---- happy ----
    def test_well_formed_ok(self):
        self.assertEqual(quality.enforce_critic_schema(_well_formed_critic()), [])

    def test_well_formed_fail_with_blocking_defect(self):
        critic = _well_formed_critic(verdict="FAIL", defects=[_defect(severity="CRITICAL")])
        self.assertEqual(quality.enforce_critic_schema(critic), [])

    def test_medium_defect_stays_ok(self):
        # A MEDIUM defect is non-blocking, so verdict must stay OK.
        critic = _well_formed_critic(verdict="OK", defects=[_defect(severity="MEDIUM")])
        self.assertEqual(quality.enforce_critic_schema(critic), [])

    # ---- failure: schema violations the task mandates ----
    def test_object_valued_dimensions(self):
        critic = _well_formed_critic()
        critic["dimensions"]["CORRECTNESS"] = {"verdict": True}  # object, not yes/no
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("CORRECTNESS" in e and "yes" in e for e in errs))

    def test_inconsistent_verdict(self):
        # OK verdict but a HIGH defect present → inconsistent.
        critic = _well_formed_critic(verdict="OK", defects=[_defect(severity="HIGH")])
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("inconsistent" in e for e in errs))

    def test_stray_top_level_key(self):
        critic = _well_formed_critic()
        critic["extra"] = 1
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("unexpected top-level keys" in e for e in errs))

    def test_missing_dimension(self):
        critic = _well_formed_critic()
        del critic["dimensions"]["SECURITY"]
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("missing dimension 'SECURITY'" in e for e in errs))

    def test_unknown_dimension_key_rejected(self):
        # A dissent filed under a made-up dimension key must not merge clean.
        critic = _well_formed_critic()
        critic["dimensions"]["EXTRA"] = "no"
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("unknown dimension keys" in e for e in errs), errs)

    def test_non_dict_critic_is_a_violation_not_a_crash(self):
        # S4: a valid-JSON non-object critic reaches the documented
        # CRITIC_SCHEMA_ERRORS path — the validator never raises.
        for bad in ([{"dimensions": {}}], 42, None, "oops"):
            with self.subTest(bad=bad):
                errs = quality.enforce_critic_schema(bad)
                self.assertEqual(len(errs), 1)
                self.assertIn("must be a JSON object", errs[0])

    def test_bad_severity_and_category(self):
        bad = {"id": "D", "category": "NONSENSE", "severity": "SEV0",
               "location": "x", "fix": "y"}
        critic = _well_formed_critic(verdict="OK", defects=[bad])
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("severity" in e for e in errs))
        self.assertTrue(any("category" in e for e in errs))

    def test_defects_not_a_list(self):
        critic = _well_formed_critic()
        critic["defects"] = "nope"
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("defects: must be a list" in e for e in errs))

    def test_bad_verdict_value(self):
        critic = _well_formed_critic(verdict="MAYBE")
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("verdict: must be 'OK' or 'FAIL'" in e for e in errs))

    # ---- boundary ----
    def test_empty_dict(self):
        errs = quality.enforce_critic_schema({})
        # dimensions missing (object error), defects missing (list error), verdict bad.
        self.assertTrue(any("dimensions" in e for e in errs))
        self.assertTrue(any("defects" in e for e in errs))
        self.assertTrue(any("verdict" in e for e in errs))

    def test_defect_missing_keys(self):
        critic = _well_formed_critic(verdict="OK", defects=[{"id": "D"}])
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("missing keys" in e for e in errs))


class TestLintDeliverable(unittest.TestCase):
    CONFIG = {"debug_tokens": ["TODO", "FIXME", "XXX", "console.log"],
              "test_glob": "tests/test_*.py"}

    # ---- happy ----
    def test_clean_change_with_tests(self):
        changed = {"src/a.py": "def add(a, b):\n    return a + b\n"}
        tests = {"tests/test_a.py": "assert add(1, 2) == 3\n"}
        self.assertEqual(quality.lint_deliverable(changed, tests, self.CONFIG), [])

    # ---- failure ----
    def test_debug_token_flagged(self):
        changed = {"src/a.py": "def add(a, b):\n    # TODO: handle overflow\n    return a + b\n"}
        tests = {"tests/test_a.py": "assert True\n"}
        defects = quality.lint_deliverable(changed, tests, self.CONFIG)
        self.assertEqual(len(defects), 1)
        d = defects[0]
        self.assertEqual(d["category"], "CODE-QUALITY")
        self.assertEqual(d["location"], "src/a.py:2")

    def test_missing_tests_flagged(self):
        changed = {"src/a.py": "def add(a, b):\n    return a + b\n"}
        defects = quality.lint_deliverable(changed, {}, self.CONFIG)
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["category"], "TEST-ADEQUACY")

    def test_config_driven_tokens_only(self):
        # A token NOT in config is not flagged; language-agnostic (no hard-coding).
        changed = {"src/a.js": "console.log('hi');\nprint('py');\n"}
        cfg = {"debug_tokens": ["console.log"], "test_glob": "*.test.js"}
        defects = quality.lint_deliverable(changed, {"x.test.js": "expect(1)"}, cfg)
        # Only console.log flagged; the un-configured 'print' is ignored.
        self.assertEqual(len(defects), 1)
        self.assertIn("console.log", defects[0]["fix"])

    def test_never_emits_high(self):
        changed = {"src/a.py": "# TODO x\n# FIXME y\n"}
        defects = quality.lint_deliverable(changed, {}, self.CONFIG)
        self.assertTrue(defects)
        for d in defects:
            self.assertEqual(d["severity"], "MEDIUM")

    # ---- boundary ----
    def test_empty_inputs(self):
        self.assertEqual(quality.lint_deliverable({}, {}, self.CONFIG), [])

    def test_no_debug_tokens_in_config(self):
        changed = {"src/a.py": "# TODO nothing configured\n"}
        cfg = {"test_glob": "t"}  # no debug_tokens key at all
        defects = quality.lint_deliverable(changed, {"t": "assert"}, cfg)
        self.assertEqual(defects, [])

    def test_test_files_not_scanned_for_tokens(self):
        # A debug token living only in a test file is not flagged (avoids
        # false-positive on legitimate test prints/markers).
        changed = {"src/a.py": "return 1\n"}
        tests = {"tests/test_a.py": "print('debugging')\n# TODO clean up\n"}
        cfg = {"debug_tokens": ["print(", "TODO"], "test_glob": "t"}
        self.assertEqual(quality.lint_deliverable(changed, tests, cfg), [])

    def test_deterministic_ordering(self):
        changed = {"z.py": "TODO\n", "a.py": "TODO\n"}
        defects = quality.lint_deliverable(changed, {"t": "x"}, self.CONFIG)
        locations = [d["location"] for d in defects]
        # sorted by path: a.py before z.py.
        self.assertEqual(locations[:2], ["a.py:1", "z.py:1"])


class TestRoleFileExamplesValidate(unittest.TestCase):
    """C1 (Task-3 review): the critic role files must model the shape the
    Step-3.4 raw validation accepts — a role-file example the validator rejects
    manufactures a RED on every honest run whose critic imitates it. Pin every
    ```json example in the four role files against the REAL schema."""

    def test_every_role_file_json_example_is_schema_clean(self):
        import pathlib
        agents = pathlib.Path(__file__).resolve().parents[1] / "agents"
        seen = 0
        for name in ("correctness-critic.md", "code-quality-critic.md",
                     "security-critic.md", "integration-critic.md"):
            text = (agents / name).read_text(encoding="utf-8")
            for block in text.split("```json")[1:]:
                raw = block.split("```", 1)[0]
                with self.subTest(role=name, example=seen):
                    obj = json.loads(raw)
                    self.assertEqual(quality.enforce_critic_schema(obj), [],
                                     "%s models a shape Step 3.4 rejects" % name)
                seen += 1
        self.assertGreaterEqual(seen, 4, "each role file must carry an example")


class TestReservedDefectIds(unittest.TestCase):
    """H4 (v1.5.2.1): a RAW critic may not claim an id the orchestrator synthesizes.

    Those ids are fenced OUT of the coder re-dispatch, so a critic wearing one
    deletes its own CRITICAL from the refine loop. The seam is a KEYWORD-ONLY
    parameter defaulting to the empty set, because the MERGED object legitimately
    carries floor ids and every pre-existing call site validates the merged shape.
    """

    def _critic(self, defect_id):
        return _well_formed_critic(
            verdict="FAIL", defects=[dict(_defect(), id=defect_id)])

    def test_reserved_ids_is_keyword_only_with_an_empty_default(self):
        """The seam's whole safety argument is 'every existing call site is
        untouched'. Positional would silently re-bind ``critic``'s neighbours;
        a non-empty default would reserve ids for the MERGED object too, which
        legitimately carries them — that is the manufactured-RED direction."""
        import inspect
        sig = inspect.signature(quality.enforce_critic_schema)
        p = sig.parameters["reserved_ids"]
        self.assertIs(p.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(p.default, frozenset())
        self.assertEqual(len(sig.parameters), 2, "no third parameter was added")

    def test_a_reserved_id_is_a_schema_error_naming_the_id(self):
        errs = quality.enforce_critic_schema(
            self._critic("stale-verdict"), reserved_ids=frozenset({"stale-verdict"}))
        self.assertTrue(errs)
        self.assertTrue(any("stale-verdict" in e for e in errs), errs)
        self.assertTrue(any(e.startswith("defects[0].id:") for e in errs), errs)

    def test_only_the_named_ids_are_rejected(self):
        """The honest direction: reserving one id must not reject its neighbours."""
        for honest in ("C1", "Q7", "S12", "runcheck", "docs-naming", "empty-diff",
                       "out-of-scope:\"lib/x.py\"", "stale-verdicts", "tale-verdict"):
            with self.subTest(id=honest):
                self.assertEqual(
                    quality.enforce_critic_schema(
                        self._critic(honest), reserved_ids=frozenset({"stale-verdict"})),
                    [], "reserving one id manufactured a RED on %r" % honest)

    def test_the_default_call_accepts_a_reserved_id(self):
        """``floorsynth.merge_and_validate`` and ``run_negative_gate`` validate the
        MERGED object, which really does carry floor ids — the default must not
        break them."""
        self.assertEqual(quality.enforce_critic_schema(self._critic("stale-verdict")), [])

    def test_reservation_never_raises_on_a_non_string_id(self):
        """S4 never-raise: an unhashable ``id`` must not blow up the membership
        test — a valid-JSON garbage critic has to reach CRITIC_SCHEMA_ERRORS, not
        crash the validate block with a bare TypeError."""
        for bad in ([], {}, {"a": 1}, 7, None, set()):
            with self.subTest(id=repr(bad)):
                errs = quality.enforce_critic_schema(
                    self._critic(bad), reserved_ids=frozenset({"stale-verdict"}))
                self.assertIsInstance(errs, list)

    def test_the_reserved_check_survives_a_malformed_defect_list(self):
        """A non-dict entry must be skipped, not indexed into."""
        critic = _well_formed_critic(verdict="FAIL", defects=["nope", _defect()])
        errs = quality.enforce_critic_schema(
            critic, reserved_ids=frozenset({"stale-verdict"}))
        self.assertTrue(any("defects[0]" in e for e in errs), errs)


class TestCriticLocationErrors(unittest.TestCase):
    """#69 (e1): a critic may only locate a defect in a file this run changed.

    A location must OPEN with the file it concerns: its tokens are judged in order, and the
    first one that names a changed path (after stripping backticks/brackets/punctuation,
    making an absolute path under the review root relative, dropping ``./`` and cutting
    at the first ``:`` or ``#``) accepts it; the first one that is instead path-like
    rejects it as outside the change. ``None`` means the set is unavailable: skipped.
    """

    CHANGED = {"src/paginate.py", "tests/test_paginate.py", "README.md"}

    def _critic(self, *locations):
        return _well_formed_critic(defects=[dict(_defect(severity="LOW"), id="C%d" % i, location=loc)
                                            for i, loc in enumerate(locations, 1)])

    def _errors(self, loc, changed=None, root=None):
        return quality.critic_location_errors(self._critic(loc), self.CHANGED if changed is None else changed,
                                              root)

    def test_a_location_in_a_changed_file_is_accepted(self):
        for loc in ("src/paginate.py:42 (empty `items` list)", "`src/paginate.py:10-20`",
                    "./src/paginate.py", "(src/paginate.py:3), in the loop", "README.md: the usage section",
                    "tests/test_paginate.py:7:3 missing assertion", "src/paginate.py:12 `class Page`, and/or x",
                    "`README.md`:42"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc), [])
        self.assertEqual(self._errors("src/paginate.py:1", {"./src/paginate.py"}), [])

    def test_every_honest_citation_form_reaches_its_file(self):
        """C2: multi-line refs, L-prefixed lines, symbols, pytest node ids, anchors."""
        for loc in ("src/paginate.py:42,57", "src/paginate.py:L42", "src/paginate.py:L42-L57",
                    "src/paginate.py:paginate", "tests/test_paginate.py::TestPage::test_empty",
                    "src/paginate.py#L4", "src/paginate.py#L4-L9:", "src/paginate.py:42."):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc), [])

    def test_an_absolute_path_under_the_review_root_is_made_relative(self):
        root = "/home/u/repo"
        for loc in ("/home/u/repo/src/paginate.py:12", "`/home/u/repo/tests/test_paginate.py::T::t`"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc, root=root), [])
                self.assertEqual(len(self._errors(loc)), 1)   # no root given: not made relative
        self.assertEqual(self._errors("/home/u/repo/src/paginate.py:12", root=root + "/"), [])
        errs = self._errors("/home/u/other/src/paginate.py:12", root=root)
        self.assertEqual(len(errs), 1)
        self.assertIn("/home/u/other/src/paginate.py", errs[0])
        # a sibling directory sharing the root as a string prefix is not under it
        self.assertEqual(len(self._errors("/home/u/repo2/src/paginate.py:1", root=root)), 1)
        # a relative review_root is ignored rather than resolved against the cwd
        self.assertEqual(len(self._errors("/home/u/repo/src/paginate.py:1", root="repo")), 1)

    def test_extension_less_and_unknown_extension_changed_files_are_accepted(self):
        """C1: the extension heuristic never decides for a file the change touched."""
        changed = {"Makefile", "Dockerfile", "go.mod", "Cargo.lock", ".gitignore", "web/index.mjs", "App.vue"}
        for loc in ("Makefile:42", "Makefile", "./Makefile:3", "`Dockerfile`:2", "go.mod:5", "Cargo.lock",
                    ".gitignore:1", "web/index.mjs:9", "App.vue:3", "the Makefile:42 target"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc, changed), [])

    def test_an_extension_less_file_outside_the_change_is_rejected(self):
        errs = self._errors("Makefile:3", {"src/a.py"})
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("no file path", errs[0])

    def test_a_location_outside_the_changed_set_is_rejected_naming_the_path(self):
        errs = quality.critic_location_errors(self._critic("src/paginate.py:1", "src/other.py:9 `def f`"),
                                              self.CHANGED)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("C2", errs[0])
        self.assertIn("'src/other.py'", errs[0])
        for allowed in self.CHANGED:   # the rejection never lists the allowed set
            self.assertNotIn(allowed, errs[0])
        errs = self._errors("tests/test_other.py::TestA::test_b")
        self.assertIn("'tests/test_other.py'", errs[0])

    def test_only_the_first_path_like_token_is_judged(self):
        errs = self._errors("lib/x.py:3 vs src/paginate.py:4")
        self.assertEqual(len(errs), 1)
        self.assertIn("lib/x.py", errs[0])
        self.assertEqual(self._errors("the `paginate()` call in src/paginate.py:4"), [])

    def test_a_basename_is_not_the_changed_path(self):
        errs = self._errors("paginate.py:42")
        self.assertEqual(len(errs), 1)
        self.assertIn("'paginate.py'", errs[0])
        # C2: the error says what is wrong -- not a repo-relative changed path -- and
        # never claims the file went unchanged
        self.assertIn("not the repo-relative path of a file this run changed", errs[0])
        self.assertNotIn("did not change", errs[0])

    def test_a_path_holding_a_space_or_non_ascii_reaches_its_file(self):
        """S1: the location is matched against the changed paths before it is tokenised."""
        changed = {"src/run tool.py", "src/café.py", "docs/a b/c d.md"}
        for loc in ("src/run tool.py:30 unchecked input", "src/run tool.py", "`src/run tool.py`:30",
                    "(src/run tool.py#L3), in main", "src/café.py:1 bad", "./src/café.py",
                    "docs/a b/c d.md: the usage table", "**src/run tool.py:30**"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc, changed), [])
        self.assertEqual(self._errors("/home/u/repo/src/run tool.py:4", changed, root="/home/u/repo"), [])
        # the changed path must END where the location's token does
        for loc in ("src/run tool.pyc:3", "src/run tool.py.bak:1", "src/café.pyx:2"):
            with self.subTest(loc=loc):
                self.assertEqual(len(self._errors(loc, changed)), 1)
        # through the real set: an honoured pre-build list carries the unquoted path
        art = {"baseline": "abc", "paths": ["src/run tool.py", "src/café.py"]}
        real = quality.changed_paths_from(_DIFF, art, "abc")
        self.assertEqual(self._errors("src/run tool.py:30 x", real), [])
        self.assertEqual(self._errors("src/café.py:3", real), [])

    def test_a_git_diff_header_prefix_and_markdown_emphasis_reach_the_file(self):
        """C2: a location quoted from a git diff header, or wrapped in markdown emphasis."""
        for loc in ("b/src/paginate.py:433", "a/src/paginate.py:1 (deleted line)", "(b/README.md):2",
                    "**src/paginate.py:433**", "*src/paginate.py*", "the **b/src/paginate.py:4** call"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc), [])
        # the prefix is dropped only when what remains is a changed path
        errs = self._errors("b/src/other.py:3")
        self.assertEqual(len(errs), 1)
        self.assertIn("'b/src/other.py'", errs[0])
        self.assertEqual(len(self._errors("c/src/paginate.py:3")), 1)
        # a real directory named b/ still matches as itself
        self.assertEqual(self._errors("b/x.py:1", {"b/x.py"}), [])

    def test_a_location_with_no_path_like_token_is_rejected(self):
        for loc in ("verify_cmd (the build)", "the whole design", "", "   ", "line 42"):
            with self.subTest(loc=loc):
                errs = self._errors(loc)
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("C1", errs[0])
                self.assertIn("no file path", errs[0])

    def test_a_call_style_line_and_a_comma_list_reach_the_file(self):
        """#69 de C2: `path(42)` and `a.py,b.py` are honest forms, not files outside the change."""
        for loc in ("src/paginate.py(42)", "`src/paginate.py(42)`", "src/paginate.py(42): off by one",
                    "src/paginate.py,README.md", "src/paginate.py,tests/test_paginate.py:3",
                    "see src/paginate.py(42)", "the pair README.md,src/paginate.py"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc), [])
        # the rejection names the file, never the half-cut token `src/other.py(42`
        errs = self._errors("src/other.py(42)")
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("'src/other.py'", errs[0])
        self.assertNotIn("(42", errs[0])
        # the changed path must still END where the location's token does
        self.assertEqual(len(self._errors("src/paginate.pyc(3)")), 1)

    def test_a_requirements_coverage_defect_opens_with_the_changed_file(self):
        """#69 de C1: a floor-located `success_criteria[i]` defect, confirmed by a critic."""
        for loc in ("src/paginate.py (success_criteria[2] not implemented)",
                    "src/paginate.py: success_criteria[0] has no test",
                    "success_criteria[2] belongs in src/paginate.py"):
            with self.subTest(loc=loc):
                self.assertEqual(self._errors(loc), [])
        for loc in ("success_criteria[2]", "`success_criteria[2]` not implemented"):
            with self.subTest(loc=loc):
                errs = self._errors(loc)
                self.assertEqual(len(errs), 1, errs)
                self.assertIn("names a success criterion, not a file", errs[0])
                self.assertIn("opens with the repo-relative path of the changed file where that "
                              "criterion belongs", errs[0])
                self.assertIn("'src/mod.py (success_criteria[2] not implemented)'", errs[0])
        # the guidance the error gives is the rule the critic packet states up front
        from scripts import review_axis
        self.assertIn("'src/mod.py (success_criteria[2] not implemented)'", review_axis.LOCATION_RULE)

    def test_an_unavailable_changed_path_set_skips_the_check(self):
        self.assertEqual(quality.critic_location_errors(self._critic("nowhere"), None), [])

    def test_an_empty_changed_set_rejects_every_location(self):
        self.assertEqual(len(quality.critic_location_errors(self._critic("src/a.py", "src/b.py"), set())), 2)

    def test_it_never_raises_on_malformed_input(self):
        for critic in (None, [], "x", {"defects": "no"}, {"defects": [None, 3, {"location": 7},
                                                                      {"id": ["x"], "location": None}]}):
            with self.subTest(critic=critic):
                errs = quality.critic_location_errors(critic, self.CHANGED)
                self.assertIsInstance(errs, list)
        errs = quality.critic_location_errors({"defects": [{"id": "C9", "location": 7}]}, self.CHANGED)
        self.assertEqual(len(errs), 1)
        self.assertEqual(quality.critic_location_errors(self._critic("src/x.py"), ["src/x.py", 5, None]), [])
        self.assertEqual(len(self._errors("src/x.py", root=7)), 1)

    def test_a_clean_critic_has_nothing_to_check(self):
        self.assertEqual(quality.critic_location_errors(_well_formed_critic(), set()), [])


_DIFF = ("diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1,2 @@\n-x\n+y\n"
         "++++ b/not/a/header.py\n"
         "diff --git a/old.py b/old.py\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
         "diff --git a/Makefile b/Makefile\nnew file mode 100644\n--- /dev/null\n+++ b/Makefile\n"
         "@@ -0,0 +1 @@\n+all:\n")


class TestChangedPathSet(unittest.TestCase):
    """S2: the allowed set comes from the captured diff the critic saw, plus a STAMPED list."""

    def test_the_diff_headers_name_the_changed_paths(self):
        self.assertEqual(quality.changed_paths_from(_DIFF, None, "abc"), {"src/a.py", "old.py", "Makefile"})

    def test_the_pre_build_list_is_added_only_when_its_stamp_matches(self):
        art = {"baseline": "abc", "paths": ["gen/out.txt", "./tools/x.sh", 7, None]}
        self.assertEqual(quality.changed_paths_from(_DIFF, art, "abc"),
                         {"src/a.py", "old.py", "Makefile", "gen/out.txt", "tools/x.sh"})
        for bad in (dict(art, baseline="other"), {"paths": art["paths"]}, {"baseline": "abc", "paths": "x"},
                    ["gen/out.txt"], "x"):
            with self.subTest(art=bad):
                self.assertEqual(quality.changed_paths_from(_DIFF, bad, "abc"), {"src/a.py", "old.py", "Makefile"})

    def test_the_acceptance_rule_lives_beside_its_producer_in_difftool(self):
        # #69 de Q2: one rule, owned by `difftool.pre_build_paths` beside the producer of
        # the list; quality only imports it and keeps no copy of its own
        from scripts import difftool
        self.assertIs(quality.pre_build_paths, difftool.pre_build_paths)

    def test_no_diff_or_an_empty_set_is_unavailable(self):
        for diff in (None, b"+++ b/x", 7, "", "no headers here\n"):
            with self.subTest(diff=diff):
                self.assertIsNone(quality.changed_paths_from(diff, None, ""))
        self.assertEqual(quality.changed_paths_from("", {"baseline": "", "paths": ["x"]}, ""), {"x"})

    def test_the_hand_reads_the_run_through_ctxstore(self):
        from scripts import ctxstore
        with tempfile.TemporaryDirectory() as td:
            base = os.path.join(td, ".atlas")
            self.assertIsNone(quality.changed_path_set(base, "ag-missing"))
            run = ctxstore.start_run(base, "ag-0123abcd", {"intent": "x", "baseline_sha": "abc"})
            self.assertIsNone(quality.changed_path_set(base, "ag-0123abcd"))   # no diff captured yet
            ctxstore.write_artifact(base, run, "diff.patch", _DIFF)
            self.assertEqual(quality.changed_path_set(base, "ag-0123abcd"), {"src/a.py", "old.py", "Makefile"})
            ctxstore.write_artifact(base, run, "full_paths.json", {"baseline": "abc", "paths": ["gen/o.txt"]})
            self.assertIn("gen/o.txt", quality.changed_path_set(base, "ag-0123abcd"))
            ctxstore.write_artifact(base, run, "full_paths.json", {"baseline": "forged", "paths": ["gen/o.txt"]})
            self.assertNotIn("gen/o.txt", quality.changed_path_set(base, "ag-0123abcd"))
            pathlib.Path(base, run, "full_paths.json").write_text("{")
            self.assertEqual(quality.changed_path_set(base, "ag-0123abcd"), {"src/a.py", "old.py", "Makefile"})


if __name__ == "__main__":
    unittest.main()
