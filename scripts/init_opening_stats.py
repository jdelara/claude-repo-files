"""Count CLAUDE.md files that start with the opening written by ``/init``.

The ``/init`` command of Claude Code starts the generated file with a
``# CLAUDE.md`` title followed by a fixed sentence. This script counts the files
that start with exactly that text, and compares them with the other files.

The population is the files whose case-insensitive basename is ``CLAUDE.md``.
Headings are parsed and normalised as in ``markdown_section_stats.py``, and
fenced blocks as in ``fenced_language_stats.py``, so the values are comparable
with the results of those scripts. Percentages of heading names refer to the
files with headings, and percentages of Shell to the files with fenced blocks.

The opening is an indication of ``/init`` use, not a proof: it can be deleted
from a generated file, or copied into another one.

Example:

    python scripts/init_opening_stats.py --db data/mined.db \
        --output results/init_opening_stats.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fenced_language_stats import normalize_fence_label  # noqa: E402
from markdown_section_stats import normalize_heading_name, parse_headings  # noqa: E402
from miner.analyzers.structure import FENCE_RE  # noqa: E402

# Only the whitespace may differ from the text written by /init.
OPENING_RE = re.compile(
    r"\ufeff?\s*# CLAUDE\.md\s+This file provides guidance to Claude Code "
    r"\(claude\.ai/code\) when working with code in this repository\."
)
HEADINGS = ("architecture", "project overview", "overview", "commands", "testing")
LONG_FILE_LINES = 200


def has_opening(content: str) -> bool:
    return OPENING_RE.match(content) is not None


def describe(row: tuple[str, str, str | None]) -> dict:
    repo, content_hash, content = row
    content = content or ""
    names = {normalize_heading_name(heading.text) for heading in parse_headings(content)}
    labels = {normalize_fence_label(label) for label, _ in FENCE_RE.findall(content)}
    return {
        "repo": repo,
        "hash": content_hash,
        "opening": has_opening(content),
        "lines": len(content.splitlines()),
        "headed": bool(names),
        "headings": [name for name in HEADINGS if name in names],
        "fenced": bool(labels),
        "shell": "Shell" in labels,
    }


def pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 2) if whole else None


def summarize_group(files: list[dict]) -> dict:
    headed = sum(f["headed"] for f in files)
    fenced = sum(f["fenced"] for f in files)
    shell = sum(f["shell"] for f in files)
    long_files = sum(f["lines"] >= LONG_FILE_LINES for f in files)
    names = Counter(name for f in files for name in f["headings"])
    return {
        "files": len(files),
        "median_lines": median(f["lines"] for f in files) if files else None,
        "long_files": long_files,
        "long_files_pct": pct(long_files, len(files)),
        "headed_files": headed,
        "fenced_files": fenced,
        "fenced_files_pct": pct(fenced, len(files)),
        "shell_files": shell,
        "shell_pct_of_fenced": pct(shell, fenced),
        "headings": {name: {"files": names[name], "pct_of_headed": pct(names[name], headed)}
                     for name in HEADINGS},
    }


def summarize(files: list[dict]) -> dict:
    with_opening = [f for f in files if f["opening"]]
    without = [f for f in files if not f["opening"]]
    repos = {f["repo"] for f in files}
    opening_repos = {f["repo"] for f in with_opening}
    groups = {"with_opening": summarize_group(with_opening), "without_opening": summarize_group(without)}
    return {
        "files": len(files),
        "repositories": len(repos),
        "opening_files_pct": pct(len(with_opening), len(files)),
        "opening_repositories": len(opening_repos),
        "opening_repositories_pct": pct(len(opening_repos), len(repos)),
        "opening_distinct_contents": len({f["hash"] for f in with_opening}),
        "heading_files_with_opening_pct": {
            name: pct(groups["with_opening"]["headings"][name]["files"],
                      sum(g["headings"][name]["files"] for g in groups.values()))
            for name in HEADINGS},
        "groups": groups,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="data/mined.db")
    parser.add_argument("--output", default="results/init_opening_stats.json")
    parser.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args(argv)
    uri = Path(args.db).resolve().as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True)
    try:
        rows = connection.execute(
            "SELECT repo_full_name, content_hash, content FROM files "
            "WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'").fetchall()
    finally:
        connection.close()
    with Pool(args.workers) as pool:
        result = summarize(pool.map(describe, rows, chunksize=500))
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
