# -*- coding: utf-8 -*-
"""rawlayer/collect.py and `manage.py collect` on stand-in hooks: closed months packed, the open month held back,
include/exclude, every unit accounted for, orphans kept until --prune (which refuses a stale or empty index) and
refusals."""
import contextlib
import datetime
import importlib
import io
import itertools
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rawlayer import collect as W
from rawlayer import registry
from rawlayer.commands import collect as command
from rawlayer.core import search as s
from tests.core import appfix as h
from tests.core import toyfix as T

KST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime(2026, 10, 15, 12, 0, tzinfo=KST).timestamp()


def ts(*a):
    return int(datetime.datetime(*a, tzinfo=KST).timestamp())


def hooks(data):
    """What collect reads of an APP, over {container: (label, units)}; its index: index(data)."""
    return {"container": "c", "query_table": "t", "chunk_units": lambda con, c: data[c]}


def index(data):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t(c TEXT)")
    con.executemany("INSERT INTO t VALUES(?)", [(c,) for c in data for _ in range(2)])
    return con


CHAT = {
    "ch1": ("team › dev", [("p1", ts(2026, 9, 3, 14, 22), "alice: hi", False),
                           ("p2", ts(2026, 9, 3, 14, 23), "bob: two\nlines", False),
                           ("p3", ts(2026, 9, 4, 9, 0), "alice: next day", False),
                           ("p4", ts(2026, 10, 1, 9, 0), "alice: open month", False),
                           ("p5", 0, "alice: no date", False)]),
}


class Project(unittest.TestCase):
    """A throwaway wiki vault (schema.md and wiki/) under the test data parent."""

    def setUp(self):
        self.project = Path(tempfile.mkdtemp(prefix="collect-", dir=T.TEST_PARENT))
        self.addCleanup(shutil.rmtree, self.project, True)
        (self.project / "schema.md").write_text("schema", encoding="utf-8")
        (self.project / "wiki").mkdir()

    def files(self, app="toy"):
        root = self.project / "raw" / "sources" / app
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.md"))


class Export(Project):
    def export(self, data=CHAT, layout="chat", **kw):
        with contextlib.closing(index(data)) as con:
            return W.export("toy", layout, hooks(data), con, self.project, now=NOW, **kw)

    def test_chat_files_pack_closed_months_and_hold_the_open_one_and_a_rerun_writes_nothing(self):
        self.assertEqual((self.export(dry_run=True)["written"], (self.project / "raw").exists()), (1, False))
        rep = self.export()
        dev = W.name("team › dev", "ch1")
        self.assertEqual(self.files(), [f"{dev}/2026-09.md"])
        self.assertEqual((rep["files"], rep["written"], rep["held"], rep["undated"]), (1, 1, 1, 1))
        path = self.project / "raw/sources/toy" / dev / "2026-09.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn('container: "ch1"\n', text)
        self.assertIn("\n## 2026-09-03\n\n- 14:22 alice: hi\n- 14:23 bob: two\n  lines\n", text)
        self.assertNotIn("open month", text)
        self.assertNotIn("no date", text)
        mtime = path.stat().st_mtime_ns
        rep = self.export()
        self.assertEqual((rep["written"], rep["unchanged"], rep["orphans"], path.stat().st_mtime_ns), (0, 1, 0, mtime))

    def test_an_exclude_wins_over_an_include(self):
        """collect sends data out: only what include names and exclude does not leaves."""
        mail = {"a": ("Hi / Bot", [("k1", ts(2026, 9, 1), "x", False)]), "b": ("Hi / ann", [("k2", ts(2026, 9, 2), "y", False)])}
        rep = self.export(mail, "mail", include=["hi"], exclude=["BOT"])
        self.assertEqual((rep["files"], rep["filtered"]), (1, 1))

    def test_prune_deletes_orphans_only_on_a_fresh_index_that_produced_a_file(self):
        """for all (stale index or not) x (files produced: none from an empty index, none with every month open, one,
        several) x (orphans: 0-2) x --dry-run x --prune: the orphans are deleted iff --prune without --dry-run on a
        fresh index that produced a file; a refusal leaves the tree byte for byte as it was, and another app's folder
        is never touched (6eeeaf9)."""
        ops = ("team › ops", [("q1", ts(2026, 8, 1), "carol: august", False)])
        produced = {"empty": {}, "open": {"ch1": ("dev", CHAT["ch1"][1][-2:])}, "one": CHAT,
                    "several": {**CHAT, "ch2": ops}}
        raw = self.project / "raw"
        orphans = [raw / "sources/toy" / rel for rel in ("renamed (00000000)/2026-01.md", "old.md")]

        def tree():
            return {p.relative_to(raw).as_posix(): p.read_bytes() for p in raw.rglob("*") if p.is_file()}

        for stale, files, n, dry_run, prune in itertools.product((False, True), produced, range(3), (False, True),
                                                                 (False, True)):
            with self.subTest(stale=stale, files=files, orphans=n, dry_run=dry_run, prune=prune):
                shutil.rmtree(raw, ignore_errors=True)
                for path in orphans[:n] + [raw / "sources/toy2/keep.md"]:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("x", encoding="utf-8")
                before = tree()
                act = prune and not dry_run
                if act and (stale or (n and files in ("empty", "open"))):
                    with self.assertRaisesRegex(W.Refused, "--prune"):
                        self.export(produced[files], prune=prune, dry_run=dry_run, stale=stale)
                    self.assertEqual(tree(), before)
                    continue
                rep = self.export(produced[files], prune=prune, dry_run=dry_run, stale=stale)
                gone = act and files in ("one", "several")
                self.assertEqual((rep["orphans"], [p.exists() for p in orphans[:n]]), (n, [not gone] * n))
                self.assertEqual(rep.get("pruned"), n if act else None)
                self.assertTrue((raw / "sources/toy2/keep.md").exists())
                if dry_run:
                    self.assertEqual(tree(), before)

    def test_every_unit_is_in_one_file_or_counted_once(self):
        """for all indexes of dated and undated units, layouts, include/exclude and since settings: every unit is in
        exactly one file or counted once as held (chat, mail: dated, in the open month), undated (chat, mail: no date,
        never written) or filtered, and held and undated count exactly those (invariant)."""
        CASES = 300
        tz, labels = s.parse_tz(W.TZ), ("team › dev", "team › ops", "Hi / Bot")
        seen = dict.fromkeys(("held", "undated", "filtered", "files", "page undated"), 0)

        def check(rng):
            kind = rng.choice(W.LAYOUTS)
            items = [(f"c{c}", rng.choice(labels), [(f"c{c}u{u}", rng.choice((0, -1, ts(2026, rng.randint(7, 11), 2))),
                                                    "x" * rng.randint(1, 9000), False)
                                                   for u in range(rng.randint(0, 6))])
                     for c in range(rng.randint(1, 4))]
            include, exclude = rng.choice(((), ("team",))), rng.choice(((), ("bot",), ("OPS",)))
            files, held, filtered, undated = W.plan(kind, items, tz, include, rng.choice(("", "2026-09")), "2026-10",
                                                    exclude)
            placed = [u[0] for entries in files.values() for _, _, us in entries for u in us]
            kept = [u for _, label, us in items for u in us if (not include or "team" in label.casefold())
                    and not any(s.casefold() in label.casefold() for s in exclude)]
            self.assertEqual(len(placed), len(set(placed)))
            self.assertEqual(len(placed) + held + filtered + undated, sum(len(us) for _, _, us in items))
            if kind != "page":
                self.assertEqual((held, undated), (sum(u[1] >= ts(2026, 10, 1) for u in kept),
                                                   sum(u[1] <= 0 for u in kept)))
            else:
                self.assertEqual((held, undated), (0, 0))
                seen["page undated"] += any(u[1] <= 0 for u in kept)     # in a page file, never lost
            for what, n in (("held", held), ("undated", undated), ("filtered", filtered), ("files", len(files))):
                seen[what] += bool(n)

        h.forall(check, CASES)
        for what, n in seen.items():        # keep the generator honest
            self.assertGreater(n, 0, what)

    def test_a_path_leaving_the_source_folder_and_a_target_outside_the_data_parent_are_refused(self):
        root = self.project / "raw" / "sources" / "toy"
        with self.assertRaises(W.Refused):
            W.write(root, root / ".." / "escape.md", b"x")
        self.assertFalse((root.parent / "escape.md").exists())
        for project, parent in (("", self.project.parent), (str(self.project), self.project / "wiki"),
                                (str(self.project / "wiki"), self.project)):      # unset, outside the parent, not a project
            with self.subTest(project=project), self.assertRaises(W.Refused):
                W.target(project, parent)


class Command(Project):
    """manage.py collect on the toy app's declaration, the index replaced by stand-in hooks."""

    def setUp(self):
        super().setUp()
        (self.project / "data").mkdir()
        self.config = self.project / "config.json"
        self.config.write_text(json.dumps({"data_root": str(self.project / "data")}), encoding="utf-8")

    def collect(self, *argv, stale=False):
        search = importlib.import_module(T.TOY + ".search")
        export = W.export
        with registry.use([T.TOY]), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.dict(search.APP, hooks(CHAT)), \
                mock.patch.object(s, "open_search", return_value=(mock.Mock(), {}, {"stale": stale})), \
                mock.patch.object(s, "stale_note", return_value=None), \
                mock.patch.object(W, "export", lambda *a, **kw: export(*a, now=NOW, **kw)), \
                mock.patch.object(command, "is_system", return_value=False):
            rc = command.main(["toy", "--config", str(self.config), *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_refusals_exit_2_and_write_nothing(self):
        project, parent = str(self.project), str(self.project.parent)
        for argv, why in (((), "toy_wiki_project is not set"), (("--project", parent), "no schema.md"),
                          (("--project", project, "--since", "2026"), "wiki settings"),
                          (("--project", project, "--prune"), None)):
            with self.subTest(argv=argv):
                rc, out, err = self.collect(*argv, stale=why is None)
                self.assertEqual((rc, out), (2, ""))
                self.assertTrue(err.startswith("collect: ") and (why is None or why in err), err)
        self.assertFalse((self.project / "raw").exists())

