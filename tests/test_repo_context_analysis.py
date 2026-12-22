from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import repo_context_analysis as rca  # noqa: E402
import repo_context_snapshot as rcs  # noqa: E402

LONG = "Run the unit tests before each commit and keep the modules small. " * 10


class HelperTests(unittest.TestCase):
    def test_looks_like_path(self):
        for target in ("AGENTS.md", "./docs/a", "../x.md", "~/.claude/me.md", "docs/style.md",
                       "mise.toml", ".cursorrules", "src/app.ts"):
            self.assertTrue(rca.looks_like_path(target), target)
        for target in ("scope/pkg", "testing-library/react", "pytest.fixture", "mention", "@", "", "app.cell", "./"):
            self.assertFalse(rca.looks_like_path(target), target)

    def test_import_outcome(self):
        self.assertEqual(rca.import_outcome("Makefile", 1, "blob"), "file")
        self.assertEqual(rca.import_outcome("rules", 1, "tree"), "directory")
        self.assertEqual(rca.import_outcome("scope/pkg", 0, "missing"), "not_an_import")
        self.assertEqual(rca.import_outcome("gone.md", 0, "missing"), "missing_file")
        self.assertEqual(rca.import_outcome("~/.claude/me.md", 0, "external"), "outside_repository")

    def test_paths(self):
        self.assertEqual(rca.scope_dir(".claude/CLAUDE.md"), "")
        self.assertEqual(rca.scope_dir("web/.claude/CLAUDE.md"), "web")
        self.assertEqual(rca.scope_dir("web/CLAUDE.md"), "web")
        self.assertTrue(rca.is_project_file("tests/CLAUDE.md"))
        self.assertFalse(rca.is_project_file("templates/x/CLAUDE.md"))
        self.assertFalse(rca.is_project_file("claude.md"))
        self.assertTrue(rca.is_ancestor_or_same("a", "a/b"))
        self.assertFalse(rca.is_ancestor_or_same("a", "ab"))

    def test_path_scoped_rule(self):
        self.assertTrue(rca.rule_is_path_scoped("---\npaths:\n  - src/**\n---\nText"))
        self.assertFalse(rca.rule_is_path_scoped("---\ndescription: x\n---\npaths: in the body"))
        self.assertFalse(rca.rule_is_path_scoped("# Rule\npaths: no"))

    def test_statistics(self):
        self.assertEqual(rca.percentile([1, 2, 3, 4], .5), 2)
        self.assertEqual(rca.distribution([]), {"n": 0})
        self.assertEqual(rca.line_overlap("alpha one\nbeta two", "Alpha  one\ngamma three\ndelta four"), (.25, .5))


class DatabaseTests(unittest.TestCase):
    """Small databases with the collector's own schema."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "ctx.db"
        self.conn = rcs.open_out(self.db)

    def tearDown(self):
        self.conn.close()
        self.dir.cleanup()

    def add(self, name, files, snapshot="july", links=None, imports=(), commit=None,
            corpus=("CLAUDE.md",), references=(), tree=(), **meta):
        """files: {path: text, or None if over the download cap}; links: {path: target path}."""
        row = {"snapshot": snapshot, "full_name": name, "status": "ok", "is_fork": 0, "is_archived": 0,
               "is_template": 0, "tree_truncated": 0, "corpus_files": 1, "corpus_matched": 1,
               "stars_mined": 10, "commit_sha": commit or snapshot, "processed_at": name, **meta}
        self.conn.execute(f"INSERT INTO snapshot_repos ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                          list(row.values()))
        insert_file = "INSERT INTO context_files VALUES (?,?,?,?,?,?,?,?,?,?)"
        insert_reference = "INSERT INTO context_references VALUES (?,?,?,?,?,?,?,?,?)"
        for path, text in files.items():
            sha = rcs.git_blob_sha((path if text is None else text).encode())
            roles = ",".join(rcs.classify_context_path(path) or ["import_target"])
            self.conn.execute(insert_file, (snapshot, name, path, roles, "100644", sha, 1, int(path == "CLAUDE.md"),
                                            "limit" if text is None else "ok", None))
            if text is not None:
                self.conn.execute("INSERT OR IGNORE INTO blobs VALUES (?,?,?,?,?)", (sha, "ok", text, sha, 1))
        for path, target in (links or {}).items():
            self.conn.execute(insert_file, (snapshot, name, path, ",".join(rcs.classify_context_path(path)),
                                            "120000", path, 1, 0, "ok", target))
            self.conn.execute(insert_reference, (snapshot, name, path, "symlink", 0, target, target, 1, "blob"))
        for hop, source, raw, resolved, exists, kind in imports:
            self.conn.execute(insert_reference, (snapshot, name, source, "import", hop, raw, resolved, exists, kind))
        for source, kind, raw, resolved, exists, ttype in references:
            self.conn.execute(insert_reference, (snapshot, name, source, kind, 0, raw, resolved, exists, ttype))
        for path in tree:
            self.conn.execute("INSERT INTO snapshot_tree VALUES (?,?,?,?,?,?,?)",
                              (snapshot, name, path, "100644", "blob", path, 1))
        for path in corpus:
            self.conn.execute("INSERT INTO snapshot_corpus_match VALUES (?,?,?,?,?,?)",
                              (snapshot, name, path, "s", "s", "matched"))
        self.conn.commit()

    def both(self, name, files, **kw):
        self.add(name, files, "july", **kw)
        self.add(name, files, "head", **kw)

    def test_relations(self):
        self.both("a/link", {"AGENTS.md": LONG}, links={"CLAUDE.md": "AGENTS.md"})
        self.both("a/import", {"CLAUDE.md": "@AGENTS.md", "AGENTS.md": LONG},
                  imports=[(1, "CLAUDE.md", "AGENTS.md", "AGENTS.md", 1, "blob")])
        self.both("a/copy", {"CLAUDE.md": LONG, "AGENTS.md": LONG + "\n"})
        self.both("a/mention", {"CLAUDE.md": LONG + "See AGENTS.md", "AGENTS.md": LONG})
        self.both("a/pointer", {"CLAUDE.md": "Read AGENTS.md for the instructions.", "AGENTS.md": LONG})
        self.both("a/apart", {"CLAUDE.md": LONG, "AGENTS.md": "Other text entirely"})
        self.both("a/dotclaude", {".claude/CLAUDE.md": LONG, "AGENTS.md": "Other text entirely"})
        self.both("a/none", {"CLAUDE.md": LONG})
        self.both("a/capped", {"CLAUDE.md": None, "AGENTS.md": None})
        summary, table = rca.run(self.db)
        relation = {row["full_name"][2:]: row["agents_root_relation"] for row in table}
        self.assertEqual(relation, {"link": "symlink", "import": "import", "copy": "identical_copy",
                                    "mention": "mention_in_claude_md", "apart": "unconnected",
                                    "pointer": "prose_pointer_in_claude_md",
                                    "dotclaude": "unconnected", "none": "", "capped": "unknown"})
        self.assertEqual(summary["coverage"]["curated_repos_with_files_over_the_download_cap"], 1)
        self.assertIn("root pair relation", rca.to_markdown(summary))

    def test_effective_words_follow_imports_rules_and_hierarchy_once(self):
        self.both("a/x", {"CLAUDE.md": "one two", "shared.md": "a b c", "deep.md": "d",
                          ".claude/rules/all.md": "r1 r2 r3 r4", ".claude/rules/sub/s.md": "---\npaths: x\n---\nno no",
                          "web/CLAUDE.md": "w w w w w", "web/ui/CLAUDE.md": "u u", "api/CLAUDE.md": "p"},
                  imports=[(1, "CLAUDE.md", "shared.md", "shared.md", 1, "blob"),
                           (1, "CLAUDE.md", "./shared.md", "shared.md", 1, "blob"),
                           (1, "CLAUDE.md", "scope/pkg", "scope/pkg", 0, "missing"),
                           (2, "shared.md", "deep.md", "deep.md", 1, "blob"),
                           (3, "deep.md", "shared.md", "shared.md", 1, "blob"),
                           (1, "web/CLAUDE.md", "../shared.md", "shared.md", 1, "blob")])
        row = rca.run(self.db)[1][0]
        self.assertEqual((row["words_root"], row["words_with_imports"], row["words_launch"]), (2, 6, 10))
        self.assertEqual(row["words_longest_chain"], 17)

    def test_funnel_and_multi_file(self):
        self.both("a/ok", {"CLAUDE.md": LONG, "web/CLAUDE.md": LONG + "x", "claude.md": "z",
                           "templates/CLAUDE.md": LONG})
        self.both("a/dup", {"CLAUDE.md": LONG})
        self.both("a/fork", {"CLAUDE.md": LONG}, is_fork=1)
        self.both("a/cut", {"CLAUDE.md": LONG}, tree_truncated=1)
        self.both("a/similar", {"CLAUDE.md": LONG}, corpus=("CLAUDE.md.template",))
        self.both("a/lower", {"claude.md": LONG}, corpus=("claude.md",))
        self.both("a/gone", {}, status="not_found", corpus_matched=None)
        summary, _ = rca.run(self.db)
        self.assertEqual([s["repos"] for s in summary["funnel"]["repositories"]], [7, 6, 5, 5, 5, 4, 3, 3, 2, 2])
        self.assertEqual([s["files"] for s in summary["funnel"]["files"]], [5, 4, 3, 3, 3, 3, 2])
        several = summary["multi_file"]["repos_with_several"]
        self.assertEqual((several["corpus"]["n"], several["tree_project"]["n"]), (0, 1))

    def test_changes(self):
        self.add("a/moved", {"CLAUDE.md": LONG})
        self.add("a/moved", {"CLAUDE.md": "@AGENTS.md", "AGENTS.md": LONG}, "head")
        self.add("a/removed", {"CLAUDE.md": LONG})
        self.add("a/removed", {"AGENTS.md": LONG}, "head")
        self.add("a/grew", {"CLAUDE.md": LONG})
        self.add("a/grew", {"CLAUDE.md": LONG + LONG}, "head")
        self.both("a/idle", {"CLAUDE.md": LONG}, commit="same")
        changes = rca.run(self.db)[0]["changes"]
        self.assertEqual(changes["repos_with_new_commits"], {"n": 3, "of": 4, "pct": 75.0})
        active = changes["among_repos_with_new_commits"]
        self.assertEqual(active["all_claude_md_removed"]["n"], 1)
        self.assertEqual(active["removed_but_agents_md_present"]["n"], 1)
        self.assertEqual(active["agents_md_added"]["n"], 2)
        self.assertEqual({k: v["n"] for k, v in changes["root_state_transitions"].items()},
                         {"own_content -> pointer": 1, "own_content -> absent": 1, "own_content -> own_content": 1})
        self.assertEqual(changes["modified_root_files"]["grew"]["n"], 1)

    def test_copies_and_drift(self):
        body = "\n".join(f"- Rule number {i} applies" for i in range(8))
        claude, agents = f"# CLAUDE.md\nGuides Claude Code.\n{body}", f"# AGENTS.md\nGuides Codex.\n{body}"
        self.assertEqual(rca.copy_state(claude, agents), "equivalent")
        self.assertEqual(rca.copy_state(claude, agents + "\n- Use tabs"), "diverged")
        self.assertEqual(rca.copy_state(claude, "# Other\nText"), "not_copies")
        self.add("a/drift", {"CLAUDE.md": claude, "AGENTS.md": agents})
        self.add("a/drift", {"CLAUDE.md": claude + "\n- Use tabs", "AGENTS.md": agents}, "head")
        self.add("a/merged", {"CLAUDE.md": claude, "AGENTS.md": agents})
        self.add("a/merged", {"AGENTS.md": agents}, "head", links={"CLAUDE.md": "AGENTS.md"})
        copies = rca.run(self.db)[0]["copies"]
        self.assertEqual({k: v["n"] for k, v in copies["state_at_head_with_new_commits"]["equivalent"].items()},
                         {"diverged": 1, "single_source": 1})
        self.assertEqual({k: v["n"] for k, v in copies["files_edited_since_july"]["equivalent"].items()},
                         {"only_claude_md": 1})

    def test_symlink_cycle_terminates(self):
        self.both("a/cycle", {}, links={"CLAUDE.md": "AGENTS.md", "AGENTS.md": "CLAUDE.md"})
        summary, _ = rca.run(self.db)
        self.assertEqual(summary["effective"]["repos_measured"], 0)


    def test_root_relation_matches_interop(self):
        self.both("a/import", {"CLAUDE.md": "@AGENTS.md", "AGENTS.md": LONG},
                  imports=[(1, "CLAUDE.md", "AGENTS.md", "AGENTS.md", 1, "blob")])
        self.both("a/apart", {"CLAUDE.md": LONG, "AGENTS.md": "Other text entirely"})
        self.both("a/dotclaude", {".claude/CLAUDE.md": LONG, "AGENTS.md": "Other text entirely"})
        self.both("a/none", {"CLAUDE.md": LONG})
        store = rca.Store(self.db)
        try:
            repos = store.load("july", store.names(None))
            for name, repo in repos.items():
                relation = rca.analyze_interop([repo], store)[1].get(name, "only_claude_md")
                self.assertEqual(rca.root_relation(repo, store), relation, name)
        finally:
            store.close()

    def test_references_over_time(self):
        link, mention = "md_markdown_link", "md_path_mention"
        july_refs = [("CLAUDE.md", link, "docs/a.md", "docs/a.md", 1, "blob"),
                     ("CLAUDE.md", link, "docs/b.md", "docs/b.md", 0, "missing"),
                     ("CLAUDE.md", link, "docs/c.md", "docs/c.md", 1, "blob"),
                     ("CLAUDE.md", "import", "scope/pkg", "scope/pkg", 0, "missing"),
                     ("CLAUDE.md", link, "../x.md", "", 0, "external"),
                     ("web/CLAUDE.md", mention, "docs/a.md", "web/docs/a.md", 0, "missing")]
        self.add("a/rot", {"CLAUDE.md": LONG, "web/CLAUDE.md": LONG}, references=july_refs, tree=["docs/a.md"])
        head_refs = [("CLAUDE.md", link, "docs/a.md", "docs/a.md", 0, "missing"),
                     ("CLAUDE.md", link, "docs/b.md", "docs/b.md", 1, "blob"),
                     ("web/CLAUDE.md", mention, "docs/a.md", "web/docs/a.md", 0, "missing")]
        self.add("a/rot", {"CLAUDE.md": LONG + "x", "web/CLAUDE.md": LONG}, "head", references=head_refs)
        refs = rca.run(self.db)[0]["references"]
        self.assertEqual(refs["july"]["links_and_imports"]["broken_references"], {"n": 1, "of": 3, "pct": 33.33})
        self.assertEqual(refs["july"]["mentions"]["broken_references"]["n"], 0)  # resolves from the root
        fate = refs["fate_of_july_references_in_repos_with_new_commits"]
        self.assertEqual({k: v["n"] for k, v in fate["links_and_imports"]["ok"].items()},
                         {"now_broken": 1, "reference_dropped": 1})
        self.assertEqual({k: v["n"] for k, v in fate["links_and_imports"]["broken"].items()}, {"fixed": 1})
        self.assertEqual({k: v["n"] for k, v in fate["mentions"]["ok"].items()}, {"now_broken": 1})
        self.assertEqual(refs["repos_with_a_newly_broken_reference"]["links_and_imports"]["n"], 1)
        self.assertEqual(refs["newly_broken_by_source_edit"],
                         {"links_and_imports: source edited": 1, "mentions: source unchanged": 1})

    def test_export_gives_the_same_results(self):
        import repo_context_export as rce
        mention = "md_path_mention"
        refs = [("web/CLAUDE.md", mention, "docs/a.md", "web/docs/a.md", 0, "missing"),
                ("web/CLAUDE.md", mention, "./gone.md", "web/gone.md", 0, "missing"),
                ("CLAUDE.md", "md_markdown_link", "docs/a.md", "docs/a.md", 1, "blob")]
        self.add("a/x", {"CLAUDE.md": LONG, "web/CLAUDE.md": LONG}, references=refs,
                 tree=["docs/a.md", "src/unrelated.py"])
        self.add("a/x", {"CLAUDE.md": LONG + "y", "web/CLAUDE.md": LONG}, "head", references=refs[:1])
        self.both("b/y", {"CLAUDE.md": LONG, "AGENTS.md": LONG})
        exported = Path(self.dir.name) / "export.db"
        counts = rce.export(str(self.db), str(exported))
        self.assertEqual(counts["tree_lookups"], 1)  # docs/a.md in july; not in head's tree
        self.assertEqual(rca.run(exported), rca.run(self.db))
        with self.assertRaises(SystemExit):
            rce.export(str(self.db), str(exported))

    def test_size_threshold(self):
        short = "\n".join(f"line {i} of the instructions" for i in range(150))
        self.add("a/grow", {"CLAUDE.md": short, "web/CLAUDE.md": short})
        self.add("a/grow", {"CLAUDE.md": short + "\n" + short, "web/CLAUDE.md": short, "api/CLAUDE.md": short + short},
                 "head")
        sizes = rca.run(self.db)[0]["size_threshold"]
        self.assertEqual(sizes["all_files"]["crossed_upwards"], {"n": 1, "of": 2, "pct": 50.0})
        self.assertEqual(sizes["root_files"]["over_limit_head"]["n"], 1)
        self.assertEqual(sizes["edited_files"]["files"], 1)
        self.assertEqual(sizes["files_new_at_head"]["files"], 1)

    def test_relocation_and_relation_changes(self):
        body = "\n".join(f"- Always run the formatter on module number {i}" for i in range(12))
        self.add("a/moved", {"CLAUDE.md": "# Project\n" + body})
        self.add("a/moved", {"CLAUDE.md": "Read AGENTS.md for the instructions.", "AGENTS.md": body}, "head")
        self.add("a/rules", {"CLAUDE.md": "# Project\n" + body, "AGENTS.md": "Codex only text"})
        self.add("a/rules", {"CLAUDE.md": "# Project\nShort now", ".claude/rules/style.md": body,
                             "AGENTS.md": "Codex only text"}, "head")
        self.add("a/cut", {"CLAUDE.md": "# Project\n" + body})
        self.add("a/cut", {"CLAUDE.md": "# Project\nShort now"}, "head")
        self.add("a/grew", {"CLAUDE.md": LONG})
        self.add("a/grew", {"CLAUDE.md": LONG + LONG}, "head")
        summary = rca.run(self.db)[0]
        moved = summary["relocation"]
        self.assertEqual(moved["shrank"], {"n": 3, "of": 4, "pct": 75.0})
        self.assertEqual({k: v["n"] for k, v in moved["outcome"].items()},
                         {"moved (>=50% of removed lines found)": 2, "deleted (<10%)": 1})
        self.assertEqual({k: v["n"] for k, v in moved["main_destination_when_moved"].items()},
                         {"root AGENTS.md": 1, ".claude/rules": 1})
        added = moved["files_added"]["when_root_shrank"]
        self.assertEqual(added["root AGENTS.md added"]["n"], 1)
        self.assertEqual(added[".claude/ rules, skills, agents or commands added"]["n"], 1)
        changes = summary["relation_changes"]
        self.assertEqual(changes["july_to_head"]["only_claude_md"]["pointer"]["n"], 1)
        self.assertEqual(changes["july_to_head"]["ignored"]["ignored"]["n"], 1)

    def test_removals(self):
        self.add("a/gone", {"CLAUDE.md": LONG, "AGENTS.md": "Other"})
        self.add("a/gone", {"AGENTS.md": "Other"}, "head")
        self.add("a/kept", {"CLAUDE.md": LONG})
        self.add("a/kept", {"CLAUDE.md": LONG + "x"}, "head")
        removals = rca.run(self.db)[0]["removals"]
        self.assertEqual(removals["removed_all_claude_md"], {"n": 1, "of": 2, "pct": 50.0})
        self.assertEqual(removals["removal_rate_by_july_feature"]["agents_md_relation"]["ignored"]["n"], 1)
        self.assertEqual(removals["removal_rate_by_july_feature"]["root_copied_in_other_repos"]["True"]["of"], 2)
        self.assertEqual(removals["after_removal"]["AGENTS.md kept or added"]["n"], 1)

    def test_reference_helpers(self):
        self.assertEqual(rca.root_relative("./docs/a.md#x"), "docs/a.md")
        self.assertEqual(rca.root_relative("/docs/a.md"), "docs/a.md")
        self.assertIsNone(rca.root_relative("../a.md"))
        self.assertEqual(rca.reference_status("import", "scope/pkg", "scope/pkg", 0, "missing"), None)
        self.assertEqual(rca.reference_status("import", "gone.md", "gone.md", 0, "missing"), "broken")
        self.assertEqual(rca.reference_status("md_path_mention", "a.md", "w/a.md", 0, "missing", True), "ok")
        self.assertEqual(rca.reference_status("md_markdown_link", "a.md", "w/a.md", 0, "missing", True), "broken")
        self.assertIsNone(rca.reference_status("md_markdown_link", "../../x.md", "", 0, "external"))
        self.assertEqual(rca.destination_kind("AGENTS.md"), "root AGENTS.md")
        self.assertEqual(rca.destination_kind(".claude/skills/a/SKILL.md"), ".claude/skills")
        self.assertEqual(rca.destination_kind("web/CLAUDE.md"), "nested CLAUDE.md")


if __name__ == "__main__":
    unittest.main()
