"""Search bias inside the curated repositories: collected files vs complete trees.

For the curated repositories (repo_context_analysis.Repo.curated), compares the
CLAUDE.md files of the dataset (mined.db) with every CLAUDE.md in the same
repositories' July trees (repo_context.db), on the measures of Table 2.  The
trees do not depend on code search, so the difference shows how much the files
that search missed in these repositories change the results.  It cannot show
repositories that search missed entirely.

Populations (CLAUDE.md in any case, as in the dataset):
* ``dataset_curated``: dataset files of the curated repositories.
* ``trees_all``: files in their July trees, without symlinks, with content.
* ``trees_project``: ``trees_all`` without template, example, test-data, vendor
  or skill folders.

Measures as in size_coverage_bias.features; fenced blocks with the analyzer that
produced mined.db's structure results.  "Copied across repositories": the same
text in another repository of the dataset or of the curated trees.  Coverage by
size band is direct (collected / tree files), without the leave-one-out rule of
size_coverage_bias.tree_coverage.  Both databases are opened read-only.

    python scripts/curated_tree_check.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import repo_context_analysis as rca  # noqa: E402
import size_coverage_bias as scb  # noqa: E402
from fenced_language_stats import normalize_fence_label  # noqa: E402
from miner.analyzers.structure import StructureAnalyzer  # noqa: E402

DIAGRAMS = {"Mermaid", "plantuml", "puml", "PlantUML"}


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def describe(item: tuple[str, str]) -> tuple[str, dict]:
    """Table 2 properties of one text, keyed by its hash."""
    key, text = item
    size = len(text.encode("utf-8", "replace"))
    _, row = scb.features((key, text, size))
    languages = StructureAnalyzer().analyze(text, {})["code_block_languages"]
    labels = {normalize_fence_label(str(label).strip().lower()) for label, n in languages.items() if int(n) > 0}
    row.update(bytes=size, fenced=bool(labels), shell="Shell" in labels, diagram=bool(DIAGRAMS & labels))
    return key, row


def direct_coverage(collected: list[int], trees: list[int]) -> list[dict]:
    """Collected / tree files per size band of size_coverage_bias."""
    found, total = Counter(map(scb.band, collected)), Counter(map(scb.band, trees))
    return [{"bytes": f"{low}-{high}" if high < 10 ** 9 else f">{low - 1}", "collected": found[i],
             "tree_files": total[i], "coverage_pct": round(100 * found[i] / total[i], 1) if total[i] else None}
            for i, (low, high) in enumerate(scb.BANDS)]


def analyze(db: str, context_db: str, workers: int) -> dict:
    store = rca.Store(context_db)
    try:
        july = store.load("july", store.names(None))
        curated = {r.name: r for r in july.values() if r.curated()}
        trees = []  # (repository, path, text)
        for repo in curated.values():
            for f in repo.claude_files():
                if not f.is_symlink and f.status in rca.READABLE:
                    text = store.blob(f.sha)
                    if text is not None:
                        trees.append((repo.name, f.path, text))
    finally:
        store.close()

    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    repos_of: dict[str, set] = defaultdict(set)
    dataset_curated = []
    try:
        for repo, path, content in conn.execute(
                """SELECT repo_full_name, path, content FROM files
                   WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'"""):
            if content is None:
                continue
            repos_of[text_hash(content)].add(repo)
            if repo in curated:
                dataset_curated.append((repo, path, content))
    finally:
        conn.close()
    for repo, _, text in trees:
        repos_of[text_hash(text)].add(repo)

    texts = {text_hash(t): t for _, _, t in trees + dataset_curated}
    with ProcessPoolExecutor(workers) as pool:
        features = dict(pool.map(describe, texts.items(), chunksize=50))

    def rows(items):
        return [{**features[text_hash(t)], "copied_across_repositories": len(repos_of[text_hash(t)]) > 1}
                for _, _, t in items]

    populations = {
        "dataset_curated": rows(dataset_curated),
        "trees_all": rows(trees),
        "trees_project": rows([x for x in trees if not rca.is_non_project_path(x[1])]),
    }
    return {
        "curated_repositories": len(curated),
        "direct_coverage": direct_coverage([r["bytes"] for r in populations["dataset_curated"]],
                                           [r["bytes"] for r in populations["trees_all"]]),
        "statistics": {name: {"files": len(r), **scb.statistics(r, lambda size: 1.0)}
                       for name, r in populations.items()},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(ROOT / "data" / "mined.db"))
    parser.add_argument("--context-db", default=str(ROOT / "data" / "repo_context.db"))
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--output", default=str(ROOT / "results" / "curated_tree_check.json"))
    args = parser.parse_args(argv)
    result = analyze(args.db, args.context_db, args.workers)
    Path(args.output).write_text(json.dumps(result, indent=1), encoding="utf-8")
    stats = result["statistics"]
    print("measure | " + " | ".join(stats))
    print("files | " + " | ".join(str(s["files"]) for s in stats.values()))
    for name in ("bytes", "lines", "words", "tokens"):
        print(f"{name} p50/p90 | " + " | ".join(f"{s[name]['p50']}/{s[name]['p90']}" for s in stats.values()))
    for key in ("pct_at_least_200_lines", "pct_at_least_500_lines", "pct_headed", "pct_lists", "pct_fenced",
                "pct_diagram", "pct_agents_import", "pct_pointer", "pct_copied_across_repositories"):
        print(f"{key} | " + " | ".join(str(s[key]) for s in stats.values()))
    for band in result["direct_coverage"]:
        print(band)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
