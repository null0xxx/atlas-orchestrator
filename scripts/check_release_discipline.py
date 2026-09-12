"""A version may not be bumped until the version before it was tagged.

WHY THIS EXISTS, measured rather than supposed. On 2026-09-12 this repository's
manifest version moved **seventeen times in one day** and produced **two tags**.
Fifteen of those bumps were not releases at all — they were commits wearing a
version number, and for every one of them `README.md` instructed
`git clone --branch v<current>` against a tag that did not exist.

The cause was not carelessness, it was an absent concept: **this project had no
release process.** No `make` target, no policy document, no checklist — and on
this distribution channel the manifest version *is* the delivery trigger, because
`claude plugin update` compares versions and refetches. So a content fix that had
to reach a user had no way to do it except to impersonate a release. Given one
lever, everything became that lever.

THE RULE. `version` may not move from X to Y unless **X is tagged**. That makes a
bump a deliberate act with a durable artefact behind it, and makes untagged
version churn impossible rather than merely discouraged. A release is then what it
claims to be: a tagged commit a user can clone, not a number that moved.

AND THE OTHER HALF, which no gate can enforce: **do not bump to test.** The README
already documents `claude --plugin-dir .` for exactly that, and it needs no version
at all. The seventeen bumps happened while that sentence sat in the README unread.

SCOPE, deliberately narrow. Only the IMMEDIATELY PRECEDING version is checked. The
fifteen historical untagged versions are **not** retroactively demanded: a tag
asserts "this commit is that release", and manufacturing them now to satisfy a
gate would be a retroactive claim about history — the class this project corrects,
not commits. The rule is forward-looking by design.

PROOF BOUNDARY. This proves a tag EXISTS LOCALLY for the preceding version. It
does not prove the tag was pushed, that a GitHub Release was published, or that
the tag points where it should — `tests/test_release_tag_exists.py` covers the
last of those for the current version; the first two need the remote, which these
gates do not reach and must not, because `make ci` is offline by design. They stay
release-checklist items, written down rather than implied.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_MANIFEST = _ROOT / ".claude-plugin" / "plugin.json"
_CHANGELOG = _ROOT / "CHANGELOG.md"

_ENTRY_RE = re.compile(r"^## \[(?P<version>[^\]]+)\]", re.M)


def released_versions(text: str) -> list[str]:
    """Versions in CHANGELOG order, newest first."""
    return _ENTRY_RE.findall(text)


def preceding_version(current: str, entries: list[str]) -> str | None:
    """The version released immediately before `current`, or None if it is the first."""
    if current not in entries:
        return None
    i = entries.index(current)
    return entries[i + 1] if i + 1 < len(entries) else None


def tag_exists(version: str, root: Path = _ROOT) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", "v%s^{commit}" % version],
        capture_output=True, text=True,
    )
    return proc.returncode == 0


def main(argv=None) -> int:
    if subprocess.run(["git", "-C", str(_ROOT), "rev-parse", "--is-inside-work-tree"],
                      capture_output=True).returncode != 0:
        print("release-discipline: not a git work tree — nothing to check.")
        return 0

    current = json.loads(_MANIFEST.read_text(encoding="utf-8"))["version"]
    entries = released_versions(_CHANGELOG.read_text(encoding="utf-8"))

    if current not in entries:
        print("release-discipline: manifest says %s but CHANGELOG has no `## [%s]` "
              "entry. Every shipped version states what changed in it." % (current, current))
        return 1

    previous = preceding_version(current, entries)
    if previous is None:
        print("release-discipline: %s is the first entry — nothing precedes it." % current)
        return 0

    if not tag_exists(previous):
        print(
            "RELEASE DISCIPLINE: version moved to %s, but v%s was never tagged.\n\n"
            "  A version may not be bumped until the version before it is tagged. On this\n"
            "  distribution channel a bump IS the delivery — `claude plugin update` compares\n"
            "  versions and refetches — so an untagged bump ships to users with nothing they\n"
            "  can clone. Measured 2026-09-12: seventeen bumps, two tags.\n\n"
            "  Either tag the release you already shipped:\n"
            "      git tag -a v%s -m \"v%s — …\" <the commit that carried it>\n"
            "      git push origin v%s\n"
            "  or, if %s was never meant to ship, fold it into %s rather than leaving a\n"
            "  version number nobody can check out.\n\n"
            "  And for local iteration do not bump at all — `claude --plugin-dir .` loads the\n"
            "  working tree and needs no version."
            % (current, previous, previous, previous, previous, previous, current)
        )
        return 1

    print("release-discipline: %s follows v%s, which is tagged." % (current, previous))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
