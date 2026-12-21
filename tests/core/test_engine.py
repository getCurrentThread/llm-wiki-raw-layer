# -*- coding: utf-8 -*-
"""Change determination (SPEC 8, Q3, Q10) on the toy app: plain, two-phase (pending, absent, shrink guard) and
multi-version origins, container and origin failures, the denylist; the value rules of canon.py; the capture model
(random rounds against a fresh capture of the final input) and the spill path."""
import base64
import contextlib
import datetime as dt
import hashlib
import itertools
import json
import math
import shutil
import sqlite3
import unittest
from unittest import mock

from rawlayer.capture import canon
from rawlayer.core import capture as core, ledger as ledger_mod
from rawlayer.core.capture import Guard
from tests.core import appfix as h
from tests.core import toyfix as T
from tests.core.toyapp import origins as readers
from tests.core.toyfix import by_key, capture, cli_main, invariants, item, manifests, records, replay_diff


def key(origin, ident):
    return f"toy:{origin}:{ident}"


def sid(rel):
    return canon.source_id(rel)


def b_items(lo, hi, *skip):
    return [item(i, f"b{i}") for i in range(lo, hi + 1) if i not in skip]


class Case(T.ToyCase):
    def ops(self, k):
        return [(r["rev"], r["op"]) for r in by_key(records(self.fx)).get(k, [])]

    def sound(self):
        self.assertEqual(invariants(self.fx)[0], {})
        self.assertEqual(replay_diff(self.fx), 0)

    def state_rows(self, sql, *params):
        with contextlib.closing(sqlite3.connect(T.raw(self.fx) / ".state" / "state.sqlite")) as con:
            return con.execute(sql, params).fetchall()

    def b_doc(self):
        return self.origin_doc("toy_b")


class TestPlainOrigin(Case):
    def test_genesis_and_change(self):
        self.assertEqual(capture(self.fx), 0)
        a = self.origin_doc("toy_a")
        self.assertEqual((a["status"], a["counts"], a["notes"], a["pending"]),
                         ("ok", {"put": 3, "absent": 0}, {}, {"add": [], "drop": []}))
        r1 = {r["key"]: r for r in records(self.fx)}[key("toy_a", 1)]
        self.assertEqual((r1["kind"], r1["rev"], r1["op"], r1["src"], r1["seq"], r1["native"]),
                         ("item", 1, "put", sid("a/c1.jsonl"), 1, {"id": "1", "v": "회의는 10월에 합니다"}))
        self.assertEqual(self.state_rows("SELECT count(*) FROM toy_last"), [(3,)])
        self.fx.a_put("c1", [item(1, "회의는 10월에 합니다"), item(2, "changed")])
        self.assertEqual(capture(self.fx), 0)                       # toy_last's put keeps the head's h and seq
        new = by_key(records(self.fx))[key("toy_a", 2)][-1]["h"]
        self.assertEqual(self.state_rows("SELECT h, seq FROM toy_last WHERE key=?", key("toy_a", 2)), [(new, 2)])
        self.sound()

    def test_container_failures(self):
        self.fx.a_put("c3", [item(7, "x"), {"fail": "io"}])
        self.fx.a_put("c4", [item(8, "y"), {"fail": "unreadable", "note": "bad_line"}])
        self.fx.a_put("c5", ['{"id": "9", "v": NaN}', item(10, "z")])   # a NaN value is dropped and counted (value_bad)
        self.assertEqual(capture(self.fx), 75)
        a = self.origin_doc("toy_a")
        self.assertEqual([a["containers"][sid(f"a/c{i}.jsonl")] for i in (3, 4)], [{"status": "error"}] * 2)
        self.assertEqual((a["status"], a["notes"]), ("ok", {"bad_line": 1, "read_error": 1, "value_bad": 1}))
        self.assertEqual(a["counts"]["put"], sum(1 for r in records(self.fx) if r["origin"] == "toy_a"))
        recorded = by_key(records(self.fx))
        self.assertEqual([key("toy_a", i) in recorded for i in (7, 9, 10)], [False, False, True])
        self.sound()

    def test_read_error_is_an_origin_error(self):
        shutil.rmtree(self.fx.a)
        self.assertEqual(capture(self.fx), 75)
        a = self.origin_doc("toy_a")
        self.assertEqual((a["status"], a["notes"], a["containers"]), ("error", {"read_error": 1}, {}))
        self.assertTrue(any(s["origin"] == "toy_b" for s in manifests(self.fx)[0]["segments"]))

    def test_denied_keys_are_never_recorded_nor_vanished(self):
        """A denied key is not recorded (privacy), and one that was held and is denied now is not counted vanished."""
        raw = T.raw(self.fx)
        raw.mkdir(parents=True, exist_ok=True)

        def deny(*keys):
            T.write_json(raw / "denylist.json",
                         {"keys": [{"origin": "toy_" + o, "key": key("toy_" + o, i)} for o, i in keys]})
        deny(("a", 2), ("m", 2))
        self.assertEqual(capture(self.fx), 0)
        keys = set(by_key(records(self.fx)))
        self.assertTrue({key("toy_a", 1), key("toy_m", 1)} <= keys)
        self.assertFalse({key("toy_a", 2), key("toy_m", 2)} & keys)
        self.assertEqual((self.origin_doc("toy_a")["notes"], self.origin_doc("toy_m")["notes"]), ({"denied": 1}, {"denied": 1}))
        self.sound()
        deny(("a", 1), ("m", 1))                                    # held until now, denied and gone
        self.fx.a_put("c1", [])
        self.fx.m_put("c1", [])
        self.assertEqual(capture(self.fx), 0)
        self.assertEqual((self.origin_doc("toy_a")["status"], self.origin_doc("toy_m")["status"]), ("ok", "ok"))


class TestPendingAbsent(Case):
    def test_shrink_guard_boundaries(self):
        """max(max_new_abs, max_new_frac * held) new missing keys pass and so do 27 of 30 observed; one more of
        either trips the guard: suspect, the puts still commit (Q10 6-7), no absent in the tripped run."""
        for guard, r1 in ((Guard(0.0, 3, 0.01), b_items(4, 20)), (Guard(0.9, 100, 0.01), b_items(1, 20))):
            with self.subTest(guard=guard):
                self.setUp()
                self.assertEqual(capture(self.fx), 0)
                with T.policy("toy_b", guard=guard):
                    self.fx.b_put("r1", b_items(4, 20))                     # 3 new missing keys, 27 of 30: pass
                    self.assertEqual(capture(self.fx), 0)
                    self.fx.b_put("r1", r1)
                    self.fx.b_put("r2", [item(21, "changed")] + b_items(22, 26))   # 4 more missing, 26 of 30
                    self.assertEqual(capture(self.fx), 3)
                d = self.b_doc()
                self.assertEqual((d["status"], d["notes"], d["counts"]["absent"]), ("suspect", {"shrink_guard": 1}, 0))
                self.assertEqual(self.ops(key("toy_b", 21)), [(1, "put"), (2, "put")])
                self.assertFalse([r for r in records(self.fx) if r["op"] == "absent"])
                self.sound()


class TestMultiVersion(Case):
    def test_move_is_one_put_not_vanished(self):
        self.assertEqual(capture(self.fx), 0)
        self.fx.m_put("c1", [item(1, "rapid 배포 준비"), item(2, "답글 하나"), item(3, "잡담 메시지")])
        self.fx.m_put("c2", [])
        self.assertEqual(capture(self.fx), 0)
        recs = by_key(records(self.fx))[key("toy_m", 3)]
        self.assertEqual([(r["rev"], r["src"]) for r in recs], [(1, sid("m/c2.jsonl")), (2, sid("m/c1.jsonl"))])
        self.assertEqual((recs[0]["h"] == recs[1]["h"], self.origin_doc("toy_m")["notes"]), (True, {}))
        self.sound()

    def test_unstable_pass_is_repeated(self):
        self.enterContext(mock.patch.object(core, "RETRY_SLEEP", 0))
        self.addCleanup(setattr, readers, "between", None)
        stamps, left = itertools.count(), [1]               # passes the source still moves under

        def between(root):
            if left[0]:
                left[0] -= 1
                self.fx.m_stamp(str(next(stamps)))          # a new STAMP: the source moved under the pass
        readers.between = between
        self.assertEqual(capture(self.fx), 0)                       # the second pass is stable
        m = self.origin_doc("toy_m")
        self.assertEqual((m["status"], m["counts"]["put"]), ("ok", 3))
        left[0] = 10
        self.fx.m_put("c2", [item(3, "잡담 메시지 2")])
        self.assertEqual(capture(self.fx), 75)                      # three moving passes: unstable, skipped
        m = self.origin_doc("toy_m")
        self.assertEqual((m["status"], m["notes"], m["counts"]["put"], 10 - left[0]), ("unstable", {"unstable": 1}, 0, 3))
        self.assertTrue(all(s["origin"] != "toy_m" for s in manifests(self.fx)[-1]["segments"]))
        self.sound()


# ---------------------------------------------------------------- the value rules (canon.py): properties

BIG = 2 ** 53 + 1           # an integer a float would round
LAST_MS = 253402268399999   # 9999-12-31 23:59:59.999 KST, the last millisecond kst_day can name
FIRST_MS = -62135629200000  # 0001-01-01 00:00 KST
CHARS = ("a", "Z", "0", "$", ":", '"', "\\", "\x00", "\x1f", "\x7f", chr(0xe9), chr(0x301), chr(0xac00), chr(0x2028),
         chr(0x1f600), chr(0xd800), chr(0xdfff))
ASTRAL = json.dumps(chr(0x1f600))[1:7]      # the escape canon writes for an astral character's first half


def text(rng, n=4):
    return "".join(rng.choice(CHARS) for _ in range(rng.randint(0, n)))


def value(rng, depth=0):
    """A random JSON-like value: str keys, nested lists, tuples and dicts, big ints, floats, astral and lone-surrogate
    text, bytes."""
    t = rng.random()
    if depth > 3 or t < 0.5:
        return rng.choice((None, True, False, 0, -1, BIG, -BIG, 2 ** 70, rng.randint(-10 ** 20, 10 ** 20), -0.0, 1.5,
                           rng.uniform(-1e300, 1e300), text(rng), "$b64", b"", b"\x00\xff", bytearray(b"ab"),
                           memoryview(b"cd")))
    if t < 0.75:
        seq = [value(rng, depth + 1) for _ in range(rng.randint(0, 3))]
        return tuple(seq) if rng.random() < 0.2 else seq
    return {text(rng): value(rng, depth + 1) for _ in range(rng.randint(0, 4))}


def spec_enc(x):
    """SPEC 6's reference: bytes as {"$b64": ...}, a tuple as a list."""
    if isinstance(x, (bytes, bytearray, memoryview)):
        return {"$b64": base64.b64encode(bytes(x)).decode("ascii")}
    if isinstance(x, dict):
        return {k: spec_enc(v) for k, v in x.items()}
    return [spec_enc(v) for v in x] if isinstance(x, (list, tuple)) else x


def shuffled(x, rng):
    """x with every dict rebuilt in another insertion order."""
    if isinstance(x, dict):
        items = [(k, shuffled(v, rng)) for k, v in x.items()]
        rng.shuffle(items)
        return dict(items)
    return [shuffled(v, rng) for v in x] if isinstance(x, (list, tuple)) else x


def kst_ref(ts):
    """The KST date of epoch milliseconds by datetime, "none" outside its calendar."""
    try:
        return (dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=ts, hours=9)).date().isoformat()
    except (OverflowError, TypeError):
        return "none"


class TestValues(unittest.TestCase):
    CASES = 1500

    def test_canon_is_canonical(self):
        """for all JSON-like values x: canon(x) is SPEC 6's reference encoding, the same for every insertion order of
        every dict, canon(json.loads(canon(x))) == canon(x), and a NaN or an Infinity anywhere is refused (8d0096c)."""
        seen = {"reordered": 0, "bytes": 0, "astral": 0, "big": 0}

        def check(rng):
            x = value(rng)
            c = canon.canon(x)
            self.assertEqual(c, json.dumps(spec_enc(x), sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                                           allow_nan=False))
            again = canon.canon(shuffled(x, rng))
            seen["reordered"] += again == c and "," in c and ":" in c
            self.assertEqual(again, c)
            self.assertEqual(canon.canon(json.loads(c)), c)
            seen["bytes"] += "$b64" in c
            seen["astral"] += ASTRAL in c
            seen["big"] += str(2 ** 70) in c
            with self.assertRaises(ValueError):
                canon.canon([x, {"v": rng.choice((math.nan, math.inf, -math.inf))}])
        h.forall(check, self.CASES)
        self.assertTrue(all(n > 20 for n in seen.values()), seen)
        with self.assertRaises(TypeError):      # what is no JSON value and no bytes
            canon.canon({"x": object()})

    def test_kst_day_is_total(self):
        """for all integers and None: kst_day never raises; inside years 1..9999 it is the KST date datetime gives,
        outside "none" (invariant: one post past year 9999 stopped every capture of the app)."""
        pool = (None, 0, 1, -1, LAST_MS, LAST_MS + 1, FIRST_MS, FIRST_MS - 1, 253402268400000, 10 ** 15, -10 ** 17,
                canon.iso_ms("0001-01-01T00:00:00+14:00"))
        for ts in pool:
            self.assertEqual(canon.kst_day(ts), kst_ref(ts), ts)
        inside = [0]

        def check(rng):
            ts = rng.choice((rng.randint(-10 ** 18, 10 ** 18), rng.randint(FIRST_MS, LAST_MS),
                             rng.choice((LAST_MS, FIRST_MS)) + rng.randint(-10 ** 8, 10 ** 8)))
            inside[0] += kst_ref(ts) != "none"
            self.assertEqual(canon.kst_day(ts), kst_ref(ts), ts)
        h.forall(check, self.CASES)
        self.assertTrue(self.CASES // 4 < inside[0] < self.CASES, inside)

    def test_keys_are_storable(self):
        """for all strings and ints: pk_text(v) is None, or text that encodes to UTF-8 and holds no C0 control
        character and no colon (so no key can hold a NUL, which would break the spill file's (key, rev) order); and
        source_id of any string, a file name with a lone surrogate too, is 12 hex digits: the UTF-8 hash's when the
        text has one (invariant: a lone surrogate in one id stopped every capture of the app)."""
        kept = [0]

        def check(rng):
            v = rng.choice((text(rng, 6), rng.randint(-10 ** 20, 10 ** 20), "9" + chr(0xd800), "8\x00", True, b"1"))
            p = canon.pk_text(v)
            if isinstance(v, str):
                self.assertRegex(canon.source_id(v), "^[0-9a-f]{12}$")
            if p is not None:
                self.assertEqual(canon.source_id(p), hashlib.sha256(p.encode("utf-8")).hexdigest()[:12])
                kept[0] += 1
                p.encode("utf-8")
                self.assertFalse(":" in p or any(ord(ch) < 0x20 for ch in p) or p == "", ascii(p))
                self.assertEqual(p, str(v))
        h.forall(check, self.CASES)
        self.assertEqual((canon.pk_text("9" + chr(0xd800)), canon.pk_text("8\x00")), (None, None))
        self.assertTrue(self.CASES // 10 < kept[0] < self.CASES, kept)

    def test_as_int_is_total(self):
        """for all ints, digit strings around int()'s 4300-digit limit and other values: as_int never raises, and gives
        the int an int or a string of at most 4300 digits spells, else None (invariant: one longer string stopped every
        index update of the app)."""
        for n in (1, 19, 4299, 4300, 4301, 9000):
            for sign in ("", "-"):
                text = sign + "9" * n
                self.assertEqual(canon.as_int(text), int(text) if n <= 4300 else None, n)
        for v in h.HOSTILE:
            self.assertEqual(canon.as_int(v), v if type(v) is int else None)

    def test_iso_ms(self):
        """for all aware datetimes: iso_ms of its ISO text is its epoch milliseconds, floored; a naive time, a
        non-string and garbage give None; it never raises (invariant)."""
        epoch = dt.date(1970, 1, 1).toordinal()

        def check(rng):
            off = rng.randint(-14 * 60, 14 * 60)
            spec = rng.choice(("auto", "seconds", "milliseconds", "microseconds"))
            us = rng.choice((0, rng.randint(0, 999999)))
            us = 0 if spec == "seconds" else us // 1000 * 1000 if spec == "milliseconds" else us
            d = dt.datetime(rng.choice((1, 9999, rng.randint(1, 9999), rng.randint(1960, 2100))), rng.randint(1, 12),
                            rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59), us,
                            tzinfo=dt.timezone(dt.timedelta(minutes=off)))
            s = d.isoformat(sep=rng.choice("T "), timespec=spec)
            if off == 0 and rng.random() < 0.5:
                s = s.replace("+00:00", "Z")
            want = (d.toordinal() - epoch) * 86_400_000 + (d.hour * 3600 + d.minute * 60 + d.second) * 1000 \
                + us // 1000 - off * 60_000
            self.assertEqual(canon.iso_ms(s), want, s)
            self.assertIsNone(canon.iso_ms(d.replace(tzinfo=None).isoformat(timespec=spec)))      # naive
            junk = rng.choice((None, want, float(want), b"2020-01-01T00:00:00Z", d, "", "yesterday", chr(0xd800),
                               "2020-13-01T00:00:00Z", "2020-01-01T00:00:00+25:00", s + "x"))
            self.assertIsNone(canon.iso_ms(junk), junk)
        h.forall(check, self.CASES)
        self.assertEqual(canon.iso_ms("0001-01-01T00:00:00+14:00"), FIRST_MS - 5 * 3_600_000)


class TestBadValues(Case):
    def test_a_timestamp_outside_the_calendar_skips_nothing(self):
        """for every timestamp outside years 1..9999 (and at their edges): a capture holding one next to a normal
        record ends 0 with every record committed and a sound ledger (invariant: OverflowError stopped every capture)."""
        stamps = (0, 1, -1, LAST_MS, LAST_MS + 1, FIRST_MS - 1, 10 ** 15, -10 ** 17, None,
                  canon.iso_ms("0001-01-01T00:00:00+14:00"))
        rows = [{"id": str(100 + i), "v": "edge", "t": t} for i, t in enumerate(stamps)]
        self.fx.a_put("c3", rows)
        self.fx.m_put("c3", rows)
        self.fx.m_list(["c1", "c2", "c3"])
        self.assertEqual(capture(self.fx), 0)
        keys = set(by_key(records(self.fx)))
        self.assertTrue({key(o, 100 + i) for o in ("toy_a", "toy_m") for i in range(len(stamps))} | {key("toy_a", 1)}
                        <= keys)
        self.assertEqual(self.origin_doc("toy_a")["containers"][sid("a/c3.jsonl")]["days"]["none"], 6)
        self.sound()

    def test_an_id_no_key_can_hold_skips_one_record(self):
        """for ids holding a lone surrogate or a NUL, in every origin: the capture ends 0, the id is counted pk_bad and
        the records next to it are committed (invariant: a lone surrogate stopped every capture)."""
        bad = [json.dumps({"id": i, "v": "x"}) for i in ("9" + chr(0xd800), "8\x00")]       # the file holds ASCII escapes
        self.fx.a_put("c3", bad + [item(10, "ok")])
        self.fx.b_put("r3", bad + [item(40, "ok")])
        self.fx.m_put("c3", bad + [item(10, "ok")])
        self.fx.m_list(["c1", "c2", "c3"])
        self.assertEqual(capture(self.fx), 0)
        self.assertTrue({key("toy_a", 10), key("toy_b", 40), key("toy_m", 10)} <= set(by_key(records(self.fx))))
        self.assertEqual([self.origin_doc(o)["notes"].get("pk_bad") for o in ("toy_a", "toy_b", "toy_m")], [2, 2, 2])
        self.sound()


# ---------------------------------------------------------------- the capture model: a property over random rounds

IDS, VALS, CONT = (1, 2, 3, 4, 5), ("x", "y"), ("c1", "c2", "c3")
FACTS = ("kinds_mismatch", "days_mismatch")
LOOSE = Guard(0.0, 1000, 1.0)


def model_input(rng, where, last, a_deletes):
    """One round of input: {o: {container: {id: value}}}, the failing containers and m's list. A key keeps the
    container it first got (`where`): the core's precondition (per_container's shortcut). The last round fails
    nowhere."""
    st = {"fail": set(), "m_list": sorted(c for c in CONT if rng.random() < 0.75)}
    for o in "abm":
        cs = st[o] = {c: {} for c in CONT}
        for i in IDS:
            if rng.random() < 0.25 and (o != "a" or a_deletes or (o, i) not in where):
                continue
            cs[where.setdefault((o, i), rng.choice(CONT))][i] = rng.choice(VALS)
        st["fail"] |= {(o, c) for c in CONT if not last and rng.random() < 0.1}
    return st


def model_write(fx, st):
    for o, root in (("a", fx.a), ("b", fx.b), ("m", fx.m)):
        for c in CONT:
            rows = [item(i, v) for i, v in sorted(st[o][c].items())] + [{"fail": "io"}] * ((o, c) in st["fail"])
            if rows or o == "m":
                fx.write(root, c, rows)
            elif (root / (c + ".jsonl")).exists():
                fx.remove(root, c)
    fx.m_list(st["m_list"])


def live(fx):
    """{(origin, key): (h, src)} of the put heads in state.sqlite."""
    with contextlib.closing(sqlite3.connect(T.raw(fx) / ".state" / "state.sqlite")) as con:
        return {(o, k): (hh, s) for o, k, hh, s in con.execute("SELECT origin, key, h, src FROM heads WHERE op='put'")}


class TestModel(Case):
    STANDARD = False
    CASES = 4

    def run_checked(self, fx):
        """One capture and what must hold after every run."""
        rc = capture(fx)
        self.assertIn(rc, (0, 3, 75))
        bad = invariants(fx)[0]
        bad.pop("flap", None)                    # a key deleted and put again with its old value: the policy's report
        self.assertEqual((bad, replay_diff(fx)), ({}, 0))
        m = manifests(fx)[-1]
        for o, d in m["origins"].items():
            if d["notes"].get("vanished"):          # suspect: nothing of the origin is committed
                self.assertEqual(([s for s in m["segments"] if s["origin"] == o], d["counts"]),
                                 ([], {"put": 0, "absent": 0}))
            if d["notes"].get("shrink_guard"):      # tripped: no key turns pending or absent
                self.assertEqual((d["pending"]["add"], d["counts"]["absent"]), ([], 0))
        return m

    def settle(self, fx, run):
        """Runs until one appends no record and changes no pending list (at most 4), then one more that appends none;
        -> the origins suspect then."""
        for _ in range(4):
            m = run(fx)
            if not m["segments"] and not any(p["add"] or p["drop"] for p in (d["pending"] for d in m["origins"].values())):
                self.assertEqual(run(fx)["segments"], [])
                return {o for o, d in m["origins"].items() if d["status"] == "suspect"}
        self.fail("not settled after 4 runs")

    def test_random_rounds_converge(self):
        """for all random rounds of puts, edits, deletions, puts again and failing containers on the three toy origins,
        each key staying under one container, at the loose and the real shrink guard: every run exits 0, 3 or 75 with a
        sound ledger (revs contiguous, one record per (origin, key, rev), pending lists folded, facts) equal to its
        replay; a vanished origin commits nothing and a tripped guard turns no key pending or absent; within 4 runs of
        the last round a run changes nothing and so does the next; and the live heads then equal those of a fresh
        capture of the final input, except in an origin suspect at the end and for keys whose container is gone (no origin
        reads a container that is not there) (9611026, 7b44994; invariants)."""
        seen = {"compared_a": 0, "compared_b": 0, "compared_m": 0, "gone": 0, "absent": 0, "suspect": 0, "rc75": 0}

        def check(rng):
            fx = T.ToyFixture()
            self.addCleanup(T.force_rmtree, fx.base)
            where, a_deletes = {}, rng.random() < 0.3
            with T.policy("toy_b", guard=readers.ORIGINS["toy_b"].guard if rng.random() < 0.3 else LOOSE):
                n = rng.randint(2, 4)
                for r in range(n):
                    st = model_input(rng, where, r == n - 1, a_deletes)
                    model_write(fx, st)
                    seen["rc75"] += bool(st["fail"])
                    self.run_checked(fx)
                suspect = self.settle(fx, self.run_checked)
                seen["absent"] += sum(r["op"] == "absent" for r in records(fx))
                got = live(fx)
                fx.write_config(data_root=fx.base / "fresh")
                suspect |= self.settle(fx, lambda fx: (capture(fx), manifests(fx)[-1])[1])
                want = live(fx)
            seen["suspect"] += bool(suspect)
            present = {canon.source_id(f"{o}/{c}.jsonl") for o in "ab" for c in CONT if st[o][c]} | \
                {canon.source_id(f"m/{c}.jsonl") for c in st["m_list"]}
            gone = {k for k, (_h, src) in got.items() if src not in present}
            seen["gone"] += len(gone)
            got = {k: v for k, v in got.items() if k not in gone and k[0] not in suspect}
            self.assertEqual(got, {k: v for k, v in want.items() if k[0] not in suspect})
            for o, _k in got:
                seen["compared_" + o[-1]] += 1
        h.forall(check, self.CASES)
        self.assertTrue(all(seen.values()), seen)

    def test_wedging_inputs_still_verify(self):
        """for the inputs that once wedged the ledger (the same key in two containers of one run, a key changed under
        another container, a pending key put under another container): whatever the exit code, the next captures run
        and the ledger verifies (9611026, 7b44994). Facts are not compared: a key under two containers counts in
        the facts of both."""
        def b_items(lo, hi, *skip):
            return [item(i, f"b{i}") for i in range(lo, hi + 1) if i not in skip]
        cases = {
            "same key in two containers": [lambda fx: fx.a_put("c6", [item(1, "dup")])],
            "changed under another container": [
                lambda fx: None,
                lambda fx: (fx.a_put("c1", [item(1, "a")]), fx.a_put("c2", [item(3, "c"), item(2, "moved")]),
                            fx.b_put("r1", b_items(1, 20, 2)), fx.b_put("r2", b_items(21, 30) + [item(2, "moved")]))],
            "pending put elsewhere": [lambda fx: None, lambda fx: fx.b_put("r1", b_items(1, 20, 5, 6)),
                                      lambda fx: fx.b_put("r3", [item(6, "moved")])],
        }
        for name, steps in cases.items():
            with self.subTest(name):
                fx = T.ToyFixture().standard()
                self.addCleanup(T.force_rmtree, fx.base)
                for step in steps + [lambda fx: None]:
                    step(fx)
                    self.assertIn(capture(fx), (0, 3, 75))
                bad = {k: v for k, v in invariants(fx)[0].items() if k not in FACTS}
                self.assertEqual((bad, replay_diff(fx), cli_main(fx, "replay", check=True)), ({}, 0, 0))


class TestSpill(Case):
    STANDARD = False
    CASES = 2

    def test_spill_path_equals_memory_path(self):
        """for all random inputs: with SPILL_LIMIT and PART_LIMIT forced small, the committed records equal those of
        the in-memory path, line for line (invariant)."""
        ids = ("1", "10", "100", "2", "a", "aa", "A", "z" + chr(0xe9), chr(0xac00), chr(0x1f600), "_")
        parts = [0]

        def lines(fx):
            out = []
            for m in manifests(fx):
                for r in ledger_mod.records(T.raw(fx), m):
                    out.append({k: v for k, v in r.items() if k not in ("run", "observed_at_s")})
                parts[0] += len(m["segments"])
            return out

        def check(rng):
            fx = T.ToyFixture()
            self.addCleanup(T.force_rmtree, fx.base)
            fx.m_list(CONT)
            for o in "abm":
                for c in CONT:
                    fx.write(getattr(fx, o), c, [item(i, rng.choice(VALS), T.T0) for i in ids if rng.random() < 0.5])
            spill = {"SPILL_LIMIT": 1, "PART_LIMIT": rng.choice((1500, 4000))}
            for _round in range(2):             # both data roots read the same files
                for data_root, limits in (("mem", {"SPILL_LIMIT": ledger_mod.SPILL_LIMIT}), ("spill", spill)):
                    fx.write_config(data_root=fx.base / data_root)
                    with mock.patch.multiple(ledger_mod, **limits):
                        capture(fx)
                fx.write(fx.a, "c1", [item(i, "changed", T.T0) for i in ids])
            got = lines(fx)
            fx.write_config(data_root=fx.base / "mem")
            self.assertEqual(got, lines(fx))
        h.forall(check, self.CASES)
        self.assertGreater(parts[0], 8 * self.CASES, parts)
