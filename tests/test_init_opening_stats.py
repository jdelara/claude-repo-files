from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import init_opening_stats as ios  # noqa: E402

OPENING = ("# CLAUDE.md\n\nThis file provides guidance to Claude Code (claude.ai/code) "
           "when working with code in this repository.\n")


class InitOpeningStatsTests(unittest.TestCase):
    def test_opening_matches_only_at_the_start(self):
        self.assertTrue(ios.has_opening(OPENING))
        self.assertTrue(ios.has_opening("\ufeff" + OPENING.replace("\n", "\r\n")))
        self.assertFalse(ios.has_opening("Intro\n" + OPENING))
        self.assertFalse(ios.has_opening(""))

    def test_changed_opening_does_not_match(self):
        self.assertFalse(ios.has_opening(OPENING.replace("# CLAUDE.md", "# My project")))
        self.assertFalse(ios.has_opening(OPENING.replace("Claude Code (claude.ai/code)", "AI agents")))

    def test_describe_ignores_headings_inside_fences(self):
        row = ios.describe(("o/r", "h", OPENING + "## 1. Architecture\n```bash\n# Commands\nls\n```\n"))
        self.assertTrue(row["opening"] and row["headed"] and row["fenced"] and row["shell"])
        self.assertEqual(row["headings"], ["architecture"])
        self.assertFalse(ios.describe(("o/r", "h", None))["opening"])

    def test_summary_uses_the_right_denominators(self):
        files = [ios.describe(row) for row in (
            ("a/a", "1", OPENING + "## Architecture\n```sh\nls\n```\n"),
            ("a/a", "1", OPENING + "## Architecture\n"),
            ("b/b", "2", "## Architecture\n"),
            ("c/c", "3", "## Other\n```python\nx\n```\n"),
            ("d/d", "4", "no headings\n" * 200),
        )]
        result = ios.summarize(files)
        self.assertEqual(result["opening_files_pct"], 40.0)
        self.assertEqual(result["opening_repositories_pct"], 25.0)
        self.assertEqual(result["opening_distinct_contents"], 1)
        self.assertEqual(result["heading_files_with_opening_pct"]["architecture"], 66.67)
        others = result["groups"]["without_opening"]
        self.assertEqual(others["headings"]["architecture"]["pct_of_headed"], 50.0)
        self.assertEqual(others["long_files"], 1)
        self.assertEqual(others["shell_pct_of_fenced"], 0.0)


if __name__ == "__main__":
    unittest.main()
