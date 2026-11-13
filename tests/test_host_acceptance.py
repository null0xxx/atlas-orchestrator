"""B10 (#49, #51-#54): the install-lifecycle acceptance harness, with FAKE host binaries.

Real host CLIs are never started here: every tool on the harness PATH is a small
script written by the test, and every HOME is a temporary directory. The harness's
own guards are pinned through the same wrapper the live run uses:

* the argv allowlist (:func:`host_acceptance.refusal`) refuses any model turn,
  including one an installer would start on the harness's behalf;
* the HOME guard refuses the operator's real home and anything outside the work dir;
* every status a check can return -- PASS, FAIL, NOT_RUN, OWNER-VM -- is produced
  by at least one test below from real subprocesses or a pure judge.
"""
from __future__ import annotations

import contextlib
import gc
import hashlib
import io
import json
import os
import pathlib
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import warnings
from unittest import mock

from scripts import host_acceptance as ha

THREE = ["atlas", "atlas-resume", "atlas-weave"]


def _script(path: pathlib.Path, body: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!%s\n%s" % (sys.executable, textwrap.dedent(body)))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class TestRefusal(unittest.TestCase):
    def test_install_and_inventory_commands_are_allowed(self):
        for argv in (["claude", "plugin", "marketplace", "add", "/x"],
                     ["claude", "plugin", "install", "a@b"], ["claude", "plugin", "details", "a"],
                     ["claude", "plugin", "list", "--json"], ["claude", "plugin", "update", "a@b"],
                     ["codex", "plugin", "marketplace", "add", "/x"], ["codex", "plugin", "add", "a@b"],
                     ["codex", "app-server", "--stdio"], ["codex", "--version"],
                     ["opencode", "--standalone", "debug", "agents"],
                     ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "0"],
                     ["opencode", "--server", "http://127.0.0.1:4096", "api", "skill.list"],
                     ["opencode", "--server", "http://127.0.0.1:65535", "api", "skill.list"],
                     ["agy", "plugin", "install", "/x"], ["agy", "plugin", "list", "--json"],
                     ["agy", "plugin", "validate", "/x", "--strict", "--json"], ["agy", "agents"],
                     ["/abs/bin/agy", "--version"]):
            self.assertIsNone(ha.refusal(argv), argv)

    def test_every_model_turn_is_refused(self):
        for argv in (["claude", "-p", "hi"], ["claude", "hi"], ["claude"],
                     ["claude", "plugin", "install", "x", "-p", "hi"],
                     ["codex", "exec", "hi"], ["codex", "e", "hi"], ["codex", "review"],
                     ["codex", "app-server"], ["codex", "app-server", "--stdio", "x"],
                     ["opencode", "run", "hi"], ["opencode", "--prompt", "x"],
                     ["opencode", "--standalone", "api", "session.prompt"],
                     ["agy", "-p", "hi"], ["agy", "--print", "hi"], ["agy", "plugin", "install", "x", "--prompt", "y"],
                     ["agy", "acp"], ["bash", "-c", "agy -p hi"], []):
            self.assertIsNotNone(ha.refusal(argv), argv)

    def test_opencode_server_commands_are_loopback_inventory_only(self):
        # killed by: a prefix-matched serve (any host/port or a trailing prompt passes), a
        # --server URL check that is a substring/prefix test or admits localhost/https/0.0.0.0,
        # or a --server tail allowlist that admits any api operation -- agent.list included:
        # the harness never sends it, so it is not allowed.
        serve = ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "0"]
        for argv in (serve + ["--prompt", "x"], serve + ["x"], serve[:-1] + ["4096"],
                     ["opencode", "serve", "--hostname", "0.0.0.0", "--port", "0"],
                     ["opencode", "serve"], ["opencode", "serve", "--stdio"],
                     ["opencode", "--server", "http://127.0.0.1:4096", "api", "session.prompt"],
                     ["opencode", "--server", "http://127.0.0.1:4096", "api", "skill.list", "-d", "x"],
                     ["opencode", "--server", "http://127.0.0.1:4096", "run", "hi"],
                     ["opencode", "--server", "http://127.0.0.1:4096", "api", "agent.list"],
                     ["opencode", "--server", "http://127.0.0.1:4096"],
                     ["opencode", "--server", "http://10.0.0.1:80", "api", "skill.list"],
                     ["opencode", "--server", "http://localhost:4096", "api", "skill.list"],
                     ["opencode", "--server", "https://127.0.0.1:4096", "api", "skill.list"],
                     ["opencode", "--server", "http://127.0.0.1:4096/x", "api", "skill.list"],
                     ["opencode", "--server", "http://127.0.0.1:4096.evil", "api", "skill.list"],
                     ["opencode", "--server", "http://127.0.0.1:0", "api", "skill.list"],
                     ["opencode", "--server", "http://127.0.0.1.evil:1", "api", "skill.list"],
                     ["codex", "--server", "http://127.0.0.1:4096", "api", "skill.list"],
                     # the racing standalone listing is no longer an inventory command
                     ["opencode", "--standalone", "api", "skill.list"]):
            self.assertIsNotNone(ha.refusal(argv), argv)


class TestSafeHome(unittest.TestCase):
    def test_real_home_and_outside_work_are_refused(self):
        with tempfile.TemporaryDirectory() as work:
            work = pathlib.Path(work)
            ha.safe_home(work / "homes" / "h", work)  # inside: fine
            with self.assertRaises(ValueError):
                ha.safe_home(pathlib.Path.home(), work)
            with self.assertRaises(ValueError):
                ha.safe_home(pathlib.Path(tempfile.gettempdir()) / "elsewhere", work)
            with self.assertRaises(ValueError):
                ha.safe_home(work, work)

    def test_a_work_dir_containing_the_real_home_is_refused(self):
        with self.assertRaises(ValueError):
            ha.safe_home(pathlib.Path.home() / "x", pathlib.Path.home().parent)


class TestPureCore(unittest.TestCase):
    def test_redact_replaces_paths_and_secret_shapes(self):
        text = "/w/homes/h/.codex at /w/x token=abc123 password: hunter2"
        out = ha.redact(text, [("/w/homes/h", "$HOME"), ("/w", "$WORK")])
        self.assertEqual(out, "$HOME/.codex at $WORK/x token=REDACTED password: REDACTED")

    def test_trailing_json_after_host_output(self):
        text = 'Added plugin x\nInstalled root: /y\n{\n  "a": {\n    "b": 1\n  }\n}\n'
        self.assertEqual(ha.parse_trailing_json(text), {"a": {"b": 1}})
        self.assertEqual(ha.parse_trailing_json('{\n  "a": 1\n}\n'), {"a": 1})
        with self.assertRaises(ValueError):
            ha.parse_trailing_json("no json here")

    def test_claude_details_parse_and_count_check(self):
        text = ("atlas-orchestrator 4.10.0\n\nComponent inventory\n"
                "  Skills (3)  atlas, atlas-resume,\n              atlas-weave\n"
                "  Agents (2)  a, b\n  Hooks (1)  X\n")
        self.assertEqual(ha.parse_claude_details(text), {"skills": THREE, "agents": ["a", "b"]})
        self.assertEqual(ha.parse_claude_details("x\n  Skills (0)\n  Agents (0)\n"),
                         {"skills": [], "agents": []})
        with self.assertRaises(ValueError):
            ha.parse_claude_details("  Skills (4)  atlas, atlas-resume, atlas-weave\n")
        with self.assertRaises(ValueError):
            ha.parse_claude_details("no inventory\n")

    def test_atlas_names_judge(self):
        self.assertEqual(ha.judge_atlas_names(list(reversed(THREE)))[0], "PASS")
        status, reason = ha.judge_atlas_names(THREE + ["atlas"])
        self.assertEqual(status, "FAIL")
        self.assertIn("duplicate", reason)
        self.assertEqual(ha.judge_atlas_names(THREE + ["grilling"])[0], "FAIL")
        self.assertEqual(ha.judge_atlas_names(THREE[:2])[0], "FAIL")
        self.assertEqual(ha.judge_atlas_names([])[0], "FAIL")

    def test_upstream_uniqueness_judge(self):
        defs = [{"name": "tdd", "source": "up"}, {"name": "grilling", "source": "up"},
                {"name": "atlas", "source": "atlas"}]
        self.assertEqual(ha.judge_upstream_unique(defs, ["tdd", "grilling"])[0], "PASS")
        status, reason, counts = ha.judge_upstream_unique(
            defs + [{"name": "grilling", "source": "atlas"}], ["tdd", "grilling"])
        self.assertEqual((status, counts["grilling"]), ("FAIL", 2))
        self.assertIn("grilling", reason)
        status, reason, counts = ha.judge_upstream_unique(defs, ["tdd", "grilling", "research"])
        self.assertEqual((status, counts["research"]), ("FAIL", 0))

    def test_tree_digest_and_diff(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "a").mkdir()
            (root / "a" / "f").write_text("1")
            (root / "l").symlink_to("a")
            before = ha.tree_digests(root)
            self.assertEqual(set(before), {"a", "a/f", "l"})
            self.assertEqual(before["l"], "L:a")
            (root / "a" / "f").write_text("2")
            (root / "g").write_text("x")
            after = ha.tree_digests(root)
            self.assertEqual(ha.tree_diff(before, after), {"added": ["g"], "changed": ["a/f"], "removed": []})
            self.assertNotEqual(ha.tree_sha256(before), ha.tree_sha256(after))
            self.assertEqual(ha.tree_digests(root / "missing"), {})
            self.assertEqual(set(ha.tree_digests(root, skip=("a",))), {"g", "l"})

    def test_pinned_copy_judge(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            ref = root / "references" / "upstream-skills"
            (ref / "tdd").mkdir(parents=True)
            data = b"tdd body\n"
            (ref / "tdd" / "SKILL.md").write_bytes(data)
            prov = {"skills": [{"name": "tdd", "files": [{"path": "tdd/SKILL.md"}]}],
                    "files": [{"path": "tdd/SKILL.md", "bytes": len(data),
                               "sha256": hashlib.sha256(data).hexdigest()}]}
            (ref / "provenance.json").write_text(json.dumps(prov))
            pinned = (ref / "provenance.json").read_bytes()
            self.assertEqual(ha.judge_pinned_copy(root, pinned)[0], "PASS")
            (ref / "tdd" / "SKILL.md").write_bytes(b"edited\n")
            status, reason, _ = ha.judge_pinned_copy(root, pinned)
            self.assertEqual(status, "FAIL")
            self.assertIn("tdd/SKILL.md", reason)
            # A provenance file that differs from the pinned one is never self-certifying.
            (ref / "tdd" / "SKILL.md").write_bytes(data)
            (ref / "provenance.json").write_text(json.dumps(prov) + " ")
            self.assertEqual(ha.judge_pinned_copy(root, pinned)[0], "FAIL")
            self.assertEqual(ha.judge_pinned_copy(root / "nothing", pinned)[0], "FAIL")

    def test_combine_is_worst_first(self):
        self.assertEqual(ha.combine(["PASS", "PASS"]), "PASS")
        self.assertEqual(ha.combine(["PASS", "NOT_RUN"]), "NOT_RUN")
        self.assertEqual(ha.combine(["NOT_RUN", "FAIL", "PASS"]), "FAIL")
        self.assertEqual(ha.combine([]), "NOT_RUN")

    def test_check_rejects_unknown_status(self):
        with self.assertRaises(ValueError):
            ha.make_check("x", "codex", "upgrade", "MAYBE", "r")
        check = ha.make_check("x", "codex", "upgrade", "PASS", "r")
        self.assertEqual(sorted(check), ["commands", "criterion", "evidence", "host", "id", "reason", "status"])

    def test_opencode_scan_emulation(self):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            skill = home / ".config" / "opencode" / "skills" / "atlas"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: atlas\ndescription: x\n---\nbody\n")
            other = home / ".agents" / "skills" / "tdd"
            other.mkdir(parents=True)
            (other / "SKILL.md").write_text("---\nname: tdd\n---\n")
            names = sorted(r["name"] for r in ha.opencode_scan(home, home / "proj"))
            self.assertEqual(names, ["atlas", "tdd"])


class _FakeHosts(unittest.TestCase):
    """A work dir, a fake candidate source with a fake atlasctl, and fake host tools."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = pathlib.Path(self.tmp.name)
        self.real = self.work / "real"
        self.src = self.work / "src"
        _script(self.src / "scripts" / "atlasctl.py", """
            import json, os, pathlib, sys
            args = sys.argv[1:]
            home = pathlib.Path(args[args.index("--home") + 1])
            marker = pathlib.Path(__file__).resolve().parents[2] / "fake_skills"
            skills = (marker.read_text() if marker.is_file() else "atlas,atlas-resume,atlas-weave").split(",")
            dest = home / ".gemini" / "config" / "plugins" / "atlas-orchestrator"
            for s in skills:
                (dest / "skills" / s).mkdir(parents=True, exist_ok=True)
            print(json.dumps({"status": "installed", "prune": {"status": "ok", "removed": [], "unowned": []}}, indent=2))
            """)

    def tool(self, name, body):
        return _script(self.real / name, body)

    def ctx(self, tools):
        return ha.Context(work=self.work, repo=self.work, candidate="c" * 40, baseline="b" * 40,
                          candidate_src=self.src, baseline_src=self.src, tools=tools,
                          python=sys.executable)


class TestRunnerAndWrapper(_FakeHosts):
    def test_command_record_and_nested_refusal_is_logged(self):
        agy = self.tool("agy", "import sys; print('agy', *sys.argv[1:])\n")
        ctx = self.ctx({"agy": str(agy)})
        runner = ha.Runner(ctx, "t")
        rec = runner.run(["agy", "--version"])
        self.assertEqual(rec["exit"], 0)
        self.assertEqual(rec["stdout_sha256"], hashlib.sha256(b"agy --version\n").hexdigest())
        self.assertIn("agy --version", rec["excerpt"])
        # The wrapper itself refuses a model turn, whoever asks for it (an installer,
        # say): it is what every host command on the harness PATH resolves to.
        refused = subprocess.run(["agy", "-p", "hello"], env=runner.env(), capture_output=True)
        self.assertEqual(refused.returncode, ha.REFUSED_EXIT)
        # The harness's own call is attributed once (to the harness); only what another
        # program started through the wrapper is reported as nested.
        nested = runner.nested()
        self.assertEqual([n["exit"] for n in nested], [ha.REFUSED_EXIT])
        self.assertTrue(nested[0]["refused"])
        self.assertEqual(nested[0]["argv"], ["agy", "-p", "hello"])

    def test_an_installer_touching_another_host_is_a_fail(self):
        own = {"via": "wrapper", "argv": ["claude", "plugin", "update", "x"]}
        other = {"via": "wrapper", "argv": ["codex", "plugin", "add", "atlas-orchestrator@atlas-orchestrator"]}
        harness = {"via": "harness", "argv": ["codex", "--version"]}
        self.assertEqual(ha._only_own_host([own, harness], "claude-code", "x")["status"], "PASS")
        sub = ha._only_own_host([own, other], "claude-code", "rollback")
        self.assertEqual(sub["status"], "FAIL")
        self.assertIn("codex plugin add", sub["reason"])
        self.assertEqual(ha._only_own_host([{"via": "wrapper", "argv": ["agy", "plugin", "list"]}],
                                           "antigravity", "x")["status"], "PASS")

    def test_the_harness_never_starts_a_refused_command(self):
        ctx = self.ctx({})
        with self.assertRaises(ValueError):
            ha.Runner(ctx, "t").run(["claude", "-p", "x"])

    def test_environment_is_minimal_and_home_scoped(self):
        env_dump = self.tool("agy", "import json, os; print(json.dumps(dict(os.environ)))\n")
        runner = ha.Runner(self.ctx({"agy": str(env_dump)}), "t")
        rec = runner.run(["agy", "--version"])
        env = json.loads(rec["raw_stdout"])
        self.assertEqual(env["HOME"], str(runner.home))
        self.assertTrue(env["PATH"].startswith(str(self.work / "bin") + ":"))
        self.assertNotIn(".local/bin", env["PATH"])
        self.assertTrue(str(runner.home).startswith(str(self.work)))
        for key in env:
            self.assertIn(key, ha.ENV_KEYS + ("ATLAS_ACCEPT_LOG", "ATLAS_ACCEPT_REAL", "PWD", "SHLVL", "_"), key)

    def test_timeout_is_recorded(self):
        slow = self.tool("agy", "import time; time.sleep(30)\n")
        rec = ha.Runner(self.ctx({"agy": str(slow)}), "t").run(["agy", "--version"], timeout=1)
        self.assertTrue(rec["timed_out"])
        self.assertIsNone(rec["exit"])


AGY_FAKE = """
    import json, os, pathlib, sys
    home = pathlib.Path(os.environ["HOME"])
    args = sys.argv[1:]
    if args[:2] == ["plugin", "list"]:
        out = []
        root = home / ".gemini" / "config" / "plugins"
        for p in sorted(root.iterdir()) if root.is_dir() else []:
            out.append({"name": p.name, "path": str(p),
                        "skills": sorted(s.name for s in (p / "skills").iterdir())})
        print(json.dumps(out))
    elif args[:2] == ["plugin", "validate"]:
        print(json.dumps({"findings": []}))
    elif args == ["--version"]:
        print("9.9.9")
"""


#: A fake ``opencode`` replaying the race measured on 2.2.5: ``serve`` prints its loopback
#: URL and keeps running (with a child, as the real server keeps its stdio worker); each
#: ``--server URL api skill.list`` returns the next snapshot of the scenario file beside it and
#: answers 401 unless ``OPENCODE_PASSWORD`` matches the server's password. A ``"SCAN"``
#: snapshot lists the builtins plus every skill directory OpenCode's plugins would read
#: (config ``skills``, the home and project ``.agents/skills``) as they are on disk now.
#: ``serve`` modes: "ok", "silent" (never prints a URL), "exit" (prints, then exits 3) and
#: "eof" (closes stdout and exits 0 without a URL).
OPENCODE_FAKE = """
    import hashlib, json, os, pathlib, subprocess, sys, time
    here = pathlib.Path(__file__).resolve().parent
    home = pathlib.Path(os.environ["HOME"])
    scenario = json.loads((here / "oc_scenario.json").read_text())
    state = here / "oc_state"
    state.mkdir(exist_ok=True)
    args = sys.argv[1:]
    digest = lambda v: hashlib.sha256(v.encode()).hexdigest()
    if args[:1] == ["serve"]:
        (state / "pw.sha").write_text(digest(os.environ.get("OPENCODE_SERVER_PASSWORD", "")))
        (state / "env.keys").write_text(" ".join(sorted(os.environ)))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        (state / "pids").write_text("%d %d" % (os.getpid(), child.pid))
        if scenario.get("serve") == "eof":
            child.kill(); child.wait(); sys.exit(0)
        if scenario.get("serve") != "silent":
            print("server listening on http://127.0.0.1:4096", flush=True)
        if scenario.get("serve") == "exit":
            sys.exit(3)
        time.sleep(120)
    elif args[:1] == ["--server"] and args[2:] == ["api", "skill.list"]:
        if digest(os.environ.get("OPENCODE_PASSWORD", "")) != (state / "pw.sha").read_text():
            print(json.dumps({"_tag": "UnauthorizedError"})); sys.exit(1)
        polls = state / "polls"
        n = int(polls.read_text()) + 1 if polls.is_file() else 1
        polls.write_text(str(n))
        snaps = scenario["snapshots"]
        data = []
        snap = snaps[min(n, len(snaps)) - 1]
        if snap == "SCAN":
            snap = ["browser", "opencode", "report"]
            for root in (home / ".config" / "opencode" / "skills", home / ".agents" / "skills",
                         pathlib.Path.cwd() / ".agents" / "skills"):
                snap += [p.name for p in sorted(root.glob("*")) if (p / "SKILL.md").is_file()]
        for name in snap:
            if isinstance(name, dict):  # a raw row, passed through as the server would
                data.append(name)
                continue
            path = "/builtin/%s.md" % name
            for root in (home / ".config" / "opencode" / "skills", home / ".agents" / "skills",
                         home / "project" / ".agents" / "skills"):
                if (root / name).is_dir():
                    path = str(root / name / "SKILL.md")
            data.append({"id": name, "name": name, "path": path})
        print(json.dumps({"location": {"directory": os.getcwd()}, "data": data}))
    elif args[-1:] == ["agents"]:
        print("[]")
    else:
        print("2.2.5")
"""

BUILTINS = ["browser", "opencode", "report"]
READY = sorted(BUILTINS + THREE + ["acceptance-control", "acceptance-control-compat"])
#: the config source loaded, the compatibility source not yet (no compat sentinel)
CONFIG_ONLY = sorted(BUILTINS + THREE + ["acceptance-control"])


def _opencode_scenario(real: pathlib.Path, snapshots, serve="ok"):
    real.mkdir(parents=True, exist_ok=True)
    (real / "oc_scenario.json").write_text(json.dumps({"snapshots": snapshots, "serve": serve}))


def _alive(pid: int) -> bool:
    """A pid that exists and is not a zombie (an orphan awaiting init counts as gone)."""
    try:
        fields = pathlib.Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()
    except OSError:
        return False
    return fields[0] != "Z"


class TestOpenCodeServedSkillList(_FakeHosts):
    """OpenCode 2.2.5 answers a standalone skill.list before its skill plugins load (measured:
    ``data: []``, not even the builtins), so the harness serves on loopback and polls."""

    def runner(self, snapshots, serve="ok"):
        _opencode_scenario(self.real, snapshots, serve)
        oc = self.tool("opencode", OPENCODE_FAKE)
        runner = ha.Runner(self.ctx({"opencode": str(oc)}), "oc")
        ha.seed_control(runner.home, "opencode")
        return runner

    def pids(self):
        return [int(p) for p in (self.real / "oc_state" / "pids").read_text().split()]

    def assertReaped(self):
        deadline = time.monotonic() + 5
        while any(_alive(p) for p in self.pids()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual([p for p in self.pids() if _alive(p)], [])

    def polls(self):
        return int((self.real / "oc_state" / "polls").read_text())

    def test_measured_partial_snapshots_wait_for_every_sentinel_and_two_agreeing_polls(self):
        # killed by: accepting the first non-empty list (poll 2), or accepting once the
        # sentinels appear without a second agreeing snapshot (poll 4). (Which sentinels
        # inventory() asks for is pinned at its call site by
        # test_clean_install_host_inventory_passes_on_exactly_three_atlas_skills.)
        runner = self.runner([[], BUILTINS, sorted(BUILTINS + ["acceptance-control-compat"]),
                              READY, READY])
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=20, interval=0.01)
        self.assertEqual(why, "")
        self.assertEqual(sorted(d["id"] for d in data), READY)
        self.assertEqual(self.polls(), 5)
        self.assertEqual(records[-1]["excerpt"], "listed: " + ", ".join(READY))
        self.assertReaped()

    def test_records_are_deterministic_no_port_and_no_poll_count(self):
        # killed by: recording the random port in an argv or excerpt (the server's URL or the
        # client's --server), or a poll count in the accepted excerpt or the failure reason.
        runner = self.runner([[], BUILTINS, READY, READY])
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=20, interval=0.01)
        self.assertEqual(why, "")
        self.assertNotIn("4096", json.dumps(records))
        self.assertEqual(records[-1]["argv"], ["opencode", "--server", "http://127.0.0.1:$PORT",
                                               "api", "skill.list"])
        self.assertIn("listening on http://127.0.0.1:$PORT", records[0]["excerpt"])
        self.assertNotIn("poll", records[-1]["excerpt"])
        self.assertReaped()
        runner = self.runner([BUILTINS])
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL,), deadline=0.6, interval=0.05)
        self.assertIsNone(data)
        self.assertNotRegex(why, r"[0-9]+ polls?")
        self.assertNotIn("4096", json.dumps(records) + why)
        self.assertReaped()

    def test_a_config_source_without_the_compat_source_is_not_ready(self):
        # killed by: a readiness check (skill_list_ready) that tests only the first sentinel
        # it is given. It does NOT pin which sentinels inventory() passes -- see
        # test_clean_install_host_inventory_passes_on_exactly_three_atlas_skills.
        runner = self.runner([CONFIG_ONLY])
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=1.0, interval=0.05)
        self.assertIsNone(data)
        self.assertIn("not stably listed", why)
        self.assertIn(ha.CONTROL_SKILL_COMPAT, why)
        self.assertReaped()

    def test_the_server_password_reaches_only_the_two_children(self):
        # killed by: a fixed/empty password (the fake answers 401), putting the environment
        # (and so the password) on any child's argv -- e.g. as `/usr/bin/env -i K=V ...`
        # arguments, readable in /proc/PID/cmdline -- or writing it into a record or the log.
        runner = self.runner([READY, READY])
        argvs = []
        real_popen = subprocess.Popen

        def spy(args, *a, **kw):
            argvs.append([str(x) for x in args])
            return real_popen(args, *a, **kw)
        with mock.patch.object(ha.secrets, "token_urlsafe", return_value="pw-SENTINEL-4f1c"), \
                mock.patch.object(ha.subprocess, "Popen", side_effect=spy):
            records, data, why = runner.opencode_skill_list(
                "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=20, interval=0.01)
        self.assertEqual(why, "")
        self.assertGreaterEqual(len(argvs), 3)  # the server and at least two polls
        self.assertNotIn("pw-SENTINEL-4f1c", json.dumps(argvs))
        self.assertEqual((self.real / "oc_state" / "pw.sha").read_text(),
                         hashlib.sha256(b"pw-SENTINEL-4f1c").hexdigest())
        self.assertNotIn("pw-SENTINEL-4f1c", json.dumps(records))
        self.assertNotIn("pw-SENTINEL-4f1c", runner.log.read_text())
        self.assertNotIn("OPENCODE_PASSWORD", (self.real / "oc_state" / "env.keys").read_text().split())
        self.assertReaped()

    def test_the_harness_stop_is_recorded_as_intentional_and_nested_is_drained(self):
        # killed by: recording the SIGTERM status as the server's exit, or leaving the
        # serve wrapper's late log line for a later nested() to report.
        runner = self.runner([READY, READY])
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=20, interval=0.01)
        serve = records[0]
        self.assertEqual(serve["argv"], ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "0"])
        self.assertIsNone(serve["exit"])
        self.assertIn("intentional stop", serve["excerpt"])
        self.assertIn("http://127.0.0.1:$PORT", serve["excerpt"])
        self.assertEqual(sorted(serve), sorted(ha.COMMAND_KEYS))
        self.assertEqual(runner.nested(), [])
        self.assertReaped()

    def test_a_server_that_never_reports_its_url_times_out_and_is_reaped(self):
        # killed by: an unbounded blocking readline on the server's stdout.
        runner = self.runner([READY], serve="silent")
        start = time.monotonic()
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=1.0, interval=0.05)
        self.assertLess(time.monotonic() - start, 15)
        self.assertIsNone(data)
        self.assertIn("no loopback URL", why)
        self.assertFalse((self.real / "oc_state" / "polls").exists())
        self.assertReaped()

    def test_a_server_that_exits_on_its_own_is_a_failure_with_its_status(self):
        # killed by: calling an early exit an intentional stop.
        runner = self.runner([[]], serve="exit")
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=5.0, interval=0.05)
        self.assertIsNone(data)
        self.assertEqual(records[0]["exit"], 3)
        self.assertNotIn("intentional stop", records[0]["excerpt"])
        self.assertIn("exited", why)
        self.assertReaped()

    def test_a_server_that_closes_stdout_without_a_url_is_not_waited_out(self):
        # killed by: treating the reader's EOF marker as "no line yet" (the wait would run
        # to the deadline instead of ending at EOF).
        runner = self.runner([READY], serve="eof")
        start = time.monotonic()
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL,), deadline=8.0, interval=0.05)
        self.assertLess(time.monotonic() - start, 6.0)
        self.assertIsNone(data)
        self.assertNotIn("not stably listed", why)
        self.assertFalse((self.real / "oc_state" / "polls").exists())
        self.assertReaped()

    def test_a_server_that_cannot_start_is_a_reason_not_a_crash(self):
        # killed by: letting the OSError from Popen escape opencode_skill_list.
        runner = self.runner([READY])
        with mock.patch.object(ha.subprocess, "Popen", side_effect=OSError("exec format error")):
            records, data, why = runner.opencode_skill_list(
                "opencode", (ha.CONTROL_SKILL,), deadline=1.0, interval=0.05)
        self.assertIsNone(data)
        self.assertEqual(len(records), 1)
        self.assertIsNone(records[0]["exit"])
        self.assertIn("cannot start", records[0]["excerpt"])
        self.assertIn("cannot start", why)

    def test_the_server_stdout_pipe_is_closed(self):
        # killed by: leaving proc.stdout open after the reader thread is joined (an unclosed
        # file -- a ResourceWarning under `python3 -X dev`).
        runner = self.runner([READY, READY])
        opened = []
        real_popen = subprocess.Popen

        def spy(args, *a, **kw):
            proc = real_popen(args, *a, **kw)
            opened.append(proc)
            return proc
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            with mock.patch.object(ha.subprocess, "Popen", side_effect=spy):
                records, data, why = runner.opencode_skill_list(
                    "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=20, interval=0.01)
            del opened[1:]  # the polls ran through communicate(), which closes its pipes
            serve = opened.pop()
            self.assertTrue(serve.stdout.closed)
            del serve
            gc.collect()
        self.assertEqual(why, "")
        self.assertEqual([str(w.message) for w in caught if issubclass(w.category, ResourceWarning)], [])
        self.assertReaped()

    def test_the_process_group_is_reaped_when_polling_raises(self):
        # killed by: stopping the server outside a finally block.
        runner = self.runner([READY])
        with mock.patch.object(runner, "run", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                runner.opencode_skill_list("opencode", (ha.CONTROL_SKILL,), deadline=5.0, interval=0.01)
        self.assertReaped()

    def test_rows_are_keyed_by_name_or_id_exactly_as_the_definitions_are(self):
        # killed by: keying readiness on id before name (the compat sentinel below is
        # listed by name with a different id, so it would never be seen), or emitting
        # "None" for a row with neither.
        rows = [{"name": n, "id": n} for n in CONFIG_ONLY]
        rows += [{"name": ha.CONTROL_SKILL_COMPAT, "id": "skill-7f3a"}, {"id": None, "name": None}]
        runner = self.runner([rows, rows])
        records, data, why = runner.opencode_skill_list(
            "opencode", (ha.CONTROL_SKILL, ha.CONTROL_SKILL_COMPAT), deadline=5.0, interval=0.01)
        self.assertEqual(why, "")
        self.assertEqual(records[-1]["excerpt"], "listed: " + ", ".join(READY))
        self.assertReaped()

    def test_seed_control_never_writes_the_protected_upstream_dir(self):
        # killed by: seeding the compat sentinel under HOME/.agents/skills (the protected
        # upstream snapshot) instead of the project's .agents/skills.
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            ha.seed_control(home, "opencode")
            self.assertTrue((home / "project" / ".agents" / "skills" / ha.CONTROL_SKILL_COMPAT / "SKILL.md").is_file())
            self.assertTrue((home / ".config" / "opencode" / "skills" / ha.CONTROL_SKILL / "SKILL.md").is_file())
            self.assertFalse((home / ".agents").exists())

    def test_clean_install_host_inventory_passes_on_exactly_three_atlas_skills(self):
        # killed by: inventory() passing only (CONTROL_SKILL,) -- the config-only snapshot
        # is listed twice before READY, so it would be accepted and skill_list_names would
        # lack the compat sentinel; reading it before the sentinels are listed (the
        # builtins-only poll lacks the three); keying names on id before name or emitting
        # "None"; or leaving the serve record out of the check's commands.
        _script(self.src / "scripts" / "atlasctl.py", """
            import json, pathlib, sys
            args = sys.argv[1:]
            home = pathlib.Path(args[args.index("--home") + 1])
            managed = home / ".local" / "share" / "atlas-orchestrator" / "current"
            for s in ("atlas", "atlas-resume", "atlas-weave"):
                src = managed / "runtimes" / "opencode" / "skill" / s
                src.mkdir(parents=True, exist_ok=True)
                (src / "SKILL.md").write_text("---\\nname: %s\\ndescription: x\\n---\\nx\\n" % s)
                link = home / ".config" / "opencode" / "skills" / s
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(src)
            print(json.dumps({"status": "installed", "prune": {"status": "ok", "removed": [], "unowned": []}}, indent=2))
            """)
        odd = READY + [{"id": None, "name": None}]
        _opencode_scenario(self.real, [[], BUILTINS, CONFIG_ONLY, CONFIG_ONLY, odd, odd])
        oc = self.tool("opencode", OPENCODE_FAKE)
        check = ha.check_clean_install(self.ctx({"opencode": str(oc)}), "opencode")
        host = [s for s in check["evidence"]["subchecks"] if s["name"] == "host inventory"]
        self.assertEqual(host[0]["status"], "PASS", host[0]["reason"])
        atlas = [d["name"] for d in check["evidence"]["definitions"] if d["atlas"]]
        self.assertEqual(sorted(atlas), THREE)
        self.assertEqual(check["evidence"]["skill_list_names"], READY)
        self.assertNotIn(None, [d["name"] for d in check["evidence"]["definitions"]])
        serve = [c for c in check["commands"] if c["argv"][1:2] == ["serve"]]
        self.assertEqual(len(serve), 1)
        self.assertNotIn(str(self.work), json.dumps(check["commands"]))


class TestOpenCodeReadiness(unittest.TestCase):
    """The pure readiness rule and the key both readiness and judging use."""

    def test_ready_needs_every_sentinel_and_an_agreeing_previous_poll(self):
        # killed by: dropping any one of the three conjuncts.
        s = ("a", "b")
        self.assertTrue(ha.skill_list_ready(["a", "b", "x"], ["a", "b", "x"], s))
        self.assertFalse(ha.skill_list_ready(None, ["a", "b"], s))          # first poll
        self.assertFalse(ha.skill_list_ready(["a", "b"], ["a", "b", "x"], s))  # still loading
        self.assertFalse(ha.skill_list_ready(["a", "x"], ["a", "x"], s))    # b never listed
        self.assertFalse(ha.skill_list_ready(["b", "x"], ["b", "x"], s))    # a never listed
        self.assertFalse(ha.skill_list_ready([], [], s))

    def test_skill_key_is_name_then_id_and_never_none(self):
        # killed by: id before name, str(None) for a row with neither, or keeping non-dicts.
        rows = [{"name": "b", "id": "x"}, {"id": "a"}, {"name": None, "id": None}, {}, "junk"]
        self.assertEqual(ha.skill_ids(rows), ["a", "b"])
        self.assertEqual(ha.skill_key({"name": "n", "id": "i"}), "n")
        self.assertIsNone(ha.skill_key({"name": "", "id": None}))


class TestStopGroup(unittest.TestCase):
    def test_a_server_that_ignores_sigterm_is_killed(self):
        # killed by: stopping with SIGTERM alone (the wait would never end).
        proc = subprocess.Popen(
            [sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
             "print('ready', flush=True); time.sleep(60)"],
            stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.stdout.readline()  # the handler is installed
        proc.stdout.close()
        result = []
        worker = threading.Thread(target=lambda: result.append(ha._stop_group(proc, grace=0.3)),
                                  daemon=True)
        worker.start()
        worker.join(15)
        self.assertFalse(worker.is_alive(), "_stop_group never returned")
        self.assertEqual(result, [True])
        self.assertEqual(proc.returncode, -signal.SIGKILL)


#: A fake atlasctl for the lifecycle: ``apply`` links the three skills from the managed
#: checkout into the OpenCode config (idempotent), ``plan``/``rollback`` change nothing.
LIFECYCLE_ATLASCTL = """
    import json, pathlib, sys
    args = sys.argv[1:]
    home = pathlib.Path(args[args.index("--home") + 1])
    managed = home / ".local" / "share" / "atlas-orchestrator" / "current"
    if args[0] == "apply":
        for s in ("atlas", "atlas-resume", "atlas-weave"):
            src = managed / "runtimes" / "opencode" / "skill" / s
            src.mkdir(parents=True, exist_ok=True)
            (src / "SKILL.md").write_text("---\\nname: %s\\ndescription: x\\n---\\nx\\n" % s)
            link = home / ".config" / "opencode" / "skills" / s
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.is_symlink():
                link.symlink_to(src)
    print(json.dumps({"status": "ok", "prune": {"status": "ok", "removed": [], "unowned": []}}, indent=2))
"""


class TestOpenCodeLifecycle(_FakeHosts):
    def test_lifecycle_inventories_see_the_seeded_sentinels(self):
        # killed by: run_lifecycle not seeding the control skills -- every OpenCode inventory
        # (v4.10.0, post-upgrade, post-rollback) would wait out the deadline and FAIL.
        _script(self.src / "scripts" / "atlasctl.py", LIFECYCLE_ATLASCTL)
        up = self.src / "references" / "upstream-skills"
        (up / "tdd").mkdir(parents=True)
        (up / "tdd" / "SKILL.md").write_text("---\nname: tdd\ndescription: x\n---\nx\n")
        (up / "LICENSE").write_text("MIT\n")
        (up / "provenance.json").write_text(json.dumps({"skills": [{"name": "tdd"}], "files": []}))
        _opencode_scenario(self.real, ["SCAN"])
        oc = self.tool("opencode", OPENCODE_FAKE)
        with mock.patch.object(ha, "OPENCODE_READY_DEADLINE", 3.0), \
                mock.patch.object(ha, "OPENCODE_POLL_INTERVAL", 0.01):
            checks = ha.run_lifecycle(self.ctx({"opencode": str(oc)}), "opencode")
        subs = {c["criterion"]: {s["name"]: s for s in c["evidence"]["subchecks"]} for c in checks}
        post = subs["upgrade"]["post-upgrade host inventory"]
        self.assertEqual(post["status"], "PASS", post["reason"])
        coexist = subs["upstream-coexistence"]["one definition per upstream name (host inventory)"]
        self.assertEqual(coexist["status"], "PASS", coexist["reason"])
        restored = subs["rollback"]["v4.10.0 Atlas inventory restored"]
        self.assertEqual(restored["status"], "PASS", restored["reason"])
        served = [c for c in checks[0]["commands"] + checks[2]["commands"] if c["argv"][1:2] == ["serve"]]
        self.assertEqual(len(served), 3)


class TestCleanInstallStatuses(_FakeHosts):
    def test_pass_with_exactly_three_skills(self):
        ctx = self.ctx({"agy": str(self.tool("agy", AGY_FAKE))})
        check = ha.check_clean_install(ctx, "antigravity")
        self.assertEqual(check["status"], "PASS", check["reason"])
        self.assertTrue(check["commands"])
        for cmd in check["commands"]:
            self.assertEqual(sorted(cmd), sorted(ha.COMMAND_KEYS))
            self.assertNotIn(str(self.work), json.dumps(cmd))

    def test_fail_with_an_extra_atlas_skill(self):
        ctx = self.ctx({"agy": str(self.tool("agy", AGY_FAKE))})
        (self.work / "fake_skills").write_text("atlas,atlas-resume,atlas-weave,grilling")
        check = ha.check_clean_install(ctx, "antigravity")
        self.assertEqual(check["status"], "FAIL")
        self.assertIn("grilling", check["reason"])

    def test_not_run_when_the_host_cli_is_absent(self):
        check = ha.check_clean_install(self.ctx({}), "antigravity")
        self.assertEqual(check["status"], "NOT_RUN")
        self.assertIn("not installed", check["reason"])

    def test_opencode_whose_server_never_lists_the_sentinels_fails_host_inventory(self):
        # killed by: reporting a silent host as NOT_RUN/PASS, or upgrading the criterion.
        _opencode_scenario(self.real, [["browser", "opencode", "report"]])
        oc = self.tool("opencode", OPENCODE_FAKE)
        with mock.patch.object(ha, "OPENCODE_READY_DEADLINE", 1.5):
            check = ha.check_clean_install(self.ctx({"opencode": str(oc)}), "opencode")
        host = [s for s in check["evidence"]["subchecks"] if s["name"] == "host inventory"]
        self.assertEqual(host[0]["status"], "FAIL")
        self.assertIn("not stably listed", host[0]["reason"])
        self.assertIn(ha.CONTROL_SKILL, host[0]["reason"])
        self.assertEqual(check["status"], "FAIL")


class TestOwnerVmAndRecords(unittest.TestCase):
    def test_fixture_checks_are_owner_vm(self):
        checks = ha.owner_vm_checks("codex")
        self.assertEqual([c["criterion"] for c in checks], [c for c, _ in ha.FIXTURES])
        self.assertEqual({c["status"] for c in checks}, {"OWNER-VM"})

    def test_record_and_matrix(self):
        checks = [ha.make_check("codex/clean-install", "codex", "clean-install", "PASS", "ok"),
                  ha.make_check("codex/upgrade/a", "codex", "upgrade", "PASS", "ok"),
                  ha.make_check("codex/upgrade/b", "codex", "upgrade", "FAIL", "bad")] \
            + ha.owner_vm_checks("codex")
        record = ha.build_record("codex", "c" * 40, "b" * 40, {"codex": "1"}, checks)
        self.assertEqual(record["criteria"]["upgrade"]["status"], "FAIL")
        self.assertEqual(record["criteria"]["rollback"]["status"], "NOT_RUN")
        self.assertEqual(record["criteria"]["fixture-scoped-task"]["status"], "OWNER-VM")
        text = ha.render_matrix({"codex": record})
        self.assertIn("[FAIL](codex.json)", text)
        self.assertIn("c" * 40, text)
        with self.assertRaises(ValueError):
            ha.render_matrix({"codex": record, "opencode": dict(record, atlas_commit="d" * 40, host="opencode")})

    def test_matrix_cli_regenerates_from_records(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d)
            record = ha.build_record("codex", "c" * 40, "b" * 40, {}, ha.owner_vm_checks("codex"))
            (out / "codex.json").write_text(json.dumps(record))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ha.main(["matrix", "--out", str(out)]), 0)
            self.assertIn("OWNER-VM", (out / "matrix.md").read_text())


FULL = "8" * 40
OTHER = "6" * 40


def _install(host: str, commit: str = FULL) -> dict:
    return ha.build_record(host, commit, "b" * 40, {}, ha.owner_vm_checks(host))


def _owner_vm(host: str, commit: str = FULL, statuses: dict | None = None) -> dict:
    statuses = statuses or {}
    criteria = {crit: {"status": statuses.get(crit, "PASS"), "reason": "r-%s" % crit,
                       "checks": ["%s/%s" % (host, crit)]} for crit, _ in ha.FIXTURES}
    return {"schema": 1, "kind": "b10-owner-vm-fixtures", "host": host, "atlas_commit": commit,
            "criteria": criteria, "checks": []}


class TestOwnerVmFixtureRows(unittest.TestCase):
    """#49: fixture rows come from owner-VM records of the SAME Atlas commit, or stay OWNER-VM."""

    def _tree(self, d: str, install: dict, owner: dict) -> pathlib.Path:
        out = pathlib.Path(d)
        for host, rec in install.items():
            (out / ("%s.json" % host)).write_text(json.dumps(rec))
        for (short, host), rec in owner.items():
            path = out / "owner-vm" / short / ("%s.json" % host)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rec if isinstance(rec, str) else json.dumps(rec))
        return out

    def _matrix(self, install: dict, owner: dict) -> str:
        with tempfile.TemporaryDirectory() as d:
            out = self._tree(d, install, owner)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ha.main(["matrix", "--out", str(out)]), 0)
            return (out / "matrix.md").read_text()

    @staticmethod
    def _row(text: str, title: str) -> str:
        return next(line for line in text.splitlines() if line.startswith("| %s |" % title))

    def test_matching_sha_fills_and_links_cells(self):
        # killed by: render ignoring owner_vm (cells stay [OWNER-VM](codex.json)).
        text = self._matrix({"codex": _install("codex")}, {("8888888", "codex"): _owner_vm("codex")})
        row = self._row(text, "one successful scoped task")
        self.assertIn("[PASS](owner-vm/8888888/codex.json)", row)
        self.assertNotIn("OWNER-VM", row)

    def test_status_values_carried_exactly(self):
        # killed by: mapping any non-PASS owner-VM status to OWNER-VM / combine()-ing it away.
        rec = _owner_vm("codex", statuses={"fixture-failing-check": "FAIL",
                                           "fixture-unavailable-capability": "NOT_RUN"})
        text = self._matrix({"codex": _install("codex")}, {("8888888", "codex"): rec})
        self.assertIn("[FAIL](owner-vm/8888888/codex.json)", self._row(text, "one failing check"))
        self.assertIn("[NOT_RUN](owner-vm/8888888/codex.json)",
                      self._row(text, "one unavailable-capability case"))
        self.assertIn("[PASS](owner-vm/8888888/codex.json)",
                      self._row(text, "one interrupted-then-resumed run"))
        # the record's own reason for a non-PASS fixture reaches the reasons section
        self.assertIn("r-fixture-failing-check", text)
        self.assertIn("r-fixture-unavailable-capability", text)

    def test_missing_record_stays_owner_vm_with_reason(self):
        # killed by: dropping the "no owner-VM record at <sha>" reason.
        text = self._matrix({"codex": _install("codex"), "opencode": _install("opencode")},
                            {("8888888", "codex"): _owner_vm("codex")})
        self.assertIn("[OWNER-VM](opencode.json)", self._row(text, "one successful scoped task"))
        self.assertIn("no owner-VM record at 8888888", text)

    def test_record_for_another_sha_is_never_used(self):
        # A record under another commit's directory is not looked at; a record whose
        # atlas_commit differs is ignored even under the matching directory (fail-closed).
        # killed by: picking the newest/any owner-vm dir, or trusting the dir name alone.
        text = self._matrix({"codex": _install("codex"), "opencode": _install("opencode")},
                            {("6666666", "codex"): _owner_vm("codex", OTHER),
                             ("8888888", "opencode"): _owner_vm("opencode", OTHER)})
        self.assertNotIn("owner-vm/6666666", text)
        self.assertNotIn("](owner-vm/8888888/opencode.json)", self._row(text, "one failing check"))
        self.assertIn("[OWNER-VM](codex.json)", self._row(text, "one failing check"))
        self.assertIn("[OWNER-VM](opencode.json)", self._row(text, "one failing check"))
        self.assertIn("no owner-VM record at 8888888", text)
        self.assertIn("names Atlas commit %s, not %s" % (OTHER, FULL), text)

    def test_wrong_host_or_kind_or_bad_json_is_ignored(self):
        # killed by: dropping the host / kind checks or crashing on a corrupt record.
        wrong_host = _owner_vm("codex")
        wrong_host["host"] = "opencode"
        wrong_kind = dict(_owner_vm("opencode"), kind="b10-install-lifecycle")
        text = self._matrix({h: _install(h) for h in ("codex", "opencode", "antigravity")},
                            {("8888888", "codex"): wrong_host, ("8888888", "opencode"): wrong_kind,
                             ("8888888", "antigravity"): "{not json"})
        row = self._row(text, "one successful scoped task")
        self.assertEqual(row.count("[OWNER-VM]"), 3)
        self.assertNotIn("owner-vm/8888888", row)

    def test_unknown_status_is_not_carried(self):
        # killed by: copying an arbitrary status string into a cell.
        rec = _owner_vm("codex", statuses={"fixture-scoped-task": "GREEN"})
        text = self._matrix({"codex": _install("codex")}, {("8888888", "codex"): rec})
        self.assertNotIn("GREEN](", text)
        self.assertIn("[OWNER-VM](codex.json)", self._row(text, "one successful scoped task"))

    def test_same_sha_statement(self):
        # killed by: a same-SHA verdict that ignores the fixture rows.
        hosts = list(ha.HOSTS)
        all_owner = {("8888888", h): _owner_vm(h) for h in hosts}
        text = self._matrix({h: _install(h) for h in hosts}, all_owner)
        self.assertIn("All four host rows use one Atlas SHA (#49): **yes**", text)
        del all_owner[("8888888", "opencode")]
        text = self._matrix({h: _install(h) for h in hosts}, all_owner)
        self.assertIn("All four host rows use one Atlas SHA (#49): **no**", text)
        self.assertIn("OpenCode", text.split("one Atlas SHA (#49)")[1].split("\n\n")[0])
        # fewer than four hosts can never be "yes"
        text = self._matrix({"codex": _install("codex")}, {("8888888", "codex"): _owner_vm("codex")})
        self.assertIn("All four host rows use one Atlas SHA (#49): **no**", text)

    def test_deterministic(self):
        # killed by: rendering hosts in input-dict order (``hosts = list(records)``) instead of
        # HOSTS order, or embedding a timestamp. main() loads in HOSTS order, so the reversed
        # input must go to render_matrix directly.
        hosts = list(ha.HOSTS)
        install = {h: _install(h) for h in hosts}
        owner = {("8888888", "codex"): _owner_vm("codex", statuses={"fixture-failing-check": "FAIL"})}
        owner_arg = {"codex": ("owner-vm/8888888/codex.json", json.dumps(owner[("8888888", "codex")]))}
        forward = ha.render_matrix(install, owner_arg)
        self.assertEqual(ha.render_matrix(dict(reversed(list(install.items()))), owner_arg), forward)
        self.assertEqual(self._matrix(install, owner), forward)

    def test_reasons_section_order_ignores_record_key_order(self):
        # killed by: iterating records[h]["criteria"].items() unsorted in the reasons section.
        rec = ha.build_record("codex", FULL, "b" * 40, {}, [
            ha.make_check("codex/upgrade", "codex", "upgrade", "FAIL", "u-bad"),
            ha.make_check("codex/clean-install", "codex", "clean-install", "FAIL", "c-bad")]
            + ha.owner_vm_checks("codex"))
        rec["criteria"] = dict(reversed(list(rec["criteria"].items())))
        text = ha.render_matrix({"codex": rec})
        self.assertLess(text.index("c-bad"), text.index("u-bad"))

    def test_owner_vm_status_in_owner_vm_record_is_not_usable(self):
        # An owner-VM record exists to replace OWNER-VM; carrying OWNER-VM itself must not count
        # as filled (it would let the matrix print "yes").
        # killed by: accepting any of STATUSES instead of PASS/FAIL/NOT_RUN only.
        hosts = list(ha.HOSTS)
        owner = {("8888888", h): _owner_vm(h) for h in hosts}
        owner[("8888888", "codex")] = _owner_vm("codex", statuses={"fixture-scoped-task": "OWNER-VM"})
        text = self._matrix({h: _install(h) for h in hosts}, owner)
        self.assertIn("All four host rows use one Atlas SHA (#49): **no**", text)
        self.assertNotIn("](owner-vm/8888888/codex.json)", text)
        self.assertIn("has no valid status for fixture-scoped-task", text)

    def test_mixed_install_commits_exit_2_without_writing(self):
        # killed by: letting the ValueError escape main(), or writing matrix.md before rendering.
        with tempfile.TemporaryDirectory() as d:
            out = self._tree(d, {"codex": _install("codex"), "opencode": _install("opencode", OTHER)}, {})
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(ha.main(["matrix", "--out", str(out)]), 2)
            self.assertFalse((out / "matrix.md").exists())
            self.assertFalse((out / "matrix.md.tmp").exists())
            self.assertIn("different Atlas commits", err.getvalue())


class TestCommittedMatrix(unittest.TestCase):
    """The committed matrix is exactly what the generator writes from the committed records."""

    def test_b11_report_hash_matches_committed_records(self):
        # Each B11 record lives under the short SHA of the new profile it measured; the report
        # cites every record's hash (482ab76 = final candidate, 86fa525 = superseded).
        # killed by: editing a summary.json (or the report's hash) without updating the other, or
        # filing a record under a directory that is not its new profile's commit.
        root = pathlib.Path(ha.ROOT) / "references"
        report = (root / "b11-controlled-evaluation.md").read_text()
        dirs = sorted(p.name for p in (root / "host-evidence" / "b11").iterdir() if p.is_dir())
        self.assertEqual(dirs, ["482ab76", "86fa525"])
        for short in dirs:
            path = root / "host-evidence" / "b11" / short / "summary.json"
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertIn("sha256 `%s`" % digest, report)
            rec = json.loads(path.read_text())
            self.assertTrue(rec["provenance"]["profiles"]["new"]["atlas_commit"].startswith(short))
            self.assertEqual(rec["provenance"]["profiles"]["old"]["atlas_commit"],
                             "40ddb59231a1d159fb91fe6d2f07c086296fe807")
        self.assertFalse((root / "host-evidence" / "b11" / "summary.json").exists())

    def test_committed_matrix_is_regenerated(self):
        out = pathlib.Path(ha.ROOT) / "references" / "host-evidence" / "acceptance"
        records = {h: json.loads((out / ("%s.json" % h)).read_text()) for h in ha.HOSTS}
        commit = records["codex"]["atlas_commit"]
        self.assertEqual((out / "matrix.md").read_text(),
                         ha.render_matrix(records, ha.load_owner_vm(out, commit)))


if __name__ == "__main__":
    unittest.main()
