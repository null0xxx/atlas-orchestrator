"""B10 fix: ``atlasctl rollback`` touches only the installed hosts, and is atomic.

Defect 1 (found by the B10 install-lifecycle acceptance harness): rollback ran EVERY
host's update commands and linked every host, so after ``apply --hosts claude`` it
installed Atlas into Codex, and on a home without Claude Code it failed on
``claude plugin update``. The receipt now records the selected hosts and rollback acts
on those alone.

Defect 2: a rollback that failed after its prune restore left the restored entries in
place. Every change is now journalled before it is made and undone on failure; an
interrupted undo is finished by the next ``apply``/``rollback``. The real install
shapes are exercised in ``tests/test_atlasctl_catalogue_migration.py``; this file pins
the journal itself and the host scoping on a small real-Git fixture.

Real local Git, temporary homes, host CLIs recorded and never run.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts import atlasctl

EXPECTED = {
    "claude": [["claude", "plugin", "marketplace", "add"], ["claude", "plugin", "update", atlasctl.PLUGIN]],
    "codex": [["codex", "plugin", "marketplace", "add"], ["codex", "plugin", "add", atlasctl.PLUGIN]],
    "opencode": [],
}


class _Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.repo = self.base / "upstream"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        for runtime in ("codex", "opencode"):
            for skill in atlasctl.SKILLS:
                self.write("runtimes/%s/skill/%s/SKILL.md" % (runtime, skill), "fixture")
        self.write("runtimes/opencode/agent/elite-coder.md", "role")
        self.write("scripts/__init__.py", "")
        self.write("scripts/verdict.py", "# fixture gate\n")
        self.write(".claude-plugin/plugin.json", json.dumps({"name": "atlas-orchestrator"}))
        self.first = self.commit("initial")
        self.checkout = Path(atlasctl.paths(self.home)["checkout"])
        self.state = Path(atlasctl.paths(self.home)["state"])
        self.commands: list[list[str]] = []
        for patcher in (mock.patch.object(atlasctl, "REPO", str(self.repo)),
                        mock.patch.object(atlasctl, "_host_run", side_effect=self.host_run),
                        mock.patch.object(atlasctl, "_host_output",
                                          side_effect=AssertionError("real host query"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.missing: set[str] = set()

    def host_run(self, args, home):
        if args[0] in self.missing:  # that host's CLI is not on PATH
            raise FileNotFoundError(2, "No such file or directory", args[0])
        self.commands.append(args)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True,
                                       stderr=subprocess.DEVNULL).strip()

    def write(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def head(self):
        return subprocess.check_output(["git", "-C", str(self.checkout), "rev-parse", "HEAD"],
                                       text=True).strip()

    def shape(self, commands):
        """Commands without the checkout path argument (it is a temporary path)."""
        return [c[:-1] if c[-2:-1] == ["add"] and c[-1] == str(self.checkout) else c
                for c in commands]

    def upgrade(self, hosts):
        atlasctl.apply(self.home, "main", hosts=hosts)
        self.write("runtimes/opencode/agent/security-critic.md", "new role")
        self.second = self.commit("new role")
        atlasctl.apply(self.home, "main", hosts=hosts)
        self.assertEqual(self.head(), self.second)
        self.commands.clear()

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = atlasctl.main(list(args))
        return code, out.getvalue(), err.getvalue()


class TestRollbackActsOnlyOnTheInstalledHosts(_Fixture):
    def test_each_single_host_install_rolls_back_only_that_host(self):
        for host in ("claude", "codex", "opencode"):
            with self.subTest(host=host):
                self.home = self.base / ("home-" + host)
                self.home.mkdir()
                self.checkout = Path(atlasctl.paths(self.home)["checkout"])
                self.state = Path(atlasctl.paths(self.home)["state"])
                self.git("reset", "-q", "--hard", self.first)
                self.upgrade((host,))
                self.assertEqual(json.loads(self.state.read_text())["hosts"], [host])
                # Every OTHER host's CLI is absent: irrelevant, it was never installed.
                self.missing = {"claude", "codex", "opencode", "agy"} - {host}
                code, out, err = self.run_main("rollback", "--home", str(self.home))
                self.missing = set()
                self.assertEqual(code, 0, err)
                self.assertEqual(self.shape(self.commands), EXPECTED[host])
                self.assertEqual(self.head(), self.first)
                self.assertEqual(json.loads(out)["hosts"], [host])
                # No other host got Atlas files either.
                if host != "opencode":
                    self.assertFalse((self.home / ".config" / "opencode").exists())
                self.assertFalse((self.home / ".codex" / "skills").exists())

    def test_a_receipt_without_hosts_falls_back_to_its_host_commands(self):
        # Receipts written before the B10 fix name the hosts only as host_commands' keys.
        self.upgrade(("codex",))
        state = json.loads(self.state.read_text())
        del state["hosts"]
        self.state.write_text(json.dumps(state))
        self.missing = {"claude"}
        atlasctl.rollback(self.home)
        self.assertEqual(self.shape(self.commands), EXPECTED["codex"])

    def test_a_receipt_naming_no_hosts_is_refused_before_anything_moves(self):
        self.upgrade(("claude",))
        state = json.loads(self.state.read_text())
        del state["hosts"], state["host_commands"]
        self.state.write_text(json.dumps(state))
        receipt = self.state.read_bytes()
        with self.assertRaisesRegex(ValueError, "records no installed hosts"):
            atlasctl.rollback(self.home)
        self.assertEqual(self.head(), self.second)
        self.assertEqual(self.state.read_bytes(), receipt)
        self.assertEqual(self.commands, [])

    def test_a_no_op_apply_of_another_host_is_recorded_for_rollback(self):
        # Codex links nothing, so `apply --hosts codex` over a Claude install at the same
        # revision is a no-op; the receipt must still name Codex for rollback.
        self.upgrade(("claude",))
        receipt = json.loads(self.state.read_text())
        result = atlasctl.apply(self.home, "main", hosts=("codex",))
        self.assertEqual(result["current"], receipt["current"])
        self.assertEqual(result["previous"], receipt["previous"])  # still a no-op
        self.assertEqual(json.loads(self.state.read_text())["hosts"], ["claude", "codex"])
        self.commands.clear()
        atlasctl.rollback(self.home)
        self.assertEqual(self.shape(self.commands), EXPECTED["claude"] + EXPECTED["codex"])

    def test_a_repeated_no_op_apply_writes_nothing(self):
        self.upgrade(("claude", "codex"))
        receipt = self.state.read_bytes()
        atlasctl.apply(self.home, "main", hosts=("codex",))
        self.assertEqual(self.state.read_bytes(), receipt)


class TestRollbackJournal(_Fixture):
    def journal(self):
        return atlasctl._RollbackJournal(self.base / "journal.jsonl")

    def test_a_torn_last_line_is_dropped_and_any_other_bad_line_refused(self):
        journal = self.journal()
        journal.record({"op": "move", "from": "/a", "to": "/b"})
        with open(journal.path, "a") as handle:
            handle.write('{"op": "mo')
        self.assertEqual(atlasctl._read_journal(journal.path),
                         [(1, {"op": "move", "from": "/a", "to": "/b"})])
        # The next entry first drops the torn tail, so the two cannot share a line.
        journal.record({"op": "link", "path": "/c", "target": "/d"})
        self.assertEqual(atlasctl._read_journal(journal.path),
                         [(1, {"op": "move", "from": "/a", "to": "/b"}),
                          (2, {"op": "link", "path": "/c", "target": "/d"})])
        with open(journal.path, "a") as handle:
            handle.write('{"op": "mo\n{"op": "link", "path": "/c", "target": "/d"}\n')
        with self.assertRaisesRegex(ValueError, "unreadable at line 3"):
            atlasctl._read_journal(journal.path)
        missing_key = self.base / "other.jsonl"
        missing_key.write_text('{"op": "move", "from": "/a"}\n{"op": "move", "from": "/a", "to": "/b"}\n')
        with self.assertRaisesRegex(ValueError, "unreadable at line 1"):
            atlasctl._read_journal(missing_key)
        self.assertEqual(atlasctl._read_journal(self.base / "absent.jsonl"), [])

    def test_undo_reverses_moves_links_and_unlinks_newest_first(self):
        journal = self.journal()
        a, b, c = self.base / "a", self.base / "b", self.base / "c"
        a.write_text("payload")
        target = self.base / "target"
        target.mkdir()
        old_link = self.base / "old-link"
        old_link.symlink_to(target)
        journal.move(a, b)          # a -> b
        journal.move(b, c)          # b -> c: the same name reused by a later move
        journal.link(a, target)     # a new link where a was
        journal.unlink(old_link)
        atlasctl._undo_journal(journal.path)
        self.assertEqual(a.read_text(), "payload")
        self.assertFalse(os.path.lexists(b) or os.path.lexists(c))
        self.assertTrue(old_link.is_symlink() and os.readlink(old_link) == str(target))
        self.assertEqual(atlasctl._read_journal(journal.path), [])

    def test_an_interrupted_undo_resumes_where_it_stopped(self):
        journal = self.journal()
        a, b, c = self.base / "a", self.base / "b", self.base / "c"
        a.write_text("payload")
        journal.move(a, b)
        journal.move(b, c)
        real, calls = atlasctl._move, []

        def dies_on_second(source, destination):
            calls.append(source)
            real(source, destination)
            if len(calls) == 2:
                raise KeyboardInterrupt  # killed after the rename, before its marker
        with mock.patch.object(atlasctl, "_move", dies_on_second):
            with self.assertRaises(KeyboardInterrupt):
                atlasctl._undo_journal(journal.path)
        atlasctl._undo_journal(journal.path)
        self.assertEqual(a.read_text(), "payload")
        self.assertFalse(os.path.lexists(b) or os.path.lexists(c))

    def test_an_ambiguous_state_stops_the_undo_and_touches_nothing_older(self):
        journal = self.journal()
        a, b, c, d = (self.base / n for n in "abcd")
        a.write_text("first")
        c.write_text("second")
        journal.move(a, b)
        journal.move(c, d)
        c.write_text("someone recreated c")  # both c and d now exist
        with self.assertRaisesRegex(ValueError, "both exist"):
            atlasctl._undo_journal(journal.path)
        self.assertTrue(b.exists() and not a.exists())  # the older move was not undone
        self.assertEqual(len(atlasctl._read_journal(journal.path)), 2)
        for kind, prepare, message in (
                ("link", lambda p: p.write_text("a file now"), "no longer points"),
                ("unlink", lambda p: p.write_text("occupied"), "occupied")):
            with self.subTest(kind=kind):
                other = atlasctl._RollbackJournal(self.base / ("%s.jsonl" % kind))
                link = self.base / ("%s-path" % kind)
                if kind == "link":
                    other.link(link, self.base)
                    link.unlink()
                else:
                    link.symlink_to(self.base)
                    other.unlink(link)
                prepare(link)
                with self.assertRaisesRegex(ValueError, message):
                    atlasctl._undo_journal(other.path)
                link.unlink()

    def test_a_link_rollback_made_and_a_link_it_removed_are_put_back_on_failure(self):
        self.upgrade(("opencode",))
        introduced = self.home / ".config" / "opencode" / "agent" / "security-critic.md"
        recreated = self.home / ".config" / "opencode" / "agent" / "elite-coder.md"
        self.assertTrue(introduced.is_symlink())
        recreated.unlink()  # so the rollback has a link to (re)make
        receipt = self.state.read_bytes()
        real_write, writes = atlasctl._write_json, []

        def final_fails(path, value):
            writes.append(value)
            if len(writes) == 2:
                raise OSError("injected: final write")
            return real_write(path, value)
        with mock.patch.object(atlasctl, "_write_json", final_fails):
            with self.assertRaisesRegex(OSError, "injected"):
                atlasctl.rollback(self.home)
        self.assertTrue(introduced.is_symlink())       # the unlinked one is back
        self.assertFalse(os.path.lexists(recreated))   # the made one is gone again
        self.assertEqual(self.state.read_bytes(), receipt)
        self.assertEqual(self.head(), self.second)
        state = atlasctl.rollback(self.home)
        self.assertEqual(state["current"], self.first)
        self.assertFalse(os.path.lexists(introduced))
        self.assertTrue(recreated.is_symlink())

    def test_an_undo_that_cannot_finish_keeps_the_journal_for_the_next_run(self):
        self.upgrade(("opencode",))
        introduced = self.home / ".config" / "opencode" / "agent" / "security-critic.md"
        def host_blocks_undo(*args, **kwargs):
            # The link was removed; something else now occupies its path, then fail.
            introduced.write_text("not ours")
            raise OSError("injected: after the unlink")
        real_write, writes = atlasctl._write_json, []

        def final_fails(path, value):
            writes.append(value)
            if len(writes) == 2:
                host_blocks_undo()
            return real_write(path, value)
        with mock.patch.object(atlasctl, "_write_json", final_fails):
            with self.assertRaisesRegex(ValueError, "could not all be undone.*occupied"):
                atlasctl.rollback(self.home)
        journal = json.loads(self.state.read_text())
        self.assertEqual(journal["status"], "rolling-back")
        self.assertEqual(self.head(), self.second)  # Git is still put back
        introduced.unlink()  # the operator clears the obstacle
        state = atlasctl.rollback(self.home)  # reconcile: finish the undo, then roll back
        self.assertEqual(state["current"], self.first)
        self.assertEqual(state["status"], "installed")

    def test_a_failed_retry_after_a_killed_rollback_still_ends_where_it_began(self):
        self.upgrade(("claude",))
        receipt = self.state.read_bytes()
        with mock.patch.object(atlasctl, "_host_run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):  # as a SIGKILL: no handler runs
                atlasctl.rollback(self.home)
        self.assertEqual(self.head(), self.first)  # Git was left at the target
        with mock.patch.object(atlasctl, "_host_run",
                               side_effect=subprocess.CalledProcessError(1, ["claude"])):
            with self.assertRaises(subprocess.CalledProcessError):
                atlasctl.rollback(self.home)
        # The reconcile put Git back to where the KILLED rollback found it, so the
        # failed retry's own restore lands there too, agreeing with the receipt.
        self.assertEqual(self.head(), self.second)
        self.assertEqual(self.state.read_bytes(), receipt)

    def test_a_missing_journal_file_is_refused_and_the_receipt_kept(self):
        # Review of ec7f968: a rolling-back receipt whose journal is gone used to skip
        # the undo silently and roll back over a half-restored tree.
        self.upgrade(("opencode",))
        self.recreate_a_link()
        with mock.patch.object(atlasctl, "_install_links", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                atlasctl.rollback(self.home)
        journal = json.loads(self.state.read_text())
        Path(journal["rollback_journal"]).rename(self.base / "lost-journal.jsonl")
        receipt, head = self.state.read_bytes(), self.head()
        with self.assertRaisesRegex(ValueError, "rollback journal .* is missing.*backups"):
            atlasctl.rollback(self.home)
        self.assertEqual(self.state.read_bytes(), receipt)
        self.assertEqual(self.head(), head)
        with self.assertRaisesRegex(ValueError, "is missing"):
            atlasctl.apply(self.home, "main", hosts=("opencode",))
        (self.base / "lost-journal.jsonl").rename(journal["rollback_journal"])
        self.assertEqual(atlasctl.rollback(self.home)["current"], self.first)

    def test_a_rollback_killed_before_its_first_change_has_an_empty_journal(self):
        # The journal file exists from the moment the receipt names it, so "missing"
        # always means lost, never "nothing happened yet".
        self.upgrade(("opencode",))
        real_run = atlasctl._run

        def git_dies(args, quiet=False):
            if "checkout" in args:
                raise KeyboardInterrupt
            return real_run(args, quiet)
        with mock.patch.object(atlasctl, "_run", git_dies):
            with self.assertRaises(KeyboardInterrupt):
                atlasctl.rollback(self.home)
        journal = json.loads(self.state.read_text())
        self.assertEqual(journal["status"], "rolling-back")
        self.assertEqual(Path(journal["rollback_journal"]).read_bytes(), b"")
        self.assertEqual(atlasctl.rollback(self.home)["current"], self.first)

    def recreate_a_link(self):
        link = self.home / ".config" / "opencode" / "agent" / "elite-coder.md"
        link.unlink()  # so the rollback has a link to (re)make
        return link

    def test_a_link_replaced_after_rollback_made_it_is_not_removed_by_the_undo(self):
        # Review of ec7f968: the undo identified "its" link by target string only. The
        # inode it created is recorded; a same-target replacement is not ours.
        self.upgrade(("opencode",))
        link = self.recreate_a_link()
        real_write, writes = atlasctl._write_json, []

        def final_fails(path, value):
            writes.append(value)
            if len(writes) == 2:
                target = os.readlink(link)
                link.unlink()
                # A replacement comes AFTER the original (a person or another tool acts
                # later): let the clock pass one timestamp tick of a nanosecond-precision
                # filesystem (0.05 s covers a jiffy at every standard HZ; a filesystem with
                # 1-second timestamps would need more). On ext4 the new link often takes
                # the freed inode, so this test only sometimes catches inode-only identity;
                # test_a_same_inode_replacement_is_told_apart_by_its_change_time always does.
                time.sleep(0.05)
                link.symlink_to(target)  # same target string, a different link
                raise OSError("injected: final write")
            return real_write(path, value)
        with mock.patch.object(atlasctl, "_write_json", final_fails):
            with self.assertRaisesRegex(ValueError, "could not all be undone.*not the link.*move it "
                                        "aside.*once the path that error names is resolved"):
                atlasctl.rollback(self.home)
        self.assertTrue(link.is_symlink())
        self.assertEqual(json.loads(self.state.read_text())["status"], "rolling-back")

    def test_a_link_with_no_recorded_identity_falls_back_to_its_target(self):
        # Killed between creating the link and recording its inode: target equality.
        journal = self.journal()
        link = self.base / "made"
        journal.record({"op": "link", "path": str(link), "target": str(self.base)})
        link.symlink_to(self.base)
        atlasctl._undo_journal(journal.path)
        self.assertFalse(os.path.lexists(link))

    def test_a_same_inode_replacement_is_told_apart_by_its_change_time(self):
        """ext4 reuses a just-freed inode for the next symlink (measured 200/200), so
        inode-only identity mistook a later same-target replacement for the link this
        rollback made. Filesystem-independent: the recorded identity carries ctime_ns,
        and a link whose ctime_ns differs is refused even when dev and ino match.

        Killed by: recording or comparing (st_dev, st_ino) only."""
        journal = self.journal()
        link = self.base / "made"
        journal.link(link, self.base)
        (index, entry), = atlasctl._read_journal(journal.path)
        made = os.lstat(link)
        self.assertEqual(entry["identity"], [made.st_dev, made.st_ino, made.st_ctime_ns])
        # forge the journal into "same inode, earlier change time" -- what a replacement on
        # the reused inode looks like from the undo's side
        lines = journal.path.read_text().splitlines()
        rec = json.loads(lines[1])
        rec["ctime_ns"] -= 1
        journal.path.write_text("\n".join([lines[0], json.dumps(rec, sort_keys=True)]) + "\n")
        with self.assertRaisesRegex(ValueError, "not the link this rollback made"):
            atlasctl._undo_journal(journal.path)
        self.assertTrue(link.is_symlink())

    def test_a_link_identity_with_a_malformed_ctime_is_unreadable(self):
        """A present ctime_ns that is not an int must not quietly fall back to (dev, ino),
        the comparison ext4 inode reuse defeats (review probe: the undo then removed a
        replacement). It is refused like a malformed dev or ino.

        Killed by: treating a non-int ctime_ns as absent."""
        for bad in ("123", [1], 1.5, None, True):
            with self.subTest(ctime_ns=bad):
                journal = self.journal()
                link = self.base / "made"
                index = journal.record({"op": "link", "path": str(link), "target": str(self.base)})
                link.symlink_to(self.base)
                made = os.lstat(link)
                journal.record({"op": "link-identity", "index": index, "dev": made.st_dev,
                                "ino": made.st_ino, "ctime_ns": bad})
                with self.assertRaisesRegex(ValueError, "unreadable at line 2; nothing was undone"):
                    atlasctl._undo_journal(journal.path)
                self.assertTrue(link.is_symlink())
                link.unlink()
                journal.path.unlink()

    def test_a_refused_link_undo_names_the_remedy(self):
        """The refusal must say what lets the undo finish: the next apply or rollback re-runs
        the same refusal until the path is moved aside.

        Killed by: a refusal message that names no remedy."""
        journal = self.journal()
        link = self.base / "made"
        journal.link(link, self.base)
        lines = journal.path.read_text().splitlines()
        rec = json.loads(lines[1])
        rec["ctime_ns"] -= 1
        journal.path.write_text("\n".join([lines[0], json.dumps(rec, sort_keys=True)]) + "\n")
        with self.assertRaisesRegex(ValueError, "move it aside"):
            atlasctl._undo_journal(journal.path)

    def test_a_journal_without_ctime_compares_dev_and_ino_only(self):
        """A journal from before ctime_ns was recorded must still undo its own link."""
        journal = self.journal()
        link = self.base / "made"
        index = journal.record({"op": "link", "path": str(link), "target": str(self.base)})
        link.symlink_to(self.base)
        made = os.lstat(link)
        journal.record({"op": "link-identity", "index": index, "dev": made.st_dev, "ino": made.st_ino})
        atlasctl._undo_journal(journal.path)
        self.assertFalse(os.path.lexists(link))

    def test_an_unlinked_directory_link_is_recorded_as_one(self):
        journal = self.journal()
        link = self.base / "dir-link"
        link.symlink_to(self.base, target_is_directory=True)
        journal.unlink(link)
        self.assertTrue(atlasctl._read_journal(journal.path)[0][1]["directory"])
        atlasctl._undo_journal(journal.path)
        self.assertTrue(link.is_symlink() and link.resolve() == self.base.resolve())


if __name__ == "__main__":
    unittest.main()
