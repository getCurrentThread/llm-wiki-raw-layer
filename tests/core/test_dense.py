# -*- coding: utf-8 -*-
"""Dense retrieval (rawlayer.search.dense): URL policy, vec0 DLL refusals, embedding client (fake Ollama on loopback),
embed incremental + stamp, search --hybrid fallback. Not covered, on purpose: the real sqlite-vec DLL (absent here)."""
import argparse
import array
import contextlib
import hashlib
import http.server
import io
import json
import math
import os
import random
import shutil
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.core import appfix as h
from tests.core import toyfix as T
from rawlayer.search import dense, driver as drv, fts, index

DIMS = 64
T0 = 1_700_000_000


def fake_vector(text, dims=DIMS):
    """A deterministic bag of bigrams: texts that share bigrams point the same way."""
    v = [0.0] * dims
    for tok in fts.ng_tokens(text):
        if tok != fts.SEP:
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % dims] += 1.0
    return v if any(v) else [1.0] + [0.0] * (dims - 1)


class FakeOllama(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["model"] == "http500":
            self.send_error(500)
            return
        data = json.dumps({"embeddings": [fake_vector(t, body["dimensions"]) for t in body["input"]]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    log_message = lambda *_a: None  # noqa: E731


SERVER = URL = None


def setUpModule():
    global SERVER, URL
    SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=SERVER.serve_forever, args=(0.02,), daemon=True).start()   # a quick shutdown
    URL = f"http://127.0.0.1:{SERVER.server_address[1]}"


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()


class BruteStore(dense.Vec0):
    """vec_chunks as a plain table, KNN by brute-force cosine (the insert/delete SQL is Vec0's)."""

    @staticmethod
    def load(con):
        pass

    @staticmethod
    def create(con, dims):
        con.execute("CREATE TABLE IF NOT EXISTS vec_chunks(rowid INTEGER PRIMARY KEY, embedding BLOB NOT NULL, "
                    "ts_lo INTEGER, ts_hi INTEGER)")

    @staticmethod
    def knn(con, vec, k, since=None, until=None, ids=None):
        def dist(w):
            return 1 - sum(x * y for x, y in zip(vec, w)) / math.sqrt(sum(x * x for x in vec) * sum(y * y for y in w))
        rows = [(dist(array.array("f", b)), i) for i, b, lo, hi in con.execute("SELECT rowid, embedding, ts_lo, ts_hi FROM vec_chunks")
                if (since is None or hi >= since) and (until is None or lo <= until) and (ids is None or i in ids)]
        return [(i, d) for d, i in sorted(rows)[:k]]


class DtIndex(index.SourceIndex):
    name = "dt"
    origins = frozenset({"dt"})
    schema_version = extractor_version = "dt-1"
    fts_tables = ("rows_fts",)


SPEC = DtIndex()


class DtSearch(drv.SearchDriver):
    name, table, fts_table = "dt", "rows", "rows_fts"
    sort_cols = ("ts", "key")
    key_col, container_col, chunk_gap_s = "key", "room", 1800

    def hit(self, r, tz, marks, width):
        return {"id": r["id"], "key": r["key"], "room": r["room"]}

    def chunk_units(self, con, container):
        rows = con.execute("SELECT key, ts, message FROM rows WHERE room=? AND deleted=0 AND message!='' ORDER BY ts, key",
                           (container,)).fetchall()
        return "room " + container, [(r["key"], r["ts"], "someone: " + r["message"], False) for r in rows]


DRIVER = DtSearch(SPEC)
H = 3600
ROWS = [  # key, room, ts, message
    ("a1", "A", T0, "주간 회의 일정 공유합니다"),
    ("a2", "A", T0 + 60, "점심 메뉴 추천 받아요"),
    ("a3", "A", T0 + 3 * H, "배포 체크리스트 정리"),          # 3 h later: a new chunk in room A
    ("b1", "B", T0 + 10 * H, "서버 장애 보고서 작성"),
    ("b2", "B", T0 + 10 * H + 30, "장애 원인은 디스크 부족"),
]


def build_index(root, rows=ROWS, built_at="2026-01-01T00:00:00Z"):
    """A fresh index of rows (key, room, ts, message), every row at seq 1 (a rebuild starts the seqs over)."""
    path = index.index_path(root, SPEC)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as con:
        con.executescript(index.META_DDL)
        con.execute("CREATE TABLE rows(id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, room TEXT NOT NULL, "
                    "ts INTEGER NOT NULL, seq INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0, "
                    "message TEXT NOT NULL, ng TEXT NOT NULL)")
        con.execute(fts.fts_ddl("rows"))
        index.create_triggers(con, "rows", "rows_fts")
        con.executemany("INSERT INTO rows(key, room, ts, seq, message, ng) VALUES(?,?,?,1,?,?)",
                        [(k, r, ts, m, fts.ng_text(m)) for k, r, ts, m in rows])
        index._set_meta(con, **SPEC.stamp(), head_seq=1, built_at=built_at)
        con.commit()


def fast_embedder(url, model, dims, timeout=None):
    """Embedder without the HTTP round trip, which a property's cases cannot afford (the client is tested above)."""
    return lambda texts: [fake_vector(t, dims) for t in texts]


WORDS = "회의 일정 점심 메뉴 배포 체크리스트 서버 장애 보고서 디스크 메모리 원인".split()


def gen_rows(rng, n, first=0):
    """n rows (key, room, ts, message): mostly short, now and then long (a chunk then splits with overlap), now and
    then two hours after the one before (a new chunk)."""
    out, ts = [], T0 + first * 3 * H
    for i in range(first, first + n):
        ts += rng.choice((60, 60, 60, 2 * H))
        out.append((f"k{i}", rng.choice("ABCD"), ts, " ".join(rng.choices(WORDS, k=rng.choice((1, 3, 6, 150))))))
    return out


TERMS, FILL = ("zebra", "quokka", "walrus"), "lorem ipsum dolor amet".split()


def window_corpus(rng, first):
    """(rows, groups): chunks of 1-6 rows (two hours apart, so each is one chunk) holding the terms 0-5 rows apart;
    groups: [(keys, the terms of each row, ts_hi)]. first: the original failing input (24fb384), two terms in two
    neighbouring rows."""
    rows, groups, ng = [], [], 1 if first else rng.randint(1, 6)
    one = None if first or rng.random() < 0.85 else rng.randrange(ng)     # a chunk where one row holds every term
    gone = rng.choice(TERMS) if rng.random() < 0.15 else None             # a term no row holds
    for g in range(ng):
        n = 2 if first else rng.choice((1, 2, 3, 3, 4, 5, 6, 6))
        held = [{"zebra"}, {"quokka"}] if first else [set() for _ in range(n)]
        if g == one:
            held[rng.randrange(n)].update(TERMS)
        elif not first:                     # each term in a row of its own when the chunk has rows enough
            for term, i in zip(TERMS, rng.sample(range(n), 3) if n >= 3 else rng.choices(range(n), k=3)):
                if term != gone and rng.random() < 0.9:
                    held[i].add(term)
        room, keys, ts = rng.choice("AB"), [], T0 + g * 2 * H
        for i, terms in enumerate(held):
            words = rng.choices(FILL, k=rng.randint(1, 3)) + sorted(terms)
            rng.shuffle(words)
            keys.append(f"g{g}r{i}")
            rows.append((keys[-1], room, ts + 60 * i, " ".join(words)))
        groups.append((keys, held, ts + 60 * (n - 1)))
    return rows, groups


class UrlAndClient(unittest.TestCase):
    def test_only_loopback_ip_literals(self):
        for url, want in (("http://127.0.0.1", "http://127.0.0.1:80"), ("http://[::1]:8", "http://[::1]:8")):
            self.assertEqual(dense.check_url(url), want)
        for bad in ("https://127.0.0.1:1", "http://localhost:1", "http://10.0.0.1:1", "http://user@127.0.0.1:1",
                    "http://127.0.0.1:1/api", "http://127.0.0.1:99999", "", None, "http://127.0.0.1:1?x=1"):
            with self.subTest(url=bad), self.assertRaises(index.UsageError):
                dense.check_url(bad)

    def test_a_proxy_is_ignored_and_an_error_never_carries_the_text(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            self.assertEqual([len(v) for v in dense.Embedder(URL, "fake", DIMS)(["회의 일정", "점심"])], [DIMS, DIMS])
        with self.assertRaises(dense.EmbedError) as cm:
            dense.Embedder(URL, "http500", DIMS)(["비밀 본문 텍스트"])
        self.assertNotIn("비밀", str(cm.exception))

    def test_vec0_loader_refuses_a_missing_or_foreign_dll(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=T.TEST_PARENT)))
        con = self.enterContext(contextlib.closing(sqlite3.connect(":memory:")))
        with mock.patch.object(dense, "vec_dll", return_value=tmp / "none.dll"), \
                self.assertRaisesRegex(dense.Unavailable, "not installed"):
            dense.Vec0.load(con)
        (tmp / "vec0.dll").write_bytes(b"not sqlite-vec")
        with mock.patch.object(dense, "vec_dll", return_value=tmp / "vec0.dll"), \
                self.assertRaisesRegex(dense.Unavailable, "SHA-256"):
            dense.Vec0.load(con)

    def test_the_dll_is_never_looked_for_inside_the_data_parent(self):
        """for every data parent, the one configured and one that holds the DLL's folder: the loader reads the DLL
        from SQLITE_VEC_DIR, outside the data parent, which a capture writes and a non-administrator can change
        (9729ac3)."""
        from rawlayer import conf  # noqa: PLC0415
        from rawlayer.capture import paths  # noqa: PLC0415
        want = Path(conf.settings().SQLITE_VEC_DIR) / dense.VEC_VERSION / "vec0.dll"
        self.assertFalse(want.resolve().is_relative_to(Path(conf.settings().DATA_PARENT).resolve()))
        for parent in (conf.settings().DATA_PARENT, want.parent.parent):
            with self.subTest(parent=parent), mock.patch.object(paths, "DATA_PARENT", Path(parent)):
                self.assertEqual(dense.vec_dll(), want)


class HybridEndToEnd(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=T.TEST_PARENT))
        self.addCleanup(T.force_rmtree, self.root)
        self.cfg = self.root / "config.json"
        self.cfg.write_text(json.dumps({"data_root": str(self.root)}), encoding="utf-8")
        build_index(self.root)
        p = mock.patch.object(dense, "STORE", BruteStore)
        p.start()
        self.addCleanup(p.stop)

    def embed(self, **kw):
        args = {"model": "fake", "dims": DIMS, "url": URL, "limit": 0, "dry_run": False, "rebuild": False, **kw}
        return dense.embed(self.root, DRIVER, argparse.Namespace(**args))

    def search(self, *argv):
        p = index.Parser()
        index.add_search_arguments(p, ["hits", "count"])
        p.add_argument("--before")
        p.add_argument("--after")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(DRIVER.run(p.parse_args(["--config", str(self.cfg), "--json", "--fields", "all", *argv])), 0)
        self.assertEqual(err.getvalue(), "")                # --json: stdout is one object, the notes in it
        return json.loads(out.getvalue())

    def side(self, sql):
        with contextlib.closing(sqlite3.connect(dense.sidecar_path(self.root, "dt"))) as con:
            return con.execute(sql).fetchall()

    def sidecar(self):
        """{sha: (container, rec_keys)} of the sidecar's chunks ({} before the first embed)."""
        if not dense.sidecar_path(self.root, "dt").exists():
            return {}
        with contextlib.closing(sqlite3.connect(dense.sidecar_path(self.root, "dt"))) as con:
            out = {sha: (c, []) for sha, c in con.execute("SELECT sha, container FROM chunks")}
            for sha, key in con.execute("SELECT sha, rec_key FROM chunks JOIN chunk_rec ON chunk_id=id "
                                        "ORDER BY id, ord"):
                out[sha][1].append(key)
        return out

    def reset(self, rows):
        shutil.rmtree(index.index_dir(self.root), ignore_errors=True)
        build_index(self.root, rows)

    def test_embed_keeps_the_sidecar_equal_to_the_index(self):
        """for all sequences of index changes (rows updated, purged, added, moved to another container, a rebuild
        whose seqs start over and which may drop a container), each followed by embed: the sidecar holds exactly the
        chunking of the current index (one vector per chunk, no chunk of a vanished container), a dry run counts what
        the run then does, and --hybrid calls the sidecar stale iff its chunker, stamp or built_at differ (7b44994)."""
        CASES, STEPS = 7, 5
        self.enterContext(mock.patch.object(dense, "Embedder", fast_embedder))
        seen = dict.fromkeys(("update", "purge", "add", "move", "rebuild", "dropped", "removed", "stale"), 0)
        path = index.index_path(self.root, SPEC)

        def check(rng):
            rows = {k: (room, ts, m) for k, room, ts, m in gen_rows(rng, rng.randint(1, 10))}
            self.reset([(k, *v) for k, v in rows.items()])
            head = 1
            for step in range(STEPS):
                kind = rng.choice(("update", "purge", "add", "move", "rebuild")) if step else None
                if kind == "rebuild":       # the original failing input: seqs back at 1, a container maybe gone
                    gone = rng.choice("ABCD") if rng.random() < 0.5 else None
                    seen["dropped"] += any(v[0] == gone for v in rows.values())
                    rows = {k: v for k, v in rows.items() if v[0] != gone}
                    build_index(self.root, [(k, *v) for k, v in rows.items()], built_at=f"2026-02-0{step}T00:00:00Z")
                    head = 1
                    seen[kind] += 1
                elif kind:
                    head += 1
                    with contextlib.closing(sqlite3.connect(path)) as con:
                        if kind == "add" or not rows:
                            new = gen_rows(rng, rng.randint(1, 3), first=len(rows) + 100 * step)
                            con.executemany("INSERT INTO rows(key, room, ts, seq, message, ng) VALUES(?,?,?,?,?,?)",
                                            [(k, r, ts, head, m, fts.ng_text(m)) for k, r, ts, m in new])
                            rows.update((k, (r, ts, m)) for k, r, ts, m in new)
                        elif kind == "move":        # every row of a container moves away: it vanishes
                            src, dst = rng.sample("ABCD", 2)
                            con.execute("UPDATE rows SET room=?, seq=? WHERE room=?", (dst, head, src))
                            rows = {k: (dst if v[0] == src else v[0], *v[1:]) for k, v in rows.items()}
                        else:
                            k = rng.choice(sorted(rows))
                            m = "" if kind == "purge" else " ".join(rng.choices(WORDS, k=3))
                            con.execute("UPDATE rows SET message=?, ng=?, seq=? WHERE key=?",
                                        (m, fts.ng_text(m), head, k))
                            rows[k] = (*rows[k][:2], m)
                        index._set_meta(con, head_seq=head)
                        con.commit()
                    seen[kind] += 1
                con, _meta, _fresh = index.open_search(self.root, SPEC)
                with contextlib.closing(con):
                    want = {sha: (c, keys) for sha, (c, keys, *_r) in dense.plan(con, DRIVER, 0)[0].items()}
                before = self.sidecar()
                if rng.random() < 0.3:
                    dry = self.embed(dry_run=True)
                    self.assertEqual((dry["pending"], dry["would_remove"]), (len(want.keys() - before.keys()),
                                                                             len(before.keys() - want.keys())))
                    self.assertEqual(self.sidecar(), before)
                rep = self.embed()
                self.assertEqual(self.sidecar(), want)
                self.assertEqual(self.side("SELECT count(*) FROM chunks"), self.side("SELECT count(*) FROM vec_chunks"))
                self.assertEqual((rep["embedded"], rep["removed"], rep["pending"], rep["src_seq"]),
                                 (len(want.keys() - before.keys()), len(before.keys() - want.keys()), 0, head))
                seen["removed"] += bool(rep["removed"])
                off = rng.choice((None, "chunker", "src_stamp", "src_built_at"))
                if off:                     # the next embed must re-chunk every container
                    with contextlib.closing(sqlite3.connect(dense.sidecar_path(self.root, "dt"))) as side:
                        side.execute("UPDATE meta SET v='other' WHERE k=?", (off,))
                        side.commit()
                hy = self.search(rng.choice(WORDS), "--hybrid")["hybrid"]
                self.assertEqual((hy["available"], hy["stale"]), (True, off is not None))
                seen["stale"] += hy["stale"]

        h.forall(check, CASES)
        for what, n in seen.items():        # keep the generator honest
            self.assertGreater(n, 0, what)
        with self.assertRaisesRegex(index.UsageError, "--rebuild"):         # another model needs --rebuild
            self.embed(model="other")
        self.assertEqual(self.embed(model="other", rebuild=True)["model"], "other")

    def test_windows_and_the_hybrid_total(self):
        """for all corpora of chunks of 1-6 rows and AND queries of 2-3 terms placed 0-5 rows apart: when no row holds
        every term but the rows of a chunk hold them between them, --hybrid says window: true, its total is the number
        of such chunks and its keyword list their anchors (the row holding the most terms, the first on a tie), the
        tightest window first, then the newest (24fb384); otherwise, as with --literal or OR, window: false and the
        total is count(*) of the query that ran (627a2e9)."""
        CASES = 20
        self.enterContext(mock.patch.object(dense, "Embedder", fast_embedder))
        seen = dict.fromkeys(("window", "one row", "relaxed", "span decides", "newest decides"), 0)

        def span(held, terms):
            return min(j - i + 1 for i in range(len(held)) for j in range(i, len(held))
                       if terms <= set().union(*held[i:j + 1]))

        def check(rng):
            first = not seen["window"]
            rows, groups = window_corpus(rng, first)
            self.reset(rows)
            self.embed()
            terms = set(TERMS[:2] if first or rng.random() < 0.5 else TERMS)
            query = " ".join(sorted(terms))
            for argv in ((query,), (query, "--literal"), (" OR ".join(sorted(terms)),)):
                env = self.search(*argv, "--hybrid", "--limit", "50")
                one_row = any(terms <= s for _, held, _ in groups for s in held)
                anchor = [keys[max(range(len(keys)), key=lambda n: (len(held[n] & terms), -n))]
                          for keys, held, _ in groups]
                wins = sorted(((span(held, terms), -hi, a) for (_, held, hi), a in zip(groups, anchor)
                               if terms <= set().union(*held)), key=lambda w: w[:2])
                if len(argv) == 1 and " OR " not in argv[0] and not one_row and wins:
                    kw = sorted((r for r in env["rows"] if r["sources"]["kw"]), key=lambda r: r["sources"]["kw"])
                    self.assertEqual((env["window"], env["total"], [r["key"] for r in kw]),
                                     (True, len(wins), [w[2] for w in wins]))
                    seen["window"] += 1
                    seen["span decides"] += wins != sorted(wins, key=lambda w: w[1])
                    seen["newest decides"] += len({w[0] for w in wins}) < len(wins)
                else:
                    count = self.search(env["normalized_query"] or argv[0], *argv[1:], "--mode", "count")
                    self.assertEqual((env["window"], env["total"]), (False, count["total"]))
                    seen["one row"] += one_row
                    seen["relaxed"] += env["relaxed"]
                self.assertTrue(env["hybrid"]["available"])

        h.forall(check, CASES)
        for what, n in seen.items():        # keep the generator honest
            self.assertGreater(n, 0, what)

    def test_fusion(self):
        """for all keyword lists, KNN distance lists and relaxed flags: every score is in [0, 1] and the hits come
        best first; the first keyword hit (not relaxed) outranks every semantic-only chunk, keyword-only hits keep
        their keyword order, equal distances score every semantic hit 1, and the same inputs give the same hits
        (ade0125)."""
        CASES = 100
        self.enterContext(mock.patch.object(dense, "Embedder", fast_embedder))
        self.reset(gen_rows(random.Random(1), 40))
        self.embed()
        p = index.Parser()
        index.add_search_arguments(p, ["hits", "count"])
        a = p.parse_args(["--config", str(self.cfg), "--hybrid", "--limit", "100", "회의"])
        tz = index.parse_tz(a.tz)
        q, flt = DRIVER.compile("회의")[0], DRIVER.filters(a, tz)
        con, _meta, fresh = index.open_search(self.root, SPEC)
        self.addCleanup(con.close)
        rows, ids = con.execute("SELECT * FROM rows").fetchall(), [i for (i,) in self.side("SELECT id FROM chunks")]
        seen = dict.fromkeys(("kw first", "both", "equal", "relaxed"), 0)

        def check(rng):
            kw_rows = rng.sample(rows, rng.randint(0, 8))
            relaxed, equal = rng.random() < 0.3, rng.random() < 0.2
            knn = [(i, 0.5 if equal else rng.choice((0.1, 0.2, 0.3, rng.random())))
                   for i in rng.sample(ids, rng.randint(0, len(ids)))]
            if not seen["kw first"]:        # the original failing input: every chunk nearer than the one keyword hit's
                kw_rows, relaxed = rows[-1:], False
                knn = [(i, 0.01 * n) for n, i in enumerate(sorted(ids, reverse=True))]
            with mock.patch.object(BruteStore, "knn", staticmethod(lambda *_a, **_kw: sorted(knn, key=lambda x: x[1]))):
                hits = [dense.hybrid(DRIVER, con, a, "회의", q, None, flt, tz, self.root, fresh, relaxed, kw_rows=kw_rows,
                                     total=0)[0]["rows"] for _ in range(2)]
            self.assertEqual(hits[0], hits[1])
            hits = hits[0]
            scores = [r["score"] for r in hits]
            self.assertTrue(all(0 <= s <= 1 for s in scores) and scores == sorted(scores, reverse=True), scores)
            kw = [r["sources"]["kw"] for r in hits]
            if kw_rows and not relaxed:
                sem_only = [n for n, k in enumerate(kw) if k is None]
                self.assertLess(kw.index(1), min(sem_only, default=len(hits)))
                seen["kw first"] += bool(sem_only)
            kw_only = [r["sources"]["kw"] for r in hits if r["sources"]["sem"] is None]
            self.assertEqual(kw_only, sorted(kw_only))
            w = dense.RELAXED_KW if relaxed else 1.0
            for r in hits if equal else ():
                k = r["sources"]["kw"]
                kw_part = (1 - dense.CC_ALPHA) * w * (1 - (k - 1) / dense.KW_N) if k else 0
                self.assertAlmostEqual(r["score"], dense.CC_ALPHA * (r["sources"]["sem"] is not None) + kw_part, 5)
                seen["equal"] += r["sources"]["sem"] is not None
            seen["both"] += any(k and s for k, s in (r["sources"].values() for r in hits))
            seen["relaxed"] += relaxed

        h.forall(check, CASES)
        for what, n in seen.items():        # keep the generator honest
            self.assertGreater(n, 0, what)

    def test_hybrid_falls_back_to_keyword_hits(self):
        """No sidecar, a server gone or one that never answers (the query embedding waits a finite time): keyword
        hits only, with the reason."""
        env = self.search("회의 일정", "--hybrid")                           # no sidecar yet
        self.assertFalse(env["hybrid"]["available"])
        self.assertTrue({"rows", "total", "notes", "index"} <= set(env))
        self.assertEqual([r["key"] for r in env["rows"]], ["a1"])
        self.embed()
        env = self.search("회의 일정", "--hybrid")
        self.assertEqual((env["hybrid"]["available"], env["rows"][0]["sources"]), (True, {"kw": 1, "sem": 1}))
        for err in (ConnectionRefusedError, TimeoutError):
            opener = mock.Mock()
            opener.open.side_effect = err
            with self.subTest(err=err.__name__), mock.patch.object(dense.urllib.request, "build_opener",
                                                                    return_value=opener):
                env = self.search("배포", "--hybrid")
                self.assertFalse(env["hybrid"]["available"])
                self.assertEqual([r["key"] for r in env["rows"]], ["a3"])
                self.assertLessEqual(opener.open.call_args.kwargs["timeout"] or math.inf, 60)
