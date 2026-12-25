"""discord on rawlayer/core/search.py: incremental == rebuild through edits and a renamed channel and user, --thread
and --in by id through the core's main, and collect on the registered APP."""
import json
import sqlite3
import unittest
from contextlib import closing
from rawlayer import collect, registry
from rawlayer.core import search as s
from discord.search import APP
from .fixtures import Fixture, CID, MID, UID, message
from tests.core import appfix as h

THREAD, REPLY = "1300000000000000001", "1300000000000000002"
FOLD_CASES = 150


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)

    def snapshot(self):
        with closing(sqlite3.connect(s.index_path(self.fx.data_root, APP))) as con:
            return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                    for t in ("msgs", "ch_src", "guild_src", "users", "channels", "counts")}

    def query(self, *args):
        rc, out, err = h.run_rawsearch(["discord", "--config", self.fx.config_path, "--json", "--fields", "all", *args])
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def test_incremental_equals_rebuild_edits_and_renames(self):
        for text in ("edited deployment", "synthetic deployment"):
            self.fx.write({CID: [[message(text=text)]]})
            self.assertEqual(h.capture(self.fx), 0)
            s.update(self.fx.data_root, APP)
        man = json.loads((self.fx.root / "manifest.json").read_text())
        man["channels"][CID]["name"] = "renamed"
        self.fx.save("manifest.json", man)
        self.fx.save("users.json", {UID: {"id": UID, "name": "Renamed user"}})
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        incremental = self.snapshot()
        s.update(self.fx.data_root, APP, rebuild=True)
        self.assertEqual(incremental, self.snapshot())

    def test_catch_up_equals_rebuild(self):
        """appfix.check_catch_up over messages, and the channel, thread, guild and user records that label them
        (invariant)."""
        def make(rng):
            kind, text = rng.choice(("msg", "msg", "msg", "ch", "guild", "user")), rng.choice(("배포 계획", "edited", ""))
            native = {"msg": {"content": text, "author": {"id": rng.choice((UID, "2"))}, "timestampEdited": rng.choice((None, "x")),
                              "embeds": rng.choice(([], [{"title": text, "url": "u"}])), "attachments": [{"fileName": text}],
                              "reference": {"messageId": MID}, "forwardedMessage": None, "_removedAt": rng.choice((None, 1))},
                      "ch": {"name": rng.choice(("one", "two")), "parent_id": rng.choice(("", CID)), "guild_id": "9", "type": "0"},
                      "guild": {"name": rng.choice(("G", "H"))},
                      "user": {"name": rng.choice(("kilo", "lima")), "nicks": {"9": text}}}[kind]
            ident = {"msg": f"{rng.choice((CID, THREAD))}:{rng.choice((MID, REPLY))}", "ch": rng.choice((CID, THREAD)),
                     "guild": "9", "user": rng.choice((UID, "2"))}[kind]
            return kind, f"dc:{kind}:{ident}", native, {}
        h.check_catch_up(self, APP, make, FOLD_CASES)

    def test_thread_and_place_by_id(self):
        """--thread follows a reply to its root; --in and --guild take an exact id as well as a name."""
        self.fx.write({CID: [[message(), message(THREAD, "unrelated"),
                              message(REPLY, "the reply", reference={"messageId": MID})]]})
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        env = self.query("--thread", REPLY)
        self.assertEqual((env["mode"], env["root_id"], [r["msg_id"] for r in env["rows"]]), ("thread", MID, [MID, REPLY]))
        for args in (("--in", CID), ("--in", "channel" + CID), ("--guild", "300"), ("--guild", "Gui")):
            with self.subTest(args=args):
                self.assertEqual(self.query("deployment", *args)["total"], 1)
        self.assertEqual(self.query("deployment", "--in", "nosuch")["total"], 0)

    def test_thread_holds_every_reply_of_its_channel(self):
        """--thread reads the reply tree down to the message it was given, past a deleted one, and nothing of another
        channel that refers to the same id (a forward); a message of a thread channel gets that whole channel, also when
        the message the thread hangs on is itself a reply."""
        deep, inside, starter = (f"130000000000000000{i}" for i in (3, 4, 5))
        ref = lambda mid: {"reference": {"messageId": mid}}    # noqa: E731
        self.fx.write({CID: [[message(), message(REPLY, "gone", _removedAt="x", **ref(MID)), message(deep, "deep", **ref(REPLY)),
                              message(starter, "starter", **ref(MID))]],
                       "101": [[message(THREAD, "forward", **ref(MID)), message(THREAD[:-1] + "6", "to it", **ref(THREAD))]],
                       starter: [[message(inside, "inside")]]}, parents={starter: CID})
        self.assertEqual(h.capture(self.fx), 0)
        s.update(self.fx.data_root, APP)
        for args, root, ids in (((deep,), MID, [MID, deep, starter]), ((MID,), MID, [MID, deep, starter]),
                                ((deep, "--include-deleted"), MID, [MID, REPLY, deep, starter]),
                                ((inside,), starter, [inside, starter])):
            with self.subTest(args=args):
                env = self.query("--thread", *args)
                self.assertEqual((env["root_id"], [r["msg_id"] for r in env["rows"]]), (root, ids))

    def test_collect_reads_the_app(self):
        """collect's path (rawlayer/commands/collect.py) on the registered APP: open, stamp check, export."""
        app = s.complete(registry.search_modules()["discord"].APP)
        con, _meta, fresh = s.open_search(self.fx.data_root, app)
        self.addCleanup(con.close)
        self.assertEqual(s.containers(con, app), [CID])
        rep = collect.export("discord", "chat", app, con, self.fx.base / "vault", dry_run=True)
        self.assertEqual((rep["files"], rep["written"], fresh["stale"]), (1, 1, False))
