# -*- coding: utf-8 -*-
"""The commit (SPEC 9.1) on the toy app: a crash at every file-system boundary and a process kill at every step,
recovery of what inflight.json names, ledger defects and what the hash chain cannot see, the manifest rules, the run
lock, a damaged state.sqlite, a SYSTEM run's environment."""
import contextlib
import gzip
import itertools
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import unittest
import warnings
from pathlib import Path
from unittest import mock
from urllib.request import pathname2url

from rawlayer.capture import fsio
from rawlayer.capture.config import Config
from rawlayer.core import ledger as ledger_mod
from tests.core import appfix as h
from tests.core import ledgercheck
from tests.core import toyfix as T
from tests.core.toyfix import capture, cli_main, crash_at, export, invariants, item, manifests, replay_diff


def more(fx):  # a new container, so the next capture has segments to write
    fx.a_put("c5", [item(50, "more"), item(51, "more too")])


def rewrite(path, data):
    Path(path).chmod(stat.S_IWRITE | stat.S_IREAD)
    Path(path).write_bytes(data)
    Path(path).chmod(0o400)


def edit_json(path, change):
    m = json.loads(Path(path).read_bytes())
    change(m)
    rewrite(path, json.dumps(m, sort_keys=True, indent=1).encode("ascii"))


class Fresh(T.ToyCase):
    def fresh(self):
        self.fx = T.ToyFixture().standard()
        self.addCleanup(T.force_rmtree, self.fx.base)
        return self.fx


class TestCrash(Fresh):
    """os._exit between commit steps: the next run recovers to the ledger of an uninterrupted run."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        fx = T.ToyFixture().standard()
        assert capture(fx) == 0
        cls.ref = export(fx)
        T.force_rmtree(fx.base)

    def test_each_step(self):
        children = []           # the killed children run at once: one interpreter start each, not one after another
        for step in ("inflight", "segment", "manifest_part", "commit", "renamed", "finalize_one", "finalize_one#2", "state"):
            fx, (name, _, nth) = self.fresh(), step.partition("#")
            children.append((step, fx, T.child_capture(fx, wait=False, before=(
                f"seen = []\ndef hook(step):\n    if step == {name!r} and len(seen.append(1) or seen) == "
                f"{int(nth or 1)}:\n        os._exit(9)\nledger.CRASH = hook\n"))))
        for step, fx, child in children:
            with self.subTest(step=step):
                self.assertEqual(child.wait(timeout=300), 9)
                self.assertEqual(capture(fx), 0)
                self.assertEqual(export(fx), self.ref)
                self.assertEqual((ledgercheck.leftovers(T.raw(fx)), replay_diff(fx), invariants(fx)[0]), (0, 0, {}))
                self.assertEqual(len(manifests(fx)), 1 if step in ("inflight", "segment", "manifest_part") else 2)

    def test_recovery_touches_only_what_inflight_names(self):
        self.assertEqual([capture(self.fx), more(self.fx)], [0, None])
        raw = T.raw(self.fx)
        stray = raw / "ledger" / "toy_b" / "2026" / "seg-00000002-toy_b-009.jsonl.gz.part"
        stray.parent.mkdir(parents=True, exist_ok=True)
        stray.write_bytes(b"damage evidence")
        crash_at(self.fx, "manifest_part")
        inf = json.loads((raw / ".state" / "inflight.json").read_bytes())
        self.assertEqual(set(inf), {"run", "seq", "parts", "manifest_part"})    # SPEC 9.1 step 5
        self.assertEqual(capture(self.fx), 0)
        self.assertEqual((ledgercheck.part_files(raw), invariants(self.fx)[0]), ([stray], {"leftover": 1}))   # the stray stays
        self.assertFalse(any(raw.joinpath(*rel.split("/")).exists() for rel in inf["parts"]))

    def test_inflight_path_spellings(self):
        """Absolute and data_root-relative paths recover like the raw-relative ones: the finish and discard branches."""
        for spelling, step, n_manifests in (("absolute", "commit", 3), ("raw_prefixed", "manifest_part", 2)):
            with self.subTest(spelling=spelling):
                fx = self.fresh()
                self.assertEqual(capture(fx), 0)
                more(fx)
                crash_at(fx, step)
                raw = T.raw(fx)
                inflight = raw / ".state" / "inflight.json"
                inf = json.loads(inflight.read_bytes())
                fix = (lambda p: str(raw.joinpath(*p.split("/")))) if spelling == "absolute" else \
                    (lambda p: str(Path("raw", *p.split("/"))))
                inf["parts"], inf["manifest_part"] = [fix(p) for p in inf["parts"]], fix(inf["manifest_part"])
                T.write_json(inflight, inf)
                self.assertEqual(capture(fx), 0)
                self.assertEqual((ledgercheck.leftovers(raw), replay_diff(fx), len(manifests(fx))), (0, 0, n_manifests))

    def test_inflight_outside_ledger_refused(self):
        """A named file outside ledger/ or manifests/ is a ledger defect: exit 1, nothing deleted, inflight stays."""
        self.assertEqual(capture(self.fx), 0)
        victim = self.fx.base / "victim.part"
        victim.write_bytes(b"x")
        T.write_json(T.raw(self.fx) / ".state" / "inflight.json",
                     {"run": "1700000000000-abcd", "seq": 2, "parts": ["../../victim.part"],
                      "manifest_part": "manifests/00000002-1700000000000-abcd.json.part"})
        self.assertEqual((cli_main(self.fx, "capture", "toy_a"), victim.exists(), invariants(self.fx)[0]), (1, True, {"leftover": 1}))

    def test_killed_during_recovery(self):
        """Killed inside recovery (parts finalised, inflight.json not yet removed): recovery is re-entrant, and a torn
        inflight.json.tmp that an earlier kill left is removed."""
        raw = T.raw(self.fx)
        inflight = raw / ".state" / "inflight.json"
        inflight.parent.mkdir(parents=True)
        tmp = T.suffixed(inflight, ".tmp")
        tmp.write_bytes(b'{"run": "17')
        self.assertEqual(T.child_capture(self.fx, "ledger.CRASH = lambda s: os._exit(9) if s == 'commit' else None\n"),
                         9)
        self.assertEqual(T.child_capture(self.fx, (
            "real = fsio.remove_file\n"
            f"fsio.remove_file = lambda p: os._exit(9) if os.path.normcase(p) == {os.path.normcase(inflight)!r} "
            "else real(p)\n")), 9)
        self.assertTrue(inflight.exists())
        self.assertEqual(capture(self.fx), 0)
        self.assertEqual((ledgercheck.leftovers(raw), invariants(self.fx)[0], tmp.exists(), export(self.fx)),
                         (0, {}, False, self.ref))


class TestDefects(Fresh):
    def test_a_damaged_state_is_set_aside_and_rebuilt(self):
        """The header gone, or a page past it: capture and replay --check set it aside and rebuild it from the ledger."""
        junk, page3 = b"not a database!!" * 8, bytes([0xA5]) * 4096          # page 3: the heads table's root
        for offset, data, command in ((0, junk, "capture"), (2 * 4096, page3, "capture"), (0, junk, "replay")):
            with self.subTest(offset=offset, command=command):
                fx = self.fresh()
                self.assertEqual(capture(fx), 0)
                ref = export(fx)
                p = T.raw(fx) / ".state" / "state.sqlite"
                with p.open("r+b") as fh:
                    fh.seek(offset)
                    fh.write(data)
                self.assertEqual(capture(fx) if command == "capture" else cli_main(fx, "replay", check=True), 0)
                self.assertEqual((len(list(p.parent.glob(p.name + ".bad-*"))), export(fx), replay_diff(fx), len(manifests(fx))),
                                 (1, ref, 0, 2 if command == "capture" else 1))

    def test_a_record_sqlite_cannot_store_is_a_ledger_defect(self):
        """op null is Corrupt, not state damage: nothing is set aside and capture keeps stopping."""
        self.assertEqual([capture(self.fx), more(self.fx), capture(self.fx)], [0, None, 0])
        raw = T.raw(self.fx)
        seg = raw.joinpath(*manifests(self.fx)[1]["segments"][0]["path"].split("/"))
        lines = gzip.decompress(seg.read_bytes()).splitlines()
        lines[0] = json.dumps({**json.loads(lines[0]), "op": None}, sort_keys=True).encode("ascii")
        rewrite(seg, gzip.compress(b"\n".join(lines) + b"\n", mtime=0))
        p = raw / ".state" / "state.sqlite"
        p.unlink()
        with self.assertRaises(ledger_mod.Corrupt):
            capture(self.fx)
        self.assertEqual((list(p.parent.glob(p.name + ".bad-*")), invariants(self.fx)[0].get("op_bad"),
                          cli_main(self.fx, "capture", "toy_a"), len(manifests(self.fx))), ([], 1, 1, 2))

    def test_a_system_runs_profile_folders_stay_untouched(self):
        """TEMP and the app-data variables point into raw/.work, not into the service account's profile."""
        fake = self.fx.base / "systemprofile"
        (fake / "AppData" / "Local").mkdir(parents=True)
        with T.preserved_env():
            os.environ.update({"LOCALAPPDATA": str(fake / "AppData" / "Local"), "USERPROFILE": str(fake),
                               "APPDATA": str(fake / "AppData" / "Roaming"), "TEMP": str(fake / "Temp"),
                               "TMP": str(fake / "Temp")})
            self.assertEqual(capture(self.fx), 0)
        self.assertEqual([f for _dp, _d, fs in os.walk(fake) for f in fs], [])      # os.walk: Path.walk skips junctions
        self.assertEqual(T.names(fake / "AppData"), ["Local"])

    def test_lock_busy_exit_75(self):
        raw = T.raw(self.fx)
        (raw / ".state").mkdir(parents=True)
        code = ("import sys; from rawlayer.core import capture; "
                f"fd = capture.lock({str(raw)!r}); print('locked', flush=True); sys.stdin.read()")
        with subprocess.Popen([sys.executable, "-s", "-B", "-c", code], cwd=T.REPO, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as holder:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.assertEqual((capture(self.fx), manifests(self.fx)), (75, []))
            holder.stdin.close()
        self.assertEqual(capture(self.fx), 0)


# ---------------------------------------------------------------- a crash at every file-system boundary: a property

class Crash(BaseException):
    """Raised at a file-system boundary: a BaseException, so no handler of the core takes it for an error it knows."""


BOUNDARIES = ((fsio, "fsync_write"), (fsio, "atomic_write"), (fsio, "replace_retry"), (fsio, "make_readonly"),
              (fsio, "remove_file"), (os, "fsync"), (ledger_mod, "fold"), (ledger_mod, "write_facts"))


def bounded_capture(fx, at=0):
    """A capture with its file-system boundaries counted and Crash raised at boundary number `at` (1-based; 0: none)
    -> (exit code or "crash", the boundaries passed). os.fsync is counted, not run: an in-process crash checks the
    order of the steps, the child-process kills check real process death."""
    seen = []

    def hooked(mod, name):
        real = getattr(mod, name)

        def f(*a, **k):
            seen.append(name)
            if len(seen) == at:
                raise Crash(name)
            return None if mod is os else real(*a, **k)
        return mock.patch.object(mod, name, f)
    with contextlib.ExitStack() as stack:
        for mod, name in BOUNDARIES:
            stack.enter_context(hooked(mod, name))
        stack.enter_context(warnings.catch_warnings())
        warnings.simplefilter("ignore", ResourceWarning)    # a crashed write leaves its .part handle to the collector
        try:
            return capture(fx), seen
        except Crash:
            return "crash", seen


def crash_round(fx, r):
    """The inputs of the scenario's round r: genesis; then (after a run that makes b5, b6 pending) puts, changes, an
    absent and a pending drop in one run."""
    if r == 0:
        fx.standard()
        return
    fx.a_put("c1", [item(1, "a1"), item(2, "a2 changed")])
    fx.a_put("c2", [item(3, "API 키 발급"), item(9, "new")])
    fx.b_put("r1", [item(i, f"b{i}") for i in range(1, 21) if i != 5])
    fx.b_put("r2", [item(i, f"b{i}" if i != 22 else "changed") for i in range(21, 31)])
    fx.m_put("c1", [item(1, "m1 changed"), item(2, "답글 하나")])


class CrashModel(T.ToyCase):
    """The crash scenario, run by crash_shard in child processes (no test method: nothing runs it in this process)."""
    STANDARD = False

    @classmethod
    def setUpClass(cls):
        """Per round: the data root before it, its boundary count, the manifests before it and the export after 1, 2
        and 3 runs of its input (a crash after the commit makes the recovering run one more run)."""
        super().setUpClass()
        cls.inputs, cls.snaps, cls.counts, cls.before, cls.refs = [], [], [], [], []
        fx = T.ToyFixture()
        for r in range(2):
            if r:
                fx.b_put("r1", [item(i, f"b{i}") for i in range(1, 21) if i not in (5, 6)])
                assert capture(fx) == 0
            cls.snaps.append(fx.base / f"snap{r}")
            shutil.copytree(fx.data_root, cls.snaps[-1])
            cls.before.append(len(manifests(fx)))
            crash_round(fx, r)
            rc, seen = bounded_capture(fx)
            assert rc == 0, rc
            cls.counts.append(len(seen))
            refs = [export(fx)]
            alt = fx.base / f"alt{r}"
            shutil.copytree(fx.data_root, alt)
            fx.write_config(data_root=alt)
            for _ in range(2):
                assert capture(fx) == 0
                refs.append(export(fx))
            fx.write_config()
            cls.refs.append(refs)
            cls.inputs.append(fx.base / f"in{r}")
            shutil.copytree(fx.toy, cls.inputs[-1])
        cls.fx = fx

    @classmethod
    def tearDownClass(cls):
        T.force_rmtree(cls.fx.base)
        super().tearDownClass()

    def crash_case(self, r, at, at2=0):
        """Round r crashed at boundary `at`, the recovering run at `at2` (0: not), then run to exit 0 -> crashed
        twice?"""
        fx = self.fx
        T.force_rmtree(fx.data_root)
        shutil.copytree(self.snaps[r], fx.data_root)
        fx.write_config(sources={"toy_dir": self.inputs[r]})
        self.assertEqual(bounded_capture(fx, at)[0], "crash")
        rc = bounded_capture(fx, at2)[0]
        twice = rc == "crash"
        self.assertEqual(capture(fx) if twice else rc, 0)
        self.assertEqual(export(fx), self.refs[r][len(manifests(fx)) - self.before[r] - 1])
        self.assertEqual((invariants(fx)[0], replay_diff(fx)), ({}, 0))
        return twice


SHARDS, DOUBLE_CASES = 8, 8


def crash_shard(shard):
    """A child process's share of the crash cases: every boundary of both rounds, then DOUBLE_CASES seeded pairs (a
    crash and a crash of the recovering run). Prints one JSON line: the failures, the cases, the double crashes."""
    CrashModel.setUpClass()
    try:
        cases = [(r, at, 0) for r, n in enumerate(CrashModel.counts) for at in range(1, n + 1)]
        for seed in range(DOUBLE_CASES):
            rng = random.Random(seed)
            r = rng.randrange(2)
            cases.append((r, rng.randint(1, CrashModel.counts[r]), rng.randint(1, CrashModel.counts[r] + 6)))
        out = {"bad": [], "cases": 0, "twice": 0}
        for case in cases[shard::SHARDS]:
            try:
                out["twice"] += CrashModel().crash_case(*case)
            except Exception as e:  # noqa: BLE001
                out["bad"].append(f"{case}: {type(e).__name__} {str(e)[:500]}")
            out["cases"] += 1
    finally:
        CrashModel.tearDownClass()
    print(json.dumps(out))


class TestCrashModel(unittest.TestCase):
    def test_a_crash_at_any_boundary_is_recovered(self):
        """for every file-system boundary of every run of a two-round scenario (fsync_write, atomic_write,
        replace_retry, make_readonly, remove_file, os.fsync, the fold, the facts write): a crash there is recovered by
        the next run: its ledger equals that of the same runs uninterrupted, record for record, it is sound, equal to
        its replay, and nothing is left over; and so for a second crash during the recovering run (a seeded sample)
        (invariant).
        The cases run in SHARDS child processes at once."""
        kids = [subprocess.Popen([sys.executable, "-s", "-B", "-c", T.CHILD_SETUP +
                                  f"from tests.core import test_commit\ntest_commit.crash_shard({i})\n"],
                                 cwd=T.REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                for i in range(SHARDS)]
        outs = [kid.communicate(timeout=300) for kid in kids]
        try:
            got = [json.loads(out) for out, _err in outs]
        except ValueError:
            self.fail("\n".join(out + err for out, err in outs))
        self.assertEqual([g["bad"] for g in got], [[]] * SHARDS)
        cases, twice = sum(g["cases"] for g in got), sum(g["twice"] for g in got)
        self.assertTrue(cases > 50 and twice > DOUBLE_CASES // 2, (cases, twice))


# ---------------------------------------------------------------- the hash chain and the manifest rules

WRONG_TYPE = (lambda m: m.update(seq=str(m["seq"])), lambda m: m.update(run=1), lambda m: m.update(input_set="T9"),
              lambda m: m.update(finished_at=None), lambda m: m.update(segments={}), lambda m: m.update(origins=[]),
              lambda m: m["origins"]["toy_a"].update(status=7),
              lambda m: m["origins"]["toy_b"].update(pending={"add": "k", "drop": []}),
              lambda m: m["origins"]["toy_m"].update(containers=[]), lambda m: m["segments"].append({"path": None}),
              lambda m: m["origins"].update(toy_q=m["origins"].pop("toy_m")))


class TestChain(T.ToyCase):
    """One three-capture ledger, copied per case."""
    STANDARD = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.src = T.ToyFixture().standard()
        assert [capture(cls.src), capture(cls.src), more(cls.src), capture(cls.src)] == [0, 0, None, 0]

    @classmethod
    def tearDownClass(cls):
        T.force_rmtree(cls.src.base)
        super().tearDownClass()

    def copy(self):
        fx = T.ToyFixture()
        self.addCleanup(T.force_rmtree, fx.base)
        shutil.copytree(self.src.data_root, fx.data_root, dirs_exist_ok=True)
        return fx

    def test_any_damage_stops_replay(self):
        """for every committed manifest and segment and a random single mutation (a flipped byte, truncation, the file
        deleted, a manifest that is not JSON, holds a wrong type, or is the same JSON in other bytes, a segment
        recompressed): replay and replay --check exit 1, with no traceback, and state.sqlite stays byte-identical; the
        untouched ledger gives 0. Not the newest run's manifest deleted or flipped (see the next test)
        (9611026, 7b44994)."""
        raw = T.raw(self.src)
        mans = [p for _s, _r, p in ledger_mod.manifests(raw)]
        segs = sorted((raw / "ledger").glob("*/*/*.jsonl.gz"), key=str)
        kinds = {p: ("truncate", "not_json", "wrong_type") if p == mans[-1] else
                 ("flip", "truncate", "delete", "not_json", "wrong_type", "reformat") for p in mans}
        kinds.update({p: ("flip", "truncate", "delete", "recompress") for p in segs})
        rng = random.Random(0)
        cases = [(p, rng.choice(k)) for p, k in kinds.items()]
        for kind in {k for ks in kinds.values() for k in ks} - {k for _p, k in cases}:
            cases.append((rng.choice([p for p, ks in kinds.items() if kind in ks]), kind))
        self.assertEqual(cli_main(self.copy(), "replay", check=True), 0)
        for path, kind in cases:
            with self.subTest(file=path.name, kind=kind):
                fx = self.copy()
                p = fx.data_root.joinpath(path.relative_to(self.src.data_root))
                data = p.read_bytes()
                if kind == "delete":
                    fsio.remove_file(p)
                else:
                    if kind == "flip":
                        i = rng.randrange(len(data))
                        data = data[:i] + bytes([data[i] ^ rng.randint(1, 255)]) + data[i + 1:]
                    elif kind == "truncate":
                        data = data[:rng.randrange(len(data))]
                    elif kind == "not_json":
                        data = rng.choice((b"", b"{", b"\xff\xfe{}", data[:-1] + b"]"))
                    elif kind == "recompress":
                        data = gzip.compress(gzip.decompress(data), compresslevel=1, mtime=0)
                    else:
                        m = json.loads(data)
                        if kind == "wrong_type":
                            rng.choice(WRONG_TYPE)(m)
                        data = json.dumps(m, indent=None if kind == "wrong_type" else 4).encode("ascii")
                    rewrite(p, data)
                state_p = T.raw(fx) / ".state" / "state.sqlite"
                before = state_p.read_bytes()
                self.assertEqual((cli_main(fx, "replay", check=True), cli_main(fx, "replay")), (1, 1))
                self.assertEqual(state_p.read_bytes(), before)

    def test_the_chain_cannot_see_its_newest_run_go(self):
        """The newest run removed whole (its manifest and segments) leaves a chain that seals: only state.sqlite, which
        is ahead, notices (capture and replay --check exit 1); once state.sqlite is gone too, nothing does. So is a
        newest manifest edited where the fold does not read: nothing anchors the head (invariant)."""
        fx = self.copy()
        raw = T.raw(fx)
        newest = ledger_mod.manifests(raw)[-1][2]
        for s in ledger_mod.read_manifest(newest)["segments"]:
            fsio.remove_file(raw.joinpath(*s["path"].split("/")))
        fsio.remove_file(newest)
        self.assertEqual(ledger_mod.seal(raw), {})
        with self.assertRaisesRegex(RuntimeError, "state behind ledger"):       # capture.main: exit 1
            capture(fx)
        self.assertEqual(cli_main(fx, "replay", check=True), 1)
        (raw / ".state" / "state.sqlite").unlink()
        self.assertEqual((cli_main(fx, "replay", check=True), invariants(fx)[0]), (0, {}))
        edit_json(ledger_mod.manifests(raw)[-1][2], lambda m: m.update(started_at="2001-01-01T00:00:00Z"))
        self.assertEqual((ledger_mod.seal(raw), cli_main(fx, "replay", check=True)), ({}, 0))

    def test_input_sets(self):
        """for every input_set value: a manifest verifies iff it records live, T1 or T2 (the frozen input sets'
        manifests), and a config that still has inputs_root loads (25448e9)."""
        good = dict(MAN, origins={})
        for v in ("live", "T1", "T2", "T3", "", "LIVE", "t1", None, 1, ["live"]):
            self.assertEqual(ledger_mod.manifest_ok(dict(good, input_set=v)), v in ("live", "T1", "T2"), v)
        fx = self.copy()
        edit_json(ledger_mod.manifests(T.raw(fx))[-1][2], lambda m: m.update(input_set="T1"))
        self.assertEqual((json.loads(fx.config_path.read_bytes())["inputs_root"], cli_main(fx, "replay", check=True)),
                         (str(fx.frozen), 0))
        Config(fx.config_path)


MAN = {"v": 1, "seq": 1, "run": "1700000000000-abcd", "input_set": "live", "finished_at": "2026-01-01T00:00:00Z",
       "segments": [], "origins": {}}


class TestLedgerRules(T.ToyCase):
    STANDARD = False

    def test_retired_and_foreign_origins(self):
        """for all manifests of v 1 and 2 over two unknown origins, each absent, with a well-formed entry (with or
        without a segment, with or without containers: v 2 with one changed, or one held and unchanged), with a segment
        only, or with a malformed entry, next to a registered origin absent, whole or malformed (exhaustive):
        manifest_ok holds iff no entry is malformed and every unknown origin has no segment and no containers;
        foreign_origins is exactly the unknown origins with a segment, containers or a malformed entry (6b055d1)."""
        states = ("none", "entry", "entry+seg", "entry+containers", "entry+seg+containers", "entry+containers+held",
                  "seg", "malformed")
        names = ("toy_q", "toy_r", "toy_a")
        raw = self.fx.data_root / "raw"
        (raw / "manifests").mkdir(parents=True)
        path = raw / "manifests" / "00000001-1700000000000-abcd.json"
        for v, combo in itertools.product((1, 2), itertools.product(states, states,
                                                                     ("none", "entry+seg+containers", "malformed"))):
            m = json.loads(json.dumps(dict(MAN, v=v)))
            for name, st in zip(names, combo):
                if st.startswith("entry"):
                    m["origins"][name] = {"status": "ok", "counts": {}, "notes": {}, "pending": {"add": [], "drop": []}}
                    facts = {"0123456789ab": {"status": "ok"}} if "containers" in st else {}
                    m["origins"][name].update({"containers": facts} if v == 1 else {
                        "changed": {} if "held" in st else facts, "left": [], "held": len(facts)})
                elif st == "malformed":
                    m["origins"][name] = "ok"
                if "seg" in st:
                    m["segments"].append({"path": f"ledger/{name}/2026/seg-00000001-{name}-000.jsonl.gz",
                                          "origin": name, "sha256": "0" * 64, "records": 1, "bytes": 1})
            unknown = {n: st for n, st in zip(names, combo) if n != "toy_a"}
            ok = "malformed" not in combo and all(st in ("none", "entry") for st in unknown.values())
            path.write_text(json.dumps(m), encoding="ascii")
            self.assertEqual((ledger_mod.manifest_ok(m), ledger_mod.foreign_origins(raw)),
                             (ok, sorted(n for n, st in unknown.items() if st not in ("none", "entry"))), (v, combo))

    def test_manifest_versions(self):
        """manifest_ok holds for v 1 with containers and for v 2 with changed, left and held (no containers) only:
        another v (none, 0, 3, "2", 2.0, true), either entry under the other v, or a v 2 entry of another shape is
        refused, so a manifest of a later format stops the fold (exit 1) instead of being misread."""
        entry = {"status": "ok", "counts": {}, "notes": {}, "pending": {"add": [], "drop": []}}
        one, two = {"containers": {}}, {"changed": {}, "left": [], "held": 0}
        cases = [(1, one, True), (2, two, True), (1, two, False), (2, one, False), (2, {**two, **one}, False),
                 (2, {**two, "left": "x"}, False), (2, {**two, "left": [1]}, False), (2, {**two, "held": -1}, False),
                 (2, {**two, "held": True}, False), (2, {"changed": {}, "left": []}, False),
                 (2, {**two, "changed": {"0123456789ab": {"status": "nope"}}}, False)]
        cases += [(v, two, False) for v in (None, 0, 3, "2", 2.0, True)]
        for v, body, ok in cases:
            m = dict(MAN, v=v, origins={"toy_a": {**entry, **body}})
            self.assertEqual(ledger_mod.manifest_ok(m), ok, (v, body))
        self.assertFalse(ledger_mod.manifest_ok({k: x for k, x in MAN.items() if k != "v"}))

    def test_seq_gaps(self):
        """for all lists of up to 5 seq numbers from 1..6 as manifest names: manifests() lists them iff they are 1..n,
        else it raises Corrupt (exhaustive) (invariant)."""
        raw = self.fx.data_root / "raw"
        (raw / "manifests").mkdir(parents=True)
        for n in range(6):
            for seqs in itertools.product(range(1, 7), repeat=n):
                names = [f"{s:08d}-1700000000000-{i:04x}.json" for i, s in enumerate(seqs)]
                with mock.patch.object(os, "listdir", return_value=names):
                    try:
                        got = [s for s, _r, _p in ledger_mod.manifests(raw)]
                    except ledger_mod.Corrupt:
                        got = None
                self.assertEqual(got, list(range(1, n + 1)) if sorted(seqs) == list(range(1, n + 1)) else None, seqs)

    def test_ro_uri(self):
        """for all generated paths (drive, UNC and long-path forms, relative, spaces, Korean, astral, combining marks,
        '#', '?', '%', '&', ';', '..'): ro_uri is "file:" + urllib's pathname2url of the abspath and the mode
        (invariant: the URI text before pathlib replaced urllib.request)."""
        parts = ("a", "b c", "한글", "#", "?", "%", "&", ";=", "..", ".", chr(0x1f600), "e" + chr(0x301), "[1]", "~'")
        heads = ("C:\\", "d:/", r"\\server\share" + "\\", r"\\?\C:" + "\\", r"\\?\UNC\srv\sh" + "\\", "")
        if sys.version_info < (3, 14):      # pathname2url has every drive in capitals; as_uri() takes the "?" for a host
            heads = [head.upper() if head == "d:/" else head for head in heads if "?" not in head]
        scheme = "file:" if os.name == "nt" or sys.version_info >= (3, 14) else "file://"      # before the first /

        def check(rng):
            head = rng.choice(heads)
            p = head + rng.choice("\\/").join(rng.choice(parts) for _ in range(rng.randint(1, 4)))
            immutable = rng.random() < 0.5
            self.assertEqual(fsio.ro_uri(p, immutable), scheme + pathname2url(os.path.abspath(p)) +
                             ("?mode=ro&immutable=1" if immutable else "?mode=ro"), ascii(p))
        h.forall(check, 400)


# ---------------------------------------------------------------- v 2 manifests: the containers that changed

def stated(fx):
    """Per manifest, per origin, what it states as v 1 states it, without what differs between two runs of one input."""
    keep = ("status", "counts", "notes", "pending", "containers")
    return [{o: {k: d[k] for k in keep} for o, d in m["origins"].items()} for m in manifests(fx)]


class TestSlim(Fresh):
    """What a v 2 manifest states against the fold of the manifests before it, and where that fold lives."""

    def written(self, fx):
        """The newest manifest as written, and its bytes."""
        path = ledger_mod.manifests(T.raw(fx))[-1][2]
        return json.loads(path.read_bytes()), path.stat().st_size

    def sound(self, fx):
        """The facts table is the fold of the manifests at the newest seq, the ledger keeps every rule (the fold's
        included) and its replay gives state.sqlite back, facts table included."""
        self.assertEqual((h.facts(fx), invariants(fx)[0], replay_diff(fx)), ((h.fold(fx), len(manifests(fx))), {}, 0))

    def test_a_manifest_states_the_containers_that_changed(self):
        """the first run states every container; a run without a change states none, in under 2 KB; then one changed
        container, one that left, an origin that failed (all its containers leave) and its return (all of them come
        back), each against the fold; the facts table is that fold."""
        fx = self.fresh()
        shape, sizes = [], []
        for step in (lambda: None, lambda: None,
                     lambda: fx.a_put("c1", [item(1, "changed"), item(2, "가나다라 테스트")]),
                     lambda: fx.remove(fx.a, "c2"),
                     lambda: (fx.m / "list.json").write_text("{", encoding="utf-8"),
                     lambda: fx.m_list(["c1", "c2"])):
            step()
            self.assertIn(capture(fx), (0, 75))
            m, size = self.written(fx)
            self.assertEqual(m["v"], 2)
            sizes.append(size)
            shape.append({o: (len(d["changed"]), len(d["left"]), d["held"]) for o, d in m["origins"].items()})
            self.sound(fx)
        self.assertLess(sizes[1], 2048)
        self.assertEqual(shape, [{"toy_a": (2, 0, 2), "toy_b": (2, 0, 2), "toy_m": (2, 0, 2)},
                                 {"toy_a": (0, 0, 2), "toy_b": (0, 0, 2), "toy_m": (0, 0, 2)},
                                 {"toy_a": (1, 0, 2), "toy_b": (0, 0, 2), "toy_m": (0, 0, 2)},
                                 {"toy_a": (0, 1, 1), "toy_b": (0, 0, 2), "toy_m": (0, 0, 2)},
                                 {"toy_a": (0, 0, 1), "toy_b": (0, 0, 2), "toy_m": (0, 2, 0)},
                                 {"toy_a": (0, 0, 1), "toy_b": (0, 0, 2), "toy_m": (2, 0, 2)}])

    def test_a_state_older_code_wrote_gets_its_facts(self):
        """state.sqlite without the facts table (older code wrote it): check reads it and writes nothing (exit 0), the
        next capture folds the table from the manifests once; facts behind head_seq (older code captured since: a
        v 1 manifest, no facts written) are folded on at the next open. Either way every manifest states what the
        same runs state without them, and the ledger is sound."""
        control, fx = self.fresh(), self.fresh()
        runs = (lambda f: None, lambda f: f.a_put("c1", [item(1, "changed"), item(2, "가나다라 테스트")]),
                lambda f: f.remove(f.b, "r2"), lambda f: f.m_put("c2", [item(3, "잡담 메시지"), item(4, "new")]),
                lambda f: f.a_put("c3", [item(5, "x")]))
        state = T.raw(fx) / ".state" / "state.sqlite"
        for i, run in enumerate(runs):
            for f in (control, fx):
                run(f)
            self.assertEqual(capture(control), 0)
            if i == 1:                      # older code wrote this state: no facts table
                con = ledger_mod.open_state(state)
                con.execute("DROP TABLE facts")
                con.close()
                before = state.read_bytes()
                self.assertEqual((cli_main(fx, "replay", check=True), state.read_bytes() == before, h.facts(fx)),
                                 (0, True, None))
            if i == 3:                      # older code captures: a v 1 manifest, the facts table left behind
                commit = ledger_mod.commit
                with mock.patch.object(ledger_mod, "slim", lambda d, _before: d), \
                        mock.patch.object(ledger_mod, "commit", lambda r, c, m, s: commit(r, c, {**m, "v": 1}, s)), \
                        mock.patch.object(ledger_mod, "write_facts"):
                    self.assertEqual(capture(fx), 0)
                self.assertEqual((self.written(fx)[0]["v"], h.facts(fx)[1]), (1, i))
            else:
                self.assertEqual(capture(fx), 0)
                self.sound(fx)
        self.assertEqual(stated(fx), stated(control))
        self.assertEqual([m["v"] for m in (json.loads(p.read_bytes()) for _s, _r, p in ledger_mod.manifests(T.raw(fx)))],
                         [2, 2, 2, 1, 2])
