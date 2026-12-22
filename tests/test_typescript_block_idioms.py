import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from typescript_block_idioms import analyze, block_features, typescript_blocks  # noqa: E402


class TypeScriptBlockIdiomsTest(unittest.TestCase):
    def test_only_typescript_aliases_are_selected(self):
        content = "```ts\nconst a = 1;\n```\n```bash\nnpm test\n```\n```TSX\nconst b = 2;\n```\n```js\nx()\n```\n"
        self.assertEqual(len(typescript_blocks(content)), 2)

    def test_import_and_type_declaration(self):
        features = block_features("import { foo } from './foo';\nexport interface User {\n  id: string;\n}\n")
        self.assertIn("import", features)
        self.assertIn("type_declaration", features)
        self.assertNotIn("function", features)

    def test_type_alias_and_require(self):
        features = block_features("type Id = string;\nconst x = require('x');\n")
        self.assertEqual({"import", "type_declaration", "short"}, features)

    def test_do_dont_only_in_comments(self):
        self.assertIn("do_dont", block_features("// \u274c Bad\nfoo(any)\n// \u2705 Good\nfoo(user)\n"))
        self.assertIn("do_dont", block_features("// Avoid nested configs\nconst a = 1;\n"))
        self.assertNotIn("do_dont", block_features("const correct = true;\nconst wrong = false;\n"))

    def test_function_component_and_test(self):
        component = "function Page() {\n  return (\n    <div>Hi</div>\n  );\n}\n"
        features = block_features(component)
        self.assertIn("function", features)
        self.assertIn("component", features)
        test = "describe('x', () => {\n  it('works', () => {\n    expect(f()).toBe(1);\n  });\n});\n"
        self.assertIn("test", block_features(test))

    def test_comparison_is_not_a_component(self):
        self.assertNotIn("component", block_features("const ok = (a: number) => a < b;\n"))

    def test_short_counts_non_blank_lines(self):
        self.assertIn("short", block_features("a\n\nb\n\nc\n"))
        self.assertNotIn("short", block_features("a\nb\nc\nd\ne\nf\n"))

    def test_analyze_counts_blocks_files_and_any_idiom(self):
        rows = [("```ts\nimport x from 'x';\n```\n```ts\nconst y = 1;\n```\n",), ("no code",), (None,)]
        result = analyze(rows)
        self.assertEqual(result["typescript_blocks"], 2)
        self.assertEqual(result["files_with_typescript_blocks"], 1)
        self.assertEqual(result["features"]["import"]["blocks"], 1)
        self.assertEqual(result["features"]["any_code_idiom"]["blocks"], 1)
        self.assertEqual(result["features"]["short"]["pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
