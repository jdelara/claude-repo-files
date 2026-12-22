"""Sensitivity of duplicate detection to line endings and whitespace.

The paper groups files by the SHA-256 of their unmodified text.  This script
repeats the grouping after two normalisations (read-only on ``mined.db``):

* ``line_endings``: CRLF/CR -> LF, trailing blanks and outer blank lines removed;
* ``whitespace``:   every run of whitespace becomes one space.

It also classifies the groups that span several repositories, as reported in
the paper.

    python scripts/duplicate_normalization_sensitivity.py --db mined.db \
        --output results/duplicate_normalization_sensitivity.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from claude_repeated_content_classes import classify_content  # noqa: E402


def normalize_line_endings(text: str) -> str:
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in unified.split("\n")).strip("\n")


def normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def group_statistics(files: list[tuple[str, str]]) -> dict:
    """files: (identity, repository) pairs."""
    groups, local = defaultdict(list), Counter(files)
    for identity, repo in files:
        groups[identity].append(repo)
    duplicates = [v for v in groups.values() if len(v) > 1]
    cross = [v for v in duplicates if len(set(v)) > 1]
    within = {key: n for key, n in local.items() if n > 1}
    cross_files = sum(map(len, cross))
    return {
        "duplicate_groups": len(duplicates), "files_in_duplicate_groups": sum(map(len, duplicates)),
        "cross_repository_groups": len(cross), "files_in_cross_repository_groups": cross_files,
        "files_in_cross_repository_groups_pct": round(100 * cross_files / len(files), 2) if files else None,
        "within_repository_groups": len(within), "files_in_within_repository_groups": sum(within.values()),
        "repositories_with_within_groups": len({repo for _, repo in within}),
    }


def analyze(db: str) -> dict:
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        exact, line_endings, whitespace = [], [], []
        texts: dict[str, tuple[str, str]] = {}
        repos_by_hash = defaultdict(list)
        for repo, digest, content in conn.execute(
                """SELECT repo_full_name, content_hash, content FROM files
                   WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'"""):
            if digest not in texts:
                texts[digest] = tuple(hashlib.sha256(f(content).encode("utf-8")).hexdigest()
                                      for f in (normalize_line_endings, normalize_whitespace))
            exact.append((digest, repo))
            line_endings.append((texts[digest][0], repo))
            whitespace.append((texts[digest][1], repo))
            repos_by_hash[digest].append(repo)
        files, groups = Counter(), Counter()
        for digest, repos in repos_by_hash.items():
            if len(set(repos)) > 1:
                content, size = conn.execute(
                    "SELECT content, size_bytes FROM files WHERE content_hash = ? LIMIT 1", (digest,)).fetchone()
                category = classify_content(digest, content, size).primary_category
                files[category] += len(repos)
                groups[category] += 1
    finally:
        conn.close()
    return {"files": len(exact),
            "identity": {"exact": group_statistics(exact), "line_endings": group_statistics(line_endings),
                         "whitespace": group_statistics(whitespace)},
            "cross_repository_classes": {k: {"files": n, "groups": groups[k]} for k, n in files.most_common()}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", default=str(ROOT / "data" / "mined.db"))
    parser.add_argument("--output", default=str(ROOT / "results" / "duplicate_normalization_sensitivity.json"))
    args = parser.parse_args(argv)
    result = json.dumps(analyze(args.db), indent=2)
    Path(args.output).write_text(result + "\n", encoding="utf-8")
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
