# -*- coding: utf-8 -*-
"""The photos of the messages, from a captured photo message through the images step to a search that finds their
text. The photo server is a local one or a fake, Claude is a fake."""
import contextlib
import io
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from appkit import images as step
from appkit.archive import FetchError
from kakaotalk import images
from kakaotalk.search import APP
from kakaotalk.tests import edbfix as E
from kakaotalk.tests.fixtures import Fixture, make_room
from rawlayer import cli
from rawlayer.capture.config import Config
from rawlayer.commands import images as command
from rawlayer.core import search as s
from tests.core import appfix as h

NOW = int(time.time())
PNG = b"\x89PNG\r\n\x1a\n"


def link(name, expires=NOW + 86_400):
    return f"{images.SITE}{name}.jpg?credential=x&expires={expires}&signature=y"


def photo(log, sent=NOW - 3600, typ=images.PHOTO, text="사진"):
    return (log, 301, typ, 11, text, sent, 0, 0, 0, 0, 0)


class Images(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.enterContext(mock.patch.object(step, "CLAUDE", Path(__file__)))        # never started here
        make_room(self.fx.backup / "301.sqlite", 301, 0)        # what titles the room
        (self.fx.backup / "_manifest.json").write_text(json.dumps({"decrypted": [{"chatId": "301", "title": "우리 반"}]}), encoding="utf-8")
        self.fx.config_path.write_text(json.dumps({**json.loads(self.fx.config_path.read_text(encoding="utf-8")),
                                                   "kk_images_include": ["우리 반"]}), encoding="utf-8")
        self.key = E.key_for(301)
        E.write_keystore(self.fx.keystore, {301: self.key})

    def capture(self, rows, attachments):
        E.place_room(self.fx, 301, rows, self.key, attachments={i: json.dumps(a) for i, a in attachments.items()})
        self.recapture()

    def recapture(self):
        self.assertEqual(h.capture(self.fx), 0)
        rc, _out, err = h.run_rawsearch(["index", "--config", self.fx.config_path])
        self.assertEqual(rc, 0, err)

    def pictures(self):
        cfg = Config(self.fx.config_path)
        con, _meta, _fresh = s.open_search(cfg.data_root, s.complete(APP))
        try:
            return images.pictures(cfg, con, NOW * 1000)
        finally:
            con.close()

    def search(self, query):
        rc, out, err = h.run_rawsearch(["kakaotalk", "--config", self.fx.config_path, "--json", "--fields", "all", query])
        self.assertEqual(rc, 0, err)
        return json.loads(out)["rows"]

    def test_from_a_photo_message_to_a_search_hit(self):
        self.capture([photo(5), photo(6, typ=images.PHOTOS), E.msg(301, 7)],
                     {5: {"url": link("a")}, 6: {"imageUrls": [link("b"), link("c")]}})
        self.assertEqual(self.search("준비물"), [])
        sent = []

        def claude(blocks):
            sent.append(sum(b["type"] == "image" for b in blocks))
            return 0, dict(enumerate(("준비물\n체육복", "", "급식표"), 1)), 0.01
        def run():
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = cli.main(["images", "kakaotalk", "--config", str(self.fx.config_path)])
            return rc, out.getvalue().strip()
        with mock.patch.object(step, "claude", claude), mock.patch.object(images, "fetch", lambda p: PNG), \
                mock.patch.object(step, "BATCH", 3), mock.patch.object(command, "is_system", return_value=False):
            self.assertEqual((run(), sent), ((0, "images: kakaotalk candidates=3 new=3 text=2 empty=1 unread=0 failed=0 "
                                                 "unsupported=0 too_large=0 not_fetched=0 left=0 cost_usd=0.01"), [3]))
            self.recapture()
            row, = self.search("준비물")
            self.assertEqual((row["key"], row["text"], row["edited"], row["source"]), (
                "kakao:301:msg:5", "사진\n(첨부 이미지 내용) 준비물 체육복", False, "edb"))
            self.assertEqual([r["key"] for r in self.search("급식표")], ["kakao:301:msg:6"])
            rc, line = run()
            self.assertEqual((rc, sent), (0, [3]))
            self.assertTrue(line.startswith("images: kakaotalk candidates=3 new=0 "), line)

    def test_which_photos_are_candidates(self):
        self.capture([photo(4, sent=NOW - 4 * 86_400), photo(5), photo(6, typ=images.PHOTOS), photo(7),
                      photo(8, typ=images.PHOTO | 0x4000), E.msg(301, 9)],
                     {4: {"url": "http://old.example/a.jpg"}, 5: {"url": link("a", NOW - 1)}, 6: {"imageUrls": [link("b", NOW - 1), link("c")]},
                      7: {"url": images.SITE + "d.jpg"}, 8: {"url": link("e")}})
        self.assertEqual([(p.id, p.message, p.n, p.ts_ms, p.source) for p in self.pictures()], [
            ("kakao:301:imgtext:6:1", "kakao:301:msg:6", 1, (NOW - 3600) * 1000, link("c")),
            ("kakao:301:imgtext:7:0", "kakao:301:msg:7", 0, (NOW - 3600) * 1000, images.SITE + "d.jpg")])

    def test_links(self):
        one, two = json.dumps({"url": "u"}), json.dumps({"imageUrls": ["u", "v"]})
        for native, links in (
                ({"type": 2, "attachement": one}, ["u"]), ({"type": "27", "attachement": two}, ["u", "v"]),
                ({"type": 1, "attachement": one}, []), ({"type": 2 | 0x4000, "attachement": one}, []),
                ({"type": 2, "attachement": one, "deleted": 1}, []),
                ({"type": 2, "attachement": one, "is_encrypt_delete_msg": 1}, []),
                ({"type": 2, "attachement": json.dumps({"url": "u", "enc": "31"})}, []),
                ({"type": 2, "attachement": "{"}, []), ({"type": 2, "attachement": "[]"}, []), ({"type": 2}, []),
                ({"type": 2, "attachement": {"$b64": "eA=="}}, []), ({"type": 2, "attachement": "{}"}, []), ({}, [])):
            with self.subTest(native):
                self.assertEqual(images.links(native), links)


class Server(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.server.asked.append(self.path)
        body = b"x" * (step.MAX_BYTES + 100) if self.path == "/big" else PNG
        self.send_response(302 if self.path == "/moved" else 403 if self.path == "/old" else 200)
        if self.path == "/moved":
            self.send_header("Location", "/ok")
        self.send_header("Content-Length", str(len(body) + (self.path == "/cut")))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestFetch(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.asked = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.site = f"http://127.0.0.1:{self.server.server_port}/"

    def get(self, url):
        return images.fetch(step.Picture("", "", 0, "", 0, url))

    def test_only_the_photo_server_is_asked(self):
        with mock.patch.object(images, "OPEN", side_effect=AssertionError("asked")):
            for url in ("http://talk.kakaocdn.net/a", "https://talk.kakaocdn.net.example/a", "https://example/a",
                        "https://x@talk.kakaocdn.net/a", "https://talk.kakaocdn.net:444/a", "https://talk.kakaocdn.net@example/",
                        "file:///c:/a", ""):
                with self.subTest(url), self.assertRaises(FetchError):
                    self.get(url)

    def test_what_a_reply_gives(self):
        with mock.patch.object(images, "SITE", self.site):
            self.assertEqual(self.get(self.site + "ok"), PNG)
            self.assertEqual(len(self.get(self.site + "big")), step.MAX_BYTES + 1)
            for path in ("moved", "old", "cut", "a b"):
                with self.subTest(path), self.assertRaises(FetchError):
                    self.get(self.site + path)
        self.assertEqual(self.server.asked, ["/ok", "/big", "/moved", "/old", "/cut"])     # the redirect not followed


class TestFold(unittest.TestCase):
    def test_a_photo_text_waits_for_its_message(self):
        def rec(origin, key, rev, op="put", **native):
            return {"v": 1, "kind": key.split(":")[2], "origin": origin, "key": key, "rev": rev, "op": op,
                    "native": native or None, "derived": {}, "ts_ms": None}
        con, st = h.empty_index(APP, False), s.new_state(APP, False)
        self.addCleanup(con.close)
        rows = lambda: con.execute("SELECT log_id, message, edited FROM kakao").fetchall()   # noqa: E731
        first, second = "(첨부 이미지 내용) 첫째", "(첨부 이미지 내용) 둘째"
        for seq, (r, want) in enumerate((
                (rec("kk_image_text", "kakao:9:imgtext:5:1", 1, text="둘째"), []),
                (rec("edb", "kakao:9:msg:5", 1, message="", type=27), [("5", second, 0)]),
                (rec("kk_image_text", "kakao:9:imgtext:5:0", 1, text="첫째"), [("5", f"{first}\n{second}", 0)]),
                (rec("kk_image_text", "kakao:9:imgtext:5:0", 1, text="다른 글"), [("5", f"{first}\n{second}", 0)]),
                (rec("edb", "kakao:9:msg:5", 2, message="사진", type=27), [("5", f"사진\n{first}\n{second}", 0)]),
                (rec("kk_image_text", "kakao:9:imgtext:5:1", 2, "purged"), [("5", f"사진\n{first}", 0)])), 1):
            h.fold_manifest(con, APP, st, seq, [r])
            self.assertEqual(rows(), want, seq)


if __name__ == "__main__":
    unittest.main()
