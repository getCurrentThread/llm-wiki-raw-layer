import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import lint_structural as L  # noqa: E402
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

    def test_bad_frontmatter(self):
        for why, fm in (("no --- block", None), ("no title", "type: source"), ("no type", "title: x\ntype:"),
                        ('": "', "type: source\ntitle: 회의: 10월"), ("closing bracket", "type: a\ntitle: b\ntags: [a] b"),
                        ("does not end", 'type: a\ntitle: "b'), ("no YAML escape", 'type: a\ntitle: "C:\\Sub"'),
                        ("starts with `", "type: a\ntitle: `b`"), ("closing quote", "type: a\ntitle: 'b' c"),
                        ("line 4 is no", "type: a\ntitle: b\nloose text"),
                        (None, "type: a\ntitle: 10:30 회의 #1\ntags: [a, 'b: c']\nrelated: [[[x]], [[y|z]]]\n"
                               "sources:\n  - \"a, b.md\"\n- c.md\nnote: |\n  free: text: here\n\n# comment\n"
                               "url: https://x.y/z  # c\nwin: \"C:\\\\Sub\"")):
            text = "body" if fm is None else f"---\n{fm}\n---\nbody"
            got = L.frontmatter_error(text)
            self.assertIn(why, got) if why else self.assertIsNone(got)
        write(self.root, "sources/stub.md", "---\ntags: [stub]\n---\n")
        write(self.root, "log.md", "# Log")
        write(self.root, "concepts/good.md", "---\r\ntype: concept\r\ntitle: x\r\n---\r\n")
        self.assertEqual([(f["page"], f["severity"]) for f in self.by_type(lint(self.root))["bad-frontmatter"]],
                         [("concepts/alpha", "warning"), ("concepts/beta", "warning"), ("entities/lonely", "warning")])

    def test_frontmatter_values(self):
        """each shape a value has in the vaults, and what the reader makes of it; page_sources is its list reader."""
        text = ("---\r\ntype: concept  # a note\r\ntitle: \"회의 \\\"정리\\\": 10월\"\r\ntags: [a, 'b, c', \"d\", it's]\r\n"
                "related:\r\n  - x\r\n- 'y''z'\r\nsources: [\"a/1, 2.md\", b/3.md]\r\n"
                "sources: [\"later.md\"]\r\nempty: []\r\n"
                "note: >\r\n  two\r\n  lines\r\nwin: \"C:\\Sub\"\r\nhalf: \"\\ud83d\"\r\n---\r\ntitle: body\r\n")
        self.assertEqual(L.frontmatter(text), {
            "type": "concept", "title": '회의 "정리": 10월', "tags": ["a", "b, c", "d", "it's"], "related": ["x", "y'z"],
            "sources": ["a/1, 2.md", "b/3.md"], "empty": [], "note": "two lines", "win": "C:\\Sub", "half": "\\ud83d"})
        self.assertEqual(L.page_sources(text), ["a/1, 2.md", "b/3.md"])
        self.assertEqual([L.page_sources(f"---\nsources:{v}\n---\n") for v in ("", " a.md", "\n- \"a, b.md\"")],
                         [[], ["a.md"], ["a, b.md"]])
        self.assertEqual((L.frontmatter("no block"), L.page_sources("")), ({}, []))

    def test_frontmatter_comments(self):
        """a comment is no part of a value; a # in quotes, inside a word or in a block text is."""
        text = ("---\ntype: concept\ntitle: one\n  # why\nsources: [\"[a] # b, 1.md\", c#.md] # it's \"d\", e\n"
                "tags:\n  # why\n  - x # y\n  # z\n  - z\nrelated: [[[x]], [[y|z]]] # a, b\nnote: |  # c\n  # 1\n  two\n---\n")
        self.assertIsNone(L.frontmatter_error(text))
        self.assertEqual(L.frontmatter(text), {
            "type": "concept", "title": "one", "sources": ["[a] # b, 1.md", "c#.md"], "tags": ["x", "z"],
            "related": ["x", "y|z"], "note": "# 1 two"})

    def sources(self, vault):
        write(vault, "sources/s.md", '---\ntype: source\ntitle: x\nsources: ["a/here.md", "a/moved, 1.md", "a/gone.md", '
                                     '"wiki/concepts/beta.md", "beta"]\n---\n')
        write(vault, "sources/stub.md", '---\ntags: [stub]\nsources: ["a/gone.md"]\n---\n')
        write(vault, "sources/no-stub.md", '---\ntype: source\ntitle: y\ntags: [api-stub]\nsources: ["a/api.md"]\n---\n')
        write(vault, "concepts/beta.md", "x")
        return [(f["page"], f["severity"], f["detail"]) for f in self.by_type(lint(vault)).get("missing-source", [])]

    def test_missing_source(self):
        gone = ("sources/s", "info", "source a/gone.md not found")
        api = ("sources/no-stub", "info", "source a/api.md not found")
        moved = ("sources/s", "info", "source a/moved, 1.md not found")
        vault = self.root / "second-brain"
        for p in (vault / "raw/sources/a/here.md", self.root / "dev-brain/raw/sources/a/moved, 1.md"):
            p.parent.mkdir(parents=True)
            p.write_text("x", encoding="utf-8")
        self.assertEqual(self.sources(vault), [api, gone])
        write(vault, "sources/bad.md", '---\ntype: source\ntitle: a\nsources: ["a/x [y", "z "] w.md"]\n---\n')   # bad-frontmatter says it
        self.assertEqual(self.sources(vault), [api, gone])
        with mock.patch.object(L, "DATA", self.root):         # a project vault: its sources are all in dev-brain
            self.assertNotIn(moved, self.sources(self.root / "repo" / ".dev-brain"))

    def test_a_source_is_looked_for_in_its_folder_only(self):
        """Windows signs in to the server of a \\\\server\\share it is asked about, and a page can name any."""
        vault, asked, real = self.root / "second-brain", [], pathlib.Path.is_file
        for p in (self.root / "outside.md", vault / "raw/sources/a.md"):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x", encoding="utf-8")
        names = ["//host.invalid/share/a.md", "\\\\host.invalid\\share\\a.md", str(self.root / "outside.md"),
                 "../../../outside.md", "a.md"]
        write(vault, "sources/s.md", f"---\ntype: source\ntitle: s\nsources: {json.dumps(names)}\n---\n")
        with mock.patch.object(pathlib.Path, "is_file", lambda p: (asked.append(p), real(p))[1]):
            found = self.by_type(lint(vault))["missing-source"]
        self.assertEqual([f["detail"] for f in found], [f"source {name} not found" for name in names[:4]])
        self.assertEqual({p for p in asked if p.suffix == ".md" and p.parent != vault / "raw/sources"
                          and p.parent != self.root / "dev-brain/raw/sources"}, set())

    def test_many_open_brackets_take_no_time(self):
        for piece in ("[[", "[[a", "[[a#", "[[a|"):
            start = time.perf_counter()
            L.LINK.findall(piece * 20000)
            self.assertLess(time.perf_counter() - start, 1, piece)

    def test_index_lines(self):
        write(self.root, "index.md", "# Index\n\n## Concepts\n- [[concepts/alpha|A]] — see [[entities/lonely]]\n"
                                     "- [[entities/beta|B]] — wrong folder\n- [[nowhere]]\n\n## Entities\n"
                                     "- [[entities/lonely]]\n- [[alpha]]\n\n## Recently Updated\n- [[concepts/beta]]\n")
        found = self.by_type(lint(self.root))
        self.assertEqual([(f["page"], f["severity"], f["detail"]) for f in found["index-duplicate"]],
                         [("concepts/alpha", "info", "2 lines of index.md list it: Concepts, Entities")])
        self.assertEqual([(f["page"], f["severity"], f["suggestedTarget"]) for f in found["index-path"]],
                         [("concepts/beta", "warning", "concepts/beta")])

    def test_json_through_a_pipe(self):
        """A pipe on Korean Windows takes cp949, which has no \u203a."""
        write(self.root, "concepts/a.md", "[[gone \u203a page]]")
        out = subprocess.run([sys.executable, "-s", "-B", L.__file__, "--project", str(self.root), "--json"],
                             env={**os.environ, "PYTHONIOENCODING": "cp949"}, stdout=subprocess.PIPE, check=True).stdout
        self.assertTrue(any("\u203a" in f["detail"] for f in json.loads(out)["findings"]))


if __name__ == "__main__":
    unittest.main()
