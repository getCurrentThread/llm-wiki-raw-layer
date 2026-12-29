# -*- coding: utf-8 -*-
"""Search over a vault: what each form of a query finds and in which order, what it says when it widened or refused one;
and `manage.py search wiki`, which merges the vaults, on the toy data folder."""
import contextlib
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from rawlayer import cli
from rawlayer.commands import search as search_command
from rawlayer.core.search import Fail
from tests.wikiview import fixtures
from wikiview import find, vault

PAGES = {"concepts/minutes.md": ("회의록 작성 규칙", "정오까지 올린다."),
         "concepts/room.md": ("모임방", "회의록 회의록 회의록을 두는 곳. 예약은 총무에게."),
         "entities/chief.md": ("총무", "회의록을 모은다. 모임방 예약도 받는다."),
         "entities/tool.md": ("AES-256 도구", "The api of the tool. 회의 준비에 쓴다."),
         "queries/order.md": ("순서", "발표 준비 순서를 정한다."),
         "schedules/day.md": ("일정", "발표 하는 날. 준비 모임"),
         "index.md": ("색인", "회의록 총무 발표 도구 순서 제비"), "log.md": ("기록", "회의록 총무 발표 도구 순서 제비")}


class Search(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="llmw-find-")))
        for rel, (title, body) in PAGES.items():
            fixtures.write(data / "second-brain/wiki" / rel, fixtures.page(rel.split("/")[0], title, body))
        cls.index = find.build(vault.load("second-brain", data))
        cls.addClassCleanup(cls.index.con.close)

    def keys(self, query, **kw):
        env = find.search(self.index, query, **kw)
        self.assertEqual(env["total"], len(env["rows"]))
        return [r["key"].split("/")[1] for r in env["rows"]]

    def test_what_a_query_finds(self):
        for query, kw, want in (
                ("회의록을", {}, {"minutes", "room", "chief"}),                  # the particle is cut
                ("회의록을", {"literal": True}, {"room", "chief"}),
                ("회의", {}, {"minutes", "room", "chief", "tool"}),              # two syllables
                ("발표 준비", {}, {"order", "day"}),
                ('"발표 준비"', {}, {"order"}),
                ("정오 OR 순서", {}, {"minutes", "order"}),
                ("회의록 -총무", {}, {"minutes"}),
                ("회의록", {"type": "entities"}, {"chief"}),
                ("AES-256", {}, {"tool"}), ("ap*", {}, {"tool"}), ("ap", {}, set()),
                ("제비", {}, set())):                                             # only index and log hold it
            with self.subTest(query, **kw):
                self.assertEqual(set(self.keys(query, **kw)), want)

    def test_a_title_comes_before_a_body(self):
        """also when the typed word has a particle, which only the bodies hold."""
        for query in ("회의록", "회의록을"):
            self.assertEqual(self.keys(query)[0], "minutes")
        self.assertEqual((self.keys("모임방")[0], self.keys("총무")[0]), ("room", "chief"))

    def test_a_relaxed_search_says_so(self):
        env = find.search(self.index, "회의록 예약을 순서 날씨")
        self.assertEqual((env["relaxed"], env["normalized_query"]), (True, "회의록 OR 예약 OR 순서 OR 날씨"))
        self.assertIn("relaxed", env["notes"][0])
        self.assertEqual([r["key"].split("/")[1] for r in env["rows"]],
                         ["chief", "room", "order", "minutes"])                 # two of the terms, then one
        for env in (find.search(self.index, "총무 예약"), find.search(self.index, "총무 날씨", literal=True)):
            self.assertFalse({"relaxed", "normalized_query", "notes"} & set(env))
        self.assertEqual(env["total"], 0)

    def test_the_envelope(self):
        env = find.search(self.index, "예약", limit=1)
        self.assertEqual((list(env), env["query"], env["total"], len(env["rows"])),
                         (["query", "total", "rows"], "예약", 2, 1))
        row = find.search(self.index, "총무 모은다")["rows"][0]
        self.assertEqual(row, {"key": "entities/chief", "title": "총무", "type": "entities", "updated": "2026-11-20",
                               "path": "entities/chief.md", "snippet": "회의록을 \ue010모은다\ue011. 모임방 예약도 받는다."})

    def test_a_refused_query(self):
        for query in ("", "-회의록", '"회의록', "room:회의록", "회의록 OR -총무"):
            with self.subTest(query), self.assertRaises(Fail) as e:
                find.search(self.index, query)
            self.assertTrue(e.exception.args[0] == "usage" and e.exception.args[1].startswith("bad query: "))

    def test_any_thread_searches_an_index(self):
        """the viewer answers each request in a thread of its own."""
        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(lambda _: self.keys("회의록을"), range(200)))
        self.assertEqual(got, [self.keys("회의록을")] * 200)


class Command(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = fixtures.make(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="llmw-toy-")))

    def run_search(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            rc = cli.main(["search", *argv])
        return rc, out.getvalue(), err.getvalue()

    def wiki(self, *argv):
        rc, out, err = self.run_search("wiki", *argv, "--data", str(self.data))
        self.assertEqual((rc, err), (0, ""))
        return out

    def test_the_vaults_take_turns(self):
        """Each vault's own order is kept, a row names its vault and the file to read, and nothing is written."""
        before = sorted(self.data.rglob("*"))
        env = json.loads(self.wiki("모임 OR 도구", "--limit", "7"))
        alone = [json.loads(self.wiki("모임 OR 도구", "--vault", name)) for name in vault.STATES]
        self.assertEqual([r["vault"] for r in env["rows"][:4]], ["second-brain", "dev-brain"] * 2)
        self.assertEqual((env["total"], len(env["rows"])), (sum(e["total"] for e in alone), 7))
        for name, e in zip(vault.STATES, alone):
            mine = [r for r in env["rows"] if r["vault"] == name]
            self.assertEqual(mine, e["rows"][:len(mine)])
        for row in env["rows"]:
            self.assertTrue(Path(row["path"]).is_file())
            self.assertNotIn("\ue010", row["snippet"])
        self.assertIn("[", env["rows"][0]["snippet"])
        self.assertEqual(sorted(self.data.rglob("*")), before)

    def test_a_vault_that_relaxed_gives_way(self):
        """`색인 메모리` is in dev-brain; second-brain holds only one of the words. In neither: both relax."""
        env = json.loads(self.wiki("색인 메모리 책장"))
        self.assertEqual(({r["vault"] for r in env["rows"]}, "relaxed" in env), ({"dev-brain"}, False))
        env = json.loads(self.wiki("책장 회의록 날씨"))
        self.assertEqual(({r["vault"] for r in env["rows"]}, env["relaxed"]), (set(vault.STATES), True))
        self.assertEqual(json.loads(self.wiki("날씨"))["total"], 0)

    def test_lines(self):
        out = self.wiki("발표 날씨", "--format", "lines", "--type", "query").splitlines()
        self.assertEqual(out[0], "# wiki total=1 shown=1 relaxed")
        self.assertTrue(out[1].startswith("# note: no page holds every term"))
        path = self.data / "second-brain/wiki/queries/발표-순서는-어떻게-정하나-2026-11-20-090000.md"
        self.assertTrue(out[2].startswith(f"2026-11-20 | second-brain | 발표 순서는 어떻게 정하나 | {path} | # [발표] 순서는"))

    def test_refusals(self):
        for argv, why in ((["-회의록 규칙", "--data", str(self.data)], "cannot start with an excluded"), ([], "required: QUERY"),
                          (["a", "--limit", "0"], "--limit"), (["a", "--type", "concepts"], "invalid choice"),
                          (["회의록", "--data", str(self.data / "jobs")], "no vault 'second-brain'"),
                          (["a", "--vault", "other"], "invalid choice")):
            with self.subTest(argv):
                rc, out, err = self.run_search("wiki", *argv)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn(why, err)
        self.assertIn("wiki: the wiki vaults", self.run_search("회의록")[2])

    def test_an_error_is_one_line(self):
        with mock.patch.object(Path, "open", side_effect=PermissionError("held")):
            self.assertEqual(self.run_search("wiki", "발표", "--data", str(self.data)),
                             (1, "", "search: error PermissionError: held\n"))

    def test_search_help_names_it_first(self):
        with mock.patch.object(search_command, "search_all", return_value=0) as every:
            rc, out, _err = self.run_search("--help")
        self.assertEqual((rc, every.call_count, out.startswith("search wiki: ")), (0, 1, True))


if __name__ == "__main__":
    unittest.main()
