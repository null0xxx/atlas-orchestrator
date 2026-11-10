"""Shared-source host templates -- one text, several host renderings (ticket B8, #47).

WHAT IT IS. A small, pure seam with two functions:

* :func:`render` ``(template, host, hosts) -> text`` returns one host's text.
* :func:`merge` ``(variants, hosts) -> template`` builds a template from the
  per-host texts, so that ``render(merge(v, hosts), h, hosts) == v[h]`` for every
  host, byte for byte (the round-trip property the tests pin).

The orchestrator skills and role definitions are kept ONCE, as templates under
``references/host-sources/``. Text shared by every host is written once; where
hosts differ (tool wire names, dispatch mechanics, sandbox statements, the
frontmatter a host consumes) the template holds a HOST REGION::

    <!-- atlas-host: claude -->
    ...claude lines...
    <!-- atlas-host: codex opencode -->
    ...lines codex and opencode share...
    <!-- atlas-host-end -->

INVARIANTS (each a :class:`TemplateError`, naming the line).

* Every region names every declared host exactly once, and no other host.
* Markers are whole lines starting in column 0; anything else that looks like
  a marker (indented, missing the colon, empty host list) is refused rather
  than passed through as content.
* An alternative that must end WITHOUT a newline (the last line of a file) is
  marked ``<!-- atlas-host: claude ; noeol -->``; its stored final newline is
  dropped on render. This keeps every marker on its own line.
* :func:`merge` refuses variant text that already contains marker lines, so a
  template can never be ambiguous.

Stdlib only; no I/O. The generator (:mod:`scripts.hostbundle`) owns files.
"""
from __future__ import annotations

import difflib
import re

_OPEN_RE = re.compile(r"<!-- atlas-host: ([a-z0-9-]+(?: [a-z0-9-]+)*)( ; noeol)? -->\n?")
_END = "<!-- atlas-host-end -->"
_PREFIX = "<!-- atlas-host"


class TemplateError(ValueError):
    """A template or a set of variants that cannot be rendered or merged."""


def _is_marker_like(line: str) -> bool:
    return line.lstrip().startswith(_PREFIX)


def _check_hosts(hosts) -> tuple[str, ...]:
    hosts = tuple(hosts)
    if not hosts or len(set(hosts)) != len(hosts):
        raise TemplateError("hosts must be a non-empty list of distinct names")
    return hosts


def render(template: str, host: str, hosts) -> str:
    """Return ``host``'s text from ``template``; every region is validated."""
    hosts = _check_hosts(hosts)
    if host not in hosts:
        raise TemplateError("unknown host %r (declared: %s)" % (host, " ".join(hosts)))
    out: list[str] = []
    region: list[tuple[tuple[str, ...], bool, list[str], int]] | None = None
    opened_at = 0
    for number, line in enumerate(template.splitlines(keepends=True), 1):
        if not _is_marker_like(line):
            if region is None:
                out.append(line)
            else:
                region[-1][2].append(line)
            continue
        if line.rstrip("\n") == _END:
            if region is None:
                raise TemplateError("line %d: region end without an open region" % number)
            out.append(_select(region, host, hosts, opened_at))
            region = None
            continue
        match = _OPEN_RE.fullmatch(line)
        if match is None:
            raise TemplateError("line %d: malformed host marker %r" % (number, line.rstrip("\n")))
        if region is None:
            region, opened_at = [], number
        region.append((tuple(match.group(1).split(" ")), bool(match.group(2)), [], number))
    if region is not None:
        raise TemplateError("line %d: unclosed host region" % opened_at)
    return "".join(out)


def _select(region, host: str, hosts: tuple[str, ...], opened_at: int) -> str:
    seen: dict[str, int] = {}
    chosen = None
    for names, noeol, lines, number in region:
        for name in names:
            if name not in hosts:
                raise TemplateError("line %d: region names undeclared host %r" % (number, name))
            if name in seen:
                raise TemplateError("line %d: host %r appears twice in the region opened at line %d"
                                    % (number, name, opened_at))
            seen[name] = number
        if host in names:
            chosen = (noeol, lines, number)
    missing = [h for h in hosts if h not in seen]
    if missing:
        raise TemplateError("line %d: region omits host(s) %s" % (opened_at, ", ".join(missing)))
    noeol, lines, number = chosen
    text = "".join(lines)
    if noeol:
        if not text.endswith("\n"):
            raise TemplateError("line %d: a noeol alternative must hold at least one line" % number)
        text = text[:-1]
    return text


def merge(variants: dict[str, str], hosts) -> str:
    """Build a template whose rendering for each host is ``variants[host]``.

    The first host is the base; every other host is aligned to it line by line
    and each stretch where any host differs becomes one region. Stretches equal
    for all hosts are written once. Deterministic for a given input.
    """
    hosts = _check_hosts(hosts)
    if set(variants) != set(hosts):
        raise TemplateError("variants must cover exactly the hosts %s" % " ".join(hosts))
    lines = {}
    for host in hosts:
        lines[host] = variants[host].splitlines(keepends=True)
        if any(_is_marker_like(line) for line in lines[host]):
            raise TemplateError("variant %r already contains host-marker text" % host)
    base = lines[hosts[0]]
    opcodes = {h: difflib.SequenceMatcher(None, base, lines[h], autojunk=False).get_opcodes()
               for h in hosts[1:]}
    spans = sorted((i1, i2) for ops in opcodes.values() for tag, i1, i2, _, _ in ops if tag != "equal")
    regions: list[list[int]] = []
    for start, end in spans:
        if regions and start <= regions[-1][1]:
            regions[-1][1] = max(regions[-1][1], end)
        else:
            regions.append([start, end])
    out: list[str] = []
    cursor = 0
    for start, end in regions:
        out.extend(base[cursor:start])
        slices = {hosts[0]: base[start:end]}
        for h in hosts[1:]:
            slices[h] = lines[h][_earliest(opcodes[h], start):_latest(opcodes[h], end)]
        out.append(_region(slices, hosts))
        cursor = end
    out.extend(base[cursor:])
    return "".join(out)


def _earliest(ops, b: int) -> int:
    for tag, i1, i2, j1, j2 in ops:
        if i1 <= b <= i2:
            return j1 + (b - i1) if tag == "equal" else j1
    raise TemplateError("internal: base index %d outside the alignment" % b)


def _latest(ops, b: int) -> int:
    for tag, i1, i2, j1, j2 in reversed(ops):
        if i1 <= b <= i2:
            return j1 + (b - i1) if tag == "equal" else j2
    raise TemplateError("internal: base index %d outside the alignment" % b)


def _region(slices: dict[str, list[str]], hosts: tuple[str, ...]) -> str:
    groups: list[tuple[list[str], str]] = []
    for h in hosts:
        text = "".join(slices[h])
        for names, existing in groups:
            if existing == text:
                names.append(h)
                break
        else:
            groups.append(([h], text))
    parts = []
    for names, text in groups:
        noeol = bool(text) and not text.endswith("\n")
        parts.append("<!-- atlas-host: %s%s -->\n" % (" ".join(names), " ; noeol" if noeol else ""))
        parts.append(text + "\n" if noeol else text)
    parts.append(_END + "\n")
    return "".join(parts)
