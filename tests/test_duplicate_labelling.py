from __future__ import annotations

import contextlib
import csv
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import duplicate_labelling as dl  # noqa: E402


class StatisticsTests(unittest.TestCase):
    def test_kappa(self):
        self.assertEqual(dl.cohen_kappa(["a", "b"], ["a", "b"]), 1.0)
        # observed .75, expected .5
        self.assertEqual(dl.cohen_kappa(["a", "a", "b", "b"], ["a", "a", "b", "a"]), .5)
        self.assertIsNone(dl.cohen_kappa([], []))

    def test_clean(self):
        self.assertEqual(dl.clean("a\x00\r\nb"), "a\nb")
        self.assertEqual(dl.clean(" \n"), "[the file is blank]")
        self.assertIn("more characters", dl.clean("x" * 9999))


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        base = Path(self.dir.name)
        self.out = base / "out"
        conn = sqlite3.connect(base / "m.db")
        conn.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, repo_full_name, path, html_url, content, "
                     "content_hash, size_bytes)")
        contents = {"p": "@AGENTS.md", "e": "# CLAUDE.md", "dev": "@OTHER.md", "f": "=1+1 " + "word " * 60, "once": "z"}
        for name, text in contents.items():
            for copy in range(1 if name == "once" else 2):
                conn.execute("INSERT INTO files (repo_full_name, path, html_url, content, content_hash, size_bytes) "
                             "VALUES (?,?,?,?,?,?)", (f"r/{copy}", "CLAUDE.md", "https://x", text, name, len(text)))
        conn.commit()
        conn.close()
        (base / "dev.csv").write_text("content_hash\ndev\n", encoding="utf-8")
        self.common = ["--reviewers", "a", "b", "--db", str(base / "m.db"), "--exclude", str(base / "dev.csv"),
                       "--out-dir", str(self.out)]

    def tearDown(self):
        self.dir.cleanup()

    def call(self, action):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return dl.main([action, *self.common])

    def fill(self, reviewer, labels):
        path = self.out / f"labels_{reviewer}.xlsx"
        book = load_workbook(path)
        for row in range(2, book["Labels"].max_row + 1):
            book["Labels"].cell(row, 5, labels[book["Labels"].cell(row, 3).value[:4]])
        book.save(path)

    def test_sample_and_score(self):
        self.assertEqual(self.call("sample"), 0)
        self.assertEqual(self.call("sample"), 1)  # never overwrites labels
        sheet = load_workbook(self.out / "labels_a.xlsx")["Labels"]
        texts = [sheet.cell(r, 3) for r in range(2, sheet.max_row + 1)]
        self.assertEqual(sorted(c.value[:4] for c in texts), ["# CL", "=1+1", "@AGE"])
        self.assertTrue(all(c.data_type == "s" for c in texts))
        self.fill("a", {"# CL": "Empty or placeholder", "=1+1": "Substantive", "@AGE": "Pointer"})
        self.fill("b", {"# CL": "Ambiguous", "=1+1": "Substantive", "@AGE": "Pointer"})
        self.assertEqual(self.call("score"), 0)
        result = json.loads((self.out / "agreement.json").read_text())
        self.assertEqual((result["labelled_by_both"], result["unresolved_disagreements"]), (3, 1))
        path = self.out / "disagreements.csv"
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows[0]["final"] = "Ambiguous"
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        self.call("score")
        result = json.loads((self.out / "agreement.json").read_text())
        self.assertEqual(result["unresolved_disagreements"], 0)
        self.assertEqual(result["script_precision_by_category"]["Empty or placeholder"]["precision"], 0)
        self.assertEqual(result["script_accuracy_weighted_by_population"]["files"], .75)  # 2 of 8 files wrong


if __name__ == "__main__":
    unittest.main()
