# tests/test_opencode_roles.py — the OpenCode role permission policy (#56, #62).
#
# #56: OpenCode puts its own default ruleset in front of every agent, and that
# default opens with `* * allow`. A role map that only names some actions leaves
# every other action allowed, so a "read-only" critic was read-only for the tools
# the file happened to list and nothing else. A read-only role must therefore open
# its map with `"*": deny`.
#
# #62: OpenCode v2 renamed the shell tool (`bash` -> `shell`) and the dispatch tool
# (`task` -> `subagent`, which takes `agent` where `task` took `subagent_type`).
# The role files and the SKILL bundle must use the v2 names, and must not call the
# v1 names the real wire-names.
from __future__ import annotations

import io
import json
import pathlib
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import opencode_roles  # noqa: E402  (path shim precedes this import)

_AGENT_DIR = _ROOT / "runtimes" / "opencode" / "agent"
_SKILL_DIR = _ROOT / "runtimes" / "opencode" / "skill"
_TEMPLATES = _ROOT / "references" / "host-sources"
_SKILLS = ("atlas", "atlas-resume", "atlas-weave")

_CRITIC = """---
description: A read-only critic.
mode: subagent
permission:
  "*": deny
  read: allow
  grep: allow
  glob: allow
  shell: deny
  edit: deny
---
body
"""


def _role(permission_lines: list[str]) -> str:
    return "---\ndescription: x\nmode: subagent\npermission:\n%s\n---\nbody\n" % "\n".join(permission_lines)


class TestPermissionEntries(unittest.TestCase):

    def test_entries_keep_the_order_of_the_file(self):
        self.assertEqual(opencode_roles.permission_entries(_CRITIC),
                         [("*", "deny"), ("read", "allow"), ("grep", "allow"), ("glob", "allow"),
                          ("shell", "deny"), ("edit", "deny")])

    def test_the_block_ends_at_the_next_top_level_key(self):
        text = "---\npermission:\n  read: allow\nmode: subagent\n---\nbody\n"
        self.assertEqual(opencode_roles.permission_entries(text), [("read", "allow")])

    def test_single_quotes_and_a_trailing_comment_are_read(self):
        text = _role(["  '*': deny   # everything else", "  read: allow"])
        self.assertEqual(opencode_roles.permission_entries(text), [("*", "deny"), ("read", "allow")])

    def test_text_below_the_frontmatter_is_never_read(self):
        text = _CRITIC + "permission:\n  edit: allow\n"
        self.assertNotIn(("edit", "allow"), opencode_roles.permission_entries(text))

    def test_no_frontmatter_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "frontmatter"):
            opencode_roles.permission_entries("# just a body\n")

    def test_no_permission_block_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no permission block"):
            opencode_roles.permission_entries("---\ndescription: x\n---\nbody\n")

    def test_an_empty_permission_block_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "empty"):
            opencode_roles.permission_entries("---\npermission:\nmode: subagent\n---\nbody\n")

    def test_a_duplicate_key_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            opencode_roles.permission_entries(_role(['  "*": deny', "  read: allow", "  read: deny"]))

    def test_an_unknown_effect_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "effect"):
            opencode_roles.permission_entries(_role(['  "*": deny', "  read: maybe"]))

    def test_a_nested_pattern_map_is_refused_not_guessed(self):
        text = _role(['  "*": deny', "  shell:", '    "git *": allow'])
        with self.assertRaisesRegex(ValueError, "line"):
            opencode_roles.permission_entries(text)


#: The critic map this repository shipped before #56/#62 (v1 keys, no catch-all).
_PRE_FIX_CRITIC = [("read", "allow"), ("grep", "allow"), ("glob", "allow"), ("bash", "deny"),
                   ("edit", "deny"), ("write", "deny"), ("task", "deny"), ("question", "deny"),
                   ("todowrite", "deny"), ("webfetch", "deny"), ("websearch", "deny")]
#: Actions no role file names: two OpenCode 2.2.5 knows, and one a later release might add.
_UNNAMED = ("external_directory", "skill", "browser", "a_tool_added_later")


class TestEffective(unittest.TestCase):
    """The model of OpenCode's rule: its default first, then the role map, last match wins."""

    def test_the_pre_fix_map_left_every_unnamed_action_allowed(self):
        """The defect #56 measured with `opencode debug agents`."""
        for action in _UNNAMED:
            with self.subTest(action=action):
                self.assertEqual(opencode_roles.effective(_PRE_FIX_CRITIC, action), "allow")

    def test_the_pre_fix_map_still_denied_what_it_named(self):
        for action in ("shell", "edit", "subagent", "question", "webfetch"):
            with self.subTest(action=action):
                self.assertEqual(opencode_roles.effective(_PRE_FIX_CRITIC, action), "deny")

    def test_a_leading_catch_all_denies_the_unnamed_and_keeps_the_allows(self):
        entries = [("*", "deny"), ("read", "allow"), ("grep", "allow")]
        for action in _UNNAMED + ("shell", "edit"):
            with self.subTest(action=action):
                self.assertEqual(opencode_roles.effective(entries, action), "deny")
        self.assertEqual(opencode_roles.effective(entries, "read"), "allow")

    def test_a_trailing_catch_all_denies_the_allows_too(self):
        """Why the entry must be FIRST: the last matching rule decides."""
        entries = [("read", "allow"), ("grep", "allow"), ("*", "deny")]
        self.assertEqual(opencode_roles.effective(entries, "read"), "deny")

    def test_an_empty_map_is_the_host_default(self):
        self.assertEqual(opencode_roles.effective([], "edit"), "allow")

    def test_a_v1_key_is_matched_as_its_v2_action(self):
        self.assertEqual(opencode_roles.effective([("bash", "deny")], "shell"), "deny")
        self.assertEqual(opencode_roles.effective([("write", "deny")], "edit"), "deny")
        self.assertEqual(opencode_roles.effective([("task", "deny")], "subagent"), "deny")

    def test_a_key_is_a_whole_action_pattern_not_a_prefix(self):
        self.assertEqual(opencode_roles.effective([("read", "deny")], "readx"), "allow")
        self.assertEqual(opencode_roles.effective([("web*", "deny")], "webfetch"), "deny")
        self.assertEqual(opencode_roles.effective([("a.b", "deny")], "axb"), "allow")


class TestProblems(unittest.TestCase):

    def assertProblem(self, role: str, entries, needle: str):
        found = opencode_roles.problems(role, entries)
        self.assertTrue(any(needle in p for p in found), (needle, found))

    def _critic(self):
        return [("*", "deny"), ("read", "allow"), ("grep", "allow"), ("glob", "allow"),
                ("shell", "deny"), ("edit", "deny")]

    def test_a_deny_first_critic_is_clean(self):
        self.assertEqual(opencode_roles.problems("correctness-critic", self._critic()), [])

    def test_a_read_only_map_without_the_catch_all_is_a_problem(self):
        """The measured defect: every action the file does not name stays allowed."""
        self.assertProblem("correctness-critic", self._critic()[1:], 'must open with "*": deny')

    def test_the_catch_all_must_be_first_not_merely_present(self):
        """OpenCode takes the LAST matching rule, so a trailing "*": deny would also
        deny read/grep/glob; a catch-all in the middle silently cancels what precedes it."""
        entries = self._critic()
        entries.append(entries.pop(0))
        self.assertProblem("correctness-critic", entries, 'must open with "*": deny')

    def test_a_catch_all_that_allows_is_a_problem(self):
        entries = [("*", "allow")] + self._critic()[1:]
        self.assertProblem("correctness-critic", entries, 'must open with "*": deny')

    def test_an_allow_outside_the_grant_is_a_problem(self):
        self.assertProblem("correctness-critic", self._critic() + [("webfetch", "allow")], "webfetch")
        self.assertProblem("security-critic", self._critic()[:4] + [("shell", "allow")], "shell")

    def test_a_missing_allow_is_a_problem(self):
        """Deny-by-default with a forgotten grant would leave the role unable to read."""
        self.assertProblem("correctness-critic", [("*", "deny"), ("read", "allow")], "grep")

    def test_ask_is_a_problem_for_a_role_that_cannot_ask(self):
        self.assertProblem("planner", [("*", "deny"), ("read", "ask")], "ask")

    def test_only_the_scout_may_hold_the_shell(self):
        scout = self._critic()[:4] + [("shell", "allow"), ("edit", "deny")]
        self.assertEqual(opencode_roles.problems("context-scout", scout), [])
        self.assertProblem("planner", scout, "shell")

    def test_a_v1_key_is_a_problem_on_every_role(self):
        for key, v2 in (("bash", "shell"), ("task", "subagent"), ("write", "edit"), ("patch", "edit")):
            with self.subTest(key=key):
                self.assertProblem("correctness-critic", self._critic() + [(key, "deny")], v2)
                self.assertProblem("elite-coder", [("read", "allow"), (key, "deny")], v2)

    def test_the_coder_must_be_able_to_write_and_never_to_dispatch_or_ask(self):
        coder = [("read", "allow"), ("shell", "allow"), ("edit", "allow"),
                 ("subagent", "deny"), ("question", "deny")]
        self.assertEqual(opencode_roles.problems("elite-coder", coder), [])
        self.assertProblem("elite-coder", coder[:2] + coder[3:], "edit")
        self.assertProblem("elite-coder", coder[:3] + coder[4:], "subagent")
        self.assertProblem("elite-coder", coder[:4], "question")

    def test_an_unknown_role_fails_closed(self):
        self.assertProblem("invented", self._critic(), "unknown role")


class TestMain(unittest.TestCase):

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = opencode_roles.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def _tree(self, tmp: pathlib.Path, override: dict[str, str] | None = None) -> pathlib.Path:
        agents = tmp / "agent"
        agents.mkdir()
        for path in sorted(_AGENT_DIR.glob("*.md")):
            (agents / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        for name, text in (override or {}).items():
            (agents / name).write_text(text, encoding="utf-8")
        return agents

    def test_a_clean_tree_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, out, err = self._run(["--dir", str(self._tree(pathlib.Path(tmp)))])
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("7 role", out)

    def test_a_role_without_the_catch_all_exits_one_and_names_the_role(self):
        bad = _role(["  read: allow", "  grep: allow", "  glob: allow"])
        with tempfile.TemporaryDirectory() as tmp:
            agents = self._tree(pathlib.Path(tmp), {"security-critic.md": bad})
            rc, _, err = self._run(["--dir", str(agents)])
        self.assertEqual(rc, 1)
        self.assertIn("security-critic", err)
        self.assertIn('"*": deny', err)

    def test_an_unparseable_role_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            agents = self._tree(pathlib.Path(tmp), {"planner.md": "no frontmatter\n"})
            rc, _, err = self._run(["--dir", str(agents)])
        self.assertEqual(rc, 1)
        self.assertIn("planner", err)

    def test_a_missing_role_exits_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            agents = self._tree(pathlib.Path(tmp))
            (agents / "context-scout.md").unlink()
            rc, _, err = self._run(["--dir", str(agents)])
        self.assertEqual(rc, 1)
        self.assertIn("context-scout", err)

    def test_an_unreadable_directory_exits_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, _, err = self._run(["--dir", str(pathlib.Path(tmp) / "absent")])
        self.assertEqual(rc, 2)
        self.assertIn("absent", err)


class TestCommittedRoles(unittest.TestCase):
    """The role files this repository ships to OpenCode."""

    def _entries(self, role: str):
        return opencode_roles.permission_entries((_AGENT_DIR / (role + ".md")).read_text(encoding="utf-8"))

    def test_the_policy_covers_exactly_the_shipped_roles(self):
        declared = json.loads((_TEMPLATES / "sources.json").read_text(encoding="utf-8"))["agents"]
        on_disk = sorted(p.stem for p in _AGENT_DIR.glob("*.md"))
        self.assertEqual(on_disk, sorted(declared))
        self.assertEqual(sorted(opencode_roles.ROLES), on_disk)
        self.assertEqual(sorted(opencode_roles.READ_ONLY_GRANTS), sorted(set(on_disk) - {"elite-coder"}))

    def test_every_read_only_role_opens_with_deny_everything(self):
        self.assertEqual(len(opencode_roles.READ_ONLY_GRANTS), 6)
        for role in sorted(opencode_roles.READ_ONLY_GRANTS):
            with self.subTest(role=role):
                self.assertEqual(self._entries(role)[0], ("*", "deny"))

    def test_every_role_satisfies_the_policy(self):
        for role in opencode_roles.ROLES:
            with self.subTest(role=role):
                self.assertEqual(opencode_roles.problems(role, self._entries(role)), [])

    def test_read_only_roles_allow_exactly_their_grant(self):
        expected = {
            "code-quality-critic": {"glob", "grep", "read"},
            "context-scout": {"glob", "grep", "read", "shell"},
            "correctness-critic": {"glob", "grep", "read"},
            "integration-critic": {"glob", "grep", "read"},
            "planner": {"glob", "grep", "read", "webfetch", "websearch"},
            "security-critic": {"glob", "grep", "read"},
        }
        for role, grant in expected.items():
            with self.subTest(role=role):
                allowed = {key for key, effect in self._entries(role) if effect == "allow"}
                self.assertEqual(allowed, grant)

    def test_an_action_no_role_file_names_is_denied_on_every_read_only_role(self):
        """#56's acceptance, stated as behaviour under the model of OpenCode's rule."""
        for role in sorted(opencode_roles.READ_ONLY_GRANTS):
            entries = self._entries(role)
            for action in _UNNAMED:
                with self.subTest(role=role, action=action):
                    self.assertEqual(opencode_roles.effective(entries, action), "deny")

    def test_each_read_only_role_is_allowed_its_grant_and_denied_the_rest(self):
        known = ("read", "grep", "glob", "shell", "edit", "subagent", "question",
                 "webfetch", "websearch", "skill", "external_directory", "browser")
        for role, grant in sorted(opencode_roles.READ_ONLY_GRANTS.items()):
            entries = self._entries(role)
            for action in known:
                with self.subTest(role=role, action=action):
                    self.assertEqual(opencode_roles.effective(entries, action),
                                     "allow" if action in grant else "deny")

    def test_the_coder_can_write_and_run_but_not_dispatch_or_ask(self):
        entries = self._entries("elite-coder")
        for action in ("read", "edit", "shell"):
            self.assertEqual(opencode_roles.effective(entries, action), "allow")
        for action in ("subagent", "question"):
            self.assertEqual(opencode_roles.effective(entries, action), "deny")

    def test_no_role_uses_a_v1_permission_key(self):
        for role in opencode_roles.ROLES:
            with self.subTest(role=role):
                keys = {key for key, _ in self._entries(role)}
                self.assertFalse(keys & set(opencode_roles.LEGACY_KEYS), keys)

    def test_no_role_file_names_a_v1_tool(self):
        for path in sorted(_AGENT_DIR.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(role=path.stem):
                self.assertNotIn("subagent_type", text)
                self.assertEqual(_V1_TOOL_RE.findall(text), [])

    def test_the_cli_passes_on_the_committed_tree(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = opencode_roles.main([])
        self.assertEqual((rc, err.getvalue()), (0, ""))


#: A v1 (or Claude Code) tool name written as a wire-name: backticked, or called.
_V1_TOOL_RE = re.compile(
    r"`(?:Bash|Read|Write|Edit|Grep|Glob|List|WebFetch|WebSearch|task|bash|todowrite)`"
    r"|\b(?:task|Agent|Task)\(")


class TestCommittedSkills(unittest.TestCase):
    """The SKILL bundle OpenCode loads names the tools OpenCode v2 actually exposes."""

    def _text(self, skill: str) -> str:
        return (_SKILL_DIR / skill / "SKILL.md").read_text(encoding="utf-8")

    def _minimum(self) -> str:
        claims = json.loads((_ROOT / "references" / "host-support.json").read_text(encoding="utf-8"))
        return claims["minimum_versions"]["opencode"]

    def test_no_skill_calls_the_v1_names_the_real_wire_names(self):
        for skill in _SKILLS:
            with self.subTest(skill=skill):
                text = self._text(skill)
                self.assertNotIn("wire-names only", text)
                self.assertNotIn("subagent_type", text.replace("instead of `subagent_type`", ""))

    def test_no_skill_names_a_v1_tool_as_a_tool(self):
        for skill in _SKILLS:
            with self.subTest(skill=skill):
                self.assertEqual(_V1_TOOL_RE.findall(self._text(skill)), [])

    def test_dispatch_is_written_with_the_v2_tool_and_parameter(self):
        for skill in ("atlas", "atlas-weave"):
            with self.subTest(skill=skill):
                text = self._text(skill)
                self.assertIn('subagent(agent="<role>"', text)
                self.assertIn("**`shell`**", text)

    def test_each_named_role_is_dispatched_through_subagent(self):
        atlas, weave = self._text("atlas"), self._text("atlas-weave")
        for role in ("context-scout", "elite-coder", "<lens>-critic"):
            self.assertIn('subagent(agent="%s"' % role, atlas)
        for role in ("planner", "integration-critic"):
            self.assertIn('subagent(agent="%s"' % role, weave)

    def test_the_minimum_version_is_recorded_once_and_stated_in_the_skills(self):
        minimum = self._minimum()
        self.assertRegex(minimum, r"\A\d+\.\d+\.\d+\Z")
        for skill in ("atlas", "atlas-weave"):
            with self.subTest(skill=skill):
                self.assertIn("OpenCode %s or later" % minimum, self._text(skill))

    def test_the_skills_say_the_v1_names_were_renamed(self):
        text = self._text("atlas")
        self.assertIn("`shell` (v1: bash)", text)
        self.assertIn("`subagent` (v1: task)", text)

    def test_the_readme_states_the_same_minimum_version(self):
        readme = (_ROOT / "runtimes" / "opencode" / "README.md").read_text(encoding="utf-8")
        self.assertIn("OpenCode %s or later" % self._minimum(), readme)


if __name__ == "__main__":
    unittest.main()
