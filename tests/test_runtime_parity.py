# tests/test_runtime_parity.py — the two runtimes must execute the same program.
#
# `skills/atlas/SKILL.md` (Claude Code) and `runtimes/opencode/skill/atlas/SKILL.md`
# (opencode) are deliberately NOT identical files: dispatch differs (`Agent` vs
# `subagent`), the human gate differs (`AskUserQuestion` vs `question`), and the run id
# arrives by a SessionStart hook on one platform and an INIT-stage export on the
# other. So no blanket file comparison is possible.
#
# The embedded `python3 - <<'PY'` blocks are a different matter. They are the
# deterministic core -- evidence capture, the floor marshalling, the gate inputs --
# and they have no platform-specific content at all. A difference between them is a
# runtime behaving differently for reasons nobody chose.
#
# WHY THIS EXISTS, honestly: nothing enforced it. Every fix in this programme had to
# be applied to both files by hand and remembered each time, and the first thing I
# checked when auditing for divergence was whether a past fix had reached the mirror.
# Measured at the time of writing: 13 of 14 blocks byte-identical, the 14th differing
# only in a comment that describes the genuine run-id difference above.
#
# COMPARED BY AST, NOT BY BYTES. Comments legitimately differ -- that 14th block's
# does, and correctly. Everything the interpreter acts on must not. A byte
# comparison would force a false uniformity onto the prose; an AST comparison
# asserts exactly the thing that matters and nothing else.
import ast
import pathlib
import textwrap
import unittest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_CLAUDE = _ROOT / "skills" / "atlas" / "SKILL.md"
_OPENCODE = _ROOT / "runtimes" / "opencode" / "skill" / "atlas" / "SKILL.md"

#: Shell variables the blocks interpolate. Replaced with a placeholder so the two
#: sides parse, never to paper over a difference: both runtimes use the same name.
_SHELL_VARS = ("$ATLAS_SESSION_ID",)

#: The ONLY sanctioned differences in executable content, as (Claude Code text,
#: opencode text, why). Each is a string LITERAL, not a comment, so it survives into
#: the AST and must be waived explicitly rather than ignored.
#:
#: A waiver list is a hole unless both halves are proven to be live, so
#: `test_every_declared_difference_is_real` asserts each phrase is actually present
#: on its own side. A stale entry would silently permit a NEW divergence that
#: happened to contain the same words.
_PLATFORM_PHRASES = (
    ("SessionStart hook did not export a run id",
     "INIT-stage export did not provide a run id",
     "Claude Code exports $ATLAS_SESSION_ID from hooks/init-env.sh at SessionStart; "
     "opencode has no SessionStart hook and exports it at INIT instead. Each message "
     "names the mechanism that actually failed on that platform, which is the entire "
     "value of the message -- a shared wording would send half of all users to look "
     "at a file that does not exist in their install."),
)


def _heredoc_bodies(path: pathlib.Path) -> list[str]:
    bodies, body = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        if body is None:
            if line.rstrip().endswith("<<'PY'"):
                body = []
        elif line.strip() == "PY":
            # Dedented: a block nested in a markdown list item is indented,
            # and `ast.parse` refuses that. Same treatment as
            # tests/test_skill_floor_contract.py, deliberately.
            bodies.append(textwrap.dedent("\n".join(body)))
            body = None
        else:
            body.append(line)
    return bodies


def _normalised(source: str) -> str:
    for var in _SHELL_VARS:
        source = source.replace(var, "SID")
    for index, (claude_text, opencode_text, _why) in enumerate(_PLATFORM_PHRASES):
        token = "PLATFORM_PHRASE_%d" % index
        source = source.replace(claude_text, token).replace(opencode_text, token)
    return ast.dump(ast.parse(source))


class TestBothRuntimesRunTheSameProgram(unittest.TestCase):
    """Killed by: applying any fix to one SKILL.md and not the other — which is
    exactly the mistake this guard exists to make impossible."""

    def test_the_block_count_matches(self):
        claude, opencode = _heredoc_bodies(_CLAUDE), _heredoc_bodies(_OPENCODE)
        self.assertEqual(len(claude), len(opencode),
                         "one runtime gained or lost an executable block")
        self.assertGreater(len(claude), 0,
                           "no blocks were extracted — the parser lost its anchor, "
                           "and every assertion below would pass vacuously")

    def test_every_block_is_the_same_program(self):
        claude, opencode = _heredoc_bodies(_CLAUDE), _heredoc_bodies(_OPENCODE)
        for index, (left, right) in enumerate(zip(claude, opencode)):
            with self.subTest(block=index):
                self.assertEqual(
                    _normalised(left), _normalised(right),
                    "block %d differs between the runtimes in something the "
                    "interpreter acts on. Comments may differ; code may not." % index)

    def test_every_declared_difference_is_real(self):
        """A waiver whose text no longer appears has stopped describing anything and
        started permitting anything that happens to contain those words."""
        claude = "\n".join(_heredoc_bodies(_CLAUDE))
        opencode = "\n".join(_heredoc_bodies(_OPENCODE))
        for claude_text, opencode_text, why in _PLATFORM_PHRASES:
            with self.subTest(phrase=claude_text[:40]):
                self.assertIn(claude_text, claude, why)
                self.assertIn(opencode_text, opencode, why)

    def test_the_waiver_list_stays_short_enough_to_read(self):
        """Not a style rule. Every entry is a place the two runtimes provably behave
        differently, and a list long enough to skim is a list nobody checks."""
        self.assertLessEqual(len(_PLATFORM_PHRASES), 5)

    def test_both_sides_actually_parse(self):
        """A block that failed to parse would make `_normalised` raise, not return
        a mismatched string — so the equality above would error rather than fail,
        and an empty extraction would pass. Asserted directly."""
        for path in (_CLAUDE, _OPENCODE):
            for index, body in enumerate(_heredoc_bodies(path)):
                with self.subTest(runtime=path.parent.parent.parent.name, block=index):
                    ast.parse(body.replace("$ATLAS_SESSION_ID", "SID"))


if __name__ == "__main__":
    unittest.main()
