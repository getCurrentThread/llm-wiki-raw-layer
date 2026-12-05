# -*- coding: utf-8 -*-
"""The capture core (rawlayer/core) against the old engine (rawlayer/capture) on the toy sources.

One scenario runs through toyapp (old engine) and toycore (the core, same sources and rules) on separate data roots,
and through two more roots that switch engines halfway (each continues the other's ledger): after every step the
exit codes, the new manifest (but run ids, times and segment hashes), its records (but run ids, times and source
mtimes) and the folded state are the same, and each ledger passes both engines' replay and the ledger checks. Then
the core alone: the segment writers' bytes, recovery, the disk floor, the guard's boundary and the policy contract."""
import contextlib
import io
import json
import os
import random
import sqlite3
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from rawlayer import registry
from rawlayer.capture import canon, ledger as old_ledger, run
from rawlayer.capture.ledger import Ledger, OriginSpill
from rawlayer.core import capture as core, ledger
from tests.core import toyfix as t
from tests.core.toyapp import origins as toy_old
from tests.core.toycore import origins as toy_new

OLD, NEW = t.TOY, "tests.core.toycore"
DROP_MAN = ("run", "started_at", "finished_at", "prev_sha256")
DROP_REC = ("run", "observed_at_s", "src_asof_s")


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
UNSTABLE, ORIGINS_STEP, SWITCH = "m unstable", "origins toy_a", 14


def engine_of(lane, i):
    """The app each lane captures with at step i: old, new, old then new, new then old."""
    return {"old": OLD, "new": NEW, "old>new": OLD if i < SWITCH else NEW, "new>old": NEW if i < SWITCH else OLD}[lane]


def snapshot(fx):
    """(newest manifest, its records, folded state), without what differs between two runs of the same input."""
    raw = fx.data_root / "raw"
    _s, _r, path = ledger.manifests(raw)[-1]
    man = json.loads(path.read_bytes())
    recs = [{k: v for k, v in r.items() if k not in DROP_REC} for r in ledger.records(raw, man)]
    man = {k: v for k, v in man.items() if k not in DROP_MAN}
    man["segments"] = [(s["path"], s["origin"], s["records"]) for s in man["segments"]]
    con = sqlite3.connect(raw / ".state" / "state.sqlite")
    try:
        st = {tb: sorted(con.execute(f"SELECT * FROM {tb}")) for tb in ("meta", "heads", "hist", "toy_last")}
    finally:
        con.close()
    return man, recs, st


class Differential(unittest.TestCase):
    def setUp(self):
        self.lanes = {}
        for lane in ("old", "new", "old>new", "new>old"):
            fx = t.ToyFixture()
            self.addCleanup(t.force_rmtree, fx.base)
            self.lanes[lane] = fx
        for patch in (mock.patch.object(core, "RETRY_SLEEP", 0), mock.patch.object(toy_old.ToyM, "retry_sleep", 0)):
            patch.start()
            self.addCleanup(patch.stop)

    def capture(self, app, fx, origins=None):
        with registry.use([app]):
            return t.capture(fx, origins)

    def test_same_ledger_from_both_engines(self):
        for i, (name, change) in enumerate(STEPS):
            got = {}
            for lane, fx in self.lanes.items():
                change(fx)
                hooks = [mock.patch.object(m, "between", _stamps(fx.m)) for m in (toy_old, toy_new)] \
                    if name == UNSTABLE else []
                with contextlib.ExitStack() as stack:
                    for hk in hooks:
                        stack.enter_context(hk)
                    rc = self.capture(engine_of(lane, i), fx, ["toy_a"] if name == ORIGINS_STEP else None)
                got[lane] = (rc, snapshot(fx))
            with self.subTest(step=name):
                for lane in ("new", "old>new", "new>old"):
                    self.assertEqual(got[lane][0], got["old"][0], lane)
                    for part, a, b in zip(("manifest", "records", "state"), got[lane][1], got["old"][1]):
                        self.assertEqual(a, b, f"{lane} {part}")
        for lane, fx in self.lanes.items():
            for app in (OLD, NEW):
                with self.subTest(lane=lane, app=app), registry.use([app]):
                    self.assertEqual(t.replay_diff(fx), 0)
                    self.assertEqual(t.invariants(fx)[0], {})

    def test_the_scenario_reaches_every_outcome(self):
        """The steps above are not vacuous: they reach every status, note and exit code they are meant to."""
        fx, seen, codes = self.lanes["new"], set(), set()
        for i, (name, change) in enumerate(STEPS):
            change(fx)
            with mock.patch.object(toy_new, "between", _stamps(fx.m) if name == UNSTABLE else None):
                codes.add(self.capture(NEW, fx, ["toy_a"] if name == ORIGINS_STEP else None))
            for o, d in json.loads(ledger.manifests(fx.data_root / "raw")[-1][2].read_bytes())["origins"].items():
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


class CoreAlone(t.ToyCase):
    APPS = (NEW,)

    def test_segment_writers_write_the_same_bytes(self):
        rnd = random.Random(7)
        lines = []
        for k in range(400):
            key = f"toy:toy_a:{rnd.randrange(10 ** 6)}"
            for rev in range(1, rnd.randrange(1, 4)):
                lines.append((key, rev, canon.canon({"key": key, "rev": rev, "v": "x" * rnd.randrange(300)})))
        base = Path(tempfile.mkdtemp(dir=t.TEST_PARENT))
        self.addCleanup(t.force_rmtree, base)
        with mock.patch.object(old_ledger, "PART_LIMIT", 20_000), mock.patch.object(ledger, "PART_LIMIT", 20_000), \
                mock.patch.object(ledger, "SPILL_LIMIT", 30_000):
            out = {}
            for side in ("old", "new"):
                raw, work = base / side / "raw", base / side / "work"
                work.mkdir(parents=True)
                if side == "old":
                    sp = OriginSpill(work, "toy_a")
                    for key, rev, line in lines:
                        sp.add(key, rev, line)
                        if rev == 1:
                            sp.settle()
                    infos = old_ledger.write_segments(Ledger(raw), sp, 3, 2026)
                else:
                    sp = ledger.spill(work, "toy_a")
                    for j in range(0, len(lines), 50):
                        ledger.spill_add(sp, lines[j:j + 50])
                    self.assertGreater(len(sp["files"]), 1)          # the merge of spilled runs is exercised
                    infos = ledger.write_segments(raw, sp, 3, 2026, lambda rel: None)
                out[side] = [({k: i[k] for k in ("path", "origin", "records", "bytes", "sha256")},
                              Path(raw, *(i["path"] + ".part").split("/")).read_bytes()) for i in infos]
        self.assertGreater(len(out["new"]), 2)
        self.assertEqual(out["new"], out["old"])

    def test_the_shrink_guard_commits_puts_and_drops(self):
        """The old engine's rule (rawlayer/capture/origins.py, PendingAbsentMixin.finish): a tripped guard adds no
        pending and no absent, but the run's puts and drops commit."""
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
        free = namedtuple("usage", "total used free")(0, 0, run.HARD_FLOOR)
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
        pol = toy_new.ORIGINS["toy_m"]
        self.assertIsNone(core.contract(pol))
        for bad, why in ((pol._replace(guard=core.Guard()), "a guard with versions"),
                         (pol._replace(day_kinds=("other",)), "day_kinds outside kinds"),
                         (pol._replace(kinds=()), "a Policy with read and kinds"),
                         (pol._replace(tables=(("t", "ddl"),)), "fail or tables")):
            with self.subTest(why=why):
                self.assertEqual(core.contract(bad), why)
                with mock.patch.dict(toy_new.ORIGINS, {"toy_m": bad}), self.assertRaisesRegex(registry.RegistryError, why):
                    registry.load([NEW])


if __name__ == "__main__":
    unittest.main()
