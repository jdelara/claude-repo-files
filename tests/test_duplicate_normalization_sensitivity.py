from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import duplicate_normalization_sensitivity as dns  # noqa: E402


class NormalizationTests(unittest.TestCase):
    def test_line_endings_keep_inner_structure(self):
        self.assertEqual(dns.normalize_line_endings("# A  \r\n\r\n  b\r\n"), "# A\n\n  b")
        self.assertNotEqual(dns.normalize_line_endings("a\nb"), dns.normalize_line_endings("a b"))

    def test_whitespace(self):
        self.assertEqual(dns.normalize_whitespace(" a\r\n\n b\tc "), "a b c")

    def test_group_statistics(self):
        stats = dns.group_statistics([("h", "r1"), ("h", "r1"), ("h", "r2"), ("k", "r3"), ("k", "r3"), ("z", "r4")])
        self.assertEqual((stats["duplicate_groups"], stats["files_in_duplicate_groups"]), (2, 5))
        self.assertEqual((stats["cross_repository_groups"], stats["files_in_cross_repository_groups"]), (1, 3))
        self.assertEqual((stats["within_repository_groups"], stats["repositories_with_within_groups"]), (2, 2))


if __name__ == "__main__":
    unittest.main()
