"""VERIFIED is recorded by the Step 4+5 step itself, on every host (B10).

THE DEFECT (measured twice on OpenCode 2.2.5 / candidate 86fa525). Recording VERIFIED
was a separate prose step after Step 4+5. The root ran Step 4+5, then REFINE?, then
``advance(REFINE)`` -- never the VERIFIED step -- so the ledger read ``CODED -> REFINE``
with no pass-0 VERIFIED; on later passes it ran REFINE? before the VERIFIED step. The
floor turned the run UNVERIFIED (no false green), but the ledger was illegal.

THE CONTRACT pinned here, by EXECUTING the step each host's SKILL names at Step 4+5 and
at the REFINE record (since #60 the two heredocs are the ``gate`` and ``refine-record``
steps of ``scripts/atlasrun.py``; the SKILL carries the one-line command):

* the Step 4+5 block alone records VERIFIED with the verdict it just computed, and the
  identity-free checkpoint only when that verdict is OK;
* re-running Step 4+5 in the same pass (a sanctioned critic re-dispatch) adds no second
  VERIFIED line -- the raw ledger stays legal under ``fsm.legal_transition``;
* the REFINE block refuses, writing nothing, unless the last recorded stage is VERIFIED;
* the measured OpenCode order ends in a legal ledger whose folds are silent.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

from scripts import atlasrun, ctxstore, floorsynth, fsm, rubric
from tests.test_atlasrun import step_commands, step_source

_ROOT = pathlib.Path(__file__).resolve().parents[1]

#: Every rendered single-change atlas skill, by host. Antigravity splits the skill into
#: reference files, so its text is their concatenation in name order.
_HOSTS = {
    "claude": [_ROOT / "skills" / "atlas" / "SKILL.md"],
    "codex": [_ROOT / "runtimes" / "codex" / "skill" / "atlas" / "SKILL.md"],
    "opencode": [_ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md"],
    "antigravity": sorted((_ROOT / "dist" / "antigravity" / "skills" / "atlas").rglob("*.md")),
}


def _text(host: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in _HOSTS[host])


def step45_step(text: str) -> str:
    """The step the host's SKILL runs at Step 4+5 (the first command after its heading)."""
    steps = [s for s, _line in step_commands(text[text.index("**Step 4 + 5"):])]
    if not steps:
        raise AssertionError("no Step 4+5 command found")
    return steps[0]


def refine_step(text: str) -> str:
    """The step the host's SKILL runs to record a refine pass: the one command in the
    REFINE? section whose step carries the REFINE checkpoint."""
    section = text[text.index("### REFINE?"):text.index("### Checkpoints & rollback")]
    steps = [s for s, _line in step_commands(section)
             if "# ATLAS-CHECKPOINT-CARRIER: REFINE" in step_source(s)]
    if len(steps) != 1:
        raise AssertionError("REFINE-recording command not found: %r" % steps)
    return steps[0]


def _git(cwd, *argv):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@l",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@l")
    return subprocess.run(["git", *argv], cwd=cwd, env=env, capture_output=True,
                          text=True, check=True).stdout


class _Run(unittest.TestCase):
    """A git target with a run at CODED and a full, honest Step-3 evidence set."""

    HOST = "claude"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = pathlib.Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        (self.repo / "calc.py").write_text("v0\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "base")
        (self.repo / ".git" / "info" / "exclude").write_text(".atlas/\n")
        self.baseline = _git(self.repo, "rev-parse", "HEAD").strip()
        self.base = str(self.repo / ".atlas")
        ctxstore.start_run(self.base, "sess", {
            "intent": "i", "success_criteria": ["c"], "scope_paths": ["calc.py"],
            "verify_cmd": "true", "baseline_sha": self.baseline})
        ctxstore.write_artifact(self.base, "sess", "review_root", ".")
        for stage in ("TRIAGED", "GROUNDED", "CODED"):
            ctxstore.advance(self.base, "sess", stage)
        self.code("v1\n")

    # ---- the root's work, exactly as each step leaves it on disk
    def code(self, content: str) -> None:
        (self.repo / "calc.py").write_text(content)
        p = ctxstore.get_refine_passes(self.base, "sess")
        ctxstore.write_artifact(self.base, "sess", "diff.patch",
                                "diff --git a/calc.py b/calc.py\n+%s" % content)
        ctxstore.write_artifact(self.base, "sess", "det_evidence.json", {
            "runcheck": {"ok": True, "test_count": 1, "new_tests_collected": True},
            "lint_defects": [], "reqcoverage_defects": [], "pathcheck_defects": [],
            "docs_clean": True, "verify_cmd": "true"})
        ctxstore.write_artifact(self.base, "sess", "full_paths.json",
                                {"paths": ["calc.py"], "baseline": self.baseline})
        self.critics(green=True, p=p)

    def critics(self, green: bool, p=None) -> None:
        p = ctxstore.get_refine_passes(self.base, "sess") if p is None else p
        for name, dim in floorsynth.CRITIC_ARTIFACTS:
            defects = [] if green or name != "critic_correctness.json" else [
                {"id": "c1", "category": "CORRECTNESS", "severity": "HIGH",
                 "location": "calc.py", "fix": "fix it"}]
            ctxstore.write_artifact(self.base, "sess", name, {
                "dimensions": {d: ("no" if defects and d == dim else "yes")
                               for d in rubric.DIMENSIONS},
                "defects": defects, "verdict": "FAIL" if defects else "PASS", "pass": p})

    def run_block(self, step: str) -> subprocess.CompletedProcess:
        self.assertIn(step, atlasrun.STEPS)
        env = dict(getattr(self, "block_env", None) or os.environ,
                   PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(_ROOT))
        return subprocess.run([sys.executable, "-m", "scripts.atlasrun", step, "sess"],
                              cwd=self.repo, env=env, capture_output=True, text=True)

    def step45(self) -> subprocess.CompletedProcess:
        r = self.run_block(step45_step(_text(self.HOST)))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def refine(self) -> subprocess.CompletedProcess:
        return self.run_block(refine_step(_text(self.HOST)))

    # ---- reading the ledger
    def records(self) -> list[dict]:
        p = pathlib.Path(ctxstore.run_dir(self.base, "sess"), "log.jsonl")
        return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]

    def stages(self) -> list[str]:
        return [r["stage"] for r in self.records()]

    def assert_legal(self) -> None:
        s = self.stages()
        bad = ["%s->%s" % (a, b) for a, b in zip(s, s[1:]) if not fsm.legal_transition(a, b)]
        self.assertEqual(bad, [], "illegal raw ledger %s" % s)

    def state(self) -> dict:
        return ctxstore.get_state(self.base, "sess")

    def bytes_of_run(self) -> dict:
        d = pathlib.Path(ctxstore.run_dir(self.base, "sess"))
        return {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}


class _PerHost:
    """Mixed into one TestCase per host below."""

    def test_step45_alone_records_a_green_verified_with_a_checkpoint(self) -> None:
        """Killed by: Step 4+5 that does not advance VERIFIED (the measured defect)."""
        r = self.step45()
        self.assertEqual(self.stages()[-1], "VERIFIED")
        self.assertEqual(self.records()[-1]["verdict"], "OK")
        sha = self.state()["checkpoints"]["VERIFIED"]
        self.assertEqual(_git(self.repo, "cat-file", "-t", sha).strip(), "commit")
        self.assertIn('"provisional_status": "OK"', r.stdout)
        self.assert_legal()

    def test_step45_alone_records_a_red_verified_without_a_checkpoint(self) -> None:
        """Killed by: a checkpoint taken on a red gate."""
        self.critics(green=False)
        self.step45()
        self.assertEqual(self.stages()[-1], "VERIFIED")
        self.assertEqual(self.records()[-1]["verdict"], "UNVERIFIED")
        self.assertNotIn("checkpoints", self.state())

    def test_rerunning_step45_in_the_same_pass_adds_no_ledger_line(self) -> None:
        """A sanctioned critic re-dispatch re-runs Step 4+5: one VERIFIED line per pass,
        the later run's checkpoint kept. Killed by: appending a second VERIFIED (an
        illegal VERIFIED -> VERIFIED self-loop in the raw ledger)."""
        self.critics(green=False)
        self.step45()
        self.critics(green=True)            # the re-dispatched critic came back clean
        self.step45()
        self.assertEqual(self.stages().count("VERIFIED"), 1)
        self.assert_legal()
        self.assertIn("VERIFIED", self.state().get("checkpoints") or {})

    def test_a_hidden_pass_is_visible_and_never_green(self) -> None:
        """The reviewer's shape: red pass 0, the root skips REFINE and CODED, re-runs the
        coder and the gate. Killed by: absorbing a new diff as a same-pass repeat (the
        ledger would stay legal and the run would print green with no pass counted)."""
        from scripts import verdict
        self.critics(green=False)
        self.step45()
        self.code("v2\n")                  # a new tree, fresh evidence, green critics
        self.step45()
        self.assertEqual(self.stages().count("VERIFIED"), 2)
        recs = self.records()
        self.assertTrue(floorsynth.stale_verdict_defects(recs))
        self.assertEqual(ctxstore.get_refine_passes(self.base, "sess"), 0)

    def test_a_green_then_red_rerun_drops_the_checkpoint_and_ends_unverified(self) -> None:
        """Killed by: a red same-pass repeat that keeps the green checkpoint."""
        from scripts import verdict
        self.step45()
        self.assertIn("VERIFIED", self.state()["checkpoints"])
        self.critics(green=False)          # a re-dispatched critic found a defect
        self.step45()
        self.assertEqual(self.stages().count("VERIFIED"), 1)
        self.assertNotIn("VERIFIED", self.state().get("checkpoints") or {})
        merged = ctxstore.read_artifact(self.base, "sess", "merged_critic.json")
        self.assertEqual(verdict.final_status(merged, False), "UNVERIFIED")
        rep = [json.loads(x) for x in pathlib.Path(ctxstore.run_dir(self.base, "sess"),
                                                   "hooks.jsonl").read_text().splitlines()]
        self.assertEqual([e["payload"].get("verdict") for e in rep if e["kind"] == "stage_repeat"],
                         ["UNVERIFIED"])

    def test_no_ref_possible_still_records_a_green_verified(self) -> None:
        """A review_root git cannot snapshot: VERIFIED is recorded OK, with no checkpoint.
        Killed by: making the advance depend on the checkpoint (the f89a1aa shape)."""
        ctxstore.write_artifact(self.base, "sess", "review_root",
                                str(pathlib.Path(self._tmp.name) / "gone"))
        self.step45()
        self.assertEqual(self.records()[-1]["stage"], "VERIFIED")
        self.assertEqual(self.records()[-1]["verdict"], "OK")
        self.assertNotIn("checkpoints", self.state())

    def test_refine_right_after_coded_is_refused_and_writes_nothing(self) -> None:
        """Killed by: a REFINE block that records REFINE without a VERIFIED before it."""
        before = self.bytes_of_run()
        r = self.refine()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("REFINE_REFUSED", r.stdout + r.stderr)
        self.assertEqual(self.bytes_of_run(), before)
        self.assertEqual(self.stages()[-1], "CODED")

    def test_the_measured_opencode_order_yields_a_legal_ledger(self) -> None:
        """CODED -> Step 4+5 -> REFINE? -> REFINE, then pass 1 green: the ledger the
        OpenCode root produced is now legal and every fold is silent."""
        self.critics(green=False)
        self.step45()                                   # Step 4+5 (pass 0, red)
        merged = ctxstore.read_artifact(self.base, "sess", "merged_critic.json")
        self.assertTrue(floorsynth.refine_required(merged, 0))   # REFINE? -> True
        r = self.refine()
        self.assertEqual(r.returncode, 0, r.stderr)
        ctxstore.advance(self.base, "sess", "CODED")    # the re-dispatch re-enters CODED
        self.code("v2\n")
        self.step45()                                   # pass 1, green
        self.assertEqual(self.stages(), ["INIT", "INTENT_CAPTURED", "TRIAGED", "GROUNDED",
                                         "CODED", "VERIFIED", "REFINE", "CODED", "VERIFIED"])
        self.assert_legal()
        recs = self.records()
        self.assertEqual(floorsynth.stale_verdict_defects(recs), [])
        merged = ctxstore.read_artifact(self.base, "sess", "merged_critic.json")
        self.assertEqual(floorsynth.refine_skipped_defects(merged, recs), [])
        self.assertEqual(set(self.state()["checkpoints"]), {"CODED", "VERIFIED"})

    def test_refine_before_step45_on_a_later_pass_is_refused(self) -> None:
        """The second measured order: on pass 1 the root ran REFINE? before recording
        VERIFIED. Killed by: a guard that only looks at pass 0."""
        self.critics(green=False)
        self.step45()
        self.assertEqual(self.refine().returncode, 0)
        ctxstore.advance(self.base, "sess", "CODED")
        self.code("v2\n")
        self.critics(green=False)
        r = self.refine()                               # REFINE before Step 4+5
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.stages()[-1], "CODED")
        self.step45()
        self.assertEqual(self.refine().returncode, 0, "the guard must let a real REFINE through")
        self.assert_legal()


class TestClaude(_PerHost, _Run):
    HOST = "claude"


class TestCodex(_PerHost, _Run):
    HOST = "codex"


class TestOpencode(_PerHost, _Run):
    HOST = "opencode"


class TestAntigravity(_PerHost, _Run):
    HOST = "antigravity"


class TestStep45WithoutAGitIdentity(_Run):
    """The measured f89a1aa condition still holds after the move: Step 4+5 records a
    green VERIFIED with a checkpoint on a host with no git identity.
    Killed by: an identity-needing checkpoint in the Step 4+5 tail."""

    def test_green_verified_with_a_checkpoint_and_no_identity(self) -> None:
        from tests.test_checkpoint import _no_identity_env
        home = pathlib.Path(self._tmp.name) / "home"
        home.mkdir()
        self.block_env = _no_identity_env(home)
        fail = subprocess.run(["git", "commit", "--allow-empty", "-qm", "x"], cwd=self.repo,
                              env=self.block_env, capture_output=True, text=True)
        self.assertNotEqual(fail.returncode, 0, "the fixture must have no git identity")
        self.step45()
        self.assertEqual(self.records()[-1], dict(self.records()[-1], stage="VERIFIED",
                                                  verdict="OK"))
        sha = self.state()["checkpoints"]["VERIFIED"]
        self.assertEqual(_git(self.repo, "cat-file", "-t", sha).strip(), "commit")


class TestCommittedResumeText(unittest.TestCase):
    """Since Step 4+5 records VERIFIED, a crash between a red Step 4+5 and its sanctioned
    re-dispatch resumes AFTER VERIFIED. The resume skill must send the root back to that
    remediation before REFINE?. Killed by: dropping the instruction from any render."""

    RESUMES = [_ROOT / "references" / "host-sources" / "skills" / "atlas-resume.md.tmpl",
               _ROOT / "skills" / "atlas-resume" / "SKILL.md",
               _ROOT / "runtimes" / "codex" / "skill" / "atlas-resume" / "SKILL.md",
               _ROOT / "runtimes" / "opencode" / "skill" / "atlas-resume" / "SKILL.md"]

    def test_every_resume_render_sends_orchestrator_defects_back_to_step45(self) -> None:
        dist = sorted((_ROOT / "dist" / "antigravity" / "skills" / "atlas-resume").rglob("*.md"))
        texts = {str(p.relative_to(_ROOT)): p.read_text(encoding="utf-8") for p in self.RESUMES}
        texts["dist/antigravity/skills/atlas-resume"] = "\n".join(
            p.read_text(encoding="utf-8") for p in dist)
        for name, text in texts.items():
            with self.subTest(render=name):
                flat = " ".join(re.sub(r"\n\s*>", "\n", text).split())   # blockquote-aware
                self.assertIn("floorsynth.ORCHESTRATOR_DEFECT_IDS", flat)
                self.assertIn("re-run the Step 4+5 remediation", flat)
                self.assertIn("before REFINE?", flat)
                # "last recorded" means the LOG; a log/state disagreement is named.
                self.assertIn("last record in `.atlas/<run_id>/log.jsonl`", flat)
                self.assertIn("log and state disagree", flat)
                # evidence-incomplete has no critic to re-dispatch, and the one sanctioned
                # retry may already be spent.
                self.assertIn("`evidence-incomplete` has no critic to re-dispatch", flat)
                self.assertIn("retry was already spent", flat)


class TestCommittedSkillShape(unittest.TestCase):
    def test_no_separate_verified_step_remains(self) -> None:
        """VERIFIED is advanced by exactly one step, it is the Step 4+5 one, and every
        host runs it exactly once.
        Killed by: a second, separate VERIFIED-recording step (the skippable shape)."""
        carriers = [name for name in atlasrun.STEPS if re.search(
            r'ctxstore\.advance\([^)]*"VERIFIED"', step_source(name))]
        self.assertEqual(carriers, ["gate"])
        self.assertIn("merge_and_validate(", step_source("gate"))
        for host in _HOSTS:
            with self.subTest(host=host):
                text = _text(host)
                self.assertEqual(step45_step(text), "gate")
                self.assertEqual([s for s, _line in step_commands(text)].count("gate"), 1)
                self.assertEqual(re.findall(r"<<'PY'\n", text), [])


if __name__ == "__main__":
    unittest.main()
