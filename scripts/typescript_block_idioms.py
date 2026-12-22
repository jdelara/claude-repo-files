"""Characterise the content of TypeScript fenced blocks in CLAUDE.md files.

Uses the same population and block definition as ``fenced_language_stats.py``:
files whose case-insensitive basename is ``CLAUDE.md``, fences found by the
structure analyzer's regular expression, and labels normalised with the same
alias table (``typescript``/``ts``/``tsx`` -> TypeScript).

Each block is tested for the following features. They are not exclusive.

- import: an ES ``import`` statement or a ``require(...)`` call.
- type_declaration: an ``interface`` or ``type X =`` declaration.
- do_dont: a comment that contrasts a right and a wrong way (check marks,
  crosses, good/bad, correct/wrong, avoid, never, don't, instead, prefer).
- function: a function, method or arrow-function definition.
- component: JSX returned from a function (a React-style component).
- test: a test-framework call (describe/it/test with a callback, expect(...)).
- short: at most five non-blank lines.

Example:

    python scripts/typescript_block_idioms.py --db data/mined.db \
        --output results/typescript_block_idioms.json
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from miner.analyzers.structure import FENCE_RE  # noqa: E402
from fenced_language_stats import normalize_fence_label  # noqa: E402

FEATURES = ("import", "type_declaration", "do_dont", "function", "component", "test", "short")

IMPORT_RE = re.compile(r"^\s*import\s+(?:type\s+)?[\w{*'\"]|\brequire\(\s*['\"]", re.M)
TYPE_RE = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?(?:interface\s+\w+|type\s+\w+(?:<[^>]*>)?\s*=)", re.M)
COMMENT_RE = re.compile(r"(?://|/\*|^\s*\*)(.*)$", re.M)
DO_DONT_RE = re.compile(
    r"[\u2705\u274c\u2714\u2716\u2717\u2713]|\b(?:good|bad|correct|incorrect|wrong|right|avoid|never|"
    r"don'?t|do not|instead|prefer(?:red)?|anti-?pattern)\b",
    re.I,
)
FUNCTION_RE = re.compile(
    r"\bfunction\b|=>|^\s*(?:(?:public|private|protected|static|async)\s+)*\w+\s*\([^)]*\)\s*(?::\s*[^{=]+)?\{",
    re.M,
)
JSX_RE = re.compile(r"(?:return\s*\(?\s*|=>\s*\(?\s*)<[A-Za-z>]", re.S)
TEST_RE = re.compile(r"\b(?:describe|it|test)\s*\(\s*['\"`][^'\"`]*['\"`]\s*,|\bexpect\s*\(")


def typescript_blocks(content: str) -> list[str]:
    return [body for label, body in FENCE_RE.findall(content)
            if normalize_fence_label(label) == "TypeScript"]


def block_features(body: str) -> set[str]:
    features = set()
    if IMPORT_RE.search(body):
        features.add("import")
    if TYPE_RE.search(body):
        features.add("type_declaration")
    if any(DO_DONT_RE.search(text) for text in COMMENT_RE.findall(body)):
        features.add("do_dont")
    if FUNCTION_RE.search(body):
        features.add("function")
    if JSX_RE.search(body):
        features.add("component")
    if TEST_RE.search(body):
        features.add("test")
    if sum(1 for line in body.splitlines() if line.strip()) <= 5:
        features.add("short")
    return features


def analyze(rows) -> dict:
    counts: Counter[str] = Counter()
    blocks = files = 0
    for (content,) in rows:
        found = typescript_blocks(content or "")
        if not found:
            continue
        files += 1
        for body in found:
            blocks += 1
            features = block_features(body)
            counts.update(features)
            if features & {"import", "type_declaration", "do_dont", "function", "component", "test"}:
                counts["any_code_idiom"] += 1
    return {
        "typescript_blocks": blocks,
        "files_with_typescript_blocks": files,
        "features": {name: {"blocks": counts[name],
                            "pct": round(100 * counts[name] / blocks, 2) if blocks else 0.0}
                     for name in (*FEATURES, "any_code_idiom")},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="data/mined.db")
    parser.add_argument("--output", default="results/typescript_block_idioms.json")
    args = parser.parse_args(argv)
    uri = Path(args.db).resolve().as_uri() + "?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True)
    try:
        rows = connection.execute(
            "SELECT content FROM files WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'")
        result = analyze(rows)
    finally:
        connection.close()
    Path(args.output).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
