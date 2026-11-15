# tests/test_scratch.py — #59: a scratch file is keyed by the RUN, never by the session.
#
# Every scratch file the root writes and reads back used to be named
# `/tmp/atlas-$ATLAS_SESSION_ID-<what>`. Since A1 (#29) a session OWNS several runs, and
# atlas-weave drives up to three node runs side by side under one session handle, so two
# runs — or two parallel nodes — wrote and read the same coder report and the same raw
# critic output. `scripts.scratch` is the one rule: the path for (run key, what) is named
# after the run the key resolves to (the root run id, or `<root run id>/tasks/<node>`),
# inside a directory only this user can write.
from __future__ import annotations

import contextlib
import io
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts import ctxstore, hostbundle, hosttemplate, review_axis, scratch

_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _packet(intent="x"):
    return {"intent": intent, "success_criteria": ["a"], "scope_paths": ["."],
            "verify_cmd": "true", "baseline_sha": ""}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        top = pathlib.Path(self._tmp.name).resolve()
        self.target = top / "target"
        self.target.mkdir()
        self.tmp_root = top / "tmp"
        self.tmp_root.mkdir()
        self.base = str(self.target / ".atlas")
        self.sid = "session-abc"

    def path(self, key, what="plan.md"):
        return pathlib.Path(scratch.scratch_path(self.base, key, what, tmp_root=self.tmp_root))


class TestKeyedByTheRun(_Base):
    def test_two_runs_of_one_session_never_share_a_scratch_file(self):
        first = ctxstore.start_run(self.base, self.sid, _packet("one"))
        a = self.path(self.sid)
        second = ctxstore.start_run(self.base, self.sid, _packet("two"))
        b = self.path(self.sid)
        self.assertNotEqual(first, second)
        self.assertNotEqual(a, b, "the session handle named both runs' scratch file")
        self.assertIn(first, a.name)
        self.assertIn(second, b.name)
        # the first run's file is still addressable by its own run id, unchanged
        self.assertEqual(self.path(first), a)

    def test_the_path_names_the_run_not_the_session_handle(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet())
        p = self.path(self.sid, "coder.report.txt")
        self.assertEqual(p.name, "atlas-%s-coder.report.txt" % run_id)
        self.assertNotIn(self.sid, str(p))

    def test_parallel_weave_nodes_get_distinct_files(self):
        root = ctxstore.start_run(self.base, self.sid, _packet(), machine="weave")
        keys = ["%s/tasks/%s" % (self.sid, n) for n in ("n1", "n2", "n3")]
        for key in keys:
            ctxstore.start_run(self.base, key, _packet())
        paths = [self.path(k, "correctness.raw.json") for k in keys]
        self.assertEqual(len(set(paths + [self.path(self.sid, "correctness.raw.json")])), 4)
        self.assertEqual(paths[0].name, "atlas-%s+tasks+n1-correctness.raw.json" % root)
        for p in paths:
            self.assertNotIn(os.sep, p.name)

    def test_the_same_run_and_what_is_the_same_path_every_time(self):
        ctxstore.start_run(self.base, self.sid, _packet())
        self.assertEqual(self.path(self.sid), self.path(self.sid))
        self.assertNotEqual(self.path(self.sid, "plan.md"), self.path(self.sid, "context.json"))

    def test_a_legacy_run_whose_id_is_the_session_id_keeps_its_own_file(self):
        ctxstore.init_run(self.base, "legacy-1", _packet())
        self.assertEqual(self.path("legacy-1").name, "atlas-legacy-1-plan.md")

    def test_the_raw_critic_path_still_names_its_lens(self):
        # Step 3.4 derives the artifact from the path (review_axis.critic_artifact_from_raw)
        ctxstore.start_run(self.base, self.sid, _packet())
        for lens, artifact in review_axis.RAW_LENS_ARTIFACT.items():
            with self.subTest(lens=lens):
                p = self.path(self.sid, "%s.raw.json" % lens)
                self.assertEqual(review_axis.critic_artifact_from_raw(p), artifact)

    def test_no_run_started_under_the_key_is_refused(self):
        # before start_run a handle resolves to nothing (or to the session's PREVIOUS
        # run): a path named after it would be keyed by the session, so it is refused
        with self.assertRaises(scratch.ScratchError) as cm:
            self.path(self.sid)
        self.assertIn("--new", str(cm.exception))
        ctxstore.start_run(self.base, self.sid, _packet(), machine="weave")
        with self.assertRaises(scratch.ScratchError):
            self.path("%s/tasks/n1" % self.sid)     # the node run has not started yet

    def test_an_unsafe_key_or_name_is_refused(self):
        ctxstore.start_run(self.base, self.sid, _packet())
        for key in ("", "../x", "a/b", "sessions", "%s/tasks/../x" % self.sid, None):
            with self.subTest(key=key), self.assertRaises(scratch.ScratchError):
                self.path(key)
        for what in ("", ".", "..", "a/b", "../x", "-x", ".hidden", "a b", "x+y", "a-b", "x" * 80):
            with self.subTest(what=what), self.assertRaises(scratch.ScratchError):
                self.path(self.sid, what)

    def test_a_run_directory_that_is_a_symlink_is_refused(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet(), machine="weave")
        elsewhere = self.target / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "state.json").write_text("{}", encoding="utf-8")
        tasks = pathlib.Path(self.base) / run_id / "tasks"
        tasks.mkdir()
        os.symlink(elsewhere, tasks / "n1")
        with self.assertRaises(scratch.ScratchError):
            self.path("%s/tasks/n1" % self.sid)


class TestNewPath(_Base):
    def test_every_call_is_a_fresh_name_keyed_by_no_session(self):
        a = scratch.new_path("packet.json", tmp_root=self.tmp_root)
        b = scratch.new_path("packet.json", tmp_root=self.tmp_root)
        self.assertNotEqual(a, b)
        for p in (a, b):
            self.assertRegex(os.path.basename(p), r"\Aatlas-new\+[0-9a-f]{16}-packet\.json\Z")
            self.assertEqual(os.path.dirname(p), str(scratch.scratch_root(self.tmp_root)))

    def test_a_fresh_name_can_never_be_a_run_keyed_name(self):
        # "+" is outside the run-id alphabet, so no run key renders to "new+<hex>"
        self.assertFalse(ctxstore.valid_run_key("new+0123456789abcdef"))
        with self.assertRaises(scratch.ScratchError):
            scratch.new_path("../packet.json", tmp_root=self.tmp_root)


class TestPrivateRoot(_Base):
    def test_the_root_is_a_0700_directory_of_this_user_outside_the_target(self):
        ctxstore.start_run(self.base, self.sid, _packet())
        p = self.path(self.sid)
        root = p.parent
        st = os.lstat(root)
        self.assertTrue(stat.S_ISDIR(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o700)
        self.assertEqual(st.st_uid, os.geteuid())
        self.assertEqual(root.name, "atlas-scratch-%d" % os.geteuid())
        self.assertNotIn(str(self.target), str(p))
        self.assertFalse(p.exists(), "the helper names the file; it never creates it")

    def test_a_root_that_is_a_symlink_is_refused(self):
        elsewhere = self.tmp_root / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.tmp_root / ("atlas-scratch-%d" % os.geteuid()))
        with self.assertRaises(scratch.ScratchError) as cm:
            scratch.scratch_root(self.tmp_root)
        self.assertIn("not a directory", str(cm.exception))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_root_that_is_a_plain_file_is_refused(self):
        (self.tmp_root / ("atlas-scratch-%d" % os.geteuid())).write_text("x")
        with self.assertRaises(scratch.ScratchError):
            scratch.scratch_root(self.tmp_root)

    def test_a_root_owned_by_another_user_is_refused(self):
        real = scratch.scratch_root(self.tmp_root)
        owner = os.lstat(real).st_uid
        with self.assertRaises(scratch.ScratchError) as cm:
            scratch.scratch_root(self.tmp_root, uid=owner + 1)
        self.assertIn("another user", str(cm.exception))

    def test_a_root_this_user_left_open_is_closed_again(self):
        root = scratch.scratch_root(self.tmp_root)
        os.chmod(root, 0o777)
        again = scratch.scratch_root(self.tmp_root)
        self.assertEqual(again, root)
        self.assertEqual(stat.S_IMODE(os.lstat(root).st_mode), 0o700)

    def test_a_temp_directory_inside_the_working_tree_is_never_used(self):
        inside = self.target / "tmp"
        inside.mkdir()
        got = scratch.temp_base(cwd=self.target, candidates=(str(inside), str(self.tmp_root)))
        self.assertEqual(got, self.tmp_root)
        with self.assertRaises(scratch.ScratchError):
            scratch.temp_base(cwd=self.target, candidates=(str(inside), str(self.target)))
        with self.assertRaises(scratch.ScratchError):
            scratch.temp_base(cwd=self.target, candidates=("relative/tmp", str(self.target / "nope")))


class TestMain(_Base):
    def _main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(scratch, "temp_base", lambda cwd=None, candidates=None: self.tmp_root):
            rc = scratch.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_prints_one_path_per_name(self):
        run_id = ctxstore.start_run(self.base, self.sid, _packet())
        rc, out, err = self._main(self.base, self.sid, "plan.md", "context.json")
        self.assertEqual((rc, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual([os.path.basename(x) for x in lines],
                         ["atlas-%s-plan.md" % run_id, "atlas-%s-context.json" % run_id])
        self.assertTrue(all(os.path.isabs(x) for x in lines))

    def test_new_prints_a_fresh_path(self):
        rc, out, err = self._main("--new", "packet.json")
        self.assertEqual((rc, err), (0, ""))
        self.assertRegex(out, r"\A/.*/atlas-new\+[0-9a-f]{16}-packet\.json\n\Z")

    def test_a_refusal_prints_nothing_on_stdout_and_exits_2(self):
        for argv in ((self.base, self.sid, "plan.md"),          # no run started
                     (self.base, "", "plan.md"),                 # empty key
                     (self.base, self.sid, "../x"),
                     ("--new", "a/b"),
                     ("--new",), (), (self.base, self.sid)):
            with self.subTest(argv=argv):
                rc, out, err = self._main(*argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "", "a refusal must leave $(...) empty, never a path")
                self.assertTrue(err.startswith("scratch: "), err)

    def test_the_module_runs_as_a_command(self):
        ctxstore.start_run(self.base, self.sid, _packet())
        env = dict(os.environ, PYTHONPATH=str(_ROOT), TMPDIR=str(self.tmp_root))
        proc = subprocess.run([sys.executable, "-m", "scripts.scratch", ".atlas", self.sid, "plan.md"],
                              cwd=self.target, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), str(self.path(self.sid)))


# --------------------------------------------------------------------------- the SKILLs

#: A session handle as the SKILLs spell it. A run key is one of these alone, or one of
#: these followed by "/tasks/<node>"; neither is a file name.
_HANDLE = r"(?:\$\{?ATLAS_SESSION_ID\}?|\$\{SESSION\}|<run-id>|<session id>|<session-id>)"
#: A word that is a FILE named after the handle: the handle sits in the path's last
#: component and that component carries more than the handle itself.
_SESSION_KEYED_FILE = re.compile(r"(?:[\w.+-]+%s[\w.+-]*|%s[\w.+-]+)\Z" % (_HANDLE, _HANDLE))


def _skill_texts():
    """Every SKILL text a host loads: the three templates rendered per host, the files
    generated from them, and the Antigravity bundle (generated from the Claude text)."""
    sources = hostbundle.shared_sources(_ROOT)
    out = {}
    for name in sources["skills"]:
        tpl = (_ROOT / "references" / "host-sources" / "skills" / (name + ".md.tmpl")).read_text(encoding="utf-8")
        for host in sources["hosts"]:
            out["%s template rendered for %s" % (name, host)] = hosttemplate.render(tpl, host, sources["hosts"])
    for rel in ("skills", "runtimes/codex/skill", "runtimes/opencode/skill", "dist/antigravity/skills",
                "runtimes/antigravity/skill"):      # the last: the older hand-written adapter
        for path in sorted((_ROOT / rel).rglob("*.md")):
            out[str(path.relative_to(_ROOT))] = path.read_text(encoding="utf-8")
    return out


def _session_keyed_words(text):
    found = []
    for line in text.splitlines():
        line = line.replace("<session id>", "<session-id>")    # one token, not two words
        for word in re.split(r"[\s`\"'(),;]+", line):
            word = word.rstrip(".:")
            if "/tmp/atlas-" in word or _SESSION_KEYED_FILE.search(word):
                found.append(word)
    return found


class TestNoSkillScratchPathIsKeyedByTheSession(unittest.TestCase):
    def test_the_detector_sees_the_old_convention(self):
        # anti-vacuity: each retired spelling must trip the detector
        for old in ('`/tmp/atlas-$ATLAS_SESSION_ID-<what>`',
                    'python3 - "/tmp/atlas-$ATLAS_SESSION_ID-packet.json" <<\'PY\'',
                    'to `/tmp/atlas-${SESSION}-ambiguities.json` and runs',
                    '"/tmp/atlas-<run-id>-ambiguities.json"',
                    '".atlas/ambiguities-$ATLAS_SESSION_ID.json"',
                    '`.atlas/ambiguities-<session id>.json` in the target'):
            with self.subTest(old=old):
                self.assertTrue(_session_keyed_words(old), old)
        for fine in ('ctxstore run-dir .atlas "$ATLAS_SESSION_ID"',
                     '"$ATLAS_SESSION_ID/tasks/<node_id>"', '`${SESSION}/tasks/<id>`',
                     'core --run-id "<run-id>" --', '`.atlas/<run_id>/diff.patch`',
                     'python3 -m scripts.scratch .atlas "$ATLAS_SESSION_ID" plan.md',
                     "ctxstore.run_dir('.atlas', '$ATLAS_SESSION_ID'),"):
            with self.subTest(fine=fine):
                self.assertEqual(_session_keyed_words(fine), [], fine)

    def test_no_skill_names_a_scratch_file_after_the_session_handle(self):
        texts = _skill_texts()
        self.assertGreaterEqual(len(texts), 9 + 9)
        for where, text in sorted(texts.items()):
            with self.subTest(skill=where):
                self.assertEqual(_session_keyed_words(text), [])

    def test_every_scratch_file_the_atlas_skill_writes_comes_from_the_helper(self):
        sources = hostbundle.shared_sources(_ROOT)
        tpl = (_ROOT / "references/host-sources/skills/atlas.md.tmpl").read_text(encoding="utf-8")
        for host in sources["hosts"]:
            text = hosttemplate.render(tpl, host, sources["hosts"])
            with self.subTest(host=host):
                self.assertIn("scripts.scratch --new packet.json", text)
                for what in ("ambiguities.json", "context.json", "plan.md", "coder.report.txt",
                             "correctness.raw.json"):
                    self.assertRegex(text, r"scripts\.scratch \.atlas \"[^\"]+\" %s" % re.escape(what),
                                     "%s is not named through the helper" % what)

    def test_the_weave_root_and_antigravity_gate_use_the_helper_too(self):
        sources = hostbundle.shared_sources(_ROOT)
        tpl = (_ROOT / "references/host-sources/skills/atlas-weave.md.tmpl").read_text(encoding="utf-8")
        for host in sources["hosts"]:
            with self.subTest(host=host):
                self.assertRegex(hosttemplate.render(tpl, host, sources["hosts"]),
                                 r"scripts\.scratch \.atlas \"[^\"]+\" ambiguities\.json")
        self.assertIn('scripts.scratch .atlas "$ATLAS_SESSION_ID" ambiguities.json',
                      hostbundle.HEADLESS_GATE_CMD)


if __name__ == "__main__":
    unittest.main()
