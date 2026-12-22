from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.agents_relation_figure import load_bars, save_figure


def summary(**counts):
    total = sum(counts.values())
    return {"interop": {"repos_with_root_pair": {"n": total},
                        "root_pair_relation": {key: {"n": n} for key, n in counts.items()}}}


class AgentsRelationFigureTests(unittest.TestCase):
    def test_merges_agents_md_side_and_orders_by_group(self):
        bars, total, omitted = load_bars(summary(unconnected=5, symlink=3, mention_in_agents_md=2,
                                                 prose_pointer_in_agents_md=1, mention_in_claude_md=4, unknown=1))
        self.assertEqual((total, omitted), (16, 1))
        self.assertEqual([(b.group, b.count) for b in bars], [("full", 3), ("pointer", 4), ("none", 5), ("none", 3)])
        self.assertAlmostEqual(bars[-1].pct, 18.75)

    def test_rejects_unlabelled_relation(self):
        with self.assertRaises(ValueError):
            load_bars(summary(unconnected=1, something_new=1))

    def test_rejects_counts_that_do_not_add_up(self):
        data = summary(unconnected=2)
        data["interop"]["repos_with_root_pair"]["n"] = 3
        with self.assertRaises(ValueError):
            load_bars(data)

    def test_writes_pdf(self):
        bars, total, _ = load_bars(summary(unconnected=2, symlink=1))
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "figure.pdf"
            save_figure(bars, total, output)
            self.assertTrue(output.read_bytes().startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
