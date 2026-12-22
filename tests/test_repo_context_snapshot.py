from __future__ import annotations

import importlib.util
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("repo_context_snapshot", ROOT / "scripts" / "repo_context_snapshot.py")
rcs = importlib.util.module_from_spec(spec)
sys.modules["repo_context_snapshot"] = rcs
spec.loader.exec_module(rcs)


class ClassificationTests(unittest.TestCase):
    def test_instruction_files_at_any_depth(self):
        self.assertEqual(rcs.classify_context_path("CLAUDE.md"), ["claude_md"])
        self.assertEqual(rcs.classify_context_path("pkg/api/claude.md"), ["claude_md"])
        self.assertEqual(rcs.classify_context_path("CLAUDE.local.md"), ["claude_md"])
        self.assertEqual(rcs.classify_context_path("AGENTS.md"), ["agents_md"])
        self.assertEqual(rcs.classify_context_path("sub/GEMINI.md"), ["gemini_md"])
        self.assertEqual(rcs.classify_context_path("CLAUDE.md.template"), [])

    def test_claude_directory_text_files_only(self):
        self.assertEqual(rcs.classify_context_path(".claude/settings.json"), ["claude_dir"])
        self.assertEqual(rcs.classify_context_path(".claude/skills/x/SKILL.md"), ["claude_dir"])
        self.assertEqual(rcs.classify_context_path("web/.claude/commands/fix.md"), ["claude_dir"])
        self.assertEqual(rcs.classify_context_path(".claude/assets/logo.png"), [])

    def test_other_agents(self):
        self.assertEqual(rcs.classify_context_path(".cursorrules"), ["cursor"])
        self.assertEqual(rcs.classify_context_path(".cursor/rules/style.mdc"), ["cursor"])
        self.assertEqual(rcs.classify_context_path(".github/copilot-instructions.md"), ["copilot"])
        self.assertEqual(rcs.classify_context_path(".github/instructions/py.instructions.md"), ["copilot"])
        self.assertEqual(rcs.classify_context_path(".kiro/steering/tech.md"), ["kiro"])
        self.assertEqual(rcs.classify_context_path(".clinerules/rules.md"), ["cline"])
        self.assertEqual(rcs.classify_context_path("docs/CONVENTIONS.md"), [])
        self.assertEqual(rcs.classify_context_path("README.md"), [])


class FetchPriorityTests(unittest.TestCase):
    def test_root_claude_and_agents_before_claude_dir(self):
        paths = {
            ".claude/skills/a/SKILL.md": ["claude_dir"],
            ".claude/agents/b.md": ["claude_dir"],
            "AGENTS.md": ["agents_md"],
            "CLAUDE.md": ["claude_md"],
            "pkg/CLAUDE.md": ["claude_md"],
            "docs/notes.md": [],
        }
        order = sorted(paths, key=lambda p: rcs.fetch_priority(p, paths[p], {"docs/notes.md": "x"}))
        self.assertEqual(order[:4], ["AGENTS.md", "CLAUDE.md", "docs/notes.md", "pkg/CLAUDE.md"])
        self.assertEqual(set(order[4:]), {".claude/skills/a/SKILL.md", ".claude/agents/b.md"})


class ResolutionTests(unittest.TestCase):
    def test_markdown_links(self):
        self.assertEqual(rcs.resolve_markdown_link("docs/CLAUDE.md", "../README.md#setup"), "README.md")
        self.assertEqual(rcs.resolve_markdown_link("a/CLAUDE.md", "/docs/x.md"), "docs/x.md")
        self.assertIsNone(rcs.resolve_markdown_link("CLAUDE.md", "../outside.md"))
        self.assertIsNone(rcs.resolve_markdown_link("CLAUDE.md", "#anchor"))

    def test_symlinks(self):
        self.assertEqual(rcs.resolve_symlink("CLAUDE.md", "AGENTS.md"), "AGENTS.md")
        self.assertEqual(rcs.resolve_symlink("web/CLAUDE.md", "../AGENTS.md"), "AGENTS.md")
        self.assertIsNone(rcs.resolve_symlink("CLAUDE.md", "/etc/passwd"))
        self.assertIsNone(rcs.resolve_symlink("CLAUDE.md", "../../x"))

    def test_imports_resolve_relative_to_source(self):
        content = "@AGENTS.md\nSee @docs/style.md and `@ignored.md`.\nAlso @~/.claude/me.md\n"
        self.assertEqual(
            rcs.import_targets("web/CLAUDE.md", content),
            [("AGENTS.md", "web/AGENTS.md"), ("docs/style.md", "web/docs/style.md"),
             ("~/.claude/me.md", "")],
        )

    def test_corpus_matching(self):
        tree = {"CLAUDE.md": {"sha": "a"}, "x/CLAUDE.md": {"sha": "z"}}
        corpus = {"CLAUDE.md": "a", "x/CLAUDE.md": "b", "y/CLAUDE.md": "c"}
        self.assertEqual(rcs.match_corpus(corpus, tree),
                         {"CLAUDE.md": "matched", "x/CLAUDE.md": "changed", "y/CLAUDE.md": "missing"})

    def test_git_blob_sha(self):
        # `git hash-object` of "hello\n"
        self.assertEqual(rcs.git_blob_sha(b"hello\n"), "ce013625030ba8dba906f756967f9e9ca394464a")


class FakeClient:
    """Serves one repository: CLAUDE.md imports AGENTS.md, which is also linked."""

    def __init__(self):
        self.calls = {"api": 0, "raw": 0}
        self.remaining = 5000
        self.files = {
            "CLAUDE.md": b"@AGENTS.md\nSee [guide](docs/guide.md).\n",
            "AGENTS.md": b"# Agents\n@docs/deep.md\n",
            "docs/guide.md": b"guide\n",
            ".claude/settings.json": b"{}\n",
        }
        self.tree_entries = [
            {"path": p, "mode": "100644", "type": "blob", "sha": rcs.git_blob_sha(c), "size": len(c)}
            for p, c in self.files.items()
        ] + [{"path": "docs", "mode": "040000", "type": "tree", "sha": "t"},
             {"path": "GEMINI.md", "mode": rcs.SYMLINK_MODE, "type": "blob", "sha": "lnk", "size": 9}]
        self.untils = []

    def repo(self, name):
        return {"full_name": name, "default_branch": "main", "fork": False, "archived": False,
                "is_template": False, "stargazers_count": 12}

    def commit_at(self, name, branch, until):
        self.untils.append(until)
        return {"sha": "c1" if until else "c2", "commit": {"committer": {"date": "2026-07-10T00:00:00Z"}}}

    def tree(self, name, sha):
        return {"tree": self.tree_entries, "truncated": False}

    def blob(self, name, sha):
        return b"AGENTS.md"


class FakeDownloader:
    def __init__(self, files):
        self.files = files
        self.count = 0
        self.requested = []

    def fetch_many(self, name, commit, paths):
        self.requested.extend(paths)
        self.count += len(paths)
        return {p: ("ok", self.files[p]) for p in paths}


def _repo(client):
    return rcs.RepoInput("o/r", 12, {"CLAUDE.md": rcs.git_blob_sha(client.files["CLAUDE.md"])},
                         "2026-07-14T18:00:00+00:00", "2026-07-14T18:00:00+00:00")


class ProcessRepoTests(unittest.TestCase):
    def setUp(self):
        self.conn = rcs.open_out(":memory:")
        self.client = FakeClient()
        self.downloader = FakeDownloader(self.client.files)

    def run_snapshot(self, snapshot):
        repo = _repo(self.client)
        rcs.process_repo(self.client, self.downloader, self.conn, repo, snapshot, "ok",
                         self.client.repo(repo.full_name))
        self.conn.commit()

    def test_end_to_end_with_fakes(self):
        self.run_snapshot("july")
        status, matched, ctx, commit = self.conn.execute(
            "SELECT status, corpus_matched, context_files, commit_sha FROM snapshot_repos").fetchone()
        self.assertEqual((status, matched, commit), ("ok", 1, "c1"))
        self.assertEqual(self.client.untils, ["2026-07-14T18:00:00Z"])
        files = dict(self.conn.execute("SELECT path, roles FROM context_files"))
        self.assertEqual(files["AGENTS.md"], "agents_md,import_target,symlink_target")
        self.assertEqual(files["docs/guide.md"], "md_link_target")
        self.assertEqual(files["GEMINI.md"], "gemini_md")
        self.assertEqual(files[".claude/settings.json"], "claude_dir")
        self.assertNotIn("docs/deep.md", files)  # imported by AGENTS.md but missing from tree
        refs = self.conn.execute("SELECT kind, hop, resolved_path, target_type FROM context_references "
                                 "ORDER BY kind, hop").fetchall()
        self.assertIn(("import", 1, "AGENTS.md", "blob"), refs)
        self.assertIn(("import", 2, "docs/deep.md", "missing"), refs)
        self.assertIn(("md_markdown_link", 0, "docs/guide.md", "blob"), refs)
        self.assertIn(("symlink", 0, "AGENTS.md", "blob"), refs)
        self.assertEqual(ctx, len(files))
        content = dict(self.conn.execute("SELECT path, content FROM context_files_content"))
        self.assertEqual(content["CLAUDE.md"], self.client.files["CLAUDE.md"].decode())
        self.assertIsNone(content["GEMINI.md"])  # the symlink itself has no blob content

    def test_head_snapshot_reuses_stored_blobs(self):
        self.run_snapshot("july")
        downloaded = len(self.downloader.requested)
        self.run_snapshot("head")
        self.assertEqual(len(self.downloader.requested), downloaded)  # nothing new to download
        self.assertEqual(self.client.untils[-1], None)
        rows = self.conn.execute("SELECT snapshot, commit_sha, commit_strategy FROM snapshot_repos "
                                 "ORDER BY snapshot").fetchall()
        self.assertEqual(rows, [("head", "c2", "head"), ("july", "c1", "until_latest")])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0], 4)

    def test_missing_repository_is_recorded(self):
        repo = _repo(self.client)
        rcs.process_repo(self.client, self.downloader, self.conn, repo, "july", "not_found", None)
        self.assertEqual(self.conn.execute("SELECT status FROM snapshot_repos").fetchone()[0], "not_found")

    def test_delete_repo_removes_only_one_snapshot(self):
        self.run_snapshot("july")
        self.run_snapshot("head")
        rcs.delete_repo(self.conn, "july", "o/r")
        for table in rcs.TABLES:
            snaps = {s for (s,) in self.conn.execute(f"SELECT snapshot FROM {table}")}
            self.assertEqual(snaps, {"head"}, table)


if __name__ == "__main__":
    unittest.main()
