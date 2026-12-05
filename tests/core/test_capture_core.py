# -*- coding: utf-8 -*-
"""The capture core (rawlayer/core) on the toy app: a scenario whose every step gives the exit code and the snapshot the
old engine and the core both gave when they ran it side by side (eab5636), and reaches every outcome it is meant to;
then the segment writer, the shrink guard, the disk floor, recovery and the policy contract."""
import contextlib
import gzip
import hashlib
import io
import json
import os
import random
import re
import sqlite3
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from rawlayer import registry
from rawlayer.capture import canon
from rawlayer.core import capture as core, ledger
from tests.core import toyfix as t
from tests.core.toyapp import origins as toy


def item(i, v):
    return t.item(i, v)


def first(i, v):
    """A toy_m line of a refresh copy: its version keeps the container it was first seen in."""
    return {**t.item(i, v), "first": 1}


def _stamps(root):
    n = [0]

    def moving(r):
        n[0] += 1
        (Path(r) / "STAMP").write_text(str(n[0]), encoding="utf-8")
    return moving


def deny(fx, *keys):
    raw = fx.data_root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "denylist.json").write_text(json.dumps({"keys": [{"origin": o, "key": k} for o, k in keys]}),
                                       encoding="utf-8")


B = [item(i, f"b{i}") for i in range(1, 21)]
STEPS = (
    ("standard", lambda fx: fx.standard()),
    ("no change", lambda fx: None),
    ("a edits and adds", lambda fx: (fx.a_put("c1", [item(1, "changed"), item(2, "가나다라 테스트")]),
                                     fx.a_put("c2", [item(3, "API 키 발급"), item(4, "new")]))),
    ("a key twice in a container", lambda fx: fx.a_put("c3", [item(5, "x"), item(5, "y")])),
    # recorded under c2 this run, then seen again under c3: c3 fails (dup_key)
    ("a key under two containers", lambda fx: (fx.a_put("c2", [item(3, "API 키 발급"), item(4, "new2")]),
                                               fx.a_put("c3", [item(4, "other")]))),
    ("a back", lambda fx: (fx.remove(fx.a, "c3"), fx.a_put("c2", [item(3, "API 키 발급"), item(4, "new")]))),
    ("a vanished", lambda fx: fx.a_put("c2", [item(3, "API 키 발급")])),
    ("a restored", lambda fx: fx.a_put("c2", [item(3, "API 키 발급"), item(4, "new")])),
    ("b pending", lambda fx: fx.b_put("r1", B[:19])),
    ("b absent", lambda fx: None),
    ("b back", lambda fx: fx.b_put("r1", B[:19] + [item(20, "b20 again")])),
    ("b pending again", lambda fx: fx.b_put("r1", B[:18] + [item(20, "b20 again")])),
    # the guard trips (5 new missing keys > 3) while a pending key comes back and a new key arrives
    ("b guard", lambda fx: (fx.b_put("r1", B[5:]), fx.b_put("r2", [item(i, f"b{i}") for i in range(21, 32)]))),
    ("b whole", lambda fx: fx.b_put("r1", B[:19] + [item(20, "b20 again")])),
    ("b unreadable", lambda fx: (fx.b_put("r3", [{"fail": "io"}]),
                                 fx.b_put("r4", [item(40, "x"), {"fail": "unreadable", "note": "bad_line"}]))),
    ("b key twice", lambda fx: (fx.remove(fx.b, "r3"), fx.b_put("r4", [item(40, "x"), item(40, "y")]))),
    ("b unprintable", lambda fx: (fx.remove(fx.b, "r4"), fx.b_put("r5", [item("Q", "x")]))),
    ("b unprintable gone", lambda fx: fx.b_put("r5", [item(41, "x")])),
    ("b unprintable back", lambda fx: fx.b_put("r5", [item("Q", "x"), item(41, "x")])),
    ("m versions", lambda fx: (fx.m_put("c1", [item(1, "v1"), item(2, "답글 하나"), item(1, "v2")]),
                               fx.m_put("c2", [item(3, "잡담 메시지"), item(1, "v3")]))),
    ("m same again", lambda fx: None),
    ("m back to an old version", lambda fx: fx.m_put("c2", [item(3, "잡담 메시지"), item(1, "v1")])),
    ("m missing container", lambda fx: fx.m_list(["c1", "c2", "c9"])),
    ("m container gone", lambda fx: fx.m_list(["c1"])),
    ("m vanished", lambda fx: fx.m_put("c1", [item(2, "답글 하나")])),
    ("m unreadable", lambda fx: (fx.m / "list.json").write_text("{", encoding="utf-8")),
    ("m unstable", lambda fx: fx.m_list(["c1", "c2"])),
    ("m stable", lambda fx: fx.m_put("c1", [item(1, "v1"), item(2, "답글 하나")])),
    ("denylist", lambda fx: deny(fx, ("toy_a", "toy:toy_a:2"), ("toy_b", "toy:toy_b:2"), ("toy_m", "toy:toy_m:3"))),
    ("denied keys gone", lambda fx: (fx.a_put("c1", [item(1, "changed")]), fx.b_put("r1", B[:1] + B[2:19]),
                                     fx.m_put("c2", [item(1, "v1")]))),
    ("denylist lifted", lambda fx: ((fx.data_root / "raw" / "denylist.json").unlink(),
                                    fx.a_put("c1", [item(1, "changed"), item(2, "가나다라 테스트")]),
                                    fx.b_put("r1", B[:19] + [item(20, "b20 again")]),
                                    fx.m_put("c2", [item(3, "잡담 메시지"), item(1, "v1")]))),
    ("bad values", lambda fx: fx.a_put("c5", ['{"id": "7", "v": NaN}', '{"id": "", "v": 1}', "not json", "[1]",
                                              json.dumps(item(8, None)), json.dumps(item("8:x", 1))])),
    ("origins toy_a", lambda fx: fx.a_put("c5", [item(8, None), item(9, "only a")])),
    ("all again", lambda fx: None),
    # A -> B -> A over refresh copies: the head is the version seen last, under the copy it was first seen in
    ("m refresh copies", lambda fx: (fx.m_put("c4", [first(50, "a"), first(51, "x")]),
                                     fx.m_put("c5", [first(51, "y"), item(52, "p")]),
                                     fx.m_put("c6", [first(50, "a"), first(51, "x"), first(52, "p")]),
                                     fx.m_list(["c1", "c2", "c4", "c5", "c6"]))),
    ("m refresh copies again", lambda fx: None),
    ("m first copy gone", lambda fx: fx.m_list(["c1", "c2", "c5", "c6"])),
)
UNSTABLE, ORIGINS_STEP = "m unstable", "origins toy_a"
# each step's exit code and digest() as the old engine and the core both gave them, each on its own data root (eab5636)
AGREED = {
    "standard": (0, "2813b2c229a8dd3a"),
    "no change": (0, "ca0d4743b52158b4"),
    "a edits and adds": (0, "2f942069644ee051"),
    "a key twice in a container": (75, "ab8f7968bda3241e"),
    "a key under two containers": (75, "9f849cfeec0cc42e"),
    "a back": (0, "49ca1b47e25f827c"),
    "a vanished": (3, "0f6d933a1a7913ac"),
    "a restored": (0, "af91da2669dc19d8"),
    "b pending": (0, "bd167eb0530fc5a2"),
    "b absent": (0, "cc69ef5acfc9b23d"),
    "b back": (0, "c45bf1486300e5da"),
    "b pending again": (0, "fda802b4e38552ca"),
    "b guard": (3, "8c3a3c61baf23bea"),
    "b whole": (0, "54914654b68e56ab"),
    "b unreadable": (0, "fadf2a000f17c104"),
    "b key twice": (0, "3533dc69d61c6885"),
    "b unprintable": (0, "3d196698df73e36d"),
    "b unprintable gone": (3, "849727659b4c546e"),
    "b unprintable back": (0, "fc126fe29c38bd54"),
    "m versions": (0, "c1c5245e2d7d3833"),
    "m same again": (0, "d46a7ebdf058c15f"),
    "m back to an old version": (0, "0164c889da4723ec"),
    "m missing container": (0, "65c69e5ffd8af419"),
    "m container gone": (0, "d631714e7676c091"),
    "m vanished": (3, "01c45f4cfce7c1f6"),
    "m unreadable": (75, "8adf7434fd210a0a"),
    "m unstable": (75, "9a6b37c1c242f1de"),
    "m stable": (0, "2db7d3e172f1afe0"),
    "denylist": (0, "3932fd303ffdb832"),
    "denied keys gone": (0, "0b05a98d0d9ecc2e"),
    "denylist lifted": (0, "53d0f6a2f61cdeb3"),
    "bad values": (0, "14865335bc531215"),
    "origins toy_a": (0, "d37458af3d34b406"),
    "all again": (0, "af953fc7c9cf683e"),
    "m refresh copies": (0, "8911a10d88eb9cfc"),
    "m refresh copies again": (0, "9a9194753f355094"),
    "m first copy gone": (0, "0003063785b4ba41"),
}


def digest(fx):
    """16 hex digits of the sha256 of the newest manifest, its records and the folded state, without what differs
    between two runs of the same input: run ids, times, prev_sha256, impl, a segment path's year, source mtimes."""
    raw = fx.data_root / "raw"
    _s, _r, path = ledger.manifests(raw)[-1]
    man = json.loads(path.read_bytes())
    recs = [{k: v for k, v in r.items() if k not in ("run", "observed_at_s", "src_asof_s")}
            for r in ledger.records(raw, man)]
    man = {k: v for k, v in man.items() if k not in ("run", "started_at", "finished_at", "prev_sha256", "impl")}
    man["segments"] = [(re.sub(r"/[0-9]{4}/", "/YYYY/", s["path"]), s["origin"], s["records"]) for s in man["segments"]]
    with contextlib.closing(sqlite3.connect(raw / ".state" / "state.sqlite")) as con:
        st = {tb: sorted(con.execute(f"SELECT * FROM {tb}")) for tb in ("meta", "heads", "hist", "toy_last")}
    blob = json.dumps([man, recs, st], sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("ascii")).hexdigest()[:16]


class Scenario(unittest.TestCase):
    """The steps, run once on one data root for the tests below."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(registry.use([t.TOY]))
        cls.enterClassContext(mock.patch.object(core, "RETRY_SLEEP", 0))
        cls.fx = fx = t.ToyFixture()
        cls.addClassCleanup(t.force_rmtree, fx.base)
        cls.got = {}
        for name, change in STEPS:
            change(fx)
            with mock.patch.object(toy, "between", _stamps(fx.m) if name == UNSTABLE else None):
                rc = t.capture(fx, ["toy_a"] if name == ORIGINS_STEP else None)
            cls.got[name] = (rc, digest(fx), json.loads(ledger.manifests(fx.data_root / "raw")[-1][2].read_bytes()))

    def test_every_step_gives_what_both_engines_gave(self):
        self.assertEqual(list(AGREED), [name for name, _c in STEPS])
        for name, want in AGREED.items():
            with self.subTest(step=name):
                self.assertEqual(self.got[name][:2], want)
        self.assertEqual((t.replay_diff(self.fx), t.invariants(self.fx)[0]), (0, {}))

    def test_the_scenario_reaches_every_outcome(self):
        """The steps above are not vacuous: they reach every status, note and exit code they are meant to."""
        seen, codes = set(), set()
        for rc, _d, man in self.got.values():
            codes.add(rc)
            for o, d in man["origins"].items():
                seen |= {(o, d["status"])} | {(o, n) for n in d["notes"]} | {(o, f["status"]) for f in d["containers"].values()}
                seen |= {(o, "absent")} if d["counts"]["absent"] else set()
                seen |= {(o, "pending_add")} if d["pending"]["add"] else set()
                seen |= {(o, "pending_drop")} if d["pending"]["drop"] else set()
                seen |= {(o, "put_while_suspect")} if d["status"] == "suspect" and d["counts"]["put"] else set()
        self.assertEqual(codes, {0, 3, 75})
        want = {("toy_a", w) for w in ("suspect", "vanished", "dup_key", "error", "denied", "value_bad", "pk_bad",
                                       "bad_line")} \
            | {("toy_b", w) for w in ("suspect", "shrink_guard", "key_unprintable", "unreadable", "read_error",
                                      "dup_key", "absent", "pending_add", "pending_drop", "put_while_suspect",
                                      "clean", "denied")} \
            | {("toy_m", w) for w in ("suspect", "vanished", "room_gone", "missing", "error", "read_error",
                                      "unstable", "denied")}
        self.assertEqual(want - seen, set())


# the parts both engines' writers wrote for the lines of test_the_segment_writer (eab5636): path, origin, records and
# 16 hex digits of the sha256 of the part's lines
PARTS = [("ledger/toy_a/2026/seg-00000003-toy_a-000.jsonl.gz", "toy_a", 103, "cb1953326174cd29"),
         ("ledger/toy_a/2026/seg-00000003-toy_a-001.jsonl.gz", "toy_a", 101, "71a252cdfb6146aa"),
         ("ledger/toy_a/2026/seg-00000003-toy_a-002.jsonl.gz", "toy_a", 104, "1637467017908e1f"),
         ("ledger/toy_a/2026/seg-00000003-toy_a-003.jsonl.gz", "toy_a", 80, "78ba428b3c101650")]


class CoreAlone(t.ToyCase):
    def test_the_segment_writer(self):
        """Spilled runs merged in (key, rev) order and cut into parts past PART_LIMIT: the parts PARTS names, each a
        gzip member with no file name and mtime 0, of the size and sha256 write_segments returns."""
        rnd = random.Random(7)
        lines = []
        for k in range(400):
            key = f"toy:toy_a:{rnd.randrange(10 ** 6)}"
            for rev in range(1, rnd.randrange(1, 4)):
                lines.append((key, rev, canon.canon({"key": key, "rev": rev, "v": "x" * rnd.randrange(300)})))
        base = Path(tempfile.mkdtemp(dir=t.TEST_PARENT))
        self.addCleanup(t.force_rmtree, base)
        raw, work = base / "raw", base / "work"
        work.mkdir(parents=True)
        with mock.patch.object(ledger, "PART_LIMIT", 20_000), mock.patch.object(ledger, "SPILL_LIMIT", 30_000):
            sp = ledger.spill(work, "toy_a")
            for j in range(0, len(lines), 50):
                ledger.spill_add(sp, lines[j:j + 50])
            self.assertGreater(len(sp["files"]), 1)          # the merge of spilled runs is exercised
            infos = ledger.write_segments(raw, sp, 3, 2026, lambda rel: None)
        got = []
        for i in infos:
            data = Path(raw, *(i["path"] + ".part").split("/")).read_bytes()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest(), data[:10].hex()),
                             (i["bytes"], i["sha256"], "1f8b08000000000000ff"))
            got.append((i["path"], i["origin"], i["records"], hashlib.sha256(gzip.decompress(data)).hexdigest()[:16]))
        self.assertEqual(got, PARTS)

    def test_the_shrink_guard_commits_puts_and_drops(self):
        """A tripped guard turns no key pending or absent, but the run's puts and drops commit."""
        self.assertEqual(t.capture(self.fx), 0)
        self.fx.b_put("r1", B[:19])
        self.assertEqual(t.capture(self.fx), 0)
        self.assertEqual(self.origin_doc("toy_b")["pending"]["add"], ["toy:toy_b:20"])
        self.fx.b_put("r1", B[4:])                                  # 4 new missing (> 3), 20 seen again
        self.fx.b_put("r2", [item(i, f"b{i}") for i in range(21, 32)])     # 31 is new
        self.assertEqual(t.capture(self.fx), 3)
        d = self.origin_doc("toy_b")
        self.assertEqual((d["status"], d["notes"], d["counts"], d["pending"]),
                         ("suspect", {"shrink_guard": 1}, {"put": 1, "absent": 0},
                          {"add": [], "drop": ["toy:toy_b:20"]}))
        self.assertEqual([(r["key"], r["op"]) for r in t.records(self.fx) if r["seq"] == 3],
                         [("toy:toy_b:31", "put")])

    def test_the_guard_boundary(self):
        self.assertEqual(t.capture(self.fx), 0)
        self.fx.b_put("r1", B[3:])                                  # 3 new missing: max_new_abs, not more
        self.assertEqual((t.capture(self.fx), self.origin_doc("toy_b")["pending"]["add"]),
                         (0, ["toy:toy_b:1", "toy:toy_b:2", "toy:toy_b:3"]))
        self.fx.b_put("r1", B[7:])                                  # 3 absent + 4 new missing
        self.assertEqual((t.capture(self.fx), self.origin_doc("toy_b")["notes"]), (3, {"shrink_guard": 1}))

    def test_disk_floor_skips_the_run(self):
        out = io.StringIO()
        free = namedtuple("usage", "total used free")(0, 0, core.HARD_FLOOR)
        with mock.patch.object(core.shutil, "disk_usage", return_value=free), contextlib.redirect_stdout(out), \
                t.preserved_env(), t.no_git():
            self.assertEqual(core.capture(self.fx.cfg(), list(t.ORIGINS), skip_precheck=True), 75)
        self.assertEqual((out.getvalue(), ledger.manifests(self.fx.data_root / "raw")),
                         ("capture skipped disk_floor=yes\n", []))

    def test_recovery_reads_every_spelling_and_keeps_other_parts(self):
        self.assertEqual(t.capture(self.fx), 0)
        raw = self.fx.data_root / "raw"
        seg = raw / "ledger" / "toy_a" / "2026"
        seg.mkdir(parents=True, exist_ok=True)
        names = [seg / f"seg-00000002-toy_a-00{i}.jsonl.gz.part" for i in range(3)] + [seg / "stray.part"]
        for p in names:
            p.write_bytes(b"x")
        man_part = raw / "manifests" / "00000002-1700000000000-abcd.json.part"
        man_part.write_bytes(b"{")
        spellings = ["ledger/toy_a/2026/" + names[0].name, "raw\\ledger\\toy_a\\2026\\" + names[1].name,
                     os.fspath(names[2])]
        (raw / ".state" / "inflight.json").write_text(json.dumps(
            {"run": "1700000000000-abcd", "seq": 2, "parts": spellings,
             "manifest_part": "manifests/" + man_part.name}), encoding="utf-8")
        self.assertEqual(ledger.recover(raw), "discarded")
        self.assertEqual([p.exists() for p in names + [man_part]], [False, False, False, True, False])
        (raw / ".state" / "inflight.json").write_text(json.dumps(
            {"run": "x", "seq": 2, "parts": ["../outside.part"], "manifest_part": "manifests/m.json.part"}),
            encoding="utf-8")
        with self.assertRaises(ledger.Corrupt):
            ledger.recover(raw)

    def test_the_contract(self):
        pol = toy.ORIGINS["toy_m"]
        self.assertIsNone(core.contract(pol))
        for bad, why in ((pol._replace(guard=core.Guard()), "a guard with versions"),
                         (pol._replace(day_kinds=("other",)), "day_kinds outside kinds"),
                         (pol._replace(kinds=()), "a Policy with read and kinds"),
                         (pol._replace(tables=(("t", "ddl"),)), "fail or tables")):
            with self.subTest(why=why):
                self.assertEqual(core.contract(bad), why)
                with mock.patch.dict(toy.ORIGINS, {"toy_m": bad}), self.assertRaisesRegex(registry.RegistryError, why):
                    registry.load([t.TOY])


if __name__ == "__main__":
    unittest.main()
