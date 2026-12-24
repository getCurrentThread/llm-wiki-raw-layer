# -*- coding: utf-8 -*-
"""The message search of the viewer over a real socket: the apps' own searches run on the toy ledgers of ledgers.py."""
import contextlib
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.wikiview import ledgers, test_server
from wikiview import messages
from wikiview.find import MARK

ROWS = ledgers.MESSAGES
PLAIN = dict.fromkeys(map(ord, MARK))


def shown(row):
    """(app, date, place, sender, text) of a row of an answer, unmarked."""
    return tuple(row[key].translate(PLAIN) for key in ("app", "date", "place", "sender", "text"))


def holding(word, *apps):
    """The toy messages with `word`, as shown() gives them; a mail's text begins with whom it was sent to."""
    return {(app, date, place, sender, ("me@example.org\n\n" if app == "gmail" else "") + text)
            for app in apps or ROWS for date, place, sender, text in ROWS[app] if word in text}


class Asked(test_server.Served):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ledgers.make(cls.data)

    def messages(self, q, **query):
        status, body = self.get("/api/messages", q=q, **query)
        self.assertEqual(status, 200, body)
        return body


class Search(Asked):
    def test_the_apps(self):
        """Every app of the project, and which of them have an index in this folder."""
        self.assertEqual(self.get("/api/messages/apps"), (200, {"apps": [
            {"name": name, "ready": name in ROWS}
            for name in ("claudecode", "discord", "gmail", "kakaotalk", "mattermost", "notion")]}))

    def test_a_data_folder_that_cannot_be_read(self):
        """After a new Windows the messages are there, and only the rights to them are missing."""
        with mock.patch.object(messages.bootstrap, "locked", return_value=True):
            status, body = self.get("/api/messages/apps")
        self.assertEqual((status, body["error"]), (409, "locked"))
        self.assertRegex(body["message"], "데이터는 그대로 있지만.*설정의 ‘데이터 폴더’")

    def test_who_said_what_when_and_where(self):
        got = self.messages("회의")
        self.assertEqual({shown(row) for row in got["rows"]},
                         holding("회의") | {row for row in holding("회차") if row[2] == "지난 회의록"})
        self.assertEqual((got["total"], got["relaxed"], got["apps"]), (9, False, {
            "claudecode": {"total": 2}, "discord": {"total": 2}, "gmail": {"total": 2}, "kakaotalk": {"total": 2},
            "mattermost": {"total": 1}}))
        self.assertTrue(all("\ue010회의\ue011" in row["text"] + row["place"] for row in got["rows"]))

    def test_one_app_a_time_and_the_newest_first(self):
        got = self.messages("회의", app="discord", sort="newest")
        self.assertEqual([row["date"] for row in got["rows"]], ["2026-11-02 20:01", "2026-11-02 20:00"])
        self.assertEqual(got["apps"], {"discord": {"total": 2}})
        got = self.messages("회의", since="2026-11-02", until="2026-11-03", sort="newest")
        self.assertEqual([row["date"] for row in got["rows"]],
                         ["2026-11-03 18:40", "2026-11-03 09:00", "2026-11-02 20:01", "2026-11-02 20:00"])
        got = self.messages("회의", limit="3")
        self.assertEqual((got["total"], len(got["rows"])), (9, 3))
        self.assertEqual(self.messages("회의", app="notion"), {"total": 0, "relaxed": False, "rows": [], "apps": {}})

    def test_the_messages_around(self):
        row, = self.messages("떡볶이", context="2")["rows"]
        self.assertEqual(row["context"], [{"hit": True}, *(
            {"date": date, "sender": sender, "text": " ".join(text.split())}
            for date, _place, sender, text in ROWS["discord"][1:3])])
        self.assertNotIn("context", self.messages("떡볶이")["rows"][0])

    def test_a_long_text_has_its_part_with_the_words(self):
        row, = self.messages("가습기", app="gmail")["rows"]
        self.assertIn(shown(row), holding("가습기"))
        self.assertIn("끝으로 \ue010가습기\ue011를 샀습니다", row["snippet"])
        self.assertLess(len(row["snippet"]), 320)
        with mock.patch.object(messages, "MAX_TEXT", 50):
            row, = self.messages("가습기", app="gmail")["rows"]
        self.assertTrue(row["cut"] and row["text"].endswith("…"))

    def test_some_of_the_words(self):
        """Only when no app has a message with all of them: a few of the words match a lot."""
        got = self.messages("떡볶이 예약")
        self.assertEqual((got["relaxed"], {row["app"] for row in got["rows"]}), (True, {"discord", "kakaotalk"}))
        got = self.messages("회의 떡볶이")
        self.assertEqual((got["relaxed"], got["total"], got["apps"]["kakaotalk"]), (False, 1, {"total": 0}))
        self.assertEqual({shown(row) for row in got["rows"]}, holding("떡볶이"))

    def test_a_query_that_looks_like_an_option(self):
        """is searched for as the words it is."""
        for query, words in ((r"--config=C:\toy\x.json", r"--config=C:\toy\x.json"), ('"-q x"', "-q x"),
                             ("-word", "-word"), (" --help ", "--help")):
            with self.subTest(query):
                self.assertEqual({shown(row) for row in self.messages(query)["rows"]}, holding(words))
        for query in ("--data=C:\\", "--limit=1", "--json", "--", "-"):
            with self.subTest(query):
                self.assertEqual(self.messages(query, app="kakaotalk")["rows"], [])
        self.assertEqual(self.messages("회의 -떡볶이", app="discord")["total"], 1)       # the language's own excluded word

    def test_who_and_when_without_words(self):
        """The newest first."""
        got = self.messages("", sender="영희", sort="rank")
        self.assertEqual([(row["date"], row["sender"]) for row in got["rows"]], [
            (row[0], row[2]) for row in sorted((row for app in ("discord", "kakaotalk") for row in ROWS[app]
                                                if "영희" in row[2]), reverse=True)])
        got = self.messages("회의", sender="영희")
        self.assertEqual({row["date"] for row in got["rows"]}, {"2026-11-02 20:01", "2026-11-03 18:40"})
        got = self.messages("", since="2026-11-06")
        self.assertEqual([(row["app"], row["date"]) for row in got["rows"]], [("gmail", "2026-11-06 18:00")])
        for option in ("--limit=1", "-영희", "--json"):
            self.assertEqual(self.messages("", sender=option)["rows"], [])

    def test_a_hostile_text_is_a_text(self):
        row, = self.messages("위험한글")["rows"]
        self.assertEqual(row["text"], "\ue010위험한글\ue011 " + ledgers.HOSTILE)
        with tempfile.TemporaryDirectory(prefix="llmw-msg-") as data:
            ledgers.make(data, {"discord": [("2026-11-01 10:00", "가 › 나", "\ue010다", "\ue011표시\ue010를 흉내 낸 글")]})
            with mock.patch.object(self.httpd.site, "data", Path(data)):
                row, = self.messages("표시")["rows"]
        self.assertEqual((row["sender"], row["text"]), ("다", "\ue010표시\ue011를 흉내 낸 글"))

    def test_what_is_refused(self):
        """before any process starts."""
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError):
            for query in ({"q": ""}, {"q": "  "}, {}, {"q": '"회의'}, {"q": "가" * 1001}, {"q": "a\0b"},
                          {"q": "-회의 떡볶이"}, {"sender": "a\0b"}, {"sender": "가" * 1001}, {"sender": " "}, *(
                    {"q": "회의", name: value} for name, values in {
                        "app": ("toy", "all", "--config", "../gmail", "Gmail"), "sort": ("oldest", "-1", "rank\n"),
                        "limit": ("0", "201", "-1", "x", "１", "1 "), "context": ("10", "-1", "x"),
                        "since": ("3d", "2026-11", "2026-02-31", "2026-11-01 10:00", "--help"),
                        "until": ("2026-13-01", "0000-01-01")}.items() for value in values)):
                with self.subTest(query):
                    status, body = self.get("/api/messages", **query)
                    self.assertEqual((status, list(body), body["error"]), (400, ["error", "message"], "query"))


class Folder(Asked):
    """What the viewer's data folder has to do with it."""

    def test_another_folder(self):
        """A viewer answers from its own folder, also one given as a relative path."""
        with tempfile.TemporaryDirectory(prefix="llmw-msg-", dir=self.data.parent) as other:
            ledgers.make(other, {"gmail": [("2026-12-01 10:00", "다른 폴더", "누구", "회의는 여기만 있습니다")]})
            self.enterContext(contextlib.chdir(self.data.parent))
            for folder in (Path(other), Path(Path(other).name)):
                with self.subTest(folder), mock.patch.object(self.httpd.site, "data", folder):
                    got = self.messages("회의")
                    self.assertEqual(([row["place"] for row in got["rows"]], list(got["apps"])), (["다른 폴더"], ["gmail"]))

    def test_a_config_that_leads_out_of_it(self):
        """A copied config still names the data root it came from: its messages are not shown."""
        with tempfile.TemporaryDirectory(prefix="llmw-msg-") as other:
            ledgers.make(other, {"discord": ROWS["discord"], "gmail": ROWS["gmail"]})
            path = Path(other, "raw/discord/config.json")
            path.write_bytes((self.data / "raw/discord/config.json").read_bytes())
            with mock.patch.object(self.httpd.site, "data", Path(other)):
                got = self.messages("회의")
        self.assertEqual(({row["app"] for row in got["rows"]}, got["apps"]["discord"]["error"]), ({"gmail"}, "usage"))


class Failing(Asked):
    def test_an_app_that_fails(self):
        """does not take the others with it."""
        for app, damage in (("discord", lambda path: path.write_bytes(b"no database")),
                            ("gmail", lambda path: path.write_bytes(b""))):
            path = self.data / "raw" / app / "index" / f"{app}.sqlite"
            self.addCleanup(path.write_bytes, path.read_bytes())
            damage(path)
        got = self.messages("회의")
        self.assertEqual((got["total"], [app for app, state in got["apps"].items() if "error" in state]),
                         (5, ["discord", "gmail"]))
        self.assertEqual({row["app"] for row in got["rows"]}, {"claudecode", "kakaotalk", "mattermost"})

    def test_an_index_behind_its_ledger(self):
        manifests = self.data / "raw/kakaotalk/raw/manifests"
        newer = manifests / "00000002-1790000000001-0a1b.json"
        newer.write_bytes(b"{}")
        self.addCleanup(newer.unlink)
        self.assertEqual(self.messages("회의", app="kakaotalk")["apps"], {"kakaotalk": {"total": 2, "stale": True}})

    def held(self, app):
        """The app's index as an update holds it: its search waits."""
        con = sqlite3.connect(self.data / "raw" / app / "index" / f"{app}.sqlite", isolation_level=None)
        self.addCleanup(con.close)
        con.execute("BEGIN EXCLUSIVE")

    def test_an_app_that_hangs(self):
        self.held("discord")
        with mock.patch.object(messages, "SECONDS", 5):
            got = self.messages("회의")
        self.assertEqual((got["total"], got["apps"]["discord"]["error"]), (7, "timeout"))

    def test_a_newer_search_ends_the_one_before(self):
        self.held("discord")
        old = []
        asking = threading.Thread(target=lambda: old.append(self.get("/api/messages", q="회의")))
        began = time.monotonic()
        asking.start()
        while not (messages.Search.newest and len(messages.Search.newest.children) == len(ROWS)):
            self.assertLess(time.monotonic() - began, 20)
            time.sleep(0.01)
        children = messages.Search.newest.children
        self.assertEqual(self.messages("회의", app="gmail")["total"], 2)
        asking.join(20)
        self.assertLess(time.monotonic() - began, messages.SECONDS - 5)
        self.assertEqual(old, [(200, {"ended": True, "total": 0, "relaxed": False, "rows": [], "apps": {}})])
        self.assertTrue(all(child.poll() is not None for child in children))


if __name__ == "__main__":
    unittest.main()
