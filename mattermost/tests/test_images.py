# -*- coding: utf-8 -*-
"""The pictures of the posts, from a captured photo post through the images step to a search that finds their text.
The server and Claude are fakes."""
import contextlib
import io
import json
import time
import unittest
from pathlib import Path
from unittest import mock

from appkit import archive, images as step
from mattermost import fetch as mm
from mattermost import images
from mattermost.search import APP
from mattermost.tests.fixtures import Fixture, mm_file, post
from rawlayer import cli
from rawlayer.capture.config import Config
from rawlayer.commands import images as command
from rawlayer.core import ledger
from rawlayer.core import search as s
from tests.core import appfix as h

NOW = int(time.time() * 1000)
DAY = 86_400_000
PNG = b"\x89PNG\r\n\x1a\n"


def picture(fid, pid, **extra):
    return {**mm_file(fid, pid, "ca", name=fid + ".png"), "mime_type": "image/png", "has_preview_image": True, **extra}


class Images(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.enterContext(mock.patch.object(step, "CLAUDE", Path(__file__)))        # never started here
        self.fx.write_config(mm_url="https://mm.example", mm_images_include=["개발 채널"])
        self.posts, self.asked, self.sent = [], [], []  # the archive; the server paths fetched; the [file=N] lines sent

    def capture(self, *posts):
        self.posts += posts         # the archive only grows
        self.fx.mm_write({"ca": {"path": "o/ca.jsonl", "display": "개발 채널", "posts": self.posts}})
        self.recapture()

    def recapture(self):
        self.assertEqual(h.capture(self.fx), 0)
        rc, _out, err = h.run_rawsearch(["index", "--config", self.fx.config_path])
        self.assertEqual(rc, 0, err)

    def pictures(self):
        cfg = Config(self.fx.config_path)
        con, _meta, _fresh = s.open_search(cfg.data_root, s.complete(APP))
        try:
            return images.pictures(cfg, con, NOW)
        finally:
            con.close()

    def fakes(self, answers):
        """The server answers every file with a PNG, Claude the n-th picture of a call with answers[n]."""
        def send(client, req, attempts):
            self.asked.append(req.full_url.removeprefix("https://mm.example/api/v4"))
            return PNG

        def claude(blocks):
            self.sent += [b["text"] for b in blocks[1:] if b["type"] == "text"]
            return 0, dict(enumerate(answers, 1)), 0.01
        for target, name, new in ((mm.MattermostClient, "send", send), (mm, "token", lambda path: "t"),
                                  (step, "claude", claude)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def run_step(self, *argv, system=False):
        """`manage.py images mattermost` -> (exit code, stdout, stderr)."""
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(command, "is_system", return_value=system):
            rc = cli.main(["images", "mattermost", "--config", str(self.fx.config_path), *argv])
        return rc, out.getvalue().strip(), err.getvalue().strip()

    def search(self, query):
        rc, out, err = h.run_rawsearch(["mattermost", "--config", self.fx.config_path, "--json", "--fields", "all", query])
        self.assertEqual(rc, 0, err)
        return json.loads(out)["rows"]

    def test_from_a_photo_post_to_a_search_hit(self):
        self.fakes(["10월 시간표\n1교시 국어", "", "발표회"])
        photo = post("p1", "ca", "포스터 안내", NOW, files=[picture("f1", "p1"), picture("f2", "p1"), picture("f3", "p1")])
        self.capture(photo, post("p2", "ca", "글만", NOW))
        self.assertEqual(self.search("시간표"), [])
        with mock.patch.object(step, "BATCH", 3):
            self.assertEqual(self.run_step(), (0, "images: mattermost candidates=3 new=3 text=2 empty=1 unread=0 failed=0 "
                                                  "unsupported=0 too_large=0 not_fetched=0 left=0 cost_usd=0.01", ""))
        self.assertEqual(self.sent, ["[file=1]", "[file=2]", "[file=3]"])
        self.assertEqual(self.asked, [f"/files/f{i}/preview" for i in (1, 2, 3)])
        self.recapture()
        row, = self.search("시간표")
        self.assertEqual((row["key"], row["text"], row["edited"], row["body_from"]), (
            "mm:post:p1", "포스터 안내\n(첨부 이미지 내용) 10월 시간표 1교시 국어\n(첨부 이미지 내용) 발표회", False, "message"))
        rc, out, _err = self.run_step()
        self.assertEqual((rc, len(self.sent)), (0, 3))
        self.assertTrue(out.startswith("images: mattermost candidates=3 new=0 "), out)
        # a later version of the post keeps the text of its pictures, and is no edit
        self.capture({**photo, "reply_count": 2})
        row, = self.search("발표회")
        self.assertEqual((row["reply_count"], row["edited"]), (2, False))

    def test_a_store_that_is_gone_comes_back_from_the_ledger(self):
        self.fakes(["시간표"])
        self.capture(post("p1", "ca", "", NOW, files=[picture("f1", "p1")]))
        self.run_step()
        self.recapture()
        path = Config(self.fx.config_path).data_root / step.STORE
        before = path.read_bytes()
        path.unlink()
        self.capture(post("p2", "ca", "", NOW, files=[picture("f2", "p2")]))
        self.assertIn(" new=1 ", self.run_step()[1])                    # f1 is not sent again
        self.assertEqual({k: v for k, v in archive.load(path).items() if "f1" in k}, json.loads(before))
        self.recapture()                                                # exit 0: the origin is not suspect
        self.assertEqual(len(self.search("시간표")), 2)

    def test_which_pictures_are_candidates(self):
        gone = post("p2", "ca", "곧 삭제", NOW, files=[picture("f3", "p2")])
        self.capture(gone, post("p1", "ca", "", NOW, files=[mm_file("f1", "p1", "ca"), picture("f2", "p1")]),
                     post("p3", "ca", "", NOW - 31 * DAY, files=[picture("f4", "p3")]))
        self.assertEqual({p.id for p in self.pictures()}, {"mm:imgtext:f2", "mm:imgtext:f3"})
        self.capture({**gone, "delete_at": NOW})
        p, = self.pictures()
        self.assertEqual((p.id, p.message, p.n, p.names, p.ts_ms),
                         ("mm:imgtext:f2", "mm:post:p1", 1, ("개발 채널", "t", "t/개발 채널"), NOW))

    def test_a_capture_that_is_committing_is_left_alone(self):
        self.capture(post("p1", "ca", "", NOW, files=[picture("f1", "p1")]))
        raw = Config(self.fx.config_path).raw
        seg = ledger.read_manifest(ledger.manifests(raw)[-1][2])["segments"][0]
        raw.joinpath(seg["path"] + ".part").touch()
        self.assertEqual(self.pictures(), [])

    def test_what_the_command_refuses(self):
        self.fakes(["글"])
        self.capture(post("p1", "ca", "", NOW, files=[picture("f1", "p1")]))
        rc, out, _err = self.run_step(system=True)
        self.assertEqual((rc, "running as LocalSystem" in out), (2, True))
        with archive.locked(self.fx.data_root):
            self.assertEqual(self.run_step(), (75, "", "images: collector_busy"))
        self.fx.write_config(mm_url="https://mm.example")
        rc, out, err = self.run_step()
        self.assertEqual((rc, out, "mm_images_include is empty" in err), (2, "", True))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            self.run_step("--limit", "0")
        self.assertEqual((e.exception.code, self.asked, self.sent), (2, [], []))

    def test_only_the_included_channels_and_the_limit_are_sent(self):
        self.fakes(["글"])
        self.posts = [post(f"p{i}", "ca", "", NOW, files=[picture(f"f{i}", f"p{i}")]) for i in (1, 2)]
        other = post("p3", "cb", "", NOW, files=[picture("f3", "p3")])
        self.fx.mm_write({"ca": {"path": "o/ca.jsonl", "display": "개발 채널", "posts": self.posts},
                          "cb": {"path": "o/cb.jsonl", "display": "잡담", "posts": [other]}})
        self.recapture()
        with mock.patch.object(mm, "token", side_effect=AssertionError("a dry run needs no sign-in")):
            self.assertEqual(self.run_step("--dry-run"), (0, "images: mattermost dry-run candidates=2 new=2", ""))
        rc, out, _err = self.run_step("--limit", "1")
        self.assertEqual((rc, "candidates=2 new=2 text=1 " in out, " left=1 " in out, self.asked),
                         (0, True, True, ["/files/f1/preview"]))

    def test_an_include_is_a_whole_name(self):
        photo = lambda n, c: [post(f"p{n}", c, "", NOW, files=[picture(f"f{n}", f"p{n}")])]     # noqa: E731
        self.fx.mm_write({"ca": {"path": "o/ca.jsonl", "display": "Dev", "team": "one", "posts": photo(1, "ca")},
                          "cb": {"path": "o/cb.jsonl", "display": "Dev 잡담", "team": "one", "posts": photo(2, "cb")},
                          "cc": {"path": "o/cc.jsonl", "display": "Dev", "team": "two", "posts": photo(3, "cc")}})
        self.recapture()
        for include, n in ((["dev"], 2), (["Dev 잡"], 0), (["ONE"], 2), (["two/Dev"], 1), (["two/Dev", "one"], 3)):
            with self.subTest(include=include):
                self.fx.write_config(mm_url="https://mm.example", mm_images_include=include)
                self.assertEqual(self.run_step("--dry-run")[1], f"images: mattermost dry-run candidates={n} new={n}")

    def test_a_run_that_ends_early_says_why(self):
        self.fakes([])
        self.capture(post("p1", "ca", "", NOW, files=[picture("f1", "p1")]))
        with mock.patch.object(step, "claude", return_value=(75, {}, 0.0)):
            rc, out, err = self.run_step()
        self.assertEqual((rc, " left=1 " in out, err), (75, True, "images: a usage limit ended the run"))

    def test_a_picture_without_a_preview_is_read_as_attached(self):
        self.fakes([])
        fetch, fid = images.fetcher(Config(self.fx.config_path)), "f" * 26
        ask = lambda **f: fetch(step.Picture("", "", 0, "", 0, {"id": fid, **f}))    # noqa: E731
        self.assertEqual((ask(size=5), ask(size=step.MAX_BYTES + 1)), (PNG, None))
        self.assertEqual(self.asked, [f"/files/{fid}"])


class TestFold(unittest.TestCase):
    def test_either_order_a_stale_record_and_a_purge(self):
        def rec(origin, key, rev, op="put", **native):
            return {"v": 1, "kind": key.split(":")[1], "origin": origin, "key": key, "rev": rev, "op": op,
                    "native": native or None, "derived": {}, "ts_ms": None}
        text = lambda fid, rev, op="put", **native: rec("mm_image_text", f"mm:imgtext:{fid}", rev, op, **native)  # noqa: E731
        texts = [text(f"f{n}", 1, message="mm:post:p1", n=n, outcome="text", text=t) for n, t in ((1, "둘째"), (0, "첫째"))]
        first, second = "(첨부 이미지 내용) 첫째", "(첨부 이미지 내용) 둘째"
        for own, body_from, post_first in (("a.png", "files", True), ("a.png", "files", False), ("", "", False)):
            with self.subTest(own=own, post_first=post_first):
                posted = rec("mm_archive", "mm:post:p1", 1, channel_id="c1", metadata={"files": [{"name": own}]})
                recs = [posted, *texts] if post_first else [*texts, posted]
                con = h.fold_index(APP, [[[r]] for r in recs], False)
                self.addCleanup(con.close)
                row = lambda: con.execute("SELECT own, message, body_from, edited FROM matter").fetchall()   # noqa: E731
                lines = lambda *texts: "\n".join([own] * bool(own) + list(texts))   # noqa: E731
                self.assertEqual(row(), [(own, lines(first, second), body_from, 0)])
                for r, message in ((text("f0", 1, message="mm:post:p1", n=0, text="다른 글"), lines(first, second)),
                                   (text("f0", 2, "purged"), lines(second))):
                    h.fold_manifest(con, APP, s.new_state(APP, False), 9, [r])
                    self.assertEqual(row(), [(own, message, body_from, 0)])


if __name__ == "__main__":
    unittest.main()
