"""Discord index: incremental == rebuild through edits and a renamed channel and user."""
import json
import sqlite3
import unittest
from contextlib import closing
from rawlayer.search import index
from discord.search import SPEC
from .fixtures import Fixture, CID, UID, message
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
                    for t in ("msgs", "ch_src", "guild_src", "users", "channels", "counts")}

    def test_incremental_equals_rebuild_edits_and_renames(self):
        for text in ("edited deployment", "synthetic deployment"):
            self.fx.write({CID: [[message(text=text)]]})
            self.assertEqual(h.capture(self.fx), 0)
            index.update(self.fx.data_root, SPEC)
        man = json.loads((self.fx.root / "manifest.json").read_text())
        man["channels"][CID]["name"] = "renamed"
        self.fx.save("manifest.json", man)
        self.fx.save("users.json", {UID: {"id": UID, "name": "Renamed user"}})
        self.assertEqual(h.capture(self.fx), 0)
        index.update(self.fx.data_root, SPEC)
        incremental = self.snapshot()
        index.update(self.fx.data_root, SPEC, rebuild=True)
        self.assertEqual(incremental, self.snapshot())
