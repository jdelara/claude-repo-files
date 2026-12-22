"""Manual validation of the classification of duplicated CLAUDE.md files.

``sample`` draws a random sample, stratified by the category that the script
``claude_repeated_content_classes.py`` assigns, from the distinct contents that
occur in two or more CLAUDE.md files.  The contents used while developing the
rules are excluded.  It writes one workbook per reviewer, without the
automatic category, and a separate key.

``score`` reads the workbooks and reports agreement between the reviewers
(Cohen's kappa) and the precision of the script per category.  Disagreements go
to ``disagreements.csv``; fill its ``final`` column and run ``score`` again.

    python scripts/duplicate_labelling.py sample --reviewers rater1 rater2
    python scripts/duplicate_labelling.py score --reviewers rater1 rater2
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from claude_repeated_content_classes import classify_content  # noqa: E402

# Automatic category -> label shown to the reviewers.
LABELS = {
    "pointer_shim": "Pointer",
    "empty_placeholder": "Empty or placeholder",
    "generated_context": "Generated context",
    "template_scaffold": "Template",
    "substantive_repeated_document": "Substantive",
    "short_ambiguous": "Ambiguous",
}
# Conceptual definitions: the thresholds of the script are deliberately absent.
DEFINITIONS = (
    ("Pointer", "Its purpose is to send the agent to another file. It may add a short explanation, but has no "
                "instructions of its own.", "See AGENTS.md for project instructions."),
    ("Empty or placeholder", "Has no useful content: blank, only a title, comment or empty tags, or text such as "
                             "TODO.", "# CLAUDE.md (and nothing else)"),
    ("Generated context", "Shows that a tool wrote it, for example a session log, a memory dump or a 'generated "
                          "by' notice.", "<claude-mem-context> # Recent Activity ..."),
    ("Template", "Says that it is a template, scaffold or starter, meant to be copied and adapted.",
     "This repository is a template for new services. Clone and customise it."),
    ("Substantive", "Has real instructions or project information of its own.",
     "Commands, architecture, conventions, a skill description ..."),
    ("Ambiguous", "Has some content, but too little to place it in another category.", "Be concise."),
)
HEADERS = ("ID", "File path", "Content", "Full file", "Category", "Unsure?", "Notes")
EXCERPT = 2500
FONT = "Arial"


def wilson(successes: int, trials: int) -> list[float] | None:
    if not trials:
        return None
    z, p = 1.959963984540054, successes / trials
    centre, spread = p + z * z / (2 * trials), z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials ** 2))
    scale = 1 + z * z / trials
    return [round((centre - spread) / scale, 3), round((centre + spread) / scale, 3)]


def cohen_kappa(first: list[str], second: list[str]) -> float | None:
    n = len(first)
    if not n:
        return None
    observed = sum(a == b for a, b in zip(first, second)) / n
    a, b = Counter(first), Counter(second)
    expected = sum(a[k] * b[k] for k in a) / n ** 2
    return 1.0 if expected == 1 else round((observed - expected) / (1 - expected), 3)


def draw(population: dict[str, list[str]], per_category: int, seed: int) -> list[str]:
    """Random hashes per category, shuffled together so that order reveals nothing."""
    rng = random.Random(seed)
    chosen = []
    for category in LABELS:
        hashes = sorted(population.get(category, []))
        chosen += rng.sample(hashes, min(per_category, len(hashes)))
    rng.shuffle(chosen)
    return chosen


def clean(text: str) -> str:
    """Excerpt without the control characters that XLSX cannot store."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or (ord(c) >= 32 and ord(c) not in (0xFFFE, 0xFFFF)))
    if len(text) > EXCERPT:
        return text[:EXCERPT] + f"\n\n[... {len(text) - EXCERPT:,} more characters: open the full file]"
    return text if text.strip() else "[the file is blank]"


def write_workbook(path: Path, items: list[dict]):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    book = Workbook()
    guide, sheet = book.active, book.create_sheet("Labels")
    guide.title = "Instructions"
    header_fill, input_fill = PatternFill("solid", fgColor="1F3864"), PatternFill("solid", fgColor="FFFFCC")
    edge = Side(style="thin", color="BFBFBF")
    border = Border(left=edge, right=edge, top=edge, bottom=edge)
    top = Alignment(wrap_text=True, vertical="top")

    def put(ws, row, column, value, bold=False, color="000000", fill=None, boxed=False):
        cell = ws.cell(row, column, value)
        if isinstance(value, str):
            cell.data_type = "s"  # file contents starting with "=" are not formulas
        cell.font = Font(name=FONT, size=10, bold=bold, color=color)
        cell.alignment = top
        if fill:
            cell.fill = fill
        if boxed:
            cell.border = border
        return cell

    put(guide, 1, 1, "Labelling duplicated CLAUDE.md files", bold=True).font = Font(name=FONT, size=14, bold=True)
    steps = (
        f"Each of the {len(items)} rows of the sheet 'Labels' is a CLAUDE.md file whose exact content appears in "
        "several places. Say what kind of content it is.",
        "Fill in only the yellow columns. Choose a Category from the list in every row. Use 'Unsure?' and Notes "
        "when you hesitate, but still choose the closest category.",
        "Judge the content, not the path. If the text is cut, open the full file with the link.",
        "If two categories fit, choose the one that best describes the purpose of the file as a whole.",
        "Work independently: please don't discuss rows with the other reviewer, and don't open the key file, until "
        "both have finished.",
    )
    for number, text in enumerate(steps, 1):
        put(guide, number + 2, 1, f"{number}.")
        guide.merge_cells(start_row=number + 2, start_column=2, end_row=number + 2, end_column=3)
        put(guide, number + 2, 2, text)
        guide.row_dimensions[number + 2].height = 30
    start = len(steps) + 4
    for column, text in enumerate(("Category", "Meaning", "Example"), 1):
        put(guide, start, column, text, True, "FFFFFF", header_fill, True)
    for offset, row in enumerate(DEFINITIONS, 1):
        for column, text in enumerate(row, 1):
            put(guide, start + offset, column, text, column == 1, boxed=True)
        guide.row_dimensions[start + offset].height = 42
    example = start + len(DEFINITIONS) + 2
    put(guide, example, 1, "Example of a completed row", bold=True)
    for column, text in enumerate(("Category: Pointer", "Unsure?: yes",
                                   "Notes: one sentence of its own, but the rest is in AGENTS.md"), 1):
        put(guide, example + 1, column, text, fill=input_fill, boxed=True)
    guide.row_dimensions[example + 1].height = 30
    for column, width in zip("ABC", (28, 62, 58)):
        guide.column_dimensions[column].width = width

    for column, text in enumerate(HEADERS, 1):
        put(sheet, 1, column, text, True, "FFFFFF", header_fill, True)
    for row, item in enumerate(items, 2):
        text = clean(item["content"])
        for column, value in enumerate((item["id"], item["path"], text), 1):
            put(sheet, row, column, value, boxed=True)
        link = put(sheet, row, 4, "open" if item["url"] else "", boxed=True)
        if item["url"]:
            link.hyperlink = item["url"]
            link.font = Font(name=FONT, size=10, color="0563C1", underline="single")
        for column in (5, 6, 7):
            put(sheet, row, column, None, fill=input_fill, boxed=True)
        lines = sum(1 + len(line) // 95 for line in text.split("\n"))
        sheet.row_dimensions[row].height = min(409, max(30, 13.5 * lines + 4))
    for column, width in zip("ABCDEFG", (8, 30, 90, 9, 22, 10, 34)):
        sheet.column_dimensions[column].width = width
    last = len(items) + 1
    for cells, options in ((f"E2:E{last}", ",".join(LABELS.values())), (f"F2:F{last}", "yes")):
        rule = DataValidation(type="list", formula1=f'"{options}"', allow_blank=True, showErrorMessage=True,
                              error="Please choose a value from the list.")
        sheet.add_data_validation(rule)
        rule.add(cells)
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = f"A1:G{last}"
    book.save(path)


def sample(args) -> int:
    out = Path(args.out_dir)
    targets = [out / f"labels_{name}.xlsx" for name in args.reviewers] + [out / "KEY_do_not_open.csv"]
    existing = [p.name for p in targets if p.exists()]
    if existing and not args.force:
        print(f"Already there (labels could be lost): {', '.join(existing)}. Use --force to replace.", file=sys.stderr)
        return 1
    with open(args.exclude, encoding="utf-8-sig", newline="") as handle:
        excluded = {row["content_hash"] for row in csv.DictReader(handle)}
    conn = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro", uri=True)
    members = defaultdict(list)
    for digest, ident in conn.execute("""SELECT content_hash, id FROM files
                                         WHERE lower(path) = 'claude.md' OR lower(path) LIKE '%/claude.md'
                                         ORDER BY id"""):
        members[digest].append(ident)
    population, details = defaultdict(list), {}
    for digest, ids in members.items():
        if len(ids) < 2:
            continue
        path, repo, url, content, size = conn.execute(
            "SELECT path, repo_full_name, html_url, content, size_bytes FROM files WHERE id = ?", (ids[0],)).fetchone()
        category = classify_content(digest, content, size).primary_category
        population[category].append(digest)
        details[digest] = {"path": path, "repo": repo, "url": url, "content": content, "category": category}
    conn.close()
    eligible = {c: [h for h in hashes if h not in excluded] for c, hashes in population.items()}
    chosen = draw(eligible, args.per_category, args.seed)
    items = [{"id": f"D{i:03d}", "hash": h, **details[h]} for i, h in enumerate(chosen, 1)]
    out.mkdir(parents=True, exist_ok=True)
    for target in targets[:-1]:
        write_workbook(target, items)
    with open(targets[-1], "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("id", "content_hash", "repository", "path", "auto_category",
                         "population_contents", "population_files"))
        files = {c: sum(len(members[h]) for h in hashes) for c, hashes in population.items()}
        for item in items:
            c = item["category"]
            writer.writerow((item["id"], item["hash"], item["repo"], item["path"], LABELS[c],
                             len(population[c]), files[c]))
    taken = Counter(item["category"] for item in items)
    for category, label in LABELS.items():
        print(f"{label}: {taken[category]} sampled of {len(eligible.get(category, []))} eligible "
              f"({len(population.get(category, []))} in total)")
    print(f"{len(items)} rows written to {out}")
    return 0


def read_labels(path: Path) -> dict[str, str]:
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True)
    try:
        rows = list(book["Labels"].iter_rows(min_row=2, max_col=5, values_only=True))
    finally:
        book.close()  # a read-only workbook keeps the file open
    return {row[0]: str(row[4]).strip() for row in rows if row[0] and row[4]}


def evaluate(key: dict[str, dict], first: dict[str, str], second: dict[str, str], final: dict[str, str]) -> dict:
    """Agreement on rows labelled by both; precision on rows with a consensus."""
    both = [i for i in key if i in first and i in second]
    consensus = {i: first[i] if first[i] == second[i] else final[i]
                 for i in both if first[i] == second[i] or final.get(i)}
    per_category, weighted = {}, Counter()
    for label in LABELS.values():
        rows = [i for i in consensus if key[i]["auto_category"] == label]
        correct = sum(consensus[i] == label for i in rows)
        per_category[label] = {"rows": len(rows), "correct": correct,
                               "precision": round(correct / len(rows), 3) if rows else None,
                               "wilson_95": wilson(correct, len(rows))}
        if rows:
            for unit in ("contents", "files"):
                size = int(key[rows[0]][f"population_{unit}"])
                weighted[unit] += size
                weighted[unit + "_correct"] += size * correct / len(rows)
    return {
        "rows": len(key), "labelled_by_both": len(both),
        "agreement": round(sum(first[i] == second[i] for i in both) / len(both), 3) if both else None,
        "cohen_kappa": cohen_kappa([first[i] for i in both], [second[i] for i in both]),
        "unresolved_disagreements": len(both) - len(consensus),
        "script_precision_by_category": per_category,
        "script_accuracy_weighted_by_population": {
            unit: round(weighted[unit + "_correct"] / weighted[unit], 3) if weighted[unit] else None
            for unit in ("contents", "files")},
    }


def score(args) -> int:
    out = Path(args.out_dir)
    if len(args.reviewers) != 2:
        print("score needs exactly two reviewers", file=sys.stderr)
        return 1
    with open(out / "KEY_do_not_open.csv", encoding="utf-8", newline="") as handle:
        key = {row["id"]: row for row in csv.DictReader(handle)}
    first, second = (read_labels(out / f"labels_{name}.xlsx") for name in args.reviewers)
    unknown = sorted(({*first.values()} | {*second.values()}) - {*LABELS.values()})
    if unknown:
        print(f"Unknown categories: {unknown}", file=sys.stderr)
        return 1
    path, final = out / "disagreements.csv", {}
    if path.exists():
        with open(path, encoding="utf-8-sig", newline="") as handle:
            final = {row["id"]: row["final"].strip() for row in csv.DictReader(handle) if row["final"].strip()}
        if set(final.values()) - set(LABELS.values()):
            print(f"Unknown categories in {path.name}", file=sys.stderr)
            return 1
    result = evaluate(key, first, second, final)
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("id", "path", *args.reviewers, "final"))
        for i in key:
            if i in first and i in second and first[i] != second[i]:
                writer.writerow((i, key[i]["path"], first[i], second[i], final.get(i, "")))
    text = json.dumps(result, indent=2)
    (out / "agreement.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("sample", "score"))
    parser.add_argument("--reviewers", nargs="+", required=True)
    parser.add_argument("--db", default=str(ROOT / "data" / "mined.db"))
    parser.add_argument("--exclude", default=str(ROOT / "inputs" / "claude_repeated_content_audit_labels.csv"),
                        help="CSV with the content_hash of the development cases")
    parser.add_argument("--out-dir", default=str(ROOT / "results" / "duplicate_labelling"))
    parser.add_argument("--per-category", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261217)
    parser.add_argument("--force", action="store_true", help="replace existing workbooks")
    args = parser.parse_args(argv)
    return sample(args) if args.action == "sample" else score(args)


if __name__ == "__main__":
    raise SystemExit(main())
