# -*- coding: utf-8 -*-
"""kakaotalk's own key derivation: the RFC vectors of keychain.py / keystore.py and the derive -> capture path (a
synthetic appstate.dat wrapping the keys of synthetic rooms), the keys a capture unwraps itself, and
provision.fill_defaults. Not covered, on purpose: the setup command end to end, the memory scan's
process reading."""
import contextlib
import gzip
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from Crypto.Cipher import AES

from rawlayer.capture import canon, fsio
from kakaotalk import keychain, keystore, provision, wincrypt
from kakaotalk.readers import edb as src_kakao_edb
from kakaotalk.tests import edbfix as E
from kakaotalk.tests.fixtures import Fixture
from tests.core import appfix as h

ROOT = bytes(range(0x40, 0x60))
SALT = bytes(range(32))
SCAN_CASES = 200


def _cbor_enc(v):
    """The subset load_store reads: dicts, arrays, byte/text strings (below 256 bytes)."""
    def head(major, n):
        return bytes([major | n]) if n < 24 else bytes([major | 24, n])
    if isinstance(v, dict):
        return head(0xA0, len(v)) + b"".join(_cbor_enc(k) + _cbor_enc(x) for k, x in v.items())
    if isinstance(v, list):
        return head(0x80, len(v)) + b"".join(_cbor_enc(x) for x in v)
    if isinstance(v, bytes):
        return head(0x40, len(v)) + v
    if isinstance(v, str):
        return head(0x60, len(v)) + v.encode("latin1")
    raise TypeError(type(v))


def aes_kw_wrap(kek, key):
    """RFC 3394 AES key wrap, the inverse of keychain.aes_kw_unwrap: builds the synthetic stores."""
    n = len(key) // 8
    a, r = keychain.KW_IV, [key[8 * i:8 * (i + 1)] for i in range(n)]
    for j in range(6):
        for i in range(1, n + 1):
            b = AES.new(kek, AES.MODE_ECB).encrypt(a + r[i - 1])
            a = bytes(x ^ y for x, y in zip(b[:8], struct.pack(">Q", n * j + i)))
            r[i - 1] = b[8:]
    return a + b"".join(r)


def wrap_dek(relpath, dek):
    """The client-side wrap of one room key: AES-KW under HKDF(root, salt, info='v2:'+relpath verbatim)."""
    return aes_kw_wrap(keychain.hkdf_sha256(ROOT, SALT, ("v2:" + relpath).encode("latin1"), 32), dek)


def store(deks):
    """The client's store: {relpath: DEK} wrapped under ROOT."""
    return _cbor_enc({"info_prefix": b"v2:", "salt": SALT,
                      "wrapped_dek_map": [[rel, wrap_dek(rel, dek)] for rel, dek in deks.items()]})


def room(chat):
    return f"chat_data\\chatLogs_{chat}.edb"


class TestVectors(unittest.TestCase):
    def test_keychain_vectors(self):
        """RFC 5869 / 3394 vectors, the unwrap chain round trip and the relpath-verbatim contract."""
        self.assertEqual(keychain.hkdf_sha256(b"\x0b" * 22, bytes.fromhex("000102030405060708090a0b0c"),
                                              bytes.fromhex("f0f1f2f3f4f5f6f7f8f9"), 42),
                         bytes.fromhex("3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865"))
        kek = bytes.fromhex("000102030405060708090A0B0C0D0E0F101112131415161718191A1B1C1D1E1F")
        for data, wrapped in (("00112233445566778899AABBCCDDEEFF", "64E8C3F9CE0F5BA263E9777905818A2A93C8191E7D6E8AE7"),
                              ("00112233445566778899AABBCCDDEEFF000102030405060708090A0B0C0D0E0F",
                               "28C9F404C4B810F4CBCCB35CFB87F8263F5786E2D80ED326CBC7F0E71A99F43BFB988B9B7A02DD21")):
            with self.subTest(len(data)):
                self.assertEqual(aes_kw_wrap(kek, bytes.fromhex(data)), bytes.fromhex(wrapped))
                self.assertEqual(keychain.aes_kw_unwrap(kek, bytes.fromhex(wrapped)), bytes.fromhex(data))
        rel = r"chat_data\chatLogs_9.edb"
        store = {"version": "v2:", "salt": SALT, "map": {rel: wrap_dek(rel, b"\xab" * 32)}}
        self.assertEqual(keychain.derive_dek(ROOT, store, rel), b"\xab" * 32)
        with self.assertRaises(ValueError):    # a relpath normalised with "/" derives another KEK: the verbatim path is the contract
            keychain.aes_kw_unwrap(keychain.hkdf_sha256(ROOT, SALT, b"v2:chat_data/chatLogs_9.edb", 32), store["map"][rel])
        self.assertEqual(keychain.unwrap_store(b"\x22" * 32, store), {})        # a wrong root unwraps nothing

    def test_keystore_vectors(self):
        """RFC 8949 decode vectors and the uint8-array byte coercion."""
        for hexs, want in (("00", 0), ("1818", 24), ("190100", 256), ("20", -1), ("6161", "a"), ("83010203", [1, 2, 3]),
                           ("a26161016162820203", {"a": 1, "b": [2, 3]}), ("4401020304", b"\x01\x02\x03\x04"),
                           ("9f018202039f0405ffff", [1, [2, 3], [4, 5]])):
            self.assertEqual(keystore._cbor_decode(bytes.fromhex(hexs)), want, hexs)
        d = keystore._cbor_decode(bytes.fromhex("a2" "6b") + b"info_prefix" + bytes([0x83, 0x18, 118, 0x18, 50, 0x18, 58])
                                  + bytes([0x64]) + b"salt" + bytes([0x82, 1, 2]))
        self.assertEqual((keystore._to_bytes(d["info_prefix"]), keystore._to_bytes(d["salt"])), (b"v2:", b"\x01\x02"))


class TestKeystoreDerivation(unittest.TestCase):
    """Root unwrap of a synthetic appstate.dat -> the keystore the edb origin captures with."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(shutil.rmtree, self.fx.base, onexc=h._force)
        for chat in (31, 32):
            E.place_room(self.fx, chat, [E.msg(chat, i) for i in (1, 2, 3)], E.key_for(chat))
        (self.fx.user_dir / "appstate.dat").write_bytes(store({room(chat): E.key_for(chat) for chat in (31, 32)}))

    def derive(self, root):
        cfg = {"data_root": str(self.fx.data_root),
               "sources": {"kakao_user_dir": str(self.fx.user_dir), "keystore": str(self.fx.keystore)}}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return provision.write_keystore_for(cfg, lambda m: None, root,
                                                keystore.load_store(str(self.fx.user_dir / "appstate.dat")),
                                                str(self.fx.user_dir), provision.read_keystore(self.fx.keystore))[1]

    def test_derives_keystore_and_capture_reads(self):
        self.assertEqual(self.derive(ROOT), [])
        d = json.loads(self.fx.keystore.read_text(encoding="utf-8"))
        self.assertEqual(sorted(d), ["chat_data\\chatLogs_31.edb", "chat_data\\chatLogs_32.edb"])
        for chat in (31, 32):
            e = d[f"chat_data\\chatLogs_{chat}.edb"]
            self.assertEqual((e["key_hex"], e["header_ok"]), (E.key_for(chat).hex(), True))
        self.assertEqual(h.capture(self.fx, ["edb"]), 0)
        self.assertLessEqual({"kakao:31:msg:1", "kakao:32:msg:3"}, {r["key"] for r in h.records(self.fx)})
        self.assertTrue(self.derive(b"\x22" * 32))                  # a rotated root: the attention line, the keys stay
        self.assertEqual(json.loads(self.fx.keystore.read_text(encoding="utf-8")), d)


class TestProvisionKeeps(unittest.TestCase):
    """`setup kakaotalk --provision [--scan]` over a keystore that is there. The client is not running."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(shutil.rmtree, self.fx.base, onexc=h._force)
        self.cfg = {"data_root": str(self.fx.data_root),
                    "sources": {"kakao_user_dir": str(self.fx.user_dir), "keystore": str(self.fx.keystore)}}
        for chat in (51, 52, 53, 54):
            E.place_room(self.fx, chat, [E.msg(chat, 1)], E.key_for(chat))
        self.found = {}                                             # what the memory of the client gives: {chat: key}
        for name, value in (("_find_pid", lambda: None), ("scan_memory_keys", self.scan)):
            self.enterContext(mock.patch.object(wincrypt, name, value))

    def scan(self, targets):
        by_name = {f"chatLogs_{chat}.edb": key for chat, key in self.found.items()}
        return {p: by_name[Path(p).name] for p, _ct, _iv in targets if Path(p).name in by_name}, 1

    def provision(self, old, deks, root=ROOT, **how):
        """The keys of the keystore afterwards, {relpath: (key, header_ok)}; before it `old` was there."""
        self.fx.keystore.write_text(json.dumps(old), encoding="utf-8")
        (self.fx.user_dir / "appstate.dat").write_bytes(store(deks))
        provision.install_root(provision.root_path(self.fx.data_root), root)
        self.said = provision.provision(self.cfg, lambda _msg: None, **how)
        now = json.loads(self.fx.keystore.read_text(encoding="utf-8"))
        return {rel: (e["key_hex"], e["header_ok"]) for rel, e in now.items()}

    @staticmethod
    def entries(keys, ok=True):
        return {room(chat): {"chatId": str(chat), "key_hex": key.hex(), "header_ok": ok} for chat, key in keys.items()}

    def test_an_old_key_that_still_opens_its_room_stays(self):
        old = {**self.entries({51: E.key_for(9), 52: E.key_for(52), 53: E.key_for(53), 99: E.key_for(99)}),
               **self.entries({54: E.key_for(54)}, ok=None), "chat_data\\chatLogs_55.edb": "no entry"}
        got = self.provision(old, {room(51): E.key_for(51), room(52): E.key_for(8)})
        self.assertEqual(got, {room(51): (E.key_for(51).hex(), True),       # the old one opened it no more
                               room(52): (E.key_for(52).hex(), True),       # the store's does not open it
                               room(53): (E.key_for(53).hex(), True),       # the store does not know it
                               room(54): (E.key_for(54).hex(), True)})      # nor this one; no file is there of 99
        self.assertEqual(self.said, [])

    def test_a_scan_that_finds_some_keys_loses_no_other(self):
        """Without a live root the client's memory has the keys of the rooms that are open in it alone."""
        self.found = {52: E.key_for(52)}
        got = self.provision(self.entries({51: E.key_for(51), 52: E.key_for(9)}), {room(51): E.key_for(51)},
                             root=b"\x22" * 32, scan=True)
        self.assertEqual(got, {room(51): (E.key_for(51).hex(), True), room(52): (E.key_for(52).hex(), True)})
        self.assertRegex(" ".join(self.said), "2 of 4")


    def test_a_keystore_that_cannot_be_read_now_is_not_written_over(self):
        """Another program holds it. That is said before anything is written, the root of --root too."""
        old = self.entries({51: E.key_for(51), 52: E.key_for(52)})
        root = self.fx.base / "root.hex"
        root.write_text(ROOT.hex(), encoding="ascii")
        self.provision(old, {room(51): E.key_for(51)}, root=b"\x22" * 32)
        real = fsio.read_json

        def files():
            return {(p.name, p.read_bytes()) for p in self.fx.base.rglob("*") if p.is_file()}

        def held(path):
            if Path(path) == self.fx.keystore:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)
        before = files()
        with mock.patch.object(fsio, "read_json", held):
            said = provision.provision(self.cfg, lambda _msg: None, root_file=root)
        self.assertEqual({name for name, _data in files() ^ before}, set())
        self.assertRegex("|".join(said), "^the keystore cannot be read now [^|]*$")
        self.assertEqual(provision.provision(self.cfg, lambda _msg: None, root_file=root), [])
        self.assertEqual(sorted(json.loads(self.fx.keystore.read_text(encoding="utf-8"))), [room(51), room(52)])


class TestCaptureUnwraps(unittest.TestCase):
    """A capture reads what the keystore has no good key for with the DEK that the installed root unwraps of the
    client's store. The keystore has the key of room 41, the store those of 41 and 42."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(shutil.rmtree, self.fx.base, onexc=h._force)
        self.appstate, self.root = self.fx.user_dir / "appstate.dat", self.fx.data_root / "keys" / "root_v2.hex"
        for chat in (41, 42):
            E.place_room(self.fx, chat, [E.msg(chat, i) for i in (1, 2, 3)], E.key_for(chat))
        E.write_keystore(self.fx.keystore, {41: E.key_for(41)})
        self.deks = {room(chat): E.key_for(chat) for chat in (41, 42)}
        self.appstate.write_bytes(store(self.deks))
        self.root.parent.mkdir()
        self.root.write_text(ROOT.hex(), encoding="ascii")
        # SYSTEM's own profile has no client
        self.enterContext(mock.patch.dict(os.environ, LOCALAPPDATA=str(self.fx.base / "system")))
        self.enterContext(mock.patch.object(src_kakao_edb, "RETRY_SLEEP", 0))

    def client_dbs(self):
        """The chat list and the user database, their keys in the client's store alone: their relpaths."""
        dbs = {"chat_data\\chatListInfo.edb": "CREATE TABLE chatRoomList(chatId INTEGER, chatRoomTitle TEXT);"
                                              "INSERT INTO chatRoomList VALUES (41, 'one room');",
               "TalkUserDB.edb": "CREATE TABLE talkUser(userId INTEGER, nickName TEXT);"
                                 "INSERT INTO talkUser VALUES (7, 'Alpha');"}
        for n, (rel, sql) in enumerate(dbs.items(), 1):
            E.place_db(self.fx.user_dir / rel, sql, E.key_for(n))
            self.deks[rel] = E.key_for(n)
        self.appstate.write_bytes(store(self.deks))
        return list(dbs)

    def capture(self):
        """(exit code, the rooms' statuses in the order of their chats, the messages recorded so far)."""
        rc = h.capture(self.fx, ["edb"])
        return rc, h.manifests(self.fx)[-1]["origins"]["edb"], [r for r in h.records(self.fx) if r["kind"] == "msg"]

    def statuses(self, edb, *chats):
        return [edb["containers"][canon.source_id(f"chat_data/chatLogs_{chat}.edb")]["status"] for chat in chats]

    def test_a_room_that_the_keystore_does_not_know_is_read(self):
        inputs = {p: p.read_bytes() for p in (self.fx.keystore, self.appstate, self.root)}
        rc, edb, msgs = self.capture()
        self.assertEqual((rc, self.statuses(edb, 41, 42)), (0, ["clean", "clean"]))
        self.assertEqual(sorted(r["key"] for r in msgs), [f"kakao:{c}:msg:{i}" for c in (41, 42) for i in (1, 2, 3)])
        self.assertEqual({p: p.read_bytes() for p in inputs}, inputs)
        written = [p.read_bytes() for p in self.fx.data_root.rglob("*") if p.is_file() and p != self.root]
        self.assertTrue(written)
        for data in written:                                        # the key itself is nowhere
            data = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
            self.assertNotIn(E.key_for(42), data)
            self.assertNotIn(E.key_for(42).hex().encode(), data)

    def test_a_room_whose_entry_opens_its_file_no_more_is_read(self):
        """The client made the file of room 41 anew, with a key of its own that is in the store."""
        self.assertEqual(self.capture()[0], 0)
        E.place_room(self.fx, 41, [E.msg(41, i) for i in (4, 5)], E.key_for(410), salt=b"\x09" * 16)
        self.appstate.write_bytes(store({**self.deks, room(41): E.key_for(410)}))
        rc, edb, msgs = self.capture()
        self.assertEqual((rc, edb["status"], edb["notes"], {c["status"] for c in edb["containers"].values()}),
                         (0, "ok", {}, {"clean"}))
        self.assertLessEqual({"kakao:41:msg:4", "kakao:41:msg:5"}, {r["key"] for r in msgs})

    def test_the_titles_and_the_names_are_read(self):
        """The chat list and the user database, without an entry and with one that does not open them."""
        dbs = self.client_dbs()
        kept = json.loads(self.fx.keystore.read_text(encoding="utf-8"))
        for wrong in (False, True):
            with self.subTest(wrong=wrong):
                if wrong:
                    kept |= {rel: {"key_hex": "0a" * 32, "header_ok": True} for rel in dbs}
                    self.fx.keystore.write_text(json.dumps(kept), encoding="utf-8")
                rc, edb, _msgs = self.capture()
                self.assertEqual((rc, edb["notes"].get("titled"), edb["notes"].get("named")), (0, 1, 1))
        recs = h.by_key(h.records(self.fx))
        self.assertEqual((recs["kakao:41"][-1]["derived"], recs["kakao:42:msg:1"][-1]["derived"]),
                         ({"title": "one room"}, {"sender": "Alpha"}))

    def torn(self, name, part, times=2):
        """The client is writing this file: for so many reads only this part of it is there, the rest is zeros."""
        real, left = fsio.read_shared, [name] * times

        def read(path, limit=None, retries=6):
            data = real(path, limit, retries)
            if left and Path(path).name == name:
                left.pop()
                return data[:int(len(data) * part)].ljust(len(data), b"\0")
            return data
        return mock.patch.object(fsio, "read_shared", read)

    def test_a_file_that_is_half_written_for_a_moment_costs_no_name(self):
        """The names are part of the messages' records: a run that has none records every message again, and so does the
        next one that has them."""
        names = [Path(rel).name for rel in self.client_dbs()]
        self.assertEqual(self.capture()[1]["counts"]["put"], 12)
        # of the store with only its end missing all is read but the last key, that of the user database
        for name, part in (("appstate.dat", 0.5), ("appstate.dat", 0.98), *((name, 0.5) for name in names)):
            with self.subTest(name, part=part), self.torn(name, part):
                rc, edb, _msgs = self.capture()
                self.assertEqual((rc, edb["counts"]["put"], edb["notes"].get("titled"), edb["notes"].get("named")),
                                 (0, 0, 1, 1))

    def test_the_rooms_that_no_key_opens_do_not_wait(self):
        """A client can have hundreds of them."""
        chats = range(43, 53)
        for chat in chats:
            E.place_room(self.fx, chat, [E.msg(chat, 1)], E.key_for(chat))
        for what, data in (("no store", b"not a store"),
                           ("another file's key", store({room(chat): E.key_for(99) for chat in chats}))):
            self.appstate.write_bytes(data)
            with self.subTest(what), mock.patch.object(src_kakao_edb, "time") as time:
                rc, edb, _msgs = self.capture()
                self.assertEqual((rc, set(self.statuses(edb, *chats))), (0, {"no_key"}))
                time.sleep.assert_not_called()

    def test_without_a_live_root_or_a_store_the_room_has_no_key(self):
        """As a room without a key always read, whatever is where the root and the store should be."""
        def wrapped(m):
            return _cbor_enc({"info_prefix": b"v2:", "salt": SALT, "wrapped_dek_map": m})
        whole = self.appstate.read_bytes()
        stores = {"none": None, "empty": b"", "text": b"not a store", "a number": b"\x01", "nested": b"\x81" * 100_000,
                  "no map": _cbor_enc({"info_prefix": b"v2:", "salt": SALT}), "a list": _cbor_enc([b"v2:"]),
                  "entries of another shape": wrapped([b"x", [b"y"], []]),
                  "a short wrap": wrapped([[room(42), b"\x01" * 5]]),
                  "another file's key": store({room(42): E.key_for(99)}),
                  **{f"cut at {n}": whole[:n] for n in range(1, len(whole), 29)}}
        roots = {"no root": None, "a dead root": "22" * 32, "a root of another shape": "no hex"}
        for what, (data, held) in {**{k: (v, ROOT.hex()) for k, v in stores.items()},
                                   **{k: (whole, v) for k, v in roots.items()}}.items():
            with self.subTest(what):
                for file, value in ((self.appstate, data), (self.root, held and held.encode())):
                    file.unlink(missing_ok=True)
                    if value is not None:
                        file.write_bytes(value)
                rc, edb, _msgs = self.capture()
                self.assertEqual((rc, edb["status"], self.statuses(edb, 41, 42)), (0, "ok", ["clean", "no_key"]))


class TestDefaults(unittest.TestCase):
    def test_fill_defaults_fills_placeholders_only(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = {"data_root": root, "sources": {"backup_decrypted": "<abs dir>\\backup_decrypted",   # a placeholder
                                                  "keystore": "C:\\elsewhere\\keystore.json"}}      # the user's own value
            filled = provision.fill_defaults(cfg, users=str(Path(root) / "no-users"), note=lambda m: None)
            self.assertEqual(sorted(filled), ["backup_decrypted"])
            self.assertEqual(cfg["sources"], {"backup_decrypted": str(Path(root) / "backup_decrypted"),
                                              "keystore": "C:\\elsewhere\\keystore.json"})

    def test_a_user_folder_that_is_not_named_is_said(self):
        for udir in (None, "", "<abs dir>\\users"):
            with self.subTest(udir):
                said = provision.provision({"data_root": "x", "sources": {"kakao_user_dir": udir}}, lambda _msg: None)
                self.assertRegex("|".join(said), "^kakao_user_dir is not set[^|]*$")

    def test_a_client_that_does_not_run_is_found_where_programs_are_installed(self):
        with tempfile.TemporaryDirectory() as root:
            exe = Path(root, "Kakao", "KakaoTalk", "KakaoTalk.exe")
            exe.parent.mkdir(parents=True)
            exe.touch()
            empty = {name: str(Path(root, "none")) for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")}
            for name in empty:
                with self.subTest(name), mock.patch.dict(os.environ, {**empty, name: root}), \
                        mock.patch.object(provision.subprocess, "run", return_value=mock.Mock(stdout="")):
                    self.assertEqual(provision.client_exe(), str(exe))

    @unittest.skipUnless(os.name == "nt", "the system's own programs are Windows'")
    def test_the_client_is_looked_for_and_stopped_with_the_systems_own_programs(self):
        """Neither program is run: `run` stands for both."""
        ran = []

        def run(argv, **_kw):
            ran.append(Path(argv[0]))
            return mock.Mock(stdout='"KakaoTalk.exe","4321","Console","1","9 K"\n')
        with mock.patch.object(provision.subprocess, "run", run), mock.patch.object(provision.subprocess, "Popen"), \
                mock.patch.object(provision, "client_exe", lambda: "KakaoTalk.exe"), mock.patch.object(provision.time, "sleep"):
            with mock.patch.object(wincrypt, "_find_pid", side_effect=[1, None, 2, 2]):
                self.assertEqual(provision.relaunch_client(lambda _msg: None), 2)
            self.assertEqual([(p.name, p.is_absolute() and p.is_file()) for p in ran], [("taskkill.exe", True)])
        with mock.patch.object(provision.subprocess, "run", run):
            self.assertEqual(wincrypt._find_pid(), 4321)
        self.assertEqual((ran[1].name, ran[1].is_absolute() and ran[1].is_file()), ("tasklist.exe", True))

    def test_a_user_folder_that_is_gone_gives_way_to_the_clients_own(self):
        with tempfile.TemporaryDirectory() as root:
            old, new = Path(root, "users", "old"), Path(root, "users", "new")
            cfg = {"data_root": root, "sources": {"kakao_user_dir": str(old)}}
            provision.fill_defaults(cfg, users=str(new.parent))
            self.assertEqual(cfg["sources"]["kakao_user_dir"], str(old))        # no client yet: nothing better to name
            new.mkdir(parents=True)
            (new / "appstate.dat").touch()
            provision.fill_defaults(cfg, users=str(new.parent))
            self.assertEqual(cfg["sources"]["kakao_user_dir"], str(new))
            old.mkdir()
            provision.fill_defaults({**cfg, "sources": {"kakao_user_dir": str(old)}}, users=str(new.parent))
            self.assertTrue(Path(cfg["sources"]["backup_decrypted"]).is_dir())

    def test_setup_without_pycryptodome_fills_the_defaults_and_names_what_is_missing(self):
        with tempfile.TemporaryDirectory() as root:
            user = Path(root, "users", "u")
            user.mkdir(parents=True)
            (user / "appstate.dat").touch()
            code = ("import json, sys\n"
                    "class Without:\n"
                    "    def find_spec(self, name, path=None, target=None):\n"
                    "        if name == 'Crypto':\n"
                    "            raise ModuleNotFoundError('No module named Crypto', name=name)\n"
                    "sys.meta_path.insert(0, Without())\n"
                    "from kakaotalk import provision\n"
                    "cfg = {'data_root': sys.argv[1], 'sources': {}}\n"
                    "provision.fill_defaults(cfg, users=sys.argv[1] + '/users')\n"
                    "print(json.dumps([sorted(cfg['sources']), provision.provision(cfg, print, scan=True)]))\n")
            p = subprocess.run([sys.executable, "-s", "-B", "-c", code, root], capture_output=True, text=True,
                               encoding="utf-8", cwd=Path(__file__).resolve().parents[2], check=False)
            self.assertEqual((p.returncode, p.stderr), (0, ""))
            sources, attention = json.loads(p.stdout)
            self.assertEqual(sources, ["backup_decrypted", "kakao_user_dir", "keystore"])
            self.assertRegex(attention[0], "pycryptodome")


class TestKeyScan(unittest.TestCase):
    def test_a_key_at_any_8_aligned_offset_is_a_candidate(self):
        """For all buffers holding a 32-byte key that passes the entropy filter at an offset that is a multiple of 8
        (the buffer's first and last window included), over zeros or noise: the key is a candidate (cb9f4a8)."""
        def check(rng):
            key = rng.randbytes(32)
            while key.count(0) >= 8 or len(set(key)) < 18:
                key = rng.randbytes(32)
            size = 32 + 8 * rng.randint(0, 64)
            at = rng.choice((0, size - 32, 8 * rng.randint(0, (size - 32) // 8)))
            fill = rng.choice((bytes(size), rng.randbytes(size)))
            self.assertIn(key, wincrypt._windows(fill[:at] + key + fill[at + 32:]))
        self.assertIn(ROOT, wincrypt._windows(bytes(8) + ROOT + bytes(8)))      # offset 8: the 16-byte step missed it
        h.forall(check, SCAN_CASES)
