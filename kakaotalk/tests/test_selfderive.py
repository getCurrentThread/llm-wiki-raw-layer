# -*- coding: utf-8 -*-
"""kakaotalk's own key derivation: the RFC vectors of keychain.py / keystore.py and the derive -> capture path (a
synthetic appstate.dat wrapping the keys of synthetic rooms), and provision.fill_defaults. Not covered, on purpose: the
setup command end to end and the ActionLogDB userId lookup, the memory scan's process reading."""
import contextlib
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from Crypto.Cipher import AES

from kakaotalk import keychain, keystore, provision, wincrypt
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
        wrapped = {}
        for chat in (31, 32):
            E.place_room(self.fx, chat, [E.msg(chat, i) for i in (1, 2, 3)], E.key_for(chat))
            wrapped[f"chat_data\\chatLogs_{chat}.edb"] = wrap_dek(f"chat_data\\chatLogs_{chat}.edb", E.key_for(chat))
        (self.fx.user_dir / "appstate.dat").write_bytes(_cbor_enc(
            {"info_prefix": b"v2:", "salt": SALT, "wrapped_dek_map": [[rel, w] for rel, w in wrapped.items()]}))

    def derive(self, root):
        cfg = {"data_root": str(self.fx.data_root),
               "sources": {"kakao_user_dir": str(self.fx.user_dir), "keystore": str(self.fx.keystore)}}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return provision.write_keystore_for(cfg, lambda m: None, root,
                                                keystore.load_store(str(self.fx.user_dir / "appstate.dat")), str(self.fx.user_dir))

    def test_derives_keystore_and_capture_reads(self):
        self.assertEqual(self.derive(ROOT), [])
        d = json.loads(self.fx.keystore.read_text(encoding="utf-8"))
        self.assertEqual(sorted(d), ["chat_data\\chatLogs_31.edb", "chat_data\\chatLogs_32.edb"])
        for chat in (31, 32):
            e = d[f"chat_data\\chatLogs_{chat}.edb"]
            self.assertEqual((e["key_hex"], e["header_ok"]), (E.key_for(chat).hex(), True))
        self.assertEqual(h.capture(self.fx, ["edb"]), 0)
        self.assertLessEqual({"kakao:31:msg:1", "kakao:32:msg:3"}, {r["key"] for r in h.records(self.fx)})
        self.assertTrue(self.derive(b"\x22" * 32))                          # a rotated root: the attention line, an empty keystore
        self.assertEqual(json.loads(self.fx.keystore.read_text(encoding="utf-8")), {})


class TestDefaults(unittest.TestCase):
    def test_fill_defaults_fills_placeholders_only(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = {"data_root": root, "sources": {"backup_decrypted": "<abs dir>\\backup_decrypted",   # a placeholder
                                                  "keystore": "C:\\elsewhere\\keystore.json"}}      # the user's own value
            filled = provision.fill_defaults(cfg, users=str(Path(root) / "no-users"), note=lambda m: None)
            self.assertEqual(sorted(filled), ["backup_decrypted"])
            self.assertEqual(cfg["sources"], {"backup_decrypted": str(Path(root) / "backup_decrypted"),
                                              "keystore": "C:\\elsewhere\\keystore.json"})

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
