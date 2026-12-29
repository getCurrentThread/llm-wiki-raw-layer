# -*- coding: utf-8 -*-
"""Saving a page and making a new one, on the toy vaults with their real files, a real history and a second process at
the lock: what is on the disk and in the history after each, after a refusal and after an end between two steps."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unicodedata
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.wikiview import fixtures
from wikiview import edit, vault

import ingest_runner
import lint_structural as lint

TODAY = "2026-12-23"
PAGE = "concepts/발표-준비"
HOLD = """import pathlib, sys
from wikiview import edit
with edit.ingest.locked(pathlib.Path(sys.argv[1])) as got:
    print(got, flush=True)
    sys.stdin.read()"""


NEW_FILE = "os.rename" if os.name == "nt" else "os.link"        # what puts a new page in its place


class Killed(BaseException):
    """The process ends here: nothing catches it."""


class Site:
    """The server's, as far as a handler sees it, but that a vault stays as it was read until changed() is called."""

    def __init__(self, data):
        self.data, self.vaults = data, {}

    def vault(self, name):
        if name not in self.vaults:
            self.vaults[name] = vault.load(name, self.data)
        return self.vaults[name]

    def changed(self, name):
        self.vaults.pop(name, None)


class Case(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-edit-")))
        self.enterContext(mock.patch.object(edit, "date", SimpleNamespace(today=lambda: date.fromisoformat(TODAY))))
        self.site = Site(self.data)
        self.root, self.state = self.data / "second-brain", self.data / "jobs/ingest"

    def page(self, key=PAGE):
        """As the file is now."""
        self.site.changed("second-brain")
        return self.site.vault("second-brain").pages[key]

    def save(self, text, key=PAGE, sha256=None):
        return edit.save(self.site, {}, {"vault": "second-brain", "key": key, "text": text,
                                         "sha256": sha256 or self.page(key).sha256})

    def files(self):
        """Every file of the vault and what the state folder holds but for the lock and the history's own files."""
        return {p: p.read_bytes() for folder in (self.root, self.state) for p in folder.rglob("*")
                if p.is_file() and p.name != "ingest.lock"}

    def git(self, *args):
        return ingest_runner.history(self.root, self.state)[1](*args).decode("utf-8")

    def commits(self):
        """The messages in the history, newest first."""
        there = (self.data / "jobs/vault-history/second-brain.git/HEAD").exists()
        return self.git("log", "--format=%s").splitlines() if there else []

    def committed(self, path):
        return self.git("show", f"HEAD:{path.relative_to(self.root).as_posix()}").encode("utf-8")


class Save(Case):
    def test_a_save(self):
        """The file, the history and the answer hold the text, with the day in its `updated` line. Nothing else
        moved."""
        before, page = self.files(), self.page()
        text = page.text.replace("두 사람이", "세 사람이") + "\n- [[아직 없는 쪽]]\n"
        status, got = self.save(text)
        want = text.replace("updated: 2026-11-20", f"updated: {TODAY}")
        self.assertEqual((status, got["history"], got["text"]), (200, True, want))
        self.assertIn("아직 없는 쪽", got["broken"])
        self.assertEqual(page.path.read_bytes(), want.encode("utf-8"))
        self.assertEqual(self.committed(page.path), want.encode("utf-8"))
        self.assertEqual(self.commits(), ["edit in the viewer"])
        self.assertEqual({p for p, data in self.files().items() if before.get(p) != data}, {page.path})
        self.assertEqual(self.save(got["text"] + "더\n", sha256=got["sha256"])[0], 200)     # from what the answer said
        self.assertEqual(len(self.commits()), 2)

    def test_the_bytes_around_the_text_stay(self):
        """The line ends, whether the last line ends, and every line of the frontmatter but `updated`."""
        path = self.root / "wiki/entities/새-쪽.md"
        front = "type: entity\ntitle: x\nrelated:\n  - 모임방"
        for old, typed, want in (
                (f"---\n{front}\n---\n가\n".replace("\n", "\r\n"), f"---\n{front}\n---\n나\n다",
                 f"---\n{front}\nupdated: {TODAY}\n---\n나\n다\n".replace("\n", "\r\n")),
                (f"---\n{front}\n---\n가", f"---\n{front}\n---\n나", f"---\n{front}\nupdated: {TODAY}\n---\n나"),
                (f"---\nupdated: 1\n{front}\n---\n\nupdated: 2\n", f"---\nupdated: 1\n{front}\n---\n\nupdated: 3\n",
                 f"---\nupdated: {TODAY}\n{front}\n---\n\nupdated: 3\n")):
            fixtures.write(path, old)
            with self.subTest(old):
                self.assertEqual(self.save(typed, "entities/새-쪽")[0], 200)
                self.assertEqual(path.read_bytes().decode("utf-8"), want)

    def test_a_text_the_file_holds_is_not_written(self):
        """Also one that lacks the last line end, that differs in the day alone, or whose answer the browser missed."""
        text = self.page().text.replace("두 사람이", "세 사람이")
        sha256 = self.page().sha256
        self.save(text)
        with mock.patch.object(edit, "_replace", side_effect=AssertionError):
            for typed in (self.page().text, self.page().text.rstrip("\n"), text):
                self.assertEqual(self.save(typed, sha256=sha256)[0], 200)
            broken = self.page("concepts/깨진-머리말")          # and it need not be a text that could be saved
            self.assertEqual(self.save(broken.text, broken.key)[0], 200)
        self.assertEqual(len(self.commits()), 1)

    def test_a_refusal_writes_nothing(self):
        page, before = self.page(), self.files()
        for key, text, sha256, status, want in (
                ("index", "x", None, 403, {"error": "locked", "reason": "log"}),
                ("log", "x", None, 403, {"error": "locked", "reason": "log"}),
                ("schedules/일간-일정", "x", None, 403, {"error": "locked", "reason": "schedule"}),
                (PAGE, "x", "0" * 64, 409, {"error": "changed", "text": page.text, "sha256": page.sha256}),
                (PAGE, "본문만", None, 422, {"error": "frontmatter", "message": "no --- block"}),
                (PAGE, "---\ntype: concept\ntitle: 가: 나\n---\n", None, 422,
                 {"error": "frontmatter", "message": 'line 3: an unquoted value that holds ": "'})):
            with self.subTest(key, status=status):
                self.assertEqual(self.save(text, key, sha256), (status, want))
        stub = self.data / "dev-brain/wiki/entities/전등-도구.md"
        self.assertEqual(edit.save(self.site, {}, {"vault": "dev-brain", "key": "entities/전등-도구", "sha256": "",
                                                   "text": stub.read_text(encoding="utf-8")})[0], 403)
        for body in ({}, {"vault": "second-brain", "key": PAGE, "text": None, "sha256": page.sha256}):
            self.assertEqual(edit.save(self.site, {}, body), (400, {"error": "request"}))
        for name, key in (("second-brain", "concepts/없음"), ("second-brain", "../schema"), ("jobs", PAGE)):
            with self.assertRaises(LookupError):
                edit.save(self.site, {}, {"vault": name, "key": key, "text": "x", "sha256": ""})
        self.assertEqual((self.files(), self.commits()), (before, []))

    def test_an_ingest_run_holds_the_lock(self):
        text, before = self.page().text + "더\n", self.files()
        run = subprocess.Popen([sys.executable, "-s", "-B", "-c", HOLD, str(self.state / "ingest.lock")],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        with run:
            self.assertEqual(run.stdout.readline(), "True\n")
            self.assertEqual(self.save(text), (423, {"error": "busy"}))
            self.assertEqual(self.files(), before)
            timer = threading.Timer(0.3, run.stdin.close)       # let go while the next save waits
            timer.start()
            self.assertEqual(self.save(text)[0], 200)
            timer.join()

    @unittest.skipUnless(os.name == "nt", "elsewhere a file that is open can be replaced")
    def test_a_file_another_program_has_open(self):
        """A reader that lets go is waited for. One that does not leaves the old page, and the answer says why."""
        text, before = self.page().text + "더\n", self.files()
        with open(self.page().path, "rb") as reader:
            self.assertEqual(self.save(text), (423, {"error": "open"}))
            self.assertEqual(self.files(), before)
            timer = threading.Timer(0.3, reader.close)
            timer.start()
            self.assertEqual(self.save(text)[0], 200)
            timer.join()

    def test_two_saves_at_once(self):
        """One is written, the other is told of it: whatever the order, no text is lost."""
        page = self.page()

        def save(word):
            while (got := self.save(page.text + word + "\n", sha256=page.sha256))[0] == 423:
                pass                    # the commit of the other one took longer than a save waits for the lock
            return got
        with ThreadPoolExecutor(2) as pool:
            got = list(pool.map(save, ("하나", "둘")))
        self.assertEqual(sorted(status for status, _ in got), [200, 409])
        self.assertEqual({answer["text"] for _, answer in got}, {self.page().text})
        self.assertEqual(self.committed(page.path), page.path.read_bytes())

    def test_a_write_from_elsewhere_during_the_save(self):
        """hub_sync.py adds its line, or somebody deletes the page, after the save has read the vault."""
        page = self.page()
        replace, theirs = edit._replace, page.path.read_bytes() + "- [[모임방]]\n".encode()

        def late(*args):
            page.path.write_bytes(theirs)
            return replace(*args)
        with mock.patch.object(edit, "_replace", side_effect=late):
            status, got = self.save(page.text + "더\n")
        self.assertEqual((status, got["text"].encode("utf-8")), (409, theirs))
        self.assertEqual((page.path.read_bytes(), self.commits()), (theirs, []))

        def gone(*args):
            page.path.unlink()
            return replace(*args)
        with mock.patch.object(edit, "_replace", side_effect=gone), self.assertRaises(LookupError):
            self.save(got["text"] + "더\n")
        self.assertFalse(page.path.exists())

    def test_a_write_from_elsewhere_during_the_commit(self):
        """Obsidian puts its own text over the one just saved, before git has read that one or after. The answer is no
        200 with a text that is not the person's, and a save from the older text is still told of theirs."""
        commit = ingest_runner.commit_vault
        for order in ("write, commit", "commit, write"):
            with self.subTest(order):
                page = self.page()
                theirs = page.text + f"- {order}\n"

                def overtaken(*args, order=order, page=page, theirs=theirs):
                    if order == "commit, write":
                        commit(*args)
                    fixtures.write(page.path, theirs)
                    if order == "write, commit":
                        commit(*args)
                with mock.patch.object(ingest_runner, "commit_vault", overtaken):
                    got = self.save(page.text + "더\n")
                want = 409, {"error": "changed", "text": theirs, "sha256": self.page().sha256}
                self.assertEqual(got, want)
                self.assertEqual(self.save(page.text + "더 더\n", sha256=page.sha256), want)
                self.assertEqual(self.page().text, theirs)
        with mock.patch.object(ingest_runner, "commit_vault", lambda *_: self.page().path.unlink()), \
                self.assertRaises(LookupError):
            self.save(self.page().text + "더\n")

    def test_a_killed_ingest_call_is_undone_first(self):
        """It had cut the page short: the save of the cut text is a 409 with the whole one, and it takes the commit
        that the recovery leaves to its caller."""
        page = self.page()
        ingest_runner.commit_vault(self.root, self.state, "before")
        (self.state / ingest_runner.CALL).write_text(json.dumps({"batch": [], "part": None}), encoding="utf-8")
        fixtures.write(page.path, page.text[:len(page.text) // 2])
        status, got = self.save(self.page().text + "더\n")
        self.assertEqual((status, got["text"]), (409, page.text))
        self.assertFalse((self.state / ingest_runner.CALL).exists())
        self.assertEqual(self.save(page.text + "더\n", sha256=got["sha256"])[0], 200)
        self.assertEqual(self.commits(), ["edit in the viewer", "before"])

    def test_a_commit_that_fails(self):
        """The page is saved and the answer says that the history is not; the next save commits both."""
        with mock.patch.object(ingest_runner, "commit_vault", side_effect=RuntimeError):
            status, got = self.save(self.page().text + "하나\n")
        self.assertEqual((status, got["history"], got["text"]), (200, False, self.page().text))
        self.assertEqual(self.save(got["text"] + "둘\n")[1]["history"], True)
        self.assertIn("하나\n둘\n".encode(), self.committed(self.page().path))

    def test_a_save_that_ends_between_two_steps(self):
        """The page is the old one or the new one, whole; no lock is held and the next save works."""
        for step in ("ingest_runner.recover", "pathlib.Path.write_bytes", "os.replace", "ingest_runner.commit_vault"):
            for when in ("before", "after"):
                with self.subTest(step, when=when):
                    old = self.page()
                    text = old.text + f"{step} {when}\n"
                    module, _, name = step.rpartition(".")
                    real = getattr(Path if module == "pathlib.Path" else sys.modules[module], name)

                    def killed(*args, real=real, when=when, **kwargs):
                        if when == "after":
                            real(*args, **kwargs)
                        raise Killed
                    with mock.patch(step, killed), self.assertRaises(Killed):
                        self.save(text)
                    written = step == "ingest_runner.commit_vault" or (step, when) == ("os.replace", "after")
                    self.assertEqual(self.page().text, text.replace("2026-11-20", TODAY) if written else old.text)
                    self.assertEqual([p.name for p in self.state.iterdir() if "tmp" in p.name], [])
                    self.assertFalse(ingest_runner.held(self.state / "ingest.lock"))
                    self.assertEqual(self.save(self.page().text + "다음\n")[0], 200)
                    self.assertEqual(self.committed(old.path), old.path.read_bytes())


class Create(Case):
    def create(self, type, title, name="second-brain"):
        self.site.changed(name)
        return edit.create(self.site, {}, {"vault": name, "type": type, "title": title})

    def findings(self):
        return {(f["type"], f["page"], f["detail"]) for f in lint.lint(self.root)["findings"]}

    def test_a_new_page(self):
        """The page, the last line of its section of index.md and the last entry of log.md, in one commit. The lint
        script has nothing to say but that no page links to it, and that it links to none."""
        index, log, before = self.page("index"), self.page("log"), self.findings()
        index.path.write_bytes(index.path.read_bytes().replace(b"\n", b"\r\n"))
        status, got = self.create("concept", "  API: 발표  순서 [v2] ")
        key = "concepts/api-발표-순서-v2"
        self.assertEqual((status, got["key"], got["title"], got["type"]), (201, key, "API: 발표 순서 [v2]", "concept"))
        path = self.root / f"wiki/{key}.md"
        self.assertEqual(path.read_text(encoding="utf-8"), f"""---
type: concept
title: "API: 발표 순서 [v2]"
created: {TODAY}
updated: {TODAY}
tags: []
related: []
sources: []
---

# API: 발표 순서 [v2]
""")
        last = "- [[entities/긴-문서|긴 문서]] — 문단 300개 (색인의 폴더가 틀린 줄)\n"
        self.assertIn(last, index.text)
        want = index.text.replace(last, f"{last}- [[{key}|API: 발표 순서 (v2)]]\n")
        self.assertEqual(index.path.read_bytes().decode("utf-8"), want.replace("\n", "\r\n"))
        self.assertEqual(log.path.read_bytes().decode("utf-8"),
                         f"{log.text}\n## [{TODAY}] edit | API: 발표 순서 (v2)\n\n- [[{key}]] 작성\n")
        self.assertEqual(self.commits(), ["new page in the viewer"])
        for p in (path, index.path, log.path):
            self.assertEqual(self.committed(p), p.read_bytes())
        self.assertEqual({(kind, page) for kind, page, _ in self.findings() - before},
                         {("orphan", key), ("no-outlinks", key)})

    def test_where_the_line_goes(self):
        for text, want in (("# I\n\n## Queries\n\n## Digests\n- a\n", "# I\n\n## Queries\n- new\n\n## Digests\n- a\n"),
                           ("## queries\n- a\n\n\n", "## queries\n- a\n- new\n\n\n"),
                           ("## Queries\n- a\n## B\n", "## Queries\n- a\n- new\n## B\n"),
                           ("# I\n\n## B\n- a\n", "# I\n\n## B\n- a\n\n## Queries\n- new\n")):
            with self.subTest(text):
                self.assertEqual(edit._listed(text, "queries", "- new"), want)

    def test_any_title(self):
        """Each is refused, or its page has the title as typed, frontmatter YAML can read and a name Windows takes; and
        index.md and log.md name it with a link that leads there."""
        self.enterContext(mock.patch.object(ingest_runner, "commit_vault"))
        for title in ('따옴표 "안" \\ 끝\\', "C:\\새 폴더\\파일?.md", "- 줄", "# 제목 #태그", "a`b```c", "가" * 120, "{x}: [y",
                      "Ünï—çødé", "\ud68c의록 e\u0301", "한\u2028줄", "'작은' 따옴표", "日本語 タイトル", "1", "a|b", "con air", "'"):
            with self.subTest(title):
                status, got = self.create("query", title)
                if title == "'":
                    self.assertEqual((status, got), (422, {"error": "title"}))
                    continue
                page = self.page(got["key"])
                self.assertEqual((status, page.title), (201, " ".join(unicodedata.normalize("NFC", title).split())))
                self.assertIsNone(lint.frontmatter_error(page.text))
                self.assertRegex(page.path.stem, r"\A[^\W_A-Z]+(-[^\W_A-Z]+)*\Z")
                self.assertEqual(self.page("log").links[-1], page.key)
                self.assertIn(page.key, self.page("index").links)

    def test_a_refusal_writes_nothing(self):
        (self.data / "dev-brain/schema.md").write_text("| entity | wiki/entities/ | x |\n", encoding="utf-8")
        before = self.files()
        for type, title, status, want in (
                *((type, "새 쪽", 422, {"error": "type"})
                  for type in ("source", "schedule", "digest", "worklog", "overview", "stub", ".*", "")),
                *(("entity", title, 422, {"error": "title"})
                  for title in ("", " \n", "?!", "_", "가" * 121, "[[모임방]]", "CON", "nul.", "com1")),
                *(("concept", title, 409, {"error": "exists", "key": "entities/달빛-독서회"})
                  for title in ("달빛 독서회", "달빛독서회", "달 빛-독서--회")),
                ("query", "loose-note", 409, {"error": "exists", "key": "notes/loose note"}),
                ("query", "INDEX", 409, {"error": "exists", "key": "index"})):
            with self.subTest(type, title=title):
                self.assertEqual(self.create(type, title), (status, want))
        self.assertEqual(self.create("synthesis", "새 쪽", "dev-brain"), (422, {"error": "type"}))  # not in its schema.md
        self.assertEqual(edit.create(self.site, {}, {"vault": "second-brain"}), (400, {"error": "request"}))
        with ingest_runner.locked(self.state / "ingest.lock"):
            self.assertEqual(self.create("entity", "새 쪽"), (423, {"error": "busy"}))
        if os.name == "nt":                                 # elsewhere a file that is open can be replaced
            with open(self.page("log").path, "rb"):         # the third file: the two before it are put back
                self.assertEqual(self.create("entity", "새 쪽"), (423, {"error": "open"}))
        self.assertEqual((self.files(), self.commits()), (before, []))

    def test_a_name_of_windows_on_the_oldest_python(self):
        """os.path.isreserved came with Python 3.13; the project runs on 3.12."""
        with mock.patch.object(os.path, "isreserved", side_effect=AttributeError, create=True):
            self.assertEqual(self.create("entity", "새 쪽")[0], 201)
            for title in ("CON", "prn", "AUX", "nul.", "com1", "LPT9", "com¹"):
                with self.subTest(title):
                    self.assertEqual(self.create("entity", title), (422, {"error": "title"}))
            for title in ("con 안내", "com10", "com0"):
                with self.subTest(title):
                    self.assertEqual(self.create("entity", title)[0], 201)

    def test_an_end_between_two_steps_leaves_nothing(self):
        """Before and after each file and the commit; the folder of a type that had no page goes too."""
        shutil.rmtree(self.root / "wiki/synthesis")
        ingest_runner.commit_vault(self.root, self.state, "before")
        before = self.files()
        for step in (NEW_FILE, "os.replace 1", "os.replace 2", "ingest_runner.commit_vault"):
            for when in ("before", "after"):
                with self.subTest(step, when=when):
                    target, _, nth = step.partition(" ")
                    module, _, name = target.rpartition(".")
                    real, calls = getattr(sys.modules[module], name), []

                    def killed(*args, real=real, calls=calls, nth=int(nth or 1), when=when):
                        calls.append(args)
                        if len(calls) != nth or when == "after":
                            real(*args)
                        if len(calls) == nth:
                            raise Killed
                    with mock.patch(target, killed), self.assertRaises(Killed):
                        self.create("synthesis", "새 쪽")
                    self.assertEqual(self.files(), before)
                    self.assertFalse((self.root / "wiki/synthesis").exists())
                    self.assertFalse(ingest_runner.held(self.state / "ingest.lock"))
        self.assertEqual(self.create("synthesis", "새 쪽")[0], 201)

    def test_a_new_page_that_is_read_while_it_is_undone(self):
        """The commit fails while another program has the page open for a moment: it is waited for."""
        before = self.files()

        def failing(*_):
            threading.Timer(0.3, open(self.root / "wiki/entities/새-쪽.md", "rb").close).start()
            raise RuntimeError
        with mock.patch.object(ingest_runner, "commit_vault", failing), self.assertRaises(RuntimeError):
            self.create("entity", "새 쪽")
        self.assertEqual(self.files(), before)

    def test_what_another_program_writes_meanwhile_stays(self):
        """hub_sync.py adds its entry to log.md while the page is made: before ours, the page is not made; after it,
        and the commit fails, ours is not taken back out of log.md, for theirs would go with it. Nor is the new page
        that somebody has written to."""
        log, theirs = self.page("log").path, "\n## [2026-12-23] hub-sync | 허브 배치 1건\n".encode()

        def write(*_):
            log.write_bytes(log.read_bytes() + theirs)
        real, before = getattr(os, NEW_FILE.removeprefix("os.")), self.files()
        with mock.patch(NEW_FILE, lambda *args: (real(*args), write())):
            self.assertEqual(self.create("entity", "새 쪽"), (423, {"error": "open"}))
        self.assertEqual(self.files(), {**before, log: before[log] + theirs})
        page = self.root / "wiki/entities/새-쪽.md"
        with mock.patch.object(ingest_runner, "commit_vault", lambda *_: (write(), page.write_bytes(theirs), 1 / 0)), \
                self.assertRaises(ZeroDivisionError):
            self.create("entity", "새 쪽")
        self.assertTrue(log.read_bytes().endswith("작성\n".encode() + theirs))
        self.assertEqual({p for p, data in self.files().items() if before.get(p) != data}, {log, page})


if __name__ == "__main__":
    unittest.main()
