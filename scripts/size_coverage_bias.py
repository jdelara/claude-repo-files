"""Coverage of the corpus by file size, and its effect on the results.

GitHub code search returns at most 1,000 results per query, so every size shard
with more matches was cut, mostly above 5,000 bytes.  Coverage is estimated in
two independent ways, and each whole-corpus statistic is recomputed weighting
every file with the inverse of the coverage of its size:

* ``github``: files collected / files that GitHub reported, per 200-byte
  interval (``github_claude_size_counts.json``).  GitHub's counts are
  approximate; if it reported fewer files than were collected, the collected
  number is used.
* ``trees``: share of the CLAUDE.md files in complete repository trees
  (``repo_context.db``) that are in the corpus, per size band.  A file counts
  only if the repository has *another* file in the corpus, because repositories
  were selected through the corpus.  It thus describes multi-file repositories
  with ten or more stars.

Both assume that the collected files of a size represent the others.  All
databases are opened read-only.

    python scripts/size_coverage_bias.py
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from claude_agents_overlays import _active_agents_import_spans  # noqa: E402
from claude_repeated_content_classes import classify_content  # noqa: E402
from fenced_language_stats import normalize_fence_label  # noqa: E402
from markdown_section_stats import parse_document_structure  # noqa: E402

WIDTH = 200
BANDS = ((0, 1000), (1001, 2000), (2001, 5000), (5001, 10000), (10001, 15000), (15001, 20000),
         (20001, 50000), (50001, 10 ** 9))
HEADINGS = ("architecture", "project overview", "commands", "testing")
CHARS_PER_TOKEN = 3.5  # as in claude_size_percentile_figure.py (Figure 1)


def interval(size: int) -> int:
    """Index of the 200-byte interval (1-200 -> 0)."""
    return max(0, (size - 1) // WIDTH)


def band(size: int) -> int:
    return next(i for i, (low, high) in enumerate(BANDS) if low <= size <= high)


def weighted_quantile(pairs: list[tuple[float, float]], probability: float) -> float:
    """pairs: (value, weight)."""
    ordered = sorted(pairs)
    threshold, running = probability * sum(w for _, w in ordered), 0.0
    for value, weight in ordered:
        running += weight
        if running >= threshold - 1e-9:
            return value
    return ordered[-1][0]


def github_weights(reported: dict[int, int], collected: Counter) -> dict[int, float]:
    return {i: max(reported.get(i, 0), n) / n for i, n in collected.items()}


def tree_coverage(files: list[tuple[str, int, bool]]) -> list[dict]:
    """files: (repository, size, in corpus) -> leave-one-out coverage per band."""
    in_corpus = Counter(repo for repo, _, found in files if found)
    seen, found_in = Counter(), Counter()
    for repo, size, found in files:
        if in_corpus[repo] - found >= 1:
            seen[band(size)] += 1
            found_in[band(size)] += found
    return [{"files": seen[i], "in_corpus": found_in[i],
             "coverage_pct": round(100 * found_in[i] / seen[i], 1) if seen[i] else None} for i in range(len(BANDS))]


def features(item: tuple[str, str, int]) -> tuple[str, dict]:
    """Properties that depend only on the content."""
    digest, text, size = item
    structure = parse_document_structure(text)
    names = {h.normalized_name for h in structure.headings}
    lists = structure.preamble_body.list_item_count + sum(b.list_item_count for b in structure.section_bodies)
    return digest, {
        "lines": len(text.splitlines()), "words": len(text.split()),
        "tokens": math.ceil(len(text) / CHARS_PER_TOKEN), "sections": len(structure.headings),
        "headed": bool(structure.headings), "lists": lists > 0,
        "agents_import": bool(_active_agents_import_spans(text, "CLAUDE.md")),
        "pointer": classify_content(digest, text, size).primary_category == "pointer_shim",
        **{f"heading_{name}": name in names for name in HEADINGS}}


def statistics(rows: list[dict], weight) -> dict:
    """Whole-corpus statistics under a weight per file."""
    w = [weight(row["bytes"]) for row in rows]

    def percentage(test, within=lambda row: True) -> float:
        base = sum(x for row, x in zip(rows, w) if within(row))
        return round(100 * sum(x for row, x in zip(rows, w) if within(row) and test(row)) / base, 2)

    def spread(name, within=lambda row: True) -> dict:
        pairs = [(row[name], x) for row, x in zip(rows, w) if within(row)]
        return {"mean": round(sum(v * x for v, x in pairs) / sum(x for _, x in pairs), 1),
                **{f"p{round(p * 100)}": weighted_quantile(pairs, p) for p in (.25, .5, .75, .9, .95, .99)}}

    headed, fenced = (lambda row: row["headed"]), (lambda row: row["fenced"])
    out: dict = {name: spread(name) for name in ("bytes", "lines", "words", "tokens")}
    out["sections_per_headed_file"] = spread("sections", headed)
    for limit in (200, 500, 1000):
        out[f"pct_at_least_{limit}_lines"] = percentage(lambda row: row["lines"] >= limit)
    for name in ("headed", "lists", "fenced", "diagram", "agents_import", "pointer", "copied_across_repositories"):
        out[f"pct_{name}"] = percentage(lambda row: row[name])
    out["pct_headed_or_lists"] = percentage(lambda row: row["headed"] or row["lists"])
    out["pct_shell_among_fenced"] = percentage(lambda row: row["shell"], fenced)
    for name in HEADINGS:
        out[f"pct_{name.replace(' ', '_')}_among_headed"] = percentage(lambda row: row[f"heading_{name}"], headed)
    return out


def load_rows(conn: sqlite3.Connection, workers: int) -> list[dict]:
    fences, by_hash, repos = {}, {}, defaultdict(set)
    for ident, raw in conn.execute("SELECT file_id, result_json FROM analysis WHERE analyzer_id = 'structure'"):
        labels = {normalize_fence_label(str(label).strip().lower())
                  for label, n in (json.loads(raw).get("code_block_languages") or {}).items() if int(n) > 0}
        fences[ident] = labels
    files = []
    for ident, repo, digest, size in conn.execute(
            """SELECT id, repo_full_name, content_hash, size_bytes FROM files
               WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'"""):
        files.append((ident, digest, size))
        by_hash.setdefault(digest, ident)
        repos[digest].add(repo)
    items = list(by_hash.items())
    content: dict[str, dict] = {}
    with ProcessPoolExecutor(workers) as pool:
        for start in range(0, len(items), 8000):  # bounds the text held in memory
            batch = [(digest, *conn.execute("SELECT content, size_bytes FROM files WHERE id = ?", (ident,)).fetchone())
                     for digest, ident in items[start:start + 8000]]
            content.update(pool.map(features, batch, chunksize=100))
    return [{"bytes": size, **content[digest], "fenced": bool(fences.get(ident)),
             "shell": "Shell" in fences.get(ident, ()),
             "diagram": bool({"Mermaid", "plantuml", "puml", "PlantUML"} & fences.get(ident, set())),
             "copied_across_repositories": len(repos[digest]) > 1} for ident, digest, size in files]


def analyze(db: str, counts: str, context_db: str, workers: int) -> dict:
    queries = json.loads(Path(counts).read_text(encoding="utf-8"))["queries"].values()
    reported = {interval(q["lower"]): q["count"] for q in queries if q.get("lower") and q["upper"] - q["lower"] < WIDTH}
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    # GitHub's query also matched similar names, so all the records are compared with its counts.
    sizes = [row[0] for row in conn.execute("SELECT size_bytes FROM files")]
    rows = load_rows(conn, workers)
    conn.close()
    context = sqlite3.connect(f"file:{Path(context_db).as_posix()}?mode=ro", uri=True, timeout=60)
    tree_files = [(repo, size, bool(found)) for repo, size, found in context.execute(
        """SELECT full_name, size, in_corpus FROM context_files
           WHERE snapshot = 'july' AND mode <> '120000' AND size IS NOT NULL
             AND (lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md')""").fetchall()]
    context.close()
    trees = tree_coverage(tree_files)
    coverage = []
    for i, (low, high) in enumerate(BANDS):
        g = sum(n for k, n in reported.items() if low <= k * WIDTH + 1 <= high)
        m = sum(low <= s <= high for s in sizes)
        coverage.append({"bytes": f"{low}-{high}" if high < 10 ** 9 else f">{low - 1}", "collected": m,
                         "reported_by_github": g, "github_coverage_pct": round(100 * m / g, 1) if g else None,
                         "tree_files": trees[i]["files"], "tree_coverage_pct": trees[i]["coverage_pct"]})
    by_interval = github_weights(reported, Counter(map(interval, sizes)))
    by_band = [100 / t["coverage_pct"] for t in trees]
    return {"files": len(rows), "coverage": coverage,
            "statistics": {"as_collected": statistics(rows, lambda s: 1.0),
                           "weighted_by_github_counts": statistics(rows, lambda s: by_interval[interval(s)]),
                           "weighted_by_tree_coverage": statistics(rows, lambda s: by_band[band(s)])}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", default=str(ROOT / "data" / "mined.db"))
    parser.add_argument("--context-db", default=str(ROOT / "data" / "repo_context.db"))
    parser.add_argument("--counts", default=str(ROOT / "inputs" / "github_claude_size_counts.json"))
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--output", default=str(ROOT / "results" / "size_coverage_bias.json"))
    args = parser.parse_args(argv)
    result = analyze(args.db, args.counts, args.context_db, args.workers)
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    for row in result["coverage"]:
        print(row)
    columns = list(result["statistics"].values())
    print("statistic | as collected | GitHub counts | tree coverage")
    for key in columns[0]:
        print(key, *(c[key] for c in columns), sep=" | ")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
