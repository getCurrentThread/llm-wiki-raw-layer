# -*- coding: utf-8 -*-
"""notion's search on rawlayer/core/search.py (APP below): one row per page, block and comment key of the Notion
archive, the latest rev winning; a page's row holds its title and properties, and tng the title's n-grams (the FTS
table's title column, ranked higher). A put without text keeps the text before it when the record says the block was
removed; a record that is not a put marks the row deleted (a purge also drops its text). A page record also gives its
title, parent and block order (page_src, page_order). Per page, in both build modes, one SQL expression derives the
rows' sender, page title, place (ord, depth) and deletion (the row's own, its page's, or a block without a place in
its page's order); pages: per page its count and senders of the rows not deleted."""
import re

from rawlayer.capture.canon import iso_ms
from rawlayer.capture.model import OPS
from rawlayer.core import search as s
from rawlayer.search import fts as tx

from .origins import nt_id

ORIGIN = "nt_archive"
KINDS = ("page", "block", "comment", "user", "ds")
SOURCES = {"page": ("page_src", "page_id"), "user": ("users", "user_id"), "ds": ("ds_src", "ds_id")}
SCHEMA = """
CREATE TABLE nrows(
 id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, native_id TEXT NOT NULL,
 page_id TEXT NOT NULL, rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL,
 ts INTEGER NOT NULL, ts_ms INTEGER NOT NULL, user_id TEXT NOT NULL,
 sender TEXT NOT NULL DEFAULT '', page_title TEXT NOT NULL DEFAULT '',
 own_deleted INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0,
 ord INTEGER, depth INTEGER, message TEXT NOT NULL, ng TEXT NOT NULL, tng TEXT NOT NULL DEFAULT '',
 btype TEXT NOT NULL DEFAULT '');
CREATE INDEX nrows_page ON nrows(page_id,ord);
CREATE INDEX nrows_time ON nrows(ts_ms,key);
CREATE TABLE page_src(page_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, title TEXT NOT NULL, parent_id TEXT NOT NULL, deleted INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE page_order(page_id TEXT NOT NULL, block_id TEXT NOT NULL, ord INTEGER NOT NULL,
 depth INTEGER NOT NULL, parent_id TEXT, PRIMARY KEY(page_id,block_id)) WITHOUT ROWID;
CREATE TABLE users(user_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, name TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE ds_src(ds_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, title TEXT NOT NULL, parent_id TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE pages(page_id TEXT PRIMARY KEY, title TEXT NOT NULL, parent_id TEXT NOT NULL,
 deleted INTEGER NOT NULL, n INTEGER NOT NULL, senders INTEGER NOT NULL) WITHOUT ROWID;
"""
UPSERT = """INSERT INTO nrows(key,kind,native_id,page_id,rev,seq,held,ts,ts_ms,user_id,
 own_deleted,message,ng,tng,btype) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
 rev=excluded.rev,seq=excluded.seq,held=excluded.held,ts=excluded.ts,ts_ms=excluded.ts_ms,
 user_id=excluded.user_id,own_deleted=excluded.own_deleted,message=excluded.message,ng=excluded.ng,
 tng=excluded.tng,btype=excluded.btype"""
LABELS = """sender=coalesce((SELECT name FROM users WHERE user_id=nrows.user_id),''),
 page_title=coalesce((SELECT title FROM page_src WHERE page_id=nrows.page_id),''),
 ord=CASE WHEN kind='page' THEN -1 ELSE (SELECT ord FROM page_order o
 WHERE o.page_id=nrows.page_id AND o.block_id=nrows.native_id) END,
 depth=CASE WHEN kind='page' THEN 0 ELSE (SELECT depth FROM page_order o
 WHERE o.page_id=nrows.page_id AND o.block_id=nrows.native_id) END,
 deleted=(own_deleted OR coalesce((SELECT deleted FROM page_src p WHERE p.page_id=nrows.page_id),0)
 OR (kind='block' AND NOT EXISTS(SELECT 1 FROM page_order o
 WHERE o.page_id=nrows.page_id AND o.block_id=nrows.native_id)))"""
PAGES = """INSERT OR REPLACE INTO pages SELECT page_id,title,parent_id,deleted,
 (SELECT count(*) FROM nrows n WHERE n.page_id=p.page_id AND n.deleted=0),
 (SELECT count(DISTINCT user_id) FROM nrows n WHERE n.page_id=p.page_id AND n.deleted=0)
 FROM page_src p WHERE page_id=?"""
READING = "CASE kind WHEN 'page' THEN 0 WHEN 'block' THEN 1 ELSE 2 END,ord,key"     # a page's reading order


def _s(v):
    return s.clean(v) if isinstance(v, str) else ""


def rich_text(value):
    """The plain text of a rich text array (an equation: its expression)."""
    if not isinstance(value, list):
        return ""
    out = []
    for v in value:
        if not isinstance(v, dict):
            continue
        text = v.get("text")
        plain = v.get("plain_text")
        if not isinstance(plain, str) and isinstance(text, dict):
            plain = text.get("content")
        if not isinstance(plain, str) and v.get("type") == "equation":
            eq = v.get("equation")
            plain = eq.get("expression") if isinstance(eq, dict) else ""
        out.append(_s(plain))
    return "".join(out)


def page_title(native):
    props = native.get("properties")
    for value in props.values() if isinstance(props, dict) else ():
        if isinstance(value, dict) and value.get("type") == "title":
            return rich_text(value.get("title"))
    return rich_text(native.get("title"))


def prop_text(value):
    """A page property as text ('' for a formula or rollup, which Notion computes)."""
    if not isinstance(value, dict):
        return ""
    typ = value.get("type")
    if typ in ("formula", "rollup"):
        return ""
    v = value.get(typ) if isinstance(typ, str) else None
    if typ in ("title", "rich_text"):
        return rich_text(v)
    if typ in ("select", "status") and isinstance(v, dict):
        return _s(v.get("name"))
    if typ in ("multi_select", "people", "files", "relation") and isinstance(v, list):
        return " ".join(_s(x.get("name") or x.get("id")) for x in v if isinstance(x, dict))
    if typ == "date" and isinstance(v, dict):
        return " ".join(_s(v.get(k)) for k in ("start", "end"))
    return _s(v) if isinstance(v, str) else str(v) if isinstance(v, (int, float, bool)) else ""


def row_text(kind, native, counts):
    """A row's text: a page's title and "name: value" properties, a comment's text, a block's texts."""
    if kind == "page":
        props = native.get("properties")
        parts = [page_title(native)]
        for name, value in props.items() if isinstance(props, dict) else ():
            if isinstance(value, dict) and value.get("type") != "title":
                text = prop_text(value)
                if text:
                    parts.append(_s(name) + ": " + text)
        return "\n".join(p for p in parts if p)
    if kind == "comment":
        return rich_text(native.get("rich_text"))
    typ = native.get("type")
    value = native.get(typ) if isinstance(typ, str) else None
    if not isinstance(value, dict):
        counts["body_other"] += 1
        return ""
    parts = [rich_text(value.get("rich_text")), rich_text(value.get("caption"))]
    if typ == "table_row" and isinstance(value.get("cells"), list):
        parts.append(" | ".join(rich_text(v) for v in value["cells"]))
    for field in ("title", "name", "expression", "url"):
        if isinstance(value.get(field), str):
            parts.append(_s(value[field]))
    return "\n".join(p for p in parts if p)


def parent_id(native):
    parent = native.get("parent")
    if not isinstance(parent, dict):
        return ""
    typ = parent.get("type")
    return nt_id(parent.get(typ)) or "" if isinstance(typ, str) else ""


def fold(con, rec, seq, st):
    """One ledger record into page_src and page_order, users or ds_src, and nrows (a page, block or comment)."""
    c = st["counts"]
    if not isinstance(rec, dict) or rec.get("origin") != ORIGIN or rec.get("op") not in OPS \
            or not s.is_int(rec.get("rev")) or not 0 < rec["rev"] < 2 ** 63:
        c["bad_record"] += 1
        return
    key, kind, op, rev = rec.get("key"), rec.get("kind"), rec["op"], rec["rev"]
    parts = key.split(":") if isinstance(key, str) else []
    if len(parts) not in (3, 4) or parts[0] != "nt" or parts[1] != kind or kind not in KINDS \
            or len(parts) != (4 if kind in ("block", "comment") else 3) or any(nt_id(v) != v for v in parts[2:]):
        c["bad_key"] += 1
        return
    native = rec.get("native")
    if op == "put" and not isinstance(native, dict):
        c["bad_native"] += 1
        return
    n, ident = native if isinstance(native, dict) else {}, parts[-1]
    if kind in SOURCES:
        table, column = SOURCES[kind]
        cur = con.execute(f"SELECT rev FROM {table} WHERE {column}=?", (ident,)).fetchone()
        if cur and rev <= cur[0]:
            c["stale_rev"] += 1
            return
        if kind == "user":
            if op == "put":
                con.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?,?)", (ident, rev, seq, 1, _s(n.get("name"))))
            else:
                con.execute("UPDATE users SET rev=?,seq=?,held=0,name=CASE WHEN ?='purged' THEN '' ELSE name END "
                            "WHERE user_id=?", (rev, seq, op, ident))
            if not st["full"]:
                st["touched"].update(r[0] for r in con.execute("SELECT DISTINCT page_id FROM nrows WHERE user_id=?",
                                                               (ident,)))
            return
        if kind == "ds":
            if op == "put":
                con.execute("INSERT OR REPLACE INTO ds_src VALUES(?,?,?,?,?,?)",
                            (ident, rev, seq, 1, page_title(n), parent_id(n)))
            else:
                con.execute("UPDATE ds_src SET rev=?,seq=?,held=0,title=CASE WHEN ?='purged' THEN '' ELSE title END "
                            "WHERE ds_id=?", (rev, seq, op, ident))
            return
        fold_page(con, rec, seq, op, rev, ident, n, c)      # and then the page's own row, below
    cur = con.execute("SELECT rev,message FROM nrows WHERE key=?", (key,)).fetchone()
    if cur and rev <= cur[0]:
        c["stale_rev"] += 1
        return
    if op != "put":
        con.execute("UPDATE nrows SET rev=?,seq=?,held=0,own_deleted=1 WHERE key=?", (rev, seq, key))
        if op == "purged":
            con.execute("UPDATE nrows SET message='',ng='',tng='' WHERE key=?", (key,))
    else:
        ts_ms = iso_ms(n.get("last_edited_time") or n.get("created_time"))
        if ts_ms is None or not 0 < ts_ms < 2 ** 63:
            ts_ms = 0
            c["ts_unknown"] += 1
        user = n.get("last_edited_by") or n.get("created_by")
        uid = nt_id(user.get("id")) or "" if isinstance(user, dict) else ""
        text = row_text(kind, n, c)
        if not text and cur and n.get("_removed_at"):
            text = cur[1]
        own_deleted = int(bool(n.get("_removed_at") or n.get("in_trash") or n.get("archived")))
        ng = tx.ng_text(text)
        tng = tx.title_ng(page_title(n), ng) if kind == "page" else ""
        btype = _s(n.get("type")) if kind == "block" else ""
        con.execute(UPSERT, (key, kind, ident, parts[2], rev, seq, 1, ts_ms // 1000, ts_ms, uid, own_deleted, text, ng,
                             tng, btype))
    if not st["full"]:
        st["touched"].add(parts[2])


def fold_page(con, rec, seq, op, rev, pid, n, c):
    """A page record into page_src and its block order (derived.order: [block id, depth, parent id] in page order)."""
    if op != "put":
        con.execute("UPDATE page_src SET rev=?,seq=?,held=0,deleted=1 WHERE page_id=?", (rev, seq, pid))
        if op == "purged":
            con.execute("UPDATE page_src SET title='' WHERE page_id=?", (pid,))
            con.execute("DELETE FROM page_order WHERE page_id=?", (pid,))
        return
    con.execute("INSERT OR REPLACE INTO page_src VALUES(?,?,?,?,?,?,?)", (pid, rev, seq, 1, page_title(n), parent_id(n),
                int(bool(n.get("in_trash") or n.get("archived") or n.get("_gone_at")))))
    con.execute("DELETE FROM page_order WHERE page_id=?", (pid,))
    derived = rec.get("derived")
    order = derived.get("order") if isinstance(derived, dict) else None
    if not isinstance(order, list):
        c["bad_order"] += 1
        order = []
    for ord_, item in enumerate(order):
        if not isinstance(item, list) or len(item) != 3 or nt_id(item[0]) is None \
                or not s.is_int(item[1]) or not 0 <= item[1] < 2 ** 63:
            c["bad_order"] += 1
            continue
        con.execute("INSERT OR IGNORE INTO page_order VALUES(?,?,?,?,?)",
                    (pid, nt_id(item[0]), ord_, item[1], nt_id(item[2])))


def derive_page(con, pid):
    con.execute("UPDATE nrows SET " + LABELS + " WHERE page_id=?", (pid,))
    con.execute(PAGES, (pid,))


def finish(con):
    for pid, in con.execute("SELECT page_id FROM page_src UNION SELECT DISTINCT page_id FROM nrows").fetchall():
        derive_page(con, pid)


def derive(con, st):
    for pid in sorted(st["touched"]):
        derive_page(con, pid)
    st["touched"].clear()


def hit(r, tz, marks, width):
    return {k: r[k] for k in ("id", "key", "kind", "native_id", "page_id", "page_title", "ord", "depth", "user_id",
                              "sender", "ts", "ts_ms")} \
        | {"deleted": bool(r["deleted"]), "text": r["message"], "snippet": tx.highlight(r["message"], marks, width),
           "date": s.fmt_ts(r["ts"], tz), "cursor": f"{r['ts_ms']}.{r['key']}"}


def neighbours(con, r, n, a):
    """--context: the blocks within n places of the hit in its page's order (a page or comment hit first), or the hit
    alone when it has no place."""
    if r["ord"] is None:
        return [r]
    rows = con.execute("SELECT * FROM nrows WHERE page_id=? AND kind='block' AND ord BETWEEN ? AND ?" +
                       ("" if a.include_deleted else " AND deleted=0") + " ORDER BY ord,key",
                       (r["page_id"], r["ord"] - n, r["ord"] + n)).fetchall()
    return rows if r["kind"] == "block" else [r, *rows]


def _id_or(value):
    return nt_id(value) or value


def filters(a, where, params):
    s.like_any(where, params, "t.page_title", a.places, "t.page_id=?", _id_or)
    s.like_any(where, params, "t.sender", [a.sender] if a.sender else [], "t.user_id=?", _id_or)
    return bool(a.places)


def check(a):
    if a.page_text is not None and (a.list or nt_id(a.page_text) is None):
        raise s.usage("--page-text needs a UUID and cannot be combined with --list")


def breadcrumb(con, pid):
    """The titles from the outermost ancestor down to the page (an untitled one: its id)."""
    # UNION (not UNION ALL) terminates malformed parent cycles.
    rows = con.execute("""WITH RECURSIVE ancestors(id) AS (SELECT ? UNION
     SELECT p.parent_id FROM page_src p JOIN ancestors a ON p.page_id=a.id WHERE p.parent_id!='')
     SELECT p.page_id,p.title,p.parent_id FROM ancestors a JOIN page_src p ON p.page_id=a.id""", (pid,)).fetchall()
    nodes = {r[0]: (r[1], r[2]) for r in rows}
    labels, seen = [], set()
    while pid in nodes and pid not in seen:
        seen.add(pid)
        title, parent = nodes[pid]
        labels.append(title or pid)
        pid = parent
    return list(reversed(labels))


def list_pages(con, a, tz, flt):
    where, params = [] if a.include_deleted else ["deleted=0"], []
    s.like_any(where, params, "title", a.places, "page_id=?", _id_or)
    w = " WHERE " + " AND ".join(where) if where else ""
    rows = con.execute(f"SELECT * FROM pages{w} ORDER BY n DESC,page_id LIMIT ?", params + [a.limit]).fetchall()
    total = con.execute(f"SELECT count(*) FROM pages{w}", params).fetchone()[0]
    return {"mode": "list", "total": total, "rows": [
        {**dict(r), "label": r["title"] or r["page_id"], "breadcrumb": breadcrumb(con, r["page_id"])} for r in rows]}


def page_text(con, a, query, tz):
    """--page-text: the whole page in reading order (the page row, its blocks, then its comments)."""
    pid = nt_id(a.page_text)
    if con.execute("SELECT 1 FROM page_src WHERE page_id=?", (pid,)).fetchone() is None:
        raise s.usage("page not in Notion index")
    rows = con.execute("SELECT * FROM nrows WHERE page_id=?" + ("" if a.include_deleted else " AND deleted=0") +
                       " ORDER BY " + READING, (pid,)).fetchall()
    s.unit_note(a, query, "--page-text", ("places",))
    return {"mode": "page-text", "page_id": pid, "breadcrumb": breadcrumb(con, pid), "total": len(rows),
            "rows": [hit(r, tz, [], a.width) for r in rows]}


def chunk_units(con, container):
    """(breadcrumb, [(key, ts, text, brk)]) of one page for collect: no deleted or empty rows; a heading breaks."""
    rows = con.execute("SELECT key, ts, message, btype FROM nrows WHERE page_id=? AND deleted=0 AND message!='' "
                       "ORDER BY " + READING, (container,)).fetchall()
    return " › ".join(breadcrumb(con, container)), [
        (r["key"], r["ts"], r["message"], r["btype"].startswith("heading_")) for r in rows]


APP = {
    "name": "notion", "origin": ORIGIN, "schema": SCHEMA, "table": "nrows", "title": True,
    "schema_version": "notion-2", "extractor_version": "notion-2",
    "state": lambda: {"touched": set()}, "fold": fold, "derive": derive, "finish": finish,
    "doc": "Block-level Notion search. Derived labels/order/deletion use one SQL expression in both build modes.",
    "sort_cols": ("ts_ms", "key"),
    "cursor": lambda v, flag: s.cursor_parts(v, flag, "ts_ms.nt:key", 2, 1, lambda rest: re.fullmatch(
        r"nt:(page|block|comment):[0-9a-f:-]+", rest[0])),
    "context_col": "page_id", "neighbours": neighbours,
    "fields": ("date", "page_title", "page_id", "kind", "sender", "text", "deleted"),
    "shared": ("page_title", "page_id"), "place": "page_title",
    "groups": {"senders": {"col": "t.user_id", "key": "user_id", "table": "users", "label": "name"},
               "places": {"col": "t.page_id", "key": "page_id", "table": "pages", "label": "title"}},
    "arguments": [("--page-text", {"metavar": "PAGE_ID", "help": "the whole page with this id, in order (query and "
                                   "selection filters do not apply)"})],
    "check": check, "filters": filters, "summary": lambda a, flt: {**s.summary(a, flt), "page": a.places},
    "hit": hit, "unit": "page_text", "unit_rows": page_text, "list": list_pages,
    "hits_noun": "rows", "browse_hint": "give a query or --in/--sender/--since/--until", "chunk_units": chunk_units,
}
