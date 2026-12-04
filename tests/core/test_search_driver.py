# -*- coding: utf-8 -*-
"""The search index driver (rawlayer.search.index) and the query half every app shares (driver.SearchDriver, the
output forms, search all) on the toy index: a three-round toy ledger for the reports, rebuild triggers, damaged and
crashed catch-ups and busy exits; then properties over generated toy corpora (folded by the toy applier in memory, or
indexed from a written ledger), envelopes and command lines."""
import contextlib
import copy
import datetime as _dt
import gzip
import io
import itertools
import json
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

from rawlayer.capture import fsio
from rawlayer.management.commands import search as search_cmd
from rawlayer.search import dense, driver as drv, fts, index
from tests.core import appfix as h
from tests.core import toyfix as T
from tests.core.toyapp import search as toy
from tests.core.toyfix import item, run_search

COLS = "id, key, origin, rev, seq, held, ts_ms, ts, message, ng"
D = toy.DRIVER
PARSER = drv._parser({"toy": toy})


def ipath(data_root):
    return Path(data_root) / "index" / "toy.sqlite"


def dump(data_root):
    """Everything the index derives from the ledger (row ids and build timestamps excluded)."""
    con = sqlite3.connect(fsio.ro_uri(ipath(data_root), immutable=False), uri=True)
    try:
        out = {t: sorted(con.execute(f"SELECT {COLS if t == 'item' else '*'} FROM {t}")) for t in ("item", "facet", "counts")}
        meta = dict(con.execute("SELECT k, v FROM meta"))
        out["head"] = (meta["head_seq"], meta["head_sha256"], meta["head_run"])
        return out
    finally:
        con.close()


def fts_ok(data_root):
    with contextlib.closing(sqlite3.connect(ipath(data_root))) as con:
        try:
            con.execute("INSERT INTO item_fts(item_fts, rank) VALUES('integrity-check', 1)")
            return True
        except sqlite3.DatabaseError:
            return False


def args(*argv):
    """A parsed toy search command line (what run() hands the driver's queries)."""
    return PARSER.parse_args(["search", "toy", "--config", "-", *argv])


def rec(key, rev, op="put", v="", ts=T.T0, origin="toy_a"):
    return {"origin": origin, "key": key, "rev": rev, "op": op, "kind": "item", "ts_ms": ts, "native": {"v": v}}


def corpus(recs):
    """An in-memory toy index of these records, as a full build folds them, opened as a search opens one."""
    con = sqlite3.connect(":memory:")
    con.executescript(index.META_DDL)
    toy.SPEC.create_tables(con)
    app = toy.SPEC.applier(con, True)
    for r in recs:
        app.record(r, 1)
    app.end_manifest(1)
    app.finish()
    con.execute("INSERT INTO item_fts(item_fts) VALUES('rebuild')")
    con.row_factory = sqlite3.Row
    fts.register_functions(con)
    return con


def write_manifest(data_root, seq, recs, run=None):
    """A committed manifest number seq holding recs (one segment per origin), as capture writes it."""
    raw = Path(data_root) / "raw"
    run = run or f"{1_700_000_000_000 + seq}-abcd"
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


def search(cfg, *args):
    rc, out, err = run_search("search", "toy", "--config", cfg, "--json", "--fields", "all", *args)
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
    return [Path(data_root, "raw", *s["path"].split("/")) for s in man["segments"]]


class ToyRounds:
    """Round 1: the standard inputs plus a non-string value; 2: an edit, a new version, a missing b:5; 3: m:3 moves, a new container."""

    def __init__(self):
        self.fx = T.ToyFixture().standard()
        self.rounds = 0

    def next_round(self):
        self.rounds += 1
        fx, r = self.fx, self.rounds
        fx.a_put("c2", [item(3, "API 키 발급"), item(4, 7)])
        thread = [item(1, "rapid 배포 준비"), item(1, "배포 완료"), item(2, "답글 하나")]
        if r >= 2:
            fx.a_put("c1", [item(1, "회의는 10월에 합니다"), item(2, "가나 나다 라마")])
            fx.m_put("c1", thread)
            fx.b_put("r1", [item(i, f"b{i}") for i in range(1, 21) if i != 5])
        if r >= 3:
            fx.m_put("c1", thread + [item(3, "잡담 메시지")])
            fx.m_put("c2", [])
            fx.a_put("c3", [item(5, "새 메시지 10월에")])
        return T.capture(fx)


class Scenario(T.ToyCase):
    """One three-round ledger, indexed after each round; tests that change anything work on clones."""
    APPS = (T.TOY,)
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
        rc, out, err = run_search("index", "--config", cfg, "--source", "toy", "--json", *extra)
        return rc, (json.loads(out)["toy"] if out.strip() else None), err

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
    def test_reports_of_three_capture_rounds(self):
        r1, r2, r3 = self.reports
        self.assertEqual([(r["action"], r["seq"]) for r in self.reports], [("rebuilt", 1), ("updated", 2), ("updated", 3)])
        self.assertEqual((r1["reason"], r1["records"], r3["bad_value"]), ("missing", 37, 1))
        self.assertEqual((self.index(self.cfg)[1]["action"], fts_ok(self.dr)), ("current", True))


class TestLedgerChanges(Scenario):
    def test_a_ledger_that_does_not_continue_the_index_rebuilds(self):
        cfg, dr = self.clone()                                  # a shorter ledger
        manifest_path(dr, 3).unlink()
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["reason"], rep["seq"]), (0, "rebuilt", "ledger_reset", 2))
        self.assertEqual(dump(dr), self.dumps[2])
        sc = ToyRounds()                                        # the genesis redone: the same seq of another run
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

    def test_mid_commit_stops_then_resumes(self):
        cfg, dr = self.round2_index_with_ledger3()
        seg = segments(dr, 3)[0]
        part = T.suffixed(seg, ".part")
        seg.chmod(0o600)
        seg.rename(part)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["seq"], rep["blocked"], rep["behind"]), (0, "current", 2, "mid_commit", True))
        self.assertEqual(search(cfg, "배포")["index"], {"seq": 2, "ledger_seq": 3, "stale": True})
        part.rename(seg)
        rc, rep, _ = self.index(cfg)
        self.assertEqual((rc, rep["action"], rep["seq"], rep["blocked"]), (0, "updated", 3, None))
        self.assertEqual(dump(dr), self.dumps[3])

    def test_a_missing_or_corrupt_segment_is_a_defect_and_the_index_is_left_alone(self):
        for damage in ("missing", "corrupt"):
            with self.subTest(damage=damage):
                cfg, dr = self.round2_index_with_ledger3()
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
                self.assertEqual(self.index(cfg, "--rebuild")[0], 1)
                self.assertEqual(dump(dr), before)              # the failed rebuild left the index alone
                self.assertFalse(T.suffixed(ipath(dr), ".new").exists())

    def test_a_crash_keeps_the_previous_index_and_the_next_run_catches_up(self):
        for hook, extra in (("end_manifest", ()), ("finish", ("--rebuild",))):      # mid catch-up, mid rebuild
            with self.subTest(hook=hook):
                cfg, dr = self.round2_index_with_ledger3()
                before = dump(dr)
                with mock.patch.object(toy.ToyApplier, hook, side_effect=RuntimeError("boom")):
                    rc, _out, err = run_search("index", "--config", cfg, "--source", "toy", *extra)
                self.assertEqual((rc, dump(dr), fts_ok(dr), T.suffixed(ipath(dr), ".new").exists()), (1, before, True, False))
                self.assertIn("RuntimeError", err)
                self.assertEqual(self.index(cfg)[1]["seq"], 3)
                self.assertEqual(dump(dr), self.dumps[3])

    def test_killed_catch_up_leaves_hot_journal_then_recovers(self):
        cfg, dr = self.round2_index_with_ledger3()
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
                self.assertEqual(run_search("search", "toy", "--config", cfg, "배포")[0], 2)
                rc, rep, _ = self.index(cfg)
                self.assertEqual((rc, rep["action"], rep["reason"]), (0, "rebuilt", "version"))
                self.assertEqual(search(cfg, "배포")["total"], 1)


class TestLocks(Scenario):
    def test_lock_busy_exit_75(self):
        cfg, dr = self.clone()
        code = ("import sys; from rawlayer.search.index import IndexLock; "
                f"l = IndexLock({str(dr / 'index')!r}, 'toy'); print('locked', flush=True); sys.stdin.read()")
        holder = subprocess.Popen([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.assertEqual(run_search("index", "--config", cfg, "--source", "toy")[0], 75)
            self.assertEqual(search(cfg, "배포")["total"], 1)       # readers are not blocked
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
            with mock.patch.object(index, "open_ro", quick):
                rc, _, err = run_search("search", "toy", "--config", cfg, "--json", "배포")
                self.assertEqual(rc, 75, err)
                self.assertNotIn("damaged", err)
        finally:
            writer.rollback()
            writer.close()


class TestEdges(T.ToyCase):
    APPS = (T.TOY,)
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


class TestOutputForms(unittest.TestCase):
    """The envelope's output forms and search all, over generated envelopes and rows."""
    CELLS = ("plain", "a\nb", "a\r\nb", "a | b", "", "넓은 한글 칸", "x\N{LINE SEPARATOR}y", "tab\there")
    CASES = 300

    def test_one_line_per_row(self):
        """For all envelopes (hits, group and timeline rows, search all with apps, notes and errors, context rows, a page)
        whose values hold line breaks, bars, tabs or wide text, and all widths >= 20: lines() prints one "#" header, one
        "#" line per app and per note, at most one page line, then one line per row and per context row ("> " the hit),
        a context row showing its hit's place and app unless it has its own (613e2c6, CX-C)."""
        seen = Counter()

        def check(rnd):
            cell = lambda: rnd.choice(self.CELLS)  # noqa: E731
            every = rnd.random() < 0.5                      # search all: rows and their apps
            kind = rnd.choice(("hits", "group", "timeline"))
            rows = []
            for _ in range(rnd.randint(0, 4)):
                if kind == "hits":
                    r = {"date": cell(), rnd.choice(drv.PLACE_KEYS): cell(), rnd.choice(("sender", "role")): cell(),
                         rnd.choice(("text", "snippet")): cell()}
                    if rnd.random() < 0.5:
                        r.update({drv.PLACE_KEYS[0]: "HITPLACE"}, **({"app": "HITAPP"} if every else {}))
                        r["context"] = [{"date": cell(), "text": cell(), "hit": rnd.random() < 0.3,
                                         **({drv.PLACE_KEYS[0]: "OWNPLACE"} if rnd.random() < 0.5 else {}),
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
            out = drv.lines(env, rnd.randint(20, 200))
            lines = out.split("\n")
            heads = 1 + sum(1 + len(e.get("notes", [])) for e in env.get("apps", {}).values()) + len(env["notes"]) \
                + ("page" in env)
            self.assertEqual(out.splitlines(), lines)
            self.assertEqual(len(lines), heads + sum(1 + len(r.get("context", [])) for r in rows))
            self.assertTrue(lines[0].startswith(index.flat(f"# {env['source']} {kind} total=")))
            self.assertTrue(all(ln.startswith("#") for ln in lines[:heads]))
            body = iter(lines[heads:])
            for r in rows:
                self.assertFalse(next(body).startswith(("#", "> ", "  ")))
                for c in r.get("context", []):
                    ln = next(body)
                    self.assertTrue(ln.startswith("> " if c["hit"] else "  "))
                    self.assertIn("OWNPLACE" if drv.PLACE_KEYS[0] in c else "HITPLACE", ln)
                    self.assertNotIn("HITPLACE" if drv.PLACE_KEYS[0] in c else "OWNPLACE", ln)
                    if every:
                        self.assertIn("OWNAPP" if "app" in c else "HITAPP", ln)
                        self.assertNotIn("HITAPP" if "app" in c else "OWNAPP", ln)
                    seen["context"] += 1
            seen["apps"] += "apps" in env
            seen["page"] += "page" in env
            seen["break"] += any(len(str(v).splitlines()) > 1 for r in rows for v in r.values())
        h.forall(check, self.CASES)
        self.assertTrue(all(seen[k] > 20 for k in ("context", "apps", "page", "break")), seen)

    def test_help_does_not_ask_for_the_config_manage_py_passes(self):
        """`manage.py search <app>` and `embed <app>` pass the app's own --config, so their usage lines print it as
        optional: read as required, it sent agents looking for a config file outside the checkout. Without one, a
        usage error."""
        p = index.Parser(prog="x")
        index.add_search_arguments(p, ["hits"])
        self.assertIn("[--config CONFIG]", p.format_usage())
        self.assertIn("[--config CONFIG]", dense._parser().format_usage())
        with self.assertRaises(index.UsageError):
            index.load_data_root(None)

    def test_the_place_filter_and_the_list_have_one_name(self):
        """--in and --list are the driver's, stored under the attribute a source names (its rooms, channels, pages,
        ...): every app's help prints the same two entries and `search all --in X` reaches each app; a source that
        names none (the toy) does not take them. Six apps had five names for the filter and four for the list. The
        mode that counts by place is `places` in each of them too (`search all --mode places`): a source with --in
        and no such mode does not load."""
        class Rooms(drv.SearchDriver):
            place_flag, list_flag, group_modes = "room", "list_rooms", {"places": drv.Group("t.room", "room")}

        class Unnamed(drv.SearchDriver):
            place_flag, group_modes = "room", {"rooms": drv.Group("t.room", "room")}
        p, q = index.Parser(prog="x"), index.Parser(prog="x")
        with self.assertRaises(drv.registry.RegistryError):
            Unnamed(None).add_arguments(index.Parser(prog="x"))
        Rooms(None).add_arguments(p)
        self.assertEqual(p.parse_args(["--mode", "places"]).mode, "places")
        a = p.parse_args(["--in", "a", "--in", "b", "--list"])
        self.assertEqual((a.room, a.list_rooms, p.parse_args([]).room), (["a", "b"], True, []))
        D.add_arguments(q)
        self.assertFalse({"--in", "--list"} & set(q._option_string_actions))
        with self.assertRaises(index.UsageError):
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

    def test_cut_texts(self):
        """For all rows (context rows nested in them) holding strings, other values or none under "text", "tools",
        "recipients" and other keys, and n in 1..5: cut_texts leaves every such string at most n + 1 long, cuts the
        longer ones to their first n characters and "…", sets cut: true on exactly the rows it changed, returns how
        many strings it cut, and cuts nothing the second time (21fc945, e472adb)."""
        keys = ("text", "tools", "recipients")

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
            self.assertEqual(drv.cut_texts(rows, n), sum(longer(r.get(k)) for r in each(before) for k in keys))
            for b, r in zip(each(before), each(rows), strict=True):
                self.assertEqual(r.get("cut"), True if any(longer(b.get(k)) for k in keys) else None)
                for k, v in b.items():
                    if k != "context":
                        self.assertEqual(r[k], v[:n] + "…" if k in keys and longer(v) else v)
            again = copy.deepcopy(rows)
            self.assertEqual((drv.cut_texts(rows, n), rows), (0, again))
        verify([{"text": "abcdef", "context": [{"text": "abcdefg", "hit": True}]}, {"text": "abc"}], 3)   # 21fc945's
        h.forall(lambda rnd: verify(rows_of(rnd), rnd.randint(1, 5)), self.CASES)

    def test_dedup_and_fields(self):
        """For all rows whose texts are drawn from copies of one notice (other whitespace, leading @mentions), texts
        shorter than DEDUP_MIN, empty or missing ones: dedup keeps the first row of each text (whitespace and leading
        @mentions aside) in order, folds the later ones into it, listing each in its "also" with the ALSO_KEYS only,
        never folds a text shorter than DEDUP_MIN, returns how many it folded and folds nothing the second time; for
        all field lists keep_fields drops no row and keeps only the named keys, "context" and "also", in context rows
        too (66350b6)."""
        notice = "2학기 수료식 일정 안내입니다 (synthetic)"
        texts = (notice, "@all @here  " + notice, notice.replace(" ", "\n "), notice + " 2", "x" * (drv.DEDUP_MIN - 1),
                 "x" * drv.DEDUP_MIN, "@a " + "x" * drv.DEDUP_MIN, "@ " + "x" * drv.DEDUP_MIN, "@only", "", None)
        keys = (*drv.ALSO_KEYS, "id", "text", "snippet")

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
                if len(t) >= drv.DEDUP_MIN and t in first:
                    first[t].setdefault("also", []).append({k: r[k] for k in drv.ALSO_KEYS if k in r})
                else:
                    first.setdefault(t, r)
                    want.append(r)
            before = len(rows)
            self.assertEqual((drv.dedup(rows), rows), (before - len(want), want))
            self.assertEqual(drv.dedup(rows), 0)
            fields = set(rnd.sample(keys, rnd.randint(0, 4)))
            drv.keep_fields(rows, fields)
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
        self.assertEqual([index.is_locked(e) for e in raised + made], [True, False, False, True, True, False, False,
                                                                       False, False])


class TestQueries(unittest.TestCase):
    """The driver's queries on generated toy corpora, compared with what the documented rule says they return."""
    WORDS = ("배포", "배포가", "회의록", "서버", "장애", "회", "a", "api", "보냈다", "보내", "잡담", "x")
    QUERIES = ("배포", "배포가", "회의록 서버", "회", "서버 회", "api", "보냈다", "서버 -장애", '"배포 서버"', "장애 OR 잡담",
               "x a", "-x", "회의록*", "배포 -서버", "회의록 -잡담 -a")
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
            tz, flt = index.parse_tz(a.tz), D.filters(a, index.parse_tz(a.tz))
            try:
                q, exact, _n, _m = D.compile(query)
            except index.UsageError:
                seen["bad query"] += 1
                return
            matched = None
            for qq in (q, exact) if exact else (q,):
                body, params = D.body(qq, flt)
                full = {}
                for sort in ("rank", "newest", "oldest"):
                    full[sort] = [r[0] for r in con.execute(f"SELECT t.id {body} ORDER BY {D.order(qq, sort)}", params)]
                    for n in range(1, len(full[sort]) + 2):
                        self.assertEqual(D.ranked(con, qq, flt, n, sort), full[sort][:n], (sort, n))
                self.assertEqual(full["newest"], full["oldest"][::-1])
                for k in ("verify", "weak", "alt", "exclude"):
                    seen[k] += bool(getattr(qq, k)) and bool(full["rank"])
                matched = matched if qq is exact else len(full["rank"])
            totals = {D.hits(con, args("--limit", str(n), "--sort", s), q, flt, tz, exact)["total"]
                      for n in (1, 99) for s in ("rank", "newest", "oldest")}
            self.assertEqual(totals, {matched})
        h.forall(check, self.CASES)
        self.assertTrue(all(seen[k] > 5 for k in ("verify", "weak", "alt", "exclude")), seen)

    def test_totals_agree(self):
        """For all toy corpora, queries (or none, with a date filter), filters and time zones: the hits total, the
        count total, the sum of the timeline's months plus the undated matches and the sum of the group rows are the
        same number (invariant; 627a2e9)."""
        seen = Counter()

        def check(rnd):
            con = self.random_corpus(rnd)
            query = rnd.choice((None, *self.QUERIES))
            flags = ["--tz", rnd.choice(self.TZ)] + (["--include-deleted"] if rnd.random() < 0.3 else []) \
                + (["--since", rnd.choice(("1970", "2020-09", "2020-09-13 21:00"))] if rnd.random() < 0.5 or not query
                   else [])
            a = args(*flags)
            tz, flt = index.parse_tz(a.tz), D.filters(a, index.parse_tz(a.tz))
            try:
                q, exact = D.compile(query)[:2] if query else (None, None)
            except index.UsageError:
                return
            hits = D.hits(con, a, q, flt, tz, exact) if q else D.browse(con, a, None, flt, None, tz)
            body, params = D.body(q, flt)
            undated = sum(index.fmt_ts(r[0], tz) == "?" for r in con.execute(f"SELECT t.ts {body}", params))
            count = D.aggregate(con, args(*flags, "--mode", "count"), q, flt, tz)["total"]
            timeline = D.aggregate(con, args(*flags, "--mode", "timeline", "--limit", "0"), q, flt, tz)
            groups = D.aggregate(con, args(*flags, "--mode", "origins", "--limit", "99"), q, flt, tz)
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
                tz, flt = index.parse_tz(a.tz), D.filters(a, index.parse_tz(a.tz))
                for way, more in (("before", "more_older"), ("after", "more_newer")):
                    got, cursor = [], None if way == "before" else ("after", *keys[want[0]][1:])
                    while True:
                        res = D.browse(con, a, None, flt, cursor, tz)
                        ids = [r["id"] for r in res["rows"]]
                        got = ids + got if way == "before" else got + ids
                        for r in res["rows"]:
                            self.assertEqual(D.parse_cursor(r["cursor"], "--" + way, way == "before"), keys[r["id"]][1:])
                        if not res["page"][more]:
                            break
                        cursor = (way, *D.parse_cursor(res["page"][way], "--" + way, way == "before"))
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
            a = args("--tz", tz_text, "--limit", "2")
            tz, flt = index.parse_tz(tz_text), D.filters(a, index.parse_tz(tz_text))
            q = D.compile("공통")[0]
            rows = D.hits(con, args("--tz", tz_text, "--limit", "99"), q, flt, tz)["rows"]
            for r in rows:
                s = r["ts_ms"] // 1000 + index.tz_offset_s(tz)
                self.assertEqual(r["date"] == "?", not (r["ts_ms"] >= 1000 and s < 253_402_300_800), r)
            page = D.browse(con, a, None, flt, None, tz)
            while page["page"]["more_older"]:
                page = D.browse(con, a, None, flt, ("before", *D.parse_cursor(page["page"]["before"], "--before")), tz)
            for mode in ("timeline", "origins"):
                res = D.aggregate(con, args("--tz", tz_text, "--mode", mode), q, flt, tz)
                drv.lines(dict(res, source="toy"), 40)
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

        cases = [(tz, form, *bounds(form, index.tz_offset_s(index.parse_tz(tz)))) for tz in self.TZ for form in forms]
        con = self.corpus([rec(f"{i}.{edge}", 1, v="본문", ts=ts) for i, (_tz, _f, lo, hi) in enumerate(cases)
                      for edge, ts in enumerate((lo - 1, lo, hi, hi + 1))])
        with mock.patch.object(index.time, "time", return_value=now):
            for i, (tz, form, _lo, _hi) in enumerate(cases):
                for flags, want in ((("--since", form, "--until", form), {1, 2}), (("--since", form), {1, 2, 3}),
                                    (("--until", form), {0, 1, 2})):
                    flt = D.filters(args("--tz", tz, *flags), index.parse_tz(tz))
                    got = {int(r[0].split(".")[1]) for r in con.execute(
                        f"SELECT key FROM item t WHERE {' AND '.join(flt.where)} AND key LIKE '{i}.%'", flt.params)}
                    self.assertEqual(got, want, (tz, flags))


class TestIndexProperties(T.ToyCase):
    """The index driver over written ledgers: catch-up against rebuild, the stale flag."""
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
        base, q, tz, runs = self.root(), D.compile("본문")[0], index.parse_tz("+09:00"), Counter()

        def answers(dr):
            con = index.open_ro(index.index_path(dr, toy.SPEC))
            con.row_factory = sqlite3.Row
            fts.register_functions(con)
            try:
                return [D.hits(con, a, q, D.filters(a, tz), tz) for a in (args(), args("--include-deleted"))]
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
                    self.assertEqual(index.update(child, toy.SPEC)["action"], "updated")
                    caught_up = dump(child), answers(child)
                    index.update(child, toy.SPEC, rebuild=True)
                    self.assertEqual((dump(child), answers(child), fts_ok(child)), (*caught_up, True), done + group)
                    visit(child, seq + 1, done + group, rev + size)
                    T.force_rmtree(child)

        write_manifest(base / "0", 1, [rec("toy:seed", 1, v="씨앗 본문", origin="toy_b")])
        index.update(base / "0", toy.SPEC)

        def lax(path):                      # durability is not what this checks, and fsync costs most of its time
            con = writer(path)
            con.execute("PRAGMA synchronous=OFF")
            return con
        writer = index._writer
        with mock.patch.object(index, "_writer", lax):
            visit(base / "0", 1, (), 0)
        self.assertEqual(runs, {1: 2, 2: 8, 3: 32})

    def test_stale_flag(self):
        """For a ledger of three manifests, an index built at each seq h, each manifest file removed (or none), before
        and after an update: stale is true exactly when the index is not at the head of an unbroken ledger, and an
        update past a missing manifest reports it as a defect (051cf8a; CX-1)."""
        recs = [[rec(f"toy:{s}", 1, v=f"단어{s} 공통")] for s in (1, 2, 3)]
        for at, missing, update in itertools.product((1, 2, 3), (None, 1, 2, 3), (False, True)):
            dr = self.root() / "data"
            for s in (1, 2, 3):
                write_manifest(dr, s, recs[s - 1])
                if s == at:
                    index.update(dr, toy.SPEC)
            if missing:
                manifest_path(dr, missing).unlink()
            present = [s for s in (1, 2, 3) if s != missing]
            unbroken = present == list(range(1, len(present) + 1))
            rep = index.update(dr, toy.SPEC) if update else None
            with contextlib.closing(index.open_ro(index.index_path(dr, toy.SPEC))) as con:
                fresh = index.freshness(dr, dict(con.execute("SELECT k, v FROM meta")))
            case = (at, missing, update)
            self.assertEqual(fresh["stale"], not unbroken if update else not (unbroken and at == present[-1]), case)
            if update:
                self.assertEqual((rep["blocked"], rep["behind"]), (None, False) if unbroken else ("defect", True), case)
        dr = self.fx.data_root                  # CX-1 end to end: index at 1, ledger 1..3, manifest 2 gone
        for s in (1, 2, 3):
            write_manifest(dr, s, recs[s - 1])
            if s == 1:
                index.update(dr, toy.SPEC)
        manifest_path(dr, 2).unlink()
        rc, out, _ = run_search("index", "--config", self.fx.config_path, "--source", "toy")
        self.assertEqual((rc, "STOPPED: manifest 2" in out), (1, True))
        env = search(self.fx.config_path, "단어3")
        self.assertEqual((env["total"], env["index"]), (0, {"seq": 1, "ledger_seq": 3, "stale": True}))


class TestRunCommand(T.ToyCase):
    """run() end to end on a written toy ledger."""
    STANDARD = False

    def index(self, texts):
        write_manifest(self.fx.data_root, 1, [rec(f"toy:{i}", 1, v=t, ts=T.T0 + i) for i, t in enumerate(texts)])
        index.update(self.fx.data_root, toy.SPEC)

    def test_json_is_compact_without_fields(self):
        """Without --fields a hit row keeps the app's fields and the marks a mode adds, minus its empty values, the
        container the envelope (for a context row, its hit) names and the snippet that repeats its text (a whole
        text of at most --width characters; without a query, any text), and a group row stays whole; the envelope
        loses the echo of the call and its empty flags, filters and notes, never total or rows; --fields all prints
        every key of both."""
        hit = {"id": 7, "date": "d", "room": "r", "sender": "", "deleted": False, "reply_count": 0, "text": "short",
               "snippet": "short", "cursor": "c", "sources": {"kw": 1, "sem": None},
               "context": [{"id": 6, "date": "d0", "room": "r", "text": "x" * 30, "snippet": "x" * 20, "hit": False},
                           {"id": 7, "date": "d", "room": "other", "text": "", "snippet": "(photo)", "hit": True}]}
        rows = [hit, {"id": 8, "date": "d", "text": "y" * 21, "snippet": "y" * 20, "deleted": True},
                {"id": 9, "date": "d", "room": "top", "text": "cut…", "snippet": "…y…", "cut": True}, {"label": "g", "n": 0}]
        fields = ("date", "room", "sender", "text", "deleted", "reply_count")
        drv.compact_rows(rows, fields, 20, {"room": "top"})
        self.assertEqual(rows, [
            {"date": "d", "room": "r", "text": "short", "sources": {"kw": 1, "sem": None},
             "context": [{"date": "d0", "text": "x" * 30, "snippet": "x" * 20},
                         {"date": "d", "room": "other", "snippet": "(photo)", "hit": True}]},
            {"date": "d", "text": "y" * 21, "snippet": "y" * 20, "deleted": True},
            {"date": "d", "text": "cut…", "snippet": "…y…", "cut": True}, {"label": "g", "n": 0}])
        rows = [{"date": "d", "text": "y" * 30, "snippet": "y" * 20, "cut": True}, {"date": "d", "text": "", "snippet": "(photo)"}]
        drv.compact_rows(rows, fields, 0, {})                                   # no query: a snippet is its text's head
        self.assertEqual(rows, [{"date": "d", "text": "y" * 30, "cut": True}, {"date": "d", "snippet": "(photo)"}])
        env = {"source": "toy", "mode": "hits", "query": "q", "normalized_query": None, "relaxed": False,
               "window": False, "filters": {"sender": None, "since": 5, "include_deleted": False}, "tz": "+09:00",
               "total": 0, "rows": [], "hybrid": {"available": True, "model": "m", "stale": False}, "updated_at": "u",
               "index": {"seq": 1, "ledger_seq": 1, "stale": False}, "notes": []}
        self.assertEqual(drv.compact_env(env), {
            "mode": "hits", "query": "q", "filters": {"since": 5}, "total": 0, "rows": [],
            "hybrid": {"available": True}, "index": {"seq": 1, "ledger_seq": 1, "stale": False}})
        said = {"relaxed": True, "filters": {"sender": None}, "notes": ["n"], "hybrid": {"available": False, "reason": "r"}}
        self.assertEqual(drv.compact_env(said), {k: v for k, v in said.items() if k != "filters"})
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

    def test_a_query_that_starts_with_a_dash(self):
        """For the queries "-회의", "-", "--x", '"-w"', "a -b" and "": after -- or as -q=QUERY each reaches the query
        compiler (a result, or a refusal that is not argparse's); given bare, one that starts with a single '-' is
        refused with a hint naming those two forms, one that starts with '--' gets argparse's plain message as a
        mistyped --option does, and the rest reach the compiler (e472adb, 21fc945)."""
        self.index(["회의 -w a -b 본문"])
        errors, error = [], index.Parser.error

        def spy(parser, message):
            errors.append(message)
            error(parser, message)
        with mock.patch.object(index.Parser, "error", spy):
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
                        self.assertTrue(rc == 0 or msg.startswith("bad query") or msg == D.browse_hint, case)
            rc, out, _ = run_search("search", "toy", "--config", self.fx.config_path, "--json", "--limt", "3", "회의")
            self.assertEqual((rc, errors[-1].startswith("unrecognized arguments: --limt"), "-q=" in errors[-1]), (2, True, False))
