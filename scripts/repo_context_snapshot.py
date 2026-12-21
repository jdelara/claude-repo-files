"""Collect the repository context around mined CLAUDE.md files.

For each selected repository in ``mined.db`` this script reconstructs the
repository state at the time the CLAUDE.md files were mined (July 2026) and
records what surrounds them, without re-running GitHub code search:

1. Repository metadata (fork, archived, template, default branch, current
   stars, rename/deletion status).
2. The commit on the default branch at the latest ``fetched_at`` of the
   repository's mined files (``commits?until=``).  Its recursive tree is
   checked against the stored CLAUDE.md blob SHAs: a match proves that the
   snapshot contains exactly the analysed content.  If not every file
   matches, the commit at the earliest ``fetched_at`` is tried as well and the
   better-matching commit is kept.
3. The recursive tree at that commit (blobs, symlinks and submodules).
4. The content of context files in that tree:

   * every ``CLAUDE.md`` / ``CLAUDE.local.md`` (also those missing from the
     corpus, i.e. the files GitHub code search did not return);
   * text files under ``.claude/`` (settings, commands, agents, skills);
   * ``AGENTS.md`` and other agents' instruction files;
   * ``@path`` import targets of CLAUDE.md files, followed recursively up to
     Claude Code's documented four hops;
   * local Markdown link targets of CLAUDE.md files;
   * symbolic links among the above, together with their targets.

Two snapshots can be taken per repository: ``july`` (the commit at mining
time, verified against the stored blob SHAs) and ``head`` (the current default
branch), so that the curated subset can also be compared over time.

Results go to a separate SQLite database (default ``repo_context.db``) so the
1.2 GB mining database is only ever opened read-only.  File contents are
stored once per git blob SHA (table ``blobs``); unchanged files are not
downloaded twice.

Long runs
---------
* Each repository snapshot is written in one transaction: an interrupted run
  never leaves a half-written repository.
* Stop cleanly with Ctrl+C (once) or by creating ``<out>.stop`` (e.g.
  ``repo_context.stop``); the current repository is finished first.
* Resume by running the same command again: recorded repositories are
  skipped.  ``--retry-errors`` re-processes those that failed.
* The API quota is watched and the run pauses until it resets; network
  outages (e.g. the computer sleeping) are waited out for ~45 minutes before
  the run stops; GitHub 5xx answers are retried.
* Progress and errors are logged to ``<out>.log``.  ``--report`` can be run
  while a collection is in progress.

Usage::

    python scripts/repo_context_snapshot.py                    # all >=10-star repos, both snapshots
    python scripts/repo_context_snapshot.py --limit 50         # pilot: first 50 of the shuffled list
    python scripts/repo_context_snapshot.py --report
"""
from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import json
import logging
import os
import posixpath
import random
import signal
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from miner.claude_imports import (  # noqa: E402
    MAX_DOCUMENTED_IMPORT_HOPS,
    extract_claude_import_occurrences,
    resolve_import_target,
)
from miner.markdown_references import (  # noqa: E402
    extract_local_markdown_reference_occurrences,
)

log = logging.getLogger("repo_context")

API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"
SNAPSHOT_VERSION = "repo_context_v2"

SYMLINK_MODE = "120000"
SUBMODULE_MODE = "160000"
MAX_FILE_BYTES = 1_000_000
MAX_FILES_PER_REPO = 400
TEXT_EXTENSIONS = (".md", ".mdc", ".markdown", ".txt", ".json", ".yaml", ".yml", ".toml")

# Role -> list of case-insensitive glob patterns on the full repository path.
# ``**/`` prefixes are expanded to also match at the repository root.
CONTEXT_PATTERNS: dict[str, tuple[str, ...]] = {
    "claude_md": ("**/claude.md", "**/claude.local.md"),
    "agents_md": ("**/agents.md", "**/agent.md"),
    "gemini_md": ("**/gemini.md",),
    "cursor": (".cursorrules", "**/.cursor/rules/**"),
    "windsurf": (".windsurfrules", "**/.windsurf/rules/**"),
    "cline": (".clinerules", ".clinerules/**"),
    "roo": (".roorules", "**/.roo/rules/**", "**/.roo/rules-*/**"),
    "kiro": ("**/.kiro/steering/**",),
    "copilot": (".github/copilot-instructions.md", ".github/instructions/**"),
    "continue": ("**/.continue/rules/**",),
    "aider": ("conventions.md", ".aider.conf.yml"),
    "replit": ("replit.md",),
    "mcp": (".mcp.json",),
}
CLAUDE_DIR_PATTERNS = ("**/.claude/**",)


# ---------------------------------------------------------------------------
# Pure helpers (unit tested)
# ---------------------------------------------------------------------------


def _expand(pattern: str) -> tuple[str, ...]:
    if pattern.startswith("**/"):
        return (pattern, pattern[3:])
    return (pattern,)


def _glob_match(path: str, patterns: Iterable[str]) -> bool:
    lowered = path.casefold()
    for pattern in patterns:
        for variant in _expand(pattern):
            if fnmatch.fnmatchcase(lowered, variant):
                return True
    return False


def is_text_path(path: str) -> bool:
    lowered = path.casefold()
    base = posixpath.basename(lowered)
    if base.startswith(".") and "." not in base[1:]:
        return True  # dotfiles such as .cursorrules
    return lowered.endswith(TEXT_EXTENSIONS)


def classify_context_path(path: str) -> list[str]:
    """Return the context roles that a repository path plays, if any."""
    roles = [role for role, patterns in CONTEXT_PATTERNS.items() if _glob_match(path, patterns)]
    if _glob_match(path, CLAUDE_DIR_PATTERNS) and is_text_path(path):
        roles.append("claude_dir")
    if roles and "claude_md" not in roles and not is_text_path(path) and "claude_dir" not in roles:
        # e.g. binary files under .cursor/rules
        return []
    return roles


PRIORITY_ROLES = ("claude_md", "agents_md")


def fetch_priority(path: str, path_roles: Iterable[str], corpus: Iterable[str]) -> tuple:
    """Order in which context files are fetched, so the per-repository cap never drops
    corpus files or CLAUDE.md/AGENTS.md: those first (shallowest first), then the rest."""
    primary = path in corpus or any(r in PRIORITY_ROLES for r in path_roles)
    return (0 if primary else 1, path.count("/"), path)


def resolve_markdown_link(source_path: str, target: str) -> Optional[str]:
    """Resolve a local Markdown link target to a repository path."""
    target = target.split("#", 1)[0].split("?", 1)[0].strip()
    if not target:
        return None
    if target.startswith("/"):
        resolved = posixpath.normpath(target.lstrip("/"))
    else:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_path), target))
    if resolved.startswith("../") or resolved == "..":
        return None
    return resolved


def resolve_symlink(link_path: str, link_target: str) -> Optional[str]:
    """Resolve a symlink target (relative to the link's directory)."""
    link_target = link_target.strip()
    if not link_target or link_target.startswith("/"):
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(link_path), link_target))
    if resolved.startswith("../") or resolved == "..":
        return None
    return resolved


def import_targets(source_path: str, content: str) -> list[tuple[str, str]]:
    """Return (raw_target, resolved repository path or '') for active imports."""
    out: list[tuple[str, str]] = []
    for occurrence in extract_claude_import_occurrences(content):
        if occurrence.decision != "import_candidate":
            continue
        resolution = resolve_import_target(source_path, occurrence.raw_target)
        resolved = ""
        if resolution.path_relation not in {
            "external_home", "external_absolute", "platform_dependent", "unsupported",
            "unsupported_pattern", "unsupported_variable", "unsupported_uri",
        } and resolution.resolved_target and not resolution.resolved_target.startswith("../"):
            resolved = resolution.resolved_target
        out.append((occurrence.raw_target, resolved))
    return out


def markdown_link_targets(source_path: str, content: str) -> list[tuple[str, str, str]]:
    """Return (syntax, raw_target, resolved path or '') for local .md references.

    ``direct_include`` occurrences (``@file.md``) are left to :func:`import_targets`.
    """
    out: list[tuple[str, str, str]] = []
    for reference in extract_local_markdown_reference_occurrences(content):
        if reference.syntax == "direct_include":
            continue
        resolved = resolve_markdown_link(source_path, reference.normalized_target) or ""
        out.append((reference.syntax, reference.raw_target, resolved))
    return out


def match_corpus(corpus: dict[str, str], tree: dict[str, dict]) -> dict[str, str]:
    """Compare stored blob SHAs with a tree: path -> matched/changed/missing."""
    result = {}
    for path, sha in corpus.items():
        entry = tree.get(path)
        if entry is None:
            result[path] = "missing"
        elif entry.get("sha") == sha:
            result[path] = "matched"
        else:
            result[path] = "changed"
    return result


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


# ---------------------------------------------------------------------------
# GitHub access
# ---------------------------------------------------------------------------


class NotFound(Exception):
    pass


class AuthError(Exception):
    """Invalid or expired token: abort the run instead of recording errors."""


class NetworkDown(Exception):
    """GitHub unreachable for a long time: abort the run (it can be resumed)."""


class GitHubAPIError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


def gh_cli_token() -> Optional[str]:
    import subprocess

    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() or None


def load_tokens() -> list[str]:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    tokens = [t.strip() for t in os.environ.get("GITHUB_TOKENS", "").split(",") if t.strip()]
    single = os.environ.get("GITHUB_TOKEN", "").strip()
    if single and single not in tokens:
        tokens.append(single)
    return tokens


# Waits between attempts when GitHub cannot be reached at all (network down,
# laptop asleep, DNS failure...).  Their sum (~45 min) is how long a run waits
# before giving up with NetworkDown; the run can then simply be restarted.
NETWORK_BACKOFF = (5, 10, 20, 40, 60, 120, 300, 300, 300, 300, 600, 600)
SERVER_ERROR_RETRIES = 4  # 5xx for one URL: retry, then treat as a repository error
RATE_LIMIT_RESERVE = 25   # pause when fewer core API calls than this remain


def _request(session: requests.Session, url: str, params: Optional[dict], stop_check=None) -> requests.Response:
    """GET with patient handling of network outages, 5xx and 429.

    Returns the response for any status that the caller must interpret
    (200, 401, 403, 404, 409, 410, 451, other 4xx).
    """
    network_attempt = 0
    server_attempt = 0
    while True:
        try:
            resp = session.get(url, params=params, timeout=(20, 120))
        except requests.RequestException as exc:
            if network_attempt >= len(NETWORK_BACKOFF):
                raise NetworkDown(f"GitHub unreachable: {exc}") from exc
            wait = NETWORK_BACKOFF[network_attempt]
            network_attempt += 1
            log.warning("Network error (%s); retry %d in %ss", type(exc).__name__, network_attempt, wait)
            _sleep(wait, stop_check)
            continue
        if resp.status_code >= 500:
            server_attempt += 1
            if server_attempt > SERVER_ERROR_RETRIES:
                return resp
            wait = 5 * 2 ** server_attempt
            log.warning("HTTP %s for %s; retry in %ss", resp.status_code, url, wait)
            _sleep(wait, stop_check)
            continue
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", 60)) + 1
            log.warning("HTTP 429; sleeping %.0fs", wait)
            _sleep(wait, stop_check)
            continue
        return resp


def _sleep(seconds: float, stop_check=None):
    """Sleep in short steps so that a stop request is noticed."""
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return
        if stop_check is not None and stop_check():
            raise StopRequested()
        time.sleep(min(left, 2))


class StopRequested(Exception):
    pass


class Client:
    """REST API client (main thread only) with rate-limit pacing."""

    def __init__(self, tokens: list[str], stop_check=None):
        self.tokens = tokens or [""]
        self.index = 0
        self.stop_check = stop_check
        self.session = requests.Session()
        self.session.headers.update(
            {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
             "User-Agent": "repo-context-snapshot"}
        )
        self.calls = {"api": 0, "raw": 0}
        self.remaining: Optional[int] = None
        self.reset_at: Optional[float] = None
        self._apply_token()

    def _apply_token(self):
        token = self.tokens[self.index]
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        else:
            self.session.headers.pop("Authorization", None)

    def _rotate(self) -> bool:
        if len(self.tokens) < 2:
            return False
        self.index = (self.index + 1) % len(self.tokens)
        self._apply_token()
        return True

    def _pace(self):
        if self.remaining is None or self.remaining > RATE_LIMIT_RESERVE:
            return
        if self._rotate():
            self.remaining = None
            return
        wait = max((self.reset_at or time.time() + 60) - time.time(), 0) + 5
        resume = datetime.fromtimestamp(time.time() + wait).strftime("%H:%M")
        log.info("API quota nearly used (%s left); pausing %.0f min until %s",
                 self.remaining, wait / 60, resume)
        _sleep(wait, self.stop_check)
        self.remaining = None

    def get(self, url: str, params: Optional[dict] = None):
        for _ in range(8):
            self._pace()
            resp = _request(self.session, url, params, self.stop_check)
            self.calls["api"] += 1
            if "X-RateLimit-Remaining" in resp.headers:
                self.remaining = int(resp.headers["X-RateLimit-Remaining"])
                self.reset_at = float(resp.headers.get("X-RateLimit-Reset", time.time() + 3600))
            if resp.status_code == 200:
                return resp
            if resp.status_code == 401:
                raise AuthError("GitHub rejected the token (HTTP 401 Bad credentials); "
                                "renew GITHUB_TOKEN(S) in .env or use --gh-auth")
            if resp.status_code in (404, 410, 451):
                raise NotFound(f"{resp.status_code} {url}")
            if resp.status_code == 403:
                text = resp.text.lower()
                if resp.headers.get("X-RateLimit-Remaining") == "0":
                    continue  # _pace() waits for the reset
                if "secondary rate limit" in text or resp.headers.get("Retry-After"):
                    wait = float(resp.headers.get("Retry-After", 120)) + 1
                    log.warning("Secondary rate limit; sleeping %.0fs", wait)
                    _sleep(wait, self.stop_check)
                    continue
                if "access blocked" in text or "repository access blocked" in text:
                    raise NotFound(f"403 blocked {url}")
            if resp.status_code == 409:
                raise GitHubAPIError(409, "empty repository")
            raise GitHubAPIError(resp.status_code, resp.text[:200])
        raise GitHubAPIError(-1, f"giving up on {url}")

    def repo(self, full_name: str) -> dict:
        return self.get(f"{API_ROOT}/repos/{full_name}").json()

    def commit_at(self, full_name: str, branch: str, until: Optional[str]) -> Optional[dict]:
        params = {"sha": branch, "per_page": 1}
        if until:
            params["until"] = until
        data = self.get(f"{API_ROOT}/repos/{full_name}/commits", params=params).json()
        return data[0] if data else None

    def tree(self, full_name: str, sha: str) -> dict:
        return self.get(f"{API_ROOT}/repos/{full_name}/git/trees/{sha}", params={"recursive": 1}).json()

    def blob(self, full_name: str, sha: str) -> bytes:
        data = self.get(f"{API_ROOT}/repos/{full_name}/git/blobs/{sha}").json()
        return base64.b64decode(data.get("content", ""))


class Downloader:
    """Parallel raw.githubusercontent.com downloads (no API quota)."""

    def __init__(self, workers: int = 8, stop_check=None):
        self.workers = workers
        self.stop_check = stop_check
        self.local = threading.local()
        self.pool = ThreadPoolExecutor(max_workers=workers)
        self.count = 0

    def _session(self) -> requests.Session:
        session = getattr(self.local, "session", None)
        if session is None:
            session = self.local.session = requests.Session()
            session.headers["User-Agent"] = "repo-context-snapshot"
        return session

    def _one(self, full_name: str, commit: str, path: str) -> tuple[str, Optional[bytes]]:
        url = f"{RAW_ROOT}/{full_name}/{commit}/{quote(path)}"
        resp = _request(self._session(), url, None, self.stop_check)
        if resp.status_code == 200:
            return "ok", resp.content
        if resp.status_code in (404, 410, 451):
            return "not_found", None
        return f"error: HTTP {resp.status_code}", None

    def fetch_many(self, full_name: str, commit: str, paths: list[str]) -> dict[str, tuple[str, Optional[bytes]]]:
        futures = {p: self.pool.submit(self._one, full_name, commit, p) for p in paths}
        out = {}
        for path, future in futures.items():
            out[path] = future.result()  # re-raises NetworkDown / StopRequested
        self.count += len(paths)
        return out

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot_repos (
    snapshot           TEXT NOT NULL,      -- july (state when mined) / head (current)
    full_name          TEXT NOT NULL,      -- name as stored in mined.db
    status             TEXT NOT NULL,      -- ok / not_found / empty / no_commit / error
    api_full_name      TEXT,               -- current name (differs if renamed)
    is_fork            INTEGER,
    is_archived        INTEGER,
    is_template        INTEGER,
    default_branch     TEXT,
    stars_mined        INTEGER,
    stars_now          INTEGER,
    created_at         TEXT,
    pushed_at          TEXT,
    mined_from         TEXT,               -- earliest fetched_at of the repo's mined files
    mined_until        TEXT,               -- latest fetched_at
    commit_sha         TEXT,
    commit_date        TEXT,
    commit_strategy    TEXT,               -- until_latest / until_earliest / head
    tree_truncated     INTEGER,
    tree_entries       INTEGER,
    corpus_files       INTEGER,
    corpus_matched     INTEGER,
    corpus_changed     INTEGER,
    corpus_missing     INTEGER,
    claude_md_in_tree  INTEGER,
    context_files      INTEGER,
    skipped_files      INTEGER,
    error              TEXT,
    api_calls          INTEGER,
    downloads          INTEGER,
    seconds            REAL,
    snapshot_version   TEXT,
    processed_at       TEXT,
    PRIMARY KEY (snapshot, full_name)
);

CREATE TABLE IF NOT EXISTS snapshot_tree (
    snapshot   TEXT NOT NULL,
    full_name  TEXT NOT NULL,
    path       TEXT NOT NULL,
    mode       TEXT,
    type       TEXT,
    sha        TEXT,
    size       INTEGER,
    PRIMARY KEY (snapshot, full_name, path)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS snapshot_corpus_match (
    snapshot    TEXT NOT NULL,
    full_name   TEXT NOT NULL,
    path        TEXT NOT NULL,
    stored_sha  TEXT,
    tree_sha    TEXT,
    status      TEXT,                     -- matched / changed / missing
    PRIMARY KEY (snapshot, full_name, path)
);

CREATE TABLE IF NOT EXISTS context_files (
    snapshot       TEXT NOT NULL,
    full_name      TEXT NOT NULL,
    path           TEXT NOT NULL,
    roles          TEXT NOT NULL,          -- comma-separated, see CONTEXT_PATTERNS
    mode           TEXT,
    sha            TEXT,                   -- git blob sha -> blobs.sha
    size           INTEGER,
    in_corpus      INTEGER,                -- path already in mined.db files
    fetch_status   TEXT,                   -- ok / sha_mismatch / too_large / binary / not_found / limit / submodule / error
    symlink_target TEXT,
    PRIMARY KEY (snapshot, full_name, path)
);

-- File contents, stored once per git blob sha (shared by both snapshots and
-- by identical files across repositories).
CREATE TABLE IF NOT EXISTS blobs (
    sha            TEXT PRIMARY KEY,
    status         TEXT NOT NULL,          -- ok / binary
    content        TEXT,
    content_hash   TEXT,                   -- sha256 of the UTF-8 text
    size           INTEGER
);

CREATE TABLE IF NOT EXISTS context_references (
    snapshot       TEXT NOT NULL,
    full_name      TEXT NOT NULL,
    source_path    TEXT NOT NULL,
    kind           TEXT NOT NULL,          -- import / symlink / md_markdown_link / md_path_mention / ...
    hop            INTEGER,
    raw_target     TEXT,
    resolved_path  TEXT,
    target_exists  INTEGER,
    target_type    TEXT                    -- blob / symlink / tree / missing / external
);
CREATE INDEX IF NOT EXISTS idx_refs_repo ON context_references(snapshot, full_name);

-- Convenience view: context files with their content.
CREATE VIEW IF NOT EXISTS context_files_content AS
    SELECT f.*, b.content, b.content_hash
    FROM context_files f LEFT JOIN blobs b ON b.sha = f.sha AND f.fetch_status IN ('ok', 'sha_mismatch');
"""

TABLES = ("snapshot_repos", "snapshot_tree", "snapshot_corpus_match", "context_files", "context_references")
SNAPSHOTS = ("july", "head")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def open_out(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=60)
    conn.execute("PRAGMA journal_mode=WAL")       # lets --report read during a run
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def delete_repo(conn: sqlite3.Connection, snapshot: str, full_name: str):
    for table in TABLES:
        conn.execute(f"DELETE FROM {table} WHERE snapshot = ? AND full_name = ?", (snapshot, full_name))


# ---------------------------------------------------------------------------
# Repository processing
# ---------------------------------------------------------------------------


@dataclass
class RepoInput:
    full_name: str
    stars: int
    corpus: dict[str, str]  # path -> stored blob sha
    mined_from: str
    mined_until: str


def select_repos(src: sqlite3.Connection, min_stars: int, limit: Optional[int],
                 seed: Optional[int], repos: Optional[list[str]]) -> list[RepoInput]:
    rows = src.execute(
        """SELECT f.repo_full_name, COALESCE(r.stars, 0), f.path, f.sha, f.fetched_at
           FROM files f LEFT JOIN repos r ON r.full_name = f.repo_full_name
           WHERE f.tool_id = 'claude' AND COALESCE(r.stars, 0) >= ?""",
        (min_stars,),
    ).fetchall()
    grouped: dict[str, RepoInput] = {}
    for name, stars, path, sha, fetched in rows:
        item = grouped.get(name)
        if item is None:
            item = grouped[name] = RepoInput(name, stars, {}, fetched, fetched)
        item.corpus[path] = sha
        item.mined_from = min(item.mined_from, fetched)
        item.mined_until = max(item.mined_until, fetched)
    if repos:
        selected = [grouped[n] for n in repos if n in grouped]
        missing = set(repos) - set(grouped)
        if missing:
            log.warning("Not in corpus (or below --min-stars): %s", ", ".join(sorted(missing)))
    else:
        # A fixed shuffle: any prefix of the run is a random sample of the subset.
        selected = sorted(grouped.values(), key=lambda r: r.full_name)
        if seed is not None:
            random.Random(seed).shuffle(selected)
    return selected[:limit] if limit else selected


def _iso(ts: str) -> str:
    """Normalise a stored fetched_at to the second-precision ISO 8601 GitHub expects."""
    return datetime.fromisoformat(ts).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _decode(data: bytes) -> Optional[str]:
    if b"\0" in data[:8000]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _target_info(resolved: Optional[str], tree: dict, dirs: set) -> tuple[int, str]:
    if not resolved:
        return 0, "external"
    if resolved in tree:
        entry = tree[resolved]
        return 1, "symlink" if entry.get("mode") == SYMLINK_MODE else entry.get("type", "blob")
    if resolved in dirs:
        return 1, "tree"
    return 0, "missing"


def fetch_repo_meta(client: Client, repo: RepoInput) -> tuple[str, Optional[dict], Optional[str]]:
    """Return (status, metadata, error)."""
    try:
        return "ok", client.repo(repo.full_name), None
    except NotFound:
        return "not_found", None, None
    except GitHubAPIError as exc:
        return "error", None, str(exc)


def process_repo(client: Client, downloader, conn: sqlite3.Connection, repo: RepoInput,
                 snapshot: str, meta_status: str, meta: Optional[dict], meta_error: Optional[str] = None):
    """Collect one snapshot of one repository and write it (caller commits)."""
    started = time.monotonic()
    calls_before = client.calls["api"]
    downloads_before = getattr(downloader, "count", 0)
    record = {
        "snapshot": snapshot, "full_name": repo.full_name, "status": "error", "stars_mined": repo.stars,
        "mined_from": repo.mined_from, "mined_until": repo.mined_until,
        "corpus_files": len(repo.corpus), "snapshot_version": SNAPSHOT_VERSION,
    }

    def finish(**extra):
        record.update(extra)
        record["api_calls"] = client.calls["api"] - calls_before
        record["downloads"] = getattr(downloader, "count", 0) - downloads_before
        record["seconds"] = round(time.monotonic() - started, 2)
        record["processed_at"] = _now()
        cols = ", ".join(record)
        marks = ", ".join("?" for _ in record)
        conn.execute(f"INSERT OR REPLACE INTO snapshot_repos ({cols}) VALUES ({marks})",
                     list(record.values()))

    if meta is None:
        return finish(status=meta_status, error=meta_error)

    name = meta["full_name"]
    branch = meta.get("default_branch")
    record.update(
        api_full_name=name, is_fork=int(bool(meta.get("fork"))),
        is_archived=int(bool(meta.get("archived"))), is_template=int(bool(meta.get("is_template"))),
        default_branch=branch, stars_now=meta.get("stargazers_count"),
        created_at=meta.get("created_at"), pushed_at=meta.get("pushed_at"),
    )

    # --- choose the commit -------------------------------------------------------
    if snapshot == "head":
        candidates = [("head", None)]
    else:
        candidates = [("until_latest", _iso(repo.mined_until))]
        if _iso(repo.mined_from) != _iso(repo.mined_until):
            candidates.append(("until_earliest", _iso(repo.mined_from)))
    best = None
    try:
        for strategy, until in candidates:
            commit = client.commit_at(name, branch, until)
            if commit is None:
                continue
            if best is not None and commit["sha"] == best["commit"]["sha"]:
                continue
            tree_data = client.tree(name, commit["sha"])
            entries = tree_data.get("tree", [])
            tree = {e["path"]: e for e in entries if e.get("type") != "tree"}
            dirs = {e["path"] for e in entries if e.get("type") == "tree"}
            matches = match_corpus(repo.corpus, tree)
            score = sum(1 for v in matches.values() if v == "matched")
            option = {"strategy": strategy, "commit": commit, "tree": tree, "dirs": dirs,
                      "truncated": bool(tree_data.get("truncated")), "matches": matches, "score": score}
            if best is None or score > best["score"]:
                best = option
            if score == len(repo.corpus):
                break
    except GitHubAPIError as exc:
        return finish(status="empty" if exc.status == 409 else "error", error=str(exc))
    except NotFound as exc:
        return finish(status="error", error=str(exc))
    if best is None:
        return finish(status="no_commit")

    tree, dirs, commit = best["tree"], best["dirs"], best["commit"]
    commit_sha = commit["sha"]
    statuses = list(best["matches"].values())
    record.update(
        commit_sha=commit_sha,
        commit_date=commit.get("commit", {}).get("committer", {}).get("date"),
        commit_strategy=best["strategy"], tree_truncated=int(best["truncated"]),
        tree_entries=len(tree), corpus_matched=statuses.count("matched"),
        corpus_changed=statuses.count("changed"), corpus_missing=statuses.count("missing"),
    )

    # --- select and fetch context files ------------------------------------------
    roles: dict[str, set[str]] = {}
    for path in tree:
        for role in classify_context_path(path):
            roles.setdefault(path, set()).add(role)
    record["claude_md_in_tree"] = sum(1 for r in roles.values() if "claude_md" in r)

    files: dict[str, dict] = {}        # path -> {"status", "link"}
    texts: dict[str, Optional[str]] = {}  # path -> text used for reference scanning
    new_blobs: dict[str, tuple] = {}
    references: list[tuple] = []

    def known_blob(sha: str) -> Optional[tuple[str, Optional[str]]]:
        if sha in new_blobs:
            return new_blobs[sha][0], new_blobs[sha][1]
        row = conn.execute("SELECT status, content FROM blobs WHERE sha = ?", (sha,)).fetchone()
        return (row[0], row[1]) if row else None

    def fetch_batch(paths: Iterable[str]):
        pending = [p for p in dict.fromkeys(paths) if p not in files and p in tree]
        downloads, link_targets = [], []
        for path in pending:
            entry = tree[path]
            info = {"status": "ok", "link": None}
            files[path] = info
            texts[path] = None
            if len(files) > MAX_FILES_PER_REPO:
                info["status"] = "limit"
            elif entry.get("mode") == SUBMODULE_MODE:
                info["status"] = "submodule"
            elif entry.get("mode") == SYMLINK_MODE:
                try:
                    info["link"] = _decode(client.blob(name, entry["sha"]))
                except (NotFound, GitHubAPIError) as exc:
                    info["status"] = f"error: {exc}"
                if info["link"] is not None:
                    resolved = resolve_symlink(path, info["link"])
                    exists, ttype = _target_info(resolved, tree, dirs)
                    references.append((snapshot, repo.full_name, path, "symlink", 0, info["link"],
                                       resolved or "", exists, ttype))
                    if resolved and resolved in tree:
                        roles.setdefault(resolved, set()).add("symlink_target")
                        link_targets.append((path, resolved))
            elif (entry.get("size") or 0) > MAX_FILE_BYTES:
                info["status"] = "too_large"
            else:
                cached = known_blob(entry["sha"])
                if cached is not None:
                    info["status"] = "ok" if cached[0] == "ok" else cached[0]
                    texts[path] = cached[1]
                else:
                    downloads.append(path)
        if downloads:
            for path, (status, data) in downloader.fetch_many(name, commit_sha, downloads).items():
                info = files[path]
                if status != "ok":
                    info["status"] = status
                    continue
                text = _decode(data)
                sha = tree[path]["sha"]
                if text is None:
                    info["status"] = "binary"
                    new_blobs[sha] = ("binary", None, None, len(data))
                    continue
                if git_blob_sha(data) != sha:
                    info["status"] = "sha_mismatch"   # kept, but stored under the tree sha
                new_blobs[sha] = ("ok", text, hashlib.sha256(data).hexdigest(), len(data))
                texts[path] = text
        if link_targets:
            fetch_batch(target for _, target in link_targets)
            for link, target in link_targets:
                texts[link] = texts.get(target)  # follow the link for reference scanning

    fetch_batch(sorted(roles, key=lambda p: fetch_priority(p, roles[p], repo.corpus)))

    # Markdown links and path mentions in CLAUDE.md files (one level).
    claude_files = sorted(p for p, r in roles.items() if "claude_md" in r)
    link_paths = []
    for path in claude_files:
        if texts.get(path) is None:
            continue
        for syntax, raw, resolved in markdown_link_targets(path, texts[path]):
            exists, ttype = _target_info(resolved, tree, dirs)
            references.append((snapshot, repo.full_name, path, f"md_{syntax}", 0, raw, resolved, exists, ttype))
            if exists and ttype in ("blob", "symlink"):
                roles.setdefault(resolved, set()).add("md_link_target")
                link_paths.append(resolved)
    fetch_batch(link_paths)

    # @imports, recursively up to the documented hop limit.
    frontier, seen = claude_files, set(claude_files)
    for hop in range(1, MAX_DOCUMENTED_IMPORT_HOPS + 1):
        targets = []
        for path in frontier:
            if texts.get(path) is None:
                continue
            for raw, resolved in import_targets(path, texts[path]):
                exists, ttype = _target_info(resolved, tree, dirs)
                references.append((snapshot, repo.full_name, path, "import", hop, raw, resolved, exists, ttype))
                if exists and ttype in ("blob", "symlink"):
                    roles.setdefault(resolved, set()).add("import_target")
                    targets.append(resolved)
        fetch_batch(targets)
        frontier = [t for t in dict.fromkeys(targets) if t not in seen]
        seen.update(frontier)
        if not frontier:
            break

    # --- write ---------------------------------------------------------------------
    conn.executemany(
        "INSERT OR REPLACE INTO snapshot_tree VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(snapshot, repo.full_name, p, e.get("mode"), e.get("type"), e.get("sha"), e.get("size"))
         for p, e in tree.items()],
    )
    conn.executemany(
        "INSERT OR REPLACE INTO snapshot_corpus_match VALUES (?, ?, ?, ?, ?, ?)",
        [(snapshot, repo.full_name, p, sha, (tree.get(p) or {}).get("sha"), best["matches"][p])
         for p, sha in repo.corpus.items()],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO blobs VALUES (?, ?, ?, ?, ?)",
        [(sha, *values) for sha, values in new_blobs.items()],
    )
    conn.executemany(
        "INSERT OR REPLACE INTO context_files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(snapshot, repo.full_name, p, ",".join(sorted(roles.get(p, {"other"}))), tree[p].get("mode"),
          tree[p].get("sha"), tree[p].get("size"), int(p in repo.corpus), info["status"], info["link"])
         for p, info in files.items()],
    )
    conn.executemany("INSERT INTO context_references VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", references)
    skipped = sum(1 for info in files.values() if info["status"] not in ("ok", "sha_mismatch"))
    finish(status="ok", context_files=len(files), skipped_files=skipped)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def report(conn: sqlite3.Connection, snapshot: str = "july") -> dict:
    q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
    out = {"snapshot": snapshot,
           "repos_by_status": dict(q("SELECT status, COUNT(*) FROM snapshot_repos WHERE snapshot = ? "
                                     "GROUP BY status", snapshot))}
    row = q("""SELECT COUNT(*), SUM(is_fork), SUM(is_archived), SUM(is_template),
                SUM(api_full_name <> full_name), SUM(tree_truncated),
                SUM(corpus_files), SUM(corpus_matched), SUM(corpus_changed), SUM(corpus_missing),
                SUM(corpus_matched = corpus_files), SUM(claude_md_in_tree),
                SUM(claude_md_in_tree > corpus_files), SUM(context_files), SUM(skipped_files),
                SUM(api_calls), SUM(downloads), ROUND(AVG(seconds), 2)
             FROM snapshot_repos WHERE status = 'ok' AND snapshot = ?""", snapshot)[0]
    keys = ["repos_ok", "forks", "archived", "templates", "renamed", "tree_truncated",
            "corpus_files", "corpus_matched", "corpus_changed", "corpus_missing",
            "repos_fully_matched", "claude_md_in_tree", "repos_with_unmined_claude_md",
            "context_files", "skipped_files", "api_calls", "downloads", "avg_seconds_per_repo"]
    out.update(dict(zip(keys, row)))
    out["commit_strategy"] = dict(q("SELECT commit_strategy, COUNT(*) FROM snapshot_repos "
                                    "WHERE status = 'ok' AND snapshot = ? GROUP BY 1", snapshot))
    role_counts: dict[str, list] = {}
    for name, roles in q("SELECT full_name, roles FROM context_files WHERE snapshot = ?", snapshot):
        for role in roles.split(","):
            entry = role_counts.setdefault(role, [0, set()])
            entry[0] += 1
            entry[1].add(name)
    out["context_roles"] = {r: {"files": c, "repos": len(s)} for r, (c, s) in sorted(role_counts.items())}
    out["fetch_status"] = dict(q("SELECT fetch_status, COUNT(*) FROM context_files WHERE snapshot = ? "
                                 "GROUP BY 1", snapshot))
    out["references"] = [
        {"kind": k, "target_type": t, "count": c}
        for k, t, c in q("""SELECT kind, target_type, COUNT(*) FROM context_references WHERE snapshot = ?
                            GROUP BY kind, target_type ORDER BY kind, COUNT(*) DESC""", snapshot)
    ]
    out["claude_md_symlinks"] = q("""SELECT COUNT(*), COUNT(DISTINCT full_name) FROM context_files
                                     WHERE snapshot = ? AND roles LIKE '%claude_md%' AND mode = ?""",
                                  snapshot, SYMLINK_MODE)[0]
    out["blobs"] = q("SELECT COUNT(*), SUM(size) FROM blobs")[0]
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _setup_logging(log_path: Path, verbose: bool):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


MAX_CONSECUTIVE_ERRORS = 25


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(ROOT / "data" / "mined.db"), help="mining database (read-only)")
    parser.add_argument("--out", default=str(ROOT / "data" / "repo_context.db"), help="output database")
    parser.add_argument("--snapshot", default="july,head",
                        help="comma-separated: july (state when mined), head (current); default both")
    parser.add_argument("--min-stars", type=int, default=10)
    parser.add_argument("--limit", type=int, help="consider only the first N repositories of the shuffled list")
    parser.add_argument("--seed", type=int, default=2026, help="shuffle seed")
    parser.add_argument("--no-shuffle", action="store_true", help="process in name order")
    parser.add_argument("--repo", action="append", help="process only this repository (repeatable)")
    parser.add_argument("--redo", action="store_true", help="re-process repositories already recorded")
    parser.add_argument("--retry-errors", action="store_true",
                        help="also re-process repositories recorded with status 'error'")
    parser.add_argument("--workers", type=int, default=8, help="parallel file downloads")
    parser.add_argument("--gh-auth", action="store_true",
                        help="use the token of the GitHub CLI login (gh auth token) instead of .env")
    parser.add_argument("--report", action="store_true", help="print a JSON summary of the output DB and exit")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    snapshots = [s.strip() for s in args.snapshot.split(",") if s.strip()]
    if not snapshots or any(s not in SNAPSHOTS for s in snapshots):
        parser.error(f"--snapshot must be a comma-separated subset of {SNAPSHOTS}")

    out_path = Path(args.out)
    if args.report:
        out = open_out(out_path)
        print(json.dumps({s: report(out, s) for s in snapshots}, indent=2, default=str))
        return 0

    stop_file = out_path.with_suffix(".stop")
    _setup_logging(out_path.with_suffix(".log"), args.verbose)
    if stop_file.exists():
        stop_file.unlink()

    stop = {"requested": False}

    def on_signal(signum, frame):
        if stop["requested"]:
            raise KeyboardInterrupt  # second Ctrl+C: stop at once (current repository is discarded)
        stop["requested"] = True
        log.warning("Stop requested: finishing the current repository (Ctrl+C again to stop at once)")

    signal.signal(signal.SIGINT, on_signal)

    def stop_check() -> bool:
        if not stop["requested"] and stop_file.exists():
            stop["requested"] = True
            log.warning("Stop file %s found: finishing the current repository", stop_file.name)
        return stop["requested"]

    out = open_out(out_path)
    src = sqlite3.connect(f"file:{Path(args.db).as_posix()}?mode=ro", uri=True)
    repos = select_repos(src, args.min_stars, None if args.repo else args.limit,
                         None if args.no_shuffle else args.seed, args.repo)
    src.close()
    status_of = {(s, n): st for s, n, st in out.execute("SELECT snapshot, full_name, status FROM snapshot_repos")}

    def needed(repo: RepoInput) -> list[str]:
        todo = []
        for snap in snapshots:
            status = status_of.get((snap, repo.full_name))
            if args.redo or status is None or (args.retry_errors and status == "error"):
                todo.append(snap)
        return todo

    work = [(repo, needed(repo)) for repo in repos]
    work = [(repo, snaps) for repo, snaps in work if snaps]
    log.info("%d repositories selected (>= %d stars), %d need work; snapshots: %s; output %s",
             len(repos), args.min_stars, len(work), ",".join(snapshots), out_path.name)
    log.info("To stop cleanly: press Ctrl+C once, or create the file %s. Re-run the same command to resume.",
             stop_file)

    tokens = [t for t in [gh_cli_token()] if t] if args.gh_auth else load_tokens()
    if not tokens:
        log.warning("No GITHUB_TOKEN(S) found: unauthenticated limit is 60 requests/hour")
    client = Client(tokens, stop_check)
    downloader = Downloader(args.workers, stop_check)
    start = time.monotonic()
    done = 0
    consecutive_errors = 0
    exit_code = 0
    try:
        for i, (repo, snaps) in enumerate(work, 1):
            if stop_check():
                log.info("Stopped before %s. Re-run the same command to resume.", repo.full_name)
                exit_code = 130
                break
            meta_status, meta, meta_error = fetch_repo_meta(client, repo)
            results = []
            for snap in snaps:
                try:
                    delete_repo(out, snap, repo.full_name)
                    process_repo(client, downloader, out, repo, snap, meta_status, meta, meta_error)
                    out.commit()
                except (AuthError, NetworkDown, StopRequested, KeyboardInterrupt):
                    out.rollback()
                    raise
                except Exception as exc:  # unexpected: record and continue with the next repository
                    out.rollback()
                    log.exception("Unexpected error in %s (%s)", repo.full_name, snap)
                    delete_repo(out, snap, repo.full_name)
                    out.execute("INSERT INTO snapshot_repos (snapshot, full_name, status, error, "
                                "snapshot_version, processed_at) VALUES (?, ?, 'error', ?, ?, ?)",
                                (snap, repo.full_name, f"{type(exc).__name__}: {exc}"[:500],
                                 SNAPSHOT_VERSION, _now()))
                    out.commit()
                row = out.execute("SELECT status, corpus_matched, corpus_files, context_files FROM "
                                  "snapshot_repos WHERE snapshot = ? AND full_name = ?",
                                  (snap, repo.full_name)).fetchone()
                results.append(f"{snap}={row[0]}" + (f"({row[1]}/{row[2]} matched, {row[3]} files)"
                                                     if row[0] == "ok" else ""))
                consecutive_errors = consecutive_errors + 1 if row[0] == "error" else 0
            done += 1
            elapsed = time.monotonic() - start
            eta_h = elapsed / done * (len(work) - i) / 3600
            log.info("[%d/%d] %s: %s | quota %s | ETA %.1f h", i, len(work), repo.full_name,
                     " ".join(results), client.remaining, eta_h)
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                log.error("%d consecutive errors: stopping to avoid recording a systemic failure. "
                          "Check the log, then resume with --retry-errors.", consecutive_errors)
                exit_code = 4
                break
    except AuthError as exc:
        log.error("%s", exc)
        exit_code = 2
    except NetworkDown as exc:
        log.error("%s. Progress is saved; re-run the same command to resume.", exc)
        exit_code = 3
    except (StopRequested, KeyboardInterrupt):
        log.info("Stopped; the repository in progress was discarded. Re-run the same command to resume.")
        exit_code = 130
    finally:
        downloader.close()
        out.close()
    log.info("Session: %d repositories, %d API calls, %d downloads, %.1f h",
             done, client.calls["api"], downloader.count, (time.monotonic() - start) / 3600)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
