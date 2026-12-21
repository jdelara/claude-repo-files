"""Analyse the curated subset collected by ``repo_context_snapshot.py``.

Opens ``repo_context.db`` read-only, so it can run while a collection is in
progress (the results are then marked as interim; because the collector
processes a fixed random permutation, they describe a random sample of the
subset).  The analyses:

* ``funnel``      curation funnel, repositories and files
* ``sizes``       file sizes before and after curation
* ``multi_file``  corpus versus complete-tree file counts
* ``imports``     ``@`` candidates validated against the tree
* ``interop``     how CLAUDE.md and AGENTS.md are connected
* ``effective``   what Claude Code loads: files, imports, rules
* ``claude_dir``  contents of ``.claude/``
* ``copies``      parallel CLAUDE.md/AGENTS.md copies and drift
* ``changes``     July -> HEAD differences

Definitions
-----------
* *Loadable* file: a path whose name is exactly ``CLAUDE.md``.  Other case
  variants are counted apart: they load only on case-insensitive file systems.
* *Non-project path*: below a directory such as ``templates``, ``fixtures`` or
  ``skills`` (see ``NON_PROJECT_DIRS``): material that the repository ships or
  tests rather than instructions about the repository.
* *Project file*: loadable and not on a non-project path.
* Corpus file: a mined path named CLAUDE.md in any case.  The GitHub search also
  returned similar names (``CLAUDE.md.template``, ``claude.mdx``); these are in
  ``mined.db`` but are not counted here.
* Word: whitespace-separated token over the whole file, as in the paper.
* Launch set (Claude Code memory documentation, accessed 17 December 2026):
  root ``CLAUDE.md``, ``.claude/CLAUDE.md`` and ``.claude/rules/**/*.md``
  without ``paths`` front matter, plus their ``@`` imports (four hops).
  Nested CLAUDE.md files load on demand.  ``AGENTS.md`` is, by default, read
  only if there is no CLAUDE.md, so an unconnected AGENTS.md is not loaded.

Usage::

    python scripts/repo_context_analysis.py                # writes results/repo_context/
    python scripts/repo_context_analysis.py --limit 500    # quick check
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import posixpath
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from claude_repeated_content_classes import classify_content  # noqa: E402

ANALYSIS_VERSION = "repo_context_analysis_v2"
REFERENCE_KINDS = ("import", "md_markdown_link", "md_path_mention")
SIZE_GUIDELINE_LINES = 200
SHRINK_RATIO = .75          # a root file "shrinks" if it keeps at most this share of its words
MOVED_SHARE = .5            # removed lines found elsewhere for the text to count as moved
MIN_LINE_CHARS = 20         # lines shorter than this are too generic to trace
RELATION_GROUP = {
    "symlink": "read", "import": "read", "identical_copy": "read",
    "prose_pointer_in_claude_md": "pointer", "mention_in_claude_md": "pointer",
    "unconnected": "ignored", "mention_in_agents_md": "ignored", "prose_pointer_in_agents_md": "ignored",
    "unknown": "unknown", "only_claude_md": "only_claude_md", "only_agents_md": "only_agents_md",
    "neither": "neither",
}
EXPECTED_REPOS = 10_016
SYMLINK_MODE = "120000"
READABLE = ("ok", "sha_mismatch")
MAX_HOPS = 4

NON_PROJECT_DIRS = frozenset("""
    template templates scaffold scaffolds starter starters boilerplate boilerplates
    example examples sample samples demo demos
    fixture fixtures testdata test-data test_data __fixtures__ snapshots __snapshots__
    benchmark benchmarks eval evals evaluation evaluations
    vendor vendored third_party third-party node_modules mirror mirrors
    skill skills plugin plugins
    archive archived backup backups
""".split())

# Extensions that make an unresolved ``@token`` look like a file path.
FILE_EXTENSIONS = frozenset("""
    md mdc mdx markdown txt rst adoc json jsonc yaml yml toml xml ini cfg conf env
    js jsx ts tsx mjs cjs py rb go rs java kt swift c h cc cpp hpp cs php sh ps1 sql
    html css scss vue svelte ipynb lock mod csv
""".split())

OTHER_AGENT_ROLES = ("gemini_md", "cursor", "windsurf", "cline", "roo", "kiro",
                     "copilot", "continue", "aider", "replit")
PATHS_KEY_RE = re.compile(r"^paths\s*:", re.MULTILINE)
AGENTS_MENTION_RE = re.compile(r"\bagents\.md\b", re.IGNORECASE)
CLAUDE_MENTION_RE = re.compile(r"\bclaude\.md\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Pure helpers (unit tested)
# ---------------------------------------------------------------------------


def basename(path: str) -> str:
    return posixpath.basename(path)


def is_claude_md(path: str) -> bool:
    """CLAUDE.md in any case variant (the population of the mined corpus)."""
    return basename(path).casefold() == "claude.md"


def is_loadable(path: str) -> bool:
    return basename(path) == "CLAUDE.md"


def is_agents_md(path: str) -> bool:
    return basename(path).casefold() == "agents.md"


def is_non_project_path(path: str) -> bool:
    return any(part.casefold() in NON_PROJECT_DIRS for part in path.split("/")[:-1])


def is_project_file(path: str) -> bool:
    return is_loadable(path) and not is_non_project_path(path)


def scope_dir(path: str) -> str:
    """Directory whose work the file guides (``x/.claude/CLAUDE.md`` -> ``x``)."""
    directory = posixpath.dirname(path)
    if basename(directory) == ".claude":
        directory = posixpath.dirname(directory)
    return directory


def is_ancestor_or_same(ancestor: str, directory: str) -> bool:
    return not ancestor or directory == ancestor or directory.startswith(ancestor + "/")


def rule_is_path_scoped(content: str) -> bool:
    """Whether a ``.claude/rules`` file has ``paths`` in its YAML front matter."""
    text = content.lstrip("\ufeff")
    if not text.startswith("---"):
        return False
    end = re.search(r"^---\s*$", text[3:], re.MULTILINE)
    return bool(end and PATHS_KEY_RE.search(text[3:3 + end.start()]))


def looks_like_path(target: str) -> bool:
    """Lexical rule separating path-like ``@tokens`` from scopes, mentions, decorators.

    ``@scope/pkg``, ``@mention`` and ``@pytest.fixture`` are rejected.
    """
    if target.startswith(("./", "../", "~/", "/")):
        return len(target.rstrip("/")) > 1 and target not in ("./", "../")
    stem, dot, extension = basename(target.rstrip("/")).rpartition(".")
    if not dot:
        return False
    if not stem:  # dotfile such as .cursorrules
        return len(extension) > 1
    return extension.casefold() in FILE_EXTENSIONS


def import_outcome(raw: str, exists: int, target_type: str) -> str:
    if exists:
        return "directory" if target_type in ("tree", "commit") else "file"
    if not looks_like_path(raw):
        return "not_an_import"
    return "outside_repository" if target_type == "external" else "missing_file"


def root_relative(raw: str) -> Optional[str]:
    """``raw`` read as a path from the repository root (``./a``, ``/a`` and ``a`` alike)."""
    target = raw.split("#", 1)[0].split("?", 1)[0].strip().strip("`")
    while target.startswith("./"):
        target = target[2:]
    target = target.lstrip("/")
    if not target:
        return None
    resolved = posixpath.normpath(target)
    return None if resolved.startswith("..") else resolved


def reference_status(kind: str, raw: str, resolved: str, exists: int, ttype: str,
                     exists_from_root: bool = False) -> Optional[str]:
    """``ok``, ``broken``, or ``None`` when the reference cannot be checked.

    Targets outside the repository and ``@`` tokens that are not paths are not checked.
    A path mention also resolves when read from the repository root, as authors often write.
    """
    if ttype == "external" or not resolved:
        return None
    if exists:
        return "ok"
    if kind == "import" and not looks_like_path(raw):
        return None
    if kind == "md_path_mention" and exists_from_root:
        return "ok"
    return "broken"


def reference_group(kind: str) -> str:
    return "mentions" if kind == "md_path_mention" else "links_and_imports"


def substantive_lines(content: Optional[str]) -> set[str]:
    """Normalised lines long enough to trace between files."""
    return {line for line in normalized_lines(content or "") if len(line) >= MIN_LINE_CHARS}


def destination_kind(path: str) -> str:
    """Where text that left a root CLAUDE.md went."""
    if is_agents_md(path):
        return "root AGENTS.md" if "/" not in path else "nested AGENTS.md"
    if path.startswith(".claude/rules/"):
        return ".claude/rules"
    if path.startswith(".claude/skills/"):
        return ".claude/skills"
    if path.startswith((".claude/agents/", ".claude/commands/")):
        return ".claude/agents or commands"
    if is_claude_md(path):
        return "nested CLAUDE.md"
    return "other referenced file"


def words(content: str) -> int:
    return len(content.split())


def normalized_lines(content: str) -> set[str]:
    return {line for line in (" ".join(raw.split()).casefold() for raw in content.splitlines())
            if len(line) > 3}


def line_overlap(a: str, b: str) -> tuple[float, float]:
    """(Jaccard, share of the smaller line set found in the other)."""
    first, second = normalized_lines(a), normalized_lines(b)
    if not first or not second:
        return 0.0, 0.0
    common = len(first & second)
    return common / len(first | second), common / min(len(first), len(second))


AGENT_NAMES_RE = re.compile(
    r"\b(?:claude(?:\.ai/code|\.md|[ -]code)?|codex(?:\.ai/code)?|agents?(?:\.md)?|anthropic|openai|ai|coding|"
    r"assistants?)\b", re.IGNORECASE)
PREAMBLE_RE = re.compile(r"^(?:this file (?:provides|gives|contains)|guidance for|instructions for)\b", re.IGNORECASE)


def comparable_lines(content: str) -> list[str]:
    """Non-blank lines without agent names, the title and the usual preamble."""
    lines = [" ".join(line.split()) for line in content.splitlines() if line.strip()]
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    lines = [line for line in lines if not PREAMBLE_RE.match(line)]
    return [" ".join(AGENT_NAMES_RE.sub("", line).split()).casefold() for line in lines]


def copy_state(claude: Optional[str], agents: Optional[str]) -> str:
    """equivalent (same but for title and agent names) / diverged / not_copies / unknown.

    *Diverged* copies differ in some instruction but share at least half of
    the distinct lines of the shorter file, and at least five lines.
    """
    if claude is None or agents is None:
        return "unknown"
    first, second = comparable_lines(claude), comparable_lines(agents)
    if first and first == second:
        return "equivalent"
    common = len(normalized_lines(claude) & normalized_lines(agents))
    return "diverged" if common >= 5 and line_overlap(claude, agents)[1] >= .5 else "not_copies"


def percentile(sorted_values: Sequence[float], probability: float):
    """Nearest-rank percentile, as in the other analysis scripts."""
    if not sorted_values:
        return None
    return sorted_values[max(0, math.ceil(probability * len(sorted_values)) - 1)]


def distribution(values: Iterable[float]) -> dict:
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {"n": len(ordered), "mean": round(sum(ordered) / len(ordered), 2),
            **{f"p{round(p * 100)}": percentile(ordered, p) for p in (.1, .25, .5, .75, .9, .95, .99)},
            "max": ordered[-1]}


def share(count: int, total: int) -> dict:
    return {"n": count, "of": total, "pct": round(100 * count / total, 2) if total else None}


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------


@dataclass
class File:
    path: str
    roles: frozenset
    mode: str
    sha: str
    in_corpus: bool
    status: str
    link: Optional[str]

    @property
    def is_symlink(self) -> bool:
        return self.mode == SYMLINK_MODE


@dataclass
class Repo:
    meta: dict
    files: dict[str, File] = field(default_factory=dict)
    imports: dict[str, list[tuple]] = field(default_factory=lambda: defaultdict(list))
    links: dict[str, str] = field(default_factory=dict)  # symlink path -> resolved path
    corpus: dict[str, str] = field(default_factory=dict)  # mined CLAUDE.md path -> matched/changed/missing
    # source -> [(kind, raw, resolved, exists, target type)]: first-hop imports, Markdown links, mentions
    references: dict[str, list[tuple]] = field(default_factory=lambda: defaultdict(list))

    @property
    def name(self) -> str:
        return self.meta["full_name"]

    def real_path(self, path: str) -> str:
        """Follow symlinks among the collected files (cycles and dangling links stop)."""
        seen = set()
        while self.links.get(path) and path not in seen:
            seen.add(path)
            path = self.links[path]
        return path

    def claude_files(self) -> list[File]:
        return [f for f in self.files.values() if is_claude_md(f.path)]

    def project_files(self) -> list[File]:
        return [f for f in self.files.values() if is_project_file(f.path)]

    def curated(self) -> bool:
        m = self.meta
        return (m["status"] == "ok" and not m["is_fork"] and not m["is_archived"]
                and not m["is_template"] and not m["tree_truncated"] and bool(self.corpus)
                and bool(self.project_files()))


def _classify(item: tuple[str, str]) -> tuple[str, str]:
    sha, content = item
    return sha, classify_content(sha, content, len(content.encode("utf-8", "replace"))).primary_category


class Store:
    """Read-only access.  Every query is fetched at once so that no read
    transaction stays open and blocks the collector's WAL checkpoints."""

    def __init__(self, path):
        self.conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=60)
        self._classes: dict[str, str] = {}
        self._tree_cache: dict[tuple, bool] = {}
        # The published export (repo_context_export.py) replaces the complete
        # trees by the few entries that in_tree() looks up.
        tables = {r[0] for r in self.rows("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self._tree_table = "snapshot_tree" if "snapshot_tree" in tables else "tree_lookups"

    def close(self):
        self.conn.close()

    def rows(self, sql: str, *args) -> list[tuple]:
        return self.conn.execute(sql, args).fetchall()

    def names(self, limit: Optional[int]) -> list[str]:
        """Repositories recorded in both snapshots, in processing order."""
        rows = self.rows("""SELECT j.full_name FROM snapshot_repos j JOIN snapshot_repos h
                            ON h.full_name = j.full_name AND h.snapshot = 'head'
                            WHERE j.snapshot = 'july' ORDER BY j.processed_at, j.full_name""")
        return [r[0] for r in rows][:limit]

    def load(self, snapshot: str, names: list[str]) -> dict[str, Repo]:
        wanted = set(names)
        columns = [r[1] for r in self.rows("PRAGMA table_info(snapshot_repos)")]
        metas = {}
        for row in self.rows("SELECT * FROM snapshot_repos WHERE snapshot = ?", snapshot):
            meta = dict(zip(columns, row))
            metas[meta["full_name"]] = meta
        repos = {name: Repo(metas[name]) for name in names if name in metas}
        for name, *rest in self.rows(
                """SELECT full_name, path, roles, mode, sha, in_corpus, fetch_status, symlink_target
                   FROM context_files WHERE snapshot = ?""", snapshot):
            if name in wanted:
                path, roles, mode, sha, in_corpus, status, link = rest
                repos[name].files[path] = File(path, frozenset(roles.split(",")), mode, sha,
                                               bool(in_corpus), status, link)
        for name, path, status in self.rows(
                "SELECT full_name, path, status FROM snapshot_corpus_match WHERE snapshot = ?", snapshot):
            if name in wanted and is_claude_md(path):
                repos[name].corpus[path] = status
        for name, source, kind, hop, raw, resolved, exists, ttype in self.rows(
                """SELECT full_name, source_path, kind, hop, raw_target, resolved_path,
                          target_exists, target_type FROM context_references
                   WHERE snapshot = ?""", snapshot):
            if name not in wanted:
                continue
            if kind == "symlink":
                repos[name].links[source] = resolved if exists else ""
                continue
            if kind == "import":
                repos[name].imports[source].append((hop, raw, resolved, exists, ttype))
            if kind in REFERENCE_KINDS and (kind != "import" or hop == 1):
                repos[name].references[source].append((kind, raw, resolved, exists, ttype))
        return repos

    def in_tree(self, snapshot: str, name: str, path: str) -> bool:
        key = (snapshot, name, path)
        if key not in self._tree_cache:
            self._tree_cache[key] = bool(self.conn.execute(
                f"SELECT 1 FROM {self._tree_table} WHERE snapshot = ? AND full_name = ? AND path = ?",
                key).fetchone())
        return self._tree_cache[key]

    def blob(self, sha: str) -> Optional[str]:
        row = self.conn.execute("SELECT content FROM blobs WHERE sha = ?", (sha,)).fetchone()
        return row[0] if row else None

    def content(self, repo: Repo, path: str) -> Optional[str]:
        """Text that a reader of ``path`` gets, following symlinks."""
        file = repo.files.get(repo.real_path(path))
        if file is None or file.is_symlink or file.status not in READABLE:
            return None
        return self.blob(file.sha)

    def content_class(self, sha: str, content: str) -> str:
        if sha not in self._classes:
            self._classes[sha] = _classify((sha, content))[1]
        return self._classes[sha]

    def classify_all(self, shas: Iterable[str], workers: int):
        """Fill the class cache in parallel (classification dominates the run time)."""
        pending = [s for s in dict.fromkeys(shas) if s not in self._classes]
        if workers < 2 or len(pending) < 200:
            return  # classified on demand
        with ProcessPoolExecutor(workers) as pool:
            for start in range(0, len(pending), 2000):  # bounds the text held in memory
                texts = [(s, self.blob(s)) for s in pending[start:start + 2000]]
                self._classes.update(pool.map(_classify, [x for x in texts if x[1] is not None], chunksize=25))


# ---------------------------------------------------------------------------
# Per-repository measures
# ---------------------------------------------------------------------------


def import_closure(repo: Repo, start: str) -> list[str]:
    """Files loaded through imports from ``start``, up to four hops."""
    visited, order, frontier = {repo.real_path(start)}, [], [start]
    for _ in range(MAX_HOPS):
        following = []
        for source in frontier:
            for _, _, resolved, exists, ttype in repo.imports.get(source, ()):
                if not exists or ttype in ("tree", "commit"):
                    continue
                real = repo.real_path(resolved)
                if real not in visited:
                    visited.add(real)
                    order.append(resolved)
                    following.append(resolved)
        frontier = following
    return order


def agents_relation(repo: Repo, store: Store, claude: str, agents: str) -> str:
    """How a CLAUDE.md and the AGENTS.md of the same directory are connected.

    Categories are exclusive; the first that applies is returned.
    """
    if repo.real_path(claude) == repo.real_path(agents):
        return "symlink"
    if repo.real_path(agents) in {repo.real_path(p) for p in import_closure(repo, claude)}:
        return "import"
    first, second = store.content(repo, claude), store.content(repo, agents)
    if first is None or second is None:
        return "unknown"
    if first.split() == second.split():
        return "identical_copy"
    # A pointer tells the agent to read the other file; a mention may only name it.
    for text, pattern, path, label in ((first, AGENTS_MENTION_RE, claude, "claude_md"),
                                       (second, CLAUDE_MENTION_RE, agents, "agents_md")):
        if pattern.search(text):
            category = store.content_class(repo.files[repo.real_path(path)].sha, text)
            return ("prose_pointer_in_" if category == "pointer_shim" else "mention_in_") + label
    return "unconnected"


def root_state(repo: Repo, store: Store) -> str:
    """Root instructions: absent / symlink / pointer / empty / own_content / unknown."""
    for path in ("CLAUDE.md", ".claude/CLAUDE.md"):
        file = repo.files.get(path)
        if file is None:
            continue
        if file.is_symlink:
            return "symlink"
        content = store.content(repo, path)
        if content is None:
            return "unknown"
        category = store.content_class(file.sha, content)
        return {"pointer_shim": "pointer", "empty_placeholder": "empty"}.get(category, "own_content")
    return "absent"


def root_claude_path(repo: Repo) -> Optional[str]:
    """The root CLAUDE.md (``CLAUDE.md`` before ``.claude/CLAUDE.md``), if any."""
    return next((p for p in ("CLAUDE.md", ".claude/CLAUDE.md") if p in repo.files), None)


def root_relation(repo: Repo, store: Store) -> str:
    """Relation of the root pair, as in :func:`analyze_interop`, or which file is missing."""
    claude = root_claude_path(repo)
    agents = next((p for p in sorted(repo.files) if "/" not in p and is_agents_md(p)), None)
    if claude and agents:
        return agents_relation(repo, store, claude, agents)
    return "only_claude_md" if claude else "only_agents_md" if agents else "neither"


def checked_references(repo: Repo, store: Store, snapshot: str, source: str) -> dict[tuple, str]:
    """{(kind, raw): ok/broken} for the references of one file that can be checked."""
    out = {}
    for kind, raw, resolved, exists, ttype in repo.references.get(source, ()):
        from_root = False
        if kind == "md_path_mention" and not exists and ttype != "external":
            target = root_relative(raw)
            from_root = bool(target) and store.in_tree(snapshot, repo.name, target)
        status = reference_status(kind, raw, resolved, exists, ttype, from_root)
        if status is not None:
            out[(kind, raw)] = "ok" if out.get((kind, raw)) == "ok" else status
    return out


def regular_project_paths(repo: Repo) -> list[str]:
    return [f.path for f in repo.project_files() if not f.is_symlink and f.status in READABLE]


def active_pairs(july: list[Repo], head: dict[str, Repo]) -> list[tuple[Repo, Repo]]:
    """Curated repositories with a complete HEAD tree and commits after July."""
    return [(r, head[r.name]) for r in july if r.name in head and head[r.name].meta["status"] == "ok"
            and not head[r.name].meta["tree_truncated"]
            and head[r.name].meta["commit_sha"] != r.meta["commit_sha"]]


def launch_files(repo: Repo, store: Store) -> tuple[list[str], list[str]]:
    """(CLAUDE.md files at the root, unscoped rules) loaded when a session starts."""
    roots = [p for p in ("CLAUDE.md", ".claude/CLAUDE.md") if p in repo.files]
    rules = []
    for path in repo.files:
        if path.startswith(".claude/rules/") and path.casefold().endswith(".md"):
            content = store.content(repo, path)
            if content is not None and not rule_is_path_scoped(content):
                rules.append(path)
    return roots, rules


def effective_words(repo: Repo, store: Store) -> Optional[dict]:
    """Words of the root file, of the launch set and of the longest directory chain.

    ``None`` if there is no root file or its text is unavailable.
    """
    roots, rules = launch_files(repo, store)
    if not roots:
        return None
    cache: dict[str, Optional[int]] = {}

    def count(path: str) -> Optional[int]:
        real = repo.real_path(path)
        if real not in cache:
            content = store.content(repo, path)
            cache[real] = None if content is None else words(content)
        return cache[real]

    def closure_set(paths: Iterable[str]) -> dict[str, str]:
        """Real path -> path: each file counts once however often it is reached."""
        out: dict[str, str] = {}
        for path in paths:
            for item in [path, *import_closure(repo, path)]:
                out.setdefault(repo.real_path(item), item)
        return out

    def total(chosen: dict[str, str]) -> int:
        return sum(count(p) or 0 for p in chosen.values())

    root_set = {repo.real_path(p): p for p in roots}
    if any(count(p) is None for p in roots):
        return None
    with_imports = closure_set(roots)
    launch = {**with_imports, **closure_set(rules)}
    nested = {f.path: closure_set([f.path]) for f in repo.project_files() if scope_dir(f.path)}
    longest, depth = total(launch), 0
    for path in nested:
        chain = [p for p in nested if is_ancestor_or_same(scope_dir(p), scope_dir(path))]
        loaded = dict(launch)
        for p in chain:
            loaded.update(nested[p])
        size = total(loaded)
        if size > longest:
            longest, depth = size, len(chain)
    return {"root": total(root_set), "with_imports": total(with_imports), "launch": total(launch),
            "longest_chain": longest, "chain_nested_files": depth,
            "unreadable_parts": sum(count(p) is None for p in launch.values()),
            "imported_files": len(with_imports) - len(root_set), "unscoped_rules": len(rules)}


# ---------------------------------------------------------------------------
# Analyses
# ---------------------------------------------------------------------------


def analyze_funnel(repos: dict[str, Repo], store: Store) -> tuple[dict, dict]:
    """Return the funnel and the size distributions along it."""
    current, steps = list(repos.values()), []

    def step(label: str, keep):
        nonlocal current
        current = [r for r in current if keep(r)]
        steps.append({"step": label, "repos": len(current),
                      "claude_md_files": sum(len(r.claude_files()) for r in current)})

    step("collected", lambda r: True)
    step("available with a July commit", lambda r: r.meta["status"] == "ok")
    step("not a fork", lambda r: not r.meta["is_fork"])
    step("not archived (current status)", lambda r: not r.meta["is_archived"])
    step("not a template repository", lambda r: not r.meta["is_template"])
    step("complete tree", lambda r: not r.meta["tree_truncated"])
    step("mined for a CLAUDE.md, not for a similarly named file", lambda r: bool(r.corpus))
    step("CLAUDE.md (any case) in the July tree", lambda r: bool(r.claude_files()))
    step("exact name CLAUDE.md", lambda r: any(is_loadable(f.path) for f in r.claude_files()))
    step("at least one CLAUDE.md for the project", lambda r: bool(r.project_files()))

    files = [(r, f) for r in current for f in r.claude_files()]
    file_steps = [{"step": "CLAUDE.md files (any case)", "files": len(files), "repos": len(current)}]

    def file_step(label: str, keep):
        nonlocal files
        files = [x for x in files if keep(*x)]
        file_steps.append({"step": label, "files": len(files), "repos": len({r.name for r, _ in files})})

    file_step("exact name CLAUDE.md", lambda r, f: is_loadable(f.path))
    file_step("not under template, example, test-data, vendor or skill directories",
              lambda r, f: not is_non_project_path(f.path))
    file_step("not a symbolic link", lambda r, f: not f.is_symlink)
    contents: dict[str, tuple[int, int, str]] = {}
    for _, f in files:
        if f.status in READABLE and f.sha not in contents:
            text = store.blob(f.sha)
            if text is not None:
                contents[f.sha] = (words(text), len(text.splitlines()), store.content_class(f.sha, text))
    file_step("content available", lambda r, f: f.status in READABLE and f.sha in contents)
    all_sizes = [contents[f.sha] for _, f in files]
    classes = Counter(c for _, _, c in all_sizes)
    file_step("neither a pointer nor empty",
              lambda r, f: contents[f.sha][2] not in ("pointer_shim", "empty_placeholder"))
    own_root = [contents[f.sha] for _, f in files if not scope_dir(f.path)]
    own_nested = [contents[f.sha] for _, f in files if scope_dir(f.path)]
    seen: set[str] = set()
    file_step("distinct content", lambda r, f: not (f.sha in seen or seen.add(f.sha)))
    final = [contents[f.sha] for _, f in files]

    def sizes(items):
        return {"words": distribution(w for w, _, _ in items), "lines": distribution(n for _, n, _ in items)}

    ok = [r for r in repos.values() if r.meta["status"] == "ok" and r.corpus]
    funnel = {
        "repositories": steps, "files": file_steps, "content_classes": dict(classes.most_common()),
        "corpus_files_matching_july_commit": share(sum(s == "matched" for r in ok for s in r.corpus.values()),
                                                   sum(len(r.corpus) for r in ok)),
        "repos_fully_matching": share(sum(all(s == "matched" for s in r.corpus.values()) for r in ok), len(ok)),
        "mined_files_with_similar_names": share(sum(r.meta["corpus_files"] - len(r.corpus) for r in ok),
                                                sum(r.meta["corpus_files"] for r in ok)),
    }
    return funnel, {"regular_project_files": sizes(all_sizes), "own_content_root": sizes(own_root),
                    "own_content_nested": sizes(own_nested), "curated_distinct": sizes(final),
                    "curated_over_200_lines": share(sum(n > 200 for _, n, _ in final), len(final))}


def analyze_multi_file(repos: list[Repo]) -> dict:
    total = len(repos)
    counts = {
        "corpus": [len(r.corpus) for r in repos],
        "tree_any_case": [len(r.claude_files()) for r in repos],
        "tree_project": [len(r.project_files()) for r in repos],
        "tree_project_without_symlinks": [sum(not f.is_symlink for f in r.project_files()) for r in repos],
    }
    missed = Counter()
    for repo in repos:
        for f in repo.claude_files():
            if not f.in_corpus:
                place = "root" if not scope_dir(f.path) else "nested"
                missed[f"{place}_{'symlink' if f.is_symlink else 'regular'}"] += 1
    return {
        "repos_with_several": {k: share(sum(v > 1 for v in vs), total) for k, vs in counts.items()},
        "files_per_repo": {k: distribution(vs) for k, vs in counts.items()},
        "bins_tree_project": {label: share(sum(low <= v <= high for v in counts["tree_project"]), total)
                              for label, low, high in (("1", 1, 1), ("2", 2, 2), ("3-5", 3, 5),
                                                       ("6-10", 6, 10), (">10", 11, 10 ** 9))},
        "files_not_in_corpus": dict(missed.most_common()),
        "case_variants": dict(Counter(basename(f.path) for r in repos for f in r.claude_files()).most_common()),
    }


def analyze_imports(repos: list[Repo]) -> dict:
    """First-hop ``@`` candidates of the regular project CLAUDE.md files."""
    outcomes, users, kinds = Counter(), defaultdict(set), Counter()
    rule, rejected, missing = Counter(), Counter(), Counter()
    for repo in repos:
        for f in repo.project_files():
            if f.is_symlink:
                continue
            for _, raw, resolved, exists, ttype in repo.imports.get(f.path, ()):
                outcome = import_outcome(raw, exists, ttype)
                outcomes[outcome] += 1
                users[outcome].add(repo.name)
                rule[f"{'path_like' if looks_like_path(raw) else 'not_path_like'}"
                     f"/{'exists' if exists else 'absent'}"] += 1
                if outcome == "file":
                    kind = ("AGENTS.md" if is_agents_md(resolved) else
                            "other Markdown" if resolved.casefold().endswith((".md", ".mdc")) else "other file")
                    kinds[kind] += 1
                    users["file: " + kind].add(repo.name)
                elif outcome == "not_an_import":
                    rejected[raw] += 1
                elif outcome == "missing_file":
                    missing[raw] += 1
    total, candidates = len(repos), sum(outcomes.values())
    return {
        "candidates": candidates,
        "outcomes": {k: share(v, candidates) for k, v in outcomes.most_common()},
        "repos_with_any_candidate": share(len(set().union(*users.values())), total),
        "repos_by_outcome": {k: share(len(v), total) for k, v in sorted(users.items())},
        "imported_kinds": dict(kinds.most_common()),
        "lexical_rule_vs_tree": dict(sorted(rule.items())),
        "examples_not_an_import": rejected.most_common(25), "examples_missing": missing.most_common(25),
    }


def analyze_interop(repos: list[Repo], store: Store) -> tuple[dict, dict]:
    """Return the summary and {repository: relation of the root pair}."""
    total = len(repos)
    with_agents, root_pairs, any_pairs, roles = 0, {}, Counter(), Counter()
    jaccard, contained, classes = [], [], Counter()
    for repo in repos:
        agents = {posixpath.dirname(f.path): f.path for f in repo.files.values()
                  if is_agents_md(f.path) and not is_non_project_path(f.path)}
        with_agents += bool(agents)
        present = set().union(*(f.roles for f in repo.files.values()))
        roles.update(role for role in OTHER_AGENT_ROLES if role in present)
        roles["any_besides_agents_md"] += any(role in present for role in OTHER_AGENT_ROLES)
        done = set()
        # CLAUDE.md goes before .claude/CLAUDE.md of the same directory.
        for f in sorted(repo.project_files(), key=lambda x: (scope_dir(x.path) != posixpath.dirname(x.path), x.path)):
            directory = scope_dir(f.path)
            if directory in done or directory not in agents:
                continue
            done.add(directory)
            relation = agents_relation(repo, store, f.path, agents[directory])
            any_pairs[relation] += 1
            if directory:
                continue
            root_pairs[repo.name] = relation
            if relation == "unconnected":
                j, c = line_overlap(store.content(repo, f.path), store.content(repo, agents[directory]))
                jaccard.append(round(j, 3))
                contained.append(round(c, 3))
                classes["mostly_duplicated (>=50% of lines)" if c >= .5 else
                        "partly_duplicated (10-50%)" if c >= .1 else "different (<10%)"] += 1
    root_counts = Counter(root_pairs.values())
    pairs = sum(any_pairs.values())
    return {
        "repos_with_agents_md": share(with_agents, total),
        "repos_with_root_pair": share(len(root_pairs), total),
        "root_pair_relation": {k: share(v, len(root_pairs)) for k, v in root_counts.most_common()},
        "all_directory_pair_relation": {k: share(v, pairs) for k, v in any_pairs.most_common()},
        "unconnected_root_pairs": {"overlap": {k: share(v, len(jaccard)) for k, v in classes.most_common()},
                                   "line_jaccard": distribution(jaccard),
                                   "line_containment": distribution(contained)},
        "other_agents": {k: share(v, total) for k, v in roles.most_common()},
    }, root_pairs


def analyze_copies(july: list[Repo], head: dict[str, Repo], store: Store) -> tuple[dict, dict]:
    """Root CLAUDE.md and AGENTS.md kept as two regular files with shared text.

    Pairs joined by a symlink or an import have a single source and are left out.
    """
    def root_pair(repo: Repo) -> Optional[str]:
        files = [repo.files.get(p) for p in ("CLAUDE.md", "AGENTS.md")]
        if None in files:
            return None
        if any(f.is_symlink for f in files) or agents_relation(repo, store, "CLAUDE.md", "AGENTS.md") in (
                "symlink", "import"):
            return "single_source"
        return copy_state(store.content(repo, "CLAUDE.md"), store.content(repo, "AGENTS.md"))

    states = {r.name: s for r in july if (s := root_pair(r))}
    counts = Counter(states.values())
    later: dict[str, Counter] = {"equivalent": Counter(), "diverged": Counter()}
    edits: dict[str, Counter] = {"equivalent": Counter(), "diverged": Counter()}
    for repo in july:
        state, new = states.get(repo.name), head.get(repo.name)
        if state not in later or new is None or new.meta["status"] != "ok" or new.meta["tree_truncated"]:
            continue
        if new.meta["commit_sha"] == repo.meta["commit_sha"]:
            continue
        later[state][root_pair(new) or "a_file_was_removed"] += 1
        pair = [(repo.files[p].sha, new.files[p].sha) for p in ("CLAUDE.md", "AGENTS.md") if p in new.files]
        if len(pair) == 2 and not any(new.files[p].is_symlink for p in ("CLAUDE.md", "AGENTS.md")):
            changed = [a != b for a, b in pair]
            edits[state][{0: "neither", 2: "both"}.get(sum(changed)) or
                         ("only_claude_md" if changed[0] else "only_agents_md")] += 1
    total = len(states)
    copies = counts["equivalent"] + counts["diverged"]
    return {
        "root_pairs": {k: share(v, total) for k, v in counts.most_common()},
        "diverged_among_copies": share(counts["diverged"], copies),
        "state_at_head_with_new_commits": {
            s: {k: share(v, sum(c.values())) for k, v in c.most_common()} for s, c in later.items()},
        "files_edited_since_july": {
            s: {k: share(v, sum(c.values())) for k, v in c.most_common()} for s, c in edits.items()},
    }, states


def analyze_effective(repos: list[Repo], store: Store) -> tuple[dict, dict]:
    measures = {}
    for repo in repos:
        result = effective_words(repo, store)
        if result is not None:
            measures[repo.name] = result
    values = list(measures.values())
    n = len(values)
    grown = [v for v in values if v["launch"] > v["root"]]
    return {
        "repos_measured": n, "repos_without_readable_root_file": len(repos) - n,
        "words": {k: distribution(v[k] for v in values)
                  for k in ("root", "with_imports", "launch", "longest_chain")},
        "repos_where_launch_set_exceeds_root_file": share(len(grown), n),
        "launch_to_root_ratio_when_larger": distribution(
            round(v["launch"] / v["root"], 2) for v in grown if v["root"]),
        "repos_with_unscoped_rules": share(sum(v["unscoped_rules"] > 0 for v in values), n),
        "repos_with_imported_files": share(sum(v["imported_files"] > 0 for v in values), n),
        "repos_with_unreadable_parts": share(sum(v["unreadable_parts"] > 0 for v in values), n),
    }, measures


def claude_dir_kinds(repo: Repo, store: Store) -> Counter:
    """Items in the root ``.claude/`` directory, by kind."""
    kinds = Counter()
    for path in repo.files:
        if not path.startswith(".claude/"):
            continue
        parts = path.split("/")
        name = parts[-1].casefold()
        if parts[1] in ("commands", "agents", "rules") and len(parts) > 2 and name.endswith(".md"):
            kinds[parts[1]] += 1
        elif parts[1] == "skills" and name == "skill.md":
            kinds["skills"] += 1
        elif path in (".claude/settings.json", ".claude/settings.local.json"):
            kinds[parts[1]] += 1
            try:
                settings = json.loads(store.content(repo, path) or "{}")
            except ValueError:
                settings = {}
            if isinstance(settings, dict):
                kinds["hooks"] += bool(settings.get("hooks"))
                kinds["permission_rules"] += bool(settings.get("permissions"))
    return +kinds


def analyze_claude_dir(repos: list[Repo], store: Store) -> dict:
    per_repo = [claude_dir_kinds(r, store) for r in repos]
    keys = sorted(set().union(*per_repo))
    return {"repos_with_any": share(sum(bool(k) for k in per_repo), len(repos)),
            "repos": {k: share(sum(c[k] > 0 for c in per_repo), len(repos)) for k in keys},
            "items_when_present": {k: distribution(c[k] for c in per_repo if c[k]) for k in keys
                                   if k in ("commands", "agents", "rules", "skills")}}


def analyze_changes(july: list[Repo], head: dict[str, Repo], store: Store) -> dict:
    """Changes between the snapshots in the repositories curated in July.

    All of them had a CLAUDE.md in July, so this measures retention and change,
    not adoption among repositories in general.
    """
    pairs = [(r, head[r.name]) for r in july if r.name in head and head[r.name].meta["status"] == "ok"
             and not head[r.name].meta["tree_truncated"]]
    active = [(a, b) for a, b in pairs if a.meta["commit_sha"] != b.meta["commit_sha"]]
    n = len(active)

    def has_agents(repo: Repo) -> bool:
        return any(is_agents_md(p) and not is_non_project_path(p) for p in repo.files)

    transitions, counters, deltas, ratios = Counter(), Counter(), [], []
    regular = modified = 0
    for a, b in active:
        removed = not b.project_files()
        before, after = has_agents(a), has_agents(b)
        counters["all_claude_md_removed"] += removed
        counters["removed_but_agents_md_present"] += removed and after
        counters["agents_md_july"] += before
        counters["agents_md_head"] += after
        counters["agents_md_added"] += after and not before
        counters["agents_md_removed"] += before and not after
        counters["several_files_july"] += len(a.project_files()) > 1
        counters["several_files_head"] += len(b.project_files()) > 1
        states = root_state(a, store), root_state(b, store)
        transitions[" -> ".join(states)] += 1
        first, second = a.files.get("CLAUDE.md"), b.files.get("CLAUDE.md")
        if first and second and not first.is_symlink and not second.is_symlink:
            regular += 1
            modified += first.sha != second.sha
            if first.sha != second.sha and states == ("own_content", "own_content"):
                old, new = words(store.content(a, "CLAUDE.md")), words(store.content(b, "CLAUDE.md"))
                deltas.append(new - old)
                if old:
                    ratios.append(round(new / old, 3))
    return {
        "repos_in_both": len(pairs), "repos_with_new_commits": share(n, len(pairs)),
        "among_repos_with_new_commits": {k: share(int(v), n) for k, v in counters.items()},
        "root_file_modified": share(modified, regular),
        "modified_root_files": {"grew": share(sum(d > 0 for d in deltas), len(deltas)),
                                "word_change": distribution(deltas), "size_ratio": distribution(ratios)},
        "root_state_transitions": {k: share(v, n) for k, v in transitions.most_common()},
    }


def analyze_references(july: list[Repo], head: dict[str, Repo], store: Store) -> dict:
    """(1) Broken references: in each snapshot, and what became of July's references.

    References are first-hop ``@`` imports, Markdown links, and path mentions of
    Markdown files in regular project CLAUDE.md files.  Links and imports are
    reported apart from mentions, which are less precise.
    """
    def snapshot_counts(repos: list[Repo], snapshot: str) -> dict:
        refs, broken, with_refs, with_broken = Counter(), Counter(), Counter(), Counter()
        for repo in repos:
            seen = Counter()
            bad = Counter()
            for path in regular_project_paths(repo):
                for (kind, _), status in checked_references(repo, store, snapshot, path).items():
                    group = reference_group(kind)
                    refs[group] += 1
                    seen[group] += 1
                    broken[group] += status == "broken"
                    bad[group] += status == "broken"
            for group in seen:
                with_refs[group] += 1
                with_broken[group] += bad[group] > 0
        groups = ("links_and_imports", "mentions")
        return {g: {"broken_references": share(broken[g], refs[g]),
                    "repos_with_a_broken_reference": share(with_broken[g], with_refs[g])} for g in groups}

    pairs = active_pairs(july, head)
    fate = {g: {"ok": Counter(), "broken": Counter()} for g in ("links_and_imports", "mentions")}
    newly_broken_edited = Counter()
    repos_newly_broken, repos_checked = Counter(), Counter()
    examples = Counter()
    for a, b in pairs:
        hit, checked = set(), set()
        for path in regular_project_paths(a):
            before = checked_references(a, store, "july", path)
            if not before:
                continue
            new = b.files.get(path)
            if new is None or new.is_symlink or not is_project_file(path):
                after, outcome_missing = {}, "source_removed"
            elif new.status not in READABLE:
                continue
            else:
                after, outcome_missing = checked_references(b, store, "head", path), "reference_dropped"
            edited = new is not None and new.sha != a.files[path].sha
            for key, status in before.items():
                group = reference_group(key[0])
                checked.add(group)
                later = after.get(key)
                if later is None:
                    outcome = outcome_missing
                elif status == "ok":
                    outcome = "still_ok" if later == "ok" else "now_broken"
                else:
                    outcome = "fixed" if later == "ok" else "still_broken"
                fate[group][status][outcome] += 1
                if outcome == "now_broken":
                    hit.add(group)
                    newly_broken_edited[f"{group}: source {'edited' if edited else 'unchanged'}"] += 1
                    examples[key[1]] += 1
        for group in checked:
            repos_checked[group] += 1
            repos_newly_broken[group] += group in hit
    return {
        "july": snapshot_counts(july, "july"),
        "head": snapshot_counts([head[r.name] for r in july if r.name in head and head[r.name].meta["status"] == "ok"
                                 and not head[r.name].meta["tree_truncated"]], "head"),
        "fate_of_july_references_in_repos_with_new_commits": {
            g: {s: {k: share(v, sum(c.values())) for k, v in c.most_common()} for s, c in by.items()}
            for g, by in fate.items()},
        "repos_with_a_newly_broken_reference": {g: share(repos_newly_broken[g], repos_checked[g])
                                                for g in repos_checked},
        "newly_broken_by_source_edit": dict(newly_broken_edited.most_common()),
        "examples_newly_broken": examples.most_common(25),
    }


def analyze_size_threshold(july: list[Repo], head: dict[str, Repo], store: Store) -> dict:
    """(2) Files crossing the 200-line guideline between the snapshots."""
    def lines(repo: Repo, path: str) -> Optional[int]:
        content = store.content(repo, path)
        return None if content is None else len(content.splitlines())

    groups = {"all_files": [], "root_files": [], "edited_files": []}
    new_files = []
    for a, b in active_pairs(july, head):
        old_paths = set(regular_project_paths(a))
        for path in old_paths:
            if path not in b.files or b.files[path].is_symlink or not is_project_file(path):
                continue
            content = store.content(a, path)
            if content is None or store.content_class(a.files[path].sha, content) in ("pointer_shim",
                                                                                       "empty_placeholder"):
                continue
            later = store.content(b, path)
            if later is None:
                continue
            item = (len(content.splitlines()), len(later.splitlines()),
                    store.content_class(b.files[path].sha, later) in ("pointer_shim", "empty_placeholder"))
            groups["all_files"].append(item)
            if not scope_dir(path):
                groups["root_files"].append(item)
            if a.files[path].sha != b.files[path].sha:
                groups["edited_files"].append(item)
        for path in regular_project_paths(b):
            if path not in a.files and (n := lines(b, path)) is not None:
                new_files.append(n)
    limit = SIZE_GUIDELINE_LINES

    def summary(items):
        under = [(x, y) for x, y, _ in items if x < limit]
        over = [(y, pointer) for x, y, pointer in items if x >= limit]
        return {"files": len(items),
                "over_limit_july": share(len(over), len(items)),
                "over_limit_head": share(sum(y >= limit for _, y, _ in items), len(items)),
                "crossed_upwards": share(sum(y >= limit for _, y in under), len(under)),
                "returned_below": share(sum(y < limit for y, _ in over), len(over)),
                "returned_below_as_pointer_or_empty": share(sum(y < limit and p for y, p in over), len(over))}

    return {**{k: summary(v) for k, v in groups.items()},
            "files_new_at_head": {"files": len(new_files),
                                  "over_limit": share(sum(n >= limit for n in new_files), len(new_files))}}


def analyze_relocation(july: list[Repo], head: dict[str, Repo], store: Store) -> dict:
    """(3) Whether text that left a root CLAUDE.md reappears in other context files.

    Only the files that the collector downloads (context files and the files that
    CLAUDE.md links to or imports) are searched, so moves to other files are missed.
    """
    def claude_items(repo: Repo) -> int:
        kinds = claude_dir_kinds(repo, store)
        return sum(kinds[k] for k in ("rules", "skills", "agents", "commands"))

    def has_root_agents(repo: Repo) -> bool:
        return any("/" not in p and is_agents_md(p) for p in repo.files)

    def additions(a: Repo, b: Repo) -> dict[str, bool]:
        return {"root AGENTS.md added": has_root_agents(b) and not has_root_agents(a),
                ".claude/ rules, skills, agents or commands added": claude_items(b) > claude_items(a),
                "more nested CLAUDE.md files": len(b.project_files()) > len(a.project_files())}

    shrank, other = [], []
    outcomes, destinations, transitions = Counter(), Counter(), Counter()
    found_shares = []
    for a, b in active_pairs(july, head):
        if root_state(a, store) != "own_content":
            continue
        path = root_claude_path(a)
        old = store.content(a, path)
        state = root_state(b, store)
        if old is None or state == "unknown":
            continue
        new_path = root_claude_path(b)
        new = store.content(b, new_path) if state in ("own_content", "pointer", "empty") else ""
        grew = additions(a, b)
        smaller = state != "own_content" or words(new) <= SHRINK_RATIO * words(old)
        (shrank if smaller else other).append(grew)
        if not smaller:
            continue
        transitions[f"own_content -> {state}"] += 1
        removed = substantive_lines(old) - substantive_lines(new)
        if len(removed) < 5:
            outcomes["too_few_lines_to_trace"] += 1
            continue
        where = Counter()
        found: set[str] = set()
        for candidate in b.files:
            if candidate == new_path and state != "symlink":
                continue
            lines = substantive_lines(store.content(b, candidate)) & removed
            if lines - found:
                where[destination_kind(b.real_path(candidate))] += len(lines - found)
                found |= lines
        ratio = len(found) / len(removed)
        found_shares.append(round(ratio, 3))
        outcomes["moved (>=50% of removed lines found)" if ratio >= MOVED_SHARE else
                 "partly moved (10-50%)" if ratio >= .1 else "deleted (<10%)"] += 1
        if ratio >= MOVED_SHARE:
            destinations[where.most_common(1)[0][0]] += 1
    traced = sum(v for k, v in outcomes.items() if k != "too_few_lines_to_trace")
    moved = sum(destinations.values())
    return {
        "root_files_with_own_content_in_repos_with_new_commits": len(shrank) + len(other),
        "shrank": share(len(shrank), len(shrank) + len(other)),
        "shrank_into": {k: share(v, len(shrank)) for k, v in transitions.most_common()},
        "outcome": {k: share(v, traced if k != "too_few_lines_to_trace" else len(shrank))
                    for k, v in outcomes.most_common()},
        "share_of_removed_lines_found": distribution(found_shares),
        "main_destination_when_moved": {k: share(v, moved) for k, v in destinations.most_common()},
        "files_added": {group: {k: share(sum(x[k] for x in items), len(items)) for k in items[0]}
                        for group, items in (("when_root_shrank", shrank), ("otherwise", other)) if items},
    }


def analyze_relation_changes(july: list[Repo], head: dict[str, Repo], store: Store) -> dict:
    """(4) How the relation between the root CLAUDE.md and AGENTS.md changed."""
    groups, details = Counter(), Counter()
    for a, b in active_pairs(july, head):
        first, second = root_relation(a, store), root_relation(b, store)
        groups[(RELATION_GROUP[first], RELATION_GROUP[second])] += 1
        if first != second:
            details[f"{first} -> {second}"] += 1
    by_origin: dict[str, Counter] = defaultdict(Counter)
    for (first, second), n in groups.items():
        by_origin[first][second] += n
    order = ("read", "pointer", "ignored", "only_claude_md", "only_agents_md", "neither", "unknown")
    return {
        "repos": sum(groups.values()),
        "july_to_head": {f: {s: share(c[s], sum(c.values())) for s in order if c[s]}
                         for f in order if (c := by_origin.get(f))},
        "july_groups": {f: share(sum(by_origin[f].values()), sum(groups.values())) for f in order if f in by_origin},
        "head_groups": {s: share(sum(c[s] for c in by_origin.values()), sum(groups.values())) for s in order
                        if any(c[s] for c in by_origin.values())},
        "most_common_changes": dict(details.most_common(20)),
    }


def analyze_removals(july: list[Repo], head: dict[str, Repo], store: Store) -> dict:
    """(5) Repositories that removed every project CLAUDE.md, against those that kept one.

    Descriptive comparison of their state in July; no causal reading intended.
    """
    root_shas = Counter()
    for repo in july:
        path = root_claude_path(repo)
        if path and not repo.files[path].is_symlink:
            root_shas[repo.files[path].sha] += 1
    rows = []
    for a, b in active_pairs(july, head):
        path = root_claude_path(a)
        content = store.content(a, path) if path else None
        created, committed = a.meta.get("created_at"), a.meta.get("commit_date")
        age = None
        if created and committed:
            age = (datetime.fromisoformat(committed.replace("Z", "+00:00"))
                   - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
        stars = a.meta.get("stars_mined") or 0
        rows.append({
            "removed": not b.project_files(),
            "root_state": root_state(a, store),
            "agents_md_relation": RELATION_GROUP[root_relation(a, store)],
            "several_claude_md": len(a.project_files()) > 1,
            "claude_dir": bool(claude_dir_kinds(a, store)),
            "root_copied_in_other_repos": bool(path and not a.files[path].is_symlink
                                               and root_shas[a.files[path].sha] > 1),
            "stars": "10-49" if stars < 50 else "50-499" if stars < 500 else ">=500",
            "root_words": words(content) if content is not None else None,
            "age_days": age,
            "after": ("AGENTS.md kept or added" if any(is_agents_md(p) and not is_non_project_path(p) for p in b.files)
                      else ".claude/ kept" if any(p.startswith(".claude/") for p in b.files)
                      else "other agent files" if any(set(f.roles) & set(OTHER_AGENT_ROLES) for f in b.files.values())
                      else "no agent files"),
        })
    removed = [r for r in rows if r["removed"]]
    kept = [r for r in rows if not r["removed"]]
    rates = {}
    for feature in ("root_state", "agents_md_relation", "several_claude_md", "claude_dir",
                    "root_copied_in_other_repos", "stars"):
        values = Counter(r[feature] for r in rows)
        rates[feature] = {str(v): share(sum(r["removed"] for r in rows if r[feature] == v), n)
                          for v, n in values.most_common()}
    return {
        "repos_with_new_commits": len(rows),
        "removed_all_claude_md": share(len(removed), len(rows)),
        "removal_rate_by_july_feature": rates,
        "root_words_july": {"removed": distribution(r["root_words"] for r in removed if r["root_words"] is not None),
                            "kept": distribution(r["root_words"] for r in kept if r["root_words"] is not None)},
        "age_days_at_july_commit": {"removed": distribution(r["age_days"] for r in removed if r["age_days"] is not None),
                                    "kept": distribution(r["age_days"] for r in kept if r["age_days"] is not None)},
        "after_removal": {k: share(v, len(removed)) for k, v in Counter(r["after"] for r in removed).most_common()},
    }


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def to_markdown(summary: dict) -> str:
    """Readable rendering of the summary (shares as ``n / of (pct%)``)."""
    out = []

    def scalar(v) -> Optional[str]:
        if isinstance(v, dict) and set(v) == {"n", "of", "pct"}:
            return f"{v['n']:,} / {v['of']:,} ({v['pct']}%)"
        if isinstance(v, dict) and "n" in v and ("p50" in v or len(v) == 1):
            return ", ".join(f"{k}={x:,}" for k, x in v.items())
        if isinstance(v, list) and not any(isinstance(x, dict) for x in v):
            return ", ".join(f"`{a}` ({b})" for a, b in v)
        return None if isinstance(v, (dict, list)) else str(v)

    def walk(key, v, depth):
        indent, label, text = "  " * depth, str(key).replace("_", " "), scalar(v)
        if text is not None:
            out.append(f"{indent}- {label}: {text}")
            return
        out.append(f"{indent}- {label}:")
        if isinstance(v, list):
            for item in v:
                rest = ", ".join(f"{k.replace('_', ' ')} {x:,}" for k, x in item.items() if k != "step")
                out.append(f"{indent}  - {item['step']}: {rest}")
        else:
            for k, x in v.items():
                walk(k, x, depth + 1)

    for key, section in summary.items():
        out.append(f"\n## {key.replace('_', ' ').capitalize()}\n")
        for k, v in section.items():
            walk(k, v, 0)
    return "\n".join(out) + "\n"


def run(db, limit: Optional[int] = None, log=lambda message: None, workers: int = 1) -> tuple[dict, list[dict]]:
    store = Store(db)
    try:
        return _run(store, limit, log, workers)
    finally:
        store.close()


def _run(store: Store, limit: Optional[int], log, workers: int) -> tuple[dict, list[dict]]:
    def timed(label, function, *args):
        begin = time.monotonic()
        result = function(*args)
        log(f"{label}: {time.monotonic() - begin:.1f} s")
        return result

    names = store.names(limit)
    july = timed("load july", store.load, "july", names)
    head = timed("load head", store.load, "head", names)
    curated = [r for r in july.values() if r.curated()]
    capped = {r.name for r in curated if any(f.status == "limit" and is_project_file(f.path)
                                             for f in r.files.values())}
    timed("classify", store.classify_all,
          [f.sha for group in (july, head) for r in group.values() for f in r.files.values()
           if (is_loadable(f.path) or f.path == "AGENTS.md") and not f.is_symlink and f.status in READABLE], workers)
    summary: dict = {"coverage": {
        "analysis_version": ANALYSIS_VERSION, "repositories_collected": share(len(names), EXPECTED_REPOS),
        "interim": len(names) < EXPECTED_REPOS, "curated_repositories": len(curated),
        "curated_repos_with_files_over_the_download_cap": len(capped)}}
    summary["funnel"], summary["sizes"] = timed("funnel", analyze_funnel, july, store)
    summary["multi_file"] = timed("multi_file", analyze_multi_file, curated)
    summary["imports"] = timed("imports", analyze_imports, curated)
    summary["interop"], relations = timed("interop", analyze_interop, curated, store)
    summary["copies"], copy_states = timed("copies", analyze_copies, curated, head, store)
    summary["effective"], measures = timed("effective", analyze_effective, curated, store)
    summary["claude_dir"] = timed("claude_dir", analyze_claude_dir, curated, store)
    summary["changes"] = timed("changes", analyze_changes, curated, head, store)
    summary["references"] = timed("references", analyze_references, curated, head, store)
    summary["size_threshold"] = timed("size_threshold", analyze_size_threshold, curated, head, store)
    summary["relocation"] = timed("relocation", analyze_relocation, curated, head, store)
    summary["relation_changes"] = timed("relation_changes", analyze_relation_changes, curated, head, store)
    summary["removals"] = timed("removals", analyze_removals, curated, head, store)

    table = []
    for repo in curated:
        m, size = repo.meta, measures.get(repo.name, {})
        table.append({
            "full_name": repo.name, "stars": m["stars_mined"], "commit_sha": m["commit_sha"],
            "corpus_files": len(repo.corpus), "corpus_matched": sum(s == "matched" for s in repo.corpus.values()),
            "claude_md_tree": len(repo.claude_files()), "claude_md_project": len(repo.project_files()),
            "claude_md_symlinks": sum(f.is_symlink for f in repo.project_files()),
            "agents_root_relation": relations.get(repo.name, ""),
            "root_copy_state": copy_states.get(repo.name, ""),
            "over_download_cap": int(repo.name in capped),
            **{f"words_{k}": size.get(k, "") for k in ("root", "with_imports", "launch", "longest_chain")}})
    return summary, table


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", default=str(ROOT / "data" / "repo_context.db"))
    parser.add_argument("--out-dir", default=str(ROOT / "results" / "repo_context"))
    parser.add_argument("--limit", type=int, help="only the first N collected repositories")
    parser.add_argument("--workers", type=int, default=4, help="processes for content classification")
    args = parser.parse_args(argv)
    summary, table = run(args.db, args.limit, lambda m: print(m, file=sys.stderr, flush=True), args.workers)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "summary.md").write_text("# Curated subset analysis\n" + to_markdown(summary), encoding="utf-8")
    if table:
        with open(out / "repositories.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(table[0]))
            writer.writeheader()
            writer.writerows(table)
    print(f"Written to {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
