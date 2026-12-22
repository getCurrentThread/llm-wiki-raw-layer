# -*- coding: utf-8 -*-
"""KakaoTalk raw search: the index <data_root>/index/kakaotalk.sqlite and the `manage.py search kakaotalk` command.

  python -s -B manage.py search kakaotalk --config CFG "송금 계좌"
  python -s -B manage.py search kakaotalk --config CFG 회의 --in 스터디 --since 2024-10 --context 3
  python -s -B manage.py search kakaotalk --config CFG 면접 --mode timeline        (also count / senders / places)
  python -s -B manage.py search kakaotalk --config CFG --in 스터디                  (browse: newest page first)
  python -s -B manage.py search kakaotalk --config CFG --in 스터디 --before 1727758980.12345.678
  python -s -B manage.py search kakaotalk --config CFG --list

WHAT IS INDEXED (extractor "kakao-5": the text in the photos)
-------------------------------------------------------------
Ledger records of the Kakao origins (backup_decrypted, edb, and kk_image_text for the photos; kakao-4 dropped the retired
kakatok exports merged_out / live_out / decrypted_live: the app reads the client itself now).
One row per message KEY kakao:<chatId>:msg:<logId> across the message origins
(UNIQUE(chat_id, log_id), like the knowledge-base corpus), built from a per-origin fold `ksrc` that keeps the
latest record of every origin for every key:

* Text: from the highest-precedence origin whose LATEST put carries usable text, precedence
  edb > backup_decrypted (RANK). Usable text = a str message with
  something besides whitespace, in a row that is not a delete-for-all tombstone. An origin whose latest put has
  no usable text (a tombstone, a row emptied by a local delete) does not outrank one that currently has text
  with the text it held before (ksrc.has_text). When no origin's latest put has usable text, the last usable text
  an origin put is kept, highest precedence first, holders before origins that dropped the key (so a message
  that was deleted for everyone, or deleted locally and emptied, still shows what was captured before -- with
  --include-deleted).
* origins: bitmask of the origins whose head is a put (bit RANK[o] of origin o). `absent` (edb's two-phase
  absence) and `purged` clear the origin's bit. gone = no origin holds the key any more; the row stays, with
  its last text, flagged [gone] (shown by default).
* deleted: some origin's latest put has the 0x4000 bit in `type` (delete for everyone; the body is then a
  base64 blob, never indexed), a non-zero is_encrypt_delete_msg, or a non-zero `deleted` (local deletion).
  Deleted rows are hidden unless --include-deleted.
* Photos: a record kakao:<chatId>:imgtext:<logId>:<n> (`manage.py images kakaotalk`, appkit/images.py) holds the text
  Claude read in a photo of that message. The message a search reads is the text above and then a line per photo with
  text, "(첨부 이미지 내용) ...", in the photos' order. It changes neither source nor edited, and a purge of its record
  drops it. It waits in img_text for a message the ledger does not have yet: only a message makes a row.
* edited: an origin put a usable text and later a different usable text for the same key.
* sender: author names come from the client's own user database -- TalkUserDB read beside the rooms (edb) and
  from the backup's decrypted copy (backup_decrypted). The names are the accounts' display names (nickName; the owner's own alias for a
  friend only where the account has no nickname), the join the kakatok research documented; rows from room
  DBs without a named author carry only authorId. The authors table
  keeps, per author id, the name on the newest such message (sendAt, then ledger seq; the live client's names
  outrank the backup's at a tie). `sender` on each row is that name ('' when unknown; the author id is shown
  instead).
* room: title from room records (the client's chat-list database for edb rooms, the manifest titles for the
  backup's): the newest put with a non-empty title (ledger seq; edb before
  backup_decrypted within one capture).
* Facets: rooms(chat_id, title, n, senders, first_ts, last_ts, n_deleted, n_gone), n = rows not deleted.
* Not indexed, only counted (counts table): hist, meta, attachment and schema records, bad keys, odd values.

The producer's type_name labels are known to be wrong (26 is a reply, not 'deleted'), so the integer type is
kept and labelled here (TYPE_NAMES) at display time only.

Names and room titles are printed as they are -- this tool does no masking or pseudonymisation.
"""
import hashlib
import itertools
import re
import sqlite3

from appkit.images import compose
from rawlayer.capture.canon import as_int, as_str
from rawlayer.core import search as s
from rawlayer.core.ledger import OPS
from rawlayer.search import fts as tx

RANK = {"edb": 0, "backup_decrypted": 2}   # text, best first; bit 1 is retired, the index on disk uses these values
ORIGIN_OF = {r: o for o, r in RANK.items()}
IMAGES = "kk_image_text"
TITLE_RANK = {RANK[o]: i for i, o in enumerate(("edb", "backup_decrypted"))}    # ties within seq
NAME_RANK = {"edb": 1, "backup_decrypted": 0}   # name sources; the live client's names win a tie
DELETE_ALL = 0x4000
SKIP_KINDS = ("hist", "meta", "attachment", "schema")
TYPE_NAMES = {0: "system", 1: "text", 2: "photo", 3: "video", 5: "audio", 6: "emoticon", 12: "schedule",
              14: "vote", 16: "map", 18: "file", 20: "emoticon", 26: "reply", 27: "photos", 51: "call",
              52: "join/leave", 71: "link", 72: "card"}
MSG_KEY = re.compile(r"^kakao:([0-9]+):msg:(.+)$", re.S)
IMG_KEY = re.compile(r"^kakao:([0-9]+):imgtext:([0-9]+):([0-9]{1,9})$")
ROOM_KEY = re.compile(r"^kakao:([0-9]+)$")
LOG_NO = re.compile(r"^[0-9]{1,19}$")
CURSOR = re.compile(r"^(-?[0-9]{1,19})\.(-?[0-9]{1,19})(?:\.(-?[0-9]{1,19}))?$")      # what hit() prints
I64 = 2 ** 63

SCHEMA = """
CREATE TABLE kakao(
  id        INTEGER PRIMARY KEY,       -- internal; not chronological (rows are added as the ledger grows)
  chat_id   TEXT NOT NULL,
  log_id    TEXT NOT NULL,             -- exact (logIds exceed 2^53); emitted as a string
  log_no    INTEGER NOT NULL,          -- logId as int64 (0 if not representable): ordering tie
  ts        INTEGER NOT NULL DEFAULT 0, -- sendAt, unix seconds; 0 = unknown
  room      TEXT NOT NULL DEFAULT '',  -- room title ('' unknown)
  sender    TEXT NOT NULL DEFAULT '',  -- author name ('' unknown; show author_id)
  author_id TEXT,
  type      INTEGER,
  origins   INTEGER NOT NULL DEFAULT 0,-- bitmask over RANK of origins holding a put
  source    TEXT NOT NULL DEFAULT '',  -- origin the text came from
  edited    INTEGER NOT NULL DEFAULT 0,
  deleted   INTEGER NOT NULL DEFAULT 0,
  gone      INTEGER NOT NULL DEFAULT 0,
  message   TEXT NOT NULL DEFAULT '',
  ng        TEXT NOT NULL DEFAULT '',  -- n-gram shadow text (textindex.ng_text), indexed by kakao_fts
  UNIQUE(chat_id, log_id)
);
CREATE INDEX kakao_ctx ON kakao(chat_id, ts, log_no);
CREATE INDEX kakao_ts ON kakao(ts, log_no);
CREATE INDEX kakao_author ON kakao(author_id);
CREATE TABLE ksrc(
  mid INTEGER NOT NULL, origin INTEGER NOT NULL, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
  held INTEGER NOT NULL, th BLOB, deleted INTEGER NOT NULL, ts INTEGER NOT NULL, author_id TEXT, type INTEGER,
  edited INTEGER NOT NULL,
  has_text INTEGER NOT NULL,           -- the origin's latest put carries usable text (th is that text)
  PRIMARY KEY(mid, origin)) WITHOUT ROWID;
CREATE TABLE texts(h BLOB PRIMARY KEY, message TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE img_text(
  chat_id TEXT NOT NULL, log_id TEXT NOT NULL, n INTEGER NOT NULL, rev INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY(chat_id, log_id, n)) WITHOUT ROWID;
CREATE TABLE room_src(
  chat_id TEXT NOT NULL, origin INTEGER NOT NULL, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
  held INTEGER NOT NULL, title TEXT NOT NULL, PRIMARY KEY(chat_id, origin)) WITHOUT ROWID;
CREATE TABLE authors(
  author_id TEXT PRIMARY KEY, name TEXT NOT NULL, c_ts INTEGER NOT NULL, c_seq INTEGER NOT NULL,
  c_rank INTEGER NOT NULL, c_key TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE rooms(
  chat_id TEXT PRIMARY KEY, title TEXT NOT NULL, n INTEGER NOT NULL, senders INTEGER NOT NULL,
  first_ts INTEGER, last_ts INTEGER, n_deleted INTEGER NOT NULL, n_gone INTEGER NOT NULL) WITHOUT ROWID;
"""
ROW_COLS = ("ts", "room", "sender", "author_id", "type", "origins", "source", "edited", "deleted", "gone")
SRC = "origin, held, th, deleted, ts, author_id, type, edited, has_text"      # a ksrc row as merge() reads it


def nonzero(v):
    i = as_int(v)
    return i is not None and i != 0


def text_hash(text):
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()


def ts_of(ts_ms, send_at):
    """sendAt in unix seconds when it is a plausible epoch (2001..2286), else 0."""
    if s.is_int(ts_ms) and 1_000_000_000_000 <= ts_ms < 10_000_000_000_000:
        return ts_ms // 1000
    sec = as_int(send_at)
    return sec if sec is not None and 1_000_000_000 <= sec < 10_000_000_000 else 0


def by_name(con, sql, params=()):
    """The rows of sql, read by column name (the writer's connection reads tuples)."""
    cur = con.cursor()
    cur.row_factory = sqlite3.Row
    return cur.execute(sql, params).fetchall()


# ------------------------------------------------------------------------------------------------ fold

def fold(con, rec, seq, st):
    """One ledger record into ksrc and texts (a message), room_src (a room) or img_text (a photo's text)."""
    c = st["counts"]
    if not isinstance(rec, dict):
        c["bad_record"] += 1
        return
    kind, origin, op, rev, key = rec.get("kind"), rec.get("origin"), rec.get("op"), rec.get("rev"), rec.get("key")
    if origin not in (*RANK, IMAGES) or op not in OPS or not s.is_int(rev) or not isinstance(key, str):
        c["bad_record"] += 1
    elif origin == IMAGES:
        fold_img(con, rec, seq, op, rev, key, st)
    elif kind == "msg":
        fold_msg(con, rec, seq, origin, op, rev, key, st)
    elif kind == "room":
        fold_room(con, rec, seq, origin, op, rev, key, st)
    else:
        c["skipped_" + kind if kind in SKIP_KINDS else "skipped_other"] += 1


def mid_of(con, chat_id, log_id):
    """The row id of a message key, its row added on first sight."""
    r = con.execute("SELECT id FROM kakao WHERE chat_id=? AND log_id=?", (chat_id, log_id)).fetchone()
    if r:
        return r[0]
    log_no = int(log_id) if LOG_NO.fullmatch(log_id) and int(log_id) < I64 else 0
    return con.execute("INSERT INTO kakao(chat_id, log_id, log_no) VALUES(?,?,?)", (chat_id, log_id, log_no)).lastrowid


def fold_msg(con, rec, seq, origin, op, rev, key, st):
    c = st["counts"]
    m = MSG_KEY.fullmatch(key)
    if not m:
        c["bad_key"] += 1
        return
    mid, rank = mid_of(con, m[1], s.clean(m[2])), RANK[origin]
    cur = con.execute("SELECT rev, held, th, deleted, ts, author_id, type, edited FROM ksrc WHERE mid=? AND origin=?",
                      (mid, rank)).fetchone()
    if cur is not None and rev <= cur[0]:
        c["stale_rev"] += 1
        return
    _rev, _held, th, deleted, ts, author, typ, edited = cur or (0, 0, None, 0, 0, None, None, 0)
    held = has_text = 0
    if op == "put":
        native, derived = rec.get("native"), rec.get("derived")
        if not isinstance(native, dict):
            c["bad_native"] += 1
            native = {}
        if not isinstance(derived, dict):
            derived = {}
        typ = as_int(native.get("type"))
        if typ is not None and not -I64 <= typ < I64:
            typ = None
        tomb = (typ is not None and typ & DELETE_ALL != 0) or nonzero(native.get("is_encrypt_delete_msg"))
        deleted = int(tomb or nonzero(native.get("deleted")))
        body, text = native.get("message"), None
        if isinstance(body, str):
            if not tomb and body.strip():
                text = s.clean(body)
        elif body is not None and not (isinstance(body, dict) and "$b64" in body):
            c["body_other"] += 1
        ts = ts_of(rec.get("ts_ms"), native.get("sendAt"))
        author = as_str(native.get("authorId"))
        author = s.clean(author) if author else None
        if text is not None:
            h = text_hash(text)
            con.execute("INSERT OR IGNORE INTO texts(h, message) VALUES(?, ?)", (h, text))
            if th is not None and th != h:
                edited = 1
            th, has_text = h, 1
        if origin in NAME_RANK and author is not None:
            name = derived.get("sender")
            if isinstance(name, str):
                name = s.clean(name.strip())
                if name and not name.isdigit():
                    fold_name(con, author, name, (ts, seq, NAME_RANK[origin], key), st)
        held = 1
    elif op == "purged":
        th = None
    con.execute("INSERT OR REPLACE INTO ksrc(mid, origin, rev, seq, held, th, deleted, ts, author_id, type, edited, "
                "has_text) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, rank, rev, seq, held, th, deleted, ts, author, typ, edited, has_text))
    if not st["full"]:
        st["touched"].add(mid)


def fold_img(con, rec, seq, op, rev, key, st):
    m = IMG_KEY.fullmatch(key)
    if not m:
        st["counts"]["bad_key"] += 1
        return
    at = m[1], m[2], int(m[3])
    cur = con.execute("SELECT rev, text FROM img_text WHERE chat_id=? AND log_id=? AND n=?", at).fetchone()
    if cur is not None and rev <= cur[0]:
        st["counts"]["stale_rev"] += 1
        return
    text = cur[1] if cur else ""
    if op == "put":
        native = rec.get("native")
        text = native.get("text") if isinstance(native, dict) else None
        text = s.clean(text.strip()) if isinstance(text, str) else ""
    elif op == "purged":
        text = ""
    con.execute("INSERT OR REPLACE INTO img_text(chat_id, log_id, n, rev, text) VALUES(?,?,?,?,?)", (*at, rev, text))
    if not st["full"]:          # never mid_of(): a row without a message record would show as an empty message
        st["touched"].update(r[0] for r in con.execute("SELECT id FROM kakao WHERE chat_id=? AND log_id=?", at[:2]))


def fold_name(con, author, name, cand, st):
    """The author's name from the newest message that names it: cand is (sendAt, ledger seq, NAME_RANK, key)."""
    r = con.execute("SELECT name, c_ts, c_seq, c_rank, c_key FROM authors WHERE author_id=?", (author,)).fetchone()
    if r is None or cand > tuple(r[1:]):
        con.execute("INSERT OR REPLACE INTO authors(author_id, name, c_ts, c_seq, c_rank, c_key) VALUES(?,?,?,?,?,?)",
                    (author, name) + cand)
        if not st["full"] and (r is None or r[0] != name):
            st["authors_changed"].add(author)


def fold_room(con, rec, seq, origin, op, rev, key, st):
    m = ROOM_KEY.fullmatch(key)
    if not m:
        st["counts"]["bad_key"] += 1
        return
    chat, rank = m[1], RANK[origin]
    cur = con.execute("SELECT rev, title FROM room_src WHERE chat_id=? AND origin=?", (chat, rank)).fetchone()
    if cur is not None and rev <= cur[0]:
        st["counts"]["stale_rev"] += 1
        return
    title = cur[1] if cur else ""
    if op == "put":
        d = rec.get("derived")
        t = d.get("title") if isinstance(d, dict) else None
        title = s.clean(t.strip()) if isinstance(t, str) else ""
    elif op == "purged":
        title = ""
    con.execute("INSERT OR REPLACE INTO room_src(chat_id, origin, rev, seq, held, title) VALUES(?,?,?,?,?,?)",
                (chat, rank, rev, seq, 1 if op == "put" else 0, title))
    if not st["full"]:
        st["title_chats"].add(chat)


# ------------------------------------------------------------------------------------------------ derive

def merge(srcs):
    """A row's fields from the ksrc rows of its key (the rule in the module docstring). Pure."""
    srcs = sorted(srcs, key=lambda r: r["origin"])
    holders = [r for r in srcs if r["held"]]

    def pick(pred):         # the first holder, else the first origin, that has it
        return next((r for group in (holders, srcs) for r in group if pred(r)), None)

    t = next((r for r in holders if r["has_text"]), None) or pick(lambda r: r["th"] is not None)
    w, a = pick(lambda r: r["ts"] > 0), pick(lambda r: r["author_id"] is not None)
    y = pick(lambda r: r["type"] is not None)
    return {"th": t["th"] if t else None, "source": ORIGIN_OF[t["origin"]] if t else "", "ts": w["ts"] if w else 0,
            "author_id": a["author_id"] if a else None, "type": y["type"] if y else None,
            "origins": sum(1 << r["origin"] for r in holders), "edited": int(any(r["edited"] for r in srcs)),
            "deleted": int(any(r["deleted"] for r in srcs)), "gone": int(not holders)}


def best_titles(rows):
    """{chat_id: title} of room_src (chat_id, origin, seq, title) rows: the newest by ledger seq, edb's first within
    one capture."""
    best = {}
    for chat, origin, seq, title in rows:
        k = (seq, -TITLE_RANK.get(origin, 99))
        if chat not in best or k > best[chat][0]:
            best[chat] = (k, title)
    return {chat: title for chat, (_k, title) in best.items()}


def labels(con, preload=False):
    """(author(id), title(chat_id)): the names and room titles as the fold has them now, cached for one pass;
    preload reads them all at once (a rebuild)."""
    names, titles = {}, {}
    if preload:
        names = dict(con.execute("SELECT author_id, name FROM authors"))
        titles = best_titles(con.execute("SELECT chat_id, origin, seq, title FROM room_src WHERE title <> ''"))

    def author(aid):
        if aid is not None and aid not in names and not preload:
            r = con.execute("SELECT name FROM authors WHERE author_id=?", (aid,)).fetchone()
            names[aid] = r[0] if r else ""
        return "" if aid is None else names.get(aid, "")

    def title(chat):
        if chat not in titles and not preload:
            titles[chat] = best_titles(con.execute("SELECT chat_id, origin, seq, title FROM room_src WHERE chat_id=? "
                                                   "AND title <> ''", (chat,))).get(chat, "")
        return titles.get(chat, "")
    return author, title


def write_row(con, mid, d, room, author, old_msg):
    """A row's derived fields; its text and n-grams only when the text changed (old_msg None: a rebuild)."""
    msg = ""
    if d["th"] is not None:
        r = con.execute("SELECT message FROM texts WHERE h=?", (d["th"],)).fetchone()
        msg = r[0] if r else ""
    msg = compose(msg, [t for t, in con.execute(
        "SELECT i.text FROM kakao k JOIN img_text i ON i.chat_id=k.chat_id AND i.log_id=k.log_id "
        "WHERE k.id=? AND i.text!='' ORDER BY i.n", (mid,))])
    vals = (d["ts"], room, author(d["author_id"]), d["author_id"], d["type"], d["origins"], d["source"], d["edited"],
            d["deleted"], d["gone"])
    sets = ", ".join(col + "=?" for col in ROW_COLS)
    if old_msg != msg:
        con.execute(f"UPDATE kakao SET {sets}, message=?, ng=? WHERE id=?", vals + (msg, tx.ng_text(msg), mid))
    else:
        con.execute(f"UPDATE kakao SET {sets} WHERE id=?", vals + (mid,))


def facet(con, chat, title):
    n, senders, first, last = con.execute(
        "SELECT count(*), count(DISTINCT author_id), MIN(CASE WHEN ts > 0 THEN ts END), "
        "MAX(CASE WHEN ts > 0 THEN ts END) FROM kakao WHERE chat_id=? AND deleted=0", (chat,)).fetchone()
    nd, ngone = con.execute("SELECT count(*) - count(NULLIF(deleted, 1)), count(*) - count(NULLIF(gone, 1)) "
                            "FROM kakao WHERE chat_id=?", (chat,)).fetchone()
    con.execute("INSERT OR REPLACE INTO rooms(chat_id, title, n, senders, first_ts, last_ts, n_deleted, n_gone) "
                "VALUES(?,?,?,?,?,?,?,?)", (chat, title, n, senders, first, last, nd, ngone))


def derive(con, st):
    """A catch-up: the rows, labels and facets of what the manifest touched."""
    author, title = labels(con)
    chats = set()
    for mid in sorted(st["touched"]):
        srcs = by_name(con, f"SELECT {SRC} FROM ksrc WHERE mid=?", (mid,))
        chat, old_msg = con.execute("SELECT chat_id, message FROM kakao WHERE id=?", (mid,)).fetchone()
        write_row(con, mid, merge(srcs), title(chat), author, old_msg)
        chats.add(chat)
    for aid in sorted(st["authors_changed"]):
        name = author(aid)
        con.execute("UPDATE kakao SET sender=? WHERE author_id=? AND sender<>?", (name, aid, name))
    for chat in sorted(st["title_chats"]):
        t = title(chat)
        r = con.execute("SELECT title FROM rooms WHERE chat_id=?", (chat,)).fetchone()
        if r is None or r[0] != t:
            con.execute("UPDATE kakao SET room=? WHERE chat_id=? AND room<>?", (t, chat, t))
            chats.add(chat)
    for chat in sorted(chats):
        facet(con, chat, title(chat))
    for k in ("touched", "title_chats", "authors_changed"):
        st[k].clear()


def finish(con):
    author, title = labels(con, preload=True)
    top = con.execute("SELECT coalesce(max(id), 0) FROM kakao").fetchone()[0]
    step = 20_000
    for lo in range(1, top + 1, step):        # bounded batches, read whole before their rows are rewritten
        batch = by_name(con, "SELECT s.mid, k.chat_id, s.origin, s.held, s.th, s.deleted, s.ts, s.author_id, s.type, "
                             "s.edited, s.has_text FROM ksrc s JOIN kakao k ON k.id = s.mid WHERE s.mid >= ? AND "
                             "s.mid < ? ORDER BY s.mid, s.origin", (lo, lo + step))
        for mid, srcs in itertools.groupby(batch, key=lambda r: r["mid"]):
            srcs = list(srcs)
            write_row(con, mid, merge(srcs), title(srcs[0]["chat_id"]), author, None)
    chats = {r[0] for r in con.execute("SELECT DISTINCT chat_id FROM kakao")}
    chats |= {r[0] for r in con.execute("SELECT DISTINCT chat_id FROM room_src")}
    for chat in sorted(chats):
        facet(con, chat, title(chat))


# ------------------------------------------------------------------------------------------------ search

def origin_names(mask):
    return [o for o, r in RANK.items() if mask & (1 << r)]


def type_name(t):
    if t is None:
        return ""
    base = TYPE_NAMES.get(t & ~DELETE_ALL, f"type {t & ~DELETE_ALL}")
    return base + (" (deleted for all)" if t & DELETE_ALL else "")


def rec_key(chat_id, log_id):
    """The record key of a message row (kakao has no key column): what hit() shows and chunk_units() yields."""
    return f"kakao:{chat_id}:msg:{log_id}"


def placeholder(r):
    return "(" + (type_name(r["type"]) or "no type") + ", no text)"


def text_of(r, marks=None, width=None):
    """A message's text, highlighted (marks, width) or flattened, or its placeholder when it has none."""
    if marks is None:
        return s.flat(r["message"]) or placeholder(r)
    return tx.highlight(r["message"], marks, width) if r["message"] else placeholder(r)


def cursor(value, flag):
    """ts.log_no.row -> the sort key; the row id parts rows of one (ts, log_no). The older ts.log_no means every row
    of that pair is past it (row 0 for --before, the largest for --after)."""
    m = CURSOR.fullmatch((value or "").strip())
    if not m or any(g is not None and not -I64 <= int(g) < I64 for g in m.groups()):
        raise s.usage(f"{flag} {value!r}: expected a cursor like 1727758980.12345.678 (printed with each page)")
    row = int(m[3]) if m[3] is not None else 0 if flag == "--before" else I64 - 1
    return int(m[1]), int(m[2]), row


def hit(r, tz, marks, width):
    return {"id": r["id"], "key": rec_key(r["chat_id"], r["log_id"]), "chat_id": r["chat_id"], "log_id": r["log_id"],
            "ts": r["ts"], "date": s.fmt_ts(r["ts"], tz), "room": r["room"], "sender": r["sender"],
            "author_id": r["author_id"], "type": r["type"], "type_name": type_name(r["type"]),
            "origins": origin_names(r["origins"]), "source": r["source"], "deleted": bool(r["deleted"]),
            "gone": bool(r["gone"]), "edited": bool(r["edited"]), "cursor": f"{r['ts']}.{r['log_no']}.{r['id']}",
            "snippet": text_of(r, marks, width), "text": r["message"]}


def context_row(c, a, tz):
    return {"id": c["id"], "log_id": c["log_id"], "ts": c["ts"], "date": s.fmt_ts(c["ts"], tz), "sender": c["sender"],
            "author_id": c["author_id"], "text": s.clip(text_of(c), a.width), "deleted": bool(c["deleted"]),
            "gone": bool(c["gone"])}


def filters(a, where, params):
    s.like_any(where, params, "t.room", a.places, "t.chat_id = ?", str.strip)
    s.like_any(where, params, "t.sender", [a.sender] if a.sender else [], "t.author_id = ?", str.strip)
    return bool(a.places)


def list_rooms(con, a, tz, flt):
    where, params = [], []
    s.like_any(where, params, "title", a.places, "chat_id = ?", str.strip)
    w = (" WHERE " + where[0]) if where else ""
    total = con.execute(f"SELECT count(*) FROM rooms{w}", params).fetchone()[0]
    rows = con.execute(f"SELECT * FROM rooms{w} ORDER BY n DESC, chat_id LIMIT ?", params + [a.limit]).fetchall()
    return {"mode": "list", "total": total, "rows": [
        {"chat_id": r["chat_id"], "label": r["title"] or "(untitled)", "title": r["title"], "n": r["n"],
         "senders": r["senders"], "n_deleted": r["n_deleted"], "n_gone": r["n_gone"],
         **s.day_span(r["first_ts"], r["last_ts"], tz)} for r in rows]}


def chunk_units(con, container):
    """(label, [(key, ts, text, brk)]) of one room for collect: no deleted, empty, system (type 0) or join/leave
    (type 52) rows; a NULL type is kept (unknown, not known-system). The label is the room's title ('' untitled)."""
    rows = con.execute(
        "SELECT chat_id, log_id, ts, sender, author_id, message FROM kakao WHERE chat_id=? AND deleted=0 "
        f"AND message!='' AND (type IS NULL OR (type & {~DELETE_ALL}) NOT IN (0, 52)) ORDER BY ts, log_no, id",
        (container,)).fetchall()
    t = con.execute("SELECT title FROM rooms WHERE chat_id=?", (container,)).fetchone()
    return (t[0] if t else ""), [
        (rec_key(r["chat_id"], r["log_id"]), r["ts"], f"{r['sender'] or r['author_id'] or ''}: {r['message']}", False)
        for r in rows]


APP = {
    "name": "kakaotalk", "origins": (*RANK, IMAGES), "schema": SCHEMA, "table": "kakao",
    "schema_version": "kakao-5", "extractor_version": "kakao-5",        # kakao-5: the text in the photos
    "state": lambda: {"touched": set(), "title_chats": set(), "authors_changed": set()},
    "fold": fold, "derive": derive, "finish": finish,
    "doc": __doc__.split("\n\n")[0], "when": ("ts", 1),
    "sort_cols": ("ts", "log_no", "id"),    # the row id: rows can share (ts, log_no)
    "cap_short": True,                      # most messages are a few words: bm25 put the ones of one word first
    "cursor": cursor, "context_col": "chat_id",
    "fields": ("date", "room", "sender", "text", "deleted", "edited", "gone"),
    "shared": ("room",), "also": ("date", "room", "sender"), "place": "room",
    "groups": {"senders": {"col": "t.author_id", "key": "author_id", "table": "authors", "label": "name",
                           "fallback": "?"},
               "places": {"col": "t.chat_id", "key": "chat_id", "table": "rooms", "label": "title",
                          "untitled": "(untitled)"}},
    "filters": filters, "summary": lambda a, flt: {"room": list(a.places), **s.summary(a, flt)},
    "hit": hit, "context_row": context_row, "list": list_rooms,
    "browse_hint": "give a query, or --in / --sender / --since / --until to browse, or --list",
    "chunk_units": chunk_units,
}
