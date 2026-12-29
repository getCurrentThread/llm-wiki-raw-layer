# -*- coding: utf-8 -*-
"""The mattermost archive origin on synthetic archives: pinned genesis records, exclusion, a channel path that tries to
leave posts/, and files.json pointer validation. Vanished, move, version order and recovery are core rules."""
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from rawlayer.capture import canon, fsio
from mattermost import origins as src_matter
from mattermost.tests.fixtures import Fixture, mm_file, post
from tests.core.appfix import _force, by_key, capture, invariants, manifests, records, replay_diff, run_rawsearch


def channels():
    return {"c1": {"path": "o/c1.jsonl", "posts": [
                post("p1", "c1", files=[mm_file("f1", "p1", "c1")]), post("p2", "c1", msg="a\u2028b"),
                post("p3", "c1", create_at=None), post("p4", "c1", create_at="x")]},
            "c2": {"path": "d/dm.jsonl", "display": "My FEEDback room", "posts": [post("p6", "c2", user="u9")]}}


class TestMM(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(shutil.rmtree, self.fx.base, onerror=_force)

    def origin(self):
        return manifests(self.fx)[0]["origins"]["mm_archive"]

    def test_genesis_records_exclusion_and_rerun(self):
        ch = channels()
        ch["c9"] = {"path": "../evil.jsonl", "posts": [post("p99", "c9")]}      # a path leaving posts/
        self.fx.mm_write(ch)
        self.fx.write_config(mm_exclude_patterns=["feedBack"])
        self.assertEqual(capture(self.fx), 0)
        recs = by_key(records(self.fx))
        kinds = sorted(r[0]["kind"] for r in recs.values())
        self.assertEqual([kinds.count(k) for k in ("post", "file", "ch", "user")], [4, 1, 2, 1])
        self.assertFalse({"mm:ch:c2", "mm:post:p6", "mm:post:p99"} & set(recs))
        self.assertEqual((self.origin()["notes"]["excluded"], self.origin()["notes"]["bad_line"]), (1, 1))
        self.assertEqual(recs["mm:post:p2"][0]["native"]["message"], "a\u2028b")
        self.assertEqual([recs[f"mm:post:p{i}"][0]["ts_ms"] for i in (1, 3, 4)], [1_600_000_000_000, None, None])
        self.assertIsNone(recs["mm:file:f1"][0]["ts_ms"])
        self.assertEqual(sorted(recs["mm:ch:c1"][0]["native"]), sorted(src_matter.CH_WHITELIST))
        c1 = self.origin()["containers"][canon.source_id("posts/o/c1.jsonl")]
        self.assertEqual((c1["kinds"]["post"]["n"], c1["versions"]), (4, 5))
        self.assertEqual(c1["days"], {canon.kst_day(1_600_000_000_000): 2, "none": 2})
        self.assertEqual(capture(self.fx), 0)
        self.assertEqual(manifests(self.fx)[1]["segments"], [])      # an unchanged re-run writes nothing
        self.assertEqual((invariants(self.fx)[0], replay_diff(self.fx)), ({}, 0))

    def test_files_json_pointers(self):
        good = {"post_id": "p1", "sha256": "ab" * 32, "size": 3, "path": "files/f1/f1"}
        stored = {"f1": dict(good, extra="dropped"), "f2": dict(good, path="files/../f2"),
                  "f3": dict(good, path="files/f3/f3", sha256="x"), "f4": dict(good, path="files/f4/f4", size="3")}
        self.fx.mm_write(channels())
        self.fx.mm.joinpath("files.json").write_text(json.dumps(stored), encoding="utf-8")
        self.assertEqual(capture(self.fx), 0)
        recs = by_key(records(self.fx))
        self.assertEqual([r["native"] for r in recs["mm:blob:f1"]], [good])
        self.assertFalse({"mm:blob:f2", "mm:blob:f3", "mm:blob:f4"} & set(recs))
        self.assertEqual(self.origin()["notes"]["bad_line"], 3)
        self.fx.mm.joinpath("files.json").write_text("{}", encoding="utf-8")   # files.json never shrinks
        self.assertEqual(capture(self.fx), 3)

    def test_a_json_file_gone_after_its_read(self):
        """files.json gone between its read and its stat stays an ok container without rows, as the old reader left
        it: its blobs vanish and the run commits nothing (in doubt, nothing is written); users.json is missing."""
        good = {"post_id": "p1", "sha256": "ab" * 32, "size": 3, "path": "files/f1/f1"}
        self.fx.mm_write(channels())
        self.fx.mm.joinpath("files.json").write_text(json.dumps({"f1": good}), encoding="utf-8")
        self.assertEqual(capture(self.fx), 0)
        real = fsio.mtime_s

        def stat(path):
            if Path(path).name in ("files.json", "users.json"):
                raise FileNotFoundError(2, "gone")
            return real(path)
        with mock.patch.object(fsio, "mtime_s", stat):
            self.assertEqual(capture(self.fx), 3)
        man = manifests(self.fx)[-1]
        doc = man["origins"]["mm_archive"]
        self.assertEqual((doc["status"], doc["notes"], doc["counts"], man["segments"]),
                         ("suspect", {"vanished": 1}, {"put": 0, "absent": 0}, []))
        self.assertEqual((doc["containers"][canon.source_id("files.json")],
                          doc["containers"][canon.source_id("users.json")]), ({"status": "ok"}, {"status": "missing"}))
        self.assertEqual((invariants(self.fx)[0], replay_diff(self.fx)), ({}, 0))

    def test_container_statuses_and_a_file_in_two_channels(self):
        """A file attached in two channels keeps both versions, its head where it was seen last; a channel file
        not there is ok when the channel has no posts, else missing; users.json not there is missing; files.json
        is listed only when there."""
        ch = channels()
        del ch["c2"]
        ch["c3"] = {"path": "o/c3.jsonl", "posts": [post("p7", "c3", files=[mm_file("f1", "p7", "c3")])]}
        ch["c4"] = {"path": "o/c4.jsonl", "posts": []}
        ch["c5"] = {"path": "o/c5.jsonl", "posts": [post("p8", "c5")]}
        self.fx.mm_write(ch)
        for rel in ("o/c4.jsonl", "o/c5.jsonl", "../users.json"):
            self.fx.mm.joinpath("posts", *rel.split("/")).unlink()
        self.assertEqual(capture(self.fx), 0)
        sid = {r: canon.source_id(r) for r in ("manifest.json", "users.json")}
        sid.update({c: canon.source_id(f"posts/o/{c}.jsonl") for c in ("c1", "c3", "c4", "c5")})
        f1 = by_key(records(self.fx))["mm:file:f1"]
        self.assertEqual([(r["rev"], r["src"], r["native"]["post_id"]) for r in f1],
                         [(1, sid["c1"], "p1"), (2, sid["c3"], "p7")])
        got = self.origin()["containers"]
        self.assertEqual({s: c["status"] for s, c in got.items()},
                         {sid["manifest.json"]: "ok", sid["c1"]: "ok", sid["c3"]: "ok", sid["c4"]: "ok",
                          sid["c5"]: "missing", sid["users.json"]: "missing"})
        self.assertEqual(({k: v["n"] for k, v in got[sid["c1"]]["kinds"].items()}, got[sid["c1"]]["versions"]),
                         ({"post": 4}, 5))
        self.assertEqual({k: v["n"] for k, v in got[sid["c3"]]["kinds"].items()}, {"file": 1, "post": 1})
        self.assertEqual(capture(self.fx), 0)
        self.assertEqual(manifests(self.fx)[1]["segments"], [])      # both versions known, the head unchanged
        self.assertEqual((invariants(self.fx)[0], replay_diff(self.fx)), ({}, 0))



def odd_archive():
    """(channels, users): every odd record of the pool, each in its own post, channel or user, next to the
    normal post p0 of channel c1."""
    ch = {"c1": {"path": "o/c1.jsonl", "posts": [post("p0", "c1", msg="keep")]}}
    odd = [post(f"p{ts!r}", "c1", create_at=ts) for ts in (253402268400000, 10 ** 15, 2 ** 63, -1, float("nan"),
                                                           float("inf"))]
    odd += [post(pid, "c1") for pid in ("p\ud800", "\udfff", "p\x01", "p:1")]
    odd.append(post("pf", "c1", files=[mm_file("f\ud800", "pf", "c1")]))
    ch["c1"]["posts"] += odd
    paths = [("c\ud800", "o/c2.jsonl"), ("c\x01", "o/c3.jsonl")]
    if os.name == "nt":                                  # no other system has a file of such a name
        paths.append(("c4", "o/\ud800.jsonl"))
    for cid, path in paths:
        ch[cid] = {"path": path, "posts": [post("p" + cid, cid)]}
    users = {"u\ud800": {"username": "x"}, "u1": {"username": "a"}}
    return ch, users


class OddRecordProperty(unittest.TestCase):
    def test_odd_records_never_stop_the_run(self):
        """For all odd records of the pool (a timestamp outside the calendar, negative or not finite, an id or channel
        path with a lone surrogate or a control character) next to a normal post: capture ends 0 or 75, the normal
        post is committed, the ledger is sound and the index builds (canon kst_day / pk_text fixes). The pool is
        one archive: a record that stopped the run would keep p0 out."""
        fx = Fixture()
        self.addCleanup(shutil.rmtree, fx.base, onerror=_force)
        fx.mm_write(*odd_archive())
        self.assertIn(capture(fx), (0, 75))
        self.assertIn("mm:post:p0", by_key(records(fx)))
        self.assertEqual(invariants(fx)[0], {})
        rc, _out, err = run_rawsearch(["index", "--config", fx.config_path, "--json"])
        self.assertEqual(rc, 0, err)
