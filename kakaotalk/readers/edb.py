# -*- coding: utf-8 -*-
"""edb (SPEC 10.3, 10.4): KakaoTalk chatLogs_<chatId>.edb, decrypted clean-room.

Pages are AES-256-CBC with a raw 32-byte key, one IV per page in the reserved area; page 1 keeps its first 16
bytes (the salt) in clear. The WAL is applied up to its last valid commit frame, checking the cumulative frame
checksums over the stored (encrypted) bytes. The plaintext image only exists in raw/.work/<run>/ and is removed
as soon as the room is dumped.

A room's container is its file. A file the client made anew has another salt: it is a container of its own (edb_sid),
so what only the old file held stays recorded under the old one, as for a room whose file is gone, neither absent nor
counted by the shrink guard. A message that both files hold as it is stays under the old container too, and is not
marked absent when it goes from the new file later.

A database's key is the keystore's. Where that has none that opens the file, it is the DEK that the root installed by
setup unwraps from the client's own store, in memory only: a room made after the last setup --provision is read too.

Room titles come from the client's chat-list database (chatListInfo.edb), read best-effort and only its
title-bearing columns, so a room record changes only when its title does."""
import functools
import hashlib
import json
import re
import secrets
import sqlite3
import struct
import time
from pathlib import Path

from Crypto.Cipher import AES

from rawlayer.capture import canon, fsio
from rawlayer.core.capture import Failed

from . import dumper
from .. import keychain, keystore, provision, roomlist
from ..state import base_for, edb_salt

PAGE = 4096
RESERVE = 80
CT_END = PAGE - RESERVE            # 4016
IV_END = CT_END + 16               # 4032
FRAME = 24 + PAGE
SQLITE_MAGIC = b"SQLite format 3\x00"
WAL_MAGICS = (0x377F0682, 0x377F0683)
_FILE = re.compile(r"^chatLogs_([0-9]+)\.edb$")
LIST_FILE = "chatListInfo.edb"
LIST_REL = "chat_data\\" + LIST_FILE
ATTEMPTS = 3


# ---------------------------------------------------------------- keys

def read_keystore(path):
    """The keystore file parsed once per capture; the shape check every reader of it relies on."""
    d = json.loads(fsio.read_shared(path))
    if not isinstance(d, dict):
        raise ValueError("keystore shape")
    return d


def kept_key(d, rel):
    """A database's key from the parsed keystore, or None: a bad entry makes its own room no_key, not the origin error.
    Keys never leave this process."""
    e = d.get(rel)
    if not isinstance(e, dict) or e.get("header_ok") is not True:
        return None
    try:
        k = bytes.fromhex(e.get("key_hex") or "")
    except (ValueError, TypeError):
        return None
    return k if len(k) == 32 else None


def unwrapper(data_root, user_dir):
    """relpath -> the DEK that the installed root unwraps from the client's store, or None. Root and store are read when
    the first one is asked for."""
    @functools.cache
    def installed():
        root, file = keychain.read_root_hex(provision.root_path(data_root)), provision.store_file(user_dir)
        if root is not None and file is not None:
            try:
                return root, keystore.load_store(file)
            except Exception:  # noqa: BLE001 -- torn or of another shape: the parser has no one error for that
                pass
        return None, {"map": {}}

    def dek(rel):
        root, store = installed()
        if rel not in store["map"]:
            return None
        try:
            key = keychain.derive_dek(root, store, rel)
        except ValueError:
            return None
        return key if len(key) == keychain.DEK_BYTES else None
    return dek


def file_key(kept, unwrap, rel, page):
    """The key of the database that begins with this page: the keystore's, or the store's when only that opens it."""
    key = kept_key(kept, rel)
    if page and (key is None or not opens(key, page)):
        other = unwrap(rel)
        if other is not None and opens(other, page):
            return other
    return key


def _read_db(main_path, wal_path, key, work_dir, read):
    """read(connection) over the decrypted image of a client database, or {} when it does not read: the shared
    best-effort path of the chat list and the user database."""
    try:
        main, wal, _st = stable_read(main_path, wal_path)
        img, _facts = build_image(key, main, wal)
        del main, wal
        if img is None or not header_ok(img):
            return {}
        tmp = Path(work_dir) / (secrets.token_hex(8) + ".sqlite")
        try:
            tmp.write_bytes(img)
            del img
            con = fsio.connect_ro(tmp, immutable=True)
            try:
                return read(con)
            finally:
                con.close()
        finally:
            fsio.remove_file(tmp)
            for suf in ("-wal", "-shm", "-journal"):
                fsio.remove_file(tmp.with_name(tmp.name + suf))
    except (Failed, sqlite3.Error, OSError, ValueError):
        return {}


USERS_FILE = "TalkUserDB.edb"   # at the user directory's root; the store wraps it under that name


def edb_sid(chat, salt=None):
    """The container id of a room's file; `salt`: of one the client made anew, by its salt_fp."""
    return canon.source_id(f"chat_data/chatLogs_{chat}.edb" + (f":{salt}" if salt else ""))


def salt_fp(main):
    """The fingerprint of the salt a file begins with."""
    return hashlib.sha256(main[:16]).hexdigest()[:16]


def first_page(path):
    """The first page of a database file, b"" when it cannot be read now."""
    try:
        return fsio.read_shared(path, limit=PAGE)
    except OSError:
        return b""


def opens(key, page):
    """Whether the key opens the file that begins with this page."""
    return len(page) == PAGE and header_ok(decrypt_page(key, page, True))


# ---------------------------------------------------------------- pages and WAL

def decrypt_page(key, page, first):
    iv = page[CT_END:IV_END]
    if first:
        return SQLITE_MAGIC + AES.new(key, AES.MODE_CBC, iv).decrypt(page[16:CT_END]) + bytes(RESERVE)
    return AES.new(key, AES.MODE_CBC, iv).decrypt(page[:CT_END]) + bytes(RESERVE)


def wal_cksum(data, s0, s1, big_endian):
    for x0, x1 in struct.iter_unpack(">II" if big_endian else "<II", data):
        s0 = (s0 + x0 + s1) & 0xFFFFFFFF
        s1 = (s1 + x1 + s0) & 0xFFFFFFFF
    return s0, s1


def read_wal(wal):
    """-> (facts, frames to apply [(pgno, encrypted page)], commit_size or None)."""
    facts = {"state": "none", "frames_total": 0, "frames_valid": 0, "frames_applied": 0, "commits": 0,
             "zero_filled": 0}
    if not wal:
        return facts, [], None
    facts["frames_total"] = max(0, (len(wal) - 32) // FRAME)
    if len(wal) < 32:
        facts["state"] = "bad_header"
        return facts, [], None
    magic, _fmt, psize, _ckpt, salt1, salt2, c1, c2 = struct.unpack(">8I", wal[:32])
    big = (magic & 1) == 1
    if magic not in WAL_MAGICS or psize != PAGE or wal_cksum(wal[:24], 0, 0, big) != (c1, c2):
        facts["state"] = "bad_header"
        return facts, [], None
    facts["state"] = "ok"
    s0, s1 = c1, c2
    valid = []
    last_commit = -1
    off = 32
    while off + FRAME <= len(wal):
        fh = wal[off:off + 24]
        pg = wal[off + 24:off + FRAME]
        pgno, commit, fs1, fs2, fc1, fc2 = struct.unpack(">6I", fh)
        if (fs1, fs2) != (salt1, salt2) or pgno < 1:
            break
        s0, s1 = wal_cksum(fh[:8], s0, s1, big)
        s0, s1 = wal_cksum(pg, s0, s1, big)
        if (s0, s1) != (fc1, fc2):
            break
        valid.append((pgno, commit, pg))
        if commit:
            last_commit = len(valid) - 1
        off += FRAME
    applied = valid[:last_commit + 1]
    facts["frames_valid"] = len(valid)
    facts["frames_applied"] = len(applied)
    facts["commits"] = sum(1 for _p, c, _g in applied if c)
    return facts, [(p, g) for p, _c, g in applied], (applied[-1][1] if applied else None)


def build_image(key, main, wal):
    """-> (plaintext image bytes or None when pages had to be zero-filled, wal facts).
    Raises Failed('unreadable', ...) when main is not whole pages."""
    if len(main) == 0 or len(main) % PAGE:
        raise Failed("unreadable", "main_not_page_multiple")
    facts, frames, commit_size = read_wal(wal)
    n_main = len(main) // PAGE
    latest = {}
    for pgno, pg in frames:
        latest[pgno] = pg                      # a later frame for the same page wins
    n = commit_size if commit_size else n_main
    out = []
    for i in range(1, n + 1):
        enc = latest.get(i)
        if enc is None:
            if i > n_main:
                facts["zero_filled"] += 1
                out.append(bytes(PAGE))
                continue
            enc = main[(i - 1) * PAGE:i * PAGE]
        out.append(decrypt_page(key, enc, i == 1))
    if facts["zero_filled"]:
        return None, facts
    return b"".join(out), facts


def header_ok(img):
    return len(img) >= 100 and img[16:18] == b"\x10\x00" and img[20] == RESERVE and img[21:24] == b"\x40\x20\x20"


# ---------------------------------------------------------------- stable read

def _wal_head(p):
    try:
        return fsio.read_shared(p, limit=32)
    except FileNotFoundError:
        return None


RETRY_SLEEP = 0.5


def attempts():
    """The tries at a file that the client may be writing, with a pause before each but the first."""
    for n in range(ATTEMPTS):
        if n:
            time.sleep(RETRY_SLEEP)
        yield n


def stable_read(main_p, wal_p):
    for _ in attempts():
        before = (fsio.snap(main_p), fsio.snap(wal_p), _wal_head(wal_p))
        main = fsio.read_shared(main_p)
        try:
            wal = fsio.read_shared(wal_p)
        except FileNotFoundError:
            wal = None
        after = (fsio.snap(main_p), fsio.snap(wal_p), _wal_head(wal_p))
        sizes_ok = before[0] is not None and len(main) == before[0][0] and \
            ((wal is None and before[1] is None) or (wal is not None and before[1] is not None
                                                     and len(wal) == before[1][0]))
        if before == after and sizes_ok:
            return main, wal, before
    raise Failed("unstable", "unstable")


# ---------------------------------------------------------------- containers

def edb_containers(ctx):
    d = Path(ctx.inputs.edb_dir)
    kept = read_keystore(ctx.inputs.keystore)

    def read(path, rel, what):
        for _ in attempts():        # each reads the store anew; a room gets one, as there can be many that no key opens
            page = first_page(path)
            key = file_key(kept, unwrapper(ctx.cfg.data_root, d.parent), rel, page)
            if not page or key is not None and opens(key, page):
                break
        return _read_db(path, fsio.suffixed(path, "-wal"), key, ctx.work_dir, what) if key is not None else {}
    # best-effort: the chat list only titles the rooms and the user database (nickName; the owner's own alias only
    # where the account has none) only names senders, so a missing key or an unreadable file is never an error
    notes = ctx.notes
    if titles := read(d / LIST_FILE, LIST_REL, roomlist.chat_titles):
        notes["titled"] = len(titles)
    if names := read(d.parent / USERS_FILE, USERS_FILE, roomlist.user_names):
        notes["named"] = len(names)
    out = []
    key_of = functools.partial(file_key, kept, unwrapper(ctx.cfg.data_root, d.parent))
    rooms = dict(ctx.state.execute("SELECT key, src FROM heads WHERE origin='edb' AND kind='room' AND op='put'"))
    present = set()
    for name in sorted(p.name for p in d.iterdir()):  # no chat_data directory is a broken input (origin error)
        if not name.endswith(".edb"):
            continue
        m = _FILE.fullmatch(name)
        if not m:
            notes["not_room"] += 1
            continue
        chat = m.group(1)
        present.add(f"kakao:{chat}")
        page = first_page(d / name)
        out.append(_room(ctx, d, name, chat, key_of("chat_data\\" + name, page), page, rooms.get(f"kakao:{chat}"),
                         titles.get(chat), names))
    gone = len(rooms.keys() - present)
    if gone:
        notes["room_gone"] += gone
    return out


def _room(ctx, d, name, chat, key, page, src=None, title=None, names=None):
    """The container of a room's file, which begins with `page`; `src`: the one that its record in state names."""
    main_p = d / name
    wal_p = d / (name + "-wal")
    c = {"sid": src or edb_sid(chat), "status": "clean", "asof": None, "facts": {}}
    if key is None:
        c["status"] = "no_key"
        return c
    prev, salt = edb_salt(ctx.state, chat), salt_fp(page)
    anew = src is not None and salt != prev
    if anew and opens(key, page):
        c["sid"] = edb_sid(chat, salt)
    held = {"con": None, "tmp": None}

    def it():
        main, wal, st = stable_read(main_p, wal_p)
        c["asof"] = max(int(st[0][1] // 1_000_000_000), int(st[1][1] // 1_000_000_000) if st[1] else 0)
        if salt_fp(main) != salt:           # replaced since the core took the sid
            raise Failed("unstable", "unstable")
        img, wal_facts = build_image(key, main, wal)
        del main, wal
        c["facts"]["wal"] = wal_facts
        if img is None:
            raise Failed("unreadable", "zero_filled")
        if not header_ok(img):
            if prev is not None and prev != salt:
                raise Failed("rekeyed", "gate_header")
            raise Failed("unreadable", "gate_header")
        if anew and c["sid"] != edb_sid(chat, salt):    # its first page was half written when the core took the sid
            raise Failed("unstable", "unstable")
        if wal_facts["state"] == "bad_header":
            c["status"] = "partial"
        tmp = Path(ctx.work_dir) / (secrets.token_hex(8) + ".sqlite")
        held["tmp"] = tmp
        tmp.write_bytes(img)
        del img
        con = fsio.connect_ro(tmp, immutable=True)
        held["con"] = con
        if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise Failed("unreadable", "quick_check")
        tables = c["facts"]["tables"] = dumper.table_counts(con)
        native = {"chatId": chat, "salt_fp": salt}
        if c["sid"] != edb_sid(chat):
            native["made_anew"] = True      # never the record of the default container, whose src would stay
        yield "room", f"kakao:{chat}", native, {"title": title} if title else {}, None
        # the image is a private file written once above: the counts taken before the room record still hold
        yield from dumper.iter_room_obs(con, chat, base_for(ctx, "edb"), ctx.notes, names=names, counts=tables)
        # immutable=1 never writes beside the image; a sidecar means it was not read as one frozen file
        if any(tmp.with_name(tmp.name + suf).exists() for suf in ("-wal", "-shm", "-journal")):
            raise Failed("unreadable", "sidecar_left")

    def cleanup():
        c["rows"].close()       # rows the core stopped reading (dup_key) keep the image open until closed
        if held["con"] is not None:
            held["con"].close()
        tmp = held["tmp"]
        if tmp is not None:
            fsio.remove_file(tmp)
            for suf in ("-wal", "-shm", "-journal"):        # counted in it() (room -> unreadable)
                fsio.remove_file(tmp.with_name(tmp.name + suf))

    c["rows"], c["cleanup"] = it(), cleanup
    return c
