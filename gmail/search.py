# -*- coding: utf-8 -*-
"""gmail's search on rawlayer/core/search.py (APP below): one row per mail key gm:msg:<id> of the Gmail archive, the
latest rev winning; its text is the subject, sender, recipients (to, cc), body and attachment names, one per line, and
tng the subject's n-grams (the FTS table's title column, ranked higher). A mail's labels (gm:lbls) and the label names
(gm:label) are folded apart (states, labels); membership and each mail's deleted flag (not a put, removed, or labelled
SPAM or TRASH) are derived from them in both build modes. --context reads a mail's thread; collect's containers are
mails."""
import json
import re

from rawlayer.capture.canon import pk_text
from rawlayer.capture.model import OPS
from rawlayer.core import search as s
from rawlayer.search import fts as tx

from .origins import MAX_MS, gm_id

ORIGIN = "gm_archive"
KEY = re.compile(r"gm:(msg|lbls|label):([^:]+)")
TABLES = {"msg": ("msgs", "msg_id"), "lbls": ("states", "msg_id"), "label": ("labels", "label_id")}
SCHEMA = """
CREATE TABLE msgs(id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, msg_id TEXT NOT NULL UNIQUE,
 thread_id TEXT NOT NULL, rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL,
 ts INTEGER NOT NULL, ts_ms INTEGER NOT NULL, sender TEXT NOT NULL, subject TEXT NOT NULL,
 recipients TEXT NOT NULL, body_text TEXT NOT NULL, attachments TEXT NOT NULL,
 deleted INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL, ng TEXT NOT NULL, tng TEXT NOT NULL DEFAULT '');
CREATE INDEX msgs_time ON msgs(ts_ms,msg_id);
CREATE INDEX msgs_thread ON msgs(thread_id,ts_ms);
CREATE TABLE states(msg_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, removed INTEGER NOT NULL, labels TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE labels(label_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, name TEXT NOT NULL, removed INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE membership(msg_id TEXT NOT NULL,label_id TEXT NOT NULL,
 PRIMARY KEY(msg_id,label_id)) WITHOUT ROWID;
"""
UPSERT = """INSERT INTO msgs(key,msg_id,thread_id,rev,seq,held,ts,ts_ms,sender,subject,
 recipients,body_text,attachments,message,ng,tng) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
 ON CONFLICT(msg_id) DO UPDATE SET rev=excluded.rev,seq=excluded.seq,held=excluded.held,
 thread_id=excluded.thread_id,ts=excluded.ts,ts_ms=excluded.ts_ms,sender=excluded.sender,
 subject=excluded.subject,recipients=excluded.recipients,body_text=excluded.body_text,
 attachments=excluded.attachments,message=excluded.message,ng=excluded.ng,tng=excluded.tng"""
DELETED = """UPDATE msgs SET deleted=CASE WHEN held=0 OR
  coalesce((SELECT removed OR held=0 FROM states s WHERE s.msg_id=msgs.msg_id),0) OR
  EXISTS(SELECT 1 FROM membership m WHERE m.msg_id=msgs.msg_id AND label_id IN ('SPAM','TRASH'))
  THEN 1 ELSE 0 END"""
# where a reply's quoted history or the signature starts: the rest of the body is not this mail's own text
QUOTED = re.compile(r"(-- |On .{1,300} wrote:|.{1,300}님이 작성:|-{2,} ?(Original Message|원본 메시지) ?-{2,})\s*", re.I)


def _s(v):
    return s.clean(v) if isinstance(v, str) else ""


def fold(con, rec, seq, st):
    """One ledger record into msgs, states or labels."""
    c = st["counts"]
    if not isinstance(rec, dict) or rec.get("origin") != ORIGIN or rec.get("op") not in OPS \
            or not s.is_int(rec.get("rev")) or not 0 < rec["rev"] < 2 ** 63:
        c["bad_record"] += 1
        return
    key, kind, op, rev = rec.get("key"), rec.get("kind"), rec["op"], rec["rev"]
    m = KEY.fullmatch(key) if isinstance(key, str) else None
    if not m or kind != m[1] or (gm_id(m[2]) if kind != "label" else pk_text(m[2])) is None:
        c["bad_key"] += 1
        return
    native = rec.get("native")
    if op == "put" and not isinstance(native, dict):
        c["bad_native"] += 1
        return
    n, ident, (table, col) = native if isinstance(native, dict) else {}, m[2], TABLES[kind]
    old = con.execute(f"SELECT rev FROM {table} WHERE {col}=?", (ident,)).fetchone()
    if old and rev <= old[0]:
        c["stale_rev"] += 1
        return
    if op != "put":
        con.execute(f"UPDATE {table} SET rev=?,seq=?,held=0 WHERE {col}=?", (rev, seq, ident))
        if kind == "msg" and op == "purged":
            con.execute("UPDATE msgs SET subject='',sender='',recipients='',body_text='',attachments='',message='',"
                        "ng='',tng='' WHERE msg_id=?", (ident,))
    elif kind == "msg":
        ts = n.get("internal_date_ms")
        if type(ts) is not int or not 0 <= ts <= MAX_MS or gm_id(n.get("thread_id")) is None:
            c["bad_native"] += 1
            return
        subject, sender, body = (_s(n.get(k)) for k in ("subject", "from", "body_text"))
        recipients = "\n".join(_s(n.get(k)) for k in ("to", "cc"))
        files = n.get("attachments", [])
        attachments = "\n".join(_s(v.get("filename")) for v in files if isinstance(v, dict)) \
            if isinstance(files, list) else ""
        text = "\n".join((subject, sender, recipients, body, attachments))
        ng = tx.ng_text(text)
        con.execute(UPSERT, (key, ident, n["thread_id"], rev, seq, 1, ts // 1000, ts, sender, subject, recipients, body,
                             attachments, text, ng, tx.title_ng(subject, ng)))
    elif kind == "lbls":
        labels = n.get("label_ids")
        if not isinstance(labels, list) or not all(isinstance(v, str) and pk_text(v) for v in labels):
            c["bad_native"] += 1
            return
        con.execute("INSERT OR REPLACE INTO states VALUES(?,?,?,?,?,?)",
                    (ident, rev, seq, 1, int(bool(n.get("_removedAt"))), json.dumps(sorted(set(labels)))))
    else:
        con.execute("INSERT OR REPLACE INTO labels VALUES(?,?,?,?,?,?)",
                    (ident, rev, seq, 1, _s(n.get("name")), int(bool(n.get("_removedAt")))))
    st["dirty"] = True


def finish(con):
    con.execute("DELETE FROM membership")
    for ident, labels in con.execute("SELECT msg_id,labels FROM states WHERE held=1"):
        con.executemany("INSERT INTO membership VALUES(?,?)", [(ident, v) for v in json.loads(labels)])
    con.execute(DELETED)


def derive(con, st):
    if st["dirty"]:
        finish(con)
        st["dirty"] = False


def hit(r, tz, marks, width):
    return {k: r[k] for k in ("id", "key", "msg_id", "thread_id", "ts", "ts_ms", "sender", "subject", "recipients",
                              "attachments")} \
        | {"deleted": bool(r["deleted"]), "text": r["message"], "snippet": tx.highlight(r["message"], marks, width),
           "date": s.fmt_ts(r["ts"], tz), "cursor": f"{r['ts_ms']}.{r['msg_id']}"}


def filters(a, where, params):
    if a.sender:
        sql, ps = s.like("t.sender", a.sender)
        where.append(sql)
        params += ps
    if a.thread:
        where.append("t.thread_id=?")
        params.append(a.thread)
    for value in a.places:
        sql, ps = s.like("l.name", value)
        where.append("EXISTS(SELECT 1 FROM membership m LEFT JOIN labels l ON l.label_id=m.label_id "
                     f"WHERE m.msg_id=t.msg_id AND (m.label_id=? OR {sql}))")
        params += [value] + ps
    return bool(a.places or a.thread)


def check(a):
    if a.thread and gm_id(a.thread) is None:
        raise s.usage("--thread needs a Gmail hex id")


def label_counts(con, a, sql, params, tz):
    """--mode places: per label, the matching mails that carry it (a label named '' keeps that name); the total
    counts the mails, each once."""
    total = con.execute(f"SELECT count(*) {sql}", params).fetchone()[0]
    sql = sql.replace(" WHERE ", " JOIN membership m ON m.msg_id=t.msg_id WHERE ", 1)
    rows = []
    for r in con.execute(f"SELECT m.label_id AS gid,count(*) AS n,min(t.ts) AS f,max(t.ts) AS l {sql} GROUP BY gid "
                         "ORDER BY n DESC,gid LIMIT ?", params + [a.limit]).fetchall():
        found = con.execute("SELECT name FROM labels WHERE label_id=?", (r["gid"],)).fetchone()
        rows.append({"id": r["gid"], "label": r["gid"] if found is None or found[0] is None else found[0], "n": r["n"],
                     **s.day_span(r["f"], r["l"], tz)})
    return {"mode": "places", "total": total, "rows": rows}


def mail_paragraphs(body):
    """A mail body's own paragraphs: no quoted (>) lines, nothing from a reply header or the signature on."""
    kept = []
    for line in body.splitlines():
        if QUOTED.fullmatch(line):
            break
        if not line.lstrip().startswith(">"):
            kept.append(line)
    return [p.strip() for p in re.split(r"\n\s*\n", "\n".join(kept)) if p.strip()]


def chunk_units(con, container):
    """(subject / sender, [(key, ts, text, brk)]) of one mail for collect: its own paragraphs, then its attachment
    names (the subject when it has neither); nothing for a deleted mail."""
    r = con.execute("SELECT key, ts, subject, sender, body_text, attachments FROM msgs WHERE msg_id=? AND deleted=0",
                    (container,)).fetchone()
    if r is None:
        return "", []
    units = [(r["key"], r["ts"], p, False) for p in mail_paragraphs(r["body_text"])]
    if r["attachments"]:
        units.append((r["key"], r["ts"], "attachments: " + ", ".join(r["attachments"].splitlines()), False))
    return f"{r['subject']} / {r['sender']}", units or [(r["key"], r["ts"], r["subject"], False)]


APP = {
    "name": "gmail", "origin": ORIGIN, "schema": SCHEMA, "table": "msgs", "title": True,
    "schema_version": "gmail-2", "extractor_version": "gmail-2",
    "state": lambda: {"dirty": False}, "fold": fold, "derive": derive, "finish": finish,
    "doc": "Ledger-only Gmail FTS5 with TEXT Gmail IDs and independent label state.",
    "sort_cols": ("ts_ms", "msg_id"),
    "cursor": lambda v, flag: s.cursor_parts(v, flag, "ts_ms.hex_id", 2, 1, lambda rest: gm_id(rest[0]) is not None),
    "context_col": "thread_id", "container": "msg_id",
    "fields": ("date", "subject", "sender", "recipients", "attachments", "text", "thread_id", "deleted"),
    "shared": ("subject", "thread_id"), "place": "subject", "cut": ("text", "recipients"),
    "groups": {"senders": {"col": "t.sender", "key": "id"}, "places": {"aggregate": label_counts}},
    "arguments": [("--thread", {"metavar": "ID", "help": "only the mails of this thread (a hit's thread_id)"})],
    "check": check, "filters": filters,
    "summary": lambda a, flt: {**s.summary(a, flt), "label": a.places, "thread": a.thread},
    "hit": hit, "browse_hint": "give a query or --in/--sender/--thread/--since/--until", "chunk_units": chunk_units,
}
