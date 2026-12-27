# -*- coding: utf-8 -*-
"""The search core (rawlayer/core/search.py) on the toy app (tests/core/toyapp/search.py): a three-round toy_a ledger
indexed through the core's main for the reports, rebuild == catch-up, the rebuild triggers, a ledger mid-commit,
damaged, cut short or redone, a killed or crashed update, the lock and every mode of the search command; then
properties over generated toy corpora (folded in memory, or indexed from a written ledger), envelopes, output forms,
command lines and search all."""
import argparse
import contextlib
import copy
import datetime as _dt
import gzip
import io
import itertools
import json
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from rawlayer.capture import fsio, paths
from rawlayer.commands import search as search_cmd
from rawlayer.core import search as s
from rawlayer.search import fts
from tests.core import appfix as h
from tests.core import toyfix as T
from tests.core.toyapp import search as toy
from tests.core.toyfix import item, run_search

COLS = "id, key, origin, rev, seq, held, ts_ms, ts, message, ng"
APP = s.complete(toy.APP)


def ipath(data_root):
    return Path(data_root) / "index" / "toy.sqlite"


def dump(data_root):
    """Everything the index derives from the ledger (build timestamps excluded)."""
    con = sqlite3.connect(fsio.ro_uri(ipath(data_root), immutable=False), uri=True)
    try:
        out = {t: sorted(con.execute(f"SELECT {COLS if t == 'item' else '*'} FROM {t}")) for t in ("item", "facet", "counts")}
        meta = dict(con.execute("SELECT k, v FROM meta"))
        out["head"] = (meta["head_seq"], meta["head_sha256"], meta["head_run"])
        return out
    finally:
        con.close()


def schema(dr):
    with contextlib.closing(sqlite3.connect(ipath(dr))) as con:
        return sorted(con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"))


def fts_ok(data_root):
    with contextlib.closing(sqlite3.connect(ipath(data_root))) as con:
        try:
            con.execute("INSERT INTO item_fts(item_fts, rank) VALUES('integrity-check', 1)")
            return True
        except sqlite3.DatabaseError:
            return False


def args(*argv):
    """A parsed toy search command line (what search() hands the queries)."""
    return s.search_parser(APP).parse_args(["--config", "-", *argv])


def rec(key, rev, op="put", v="", ts=T.T0, origin="toy_a"):
    return {"origin": origin, "key": key, "rev": rev, "op": op, "kind": "item", "ts_ms": ts, "native": {"v": v}}


def corpus(recs):
    """An in-memory toy index of these records, as a rebuild folds them, opened as a search opens one."""
    con = h.fold_index(toy.APP, [[recs]], True)
    con.row_factory = sqlite3.Row
    return con


def write_manifest(data_root, seq, recs):
    """A committed manifest number seq holding recs (one segment per origin), as capture writes it."""
    raw = Path(data_root) / "raw"
    run = f"{1_700_000_000_000 + seq}-abcd"
    segs = []
    for origin in sorted({r["origin"] for r in recs}):
        rel = f"ledger/{origin}/2026/seg-{seq:08d}-{origin}-000.jsonl.gz"
        mine = [json.dumps(r, ensure_ascii=False) + "\n" for r in recs if r["origin"] == origin]
        (raw / rel).parent.mkdir(parents=True, exist_ok=True)
        (raw / rel).write_bytes(gzip.compress("".join(mine).encode()))
        segs.append({"path": rel, "origin": origin, "records": len(mine)})
    (raw / "manifests").mkdir(parents=True, exist_ok=True)
    T.write_json(raw / "manifests" / f"{seq:08d}-{run}.json",
                 {"v": 1, "type": "capture", "seq": seq, "run": run, "segments": segs})


def search(cfg, *argv):
    rc, out, err = run_search("search", "toy", "--config", cfg, "--json", "--fields", "all", *argv)
    if rc != 0:
        raise AssertionError(f"rc={rc} err={err}")
    return json.loads(out)


def manifest_path(data_root, seq):
    d = Path(data_root) / "raw" / "manifests"
    (name,) = [n for n in T.names(d) if n.startswith(f"{seq:08d}-") and n.endswith(".json")]
    return d / name


def segments(data_root, seq):
    with manifest_path(data_root, seq).open(encoding="ascii") as fh:
        man = json.load(fh)
    return [Path(data_root, "raw", *g["path"].split("/")) for g in man["segments"]]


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
    """One three-round ledger, indexed after each round; tests that change anything work on clones."""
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
        """A copy of the data root (ledger + index) with a config for it -> (config path, data root)."""
        base, cfg, dr = h.clone_data_root(cls.dr, T.TEST_PARENT)
        cls.addClassCleanup(T.force_rmtree, base)
        return cfg, dr

    @staticmethod
    def index(cfg, *extra):
        rc, out, err = run_search("index", "--config", cfg, "--json", *extra)
        return rc, (json.loads(out)["toy"] if out.strip() else None), err

    def at_seq2(self, build=lambda dr: s.update(dr, toy.APP, rebuild=True)):
        """A clone whose index, built by build(data_root), stands at seq 2 while its ledger has seq 3."""
        cfg, dr = self.clone()
        m3 = manifest_path(dr, 3)
        kept = T.suffixed(m3, ".keep")
        m3.rename(kept)
        build(dr)
        kept.rename(m3)
        return cfg, dr


class TestIndex(Scenario):
    def test_reports_of_three_capture_rounds(self):
        r1, r2, r3 = self.reports
        self.assertEqual([(r["action"], r["seq"], r["records"]) for r in self.reports],
                         [("rebuilt", 1, 4), ("updated", 2, 1), ("updated", 3, 1)])
        self.assertEqual((r1["reason"], r1["rows"], r1["deleted"], r1["bad_value"], r3["bad_value"]),
                         ("missing", 4, 0, 1, 1))
        rc, out, err = run_search("index", "--config", self.cfg)
        self.assertEqual((rc, err), (0, ""))
        self.assertRegex(out, r"^toy: current seq=3 ledger_seq=3 manifests=0 records=0 seconds=[0-9.]+\n$")
        self.assertTrue(fts_ok(self.dr))

    def test_rebuild_equals_catch_up(self):
        cfg, dr = self.clone()
        rc, rep, _ = self.index(cfg, "--rebuild")
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"], rep["rows"]), (0, "rebuilt", "requested", 3, 5))
        self.assertEqual(dump(dr), self.dumps[3])

    def test_an_index_behind_is_caught_up_in_place(self):
        """An index rebuilt at seq 2 is caught up to seq 3 without a rebuild: the rows, schema and FTS table of a
        rebuild at seq 3."""
        cfg, dr = self.clone()
        s.update(dr, toy.APP, rebuild=True)
        want = schema(dr)
        cfg, dr = self.at_seq2()
        self.assertEqual(dump(dr), self.dumps[2])
        rep = s.update(dr, toy.APP)
        self.assertEqual((rep["action"], rep["seq"], rep["manifests"]), ("updated", 3, 1))
        self.assertEqual((dump(dr), schema(dr), fts_ok(dr)), (self.dumps[3], want, True))


class TestLedgerChanges(Scenario):
    def test_a_ledger_that_does_not_continue_the_index_rebuilds(self):
        cfg, dr = self.clone()                                  # a shorter ledger
        manifest_path(dr, 3).unlink()
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "ledger_reset", 2))
        self.assertEqual(dump(dr), self.dumps[2])
        sc = Rounds()                                           # the genesis redone: the same seq of another run
        self.addCleanup(T.force_rmtree, sc.fx.base)
        self.assertEqual(sc.next_round(), 0)
        self.assertEqual(self.index(sc.fx.config_path)[1]["reason"], "missing")
        T.force_rmtree(sc.fx.data_root / "raw")
        self.assertEqual(sc.next_round(), 0)
        rc, rep, _ = self.index(sc.fx.config_path)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "ledger_reset", 1))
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
        rc, out, _ = run_search("index", "--config", cfg)
        self.assertIn(" behind: manifest 3 is still being committed by capture", out)
        env = search(cfg, "10월")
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
                rc, out, _ = run_search("index", "--config", cfg)
                self.assertIn(" STOPPED: manifest 3 or one of its segments cannot be read", out)
                rc, rep, _ = self.index(cfg, "--rebuild")
                self.assertEqual(rc, 1)
                if damage == "corrupt":     # read inside the rebuild
                    self.assertEqual(rep, {"source": "toy", "action": "failed",
                                           "reason": "a committed ledger file cannot be read"})
                self.assertEqual(dump(dr), before)              # the failed rebuild left the index alone
                self.assertFalse(T.suffixed(ipath(dr), ".new").exists())

    def test_a_crash_keeps_the_previous_index_and_the_next_run_catches_up(self):
        for hook, extra in (("derive", ()), ("finish", ("--rebuild",))):        # mid catch-up, mid rebuild
            with self.subTest(hook=hook):
                cfg, dr = self.at_seq2()
                before = dump(dr)
                with mock.patch.dict(toy.APP, {hook: mock.Mock(side_effect=RuntimeError("boom"))}):
                    rc, _out, err = run_search("index", "--config", cfg, *extra)
                self.assertEqual((rc, dump(dr), fts_ok(dr), T.suffixed(ipath(dr), ".new").exists()),
                                 (1, before, True, False))
                self.assertEqual(err, "search: toy: error RuntimeError: boom\n")
                self.assertEqual(self.index(cfg)[1]["seq"], 3)
                self.assertEqual(dump(dr), self.dumps[3])

    def test_killed_catch_up_leaves_hot_journal_then_recovers(self):
        cfg, dr = self.at_seq2()
        code = ("import os, sqlite3; c = sqlite3.connect(%r, isolation_level=None); c.execute('PRAGMA cache_size=1'); "
                "c.execute('BEGIN'); c.execute(\"UPDATE item SET message = message || 'x', ng = ng || ' zz'\"); "
                "c.execute(\"UPDATE meta SET v = '3' WHERE k = 'head_seq'\"); os._exit(1)") % str(ipath(dr))
        subprocess.run([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, check=False)
        self.assertTrue(T.suffixed(ipath(dr), "-journal").exists())
        self.assertEqual(run_search("search", "toy", "--config", cfg, "가나다")[0], 2)
        rc, rep, _ = self.index(cfg)                 # rolls the journal back, then catches up from seq 2
        self.assertEqual((rc, rep["action"], rep["seq"], rep["manifests"]), (0, "updated", 3, 1))
        self.assertEqual((T.suffixed(ipath(dr), "-journal").exists(), dump(dr), fts_ok(dr)), (False, self.dumps[3], True))

    def test_version_gate(self):
        for k, v in (("tokenizer", "ngram-1"), ("extractor_version", "toy-0"), ("schema_version", "1.toy-0")):
            with self.subTest(stamp=k):
                cfg, dr = self.clone()
                with contextlib.closing(sqlite3.connect(ipath(dr))) as con, con:
                    con.execute("UPDATE meta SET v=? WHERE k=?", (v, k))
                rc, out, err = run_search("search", "toy", "--config", cfg, "10월", "--json")
                self.assertEqual((rc, json.loads(out)["error"]), (2, "usage"))
                self.assertIn("was built by another version", err)
                rc, rep, _ = self.index(cfg)
                self.assertEqual((rc, rep["action"], rep["reason"]), (0, "rebuilt", "version"))
                self.assertEqual(search(cfg, "10월")["total"], 2)


class TestLocks(Scenario):
    def test_lock_busy_exit_75(self):
        cfg, dr = self.clone()
        code = ("import sys; from pathlib import Path; from rawlayer.core.search import writer_lock; "
                f"l = writer_lock(Path({str(dr / 'index')!r}), 'toy'); l.__enter__(); print('locked', flush=True); "
                "sys.stdin.read()")
        holder = subprocess.Popen([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.assertEqual(self.index(cfg), (75, {"source": "toy", "action": "busy",
                                                    "reason": "another index update holds the lock"}, ""))
            self.assertEqual(search(cfg, "10월")["total"], 2)          # readers are not blocked
        finally:
            holder.stdin.close()
            holder.wait(10)
            holder.stdout.close()
        self.assertEqual(self.index(cfg)[0], 0)

    def test_index_write_transaction_is_busy_not_damaged(self):
        """A read that waits out an index write transaction exits 75 (busy), not 2 ("damaged ... --rebuild-index")."""
        cfg, dr = self.clone()
        writer = sqlite3.connect(ipath(dr), isolation_level=None)
        writer.execute("BEGIN EXCLUSIVE")
        quick = lambda path: sqlite3.connect(fsio.ro_uri(path, immutable=False), uri=True, timeout=0.05)  # noqa: E731
        try:
            with mock.patch.object(s, "open_ro", quick):
                rc, out, err = run_search("search", "toy", "--config", cfg, "--json", "10월")
        finally:
            writer.rollback()
            writer.close()
        self.assertEqual((rc, json.loads(out)["error"]), (75, "busy"))
        self.assertNotIn("damaged", err)


class TestEdges(T.ToyCase):
    STANDARD = False

    def bare_config(self, data_root):
        cfg = self.fx.base / "search.json"
        T.write_json(cfg, {"v": 1, "data_root": data_root})
        return cfg

    def test_missing_index_is_a_json_error_with_exit_2(self):
        rc, out, err = run_search("search", "toy", "--config", self.bare_config(self.fx.data_root), "x", "--json")
        self.assertEqual((rc, json.loads(out)), (2, {"error": "usage", "message": err.strip().removeprefix("search: "), "rc": 2}))

    def test_data_root_outside_parent_refused(self):
        for root in (T.TEST_PARENT.parent, "relative"):         # outside the data parent wherever the checkout is
            self.assertEqual(run_search("index", "--config", self.bare_config(root))[0], 2, root)

    def test_a_search_can_name_the_parent(self):
        """--data, which the viewer passes: the data root must lie in that folder, wherever the data parent is."""
        with mock.patch.object(paths, "DATA_PARENT", self.fx.base / "elsewhere"):
            for data, message in ((self.fx.base, "no toy index yet"), (self.fx.toy, "outside"), (None, "outside")):
                with self.subTest(data):
                    rc, _out, err = run_search("search", "toy", "--config", self.fx.config_path, "x",
                                               *(("--data", data) if data else ()))
                    self.assertEqual(rc, 2)
                    self.assertIn(message, err)


def bad_choice(option, value, choices):
    """What argparse says of it: the Python versions quote the choices differently."""
    parser = argparse.ArgumentParser(exit_on_error=False)
    parser.add_argument(option, choices=choices)
    try:
        parser.parse_args([option, value])
    except argparse.ArgumentError as e:
        return str(e)


CURSOR = "1.2.3"
NO_QUERY = "give a query, --sender or --since/--until"
DASH = ("unrecognized arguments: -x; a query that starts with '-' is read as an option: put a positive term first, "
        "quote the term ('\"-word\"') to search for the text itself, or pass the query after -- or as -q=QUERY")
# every mode and output form on the scenario's index: what each command line comes to (outcome())
EVERY_MODE = {
    ("10월",): (0, 2, 2), ("10월", "--format", "lines"): (0, "# toy hits total=2 shown=2"),
    ("회의", "--context", "1"): (0, 1, 1), ("회의", "--context", "2", "--format", "lines"): (0, "# toy hits total=1 shown=1"),
    ("가나",): (0, 1, 1), ("키", "--literal"): (0, 1, 1), ("발급",): (0, 1, 1), ("10월 회의",): (0, 1, 1),
    ("회의 없는말",): (0, 1, 1), ("없는말",): (0, 0, 0), ('"10월에 합니다"',): (0, 1, 1),
    ("회의 OR 키",): (0, 2, 2), ('"10월에 합니다" OR 키',): (0, 2, 2),
    ("10월 -회의",): (0, 1, 1), ("--mode", "count", "10월"): (0, 2, 0),
    ("--mode", "timeline", "--since", "2000"): (0, 5, 1),
    ("--mode", "timeline", "--since", "2000", "--format", "lines"): (0, "# toy timeline total=5 shown=1"),
    ("--mode", "origins", "10월"): (0, 2, 1),
    ("--mode", "origins", "--since", "2000", "--format", "lines"): (0, "# toy origins total=5 shown=1"),
    ("--since", "2000", "--limit", "2"): (0, 5, 2),
    ("--since", "2000", "--limit", "2", "--format", "lines"): (0, "# toy browse total=5 shown=2"),
    ("--sender", "x"): (0, 5, 5), ("--fields", "all", "10월"): (0, 2, 2),
    ("--fields", "date,text", "회의", "--context", "1"): (0, 1, 1), ("--dedup", "--since", "2000"): (0, 5, 5),
    ("--max-text", "3", "10월"): (0, 2, 2), ("--max-text", "0", "--since", "2000"): (0, 5, 5),
    ("--include-deleted", "--since", "2000"): (0, 5, 5), ("--sort", "newest", "10월"): (0, 2, 2),
    ("--sort", "oldest", "10월"): (0, 2, 2), ("--width", "20", "10월"): (0, 2, 2),
    ("--until", "2030-01", "--since", "1999"): (0, 5, 5), ("--tz", "UTC", "10월"): (0, 2, 2), ("-q", "10월"): (0, 2, 2),
    ("-x",): (2, DASH), ("-x", "--json"): (2, DASH),
    ("--limit", "0", "x"): (2, "--limit must be at least 1 (0 = no limit is allowed with --mode timeline only)"),
    ("--tz", "bad", "x"): (2, "--tz 'bad': use an offset like +09:00 (or UTC)"),
    ("x", "-q", "y", "--json"): (2, "give the query once: either QUERY or -q"),
    ("--before", CURSOR, "--after", CURSOR): (2, "give --before or --after, not both"),
    ("--mode", "count", "--before", CURSOR): (2, NO_QUERY), ("--width", "5", "x"): (2, "--width must be at least 20"),
    (): (2, NO_QUERY), ("--json",): (2, NO_QUERY), ("--context", "-1", "x"): (2, "--context must not be negative"),
    ("--max-text", "-1", "x"): (2, "--max-text must not be negative (0 = whole texts)"),
    ("--mode", "bad"): (2, bad_choice("--mode", "bad", ("hits", "count", "timeline", "origins"))),
    ("--since", "someday", "x", "--json"): (2, "cannot parse date 'someday'; use YYYY-MM-DD, YYYY-MM, YYYY, "
                                               "'YYYY-MM-DD HH:MM' or 3d/12h/30m/2w"),
    ('"unclosed',): (2, 'bad query: unbalanced quote in query -- close the " or drop it'),
    ("--sort", "newest", "--since", "2000"): (0, 5, 5),
}


def outcome(rc, out, err):
    """(rc, the envelope's total and row count | the "#" line of --format lines | the error message)."""
    if rc:
        return rc, err.strip().removeprefix("search: ")
    if out.startswith("#"):
        return rc, out.splitlines()[0]
    env = json.loads(out)
    return rc, env["total"], len(env["rows"])


class TestSearch(Scenario):
    def test_skim_then_pick(self):
        def search(*args):
            rc, out, err = run_search("search", "toy", "--config", self.cfg, "10월", *args)
            self.assertEqual((rc, err), (0, ""))
            return out

        preview = search("--format", "skim")
        self.assertIn("total=2 shown=2", preview)
        self.assertIn("\n2 ", preview)
        self.assertIn("raise --limit", search("--format", "skim", "--limit", "1"))
        self.assertIn("\n2 ", search("--format", "skim", "--pick", "2"))
        full = json.loads(search("--context", "1"))
        picked = json.loads(search("--pick", "2", "--context", "1"))
        self.assertEqual(picked["rows"], full["rows"][1:])
        self.assertEqual(picked["total"], 2)
        self.assertTrue(picked["rows"][0]["context"])
        self.assertIn("--pick", search("--pick", "3"))

    def test_every_mode(self):
        """For the command lines of EVERY_MODE: the exit code and what it printed; a failure is one line on stderr and,
        with --json, the same message in an error object on stdout; a success prints nothing on stderr."""
        got = {}
        for argv in EVERY_MODE:
            rc, out, err = run_search("search", "toy", "--config", self.cfg, *argv)
            got[argv] = outcome(rc, out, err)
            with self.subTest(argv=argv):
                if rc:
                    self.assertEqual(len(err.splitlines()), 1)
                    self.assertEqual(json.loads(out) if out else None, {"error": "usage", "message": got[argv][1], "rc": rc}
                                     if "--json" in argv else None)
                else:
                    self.assertEqual(err, "")
        self.assertEqual(got, EVERY_MODE)

    def test_numbers_past_sqlite_are_usage_errors(self):
        """For --limit, --context and a --since or --until duration of 1 to 25 digits (and past int()'s 4300): exit 0,
        or 2 with a usage error; never the exit 1 of an OverflowError (invariant)."""
        for n in (1, 9, 10, 18, 19, 20, 25, 4400):
            for flag, unit in (("--limit", ""), ("--context", ""), ("--since", "w"), ("--until", "d")):
                with self.subTest(flag=flag, digits=n):
                    value = "9" * n + unit
                    rc, out, _err = run_search("search", "toy", "--config", self.cfg, "--json", "회의", flag, value)
                    self.assertEqual((rc, json.loads(out).get("error")), (0, None) if n <= 9 else (2, "usage"))

    def test_pages_visit_every_row_once(self):
        """Paging through every row by cursor, both ways, at limits 1 and 2, visits each of the five rows once."""
        for direction, side, more, start in (("--before", "before", "more_older", None),
                                             ("--after", "after", "more_newer", "0.0.0")):
            for limit in ("1", "2"):
                with self.subTest(direction=direction, limit=limit):
                    cursor, keys = start, []
                    for _ in range(10):
                        env = search(self.cfg, "--since", "2000", "--limit", limit, *((direction, cursor) if cursor else ()))
                        keys += [r["key"] for r in env["rows"]]
                        if not env["page"][more]:
                            break
                        cursor = env["page"][side]
                    self.assertEqual((len(keys), len(set(keys))), (5, 5))


KEYS = ("date", "channel", "team", "guild", "page_title", "page_id", "subject", "thread_id", "project", "session_id",
        "sender", "role", "text", "tools", "recipients", "snippet", "cut", "root")
SHARED = ("room", "channel", "team", "guild", "page_title", "page_id", "subject", "thread_id", "project", "session_id")


class TestOutputForms(unittest.TestCase):
    def test_skim_preserves_warnings_and_omits_body(self):
        env = {"source": "all", "total": 3, "apps": {
            "toy": {"total": 3, "index": {"stale": True}, "relaxed": True, "notes": ["warning"]},
            "bad": {"error": "usage", "message": "unavailable"}},
            "rows": [{"app": "toy", "date": "2026-03-05 07:20", "room": "lab", "sender": "A",
                      "text": "long body", "snippet": "…match…"}]}
        out = s.lines(env, place=("room",), skim=True)
        for flag in ("stale", "relaxed", "warning", "unavailable", "1 2026-03-05 07:20 | toy | lab | A | …match…"):
            self.assertIn(flag, out)
        self.assertNotIn("long body", out)

    def test_pick_after_merge(self):
        def ask(app, args):
            self.assertNotIn("--pick", args)
            return {"mode": "hits", "total": 1, "rows": [{"date": app, "text": app}]}

        with mock.patch.object(search_cmd, "ask", ask), contextlib.redirect_stdout(io.StringIO()) as out:
            rc = search_cmd.search_all(["a", "b"], ["word", "--sort", "newest", "--pick", "2"])
        self.assertEqual(rc, 0)
        self.assertEqual([r["app"] for r in json.loads(out.getvalue())["rows"]], ["a"])

    """The envelope's output forms and search all, over generated envelopes and rows."""
    CELLS = ("plain", "a\nb", "a\r\nb", "a | b", "", "넓은 한글 칸", "x\N{LINE SEPARATOR}y", "tab\there")
    CASES = 300

    def test_one_line_per_row(self):
        """For all envelopes (hits, group and timeline rows, search all with apps, notes and errors, context rows, a page)
        whose values hold line breaks, bars, tabs or wide text, and all widths >= 20: lines() prints one "#" header, one
        "#" line per app and per note, at most one page line, then one line per row and per context row ("> " the hit),
        a context row showing its hit's place and app unless it has its own (613e2c6, CX-C)."""
        seen, places = Counter(), search_cmd.PLACE_KEYS

        def check(rnd):
            cell = lambda: rnd.choice(self.CELLS)  # noqa: E731
            every = rnd.random() < 0.5                      # search all: rows and their apps
            kind = rnd.choice(("hits", "group", "timeline"))
            rows = []
            for _ in range(rnd.randint(0, 4)):
                if kind == "hits":
                    r = {"date": cell(), rnd.choice(places): cell(), rnd.choice(("sender", "role")): cell(),
                         rnd.choice(("text", "snippet")): cell()}
                    if rnd.random() < 0.5:
                        r.update({places[0]: "HITPLACE"}, **({"app": "HITAPP"} if every else {}))
                        r["context"] = [{"date": cell(), "text": cell(), "hit": rnd.random() < 0.3,
                                         **({places[0]: "OWNPLACE"} if rnd.random() < 0.5 else {}),
                                         **({"app": "OWNAPP"} if rnd.random() < 0.5 else {})}
                                        for _ in range(rnd.randint(0, 3))]
                else:
                    r = {"label" if kind == "group" else "bucket": cell(), "n": rnd.randint(0, 9)}
                if every and "app" not in r:
                    r["app"] = cell()
                rows.append(r)
            env = {"source": "all" if every else cell(), "mode": kind, "total": rnd.randint(0, 9), "rows": rows,
                   "notes": [cell() for _ in range(rnd.randint(0, 2))], "relaxed": rnd.random() < 0.3,
                   "index": {"stale": rnd.random() < 0.3}}
            if every:
                env["apps"] = {f"app{i}{cell()}": ({"error": "usage", "message": cell(), "rc": 2} if rnd.random() < 0.3
                                                   else {"total": 1, "notes": [cell() for _ in range(rnd.randint(0, 2))]})
                               for i in range(rnd.randint(1, 3))}
            elif rnd.random() < 0.5:
                env["page"] = {"before": cell(), "after": cell(), "more_older": True}
            out = s.lines(env, rnd.randint(20, 200), places)
            lines = out.split("\n")
            heads = 1 + sum(1 + len(e.get("notes", [])) for e in env.get("apps", {}).values()) + len(env["notes"]) \
                + ("page" in env)
            self.assertEqual(out.splitlines(), lines)
            self.assertEqual(len(lines), heads + sum(1 + len(r.get("context", [])) for r in rows))
            self.assertTrue(lines[0].startswith(s.flat(f"# {env['source']} {kind} total=")))
            self.assertTrue(all(ln.startswith("#") for ln in lines[:heads]))
            body = iter(lines[heads:])
            for r in rows:
                self.assertFalse(next(body).startswith(("#", "> ", "  ")))
                for c in r.get("context", []):
                    ln = next(body)
                    self.assertTrue(ln.startswith("> " if c["hit"] else "  "))
                    self.assertIn("OWNPLACE" if places[0] in c else "HITPLACE", ln)
                    self.assertNotIn("HITPLACE" if places[0] in c else "OWNPLACE", ln)
                    if every:
                        self.assertIn("OWNAPP" if "app" in c else "HITAPP", ln)
                        self.assertNotIn("HITAPP" if "app" in c else "OWNAPP", ln)
                    seen["context"] += 1
            seen["apps"] += "apps" in env
            seen["page"] += "page" in env
            seen["break"] += any(len(str(v).splitlines()) > 1 for r in rows for v in r.values())
        h.forall(check, self.CASES)
        self.assertTrue(all(seen[k] > 20 for k in ("context", "apps", "page", "break")), seen)

    def test_compact_forms(self):
        """For generated envelopes with the apps' row keys, any --fields and --width: compact_rows keeps every row, a
        group row whole, and of a hit row (one with a text; a context row too) only values it had, none of them empty,
        only fields and marks when fields are given, no shared key its envelope (a context row: its hit) holds alike,
        and no snippet without a query (width 0) when the text is not empty; compact_env drops the echo of the call
        and the build time, keeps the quiet keys only when they say something, and every other key as it was."""
        rng = random.Random(7)

        def row(depth=0):
            if rng.random() < 0.15:
                return {"label": rng.choice(self.CELLS), "n": rng.randint(0, 9), "first": "", "last": ""}
            r = {k: rng.choice((*self.CELLS, None, "x" * 30)) for k in rng.sample(KEYS, rng.randint(1, len(KEYS)))}
            if not depth and rng.random() < 0.4:
                r["context"] = [dict(row(1), hit=rng.random() < 0.3) for _ in range(rng.randint(0, 3))]
            return r

        def check(rows, before, fields, width, of):
            self.assertEqual(len(rows), len(before))
            for r, b in zip(rows, before):
                if "text" not in b:
                    self.assertEqual(r, b)
                    continue
                if b.get("context"):            # an empty list is an empty value too
                    check(r["context"], b["context"], fields, width, b)
                self.assertTrue(all(v for v in r.values()))
                self.assertEqual({k: v for k, v in r.items() if k != "context"},
                                 {k: b[k] for k in r if k != "context"})
                self.assertFalse(fields and set(r) - set(fields) - set(s.MARKS))
                self.assertFalse([k for k in SHARED if k in r and of.get(k) == r[k]])
                if not width and b["text"]:
                    self.assertNotIn("snippet", r)
        for case in range(self.CASES):
            env = {"source": "x", "mode": rng.choice(("hits", "browse", "count")), "query": rng.choice((None, "q")),
                   "normalized_query": rng.choice((None, "q2")), "relaxed": rng.random() < 0.3, "window": False,
                   "filters": {"sender": rng.choice((None, "a")), "since": rng.choice((None, 5))}, "tz": "+09:00",
                   "total": rng.randint(0, 9), "rows": [row() for _ in range(rng.randint(0, 6))], "updated_at": "u",
                   "index": {"seq": 1, "ledger_seq": 2, "stale": rng.random() < 0.5},
                   "notes": [str(rng.choice(self.CELLS)) for _ in range(rng.randint(0, 2))]}
            for k, v in (("channel", "plain"), ("page_title", "")):
                if rng.random() < 0.5:
                    env[k] = v
            fields, width = rng.choice(((), ("date", "text"), ("text", "tools", "channel"))), rng.choice((0, 10, 140))
            with self.subTest(case=case):
                before = copy.deepcopy(env)
                s.compact_rows(env["rows"], fields, width, env, SHARED)
                check(env["rows"], before["rows"], fields, width, env)
                out = s.compact_env(env)
                self.assertFalse({"source", "tz", "updated_at"} & set(out))
                self.assertEqual(out["filters"] if "filters" in out else {},
                                 {k: v for k, v in env["filters"].items() if v})
                self.assertEqual({k: v for k, v in out.items() if k != "filters"},
                                 {k: v for k, v in env.items() if k not in ("source", "tz", "updated_at", "filters")
                                  and (v or k not in s.QUIET)})

    def test_help_does_not_ask_for_the_config_manage_py_passes(self):
        """`manage.py search <app>` passes the app's own --config, so its usage line prints it as optional: read as
        required, it sent agents looking for a config file outside the checkout. Without one, a usage error."""
        self.assertIn("[--config CONFIG]", s.search_parser(APP).format_usage())
        with self.assertRaises(s.Fail):
            s.load_data_root(None)

    def test_the_place_filter_and_the_list_have_one_name(self):
        """--in and --list are the core's, stored under one attribute (places, list): every app's help prints the same
        two entries and `search all --in X` reaches each app; an app that does not list its places (the toy) does not
        take --list. Six apps had five names for the filter and four for the list. The mode that counts by place is
        `places` in each of them (`search all --mode places`)."""
        rooms = dict(toy.APP, groups={"places": {"col": "t.origin", "key": "origin"}}, list=lambda con, a, tz, flt: None)
        p = s.search_parser(s.complete(rooms))
        self.assertEqual(p.parse_args(["--mode", "places"]).mode, "places")
        a = p.parse_args(["--in", "a", "--in", "b", "--list"])
        self.assertEqual((a.places, a.list, p.parse_args([]).places), (["a", "b"], True, []))
        q = s.search_parser(APP)
        self.assertEqual(({"--in", "--list"} & set(q._option_string_actions)), {"--in"})
        with self.assertRaises(s.Fail):
            q.parse_args(["--list"])

    def test_search_all_help_is_one_page_for_every_app(self):
        """For -h or --help at any place among `search all`'s arguments: every app is asked for its --help, once; the
        answer is what `all` takes (--max-text too) and where to start, then the query, an entry only some print (an
        own filter, or their wording of a shared option) under those apps, the entries every app prints alike once and
        last, and the output note once -- never an envelope; an app without a help text is named with what it said; the exit
        code is the first failing help's, else 0 (f7097d5; agents asked `search`, then each app, for the same options)."""
        def text(app, own, sender="of the sender"):
            return (f"usage: manage.py search {app} [-h]\n\n{app} search.\n\npositional arguments:\n  QUERY   terms\n\n"
                    f"options:\n  -h, --help   show this\n  --sender S   substring {sender}\n"
                    f"  --since DATE YYYY-MM-DD or\n               3d/12h\n{own}\noutput (--json): one object\n")
        helps = {"app0": text("app0", "  --project P  a project\n", "of the role"),
                 "app1": text("app1", "  --team T     a team\n"), "app2": text("app2", "  --team T     a team\n"),
                 "app3": "Traceback"}
        want = "\n\n".join([
            "usage: manage.py search <app>|all [QUERY] [options]",
            "positional arguments:\n  QUERY   terms",
            "app0:\n  --sender S   substring of the role\n  --project P  a project\n"
            "app1, app2:\n  --sender S   substring of the sender\n  --team T     a team\n"
            "every app:\n  -h, --help   show this\n  --since DATE YYYY-MM-DD or\n               3d/12h",
            "app3:\n  Traceback",
            "output (--json): one object"])
        for flag, pos, code in itertools.product(("-h", "--help"), (0, 1, 3), (0, 2)):
            argv, asked = ["회의", "--limit", "3"], []
            argv.insert(pos, flag)

            def fake_run(cmd, **_kw):
                asked.append(cmd[-3:])
                return types.SimpleNamespace(stdout=helps[cmd[-2]], returncode=code if cmd[-2] == "app1" else 0)
            with self.subTest(argv=argv, code=code), mock.patch("subprocess.run", fake_run), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                rc = search_cmd.search_all(list(helps), argv)
                self.assertEqual((rc, sorted(asked)), (code, [["search", app, "--help"] for app in helps]))
                page = out.getvalue()
                self.assertTrue(page.startswith("search all:") and "--max-text" in page and "--mode timeline" in page)
                self.assertEqual(page[page.index("usage: manage.py search <app>|all"):].strip(), want)

    def test_search_all_timeline_keeps_the_newest_months(self):
        """`search all --mode timeline`: the apps' months are one series -- by month (the apps in their order within
        one), the newest --limit rows kept as an app keeps its own, 0 keeping all. Taking turns cut each app's newest
        months, the ones a "when" question is after."""
        a = [{"bucket": m, "n": 1} for m in ("2021-11", "2023-05", "2026-12")]
        b = [{"bucket": m, "n": 2} for m in ("2025-09", "2026-11", "2026-12")]
        envs = {"a": {"mode": "timeline", "total": 3, "rows": a}, "b": {"mode": "timeline", "total": 6, "rows": b}}
        want = [("2021-11", "a"), ("2023-05", "a"), ("2025-09", "b"), ("2026-11", "b"), ("2026-12", "a"), ("2026-12", "b")]
        for limit in (0, 1, 3, 6, 9):
            with self.subTest(limit=limit):
                env = search_cmd.merge(copy.deepcopy(envs), limit)
                self.assertEqual([(r["bucket"], r["app"]) for r in env["rows"]], want[-limit:] if limit else want)
                self.assertEqual(env["total"], 9)

    def test_search_all_puts_the_best_answers_first(self):
        """`search all` by rank: rows that hold every term come before the rows of an app that relaxed the query, those by
        the share of the terms they hold; among equals the rows whose terms stand closer; then the apps take turns.
        A file's name counts. One word, alternatives and --sort leave the apps taking turns or the dates in order."""
        far = " 가나다라" * 30
        rows = lambda *texts, **kw: [{"text": t, "date": f"2024-01-0{9 - i}", **kw} for i, t in enumerate(texts)]  # noqa: E731
        strict = {"mode": "hits", "total": 2, "rows": rows("서버" + far + " 장애", "서버 장애")}
        relaxed = {"mode": "hits", "total": 3, "relaxed": True, "rows": rows("서버" + far + " 장애", "장애", "잡담 서버")}
        files = {"mode": "hits", "total": 1, "rows": rows("자료", files=["서버 장애.pdf"])}

        def order(query, sort="rank", **envs):
            env = search_cmd.merge({app: {**copy.deepcopy(e), "query": query} for app, e in envs.items()}, 20, sort)
            return [(r["app"], next(i for i, x in enumerate(envs[r["app"]]["rows"]) if x["text"] == r["text"])) for r in env["rows"]]
        self.assertEqual(order("서버 장애", a={**relaxed, "rows": rows("장애", "잡담 서버")}, b=strict, c=files),
                         [("c", 0), ("b", 1), ("b", 0), ("a", 0), ("a", 1)])
        self.assertEqual(order("서버 장애 없는말", a=relaxed, b={**relaxed, "rows": rows("서버 장애")}),
                         [("b", 0), ("a", 0), ("a", 1), ("a", 2)])
        turns = [("a", 0), ("b", 0), ("a", 1), ("b", 1)]
        for query in ("서버", "서버 OR 장애", "서버 기록 OR 장애"):
            self.assertEqual(order(query, a=strict, b=strict), turns, query)
        self.assertEqual(order("서버 장애", "newest", a=strict, b=strict), turns)
        stem = {**strict, "rows": rows("배포 장애" + far + " 배포가")}
        for literal, first in ((False, "a"), (True, "b")):          # --literal: "배포" alone is not the term
            env = search_cmd.merge({"a": {**stem, "query": "배포가 장애"}, "b": {**strict, "rows": rows("배포가" + far[:40] + " 장애")}},
                                   literal=literal)
            self.assertEqual(env["rows"][0]["app"], first)

    def test_search_all_merges_the_apps(self):
        """For 0-6 apps each answering an envelope (random rows, totals and dates, some missing or "?"), an error
        envelope, text or a JSON non-object, and any --limit and --sort: the total is the sum of the apps' totals; at most
        --limit rows, each naming its app; by rank the apps take turns, each keeping its order; by date the rows are
        the date-sorted ones with the undated last; every app is asked for whole texts; the exit code is 0 iff an app
        answered, else the first app's (66350b6, 613e2c6, CX-E2)."""
        dates = ("2024-01-02 10:00", "2024-01-02 10:00", "2023-12-31 23:59", "2025-06-01 00:00", "?", None)
        seen = Counter()

        def check(rnd):
            apps, answers, rcs, per = [f"app{i}" for i in range(rnd.randint(0, 6))], {}, [], {}
            for app in apps:
                kind = rnd.choice(("env", "env", "error", "text", "non-object"))
                if kind == "env":
                    per[app] = [{"text": f"{app}-{i}", **({"date": d} if (d := rnd.choice(dates)) else {})}
                                for i in range(rnd.randint(0, 5))]
                    env = {"mode": "hits", "total": len(per[app]) + rnd.randint(0, 3), "rows": per[app]}
                    answers[app], rc = (json.dumps(env), 0), 0
                elif kind == "error":
                    rc = rnd.choice((1, 2, 75))
                    answers[app] = (json.dumps({"error": "usage", "message": "m", "rc": rc}), rc)
                else:
                    rc = rnd.choice((0, 1, 2))
                    text = "Traceback (most recent call last):" if kind == "text" else rnd.choice(("null", "[]", "3"))
                    answers[app], rc = (text, rc), rc or 1
                rcs.append(rc)
                seen[kind] += 1
            limit, sort, asked = rnd.randint(1, 8), rnd.choice(("rank", "newest", "oldest")), []

            def fake_run(cmd, **_kw):
                asked.append(cmd)
                out, rc = answers[cmd[cmd.index("search") + 1]]
                return types.SimpleNamespace(stdout=out, returncode=rc)
            with mock.patch("subprocess.run", fake_run), contextlib.redirect_stdout(io.StringIO()) as out:
                rc = search_cmd.search_all(apps, ["회의", "--limit", str(limit), "--sort", sort])
            env = json.loads(out.getvalue())
            self.assertEqual(rc, 0 if 0 in rcs else (rcs[0] if rcs else 2))
            self.assertEqual(env["total"], sum(json.loads(answers[a][0])["total"] for a in per))
            self.assertTrue(all(c[c.index("--max-text") + 1] == "0" for c in asked) and len(asked) == len(apps))
            tagged = [[dict(r, app=a) for r in rows] for a, rows in per.items()]
            if sort == "rank":
                want = [r for turn in itertools.zip_longest(*tagged) for r in turn if r]
            else:
                rows = list(itertools.chain(*tagged))
                dated = [r for r in rows if r.get("date") not in (None, "?")]
                want = sorted(dated, key=lambda r: r["date"], reverse=sort == "newest") + \
                    [r for r in rows if r.get("date") in (None, "?")]
                seen["undated"] += len(want) > len(dated) > 0
            self.assertEqual(env["rows"], want[:limit])
        h.forall(check, self.CASES)
        self.assertTrue(min(seen.values()) > 10, seen)

    def test_search_all_passes_on_a_query_after_the_end_of_the_options(self):
        """`search all ... -- QUERY`, the form that the refusal of a query starting with "-" names: every app gets the query
        and the options that `search all` adds."""
        for argv in (["--limit", "3", "--", "-w b"], ["--limit", "3", "b"], ["b", "--limit", "3", "--since", "7d"],
                     ["b", "--limit", "3", "--sor", "newest"]):     # a shortened option does not reach the app alone
            asked = []

            def fake_run(cmd, **_kw):
                asked.append(s.search_parser(APP).parse_args(cmd[cmd.index("toy") + 1:]))
                return types.SimpleNamespace(stdout='{"mode": "hits", "total": 0, "rows": []}', returncode=0)
            with self.subTest(argv=argv), mock.patch("subprocess.run", fake_run), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(search_cmd.search_all(["toy"], argv), 0)
                a, = asked
                self.assertEqual((a.query, a.limit, a.json, a.max_text, a.sort),
                                 ("-w b" if "--" in argv else "b", 3, True, 0, "rank"))

    def test_search_all_passes_on_a_query_that_starts_with_a_dash(self):
        """What follows a "--" is the query, for every app's own parser too: nothing the command adds comes after it."""
        asked = []

        def ask(app, argv, run=None):
            asked.append(s.search_parser(APP).parse_args(argv))
            return {"total": 0, "rows": [], "notes": []}
        for argv in (["--", "-foo"], ["--limit", "3", "--literal", "--", "-foo"],
                     ["--", "--help"], ["--", "--literal"], ["x", "--"]):
            with self.subTest(argv=argv), mock.patch.object(search_cmd, "ask", ask), \
                    mock.patch.object(search_cmd, "merge", wraps=search_cmd.merge) as merge, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(search_cmd.search_all(["toy"], argv), 0)
                self.assertIs(merge.call_args[0][-2], "--literal" in argv[:argv.index("--")])
        self.assertEqual([(a.query, a.limit, a.json) for a in asked], [
            ("-foo", 20, True), ("-foo", 3, True), ("--help", 20, True), ("--literal", 20, True),
            ("x", 20, True)])

    def test_cut_texts(self):
        """For all rows (context rows nested in them) holding strings, other values or none under "text", "tools",
        "recipients" and other keys, and n in 1..5: cut_texts leaves every such string at most n + 1 long, cuts the
        longer ones to their first n characters and "…", sets cut: true on exactly the rows it changed, returns how
        many strings it cut, and cuts nothing the second time (21fc945, e472adb)."""
        keys = search_cmd.CUT

        def rows_of(rnd, depth=0):
            vals = ("", "abc", "abcd", "abcdef", "abcdefg", "가나다라마바", None, 7)
            return [{**{k: rnd.choice(vals) for k in (*keys, "date") if rnd.random() < 0.6},
                     **({"context": rows_of(rnd, depth + 1)} if depth < 2 and rnd.random() < 0.4 else {})}
                    for _ in range(rnd.randint(0, 3))]

        def each(rows):
            for r in rows:
                yield r
                yield from each(r.get("context", []))

        def verify(rows, n):
            before = copy.deepcopy(rows)
            longer = lambda v: isinstance(v, str) and len(v) > n + 1  # noqa: E731
            self.assertEqual(s.cut_texts(rows, n, keys), sum(longer(r.get(k)) for r in each(before) for k in keys))
            for b, r in zip(each(before), each(rows), strict=True):
                self.assertEqual(r.get("cut"), True if any(longer(b.get(k)) for k in keys) else None)
                for k, v in b.items():
                    if k != "context":
                        self.assertEqual(r[k], v[:n] + "…" if k in keys and longer(v) else v)
            again = copy.deepcopy(rows)
            self.assertEqual((s.cut_texts(rows, n, keys), rows), (0, again))
        verify([{"text": "abcdef", "context": [{"text": "abcdefg", "hit": True}]}, {"text": "abc"}], 3)   # 21fc945's
        h.forall(lambda rnd: verify(rows_of(rnd), rnd.randint(1, 5)), self.CASES)

    def test_dedup_and_fields(self):
        """For all rows whose texts are drawn from copies of one notice (other whitespace, leading @mentions), texts
        shorter than DEDUP_MIN, empty or missing ones: dedup keeps the first row of each text (whitespace and leading
        @mentions aside) in order, folds the later ones into it, listing each in its "also" with the also keys only,
        never folds a text shorter than DEDUP_MIN, returns how many it folded and folds nothing the second time; for
        all field lists keep_fields drops no row and keeps only the named keys, "context" and "also", in context rows
        too (66350b6)."""
        notice, also = "2학기 수료식 일정 안내입니다 (synthetic)", search_cmd.ALSO
        texts = (notice, "@all @here  " + notice, notice.replace(" ", "\n "), notice + " 2", "x" * (s.DEDUP_MIN - 1),
                 "x" * s.DEDUP_MIN, "@a " + "x" * s.DEDUP_MIN, "@ " + "x" * s.DEDUP_MIN, "@only", "", None)
        keys = (*also, "id", "text", "snippet")

        def norm(t):
            words = str(t or "").split()
            while words and words[0].startswith("@") and len(words[0]) > 1:
                words.pop(0)
            return " ".join(words)

        def check(rnd):
            rows = [{**{k: f"{k}{i}" for k in keys if rnd.random() < 0.5}, "text": rnd.choice(texts),
                     **({"context": [{"id": 1, "text": "c", "date": "d"}]} if rnd.random() < 0.3 else {})}
                    for i in range(rnd.randint(0, 8))]
            want, first = [], {}
            for r in copy.deepcopy(rows):
                t = norm(r["text"])
                if len(t) >= s.DEDUP_MIN and t in first:
                    first[t].setdefault("also", []).append({k: r[k] for k in also if k in r})
                else:
                    first.setdefault(t, r)
                    want.append(r)
            before = len(rows)
            self.assertEqual((s.dedup(rows, also), rows), (before - len(want), want))
            self.assertEqual(s.dedup(rows, also), 0)
            fields = set(rnd.sample(keys, rnd.randint(0, 4)))
            s.keep_fields(rows, fields)
            self.assertEqual(len(rows), len(want))
            for r, w in zip(rows, want):
                self.assertEqual(r, {k: v for k, v in w.items() if k in fields | {"also"}} | (
                    {"context": [{k: v for k, v in c.items() if k in fields} for c in w["context"]]} if "context" in w else {}))
        h.forall(check, self.CASES)

    def test_is_locked(self):
        """For the errors a query can raise: is_locked is true exactly for an sqlite3.OperationalError whose text says
        locked or busy, as a read that waited out an index write gets (9611026)."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=T.TEST_PARENT)))
        writer = self.enterContext(contextlib.closing(sqlite3.connect(tmp / "x.sqlite", isolation_level=None)))
        writer.execute("CREATE TABLE t(a)")
        writer.execute("BEGIN EXCLUSIVE")
        reader = self.enterContext(contextlib.closing(sqlite3.connect(tmp / "x.sqlite", timeout=0)))
        (tmp / "junk.sqlite").write_bytes(b"not a database" * 100)
        junk = self.enterContext(contextlib.closing(sqlite3.connect(tmp / "junk.sqlite")))
        raised = []
        for con, sql in ((reader, "SELECT * FROM t"), (reader, "SELECT * FROM nothing"), (junk, "SELECT 1 FROM t")):
            try:
                con.execute(sql).fetchall()
            except sqlite3.Error as e:
                raised.append(e)
        writer.execute("ROLLBACK")
        made = [sqlite3.OperationalError("database table is locked"), sqlite3.OperationalError("database is busy"),
                sqlite3.OperationalError("disk I/O error"), sqlite3.DatabaseError("database is locked"),
                ValueError("locked"), OSError("busy")]
        self.assertEqual([s.is_locked(e) for e in raised + made], [True, False, False, True, True, False, False,
                                                                   False, False])


def order(q, sort):
    """The order of the rule ranked() keeps: rank (when the FTS table takes part), then the newest by the sort key; or
    the sort key by date."""
    cols = APP["sort_cols"]
    if sort != "rank":
        return ", ".join(f"t.{c}" + (" DESC" if sort == "newest" else "") for c in cols)
    return ("item_fts.rank, " if q.fts else "") + ", ".join(f"t.{c} DESC" for c in cols)


class TestQueries(unittest.TestCase):
    """The core's queries on generated toy corpora, compared with what the documented rule says they return."""
    WORDS = ("배포", "배포가", "회의록", "서버", "장애", "회", "a", "api", "보냈다", "보내", "잡담", "x")
    QUERIES = ("배포", "배포가", "회의록 서버", "회", "서버 회", "api", "보냈다", "서버 -장애", '"배포 서버"', "장애 OR 잡담",
               '"배포 서버" OR api', "회 OR 잡담 서버", '"회의록"', '"api"', '"보냈다"', "서버 -회", '장애 -"api"', "x a", "-x", "회의록*", "배포 -서버", "회의록 -잡담 -a")
    TS = (0, -1, -86_400_000, 999, 1000, T.T0, T.T0, T.T0 + 1, T.T0 + 3_600_000, 10 ** 15, 2 ** 62, -2 ** 62)
    TZ = ("+09:00", "UTC", "-09:30", "+14:00")
    CASES = 120

    def corpus(self, recs):
        con = corpus(recs)
        self.addCleanup(con.close)
        return con

    def random_corpus(self, rnd, deletes=True):
        recs = []
        for i in range(rnd.randint(1, 12)):
            origin = rnd.choice(T.ORIGINS)
            recs.append(rec(f"toy:{i}", 1, v=" ".join(rnd.choices(self.WORDS, k=rnd.randint(1, 4))),
                            ts=rnd.choice(self.TS), origin=origin))
            if deletes and rnd.random() < 0.2:
                recs.append(rec(f"toy:{i}", 2, op=rnd.choice(("absent", "purged")), origin=origin))
        return self.corpus(recs)

    def test_ranked_is_the_sorted_verified_set(self):
        """For all toy corpora (equal dates, deleted rows among them), queries with verified, single-character,
        normalized-alternative and excluded terms, --sort rank/newest/oldest and limits n in 1..len+1: ranked() gives
        the first n of the fully verified matches in that order, newest is oldest reversed, and the hits total does not
        depend on n or the sort (66350b6)."""
        seen = Counter()

        def check(rnd):
            con, query = self.random_corpus(rnd), rnd.choice(self.QUERIES)
            a = args(*(["--include-deleted"] if rnd.random() < 0.3 else []))
            tz = s.parse_tz(a.tz)
            flt = s.filters(APP, a, tz)
            try:
                q, exact, _n, _m = s.compile_query(query)
            except s.Fail:
                seen["bad query"] += 1
                return
            matched = None
            for qq in (q, exact) if exact else (q,):
                body, params = s.body(APP, qq, flt)
                full = {}
                for sort in ("rank", "newest", "oldest"):
                    full[sort] = [r[0] for r in con.execute(f"SELECT t.id {body} ORDER BY {order(qq, sort)}", params)]
                    for n in range(1, len(full[sort]) + 2):
                        self.assertEqual(s.ranked(con, APP, qq, flt, n, sort), full[sort][:n], (sort, n))
                self.assertEqual(full["newest"], full["oldest"][::-1])
                for k in ("verify", "weak", "alt", "exclude"):
                    seen[k] += bool(getattr(qq, k)) and bool(full["rank"])
                matched = matched if qq is exact else len(full["rank"])
            totals = {s.hits(con, APP, args("--limit", str(n), "--sort", sort), q, flt, tz, exact)["total"]
                      for n in (1, 99) for sort in ("rank", "newest", "oldest")}
            self.assertEqual(totals, {matched})
        h.forall(check, 2 * self.CASES)
        self.assertTrue(all(seen[k] > 5 for k in ("verify", "weak", "alt", "exclude")), seen)

    def test_cap_short_leaves_the_order_of_short_rows_to_their_dates(self):
        """With cap_short a row shorter than the average ranks as one of average length: such rows come newest first, a
        row of twice the length or more after them. Without it, or beside OR, the shortest comes first."""
        texts = ["회의", "회의 자료", "회의 자료 정리", "회의 " + "긴 설명 " * 12] + ["다른 이야기가 여기 이어진다"] * 20
        con = self.corpus([rec(f"toy:{i}", 1, v=t, ts=T.T0 + i) for i, t in enumerate(texts)])
        a = args()
        flt = s.filters(APP, a, 0)
        ranks = lambda app, query: [r["key"][4:] for r in s.hits(con, app, a, s.compile_query(query)[0], flt, 0)["rows"]]  # noqa: E731
        capped = {**APP, "cap_short": True}
        self.assertEqual((ranks(APP, "회의"), ranks(capped, "회의")), (["0", "1", "2", "3"], ["2", "1", "0", "3"]))
        self.assertEqual((ranks(APP, "회의 자료"), ranks(capped, "회의 자료")), (["1", "2"], ["2", "1"]))
        self.assertEqual(ranks(capped, "회의 OR 없는말"), ranks(APP, "회의 OR 없는말"))
        apart = self.corpus([rec(f"toy:{i}", 1, v=t, ts=T.T0 + i) for i, t in enumerate(texts + ["사회 의견 여기"] * 20)])
        self.assertEqual([r["key"][4:] for r in s.hits(apart, capped, a, s.compile_query("회의")[0], flt, 0)["rows"]],
                         ["2", "1", "0", "3"])                      # rows of "회 의" do not lift the cap
        self.assertEqual(s.hits(self.corpus([]), capped, a, s.compile_query("회의")[0], flt, 0)["total"], 0)

    def test_a_relaxed_ranking_counts_the_typed_terms(self):
        """For all toy corpora and relaxed queries (literal, one-character and excluded terms, verb forms): ranked() with
        the terms gives the rows it gives without them, by how many of the terms' own matches a row is in, the
        order of the plain ranking kept among equals."""
        seen = Counter()

        def check(rnd):
            con, a = self.random_corpus(rnd), args()
            flt = s.filters(APP, a, 0)
            query = " ".join(rnd.sample(("배포가", '"배포 서버"', "회의록", "서버", "장애", "api", "보냈다", "a"), 3)) + rnd.choice(("", " -잡담"))
            _q, _exact, nq, made = s.compile_query(query)
            q, _query, terms = s.loosen(nq or query, False, made)
            plain = s.ranked(con, APP, q, flt, 99)
            held = [set(s.ranked(con, APP, term, flt, 99)) for term in terms]
            count = {i: sum(i in h for h in held) for i in plain}
            want = sorted(plain, key=lambda i: -count[i])
            for n in (1, 3, 99):
                self.assertEqual(s.ranked(con, APP, q, flt, n, terms=terms), want[:n], query)
            self.assertEqual(len(terms), 3)
            seen["reordered"] += want != plain
            seen["checked"] += bool(q.alt or q.exclude)
        h.forall(check, self.CASES)
        self.assertTrue(seen["reordered"] > 10 and seen["checked"] > 10, seen)

    def test_totals_agree(self):
        """For all toy corpora, queries (or none, with a date filter), filters and time zones: the hits total, the
        count total, the sum of the timeline's months plus the undated matches and the sum of the group rows are the
        same number (invariant; 627a2e9)."""
        seen = Counter()

        def check(rnd):
            con = self.random_corpus(rnd)
            query = rnd.choice((None, *self.QUERIES))
            flags = ["--tz=" + rnd.choice(self.TZ)] + (["--include-deleted"] if rnd.random() < 0.3 else []) \
                + (["--since", rnd.choice(("1970", "2020-09", "2020-09-13 21:00"))] if rnd.random() < 0.5 or not query
                   else [])
            a = args(*flags)
            tz = s.parse_tz(a.tz)
            flt = s.filters(APP, a, tz)
            try:
                q, exact = s.compile_query(query)[:2] if query else (None, None)
            except s.Fail:
                return
            hits = s.hits(con, APP, a, q, flt, tz, exact) if q else s.browse(con, APP, a, None, flt, None, tz)
            body, params = s.body(APP, q, flt)
            undated = sum(s.fmt_ts(r[0], tz) == "?" for r in con.execute(f"SELECT t.ts {body}", params))
            count = s.aggregate(con, APP, args(*flags, "--mode", "count"), q, flt, tz)["total"]
            timeline = s.aggregate(con, APP, args(*flags, "--mode", "timeline", "--limit", "0"), q, flt, tz)
            groups = s.aggregate(con, APP, args(*flags, "--mode", "origins", "--limit", "99"), q, flt, tz)
            self.assertEqual({hits["total"], count, timeline["total"], groups["total"],
                              sum(r["n"] for r in timeline["rows"]) + undated, sum(r["n"] for r in groups["rows"])},
                             {count})
            seen["undated"] += 0 < undated < count
        h.forall(check, self.CASES)
        self.assertGreater(seen["undated"], 10)

    def test_paging_visits_every_row_once(self):
        """For all toy corpora (equal timestamps, ts 0, negative and past year 9999) and limits 1, 3 and 7: following
        --before from the newest page, and --after from the oldest row, visits every row once in sort-key order; every
        printed cursor parses back to the sort key it was made from (invariant; CX-E1; 21fc945)."""
        def check(rnd):
            con = self.random_corpus(rnd, deletes=False)
            want = [r[0] for r in con.execute("SELECT id FROM item ORDER BY ts, ts_ms, id")]
            keys = {r[0]: tuple(r) for r in con.execute("SELECT id, ts, ts_ms, id FROM item")}
            for limit in (1, 3, 7):
                a = args("--limit", str(limit))
                tz = s.parse_tz(a.tz)
                flt = s.filters(APP, a, tz)
                for way, more in (("before", "more_older"), ("after", "more_newer")):
                    got, cursor = [], None if way == "before" else ("after", *keys[want[0]][1:])
                    while True:
                        res = s.browse(con, APP, a, None, flt, cursor, tz)
                        ids = [r["id"] for r in res["rows"]]
                        got = ids + got if way == "before" else got + ids
                        for r in res["rows"]:
                            self.assertEqual(APP["cursor"](r["cursor"], "--" + way), keys[r["id"]][1:])
                        if not res["page"][more]:
                            break
                        cursor = (way, *APP["cursor"](res["page"][way], "--" + way))
                    self.assertEqual(got, want if way == "before" else want[1:], (way, limit))
        h.forall(check, self.CASES // 2)

    def test_timestamps_are_total(self):
        """For rows with ts 0, negative, at the end of year 9999, past it or at the int64 bounds, in four time zones:
        they index, list, page, bucket, group and print without an exception, and a row whose ts is not positive or
        whose date in that zone is past 9999 prints its date as "?" (invariant; B8; CE-1)."""
        stamps = (0, -1, -1000, -5_000_000_000_000, 1, 253_402_300_799_999, 253_402_300_800_000, 10 ** 15,
                  2 ** 63 - 1, -2 ** 63, T.T0)
        con = self.corpus([rec(f"toy:{i}", 1, v="공통 본문", ts=ts) for i, ts in enumerate(stamps)])
        for tz_text in self.TZ:
            a = args("--tz=" + tz_text, "--limit", "2")
            tz = s.parse_tz(tz_text)
            flt = s.filters(APP, a, tz)
            q = s.compile_query("공통")[0]
            rows = s.hits(con, APP, args("--tz=" + tz_text, "--limit", "99"), q, flt, tz)["rows"]
            for r in rows:
                secs = r["ts_ms"] // 1000 + tz
                self.assertEqual(r["date"] == "?", not (r["ts_ms"] >= 1000 and secs < 253_402_300_800), r)
            page = s.browse(con, APP, a, None, flt, None, tz)
            while page["page"]["more_older"]:
                page = s.browse(con, APP, a, None, flt, ("before", *APP["cursor"](page["page"]["before"], "--before")), tz)
            for mode in ("timeline", "origins"):
                res = s.aggregate(con, APP, args("--tz=" + tz_text, "--mode", mode), q, flt, tz)
                s.lines(dict(res, source="toy"), 40)
            self.assertEqual(len(rows), len(stamps))

    def test_date_bounds_are_inclusive(self):
        """For four time zones and every date form --help lists (year, month, day, minute with a space or a T, and
        durations back from now): --since/--until X take a row at the first and at the last millisecond of X and not
        one a millisecond outside, --since alone the rows from X on and --until alone the rows up to X; the last year
        9999 holds too (invariant; B8)."""
        now = 1_750_000_000
        forms = ("2024", "2024-02", "2024-12", "2023-02-28", "2024-02-29 23:59", "2024-12-31T23:59", "1999-12-31",
                 "9999", "9999-12", "9999-12-31 23:59", "30m", "12h", "3d", "2w")

        def bounds(form, off):
            """The first and last ms of the period, counted in days from 1970-01-01 (no datetime past 9999)."""
            if form[-1] in "mhdw":
                start = now - int(form[:-1]) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[form[-1]]
                return start * 1000, start * 1000 + 999
            nums = [int(x) for x in form.replace("T", "-").replace(" ", "-").replace(":", "-").split("-")]
            y, mo, d, hh, mi = (nums + [1, 1, 0, 0][len(nums) - 1:])[:5]
            day = lambda y, mo, d: _dt.date(y, mo, d).toordinal() - _dt.date(1970, 1, 1).toordinal()  # noqa: E731
            start = day(y, mo, d) * 86400 + hh * 3600 + mi * 60 - off
            if len(nums) == 1:
                end = (day(y, 12, 31) + 1) * 86400 - off
            elif len(nums) == 2:
                end = (day(y, 12, 31) + 1 if mo == 12 else day(y, mo + 1, 1)) * 86400 - off
            else:
                end = start + (86400 if len(nums) == 3 else 60)
            return start * 1000, end * 1000 - 1

        cases = [(tz, form, *bounds(form, s.parse_tz(tz))) for tz in self.TZ for form in forms]
        con = self.corpus([rec(f"{i}.{edge}", 1, v="본문", ts=ts) for i, (_tz, _f, lo, hi) in enumerate(cases)
                      for edge, ts in enumerate((lo - 1, lo, hi, hi + 1))])
        with mock.patch.object(s.time, "time", return_value=now):
            for i, (tz, form, _lo, _hi) in enumerate(cases):
                for flags, want in ((("--since", form, "--until", form), {1, 2}), (("--since", form), {1, 2, 3}),
                                    (("--until", form), {0, 1, 2})):
                    flt = s.filters(APP, args("--tz=" + tz, *flags), s.parse_tz(tz))
                    got = {int(r[0].split(".")[1]) for r in con.execute(
                        f"SELECT key FROM item t WHERE {' AND '.join(flt['where'])} AND key LIKE '{i}.%'", flt["params"])}
                    self.assertEqual(got, want, (tz, flags))


class TestIndexProperties(T.ToyCase):
    """The index over written ledgers: catch-up against rebuild, the stale flag."""
    STANDARD = False

    def root(self):
        base = Path(tempfile.mkdtemp(prefix="rsx-", dir=T.TEST_PARENT))
        self.addCleanup(T.force_rmtree, base)
        return base

    def test_incremental_equals_rebuild(self):
        """For every list of capture runs holding up to three records of one key (put, an edit as a later put, a
        delete as absent, a put again) after a run holding another origin's row: catching the index up run by run
        leaves the same rows, ids, counts and head, a sound FTS index and the same answers as a rebuild of that ledger
        from scratch (invariant: the index is a pure function of the ledger)."""
        base, q, tz, runs = self.root(), s.compile_query("본문")[0], s.parse_tz("+09:00"), Counter()

        def answers(dr):
            con = s.open_ro(s.index_path(dr, APP))
            con.row_factory = sqlite3.Row
            fts.register_functions(con)
            try:
                return [s.hits(con, APP, a, q, s.filters(APP, a, tz), tz) for a in (args(), args("--include-deleted"))]
            finally:
                con.close()

        def visit(dr, seq, done, rev):
            for size in range(1, 4 - len(done)):
                for group in itertools.product(("put", "absent"), repeat=size):
                    runs[len(done + group)] += 1
                    child = base / str(sum(runs.values()))
                    shutil.copytree(dr, child)
                    write_manifest(child, seq + 1, [rec("toy:k", rev + i, op, f"본문 {rev + i}", T.T0 + rev + i, "toy_m")
                                                    for i, op in enumerate(group, 1)])
                    self.assertEqual(s.update(child, toy.APP)["action"], "updated")
                    caught_up = dump(child), answers(child)
                    s.update(child, toy.APP, rebuild=True)
                    self.assertEqual((dump(child), answers(child), fts_ok(child)), (*caught_up, True), done + group)
                    visit(child, seq + 1, done + group, rev + size)
                    T.force_rmtree(child)

        write_manifest(base / "0", 1, [rec("toy:seed", 1, v="씨앗 본문", origin="toy_b")])
        s.update(base / "0", toy.APP)
        visit(base / "0", 1, (), 0)
        self.assertEqual(runs, {1: 2, 2: 8, 3: 32})

    def test_stale_flag(self):
        """For a ledger of three manifests, an index built at each seq h, each manifest file removed (or none), before
        and after an update: stale is true exactly when the index is not at the head of an unbroken ledger, and an
        update past a missing manifest reports it as a defect (051cf8a; CX-1)."""
        recs = [[rec(f"toy:{n}", 1, v=f"단어{n} 공통")] for n in (1, 2, 3)]
        for at, missing, update in itertools.product((1, 2, 3), (None, 1, 2, 3), (False, True)):
            dr = self.root() / "data"
            for n in (1, 2, 3):
                write_manifest(dr, n, recs[n - 1])
                if n == at:
                    s.update(dr, toy.APP)
            if missing:
                manifest_path(dr, missing).unlink()
            present = [n for n in (1, 2, 3) if n != missing]
            unbroken = present == list(range(1, len(present) + 1))
            rep = s.update(dr, toy.APP) if update else None
            con, _meta, fresh = s.open_search(dr, APP)
            con.close()
            case = (at, missing, update)
            self.assertEqual(fresh["stale"], not unbroken if update else not (unbroken and at == present[-1]), case)
            if update:
                self.assertEqual((rep["blocked"], rep["behind"]), (None, False) if unbroken else ("defect", True), case)
        dr = self.fx.data_root                  # CX-1 end to end: index at 1, ledger 1..3, manifest 2 gone
        for n in (1, 2, 3):
            write_manifest(dr, n, recs[n - 1])
            if n == 1:
                s.update(dr, toy.APP)
        manifest_path(dr, 2).unlink()
        rc, out, _ = run_search("index", "--config", self.fx.config_path)
        self.assertEqual((rc, "STOPPED: manifest 2" in out), (1, True))
        env = search(self.fx.config_path, "단어3")
        self.assertEqual((env["total"], env["index"]), (0, {"seq": 1, "ledger_seq": 3, "stale": True}))


class TestRunCommand(T.ToyCase):
    """The search command end to end on a written toy ledger."""
    STANDARD = False

    def index(self, texts):
        write_manifest(self.fx.data_root, 1, [rec(f"toy:{i}", 1, v=t, ts=T.T0 + i) for i, t in enumerate(texts)])
        s.update(self.fx.data_root, toy.APP)

    def test_json_is_compact_without_fields(self):
        """Without --fields a hit row keeps the app's fields and the marks a mode adds, minus its empty values, the
        container the envelope (for a context row, its hit) names and the snippet that repeats its text (a whole
        text of at most --width characters; without a query, any text), and a group row stays whole; the envelope
        loses the echo of the call and its empty flags, filters and notes, never total or rows; --fields all prints
        every key of both."""
        hit = {"id": 7, "date": "d", "room": "r", "sender": "", "deleted": False, "reply_count": 0, "text": "short",
               "snippet": "short", "cursor": "c",
               "context": [{"id": 6, "date": "d0", "room": "r", "text": "x" * 30, "snippet": "x" * 20, "hit": False},
                           {"id": 7, "date": "d", "room": "other", "text": "", "snippet": "(photo)", "hit": True}]}
        rows = [hit, {"id": 8, "date": "d", "text": "y" * 21, "snippet": "y" * 20, "deleted": True},
                {"id": 9, "date": "d", "room": "top", "text": "cut…", "snippet": "…y…", "cut": True}, {"label": "g", "n": 0}]
        fields = ("date", "room", "sender", "text", "deleted", "reply_count")
        s.compact_rows(rows, fields, 20, {"room": "top"}, ("room",))
        self.assertEqual(rows, [
            {"date": "d", "room": "r", "text": "short",
             "context": [{"date": "d0", "text": "x" * 30, "snippet": "x" * 20},
                         {"date": "d", "room": "other", "snippet": "(photo)", "hit": True}]},
            {"date": "d", "text": "y" * 21, "snippet": "y" * 20, "deleted": True},
            {"date": "d", "text": "cut…", "snippet": "…y…", "cut": True}, {"label": "g", "n": 0}])
        rows = [{"date": "d", "text": "y" * 30, "snippet": "y" * 20, "cut": True}, {"date": "d", "text": "", "snippet": "(photo)"}]
        s.compact_rows(rows, fields, 0, {}, ("room",))                          # no query: a snippet is its text's head
        self.assertEqual(rows, [{"date": "d", "text": "y" * 30, "cut": True}, {"date": "d", "snippet": "(photo)"}])
        env = {"source": "toy", "mode": "hits", "query": "q", "normalized_query": None, "relaxed": False,
               "window": False, "filters": {"sender": None, "since": 5, "include_deleted": False}, "tz": "+09:00",
               "total": 0, "rows": [], "updated_at": "u",
               "index": {"seq": 1, "ledger_seq": 1, "stale": False}, "notes": []}
        self.assertEqual(s.compact_env(env), {
            "mode": "hits", "query": "q", "filters": {"since": 5}, "total": 0, "rows": [],
            "index": {"seq": 1, "ledger_seq": 1, "stale": False}})
        said = {"relaxed": True, "filters": {"sender": None}, "notes": ["n"]}
        self.assertEqual(s.compact_env(said), {k: v for k, v in said.items() if k != "filters"})
        self.index(["회의 안내", "회의 " + "가" * 200])
        rc, out, _err = run_search("search", "toy", "--config", self.fx.config_path, "--json", "회의", "--sort", "oldest")
        env = json.loads(out)
        self.assertEqual((rc, [sorted(r) for r in env["rows"]]),
                         (0, [["date", "origin", "text"], ["date", "origin", "snippet", "text"]]))
        self.assertFalse({"source", "tz", "updated_at", "relaxed", "normalized_query", "filters"} & set(env))
        rc, out, _err = run_search("search", "toy", "--config", self.fx.config_path, "--json", "--since", "2000")
        self.assertEqual((rc, [sorted(r) for r in json.loads(out)["rows"]]), (0, [["date", "origin", "text"]] * 2))
        full = search(self.fx.config_path, "회의", "--sort", "oldest")          # the helper asks for --fields all
        self.assertLessEqual({"source", "tz", "updated_at", "relaxed", "filters", "notes"}, set(full))
        self.assertLessEqual({"id", "key", "cursor", "snippet", "deleted", "ts_ms"}, set(full["rows"][0]))

    def test_dedup_compares_whole_texts(self):
        """For --max-text N from 1 to past the longest text: search --dedup --max-text N folds exactly the rows that
        --dedup --max-text 0 folds, though two notices share their first 30 characters, and so does search all's merge
        (CX-B)."""
        notice = "2학기 수료식 일정 안내입니다 (synthetic) 장소: "
        texts = [notice + "본관", notice + "별관", "@all " + notice + "본관", notice + "본관", "네", "네"]
        self.index(texts)
        envs = {"a": {"total": 6, "rows": [{"text": t, "date": "d"} for t in texts]}}

        def folded(n):                  # every row, oldest first (a browse)
            env = search(self.fx.config_path, "--since", "2000", "--dedup", "--max-text", str(n))
            merged = search_cmd.merge(copy.deepcopy(envs), dedup=True, max_text=n)
            return [(r["key"], len(r.get("also", []))) for r in env["rows"]], [len(r.get("also", [])) for r in merged["rows"]]
        whole = folded(0)
        self.assertEqual(whole, ([("toy:0", 2), ("toy:1", 0), ("toy:4", 0), ("toy:5", 0)], [2, 0, 0, 0]))
        for n in (1, 5, 20, len(notice), len(notice) + 2, 60):
            self.assertEqual(folded(n), whole, n)

    def test_a_relaxed_search_puts_the_rows_with_most_terms_first(self):
        """When no row holds every term, the rows are ordered by how many of the typed terms they hold (the forms of one
        verb are one term), then as any search; --sort newest and oldest stay by date, and the total is every row that
        holds one."""
        self.index(["장애", "장애 기록 서버 그리고 아주 긴 설명이 이어지는 한 줄입니다", "서버", "보냈다 보내", "장애 보냈 서버 끝", "관계없는 줄"])
        for argv, tiers in ((("서버 장애 없는말",), ({1, 4}, {0, 2})), (("서버 장애 보냈다 없는말",), ({4}, {1}, {0, 2, 3})),
                            (('"아주 긴" 서버 없는말',), ({1}, {2, 4})),
                            (("서버 장애 없는말", "--sort", "newest"), ({4}, {2}, {1}, {0})),
                            (("서버 장애 없는말", "--sort", "oldest"), ({0}, {1}, {2}, {4}))):
            env = search(self.fx.config_path, *argv)
            got = iter(int(r["key"].split(":")[1]) for r in env["rows"])
            with self.subTest(argv=argv):
                self.assertEqual((env["relaxed"], env["total"]), (True, sum(map(len, tiers))))
                self.assertEqual([{next(got) for _ in t} for t in tiers], list(tiers))
                self.assertEqual(any("most terms first" in n for n in env["notes"]), "--sort" not in argv)

    def test_dedup_fills_the_places_it_frees(self):
        """A query's --dedup prints --limit different texts while the matches hold that many, the copies named in the
        first one's also; the note counts the copies among the rows shown."""
        notice = "회의 공지입니다: 2학기 수료식 일정 안내 (synthetic)"
        self.index([f"회의 {i}번째 기록을 여기에 따로 남깁니다" for i in range(8)] + [notice] * 5)
        for limit, copies in ((3, 4), (6, 4), (9, 4), (20, 4)):
            env = search(self.fx.config_path, "회의를", "--dedup", "--limit", str(limit))      # rewritten: 회의
            self.assertEqual(len(env["rows"]), min(limit, 9), limit)
            env = search(self.fx.config_path, "회의", "--sort", "newest", "--dedup", "--limit", str(limit))
            with self.subTest(limit=limit):
                self.assertEqual([r["key"] for r in env["rows"]], (["toy:12"] + [f"toy:{i}" for i in range(7, -1, -1)])[:limit])
                self.assertEqual((env["total"], len(env["rows"][0]["also"])), (13, copies))
                shown = min(limit, 9) + copies
                self.assertEqual([n for n in env["notes"] if "rows shown" in n],
                                 [f"{shown} of 13 rows shown: raise --limit for the rest"] if shown < 13 else [])

    def test_a_query_that_starts_with_a_dash(self):
        """For the queries "-회의", "-", "--x", '"-w"', "a -b" and "": after -- or as -q=QUERY each reaches the query
        compiler (a result, or a refusal that is not argparse's); given bare, one that starts with a single '-' is
        refused with a hint naming those two forms, one that starts with '--' gets argparse's plain message as a
        mistyped --option does, and the rest reach the compiler (e472adb, 21fc945)."""
        self.index(["회의 -w a -b 본문"])
        errors, make = [], s.parser

        def spied(prog, **kw):          # the parser, its argparse errors counted
            p = make(prog, **kw)
            error = p.error

            def spy(message):
                errors.append(message)
                error(message)
            p.error = spy
            return p
        with mock.patch.object(s, "parser", spied):
            for query in ("-회의", "-", "--x", '"-w"', "a -b", ""):
                for form in (("--", query), (f"-q={query}",), (query,)):
                    errors.clear()
                    rc, out, _ = run_search("search", "toy", "--config", self.fx.config_path, "--json", *form)
                    case, msg = (query, form), json.loads(out).get("message", "")
                    if form == (query,) and query.startswith("-") and query != "-":
                        self.assertEqual((rc, len(errors)), (2, 1), case)
                        self.assertEqual("after --" in msg and "-q=" in msg, not query.startswith("--"), case)
                    else:
                        self.assertEqual(errors, [], case)
                        self.assertTrue(rc == 0 or msg.startswith("bad query") or msg == APP["browse_hint"], case)
            rc, out, _ = run_search("search", "toy", "--config", self.fx.config_path, "--json", "--limt", "3", "회의")
            self.assertEqual((rc, errors[-1].startswith("unrecognized arguments: --limt"), "-q=" in errors[-1]), (2, True, False))
