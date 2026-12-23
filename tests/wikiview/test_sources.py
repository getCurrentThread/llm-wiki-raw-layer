# -*- coding: utf-8 -*-
"""The raw sources: on generated files the days and their lines are those of a parser that reads line by line; on the
toy vaults, the list, the days of a page and what is no source."""
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.wikiview import fixtures
from tests.wikiview.test_vault import forall
from wikiview import sources, vault

LINES = ("- 09:00 첫 말", "  이어지는 줄", "", "", "## 회의", "## 2026-11-03 저녁", "  ## 2026-11-04", "### 2026-11-04",
         "- 10:30 \u2028 한 줄 \x0c 안의 글자", "## 2026-11-01", "## 2026-11-02", "## 2026-11-03\t", "## 2026-11-02")
DAY = re.compile(r"## (\d{4}-\d\d-\d\d)[ \t]*")


def get(site, route, **query):
    return sources.ROUTES["GET", route](site, query, None)


def trimmed(lines):
    """Without the empty lines at both ends."""
    full = [i for i, line in enumerate(lines) if line]
    return lines[full[0]:full[-1] + 1] if full else []


class Case(unittest.TestCase):
    def site(self):
        """A stand-in for the server's site over a new toy folder."""
        data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-sources-")))
        return SimpleNamespace(data=data, vault=lambda name: vault.load(name, data))


class Generated(unittest.TestCase):
    def test_the_lines_of_every_day(self):
        """For all files: the parts are the days in the order of their first heading, a heading that comes again a line
        like any other; the answers for a part, each begun where the one before said, hold its lines once."""
        def check(rnd, data):
            body = rnd.choice(([], ["# 제목 하나"], ["# 이름", "하나 둘"], ["", "# 제목 하나", "", "들어가는 말"])) \
                + rnd.choices(LINES, k=rnd.randrange(14))
            front = rnd.choice(([], ["---", 'title: "이름  하나\\n둘"', "---"], ["---", "source_app: x", "---"]))
            text = rnd.choice(("\n", "\r\n")).join(front + body) + rnd.choice(("", "\n"))
            fixtures.write(data / "dev-brain/raw/sources/app/방/2026-11.md", text)
            fixtures.write(data / "dev-brain/wiki/index.md", "")
            want, day = {}, ""
            for line in body:
                m = DAY.fullmatch(line)
                if m and m[1] not in want:
                    day = m[1]
                    want[day] = []
                else:
                    want.setdefault(day, []).append(line)
            want = {day: trimmed(lines) for day, lines in ({"": []} | want).items()}
            if len(want) > 1 and (want[""] in ([], ["# 제목 하나"]) or len(front) == 3 and want[""] == ["# 이름", "하나 둘"]
                                  and "title" in front[1]):
                del want[""]
            site = SimpleNamespace(vault=lambda name: vault.load(name, data))
            for day, lines in want.items():
                got, start = [], 0
                while start is not None:
                    status, answer = get(site, "/api/source", vault="dev-brain", name="app/방/2026-11.md", day=day,
                                         **{"from": str(start)})
                    self.assertEqual((status, answer["day"]), (200, day))
                    self.assertLessEqual(len(answer["lines"]), 3)
                    got += answer["lines"]
                    start = answer["next"]
                self.assertEqual(got, lines)
                self.assertEqual(answer["days"], [{"day": d, "lines": len(x)} for d, x in want.items()])
                self.assertEqual(answer["title"], "이름 하나 둘" if len(front) == 3 and "title" in front[1] else "2026-11")
        with mock.patch.object(sources, "LINES", 3):
            forall(check, 150)


class Toy(Case):
    def test_the_list(self):
        """The vault's own sources and the one of dev-brain a page cites; files an ingest does not take are left out."""
        site = self.site()
        for name in (".obsidian/x.md", "manual/.x.md", "manual/표.xlsx", "혼자.txt"):
            fixtures.write(site.data / "second-brain/raw/sources" / name, "x")
        status, answer = get(site, "/api/sources", vault="second-brain")
        rows = {row["name"]: row for row in answer["sources"]}
        self.assertEqual((status, set(rows)), (200, {*fixtures.SECOND_RAW, fixtures.SESSION, "혼자.txt"}))
        self.assertEqual(rows[fixtures.NOTICE], {
            "name": fixtures.NOTICE, "app": "mattermost", "container": "독서 모임 공지 (1a2b3c4d)", "file": "2026-11.md",
            "size": len(fixtures.SECOND_RAW[fixtures.NOTICE].encode()), "days": 3, "pages": 5})
        self.assertEqual([rows[fixtures.GUIDE][k] for k in ("app", "container", "days", "pages")], ["manual", "", 0, 2])
        self.assertEqual([rows["혼자.txt"][k] for k in ("app", "container")], ["", ""])
        self.assertEqual({row["name"] for row in get(site, "/api/sources", vault="dev-brain")[1]["sources"]},
                         set(fixtures.DEV_RAW))
        fixtures.write(site.data / "dev-brain/raw/sources/새 글.md", "x")
        self.assertIn("새 글.md", [row["name"] for row in get(site, "/api/sources", vault="dev-brain")[1]["sources"]])

    def test_the_list_does_not_wait_for_the_files(self):
        """Out of time, a file not read yet has null days; the next answer reads on, however long the walk of the
        folders takes, and nothing twice."""
        site, walk = self.site(), os.walk

        def slow(root):
            time.sleep(0.05)
            return walk(root)
        with mock.patch.object(sources, "SPEND", 0):
            rows = get(site, "/api/sources", vault="dev-brain")[1]["sources"]
        self.assertEqual([row["days"] for row in rows], [None, None])
        self.assertTrue(all(row["size"] for row in rows))
        with mock.patch.object(sources, "SPEND", 0.02), mock.patch.object(os, "walk", slow):
            self.assertEqual(get(site, "/api/sources", vault="dev-brain")[1]["sources"][0]["days"], 2)
        self.assertEqual([row["days"] for row in get(site, "/api/sources", vault="dev-brain")[1]["sources"]], [2, 1])
        read = site.vault("dev-brain")
        site.vault = lambda _name: read
        with mock.patch.object(sources, "HEADING", None):       # what looks for the days of a file fails
            get(site, "/api/sources", vault="dev-brain")
            get(site, "/api/source", vault="dev-brain", name=fixtures.SESSION, day="2026-11-12")

    def test_a_day_over_the_cap(self):
        site = self.site()
        ask = {"vault": "second-brain", "name": fixtures.CHAT, "day": "2026-10-12"}
        first = get(site, "/api/source", **ask)[1]
        rest = get(site, "/api/source", **ask, **{"from": str(first["next"])})[1]
        self.assertEqual([(len(a["lines"]), a["next"]) for a in (first, rest)], [(2000, 2000), (500, None)])
        self.assertIn(" 0번째 말", first["lines"][0])
        self.assertIn(" 2000번째 말", rest["lines"][0])
        self.assertEqual(get(site, "/api/source", **ask, **{"from": "9999"})[1]["lines"], [])
        self.assertEqual(get(site, "/api/source", **ask, **{"from": "-1"})[0], 400)

    def test_one_source(self):
        """Without a day the first; the pages that cite it; a source without days is one part, its frontmatter apart; of
        two with one name the vault's own."""
        site = self.site()
        fixtures.write(site.data / "second-brain/raw/sources" / fixtures.SESSION, "이 vault의 글")
        self.assertEqual(get(site, "/api/source", vault="second-brain", name=fixtures.SESSION)[1]["lines"],
                         ["이 vault의 글"])
        answer = get(site, "/api/source", vault="second-brain", name=fixtures.NOTICE)[1]
        self.assertEqual((answer["title"], answer["day"], answer["lines"]),
                         ("독서 모임 공지 2026-11", "2026-11-02", ["- 09:00 모임방 예약은 이제 하루 전까지 받습니다."]))
        self.assertIn({"key": "concepts/발표-준비", "title": "발표 준비", "type": "concept"}, answer["pages"])
        self.assertEqual(len(answer["pages"]), 5)
        answer = get(site, "/api/source", vault="second-brain", name=fixtures.GUIDE)[1]
        self.assertEqual((answer["days"], answer["day"], answer["lines"][0]),
                         ([{"day": "", "lines": 7}], "", "# 모임방 이용 안내"))

    def test_what_stands_before_the_first_day(self):
        """An introduction, or the mails before one that has such a line, is the first part; a title over several lines
        is none, since the frontmatter has it."""
        site = self.site()
        front = '---\ntitle: "모임 {}"\n---\n\n# 모임 회의록\n'
        for name, text, days in (
                ("쪽.md", "\n들어가는 말\n\n## 2026-11-03\n\n정했다.\n", ["", "2026-11-03"]),
                ("제목.md", "\n## 2026-11-03\n\n정했다.\n", ["2026-11-03"]),
                ("긴 제목.md", "둘째 줄\n\n## 2026-11-03\n\n정했다.\n", ["2026-11-03"])):
            title = "회의록 둘째 줄" if name == "긴 제목.md" else "회의록"
            fixtures.write(site.data / "second-brain/raw/sources" / name, front.format(title) + text)
            row = next(r for r in get(site, "/api/sources", vault="second-brain")[1]["sources"] if r["name"] == name)
            answer = get(site, "/api/source", vault="second-brain", name=name)[1]
            self.assertEqual([row["day"] for row in answer["days"]], days, name)
            self.assertEqual(answer["lines"], ["정했다."] if days[0] else ["# 모임 회의록", "", "들어가는 말"])
            self.assertEqual(row["days"], 1)

    def test_what_is_no_source(self):
        """A name is a file the walk found, not a path: whatever else it says, from a client or from a page."""
        site = self.site()
        outside = ("../../schema.md", "../../../dev-brain/schema.md", str(site.data / "second-brain/schema.md"),
                   "manual/../" + fixtures.GUIDE, fixtures.GUIDE.replace("/", "\\"), "manual", "", ".", "없는.md")
        for name in outside:
            self.assertEqual(get(site, "/api/source", vault="second-brain", name=name), (404, {"error": "source"}))
        self.assertEqual(get(site, "/api/source", vault="second-brain", name=fixtures.NOTICE, day="2026-12-31"),
                         (404, {"error": "day"}))
        fixtures.write(site.data / "second-brain/schema.md", "## 2026-11-02\n")
        v = site.vault("second-brain")
        page = v.pages["entities/달빛-독서회"]._replace(sources=outside, text="2026-11-02")
        self.assertEqual(sources.days(site, v, page), {})

    def test_the_days_of_a_page(self):
        """Dates of the body, not of the frontmatter, that are a day of a source it cites, also one in dev-brain."""
        site = self.site()
        v = site.vault("second-brain")
        self.assertEqual(sources.days(site, v, v.pages["entities/달빛-독서회"]),
                         {"2026-11-03": [fixtures.NOTICE], "2026-11-05": [fixtures.NOTICE]})
        self.assertEqual(sources.days(site, v, v.pages["sources/도구-대화"]), {"2026-11-10": [fixtures.SESSION]})
        self.assertEqual(sources.days(site, v, v.pages["entities/모임방"]), {})
        both = v.pages["entities/달빛-독서회"]._replace(sources=(fixtures.CHAT, fixtures.NOTICE),
                                                   text="2026-11-02 2026-10-12")
        self.assertEqual(sources.days(site, v, both), {"2026-10-12": [fixtures.CHAT], "2026-11-02": [fixtures.NOTICE]})

    def test_a_file_that_changes(self):
        """The next answer has the file as it is, also at the same size; one that is gone is no source, though the last
        walk had it."""
        site = self.site()
        path = site.data / "second-brain/raw/sources" / fixtures.NOTICE
        ask = {"vault": "second-brain", "name": fixtures.NOTICE}
        get(site, "/api/source", **ask)
        fixtures.write(path, fixtures.SECOND_RAW[fixtures.NOTICE].replace("독서", "산책").replace("11-02", "11-01"))
        os.utime(path, ns=(1, 1))
        answer = get(site, "/api/source", **ask)[1]
        self.assertEqual((answer["title"], answer["day"]), ("산책 모임 공지 2026-11", "2026-11-01"))
        path.unlink()
        self.assertEqual(get(site, "/api/source", **ask)[0], 404)
        v = site.vault("second-brain")
        self.assertEqual(sources.days(site, v, v.pages["entities/달빛-독서회"]), {})

    def test_a_file_that_is_held_open(self):
        """Windows refuses to open a file while another program replaces it or holds it: it is tried again. After that
        its days are those last read, or unknown, its text is refused, and the other sources are as ever."""
        site, path_open, refusals = self.site(), Path.open, []
        v = site.vault("second-brain")
        site.vault, page = lambda _name: v, v.pages["entities/달빛-독서회"]
        path = site.data / "second-brain/raw/sources" / fixtures.NOTICE

        def refuse(this, *args, **kwargs):
            if this == path and refusals:
                raise refusals.pop()
            return path_open(this, *args, **kwargs)

        def answers():
            rows = {row["name"]: row["days"] for row in get(site, "/api/sources", vault="second-brain")[1]["sources"]}
            day = get(site, "/api/source", vault="second-brain", name=fixtures.NOTICE, day="2026-11-03")
            return list(sources.days(site, v, page)), rows, day[0], day[1].get("error")

        every = {fixtures.NOTICE: 3, fixtures.CHAT: 3, fixtures.GUIDE: 0, fixtures.SESSION: 2}
        with mock.patch.object(Path, "open", refuse), mock.patch.object(time, "sleep"):
            refusals += [PermissionError()] * 99
            days, rows, *day = answers()
            self.assertEqual((days, day), ([], [423, "busy"]))
            self.assertLessEqual({**every, fixtures.NOTICE: None}.items(), rows.items())
            refusals[1:] = []
            days, rows, *day = answers()
            self.assertEqual((days, day), (["2026-11-03", "2026-11-05"], [200, None]))
            self.assertLessEqual(every.items(), rows.items())
            os.utime(path, ns=(1, 1))
            refusals += [PermissionError()] * 99
            days, rows, *day = answers()
            self.assertEqual((days, day), (["2026-11-03", "2026-11-05"], [423, "busy"]))
            self.assertLessEqual(every.items(), rows.items())


if __name__ == "__main__":
    unittest.main()
