"""discord on rawlayer/core/search.py: incremental == rebuild through edits and a renamed channel and user, --thread
and --in by id through driver.main, and collect through the registry's old-shape view."""
import json
import sqlite3
import unittest
from contextlib import closing
from rawlayer import collect, registry
from rawlayer.core import search as s
from rawlayer.search import index
from discord.search import APP
from .fixtures import Fixture, CID, MID, UID, message
from tests.core import appfix as h

THREAD, REPLY = "1300000000000000001", "1300000000000000002"


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)

    def snapshot(self):
        with closing(sqlite3.connect(s.index_path(self.fx.data_root, APP))) as con:
            return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                    for t in ("msgs", "ch_src", "guild_src", "users", "channels", "counts")}

    def query(self, *args):
        rc, out, err = h.run_rawsearch(["discord", "--config", self.fx.config_path, "--json", "--fields", "all", *args])
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_incremental_equals_rebuild_edits_and_renames(self):
        for text in ("edited deployment", "synthetic deployment"):
            self.fx.write({CID: [[message(text=text)]]})
            self.assertEqual(h.capture(self.fx), 0)
            s.update(self.fx.data_root, APP)
        man = json.loads((self.fx.root / "manifest.json").read_text())
        man["channels"][CID]["name"] = "renamed"
        self.fx.save("manifest.json", man)
        self.fx.save("users.json", {UID: {"id": UID, "name": "Renamed user"}})
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        incremental = self.snapshot()
        s.update(self.fx.data_root, APP, rebuild=True)
        self.assertEqual(incremental, self.snapshot())

    def test_thread_and_place_by_id(self):
        """--thread follows a reply to its root; --in and --guild take an exact id as well as a name."""
        self.fx.write({CID: [[message(), message(THREAD, "unrelated"),
                              message(REPLY, "the reply", reference={"messageId": MID})]]})
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        env = self.query("--thread", REPLY)
        self.assertEqual((env["mode"], env["root_id"], [r["msg_id"] for r in env["rows"]]), ("thread", MID, [MID, REPLY]))
        for args in (("--in", CID), ("--in", "channel" + CID), ("--guild", "300"), ("--guild", "Gui")):
            with self.subTest(args=args):
                self.assertEqual(self.query("deployment", *args)["total"], 1)
        self.assertEqual(self.query("deployment", "--in", "nosuch")["total"], 0)

    def test_collect_reads_the_old_shape(self):
        """collect's path (rawlayer/commands/collect.py) on the registry's view of APP: open, stamp check, export."""
        drv = registry.search_modules()["discord"].DRIVER
        con, _meta, fresh = index.open_search(self.fx.data_root, drv.spec)
        self.addCleanup(con.close)
        self.assertEqual(drv.changed_containers(con, 0), [CID])
        rep = collect.export("discord", "chat", drv, con, self.fx.base / "vault", dry_run=True)
        self.assertEqual((rep["files"], rep["written"], fresh["stale"]), (1, 1, False))
