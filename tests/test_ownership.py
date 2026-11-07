"""Tests for scripts/ownership.py — A10 (#38), the installer's ownership proof.

A host path is Atlas's to move only when an install receipt proves it: the path is
listed in a valid receipt, it is a symlink resolving inside the recorded managed root,
and no parent is a symlink. Every other case is UNOWNED with a reason, and the caller
removes nothing.
"""
from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest

from scripts import ownership

_SHA = "a" * 40


class _Fixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = pathlib.Path(self._tmp.name) / "home"
        self.checkout = self.home / ".local" / "share" / "atlas-orchestrator" / "current"
        (self.checkout / ".git").mkdir(parents=True)
        (self.checkout / ".git" / "HEAD").write_text(_SHA + "\n")
        self.receipt = self.home / ".local" / "share" / "atlas-orchestrator" / "install.json"
        self.root = self.home / ".gemini"
        self.link = self.root / "config" / "plugins" / "atlas-orchestrator"
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.checkout, target_is_directory=True)
        self.write_receipt()

    def write_receipt(self, **changes):
        value = {"checkout": str(self.checkout), "previous": None, "current": _SHA,
                 "ref": "v4.9.0", "backup": None, "links": [str(self.link)],
                 "host_commands": {}, "status": "installed"}
        value.update(changes)
        self.receipt.write_text(json.dumps(value))

    def prove(self, path=None):
        return ownership.prove(path or self.link, self.receipt, managed_root=self.checkout,
                               host_roots=(self.root, self.home / ".codex"))


class TestOwned(_Fixture):
    def test_a_v490_managed_symlink_is_owned(self):
        proof = self.prove()
        self.assertTrue(proof.owned, proof.reason)
        self.assertEqual(proof.path, str(self.link))

    def test_a_link_to_a_path_inside_the_managed_root_is_owned(self):
        (self.checkout / "dist").mkdir()
        self.link.unlink()
        self.link.symlink_to(self.checkout / "dist", target_is_directory=True)
        self.assertTrue(self.prove().owned)


class TestCheckoutIdentity(_Fixture):
    def test_the_checkout_is_compared_by_resolved_identity(self):
        alias = self.home / "alias-of-current"
        alias.symlink_to(self.checkout, target_is_directory=True)
        self.write_receipt(checkout=str(alias))
        self.assertTrue(self.prove().owned, self.prove().reason)


class TestLegacyAnchor(_Fixture):
    """B1: v4.9.0 rewrote `links` on every apply, dropping links it did not create."""

    def prove_legacy(self, path=None):
        return ownership.prove(path or self.link, self.receipt, managed_root=self.checkout,
                               host_roots=(self.root,), legacy_paths=(self.link,))

    def test_an_unlisted_legacy_destination_is_owned_and_the_anchor_is_named(self):
        self.write_receipt(links=[])
        proof = self.prove_legacy()
        self.assertTrue(proof.owned, proof.reason)
        self.assertIn("legacy fixed destination", proof.reason)
        self.assertFalse(self.prove().owned)  # without the anchor: "not listed"

    def test_a_listed_link_names_the_receipt_anchor(self):
        self.assertIn("anchor: receipt links", self.prove_legacy().reason)

    def test_the_legacy_anchor_does_not_excuse_any_other_clause(self):
        cases = {
            "hash mismatch": lambda: self.write_receipt(links=[], current="b" * 40),
            "invalid schema": lambda: self.write_receipt(links=[], status="installing"),
            "managed root": lambda: self.write_receipt(links=[], checkout=str(self.home / "x")),
        }
        for fragment, setup in cases.items():
            with self.subTest(fragment):
                setup()
                proof = self.prove_legacy()
                self.assertFalse(proof.owned)
                self.assertIn(fragment, proof.reason)
        self.write_receipt(links=[])
        self.link.unlink()
        self.link.mkdir()
        self.assertIn("not a symlink", self.prove_legacy().reason)
        self.link.rmdir()
        other = self.home / "other"
        other.mkdir()
        self.link.symlink_to(other, target_is_directory=True)
        self.assertIn("outside the managed root", self.prove_legacy().reason)

    def test_a_missing_receipt_still_proves_nothing(self):
        self.receipt.unlink()
        self.assertFalse(self.prove_legacy().owned)

    def test_only_the_named_legacy_path_is_anchored(self):
        self.write_receipt(links=[])
        sibling = self.link.parent / "other-plugin"
        sibling.symlink_to(self.checkout, target_is_directory=True)
        proof = self.prove_legacy(sibling)
        self.assertFalse(proof.owned)
        self.assertIn("not listed", proof.reason)


class TestUnowned(_Fixture):
    def assertUnowned(self, fragment):
        proof = self.prove()
        self.assertFalse(proof.owned)
        self.assertIn(fragment, proof.reason)
        return proof

    def test_missing_receipt(self):
        self.receipt.unlink()
        self.assertUnowned("missing receipt")

    def test_unparseable_receipt(self):
        self.receipt.write_text("{not json")
        self.assertUnowned("suspicious receipt")

    def test_bad_schema_links_not_a_list(self):
        self.write_receipt(links=str(self.link))
        self.assertUnowned("invalid schema")

    def test_bad_schema_receipt_not_an_object(self):
        self.receipt.write_text("[]")
        self.assertUnowned("invalid schema")

    def test_bad_schema_revision_is_not_a_hash(self):
        self.write_receipt(current="main")
        self.assertUnowned("invalid schema")

    def test_incomplete_install_receipt(self):
        self.write_receipt(status="installing")
        self.assertUnowned("invalid schema")

    def test_hash_mismatch_between_receipt_and_checkout(self):
        self.write_receipt(current="b" * 40)
        self.assertUnowned("hash mismatch")

    def test_unreadable_checkout_head_is_a_hash_mismatch(self):
        (self.checkout / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        self.assertUnowned("hash mismatch")

    def test_receipt_listing_a_path_outside_host_roots(self):
        self.write_receipt(links=[str(self.link), str(self.home / "Documents" / "notes")])
        self.assertUnowned("outside host roots")

    def test_receipt_listing_a_relative_path(self):
        self.write_receipt(links=[str(self.link), "relative/link"])
        self.assertUnowned("invalid schema")

    def test_receipt_recording_another_checkout(self):
        self.write_receipt(checkout=str(self.home / "elsewhere"))
        self.assertUnowned("managed root")

    def test_path_not_listed_in_receipt(self):
        self.write_receipt(links=[])
        self.assertUnowned("not listed")

    def test_a_real_directory_is_not_an_owned_link(self):
        self.link.unlink()
        self.link.mkdir()
        self.assertUnowned("not a symlink")

    def test_a_symlink_resolving_outside_the_managed_root(self):
        other = self.home / "other"
        other.mkdir()
        self.link.unlink()
        self.link.symlink_to(other, target_is_directory=True)
        self.assertUnowned("outside the managed root")

    def test_a_dangling_symlink(self):
        self.link.unlink()
        self.link.symlink_to(self.home / "missing", target_is_directory=True)
        self.assertUnowned("outside the managed root")

    def test_a_symlinked_parent(self):
        real = self.home / "real-plugins"
        (self.link.parent).rename(real)
        self.link.parent.symlink_to(real, target_is_directory=True)
        self.assertUnowned("symlinked parent")

    def test_a_path_outside_host_roots(self):
        stray = self.home / "stray"
        stray.symlink_to(self.checkout, target_is_directory=True)
        self.write_receipt(links=[str(self.link)])
        proof = self.prove(stray)
        self.assertFalse(proof.owned)
        self.assertIn("outside host roots", proof.reason)

    def test_prove_never_mutates_anything(self):
        before = sorted((str(p), p.is_symlink()) for p in self.home.rglob("*"))
        receipt = self.receipt.read_bytes()
        for _ in range(2):
            self.prove()
        self.assertEqual(before, sorted((str(p), p.is_symlink()) for p in self.home.rglob("*")))
        self.assertEqual(receipt, self.receipt.read_bytes())


class TestSeam(unittest.TestCase):
    def test_one_public_seam(self):
        public = sorted(name for name in vars(ownership) if not name.startswith("_")
                        and callable(getattr(ownership, name))
                        and getattr(getattr(ownership, name), "__module__", "") == ownership.__name__)
        self.assertEqual(public, ["Proof", "prove"])

    def test_the_module_has_no_deleting_call(self):
        source = pathlib.Path(ownership.__file__).read_text(encoding="utf-8")
        for token in ("unlink(", "rmtree(", "os.remove(", "rmdir(", "rename(", "replace(",
                      "import subprocess", "os.system("):
            self.assertNotIn(token, source)


if __name__ == "__main__":
    unittest.main()
