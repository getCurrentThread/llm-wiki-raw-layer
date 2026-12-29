# -*- coding: utf-8 -*-
"""Synthetic edb files: a real SQLite DB (80 reserved bytes per page) and its WAL, encrypted SQLCipher-4 raw-key style,
WAL checksums recomputed. A test that needs one is skipped off Windows, where KakaoTalk is not captured: the
reserve-bytes control needs a Windows sqlite3.dll."""
import ctypes
import hashlib
import json
import os
import sqlite3
import struct
import sys
import unittest
from pathlib import Path

from Crypto.Cipher import AES

PAGE, RESERVE = 4096, 80
CT_END = PAGE - RESERVE
T0 = 1_600_000_000
EDB_DDL = """
CREATE TABLE chatLogs(logId INTEGER PRIMARY KEY, chatId INTEGER, type INTEGER, authorId INTEGER,
  message TEXT, sendAt INTEGER, deleted INTEGER, prevLogId INTEGER, prev_msg_missing INTEGER,
  next_msg_missing INTEGER, revision INTEGER);
CREATE TABLE chatLogHistory(logId INTEGER, revision INTEGER, message TEXT, PRIMARY KEY(logId, revision));
CREATE TABLE chatLogDrafts(chatId INTEGER PRIMARY KEY, draft TEXT);
"""
INSERT_LOG = "INSERT OR REPLACE INTO chatLogs VALUES (?,?,?,?,?,?,?,?,?,?,?)"


def key_for(n):
    return hashlib.sha256(b"test-key-%d" % n).digest()


def msg(chat, lid, text=None):
    return (lid, chat, 1, 7, text or f"e{chat}-{lid}", T0 + lid * 60, 0, max(lid - 1, 0), 0, 0, 0)


def sidecar(path, suffix):
    return path.with_name(path.name + suffix)


def reserve_db(path):
    """An empty one-page database whose header asks for 80 reserved bytes per page."""
    if os.name != "nt":
        raise unittest.SkipTest("the encrypted fixture needs a Windows sqlite3.dll")
    path.unlink(missing_ok=True)
    lib = next(ctypes.CDLL(d / "sqlite3.dll") for d in (Path(sys.base_prefix) / "DLLs", Path(sys.executable).parent / "DLLs")
               if (d / "sqlite3.dll").exists())
    lib.sqlite3_open_v2.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_char_p]
    lib.sqlite3_file_control.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
    lib.sqlite3_exec.argtypes = [ctypes.c_void_p, ctypes.c_char_p] + [ctypes.c_void_p] * 3
    db = ctypes.c_void_p()
    assert lib.sqlite3_open_v2(str(path).encode("utf-8"), ctypes.byref(db), 0x2 | 0x4, None) == 0
    lib.sqlite3_file_control(db, b"main", 38, ctypes.byref(ctypes.c_int(RESERVE)))    # SQLITE_FCNTL_RESERVE_BYTES
    rc = lib.sqlite3_exec(db, b"PRAGMA page_size=4096; PRAGMA user_version=1;", None, None, None)
    lib.sqlite3_close(ctypes.c_void_p(db.value))
    assert rc == 0 and path.read_bytes()[20] == RESERVE


class PlainRoom:
    """A plaintext WAL-mode room DB; snapshot() returns (main, wal) bytes as on disk while the writer is open."""

    def __init__(self, path, rows, hist=()):
        self.path = Path(path)
        reserve_db(self.path)
        self.con = sqlite3.connect(self.path, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA wal_autocheckpoint=0")
        self.con.executescript(EDB_DDL)
        self.add(rows, hist)
        self.con.execute("INSERT INTO chatLogDrafts VALUES (1, 'secret draft')")
        self.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def add(self, rows, hist=()):
        self.con.execute("BEGIN")
        self.con.executemany(INSERT_LOG, rows)
        self.con.executemany("INSERT INTO chatLogHistory VALUES (?,?,?)", hist)
        self.con.execute("COMMIT")

    def snapshot(self):
        w = sidecar(self.path, "-wal")
        return self.path.read_bytes(), (w.read_bytes() if w.exists() else b"")

    def close(self):
        self.con.close()


def enc_page(key, salt, pgno, plain):
    iv = hashlib.sha256(key + struct.pack(">I", pgno) + plain).digest()[:16]
    tail = hashlib.sha256(iv).digest() * 2           # the rest of the reserved area (HMAC slot), unused
    if pgno == 1:
        return salt + AES.new(key, AES.MODE_CBC, iv).encrypt(plain[16:CT_END]) + iv + tail
    return AES.new(key, AES.MODE_CBC, iv).encrypt(plain[:CT_END]) + iv + tail


def enc_main(key, salt, main):
    return b"".join(enc_page(key, salt, i // PAGE + 1, main[i:i + PAGE]) for i in range(0, len(main), PAGE))


def cksum(data, s0, s1, big):
    for x0, x1 in struct.iter_unpack(">II" if big else "<II", data):
        s0 = (s0 + x0 + s1) & 0xFFFFFFFF
        s1 = (s1 + x1 + s0) & 0xFFFFFFFF
    return s0, s1


def wal_frames(wal):
    """Plain WAL -> (header fields, [(pgno, commit, page)]), unchecked."""
    out = []
    for off in range(32, len(wal) - 24 - PAGE + 1, 24 + PAGE):
        pgno, commit = struct.unpack(">II", wal[off:off + 8])
        out.append((pgno, commit, wal[off + 24:off + 24 + PAGE]))
    return struct.unpack(">8I", wal[:32]), out


def build_wal(frames, magic=0x377F0682, salts=(0x11111111, 0x22222222), frame_salts=None):
    """[(pgno, commit, stored page)] -> WAL bytes with valid checksums (frame_salts: per-frame salts of an old generation)."""
    big = (magic & 1) == 1
    hdr = struct.pack(">6I", magic, 3007000, PAGE, 0, salts[0], salts[1])
    s0, s1 = cksum(hdr, 0, 0, big)
    out = [hdr, struct.pack(">II", s0, s1)]
    for i, (pgno, commit, page) in enumerate(frames):
        fs = frame_salts[i] if frame_salts and frame_salts[i] else salts
        h8 = struct.pack(">II", pgno, commit)
        s0, s1 = cksum(page, *cksum(h8, s0, s1, big), big)
        out.append(h8 + struct.pack(">4I", fs[0], fs[1], s0, s1) + page)
    return b"".join(out)


def enc_wal(key, salt, wal):
    if not wal:
        return b""
    hdr, frames = wal_frames(wal)
    return build_wal([(p, c, enc_page(key, salt, p, pg)) for p, c, pg in frames], magic=hdr[0], salts=(hdr[4], hdr[5]))


def write_edb(chat_dir, chat, main_enc, wal_enc=b""):
    p = Path(chat_dir) / f"chatLogs_{chat}.edb"
    p.write_bytes(main_enc)
    sidecar(p, "-wal").unlink(missing_ok=True)
    if wal_enc:
        sidecar(p, "-wal").write_bytes(wal_enc)


def place_db(path, sql, key):
    """Another database of the client, made by `sql`, encrypted in its place."""
    path = Path(path)
    reserve_db(path)
    con = sqlite3.connect(path, isolation_level=None)
    con.executescript(sql)
    con.close()
    path.write_bytes(enc_main(key, hashlib.sha256(path.name.encode()).digest()[:16], path.read_bytes()))


def write_keystore(path, keys):
    d = {f"chat_data\\chatLogs_{c}.edb": {"chatId": int(c), "key_hex": k.hex(), "header_ok": True} for c, k in keys.items()}
    Path(path).write_text(json.dumps(d), encoding="utf-8")


def place_room(fx, chat, rows, key, salt=None, hist=(), wal_rows=None, attachments=None):
    """A plaintext room (rows in main, wal_rows one more transaction left in the WAL), encrypted into fx's chat_data.
    attachments {logId: text}: the client's column of that name, as it spells it."""
    salt = salt or hashlib.sha256(b"salt-%d" % chat).digest()[:16]
    (Path(fx.base) / "plain").mkdir(exist_ok=True)
    pr = PlainRoom(Path(fx.base) / "plain" / f"{chat}.sqlite", rows, hist)
    if wal_rows:
        pr.add(wal_rows)
    if attachments:
        pr.con.execute("ALTER TABLE chatLogs ADD COLUMN attachement TEXT")
        pr.con.executemany("UPDATE chatLogs SET attachement=? WHERE logId=?", [(a, i) for i, a in attachments.items()])
    main, wal = pr.snapshot()
    write_edb(Path(fx.user_dir) / "chat_data", chat, enc_main(key, salt, main), enc_wal(key, salt, wal))
    pr.close()
