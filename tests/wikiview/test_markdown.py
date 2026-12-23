# -*- coding: utf-8 -*-
"""static/markdown.js, run in node: the tree parse() gives, and the nodes toDom() makes of it in a stand-in for the
browser's document that has elements, attributes and text and nothing that reads HTML."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.wikiview import fixtures
from wikiview import server

NODE = shutil.which("node")
RUN = """
const {parse, toDom} = await import(process.argv[1]);
class Node {
  constructor(tag) { this.tag = tag; this.kids = []; this.attrs = {}; this.style = {}; }
  append(...kids) { for (const kid of kids) this.kids.push(...kid instanceof Node && !kid.tag ? kid.kids : [kid]); }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  addEventListener(name, call) { (this.on ??= {})[name] = call; }
  shape() { return [this.tag, this.attrs, ...this.kids.map(kid => kid instanceof Node ? kid.shape() : String(kid))]; }
}
globalThis.document = {createElement: tag => new Node(tag), createDocumentFragment: () => new Node("")};
let input = "";
for await (const part of process.stdin) input += part;
console.log(JSON.stringify(JSON.parse(input).map(({text, ctx, clicks}) => {
  const tree = parse(text), called = [];
  if (!ctx) return tree;
  const note = name => (...args) => called.push([name, ...args.filter(arg => typeof arg !== "object")]);
  const dom = toDom(tree, {...ctx, openPage: note("page"), openDay: note("day"), missing: note("missing")});
  const visit = node => {
    if (!(node instanceof Node)) return;
    node.on?.click?.({currentTarget: node});
    node.kids.forEach(visit);
  };
  if (clicks) { visit(dom); return called; }
  return dom.kids.map(kid => kid.shape());
})));
"""


def run(*asked):
    done = subprocess.run([NODE, "--input-type=module", "-e", RUN, (server.STATIC / "markdown.js").as_uri()],
                          input=json.dumps(asked), capture_output=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


def parse(*texts):
    return run(*({"text": text} for text in texts))


def t(text):
    return {"type": "text", "text": text}


def p(*children):
    return {"type": "paragraph", "children": list(children)}


def bare(tree):
    """A tree without the depth that only the parser needs."""
    if isinstance(tree, dict):
        return {k: bare(v) for k, v in tree.items() if k != "depth"}
    return [bare(x) for x in tree] if isinstance(tree, list) else tree


@unittest.skipUnless(NODE, "node is not installed")
class Parse(unittest.TestCase):
    maxDiff = None

    def inline(self, cases):
        for (text, want), got in zip(cases.items(), parse(*cases), strict=True):
            with self.subTest(text):
                self.assertEqual(bare(got), [p(*want)])

    def test_bold_and_italic(self):
        def strong(*c):
            return {"type": "strong", "children": list(c)}

        def em(*c):
            return {"type": "em", "children": list(c)}
        self.inline({
            "**회의록을** 올린다": [strong(t("회의록을")), t(" 올린다")],
            "**회의록(초안)**을": [strong(t("회의록(초안)")), t("을")],            # CommonMark leaves this one
            "*a* _b_ ***c***": [em(t("a")), t(" "), em(t("b")), t(" "), em(strong(t("c")))],
            "**a *b* c**": [strong(t("a "), em(t("b")), t(" c"))],
            "2 * 3 * 4 snake_case_name **열림": [t("2 * 3 * 4 snake_case_name **열림")],
            r"\*a\* C:\dir": [t(r"*a* C:\dir")]})

    def test_code_and_links(self):
        def link(href, *c):
            return {"type": "link", "href": href, "children": list(c)}

        def wiki(target, text, heading=""):
            return {"type": "wiki", "target": target, "heading": heading, "text": text}
        self.inline({
            "`[[a]] **b**` ``c`d``": [{"type": "code", "text": "[[a]] **b**"}, t(" "), {"type": "code", "text": "c`d"}],
            "`열림": [t("`열림")],
            "[[달빛-독서회]] [[concepts/발표-준비#순서|순서]] [[concepts/x#y]]": [
                wiki("달빛-독서회", "달빛-독서회"), t(" "), wiki("concepts/발표-준비", "순서", "순서"), t(" "),
                wiki("concepts/x", "x › y", "y")],
            "[안내](https://example.com/a_(b)?x=1&y=2 \"제목\")": [link("https://example.com/a_(b)?x=1&y=2", t("안내"))],
            "https://example.com/a. (http://b.kr)를 <https://c.kr/가>": [
                link("https://example.com/a", t("https://example.com/a")), t(". ("),
                link("http://b.kr", t("http://b.kr")), t(")를 "), link("https://c.kr/가", t("https://c.kr/가"))],
            "![그림](https://a.kr/b.png)": [t("![그림](https://a.kr/b.png)")],
            "[x](other.md) [y] (z)": [t("[x](other.md) [y] (z)")]})

    def test_an_obsidian_link(self):
        inside = fixtures.obsidian(vault="second-brain", file="wiki/Entities/달빛-독서회.md")
        project, foreign = fixtures.obsidian(path=fixtures.LAMP), fixtures.obsidian(vault="other", file="wiki/x")
        self.inline({
            f"[a]({inside})": [
                {"type": "page", "vault": "second-brain", "key": "entities/달빛-독서회", "children": [t("a")]}],
            f"[a]({project})": [{"type": "link", "href": project, "children": [t("a")]}],
            f"[a]({foreign})": [{"type": "link", "href": foreign, "children": [t("a")]}],
            "[a](obsidian://new?vault=x&content=y)": [t("[a](obsidian://new?vault=x&content=y)")]})

    def test_lists(self):
        def item(*blocks, checked=None):
            return {"checked": checked, "blocks": list(blocks)}

        def items(*own, ordered=False, start=1, loose=False):
            return {"type": "list", "ordered": ordered, "start": start, "loose": loose, "items": list(own)}
        texts = {
            "3. a\n   - b\n     - c\n4. d": [items(item(p(t("a")), items(item(p(t("b")), items(item(p(t("c"))))))),
                                                 item(p(t("d"))), ordered=True, start=3)],
            "1. a\n  - b": [items(item(p(t("a")), items(item(p(t("b"))))), ordered=True)],      # two columns are enough
            "- a\n\n- b\n\nc": [items(item(p(t("a"))), item(p(t("b"))), loose=True), p(t("c"))],
            "- a\n\n1. b": [items(item(p(t("a")))), items(item(p(t("b"))), ordered=True)],
            "- [x] a\n  - [ ] b\n- [ ]c": [items(item(p(t("a")), items(item(p(t("b")), checked=False)), checked=True),
                                                item(p(t("[ ]c"))))],
            "- a\n이어서\n\n  둘째": [items(item(p(t("a"), {"type": "break"}, t("이어서")), p(t("둘째"))), loose=True)],
            "글\n- a": [p(t("글")), items(item(p(t("a"))))],
            "2026. 11. 3. 모임": [p(t("2026. 11. 3. 모임"))]}
        for (text, want), got in zip(texts.items(), parse(*texts), strict=True):
            with self.subTest(text):
                self.assertEqual(got, want)

    def test_blocks(self):
        texts = {
            "---\ntype: x\n---\n\n## 순서 ##\n글\n***": [
                {"type": "heading", "level": 2, "children": [t("순서")]}, p(t("글")), {"type": "rule"}],
            "---\ntype: x\n글": [{"type": "rule"}, p(t("type: x"), {"type": "break"}, t("글"))],     # it never ends: text
            "```python\n# [[a]]\n\n  b\n```\n글": [
                {"type": "code", "lang": "python", "text": "# [[a]]\n\n  b"}, p(t("글"))],
            "> a\n>\n> - b": [{"type": "quote", "blocks": [
                p(t("a")), {"type": "list", "ordered": False, "start": 1, "loose": False,
                            "items": [{"checked": None, "blocks": [p(t("b"))]}]}]}],
            "#태그\n==강조== ~~줄~~ [^1]": [p(t("#태그"), {"type": "break"}, t("==강조== ~~줄~~ [^1]"))],
            "| a | b\\|c |\n|:-:|--:|\n| [[x|y]] |\n끝": [
                {"type": "table", "align": ["center", "right"], "head": [[t("a")], [t("b|c")]],
                 "rows": [[[{"type": "wiki", "target": "x", "heading": "", "text": "y"}], []]]}, p(t("끝"))],
            "| a | b |\n|-|-|\n| [[x|[공지]]] | 끝 |": [
                {"type": "table", "align": [None, None], "head": [[t("a")], [t("b")]],
                 "rows": [[[{"type": "wiki", "target": "x", "heading": "", "text": "[공지"}, t("]")], [t("끝")]]]}],
            "a | b\n글": [p(t("a | b"), {"type": "break"}, t("글"))]}
        for (text, want), got in zip(texts.items(), parse(*texts), strict=True):
            with self.subTest(text):
                self.assertEqual(got, want)

    def test_no_text_takes_long_or_nests_deep(self):
        n = 20000
        hostile = ["[[" * n, "[" * n + "]]", "[a](" * n, "*a " * n + "a* " * n, "*" * n + "a" + "*" * n, "_a **b " * n,
                   "`" * n + "a", " ".join("`" * i for i in range(300)), ">" * n,
                   "\n".join("  " * i + "- a" for i in range(500)), "|" + "[[" * n + "|\n|-|",
                   "|-" * n + "\n" + "|-" * n, "- a" + "\n" * n + "b", "a" + " " * n + "b", "\\" * n,
                   "http://" + "a)" * n, "x|\n" * n, "<!--" * n,
                   "[x](" + " " * 8 * n + "y", "http://a" + "." * 8 * n + "x", "` " + "a" * 8 * n + "`"]
        done = subprocess.run([NODE, "--input-type=module", "-e", """
            const {parse} = await import(process.argv[1]);
            let input = "";
            for await (const part of process.stdin) input += part;
            const depth = x => x && typeof x === "object" ? 1 + Math.max(0, ...Object.values(x).map(depth)) : 0;
            console.log(JSON.stringify(JSON.parse(input).map(text => {
              const start = performance.now(), tree = parse(text);
              return [performance.now() - start, depth(tree.slice(0, 50))];
            })));""", (server.STATIC / "markdown.js").as_uri()], input=json.dumps(hostile), capture_output=True,
                              encoding="utf-8", timeout=120, check=True)
        for text, (ms, depth) in zip(hostile, json.loads(done.stdout), strict=True):
            with self.subTest(text[:12]):
                self.assertLess(ms, 3000)
                self.assertLess(depth, 300)


@unittest.skipUnless(NODE, "node is not installed")
class ToDom(unittest.TestCase):
    def test_a_hostile_page_is_text(self):
        """Whatever it holds, the only elements are Markdown's, no attribute is an on..., and what was typed is read."""
        data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-md-")))
        body = (data / "second-brain/wiki/concepts/위험한-글.md").read_text(encoding="utf-8")
        [dom] = run({"text": body, "ctx": {"targets": {"발표-준비": "concepts/발표-준비"}, "days": {}}})
        texts = []

        def walk(node):
            if isinstance(node, str):
                texts.append(node)
                return
            tag, attrs, *kids = node
            self.assertIn(tag, {"h1", "p", "a", "br"})
            runs = [name for name in attrs if name.startswith("on") or name in ("href", "src", "style")]
            self.assertFalse(runs, attrs)
            for kid in kids:
                walk(kid)
        for node in dom:
            walk(node)
        shown = "".join(texts)
        for typed in ("<img src=x onerror=\"document.title='실행됨'\">", "<script>document.title = '실행됨'</script>",
                      "[눌러 보세요](javascript:document.title='실행됨')", "[자료](data:text/html,<script>", "<b onclick=",
                      "<img src=x onerror=alert(1)>"):
            self.assertIn(typed, shown)

    def test_links_and_days(self):
        ctx = {"targets": {"a": "concepts/a"}, "days": {"2026-11-03": ["x.md"]}}
        text = "[[a#절|글 2026-11-03]] [[constructor]] 2026-11-03에 2026-11-04 12026-11-03 `2026-11-03` " \
               "[b](obsidian://open?vault=dev-brain&file=wiki/x)"
        calls, [paragraph] = run({"text": text, "ctx": ctx, "clicks": True},
                                 {"text": text + " [c](https://a.kr)", "ctx": ctx})
        self.assertEqual(calls, [["page", "concepts/a", "절"], ["missing", "constructor"], ["day", "2026-11-03"],
                                 ["page", "x", "", "dev-brain"]])
        self.assertEqual(paragraph[-1], ["a", {"class": "outside", "href": "https://a.kr", "target": "_blank",
                                               "rel": "noopener noreferrer"}, "c"])


if __name__ == "__main__":
    unittest.main()
