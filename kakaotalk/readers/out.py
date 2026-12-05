# -*- coding: utf-8 -*-
"""backup_decrypted: decrypted room DBs (<chatId>.sqlite beside a _manifest.json), read as static files (SPEC 7.3,
10.2). The manifest entries become each room record's derived fields (rows, from, to and a title when there is one);
the sibling TalkUserDB.sqlite names the senders, and a message whose author it does not name carries only the
authorId, never an error."""
import json
import re
import sqlite3
from pathlib import Path

from rawlayer.capture import canon, fsio

from . import dumper
from .. import roomlist
from ..state import base_for

_DIGITS = re.compile(r"^[0-9]+$")


def _read_manifest(root):
    p = root / "_manifest.json"
    try:
        d = json.loads(fsio.read_shared(p))
    except (OSError, ValueError):
        return {}
    out = {}
    for e in d.get("decrypted", []) or []:
        if isinstance(e, dict) and "chatId" in e:
            out[str(e["chatId"])] = {k: v for k, v in e.items() if k != "chatId"}
    return out


def _names_of(root):
    """{str(authorId): name} from the backup's decrypted user database, or None when there is none."""
    p = Path(root) / "TalkUserDB.sqlite"
    if not p.exists():
        return None
    try:
        con = fsio.connect_ro(p, immutable=True)
        try:
            return roomlist.user_names(con)
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return None


def backup_containers(ctx):
    root = Path(ctx.inputs.backup_decrypted)
    man = _read_manifest(root)
    names = _names_of(root)
    out = []
    not_room = 0
    present = set()
    for name in sorted(p.name for p in root.iterdir()):
        if not name.endswith(".sqlite"):
            continue
        chat_id = name[:-len(".sqlite")]
        if not _DIGITS.fullmatch(chat_id):
            not_room += 1
            continue
        present.add(chat_id)
        out.append(_room_container(ctx, root, name, chat_id, man.get(chat_id), names))
    ctx.notes["not_room"] += not_room
    # SPEC 8.3: a room file that is gone -> no records, note room_gone (C1 reports it)
    before = {k[len("kakao:"):] for (k,) in ctx.state.execute(
        "SELECT key FROM heads WHERE origin='backup_decrypted' AND kind='room' AND op='put'")}
    gone = len(before - present)
    if gone:
        ctx.notes["room_gone"] += gone
    return out


def _room_container(ctx, root, name, chat_id, man_entry, names=None):
    path = root / name
    c = {"sid": canon.source_id(name), "status": "ok", "asof": fsio.mtime_s(path), "facts": {}}
    state = {"con": None}

    def it():
        con = fsio.connect_ro(path, immutable=True)
        state["con"] = con
        tables = c["facts"]["tables"] = dumper.table_counts(con)
        yield "room", f"kakao:{chat_id}", {"chatId": chat_id}, dict(man_entry or {}), None
        yield from dumper.iter_room_obs(con, chat_id, base_for(ctx, "backup_decrypted"), ctx.notes, counts=tables,
                                        names=names)

    def cleanup():
        c["rows"].close()       # rows the core stopped reading (dup_key) keep the file open until closed
        if state["con"] is not None:
            state["con"].close()

    c["rows"], c["cleanup"] = it(), cleanup
    return c
