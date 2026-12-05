# -*- coding: utf-8 -*-
"""The search core (rawlayer/core/search.py) against the old engine on the toy app: a toy APP over the toy app's
origin toy_a folds as tests/core/toyapp/search.py does, so both engines read and write the same index. A three-round
toy_a ledger indexed by the core through driver.main: the reports, rebuild == catch-up, either engine catching up the
other's index in place, the rebuild triggers, a ledger mid-commit or damaged, a crash, the lock; then the search
command, byte for byte the old driver's, and the output forms over generated rows."""
import contextlib
import copy
import itertools
import json
import random
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

from rawlayer import registry
from rawlayer.core import search as s
from rawlayer.search import driver as drv, fts, index
from tests.core import appfix as h
from tests.core import toyfix as T
from tests.core.test_search_driver import dump, fts_ok, ipath, manifest_path, segments
from tests.core.toyapp import search as toy
from tests.core.toyfix import item, run_search


def fold(con, rec, seq, st):
    """The toy applier's fold of one record, its counters and touched origins kept in st."""
    a = toy.ToyApplier(con, st["full"])
    a.record(rec, seq)
    st["counts"].update(a.counts)
    st["touched"] |= a.touched


def derive(con, st):
    for origin in sorted(st["touched"]):
        toy.ToyApplier(con, False)._facet(origin)
    st["touched"].clear()


def hit(r, tz, marks, width):
    return {"id": r["id"], "key": r["key"], "origin": r["origin"], "date": s.fmt_ts(r["ts"], tz), "ts_ms": r["ts_ms"],
            "deleted": not r["held"], "cursor": f"{r['ts']}.{r['ts_ms']}.{r['id']}",
            "snippet": fts.highlight(r["message"], marks, width) if r["message"] else "(no text)", "text": r["message"]}


TOY_APP = {
    "name": "toy", "origin": "toy_a", "schema": toy.SCHEMA, "table": "item", "schema_version": "toy-1",
    "extractor_version": "toy-1", "state": lambda: {"touched": set()}, "fold": fold, "derive": derive,
    "finish": lambda con: toy.ToyApplier(con, True).finish(), "deleted_count": "coalesce(sum(held = 0), 0)",
    "doc": "Toy search.", "deleted_sql": "t.held = 1", "sort_cols": ("ts", "ts_ms", "id"),
    "cursor": lambda v, flag: s.cursor_parts(v, flag, "<ts>.<ts_ms>.<row>", 3, 3), "context_col": "origin",
    "fields": ("date", "origin", "text", "deleted"), "groups": {"origins": {"col": "t.origin", "key": "origin"}},
    "filters": lambda a, where, params: False, "summary": s.summary, "hit": hit,
    "list": lambda con, a, tz, flt: {"mode": "list", "total": 0, "rows": []},
    "browse_hint": "give a query, --sender or --since/--until",
}


def core(*argv):
    """driver.main in-process for an app whose search.py holds TOY_APP (the registry's view of it) -> (rc, out, err)."""
    with mock.patch.object(registry, "search_modules", return_value={"toy": s.old_driver(TOY_APP)}):
        return h.run_rawsearch(list(argv))


class Rounds:
    """A toy_a ledger: round 1 the standard inputs and a non-string value; 2 an edit; 3 a new container."""

    def __init__(self):
        self.fx = T.ToyFixture().standard()
        self.n = 0

    def next_round(self):
        self.n += 1
        self.fx.a_put("c2", [item(3, "API 키 발급"), item(4, 7)])
        if self.n >= 2:
            self.fx.a_put("c1", [item(1, "회의는 10월에 합니다"), item(2, "가나 나다 라마")])
        if self.n >= 3:
            self.fx.a_put("c3", [item(5, "새 메시지 10월에")])
        return T.capture(self.fx, ["toy_a"])


class Scenario(T.ToyCase):
    """One three-round ledger, indexed by the core after each round; tests that change anything work on clones."""
    STANDARD = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sc = Rounds()
        cls.addClassCleanup(T.force_rmtree, cls.sc.fx.base)
        cls.cfg, cls.dr = cls.sc.fx.config_path, cls.sc.fx.data_root
        cls.reports, cls.dumps = [], {}
        for rnd in (1, 2, 3):
            assert cls.sc.next_round() == 0
            rc, rep, err = cls.index(cls.cfg)
            assert rc == 0, err
            cls.reports.append(rep)
            cls.dumps[rnd] = dump(cls.dr)

    @classmethod
    def clone(cls):
        base, cfg, dr = h.clone_data_root(cls.dr, T.TEST_PARENT)
        cls.addClassCleanup(T.force_rmtree, base)
        return cfg, dr

    @staticmethod
    def index(cfg, *extra, run=core):
        rc, out, err = run("index", "--config", cfg, "--json", *extra)
        return rc, (json.loads(out)["toy"] if out.strip() else None), err

    def at_seq2(self, build=lambda dr: s.update(dr, TOY_APP, rebuild=True)):
        """A clone whose index, built by build(data_root), stands at seq 2 while its ledger has seq 3."""
        cfg, dr = self.clone()
        m3 = manifest_path(dr, 3)
        kept = T.suffixed(m3, ".keep")
        m3.rename(kept)
        build(dr)
        kept.rename(m3)
        return cfg, dr

    def search(self, cfg, *argv):
        rc, out, err = core("search", "toy", "--config", cfg, "--json", "--fields", "all", *argv)
        self.assertEqual(rc, 0, err)
        return json.loads(out)


def schema(dr):
    with contextlib.closing(sqlite3.connect(ipath(dr))) as con:
        return sorted(con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"))


class TestIndex(Scenario):
    def test_reports_of_three_capture_rounds(self):
        r1, r2, r3 = self.reports
        self.assertEqual([(r["action"], r["seq"], r["records"]) for r in self.reports],
                         [("rebuilt", 1, 4), ("updated", 2, 1), ("updated", 3, 1)])
        self.assertEqual((r1["reason"], r1["rows"], r1["deleted"], r1["bad_value"], r3["bad_value"]),
                         ("missing", 4, 0, 1, 1))
        rc, out, err = core("index", "--config", self.cfg)
        self.assertEqual((rc, err), (0, ""))
        self.assertRegex(out, r"^toy: current seq=3 ledger_seq=3 manifests=0 records=0 seconds=[0-9.]+\n$")
        self.assertTrue(fts_ok(self.dr))

    def test_rebuild_equals_catch_up(self):
        cfg, dr = self.clone()
        rc, rep, _ = self.index(cfg, "--rebuild")
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"], rep["rows"]), (0, "rebuilt", "requested", 3, 5))
        self.assertEqual(dump(dr), self.dumps[3])

    def test_either_engine_catches_up_the_others_index_in_place(self):
        """The same file, stamps and lock: an index the old engine built is caught up by the core without a rebuild,
        and the reverse; both give the rows, schema and FTS table of a rebuild."""
        old = (lambda dr: index.update(dr, toy.SPEC, rebuild=True), lambda dr: index.update(dr, toy.SPEC))
        new = (lambda dr: s.update(dr, TOY_APP, rebuild=True), lambda dr: s.update(dr, TOY_APP))
        cfg, dr = self.clone()
        new[0](dr)
        want = schema(dr)
        for (build, _), (_, catch_up) in ((old, new), (new, old)):
            with self.subTest(built_by_old=build is old[0]):
                cfg, dr = self.at_seq2(build)
                self.assertEqual(dump(dr), self.dumps[2])
                rep = catch_up(dr)
                self.assertEqual((rep["action"], rep["seq"], rep["manifests"]), ("updated", 3, 1))
                self.assertEqual((dump(dr), schema(dr), fts_ok(dr)), (self.dumps[3], want, True))


class TestLedgerChanges(Scenario):
    def test_a_ledger_that_does_not_continue_the_index_rebuilds(self):
        cfg, dr = self.clone()                                  # a shorter ledger
        manifest_path(dr, 3).unlink()
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "ledger_reset", 2))
        self.assertEqual(dump(dr), self.dumps[2])
        cfg, dr = self.clone()                                  # a manifest that is not a capture
        with (dr / "raw" / "manifests" / "00000004-1700000000000-abcd.json").open("w", encoding="ascii") as fh:
            json.dump({"v": 1, "type": "purge", "seq": 4, "run": "1700000000000-abcd", "segments": []}, fh)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "manifest_type", 4))
        with mock.patch.object(s, "FULL_REBUILD_RECORDS", 0):  # a catch-up larger than a bulk build
            cfg, dr = self.at_seq2()
            rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], dump(dr)), (0, "rebuilt", "large_catch_up", self.dumps[3]))

    def test_mid_commit_stops_then_resumes(self):
        cfg, dr = self.at_seq2()
        seg = segments(dr, 3)[0]
        part = T.suffixed(seg, ".part")
        seg.chmod(0o600)
        seg.rename(part)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["seq"], rep["blocked"], rep["behind"]),
                         (0, "current", 2, "mid_commit", True))
        rc, out, _ = core("index", "--config", cfg)
        self.assertIn(" behind: manifest 3 is still being committed by capture", out)
        env = self.search(cfg, "10월")
        self.assertEqual(env["index"], {"seq": 2, "ledger_seq": 3, "stale": True})
        self.assertIn("the toy index is behind the ledger (index seq 2, ledger seq 3)", env["notes"][0])
        part.rename(seg)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["seq"], rep["blocked"]), (0, "updated", 3, None))
        self.assertEqual(dump(dr), self.dumps[3])

    def test_a_missing_or_corrupt_segment_is_a_defect_and_the_index_is_left_alone(self):
        for damage in ("missing", "corrupt"):
            with self.subTest(damage=damage):
                cfg, dr = self.at_seq2()
                seg = segments(dr, 3)[0]
                seg.chmod(0o600)
                if damage == "missing":
                    seg.unlink()
                else:
                    with seg.open("r+b") as fh:
                        fh.seek(30)
                        fh.write(b"\xff" * 16)
                before = dump(dr)
                rc, rep, _ = self.index(cfg)
                self.assertEqual((rc, rep["seq"], rep["blocked"]), (1, 2, "defect"))
                rc, out, _ = core("index", "--config", cfg)
                self.assertIn(" STOPPED: manifest 3 or one of its segments cannot be read", out)
                rc, rep, _ = self.index(cfg, "--rebuild")
                self.assertEqual(rc, 1)
                if damage == "corrupt":     # read inside the rebuild: the old engine's report, word for word
                    self.assertEqual(rep, {"source": "toy", "action": "failed",
                                           "reason": "a committed ledger file cannot be read"})
                    self.assertEqual(self.index(cfg, "--rebuild", run=run_search), (1, rep, ""))
                self.assertEqual(dump(dr), before)
                self.assertFalse(T.suffixed(ipath(dr), ".new").exists())

    def test_a_crash_keeps_the_previous_index_and_the_next_run_catches_up(self):
        for hook, extra in (("derive", ()), ("finish", ("--rebuild",))):        # mid catch-up, mid rebuild
            with self.subTest(hook=hook):
                cfg, dr = self.at_seq2()
                before = dump(dr)
                with mock.patch.dict(TOY_APP, {hook: mock.Mock(side_effect=RuntimeError("boom"))}):
                    rc, _out, err = core("index", "--config", cfg, *extra)
                self.assertEqual((rc, dump(dr), fts_ok(dr), T.suffixed(ipath(dr), ".new").exists()),
                                 (1, before, True, False))
                self.assertEqual(err, "search: toy: error RuntimeError: boom\n")
                self.assertEqual(self.index(cfg)[1]["seq"], 3)
                self.assertEqual(dump(dr), self.dumps[3])

    def test_version_gate(self):
        for k, v in (("tokenizer", "ngram-1"), ("extractor_version", "toy-0"), ("schema_version", "1.toy-0")):
            with self.subTest(stamp=k):
                cfg, dr = self.clone()
                with contextlib.closing(sqlite3.connect(ipath(dr))) as con, con:
                    con.execute("UPDATE meta SET v=? WHERE k=?", (v, k))
                rc, out, err = core("search", "toy", "--config", cfg, "10월", "--json")
                self.assertEqual((rc, json.loads(out)["error"]), (2, "usage"))
                self.assertIn("was built by another version", err)
                rc, rep, _ = self.index(cfg)
                self.assertEqual((rc, rep["action"], rep["reason"]), (0, "rebuilt", "version"))
                self.assertEqual(self.search(cfg, "10월")["total"], 2)


class TestLocks(Scenario):
    def test_lock_busy_exit_75(self):
        """The old engine's lock holds the core off (one lock file, either engine)."""
        cfg, dr = self.clone()
        code = ("import sys; from rawlayer.search.index import IndexLock; "
                f"l = IndexLock({str(dr / 'index')!r}, 'toy'); print('locked', flush=True); sys.stdin.read()")
        holder = subprocess.Popen([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.assertEqual(self.index(cfg), (75, {"source": "toy", "action": "busy",
                                                    "reason": "another index update holds the lock"}, ""))
            self.assertEqual(self.search(cfg, "10월")["total"], 2)      # readers are not blocked
        finally:
            holder.stdin.close()
            holder.wait(10)
            holder.stdout.close()
        self.assertEqual(self.index(cfg)[0], 0)

    def test_index_write_transaction_is_busy_not_damaged(self):
        cfg, dr = self.clone()
        writer = sqlite3.connect(ipath(dr), isolation_level=None)
        writer.execute("BEGIN EXCLUSIVE")
        quick = lambda path: sqlite3.connect(s.fsio.ro_uri(path, immutable=False), uri=True, timeout=0.05)  # noqa: E731
        try:
            with mock.patch.object(s, "open_ro", quick):
                rc, out, err = core("search", "toy", "--config", cfg, "--json", "10월")
        finally:
            writer.rollback()
            writer.close()
        self.assertEqual((rc, json.loads(out)["error"]), (75, "busy"))
        self.assertNotIn("damaged", err)


CURSOR = "1.2.3"
SAME = [("10월",), ("10월", "--format", "lines"), ("회의", "--context", "1"), ("회의", "--context", "2", "--format", "lines"),
        ("가나",), ("키", "--literal"), ("발급",), ("10월 회의",), ("회의 없는말",), ("없는말",), ("\"10월에 합니다\"",),
        ("회의 OR 키",), ("10월 -회의",), ("--mode", "count", "10월"), ("--mode", "timeline", "--since", "2000"),
        ("--mode", "timeline", "--since", "2000", "--format", "lines"), ("--mode", "origins", "10월"),
        ("--mode", "origins", "--since", "2000", "--format", "lines"), ("--since", "2000", "--limit", "2"),
        ("--since", "2000", "--limit", "2", "--format", "lines"), ("--sender", "x"), ("--fields", "all", "10월"),
        ("--fields", "date,text", "회의", "--context", "1"), ("--dedup", "--since", "2000"), ("--max-text", "3", "10월"),
        ("--max-text", "0", "--since", "2000"), ("--include-deleted", "--since", "2000"), ("--sort", "newest", "10월"),
        ("--sort", "oldest", "10월"), ("--width", "20", "10월"), ("--until", "2030-01", "--since", "1999"),
        ("--tz", "UTC", "10월"), ("-q", "10월"), ("-x",), ("-x", "--json"), ("--limit", "0", "x"), ("--tz", "bad", "x"),
        ("x", "-q", "y", "--json"), ("--before", CURSOR, "--after", CURSOR), ("--mode", "count", "--before", CURSOR),
        ("--width", "5", "x"), (), ("--json",), ("--context", "-1", "x"), ("--max-text", "-1", "x"), ("--mode", "bad"),
        ("--since", "someday", "x", "--json"), ("\"unclosed",), ("--sort", "newest", "--since", "2000")]


class TestSearch(Scenario):
    def test_the_old_drivers_bytes_for_every_mode(self):
        """For the command lines of SAME: the core's stdout, stderr and exit code are the old driver's on the same
        index (the toy app's search.py there, TOY_APP here)."""
        for argv in SAME:
            with self.subTest(argv=argv):
                full = ("search", "toy", "--config", self.cfg, *argv)
                self.assertEqual(core(*full), run_search(*full))

    def test_pages_are_the_old_drivers(self):
        """Paging through every row by cursor, both ways, at limits 1 and 2: each page is the old driver's."""
        for direction, side, more, start in (("--before", "before", "more_older", None),
                                             ("--after", "after", "more_newer", "0.0.0")):
            for limit in ("1", "2"):
                with self.subTest(direction=direction, limit=limit):
                    argv = ("search", "toy", "--config", self.cfg, "--since", "2000", "--json", "--fields", "all",
                            "--limit", limit)
                    cursor, keys = start, []
                    for _ in range(10):
                        page = (direction, cursor) if cursor else ()
                        got = core(*argv, *page)
                        self.assertEqual(got, run_search(*argv, *page))
                        env = json.loads(got[1])
                        keys += [r["key"] for r in env["rows"]]
                        if not env["page"][more]:
                            break
                        cursor = env["page"][side]
                    self.assertEqual((len(keys), len(set(keys))), (5, 5))


KEYS = ("date", "channel", "team", "guild", "page_title", "page_id", "subject", "thread_id", "project", "session_id",
        "sender", "role", "text", "tools", "recipients", "snippet", "cut", "root")
CELLS = ("plain", "a\nb", "a | b", "", "넓은 한글 칸 " * 4, "x" * 30, None, "@m 같은 공지가 여기 있습니다 " * 2)


class TestOutputForms(unittest.TestCase):
    """The output forms of the core on generated envelopes with its apps' row keys: the old driver's, given the old
    driver's lists of row keys (an app's APP names its own)."""
    CASES = 300

    @staticmethod
    def env(rng):
        def row(depth=0):
            if rng.random() < 0.15:
                return {"label": rng.choice(CELLS), "n": rng.randint(0, 9), "first": "", "last": ""}
            r = {k: rng.choice(CELLS) for k in rng.sample(KEYS, rng.randint(1, len(KEYS)))}
            if not depth and rng.random() < 0.4:
                r["context"] = [dict(row(1), hit=rng.random() < 0.3) for _ in range(rng.randint(0, 3))]
            return r
        env = {"source": "x", "mode": rng.choice(("hits", "browse", "count")), "query": rng.choice((None, "q")),
               "normalized_query": rng.choice((None, "q2")), "relaxed": rng.random() < 0.3, "window": False,
               "filters": {"sender": rng.choice((None, "a")), "since": rng.choice((None, 5))}, "tz": "+09:00",
               "total": rng.randint(0, 9), "rows": [row() for _ in range(rng.randint(0, 6))], "updated_at": "u",
               "index": {"seq": 1, "ledger_seq": 2, "stale": rng.random() < 0.5},
               "notes": [str(rng.choice(CELLS)) for _ in range(rng.randint(0, 2))]}
        if rng.random() < 0.3:
            env["page"] = {"before": "1.2.3", "after": None, "more_older": True, "more_newer": None}
        return env

    def test_the_old_drivers_forms(self):
        rng = random.Random(7)
        for case in range(self.CASES):
            env = self.env(rng)
            fields, width = rng.choice(((), ("date", "text"), ("text", "tools", "channel"))), rng.choice((0, 10, 140))
            with self.subTest(case=case):
                for w, place in itertools.product((20, 140), ("channel", "page_title", "subject", "project")):
                    with mock.patch.object(drv, "PLACE_KEYS", (place,)):
                        self.assertEqual(s.lines(env, w, place), drv.lines(env, w))
                for f, old in ((lambda rows: s.cut_texts(rows, 5, ("text", "tools", "recipients")),
                                lambda rows: drv.cut_texts(rows, 5)),
                               (lambda rows: s.dedup(rows, drv.ALSO_KEYS), drv.dedup)):
                    a, b = copy.deepcopy(env["rows"]), copy.deepcopy(env["rows"])
                    self.assertEqual((f(a), a), (old(b), b))
                a, b = copy.deepcopy(env["rows"]), copy.deepcopy(env["rows"])
                s.keep_fields(a, set(fields))
                drv.keep_fields(b, set(fields))
                self.assertEqual(a, b)
                a, b = copy.deepcopy(env), copy.deepcopy(env)
                s.compact_rows(a["rows"], fields, width, a, drv.SHARED)
                drv.compact_rows(b["rows"], fields, width, b)
                self.assertEqual((a, s.compact_env(a)), (b, drv.compact_env(b)))
