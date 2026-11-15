"""OpenCode role permission policy: a read-only role denies everything it does not name (#56, #62).

WHY THIS EXISTS. An OpenCode agent's ``permission`` frontmatter is not the whole
ruleset the host enforces. OpenCode puts its own default rules in front of every
agent, and the first of them is ``* * allow``. The role map only overrides the
actions it names, so a role file that listed ``read``/``grep``/``glob`` as allowed
and a handful of tools as denied left EVERY other action allowed -- measured on
OpenCode 2.2.5 with ``opencode debug agents`` (#56): the effective list of each
"read-only" critic opened with ``* * allow``, and ``external_directory``, ``skill``
and any tool a later release adds were all permitted. The role files said
"Read/Grep/Glob only"; the host enforced "everything except what is listed".

THE RULE. OpenCode decides a call by the LAST rule whose action and resource match
(the action pattern may be a wildcard). So the catch-all has to be the FIRST entry
of the role's map: ``"*": deny`` first, then the explicit allows, which win because
they come later. A catch-all placed last would deny the allows as well.

V2 NAMES. OpenCode v2 renamed two tools and their permission actions: ``bash`` is
``shell`` and ``task`` is ``subagent``. :data:`V2_ACTIONS` is the set of permission
actions ``opencode debug agents`` reported on 2.2.5 (#62): ``read``, ``edit``
(which also governs the ``write`` and ``patch`` tools), ``glob``, ``grep``,
``shell``, ``subagent``, ``question``, ``skill``, ``webfetch``, ``websearch``,
``external_directory`` and ``browser``. ``todowrite`` is not among them, and the
ruleset #56 reports for a role file that carried ``todowrite: deny`` shows no such
rule, so a role map does not name it. A v1 key in an agent file (:data:`LEGACY_KEYS`) is
still translated by the host, but this repository targets v2 and states the v2
name. The minimum version is recorded in ``references/host-support.json``, and
the OpenCode atlas INIT refuses an older host (``scripts/opencode_version.py``):
on a host that predates the rename a v2 key names no tool.

INVARIANTS (:func:`problems`; one message per violation, never raised). A grant is
judged by what the host would DECIDE (:func:`effective`), never by the key text:
the last matching rule wins, so ``r*: deny`` after ``read: allow`` takes the read
away while the map still says ``read: allow``.

* A read-only role (:data:`READ_ONLY_GRANTS`) opens its map with ``"*": deny``
  (the parser refuses a duplicate key, so the catch-all appears once), is allowed
  EXACTLY its grant -- no more (any ``allow`` entry outside the grant, a wildcard
  included, is a widened role) and no less (each granted action must come out
  ``allow``) -- and never says ``ask``: a subagent cannot ask, so ``ask`` would
  stall the dispatch.
* Only ``context-scout`` may hold ``shell`` among the read-only roles.
* The writable role (``elite-coder``) comes out ``allow`` for ``read``, ``edit``
  and ``shell`` and ``deny`` for ``subagent`` and ``question``. It carries no
  catch-all: implementation needs tools this policy does not enumerate.
* Each action the policy names for a role is decided by a rule of the role's own
  map, never left to the host's default.
* No role uses a v1 key, and no role names a key that is neither a wildcard nor
  one of :data:`V2_ACTIONS`: such an entry decides nothing on the host and reads
  as a rule that is not applied.
* The frontmatter holds only the keys this check reads (:data:`ALLOWED_KEYS`),
  each once (:func:`key_problems`). OpenCode still accepts the legacy ``tools``
  map and folds it into the agent's permission rules, so a key outside the list
  could change the enforced ruleset where :func:`permission_entries` never looks;
  a second ``permission`` block would be read by a YAML loader (last one wins)
  and not by this parser (first one).
* A role this policy does not know fails closed.

PROOF BOUNDARY. This checks the TEXT of the role files this repository ships. It
does not run OpenCode: that the host turns the map into the effective ruleset
described above was measured once (#56) and read from the 2.2.5 binary, not
re-measured by this module. :func:`effective` is a MODEL of that rule (host
default first, last match wins): the policy decides through it and the tests
state the defect and its fix as behaviour, but it is evidence about the text,
never the host's own answer. It models whole-action rules only; OpenCode's own
default also carries per-resource rules (``read`` on ``*.env`` asks), which a
role map of ``action: effect`` lines neither sets nor removes.
The parser is a deliberately small YAML subset
(``key: effect`` lines under ``permission:``); a nested per-pattern map is refused
rather than guessed at, and so is a top-level frontmatter line that is not a plain
``key:``, because a rule this check cannot read is a rule it cannot vouch for.

Stdlib only. CLI: ``python3 scripts/opencode_roles.py [--dir DIR]``; exit 0 clean,
1 a role violates the policy, 2 the directory cannot be read.
"""
from __future__ import annotations

import argparse
import pathlib
import re
import sys

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import frontmatter  # noqa: E402  (path shim precedes this import)

AGENT_DIR = ("runtimes", "opencode", "agent")
CATCH_ALL = "*"
EFFECTS = ("allow", "ask", "deny")
#: The rule OpenCode puts in front of every agent's own map (measured on 2.2.5, #56).
HOST_DEFAULT = ((CATCH_ALL, "allow"),)

#: Read-only role -> the only actions it may be allowed.
READ_ONLY_GRANTS = {
    "code-quality-critic": frozenset({"glob", "grep", "read"}),
    "context-scout": frozenset({"glob", "grep", "read", "shell"}),
    "correctness-critic": frozenset({"glob", "grep", "read"}),
    "integration-critic": frozenset({"glob", "grep", "read"}),
    "planner": frozenset({"glob", "grep", "read", "webfetch", "websearch"}),
    "security-critic": frozenset({"glob", "grep", "read"}),
}
#: The implementation role: what it must be allowed, and what it must be denied.
WRITABLE_ROLE = "elite-coder"
WRITABLE_ALLOW = frozenset({"edit", "read", "shell"})
WRITABLE_DENY = frozenset({"question", "subagent"})
ROLES = tuple(sorted(set(READ_ONLY_GRANTS) | {WRITABLE_ROLE}))

#: v1 permission key -> the v2 action OpenCode translates it to.
LEGACY_KEYS = {
    "apply_patch": "edit",
    "bash": "shell",
    "patch": "edit",
    "task": "subagent",
    "write": "edit",
}
#: The permission actions `opencode debug agents` reported on OpenCode 2.2.5 (#62).
V2_ACTIONS = frozenset({"browser", "edit", "external_directory", "glob", "grep", "question",
                        "read", "shell", "skill", "subagent", "webfetch", "websearch"})
#: The only top-level frontmatter keys a role file may carry: the ones this check reads.
ALLOWED_KEYS = ("description", "mode", "permission")

_KEY = r"""(?:"([^"]+)"|'([^']+)'|([A-Za-z_][A-Za-z0-9_.-]*))"""
_BLOCK_RE = re.compile(r"^permission[ \t]*:[ \t]*(?:#.*)?$")
_ENTRY_RE = re.compile(r"^[ \t]+" + _KEY + r"[ \t]*:[ \t]*(.*)$")
_TOP_RE = re.compile(r"^" + _KEY + r"[ \t]*:(?:[ \t].*)?$")


def top_level_keys(text: str) -> list[str]:
    """The frontmatter's top-level keys, in file order, repeats included.

    Indented lines (a key's own value), blank lines and comments are not keys.
    Raises ``ValueError`` when the frontmatter is absent and on a top-level line
    that is not a plain ``key:`` (a flow map, a merge key, a list item): such a
    line could carry a key this check would not see.
    """
    found = frontmatter.match(text)
    if not found:
        raise ValueError("no '---' frontmatter fence")
    keys: list[str] = []
    for number, line in enumerate(found.group(1).splitlines(), 2):
        if not line.strip() or line[0] in " \t" or line.startswith("#"):
            continue
        key = _TOP_RE.match(line)
        if not key:
            raise ValueError("frontmatter line %d: not a top-level 'key:' line: %r" % (number, line))
        keys.append(key.group(1) or key.group(2) or key.group(3))
    return keys


def key_problems(keys: list[str]) -> list[str]:
    """Every top-level key outside :data:`ALLOWED_KEYS`, and every key that repeats."""
    out: list[str] = []
    for key in sorted(set(keys) - set(ALLOWED_KEYS)):
        why = ("OpenCode folds the legacy tools map into the agent's permission rules"
               if key == "tools" else "a key this check does not read could change what the host enforces")
        out.append("frontmatter key %r is not allowed (allowed: %s): %s" % (key, ", ".join(ALLOWED_KEYS), why))
    for key in sorted(key for key in set(keys) if keys.count(key) > 1):
        out.append("frontmatter key %r appears more than once: this check reads the first, "
                   "a YAML loader keeps the last" % key)
    return out


def permission_entries(text: str) -> list[tuple[str, str]]:
    """The role's ``permission`` map as ordered ``(action, effect)`` pairs.

    Order is the point: the host applies the last matching rule. Raises
    ``ValueError`` when the frontmatter or the block is absent or empty, on a
    duplicate key, on an effect that is not allow/ask/deny, and on any line it
    cannot read (a nested per-pattern map included).
    """
    found = frontmatter.match(text)
    if not found:
        raise ValueError("no '---' frontmatter fence")
    lines = found.group(1).splitlines()
    start = next((i for i, line in enumerate(lines) if _BLOCK_RE.match(line)), None)
    if start is None:
        raise ValueError("no permission block in the frontmatter")
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    for number, line in enumerate(lines[start + 1:], start + 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] not in " \t":
            break  # the next top-level key ends the block
        entry = _ENTRY_RE.match(line)
        if not entry:
            raise ValueError("frontmatter line %d: not a 'key: effect' permission entry: %r" % (number, line))
        key = entry.group(1) or entry.group(2) or entry.group(3)
        effect = entry.group(4).split("#", 1)[0].strip()
        if effect not in EFFECTS:
            raise ValueError("frontmatter line %d: permission %r has effect %r (allowed: %s)"
                             % (number, key, effect, ", ".join(EFFECTS)))
        if key in seen:
            raise ValueError("frontmatter line %d: duplicate permission key %r" % (number, key))
        seen.add(key)
        entries.append((key, effect))
    if not entries:
        raise ValueError("the permission block is empty")
    return entries


def _matches(pattern: str, action: str) -> bool:
    """OpenCode's wildcard match: ``*`` is any run of characters, ``?`` any one."""
    regex = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern)
    return re.fullmatch(regex, action, re.DOTALL) is not None


def _matching(rules, action: str) -> list[tuple[str, str]]:
    """The ``(key, effect)`` rules that apply to ``action``, in order (a v1 key is
    matched as the v2 action the host translates it to)."""
    return [(key, effect) for key, effect in rules if _matches(LEGACY_KEYS.get(key, key), action)]


def deciding(entries: list[tuple[str, str]], action: str) -> tuple[str, str]:
    """The rule OpenCode applies to ``action`` under a role's ``entries``, as ``(key, effect)``.

    A model of the host's rule, not the host: :data:`HOST_DEFAULT` comes first,
    then the role's entries in file order, and the LAST rule whose key matches
    decides. The default's ``*`` matches every action, so there is always one.
    """
    return _matching(HOST_DEFAULT + tuple(entries), action)[-1]


def effective(entries: list[tuple[str, str]], action: str) -> str:
    """The effect OpenCode applies to ``action``: that of the :func:`deciding` rule."""
    return deciding(entries, action)[1]


def _unmet(entries: list[tuple[str, str]], actions, want: str, message: str) -> list[str]:
    """One ``message`` per action the role's OWN map does not decide as ``want``.

    The map must decide each action the policy names: its rules come after the
    host's default and win whatever that default is, while an action the map
    leaves unmatched rests on a default this module only models.
    """
    out = []
    for action in sorted(actions):
        own = _matching(entries, action)
        if not own:
            out.append("%s (no rule in the map matches it, so OpenCode's default would decide)"
                       % (message % action))
        elif own[-1][1] != want:
            out.append("%s (the last rule that matches it is %r: %s)" % ((message % action,) + own[-1]))
    return out


def problems(role: str, entries: list[tuple[str, str]]) -> list[str]:
    """Every way ``entries`` violates the policy for ``role``; ``[]`` when it holds."""
    if role not in ROLES:
        return ["unknown role %r: this policy states no grant for it" % role]
    out = ["v1 permission key %r: OpenCode v2 names this action %r" % (key, LEGACY_KEYS[key])
           for key, _ in entries if key in LEGACY_KEYS]
    for key, _ in entries:
        if key not in LEGACY_KEYS and key not in V2_ACTIONS and not set(key) & set("*?"):
            out.append("permission key %r names no OpenCode v2 action (known: %s): the entry decides nothing"
                       % (key, ", ".join(sorted(V2_ACTIONS))))
    if role == WRITABLE_ROLE:
        out.extend(_unmet(entries, WRITABLE_ALLOW, "allow", "must allow %r"))
        out.extend(_unmet(entries, WRITABLE_DENY, "deny", "must deny %r"))
        return out
    if not entries or entries[0] != (CATCH_ALL, "deny"):
        out.append('a read-only role must open with "*": deny (first entry is %s); OpenCode\'s own '
                   'default allows every action the map does not name'
                   % ("%r: %s" % entries[0] if entries else "absent"))
    grant = READ_ONLY_GRANTS[role]
    for key in sorted({key for key, effect in entries if effect == "allow"} - grant):
        out.append("allows %r, which is outside this role's grant (%s)" % (key, ", ".join(sorted(grant))))
    out.extend(_unmet(entries, grant, "allow", "does not allow %r, which this role needs"))
    for key, effect in entries:
        if effect == "ask":
            out.append("%r is set to ask: a subagent cannot ask, so the call would stall" % key)
    return out


def check_dir(agent_dir: pathlib.Path) -> tuple[int, list[str]]:
    """``(role files read, problems)`` for ``agent_dir``; each problem is prefixed with its role."""
    out: list[str] = []
    present = {path.stem: path for path in sorted(agent_dir.glob("*.md"))}
    for role in ROLES:
        if role not in present:
            out.append("%s: role file is missing" % role)
    for role, path in present.items():
        try:
            text = path.read_text(encoding="utf-8")
            found = key_problems(top_level_keys(text)) + problems(role, permission_entries(text))
        except (OSError, ValueError) as exc:
            found = [str(exc)]
        out.extend("%s: %s" % (role, problem) for problem in found)
    return len(present), out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the OpenCode role permission maps.")
    parser.add_argument("--dir", type=pathlib.Path, default=_ROOT.joinpath(*AGENT_DIR),
                        help="directory holding the role files (default: the repository's)")
    args = parser.parse_args(argv)
    if not args.dir.is_dir():
        sys.stderr.write("opencode-roles: %s is not a directory\n" % args.dir)
        return 2
    checked, found = check_dir(args.dir)
    for problem in found:
        sys.stderr.write("opencode-roles: %s\n" % problem)
    if found:
        return 1
    sys.stdout.write("opencode-roles: %d role file(s) satisfy the permission policy\n" % checked)
    return 0


if __name__ == "__main__":
    sys.exit(main())
