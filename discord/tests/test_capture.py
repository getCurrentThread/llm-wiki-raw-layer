"""Discord archive capture: genesis, the README's projection vector and volatile fields, the path check, hostile values, a
projection failure."""
import itertools
import json
import unittest
from rawlayer.capture import canon
from rawlayer.search import index
from discord.origins import _safe_rel, msg_native, read_once
from discord.search import SPEC
from .fixtures import Fixture, CID, MID, UID, message
from tests.core import appfix as h


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)

    def test_volatile_fields_no_revision(self):
        self.assertEqual(h.capture(self.fx), 0)
        n = len(h.records(self.fx))
        self.fx.write({CID: [[message(author={"id": "200", "name": "rotated", "avatarUrl": "https://x/?sig=2"},
                                      mentions=[{"id": "201"}], reactions=[{"count": 12}])]]})
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(len(h.records(self.fx)), n)                # no revision: the capture is genesis plus a no-op
        self.assertFalse(h.invariants(self.fx)[0])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_projection_vector(self):
        a = message(attachments=[{"id": "a", "fileName": "a.txt", "fileSizeBytes": 4, "url": "https://x/?hm=1"}],
                    embeds=[{"title": "title", "url": "https://example.org/x?hm=1"}])
        b = json.loads(json.dumps(a))
        b["attachments"][0]["url"] = "https://x/?hm=2"
        b["embeds"][0]["url"] = "https://example.org/x?hm=2"
        self.assertEqual(canon.record_h(msg_native(a), {}), canon.record_h(msg_native(b), {}))
        b["content"] = "authored change"
        self.assertNotEqual(canon.record_h(msg_native(a), {}), canon.record_h(msg_native(b), {}))
        link = "https://example.org/?q=authored"
        self.assertEqual(msg_native(message(forwardedMessage={"content": link}))["forwardedMessage"]["content"], link)

    def test_later_exclusion_room_gone(self):       # README: a channel excluded later keeps its ledger records
        self.assertEqual(h.capture(self.fx), 0)
        n = len(h.records(self.fx))
        self.fx.write_config(["CHANNEL"])
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(len(h.records(self.fx)), n)
        self.assertGreater(h.manifests(self.fx)[-1]["origins"]["dc_archive"]["notes"]["room_gone"], 0)

    def test_safe_rel_refuses_every_unsafe_path(self):
        """For all relative paths over a small alphabet of separators, dots, a drive and reserved characters: _safe_rel
        accepts exactly a path under exports/ ending .json whose segments are plain names (invariant)."""
        alphabet = ("exports", "x.json", "..", ".", "", "c:", "a b", "a*b", "a?b", "a|b", "a<b", 'a"b', "a" + chr(1), "a" + chr(0xd800), "a\\b")
        bad = set('\\:*?"<>|') | {chr(i) for i in range(32)} | {chr(0x7f), chr(0xd800)}
        checked = accepted = 0
        for n in (1, 2, 3):
            for parts in itertools.product(alphabet, repeat=n):
                for rel in ("/".join(parts), "/" + "/".join(parts)):
                    segs = rel.split("/")
                    want = rel.startswith("exports/") and rel.endswith(".json") and not bad & set(rel) \
                        and all(s not in ("", ".", "..") for s in segs)
                    self.assertEqual(_safe_rel(rel), want, repr(rel))
                    checked += 1
                    accepted += want
        self.assertGreater(accepted, 3)
        self.assertGreater(checked, 5000)

    def test_hostile_values_do_not_stop_a_capture(self):
        """For each hostile value (a far-future, negative or oversize snowflake, an id with a lone surrogate or a
        control character, a far-future timestamp) next to a normal message: capture ends 0 or 75, the normal message
        is committed, the ledger checks clean and the index builds (invariant; the core's G2 fix of today)."""
        lone, ctl = chr(0xd800), "1\n2"
        def channel(cid, **fields):
            def write(fx):
                man = fx.write({CID: [[message()]], "101": [[message("1300000000000000001")]]})
                man["channels"][cid] = dict(man["channels"].pop("101"), id=cid, **fields)
                fx.save("manifest.json", man)
            return write
        def msg(**fields):
            return lambda fx: fx.write({CID: [[message(), message("1300000000000000001", **fields)]]})
        def users(uid):
            return lambda fx: fx.save("users.json", {UID: {"id": UID, "name": "x"}, uid: {"id": uid, "name": "y"}})
        hostile = {"channel lone": channel(lone), "channel control": channel(ctl), "channel far": channel("9" * 25),
                   "msg far": msg(id=str(2 ** 63 - 1)), "msg oversize": msg(id="9" * 20), "msg negative": msg(id="-1"),
                   "msg lone": msg(id="13" + lone), "msg control": msg(id="13\x00"),
                   "author lone": msg(author={"id": lone}), "text lone": msg(content="a" + lone),
                   "stamp far": msg(timestamp="9999-12-31T23:59:59-14:00", timestampEdited="0001-01-01T00:00:00+14:00"),
                   "user lone": users(lone), "user control": users(ctl), "guild lone": channel("101", guild_id=lone)}
        for name, write in hostile.items():
            with self.subTest(name):
                fx = Fixture()
                self.addCleanup(h.force_rmtree, fx.base)
                write(fx)
                self.assertIn(h.capture(fx), (0, 75))
                keys = {r["key"] for r in h.records(fx)}
                self.assertIn(f"dc:msg:{CID}:{MID}", keys)
                self.assertFalse(h.invariants(fx)[0])
                index.update(fx.data_root, SPEC)

    def test_projection_failure_rejects_only_affected_channel(self):
        self.fx.write({CID: [[message()]], MID: [[message()]]}, parents={MID: CID})
        self.assertEqual(h.capture(self.fx), 0)
        before = len(h.records(self.fx))
        self.fx.write({CID: [[message(text="healthy changed")]],
                       MID: [[message(), message(text="bad", embeds=[{"url": "http://["}])]]}, parents={MID: CID})
        rd = read_once(self.fx.root, [], set(), "dc_archive")
        self.assertEqual(rd.notes["bad_file"], 1)
        self.assertNotIn(f"dc:msg:{MID}:{MID}", rd.keys)
        self.assertEqual(h.capture(self.fx), 75)
        self.assertEqual([r["key"] for r in h.records(self.fx)[before:]], [f"dc:msg:{CID}:{MID}"])
        self.assertFalse(h.invariants(self.fx)[0])
        self.assertEqual(h.replay_diff(self.fx), 0)
