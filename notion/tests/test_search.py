"""Notion index: incremental == rebuild through edits, reordering, trash and restore, and a renamed user."""
import sqlite3
import unittest
from contextlib import closing
from rawlayer.search import index
from notion.search import SPEC
from .fixtures import Fixture, BID, UID, OTHER, page, block
from tests.core import appfix as h


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.assertEqual(h.capture(self.fx), 0)
        index.update(self.fx.data_root, SPEC)

    def snapshot(self):
        with closing(sqlite3.connect(index.index_path(self.fx.data_root, SPEC))) as con:
            return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                    for t in ("nrows", "page_src", "page_order", "ds_src", "users", "pages", "counts")}

    def test_incremental_equals_rebuild_rounds_order_trash_restore_rename(self):
        edited = {BID: block(text="edited deployment"), OTHER: block(OTHER, "inserted")}
        h.rounds(self.fx, [page(), page(blocks=edited), page(blocks=edited, order=[[OTHER, 0, None], [BID, 1, OTHER]])])
        index.update(self.fx.data_root, SPEC)
        for trash in (True, False):
            value = page(blocks=edited, order=[[OTHER, 0, None], [BID, 1, OTHER]])
            value["page"]["in_trash"] = trash
            self.fx.write(value)
            self.fx.save("users.json", {UID: {"id": UID, "name": "Renamed"}})
            self.assertEqual(h.capture(self.fx), 0)
            index.update(self.fx.data_root, SPEC)
            incremental = self.snapshot()
            index.update(self.fx.data_root, SPEC, rebuild=True)
            self.assertEqual(incremental, self.snapshot())
