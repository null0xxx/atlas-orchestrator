"""The host inventory checker keeps package and expanded counts distinct."""
from __future__ import annotations

import unittest

from scripts import runtime_discovery as discovery


class TestRuntimeDiscovery(unittest.TestCase):
    def test_expected_host_inventory_is_156_with_37_nested(self):
        for host in ("codex", "opencode"):
            names = discovery.expected_names(host=host)
            self.assertEqual(len(names), 156)
            report = discovery.validate_names(names, host=host)
            self.assertEqual(report["entries"], 156)
            self.assertEqual(report["nested"], 37)

    def test_missing_or_extra_name_fails(self):
        names = discovery.expected_names()
        names.remove("code-mentor")
        with self.assertRaisesRegex(ValueError, "missing"):
            discovery.validate_names(names)


if __name__ == "__main__":
    unittest.main()
