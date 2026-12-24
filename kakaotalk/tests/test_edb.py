# -*- coding: utf-8 -*-
"""The edb origin on synthetic SQLCipher-style files: statuses, WAL handling, unreadable rooms, checkpoint race, a partial
room keeping pending, a sidecar appearing mid-read, exit 75 for defective inputs; pending -> absent and the shrink guard
(the core's Guard), rekeyed rooms and the state tables, a room whose file was made anew. Not covered, on purpose: flap,
recovery (core)."""
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from rawlayer.capture import canon, fsio
from rawlayer.capture.config import Config
from rawlayer.core import ledger
from kakaotalk.readers import edb as src_kakao_edb
from kakaotalk.tests import edbfix as E
from kakaotalk.tests.fixtures import Fixture
from tests.core import appfix as h


def sid(chat):
    return canon.source_id(f"chat_data/chatLogs_{chat}.edb")


def rows(chat, a, b, **kw):
    return [E.msg(chat, i, **kw) for i in range(a, b + 1)]


class EdbBase(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.cd, self.plain = self.fx.user_dir / "chat_data", self.fx.base / "plain"
        self.plain.mkdir()
        self.keys = {}
        self.addCleanup(shutil.rmtree, self.fx.base, onexc=h._force)

    def keystore(self):
        E.write_keystore(self.fx.keystore, self.keys)

    def room(self, chat, rs, wal_rows=None, key=None, hist=()):
        self.keys.setdefault(chat, key or E.key_for(chat))
        E.place_room(self.fx, chat, rs, key or E.key_for(chat), hist=hist, wal_rows=wal_rows)
        self.keystore()

    def plain_room(self, chat, rs, *txs):
        """(main, plain wal) of a room whose later transactions stay in the WAL."""
        pr = E.PlainRoom(self.plain / f"{chat}.sqlite", rs)
        for t in txs:
            pr.add(t)
        main, wal = pr.snapshot()
        pr.close()
        return main, wal

    def capture(self):
        """One edb run; every run of every test also checks the v 2 manifest it wrote: the facts table is the fold."""
        rc = h.capture(self.fx, ["edb"])
        mans = ledger.manifests(Config(self.fx.config_path).raw)
        self.assertEqual((h.facts(self.fx), ledger.read_manifest(mans[-1][2])["v"] if mans else 2),
                         ((h.fold(self.fx), len(mans)), 2))
        return rc

    def edb(self):
        return h.manifests(self.fx)[-1]["origins"]["edb"]

    def cont(self, chat):
        return self.edb()["containers"][sid(chat)]

    def state(self, sql):
        con = sqlite3.connect(self.fx.data_root / "raw" / ".state" / "state.sqlite")
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()

    def last_records(self):
        seq = len(h.manifests(self.fx))
        return [(r["key"], r["op"], r["rev"]) for r in h.records(self.fx) if r["seq"] == seq]

    def msg_keys(self, chat):
        pre = f"kakao:{chat}:msg:"
        return sorted(int(r["key"][len(pre):]) for r in h.records(self.fx) if r["key"].startswith(pre) and r["op"] == "put")


class TestEdbRead(EdbBase):
    def test_genesis_statuses_rerun_and_source_unchanged(self):
        self.room(11, rows(11, 1, 5), hist=[(2, 1, "old")])
        self.room(12, rows(12, 1, 3), wal_rows=rows(12, 4, 5))
        E.place_room(self.fx, 14, rows(14, 1, 1), E.key_for(14))               # no keystore entry at all
        self.keystore()
        before = {p.name: p.read_bytes() for p in self.cd.iterdir()}
        self.assertEqual(self.capture(), 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.cd.iterdir()}, before)      # the source is read-only
        self.assertEqual((self.cont(11)["status"], self.cont(11)["wal"]["state"]), ("clean", "none"))
        w = self.cont(12)["wal"]
        self.assertEqual((w["state"], w["frames_valid"], w["frames_applied"], w["commits"]), ("ok", w["frames_total"], w["frames_total"], 1))
        self.assertEqual(self.cont(14)["status"], "no_key")
        recs = h.by_key(h.records(self.fx))
        salt = hashlib.sha256(b"salt-11").digest()[:16]
        self.assertEqual(recs["kakao:11"][0]["native"], {"chatId": "11", "salt_fp": hashlib.sha256(salt).hexdigest()[:16]})
        self.assertFalse(any(k.startswith(("kakao:14", "kakao:11@chatLogDrafts")) for k in recs))    # no key / drafts never read
        self.assertEqual((self.msg_keys(12), "kakao:11:hist:2:1" in recs), ([1, 2, 3, 4, 5], True))
        self.assertEqual(self.capture(), 0)                                    # nothing changed -> nothing written
        self.assertEqual(h.manifests(self.fx)[-1]["segments"], [])
        # no decrypted copy is left behind (os.walk, not Path.walk: Path.walk enters no junction)
        self.assertEqual([n for _dp, _d, fs in os.walk(self.fx.data_root) for n in fs if n.endswith(".sqlite") and n != "state.sqlite"], [])

    def test_wal_torn_frame_old_generation_and_big_endian(self):
        main, wal = self.plain_room(21, rows(21, 1, 3), rows(21, 4, 4), rows(21, 5, 5, text="y" * 3000))
        hdr, frames = E.wal_frames(wal)
        commits = [i for i, f in enumerate(frames) if f[1]]
        self.assertEqual(len(commits), 2)
        n, first = len(frames), commits[0] + 1
        for chat in (21, 22, 23, 24):
            key, salt = E.key_for(chat), bytes([chat]) * 16
            self.keys[chat] = key
            enc = [(p, c, E.enc_page(key, salt, p, pg)) for p, c, pg in frames]
            kw = dict(magic=hdr[0], salts=(hdr[4], hdr[5]))
            if chat == 21:      # last frame's page damaged -> checksum chain breaks there
                w = bytearray(E.build_wal(enc, **kw))
                w[-100] ^= 0xFF
            elif chat == 22:    # file cut inside the last frame
                w = E.build_wal(enc, **kw)[:-1000]
            elif chat == 23:    # frames after the first commit belong to a previous WAL generation
                w = E.build_wal(enc, frame_salts=[None] * first + [(7, 8)] * (n - first), **kw)
            else:               # big-endian checksums, everything valid
                w = E.build_wal(enc, magic=0x377F0683, salts=kw["salts"])
            E.write_edb(self.cd, chat, E.enc_main(key, salt, main), bytes(w))
        self.keystore()
        self.assertEqual(self.capture(), 0)
        for chat, valid, total in ((21, n - 1, n), (22, n - 1, n - 1), (23, first, n)):
            with self.subTest(chat=chat):
                c = self.cont(chat)
                self.assertEqual(c["status"], "clean")
                self.assertEqual(c["wal"], {"state": "ok", "frames_total": total, "frames_valid": valid,
                                            "frames_applied": first, "commits": 1, "zero_filled": 0})
                self.assertEqual(self.msg_keys(chat), [1, 2, 3, 4])
        self.assertEqual((self.cont(24)["wal"]["commits"], self.msg_keys(24)), (2, [1, 2, 3, 4, 5]))

    def test_wrong_key_zero_filled_and_short_main_are_unreadable(self):
        self.room(31, rows(31, 1, 3))
        self.keys[31] = E.key_for(99)
        main, _w = self.plain_room(32, rows(32, 1, 3))      # a commit frame claims two pages main lacks, carries only one
        key, salt, npg = E.key_for(32), b"\x02" * 16, len(main) // E.PAGE
        self.keys[32] = key
        page = E.enc_page(key, salt, npg + 2, main[E.PAGE:2 * E.PAGE])
        E.write_edb(self.cd, 32, E.enc_main(key, salt, main), E.build_wal([(npg + 2, npg + 2, page)]))
        main, _w = self.plain_room(33, rows(33, 1, 3))      # main is not whole pages
        self.keys[33] = E.key_for(33)
        E.write_edb(self.cd, 33, E.enc_main(E.key_for(33), b"\x03" * 16, main) + b"x")
        self.keystore()
        self.assertEqual(self.capture(), 3)                 # no room reads clean: the guard makes the origin suspect (Q12)
        self.assertEqual([self.edb()["status"]] + [self.cont(c)["status"] for c in (31, 32, 33)],
                         ["suspect", "unreadable", "unreadable", "unreadable"])
        notes = self.edb()["notes"]
        self.assertEqual((notes.get("gate_header"), notes.get("zero_filled"), notes.get("main_not_page_multiple")), (1, 1, 1))
        self.assertEqual([r for r in h.records(self.fx) if r["key"].startswith(("kakao:31", "kakao:32", "kakao:33"))], [])

    def test_a_sidecar_appearing_mid_read_makes_the_room_unreadable(self):
        self.room(92, rows(92, 1, 4))
        self.room(93, rows(93, 1, 4))
        real = src_kakao_edb.dumper.iter_room_obs

        def wrapped(con, chat, *a, **kw):
            yield from real(con, chat, *a, **kw)
            if chat == "93":                                           # a writer shows up
                Path(con.execute("PRAGMA database_list").fetchone()[2] + "-wal").write_bytes(b"")
        with mock.patch.object(src_kakao_edb.dumper, "iter_room_obs", wrapped):
            self.assertEqual(self.capture(), 0)
        self.assertEqual((self.cont(93)["status"], self.edb()["notes"].get("sidecar_left"), self.cont(92)["status"]), ("unreadable", 1, "clean"))
        self.assertEqual([r for r in h.records(self.fx) if r["key"].startswith("kakao:93")], [])

    def test_checkpoint_race(self):
        self.room(81, rows(81, 1, 3), wal_rows=rows(81, 4, 4))
        self.room(82, rows(82, 1, 3), wal_rows=rows(82, 4, 4))
        orig, races = fsio.read_shared, {"81": 99, "82": 1}

        def racing(path, limit=None, retries=6):
            data = orig(path, limit, retries)
            chat = Path(path).name[len("chatLogs_"):-len(".edb")]
            if limit is None and Path(path).name.endswith(".edb") and races.get(chat, 0) > 0:
                races[chat] -= 1
                with E.sidecar(Path(path), "-wal").open("ab") as fh:      # the writer appends a frame meanwhile
                    fh.write(b"\x00" * (24 + E.PAGE))
            return data

        with mock.patch.object(fsio, "read_shared", racing), mock.patch.object(src_kakao_edb, "RETRY_SLEEP", 0):
            self.assertEqual(self.capture(), 0)
        self.assertEqual((self.cont(81)["status"], self.cont(82)["status"]), ("unstable", "clean"))
        w = self.cont(82)["wal"]
        self.assertEqual((w["frames_total"] - w["frames_valid"], w["commits"]), (1, 1))
        self.assertEqual((self.msg_keys(81), self.msg_keys(82)), ([], [1, 2, 3, 4]))

    def test_partial_room_keeps_pending(self):
        main40, wal = self.plain_room(77, rows(77, 1, 40), rows(77, 41, 42))
        key, salt = E.key_for(77), b"\x05" * 16
        self.keys[77] = key
        good = E.enc_wal(key, salt, wal)
        E.write_edb(self.cd, 77, E.enc_main(key, salt, main40), good)
        self.room(78, rows(78, 1, 40))
        self.assertEqual(self.capture(), 0)
        self.assertEqual(len(self.msg_keys(77)), 42)
        main39, _ = self.plain_room(77, rows(77, 1, 39))
        E.write_edb(self.cd, 77, E.enc_main(key, salt, main39))
        self.assertEqual(self.capture(), 0)
        miss = ["kakao:77:msg:40", "kakao:77:msg:41", "kakao:77:msg:42"]
        self.assertEqual(self.edb()["pending"]["add"], miss)
        bad = bytearray(good)
        bad[28] ^= 0x01                                             # WAL header checksum -> partial
        E.write_edb(self.cd, 77, E.enc_main(key, salt, main40), bytes(bad))
        self.assertEqual(self.capture(), 0)
        o = self.edb()
        c = o["containers"][sid(77)]
        self.assertEqual((c["status"], c["wal"]["state"], c["wal"]["frames_applied"], o["pending"], o["counts"]["absent"]),
                         ("partial", "bad_header", 0, {"add": [], "drop": []}, 0))
        self.assertEqual(h.manifests(self.fx)[-1]["segments"], [])
        main42, _ = self.plain_room(77, rows(77, 1, 42))
        E.write_edb(self.cd, 77, E.enc_main(key, salt, main42))
        self.assertEqual(self.capture(), 0)
        self.assertEqual(self.edb()["pending"], {"add": [], "drop": miss})
        self.assertEqual(h.invariants(self.fx)[0], {})


    def test_unreadable_inputs_exit_75(self):
        """A room file that is not a database, a keystore of the wrong shape and a missing chat_data are errors of
        their container or origin (75); the other rooms still commit."""
        self.fx.standard()
        (self.fx.backup / "101.sqlite").write_bytes(b"not a database" * 100)
        self.assertEqual(h.capture(self.fx, ["backup_decrypted"]), 75)
        m = h.manifests(self.fx)[-1]
        o = m["origins"]["backup_decrypted"]
        self.assertEqual((o["containers"][canon.source_id("101.sqlite")]["status"], o["notes"].get("read_error")), ("error", 1))
        self.assertTrue(any(s["origin"] == "backup_decrypted" for s in m["segments"]))
        self.fx.keystore.write_text("[]", encoding="utf-8")           # JSON, but not an object
        for why in ("wrong-shape keystore", "missing chat_data"):
            with self.subTest(why):
                self.assertEqual(self.capture(), 75)
                self.assertEqual((self.edb()["status"], h.manifests(self.fx)[-1]["segments"]), ("error", []))
                self.keystore()
                shutil.rmtree(self.cd, ignore_errors=True)


class TestEdbTwoPhase(EdbBase):
    def test_pending_absent_drop_and_rooms_not_read(self):
        """A missing row is pending, then absent at the next clean read of its room (src and src_asof_s the room's);
        one seen again is dropped. A room gone or without a key this run leaves its pending rows as they are."""
        self.room(51, rows(51, 1, 40))
        self.room(52, rows(52, 1, 40))
        self.assertEqual(self.capture(), 0)
        self.room(51, rows(51, 1, 37))
        self.room(52, rows(52, 1, 39))
        self.assertEqual(self.capture(), 0)
        self.assertEqual(self.edb()["pending"], {"add": ["kakao:51:msg:38", "kakao:51:msg:39", "kakao:51:msg:40",
                                                         "kakao:52:msg:40"], "drop": []})
        self.room(51, rows(51, 1, 37) + rows(51, 40, 40))
        (self.cd / "chatLogs_52.edb").replace(self.plain / "52.edb")
        self.assertEqual(self.capture(), 0)
        asof = (self.cd / "chatLogs_51.edb").stat().st_mtime_ns // 1_000_000_000
        self.assertEqual((self.edb()["pending"], self.edb()["counts"], self.edb()["notes"]),
                         ({"add": [], "drop": ["kakao:51:msg:40"]}, {"put": 0, "absent": 2}, {"room_gone": 1}))
        self.assertEqual([(r["key"], r["rev"], r["src"], r["src_asof_s"]) for r in h.records(self.fx) if r["op"] == "absent"],
                         [("kakao:51:msg:38", 2, sid(51), asof), ("kakao:51:msg:39", 2, sid(51), asof)])
        (self.plain / "52.edb").replace(self.cd / "chatLogs_52.edb")
        key = self.keys.pop(52)
        self.keystore()
        self.assertEqual(self.capture(), 0)
        self.assertEqual((self.cont(52)["status"], self.state("SELECT key FROM heads WHERE pending > 0")),
                         ("no_key", [("kakao:52:msg:40",)]))
        self.keys[52] = key
        self.keystore()
        self.assertEqual(self.capture(), 0)
        self.assertEqual((self.last_records(), self.state("SELECT key FROM heads WHERE pending > 0")),
                         ([("kakao:52:msg:40", "absent", 2)], []))
        self.assertEqual((h.replay_diff(self.fx), h.invariants(self.fx)[0]), (0, {}))

    def test_the_shrink_guard_commits_puts_and_drops(self):
        """A run that observes less than 90% of what its clean rooms held is suspect: no row turns pending or absent,
        but its puts and its drops commit."""
        self.room(61, rows(61, 1, 40))
        self.room(62, rows(62, 1, 40))
        self.assertEqual(self.capture(), 0)
        self.room(62, rows(62, 1, 39))
        self.assertEqual(self.capture(), 0)
        self.room(61, rows(61, 1, 20))                         # 20 of 86 keys missing
        self.room(62, rows(62, 1, 41))                         # 40 seen again, 41 new
        self.assertEqual(self.capture(), 3)
        d = self.edb()
        self.assertEqual((d["status"], d["notes"], d["counts"], d["pending"]),
                         ("suspect", {"shrink_guard": 1}, {"put": 1, "absent": 0}, {"add": [], "drop": ["kakao:62:msg:40"]}))
        self.assertEqual((self.last_records(), self.state("SELECT key FROM heads WHERE pending > 0")),
                         ([("kakao:62:msg:41", "put", 1)], []))

    def test_rekeyed_room_and_the_state_tables(self):
        """A room whose header fails under a salt other than the one edb_salt holds is rekeyed (no record); with its new
        key the room record is put with the new salt, edb_salt follows, schema_base keeps each table's rev-1 columns."""
        self.room(71, rows(71, 1, 3))
        self.room(72, rows(72, 1, 3))                           # read clean: the guard sees an observed room
        self.assertEqual(self.capture(), 0)
        fp = self.state("SELECT chat_id, salt_fp FROM edb_salt")
        E.place_room(self.fx, 71, rows(71, 1, 3), E.key_for(710), salt=b"\x07" * 16)      # the store keeps the old key
        self.assertEqual(self.capture(), 0)
        self.assertEqual((self.cont(71)["status"], self.edb()["notes"], self.last_records(),
                          self.state("SELECT chat_id, salt_fp FROM edb_salt")), ("rekeyed", {"gate_header": 1}, [], fp))
        self.keys[71] = E.key_for(710)
        self.keystore()
        self.assertEqual(self.capture(), 0)
        self.assertEqual((sorted(c["status"] for c in self.edb()["containers"].values()), self.last_records(),
                          self.state("SELECT chat_id, salt_fp FROM edb_salt")),
                         (["clean", "clean"], [("kakao:71", "put", 2)],
                          [("71", hashlib.sha256(b"\x07" * 16).hexdigest()[:16])] + fp[1:]))
        self.assertEqual(self.state("SELECT origin, key FROM schema_base WHERE key LIKE 'kakao:71@%'"),
                         [("edb", "kakao:71@chatLogHistory"), ("edb", "kakao:71@chatLogs")])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_a_room_the_core_stops_reading_leaves_no_image(self):
        """Its rows stopped at a repeated key (dup_key), the room's cleanup still removes the plaintext image: the rows
        are closed first, so the database file is no longer held open."""
        self.room(91, rows(91, 1, 3))
        self.room(92, rows(92, 1, 3))
        real_rows, real_remove, left = src_kakao_edb.dumper.iter_room_obs, fsio.remove_file, []

        def twice(con, chat, *a, **kw):
            for row in real_rows(con, chat, *a, **kw):
                yield row
                if chat == "91" and row[0] == "msg":          # while the table's cursor is open
                    yield row

        def remove(path):
            real_remove(path)
            if Path(path).suffix == ".sqlite":
                left.append(Path(path).exists())
        with mock.patch.object(src_kakao_edb.dumper, "iter_room_obs", twice), mock.patch.object(fsio, "remove_file", remove):
            self.assertEqual(self.capture(), 0)
        self.assertEqual((self.cont(91)["status"], self.edb()["notes"], left), ("unreadable", {"dup_key": 1}, [False, False]))


class TestEdbNewFile(EdbBase):
    """The client made the file of room 61 anew: it has another salt, and what the old one held is mostly not in it."""

    OLD = "옛 파일의 이야기"

    def setUp(self):
        super().setUp()
        self.room(61, rows(61, 1, 80, text=self.OLD))
        self.room(62, rows(62, 1, 40))
        self.assertEqual(self.capture(), 0)

    def new_file(self, n, rs, key=None):
        """The nth file after the first; the keystore has its key."""
        self.keys[61] = key or E.key_for(6100 + n)
        E.place_room(self.fx, 61, rs, self.keys[61], salt=bytes([n]) * 16)
        self.keystore()

    def src(self):
        """The container that holds room 61 now."""
        return self.state("SELECT src FROM heads WHERE key='kakao:61'")[0][0]

    def run_(self):
        """(exit code, status, put, absent, pending) of one capture."""
        rc, o = self.capture(), self.edb()
        return rc, o["status"], o["counts"]["put"], o["counts"]["absent"], o["pending"]["add"]

    def test_what_only_the_old_file_held_is_neither_absent_nor_the_guards(self):
        self.new_file(1, rows(61, 78, 80, text=self.OLD) + rows(61, 81, 85))
        self.assertEqual(self.run_(), (0, "ok", 6, 0, []))                      # five messages and the room
        self.assertEqual((self.edb()["notes"], sorted(self.edb()["containers"])), ({}, sorted([self.src(), sid(62)])))
        self.assertNotEqual(self.src(), sid(61))
        for _ in range(2):
            self.assertEqual(self.run_(), (0, "ok", 0, 0, []))
        self.assertEqual(self.state("SELECT op, COUNT(*) FROM heads WHERE key LIKE 'kakao:61:msg:%' GROUP BY op"),
                         [("put", 85)])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_the_old_messages_are_found_and_not_gone(self):
        self.new_file(1, rows(61, 81, 85))
        for _ in range(3):
            self.assertEqual(self.capture(), 0)
        cfg = self.fx.config_path
        self.assertEqual(h.run_rawsearch(["index", "--config", cfg, "--json"])[0], 0)
        _rc, out, _err = h.run_rawsearch(["kakaotalk", "--config", cfg, "--json", "--fields", "all", "--limit", "100",
                                          self.OLD])
        found = json.loads(out)
        self.assertEqual((found["total"], {r["gone"] for r in found["rows"]}), (80, {False}))

    def test_a_message_deleted_from_the_new_file_becomes_absent(self):
        self.new_file(1, rows(61, 71, 90))
        self.assertEqual(self.run_()[:2], (0, "ok"))
        self.new_file(1, rows(61, 71, 87) + rows(61, 89, 90))
        self.assertEqual(self.run_(), (0, "ok", 0, 0, ["kakao:61:msg:88"]))
        self.assertEqual(self.run_(), (0, "ok", 0, 1, []))
        self.assertEqual([(r["key"], r["src"]) for r in h.records(self.fx) if r["op"] == "absent"],
                         [("kakao:61:msg:88", self.src())])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_a_second_new_file_and_the_first_one_again(self):
        held = {self.src()}
        for n, (a, b) in ((1, (81, 160)), (2, (161, 240))):
            self.new_file(n, rows(61, a, b))
            self.assertEqual([self.run_(), self.run_()], [(0, "ok", b - a + 2, 0, []), (0, "ok", 0, 0, [])])
            held.add(self.src())
            self.assertEqual(len(held), n + 1)
        self.new_file(1, rows(61, 81, 160))                                     # as a restored folder brings it
        self.assertEqual([self.run_(), self.run_()], [(0, "ok", 1, 0, []), (0, "ok", 0, 0, [])])
        self.assertEqual(h.replay_diff(self.fx), 0)
        # the records of the tables' columns are the same in each file and stay under the first one's container
        self.assertLessEqual(h.invariants(self.fx)[0].keys(), {"kinds_mismatch"})

    def test_the_guard_trips_for_a_room_that_shrinks_in_its_file(self):
        self.room(61, rows(61, 1, 20, text=self.OLD))                           # the file it had from the start
        self.assertEqual(self.run_(), (3, "suspect", 0, 0, []))
        self.new_file(1, rows(61, 81, 160))
        self.assertEqual(self.run_()[:2], (0, "ok"))
        self.new_file(1, rows(61, 81, 100))                                     # and the new one
        self.assertEqual(self.run_(), (3, "suspect", 0, 0, []))
        self.assertEqual(self.edb()["notes"], {"shrink_guard": 1})

    def test_a_file_replaced_after_the_rooms_were_listed_is_read_the_next_time(self):
        """With a key that opens both, its rows would pass for those of the old file."""
        real, new = src_kakao_edb.stable_read, [rows(61, 81, 85)]

        def replaced(main_p, wal_p):
            if main_p.name == "chatLogs_61.edb" and new:
                self.new_file(1, new.pop(), key=self.keys[61])
            return real(main_p, wal_p)
        with mock.patch.object(src_kakao_edb, "stable_read", replaced):
            self.assertEqual(self.run_(), (0, "ok", 0, 0, []))
        self.assertEqual((self.cont(61)["status"], self.edb()["notes"]), ("unstable", {"unstable": 1}))
        self.assertEqual(self.run_(), (0, "ok", 6, 0, []))
        self.assertNotEqual(self.src(), sid(61))

    def torn(self, chat):
        """The client has written half of the first page of a room's file when that page alone is read next."""
        real, left = fsio.read_shared, [chat]

        def read(path, limit=None, retries=6):
            data = real(path, limit, retries)
            if limit == E.PAGE and left and Path(path).name == f"chatLogs_{left[0]}.edb":
                left.clear()
                return data[:E.PAGE // 2] + bytes(E.PAGE // 2)
            return data
        return mock.patch.object(fsio, "read_shared", read)

    def test_a_new_file_whose_first_page_was_half_written_is_read_the_next_time(self):
        """It has the new salt and does not open yet, so its rows would be filed under the old container for good."""
        for n, first, put in ((1, 81, 6), (2, 86, 6), (1, 81, 1)):          # the last as a restored folder brings it
            with self.subTest(n=n, put=put):
                held = self.src()
                self.new_file(n, rows(61, first, first + 4))
                with self.torn(61):
                    self.assertEqual(self.run_(), (0, "ok", 0, 0, []))
                self.assertEqual((self.src(), self.edb()["containers"][held]["status"], self.edb()["notes"]),
                                 (held, "unstable", {"unstable": 1}))
                self.assertEqual([self.run_(), self.run_()], [(0, "ok", put, 0, []), (0, "ok", 0, 0, [])])
                self.assertNotEqual(self.src(), held)

    def test_a_half_written_first_page_of_a_file_that_is_not_new(self):
        """The room is read then, as is one that no run has read before."""
        self.room(63, rows(63, 1, 3))
        for chat, put in ((63, 6), (61, 0)):
            with self.subTest(chat=chat), self.torn(chat):
                self.assertEqual((self.run_(), self.cont(chat)["status"]), ((0, "ok", put, 0, []), "clean"))

    def test_a_new_file_that_was_taken_for_the_old_one(self):
        """An older capture recorded its salt under the container of the old file, so each run since is suspect. With
        the first salt back in edb_salt by hand the next run sees the new file, and the table is the ledger's again."""
        def salt(fp):
            path = self.fx.data_root / "raw" / ".state" / "state.sqlite"
            with contextlib.closing(sqlite3.connect(path)) as con, con:
                con.execute("UPDATE edb_salt SET salt_fp=? WHERE chat_id='61'", (fp,))
        first, new = (hashlib.sha256(s).hexdigest()[:16]
                      for s in (hashlib.sha256(b"salt-61").digest()[:16], b"\x01" * 16))
        self.new_file(1, rows(61, 81, 85))
        salt(new)
        for put in (6, 0):
            self.assertEqual((self.run_(), self.src()), ((3, "suspect", put, 0, []), sid(61)))
        self.assertEqual(h.replay_diff(self.fx), 0)                             # what the older capture left
        salt(first)
        self.assertEqual((self.run_(), self.last_records()), ((0, "ok", 1, 0, []), [("kakao:61", "put", 3)]))
        self.assertNotEqual(self.src(), sid(61))
        self.assertEqual(self.state("SELECT salt_fp FROM edb_salt WHERE chat_id='61'"), [(new,)])
        self.assertEqual((self.run_(), h.replay_diff(self.fx)), ((0, "ok", 0, 0, []), 0))
