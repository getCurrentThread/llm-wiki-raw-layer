# -*- coding: utf-8 -*-
"""mattermost on rawlayer/core/search.py, on a real capture ledger (two rounds: an edit, a deleted reply, a rename, a
moved channel file): incremental index == full rebuild, hidden and kept text, hit fields, collect on the registered
APP, and the fold of a purge on hand-made records."""
import json
import random
import shutil
import sqlite3
import unittest
from pathlib import Path

from rawlayer import collect, registry
from rawlayer.capture import fsio
from rawlayer.core import search as s
from rawlayer.search import fts
from mattermost.search import APP
from mattermost.tests.fixtures import TEST_PARENT, Fixture, post
from tests.core import appfix as h
from tests.core import test_fts as tf

COLS = ("post_id, rev, seq, held, channel_id, channel, team, ts, ts_ms, sender, user_id, type, body_from, root_id, "
        "reply_count, file_ids, files, stored, edited, deleted, system, gone, own, message, ng")
USERS = {u: {"username": n, "first_name": "", "last_name": "", "nickname": ""} for u, n in (("u1", "alpha"), ("u2", "bravo"))}

T0, FOLD_CASES = 1_700_000_000_000, 150


def rs(*argv):
    return h.run_rawsearch(argv)


def search(cfg, *args):
    rc, out, err = rs("mattermost", "--config", cfg, "--json", "--fields", "all", *args)
    assert rc == 0, err
    return json.loads(out)


def posts(env):
    return sorted(r["post_id"] for r in env["rows"])


def dump(data_root):
    """Everything the index derives from the ledger."""
    con = sqlite3.connect(fsio.ro_uri(Path(data_root) / "index" / "mattermost.sqlite", immutable=False), uri=True)
    try:
        return {t: sorted(con.execute(sql)) for t, sql in [("matter", f"SELECT {COLS} FROM matter")] +
                [(t, f"SELECT * FROM {t}") for t in ("ch_src", "users", "blobs", "img_text", "channels", "counts")]}
    finally:
        con.close()


def ms(d, hh, mi=0):
    return h.kst(2024, 10, d, hh, mi) * 1000


def channels(rnd):
    ca = [post("p1", "ca", "회의는 10월에 합니다", ms(1, 9), user="u1"),
          post("p2", "ca", "배포 준비", ms(2, 10), user="u2", reply_count=1),
          post("p3", "ca", "배포 답글 둘", ms(3, 9, 30), root="p2", user="u1"),
          post("p4", "ca", "alpha joined the channel.", ms(4, 9), type="system_join_channel")]
    if rnd == 2:
        ca += [post("p1", "ca", "수정 후 문장", ms(1, 9), user="u1", edit_at=ms(5, 9)),
               post("p3", "ca", "", ms(3, 9, 30), root="p2", user="u1", delete_at=ms(6, 9))]
    return {"ca": {"path": "o/ca.jsonl", "display": "개발 채널", "name": "dev", "team": "team-a", "posts": ca},
            "cb": {"path": f"o/cb{rnd}.jsonl", "display": "web_dev 공지" if rnd == 1 else "공지 이전",
                   "posts": [post("p5", "cb", "3시에 보자", ms(7, 15), user="u2")]}}


class TestSearch(unittest.TestCase):
    """One two-round ledger, indexed incrementally after each round."""

    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        cls.addClassCleanup(h.force_rmtree, cls.fx.base)
        for rnd in (1, 2):
            shutil.rmtree(cls.fx.mm / "posts", ignore_errors=True)       # a moved channel file leaves no copy
            cls.fx.mm_write(channels(rnd), USERS)
            assert h.capture(cls.fx, ["mm_archive"]) == 0
            rc, _out, err = rs("index", "--config", cls.fx.config_path, "--json")
            assert rc == 0, err
        cls.cfg = cls.fx.config_path

    def test_incremental_equals_rebuild(self):
        flags = ["--include-deleted", "--include-system", "--limit", "100"]
        answers = lambda cfg: {q: (posts(search(cfg, "-q", q, *flags)), search(cfg, "-q", q, "--mode", "count")["total"])  # noqa: E731
                               for q in ("10월", "수정", "배포", "3시", "joined", "답글")}
        base, cfg, dr = h.clone_data_root(self.fx.data_root, TEST_PARENT)
        self.addCleanup(h.force_rmtree, base)
        rc, out, _err = rs("index", "--config", cfg, "--json", "--rebuild")
        rep = json.loads(out)["mattermost"]
        self.assertEqual((rc, rep["action"], rep["seq"], rep["manifests"]), (0, "rebuilt", 2, 2))
        self.assertEqual(dump(dr), dump(self.fx.data_root))
        self.assertEqual(answers(cfg), answers(self.cfg))

    def test_hidden_and_kept_text(self):
        self.assertEqual(search(self.cfg, "답글")["total"], 0)             # the deleted reply is hidden...
        env = search(self.cfg, "답글", "--include-deleted")                # ...but its captured text is kept
        self.assertEqual((posts(env), env["rows"][0]["deleted"], env["rows"][0]["text"]), (["p3"], True, "배포 답글 둘"))
        self.assertEqual((search(self.cfg, "joined")["total"], posts(search(self.cfg, "joined", "--include-system"))),
                         (0, ["p4"]))
        env = search(self.cfg, "수정")
        self.assertEqual((posts(env), env["rows"][0]["edited"]), (["p1"], True))
        self.assertEqual(search(self.cfg, "회의는", "--include-deleted", "--include-system")["total"], 0)  # replaced text

    def test_hit_fields_follow_the_channel_move_and_rename(self):
        row = search(self.cfg, "3시")["rows"][0]
        self.assertEqual((row["key"], row["channel_id"], row["channel"], row["sender"], row["date"], row["cursor"]),
                         ("mm:post:p5", "cb", "공지 이전", "bravo", "2024-10-07 15:00", f"{ms(7, 15)}.p5"))
        self.assertEqual(search(self.cfg, "배포 답글", "--include-deleted")["rows"][0]["root_id"], "p2")

    def test_collect_reads_the_app(self):
        """collect's path (rawlayer/commands/collect.py) on the registered APP: open, stamp check, export."""
        app = s.complete(registry.search_modules()["mattermost"].APP)
        con, _meta, fresh = s.open_search(self.fx.data_root, app)
        self.addCleanup(con.close)
        self.assertEqual(sorted(s.containers(con, app)), ["ca", "cb"])
        rep = collect.export("mattermost", "chat", app, con, self.fx.base / "vault", dry_run=True)
        self.assertEqual((rep["files"], rep["written"], fresh["stale"]), (2, 2, False))


def rec(key, rev, op="put", native=None):
    return {"v": 1, "kind": key.split(":")[1], "origin": "mm_archive", "key": key, "rev": rev, "op": op,
            "native": native, "derived": {} if op == "put" else None, "ts_ms": None}


def fresh(case, full=False):
    con = h.empty_index(APP, full)
    case.addCleanup(con.close)
    return con


def fold(con, st, seq, recs):
    h.fold_manifest(con, APP, st, seq, recs)


class TestApplier(unittest.TestCase):
    """The fold on hand-made records."""

    def test_stale_absent_and_purged(self):
        con = fresh(self)
        st, key = s.new_state(APP, False), "mm:post:p1"
        row = lambda: con.execute("SELECT held, gone, message, channel_id FROM matter").fetchone()   # noqa: E731
        for seq, r in ((1, rec(key, 1, native={"message": "원문 텍스트", "channel_id": "c1", "create_at": 1})),
                       (2, rec(key, 1, native={"message": "다른 것"}))):     # a stale rev changes nothing
            fold(con, st, seq, [r])
        fold(con, st, 2, [rec(key, 2 ** 63, native={"message": "큰 것"})])       # nor one that SQLite cannot store
        counts = dict(con.execute("SELECT k, n FROM counts"))
        self.assertEqual((row(), counts["stale_rev"], counts["bad_record"]), ((1, 0, "원문 텍스트", "c1"), 1, 1))
        for seq, op, expected in ((3, "absent", (0, 1, "원문 텍스트", "c1")), (4, "purged", (0, 1, "", "c1"))):
            fold(con, st, seq, [rec(key, seq - 1, op=op)])
            self.assertEqual(row(), expected)
        self.assertEqual(con.execute("SELECT n, n_gone FROM channels WHERE channel_id='c1'").fetchone(), (1, 1))

    def test_catch_up_equals_rebuild(self):
        """appfix.check_catch_up over posts that move, change author, lose their text and get files, and the channel,
        user and blob records that label them, and the image texts that come before or after them (invariant)."""
        def make(rng):
            kind = rng.choice(("post", "post", "post", "ch", "user", "blob", "imgtext", "file"))
            who, at, text = rng.choice(("u1", "u2", "")), rng.choice(("c1", "c2", "")), rng.choice(("배포 계획", "edited", ""))
            native = {"post": {"message": text, "channel_id": at, "user_id": who, "create_at": rng.choice((0, T0, T0 + 1)),
                               "edit_at": rng.choice((0, T0)), "delete_at": rng.choice((0, 0, T0)), "root_id": "",
                               "type": rng.choice(("", "", "system_join")), "reply_count": rng.choice((0, "3")),
                               "file_ids": ["f1"], "metadata": {"files": [{"name": rng.choice(("a.pdf", ""))}]},
                               "props": rng.choice(({}, {"attachments": [{"title": text}]}))},
                      "ch": {"display": rng.choice(("Town", "Hall", "")), "channel_name": "town", "team_name": text},
                      "user": {"username": rng.choice(("kilo", "lima")), "first_name": text, "last_name": "", "nickname": ""},
                      "blob": {"post_id": rng.choice(("p1", "p2", "")), "sha256": "0", "size": 3, "path": text},
                      "imgtext": {"message": rng.choice(("mm:post:p1", "mm:post:p2", "mm:post:p9", "")),
                                  "n": rng.choice((0, 1)), "outcome": "text", "text": rng.choice((text, "포스터 글"))},
                      "file": {"name": text}}[kind]
            ident = rng.choice({"post": ("p1", "p2", "p3"), "ch": ("c1", "c2"), "user": ("u1", "u2")}.get(kind, ("f1", "f2")))
            return kind, f"mm:{kind}:{ident}", native, {}
        h.check_catch_up(self, APP, make, FOLD_CASES)

    def test_moved_channel_matches_full_build(self):
        recs = [(1, rec("mm:post:p1", 1, native={"message": "옮길 글", "channel_id": "cx"})),
                (1, rec("mm:post:p2", 1, native={"message": "남는 글", "channel_id": "cy"})),
                (2, rec("mm:post:p1", 2, native={"message": "옮길 글", "channel_id": "cy"})),
                (2, rec("mm:user:u1", 1, native={"username": "kilo"}))]
        inc, full = fresh(self), fresh(self, full=True)
        for con, is_full in ((inc, False), (full, True)):
            st = s.new_state(APP, is_full)
            for seq in (1, 2):
                fold(con, st, seq, [r for at, r in recs if at == seq])
        APP["finish"](full)
        for t in ("channels", "users", "ch_src"):
            self.assertEqual(sorted(inc.execute(f"SELECT * FROM {t}")), sorted(full.execute(f"SELECT * FROM {t}")), t)
        self.assertEqual(sorted(inc.execute(f"SELECT {COLS} FROM matter")), sorted(full.execute(f"SELECT {COLS} FROM matter")))
        self.assertEqual([r[0] for r in inc.execute("SELECT channel_id FROM channels")], ["cy"])


class FileNameProperty(unittest.TestCase):
    CORPORA = 40        # x 25 queries

    def test_query_matches_text_plus_file_names(self):
        """For all posts (0-3 files, a message or none) and queries made of the message, a file name or the junction
        between them: the rows a query returns are those the fts truth gives over the text plus the file names, as
        ng() holds them (e472adb)."""
        seen = dict.fromkeys(("files_body", "junction_hit", "name_only_hit", "exclude", "nonempty"), 0)
        for seed in range(self.CORPORA):
            rng = random.Random(seed)
            con, recs, truth = fresh(self), [], {}
            for i in range(rng.randint(5, 20)):
                msg = tf.gen_body(rng) if rng.random() < 0.7 else ""
                names = [n for n in (tf.gen_body(rng).strip() for _ in range(rng.randint(0, 3))) if n]
                native = {"message": msg, "channel_id": "c1", "create_at": 1,
                          "metadata": {"files": [{"id": f"f{j}", "name": n} for j, n in enumerate(names)]}}
                recs.append(rec(f"mm:post:p{i}", 1, native=native))
                text = msg.strip()
                truth[f"p{i}"] = text + "\n" + " ".join(names) if text and names else text or " ".join(names)
                seen["files_body"] += bool(names and not text)
            fold(con, s.new_state(APP, False), 1, recs)
            # terms come from the message, a file name, and the junction of the two
            pool = list(truth.values()) + [t[max(0, t.find("\n") - 2):t.find("\n") + 3] for t in truth.values() if "\n" in t]
            for _ in range(25):
                items = tf.gen_items(rng, pool)
                try:
                    q = fts.build_fts_query(tf.render_query(items))
                except fts.QueryError:
                    continue
                frm, where, params = fts.sql_parts(q, "matter", "matter_fts", text_col=APP["text_col"])
                got = {r[0] for r in con.execute(f"SELECT t.post_id FROM {frm} WHERE {' AND '.join(where) or '1'}", params)}
                want = {p for p, body in truth.items() if tf.t_query_matches(body, items)}
                self.assertEqual(got, want, f"seed={seed} query={tf.render_query(items)!r} truth={truth!r}")
                seen["nonempty"] += bool(want)
                seen["exclude"] += any(k == "neg" for k, *_ in items)
                seen["junction_hit"] += any("\n" in truth[p] and not tf.t_query_matches(truth[p].split("\n")[0], items)
                                            and not tf.t_query_matches(truth[p].split("\n")[1], items) for p in want)
                seen["name_only_hit"] += any("\n" in truth[p] and not tf.t_query_matches(truth[p].split("\n")[0], items)
                                             for p in want)
        for what, n in seen.items():    # keep the generator honest
            self.assertGreater(n, 20, f"only {n} cases with {what}")
