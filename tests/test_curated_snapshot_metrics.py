from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from curated_snapshot_metrics import (  # noqa: E402
    is_root, measure, new_files, summarize, summarize_own_content, tree_files)
from miner.analyzers.notation import NotationAnalyzer  # noqa: E402
from miner.config import load_notations  # noqa: E402
from repo_context_analysis import File, Repo  # noqa: E402

RICH = "# Title\n\n- item\n\n```mermaid\ngraph TD\nA-->B\n```\n\n@AGENTS.md\n"


def metrics(content: str, content_hash: str):
    return measure(content, len(content.encode()), content_hash, NotationAnalyzer(load_notations()))


class CuratedSnapshotMetricsTests(unittest.TestCase):
    def test_measure_detects_each_property(self):
        row = metrics(RICH, "h")
        self.assertEqual(row.lines, 10)
        self.assertTrue(row.headings and row.lists and row.fenced and row.diagram and row.agents_import)
        plain = metrics("Read AGENTS.md first\n", "h")
        self.assertFalse(plain.headings or plain.lists or plain.fenced or plain.diagram or plain.agents_import)

    def test_empty_file(self):
        self.assertEqual(metrics("", "h")[:4], (0, 0, 0, 0))

    def test_copies_count_only_across_repositories(self):
        rows = {1: metrics("a", "x"), 2: metrics("a", "x"), 3: metrics("b", "y"), 4: metrics("b", "y")}
        result = summarize([("r1", 1), ("r2", 2), ("r3", 3), ("r3", 4)], rows)
        self.assertEqual(result["repositories"], 3)
        self.assertEqual(result["pct_copied_across_repositories"], 50.0)

    def test_own_content_excludes_pointers_and_empty_files(self):
        rows = {1: metrics("# Build\n\n" + "Run the full test suite before each commit.\n" * 200, "a"),
                2: metrics("@AGENTS.md\n", "b"), 3: metrics("", "c")}
        result = summarize_own_content([1, 2, 3], rows)
        self.assertEqual((result["files"], result["files_with_pointers_and_empty"]), (1, 3))
        self.assertEqual(result["lines_mean"], 202)
        self.assertEqual(result["pct_at_least_200_lines"], 100.0)

    def test_root_paths(self):
        self.assertTrue(is_root("CLAUDE.md") and is_root(".claude/claude.md"))
        self.assertFalse(is_root("docs/CLAUDE.md"))

    def test_new_files_need_new_commits_and_an_unseen_path(self):
        def repo(name, commit, *paths):
            files = {p: File(p, frozenset(), "100644", f"{commit}-{p}", False, "ok", None) for p in paths}
            return Repo({"full_name": name, "status": "ok", "tree_truncated": 0, "commit_sha": commit}, files=files)

        july = [repo("a", "1", "CLAUDE.md"), repo("b", "1", "CLAUDE.md")]
        head = {"a": repo("a", "2", "CLAUDE.md", "src/CLAUDE.md", "templates/CLAUDE.md"),
                "b": repo("b", "1", "CLAUDE.md", "src/CLAUDE.md")}
        self.assertEqual(new_files(july, head), ["2-src/CLAUDE.md"])

    def test_tree_files_skip_symlinks_unread_and_other_names(self):
        def file(path, mode="100644", status="ok"):
            return File(path, frozenset(), mode, "sha-" + path, False, status, None)

        files = [file("CLAUDE.md"), file("a/claude.md"), file("b/CLAUDE.md", mode="120000"),
                 file("c/CLAUDE.md", status="limit"), file("CLAUDE.md.tmp"), file("AGENTS.md")]
        repo = Repo({"full_name": "o/r"}, files={f.path: f for f in files})
        self.assertEqual(tree_files([repo]), [("o/r", "sha-CLAUDE.md", "CLAUDE.md"),
                                               ("o/r", "sha-a/claude.md", "a/claude.md")])


if __name__ == "__main__":
    unittest.main()
