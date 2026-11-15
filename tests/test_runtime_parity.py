# tests/test_runtime_parity.py — the two runtimes must execute the same program.
#
# `skills/atlas/SKILL.md` (Claude Code) and `runtimes/opencode/skill/atlas/SKILL.md`
# (opencode) are deliberately NOT identical files: dispatch differs (`Agent` vs
# `subagent`), the human gate differs (`AskUserQuestion` vs `question`), and the run id
# arrives by a SessionStart hook on one platform and an INIT-stage export on the
# other. So no blanket file comparison is possible.
#
# The deterministic core is a different matter -- evidence capture, the floor
# marshalling, the gate inputs. It has no platform-specific content at all, and a
# difference there is a runtime behaving differently for reasons nobody chose.
#
# WHY THIS EXISTS, honestly: nothing enforced it. That core used to be an embedded
# `python3 - <<'PY'` block in each file, every fix had to be applied to both files by
# hand, and this test compared the two sets of blocks by AST. Since #60 the core is ONE
# program -- the steps of `scripts/atlasrun.py` -- and each SKILL only names the step.
# What can still diverge, and is pinned here, is WHICH steps a runtime runs, in which
# order, with which arguments.
#
# The one sanctioned difference in what the interpreter acts on is declared below and
# proven live on both sides: a waiver nobody exercises permits anything.
import os
import subprocess
import sys
import tempfile
import unittest

from tests.test_atlasrun import ROOT, skill_text, step_commands, _STEP_CMD

#: The ONLY sanctioned differences, as (Claude Code text, opencode text, why). Each is a
#: string the step PRINTS, so it must be waived explicitly rather than ignored.
#:
#: A waiver list is a hole unless both halves are proven to be live, so
#: `test_every_declared_difference_is_real` runs the step each way and asserts each
#: phrase is printed on its own side and not on the other.
_PLATFORM_PHRASES = (
    ("SessionStart hook did not export a run id",
     "INIT-stage export did not provide a run id",
     "Claude Code exports $ATLAS_SESSION_ID from hooks/init-env.sh at SessionStart; "
     "opencode has no SessionStart hook and exports it at INIT instead. Each message "
     "names the mechanism that actually failed on that platform, which is the entire "
     "value of the message -- a shared wording would send half of all users to look "
     "at a file that does not exist in their install."),
)

#: How each runtime's SKILL launches the INIT step: the argument after the session id
#: is how the step learns which mechanism to name (Claude Code passes none).
_INIT_ARGS = {"claude": ('"$ATLAS_SESSION_ID"',), "opencode": ('"$ATLAS_SESSION_ID"', "opencode")}


def _steps(host: str) -> list[tuple[str, str]]:
    """``(step, arguments as written)`` for every step the runtime's atlas SKILL runs."""
    return [(step, " ".join(_STEP_CMD.search(line).group(2).split()))
            for step, line in step_commands(skill_text(host))]


def _init_check(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONSAFEPATH="1", PYTHONNOUSERSITE="1", PYTHONPATH=str(ROOT))
    env.pop("ATLAS_HOST", None)
    with tempfile.TemporaryDirectory() as cwd:
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "atlasrun.py"), "init-check",
                               *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)


class TestBothRuntimesRunTheSameProgram(unittest.TestCase):
    """Killed by: adding, dropping, reordering or re-arguing a step in one SKILL and not
    the other — which is exactly the mistake this guard exists to make impossible."""

    def test_the_step_count_matches(self):
        claude, opencode = _steps("claude"), _steps("opencode")
        self.assertEqual(len(claude), len(opencode),
                         "one runtime gained or lost an executable step")
        self.assertGreater(len(claude), 0,
                           "no steps were extracted — the parser lost its anchor, "
                           "and every assertion below would pass vacuously")

    def test_every_step_is_the_same_command(self):
        claude, opencode = _steps("claude"), _steps("opencode")
        for index, (left, right) in enumerate(zip(claude, opencode)):
            with self.subTest(step=left[0], index=index):
                if left[0] == "init-check":
                    self.assertEqual((left[1], right[1]),
                                     (" ".join(_INIT_ARGS["claude"]), " ".join(_INIT_ARGS["opencode"])))
                    continue
                self.assertEqual(left, right,
                                 "step %d differs between the runtimes in something the "
                                 "interpreter acts on." % index)

    def test_both_runtimes_launch_the_one_driver(self):
        """There is one program. A runtime that kept a private copy of a step would pass
        the comparison above against itself."""
        for host in ("claude", "opencode"):
            text = skill_text(host)
            with self.subTest(runtime=host):
                self.assertEqual([x for x in text.splitlines() if x.rstrip().endswith("<<'PY'")], [])
                for _step, line in step_commands(text):
                    self.assertRegex(line, r'^python3 (-m scripts\.atlasrun|"\$ATLAS_PLUGIN_ROOT/'
                                           r'scripts/atlasrun\.py") ')

    def test_every_declared_difference_is_real(self):
        """A waiver whose text is no longer printed has stopped describing anything and
        started permitting anything that happens to contain those words."""
        claude = _init_check("")
        opencode = _init_check("", "opencode")
        for claude_text, opencode_text, why in _PLATFORM_PHRASES:
            with self.subTest(phrase=claude_text[:40]):
                self.assertEqual((claude.returncode, opencode.returncode), (2, 2))
                self.assertIn(claude_text, claude.stdout, why)
                self.assertNotIn(opencode_text, claude.stdout, why)
                self.assertIn(opencode_text, opencode.stdout, why)
                self.assertNotIn(claude_text, opencode.stdout, why)
        # ...and the phrase is the WHOLE difference: the rest of the line is one message.
        self.assertEqual(claude.stdout.replace(_PLATFORM_PHRASES[0][0], "X"),
                         opencode.stdout.replace(_PLATFORM_PHRASES[0][1], "X"))

    def test_the_waiver_list_stays_short_enough_to_read(self):
        """Not a style rule. Every entry is a place the two runtimes provably behave
        differently, and a list long enough to skim is a list nobody checks."""
        self.assertLessEqual(len(_PLATFORM_PHRASES), 5)

    def test_the_skill_passes_each_runtime_its_own_name(self):
        """The step names the right mechanism only if the SKILL tells it which runtime it
        is in. Asserted on the shipped command lines, not on the table above."""
        for host, args in _INIT_ARGS.items():
            with self.subTest(runtime=host):
                self.assertEqual(_steps(host)[0], ("init-check", " ".join(args)))


if __name__ == "__main__":
    unittest.main()
