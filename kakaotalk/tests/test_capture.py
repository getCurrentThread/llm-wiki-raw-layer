# -*- coding: utf-8 -*-
"""The kakaotalk backup origin on synthetic inputs: pinned genesis records (types, 2^53 ids, derived titles), an
unchanged re-run and the ledger invariants. Not covered, on purpose: malformed primary keys (counted and skipped);
vanished, determinism and recovery are core (tests/core)."""
import gzip
import shutil
import unittest

from rawlayer.capture import canon
from rawlayer.capture.config import Config
from kakaotalk.tests.fixtures import BIG, Fixture
from tests.core import appfix as h

ORIGINS = ["backup_decrypted"]


class TestCapture(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture().standard()
        self.addCleanup(shutil.rmtree, self.fx.base, onexc=h._force)

    def test_genesis_types_and_rerun(self):
        self.assertEqual(h.capture(self.fx, ORIGINS), 0)
        recs = {r["key"]: r for r in h.records(self.fx)}
        big = recs[f"kakao:102:msg:{BIG}"]
        self.assertEqual((big["native"]["logId"], big["native"]["message"]), (BIG, {"$b64": "/2Jpbg=="}))
        self.assertIsNone(recs["kakao:101:msg:1"]["native"]["attachment"])
        self.assertEqual(recs["kakao:101:attachment:3"]["native"]["attach_fullData"], {"$b64": "AAE="})
        self.assertIn("kakao:101:hist:1:1", recs)
        self.assertIn("kakao:101:meta:2:3", recs)
        self.assertEqual(recs["kakao:101"]["native"], {"chatId": "101"})
        self.assertEqual(recs["kakao:101"]["derived"], {"from": "a", "rows": 3, "to": "b", "title": "r"})
        for r in recs.values():
            self.assertEqual(r["h"], canon.record_h(r["native"], r["derived"]))
        blob = b"".join(gzip.open(Config(self.fx.config_path).raw.joinpath(*s["path"].split("/"))).read()
                        for m in h.manifests(self.fx) for s in m["segments"])
        self.assertNotIn(b"secret draft", blob)                  # drafts are never read
        self.assertEqual(h.capture(self.fx, ORIGINS), 0)         # nothing changes -> no records, manifest without segments
        self.assertEqual(h.manifests(self.fx)[1]["segments"], [])
        self.assertEqual(h.replay_diff(self.fx), 0)
        bad, nums = h.invariants(self.fx)
        self.assertEqual((bad, nums["containers_skipped"], nums["containers_checked"]), ({}, 0, 2))
        self.assertEqual(sum(1 for r in h.records(self.fx) if r["kind"] == "msg"), 6)     # the 2^53 row included

