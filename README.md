# Replication package for “Dear Claude, Read This First”

This repository contains the code and fixed inputs used for the paper:

> Juan de Lara and Esther Guerra. *Dear Claude, Read This First: A
> Large-scale Study of Repository-Level Instructions for AI Coding Agents.*

The package reproduces the reported dataset counts, repository description,
file-size results and figure, Markdown section and list analysis, natural and
fenced-language results, diagram counts, repository placement, references,
imports, repeated content, and `AGENTS.md` compatibility analysis. It also
reproduces the analyses of the curated subset of repositories with at least 10
stars, collected at two snapshots (July and December 2026), and the correction
for the files that GitHub's search did not return.

Two SQLite databases are distributed separately:

- `mined.db` (1.20 GB), the July 2026 corpus, from [here](https://miso.es/claude-repo-files/mined.db);
- `repo_context.db` (2.20 GB, zipped 681 MB), the curated subset at two
  snapshots, from [here](https://miso.es/claude-repo-files/repo_context.zip).

The analysis scripts open the databases read-only and write their results
under `results/`.

The manuscript sources, the `article.md` research notebook, and the programs
used to search GitHub for the July corpus are deliberately not included. The
program that collected the curated-subset snapshots is included
(`scripts/repo_context_snapshot.py`; see section P).

## Repository contents

| Path | Contents |
|---|---|
| `scripts/` | One Python program for each analysis. |
| `miner/` | Shared Markdown, reference, import, and notation-analysis code. |
| `config/` | Notation and diagram-language definitions. |
| `inputs/` | Frozen GitHub counts and completed manual-review files. |
| `figures/` | Static dataset-coverage figures shown below. |
| `reference_results/` | Compact outputs from the paper run for comparison. |
| `data/` | Location for the separately downloaded `mined.db` and `repo_context.db`. |
| `models/` | Location for the separately downloaded language model. |
| `results/` | Locally generated outputs; ignored by Git. |
| `tests/` | Unit tests for the parsers and analysis programs. |
| `LICENSE` | MIT License for the Python software. |
| `DATA_LICENSE.md` | Licenses and rights that apply to the database and research outputs. |

## What “exact CLAUDE.md” means

GitHub's `filename:CLAUDE.md` query returned names that merely contain the
query text, such as `CLAUDE.md.template`. The paper's main population keeps
only paths whose basename equals `CLAUDE.md`, ignoring letter case. Thus,
`CLAUDE.md`, `claude.md`, and `Claude.md` count, while
`CLAUDE.md.template` does not.

The distinction produces these populations:

| Population | Files | Repositories represented |
|---|---:|---:|
| All stored query matches | 115,779 | 96,235 |
| Exact basename, case-insensitive (paper population) | 108,764 | 92,238 |
| Exact basename and exact case `CLAUDE.md` | 103,537 | 88,189 |
| Query matches that are not an exact basename | 7,015 | 4,659 |

The repository count in each row counts repositories represented by that row;
the rows are not all mutually exclusive at repository level. For example, a
repository can contain both an exact name and a non-exact query match.

## How does the dataset compare with GitHub's search results?

Our dataset aims at giving a representive picture of the material publicly
available in GitHub in July 2026. To compare database content with GitHub
content, we divided the file-size range into consecutive intervals of 200 
bytes and asked GitHub how many results it found in each interval. 
We then counted the files of the same
sizes in the frozen database.

Across all size intervals, GitHub reported 218,027 results. The database
contains 108,764 files whose basename is exactly `CLAUDE.md`, ignoring letter
case. The difference between these totals is 109,263 files, which is 50.11% of
the GitHub total.

The nextt figure shows where the two totals come from. Each bar
represents a 200-byte file-size interval. The horizontal axis shows file size
and the vertical axis (logarithmic) shows the number of results. The two 
distributions have a broadly similar shape. Most of the difference occurs among files of ordinary size rather than among
the very largest files. Half of the summed difference appears at or
below 14.4 KB.

![GitHub indexed matches and files in the frozen database by file size](figures/github_claude_size_histogram.png)

## Requirements

The reported run used:

- Python 3.13.4;
- SQLite 3.49.1 through Python's `sqlite3` module;
- the package versions pinned in `requirements.txt`;
- the additional packages in `requirements-language.txt` only for the prose-
  language analysis;
- the additional packages in `requirements-collection.txt` only for collecting
  new snapshots and for the labelling workbooks.

Allow at least 8 GB of free disk space if running every analysis. The
databases use 1.20 GB and 2.20 GB, the language model uses 131 MB, the resumable language cache can
grow substantially, and the complete reference/import CSV files occupy
hundreds of megabytes.

Most analyses take seconds to a few minutes on a current workstation. The
prose-language analysis is the exception: it runs two classifiers over many
paragraphs and can take hours. Its separate cache allows an interrupted run to
resume.

## Quick start

Run all commands from the repository root. Commands below are written as
single lines so that they work in PowerShell, Command Prompt, bash, and zsh.

### 1. Create an isolated Python environment

```console
python -m venv .venv
```

Activate it on Linux or macOS:

```console
source .venv/bin/activate
```

Activate it in PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install the core packages:

```console
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 2. Download the frozen databases

Download the databases described in `data/README.md` and save them as:

```text
data/mined.db
data/repo_context.db
```

`repo_context.db` is distributed inside `repo_context.zip`; extract it into
`data/`. It is needed only for sections K and L.

### 3. Verify the databases

```console
python scripts/verify_replication_data.py --db data/mined.db
python scripts/verify_repo_context_data.py --db data/repo_context.db
```

The check should finish with:

```text
Verification passed: this is the frozen paper dataset.
```

It checks the expected size and SHA-256 digest:

```text
1,198,850,048 bytes
29bca85a0b5a9d9cf953461b0c0e2c90f7b8cf6855623ceb6e06eb9be2cb8442
```

### 4. Run the tests

```console
python -m unittest discover -s tests -v
```

The tests use small temporary databases; they do not require the downloaded
databases.

## Reproduce the paper analyses

Each subsection below gives the complete command and explains its outputs.
Existing files in `results/` with the same names are replaced.

### A. Dataset scale, repository languages, stars, and size table

Create the machine-readable paper summary and the two repository tables:

```console
python scripts/paper_dataset_stats.py --db data/mined.db --summary-output results/paper_dataset_summary.json --languages-output results/repository_languages.csv --top-repositories-output results/top_repositories.csv
```

This script counts repository languages once per repository. It also reports
the stored star distribution and calculates the byte, line, word, character,
and estimated-token distributions over the paper's exact-basename file
population. The older `report.py` remains available for exploratory output,
but its language table is file-weighted and is not used for the paper's
repository-language result.

Recreate the July 2026 comparison with GitHub's global top repositories from
the committed response, without using the network:

```console
python scripts/github_star_comparison.py --db data/mined.db --raw-input inputs/github_star_comparison_raw.json --global-output results/github_global_top100_snapshot.csv --comparison-output results/github_dataset_top15_global_comparison.csv --stored-refresh-output results/github_dataset_stored_top15_refresh.csv --summary-output results/github_star_comparison_summary.json
```

The script reads only the committed response and the local database. It has no
live-query mode and makes no network requests.

Expected headline values are 115,779 stored query matches, 108,764 exact
case-insensitive `CLAUDE.md` files, and 92,238 repositories containing at
least one exact file. The most common repository languages and the repository-
star values reported in the paper are printed by the report and recorded in
the star-comparison summary.

### B. File size, reading effort, and token estimate

Recreate the four-panel ECDF figure used by the paper. Besides the collected
files, it draws the size distributions estimated for all files (section K), so
it reads the GitHub counts and the tree coverage from `size_coverage_bias.json`;
`--no-estimates` draws the collected files only:

```console
python scripts/claude_size_percentile_figure.py --db data/mined.db --scope exact-claude --counts inputs/github_claude_size_counts.json --coverage reference_results/size_coverage_bias.json --output results/claude_size_percentile_figure.pdf --preview-output results/claude_size_percentile_figure.png
```

Recreate the machine-readable token and context-window calculation:

```console
python scripts/claude_context_window_stats.py --db data/mined.db --scope exact-claude --output results/claude_context_window_summary.json
```

The token values are estimates based on 3.5 characters per token, plus the
30% sensitivity case shown in the paper; they are not tokenizer outputs. The
reading-time labels use 238 words per minute. The main expected medians are
2,540 bytes, 57 lines, 327 words, and 685 estimated tokens. There are 18,988
files at or above 200 lines (17.46%).

A supplementary reading-time curve can be generated with:

```console
python scripts/claude_reading_time_distribution.py --db data/mined.db --scope exact-claude --slow-wpm 175 --baseline-wpm 238 --fast-wpm 300 --output results/claude_reading_time_distribution.png
```

### C. Markdown headings, sections, paragraphs, and lists

```console
python scripts/markdown_section_stats.py --db data/mined.db --scope exact-claude --families-output results/section_structure_families.csv --headings-output results/common_heading_names.csv --styles-output results/section_content_styles.csv --list-distribution-output results/section_list_item_distribution.csv --summary-output results/section_structure_summary.json
```

The parser recognizes ATX headings (`# Heading`) and Setext headings (a line
followed by `===` or `---`). It ignores heading-like text inside fenced code
blocks. A section extends from its heading to the next heading at any level.

The outputs answer two separate questions:

- `section_content_styles.csv` assigns every section to one of eight mutually
  exclusive combinations of list content, standalone prose, other content, or
  emptiness.
- `section_list_item_distribution.csv` reports exactly how many sections have
  0, 1, 2, and so on list items. Ordered, unordered, and task-list items are
  counted.

Expected values include 1,281,374 sections in 95,788 headed files. A section
has a median of 7 lines and 39 words; the 90th percentiles are 22 lines and 144
words, and the 99th percentiles are 66 lines and 557 words. Of all sections,
627,551 (48.97%) contain at least one list item. Among list-bearing sections,
the median is 4 items and the 90th percentile is 10. Exactly 351,664 sections
(27.44%) are list-only, 218,479 (17.05%) are prose-only, and 138,208 (10.79%)
are empty.

Count the files that start with the opening written by the `/init` command of
Claude Code, and compare their headings, size and fenced blocks with those of
the other files:

```console
python scripts/init_opening_stats.py --db data/mined.db --output results/init_opening_stats.json
```

Expected values are 23,369 files (21.49%) in 23,090 repositories (25.03%). Among
the files with headings, 60.81% of those with the opening have an "Architecture"
heading, against 10.06% of the rest. The opening indicates that `/init` was used,
but does not prove it.

### D. Fenced code and diagram notation

Count fenced-code language labels and normalize common aliases:

```console
python scripts/fenced_language_stats.py --db data/mined.db --scope exact-claude --raw-output results/fenced_languages_raw.csv --normalized-output results/fenced_languages_normalized.csv --summary-output results/fenced_languages_summary.json
```

Inspect the notation detections already stored in the database and classify
Mermaid subtypes:

```console
python scripts/notation_candidate_stats.py --db data/mined.db --scope all --summary-output results/notation_candidate_summary.json --mermaid-output results/mermaid_subtypes.csv --sample-output results/notation_candidate_inspection_sample.csv
```

The notation command uses `--scope all` because the stored notation analyzer
was run over all 115,779 query matches. The summary clearly separates explicit
Mermaid and PlantUML blocks from broader heuristic candidates; the paper's
diagram claim uses the explicit delimiters.

Expected fenced-code values are 56,203 files and 294,698 blocks. Of those
blocks, 219,646 have a language label. The explicit diagram count is 437
Mermaid or PlantUML blocks in 225 files.

Characterise what the TypeScript blocks contain (imports, type declarations,
comments contrasting a correct and a wrong pattern, functions, components,
tests). It uses the same blocks and aliases as `fenced_language_stats.py`:

```console
python scripts/typescript_block_idioms.py --db data/mined.db --output results/typescript_block_idioms.json
```

Expected values are 28,002 TypeScript blocks, of which 30.55% contain imports,
12.16% declare types or interfaces, and 13.80% have comments that contrast a
correct and a wrong pattern. A manual check of 25 random blocks of the last
kind found 22 real contrasts, so the paper reports about one in eight.

### E. Natural language of prose

Install the two optional detectors:

```console
python -m pip install -r requirements-language.txt
```

Run the analysis. `--download-model` downloads `models/lid.176.bin` only when
it is absent and verifies its digest before use.

```console
python scripts/paragraph_language_stats.py --download-model --db data/mined.db --scope exact-claude --prediction-cache .analysis_cache/paragraph_language_predictions.sqlite3 --distribution-output results/natural_language_distribution.csv --families-output results/document_language_families.csv --audit-output results/language_manual_audit.csv --summary-output results/natural_language_summary.json
```

The program removes fenced and indented code, tables, comments, links, inline
code, and other technical fragments before classifying prose paragraphs. It
accepts a paragraph only when fastText and Lingua agree and the configured
confidence, margin, script, and normalization checks pass. Uncertain text stays
unclassified.

Summarize the completed human review supplied with this package:

```console
python scripts/summarize_language_audit.py --audit inputs/language_manual_audit_reviewed.csv --output results/language_manual_audit_summary.json
```

The paper's language shares describe only the high-confidence accepted prose,
not every word in every file. English accounts for 76.52% of accepted words.
Of the 50 reviewed accepted-label cases, 49 matched the automated label and one
Japanese case was marked uncertain. The supplied audit file also contains 45
reviewed cases sampled from rejection and stability categories.

### F. Repository placement and hierarchy

```console
python scripts/claude_repository_structure.py --db data/mined.db --repositories-output results/claude_repository_structure.csv --components-output results/claude_path_components.csv --hierarchy-output results/claude_hierarchy_edges.csv --overlap-output results/claude_intra_repo_line_overlap.csv --summary-output results/claude_repository_structure_summary.json
```

This command counts root and nested paths, maps `D/.claude/CLAUDE.md` and
`D/CLAUDE.md` to the same documented logical scope `D`, constructs nearest-
ancestor path relationships, and measures exact and normalized-line reuse.
These are properties of stored paths and text. They do not show which files
Claude loaded together at run time.

Expected values include 5,205 repositories with multiple exact files, 32,749
files at a non-root logical scope, and 2,202 multi-file repositories with a
physical hierarchy edge.

The detailed parent/child content-allocation analysis is:

```console
python scripts/claude_hierarchy_allocation.py --db data/mined.db --repositories-output results/claude_hierarchy_allocation_repositories.csv --edges-output results/claude_hierarchy_allocation_edges.csv --headings-output results/claude_hierarchy_heading_comparison.csv --summary-output results/claude_hierarchy_allocation_summary.json
```

### G. Markdown references and `@path` imports

First extract broad Markdown-reference candidates:

```console
python scripts/claude_markdown_references.py --db data/mined.db --occurrences-output results/claude_markdown_reference_occurrences.csv --files-output results/claude_markdown_reference_files.csv --targets-output results/claude_markdown_reference_targets.csv --strata-output results/claude_markdown_reference_strata.csv --summary-output results/claude_markdown_reference_summary.json
```

Then run the stricter parser for Claude's documented `@path` syntax. It uses
the preceding occurrence table for a comparison between the two methods:

```console
python scripts/claude_import_syntax.py --db data/mined.db --phase2-occurrences results/claude_markdown_reference_occurrences.csv --occurrences-output results/claude_import_syntax_occurrences.csv --files-output results/claude_import_syntax_files.csv --targets-output results/claude_import_syntax_targets.csv --strata-output results/claude_import_syntax_strata.csv --comparison-output results/claude_import_phase2_comparison.csv --summary-output results/claude_import_syntax_summary.json
```

Both methods resolve paths lexically. They do not check that a target file
exists, nor do they establish run-time loading. The paper reports broad high-
confidence Markdown references in 17,289 files and conservative explicit
`@path` imports in 12,606 files.

### H. Repeated content within repositories

```console
python scripts/claude_repeated_content_classes.py --db data/mined.db --classes-output results/claude_repeated_content_classes.csv --groups-output results/claude_repeated_content_groups.csv --members-output results/claude_repeated_content_members.csv --audit-output results/claude_repeated_content_audit.csv --summary-output results/claude_repeated_content_summary.json
```

Apply the working development labels to the deterministic sample:

```console
python scripts/summarize_repeated_content_audit.py --audit results/claude_repeated_content_audit.csv --labels inputs/claude_repeated_content_audit_labels.csv --output results/claude_repeated_content_audit_summary.json
```

Expected values are 1,273 repository-local duplicate groups in 1,107
repositories, containing 5,425 files. The classification separates pointers,
empty or placeholder files, generated context, and substantive repeated text;
it should not be read as evidence that every duplicate is an authoring error.
The supplied 51 labels were prepared during classifier development and are not
an independent human validation set.

### I. Exact reuse across repositories

The paper uses the case-insensitive exact-basename population:

```console
python scripts/exact_duplicate_families.py --db data/mined.db --scope exact-claude --families-output results/exact_claude_duplicate_families.csv --members-output results/exact_claude_duplicate_family_members.csv --summary-output results/exact_claude_duplicate_summary.json
```

Expected values are 3,423 duplicate families containing 16,602 files. Keeping
one representative for each content hash would remove 13,179 repeated
instances. Of these families, 2,989 span more than one repository.

The same program also supports a broader all-Markdown analysis through
`--scope markdown`. That run yields different values and is not the population
used by this paper section.

### J. `AGENTS.md` compatibility files and Claude-specific additions

```console
python scripts/claude_agents_overlays.py --db data/mined.db --files-output results/claude_agents_overlay_files.csv --sections-output results/claude_agents_overlay_sections.csv --summary-output results/claude_agents_overlay_summary.json
```

Expected values include 6,653 exact `CLAUDE.md` files that import an
`AGENTS.md`, of which 2,047 are import-only shims. The remaining categories are
lexical measurements of residual text and explicit Claude-labelled sections;
they are not manual semantic labels.

### K. Files missing from the corpus, by size

GitHub's code search returns at most 1,000 results per query, so the corpus
misses many files, especially between 5 and 50 KB. This program estimates the
coverage of each size band in two ways, from GitHub's reported counts
(`inputs/github_claude_size_counts.json`) and from the complete trees of the
curated subset, and recomputes the size statistics weighting each file by the
inverse of the coverage of its band:

```console
python scripts/size_coverage_bias.py --db data/mined.db --context-db data/repo_context.db --counts inputs/github_claude_size_counts.json --output results/size_coverage_bias.json
```

Expected values: the median is 57 lines as collected, 86 weighted by tree
coverage and 136 weighted by GitHub counts; files of at least 200 lines are
17.46%, 21.06% and 39.55%.

A direct check uses the complete trees of the curated subset (section L): it
compares the dataset's `CLAUDE.md` files in those repositories with every
`CLAUDE.md` in their July trees, on the same measures, and reports the
coverage of each size band without weighting:

```console
python scripts/curated_tree_check.py --db data/mined.db --context-db data/repo_context.db --output results/curated_tree_check.json
```

Expected values: 11,633 files in the dataset and 22,940 in the trees; files of
at least 200 lines are 15.12% and 16.04%, and the median is 40 and 48 lines.

The same measures are computed for the dataset and for the curated subset at
both snapshots, using the complete trees (the first three numeric columns of
the paper's Table 2):

```console
python scripts/curated_snapshot_metrics.py --db data/mined.db --context-db data/repo_context.db --output results/curated_snapshot_metrics.json
```

Expected values: 22,940 files in July and 22,436 in December; the median is 48
and 46 lines, files of at least 200 lines are 16.04% and 15.36%, and files
that import `AGENTS.md` are 10.33% and 14.27%. Copies are counted across the
repositories of each population.

The program also measures the files that are neither pointers nor empty
(`files_with_own_content`). Expected values: root files have a median of 495
words and a mean of 174.7 lines in the dataset, and 518 words and 161.8 lines
in the July subset; 12.38% of the files created between the snapshots, in
repositories with new commits, have at least 200 lines.

### L. Curated subset at two snapshots

The curated subset is the repositories of `mined.db` with at least 10 stars
that are not forks, archived or templates. Each was collected at the commit
that was current when its files were mined (`july`) and at its latest commit
between 16 and 18 December 2026 (`head`).

```console
python scripts/repo_context_analysis.py --db data/repo_context.db --out-dir results/repo_context
```

The program writes `summary.json`, a readable `summary.md`, and
`repositories.csv` (one row per curated repository). The summary covers the
curation funnel, file counts in the complete trees compared with the corpus,
`@path` imports checked against the tree, the relation between `CLAUDE.md` and
`AGENTS.md`, what Claude Code loads at launch, the contents of `.claude/`, and
the changes between the snapshots. The module docstring defines each measure.

Expected values: 8,794 curated repositories; 21.36% of them have several
project `CLAUDE.md` files in the tree, against 9.68% in the corpus; 3,165 have
both a root `CLAUDE.md` and a root `AGENTS.md`, and in 21.96% of these neither
file refers to the other.

The figure on the relation between the root `CLAUDE.md` and `AGENTS.md` is
drawn from the summary:

```console
python scripts/agents_relation_figure.py --summary results/repo_context/summary.json --output results/agents_relation.pdf
```

### M. Risky instructions and their copies

```console
python scripts/risky_copied_instructions.py --db data/mined.db --out-dir results
```

Counts files that permit or prohibit skipping permission checks, acting
without confirmation, and similar directives, and how often their contents are
copied across repositories. The CSV lists every matching line for inspection.

### N. Sensitivity of duplicate detection to normalisation

```console
python scripts/duplicate_normalization_sensitivity.py --db data/mined.db --output results/duplicate_normalization_sensitivity.json
```

Repeats the duplicate counts of sections H and I when files are compared
exactly, ignoring line endings, and ignoring whitespace.

### O. Independent labelling of duplicate classes

`scripts/duplicate_labelling.py sample` draws a stratified sample of
duplicated files, excluding those used to develop the classification rules
(`inputs/claude_repeated_content_audit_labels.csv`), and writes one workbook
per rater plus a key file. `score` reads the completed workbooks and reports
agreement between the raters (Cohen's kappa) and the precision of the
automatic classes.

```console
python scripts/duplicate_labelling.py sample --reviewers rater1 rater2 --db data/mined.db --out-dir results/duplicate_labelling
python scripts/duplicate_labelling.py score --reviewers rater1 rater2 --out-dir results/duplicate_labelling
```

### P. Collecting the snapshots

`scripts/repo_context_snapshot.py` collected `repo_context.db` from the GitHub
API. It needs a GitHub token in the environment variable `GITHUB_TOKEN` or in
a `.env` file (or `--gh-auth` to use the GitHub CLI login), and the packages in
`requirements-collection.txt`. With one token, a full run takes more than a
day; it can be stopped and resumed. Running it again collects the current state of the
repositories, not the published one; use it to extend or update the study.

```console
python scripts/repo_context_snapshot.py --db data/mined.db --out data/my_repo_context.db --limit 50
```

The collection database also stores the complete tree of every repository in
both snapshots (34 million entries, 4.9 GB). The analyses use the trees only to
check whether a path mentioned in an instruction file exists from the
repository root, so the published database replaces them by those lookups
(table `tree_lookups`). It was produced with:

```console
python scripts/repo_context_export.py --db data/my_repo_context.db --out data/repo_context_export.db
```

`repo_context_analysis.py` and `size_coverage_bias.py` give identical results
on the collection database and on its export.

## Check generated results

The most useful first comparison is between each generated `*summary.json`
file and its namesake in `reference_results/`. Database paths can differ
(`data/mined.db` versus `mined.db`), and the frozen GitHub replay records replay
mode rather than the original live mode, but the analytical counts should
match. The outputs of section L are in `reference_results/repo_context_*`.

The README consolidates the definitions, commands, integrity checks, and
limitations needed to reproduce the reported analyses. The manuscript,
research notebook, and the programs that searched GitHub for the July corpus
are intentionally outside this repository.

## Licensing

Different parts of this replication package have different licenses:

- The Python software is available under the [MIT License](LICENSE).
- The database structure, selection, and arrangement are available under the
  [Open Data Commons Attribution License 1.0](DATA_LICENSE.md).
- The authors' original annotations, tables, figures, and documentation are
  available under the Creative Commons Attribution 4.0 International license.
- Text collected from GitHub repositories, including the contents of
  `CLAUDE.md` files, is third-party material. It remains subject to the
  copyright and license of its source repository and is not relicensed by this
  replication package.

See [DATA_LICENSE.md](DATA_LICENSE.md) for the complete scope statement,
attribution request, and third-party-material notice.


