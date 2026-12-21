from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts import verify_repo_context_data as verify


class VerifyRepoContextDataTests(unittest.TestCase):
    def make(self, directory: str, tables) -> Path:
        path = Path(directory) / "ctx.db"
        connection = sqlite3.connect(path)
        for table in tables:
            connection.execute(f"CREATE TABLE {table} (x INTEGER)")
        connection.execute("INSERT INTO blobs VALUES (1)")
        connection.commit()
        connection.close()
        return path

    def test_counts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self.make(directory, verify.EXPECTED_COUNTS)
            counts = verify.database_counts(path)
            self.assertEqual(counts["blobs"], 1)
            self.assertEqual(counts["tree_lookups"], 0)

    def test_missing_table_and_mismatch_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self.make(directory, [t for t in verify.EXPECTED_COUNTS if t != "tree_lookups"])
            with self.assertRaises(ValueError):
                verify.database_counts(path)
            self.assertEqual(verify.main(["--db", str(path), "--skip-hash"]), 1)
            self.assertEqual(verify.main(["--db", str(Path(directory) / "none.db")]), 2)


if __name__ == "__main__":
    unittest.main()
