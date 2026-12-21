from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import curated_tree_check as ctc  # noqa: E402


class CuratedTreeCheckTests(unittest.TestCase):
    def test_describe_finds_fences_and_diagrams(self):
        text = "# Title\n- item\n```bash\nls\n```\n```mermaid\ngraph TD\n```\n"
        key, row = ctc.describe(("k", text))
        self.assertEqual(key, "k")
        self.assertTrue(row["headed"] and row["lists"] and row["fenced"] and row["shell"] and row["diagram"])
        self.assertEqual(row["bytes"], len(text.encode()))

    def test_text_hash_is_stable(self):
        self.assertEqual(ctc.text_hash("a"), ctc.text_hash("a"))
        self.assertNotEqual(ctc.text_hash("a"), ctc.text_hash("b"))

    def test_direct_coverage_per_band(self):
        bands = ctc.direct_coverage([10, 20000], [10, 30, 20000, 20001])
        self.assertEqual(bands[0]["coverage_pct"], 50.0)
        self.assertEqual(bands[5]["coverage_pct"], 100.0)  # 15,001-20,000
        self.assertEqual(bands[6]["coverage_pct"], 0.0)  # 20,001-50,000
        self.assertIsNone(bands[7]["coverage_pct"])


if __name__ == "__main__":
    unittest.main()
