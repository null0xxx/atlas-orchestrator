"""Tests for B3 (#42): Independent Standards and Spec review contexts for critics."""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

from scripts import (activation_contract, ctxstore, dispatchlog, floorsynth, quality, review_axis,
                     rubric, validate)


class TestStandardsContext(unittest.TestCase):
    """Acceptance criterion 3: repo standards discovery + baseline-only recording."""

    def test_repo_with_standards_documents_discovers_and_wraps(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "AGENTS.md").write_text("# Repo Rules\nFollow clean architecture.", encoding="utf-8")
            (root / "CODING_STANDARDS.md").write_text("Use snake_case for functions.", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs" / "standards.md").write_text("All tests must be deterministic.", encoding="utf-8")

            ctx = review_axis.compute_standards_context(root)
            self.assertEqual(ctx["mode"], "repo_plus_baseline")
            self.assertIn("AGENTS.md", ctx["source_paths"])
            self.assertIn("CODING_STANDARDS.md", ctx["source_paths"])
            self.assertIn("docs/standards.md", ctx["source_paths"])
            self.assertGreaterEqual(len(ctx["sources"]), 3)
            # Confirms SAFE-2 untrusted wrapping
            for src in ctx["sources"]:
                self.assertIn("UNTRUSTED", src["content"])

    def test_repo_without_standards_evaluates_baseline_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("print('hello')", encoding="utf-8")

            ctx = review_axis.compute_standards_context(root)
            self.assertEqual(ctx["mode"], "baseline_only")
            self.assertEqual(ctx["sources"], [])
            self.assertEqual(ctx["source_paths"], [])
            self.assertEqual(len(ctx["fowler_baseline"]), 12)

    def test_fowler_smells_match_upstream_skill(self):
        upstream_path = pathlib.Path(__file__).resolve().parents[1] / "references" / "upstream-skills" / "code-review" / "SKILL.md"
        upstream_text = upstream_path.read_text(encoding="utf-8")
        expected_names = [
            "Mysterious Name", "Duplicated Code", "Feature Envy", "Data Clumps",
            "Primitive Obsession", "Repeated Switches", "Shotgun Surgery",
            "Divergent Change", "Speculative Generality", "Message Chains",
            "Middle Man", "Refused Bequest"
        ]
        baseline_names = [s["name"] for s in review_axis.FOWLER_SMELL_BASELINE]
        self.assertEqual(baseline_names, expected_names)
        for name in expected_names:
            self.assertIn(name, upstream_text)

    def test_symlink_or_traversal_escapes_are_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td) / "repo"
            root.mkdir()
            outside = pathlib.Path(td) / "outside.md"
            outside.write_text("secret outside standards", encoding="utf-8")
            (root / "CODING_STANDARDS.md").symlink_to(outside)

            ctx = review_axis.compute_standards_context(root)
            # The symlink pointing outside the repository root must be excluded
            self.assertNotIn("CODING_STANDARDS.md", ctx["source_paths"])

    def test_large_standards_file_is_bounded(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            huge_content = "A" * (100 * 1024)  # 100KB
            (root / "CODING_STANDARDS.md").write_text(huge_content, encoding="utf-8")

            ctx = review_axis.compute_standards_context(root)
            self.assertEqual(ctx["source_paths"], ["CODING_STANDARDS.md"])
            src = ctx["sources"][0]
            # Must be bounded to under 32KB
            self.assertLessEqual(len(src["content"]), 32 * 1024 + 500)


#: An absolute review root for the packet tests that are not about the root (#57).
_ABS_ROOT = os.path.abspath(os.sep + os.path.join("srv", "target"))


class TestPacketIsolation(unittest.TestCase):
    """Acceptance criterion 1: each critic packet contains only its own axis inputs."""

    def setUp(self):
        self.intent_pkt = {
            "intent": "Implement user authentication with JWT tokens",
            "success_criteria": ["JWT tokens validated against public key", "Expired tokens rejected with 401"],
            "originating_issue": "Fixes #123: User login session expiry",
        }
        self.diff = "diff --git a/src/auth.py b/src/auth.py\n+def login(): pass"
        self.spec_ev = {"runcheck": {"ok": True, "test_count": 5}, "reqcoverage": []}
        self.standards_ev = {"lint_defects": []}
        self.correctness_rubric = rubric.lens_section(
            pathlib.Path(__file__).resolve().parents[1].joinpath("references", "rubric.md").read_text("utf-8"),
            "CORRECTNESS"
        )
        self.quality_rubric = rubric.lens_section(
            pathlib.Path(__file__).resolve().parents[1].joinpath("references", "rubric.md").read_text("utf-8"),
            "CODE-QUALITY"
        )

    def test_spec_packet_contains_only_spec_axis_inputs(self):
        pkt = review_axis.build_spec_packet(
            intent_packet=self.intent_pkt,
            diff=self.diff,
            evidence_slice=self.spec_ev,
            rubric_slice=self.correctness_rubric,
            dispatch_id="critic-correctness-pass-0",
            review_root=_ABS_ROOT,
        )
        self.assertEqual(pkt["axis"], "spec")
        self.assertEqual(pkt["dispatch_id"], "critic-correctness-pass-0")
        self.assertEqual(pkt["intent"], self.intent_pkt["intent"])
        self.assertEqual(pkt["success_criteria"], self.intent_pkt["success_criteria"])
        self.assertEqual(pkt["originating_issue"], self.intent_pkt["originating_issue"])
        self.assertEqual(pkt["location_rule"], review_axis.LOCATION_RULE)   # #69 e1

        # Pinned by test: MUST NOT contain any standards docs or Fowler smells
        self.assertNotIn("standards_sources", pkt)
        self.assertNotIn("fowler_baseline", pkt)
        self.assertNotIn("standards_mode", pkt)
        pkt_str = json.dumps(pkt)
        for smell in review_axis.FOWLER_SMELL_BASELINE:
            self.assertNotIn(smell["name"], pkt_str)
        self.assertNotIn("AGENTS.md", pkt_str)
        self.assertNotIn("CODING_STANDARDS.md", pkt_str)

    def test_standards_packet_contains_only_standards_axis_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "AGENTS.md").write_text("# Rules", encoding="utf-8")
            ctx = review_axis.compute_standards_context(root)

        pkt = review_axis.build_standards_packet(
            standards_context=ctx,
            diff=self.diff,
            evidence_slice=self.standards_ev,
            rubric_slice=self.quality_rubric,
            dispatch_id="critic-code-quality-pass-0",
            review_root=_ABS_ROOT,
        )
        self.assertEqual(pkt["axis"], "standards")
        self.assertEqual(pkt["dispatch_id"], "critic-code-quality-pass-0")
        self.assertEqual(pkt["standards_mode"], "repo_plus_baseline")
        self.assertEqual(pkt["location_rule"], review_axis.LOCATION_RULE)   # #69 e1
        self.assertIn("standards_sources", pkt)
        self.assertIn("fowler_baseline", pkt)

        # Pinned by test: MUST NOT contain intent, success_criteria, or originating_issue
        self.assertNotIn("intent", pkt)
        self.assertNotIn("success_criteria", pkt)
        self.assertNotIn("originating_issue", pkt)
        pkt_str = json.dumps(pkt)
        self.assertNotIn(self.intent_pkt["intent"], pkt_str)
        for crit in self.intent_pkt["success_criteria"]:
            self.assertNotIn(crit, pkt_str)
        self.assertNotIn(self.intent_pkt["originating_issue"], pkt_str)


class TestTheModuleReadsInSeamOrder(unittest.TestCase):
    """The section banners of ``scripts/review_axis.py`` are numbered in reading order, and the
    packet helper sits with the builders that call it."""

    SOURCE = pathlib.Path(review_axis.__file__).read_text(encoding="utf-8").splitlines()

    def _line_of(self, prefix):
        hits = [i for i, ln in enumerate(self.SOURCE) if ln.startswith(prefix)]
        self.assertEqual(len(hits), 1, "expected exactly one line starting %r" % (prefix,))
        return hits[0]

    def test_the_seam_banners_are_numbered_in_reading_order(self):
        seams = [(int(m.group(1)), m.group(2))
                 for m in (re.match(r"# -+ Seam (\d+)([a-z]?):", ln) for ln in self.SOURCE) if m]
        self.assertEqual({n for n, _ in seams}, {1, 2, 3, 4})
        self.assertEqual(seams, sorted(set(seams)))     # ascending, and no label used twice
        for number in {n for n, _ in seams}:        # a lettered seam follows its plain one
            self.assertIn((number, ""), seams)

    def test_the_packet_root_helper_sits_with_the_builders_that_call_it(self):
        seam2 = self._line_of("# --------------------------------------------------------------------------- Seam 2:")
        seam3 = self._line_of("# --------------------------------------------------------------------------- Seam 3:")
        helper = self._line_of("def _packet_review_root(")
        builders = [self._line_of("def %s(" % name) for name in
                    ("build_spec_packet", "build_standards_packet", "build_security_packet")]
        self.assertLess(seam2, helper)
        self.assertLess(helper, min(builders))
        self.assertLess(max(builders), seam3)
        # nothing but the helper stands between the Seam 2 banner and its first builder
        between = [ln for ln in self.SOURCE[seam2 + 1:min(builders)] if ln.startswith("def ")]
        self.assertEqual(between, [self.SOURCE[helper]])


class _RunFixture(unittest.TestCase):
    """A started run in a temporary session tree: ``cwd``, its ``.atlas`` ``base``, the
    ``session`` handle (:attr:`SESSION`, overridden per class) and the minted ``run_id``."""

    SESSION = "sess-fixture"

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.cwd = os.path.realpath(self.td.name)
        self.base = os.path.join(self.cwd, ".atlas")
        self.session = self.SESSION
        self.run_id = ctxstore.start_run(self.base, self.session, {"intent": "x"})


class TestTheRunFixtureIsWrittenOnce(unittest.TestCase):
    def test_both_review_root_classes_take_their_fixture_from_the_one_base(self):
        classes = (TestCriticReviewRoot, TestCriticReviewRootCli)
        for cls in classes:
            self.assertTrue(issubclass(cls, _RunFixture))
            self.assertNotIn("setUp", vars(cls))
        sessions = [cls.SESSION for cls in classes]
        self.assertEqual(len(set(sessions + [_RunFixture.SESSION])), 3)


class TestCriticReviewRoot(_RunFixture):
    """#57: every critic packet carries the ABSOLUTE root of the tree the coder wrote to.

    A critic runs in the session cwd, which in an isolated run is the main tree and does not
    hold the change; a packet with no root, or with ``.``, sends its reads there."""

    SESSION = "sess-57"

    def _persist(self, root):
        ctxstore.write_artifact(self.base, self.session, "review_root", root)

    def _packets(self, root):
        return (
            review_axis.build_spec_packet({"intent": "i"}, "DIFF", {}, "LENS1", review_root=root),
            review_axis.build_standards_packet({}, "DIFF", {}, "LENS2", review_root=root),
            review_axis.build_security_packet("DIFF", [], "LENS3", review_root=root),
        )

    def test_an_isolated_run_packet_carries_the_worktree_root_never_dot(self):
        # the form the pre-CODE gate persists: `$RUN_DIR/worktree`, relative to the session cwd
        rel = os.path.join(".atlas", self.run_id, "worktree")
        self._persist(rel + "\n")
        root = review_axis.critic_review_root(self.base, self.session, cwd=self.cwd)
        self.assertEqual(root, os.path.join(self.cwd, ".atlas", self.run_id, "worktree"))
        self.assertTrue(os.path.isabs(root))
        packets = self._packets(root)
        self.assertEqual(len(packets), 3)
        for pkt in packets:
            self.assertEqual(pkt["review_root"], root)
            self.assertNotEqual(pkt["review_root"], ".")
            self.assertNotEqual(pkt["review_root"], self.cwd)   # not the main tree

    def test_the_root_is_read_through_the_run_id_as_well_as_the_session_handle(self):
        self._persist(os.path.join(".atlas", self.run_id, "worktree"))
        self.assertEqual(review_axis.critic_review_root(self.base, self.run_id, cwd=self.cwd),
                         review_axis.critic_review_root(self.base, self.session, cwd=self.cwd))

    def test_an_interactive_run_carries_the_absolute_session_tree(self):
        for persisted in (".", "", "  \n"):
            with self.subTest(persisted=persisted):
                self._persist(persisted)
                root = review_axis.critic_review_root(self.base, self.session, cwd=self.cwd)
                self.assertEqual(root, self.cwd)
                for pkt in self._packets(root):
                    self.assertEqual(pkt["review_root"], self.cwd)

    def test_an_absolute_sandbox_root_is_kept(self):
        sandbox = os.path.join(self.cwd, "sandbox", "fixture")
        self._persist(sandbox)
        self.assertEqual(review_axis.critic_review_root(self.base, self.session, cwd="/elsewhere"),
                         sandbox)

    def test_the_default_anchor_is_the_process_cwd(self):
        self._persist(".")
        self.assertEqual(review_axis.critic_review_root(self.base, self.session),
                         os.path.abspath(os.getcwd()))

    def test_a_run_with_no_persisted_root_is_refused_never_defaulted_to_the_main_tree(self):
        with self.assertRaises(ValueError) as cm:
            review_axis.critic_review_root(self.base, self.session, cwd=self.cwd)
        self.assertIn("review_root", str(cm.exception))

    def test_a_relative_anchor_is_refused(self):
        self._persist(".")
        with self.assertRaises(ValueError):
            review_axis.critic_review_root(self.base, self.session, cwd="relative/dir")

    def test_a_root_holding_a_control_character_is_refused(self):
        # the CLI prints the root as ONE line: an embedded newline would forge a second
        self._persist("worktree\n/somewhere/else")
        with self.assertRaises(ValueError) as cm:
            review_axis.critic_review_root(self.base, self.session, cwd=self.cwd)
        self.assertIn("control character", str(cm.exception))

    def test_a_symlinked_root_artifact_is_refused(self):
        run_dir = pathlib.Path(ctxstore.run_dir(self.base, self.session))
        elsewhere = pathlib.Path(self.cwd) / "elsewhere"
        elsewhere.write_text("/planted/tree\n", encoding="utf-8")
        (run_dir / "review_root").symlink_to(elsewhere)
        with self.assertRaises(ValueError):
            review_axis.critic_review_root(self.base, self.session, cwd=self.cwd)

    def test_a_weave_node_reads_its_own_root_not_the_weave_roots(self):
        node = self.session + "/tasks/n1"
        node_dir = pathlib.Path(ctxstore.run_dir(self.base, node))
        node_dir.mkdir(parents=True)
        self._persist(".")                                           # the weave root's own
        (node_dir / "review_root").write_text(str(node_dir / "worktree"), encoding="utf-8")
        self.assertEqual(review_axis.critic_review_root(self.base, node, cwd=self.cwd),
                         str(node_dir / "worktree"))
        self.assertEqual(review_axis.critic_review_root(self.base, self.session, cwd=self.cwd),
                         self.cwd)

    def test_every_builder_refuses_a_root_that_is_not_absolute(self):
        builders = (
            lambda r: review_axis.build_spec_packet({}, "D", {}, "L", review_root=r),
            lambda r: review_axis.build_standards_packet({}, "D", {}, "L", review_root=r),
            lambda r: review_axis.build_security_packet("D", [], "L", review_root=r),
        )
        for build in builders:
            for bad in (".", "", None, ".atlas/r-1/worktree", "worktree", 7):
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        build(bad)

    def test_every_builder_requires_the_root(self):
        with self.assertRaises(TypeError):
            review_axis.build_spec_packet({}, "D", {}, "L")
        with self.assertRaises(TypeError):
            review_axis.build_standards_packet({}, "D", {}, "L")
        with self.assertRaises(TypeError):
            review_axis.build_security_packet("D", [], "L")

    def test_the_security_packet_holds_only_the_security_lens_inputs(self):
        sast = [{"id": "sast:x", "severity": "HIGH", "location": "src/a.py:3", "fix": "f"}]
        pkt = review_axis.build_security_packet("DIFF", sast, "LENS3", "critic-security-pass-0",
                                                review_root=_ABS_ROOT)
        self.assertEqual(set(pkt), {"dispatch_id", "diff", "rubric", "det_evidence",
                                    "location_rule", "review_root"})
        self.assertEqual(pkt["dispatch_id"], "critic-security-pass-0")
        self.assertEqual(pkt["diff"], "DIFF")
        self.assertEqual(pkt["rubric"], "LENS3")
        self.assertEqual(pkt["det_evidence"], {"sast_defects": sast})
        self.assertEqual(pkt["location_rule"], review_axis.LOCATION_RULE)
        self.assertEqual(pkt["review_root"], _ABS_ROOT)
        # the security critic has no review axis, and reporting one is refused at Step 3.4
        self.assertNotIn("axis", pkt)
        pkt["det_evidence"]["sast_defects"].append("x")
        self.assertEqual(len(sast), 1)            # the caller's list is not aliased

    def test_an_empty_sast_floor_is_stated_as_an_empty_list(self):
        for nothing in ([], None):
            pkt = review_axis.build_security_packet("D", nothing, "L", review_root=_ABS_ROOT)
            self.assertEqual(pkt["det_evidence"], {"sast_defects": []})

    def test_the_root_does_not_widen_either_axis(self):
        spec, std, _sec = self._packets(_ABS_ROOT)
        self.assertEqual(set(spec) - set(std), {"intent", "success_criteria", "originating_issue"})
        self.assertEqual(set(std) - set(spec),
                         {"standards_sources", "standards_mode", "fowler_baseline"})


class TestCriticReviewRootCli(_RunFixture):
    """#57: `python3 -m scripts.review_axis review-root <base> <key>` is the Step-3 call site."""

    SESSION = "sess-57-cli"

    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = review_axis.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_it_prints_the_absolute_root_of_an_isolated_run(self):
        ctxstore.write_artifact(self.base, self.session, "review_root",
                                os.path.join(".atlas", self.run_id, "worktree"))
        old = os.getcwd()
        os.chdir(self.cwd)
        try:
            rc, out, err = self._main("review-root", ".atlas", self.session)
        finally:
            os.chdir(old)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, os.path.join(self.cwd, ".atlas", self.run_id, "worktree") + "\n")

    def test_a_missing_root_exits_2_and_prints_no_path(self):
        rc, out, err = self._main("review-root", self.base, self.session)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("review_root", err)

    def test_bad_usage_and_an_unsafe_key_exit_2(self):
        for argv in ((), ("review-root",), ("review-root", self.base), ("other", self.base, "k"),
                     ("review-root", self.base, "../escape"),
                     ("review-root", self.base, self.session, "extra")):
            with self.subTest(argv=argv):
                rc, out, err = self._main(*argv)
                self.assertEqual((rc, out), (2, ""))
                self.assertTrue(err)

    def test_the_module_runs_as_a_script(self):
        ctxstore.write_artifact(self.base, self.session, "review_root", ".")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PYTHONPATH", "PYTHONSAFEPATH", "PYTHONNOUSERSITE")}
        env["PYTHONPATH"] = str(pathlib.Path(__file__).resolve().parents[1])
        r = subprocess.run([sys.executable, "-m", "scripts.review_axis", "review-root", ".atlas",
                            self.session], cwd=self.cwd, env=env, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, self.cwd + "\n", ""))


class TestEveryCriticIsToldToReadUnderTheRoot(unittest.TestCase):
    """#57: the packet field is inert unless each critic role says what it is for, and each
    host's Step 3 says where it comes from."""

    ROOT = pathlib.Path(__file__).resolve().parents[1]
    ROLE_DIRS = ("agents", "runtimes/codex/roles", "runtimes/opencode/agent",
                 "dist/antigravity/agents")
    ROLES = ("correctness-critic", "code-quality-critic", "security-critic")

    def _has(self, needle, text):
        """assertIn without echoing a whole role file or SKILL into the failure."""
        self.assertTrue(needle in text, "missing: %r" % (needle,))

    def test_each_hosts_three_critic_roles_confine_their_reads_to_review_root(self):
        for d in self.ROLE_DIRS:
            for role in self.ROLES:
                with self.subTest(dir=d, role=role):
                    text = (self.ROOT / d / ("%s.md" % role)).read_text(encoding="utf-8")
                    flat = " ".join(text.split())
                    self._has("## Read only under `review_root`", text)
                    self._has("must be under `review_root`", flat)
                    self._has("open a diff path `<path>` as `<review_root>/<path>`", flat)
                    self._has("Never open a bare relative path", flat)
                    # an isolated worktree lives under .atlas/, which the role otherwise
                    # forbids: the role must say the root is the exception
                    self._has("`review_root` may itself sit under `.atlas/`", flat)
                    # the root says where to READ; a defect location stays repo-relative,
                    # which is what Step 3.4 accepts (quality.critic_location_errors)
                    self._has("never with `review_root`", flat)
                    received = text[text.index("You receive, and may use, **only**:"):
                                    text.index("You do **NOT** receive")]
                    self._has("the **`review_root`**", " ".join(received.split()))

    #: The column the role files fill prose to.
    FILL = 100

    def _role_texts(self):
        for role in self.ROLES:
            yield ("references/host-sources/agents/%s.md.tmpl" % role)
            for d in self.ROLE_DIRS:
                yield "%s/%s.md" % (d, role)

    def test_the_closing_paragraph_is_filled_with_no_stray_short_line(self):
        """A line stops only where the next word would not fit: an edit that splices a
        sentence in and leaves a 30-column line behind is a wrap nobody reflowed."""
        for rel in self._role_texts():
            with self.subTest(file=rel):
                text = (self.ROOT / rel).read_text(encoding="utf-8")
                section = text.split("## Read only under `review_root`", 1)[1].split("\n## ", 1)[0]
                start = section.index("The diff's paths are relative to it")
                para = section[start:].split("\n\n", 1)[0].splitlines()
                self.assertGreater(len(para), 3)
                self.assertTrue(para[-1].endswith("never with `review_root`."))
                for line, nxt in zip(para, para[1:]):
                    self.assertLessEqual(len(line), self.FILL, line)
                    self.assertGreater(len(line) + 1 + len(nxt.split()[0]), self.FILL,
                                       "short line, the next word fits: %r" % (line,))

    def test_the_read_tools_named_are_the_hosts_own(self):
        for d, tools in (("agents", "`Read`, `Grep` or `Glob`"),
                         ("runtimes/opencode/agent", "`read`, `grep` or `glob`"),
                         ("dist/antigravity/agents", "`Read`, `Grep` or `Glob`"),
                         ("runtimes/codex/roles", "`exec_command`, `rg` or `rg --files`")):
            for role in self.ROLES:
                with self.subTest(dir=d, role=role):
                    text = (self.ROOT / d / ("%s.md" % role)).read_text(encoding="utf-8")
                    self._has("Every path you open or search with %s must be under" % tools,
                              " ".join(text.split()))

    def test_the_roles_that_get_no_critic_packet_are_not_told_about_it(self):
        for d in self.ROLE_DIRS:
            for role in ("context-scout", "planner", "integration-critic"):
                with self.subTest(dir=d, role=role):
                    text = (self.ROOT / d / ("%s.md" % role)).read_text(encoding="utf-8")
                    self.assertNotIn("## Read only under `review_root`", text)

    def _skills(self):
        for rel in ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
                    "runtimes/opencode/skill/atlas/SKILL.md"):
            yield rel, (self.ROOT / rel).read_text(encoding="utf-8")
        ag = self.ROOT / "dist" / "antigravity" / "skills" / "atlas"
        yield "antigravity", "\n".join(f.read_text(encoding="utf-8") for f in sorted(ag.rglob("*.md")))

    def test_every_hosts_step_3_puts_the_root_in_all_three_packets(self):
        for rel, text in self._skills():
            with self.subTest(host=rel):
                step3 = text.split("**Step 3 — Dispatch", 1)[1].split("**Step 3.4", 1)[0]
                self._has("-m scripts.review_axis review-root .atlas", step3)
                self._has("**Every packet carries `review_root`**", step3)
                for lens, builder in (
                        ("**correctness (Spec axis)**", "review_axis.build_spec_packet"),
                        ("**code-quality (Standards axis)**", "review_axis.build_standards_packet"),
                        ("**security**: ", "review_axis.build_security_packet")):
                    line = next(ln for ln in step3.splitlines() if lens in ln)
                    self._has("absolute `review_root`}", line)
                    self._has(builder, line)
                flat = " ".join(step3.split())
                self._has("never `.` and never a relative path", flat)
                self._has("Never dispatch a critic with a guessed root", flat)
                # the root is computed before the wave is dispatched
                self.assertLess(step3.index("scripts.review_axis review-root"),
                                step3.index("prompt=<packet ONLY>"))


class TestLocationRule(unittest.TestCase):
    """#69 (e1): the packet states the rule Step 3.4 enforces, in terms the check accepts."""

    def test_the_rule_names_the_repo_relative_changed_path_and_its_own_example_passes(self):
        from scripts import quality
        self.assertIn("repo-relative path", review_axis.LOCATION_RULE)
        # #69 de C1: a requirements-coverage defect has a rule of its own
        self.assertIn("A requirements-coverage or missing-behaviour defect opens with the changed "
                      "file where that criterion belongs", review_axis.LOCATION_RULE)
        critic = {"defects": [{"id": "D1", "location": "src/mod.py:42"}]}
        self.assertEqual(quality.critic_location_errors(critic, {"src/mod.py"}), [])


class TestCriticAxisVerification(unittest.TestCase):
    """Acceptance criterion 2: wrong axis recorded as evidence_mismatch, not marked observed."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run_id = "test-run-b3"

    def tearDown(self):
        self.td.cleanup()

    def test_matching_axis_is_observed(self):
        critic_spec = {
            "axis": "spec",
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic_spec,
            expected_axis="spec",
            dispatch_id="critic-spec-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="correctness-critic"
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "OBSERVED")

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["observed"]), 1)
        self.assertEqual(ledger["observed"][0]["status"], "OBSERVED")
        self.assertEqual(ledger["observed"][0]["axis"], "spec")
        self.assertEqual(ledger["observed"][0]["dispatch_id"], "critic-spec-pass-0")

    def test_matching_axis_is_case_insensitive(self):
        critic = {
            "axis": "Standards",
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic,
            expected_axis="standards",
            dispatch_id="critic-standards-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="code-quality-critic"
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "OBSERVED")

    def test_wrong_axis_is_recorded_as_evidence_mismatch_and_not_observed(self):
        # Correctness critic returns standards axis instead of spec
        critic_wrong = {
            "axis": "standards",
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic_wrong,
            expected_axis="spec",
            dispatch_id="critic-spec-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="correctness-critic"
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "EVIDENCE_MISMATCH")

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["observed"]), 1)
        entry = ledger["observed"][0]
        self.assertEqual(entry["status"], "EVIDENCE_MISMATCH")
        self.assertEqual(entry["expected_axis"], "spec")
        self.assertEqual(entry["reported_axis"], "standards")
        # Ensure not marked OBSERVED
        self.assertNotEqual(entry["status"], "OBSERVED")

    def test_absent_axis_is_recorded_as_axis_absent_and_not_observed(self):
        critic_no_axis = {
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        res = review_axis.verify_critic_axis(
            critic_no_axis,
            expected_axis="spec",
            dispatch_id="critic-spec-pass-0",
            run_id=self.run_id,
            base_dir=self.base,
            role="correctness-critic"
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "AXIS_ABSENT")

        ledger = activation_contract.load_activations(self.base, self.run_id)
        self.assertEqual(len(ledger["observed"]), 1)
        self.assertEqual(ledger["observed"][0]["status"], "AXIS_ABSENT")


_PROVENANCE = pathlib.Path(__file__).resolve().parents[1] / "references" / "upstream-skills" / "provenance.json"


class TestCriticDispatchRecording(unittest.TestCase):
    """#28 gap 1: the root records code-review selected+loaded per axis critic dispatch."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run = "test-run-axis-dispatch"
        prov = json.loads(_PROVENANCE.read_text("utf-8"))
        self.review_files = {f["path"]: f for f in prov["files"] if f["path"].startswith("code-review/")}

    def tearDown(self):
        self.td.cleanup()

    def _ledger(self):
        return activation_contract.load_activations(self.base, self.run)

    def test_axis_dispatch_ids_are_the_ones_the_axis_verifier_keys_on(self):
        self.assertEqual(review_axis.axis_dispatch_id("spec", 0), "critic-spec-pass-0")
        self.assertEqual(review_axis.axis_dispatch_id("standards", 2), "critic-standards-pass-2")
        for bad_axis, bad_pass in (("security", 0), ("spec", -1), ("spec", True), ("spec", "0")):
            with self.subTest(axis=bad_axis, p=bad_pass):
                with self.assertRaises(ValueError):
                    review_axis.axis_dispatch_id(bad_axis, bad_pass)

    def test_each_axis_critic_records_selected_then_loaded_bound_to_its_dispatch(self):
        for role, axis in (("correctness-critic", "spec"), ("code-quality-critic", "standards")):
            rec = review_axis.record_critic_dispatch(self.base, self.run, role, 0, host="claude")
            self.assertEqual(rec["dispatch_id"], f"critic-{axis}-pass-0")
            self.assertEqual(rec["axis_dispatch_id"], f"critic-{axis}-pass-0")
            self.assertEqual(rec["axis"], axis)
        ledger = self._ledger()
        sel = {e["role"]: e for e in ledger["selected"]}
        self.assertEqual(sorted(sel), ["code-quality-critic", "correctness-critic"])
        for role, axis in (("correctness-critic", "spec"), ("code-quality-critic", "standards")):
            e = sel[role]
            self.assertEqual((e["skill"], e["stage"], e["status"]), ("code-review", "VERIFIED", "SELECTED"))
            self.assertEqual(e["dispatch_id"], f"critic-{axis}-pass-0")
            self.assertEqual(e["details"]["axis"], axis)
            self.assertEqual(e["details"]["axis_dispatch_id"], f"critic-{axis}-pass-0")
        loaded = {e["dispatch_id"]: e for e in ledger["loaded"]}
        self.assertEqual(sorted(loaded), ["critic-spec-pass-0", "critic-standards-pass-0"])
        for did, e in loaded.items():
            self.assertEqual((e["skill"], e["status"]), ("code-review", "LOADED"), e.get("reason"))
            got = {f["path"]: (f["sha256"], f["bytes"]) for f in e["files"]}
            self.assertEqual(got, {p: (f["sha256"], f["bytes"]) for p, f in self.review_files.items()})
            self.assertEqual(e["details"]["axis_dispatch_id"], did)
            self.assertEqual(e["details"]["injected"], False)

    def test_a_host_dispatch_id_binds_the_records_and_keeps_the_axis_assignment(self):
        rec = review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 1,
                                                 host="antigravity", host_dispatch_id="6447da33-ab")
        self.assertEqual((rec["dispatch_id"], rec["axis_dispatch_id"]),
                         ("6447da33-ab", "critic-standards-pass-1"))
        ledger = self._ledger()
        for layer in ("selected", "loaded"):
            (e,) = ledger[layer]
            self.assertEqual(e["dispatch_id"], "6447da33-ab")
            self.assertEqual(e["details"]["axis_dispatch_id"], "critic-standards-pass-1")

    def test_an_invalid_dispatch_or_role_is_refused_and_writes_nothing(self):
        for kwargs in ({"role": "correctness-critic", "host_dispatch_id": "pending"},
                       {"role": "correctness-critic", "host_dispatch_id": "two words"},
                       {"role": "correctness-critic", "host_dispatch_id": ""},
                       {"role": "security-critic"},
                       {"role": "elite-coder"}):
            with self.subTest(**kwargs):
                role = kwargs.pop("role")
                with self.assertRaises(ValueError):
                    review_axis.record_critic_dispatch(self.base, self.run, role, 0, host="claude", **kwargs)
        self.assertFalse((pathlib.Path(self.base) / self.run / "activations.json").exists())

    def test_a_corrupt_bundle_records_loaded_missing_and_never_raises(self):
        bad = pathlib.Path(self.base) / "provenance.json"
        bad.write_text("[]", encoding="utf-8")
        rec = review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0,
                                                 host="codex", provenance_path=bad)
        self.assertEqual(rec["loaded_status"], "MISSING")
        (e,) = self._ledger()["loaded"]
        self.assertEqual((e["status"], e["dispatch_id"]), ("MISSING", "critic-spec-pass-0"))

    def test_the_review_skill_text_never_reaches_the_ledger_or_the_return(self):
        rec = review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0, host="claude")
        review = (_PROVENANCE.parent / "code-review" / "SKILL.md").read_text("utf-8")
        marker = next(line for line in review.splitlines() if len(line) > 60)
        blob = json.dumps([rec, self._ledger()], ensure_ascii=False)
        self.assertNotIn(marker, blob)


class TestCriticClaimRecording(unittest.TestCase):
    """#28 gap 1: claimed is the axis the critic itself reported, bound to its dispatch."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = self.td.name
        self.run = "test-run-axis-claim"

    def tearDown(self):
        self.td.cleanup()

    def test_the_claim_is_the_reported_axis_on_the_recorded_dispatch(self):
        review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0,
                                           host="antigravity", host_dispatch_id="conv-1")
        c = review_axis.record_critic_claim(self.base, self.run, "correctness-critic", 0, {"axis": "Spec"})
        self.assertEqual(c["dispatch_id"], "conv-1")
        (e,) = activation_contract.load_activations(self.base, self.run)["claimed"]
        self.assertEqual((e["skill"], e["role"], e["stage"], e["status"], e["axis"]),
                         ("code-review", "correctness-critic", "VERIFIED", "CLAIMED", "spec"))
        self.assertEqual(e["dispatch_id"], "conv-1")
        self.assertEqual(e["details"]["axis_dispatch_id"], "critic-spec-pass-0")
        self.assertEqual(e["details"]["assigned_id"], "critic-spec-pass-0")
        for layer in ("selected", "loaded"):
            (x,) = activation_contract.load_activations(self.base, self.run)[layer]
            self.assertEqual(x["details"]["assigned_id"], "critic-spec-pass-0", layer)

    def test_a_wrong_axis_is_claimed_as_reported_and_never_observed(self):
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude")
        review_axis.record_critic_claim(self.base, self.run, "code-quality-critic", 0, {"axis": "spec"})
        review_axis.verify_critic_axis({"axis": "spec"}, "standards", "critic-standards-pass-0", self.run,
                                       base_dir=self.base, role="code-quality-critic")
        ledger = activation_contract.load_activations(self.base, self.run)
        self.assertEqual(ledger["claimed"][0]["axis"], "spec")
        self.assertEqual(ledger["observed"][0]["status"], "EVIDENCE_MISMATCH")

    def test_no_reported_axis_is_no_claim(self):
        review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0, host="claude")
        for obj in ({}, {"axis": ""}, {"axis": 3}, "not-a-dict"):
            with self.subTest(obj=obj):
                self.assertIsNone(review_axis.record_critic_claim(self.base, self.run, "correctness-critic", 0, obj))
        self.assertEqual(activation_contract.load_activations(self.base, self.run)["claimed"], [])

    def test_a_claim_without_a_recorded_dispatch_is_refused_not_defaulted(self):
        review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0, host="claude")
        # pass 1 was never recorded as dispatched; the standards critic was never recorded at all
        self.assertIsNone(review_axis.record_critic_claim(self.base, self.run, "correctness-critic", 1, {"axis": "spec"}))
        self.assertIsNone(review_axis.record_critic_claim(self.base, self.run, "code-quality-critic", 0,
                                                          {"axis": "standards"}))
        self.assertEqual(activation_contract.load_activations(self.base, self.run)["claimed"], [])


class TestSchemaAndQualityFloor(unittest.TestCase):
    """Acceptance criterion 4: existing schema enforcement and dimension rules pass."""

    def test_critic_with_valid_axis_passes_quality_enforce_schema(self):
        for ax in ("spec", "standards", "Spec", "STANDARDS"):
            critic = {
                "axis": ax,
                "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
                "defects": [],
                "verdict": "OK"
            }
            errs = quality.enforce_critic_schema(critic)
            self.assertEqual(errs, [])

    def test_critic_without_axis_passes_quality_enforce_schema_for_backward_compat(self):
        critic = {
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        errs = quality.enforce_critic_schema(critic)
        self.assertEqual(errs, [])

    def test_critic_with_invalid_axis_is_rejected_by_quality_enforce_schema(self):
        critic = {
            "axis": "security",  # invalid axis
            "dimensions": {d: "yes" for d in rubric.DIMENSIONS},
            "defects": [],
            "verdict": "OK"
        }
        errs = quality.enforce_critic_schema(critic)
        self.assertTrue(any("axis" in e for e in errs))

    def test_activation_entry_schema_accepts_evidence_mismatch_and_axis_absent(self):
        entry_mismatch = {
            "skill": "code-review",
            "dispatch_id": "critic-spec-0",
            "status": "EVIDENCE_MISMATCH",
            "axis": "standards",
            "expected_axis": "spec"
        }
        errs = validate.validate(entry_mismatch, "activation-entry")
        self.assertEqual(errs, [])

        entry_absent = {
            "skill": "code-review",
            "dispatch_id": "critic-spec-0",
            "status": "AXIS_ABSENT",
            "expected_axis": "spec"
        }
        errs = validate.validate(entry_absent, "activation-entry")
        self.assertEqual(errs, [])


class TestGateInvariance(unittest.TestCase):
    """Confirm verification gate outcome is strictly invariant to activation records."""

    def test_verdict_module_does_not_import_review_axis(self):
        import inspect
        from scripts import verdict
        source = inspect.getsource(verdict)
        self.assertNotIn("review_axis", source)
        self.assertNotIn("activations", source)

    def test_gate_evaluates_identically_with_observed_or_mismatch(self):
        from scripts import verdict
        critic_dict = {
            "dimensions": {"CORRECTNESS": 1.0, "CODE-QUALITY": 1.0, "SECURITY": 1.0},
            "defects": [],
        }
        gate_results = {
            "runcheck": {"ok": True, "test_count": 5, "new_tests_collected": True},
            "lint_defects": [],
            "reqcoverage_defects": [],
            "pathcheck_defects": [],
            "docs_clean": True,
            "schema_errors": [],
        }
        result = verdict.gate(critic_dict, gate_results)
        self.assertEqual(result, "OK")



class TestCriticRetryBinding(unittest.TestCase):
    """B10 (#28): a sanctioned critic re-dispatch binds its own rows; the original's stay as they are.

    The retry is bound only when BOTH stores hold it: ``dispatches.json`` first (the
    dispatch record), then its activation rows -- never an activation from an unrecorded
    dispatch. A pass records at most one original and one retry per critic.
    """

    _PACKET = {"intent": "x", "success_criteria": ["y"], "scope_paths": ["a.py"],
               "verify_cmd": "python3 -m unittest", "baseline_sha": "", "invocation_form": "headless"}

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.base = self.td.name
        self.run = "ag-retry01"
        ctxstore.start_run(self.base, self.run, dict(self._PACKET))
        ctxstore.advance(self.base, self.run, "INIT")

    def _ledger(self):
        return activation_contract.load_activations(self.base, self.run)

    def _dispatch(self, role, assigned, host_id=None):
        if host_id is None:
            return dispatchlog.record(self.base, self.run, role, "opus", assigned, "claude",
                                      source="root-assigned", assigned_id=assigned,
                                      tier_source="role-definition", model_id="unavailable",
                                      model_id_reason=dispatchlog.ROOT_MODEL_ID_REASON)
        return dispatchlog.record(self.base, self.run, role, "opus", host_id, "claude", assigned_id=assigned)

    def _original_and_retry(self, role="code-quality-critic", axis="standards", **kw):
        self._dispatch(role, "critic-%s-pass-0" % axis)
        review_axis.record_critic_dispatch(self.base, self.run, role, 0, host="claude")
        self._dispatch(role, "critic-%s-pass-0-retry-1" % axis)
        return review_axis.record_critic_dispatch(self.base, self.run, role, 0, host="claude", retry=True, **kw)

    def test_the_retry_axis_id(self):
        self.assertEqual(review_axis.axis_dispatch_id("standards", 0, retry=True),
                         "critic-standards-pass-0-retry-1")
        self.assertEqual(review_axis.axis_dispatch_id("spec", 2, retry=True), "critic-spec-pass-2-retry-1")

    def test_a_retry_binds_selected_and_loaded_to_the_retry_id(self):
        self._dispatch("code-quality-critic", "critic-standards-pass-0")
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude")
        original = {k: list(v) for k, v in self._ledger().items()}
        self._dispatch("code-quality-critic", "critic-standards-pass-0-retry-1")
        rec = review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude",
                                                 retry=True)
        self.assertEqual((rec["dispatch_id"], rec["axis_dispatch_id"]),
                         ("critic-standards-pass-0-retry-1", "critic-standards-pass-0-retry-1"))
        ledger = self._ledger()
        for layer in ("selected", "loaded"):
            with self.subTest(layer=layer):
                self.assertEqual(ledger[layer][:len(original[layer])], original[layer])  # history kept
                (r,) = ledger[layer][len(original[layer]):]
                self.assertEqual(r["dispatch_id"], "critic-standards-pass-0-retry-1")
                self.assertEqual(r["details"]["assigned_id"], "critic-standards-pass-0-retry-1")
                self.assertEqual(r["details"]["axis_dispatch_id"], "critic-standards-pass-0-retry-1")
        self.assertEqual(review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0),
                         "critic-standards-pass-0-retry-1")

    def test_a_host_id_retry_keeps_the_host_id_and_joins_the_retry_id(self):
        self._dispatch("correctness-critic", "critic-spec-pass-0", host_id="h-1")
        review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0, host="claude",
                                           host_dispatch_id="h-1")
        self._dispatch("correctness-critic", "critic-spec-pass-0-retry-1", host_id="h-2")
        review_axis.record_critic_dispatch(self.base, self.run, "correctness-critic", 0, host="claude",
                                           host_dispatch_id="h-2", retry=True)
        r = self._ledger()["selected"][-1]
        self.assertEqual((r["dispatch_id"], r["details"]["assigned_id"]), ("h-2", "critic-spec-pass-0-retry-1"))

    def test_a_retry_without_an_original_or_a_second_retry_is_refused(self):
        self._dispatch("code-quality-critic", "critic-standards-pass-0")
        with self.assertRaises(ValueError):  # no original activation rows yet
            review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude",
                                               retry=True)
        self.assertEqual(self._ledger()["selected"], [])
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude")
        self._dispatch("code-quality-critic", "critic-standards-pass-0-retry-1")
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude", retry=True)
        before = self._ledger()
        with self.assertRaises(ValueError):
            review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude",
                                               retry=True)
        with self.assertRaises(ValueError):  # the original of pass 1 does not exist
            review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 1, host="claude",
                                               retry=True)
        self.assertEqual(self._ledger(), before)

    def test_a_second_original_for_the_same_pass_is_refused(self):
        # MAJOR-1: a third call framed as the original must not slip past the retry cap
        self._original_and_retry()
        before = self._ledger()
        for host_id in (None, "h-3"):
            with self.subTest(host_id=host_id), self.assertRaises(ValueError):
                review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude",
                                                   host_dispatch_id=host_id)
        self.assertEqual(self._ledger(), before)
        # the next pass is a different id and stays allowed
        rec = review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 1, host="claude")
        self.assertEqual(rec["axis_dispatch_id"], "critic-standards-pass-1")

    def test_retry_rows_need_the_retry_dispatch_record_first(self):
        # MAJOR-2, one way: activation rows for a retry with no dispatches.json record are refused
        self._dispatch("code-quality-critic", "critic-standards-pass-0")
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude")
        before = self._ledger()
        with self.assertRaises(ValueError) as cm:
            review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude",
                                               retry=True)
        self.assertIn("dispatches.json", str(cm.exception))
        self.assertEqual(self._ledger(), before)
        self.assertEqual(review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0),
                         "critic-standards-pass-0")

    def test_the_current_id_is_the_retry_only_when_both_stores_hold_it(self):
        # MAJOR-2, the other way: a retry dispatch record alone (no activation rows) binds nothing
        self._dispatch("code-quality-critic", "critic-standards-pass-0")
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude")
        self._dispatch("code-quality-critic", "critic-standards-pass-0-retry-1")
        self.assertEqual(review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0),
                         "critic-standards-pass-0")
        # and activation rows alone (dispatch record removed behind the writer's back) bind nothing either
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude", retry=True)
        self.assertEqual(review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0),
                         "critic-standards-pass-0-retry-1")
        ctxstore.write_artifact_confined(self.base, self.run, dispatchlog.ARTIFACT,
                                         dispatchlog.load(self.base, self.run)[:1])
        self.assertEqual(review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0),
                         "critic-standards-pass-0")

    def test_the_retried_artifact_is_claimed_and_verified_under_the_retry_id(self):
        self._dispatch("code-quality-critic", "critic-standards-pass-0")
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude")
        self.assertEqual(review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0),
                         "critic-standards-pass-0")
        self._dispatch("code-quality-critic", "critic-standards-pass-0-retry-1")
        review_axis.record_critic_dispatch(self.base, self.run, "code-quality-critic", 0, host="claude", retry=True)
        obj = {"axis": "standards", "pass": 0}
        c = review_axis.record_critic_claim(self.base, self.run, "code-quality-critic", 0, obj)
        self.assertEqual(c["details"]["assigned_id"], "critic-standards-pass-0-retry-1")
        self.assertEqual(c["dispatch_id"], "critic-standards-pass-0-retry-1")
        aid = review_axis.current_axis_dispatch_id(self.base, self.run, "standards", 0)
        res = review_axis.verify_critic_axis(obj, "standards", aid, self.run, base_dir=self.base,
                                             role="code-quality-critic")
        self.assertTrue(res["ok"])
        (ob,) = self._ledger()["observed"]
        self.assertEqual((ob["dispatch_id"], ob["details"]["assigned_id"], ob["status"]),
                         ("critic-standards-pass-0-retry-1", "critic-standards-pass-0-retry-1", "OBSERVED"))

    def test_a_non_axis_critic_is_refused_with_a_value_error(self):
        # security never claims or verifies an axis; a bare KeyError would escape the CLI blocks
        for axis in ("security", "", "Spec"):
            with self.subTest(axis=axis), self.assertRaises(ValueError) as cm:
                review_axis.current_axis_dispatch_id(self.base, self.run, axis, 0)
            self.assertIn("not a review axis", str(cm.exception))

    def test_a_retried_artifact_carries_the_pass_stamp_so_critic_stale_is_unchanged(self):
        # the retry is within pass p, so its artifact is stamped p and is fresh at p; an
        # artifact from an earlier pass is still stale, retry or not
        fresh = {"critic_code_quality.json": {"pass": 1}}
        self.assertEqual(floorsynth.critics_stale_defects(fresh, 1), [])
        self.assertEqual([d["id"] for d in floorsynth.critics_stale_defects(fresh, 2)],
                         ["critic-stale:code-quality"])


class TestSkillsRecordTheRedispatch(unittest.TestCase):
    """Every host's atlas SKILL records the sanctioned critic re-dispatch and verifies under its id."""

    ROOT = pathlib.Path(__file__).resolve().parents[1]

    def _texts(self):
        for rel in ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
                    "runtimes/opencode/skill/atlas/SKILL.md"):
            yield rel, (self.ROOT / rel).read_text(encoding="utf-8")
        ag = self.ROOT / "dist" / "antigravity" / "skills" / "atlas"
        yield "antigravity", "\n".join(f.read_text(encoding="utf-8") for f in sorted(ag.rglob("*.md")))

    def test_every_host_records_the_retry_and_verifies_under_the_current_id(self):
        for rel, text in self._texts():
            with self.subTest(host=rel):
                self.assertIn("--assign --retry", text)
                self.assertIn("critic-<axis>-pass-<n>-retry-1", text)
                # The SKILL names the rule; the Step-3.4 step it runs applies it. (#60: the
                # call sat in a heredoc comment; the step verifies through
                # `record_critic_axis`, whose id IS `current_axis_dispatch_id`.)
                self.assertIn("`review_axis.current_axis_dispatch_id`", text)
                (persist,) = [st for st in _skill_steps(text)
                              if "review_axis.record_critic_axis(" in _step_source(st)]
                self.assertIn("review_axis.current_axis_dispatch_id(", _step_source(persist))
                for where in (text, _step_source(persist)):
                    self.assertNotIn("review_axis.axis_dispatch_id(AXIS, p)", where)
                self.assertIn("security critic has no axis", text)
                self.assertIn("run only the record that is missing", text)
                first = text.index("this `dispatchlog` record comes FIRST")
                self.assertLess(text.index("--assign --retry"), first)
                self.assertLess(first, text.index("third argument\n`retry`", first))
                for trigger in ("`critics_loaded` is not `3/3`", "`schema_errors` is non-empty",
                                "`dimension-dissent:<lens>`", "`critic-stale:<lens>` defect"):
                    i = text.index(trigger)
                    self.assertIn("sanctioned", text[i:i + 300], trigger)


def _skill_steps(text):
    """The ``scripts.atlasrun`` steps a SKILL text runs, in order (#60: every executable
    block of the SKILL is a step of the one driver; the SKILL carries its command line)."""
    from tests.test_atlasrun import step_commands
    return [step for step, _line in step_commands(text)]


def _step_source(step):
    from tests.test_atlasrun import step_source
    return step_source(step)


class TestPersistBlockHasOneLensToken(unittest.TestCase):
    """P1 (B10 diagnosis, candidate 23b4197) and its review follow-up. The Step-3.4 block
    once carried a ``NAME`` literal, an AXIS map keyed on that literal, AND a lens-specific
    scratch path, none bound to each other. Measured: the model replaced the literal
    everywhere (security verified as ``critic-spec-pass-0``, a false ``AXIS_ABSENT``), and the
    reviewer changed only ``NAME`` (the correctness judgment stored as
    ``critic_security.json``). The block now derives the artifact from the path, so the path
    is its one lens token. These tests run the SHIPPED step each host render names at Step
    3.4 -- since #60 a subcommand of ``scripts/atlasrun.py``, so there is no body left for a
    model to edit at all: the lens is one word of the command line."""

    ROOT = pathlib.Path(__file__).resolve().parents[1]
    HOSTS = ("skills/atlas/SKILL.md", "runtimes/codex/skill/atlas/SKILL.md",
             "runtimes/opencode/skill/atlas/SKILL.md", "dist/antigravity/skills/atlas")
    LENSES = (("critic_correctness.json", "correctness", "spec"),
              ("critic_code_quality.json", "code_quality", "standards"),
              ("critic_security.json", "security", None))

    def _block(self, rel):
        """The NAME of the validate-and-persist step this host's SKILL runs (run, not pasted)."""
        path = self.ROOT / rel
        files = sorted(path.rglob("*.md")) if path.is_dir() else [path]
        steps = [st for f in files for st in _skill_steps(f.read_text(encoding="utf-8"))
                 if "enforce_critic_schema" in _step_source(st) and "object_pairs_hook" in _step_source(st)]
        self.assertEqual(len(steps), 1, rel)
        return steps[0]

    def _critic(self, axis):
        obj = {"dimensions": {d: "yes" for d in rubric.DIMENSIONS}, "defects": [], "verdict": "OK"}
        if axis:
            obj["axis"] = axis
        return obj

    def _fixture(self, td):
        root = pathlib.Path(td)
        base = str(root / ".atlas")
        ctxstore.init_run(base, "RUN", {"intent": "t", "success_criteria": ["c"],
                                        "scope_paths": ["src"], "baseline_sha": "",
                                        "verify_cmd": "true"})
        for role in ("correctness-critic", "code-quality-critic"):
            review_axis.record_critic_dispatch(base, "RUN", role, 0, host="claude")
        return root, base

    def _run_block(self, root, body, raw, raw_name):
        src = root / raw_name
        src.write_text(json.dumps(raw), encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=str(self.ROOT), PYTHONSAFEPATH="1")
        return subprocess.run([sys.executable, "-m", "scripts.atlasrun", body, "RUN", str(src)],
                              cwd=root, env=env, capture_output=True, text=True)

    def _critic_files(self, base):
        return sorted(p.name for p in (pathlib.Path(base) / "RUN").glob("critic_*.json"))

    def test_the_scratch_path_alone_selects_each_lens(self):
        # "only the argv path changed": every lens persists as itself and binds its own axis.
        # (The heredoc version also substituted the body the way the model did, to show body
        # edits were inert; the step has no body to edit.)
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                shipped = self._block(rel)
                for name, lens, axis in self.LENSES:
                    proc = self._run_block(root, shipped, self._critic(axis), "atlas-RUN-%s.raw.json" % lens)
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn("PERSISTED " + name, proc.stdout)
                self.assertEqual(self._critic_files(base), sorted(n for n, _, _ in self.LENSES))
                ledger = activation_contract.load_activations(base, "RUN")
                self.assertEqual(sorted((e["dispatch_id"], e["role"], e["status"])
                                        for e in ledger["observed"]),
                                 [("critic-spec-pass-0", "correctness-critic", "OBSERVED"),
                                  ("critic-standards-pass-0", "code-quality-critic", "OBSERVED")])
                self.assertEqual(sorted((e["role"], e["axis"]) for e in ledger["claimed"]),
                                 [("code-quality-critic", "standards"), ("correctness-critic", "spec")])

    def test_a_correctness_path_can_only_persist_as_correctness(self):
        # the reviewer's reproduction: argv left as correctness. There is no NAME literal left
        # to change, so the judgment lands as correctness and nowhere else.
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                body = self._block(rel)
                self.assertNotRegex(_step_source(body), r"critic_\w+\.json")
                self.assertNotIn('NAME = "', _step_source(body))
                proc = self._run_block(root, body, self._critic("spec"), "atlas-RUN-correctness.raw.json")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(self._critic_files(base), ["critic_correctness.json"])

    def test_a_security_path_holding_a_spec_critic_is_refused(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                proc = self._run_block(root, self._block(rel), self._critic("spec"),
                                       "atlas-RUN-security.raw.json")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("CRITIC_LENS_MISMATCH", proc.stdout)
                self.assertNotIn("PERSISTED", proc.stdout)
                self.assertEqual(self._critic_files(base), [])
                ledger = activation_contract.load_activations(base, "RUN")
                self.assertEqual((ledger["claimed"], ledger["observed"]), ([], []))

    def test_a_correctness_path_holding_a_standards_critic_is_refused_and_recorded(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                proc = self._run_block(root, self._block(rel), self._critic("standards"),
                                       "atlas-RUN-correctness.raw.json")
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("CRITIC_LENS_MISMATCH", proc.stdout)
                self.assertEqual(self._critic_files(base), [])
                # B3 criterion 2: the wrong axis is evidence on that dispatch, never OBSERVED
                (ob,) = activation_contract.load_activations(base, "RUN")["observed"]
                self.assertEqual((ob["dispatch_id"], ob["status"]),
                                 ("critic-spec-pass-0", "EVIDENCE_MISMATCH"))

    def _critical(self, axis):
        obj = self._critic(axis)
        obj["defects"] = [{"id": "C1", "category": "CORRECTNESS", "severity": "CRITICAL",
                           "location": "a.py:1", "fix": "f"}]
        obj["verdict"] = "FAIL"
        return obj

    def test_an_axis_less_body_on_an_axis_lens_is_refused(self):
        # the security critic's body (no axis by schema) misrouted to an axis lens
        for rel in self.HOSTS:
            for lens in ("correctness", "code_quality"):
                with self.subTest(host=rel, lens=lens), tempfile.TemporaryDirectory() as td:
                    root, base = self._fixture(td)
                    proc = self._run_block(root, self._block(rel), self._critic(None),
                                           "atlas-RUN-%s.raw.json" % lens)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                    self.assertIn("CRITIC_LENS_MISMATCH", proc.stdout)
                    self.assertIn("misrouted", proc.stdout)
                    self.assertEqual(self._critic_files(base), [])

    def test_swapped_writes_can_never_launder_a_critical(self):
        # the review's reproduction: the correctness body (spec + CRITICAL) on the security
        # path and the security body (no axis, clean) on the correctness path. Both are
        # refused; routed correctly afterwards, the CRITICAL survives as correctness.
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                body = self._block(rel)
                for raw, path in ((self._critical("spec"), "atlas-RUN-security.raw.json"),
                                  (self._critic(None), "atlas-RUN-correctness.raw.json")):
                    proc = self._run_block(root, body, raw, path)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                    self.assertIn("CRITIC_LENS_MISMATCH", proc.stdout)
                self.assertEqual(self._critic_files(base), [])
                for raw, path in ((self._critical("spec"), "atlas-RUN-correctness.raw.json"),
                                  (self._critic(None), "atlas-RUN-security.raw.json")):
                    proc = self._run_block(root, body, raw, path)
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                got = ctxstore.read_artifact(base, "RUN", "critic_correctness.json")
                self.assertEqual((got["verdict"], [d["id"] for d in got["defects"]]), ("FAIL", ["C1"]))

    def test_the_dimension_dissent_repair_re_persists_in_the_same_pass(self):
        # Step 4+5 sanctions a re-dispatch AFTER a PERSISTED artifact, in the same pass,
        # when it reports dimension-dissent:<lens>. The persist block must accept that
        # corrected body (re-check of 939a530: a one-persist-per-pass rule broke this).
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                body = self._block(rel)
                path = "atlas-RUN-code_quality.raw.json"
                dissent = self._critic("standards")
                dissent["dimensions"]["CODE-QUALITY"] = "no"     # objects, files nothing
                proc = self._run_block(root, body, dissent, path)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                loaded = {"critic_code_quality.json":
                          ctxstore.read_artifact(base, "RUN", "critic_code_quality.json")}
                self.assertEqual([d["id"] for d in floorsynth.dimension_dissent_defects(loaded)],
                                 ["dimension-dissent:code-quality"])
                corrected = dict(dissent, verdict="FAIL", defects=[{
                    "id": "Q1", "category": "CODE-QUALITY", "severity": "HIGH",
                    "location": "a.py:1", "fix": "f"}])
                proc = self._run_block(root, body, corrected, path)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("PERSISTED critic_code_quality.json", proc.stdout)
                got = ctxstore.read_artifact(base, "RUN", "critic_code_quality.json")
                self.assertEqual((got["pass"], [d["id"] for d in got["defects"]]), (0, ["Q1"]))
                self.assertEqual(floorsynth.dimension_dissent_defects(
                    {"critic_code_quality.json": got}), [])

    def test_the_single_misroute_is_still_refused_by_the_axis_rule(self):
        # the one-mistake case: the clean security body on the correctness path, after the
        # correctness lens already persisted its CRITICAL in this pass
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                body = self._block(rel)
                path = "atlas-RUN-correctness.raw.json"
                self.assertEqual(self._run_block(root, body, self._critical("spec"), path).returncode, 0)
                proc = self._run_block(root, body, self._critic(None), path)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertIn("CRITIC_LENS_MISMATCH", proc.stdout)
                got = ctxstore.read_artifact(base, "RUN", "critic_correctness.json")
                self.assertEqual((got["verdict"], [d["id"] for d in got["defects"]]), ("FAIL", ["C1"]))

    def test_a_path_with_no_lens_is_refused_unread(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel), tempfile.TemporaryDirectory() as td:
                root, base = self._fixture(td)
                for raw_name in ("critic.raw.json", "atlas-RUN-other.raw.json", "atlas-security.raw.json"):
                    proc = self._run_block(root, self._block(rel), self._critic("spec"), raw_name)
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                    self.assertIn("CRITIC_PATH_INVALID", proc.stdout)
                    self.assertTrue((root / raw_name).exists(), "an unrecognised path is never consumed")
                self.assertEqual(self._critic_files(base), [])

    def test_the_block_derives_the_artifact_and_checks_the_lens(self):
        for rel in self.HOSTS:
            with self.subTest(host=rel):
                body = _step_source(self._block(rel))
                self.assertIn("NAME = review_axis.critic_artifact_from_raw(SRC)", body)
                self.assertIn("review_axis.lens_axis_error(NAME, obj)", body)
                self.assertIn("review_axis.record_critic_axis(", body)
                self.assertNotIn("AXIS_ROLE", body)
                lens_check = body.index("if lens_error:")
                self.assertLess(lens_check, body.index("ctxstore.write_artifact("))


class TestLensAxisSafeguard(unittest.TestCase):
    """P1's second safeguard: the axis comes from a fixed code constant, and a role or artifact
    that disagrees with the axis's role is refused with nothing written."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = str(pathlib.Path(self.td.name) / ".atlas")
        self.run = "test-run-lens-axis"
        for role in ("correctness-critic", "code-quality-critic"):
            review_axis.record_critic_dispatch(self.base, self.run, role, 0, host="claude")

    def tearDown(self):
        self.td.cleanup()

    def _ledger(self):
        return activation_contract.load_activations(self.base, self.run)

    def test_lens_axis_is_a_fixed_code_mapping(self):
        self.assertEqual(review_axis.LENS_AXIS, {"critic_correctness.json": "spec",
                                                 "critic_code_quality.json": "standards",
                                                 "critic_security.json": None})

    def test_record_critic_axis_binds_each_artifact_to_its_own_axis(self):
        res = review_axis.record_critic_axis(self.base, self.run, "critic_code_quality.json", 0,
                                             {"axis": "standards"})
        self.assertEqual(res["status"], "OBSERVED")
        (ob,) = self._ledger()["observed"]
        self.assertEqual((ob["dispatch_id"], ob["role"]),
                         ("critic-standards-pass-0", "code-quality-critic"))
        (cl,) = self._ledger()["claimed"]
        self.assertEqual((cl["role"], cl["axis"]), ("code-quality-critic", "standards"))

    def test_the_security_artifact_records_nothing(self):
        self.assertIsNone(review_axis.record_critic_axis(self.base, self.run, "critic_security.json",
                                                         0, {}))
        ledger = self._ledger()
        self.assertEqual((ledger["claimed"], ledger["observed"]), ([], []))

    def test_a_security_object_reporting_an_axis_is_refused_with_nothing_written(self):
        before = self._ledger()
        for axis in ("spec", "standards", "Spec"):
            with self.subTest(axis=axis), self.assertRaises(ValueError):
                review_axis.record_critic_axis(self.base, self.run, "critic_security.json", 0,
                                               {"axis": axis})
        self.assertEqual(self._ledger(), before)

    def test_the_artifact_comes_from_the_scratch_paths_lens(self):
        for path, artifact in (("/tmp/atlas-r-1-correctness.raw.json", "critic_correctness.json"),
                               ("/tmp/atlas-r-1-code_quality.raw.json", "critic_code_quality.json"),
                               ("atlas-RUN-security.raw.json", "critic_security.json"),
                               (pathlib.Path("/x/atlas-r-security-correctness.raw.json"),
                                "critic_correctness.json")):
            with self.subTest(path=path):
                self.assertEqual(review_axis.critic_artifact_from_raw(path), artifact)

    def test_a_scratch_path_naming_no_lens_is_refused_never_defaulted(self):
        for path in ("critic.raw.json", "/tmp/atlas-r-other.raw.json", "atlas-security.raw.json",
                     "/tmp/atlas-r-correctness.json", "/tmp/x-r-correctness.raw.json", ""):
            with self.subTest(path=path), self.assertRaises(ValueError):
                review_axis.critic_artifact_from_raw(path)

    def test_lens_axis_error_names_only_a_disagreeing_self_reported_axis(self):
        ok = (("critic_correctness.json", {"axis": "Spec"}),
              ("critic_code_quality.json", {"axis": "standards"}), ("critic_security.json", {}),
              ("critic_security.json", {"axis": None}))
        for artifact, obj in ok:
            with self.subTest(artifact=artifact, obj=obj):
                self.assertIsNone(review_axis.lens_axis_error(artifact, obj))
        bad = (("critic_correctness.json", {"axis": "standards"}),
               ("critic_code_quality.json", {"axis": "spec"}),
               ("critic_security.json", {"axis": "spec"}), ("critic_x.json", {}),
               # no axis is valid ONLY on the security lens (review follow-up)
               ("critic_correctness.json", {}), ("critic_code_quality.json", {"axis": None}),
               ("critic_correctness.json", "not-a-dict"))
        for artifact, obj in bad:
            with self.subTest(artifact=artifact, obj=obj):
                self.assertIsInstance(review_axis.lens_axis_error(artifact, obj), str)

    def test_a_lens_mismatch_blames_the_routing_not_the_lens_critic(self):
        msg = review_axis.lens_axis_error("critic_correctness.json", {})
        for phrase in ("no axis", "axis 'spec'", "ANOTHER lens's critic", "misrouted",
                       "not at fault"):
            self.assertIn(phrase, msg)

    def test_an_unknown_artifact_is_refused_with_nothing_written(self):
        before = self._ledger()
        with self.assertRaises(ValueError):
            review_axis.record_critic_axis(self.base, self.run, "critic_other.json", 0, {"axis": "spec"})
        self.assertEqual(self._ledger(), before)

    def test_verify_refuses_a_role_that_disagrees_with_the_axis(self):
        before = self._ledger()
        with self.assertRaises(ValueError) as cm:
            review_axis.verify_critic_axis({}, "spec", "critic-spec-pass-0", self.run,
                                           base_dir=self.base, role="security-critic")
        self.assertIn("security-critic", str(cm.exception))
        self.assertEqual(self._ledger(), before)

    def test_verify_refuses_an_artifact_that_disagrees_with_the_axis(self):
        before = self._ledger()
        for artifact in ("critic_security.json", "critic_code_quality.json", "critic_x.json"):
            with self.subTest(artifact=artifact), self.assertRaises(ValueError):
                review_axis.verify_critic_axis({}, "spec", "critic-spec-pass-0", self.run,
                                               base_dir=self.base, role="correctness-critic",
                                               artifact=artifact)
        self.assertEqual(self._ledger(), before)

    def test_verify_refuses_an_unknown_axis(self):
        with self.assertRaises(ValueError):
            review_axis.verify_critic_axis({}, "security", "critic-security-pass-0", self.run,
                                           base_dir=self.base)
        self.assertEqual(self._ledger()["observed"], [])

    def test_verify_still_records_when_role_and_artifact_agree(self):
        res = review_axis.verify_critic_axis({"axis": "spec"}, "spec", "critic-spec-pass-0", self.run,
                                             base_dir=self.base, role="correctness-critic",
                                             artifact="critic_correctness.json")
        self.assertTrue(res["ok"])


class TestEveryAxisRoleMandatesItsAxis(unittest.TestCase):
    """The no-axis refusal is honest only if every host's axis role REQUIRES its axis and the
    security role reports none: otherwise it would manufacture a RED on an obedient critic."""

    ROOT = pathlib.Path(__file__).resolve().parents[1]
    DIRS = ("agents", "runtimes/codex/roles", "runtimes/opencode/agent", "dist/antigravity/agents")

    def test_each_hosts_role_files_name_the_lens_axis(self):
        for d in self.DIRS:
            for role, axis in (("correctness-critic", "spec"), ("code-quality-critic", "standards")):
                with self.subTest(dir=d, role=role):
                    text = (self.ROOT / d / ("%s.md" % role)).read_text(encoding="utf-8")
                    self.assertIn('including `"axis": "%s"`' % axis, text)
            with self.subTest(dir=d, role="security-critic"):
                text = (self.ROOT / d / "security-critic.md").read_text(encoding="utf-8")
                self.assertNotRegex(text, r'"axis":\s*"')


if __name__ == "__main__":
    unittest.main()
