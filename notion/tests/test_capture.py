"""Notion archive capture: genesis, a rotating file URL is no revision, a bad page file is all or nothing, one file per
page key, hostile values."""
import unittest
from rawlayer.capture import canon
from rawlayer.core import search as s
from rawlayer.core.capture import Failed
from notion.origins import containers
from notion.search import APP
from .fixtures import Fixture, block, page, BID, PID, UID, OTHER
from tests.core import appfix as h


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)

    def test_url_rotation_no_rev(self):
        a = block(type="image", image={"type": "file", "file": {"url": "https://cdn/x?sig=1", "expiry_time": "a"}})
        self.fx.write(page(blocks={BID: a}))
        self.assertEqual(h.capture(self.fx), 0)
        n = len(h.records(self.fx))
        a["image"]["file"] = {"url": "https://cdn/x?sig=2", "expiry_time": "b"}
        self.fx.write(page(blocks={BID: a}))
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(len(h.records(self.fx)), n)                # no revision: genesis plus a no-op
        self.assertFalse(h.invariants(self.fx)[0])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_bad_file_all_or_nothing(self):
        self.assertEqual(h.capture(self.fx), 0)
        n = len(h.records(self.fx))
        nan = page()
        nan["page"]["bad"] = float("nan")
        for bad in ("{", page(order=[[BID, -1, None]]), page(order=[[BID, 0, "invalid"]]), nan):
            with self.subTest(bad=str(bad)[:40]):
                if isinstance(bad, str):
                    (self.fx.root / f"pages/{PID[:2]}/{PID}.json").write_text(bad, encoding="utf-8")
                else:
                    self.fx.write(bad)
                self.assertEqual(h.capture(self.fx), 75)
                self.assertEqual(len(h.records(self.fx)), n)

    def test_one_file_per_key(self):
        """For all spellings uuid.UUID reads as one page or data source id, in any folder: only the README's path
        pages/<id[:2]>/<id>.json (ds/<id>.json) is read, so no key is yielded by two containers in one run (invariant)."""
        hexed = PID.replace("-", "")
        spellings = (PID, PID.upper(), hexed, "{" + PID + "}", hexed[:-2] + "_1", " " + hexed[1:])
        for folder in ("00", "zz", "00/00"):
            for name in spellings:
                for rel, value in ((f"pages/{folder}/{name}.json", page()), (f"ds/{name}.json", {"id": PID})):
                    with self.subTest(rel=rel):
                        h.force_rmtree(self.fx.root)
                        self.fx.save(rel, value)
                        c = next(c for c in containers(self.fx.root) if c["sid"] == canon.source_id(rel))
                        try:
                            keys = [row[1] for row in c["rows"]]
                        except Failed:
                            keys = []
                        self.assertEqual(bool(keys), rel in (f"pages/00/{PID}.json", f"ds/{PID}.json"), keys)

    def test_hostile_values_do_not_stop_a_capture(self):
        """For each hostile value (a far-future or negative timestamp, an id with a lone surrogate or a control
        character) in one page next to a normal page: capture ends 0 or 75, the normal block is committed, the ledger
        checks clean and the index builds (invariant; the core's G2 fix of today)."""
        lone = chr(0xd800)
        stamps = ("9999-12-31T23:59:59-14:00", "0001-01-01T00:00:00+14:00", "0001-01-01T00:00:00Z", "1969-12-31T23:59:59Z")
        hostile = [block(OTHER, last_edited_time=s, created_time=s) for s in stamps]
        hostile += [block(OTHER, last_edited_by={"id": v}) for v in (lone, "a\x00")] + [block(lone), block("\t" + OTHER[1:])]
        other = "10000000-0000-0000-0000-000000000000"
        for value in hostile:
            with self.subTest(value=ascii(value)[:80]):
                fx = Fixture()
                self.addCleanup(h.force_rmtree, fx.base)
                fx.write(page(other, blocks={value["id"]: value}, last_edited_time=value["last_edited_time"]))
                fx.save("users.json", {UID: {"id": UID, "name": "x"}, "u" + lone: {"id": lone}})
                self.assertIn(h.capture(fx), (0, 75))
                self.assertIn(f"nt:block:{PID}:{BID}", {r["key"] for r in h.records(fx)})
                self.assertFalse(h.invariants(fx)[0])
                s.update(fx.data_root, APP)
