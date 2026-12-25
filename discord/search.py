# -*- coding: utf-8 -*-
"""discord's search on rawlayer/core/search.py (APP below): one row per message key dc:msg:<channel_id>:<msg_id> of the
Discord archive, dated by its snowflake, the latest rev winning. A put without text keeps the text before it; edited:
timestampEdited, or a later text that differs. A record that is not a put marks the row deleted (a purge also drops
its text). channel (a thread under its parent's name), guild and sender are labelled from the channel, guild and user
records as they are now; channels: per channel record its label, guild, and the count and senders of its rows that
are not deleted."""
import json
import re

from rawlayer.core import search as s
from rawlayer.core.ledger import OPS
from rawlayer.search import fts as tx

from .origins import snowflake_ms

ORIGIN = "dc_archive"
KEY = re.compile(r"dc:(guild|ch|user):([^:]+)|dc:(msg):([^:]+):([^:]+)")
SOURCES = {"ch": ("ch_src", "channel_id"), "guild": ("guild_src", "guild_id"), "user": ("users", "user_id")}
SCHEMA = """
CREATE TABLE msgs(
 id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, msg_id TEXT NOT NULL,
 sid INTEGER NOT NULL, rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL,
 channel_id TEXT NOT NULL, guild_id TEXT NOT NULL DEFAULT '', channel TEXT NOT NULL DEFAULT '',
 guild TEXT NOT NULL DEFAULT '', user_id TEXT NOT NULL, sender TEXT NOT NULL DEFAULT '',
 ts INTEGER NOT NULL, ts_ms INTEGER NOT NULL, reference_id TEXT NOT NULL,
 deleted INTEGER NOT NULL, edited INTEGER NOT NULL, body_from TEXT NOT NULL,
 message TEXT NOT NULL, ng TEXT NOT NULL);
CREATE INDEX msgs_time ON msgs(ts_ms,sid,channel_id);
CREATE INDEX msgs_context ON msgs(channel_id,ts_ms,sid);
CREATE INDEX msgs_reference ON msgs(reference_id);
CREATE TABLE ch_src(channel_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, name TEXT NOT NULL, parent_id TEXT NOT NULL, guild_id TEXT NOT NULL,
 ch_type TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE guild_src(guild_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, name TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE users(user_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
 held INTEGER NOT NULL, name TEXT NOT NULL, nicks TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE channels(channel_id TEXT PRIMARY KEY, label TEXT NOT NULL, guild_id TEXT NOT NULL,
 guild TEXT NOT NULL, parent_id TEXT NOT NULL, n INTEGER NOT NULL, senders INTEGER NOT NULL,
 n_deleted INTEGER NOT NULL) WITHOUT ROWID;
"""
UPSERT = """INSERT INTO msgs(key,msg_id,sid,rev,seq,held,channel_id,user_id,ts,ts_ms,
 reference_id,deleted,edited,body_from,message,ng) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
 ON CONFLICT(key) DO UPDATE SET rev=excluded.rev,seq=excluded.seq,held=excluded.held,
 user_id=excluded.user_id,reference_id=excluded.reference_id,deleted=excluded.deleted,
 edited=excluded.edited,body_from=excluded.body_from,message=excluded.message,ng=excluded.ng"""
LABELS = """channel=coalesce((SELECT CASE WHEN p.name IS NOT NULL THEN p.name || ' › ' || c.name
 ELSE c.name END FROM ch_src c LEFT JOIN ch_src p ON p.channel_id=c.parent_id
 WHERE c.channel_id=msgs.channel_id),''),
 guild_id=coalesce((SELECT guild_id FROM ch_src WHERE channel_id=msgs.channel_id),''),
 guild=coalesce((SELECT g.name FROM guild_src g JOIN ch_src c ON c.guild_id=g.guild_id
 WHERE c.channel_id=msgs.channel_id),''),
 sender=coalesce((SELECT name FROM users WHERE user_id=msgs.user_id),'')"""
CHANNELS = """INSERT INTO channels SELECT c.channel_id,
 CASE WHEN p.name IS NOT NULL THEN p.name || ' › ' || c.name ELSE c.name END,
 c.guild_id,coalesce(g.name,''),c.parent_id,
 (SELECT count(*) FROM msgs m WHERE m.channel_id=c.channel_id AND deleted=0),
 (SELECT count(DISTINCT user_id) FROM msgs m WHERE m.channel_id=c.channel_id AND deleted=0),
 (SELECT count(*) FROM msgs m WHERE m.channel_id=c.channel_id AND deleted=1)
 FROM ch_src c LEFT JOIN ch_src p ON p.channel_id=c.parent_id LEFT JOIN guild_src g ON g.guild_id=c.guild_id"""


def _s(v):
    return s.clean(v) if isinstance(v, str) else ""


def texts(value):
    """The non-empty strings of a JSON value, stripped, in order (a url left out)."""
    if isinstance(value, list):
        return [t for v in value for t in texts(v)]
    if isinstance(value, dict):
        return [t for k, v in value.items() if k != "url" for t in texts(v)]
    return [value.strip()] if isinstance(value, str) and value.strip() else []


def msg_text(native, counts):
    """(text, body_from): the content, else the embed texts, else the attachment names and the forwarded texts."""
    text = native.get("content")
    if isinstance(text, str) and text.strip():
        return _s(text.strip()), "content"
    if text is not None and not isinstance(text, str):
        counts["body_other"] += 1
    embeds = texts(native.get("embeds"))
    if embeds:
        return _s("\n".join(embeds)), "embeds"
    names = native.get("attachments")
    names = [_s(v.get("fileName")) for v in names if isinstance(v, dict)] if isinstance(names, list) else []
    parts = [n for n in names if n] + texts(native.get("forwardedMessage"))
    return (_s("\n".join(parts)), "files" if names else "forwarded") if parts else ("", "")


def fold(con, rec, seq, st):
    """One ledger record into msgs, ch_src, guild_src or users."""
    c = st["counts"]
    if not isinstance(rec, dict) or rec.get("origin") != ORIGIN or rec.get("op") not in OPS \
            or not s.is_int(rec.get("rev")) or not 0 < rec["rev"] < 2 ** 63:
        c["bad_record"] += 1
        return
    key, kind, op, rev = rec.get("key"), rec.get("kind"), rec["op"], rec["rev"]
    m = KEY.fullmatch(key) if isinstance(key, str) else None
    if not m or kind != (m[1] or m[3]):
        c["bad_key"] += 1
        return
    native = rec.get("native")
    if op == "put" and not isinstance(native, dict):
        c["bad_native"] += 1
        return
    n = native if isinstance(native, dict) else {}
    if kind == "msg":
        mid, ts_ms = m[5], snowflake_ms(m[5])
        if ts_ms is None:
            c["ts_unknown"] += 1
            return
        cur = con.execute("SELECT rev,message,body_from,edited FROM msgs WHERE key=?", (key,)).fetchone()
        if cur and rev <= cur[0]:
            c["stale_rev"] += 1
            return
        if op != "put":
            con.execute("UPDATE msgs SET rev=?,seq=?,held=0,deleted=1 WHERE key=?", (rev, seq, key))
            if op == "purged":
                con.execute("UPDATE msgs SET message='',ng='',body_from='' WHERE key=?", (key,))
        else:
            text, body = msg_text(n, c)
            edited = bool(n.get("timestampEdited")) or bool(cur and (cur[3] or (text and cur[1] and text != cur[1])))
            if not text and cur:
                text, body = cur[1:3]
            author, ref = n.get("author"), n.get("reference")
            uid = _s(author.get("id")) if isinstance(author, dict) else ""
            ref = _s(ref.get("messageId")) if isinstance(ref, dict) else ""
            con.execute(UPSERT, (key, mid, int(mid), rev, seq, 1, m[4], uid, ts_ms // 1000, ts_ms, ref,
                                 int(bool(n.get("_removedAt"))), int(edited), body, text, tx.ng_text(text)))
    else:
        ident, (table, column) = m[2], SOURCES[kind]
        cur = con.execute(f"SELECT rev FROM {table} WHERE {column}=?", (ident,)).fetchone()
        if cur and rev <= cur[0]:
            c["stale_rev"] += 1
            return
        if op != "put":
            con.execute(f"UPDATE {table} SET rev=?,seq=?,held=0 WHERE {column}=?", (rev, seq, ident))
            if op == "purged":
                con.execute(f"UPDATE {table} SET name='' WHERE {column}=?", (ident,))
        elif kind == "ch":
            con.execute("INSERT OR REPLACE INTO ch_src VALUES(?,?,?,?,?,?,?,?)", (ident, rev, seq, 1, _s(n.get("name")),
                        _s(n.get("parent_id")), _s(n.get("guild_id")), _s(n.get("type"))))
        elif kind == "guild":
            con.execute("INSERT OR REPLACE INTO guild_src VALUES(?,?,?,?,?)", (ident, rev, seq, 1, _s(n.get("name"))))
        else:
            con.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?,?,?)",
                        (ident, rev, seq, 1, _s(n.get("name")), json.dumps(n.get("nicks", {}))))
    st["dirty"] = True


def finish(con):
    con.execute("UPDATE msgs SET " + LABELS)
    con.execute("DELETE FROM channels")
    con.execute(CHANNELS)


def derive(con, st):
    if st["dirty"]:
        finish(con)
        st["dirty"] = False


def hit(r, tz, marks, width):
    return {k: r[k] for k in ("id", "key", "msg_id", "channel_id", "channel", "guild_id", "guild", "user_id", "sender",
                              "ts", "ts_ms", "body_from")} \
        | {"deleted": bool(r["deleted"]), "edited": bool(r["edited"]), "reference_id": r["reference_id"],
           "text": r["message"], "snippet": tx.highlight(r["message"], marks, width), "date": s.fmt_ts(r["ts"], tz),
           "cursor": f"{r['ts_ms']}.{r['sid']}.{r['channel_id']}"}


def filters(a, where, params):
    s.like_any(where, params, "t.channel", a.places, "t.channel_id=?")
    s.like_any(where, params, "t.guild", [a.guild] if a.guild else [], "t.guild_id=?")
    if a.sender:
        sql, ps = s.like("t.sender", a.sender)
        nick, ns = s.like("nicks", a.sender)
        where.append(f"({sql} OR t.user_id=? OR t.user_id IN (SELECT user_id FROM users WHERE {nick}))")
        params += ps + [a.sender] + ns
    return bool(a.places or a.guild)


def check(a):
    if a.thread is not None and (a.list or snowflake_ms(a.thread) is None):
        raise s.usage("--thread needs a snowflake and cannot be combined with --list")


def list_channels(con, a, tz, flt):
    where, params = [], []
    s.like_any(where, params, "label", a.places, "channel_id=?")
    s.like_any(where, params, "guild", [a.guild] if a.guild else [], "guild_id=?")
    w = " WHERE " + " AND ".join(where) if where else ""
    rows = con.execute(f"SELECT * FROM channels{w} ORDER BY n DESC,channel_id LIMIT ?", params + [a.limit]).fetchall()
    total = con.execute(f"SELECT count(*) FROM channels{w}", params).fetchone()[0]
    return {"mode": "list", "total": total, "rows": [dict(r) for r in rows]}


def thread(con, a, query, tz):
    """--thread: the root (the message's thread channel, else the first message of its reply chain), the messages of
    the thread channel of that id, and the root's own channel's replies to it, to those and so on, in order."""
    mid = a.thread
    seed = con.execute("SELECT * FROM msgs WHERE msg_id=? ORDER BY channel_id LIMIT 1", (mid,)).fetchone()
    if seed is None:
        raise s.usage("message not in Discord index")
    channel = con.execute("SELECT parent_id FROM ch_src WHERE channel_id=?", (seed["channel_id"],)).fetchone()
    if channel and channel[0]:
        root, home = seed["channel_id"], channel[0]     # the message a thread hangs on is in the parent channel
    else:
        root, home, seen = mid, seed["channel_id"], set()
        parent = seed["reference_id"]
        while parent and parent not in seen:
            root = parent
            seen.add(root)
            up = con.execute("SELECT reference_id FROM msgs WHERE msg_id=? AND channel_id=?", (root, home)).fetchone()
            parent = up and up[0]
    # one channel only: a forward elsewhere refers to the same id. Deleted replies are walked, then hidden. The +
    # keeps the join on msgs_reference
    rows = con.execute("WITH RECURSIVE t(id) AS (SELECT ? UNION SELECT m.msg_id FROM t JOIN msgs m ON "
                       "m.reference_id=t.id AND +m.channel_id=?) SELECT * FROM msgs WHERE (channel_id=? OR "
                       "channel_id=? AND msg_id IN (SELECT id FROM t))" +
                       ("" if a.include_deleted else " AND deleted=0") + " ORDER BY ts_ms,sid,channel_id",
                       (root, home, root, home)).fetchall()
    s.unit_note(a, query, "--thread", ("places", "guild"))
    return {"mode": "thread", "root_id": root, "total": len(rows), "rows": [hit(r, tz, [], a.width) for r in rows]}


def chunk_units(con, container):
    """(label, [(key, ts, text, brk)]) of one channel for collect: no deleted or empty rows."""
    rows = con.execute("SELECT key, ts, guild, channel, sender, user_id, message FROM msgs WHERE channel_id=? "
                       "AND deleted=0 AND message!='' ORDER BY ts_ms, sid", (container,)).fetchall()
    label = " › ".join(p for p in (rows[-1]["guild"], rows[-1]["channel"] or container) if p) if rows else ""
    return label, [(r["key"], r["ts"], f"{r['sender'] or r['user_id']}: {r['message']}", False) for r in rows]


APP = {
    "name": "discord", "origin": ORIGIN, "schema": SCHEMA, "table": "msgs",
    "schema_version": "discord-1", "extractor_version": "discord-1",
    "state": lambda: {"dirty": False}, "fold": fold, "derive": derive, "finish": finish,
    "doc": "Ledger-only Discord FTS5 index and search.",
    "sort_cols": ("ts_ms", "sid", "channel_id"),    # the channel: a thread shares its starter message's snowflake
    "cursor": lambda v, flag: s.cursor_parts(v, flag, "ts_ms.snowflake.channel_id", 3, 2,
                                             lambda rest: len(rest[0]) <= 19 and rest[0].isascii()
                                             and rest[0].isdecimal(), "cursor out of range"),
    "context_col": "channel_id",
    "fields": ("date", "guild", "channel", "sender", "text", "msg_id", "deleted", "edited"),
    "shared": ("channel", "guild"), "also": ("date", "channel", "guild", "sender"), "place": "channel",
    "groups": {"senders": {"col": "t.user_id", "key": "user_id", "table": "users", "label": "name"},
               "places": {"col": "t.channel_id", "key": "channel_id", "table": "channels", "label": "label"}},
    "arguments": [("--guild", {"help": "substring of the server (guild) name, or its exact id"}),
                  ("--thread", {"metavar": "ID", "help": "the whole thread containing this message: the root, then "
                                "every reply in time order (query and selection filters do not apply)"})],
    "check": check, "filters": filters,
    "summary": lambda a, flt: {**s.summary(a, flt), "channel": a.places, "guild": a.guild},
    "hit": hit, "unit": "thread", "unit_rows": thread, "list": list_channels,
    "browse_hint": "give a query or --in/--guild/--sender/--since/--until", "chunk_units": chunk_units,
}
