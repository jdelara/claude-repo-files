"""Check that a local SQLite file is the published curated-subset database."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_replication_data import file_sha256, open_read_only  # noqa: E402

EXPECTED_SIZE_BYTES = 2_204_073_984
EXPECTED_SHA256 = "149c2ee5672bdba41103e04c0aee988fbf027673780cd7c06ea5d13184389263"
EXPECTED_COUNTS = {
    "snapshot_repos": 20_032,
    "snapshot_corpus_match": 27_575,
    "context_files": 378_099,
    "context_references": 211_913,
    "blobs": 177_914,
    "tree_lookups": 6_699,
}


def database_counts(path: Path) -> dict[str, int]:
    connection = open_read_only(path)
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        missing = set(EXPECTED_COUNTS) - tables
        if missing:
            raise ValueError("missing required table(s): " + ", ".join(sorted(missing)))
        return {table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in EXPECTED_COUNTS}
    finally:
        connection.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify the curated-subset database (repo_context.db).")
    parser.add_argument("--db", default="data/repo_context.db", help="path to repo_context.db")
    parser.add_argument("--skip-hash", action="store_true",
                        help="skip the full-file SHA-256 pass (row counts are still checked)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.db)
    if not path.is_file():
        print(f"ERROR: database not found: {path}", file=sys.stderr)
        return 2
    failures = []
    size = path.stat().st_size
    if size != EXPECTED_SIZE_BYTES:
        failures.append(f"size is {size:,} bytes; expected {EXPECTED_SIZE_BYTES:,}")
    if not args.skip_hash:
        digest = file_sha256(path)
        if digest != EXPECTED_SHA256:
            failures.append(f"SHA-256 is {digest}; expected {EXPECTED_SHA256}")
    try:
        counts = database_counts(path)
    except Exception as error:  # noqa: BLE001 - report any unreadable database
        failures.append(f"cannot read the database: {error}")
        counts = {}
    for table, expected in EXPECTED_COUNTS.items():
        if table in counts and counts[table] != expected:
            failures.append(f"{table} has {counts[table]:,} rows; expected {expected:,}")
    if failures:
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1
    print(f"OK: {path} matches the published curated-subset database")
    for table, count in counts.items():
        print(f"  {table}: {count:,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
