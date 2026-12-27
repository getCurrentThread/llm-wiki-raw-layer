# -*- coding: utf-8 -*-
"""The Mattermost fetch step against an in-process fake server: cursors, catch-up, kept files, the HTTP client, sign-in."""
import contextlib
import hashlib
import http.client
import io
import json
import os
import random
import shutil
import unittest
from collections import Counter
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import BaseHandler
from urllib.response import addinfourl

from appkit.archive import FetchError, load
from mattermost import fetch
from mattermost import origins as reader
from mattermost.fetch import MattermostClient, login, sync, token
from mattermost.tests.fixtures import Fixture
from tests.core.appfix import _force, by_key, capture, invariants, records, replay_diff

URL = "https://mm.example"
ME, TEAM = "u" + "0" * 25, "t" + "1".zfill(25)


def pid(n):
    return "p" + str(n).zfill(25)


def pass_notes(root):
    """The notes one pass of the capture reader over the archive at root leaves."""
    notes = Counter()
    for c in reader.containers(root, root.joinpath("manifest.json").read_bytes(), notes):
        for _row in c.get("rows") or ():
            pass
    return notes


class Server:
    """Just enough of API v4: cursor paging as the server does it (`before`/`after` compare the cursor post's
    create_at strictly; a cursor post that no longer exists matches nothing)."""

    def __init__(self):
        self.channels, self.posts, self.fail, self.calls = {}, {}, {}, []
        self.files, self.file_fail = {}, {}
        self.clock, self.seq = 1_700_000_000_000, 0

    def channel(self, n, name="general", display=None, posts=0, same=1):
        cid = "c" + str(n).zfill(25)
        self.channels[cid] = {"id": cid, "type": "O", "name": name, "display_name": display or name,
                              "team_id": TEAM, "delete_at": 0, "last_post_at": 0}
        self.posts[cid] = []
        self.add(cid, posts, same)
        return cid

    def add(self, cid, count, same=1):
        """`count` posts, `same` of them sharing each create_at."""
        for i in range(count):
            self.clock += 1000 * (i % same == 0)
            self.seq += 1
            self.posts[cid].append({"id": pid(self.seq), "channel_id": cid, "create_at": self.clock, "update_at": self.clock,
                                    "edit_at": 0, "delete_at": 0, "user_id": ME, "root_id": "", "type": "",
                                    "message": "synthetic", "props": {}, "metadata": {}})
            self.channels[cid]["last_post_at"] = self.clock

    def edit(self, cid, i):
        """Post i of the channel edited now: the server moves last_post_at with an edit too."""
        self.clock += 1000
        self.posts[cid][i].update(message="edited", edit_at=self.clock, update_at=self.clock)
        self.channels[cid]["last_post_at"] = self.clock

    def upload(self, cid, size, delete_at=0):
        """A post carrying one file of `size` synthetic bytes; returns the file id."""
        self.add(cid, 1)
        post, fid = self.posts[cid][-1], "f" + str(self.seq).zfill(25)
        self.files[fid] = bytes((i + self.seq) % 251 for i in range(size))
        post["file_ids"] = [fid]
        post["metadata"] = {"files": [{"id": fid, "post_id": post["id"], "channel_id": cid, "name": "f.exe", "size": size,
                                       "create_at": post["create_at"], "delete_at": delete_at}]}
        return fid

    def request(self, method, path, query=None, body=None, binary=False):
        self.calls.append((path, dict(query or {})))
        parts = path.strip("/").split("/")
        if path == "/users/me":
            return {"id": ME, "username": "me"}
        if path == "/users/me/teams":
            return [{"id": TEAM, "name": "team", "display_name": "Team"}]
        if parts[:3] == ["users", "me", "teams"] and parts[4] == "channels":
            return [dict(c, total_msg_count=len(self.posts[c["id"]])) for c in self.channels.values()]
        if path == "/users/ids":
            return [{"id": u, "username": "u" + u[-2:]} for u in body]
        if parts[0] == "channels" and parts[2] == "posts":
            return self.page(parts[1], query)
        if parts[0] == "files" and binary:
            status = self.file_fail.get(parts[1])
            if status is not None:
                raise FetchError("auth_required" if status == 401 else "api_error", status)
            return self.files[parts[1]]
        raise AssertionError("unexpected endpoint " + path)

    def page(self, cid, query):
        status, skip = self.fail.get(cid, (None, 0))
        if status is not None and len(self.post_calls(cid)) > skip:
            raise status if isinstance(status, BaseException) else FetchError("api_error", status)
        rows = sorted(self.posts[cid], key=lambda p: (p["create_at"], p["id"]))
        stamp, per = {p["id"]: p["create_at"] for p in rows}, query["per_page"]
        if "after" in query:
            page = [p for p in rows if query["after"] in stamp and p["create_at"] > stamp[query["after"]]][:per]
        else:
            older = rows if "before" not in query else \
                [p for p in rows if query["before"] in stamp and p["create_at"] < stamp[query["before"]]]
            page = older[-per:]
        return {"order": [p["id"] for p in reversed(page)], "posts": {p["id"]: dict(p) for p in page}}

    def client(self):
        c = MattermostClient(URL, "synthetic-token", sleep=lambda s: None, rate=0)
        c.request = self.request
        return c

    def post_calls(self, cid):
        return [q for p, q in self.calls if p == f"/channels/{cid}/posts"]


class Base(unittest.TestCase):
    def setUp(self):
        self.fx, self.srv = Fixture(), Server()
        self.addCleanup(shutil.rmtree, self.fx.base, onerror=_force)

    def sync(self, **kw):
        return sync(self.fx.mm, self.srv.client(), **kw)

    def manifest(self):
        return load(self.fx.mm / "manifest.json")

    def ids(self, cid):
        rel = self.manifest()["channels"][cid]["path"]
        return [json.loads(x)["id"] for x in self.fx.mm.joinpath("posts", *rel.split("/")).read_bytes().splitlines() if x]

    def served(self, cid):
        return [p["id"] for p in self.srv.posts[cid]]


class TestSync(Base):
    def test_no_user_lookup_for_a_skipped_direct_message(self):
        client = Mock(user_id=ME)
        other = "u" + "9".zfill(25)
        channel = dict(id="dm", type="D", name=f"{ME}__{other}", total_msg_count=1)
        self.assertEqual(fetch.plan(client, {}, [channel], [other]), ([], 1))
        self.assertEqual(fetch.plan(client, {}, [dict(channel, total_msg_count=0)], []), ([], 0))
        client.user.assert_not_called()

    def test_a_new_direct_message_is_excluded_by_its_name(self):
        """The server names a direct message by two user ids: the @name of the pattern is looked up before any post."""
        other = "u" + "9".zfill(25)
        cid = self.srv.channel(1, posts=3)
        self.srv.channels[cid].update(type="D", name=f"{ME}__{other}", display_name="")
        stats = self.sync(patterns=["@u09"])
        self.assertEqual((stats["excluded"], stats["posts_written"], self.srv.post_calls(cid)), (1, 0, []))

    def test_backfill_then_forward_and_capture(self):
        cid = self.srv.channel(1, posts=450)
        skip = self.srv.channel(2, name="room-x", display="Room (Skip-Me)", posts=2)
        kept = "u" + "9".zfill(25)          # users.json never shrinks
        self.fx.mm.joinpath("users.json").write_text(json.dumps({kept: {"username": "kept"}}), encoding="utf-8")
        stats = self.sync(patterns=["skip-me"])
        self.assertEqual((stats["channels"], stats["posts_written"], stats["errors"], stats["excluded"]), (1, 450, 0, 1))
        self.assertEqual((skip in self.manifest()["channels"], self.srv.post_calls(skip)), (False, []))   # excluded before any fetch
        # three pages back and no forward request: the channel's last_post_at is the newest post's
        self.assertEqual([tuple(k for k in ("before", "after") if k in q) for q in self.srv.post_calls(cid)],
                         [(), ("before",), ("before",)])
        self.assertEqual(self.ids(cid), self.served(cid))
        st = self.manifest()["channels"][cid]
        self.assertEqual((st["backfill_done"], st["newest_post_id"], st["post_count"]), (True, self.ids(cid)[-1], 450))
        users = load(self.fx.mm / "users.json")
        self.assertEqual((users[kept], ME in users), ({"username": "kept"}, True))
        self.assertEqual(capture(self.fx), 0)
        newest = self.ids(cid)[-1]
        self.srv.add(cid, 3)
        self.srv.calls.clear()
        self.assertEqual(self.sync(patterns=["skip-me"])["posts_written"], 3)
        self.assertEqual(self.srv.post_calls(cid), [{"per_page": 200, "after": newest}])
        self.assertEqual(capture(self.fx), 0)
        self.assertEqual(sum(1 for k in by_key(records(self.fx)) if k.startswith("mm:post:")), 453)
        self.assertEqual((invariants(self.fx)[0], replay_diff(self.fx)), ({}, 0))

    def test_an_edit_only_channel_is_asked_once(self):
        """An edit moves last_post_at past the newest post for good: the channel is asked once (nothing comes), then
        not again until last_post_at moves."""
        cid = self.srv.channel(1, posts=3)
        self.sync()
        self.srv.edit(cid, 0)
        counts = []
        for _ in range(3):
            self.srv.calls.clear()
            self.sync()
            counts.append(len(self.srv.post_calls(cid)))
        self.assertEqual(counts, [2, 0, 0])
        self.srv.add(cid, 1)
        self.srv.calls.clear()
        self.assertEqual(self.sync()["posts_written"], 1)
        self.assertEqual(self.ids(cid), self.served(cid))
        self.srv.fail[cid] = (500, 0)               # a failed channel is asked again, edit-only or not
        self.srv.edit(cid, 1)
        self.sync()
        del self.srv.fail[cid]
        for n in (2, 0):
            self.srv.calls.clear()
            self.assertEqual((self.sync()["errors"], len(self.srv.post_calls(cid))), (0, n))

    def test_failure_mid_backfill_keeps_the_published_page(self):
        cid = self.srv.channel(1, posts=450)
        self.srv.fail[cid] = (400, 1)
        stats = self.sync()
        self.assertEqual((stats["errors"], stats["posts_written"]), (1, 200))
        st = self.manifest()["channels"][cid]
        self.assertEqual((st["backfill_done"], st["error"]), (False, "collection_failed"))
        self.assertEqual(st["oldest_cursor"], self.ids(cid)[1])    # the next page re-reads the oldest timestamp
        del self.srv.fail[cid]
        self.srv.calls.clear()
        self.assertEqual(self.sync()["errors"], 0)
        self.assertEqual(self.srv.post_calls(cid)[0]["before"], st["oldest_cursor"])
        self.assertEqual(self.ids(cid), self.served(cid))

    def test_purged_cursor_catches_up_in_parts_and_moves_the_cursor_last(self):
        cid = self.srv.channel(1, posts=5)
        self.sync()                                 # one post request
        purged = self.srv.posts[cid].pop()["id"]    # the cursor post is purged: `after=` it matches nothing
        self.srv.add(cid, 450)
        self.srv.fail[cid] = (RuntimeError("killed"), 4)    # the third catch-up page
        with patch.object(fetch, "FLUSH_POSTS", 100), self.assertRaises(RuntimeError):
            self.sync()
        self.assertEqual(self.manifest()["channels"][cid]["newest_post_id"], purged)    # parts published, cursor not moved
        self.assertEqual(len(self.ids(cid)), 5 + 399)
        del self.srv.fail[cid]
        self.srv.calls.clear()
        self.assertEqual(self.sync()["posts_written"], 51)
        self.assertEqual([tuple(k for k in ("before", "after") if k in q) for q in self.srv.post_calls(cid)][:2],
                         [("after",), ()])
        self.assertEqual(self.manifest()["channels"][cid]["newest_post_id"], self.served(cid)[-1])
        self.assertEqual(len(self.ids(cid)), 5 + 450)       # the purged post stays in the archive

    def test_kept_files_cap_pointers_and_failures_that_hold_nothing_back(self):
        cid = self.srv.channel(1, posts=1)
        small, _big, _gone, missing, short = [self.srv.upload(cid, n, d) for n, d in ((10, 0), (101, 0), (5, 1), (4, 0), (4, 0))]
        self.srv.file_fail[missing] = 404
        self.srv.files[short] = b"abc"              # fewer bytes than its FileInfo says
        files = lambda: sorted(p.rsplit("/", 1)[1] for p, _q in self.srv.calls if p.startswith("/files/"))    # noqa: E731
        kept = lambda: self.fx.mm.joinpath("files", small[:2], small)    # noqa: E731
        stats = self.sync(files_cap=100)
        self.assertEqual((stats["files_stored"], stats["files_failed"], stats["errors"]), (1, 2, 0))
        self.assertEqual(files(), sorted([small, missing, short]))          # over the cap or deleted: never requested
        entry = {"post_id": self.srv.posts[cid][-5]["id"], "sha256": hashlib.sha256(self.srv.files[small]).hexdigest(),
                 "size": 10, "path": f"files/{small[:2]}/{small}"}
        self.assertEqual(load(self.fx.mm / "files.json"), {small: entry})
        self.assertEqual(len(self.ids(cid)), 6)                             # failed downloads hold no post back
        kept().unlink()                             # a kept file gone from disk is fetched again under the same pointer
        self.assertEqual(self.sync(files_cap=100)["files_stored"], 1)
        self.assertEqual(kept().read_bytes(), self.srv.files[small])
        self.srv.file_fail[missing] = 401
        with self.assertRaisesRegex(FetchError, "auth_required"):
            self.sync(files_cap=100)

    def test_timestamp_ties_across_page_edges_backward_and_forward(self):
        cid = self.srv.channel(1, posts=450, same=7)        # 200 = 28 * 7 + 4: every page edge splits a tie
        self.assertEqual(self.sync()["posts_written"], 450)
        self.assertEqual(self.ids(cid), self.served(cid))
        self.srv.add(cid, 450, same=7)
        self.assertEqual(self.sync()["posts_written"], 450)
        self.assertEqual(self.ids(cid), self.served(cid))

    def test_publish_failure_keeps_the_committed_cursor(self):
        cid = self.srv.channel(1, posts=5)
        self.sync()
        committed = self.manifest()["channels"][cid]
        self.srv.add(cid, 2)
        with patch.object(fetch, "publish", side_effect=FetchError("archive_busy")):
            stats = self.sync()
        self.assertEqual((stats["errors"], stats["posts_written"]), (1, 0))
        self.assertEqual(self.manifest()["channels"][cid], dict(committed, error="collection_failed"))
        stats = self.sync()
        self.assertEqual((stats["errors"], stats["posts_written"]), (0, 2))
        self.assertEqual(self.ids(cid), self.served(cid))

    def test_torn_tail_and_duplicates_are_repaired_on_publish(self):
        cid = self.srv.channel(1, posts=3)
        self.sync()
        target = self.fx.mm.joinpath("posts", *self.manifest()["channels"][cid]["path"].split("/"))
        data = target.read_bytes()
        notes = lambda: pass_notes(self.fx.mm)    # noqa: E731
        target.write_bytes(data + data.splitlines(keepends=True)[0] + b'{"id": "half')
        self.assertEqual(notes()["partial_tail"], 1)
        self.srv.add(cid, 1)
        self.sync()
        self.assertEqual(sorted(self.ids(cid)), sorted(self.served(cid)))
        self.assertEqual((notes()["partial_tail"], notes()["bad_line"]), (0, 0))

    def test_archive_is_bound_to_one_account_and_server(self):
        self.srv.channel(1, posts=1)
        self.sync()
        man, write = self.manifest(), lambda m: self.fx.mm.joinpath("manifest.json").write_text(json.dumps(m), encoding="utf-8")
        for key, value in (("user_id", "u" + "7" * 25), ("base_url", "https://other.example")):
            write(dict(man, **{key: value}))
            with self.assertRaisesRegex(FetchError, "account_changed"):
                self.sync()
        write(man)
        self.assertEqual(self.sync()["errors"], 0)

    def test_the_auth_check_says_whose_archive_it_is(self):
        """null before the first sync, false for what a sync would refuse. It writes nothing."""
        def check():
            out = io.StringIO()
            with patch.object(fetch, "MattermostClient", lambda *_a: self.srv.client()), \
                    patch.object(fetch, "token", return_value="x"), patch("rawlayer.capture.precheck.check"), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(fetch.main(["--auth-check", "--config", str(self.fx.config_path)]), 0)
            said = json.loads(out.getvalue())
            self.assertEqual(said["status"], "authenticated")
            return said["same_account"]
        self.srv.channel(1, posts=1)
        self.assertIsNone(check())
        self.assertFalse((self.fx.mm / "_collector_identity.json").exists())
        self.sync()
        man, identity = self.fx.mm / "manifest.json", self.fx.mm / "_collector_identity.json"
        held = {file: file.read_bytes() for file in (man, identity)}
        self.assertIs(check(), True)
        for file, change in ((man, {"user_id": "u" + "7" * 25}), (man, {"base_url": "https://other.example"}),
                             (identity, {"sha256": "0" * 64})):
            file.write_text(json.dumps(json.loads(held[file]) | change), encoding="utf-8")
            self.assertIs(check(), False)
            file.write_bytes(held[file])


class ForwardSkipProperty(Base):
    SEEDS, RUNS = 6, 4  # each run synced into two archives

    def test_skip_costs_nothing_and_loses_nothing(self):
        """For all post streams (new posts, replies, edits, ties at the cursor, last_post_at = 0, a failed channel):
        the archive after each run equals the one synced without the shortcut, and a channel costs no request iff
        it did not fail last time and 0 < last_post_at, which is not past its newest archived create_at (51f4571)
        or is the one a finished pass already saw."""
        seen = dict.fromkeys(("skipped", "asked", "failed_then_asked", "tie", "edit_only", "edit_only_skipped"), 0)
        for seed in range(self.SEEDS):
            rng, srv = random.Random(seed), Server()
            a, b = Fixture(), Fixture()
            self.addCleanup(shutil.rmtree, a.base, onerror=_force)
            self.addCleanup(shutil.rmtree, b.base, onerror=_force)
            cids = [srv.channel(n, name=f"ch{n}", posts=rng.randint(1, 3)) for n in range(rng.randint(4, 5))]
            zero = {c for c in cids if rng.random() < 0.25}         # a server that reports no last_post_at
            for run in range(self.RUNS):
                for cid in cids:
                    for _ in range(rng.choice((0, 0, 1, 2))):
                        event = rng.choice(("post", "reply", "edit", "edit", "tie", "odd"))
                        if event == "edit":
                            srv.edit(cid, rng.randrange(len(srv.posts[cid])))
                            continue
                        srv.add(cid, 1)
                        p = srv.posts[cid][-1]
                        if event == "reply":
                            p["root_id"] = srv.posts[cid][0]["id"]
                        elif event == "tie":                        # the create_at of the channel's newest post
                            p["create_at"] = p["update_at"] = max(q["create_at"] for q in srv.posts[cid][:-1])
                            srv.channels[cid]["last_post_at"] = max(max(q["create_at"], q["edit_at"])
                                                                    for q in srv.posts[cid])
                            seen["tie"] += 1
                        elif event == "odd":
                            p["message"] = "x\ud800"                  # a lone surrogate in the server's JSON
                    if cid in zero:
                        srv.channels[cid]["last_post_at"] = 0
                srv.fail = {c: (500, 0) for c in cids if rng.random() < 0.15}
                before = load(a.mm / "manifest.json") or {"channels": {}}
                for st in before["channels"].values():
                    if rng.random() < 0.3:                          # failed last time (a publish that failed, say)
                        st["error"] = "collection_failed"
                a.mm.joinpath("manifest.json").write_text(json.dumps(before), encoding="utf-8")
                known = {c: max([json.loads(x)["create_at"] for x in ls] or [0]) for c, ls in self.lines(a, cids).items()}
                man = load(b.mm / "manifest.json")
                if man:                                             # b runs without the shortcut: every channel failed
                    for st in man["channels"].values():
                        st["error"] = "collection_failed"
                    b.mm.joinpath("manifest.json").write_text(json.dumps(man), encoding="utf-8")
                srv.calls.clear()
                sync(a.mm, srv.client())
                for cid in cids:
                    failed = before["channels"].get(cid, {}).get("error")
                    lpa = srv.channels[cid]["last_post_at"]
                    same = lpa == before["channels"].get(cid, {}).get("seen_last_post_at")
                    skip = 0 < lpa and (lpa <= known[cid] or same) and not failed
                    self.assertEqual(srv.post_calls(cid) == [], skip, f"seed={seed} run={run} {cid}")
                    seen["skipped" if skip else "asked"] += 1
                    seen["failed_then_asked"] += bool(failed and 0 < lpa <= known[cid])
                    seen["edit_only_skipped"] += bool(skip and lpa > known[cid])
                sync(b.mm, srv.client())
                self.assertEqual(self.lines(a, cids), self.lines(b, cids), f"seed={seed} run={run}")
                for cid in cids:
                    seen["edit_only"] += srv.channels[cid]["last_post_at"] > max(p["create_at"] for p in srv.posts[cid])
        for what, n in seen.items():    # keep the generator honest
            self.assertGreater(n, 2, f"only {n} cases with {what}")

    @staticmethod
    def lines(fx, cids):
        """{channel id: its archived lines, sorted}."""
        man = (load(fx.mm / "manifest.json") or {"channels": {}})["channels"]
        paths = {c: fx.mm.joinpath("posts", *man[c]["path"].split("/")) if c in man else None for c in cids}
        return {c: sorted(p.read_bytes().splitlines()) if p and p.exists() else [] for c, p in paths.items()}


def http_error(status, body=b"{}", headers=None):
    return HTTPError(URL, status, "synthetic", headers or {}, io.BytesIO(body))


def answer(value, headers=None):
    return addinfourl(io.BytesIO(json.dumps(value).encode()), headers or {}, URL)


def opener_of(replies, seen=None):
    def opener(req, timeout=None):
        seen is None or seen.append(req)
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply
    return opener


def client(opener):
    return MattermostClient(URL, "private-secret", opener=opener, sleep=lambda s: None, rate=0)


class TestHttp(unittest.TestCase):
    def test_retry_header_and_redaction(self):
        seen = []
        replies = iter([http_error(429, headers={"Retry-After": "0"}), http_error(503), answer({"id": ME})])
        c = client(opener_of(replies, seen))
        self.assertEqual(c.authenticate()["id"], ME)
        self.assertEqual((c.requests, seen[0].get_header("Authorization")), (3, "Bearer private-secret"))
        for status, category in ((401, "auth_required"), (403, "api_error")):
            with self.assertRaises(FetchError) as raised:
                client(opener_of(iter([http_error(status, b"private-secret")]))).authenticate()
            self.assertEqual((str(raised.exception), raised.exception.status), (category, status))
            self.assertNotIn("private-secret", repr(raised.exception.args))
        with self.assertRaisesRegex(FetchError, "bad_url"):
            MattermostClient("http://mm.example", "t")

    def test_redirect_is_refused_not_followed(self):
        class Redirect(BaseHandler):
            handler_order = 50                      # answers before the real HTTPS handler would connect
            seen = []

            def https_open(self, req):
                self.seen.append(req.full_url)
                headers = http.client.parse_headers(io.BytesIO(b"Location: http://elsewhere.example/x\r\n\r\n"))
                response = addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
                response.msg = "Found"
                return response
        transport = Redirect()
        with self.assertRaises(FetchError) as raised:
            client(fetch._opener(transport)).authenticate()
        self.assertEqual((str(raised.exception), raised.exception.status), ("api_error", 302))
        self.assertEqual(transport.seen, [URL + "/api/v4/users/me"])

    def test_login_keeps_only_the_token(self):
        fx = Fixture()
        self.addCleanup(shutil.rmtree, fx.base, onerror=_force)
        path, answers = fx.base / "token.txt", iter(["someone", "123456", "someone"])
        replies = iter([http_error(401, b'{"id": "mfa.validate_token.authenticate.app_error"}'),
                        answer({"id": ME}, {"Token": "session-token"}), http_error(401)])
        ask, secret = (lambda p: next(answers)), (lambda p: "pw-secret")
        with patch("rawlayer.capture.precheck.check"), patch.dict(os.environ, {"MM_TOKEN": ""}):
            self.assertEqual(login(URL, str(path), opener_of(replies), ask=ask, secret=secret), {"status": "auth_ready"})
            self.assertEqual((path.read_text(encoding="ascii"), token(str(path))), ("session-token\n", "session-token"))
            path.unlink()
            with self.assertRaisesRegex(FetchError, "auth_failed"):     # a wrong password leaves no file
                login(URL, str(path), opener_of(replies), ask=ask, secret=secret)
            self.assertFalse(path.exists())
            with self.assertRaisesRegex(FetchError, "unsafe_token_path"):
                token("relative-token.txt")


class TestLogin(Base):
    """`python -m mattermost.fetch --login` at a terminal and with the answers piped in, against a server that wants a
    code from one account."""

    def setUp(self):
        super().setUp()
        self.token = self.fx.base / "token.txt"
        self.fx.write_config(mm_url=URL, mm_token_file=str(self.token))
        self.sent = []

    def server(self, req, timeout=None):
        body = json.loads(req.data)
        self.sent.append(body)
        if (body["login_id"], body["password"]) not in (("plain", " 비밀 pw"), ("careful", " 비밀 pw")):
            raise http_error(401, b'{"id": "api.user.login.invalid_credentials_email_username"}')
        if body["login_id"] == "careful" and body.get("token") != "123456":
            raise http_error(401, b'{"id": "mfa.validate_token.authenticate.app_error"}')
        return answer({"id": ME}, {"Token": "session-token"})

    def login(self, stdin):
        out, err = io.StringIO(), io.StringIO()
        with patch("rawlayer.capture.precheck.check"), patch.object(fetch, "_OPEN", self.server), \
                patch("sys.stdin", stdin), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fetch.main(["--login", "--config", str(self.fx.config_path)])
        self.assertNotRegex(out.getvalue() + err.getvalue(), "비밀|123456|careful|session-token")
        return rc, json.loads(out.getvalue())["status"]

    def test_answers_from_a_pipe(self):
        cases = (("plain\n 비밀 pw\n\n", (0, "auth_ready"), 1), ("plain\r\n 비밀 pw\r\n", (0, "auth_ready"), 1),
                 ("careful\n 비밀 pw\n123456\n", (0, "auth_ready"), 2), ("careful\n 비밀 pw\n\n", (2, "mfa_required"), 1),
                 ("careful\n 비밀 pw", (2, "mfa_required"), 1), ("careful\n 비밀 pw\n000000", (2, "auth_failed"), 2),
                 ("careful\nwrong\n123456", (2, "auth_failed"), 1), ("plain", (2, "auth_required"), 0),
                 ("", (2, "auth_required"), 0))
        for text, want, requests in cases:
            with self.subTest(text):
                self.sent.clear()
                stdin = io.TextIOWrapper(io.BytesIO(text.encode("utf-8")), encoding="cp949")    # whatever the code page
                self.assertEqual((self.login(stdin), len(self.sent)), (want, requests))
                self.assertEqual(self.token.exists(), want[0] == 0)
                self.token.unlink(missing_ok=True)

    def test_at_a_terminal_it_asks(self):
        typed = iter(["careful", "123456"])
        with patch("builtins.input", lambda prompt: next(typed)), \
                patch("getpass.getpass", lambda prompt: " 비밀 pw"):
            self.assertEqual(self.login(Mock(isatty=lambda: True)), (0, "auth_ready"))
        self.assertEqual(self.token.read_text(encoding="ascii"), "session-token\n")


class TestApp(Base):
    def test_command_line_exit_codes(self):
        argv, out = ["--config", str(self.fx.config_path)], io.StringIO()
        with patch("rawlayer.capture.precheck.check"), contextlib.redirect_stdout(out):
            for result, code in (({"status": "ok", "errors": 0}, 0), ({"status": "ok", "errors": 2}, 75),
                                 (FetchError("auth_required"), 2), (FetchError("account_changed"), 2),
                                 (FetchError("collector_busy"), 75), (RuntimeError("synthetic"), 1)):
                kw = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with self.subTest(code=code), patch.object(fetch, "sync_config", **kw):
                    self.assertEqual(fetch.main(argv), code)
        self.assertNotIn("synthetic", out.getvalue())
