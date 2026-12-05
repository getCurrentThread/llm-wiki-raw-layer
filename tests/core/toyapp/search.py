# -*- coding: utf-8 -*-
"""Toy raw search: the index <data_root>\\index\\toy.sqlite over the toy app's records. One row per key: the
latest record decides (a put holds the row, its text native.v when that is a string and its ts_ms when that is an
int SQLite holds; absent / purged release it, purged also drops the text). facet: rows held per origin. Odd records
are counted, never raised. APP searches it on rawlayer/core/search.py (a released row counts as deleted)."""
from rawlayer.core import search as s
from rawlayer.search import fts

ORIGINS = ("toy_a", "toy_b", "toy_m")
OPS = ("put", "absent", "purged")

SCHEMA = """
CREATE TABLE item(id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, origin TEXT NOT NULL, rev INTEGER NOT NULL,
  seq INTEGER NOT NULL, held INTEGER NOT NULL, ts_ms INTEGER NOT NULL, ts INTEGER NOT NULL, message TEXT NOT NULL,
  ng TEXT NOT NULL);
CREATE TABLE facet(origin TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;
"""


def fold(con, rec, seq, st):
    if not isinstance(rec, dict) or rec.get("origin") not in ORIGINS or rec.get("op") not in OPS \
            or not isinstance(rec.get("key"), str) or not isinstance(rec.get("rev"), int):
        st["counts"]["bad_record"] += 1
        return
    origin, op, key, rev = rec["origin"], rec["op"], rec["key"], rec["rev"]
    if op == "put":
        native = rec.get("native")
        v = native.get("v") if isinstance(native, dict) else None
        if not isinstance(v, str):
            st["counts"]["bad_value"] += 1
            v = ""
        ts_ms = rec.get("ts_ms")
        ts_ms = ts_ms if s.is_int(ts_ms) and -2 ** 63 <= ts_ms < 2 ** 63 else 0
        con.execute(
            "INSERT INTO item(key, origin, rev, seq, held, ts_ms, ts, message, ng) VALUES(?,?,?,?,1,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET origin=excluded.origin, rev=excluded.rev, seq=excluded.seq, held=1, "
            "ts_ms=excluded.ts_ms, ts=excluded.ts, message=excluded.message, ng=excluded.ng",
            (key, origin, rev, seq, ts_ms, ts_ms // 1000, v, fts.ng_text(v)))
    elif op == "absent":
        con.execute("UPDATE item SET rev=?, seq=?, held=0 WHERE key=?", (rev, seq, key))
    else:
        con.execute("UPDATE item SET rev=?, seq=?, held=0, message='', ng='' WHERE key=?", (rev, seq, key))
    st["touched"].add(origin)


def facet(con, origin):
    n = con.execute("SELECT count(*) FROM item WHERE origin=? AND held=1", (origin,)).fetchone()[0]
    con.execute("INSERT OR REPLACE INTO facet(origin, n) VALUES(?, ?)", (origin, n))


def derive(con, st):
    for origin in sorted(st["touched"]):
        facet(con, origin)
    st["touched"].clear()


def finish(con):
    for origin in ORIGINS:
        facet(con, origin)


def hit(r, tz, marks, width):
    return {"id": r["id"], "key": r["key"], "origin": r["origin"], "date": s.fmt_ts(r["ts"], tz), "ts_ms": r["ts_ms"],
            "deleted": not r["held"], "cursor": f"{r['ts']}.{r['ts_ms']}.{r['id']}",
            "snippet": fts.highlight(r["message"], marks, width) if r["message"] else "(no text)", "text": r["message"]}


APP = {
    "name": "toy", "origins": ORIGINS, "schema": SCHEMA, "table": "item", "schema_version": "toy-1",
    "extractor_version": "toy-1", "state": lambda: {"touched": set()}, "fold": fold, "derive": derive,
    "finish": finish, "deleted_count": "coalesce(sum(held = 0), 0)", "doc": "Toy search.", "deleted_sql": "t.held = 1",
    "sort_cols": ("ts", "ts_ms", "id"), "cursor": lambda v, flag: s.cursor_parts(v, flag, "<ts>.<ts_ms>.<row>", 3, 3),
    "context_col": "origin", "fields": ("date", "origin", "text", "deleted"),
    "groups": {"origins": {"col": "t.origin", "key": "origin"}}, "filters": lambda a, where, params: False,
    "summary": s.summary, "hit": hit, "browse_hint": "give a query, --sender or --since/--until",
}
