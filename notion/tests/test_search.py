"""notion on rawlayer/core/search.py: incremental == rebuild through edits, reordering, trash and restore, and a renamed
user; the title column of the FTS table, --context in page order and --page-text through driver.main; collect through
the registry's old-shape view."""
import json
import sqlite3
import unittest
from contextlib import closing
from rawlayer import collect, registry
from rawlayer.core import search as s
from rawlayer.search import index
from notion.search import APP
from .fixtures import Fixture, BID, PID, UID, OTHER, page, block
from tests.core import appfix as h


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)

    def snapshot(self):
        with closing(sqlite3.connect(s.index_path(self.fx.data_root, APP))) as con:
            return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                    for t in ("nrows", "page_src", "page_order", "ds_src", "users", "pages", "counts")}

    def query(self, *args):
        rc, out, err = h.run_rawsearch(["notion", "--config", self.fx.config_path, "--json", "--fields", "all", *args])
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_incremental_equals_rebuild_rounds_order_trash_restore_rename(self):
        edited = {BID: block(text="edited deployment"), OTHER: block(OTHER, "inserted")}
        h.rounds(self.fx, [page(), page(blocks=edited), page(blocks=edited, order=[[OTHER, 0, None], [BID, 1, OTHER]])])
        s.update(self.fx.data_root, APP)
        for trash in (True, False):
            value = page(blocks=edited, order=[[OTHER, 0, None], [BID, 1, OTHER]])
            value["page"]["in_trash"] = trash
            self.fx.write(value)
            self.fx.save("users.json", {UID: {"id": UID, "name": "Renamed"}})
            self.assertEqual(h.capture(self.fx), 0)
            s.update(self.fx.data_root, APP)
            incremental = self.snapshot()
            s.update(self.fx.data_root, APP, rebuild=True)
            self.assertEqual(incremental, self.snapshot())

    def test_title_context_and_page_text(self):
        """The title column ranks a page and its triggers keep it; --context walks the page order; --page-text reads
        the page in order."""
        with closing(sqlite3.connect(s.index_path(self.fx.data_root, APP))) as con:
            self.assertEqual(con.execute("SELECT v FROM nrows_fts_config WHERE k='rank'").fetchone(),
                             ("bm25(1.0, 3.0)",))
            self.assertEqual(sorted(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")),
                             ["nrows_ad", "nrows_ai", "nrows_au"])
        self.fx.write(page(title="Synthetic page", blocks={BID: block(), OTHER: block(OTHER, "second block")},
                           order=[[BID, 0, None], [OTHER, 0, None]]))
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        self.assertEqual(self.query("Synthetic", "--limit", "1")["rows"][0]["kind"], "page")
        env = self.query("second", "--context", "1")
        self.assertEqual([(c["native_id"], c["hit"]) for c in env["rows"][0]["context"]], [(BID, False), (OTHER, True)])
        env = self.query("--page-text", PID)
        self.assertEqual((env["mode"], env["breadcrumb"], [r["kind"] for r in env["rows"]]),
                         ("page-text", ["Synthetic page"], ["page", "block", "block"]))
        self.assertEqual(self.query("deployment", "--in", PID)["total"], 1)

    def test_collect_reads_the_old_shape(self):
        """collect's path (rawlayer/commands/collect.py) on the registry's view of APP: open, stamp check, export."""
        drv = registry.search_modules()["notion"].DRIVER
        con, _meta, fresh = index.open_search(self.fx.data_root, drv.spec)
        self.addCleanup(con.close)
        self.assertEqual(drv.changed_containers(con, 0), [PID])
        rep = collect.export("notion", "page", drv, con, self.fx.base / "vault", dry_run=True)
        self.assertEqual((rep["files"], rep["written"], fresh["stale"]), (1, 1, False))
