import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from lint_structural import lint  # noqa: E402


def write(root, rel, text):
    p = root / "wiki" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class LintStructuralTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        write(self.root, "concepts/alpha.md", "see [[beta]] and [[concepts/alpah|typo]] and `[[in-code]]`")
        write(self.root, "concepts/beta.md", "back to [[alpha]]")
        write(self.root, "entities/lonely.md", "no links here")
        write(self.root, "index.md", "- [[entities/lonely]]")

    def tearDown(self):
        self.tmp.cleanup()

    def by_type(self, result):
        out = {}
        for f in result["findings"]:
            out.setdefault(f["type"], []).append(f)
        return out

    def test_findings(self):
        found = self.by_type(lint(self.root))
        self.assertEqual([f["page"] for f in found["broken-link"]], ["concepts/alpha"])
        self.assertEqual(found["broken-link"][0]["suggestedTarget"], "concepts/alpha")
        self.assertEqual([f["page"] for f in found["orphan"]], ["entities/lonely"])  # index link does not count
        self.assertEqual([f["page"] for f in found["no-outlinks"]], ["entities/lonely"])

    def test_ignore_config(self):
        (self.root / "lint-config.json").write_text(
            json.dumps({"ignorePages": ["entities/lonely"], "ignoreNoOutlinks": True}), encoding="utf-8")
        found = self.by_type(lint(self.root))
        self.assertNotIn("orphan", found)
        self.assertNotIn("no-outlinks", found)


if __name__ == "__main__":
    unittest.main()
