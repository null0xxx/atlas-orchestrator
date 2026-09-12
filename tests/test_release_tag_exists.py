"""README's pinned-release instructions must point at a tag that EXISTS.

WHY THIS EXISTS. `README.md` tells a user who wants reproducibility to run
`git clone --branch v<current>` and links `releases/tag/v<current>`. Both strings
are kept in step with the manifest by `tests/test_version_consistency.py` — which
pins that they name the CURRENT version, and nothing more. Whether that version was
ever tagged, nobody checked.

Measured 2026-09-12: the repository carried twelve tags, the newest `v1.5.3.1`, and
the manifest read `3.3.0`. **Fifteen releases shipped untagged**, and for every one
of them the README instructed a clone command that fails and linked a release page
that 404s. A version-consistency gate proved the two numbers matched each other
while both pointed at nothing — consistency is not existence.

This closes that: the tag the README names must resolve.

PROOF BOUNDARY. This proves the tag EXISTS and that the README names it. It does
not prove the tag points at the right commit, that a GitHub Release was published,
or that the tag was pushed — a local-only tag passes here and still 404s for a
user. Those need the remote, which this suite does not reach; they stay a release
checklist item, recorded rather than implied.

SKIPS, NEVER SILENTLY PASSES. Outside a git work tree (a tarball install, some CI
checkouts) there is nothing to check, so this skips loudly rather than reporting a
pass it did not earn.
"""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_MANIFEST = _ROOT / ".claude-plugin" / "plugin.json"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(_ROOT), *args],
                          capture_output=True, text=True)


class TestReleaseTagExists(unittest.TestCase):

    def setUp(self) -> None:
        if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
            self.skipTest("not a git work tree — nothing to verify")
        self.version = json.loads(_MANIFEST.read_text(encoding="utf-8"))["version"]
        self.readme = (_ROOT / "README.md").read_text(encoding="utf-8")

    def test_the_readme_pins_a_tag_that_resolves(self):
        """The clone command README gives must actually work."""
        tag = "v%s" % self.version
        self.assertIn("--branch %s" % tag, self.readme,
                      "README's pinned-clone example does not name %s" % tag)
        self.assertEqual(
            _git("rev-parse", "--verify", "%s^{commit}" % tag).returncode, 0,
            "README tells users `git clone --branch %s`, but that tag does not "
            "exist. Tag the release (and push the tag) before shipping the bump — "
            "a clone command that fails is worse than no instruction." % tag,
        )

    def test_the_release_link_names_the_same_tag(self):
        self.assertIn("releases/tag/v%s" % self.version, self.readme)

    def test_the_tag_is_not_older_than_the_manifest_it_claims(self):
        """A tag reused from an earlier release would resolve and still be wrong."""
        tag = "v%s" % self.version
        show = _git("show", "%s:.claude-plugin/plugin.json" % tag)
        if show.returncode != 0:
            self.skipTest("tag %s has no manifest at that revision" % tag)
        self.assertEqual(
            json.loads(show.stdout)["version"], self.version,
            "tag %s points at a commit whose manifest says a different version" % tag,
        )
