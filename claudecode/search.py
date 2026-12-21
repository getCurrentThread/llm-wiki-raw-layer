# -*- coding: utf-8 -*-
"""claudecode's search on rawlayer/core/search.py (APP below): one row per message key of the Claude Code archive,
the latest rev winning; a record that is not a put keeps the row, not held (a purge also drops its text). sessions:
per session its label (the first user prompt), project, count and first/last dates."""
from rawlayer.capture.canon import iso_ms, str_key
from rawlayer.core import search as s
from rawlayer.core.ledger import OPS
from rawlayer.search import fts as tx

ORIGIN = "cc_archive"
SCHEMA = """
CREATE TABLE msgs(
 id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, container TEXT NOT NULL,
 session_id TEXT NOT NULL, agent TEXT NOT NULL, uuid TEXT NOT NULL, sid INTEGER NOT NULL,
 rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL, ts INTEGER NOT NULL,
 ts_ms INTEGER NOT NULL, role TEXT NOT NULL, project TEXT NOT NULL, branch TEXT NOT NULL,
 model TEXT NOT NULL, tools TEXT NOT NULL, message TEXT NOT NULL, ng TEXT NOT NULL);
CREATE INDEX msgs_time ON msgs(ts_ms,sid,container);
CREATE INDEX msgs_session ON msgs(session_id,ts_ms,sid,container);
CREATE TABLE sessions(session_id TEXT PRIMARY KEY, label TEXT NOT NULL, project TEXT NOT NULL,
 n INTEGER NOT NULL, first INTEGER NOT NULL, last INTEGER NOT NULL) WITHOUT ROWID;
CREATE VIEW search_msgs AS SELECT *, message || char(10) || tools AS search_text FROM msgs;
"""
UPSERT = """INSERT INTO msgs(key,container,session_id,agent,uuid,sid,rev,seq,held,ts,ts_ms,
 role,project,branch,model,tools,message,ng) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
 ON CONFLICT(key) DO UPDATE SET container=excluded.container,session_id=excluded.session_id,
 agent=excluded.agent,uuid=excluded.uuid,sid=excluded.sid,rev=excluded.rev,seq=excluded.seq,
 held=excluded.held,ts=excluded.ts,ts_ms=excluded.ts_ms,role=excluded.role,project=excluded.project,
 branch=excluded.branch,model=excluded.model,tools=excluded.tools,message=excluded.message,ng=excluded.ng"""
SESSIONS = """INSERT INTO sessions SELECT session_id,
 coalesce((SELECT substr(message,1,80) FROM msgs p WHERE p.session_id=m.session_id AND p.held=1
  AND p.role IN ('user','prompt') ORDER BY p.ts_ms,p.sid,p.container LIMIT 1),''),
 (SELECT project FROM msgs p WHERE p.session_id=m.session_id AND p.held=1
  ORDER BY p.ts_ms,p.sid,p.container LIMIT 1),count(*),min(ts),max(ts)
 FROM msgs m WHERE held=1%s GROUP BY session_id"""


def _s(v):
    return s.clean(v) if isinstance(v, str) else ""


def tool_text(value):
    return "\n".join(f"{s.flat(_s(v.get('name')))}: {s.flat(_s(v.get('summary')))}"
                     for v in value if isinstance(v, dict)) if isinstance(value, list) else ""


def fold(con, rec, seq, st):
    """One ledger record into msgs."""
    c = st["counts"]
    if not isinstance(rec, dict) or rec.get("origin") != ORIGIN or rec.get("op") not in OPS \
            or not s.is_int(rec.get("rev")) or not 0 < rec["rev"] < 2 ** 63:
        c["bad_record"] += 1
        return
    key, op, rev = rec.get("key"), rec["op"], rec["rev"]
    parts = key.split(":") if isinstance(key, str) else []
    if len(parts) != 4 or parts[:2] != ["cc", "msg"] or rec.get("kind") != "msg" \
            or str_key(parts[2]) is None or str_key(parts[3]) is None or _s(key) != key:
        c["bad_key"] += 1
        return
    cur = con.execute("SELECT rev, session_id FROM msgs WHERE key=?", (key,)).fetchone()
    if cur and rev <= cur[0]:
        c["stale_rev"] += 1
        return
    if op != "put":
        con.execute("UPDATE msgs SET rev=?,seq=?,held=0 WHERE key=?", (rev, seq, key))
        if op == "purged":
            con.execute("UPDATE msgs SET message='',tools='',ng='' WHERE key=?", (key,))
    else:
        n = rec.get("native")
        if not isinstance(n, dict):
            c["bad_native"] += 1
            return
        ts_ms, sid = iso_ms(n.get("ts")), n.get("n")
        if ts_ms is None or not -(2 ** 63) <= ts_ms < 2 ** 63:
            c["ts_unknown"] += 1
            return
        if not s.is_int(sid) or not 0 <= sid < 2 ** 63 or str_key(n.get("session")) is None or n.get("uuid") != parts[3]:
            c["bad_native"] += 1
            return
        text, tools = _s(n.get("text")), tool_text(n.get("tools"))
        con.execute(UPSERT, (key, parts[2], _s(n["session"]), _s(n.get("agent")), parts[3], sid, rev, seq, 1,
                             ts_ms // 1000, ts_ms, _s(n.get("role")), _s(n.get("cwd")), _s(n.get("branch")),
                             _s(n.get("model")), tools, text, tx.ng_text("\n".join((text, tools)))))
        st["touched"].add(_s(n["session"]))
    if cur:                 # the session a rewritten row leaves changes too
        st["touched"].add(cur[1])


def finish(con):
    con.execute("DELETE FROM sessions")
    con.execute(SESSIONS % "")


def derive(con, st):
    """A catch-up: the sessions the manifest touched (a scan of every message would read the whole index)."""
    for sid in sorted(st["touched"]):
        con.execute("DELETE FROM sessions WHERE session_id=?", (sid,))
        con.execute(SESSIONS % " AND session_id=?", (sid,))
    st["touched"].clear()


def body(r):
    return "\n".join(v for v in (r["message"], r["tools"]) if v)


def hit(r, tz, marks, width):
    return {k: r[k] for k in ("id", "key", "session_id", "agent", "role", "project", "branch", "model", "ts", "ts_ms")} \
        | {"text": r["message"], "tools": r["tools"], "snippet": tx.highlight(body(r), marks, width),
           "date": s.fmt_ts(r["ts"], tz), "cursor": f"{r['ts_ms']}.{r['sid']}.{r['id']}"}


def filters(a, where, params):
    s.like_any(where, params, "t.project", a.places)
    if a.sender:
        sql, ps = s.like("t.role", a.sender)
        where.append(sql)
        params += ps
    return bool(a.places)


def check(a):
    if a.session is not None and (str_key(a.session) is None or a.list):
        raise s.usage("--session needs a valid id and cannot be combined with --list")


def chunk_units(con, container):
    """(label, [(key, ts, text, brk)]) of one session for collect: no deleted or empty rows."""
    rows = con.execute("SELECT * FROM msgs WHERE session_id=? AND held=1 AND (message!='' OR tools!='') "
                       "ORDER BY ts_ms,sid,container", (container,)).fetchall()
    session = con.execute("SELECT label,project FROM sessions WHERE session_id=?", (container,)).fetchone()
    label = " › ".join(v for v in (session["project"], session["label"] or container) if v) if session else container
    return label, [(r["key"], r["ts"], f"{r['role']}{' (' + r['agent'] + ')' if r['agent'] else ''}: {body(r)}", False)
                   for r in rows]


def list_sessions(con, a, tz, flt):
    sql, ps = s.body(APP, None, flt)
    rows = con.execute("SELECT t.session_id,coalesce((SELECT label FROM sessions s WHERE s.session_id=t.session_id),"
                       "'') AS label,t.project,count(*) AS n,min(t.ts) AS first,max(t.ts) AS last " + sql +
                       " GROUP BY t.session_id ORDER BY n DESC,t.session_id LIMIT ?", ps + [a.limit]).fetchall()
    total = con.execute(f"SELECT count(DISTINCT t.session_id) {sql}", ps).fetchone()[0]
    return {"mode": "list", "total": total, "rows": [dict(r) for r in rows]}


def session(con, a, query, tz):
    """--session: the whole session, subagents included, in order."""
    rows = con.execute("SELECT * FROM msgs WHERE session_id=?" + ("" if a.include_deleted else " AND held=1") +
                       " ORDER BY ts_ms,sid,container", (a.session,)).fetchall()
    if not rows:
        raise s.usage("session not in Claude Code index")
    s.unit_note(a, query, "--session", ("places",))
    return {"mode": "session", "session_id": a.session, "total": len(rows), "rows": [hit(r, tz, [], a.width) for r in rows]}


APP = {
    "name": "claudecode", "origin": ORIGIN, "schema": SCHEMA, "table": "msgs",
    "schema_version": "claudecode-1", "extractor_version": "claudecode-1", "deleted_count": "coalesce(sum(held = 0), 0)",
    "state": lambda: {"touched": set()}, "fold": fold, "derive": derive, "finish": finish,
    "doc": "Ledger-only Claude Code FTS5 index and session search.",
    "query_table": "search_msgs", "text_col": "search_text", "deleted_sql": "t.held = 1",
    "sort_cols": ("ts_ms", "sid", "id"),        # the row id makes the key unique: rows can share ts_ms and n
    "cursor": lambda v, flag: s.cursor_parts(v, flag, "<ts_ms>.<n>.<row>", 3, 3, range_text="cursor out of range"),
    "context_col": "session_id", "fields": ("date", "project", "session_id", "role", "agent", "text", "tools"),
    "shared": ("project", "session_id"), "place": "project", "cut": ("text", "tools"),
    "groups": {"senders": {"col": "t.role", "key": "role"},
               "sessions": {"col": "t.session_id", "key": "session_id", "table": "sessions", "label": "label"},
               "places": {"col": "t.project", "key": "project"}},
    "arguments": [("--session", {"metavar": "ID", "help": "show the whole session, including subagents, in order"})],
    "check": check, "filters": filters, "summary": lambda a, flt: {**s.summary(a, flt), "project": a.places,
                                                                   "session": a.session},
    "hit": hit, "unit": "session", "unit_rows": session, "list": list_sessions,
    "sender_help": "substring of the role: user, assistant or prompt",
    "browse_hint": "give a query or --in/--sender/--since/--until", "chunk_units": chunk_units,
}
