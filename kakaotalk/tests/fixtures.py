# -*- coding: utf-8 -*-
"""Synthetic kakaotalk inputs: backup room DBs, a producer manifest, a Fixture of input paths and a data root."""
import json
import sqlite3
import tempfile
from pathlib import Path

from rawlayer.capture import paths

BIG = 2 ** 53 + 1          # a logId that a float would round
T0 = 1_600_000_000
TEST_PARENT = tempfile.gettempdir()
paths.DATA_PARENT = Path(TEST_PARENT)    # Config refuses a data root outside DATA_PARENT (SPEC 10.1)

ROOM_DDL = """
CREATE TABLE chatLogs(logId INTEGER PRIMARY KEY, chatId INTEGER, type INTEGER, authorId INTEGER,
  message TEXT, attachment TEXT, sendAt INTEGER, deleted INTEGER, prevLogId INTEGER);
CREATE TABLE chatLogHistory(logId INTEGER, revision INTEGER, message TEXT, PRIMARY KEY(logId, revision));
CREATE TABLE chatLogMeta(logId INTEGER, revision INTEGER, type INTEGER, content TEXT, extra TEXT,
  PRIMARY KEY(logId, type));
CREATE TABLE chatLog_attachment(logId INTEGER PRIMARY KEY, attach_fullData BLOB);
CREATE TABLE chatLogDrafts(chatId INTEGER PRIMARY KEY, draft TEXT);
"""
USER_DDL = "CREATE TABLE talkUser(userId INTEGER PRIMARY KEY, type INTEGER, nickName TEXT, friendNickName TEXT);"


def _db(path, ddl, rows_by_table):
    con = sqlite3.connect(path)
    con.executescript(ddl)
    for table, rows in rows_by_table.items():
        if rows:
            con.executemany(f'INSERT INTO "{table}" VALUES ({",".join("?" * len(rows[0]))})', rows)
    con.commit()
    con.close()


def make_room(path, chat, n=3, extra_rows=(), hist=(), meta=(), att=()):
    rows = [(i, chat, 1, 7, f"m{chat}-{i}", None, T0 + i * 3600, 0, i - 1 if i > 1 else 0)
            for i in range(1, n + 1)] + list(extra_rows)
    _db(path, ROOM_DDL, {"chatLogs": rows, "chatLogHistory": list(hist), "chatLogMeta": list(meta),
                         "chatLog_attachment": list(att), "chatLogDrafts": [(chat, "secret draft")]})
    return rows


def make_user_db(path, names):
    Path(path).unlink(missing_ok=True)
    _db(path, USER_DDL, {"talkUser": [(u, 0, nick, friend) for u, (nick, friend) in sorted(names.items())]})


class Fixture:
    def __init__(self):
        self.base = Path(tempfile.mkdtemp(prefix="llmw-"))
        self.backup = self.base / "in" / "backup_decrypted"
        self.user_dir = self.base / "in" / "kakao_user"
        self.keystore = self.base / "in" / "keys" / "keystore.json"
        self.data_root = self.base / "data"
        for d in (self.backup, self.user_dir / "chat_data", self.keystore.parent, self.data_root):
            d.mkdir(parents=True)
        self.keystore.write_text("{}", encoding="utf-8")
        self.config_path = self.base / "config.json"
        self.config_path.write_text(json.dumps({"v": 1, "impl": "claude", "data_root": str(self.data_root), "sources": {
            "backup_decrypted": str(self.backup), "kakao_user_dir": str(self.user_dir),
            "keystore": str(self.keystore)}}), encoding="utf-8")

    def standard(self):
        r101 = make_room(self.backup / "101.sqlite", 101, 3,
                         hist=[(1, 1, "old")], meta=[(2, 0, 3, "c", None)], att=[(3, b"\x00\x01")])
        r102 = make_room(self.backup / "102.sqlite", 102, 2,
                         extra_rows=[(BIG, 102, 1, 7, b"\xffbin", None, T0 + 99, 0, 2)])
        make_user_db(self.backup / "TalkUserDB.sqlite", {7: ("Beta", None)})
        entries = [{"chatId": c, "rows": len(r), "from": "a", "to": "b", "title": t}
                   for c, r, t in (("101", r101, "r"), ("102", r102, "r2"))]
        (self.backup / "_manifest.json").write_text(json.dumps({"decrypted": entries, "updated": "x"}), encoding="utf-8")
        return self
