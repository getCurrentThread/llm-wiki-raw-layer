# -*- coding: utf-8 -*-
"""Mattermost raw search: the index <data_root>/index/mattermost.sqlite and the `manage.py search mattermost` command.

  python -s -B manage.py search mattermost --config CFG "배포 일정"
  python -s -B manage.py search mattermost --config CFG 재연결 --in 개발 --since 2024-10 --context 3
  python -s -B manage.py search mattermost --config CFG 면접 --mode timeline     (also count / senders / places)
  python -s -B manage.py search mattermost --config CFG --thread <post_id>        (the root and every reply, in order)
  python -s -B manage.py search mattermost --config CFG --in 개발 --since 2024-10-03 --until 2024-10-03   (browse)
  python -s -B manage.py search mattermost --config CFG --list

WHAT IS INDEXED (extractor "matter-3": the text in the pictures)
--------------------------------------
Ledger records of the origins mm_archive (SPEC 4, 7.4) and mm_image_text (Pictures, below).
One row per post KEY mm:post:<id>, folded in ledger order;
a post can have several versions (SPEC 8.2 / Q3: an edit, a new reply_count, a move to another channel file),
and the latest put (highest rev) is the post as it stands:

* Text (kb build_corpus post_text rule): `message` stripped; else the props.attachments texts (pretext, title,
  text, fallback -- each once -- then every field as "title value"), joined by newlines; else the file names of
  metadata.files (mattertok's slim `_files` too), joined by spaces. body_from says which: message / attachment
  / files ('' when the post has no text). File names are searchable on every post: a post with text also has
  them in its n-gram shadow (not in its message). When the latest version has
  no text (a deleted post whose message the server emptied), the last text any version had is kept, so a
  deleted post still shows what was captured before -- with --include-deleted.
* edited: some version has edit_at > 0, or a version's text differed from the text before it. A new version
  with the same text (reply_count went up, the channel file moved) is not an edit.
* deleted: the latest version has delete_at > 0. system: its type starts with "system_" (joins, leaves,
  header changes). Both are hidden unless --include-deleted / --include-system.
* gone: the latest record is not a put (`absent` / `purged`, which mm_archive does not write today; a purge
  also drops the text). The row stays, flagged [gone].
* channel_id, user_id, root_id, type, reply_count, file_ids, create_at: from the latest version as they are.
  The channel is the post's own channel_id (Q11), not the file it was read from.
* sender: the username of the user record mm:user:<user_id> ('' when there is none; the user id is shown
  instead). The users table also keeps first/last name and nickname, which --sender matches and the senders
  mode prints. channel: the `display` of the channel record mm:ch:<channel_id> (else its channel_name), team:
  its team_name. Renames relabel rows already indexed.
* Facets: channels(channel_id, label, name, team, ch_type, n, senders, first_ts, last_ts, n_deleted, n_system,
  n_gone), n = rows that are neither deleted nor system posts.
* stored: the post's kept files, {file_id: path relative to the archive}, from the blob records mm:blob:<file_id>
  (the fetch step's files.json: post_id, sha256, size, path) whose post_id is the post.
* Pictures: a record mm:imgtext:<file_id> (`manage.py images mattermost`, appkit/images.py) holds the text Claude read
  in a picture of the post its `message` names. The message a search reads is the post's own text (column own, by the
  text rule above) and then a line per picture with text, "(첨부 이미지 내용) ...", in the pictures' order, whichever
  record came first. An image text is never an edit and never changes body_from; a purge of its record drops it.
* Not indexed, only counted (counts table): file records (the post carries the same metadata), bad keys, odd
  values.

Names, nicknames, channel labels and file names are printed as they are -- this tool does no masking or
pseudonymisation.
"""
import json
import re

from appkit.images import compose
from rawlayer.capture.canon import as_int
from rawlayer.core import search as s
from rawlayer.core.ledger import OPS
from rawlayer.search import fts as tx

ORIGINS = ("mm_archive", "mm_image_text")
I64 = 2 ** 63
KEY = re.compile(r"^mm:(post|file|ch|user|blob|imgtext):(.+)$", re.S)

SCHEMA = """
CREATE TABLE matter(
  id          INTEGER PRIMARY KEY,         -- internal; not chronological (rows are added as the ledger grows)
  post_id     TEXT NOT NULL UNIQUE,
  rev         INTEGER NOT NULL DEFAULT 0,  -- rev of the record folded last
  seq         INTEGER NOT NULL DEFAULT 0,  -- ledger seq of that record
  held        INTEGER NOT NULL DEFAULT 0,  -- the latest record is a put
  channel_id  TEXT NOT NULL DEFAULT '',
  channel     TEXT NOT NULL DEFAULT '',    -- channel label ('' unknown; show channel_id)
  team        TEXT NOT NULL DEFAULT '',
  ts          INTEGER NOT NULL DEFAULT 0,  -- create_at // 1000; 0 = unknown
  ts_ms       INTEGER NOT NULL DEFAULT 0,  -- create_at (ms): the ordering key, with post_id as the tie
  sender      TEXT NOT NULL DEFAULT '',    -- username ('' unknown; show user_id)
  user_id     TEXT NOT NULL DEFAULT '',
  type        TEXT NOT NULL DEFAULT '',    -- '' for an ordinary post, else the post type (system_*, ...)
  body_from   TEXT NOT NULL DEFAULT '',    -- message | attachment | files | '' (no text)
  root_id     TEXT NOT NULL DEFAULT '',    -- '' for a top-level post, else the thread root's post_id
  reply_count INTEGER NOT NULL DEFAULT 0,
  file_ids    TEXT NOT NULL DEFAULT '',    -- JSON array; '' when none
  files       TEXT NOT NULL DEFAULT '',    -- JSON array of file names; '' when none
  stored      TEXT NOT NULL DEFAULT '',    -- JSON object {file_id: archive-relative path} of kept files; '' none
  edited      INTEGER NOT NULL DEFAULT 0,
  deleted     INTEGER NOT NULL DEFAULT 0,
  system      INTEGER NOT NULL DEFAULT 0,
  gone        INTEGER NOT NULL DEFAULT 0,
  own         TEXT NOT NULL DEFAULT '',    -- the post's own text
  message     TEXT NOT NULL DEFAULT '',    -- own and the texts of its pictures: write_text()
  ng          TEXT NOT NULL DEFAULT ''     -- n-gram shadow text (textindex.ng_text), indexed by matter_fts
);
CREATE INDEX matter_ctx ON matter(channel_id, ts_ms, post_id);
CREATE INDEX matter_ts ON matter(ts_ms, post_id);
CREATE INDEX matter_user ON matter(user_id);
CREATE INDEX matter_root ON matter(root_id);
CREATE TABLE ch_src(
  channel_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL,
  label TEXT NOT NULL, name TEXT NOT NULL, team TEXT NOT NULL, ch_type TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE users(
  user_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL,
  username TEXT NOT NULL, name TEXT NOT NULL, nickname TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE blobs(
  file_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, seq INTEGER NOT NULL, held INTEGER NOT NULL,
  post_id TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, path TEXT NOT NULL) WITHOUT ROWID;
CREATE INDEX blobs_post ON blobs(post_id);
CREATE TABLE img_text(
  file_id TEXT PRIMARY KEY, rev INTEGER NOT NULL, post_id TEXT NOT NULL, n INTEGER NOT NULL,
  text TEXT NOT NULL) WITHOUT ROWID;
CREATE INDEX img_text_post ON img_text(post_id);
CREATE TABLE channels(
  channel_id TEXT PRIMARY KEY, label TEXT NOT NULL, name TEXT NOT NULL, team TEXT NOT NULL, ch_type TEXT NOT NULL,
  n INTEGER NOT NULL, senders INTEGER NOT NULL, first_ts INTEGER, last_ts INTEGER, n_deleted INTEGER NOT NULL,
  n_system INTEGER NOT NULL, n_gone INTEGER NOT NULL) WITHOUT ROWID;
"""

# labels of a row from the user / channel records as they are now (both build modes use exactly this)
LABELS = ("sender = coalesce((SELECT u.username FROM users u WHERE u.user_id = matter.user_id), ''), "
          "channel = coalesce((SELECT c.label FROM ch_src c WHERE c.channel_id = matter.channel_id), ''), "
          "team = coalesce((SELECT c.team FROM ch_src c WHERE c.channel_id = matter.channel_id), ''), "
          "stored = coalesce((SELECT json_group_object(b.file_id, b.path) FROM blobs b "
          "WHERE b.post_id = matter.post_id AND b.held = 1 HAVING count(*) > 0), '')")
POST_COLS = ("rev", "seq", "held", "channel_id", "ts", "ts_ms", "user_id", "type", "body_from", "root_id",
             "reply_count", "file_ids", "files", "edited", "deleted", "system", "gone")


def _s(v):
    """A stripped str, or '' for anything that is not a str."""
    return s.clean(v.strip()) if isinstance(v, str) else ""


def ident(v):
    """An id field (channel_id, user_id, root_id): a str, else ''."""
    return s.clean(v) if isinstance(v, str) else ""


def file_names(native):
    """metadata.files[].name, else (mattertok's slim format) _files[].name."""
    md = native.get("metadata")
    files = md.get("files") if isinstance(md, dict) else None
    if not isinstance(files, list) or not files:
        files = native.get("_files")
    if not isinstance(files, list):
        return []
    return [n for n in (_s(f.get("name")) for f in files if isinstance(f, dict)) if n]


def post_text(native, counts):
    """(text, body_from): the message, else the attachment texts, else the file names (a non-str message is counted
    as body_other)."""
    msg = native.get("message")
    if isinstance(msg, str):
        if msg.strip():
            return s.clean(msg.strip()), "message"
    elif msg is not None:
        counts["body_other"] += 1
    parts = []
    props = native.get("props")
    atts = props.get("attachments") if isinstance(props, dict) else None
    for att in atts if isinstance(atts, list) else ():
        if not isinstance(att, dict):
            continue
        for k in ("pretext", "title", "text", "fallback"):
            v = _s(att.get(k))
            if v and v not in parts:
                parts.append(v)
        fields = att.get("fields")
        for fld in fields if isinstance(fields, list) else ():
            if isinstance(fld, dict):
                v = " ".join(str(fld.get(k) or "").strip() for k in ("title", "value")).strip()
                if v:
                    parts.append(s.clean(v))
    if parts:
        return "\n".join(parts), "attachment"
    names = file_names(native)
    return (" ".join(names), "files") if names else ("", "")


def ts_ms_of(ts_ms, create_at):
    """create_at in ms when it is a plausible epoch (2001..2286), else 0."""
    for v in (ts_ms, as_int(create_at)):
        if s.is_int(v) and 1_000_000_000_000 <= v < 10_000_000_000_000:
            return v
    return 0


def jlist(items):
    return json.dumps(items, ensure_ascii=False) if items else ""


def ng(msg, body_from, names):
    """The n-gram shadow: the text, plus the file names (a JSON list) when the text is not made of them."""
    extra = " ".join(json.loads(names)) if names and body_from != "files" else ""
    return tx.ng_text(msg + "\n" + extra if extra else msg)


def native(rec, counts):
    n = rec.get("native")
    if not isinstance(n, dict):
        counts["bad_native"] += 1
        return {}
    return n


def fold(con, rec, seq, st):
    """One ledger record into matter, ch_src, users, blobs or img_text; odd values are counted, never raised."""
    c = st["counts"]
    if not isinstance(rec, dict):
        c["bad_record"] += 1
        return
    op, rev, key = rec.get("op"), rec.get("rev"), rec.get("key")
    if rec.get("origin") not in ORIGINS or op not in OPS or not s.is_int(rev) or not isinstance(key, str):
        c["bad_record"] += 1
        return
    m = KEY.fullmatch(key)
    if m is None or rec.get("kind") != m[1]:
        c["bad_key"] += 1
    elif m[1] == "file":
        c["skipped_file"] += 1
    else:
        {"post": fold_post, "ch": fold_ch, "user": fold_user, "blob": fold_blob, "imgtext": fold_img}[m[1]](
            con, rec, seq, op, rev, s.clean(m[2]), st)


def fold_post(con, rec, seq, op, rev, pid, st):
    c = st["counts"]
    cur = con.execute("SELECT id, rev, channel_id, own, edited, ts_ms, user_id, type, body_from, root_id, "
                      "reply_count, file_ids, files, deleted, system FROM matter WHERE post_id=?", (pid,)).fetchone()
    if cur is not None and rev <= cur[1]:
        c["stale_rev"] += 1
        return
    if cur is None:
        mid = con.execute("INSERT INTO matter(post_id) VALUES(?)", (pid,)).lastrowid
        old_ch, old_msg, edited = "", "", 0
        keep = (0, "", "", "", "", 0, "", "", 0, 0)
    else:
        mid, _rev, old_ch, old_msg, edited = cur[:5]
        keep = cur[5:]
    msg = old_msg
    if op == "put":
        n = native(rec, c)
        text, body_from = post_text(n, c)
        ts_ms = ts_ms_of(rec.get("ts_ms"), n.get("create_at"))
        if ts_ms == 0:
            c["ts_unknown"] += 1
        channel_id = ident(n.get("channel_id"))
        if not channel_id:
            c["no_channel"] += 1
        typ = _s(n.get("type"))
        replies = as_int(n.get("reply_count"))
        replies = replies if replies is not None and 0 <= replies < I64 else 0
        fids = n.get("file_ids")
        fids = [s.clean(f) for f in fids if isinstance(f, str)] if isinstance(fids, list) else []
        edit_at, delete_at = as_int(n.get("edit_at")), as_int(n.get("delete_at"))
        if edit_at is not None and edit_at > 0:
            edited = 1
        if text:
            if old_msg and old_msg != text:
                edited = 1
            msg = text
        else:
            body_from = keep[3]          # the kept text's origin
        vals = (rev, seq, 1, channel_id, ts_ms // 1000, ts_ms, ident(n.get("user_id")), typ, body_from,
                ident(n.get("root_id")), replies, jlist(fids), jlist(file_names(n)), edited,
                int(delete_at is not None and delete_at > 0), int(typ.startswith("system_")), 0)
    else:
        ts_ms, user_id, typ, body_from, root_id, replies, fids, names, deleted, system = keep
        if op == "purged":
            msg, body_from, names = "", "", ""
        channel_id = old_ch
        vals = (rev, seq, 0, channel_id, ts_ms // 1000, ts_ms, user_id, typ, body_from, root_id, replies, fids, names,
                edited, deleted, system, 1)
    sets = ", ".join(col + "=?" for col in POST_COLS)
    con.execute(f"UPDATE matter SET {sets} WHERE id=?", vals + (mid,))
    if cur is None or msg != old_msg or vals[12] != keep[7] or vals[8] != keep[3]:
        write_text(con, pid, msg, vals[8], vals[12])
    if not st["full"]:
        st["touched"].add(mid)
        st["channels"].update((old_ch, channel_id) if cur is not None else (channel_id,))


def write_text(con, pid, own, body_from, names):
    """The text columns of a post: its own text, then what its pictures say as far as the ledger has it."""
    message = compose(own, [t for t, in con.execute("SELECT text FROM img_text WHERE post_id=? AND text!='' "
                                                    "ORDER BY n, file_id", (pid,))])
    con.execute("UPDATE matter SET own=?, message=?, ng=? WHERE post_id=?",
                (own, message, ng(message, body_from, names), pid))


def fold_img(con, rec, seq, op, rev, fid, st):
    cur = con.execute("SELECT rev, post_id, n, text FROM img_text WHERE file_id=?", (fid,)).fetchone()
    if cur is not None and rev <= cur[0]:
        st["counts"]["stale_rev"] += 1
        return
    post_id, n, text = cur[1:] if cur else ("", 0, "")
    if op == "put":
        r = native(rec, st["counts"])
        m, n = KEY.fullmatch(ident(r.get("message"))), as_int(r.get("n"))
        post_id, text = m[2] if m and m[1] == "post" else "", _s(r.get("text"))
        n = n if n is not None and 0 <= n < I64 else 0
    elif op == "purged":
        text = ""
    con.execute("INSERT OR REPLACE INTO img_text(file_id, rev, post_id, n, text) VALUES(?,?,?,?,?)",
                (fid, rev, post_id, n, text))
    post = con.execute("SELECT own, body_from, files FROM matter WHERE post_id=?", (post_id,)).fetchone()
    if post is not None:            # else its text waits for the post
        write_text(con, post_id, *post)


def fold_ch(con, rec, seq, op, rev, cid, st):
    cur = con.execute("SELECT rev, label, name, team, ch_type FROM ch_src WHERE channel_id=?", (cid,)).fetchone()
    if cur is not None and rev <= cur[0]:
        st["counts"]["stale_rev"] += 1
        return
    label, name, team, ch_type = cur[1:] if cur else ("", "", "", "")
    if op == "put":
        n = native(rec, st["counts"])
        name, team, ch_type = _s(n.get("channel_name")), _s(n.get("team_name")), _s(n.get("type"))
        label = _s(n.get("display")) or name
    elif op == "purged":
        label = name = team = ch_type = ""
    con.execute("INSERT OR REPLACE INTO ch_src(channel_id, rev, seq, held, label, name, team, ch_type) "
                "VALUES(?,?,?,?,?,?,?,?)", (cid, rev, seq, 1 if op == "put" else 0, label, name, team, ch_type))
    if not st["full"]:
        st["channels"].add(cid)
        if cur is None or (cur[1], cur[3]) != (label, team):
            st["relabel_channels"].add(cid)


def fold_user(con, rec, seq, op, rev, uid, st):
    cur = con.execute("SELECT rev, username, name, nickname FROM users WHERE user_id=?", (uid,)).fetchone()
    if cur is not None and rev <= cur[0]:
        st["counts"]["stale_rev"] += 1
        return
    username, name, nickname = cur[1:] if cur else ("", "", "")
    if op == "put":
        n = native(rec, st["counts"])
        username, nickname = _s(n.get("username")), _s(n.get("nickname"))
        name = " ".join(p for p in (_s(n.get("first_name")), _s(n.get("last_name"))) if p)
    elif op == "purged":
        username = name = nickname = ""
    con.execute("INSERT OR REPLACE INTO users(user_id, rev, seq, held, username, name, nickname) VALUES(?,?,?,?,?,?,?)",
                (uid, rev, seq, 1 if op == "put" else 0, username, name, nickname))
    if not st["full"] and (cur is None or cur[1] != username):
        st["relabel_users"].add(uid)


def fold_blob(con, rec, seq, op, rev, fid, st):
    cur = con.execute("SELECT rev, post_id, sha256, size, path FROM blobs WHERE file_id=?", (fid,)).fetchone()
    if cur is not None and rev <= cur[0]:
        st["counts"]["stale_rev"] += 1
        return
    post_id, sha256, size, path = cur[1:] if cur else ("", "", 0, "")
    if op == "put":
        n = native(rec, st["counts"])
        post_id, sha256, path = ident(n.get("post_id")), _s(n.get("sha256")), _s(n.get("path"))
        size = as_int(n.get("size"))
        size = size if size is not None and 0 <= size < I64 else 0
    elif op == "purged":
        sha256, size, path = "", 0, ""
    con.execute("INSERT OR REPLACE INTO blobs(file_id, rev, seq, held, post_id, sha256, size, path) "
                "VALUES(?,?,?,?,?,?,?,?)", (fid, rev, seq, 1 if op == "put" else 0, post_id, sha256, size, path))
    if not st["full"]:
        st["blob_posts"].update(p for p in (cur[1] if cur else "", post_id) if p)


def derive(con, st):
    """A catch-up: the labels and facets of what the manifest touched."""
    # one pass: the labels of a row a user or channel record renamed are the only ones not yet current
    con.execute(f"UPDATE matter SET {LABELS} WHERE " + " OR ".join(
        f"{col} IN (SELECT value FROM json_each(?))" for col in ("id", "post_id", "user_id", "channel_id")),
        [json.dumps(sorted(st[k])) for k in ("touched", "blob_posts", "relabel_users", "relabel_channels")])
    for cid in sorted(st["channels"]):
        facet(con, cid)
    for k in ("touched", "channels", "relabel_users", "relabel_channels", "blob_posts"):
        st[k].clear()


def finish(con):
    con.execute(f"UPDATE matter SET {LABELS}")
    chans = {r[0] for r in con.execute("SELECT DISTINCT channel_id FROM matter")}
    chans |= {r[0] for r in con.execute("SELECT channel_id FROM ch_src")}
    for cid in sorted(chans):
        facet(con, cid)


def facet(con, cid):
    rows, nd, nsys, ngone, n, senders, first, last = con.execute(   # live: neither deleted nor system (1 or NULL)
        "SELECT count(*), coalesce(sum(deleted), 0), coalesce(sum(system), 0), coalesce(sum(gone), 0), "
        "count(live), count(DISTINCT CASE WHEN live THEN user_id END), "
        "MIN(CASE WHEN live AND ts > 0 THEN ts END), MAX(CASE WHEN live AND ts > 0 THEN ts END) "
        "FROM (SELECT deleted, system, gone, user_id, ts, (deleted=0 AND system=0) OR NULL AS live "
        "FROM matter WHERE channel_id=?)", (cid,)).fetchone()
    src = con.execute("SELECT label, name, team, ch_type FROM ch_src WHERE channel_id=?", (cid,)).fetchone()
    if rows == 0 and src is None:          # every post moved away and no channel record: as a rebuild has it
        con.execute("DELETE FROM channels WHERE channel_id=?", (cid,))
        return
    label, name, team, ch_type = src if src else ("", "", "", "")
    con.execute("INSERT OR REPLACE INTO channels(channel_id, label, name, team, ch_type, n, senders, first_ts, "
                "last_ts, n_deleted, n_system, n_gone) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, label, name, team, ch_type, n, senders, first, last, nd, nsys, ngone))


# ------------------------------------------------------------------------------------------------ search

def jcol(v, empty):
    """A JSON column: its value when it is the type of empty (a list or a dict), else empty."""
    try:
        v = json.loads(v) if v else empty
    except ValueError:
        return empty
    return v if isinstance(v, type(empty)) else empty


def placeholder(r):
    return "(" + (r["type"] + ", " if r["type"] else "") + "no text)"


def text_of(r, marks=None, width=None):
    """A post's text, highlighted (marks, width) or flattened, or its placeholder when it has none."""
    if marks is None:
        return s.flat(r["message"]) or placeholder(r)
    return tx.highlight(r["message"], marks, width) if r["message"] else placeholder(r)


def hit(r, tz, marks, width):
    return {"id": r["id"], "key": f"mm:post:{r['post_id']}", "post_id": r["post_id"], "channel_id": r["channel_id"],
            "channel": r["channel"], "team": r["team"], "ts": r["ts"], "ts_ms": r["ts_ms"],
            "date": s.fmt_ts(r["ts"], tz), "sender": r["sender"], "user_id": r["user_id"], "type": r["type"],
            "body_from": r["body_from"], "root_id": r["root_id"], "reply_count": r["reply_count"],
            "files": jcol(r["files"], []), "file_ids": jcol(r["file_ids"], []), "stored": jcol(r["stored"], {}),
            "edited": bool(r["edited"]), "deleted": bool(r["deleted"]), "system": bool(r["system"]),
            "gone": bool(r["gone"]), "cursor": f"{r['ts_ms']}.{r['post_id']}", "snippet": text_of(r, marks, width),
            "text": r["message"]}


def context_row(c, a, tz):
    return {"id": c["id"], "post_id": c["post_id"], "ts": c["ts"], "date": s.fmt_ts(c["ts"], tz), "sender": c["sender"],
            "user_id": c["user_id"], "root_id": c["root_id"], "text": s.clip(text_of(c), a.width),
            "deleted": bool(c["deleted"]), "system": bool(c["system"]), "gone": bool(c["gone"]),
            "edited": bool(c["edited"])}


def hide(a):
    return ("" if a.include_deleted else " AND deleted = 0") + ("" if a.include_system else " AND system = 0")


def filters(a, where, params):
    if a.places:
        ors = []
        for c in a.places:
            lab, p1 = s.like("t.channel", c)
            nam, p2 = s.like("name", c)
            ors.append(f"({lab} OR t.channel_id = ? OR t.channel_id IN (SELECT channel_id FROM channels WHERE {nam}))")
            params += p1 + [c.strip()] + p2
        where.append("(" + " OR ".join(ors) + ")")
    s.like_any(where, params, "t.team", [a.team] if a.team else [])
    if a.sender:
        snd, p1 = s.like("t.sender", a.sender)
        nam, p2 = s.like("name", a.sender)
        nick, p3 = s.like("nickname", a.sender)
        where.append(f"({snd} OR t.user_id = ? OR t.user_id IN (SELECT user_id FROM users WHERE {nam} OR {nick}))")
        params += p1 + [a.sender.strip()] + p2 + p3
    if not a.include_system:
        where.append("t.system = 0")
    return bool(a.places or a.team)


def check(a):
    if a.thread is not None and a.list:
        raise s.usage("give --thread or --list, not both")
    if a.thread is not None and not a.thread.strip():
        raise s.usage("--thread needs a post id")


def list_channels(con, a, tz, flt):
    where, params = [], []
    if a.places:
        ors = []
        for c in a.places:
            lab, p1 = s.like("label", c)
            nam, p2 = s.like("name", c)
            ors.append(f"({lab} OR {nam} OR channel_id = ?)")
            params += p1 + p2 + [c.strip()]
        where.append("(" + " OR ".join(ors) + ")")
    s.like_any(where, params, "team", [a.team] if a.team else [])
    w = (" WHERE " + " AND ".join(where)) if where else ""
    total = con.execute(f"SELECT count(*) FROM channels{w}", params).fetchone()[0]
    rows = con.execute(f"SELECT * FROM channels{w} ORDER BY n DESC, channel_id LIMIT ?", params + [a.limit]).fetchall()
    return {"mode": "list", "total": total, "rows": [
        {"channel_id": r["channel_id"], "label": r["label"] or r["channel_id"] or "?", "name": r["name"],
         "team": r["team"], "type": r["ch_type"], "n": r["n"], "senders": r["senders"], "n_deleted": r["n_deleted"],
         "n_system": r["n_system"], "n_gone": r["n_gone"], **s.day_span(r["first_ts"], r["last_ts"], tz)}
        for r in rows]}


def thread(con, a, query, tz):
    """--thread: the root of the thread holding the post, then every reply by (create_at, post_id). Selection
    filters do not apply; deleted and system posts are hidden as usual, with a count."""
    s.unit_note(a, query, "--thread", ("places", "team", "context"))
    pid = a.thread.strip()
    seed = con.execute("SELECT * FROM matter WHERE post_id = ?", (pid,)).fetchone()   # deleted or not: it was named
    if seed is None:
        raise s.usage(f"no post {pid!r} in the mattermost index")
    root = seed["root_id"] or seed["post_id"]
    rows = con.execute("SELECT * FROM matter WHERE post_id = ? OR root_id = ? ORDER BY (post_id = ?) DESC, ts_ms, "
                       "post_id", (root, root, root)).fetchall()
    root_found = any(r["post_id"] == root for r in rows)
    kept, hid_d, hid_s = [], 0, 0
    for r in rows:
        if r["deleted"] and not a.include_deleted:
            hid_d += 1
        elif r["system"] and not a.include_system:
            hid_s += 1
        else:
            kept.append(r)
    if hid_d:
        s.note(f"{hid_d} deleted post(s) hidden from this thread; --include-deleted shows them")
    if hid_s:
        s.note(f"{hid_s} system post(s) hidden from this thread; --include-system shows them")
    if not root_found:
        s.note("the thread's root post is not in the index (never archived); showing the replies")
    out = [{**hit(r, tz, [], a.width), "snippet": s.clip(text_of(r), a.width), "root": r["post_id"] == root}
           for r in kept]
    return {"mode": "thread", "root_id": root, "root_found": root_found, "channel_id": seed["channel_id"],
            "channel": seed["channel"], "total": len(out), "hidden_deleted": hid_d, "hidden_system": hid_s, "rows": out}


def chunk_units(con, container):
    """(label, [(key, ts, text, brk)]) of one channel for collect: no deleted, system or empty posts."""
    rows = con.execute("SELECT post_id, ts, team, channel, sender, user_id, message FROM matter WHERE channel_id=? "
                       "AND deleted=0 AND system=0 AND message!='' ORDER BY ts_ms, post_id", (container,)).fetchall()
    label = " › ".join(p for p in (rows[-1]["team"], rows[-1]["channel"] or container) if p) if rows else ""
    return label, [(r["post_id"], r["ts"], f"{r['sender'] or r['user_id']}: {r['message']}", False) for r in rows]


APP = {
    "name": "mattermost", "origins": ORIGINS, "schema": SCHEMA, "table": "matter",
    "schema_version": "matter-3", "extractor_version": "matter-3",
    "state": lambda: {k: set() for k in ("touched", "channels", "relabel_users", "relabel_channels", "blob_posts")},
    "fold": fold, "derive": derive, "finish": finish,
    "doc": __doc__.split("\n\n")[0],
    # what ng() tokenises: the text, plus the file names when the text is not made of them
    "text_col": ("(t.message || CASE WHEN t.files != '' AND t.body_from != 'files' THEN char(10) || "
                 "coalesce((SELECT group_concat(value, ' ') FROM json_each(t.files)), '') ELSE '' END)"),
    "hide": hide, "sort_cols": ("ts_ms", "post_id"),
    "cursor": lambda v, flag: s.cursor_parts((v or "").strip(), flag, "<ts_ms>.<post_id>", 2, 1,
                                             lambda rest: re.fullmatch(r"\S{1,128}", rest[0])),
    "context_col": "channel_id",
    "fields": ("date", "team", "channel", "sender", "text", "files", "post_id", "root_id", "reply_count", "deleted",
               "edited", "system", "gone"),
    "shared": ("channel", "team"), "also": ("date", "channel", "team", "sender"), "place": "channel",
    "groups": {"senders": {"col": "t.user_id", "key": "user_id", "table": "users", "label": "username",
                           "extra": (("name", "name"), ("nickname", "nickname")), "fallback": "?"},
               "places": {"col": "t.channel_id", "key": "channel_id", "table": "channels", "label": "label",
                          "extra": (("team", "team"),), "fallback": "?"}},
    "arguments": [("--team", {"help": "substring of the team name"}),
                  ("--include-system", {"action": "store_true",
                                        "help": "also show system posts (joins, leaves, header changes; hidden by "
                                                "default)"}),
                  ("--thread", {"metavar": "ID", "help": "the whole thread containing this message: the root, then "
                                "every reply in time order (query and selection filters do not apply)"})],
    "check": check, "filters": filters,
    "summary": lambda a, flt: {"channel": list(a.places), "team": a.team, **s.summary(a, flt),
                               "include_system": bool(a.include_system)},
    "hit": hit, "context_row": context_row, "unit": "thread", "unit_rows": thread, "list": list_channels,
    "hits_noun": "posts",
    "browse_hint": "give a query, or --in / --team / --sender / --since / --until to browse, or --thread / --list",
    "chunk_units": chunk_units,
}
