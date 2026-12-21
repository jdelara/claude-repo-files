from __future__ import annotations

import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import size_coverage_bias as scb  # noqa: E402


class BiasTests(unittest.TestCase):
    def test_interval_and_band(self):
        self.assertEqual([scb.interval(s) for s in (0, 1, 200, 201, 400, 401)], [0, 0, 0, 1, 1, 2])
        self.assertEqual([scb.band(s) for s in (0, 1000, 1001, 60000)], [0, 0, 1, 7])

    def test_weighted_quantile(self):
        self.assertEqual(scb.weighted_quantile([(1, 1), (2, 1), (3, 1), (4, 1)], .5), 2)
        self.assertEqual(scb.weighted_quantile([(1, 1), (10, 9)], .5), 10)

    def test_github_weights(self):
        self.assertEqual(scb.github_weights({0: 10, 5: 10}, Counter({0: 10, 5: 2})), {0: 1.0, 5: 5.0})
        self.assertEqual(scb.github_weights({0: 3}, Counter({0: 6})), {0: 1.0})

    def test_tree_coverage_leaves_the_file_out(self):
        files = [("one", 10, True),                       # selected only through itself: not used
                 ("two", 10, True), ("two", 10, False),   # only the second can be judged
                 ("three", 10, True), ("three", 20, True), ("three", 7000, False)]
        result = scb.tree_coverage(files)
        self.assertEqual((result[0]["files"], result[0]["in_corpus"]), (3, 2))
        self.assertEqual((result[3]["files"], result[3]["coverage_pct"]), (1, 0.0))

    def test_features_and_statistics(self):
        _, small = scb.features(("a", "@AGENTS.md", 10))
        _, large = scb.features(("b", "# Title\n## Architecture\n- item\n" + "text here\n" * 300, 3000))
        self.assertTrue(small["agents_import"] and small["pointer"] and not small["headed"])
        self.assertTrue(large["heading_architecture"] and large["lists"] and large["sections"] == 2)
        extra = {"fenced": True, "shell": False, "diagram": False, "copied_across_repositories": False}
        rows = [{"bytes": 10, **small, **extra}, {"bytes": 3000, **large, **extra}]
        result = scb.statistics(rows, lambda size: 3.0 if size > 1000 else 1.0)
        self.assertEqual((result["pct_at_least_200_lines"], result["pct_agents_import"]), (75.0, 25.0))
        self.assertEqual(result["pct_architecture_among_headed"], 100.0)
        self.assertEqual(small["tokens"], 3)  # ceil(10 characters / 3.5)
        self.assertIn("p50", result["tokens"])


if __name__ == "__main__":
    unittest.main()
