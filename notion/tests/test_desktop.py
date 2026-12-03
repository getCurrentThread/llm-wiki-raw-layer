"""Notion desktop database source: a WAL snapshot read without touching the file."""
import json
import sqlite3
import unittest
from notion.fetch import sync
from appkit.archive import FetchError, load
from .fixtures import Fixture, PID, BID, UID, OTHER
from tests.core import appfix as h


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.source = self.fx.base / "notion.db"
        self.con = sqlite3.connect(self.source)
        self.addCleanup(self.con.close)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript("""CREATE TABLE block(id TEXT,type TEXT,properties TEXT,content TEXT,parent_id TEXT,parent_table TEXT,
          alive INTEGER,created_time INTEGER,last_edited_time INTEGER,created_by_id TEXT,last_edited_by_id TEXT,crdt_data BLOB);
          CREATE TABLE notion_user(id TEXT,name TEXT);""")
        for ident, typ, title, content in ((PID, "page", "Synthetic page", [BID, OTHER]), (BID, "text", "synthetic desktop deployment", [])):
            self.con.execute("INSERT INTO block VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (ident, typ, json.dumps({"title": [[title]]}), json.dumps(content), PID, "block", 1,
                              1727740800000, 1727740800000, UID, UID, None))
        self.con.execute("INSERT INTO notion_user VALUES(?,?)", (UID, "Synthetic"))
        self.con.commit()
        self.path = self.fx.root / f"pages/{PID[:2]}/{PID}.json"

    def test_wal_snapshot_readonly_capture_noop(self):
        before = self.source.read_bytes()
        report = sync(self.fx.root, self.source)
        self.assertEqual((report["missing_children"], report["pages_written"]), (1, 1))
        self.assertEqual(load(self.path)["blocks"][BID]["paragraph"]["rich_text"][0]["plain_text"], "synthetic desktop deployment")
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(sync(self.fx.root, self.source)["pages_written"], 0)
        self.assertEqual(h.capture(self.fx), 0)
        self.assertFalse(h.invariants(self.fx)[0])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_eviction_and_crdt_only_body_keep_what_was_captured(self):
        sync(self.fx.root, self.source)
        before = self.path.read_bytes()
        self.con.execute("UPDATE block SET properties=NULL,crdt_data=? WHERE id=?", (b"unsupported", BID))
        self.con.commit()
        report = sync(self.fx.root, self.source)
        self.assertEqual((report["crdt_only_blocks"], report["unsupported_pages"]), (1, 1))
        self.assertEqual(self.path.read_bytes(), before)
        self.con.execute("DELETE FROM block WHERE id=?", (BID,))        # the cache dropped the row: not a deletion
        self.con.commit()
        self.assertEqual(sync(self.fx.root, self.source)["pages_written"], 0)
        self.assertIn(BID, load(self.path)["blocks"])
        self.assertEqual(load(self.path)["order"], [[BID, 0, None]])
        self.con.execute("UPDATE block SET properties=? WHERE id=?", ('{"title": [["x"]], "n": NaN}', PID))
        self.con.commit()
        self.assertRaises(FetchError, sync, self.fx.root, self.source)     # the archive cannot hold a NaN
