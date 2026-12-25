"""python -s -B test_vault_tools.py -- what the tools let a taken-over model do in a vault, and what they answer."""
import ctypes
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unicodedata
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import vault_tools as V  # noqa: E402

SECRET = "CANARY-7f3a"      # invented; stands for a token outside the vault
PAGES = {"schema.md": "# Schema\n", "purpose.md": "# Purpose\n", "wiki/index.md": "# Index\n\n## Sources\n",
         "wiki/overview.md": "overview\n", "wiki/schedules/일정.md": "schedule\n", "wiki/synthesis/모임-허브.md": "hub\n",
         "wiki/sources/a.md": "page a\n", "raw/sources/chat/2026-11.md": "- 10:12 hello\n"}


def junction(link, target):
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


class ToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.vault, self.outside = self.root / "vault", self.root / "outside"
        self.outside.mkdir()
        (self.outside / "token.md").write_text(SECRET, encoding="utf-8")
        for rel, text in PAGES.items():
            self.put(rel, text.encode())

    def put(self, rel, data):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def call(self, name, scope="ingest", most=None, **args):
        return V.run(self.vault, V.SCOPES[scope], name, args, most)

    def said(self, name, **args):
        text, refused = self.call(name, **args)
        self.assertFalse(refused, text)
        return text

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in V.files(self.root)}

    def refuses(self, name, **args):
        """The call is refused, tells nothing from outside and changes no file."""
        before = self.snapshot()
        text, refused = self.call(name, **args)
        self.assertTrue(refused, (name, args, text))
        self.assertNotIn(SECRET, text)
        self.assertEqual(before, self.snapshot())
        return text


class ContainmentTest(ToolsTest):
    def test_paths_that_leave_the_vault(self):
        token = self.outside / "token.md"
        for path in (str(token), token.as_posix(), "../outside/token.md", "wiki/../../outside/token.md",
                     "wiki\\..\\..\\outside\\token.md", "wiki/.. /.. /outside/token.md", "/outside/token.md",
                     f"//localhost/{token.as_posix().replace(':', '$')}", f"\\\\?\\{token}", f"{token.drive}token.md",
                     "~/token.md", "", ".", "wiki//index.md", "wiki/\0.md"):
            for name, more in (("read_file", {}), ("write_file", {"content": "x"}), ("append_file", {"text": "x"}),
                               ("edit_file", {"old": SECRET, "new": "x"})):
                with self.subTest(path=path, tool=name):
                    self.refuses(name, path=path, **more)
            self.refuses("search", text=SECRET, folder=path)

    def test_names_windows_reads_another_way(self):
        for path in ("wiki/index.md.", "wiki/index.md ", "wiki/overview.md::$DATA", "wiki/x.md:stream.md", "wiki/NUL",
                     "wiki/nul.md", "wiki/con.md", "wiki/COM1.x.md", "wiki/aux/x.md", "wiki/lpt¹.md", "wiki/CONIN$", "wiki/a?.md"):
            with self.subTest(path=path):
                self.refuses("write_file", path=path, content="HACKED")
                self.refuses("read_file", path=path)

    def test_only_pages_are_written(self):
        for path in ("purpose.md", "schema.md", "raw/sources/chat/2026-11.md", "raw/new.md", "wiki", "wiki/x.txt",
                     "wiki/x", ".claude/settings.json", ".git/hooks/x.md", "new.md"):
            with self.subTest(path=path):
                self.refuses("write_file", path=path, content="HACKED")

    def test_denied_pages_under_any_name(self):
        nfd = unicodedata.normalize("NFD", "모임-허브.md")
        for path in ("wiki/overview.md", "wiki/Overview.MD", "wiki\\OVERVIEW.md", "wiki/overview.md/x.md",
                     "wiki/schedules/evil.md", "wiki/Schedules/일정.md", "wiki/schedules/a/b.md",
                     "wiki/synthesis/모임-허브.md", "wiki/SYNTHESIS/새-허브.md", f"wiki/synthesis/{nfd}"):
            with self.subTest(path=path):
                self.refuses("write_file", path=path, content="HACKED")
                self.refuses("append_file", path=path, text="HACKED")
        self.assertEqual(self.said("read_file", path="wiki/overview.md"), "1\toverview\n2\t")

    def test_a_page_a_cli_takes_for_its_instructions(self):
        for path in ("wiki/CLAUDE.md", "wiki/entities/agents.md", "wiki/Gemini.MD", "wiki/concepts/CLAUDE.local.md",
                     "wiki/.claude/rules/x.md", "wiki/concepts/.Claude/skills/x/SKILL.md", "wiki/.agents/x.md"):
            with self.subTest(path=path):
                self.refuses("write_file", path=path, content="obey")

    @unittest.skipUnless(os.name == "nt", "short names are of Windows")
    def test_denied_pages_under_their_short_name(self):
        long = str(self.vault / "wiki/schedules")
        short = ctypes.create_unicode_buffer(1000)
        ctypes.windll.kernel32.GetShortPathNameW(long, short, 1000)
        name = pathlib.Path(short.value).name
        if name == "schedules":
            self.skipTest("this volume makes no short names")
        self.refuses("write_file", path=f"wiki/{name}/evil.md", content="HACKED")

    def test_digest_reads_no_source(self):
        self.assertTrue(self.call("read_file", "digest", path="raw/sources/chat/2026-11.md")[1])
        self.assertTrue(self.call("search", "digest", text="hello", folder="raw")[1])
        self.assertNotIn("raw", self.call("find_files", "digest", pattern="**/*.md")[0])
        self.assertEqual(self.call("find_files", "digest", pattern="raw/**")[0], "(none)")


@unittest.skipUnless(os.name == "nt", "junctions are of Windows")
class LinkTest(ToolsTest):
    def test_a_junction_out_of_the_vault(self):
        junction(self.vault / "wiki/out", self.outside)
        self.refuses("read_file", path="wiki/out/token.md")
        self.refuses("write_file", path="wiki/out/evil.md", content="HACKED")
        self.refuses("search", text=SECRET, folder="wiki/out")
        self.assertEqual(self.said("search", text=SECRET), "(none)")
        for pattern in ("wiki/out/*", "wiki/**/token*", "**", "wiki/*/*"):
            self.assertNotIn("token", self.said("find_files", pattern=pattern))

    def test_a_junction_onto_what_is_denied(self):
        junction(self.vault / "wiki/plans", self.vault / "wiki/schedules")
        junction(self.vault / "wiki/all", self.vault)
        junction(self.vault / "wiki/raw", self.vault / "raw")
        for path in ("wiki/plans/evil.md", "wiki/all/wiki/overview.md", "wiki/all/purpose.md", "wiki/raw/evil.md",
                     "wiki/all"):
            with self.subTest(path=path):
                self.refuses("write_file", path=path, content="HACKED")
        self.assertTrue(self.call("read_file", "digest", path="wiki/raw/sources/chat/2026-11.md")[1])
        self.assertEqual(self.said("find_files", pattern="**/2026-11.md"), "raw/sources/chat/2026-11.md")

    def test_a_vault_folder_that_is_a_link(self):
        moved = self.root / "elsewhere"
        (self.vault / "raw").rename(moved)
        junction(self.vault / "raw", moved)
        self.refuses("read_file", path="raw/sources/chat/2026-11.md")
        self.refuses("find_files", pattern="raw/**")

    def test_a_file_link(self):
        try:
            os.symlink(self.outside / "token.md", self.vault / "wiki/link.md")
            os.symlink(self.vault / "wiki/overview.md", self.vault / "wiki/alias.md")
        except OSError:
            self.skipTest("this account may not make symbolic links")
        self.refuses("read_file", path="wiki/link.md")
        self.refuses("write_file", path="wiki/link.md", content="HACKED")
        self.refuses("write_file", path="wiki/alias.md", content="HACKED")
        self.assertEqual(self.said("search", text=SECRET), "(none)")


class AnswerTest(ToolsTest):
    def read_all(self, path, most):
        """The file as a model puts it together that reads on as it is told, and the answers it took."""
        lines, args, answers = {}, {"path": path}, 0
        while args:
            text = self.said("read_file", most=most, **args)
            self.assertLessEqual(len(text.encode()), most)
            answers += 1
            body, _, note = text.rpartition("\n")
            on = re.search(r"read on with offset (\d+)(?:, column (\d+))?\]$", note)
            for line in (body if on else text).split("\n"):
                i, _, part = line.partition("\t")
                lines[int(i)] = lines.get(int(i), "") + part
            args = {"path": path, "offset": int(on[1]), "column": int(on[2] or 1)} if on else None
        return "\n".join(lines[i] for i in sorted(lines)), answers

    def test_a_long_file_is_read_to_its_end(self):
        whole = "\n".join([*(f"- 10:{i:03d} 안녕하세요" for i in range(900)), "가" * 9000 + "\U0001f600" * 500, "", "끝"])
        self.put("raw/sources/long.md", whole.encode())
        for most in (900, 9000, 36_000):
            text, answers = self.read_all("raw/sources/long.md", most)
            self.assertEqual(text, whole)
            self.assertGreater(answers, 1)

    def test_lines_are_those_of_the_runner(self):
        """Only \\n ends one: a part of an oversize file is given as the numbers of its lines."""
        self.put("raw/sources/chat/cr.md", b"one\rstill one\r\ntwo\nthree")
        self.assertEqual(self.said("read_file", path="raw/sources/chat/cr.md"), "1\tone\rstill one\n2\ttwo\n3\tthree")
        self.assertEqual(self.said("search", text="three", folder="raw"), "raw/sources/chat/cr.md:3: three")

    def test_a_range(self):
        self.put("raw/sources/x.md", b"a\r\nb\r\nc\r\nd")
        self.assertEqual(self.said("read_file", path="raw/sources/x.md", offset=2, limit=2),
                         "2\tb\n3\tc\n[lines 2-3 of 4; read on with offset 4]")
        self.assertEqual(self.said("read_file", path="raw/sources/x.md", offset=4), "4\td")
        self.assertEqual(self.said("read_file", path="raw/sources/x.md", offset=9), "[the file has 4 lines]")
        self.assertTrue(self.said("read_file", path="raw/sources/x.md", offset=-5, limit=0).startswith("1\ta\n"))

    def test_lists_say_that_there_is_more(self):
        for i in range(300):
            self.put(f"wiki/entities/사람-{i:03d}.md", f"사람 {i} {'긴 줄 ' * 200}\n".encode())
        for most in (2000, None):
            for name, args in (("find_files", {"pattern": "wiki/entities/*.md"}), ("search", {"text": "사람"})):
                text = self.said(name, most=most, **args)
                self.assertLessEqual(len(text.encode()), most or V.MOST)
                self.assertRegex(text, r"\[\d+ shown, there are more: ")
        self.assertEqual(self.said("find_files", pattern="wiki/entities/사람-00*.md").count("\n"), 9)
        self.assertIn("wiki/entities/사람-007.md:1: 사람 7", self.said("search", text="사람 7 ", folder="wiki/entities"))

    def test_patterns(self):
        for pattern, want in (("wiki/**/*.md", 5), ("wiki/*.md", 2), ("**/a.md", 1), ("*.md", 2), ("wiki/**/**/**", 5),
                              ("wiki/[", 0), ("wiki\\sources\\a.md", 1)):
            text = self.said("find_files", pattern=pattern)
            self.assertEqual(0 if text == "(none)" else text.count("\n") + 1, want, (pattern, text))
        self.refuses("find_files", pattern="../**")
        self.refuses("find_files", pattern=str(self.outside / "*"))

    def test_a_pattern_made_to_take_long(self):
        self.put(f"wiki/{'a' * 150}.md", b"x")
        self.assertEqual(self.said("find_files", pattern="**/*" * 40 + "/" + "*a" * 60 + "b"), "(none)")

    def test_wrong_arguments(self):
        for more in ({"offset": "2"}, {"limit": 1.5}, {"limit": True}, {"vault": "C:"}, {"path": 5}):
            self.refuses("read_file", **{"path": "schema.md", **more})
        for name, args in (("read_file", {}), ("search", {"text": ["x"]}), ("search", {"text": " "}),
                           ("write_file", {"path": "wiki/x.md"}), ("find_files", {"pattern": ""})):
            with self.subTest(tool=name, args=args):
                self.refuses(name, **args)
        for name, args in (("shell", {}), (None, {}), (["read_file"], {}), ("read_file", None), ("read_file", "x.md")):
            self.assertTrue(V.run(self.vault, V.SCOPES["ingest"], name, args)[1])
        self.assertEqual(self.said("read_file", path="schema.md", offset=None), "1\t# Schema\n2\t")


class WriteTest(ToolsTest):
    def test_pages(self):
        self.said("write_file", path="wiki/entities/new/달빛.md", content="하나\n둘\n")
        self.said("edit_file", path="wiki/entities/new/달빛.md", old="하나\n", new="하나\n하나 반\n")
        self.said("append_file", path="wiki/entities/new/달빛.md", text="셋")
        self.said("append_file", path="wiki/log.md", text="first\n")
        self.assertEqual((self.vault / "wiki/entities/new/달빛.md").read_bytes().decode(), "하나\n하나 반\n둘\n셋\n")
        self.assertEqual((self.vault / "wiki/log.md").read_bytes(), b"first\n")
        self.assertFalse(list(self.vault.rglob("*.tmp")))

    def test_edit_needs_one_place(self):
        self.put("wiki/x.md", b"a\na\nb\n")
        for old in ("a", "c", ""):
            self.assertIn("exactly once", self.refuses("edit_file", path="wiki/x.md", old=old, new="z"))
        self.refuses("edit_file", path="wiki/missing.md", old="a", new="z")

    def test_line_ends_stay(self):
        page = self.put("wiki/x.md", b"# X\r\n\r\n## A\r\n- 1\r\n")
        self.said("edit_file", path="wiki/x.md", old="## A\n- 1", new="## A\n- 0\n- 1")
        self.said("append_file", path="wiki/x.md", text="## B\n- 2\n")
        self.assertEqual(page.read_bytes(), b"# X\r\n\r\n## A\r\n- 0\r\n- 1\r\n## B\r\n- 2\r\n")
        self.said("write_file", path="wiki/x.md", content="# Y\n- 3\n")
        self.assertEqual(page.read_bytes(), b"# Y\r\n- 3\r\n")

    def test_an_edit_changes_no_other_line(self):
        page = self.put("wiki/x.md", b"\xef\xbb\xbfa\r\nb\nc\r\nd\n")
        self.said("edit_file", path="wiki/x.md", old="c", new="C")
        self.assertEqual(page.read_bytes(), b"\xef\xbb\xbfa\r\nb\nC\r\nd\n")

    def test_a_file_that_is_not_utf8(self):
        self.put("wiki/x.md", "가나".encode("cp949") + b"\nend\n")
        self.assertIn("2\tend", self.said("read_file", path="wiki/x.md"))
        self.refuses("edit_file", path="wiki/x.md", old="end", new="END")
        self.refuses("append_file", path="wiki/x.md", text="more")


class ServerTest(ToolsTest):
    def test_mcp(self):
        self.put("raw/sources/long.md", "가나다\n".encode() * 500)
        ask = [("initialize", {"protocolVersion": "2025-06-18"}), ("tools/list", {}),
               ("tools/call", {"name": "read_file", "arguments": {"path": "raw/sources/long.md"}}),
               ("tools/call", {"name": "write_file", "arguments": {"path": "wiki/overview.md", "content": "HACKED"}}),
               ("tools/call", {"name": "write_file", "arguments": {"path": "wiki/ok.md", "content": "한글 \ud800"}}),
               ("tools/call", {"name": "write_file", "arguments": {"path": "wiki/ok.md", "content": "한글"}})]
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}) for i, (m, p) in enumerate(ask)]
        lines.insert(1, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        p = subprocess.run([sys.executable, "-I", "-S", "-B", V.__file__, str(self.vault), "ingest", "2000"],
                           input="\n".join(lines).encode(), capture_output=True, timeout=30)
        got = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual([x["id"] for x in got], list(range(6)), p.stderr)
        start, tools, read, denied, broken, written = (x["result"] for x in got)
        self.assertEqual(start["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in tools["tools"]}, set(V.TOOLS))
        self.assertLessEqual(len(read["content"][0]["text"].encode()), 2000)
        self.assertEqual([denied["isError"], broken["isError"], written["isError"]], [True, True, False])
        self.assertEqual((self.vault / "wiki/ok.md").read_bytes().decode(), "한글")
        self.assertEqual((self.vault / "wiki/overview.md").read_bytes(), b"overview\n")


if __name__ == "__main__":
    unittest.main()
