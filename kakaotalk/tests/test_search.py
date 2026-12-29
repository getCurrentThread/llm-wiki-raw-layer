# -*- coding: utf-8 -*-
"""kakaotalk on rawlayer/core/search.py, built from a real three-round capture ledger: incremental == rebuild, hidden /
never-indexed rows, hit fields, the fold's purge and origin bits. Not covered, on purpose: source precedence
(kakao.merge), filter/mode variants (core)."""
import json
import os
import sqlite3
import unittest
from contextlib import closing

from rawlayer.core import search as s
from kakaotalk import search as kakao
from kakaotalk.tests import edbfix as E
from kakaotalk.tests.fixtures import BIG, Fixture, make_room, make_user_db
from tests.core import appfix

BACKUP = 4      # the origin bit the index on disk stores (kakao.RANK)
FOLD_CASES = 80
A_ALPHA, A_CHARLIE, A_DELTA, A_NONAME = 11, 13, 14, 15
kst = appfix.kst


def mrow(chat, log, ts, author, text, typ=1, deleted=0):
    """One chatLogs row as the room DBs hold it."""
    return (log, chat, typ, author, text, ts, deleted, 0, 0, 0, 0)


class KakaoScenario:
    """101 backup only (a 2^53+1 logId); 301 edb (30 rows) + rows 8, 9 also in the backup. Round 2: 301 edits L5, deletes L6 for everyone (type | 0x4000, base64 body), loses
    L7 and L8, gains L31; author 14 renamed. Round 3: same inputs, so edb writes `absent` for L7 (gone) and L8 (the backup holds it)."""

    def __init__(self):
        self.fx, self.rounds, self.keys = Fixture(), 0, {}

    @staticmethod
    def edb301(rnd):
        text = {5: "수정 전 문장", 6: "곧 삭제될 메시지", 7: "사라질 메시지 칠", 8: "라이브에도 있는 팔"}
        out = {i: mrow(301, i, kst(2024, 12, 1, 9) + i * 3600, A_DELTA if i % 2 else A_ALPHA, text.get(i, f"edb 메시지 {i}"))
               for i in range(1, 31)}
        if rnd >= 2:
            out[5] = mrow(301, 5, out[5][5], A_DELTA, "수정 후 문장")
            out[6] = mrow(301, 6, out[6][5], A_ALPHA, "QUJDREVGR0g=", typ=1 | 0x4000)
            del out[7], out[8]
            out[31] = mrow(301, 31, kst(2024, 12, 5, 9), A_DELTA, "새로 온 메시지 10월에")
        return [out[i] for i in sorted(out)]

    def next_round(self):
        """Write the next round's inputs and capture both origins; returns capture's exit code."""
        self.rounds += 1
        rnd, fx = self.rounds, self.fx
        room101 = [mrow(101, 1, kst(2024, 9, 2, 10), A_ALPHA, "회의는 10월에 합니다"), mrow(101, 4, kst(2024, 10, 20, 14), A_CHARLIE, "API 키 발급 완료"),
                   mrow(101, 6, kst(2024, 11, 6, 8), A_ALPHA, "100% 출석 체크"), mrow(101, BIG, kst(2024, 11, 8, 10), A_NONAME, "큰 번호 메시지")]
        for chat, rows in ((101, room101), (301, [r for r in self.edb301(1) if r[0] in (8, 9)])):
            (fx.backup / f"{chat}.sqlite").unlink(missing_ok=True)
            make_room(fx.backup / f"{chat}.sqlite", chat, 0, [(l, c, t, a, m, None, ts, d, p) for l, c, t, a, m, ts, d, p, *_ in rows])
        titles = {"101": "스터디 방" if rnd < 2 else "개명된 방", "301": "Edb 방 301"}
        (fx.backup / "_manifest.json").write_text(json.dumps({"decrypted": [{"chatId": c, "title": t} for c, t in titles.items()]}), encoding="utf-8")
        # the account's display name wins over the owner's alias (Alpha's differing alias)
        make_user_db(fx.backup / "TalkUserDB.sqlite", {A_ALPHA: ("Alpha", "알파 별칭"), A_CHARLIE: ("Charlie", None), A_DELTA: ("Delta" if rnd < 2 else "Delta Two", None)})
        E.place_room(fx, 301, self.edb301(rnd), self.keys.setdefault(301, E.key_for(301)), hist=[(5, 0, "수정 전 문장")])
        E.write_keystore(fx.keystore, self.keys)
        return appfix.capture(fx, ["backup_decrypted", "edb"])


def rs(*argv):
    return appfix.run_rawsearch(argv)


def dump(con):
    """Everything the fold derives from the records (row ids excluded); the FTS index must agree with its rows."""
    con.execute("INSERT INTO kakao_fts(kakao_fts) VALUES('integrity-check')")
    out = {"kakao": sorted(tuple(r) for r in con.execute(
        "SELECT chat_id, log_id, log_no, ts, room, sender, author_id, type, origins, source, edited, deleted, gone,"
        " message, ng FROM kakao")),
           "ksrc": sorted(tuple(r) for r in con.execute(
               "SELECT k.chat_id, k.log_id, s.origin, s.rev, s.seq, s.held, s.th, s.deleted, s.ts, s.author_id, "
               "s.type, s.edited, s.has_text FROM ksrc s JOIN kakao k ON k.id = s.mid"))}
    for t in ("texts", "img_text", "room_src", "authors", "rooms", "counts"):
        out[t] = sorted(tuple(r) for r in con.execute(f"SELECT * FROM {t}"))
    return out


def search(cfg, *args):
    rc, out, err = rs("kakaotalk", "--config", cfg, "--json", "--fields", "all", *args)
    assert rc == 0, f"rc={rc} err={err}"
    return json.loads(out)


def keys(env):
    return sorted(r["key"] for r in env["rows"])


def k(chat, log):
    return f"kakao:{chat}:msg:{log}"


@unittest.skipUnless(os.name == "nt", "the encrypted fixture needs a Windows sqlite3.dll")
class Scenario(unittest.TestCase):
    """One three-round ledger, indexed incrementally after each round; the rebuild test works on a clone."""

    @classmethod
    def setUpClass(cls):
        cls.sc = KakaoScenario()
        cls.cfg = cls.sc.fx.config_path
        for _rnd in (1, 2, 3):
            assert cls.sc.next_round() == 0
            rc, _out, err = rs("index", "--config", cls.cfg, "--json")
            assert rc == 0, err
        cls.records = appfix.records(cls.sc.fx)

    @classmethod
    def tearDownClass(cls):
        appfix.force_rmtree(cls.sc.fx.base)

    def test_incremental_equals_rebuild(self):
        """For all ledgers mixing the scenario's records with synthetic ones (any origin, any op, stale revisions,
        texts, tombstones, senders, titles, texts of photos), cut into manifests and catch-up runs at random: catching up run by run
        gives the index one full build gives (invariant)."""
        texts = ("수정 전 문장", "수정 후 문장", "  ", "", None, {"$b64": "QUJD"}, 7)
        revs = {}

        def synthetic(rng):
            origin, chat = rng.choice((*kakao.RANK, kakao.IMAGES)), rng.choice(("101", "301", "9"))
            log = rng.choice((5, 8, BIG))
            key = f"kakao:{chat}:imgtext:{log}:{rng.randint(0, 1)}" if origin == kakao.IMAGES else \
                rng.choice((f"kakao:{chat}", f"kakao:{chat}:msg:{log}"))
            revs[origin, key] = rev = revs.get((origin, key), 0) + rng.choice((1, 1, 1, 0))
            op, native, derived = rng.choice(("put", "put", "put", "absent", "purged")), None, None
            if op == "put" and ":msg:" in key:
                native = {"message": rng.choice(texts), "type": rng.choice((1, 1 | 0x4000, 0, 52, None)),
                          "authorId": rng.choice((A_ALPHA, A_DELTA, None)), "sendAt": kst(2024, 12, rng.randint(1, 3)),
                          "deleted": rng.choice((0, 0, 1))}
                derived = {"sender": rng.choice(("Alpha", "Delta", "", "123"))}
            elif op == "put" and origin == kakao.IMAGES:
                native = {"outcome": "text", "text": rng.choice(texts)}
            elif op == "put":
                derived = {"title": rng.choice(("방", "개명된 방", ""))}
            return {"v": 1, "kind": "msg" if ":msg:" in key else "imgtext" if ":imgtext:" in key else "room", "origin": origin, "key": key, "rev": rev,
                    "op": op, "native": native, "derived": derived, "ts_ms": None}

        def check(rng):
            revs.clear()
            recs = [r if rng.random() < 0.7 else synthetic(rng) for r in self.records if rng.random() < 0.8]
            recs += [synthetic(rng) for _ in range(rng.randint(0, 20))]
            runs = appfix.cut_runs(rng, recs)
            with closing(appfix.fold_index(kakao.APP, runs, False)) as caught_up, closing(appfix.fold_index(kakao.APP, runs, True)) as built:
                self.assertEqual(dump(caught_up), dump(built))
        appfix.forall(check, FOLD_CASES)

    def test_hidden_and_never_indexed(self):
        self.assertEqual(search(self.cfg, "삭제될")["total"], 0)
        env = search(self.cfg, "삭제될", "--include-deleted")
        self.assertEqual(([r["key"] for r in env["rows"]], env["rows"][0]["deleted"]), ([k(301, 6)], True))
        self.assertEqual(search(self.cfg, "QUJDREVGR0g", "--include-deleted")["total"], 0)    # the base64 body
        env = search(self.cfg, "수정 전", "--include-deleted")            # edited-away text: only the new text is found
        self.assertEqual((env["total"], env["relaxed"], keys(env)), (1, True, [k(301, 5)]))
        gone = search(self.cfg, "사라질")["rows"][0]
        self.assertEqual((gone["gone"], gone["origins"]), (True, []))
        both = search(self.cfg, "라이브에도")["rows"][0]                  # edb's absent cleared its bit, the backup holds it
        self.assertEqual((both["gone"], both["origins"], both["source"]), (False, ["backup_decrypted"], "backup_decrypted"))
        h = search(self.cfg, "수정", "--context", "2")["rows"][0]          # context hides the deleted neighbour
        self.assertEqual([c["log_id"] for c in h["context"]], ["3", "4", "5", "7", "8"])

    def test_hit_fields(self):
        h = search(self.cfg, "큰 번호")["rows"][0]
        self.assertEqual((h["log_id"], h["chat_id"], h["key"], h["sender"], h["author_id"], h["origins"], h["date"]),
                         (str(BIG), "101", k(101, BIG), "", "15", ["backup_decrypted"], "2024-11-08 10:00"))
        self.assertEqual(h["cursor"], f"{h['ts']}.{BIG}.{h['id']}")
        self.assertEqual(search(self.cfg, "수정 후")["rows"][0]["sender"], "Delta Two")      # the newest name of a renamed author


class TestApplier(unittest.TestCase):
    """The fold on hand-made records."""

    def setUp(self):
        self.con = appfix.empty_index(kakao.APP, False)
        self.addCleanup(self.con.close)
        self.st = s.new_state(kakao.APP, False)

    def rec(self, origin, key, rev, op="put", native=None):
        return {"v": 1, "kind": "msg", "origin": origin, "key": key, "rev": rev, "op": op, "native": native, "derived": None, "ts_ms": None}

    def test_origin_bits(self):
        """For every origin o: ORIGIN_OF[RANK[o]] == o, and every stored mask 0..7 decodes to what it decoded to while
        bit 1 named the macOS origin, less that origin: no origin takes bit 1 (6b055d1). Exhaustive."""
        before = {"edb": 0, "mac_db": 1, "backup_decrypted": 2}
        self.assertEqual({o: kakao.ORIGIN_OF[r] for o, r in kakao.RANK.items()}, {o: o for o in kakao.RANK})
        self.assertNotIn(1, kakao.RANK.values())
        for mask in range(8):
            self.assertEqual(kakao.origin_names(mask), [o for o, r in before.items() if mask >> r & 1 and o != "mac_db"])

    def test_a_recent_message_comes_before_an_old_one_of_one_word(self):
        """Among messages shorter than the average the newest comes first, not the shortest."""
        texts = ["회의", "회의 언제", "내일 회의 자료 준비"] + ["점심에 무엇을 먹을지 이야기하는 다른 대화입니다"] * 9
        appfix.fold_manifest(self.con, kakao.APP, self.st, 1, [
            self.rec("backup_decrypted", f"kakao:9:msg:{i}", 1, native={"message": t, "type": 1, "sendAt": kst(2024, 12, 1) + i})
            for i, t in enumerate(texts, 1)])
        app, self.con.row_factory = s.complete(kakao.APP), sqlite3.Row
        a = s.search_parser(app).parse_args(["회의"])
        got = s.hits(self.con, app, a, s.compile_query("회의")[0], s.filters(app, a, 0), 0)
        self.assertEqual([r["log_id"] for r in got["rows"]], ["3", "2", "1"])

    def test_purge_stale_and_bad_records(self):
        key = "kakao:9:msg:1"
        appfix.fold_manifest(self.con, kakao.APP, self.st, 1, [self.rec("backup_decrypted", key, 1, native={"message": "원문 텍스트", "type": 1})])
        self.assertEqual(self.con.execute("SELECT origins, gone, message, deleted FROM kakao").fetchone(), (BACKUP, 0, "원문 텍스트", 0))
        appfix.fold_manifest(self.con, kakao.APP, self.st, 2, [self.rec("backup_decrypted", key, 1, native={"message": "다른 것"}),   # stale rev
                                             self.rec("backup_decrypted", key, 2 ** 63, native={"message": "큰 것"}),    # no rev of SQLite
                                             None])                                                              # no shape
        counts = dict(self.con.execute("SELECT k, n FROM counts"))
        self.assertEqual((counts["stale_rev"], counts["bad_record"]), (1, 2))
        appfix.fold_manifest(self.con, kakao.APP, self.st, 3, [self.rec("backup_decrypted", key, 2, op="purged")])
        origins, _gone, message, _d = self.con.execute("SELECT origins, gone, message, deleted FROM kakao").fetchone()
        self.assertEqual((origins & BACKUP, message), (0, ""))

