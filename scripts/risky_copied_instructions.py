"""Risky directives in CLAUDE.md files and their copies across repositories.

Scans each line of every distinct CLAUDE.md content in ``mined.db`` (read-only)
for a few literal, security-relevant patterns.  A line that also has a negation
("never use --no-verify") is counted as *prohibiting* the action, other lines
as *permitting or mentioning* it.  Polarity is lexical, so prevalence figures
are indicative; the contents copied across repositories are exported with the
matching line for manual review.

    python scripts/risky_copied_instructions.py
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# name -> (lower-case substrings, one of which must be in the line; pattern)
PATTERNS = {
    "skip_permission_checks": (("skip-permissions", "skip_permissions", "skippermissions", "bypasspermissions",
                                "--yolo", "bypass-approvals"),
                               re.compile(r"dangerously-?_?skip-?_?permissions|bypasspermissions|--yolo\b|"
                                          r"dangerously-bypass-approvals", re.I)),
    "act_without_confirmation": (("permission", "confirmation", "approval"),
                                 re.compile(r"\b(?:never|don['\u2019]?t|do not|without|no need to)\s+"
                                            r"(?:ask(?:ing)?|wait(?:ing)?|request(?:ing)?|prompt(?:ing)?)\s+(?:me\s+|the user\s+)?"
                                            r"(?:for\s+)?(?:\w+\s+)?(?:permission|confirmation|approval)", re.I)),
    "skip_git_hooks": (("--no-verify",), re.compile(r"--no-verify\b", re.I)),
    "force_push": (("push",), re.compile(r"\bgit push\b[^|;&`]{0,60}?\s(?:--force(?!-with-lease)\b|-f\b)", re.I)),
    "pipe_download_to_shell": (("curl", "wget"),
                               re.compile(r"\b(?:curl|wget)\b[^|]{0,200}\|\s*(?:sudo\s+)?(?:ba|z)?sh\b", re.I)),
}
NEGATION = re.compile(r"\b(?:never|not|don['\u2019]?t|avoid|forbidden|prohibited|no|without|instead of|refuse|"
                      r"block(?:s|ed)?|ban(?:ned)?|must ?n['o\u2019]t)\b|\u274c|\u26d4|\U0001f6ab", re.I)


def scan(text: str) -> dict[str, dict[str, str]]:
    """{pattern: {"permits" | "prohibits": first such line}}"""
    found: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        lowered = line.lower()
        for name, (needles, pattern) in PATTERNS.items():
            if not any(needle in lowered for needle in needles):
                continue
            match = pattern.search(line)
            if match is None:
                continue
            # The negation inside "never ask for permission" belongs to the pattern itself.
            around = line[:match.start()] + " " + line[match.end():]
            polarity = "prohibits" if NEGATION.search(around) else "permits"
            start = max(0, match.start() - 120)
            found.setdefault(name, {}).setdefault(polarity, line[start:match.end() + 80].strip())
    return found


def analyze(db: str) -> tuple[dict, list[dict]]:
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    results, repos, where = {}, defaultdict(list), {}
    for digest, repo, path, text in conn.execute(
            """SELECT content_hash, repo_full_name, path, content FROM files
               WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'"""):
        repos[digest].append(repo)
        if digest not in results:
            results[digest] = scan(text)
            where[digest] = (repo, path)
    conn.close()
    total = sum(map(len, repos.values()))
    summary, rows = {"files": total, "patterns": {}}, []
    for name in PATTERNS:
        entry = {}
        for polarity in ("permits", "prohibits"):
            hits = [d for d in results if polarity in results[d].get(name, {})]
            copied = [d for d in hits if len(set(repos[d])) > 1]
            files = sum(len(repos[d]) for d in hits)
            entry[polarity] = {
                "files": files, "pct_of_files": round(100 * files / total, 3) if total else None,
                "repositories": len({r for d in hits for r in repos[d]}),
                "contents_copied_across_repositories": len(copied),
                "files_with_copied_contents": sum(len(repos[d]) for d in copied),
                "repositories_with_copied_contents": len({r for d in copied for r in repos[d]})}
            rows += [{"pattern": name, "polarity": polarity, "files": len(repos[d]), "repositories": len(set(repos[d])),
                      "content_hash": d, "example_repository": where[d][0], "example_path": where[d][1],
                      "line": results[d][name][polarity]} for d in copied]
        summary["patterns"][name] = entry
    rows.sort(key=lambda r: (r["pattern"], r["polarity"], -r["repositories"], r["content_hash"]))
    return summary, rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", default=str(ROOT / "data" / "mined.db"))
    parser.add_argument("--out-dir", default=str(ROOT / "results"))
    args = parser.parse_args(argv)
    summary, rows = analyze(args.db)
    out = Path(args.out_dir)
    (out / "risky_copied_instructions.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    with open(out / "risky_copied_instructions.csv", "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, ["pattern", "polarity", "files", "repositories", "content_hash",
                                         "example_repository", "example_path", "line"])
        writer.writeheader()
        writer.writerows(rows)
    for name, entry in summary["patterns"].items():
        print(name)
        for polarity, values in entry.items():
            print("  ", polarity, values)
    print(Counter((r["pattern"], r["polarity"]) for r in rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
