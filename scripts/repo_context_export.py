"""Export the publishable part of ``repo_context.db``.

The collection database also stores the complete file tree of every
repository in both snapshots (about 34 million entries, 4.9 GB).  The analyses
use those trees only to check whether a path mentioned in an instruction file
exists when read from the repository root (``repo_context_analysis.in_tree``).
The export therefore copies every other table unchanged and replaces the trees
by ``tree_lookups``: the mentioned paths that exist, so that
``repo_context_analysis.py`` gives the same results on the export.

Usage::

    python scripts/repo_context_export.py --out repo_context_export.db
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from repo_context_analysis import root_relative  # noqa: E402

COPIED_TABLES = ("snapshot_repos", "snapshot_corpus_match", "context_files", "context_references", "blobs")

TREE_LOOKUPS_SQL = """CREATE TABLE tree_lookups (
    -- Paths mentioned in instruction files (context_references, kind
    -- md_path_mention) that exist in the snapshot's tree when read from the
    -- repository root.  Replaces the complete trees of the collection database.
    snapshot   TEXT NOT NULL,
    full_name  TEXT NOT NULL,
    path       TEXT NOT NULL,
    PRIMARY KEY (snapshot, full_name, path)
) WITHOUT ROWID"""


def lookup_candidates(conn: sqlite3.Connection) -> set[tuple[str, str, str]]:
    """Every (snapshot, repository, path) that the analysis may look up in a tree."""
    out = set()
    for snapshot, name, raw in conn.execute(
            """SELECT snapshot, full_name, raw_target FROM context_references
               WHERE kind = 'md_path_mention' AND NOT target_exists
                 AND ifnull(target_type, '') <> 'external'"""):
        target = root_relative(raw or "")
        if target:
            out.add((snapshot, name, target))
    return out


def export(source: str, target: str) -> dict:
    out_path = Path(target)
    if out_path.exists():
        raise SystemExit(f"{out_path} exists: remove it first")
    conn = sqlite3.connect(f"file:{Path(source).as_posix()}?mode=ro", uri=True)
    conn.execute("ATTACH DATABASE ? AS out", (str(out_path),))
    counts = {}
    for table in COPIED_TABLES:
        sql = conn.execute("SELECT sql FROM main.sqlite_master WHERE type = 'table' AND name = ?",
                           (table,)).fetchone()[0]
        conn.execute(sql.replace(f"CREATE TABLE {table}", f"CREATE TABLE out.{table}", 1))
        conn.execute(f"INSERT INTO out.{table} SELECT * FROM main.{table}")
        counts[table] = conn.execute(f"SELECT count(*) FROM out.{table}").fetchone()[0]
    for (sql,) in conn.execute(
            "SELECT sql FROM main.sqlite_master WHERE type = 'index' AND sql IS NOT NULL").fetchall():
        index_table = sql.split(" ON ", 1)[1].split("(", 1)[0].strip()
        if index_table in COPIED_TABLES:
            conn.execute(sql.replace("CREATE INDEX ", "CREATE INDEX out.", 1))
    conn.execute(TREE_LOOKUPS_SQL.replace("CREATE TABLE tree_lookups", "CREATE TABLE out.tree_lookups", 1))
    found = [key for key in sorted(lookup_candidates(conn)) if conn.execute(
        "SELECT 1 FROM main.snapshot_tree WHERE snapshot = ? AND full_name = ? AND path = ?", key).fetchone()]
    conn.executemany("INSERT INTO out.tree_lookups VALUES (?, ?, ?)", found)
    counts["tree_lookups"] = len(found)
    conn.commit()
    conn.execute("DETACH DATABASE out")
    conn.close()
    small = sqlite3.connect(out_path)
    small.execute("VACUUM")
    small.close()
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", default=str(ROOT / "data" / "repo_context.db"))
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    for table, count in export(args.db, args.out).items():
        print(f"{table}: {count:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
