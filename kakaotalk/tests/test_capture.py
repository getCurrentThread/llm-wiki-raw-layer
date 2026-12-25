# -*- coding: utf-8 -*-
"""The kakaotalk backup origin on synthetic inputs: pinned genesis records (types, 2^53 ids, derived titles), an
unchanged re-run and the ledger invariants, schema_base and a column added later. Not covered, on purpose: malformed
primary keys (counted and skipped); vanished, determinism and recovery are core (tests/core)."""
import gzip
import json
import shutil
import sqlite3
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

    def test_a_table_of_any_name_is_counted(self):
        """A table that a client's update may bring stands in the manifest as a hash, whatever its name."""
        con = sqlite3.connect(self.fx.backup / "101.sqlite")
        for name in ("messages", "rooms", "cursors", "other"):
            con.execute(f"CREATE TABLE {name}(a)")
        con.commit()
        con.close()
        self.assertEqual(h.capture(self.fx, ORIGINS), 0)
        tables = [c["tables"] for c in h.manifests(self.fx)[0]["origins"]["backup_decrypted"]["containers"].values()]
        self.assertEqual(sorted(sum(name.startswith("t_") for name in t) for t in tables), [0, 4])

    def test_schema_base_and_a_column_added_later(self):
        """schema_base keeps each table's rev-1 columns: a column added later is left out of every row while it holds
        its default (no record but the schema's), and taken in where it does not."""
        self.assertEqual(h.capture(self.fx, ORIGINS), 0)
        for sql in ("ALTER TABLE chatLogs ADD COLUMN extra2 INTEGER DEFAULT 0", "UPDATE chatLogs SET extra2=5 WHERE logId=2"):
            con = sqlite3.connect(self.fx.backup / "101.sqlite")
            con.execute(sql)
            con.commit()
            con.close()
            self.assertEqual(h.capture(self.fx, ORIGINS), 0)
        recs = [(r["seq"], r["key"], r["rev"], r["native"].get("extra2", "-")) for r in h.records(self.fx) if r["seq"] > 1]
        self.assertEqual(recs, [(2, "kakao:101@chatLogs", 2, "-"), (3, "kakao:101:msg:2", 2, 5)])
        con = sqlite3.connect(self.fx.data_root / "raw" / ".state" / "state.sqlite")
        cols = con.execute("SELECT cols FROM schema_base WHERE origin='backup_decrypted' AND key='kakao:101@chatLogs'").fetchone()
        con.close()
        self.assertEqual(json.loads(cols[0])[-2:], ["deleted", "prevLogId"])
        self.assertEqual(h.replay_diff(self.fx), 0)
