"""The one canonical YAML-frontmatter fence primitive (stdlib-only).

The top-level field parser :func:`parse_fields` (used by the role/skill frontmatter
schema gate) and the negative-gate role-file stripper build on this single regex
so encoding handling is fixed in exactly one place (F7). The parser lived in the
retired skill-registry builder until B9 (#48) removed the vendored catalogue it
served; its parsing logic moved here unchanged (only the error wording and this
docstring were retargeted). It is
BOM-aware (an optional leading U+FEFF) AND CRLF-aware (``\\r?\\n`` at every line
break), closing the opposite blind spots the two former copies each had.
``group(1)`` captures the inner frontmatter block; ``match.end()`` is the offset
just past the closing fence.

The primitive is PURE (string -> parsed) and treats the text as untrusted DATA
(SAFE-2): it never interprets the content, only locates the fence. Each caller
keeps its own raise-vs-passthrough policy on the missing-fence case on top of
this shared match.
"""
from __future__ import annotations

import re

# ``\ufeff?``  optional leading UTF-8 BOM              (was missing from the registry parser's copy)
# ``\r?\n``     CRLF- or LF-terminated lines           (was missing from run_negative_gate's copy)
# ``(.*?)``     the inner frontmatter block             (consumed by parse_fields via group(1))
# ``\r?\n?``    optional newline after the closing fence (run_negative_gate slices at end())
FRONTMATTER_RE = re.compile(
    r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n?",
    re.DOTALL,
)


def match(text: str) -> "re.Match[str] | None":
    """Return the leading-frontmatter match, or ``None`` when no fence is present."""
    return FRONTMATTER_RE.match(text)


# Top-level `key: value` (indented lines belong to nested blocks and are skipped).
_KV_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)[ \t]*:[ \t]*(.*)$")


def parse_fields(text: str) -> dict[str, str]:
    """Parse the top-level ``key: value`` pairs of a leading frontmatter block.

    stdlib-only YAML subset: only unindented ``key: value`` lines are read --
    nested blocks (``metadata:``, ``tags:`` lists, ...) are ignored, a key with an
    empty value maps to ``""``, and one level of surrounding single/double quotes
    is stripped. Raises ``ValueError`` when the ``---`` fences are absent.
    """
    found = FRONTMATTER_RE.match(text)
    if not found:
        raise ValueError("no '---' frontmatter fence")
    fields: dict[str, str] = {}
    for line in found.group(1).splitlines():
        if not line.strip() or line[0] in " \t":
            continue  # blank line or nested (indented) content -- not a top-level key
        kv = _KV_RE.match(line)
        if not kv:
            continue
        value = kv.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[kv.group(1)] = value
    return fields
