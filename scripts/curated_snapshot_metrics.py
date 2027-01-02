"""Compare the dataset with the curated subset at both snapshots.

Computes the size, structure and reuse measures of the paper's coverage table
for three populations of CLAUDE.md files (any letter case):

* ``dataset``           the exact-basename files of ``mined.db``
* ``curated_july``      files in the complete July trees of the curated subset
* ``curated_december``  files in the December trees of the curated repositories
                        that were still available

Symbolic links and files whose content was not collected are excluded.  A file
is *copied across repositories* if a file with the same content hash exists in
another repository of the same population.  Both databases are read-only.

It also reports the sizes of files with their own content, i.e. that are neither
pointers to other files nor empty: the root files of the dataset and of the July
subset, and the project files created between the snapshots in the repositories
with new commits.

Usage::

    python scripts/curated_snapshot_metrics.py --db data/mined.db \
        --context-db data/repo_context.db --output results/curated_snapshot_metrics.json
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import NamedTuple, Sequence

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from claude_agents_overlays import analyze_content  # noqa: E402
from claude_context_window_stats import estimate_tokens, nearest_rank  # noqa: E402
from claude_repeated_content_classes import classify_content  # noqa: E402
from markdown_section_stats import parse_document_structure  # noqa: E402
from miner.analyzers.notation import NotationAnalyzer  # noqa: E402
from miner.analyzers.structure import StructureAnalyzer  # noqa: E402
from miner.config import load_notations  # noqa: E402
from notation_candidate_stats import EXPLICIT_DIAGRAM_IDS  # noqa: E402
from repo_context_analysis import (  # noqa: E402
    READABLE, Repo, Store, active_pairs, is_claude_md, regular_project_paths)

CHUNK = 500
ROOT_PATHS = ("claude.md", ".claude/claude.md")
NO_OWN_CONTENT = ("pointer_shim", "empty_placeholder")
MINED_FILES_SQL = """SELECT repo_full_name, id, path FROM files
                     WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'"""
MINED_CONTENT_SQL = "SELECT size_bytes, content_hash, content FROM files WHERE id = ?"
BLOB_CONTENT_SQL = "SELECT size, content_hash, content FROM blobs WHERE sha = ?"


class Metrics(NamedTuple):
    bytes: int
    lines: int
    words: int
    tokens: int
    headings: bool
    lists: bool
    fenced: bool
    diagram: bool
    agents_import: bool
    own_content: bool
    content_hash: str


def open_read_only(path: str | Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def measure(content: str, size: int, content_hash: str, notation: NotationAnalyzer) -> Metrics:
    structure = StructureAnalyzer().analyze(content, {})
    document = parse_document_structure(content)
    notations = notation.analyze(content, {})["notations_summary"]
    return Metrics(
        bytes=size,
        lines=structure["line_count"],
        words=structure["word_count"],
        tokens=estimate_tokens(structure["char_count"]),
        headings=bool(document.headings),
        lists=any(body.list_item_count for body in (document.preamble_body, *document.section_bodies)),
        fenced=structure["code_block_count"] > 0,
        diagram=any(name in EXPLICIT_DIAGRAM_IDS and "high" in found["confidences"]
                    for name, found in notations.items()),
        # The path only affects how the target is resolved, not its basename.
        agents_import=("@" in content and "agents.md" in content.lower()
                       and analyze_content(content, "CLAUDE.md") is not None),
        own_content=classify_content(
            content_hash, content, len(content.encode("utf-8", "replace"))
        ).primary_category not in NO_OWN_CONTENT,
        content_hash=content_hash,
    )


def _measure_chunk(job: tuple[str, str, list]) -> dict:
    db_path, sql, keys = job
    notation = NotationAnalyzer(load_notations(ROOT / "config" / "notations.yaml"))
    connection = open_read_only(db_path)
    try:
        out = {}
        for key in keys:
            size, content_hash, content = connection.execute(sql, (key,)).fetchone()
            out[key] = measure(content or "", size, content_hash, notation)
        return out
    finally:
        connection.close()


def summarize(files: Sequence[tuple[str, object]], metrics: dict) -> dict:
    """Summary of a population given as (repository, content key) pairs."""
    rows = [metrics[key] for _, key in files]
    repositories = defaultdict(set)
    for (repository, _), row in zip(files, rows):
        repositories[row.content_hash].add(repository)

    def share(values) -> float:
        return round(100 * sum(map(bool, values)) / len(rows), 2)

    return {
        "files": len(rows),
        "repositories": len({repository for repository, _ in files}),
        "bytes_median": nearest_rank([r.bytes for r in rows], .5),
        "lines_median": nearest_rank([r.lines for r in rows], .5),
        "lines_p90": nearest_rank([r.lines for r in rows], .9),
        "words_median": nearest_rank([r.words for r in rows], .5),
        "tokens_median": nearest_rank([r.tokens for r in rows], .5),
        "pct_at_least_200_lines": share(r.lines >= 200 for r in rows),
        "pct_at_least_500_lines": share(r.lines >= 500 for r in rows),
        "pct_headed": share(r.headings for r in rows),
        "pct_lists": share(r.lists for r in rows),
        "pct_fenced": share(r.fenced for r in rows),
        "pct_diagram": share(r.diagram for r in rows),
        "pct_agents_import": share(r.agents_import for r in rows),
        "pct_copied_across_repositories": share(len(repositories[r.content_hash]) > 1 for r in rows),
    }


def summarize_own_content(keys: Sequence[object], metrics: dict) -> dict:
    """Sizes of the files that are neither pointers nor empty."""
    rows = [metrics[key] for key in keys if metrics[key].own_content]
    return {
        "files": len(rows),
        "files_with_pointers_and_empty": len(keys),
        "words_median": nearest_rank([r.words for r in rows], .5),
        "lines_mean": round(sum(r.lines for r in rows) / len(rows), 1),
        "pct_at_least_200_lines": round(100 * sum(r.lines >= 200 for r in rows) / len(rows), 2),
    }


def is_root(path: str) -> bool:
    return path.lower() in ROOT_PATHS


def new_files(july: Sequence[Repo], head: dict[str, Repo]) -> list[str]:
    """Project files of the December snapshot whose path did not exist in July."""
    return [new.files[path].sha for old, new in active_pairs(july, head)
            for path in regular_project_paths(new) if path not in old.files]


def tree_files(repos: Sequence[Repo]) -> list[tuple[str, str, str]]:
    """(repository, blob, path) of the CLAUDE.md files that can be read."""
    return [(repo.name, file.sha, file.path) for repo in repos for file in repo.files.values()
            if is_claude_md(file.path) and not file.is_symlink and file.status in READABLE]


def analyze(db_path: str, context_path: str, workers: int) -> dict:
    connection = open_read_only(db_path)
    found = {"dataset": connection.execute(MINED_FILES_SQL).fetchall()}
    connection.close()

    store = Store(context_path)
    names = store.names(None)
    july, head = store.load("july", names), store.load("head", names)
    store.close()
    curated = [name for name in names if july[name].curated()]
    available = [name for name in curated
                 if head[name].meta["status"] == "ok" and not head[name].meta["tree_truncated"]]
    found["curated_july"] = tree_files([july[name] for name in curated])
    found["curated_december"] = tree_files([head[name] for name in available])
    populations = {name: [(repo, key) for repo, key, _ in files] for name, files in found.items()}
    # New files are a subset of the December files, so they are already measured.
    own_content = {f"{name}_root": [key for _, key, path in found[name] if is_root(path)]
                   for name in ("dataset", "curated_july")}
    own_content["new_in_december"] = new_files([july[name] for name in curated], head)

    jobs = []
    for path, sql, keys in (
            (db_path, MINED_CONTENT_SQL, sorted(key for _, key in populations["dataset"])),
            (context_path, BLOB_CONTENT_SQL, sorted({key for name in ("curated_july", "curated_december")
                                                     for _, key in populations[name]}))):
        jobs += [(path, sql, keys[i:i + CHUNK]) for i in range(0, len(keys), CHUNK)]
    metrics = {}
    with ProcessPoolExecutor(workers) as pool:
        for part in pool.map(_measure_chunk, jobs):
            metrics.update(part)
    return {
        "curated_repositories": len(curated),
        "curated_repositories_available_in_december": len(available),
        "populations": {name: summarize(files, metrics) for name, files in populations.items()},
        "files_with_own_content": {name: summarize_own_content(keys, metrics)
                                   for name, keys in own_content.items()},
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="data/mined.db", help="path to mined.db")
    parser.add_argument("--context-db", default="data/repo_context.db", help="path to repo_context.db")
    parser.add_argument("--output", default="results/curated_snapshot_metrics.json")
    parser.add_argument("--workers", type=int, default=max(1, min(14, (os.cpu_count() or 2) - 2)))
    args = parser.parse_args(argv)
    for path in (args.db, args.context_db):
        if not Path(path).is_file():
            parser.error(f"database not found: {path}")

    result = analyze(args.db, args.context_db, args.workers)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    populations = result["populations"]
    print(f"{'':32}" + "".join(f"{name:>18}" for name in populations))
    for measure_name in populations["dataset"]:
        print(f"{measure_name:32}" + "".join(f"{p[measure_name]:>18,}" for p in populations.values()))
    print("\nNeither pointers nor empty:")
    for name, values in result["files_with_own_content"].items():
        print(f"  {name}: " + ", ".join(f"{key}={value:,}" for key, value in values.items()))
    print(f"JSON: {output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
