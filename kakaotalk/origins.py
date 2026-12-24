# -*- coding: utf-8 -*-
"""kakaotalk's capture side: ORIGINS (the capture core's contract, rawlayer/core/capture.py), where its sources are
(resolve: config.json "sources") and the strings its readers put in manifests (WORDS, PATTERNS); the readers are in
readers/.

backup_decrypted: decrypted talk-backup room DBs, <chatId>.sqlite (static), one container each, titled and named by
the backup's own client databases through the manifest and the sibling TalkUserDB.sqlite (readers/out.py).
edb: the PC client's encrypted room DBs, chat_data/chatLogs_<chatId>.edb (SPEC 10.3, 10.4), one container each: a room
that does not read completely is routine (no key yet, rekeyed, mid-write), so missing keys go through pending -> absent
behind the shrink guard. A room whose file the client made anew is a new container, and what only the old file held
stays as it was recorded. The keys come from the keystore, and what it lacks from the client's own store by the
installed root. The client's own chat-list and user databases beside the rooms title the rooms and name the senders
(readers/edb.py; pycryptodome is imported only when edb is read).
Every origin keys messages the same way (kakao:<chatId>:msg:<logId>), so a message seen by several of them can be
matched across origins. Both fold schema_base into state.sqlite, edb also edb_salt (kakaotalk/state.py).
kk_image_text: the text of the messages' photos, kakao:<chatId>:imgtext:<logId>:<n>, from the store
`manage.py images kakaotalk` writes (appkit/images.py)."""
from pathlib import Path

from appkit import images
from rawlayer.capture import fsio
from rawlayer.core.capture import Guard, Policy

from . import state as kstate
from .readers import out


def resolve(cfg):
    s = cfg.sources
    return {"backup_decrypted": Path(s["backup_decrypted"]), "keystore": Path(s["keystore"]),
            "edb_dir": Path(s["kakao_user_dir"]) / "chat_data"}


WORDS = (
    # room-DB tables (container facts "tables")
    "chatLogs", "chatLogHistory", "chatLogMeta", "chatLog_attachment", "chatLogDrafts", "chatLogOutdated",
    "chatLogTagMapping", "chatLogTagRevision", "chatLogMetaPendingRestoreRanges",
    # edb WAL facts
    "frames_total", "frames_valid", "frames_applied", "commits", "zero_filled", "bad_header",
    # notes
    "ts_out_of_range", "pk_bad", "no_pk", "missing_table", "not_room", "count_mismatch", "quick_check",
    "gate_header", "main_not_page_multiple", "sidecar_left", "room_gone", "titled", "named",
)

PATTERNS = (
    r"^kakao:[0-9]+(:[a-z]+(:-?[0-9]+)+)?$",                                     # key (manifest pending lists)
    r"^kakao:[0-9]+@(chatLogs|chatLogHistory|chatLogMeta|chatLog_attachment)$",  # room-DB schema key (Q10)
    r"^t_[0-9a-f]{8}$",                                                          # hashed table name
)


def read_edb(ctx):
    from .readers import edb  # noqa: PLC0415 -- pycryptodome is needed only when edb is read
    return edb.edb_containers(ctx)


def edb_peak(inputs):
    """Two copies of the largest room (main + WAL): the image and its plaintext temp file."""
    room = 0
    d = Path(inputs.edb_dir)
    if d.is_dir():
        for p in d.iterdir():
            if p.name.startswith("chatLogs_") and p.name.endswith(".edb"):
                room = max(room, fsio.size(p) + fsio.size(p.with_name(p.name + "-wal")))
    return 2 * room


KINDS = ("schema", "msg", "room", "hist", "meta", "attachment")
SCHEMA_BASE = kstate.SCHEMA_BASE + (kstate.apply_schema_base,)

ORIGINS = {
    "backup_decrypted": Policy(read=out.backup_containers, kinds=KINDS, day_kinds=("msg",), tables=(SCHEMA_BASE,)),
    "edb": Policy(read=read_edb, kinds=KINDS, day_kinds=("msg",), guard=Guard(0.9, 50, 0.01),
                  fail=("unreadable", "unstable", "rekeyed", "no_key"),
                  tables=(SCHEMA_BASE, kstate.EDB_SALT + (kstate.apply_edb_salt,)), peak=edb_peak),
    "kk_image_text": Policy(read=images.reader, kinds=(images.KIND,)),
}
