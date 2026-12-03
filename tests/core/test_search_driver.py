# -*- coding: utf-8 -*-
"""The search index driver (rawlayer.search.index) on the toy index, built from a real three-round toy ledger:
reports, incremental catch-up == full rebuild, ledger reset / genesis redone / a non-capture manifest (rebuilds),
mid-commit (stops, then resumes), defects (stop with exit 1, roll back), crashes and a killed catch-up (hot journal),
the version gate, the stale envelope, the writer lock, several indexes in one project (index --source all, one
failing does not stop the other), and the edges of a missing index and a data root outside the data parent; then
the query half every app shares (driver.SearchDriver): group rows and their labels, and the --context window."""
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from rawlayer.capture import fsio
from rawlayer.search import driver as drv, index
from tests.core import toyfix as T
from tests.core.toyapp import search as toy
from tests.core.toyapp2 import search as toy2
from tests.core.toyfix import item, run_search

COLS = "key, origin, rev, seq, held, v, ng"


def ipath(data_root, name="toy"):
    return Path(data_root) / "index" / (name + ".sqlite")


def dump(data_root, name="toy"):
    """Everything the index derives from the ledger (row ids and build timestamps excluded)."""
    con = sqlite3.connect(fsio.ro_uri(ipath(data_root, name), immutable=False), uri=True)
    try:
        out = {"item": sorted(con.execute(f"SELECT {COLS} FROM item").fetchall())}
        for t in ("facet", "counts"):
            out[t] = sorted(con.execute(f"SELECT * FROM {t}").fetchall())
        meta = dict(con.execute("SELECT k, v FROM meta").fetchall())
        out["head"] = (meta["head_seq"], meta["head_sha256"], meta["head_run"])
        return out
    finally:
        con.close()


def fts_ok(data_root):
    con = sqlite3.connect(ipath(data_root))
    try:
        con.execute("INSERT INTO item_fts(item_fts, rank) VALUES('integrity-check', 1)")
        return True
    except sqlite3.DatabaseError:
        return False
    finally:
        con.close()


def search(cfg, *args, source="toy"):
    rc, out, err = run_search("search", source, "--config", cfg, "--json", *args)
    if rc != 0:
        raise AssertionError(f"rc={rc} err={err}")
    return json.loads(out)


def manifest_path(data_root, seq):
    d = Path(data_root) / "raw" / "manifests"
    names = [n for n in T.names(d) if n.startswith(f"{seq:08d}-") and n.endswith(".json")]
    assert len(names) == 1, names
    return d / names[0]


def segments(data_root, seq):
    with manifest_path(data_root, seq).open(encoding="ascii") as fh:
        man = json.load(fh)
    return [Path(data_root, "raw", *s["path"].split("/")) for s in man["segments"]]


class ToyRounds:
    """Round 1: the standard inputs plus a non-string value (a:4). Round 2: a:2 edited, m:1 gets a new version,
    b:5 goes missing (pending). Round 3: b:5 absent, m:3 moves to c1, a new container a/c3 (a:5)."""

    def __init__(self):
        self.fx = T.ToyFixture().standard()
        self.rounds = 0

    def next_round(self):
        self.rounds += 1
        fx, r = self.fx, self.rounds
        fx.a_put("c2", [item(3, "API 키 발급"), item(4, 7)])
        if r >= 2:
            fx.a_put("c1", [item(1, "회의는 10월에 합니다"), item(2, "가나 나다 라마")])
            fx.m_put("c1", [item(1, "rapid 배포 준비"), item(1, "배포 완료"), item(2, "답글 하나")])
            fx.b_put("r1", [item(i, f"b{i}") for i in range(1, 21) if i != 5])
        if r >= 3:
            fx.m_put("c1", [item(1, "rapid 배포 준비"), item(1, "배포 완료"), item(2, "답글 하나"),
                            item(3, "잡담 메시지")])
            fx.m_put("c2", [])
            fx.a_put("c3", [item(5, "새 메시지 10월에")])
        return T.capture(fx)


class Scenario(T.ToyCase):
    """One three-round ledger, indexed incrementally after each round; tests that change anything work on clones."""
    APPS = (T.TOY, T.TOY2)
    STANDARD = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sc = ToyRounds()
        cls.addClassCleanup(T.force_rmtree, cls.sc.fx.base)
        cls.cfg, cls.dr = cls.sc.fx.config_path, cls.sc.fx.data_root
        cls.reports, cls.dumps = [], {}
        for rnd in (1, 2, 3):
            assert cls.sc.next_round() == 0
            rc, out, err = run_search("index", "--config", cls.cfg, "--source", "toy", "--json")
            assert rc == 0, err
            cls.reports.append(json.loads(out)["toy"])
            cls.dumps[rnd] = dump(cls.dr)

    @classmethod
    def clone(cls, src=None):
        """A copy of a data root (ledger + index) with a config for it -> (config path, data root)."""
        base = Path(tempfile.mkdtemp(prefix="rsx-", dir=T.TEST_PARENT))
        cls.addClassCleanup(T.force_rmtree, base)
        dr = base / "data"
        shutil.copytree(src or cls.dr, dr)
        cfg = base / "config.json"
        T.write_json(cfg, {"v": 1, "data_root": dr})
        return cfg, dr

    def index(self, cfg, *extra, source="toy"):
        rc, out, err = run_search("index", "--config", cfg, "--source", source, "--json", *extra)
        rep = json.loads(out) if out.strip() else None
        return rc, (rep[source] if rep and source != "all" else rep), err

    def round2_index_with_ledger3(self):
        """A clone whose index stands at seq 2 while its ledger has seq 3."""
        cfg, dr = self.clone()
        m3 = manifest_path(dr, 3)
        kept = T.suffixed(m3, ".keep")
        m3.rename(kept)
        self.assertEqual(self.index(cfg)[1]["seq"], 2)
        kept.rename(m3)
        return cfg, dr


class TestBuild(Scenario):
    def test_reports(self):
        r1, r2, r3 = self.reports
        self.assertEqual((r1["action"], r1["reason"], r1["seq"], r1["ledger_seq"], r1["records"], r1["behind"]),
                         ("rebuilt", "missing", 1, 1, 37, False))
        self.assertEqual((r2["action"], r2["reason"], r2["seq"], r2["manifests"], r2["records"]),
                         ("updated", None, 2, 1, 2))
        self.assertEqual((r3["action"], r3["seq"], r3["records"], r3["bad_value"]), ("updated", 3, 3, 1))
        self.assertTrue("rows" in r1 and "rows" not in r3)      # the row totals are a rebuild's: a scan of the table
        rc, rep, _ = self.index(self.cfg)
        self.assertEqual((rc, rep["action"], rep["manifests"]), (0, "current", 0))

    def test_fold(self):
        rows = {r[0]: r for r in self.dumps[3]["item"]}
        self.assertEqual(rows["toy:toy_a:2"][1:6], ("toy_a", 2, 2, 1, "가나 나다 라마"))
        self.assertEqual(rows["toy:toy_b:5"][1:6], ("toy_b", 2, 3, 0, "b5"))           # absent: kept, not held
        self.assertEqual(rows["toy:toy_m:1"][1:6], ("toy_m", 2, 2, 1, "배포 완료"))
        self.assertEqual(rows["toy:toy_m:3"][1:6], ("toy_m", 2, 3, 1, "잡담 메시지"))  # the move: a put
        self.assertEqual(rows["toy:toy_a:4"][5], "")
        self.assertEqual(self.dumps[3]["facet"], [("toy_a", 5), ("toy_b", 29), ("toy_m", 3)])

    def test_search(self):
        self.assertEqual(search(self.cfg, "10월")["keys"], ["toy:toy_a:1", "toy:toy_a:5"])
        self.assertEqual(search(self.cfg, "가나다")["total"], 0)          # '가나 나다' is not '가나다'
        self.assertEqual(search(self.cfg, "배포")["keys"], ["toy:toy_m:1"])
        self.assertEqual(search(self.cfg, "b5")["total"], 0)
        self.assertEqual(search(self.cfg, "b5", "--include-gone")["keys"], ["toy:toy_b:5"])
        rc, out, _ = run_search("search", "toy", "--config", self.cfg, "10월")
        self.assertEqual((rc, out.split()), (0, ["toy:toy_a:1", "toy:toy_a:5"]))

    def test_incremental_equals_rebuild(self):
        self.assertTrue(fts_ok(self.dr))
        cfg, dr = self.clone()
        rc, rep, _ = self.index(cfg, "--rebuild")
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"], rep["manifests"], rep["records"]),
                         (0, "rebuilt", "requested", 3, 3, 42))
        self.assertEqual(dump(dr), self.dumps[3])
        self.assertTrue(fts_ok(dr))
        for q in ("10월", "배포", "b5", "메시지", "api"):
            self.assertEqual(search(cfg, q, "--include-gone"), search(self.cfg, q, "--include-gone"))


class TestLedgerChanges(Scenario):
    def test_reset_shorter_ledger_rebuilds(self):
        cfg, dr = self.clone()
        manifest_path(dr, 3).unlink()
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "ledger_reset", 2))
        self.assertEqual(dump(dr), self.dumps[2])

    def test_genesis_redone_rebuilds(self):
        sc = ToyRounds()
        try:
            self.assertEqual(sc.next_round(), 0)
            self.assertEqual(self.index(sc.fx.config_path)[1]["reason"], "missing")
            T.force_rmtree(sc.fx.data_root / "raw")
            self.assertEqual(sc.next_round(), 0)                 # a new genesis from round-2 inputs
            self.assertEqual(search(sc.fx.config_path, "가나")["index"],      # the same seq of another run
                             {"seq": 1, "ledger_seq": 1, "stale": True})
            rc, rep, _ = self.index(sc.fx.config_path)
            self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"], rep["rows"]),
                             (0, "rebuilt", "ledger_reset", 1, 36))
            rows = {r[0]: r for r in dump(sc.fx.data_root)["item"]}
            self.assertEqual(rows["toy:toy_a:2"][2:6], (1, 1, 1, "가나 나다 라마"))
        finally:
            T.force_rmtree(sc.fx.base)

    def test_non_capture_manifest_rebuilds(self):
        cfg, dr = self.clone()
        with (dr / "raw" / "manifests" / "00000004-1700000000000-abcd.json").open("w", encoding="ascii") as fh:
            json.dump({"v": 1, "type": "purge", "seq": 4, "run": "1700000000000-abcd", "segments": []}, fh)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "manifest_type", 4))

    def test_mid_commit_stops_then_resumes(self):
        cfg, dr = self.round2_index_with_ledger3()
        seg = segments(dr, 3)[0]
        part = T.suffixed(seg, ".part")
        seg.chmod(0o600)
        seg.rename(part)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["seq"], rep["blocked"], rep["blocked_seq"], rep["behind"]),
                         (0, "current", 2, "mid_commit", 3, True))
        part.rename(seg)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["seq"], rep["blocked"]), (0, "updated", 3, None))
        self.assertEqual(dump(dr), self.dumps[3])

    def test_missing_segment_is_a_defect(self):
        cfg, dr = self.round2_index_with_ledger3()
        seg = segments(dr, 3)[0]
        seg.chmod(0o600)
        seg.unlink()
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["seq"], rep["blocked"]), (1, 2, "defect"))

    def test_corrupt_segment_rolls_back(self):
        cfg, dr = self.round2_index_with_ledger3()
        seg = segments(dr, 3)[0]
        seg.chmod(0o600)
        with seg.open("r+b") as fh:
            fh.seek(30)
            fh.write(b"\xff" * 16)
        before = dump(dr)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["seq"], rep["blocked"]), (1, 2, "defect"))
        self.assertEqual(dump(dr), before)
        rc, _rep, _err = self.index(cfg, "--rebuild")
        self.assertEqual(rc, 1)
        self.assertEqual(dump(dr), before)                    # the failed rebuild left the index alone
        self.assertFalse(T.suffixed(ipath(dr), ".new").exists())

    def test_crash_mid_catch_up_keeps_previous_manifest(self):
        cfg, dr = self.round2_index_with_ledger3()
        before = dump(dr)
        with mock.patch.object(toy.ToyApplier, "end_manifest", side_effect=RuntimeError("boom")):
            rc, _out, err = run_search("index", "--config", cfg, "--source", "toy")
        self.assertEqual(rc, 1)
        self.assertIn("RuntimeError", err)
        self.assertEqual(dump(dr), before)
        self.assertTrue(fts_ok(dr))
        self.assertEqual(self.index(cfg)[1]["seq"], 3)
        self.assertEqual(dump(dr), self.dumps[3])

    def test_killed_catch_up_leaves_hot_journal_then_recovers(self):
        cfg, dr = self.round2_index_with_ledger3()
        before = dump(dr)
        code = ("import os, sqlite3; c = sqlite3.connect(%r, isolation_level=None); c.execute('PRAGMA cache_size=1'); "
                "c.execute('BEGIN'); c.execute(\"UPDATE item SET v = v || 'x', ng = ng || ' zz'\"); "
                "c.execute(\"UPDATE meta SET v = '3' WHERE k = 'head_seq'\"); os._exit(1)") % str(ipath(dr))
        subprocess.run([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, check=False)
        self.assertTrue(T.suffixed(ipath(dr), "-journal").exists())
        rc, _out, err = run_search("search", "toy", "--config", cfg, "가나다")
        self.assertEqual(rc, 2)
        rc, rep, _ = self.index(cfg)                 # rolls the journal back, then catches up from seq 2
        self.assertEqual((rc, rep["action"], rep["seq"], rep["manifests"]), (0, "updated", 3, 1))
        self.assertFalse(T.suffixed(ipath(dr), "-journal").exists())
        self.assertNotEqual(dump(dr), before)
        self.assertEqual(dump(dr), self.dumps[3])
        self.assertTrue(fts_ok(dr))

    def test_crash_mid_rebuild_keeps_old_index(self):
        cfg, dr = self.clone()
        with mock.patch.object(toy.ToyApplier, "finish", side_effect=RuntimeError("boom")):
            rc, _out, _err = run_search("index", "--config", cfg, "--source", "toy", "--rebuild")
        self.assertEqual(rc, 1)
        self.assertFalse(T.suffixed(ipath(dr), ".new").exists())
        self.assertEqual(dump(dr), self.dumps[3])
        self.assertEqual(search(cfg, "배포")["total"], 1)

    def test_version_gate(self):
        for k, v in (("tokenizer", "ngram-1"), ("extractor_version", "toy-0"), ("schema_version", "1.toy-0")):
            with self.subTest(stamp=k):
                cfg, dr = self.clone()
                con = sqlite3.connect(ipath(dr))
                con.execute("UPDATE meta SET v=? WHERE k=?", (v, k))
                con.commit()
                con.close()
                self.assertEqual(run_search("search", "toy", "--config", cfg, "배포")[0], 2)
                rc, rep, _ = self.index(cfg)
                self.assertEqual((rc, rep["action"], rep["reason"]), (0, "rebuilt", "version"))
                self.assertEqual(search(cfg, "배포")["total"], 1)

    def test_stale_warning(self):
        cfg, _dr = self.round2_index_with_ledger3()
        env = search(cfg, "배포")
        self.assertEqual(env["index"], {"seq": 2, "ledger_seq": 3, "stale": True})
        with mock.patch.object(index.LedgerView, "file_sha", side_effect=AssertionError("manifest read")):
            self.assertFalse(search(self.cfg, "배포")["index"]["stale"])      # by run id: no manifest is read
        self.assertEqual(search(cfg, "b5")["keys"], ["toy:toy_b:5"])   # only pending at seq 2: still held


class TestLocks(Scenario):
    def hold(self, dr, name):
        code = ("import sys; from rawlayer.search.index import IndexLock; "
                f"l = IndexLock({str(dr / 'index')!r}, {name!r}); print('locked', flush=True); sys.stdin.read()")
        holder = subprocess.Popen([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        self.assertEqual(holder.stdout.readline().strip(), "locked")

        def release():
            holder.stdin.close()
            holder.wait(10)
            holder.stdout.close()
        return release

    def test_lock_busy_exit_75(self):
        cfg, dr = self.clone()
        release = self.hold(dr, "toy")
        try:
            self.assertEqual(run_search("index", "--config", cfg, "--source", "toy")[0], 75)
            self.assertEqual(search(cfg, "배포")["total"], 1)       # readers are not blocked
        finally:
            release()
        self.assertEqual(self.index(cfg)[0], 0)

    def test_index_write_transaction_is_busy_not_damaged(self):
        """A read that waits out an index write transaction exits 75 (busy), not 2 ("damaged ... --rebuild-index")."""
        from rawlayer.search import index
        cfg, dr = self.clone()
        writer = sqlite3.connect(ipath(dr), isolation_level=None)
        writer.execute("BEGIN EXCLUSIVE")

        def quick(path):                    # open_ro without its 15 s wait
            return sqlite3.connect(fsio.ro_uri(path, immutable=False), uri=True, timeout=0.05)
        try:
            with mock.patch.object(index, "open_ro", quick):
                rc, _, err = run_search("search", "toy", "--config", cfg, "--json", "배포")
                self.assertEqual(rc, 75, err)
                self.assertNotIn("damaged", err)
        finally:
            writer.rollback()
            writer.close()
        self.assertEqual(search(cfg, "배포")["total"], 1)

    def test_index_all_sources(self):
        cfg, _dr = self.clone()
        rc, reps, err = self.index(cfg, source="all")
        self.assertEqual(rc, 0, err)
        self.assertEqual((reps["toy"]["action"], reps["toy2"]["action"], reps["toy2"]["rows"]),
                         ("current", "rebuilt", 38))
        self.assertEqual(search(cfg, "배포", source="toy2")["keys"], ["toy:toy_m:1"])

    def test_one_source_failing_does_not_stop_the_other(self):
        """An unexpected error in one index update is reported for it (exit 1) and the other is still built."""
        cfg, dr = self.clone()
        ipath(dr).unlink()
        with mock.patch.object(toy2.Toy2Index, "applier", side_effect=sqlite3.OperationalError("disk I/O error")):
            rc, out, err = run_search("index", "--config", cfg, "--json")
        self.assertEqual(rc, 1, err)
        rep = json.loads(out)
        self.assertEqual((rep["toy2"]["action"], rep["toy2"]["reason"]),
                         ("failed", "error OperationalError: disk I/O error"))
        self.assertEqual((rep["toy"]["action"], rep["toy"]["seq"]), ("rebuilt", 3))
        self.assertFalse(ipath(dr, "toy2").exists())
        self.assertFalse(T.suffixed(ipath(dr, "toy2"), ".new").exists())
        self.assertEqual(run_search("index", "--config", cfg)[0], 0)


class TestEdges(T.ToyCase):
    APPS = (T.TOY,)
    STANDARD = False

    def bare_config(self, data_root):
        cfg = self.fx.base / "search.json"
        T.write_json(cfg, {"v": 1, "data_root": data_root})
        return cfg

    def test_missing_index_and_empty_ledger(self):
        cfg = self.bare_config(self.fx.data_root)
        self.assertEqual(run_search("search", "toy", "--config", cfg, "x")[:2], (2, ""))
        rc, out, err = run_search("search", "toy", "--config", cfg, "x", "--js")     # --json, abbreviated
        self.assertEqual(json.loads(out), {"error": "usage", "message": err.strip().removeprefix("search: "), "rc": 2})
        self.assertIn("index", err)
        rc, out, _ = run_search("index", "--config", cfg, "--source", "toy", "--json")
        rep = json.loads(out)["toy"]
        self.assertEqual((rc, rep["action"], rep["seq"], rep["rows"]), (0, "rebuilt", 0, 0))
        env = search(cfg, "가나다")
        self.assertEqual((env["total"], env["index"]["stale"]), (0, False))
        self.assertEqual(run_search("index", "--config", cfg, "--source", "toy")[0], 0)

    def test_a_query_that_starts_with_a_dash(self):
        cfg = self.bare_config(self.fx.data_root)
        for args in (["-회의"], ["-q", "-회의"]):                # argparse reads it as an option: the hint says how
            rc, _out, err = run_search("search", "toy", "--config", cfg, *args)
            self.assertEqual(rc, 2)
            self.assertIn("cannot start with '-'", err)
        for args in (["--", "-회의"], ["-q=-회의"], ["--query=-회의"]):     # these reach the query compiler
            rc, _out, err = run_search("search", "toy", "--config", cfg, *args)
            self.assertEqual(rc, 2)
            self.assertIn("bad query", err)
        self.assertIn("--max-text must not be negative", run_search("search", "toy", "--config", cfg, "x",
                                                                    "--max-text", "-1")[2])

    def test_data_root_outside_parent_refused(self):
        cfg = self.bare_config(T.TEST_PARENT.parent)        # outside the data parent wherever the checkout is
        self.assertEqual(run_search("index", "--config", cfg)[0], 2)
        self.assertEqual(run_search("index", "--config", self.bare_config("relative"))[0], 2)
        self.assertEqual(run_search("index", "--config", self.fx.base / "none.json")[0], 2)


# ---- the query half every app shares (driver.SearchDriver), on a driver with no app behind it

GROUP_SCHEMA = """
CREATE TABLE msgs(id INTEGER PRIMARY KEY, room TEXT NOT NULL, ts_ms INTEGER NOT NULL, sid INTEGER NOT NULL,
  deleted INTEGER NOT NULL, message TEXT NOT NULL);
CREATE TABLE users(user_id TEXT PRIMARY KEY, name TEXT NOT NULL, nick TEXT NOT NULL);
CREATE TABLE rooms(chat_id TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE labels(label_id TEXT PRIMARY KEY, name TEXT NOT NULL);
"""


class Fake(drv.SearchDriver):
    name, table, fts_table = "fake", "msgs", "msgs_fts"
    sort_cols = ("ts_ms", "sid")
    context_col = "room"
    group_modes = {
        "senders": drv.Group("t.user", "user_id", "users", "name", extra=(("nickname", "nick"),),
                             fallback=(None, "?")),
        "rooms": drv.Group("t.room", "chat_id", "rooms", "title", fallback=("(untitled)",)),
        "kinds": drv.Group("t.kind", "kind"),
        "labels": drv.Group("m.label", "id", "labels", "name", "label_id", keep_empty=True),
    }

    def hit(self, r, tz, marks, width):
        return {"id": r["id"]}


class CutTexts(unittest.TestCase):
    def test_text_and_tools_cut_with_their_context_rows(self):
        rows = [{"text": "abcdef", "tools": "ab", "context": [{"text": "ab"}, {"text": "abcdefg", "hit": True}]},
                {"text": "abc", "n": 1}, {"bucket": "2024-10", "n": 2}]
        self.assertEqual(drv.cut_texts(rows, 3), 2)
        self.assertEqual(rows, [{"text": "abc…", "tools": "ab", "cut": True,
                                 "context": [{"text": "ab"}, {"text": "abc…", "hit": True, "cut": True}]},
                                {"text": "abc", "n": 1}, {"bucket": "2024-10", "n": 2}])

    def test_fields_keep_only_the_named_keys(self):
        rows = [{"date": "d", "text": "t", "id": 1, "context": [{"text": "c", "id": 2}]}]
        drv.keep_fields(rows, {"date", "text"})
        self.assertEqual(rows, [{"date": "d", "text": "t", "context": [{"text": "c"}]}])

    def test_dedup_folds_the_same_text_into_its_first_row(self):
        notice = "2학기 수료식 일정 안내입니다 (synthetic)"
        rows = [{"text": notice, "date": "d1", "room": "a"}, {"text": "네", "date": "d2"},
                {"text": "@all @here  " + notice, "date": "d3", "room": "b", "id": 9}, {"text": "네", "date": "d4"}]
        self.assertEqual(drv.dedup(rows), 1)
        self.assertEqual(rows, [{"text": notice, "date": "d1", "room": "a", "also": [{"date": "d3", "room": "b"}]},
                                {"text": "네", "date": "d2"}, {"text": "네", "date": "d4"}])

    def test_search_all_merges_the_apps_envelopes(self):
        from rawlayer.management.commands.search import merge  # noqa: PLC0415
        envs = {"a": {"total": 3, "rows": [{"date": "2024-01-02", "text": "x", "id": 1},
                                           {"date": "2024-01-04", "text": "y", "id": 2}], "notes": ["n"]},
                "b": {"total": 1, "rows": [{"date": "2024-01-03", "text": "z", "id": 3}]},
                "c": {"error": "usage", "message": "m", "rc": 2}}
        env = merge(envs)
        self.assertEqual((env["total"], [r["id"] for r in env["rows"]]), (4, [1, 3, 2]))      # taking turns
        self.assertEqual(env["apps"], {"a": {"total": 3, "notes": ["n"]}, "b": {"total": 1},
                                       "c": {"error": "usage", "message": "m", "rc": 2}})
        env = merge(envs, limit=2, sort="newest", fields=["date"])
        self.assertEqual(env["rows"], [{"date": "2024-01-04", "app": "a"}, {"date": "2024-01-03", "app": "b"}])

    def test_search_all_help_prints_the_first_apps_help(self):
        import contextlib, io  # noqa: E401, PLC0415
        from rawlayer.management.commands import search as cmd  # noqa: PLC0415
        done = subprocess.CompletedProcess([], 0, stdout="usage: manage.py search a\n")
        with mock.patch.object(cmd.subprocess, "run", return_value=done) as run, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cmd.search_all(["a", "b"], ["--help"]), 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args[0][0][-3:], ["search", "a", "--help"])
        self.assertIn("search all", out.getvalue())
        self.assertIn("usage: manage.py search a", out.getvalue())

    def test_format_lines_is_one_line_per_row_whatever_the_app_calls_its_place(self):
        env = {"source": "all", "total": 9, "relaxed": True, "notes": ["n1"],
               "apps": {"a": {"mode": "hits", "total": 4, "index": {"stale": True}, "notes": ["n2"]},
                        "b": {"error": "usage", "message": "m", "rc": 2}},
               "rows": [{"date": "d1", "app": "a", "room": "방", "sender": "s", "snippet": "x\n[y]",
                         "context": [{"date": "d0", "sender": "t", "text": "c" * 30, "hit": True}]},
                        {"date": "d2", "app": "b", "page_title": "쪽", "role": "user", "text": "z"}]}
        self.assertEqual(drv.lines(env, 20).split("\n"), [
            "# all hits total=9 shown=2 relaxed", "# a total=4 stale", "# note [a]: n2", "# b error: m",
            "# note: n1", "d1 | a | 방 | s | x [y]", "> d0 | a | 방 | t | " + "c" * 19 + "…", "d2 | b | 쪽 | user | z"])
        env = {"source": "all", "total": 5, "apps": {"a": {"mode": "senders", "total": 5}},
               "rows": [{"app": "a", "label": "두\n줄", "n": 5}]}
        self.assertEqual(drv.lines(env).split("\n"), ["# all senders total=5 shown=1", "# a total=5", "a | 두 줄 | 5"])
        env = {"source": "toy", "mode": "timeline", "total": 3, "rows": [{"bucket": "2024-10", "n": 3}],
               "page": {"before": "1.2"}}
        self.assertEqual(drv.lines(env).split("\n"),
                         ["# toy timeline total=3 shown=1", '# page {"before": "1.2"}', "2024-10 | 3"])

    def test_a_snippet_without_a_match_starts_after_the_leading_mentions(self):
        self.assertEqual(drv.fts.highlight("@a @b 공지 본문", []), "…공지 본문")
        self.assertEqual(drv.fts.highlight("@a @b", []), "@a @b")
        self.assertEqual(drv.fts.highlight("@a @b 공지 본문", ["공지"]), "@a @b [공지] 본문")


class Context(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.addCleanup(self.con.close)
        self.con.executescript(GROUP_SCHEMA)
        #            id room  ts  sid deleted
        rows = [(1, "A", 10, 1, 0), (2, "A", 10, 2, 0), (3, "A", 20, 1, 0), (4, "A", 30, 1, 1), (5, "A", 40, 1, 0),
                (6, "B", 25, 1, 0), (7, "A", 50, 9, 0)]
        self.con.executemany("INSERT INTO msgs VALUES(?,?,?,?,?,'')", rows)
        self.d, self.tz = Fake(None), index.parse_tz("+09:00")

    def around(self, hit, n, deleted=False):
        r = self.con.execute("SELECT * FROM msgs WHERE id=?", (hit,)).fetchone()
        a = types.SimpleNamespace(include_deleted=deleted, width=40)
        return [(c["id"], c["hit"]) for c in self.d.context(self.con, r, n, a, self.tz)]

    def test_window_of_the_sort_key_inside_the_context_column(self):
        self.assertEqual(self.around(3, 1), [(2, False), (3, True), (5, False)])      # id 4 is deleted, B is another room
        self.assertEqual(self.around(3, 1, deleted=True), [(2, False), (3, True), (4, False)])
        self.assertEqual(self.around(3, 9), [(1, False), (2, False), (3, True), (5, False), (7, False)])
        self.assertEqual(self.around(2, 1), [(1, False), (2, True), (3, False)])      # same ts_ms: the sid orders them
        self.assertEqual(self.around(7, 2), [(3, False), (5, False), (7, True)])      # nothing after the last row
        self.assertEqual(self.around(6, 3), [(6, True)])                              # the only row of room B
