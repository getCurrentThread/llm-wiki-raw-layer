"""claudecode on rawlayer/core/search.py: incremental == rebuild over random rounds, browsing pages through every row
once, the erasure path, a whole session with its subagents, the index step through the core's main and collect on the
registered APP."""
import json
import sqlite3
import unittest
from contextlib import closing
from rawlayer import collect, registry
from rawlayer.core import search as s
from rawlayer.search import fts
from claudecode.search import APP
from .fixtures import Fixture, CID, MID, row
from tests.core import appfix as h

ROUND_CASES, PAGE_CASES, FOLD_CASES = 3, 8, 150
TS = ["2024-10-01T00:00:00.000Z", "2024-10-01T00:00:00.001Z", "1970-01-01T00:00:00.000Z", "1969-12-31T23:59:59.999Z"]
CONTAINERS = ("history", "s1", "s1.agent-a", "s1.a.b", "s2.a.b.c")       # 0-3 dots
# CX-D: two history prompts of one millisecond and one session (fetch.py sets n to the timestamp)
CXD = {"history": [[row("h1", session="s1", n=1727740800000, role="prompt"),
                    row("h2", session="s1", n=1727740800000, role="prompt")]]}


def generated(rng, rounds=1):
    """`rounds` archive states, each the one before plus new rows, some texts changed (archived rows stay)."""
    rows, out = {}, []
    for _ in range(rounds):
        for cid in rng.sample(CONTAINERS, rng.randint(1, 3)):
            for _ in range(rng.randint(1, 3)):
                rows.setdefault(cid, []).append(row(f"u{len(rows.get(cid, []))}", session=rng.choice(("s1", "s2")),
                                                    n=rng.choice((0, 1727740800000)), ts=rng.choice(TS)))
        for r in (r for rs in rows.values() for r in rs if rng.random() < 0.3):
            r["text"] = rng.choice(("synthetic deployment", "edited deployment", "other words"))
        out.append({cid: [[dict(r) for r in rs]] for cid, rs in rows.items()})
    return out


class PropertyTests(unittest.TestCase):
    def indexed(self, writes):
        """A fixture captured and indexed incrementally after each archive state of `writes`."""
        fx = Fixture()
        self.addCleanup(h.force_rmtree, fx.base)
        for w in writes:
            fx.write(w)
            self.assertEqual(h.capture(fx), 0)
            s.update(fx.data_root, APP)
        return fx

    def browse(self, fx, *args):
        rc, out, err = h.run_rawsearch(["claudecode", "--config", fx.config_path, "--json", "--fields", "all", "--in", "synthetic",
                                        *args])
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_incremental_equals_rebuild(self):
        """For all ledgers of random rounds (rows added, texts edited): the index caught up after every round equals
        the one rebuilt from the whole ledger, row ids included (invariant)."""
        def snapshot(fx):
            with closing(sqlite3.connect(s.index_path(fx.data_root, APP))) as con:
                return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                        for t in ("msgs", "sessions", "counts")}

        def check(rng):
            fx = self.indexed(generated(rng, rounds=3))
            incremental = snapshot(fx)
            s.update(fx.data_root, APP, rebuild=True)
            self.assertEqual(incremental, snapshot(fx))
        h.forall(check, ROUND_CASES)

    def test_catch_up_equals_rebuild(self):
        """appfix.check_catch_up over messages that change session, role and text (invariant)."""
        def make(rng):
            cid, ident = rng.choice(CONTAINERS), rng.choice(("u1", "u2", "u3"))
            native = row(ident, session=rng.choice(("s1", "s2", "s3")), n=rng.choice((0, 5)), ts=rng.choice(TS),
                         role=rng.choice(("user", "assistant", "prompt")), text=rng.choice(("배포 계획", "edited", "")),
                         tools=rng.choice(([], [{"name": "Bash", "summary": "x"}])))
            return "msg", f"cc:msg:{cid}:{ident}", native, {}
        h.check_catch_up(self, APP, make, FOLD_CASES)

    def test_cursors_page_through_every_row_once(self):
        """For all indexes of rows sharing ts_ms, n and session in containers with 0-3 dots: a row's cursor parses back
        to its sort key, and browsing at limits 1-3 with --before and with --after visits every row exactly once
        (21fc945, CX-D)."""
        ties = []

        def check(writes):
            fx = self.indexed(writes)
            rows = [(cid, r) for cid, parts in writes[-1].items() for r in parts[0]]
            want = sorted(f"cc:msg:{cid}:{r['uuid']}" for cid, r in rows)
            ties.append(len(rows) - len({(cid, r["ts"], r["n"]) for cid, r in rows}))     # the old key's duplicates
            with closing(sqlite3.connect(s.index_path(fx.data_root, APP))) as con:
                con.row_factory = sqlite3.Row
                for r in con.execute("SELECT * FROM msgs"):
                    self.assertEqual(APP["cursor"](APP["hit"](r, 0, [], 140)["cursor"], "--before"),
                                     tuple(r[c] for c in APP["sort_cols"]))
            for limit in ("1", "2", "3"):
                env = self.browse(fx, "--limit", limit)
                older = env["rows"]
                while env["page"]["more_older"] and len(older) <= len(want):
                    env = self.browse(fx, "--limit", limit, "--before=" + env["page"]["before"])
                    older = env["rows"] + older
                env, newer = {"rows": older[:1], "page": {"more_newer": True, "after": older[0]["cursor"]}}, older[:1]
                while env["page"]["more_newer"] and len(newer) <= len(want):
                    env = self.browse(fx, "--limit", limit, "--after=" + env["page"]["after"])
                    newer = newer + env["rows"]
                self.assertEqual(sorted(r["key"] for r in older), want, limit)
                self.assertEqual([r["key"] for r in newer], [r["key"] for r in older], limit)
        check([CXD])
        h.forall(lambda rng: check(generated(rng)), PAGE_CASES)
        self.assertGreater(sum(ties[1:]), PAGE_CASES // 4)       # the generator keeps making CX-D's shape


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)

    def query(self, *args):
        rc, out, err = h.run_rawsearch(["claudecode", "--config", self.fx.config_path, "--json", "--fields", "all", *args])
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_purged_clears_search_text(self):         # the erasure path: neither the message nor its FTS entry stays
        con = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(con.close)
        fts.register_functions(con)
        con.executescript(s.META_DDL)
        con.executescript(APP["schema"])
        con.execute(fts.fts_ddl("msgs"))
        for stmt in s.fts_triggers("msgs"):
            con.execute(stmt)
        st, rec = s.new_state(APP, False), h.records(self.fx)[0]
        APP["fold"](con, rec, 1, st)
        APP["derive"](con, st)
        match = "SELECT count(*) FROM msgs_fts WHERE msgs_fts MATCH 'deployment'"
        self.assertEqual(con.execute(match).fetchone()[0], 1)
        APP["fold"](con, dict(rec, op="purged", rev=2, native=None), 2, st)
        APP["derive"](con, st)
        self.assertEqual(con.execute("SELECT message,tools,ng FROM msgs").fetchone(), ("", "", ""))
        self.assertEqual(con.execute(match).fetchone()[0], 0)

    def test_whole_session_includes_subagents_and_order(self):
        agent = CID + ".agent.test"
        self.fx.write({CID: [[row(), row("reply", role="assistant", n=2, ts="2024-10-01T00:00:02Z")]],
                     agent: [[row("agent-reply", role="assistant", agent="agent.test", n=1,
                                  ts="2024-10-01T00:00:01Z")]],
                     "other": [[row("other", session="other")]]})
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        result = self.query("--session", CID, "--limit", "1")
        self.assertEqual((result["mode"], result["total"]), ("session", 3))
        self.assertEqual([r["key"] for r in result["rows"]],
                         [f"cc:msg:{CID}:{MID}", f"cc:msg:{agent}:agent-reply", f"cc:msg:{CID}:reply"])

    def test_index_step_runs_on_the_core(self):
        """capture's index step (the core's main(["index", ...])): the line of counts, then current."""
        s.update(self.fx.data_root, APP, rebuild=True)
        self.fx.write({CID: [[row(), row("second", n=1)]]})
        self.assertEqual(h.capture(self.fx), 0)
        rc, out, err = h.run_rawsearch(["index", "--config", self.fx.config_path, "--json"])
        self.assertEqual((rc, err), (0, ""))
        rep = json.loads(out)["claudecode"]
        self.assertEqual((rep["action"], rep["manifests"], rep["records"], rep["behind"]), ("updated", 1, 1, False))
        rc, out, _err = h.run_rawsearch(["index", "--config", self.fx.config_path])
        self.assertEqual(rc, 0)
        self.assertRegex(out, r"^claudecode: current seq=2 ledger_seq=2 manifests=0 records=0 seconds=[0-9.]+\n$")

    def test_collect_reads_the_app(self):
        """collect's path (rawlayer/commands/collect.py) on the registered APP: open, stamp check, export."""
        app = s.complete(registry.search_modules()["claudecode"].APP)
        con, _meta, fresh = s.open_search(self.fx.data_root, app)
        self.addCleanup(con.close)
        self.assertEqual(s.containers(con, app), ["session-one"])
        rep = collect.export("claudecode", "chat", app, con, self.fx.base / "vault", dry_run=True)
        self.assertEqual((rep["files"], rep["written"], fresh["stale"]), (1, 1, False))
