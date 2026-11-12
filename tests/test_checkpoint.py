"""Unit tests for scripts.checkpoint — identity-free green-stage checkpoint refs (B10).

Measured on candidate f89a1aa (B10 Codex happy): the SKILL told the root to "create
the ref first — `git commit --no-verify`"; the guest had no git identity, git exited
128, the heredoc raised BEFORE `ctxstore.advance(..., "VERIFIED")`, and an all-green
run ended UNVERIFIED. A checkpoint is rollback support only: it must never need an
identity, never touch the user's tree, and never block recording the stage.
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
from unittest import mock

from scripts import checkpoint, ctxstore, floorsynth

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_PACKET = {"intent": "add subtract", "success_criteria": ["subtract(5, 3) == 2"],
           "scope_paths": ["calc.py"], "verify_cmd": "python3 -m unittest -q"}


def _no_identity_env(home: pathlib.Path) -> dict:
    """An environment with NO git identity: an isolated HOME and global config that
    forbids guessing one, no system config, and no identity variables."""
    cfg = home / "gitconfig"
    cfg.write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GIT_", "EMAIL"))}
    env.update(HOME=str(home), GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1",
               XDG_CONFIG_HOME=str(home / "xdg"))
    return env


def _git(cwd, *argv, env=None, check=True):
    return subprocess.run(["git", *argv], cwd=cwd, env=env, capture_output=True,
                          text=True, check=check)


class _Repo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = pathlib.Path(self._tmp.name) / "home"
        self.home.mkdir()
        self.env = _no_identity_env(self.home)
        self.repo = pathlib.Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        env = dict(self.env, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@l",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@l")
        _git(self.repo, "init", "-q", env=env)
        (self.repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        _git(self.repo, "add", "calc.py", env=env)
        _git(self.repo, "commit", "-qm", "base", env=env)
        patcher = mock.patch.dict(os.environ, self.env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _state(self) -> dict:
        return {
            "head": _git(self.repo, "rev-parse", "HEAD").stdout,
            "branch": _git(self.repo, "symbolic-ref", "-q", "HEAD", check=False).stdout,
            "index": (self.repo / ".git" / "index").read_bytes(),
            "status": _git(self.repo, "status", "--porcelain=v1", "-uall").stdout,
            "refs": _git(self.repo, "for-each-ref").stdout,
            "stash": _git(self.repo, "stash", "list").stdout,
            "files": sorted((str(p.relative_to(self.repo)), p.read_bytes())
                            for p in self.repo.rglob("*") if p.is_file()
                            and ".git" not in p.relative_to(self.repo).parts),
        }


class TestCreate(_Repo):
    def test_the_environment_really_has_no_identity(self) -> None:
        """Guard on the fixture: a plain `git commit` fails here exactly as it did live."""
        (self.repo / "x").write_text("x")
        _git(self.repo, "add", "x")
        self.assertNotEqual(_git(self.repo, "commit", "-qm", "x", check=False).returncode, 0)

    def test_a_dirty_tree_yields_a_commit_without_any_identity(self) -> None:
        """Killed by: creating the ref with the user's identity (`git commit`)."""
        (self.repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        (self.repo / "new.py").write_text("NEW = 1\n")
        sha = checkpoint.create(str(self.repo))
        self.assertRegex(sha or "", r"^[0-9a-f]{40}$")
        self.assertEqual(_git(self.repo, "cat-file", "-t", sha).stdout.strip(), "commit")
        self.assertIn("return a - b", _git(self.repo, "show", sha + ":calc.py").stdout)
        self.assertEqual(_git(self.repo, "show", sha + ":new.py").stdout, "NEW = 1\n")

    def test_a_clean_tree_yields_a_commit_too(self) -> None:
        sha = checkpoint.create(str(self.repo))
        self.assertEqual(_git(self.repo, "cat-file", "-t", sha).stdout.strip(), "commit")

    def test_never_touches_head_index_branch_refs_or_worktree(self) -> None:
        """Killed by: a checkpoint that commits, stashes, or stages in the real index."""
        (self.repo / "calc.py").write_text("changed\n")
        (self.repo / "untracked.txt").write_text("u\n")
        _git(self.repo, "add", "calc.py")
        before = self._state()
        self.assertIsNotNone(checkpoint.create(str(self.repo)))
        self.assertEqual(self._state(), before)

    def test_not_a_git_repo_is_none_never_a_raise(self) -> None:
        plain = pathlib.Path(self._tmp.name) / "plain"
        plain.mkdir()
        self.assertIsNone(checkpoint.create(str(plain)))
        self.assertIsNone(checkpoint.create(str(plain / "missing")))

    def test_any_unexpected_error_is_none(self) -> None:
        """Killed by: letting an exception out of create (it would abort the advance)."""
        with mock.patch("scripts.checkpoint.presnap.snapshot", side_effect=RuntimeError("x")):
            self.assertIsNone(checkpoint.create(str(self.repo)))


class TestMerged(unittest.TestCase):
    def test_rebuilds_the_map_from_the_persisted_one(self) -> None:
        """Killed by: returning a bare one-entry map (it erases earlier checkpoints)."""
        self.assertEqual(checkpoint.merged({"CODED": "a" * 40}, "VERIFIED", "b" * 40),
                         {"CODED": "a" * 40, "VERIFIED": "b" * 40})
        self.assertEqual(checkpoint.merged(None, "CODED", "c" * 40), {"CODED": "c" * 40})

    def test_only_the_two_carried_stages(self) -> None:
        with self.assertRaises(ValueError):
            checkpoint.merged({}, "GROUNDED", "a" * 40)


class TestUpdates(_Repo):
    def setUp(self) -> None:
        super().setUp()
        self.base = str(self.repo / ".atlas")
        (self.repo / ".git" / "info").mkdir(exist_ok=True)
        (self.repo / ".git" / "info" / "exclude").write_text(".atlas/\n")
        self.run = ctxstore.start_run(self.base, "s", dict(_PACKET))
        ctxstore.write_artifact(self.base, "s", "review_root", str(self.repo))

    def test_updates_carry_a_ref_and_keep_earlier_ones(self) -> None:
        st = ctxstore.advance(self.base, "s", "TRIAGED",
                              updates={"checkpoints": {"CODED": "a" * 40}})
        self.assertEqual(st["checkpoints"], {"CODED": "a" * 40})
        upd = checkpoint.updates(self.base, "s", "VERIFIED")
        self.assertEqual(set(upd["checkpoints"]), {"CODED", "VERIFIED"})
        self.assertEqual(_git(self.repo, "cat-file", "-t",
                              upd["checkpoints"]["VERIFIED"]).stdout.strip(), "commit")

    def test_no_ref_means_none_and_a_recorded_reason(self) -> None:
        """Killed by: raising instead of returning None, or recording nothing."""
        ctxstore.write_artifact(self.base, "s", "review_root", str(self.repo / "nope"))
        self.assertIsNone(checkpoint.updates(self.base, "s", "VERIFIED"))
        events = [json.loads(x) for x in pathlib.Path(ctxstore.run_dir(self.base, "s"),
                                                       "hooks.jsonl").read_text().splitlines()]
        skipped = [e for e in events if e["kind"] == "checkpoint_skipped"]
        self.assertEqual(skipped[-1]["payload"]["stage"], "VERIFIED")

    def test_never_raises_even_on_a_missing_run(self) -> None:
        self.assertIsNone(checkpoint.updates(self.base, "no-such-run", "VERIFIED"))
        self.assertIsNone(checkpoint.updates(self.base, "s", "GROUNDED"))

    def test_last_green_stage_tolerates_a_missing_checkpoint(self) -> None:
        st = ctxstore.advance(self.base, "s", "TRIAGED", updates=None)
        self.assertNotIn("checkpoints", st)
        self.assertIsNone(ctxstore.last_green_stage(st))


#: Every rendered single-change SKILL (and its source template).
def _atlas_skills():
    yield _ROOT / "references" / "host-sources" / "skills" / "atlas.md.tmpl"
    yield _ROOT / "skills" / "atlas" / "SKILL.md"
    for host in ("codex", "opencode"):
        yield _ROOT / "runtimes" / host / "skill" / "atlas" / "SKILL.md"
    yield from sorted((_ROOT / "dist" / "antigravity" / "skills" / "atlas").rglob("*.md"))


def _all_skill_text(path_iter) -> dict:
    return {p.relative_to(_ROOT): p.read_text(encoding="utf-8") for p in path_iter}


class TestCommittedSkillUsesTheHelper(unittest.TestCase):
    """Killed by: the checkpoint prose offering a raw `git commit` / `git stash create`
    again, or either carrier advance losing the helper."""

    def test_no_identity_needing_checkpoint_on_any_host(self) -> None:
        paths = list(_atlas_skills())
        for name in ("atlas-weave", "atlas-resume"):
            paths.append(_ROOT / "references" / "host-sources" / "skills" / ("%s.md.tmpl" % name))
            paths.append(_ROOT / "skills" / name / "SKILL.md")
            for host in ("codex", "opencode"):
                paths.append(_ROOT / "runtimes" / host / "skill" / name / "SKILL.md")
            paths += sorted((_ROOT / "dist" / "antigravity" / "skills" / name).rglob("*.md"))
        for rel, text in _all_skill_text(paths).items():
            with self.subTest(path=str(rel)):
                self.assertNotIn("git commit", text)
                self.assertNotIn("stash create", text)

    def test_the_verified_carrier_takes_no_placeholder(self) -> None:
        """Killed by: interpolating ``<provisional_status>`` into the carrier source."""
        self.assertNotIn("<provisional_status>", _verified_block(
            (_ROOT / "skills" / "atlas" / "SKILL.md").read_text(encoding="utf-8")))

    def test_both_carriers_use_the_helper_on_every_host(self) -> None:
        carriers = {"VERIFIED": re.compile(
                        r'checkpoint\.updates\("\.atlas", run, "VERIFIED"\) if status == "OK"'),
                    "CODED": re.compile(r'checkpoint\.updates\("\.atlas", run, "CODED"\)')}
        renders = {"template": [], "claude": [], "codex": [], "opencode": [], "antigravity": []}
        for p in _atlas_skills():
            s = str(p)
            key = ("template" if s.endswith(".tmpl") else "antigravity" if "/dist/" in s
                   else "codex" if "/codex/" in s else "opencode" if "/opencode/" in s
                   else "claude")
            renders[key].append(p.read_text(encoding="utf-8"))
        for host, texts in renders.items():
            text = "\n".join(texts)
            for stage, pat in carriers.items():
                with self.subTest(host=host, stage=stage):
                    self.assertTrue(pat.search(text))
            with self.subTest(host=host, carrier="advance"):
                self.assertIn('ctxstore.advance(".atlas", run, "VERIFIED", verdict=status, '
                              'updates=upd)', text)
                self.assertIn('ctxstore.advance(".atlas", run, "REFINE", updates=upd)', text)


def _verified_block(skill: str) -> str:
    """The VERIFIED-advance heredoc body exactly as the rendered Claude SKILL has it."""
    m = re.search(r"python3 - <<'PY'\n((?:(?!PY\n).)*?# ATLAS-CHECKPOINT-CARRIER: VERIFIED.*?)\n\s*PY\n",
                  skill, re.S)
    if not m:
        raise AssertionError("VERIFIED carrier heredoc not found")
    lines = m.group(1).splitlines()
    indent = min(len(x) - len(x.lstrip()) for x in lines if x.strip())
    return "\n".join(x[indent:] for x in lines)


class TestRenderedVerifiedAdvanceRunsWithoutIdentity(_Repo):
    """The heredoc the Claude SKILL renders, run as written in a repo with no git
    identity, records VERIFIED and carries a checkpoint. Killed by: any carrier that
    makes a raw identity-needing commit before the advance."""

    def _run_block(self, status: str) -> subprocess.CompletedProcess:
        base = self.repo / ".atlas"
        (self.repo / ".git" / "info").mkdir(exist_ok=True)
        (self.repo / ".git" / "info" / "exclude").write_text(".atlas/\n")
        ctxstore.start_run(str(base), "sess", dict(_PACKET))
        ctxstore.write_artifact(str(base), "sess", "review_root", ".")
        for stage in ("TRIAGED", "GROUNDED", "CODED"):
            ctxstore.advance(str(base), "sess", stage)
        (self.repo / "calc.py").write_text("def subtract(a, b):\n    return a - b\n")
        # The artifacts the Step 4+5 block writes; the carrier re-takes the gate from them.
        ok = status == "OK"
        ctxstore.write_artifact(str(base), "sess", "merged_critic.json", {
            "verdict": "PASS" if ok else "FAIL", "dimensions": {},
            "defects": [] if ok else [{"id": "x", "severity": "HIGH", "category": "CORRECTNESS",
                                       "location": "calc.py", "fix": "f"}]})
        ctxstore.write_artifact(str(base), "sess", "gate_results.json", {
            "runcheck": {"ok": True, "test_count": 1, "new_tests_collected": True},
            "schema_errors": [], "lint_defects": [], "reqcoverage_defects": [],
            "pathcheck_defects": [], "docs_clean": True})
        block = _verified_block((_ROOT / "skills" / "atlas" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertNotIn("<", block, "the carrier must take no placeholder")
        block = block.replace("$ATLAS_SESSION_ID", "sess")
        env = dict(self.env, PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(_ROOT))
        return subprocess.run([sys.executable, "-", ], input=block, cwd=self.repo, env=env,
                              capture_output=True, text=True)

    def test_ok_records_verified_with_a_checkpoint(self) -> None:
        r = self._run_block("OK")
        self.assertEqual(r.returncode, 0, r.stderr)
        base = str(self.repo / ".atlas")
        st = ctxstore.get_state(base, "sess")
        self.assertEqual(st["current_state"], "VERIFIED")
        sha = st["checkpoints"]["VERIFIED"]
        self.assertEqual(_git(self.repo, "cat-file", "-t", sha).stdout.strip(), "commit")
        self.assertIn("checkpoint=" + sha, r.stdout)
        self.assertEqual(json.loads(pathlib.Path(ctxstore.run_dir(base, "sess"), "log.jsonl")
                                    .read_text().splitlines()[-1])["verdict"], "OK")
        log = [json.loads(x)["stage"] for x in pathlib.Path(ctxstore.run_dir(base, "sess"),
                                                            "log.jsonl").read_text().splitlines()]
        self.assertEqual(log[-1], "VERIFIED")
        records = [json.loads(x) for x in pathlib.Path(ctxstore.run_dir(base, "sess"),
                                                       "log.jsonl").read_text().splitlines()]
        self.assertEqual(floorsynth.stale_verdict_defects(records), [])

    def test_a_red_verified_is_recorded_without_a_checkpoint(self) -> None:
        r = self._run_block("UNVERIFIED")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = ctxstore.get_state(str(self.repo / ".atlas"), "sess")
        self.assertEqual(st["current_state"], "VERIFIED")
        self.assertNotIn("checkpoints", st)
        self.assertIn("checkpoint=none", r.stdout)

    def test_no_ref_possible_still_records_verified(self) -> None:
        """A review_root git cannot snapshot: the advance still happens, no checkpoint."""
        base = self.repo / ".atlas"
        r = self._run_block_with_root("OK", str(pathlib.Path(self._tmp.name) / "gone"))
        self.assertEqual(r.returncode, 0, r.stderr)
        st = ctxstore.get_state(str(base), "sess")
        self.assertEqual(st["current_state"], "VERIFIED")
        self.assertNotIn("checkpoints", st)

    def test_unreadable_evidence_records_an_unverified_verified(self) -> None:
        """Killed by: reading missing gate evidence as a pass in the carrier."""
        real = ctxstore.write_artifact

        def write(base, run, name, data):
            if name == "gate_results.json":
                return ""
            return real(base, run, name, data)
        with mock.patch.object(ctxstore, "write_artifact", side_effect=write):
            r = self._run_block("OK")
        self.assertEqual(r.returncode, 0, r.stderr)
        base = str(self.repo / ".atlas")
        st = ctxstore.get_state(base, "sess")
        self.assertEqual(st["current_state"], "VERIFIED")
        self.assertNotIn("checkpoints", st)
        last = pathlib.Path(ctxstore.run_dir(base, "sess"), "log.jsonl").read_text().splitlines()[-1]
        self.assertEqual(json.loads(last)["verdict"], "UNVERIFIED")

    def _run_block_with_root(self, status: str, root: str) -> subprocess.CompletedProcess:
        real = ctxstore.write_artifact

        def write(base, run, name, data):
            return real(base, run, name, root if name == "review_root" else data)
        with mock.patch.object(ctxstore, "write_artifact", side_effect=write):
            return self._run_block(status)


if __name__ == "__main__":
    unittest.main()
