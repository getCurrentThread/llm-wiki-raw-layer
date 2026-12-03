# -*- coding: utf-8 -*-
"""index.SimpleIndex / SimpleApplier on a toy index built from the three-round toy ledger: incremental rounds equal a
rebuild; odd records are counted."""
import sqlite3
from collections import Counter

from rawlayer.capture import fsio
from rawlayer.search import fts, index
from tests.core import toyfix as T
from tests.core.test_search_driver import ToyRounds

ORIGIN = "toy_a"
SCHEMA = """
CREATE TABLE msgs(id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, rev INTEGER NOT NULL, held INTEGER NOT NULL,
  message TEXT NOT NULL, ng TEXT NOT NULL);
CREATE TABLE tally(n INTEGER NOT NULL);
"""


class Applier(index.SimpleApplier):
    origin = ORIGIN

    def record(self, rec, seq):
        if (head := self.header(rec)) is None:
            return
        key, _kind, op, rev = head
        cur = self.con.execute("SELECT rev FROM msgs WHERE key=?", (key,)).fetchone()
        if cur and rev <= cur[0]:
            return
        self.dirty = True
        v = (rec.get("native") or {}).get("v")
        v = v if op == "put" and isinstance(v, str) else ""
        self.con.execute("INSERT OR REPLACE INTO msgs(key, rev, held, message, ng) VALUES(?,?,?,?,?)",
                         (key, rev, op == "put", v, fts.ng_text(v)))

    def finish(self):
        self.con.execute("DELETE FROM tally")
        self.con.execute("INSERT INTO tally SELECT count(*) FROM msgs WHERE held=1")


class Index(index.SimpleIndex):
    name = "toysimple"
    schema_version = extractor_version = "toysimple-1"
    schema, table, applier_class, deleted = SCHEMA, "msgs", Applier, "0"


def dump(data_root):
    con = sqlite3.connect(fsio.ro_uri(index.index_path(data_root, Index()), immutable=False), uri=True)
    try:
        return [sorted(map(repr, con.execute(f"SELECT * FROM {t}"))) for t in ("msgs", "tally")]
    finally:
        con.close()


class TestSimpleIndex(T.ToyCase):
    APPS = (T.TOY,)
    STANDARD = False

    def test_incremental_rounds_and_rebuild_leave_the_same_rows(self):
        sc = ToyRounds()
        self.addCleanup(T.force_rmtree, sc.fx.base)
        for _ in range(3):
            self.assertEqual(sc.next_round(), 0)
            index.update(sc.fx.data_root, Index())
        incremental = dump(sc.fx.data_root)
        self.assertEqual(len(incremental[0]), 5)
        self.assertEqual(index.update(sc.fx.data_root, Index(), rebuild=True)["action"], "rebuilt")
        self.assertEqual(dump(sc.fx.data_root), incremental)

    def test_valid_and_odd_records(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript(index.META_DDL)
        Index().create_tables(con)
        app = Applier(con, False)

        def rec(**kv):
            return {"origin": ORIGIN, "op": "put", "rev": 1, "key": "k:1", "kind": "item", "native": {"v": "x"}, **kv}
        self.assertEqual(app.header(rec()), ("k:1", "item", "put", 1))
        self.assertEqual(app.header(rec(rev=2 ** 63 - 1, op="purged", key=None, kind=None)),
                         (None, None, "purged", 2 ** 63 - 1))
        self.assertEqual(app.counts, Counter())
        odd = [None, [], {}, rec(origin="other"), rec(op="bump"), rec(op=None), rec(rev=0), rec(rev=-3), rec(rev=True),
               rec(rev=1.0), rec(rev="1"), rec(rev=2 ** 63)]
        self.assertEqual([app.header(r) for r in odd], [None] * len(odd))
        self.assertEqual(app.counts, Counter(bad_record=len(odd)))
