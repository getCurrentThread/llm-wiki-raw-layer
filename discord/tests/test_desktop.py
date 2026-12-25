"""Discord desktop cache source: a read-only scan (never credentials) and the task check on its path."""
import gzip
import json
import unittest
from types import SimpleNamespace
from rawlayer import registry
from discord.fetch import scan, sync
from .fixtures import Fixture, CID, MID, UID
from tests.core import appfix as h


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.source = self.fx.base / "desktop"
        self.path = self.source / "Cache/Cache_Data/entry_0"
        self.path.parent.mkdir(parents=True)
        self.obj = {"id": MID, "channel_id": CID, "guild_id": "300", "type": 0, "content": "synthetic local deployment",
               "timestamp": "2024-10-01T00:00:00Z", "author": {"id": UID, "username": "Synthetic"},
               "attachments": [], "embeds": []}
        self.save()

    def save(self):
        self.path.write_bytes(b"cache header\x00" + gzip.compress(json.dumps([self.obj]).encode()) + b"cache footer")

    def test_scan_gzip_and_actual_archive_capture(self):
        before = self.path.read_bytes()
        _, messages, stats = scan(self.source)
        self.assertEqual((stats["messages_found"], messages[CID][0]["id"]), (1, MID))
        self.assertEqual(sync(self.fx.root, self.source)["messages_written"], 1)
        self.assertEqual(h.capture(self.fx), 0)
        self.assertFalse(h.invariants(self.fx)[0])
        self.assertEqual(h.replay_diff(self.fx), 0)
        self.assertEqual(self.path.read_bytes(), before)               # the source is read-only
        self.assertEqual(sync(self.fx.root, self.source)["messages_written"], 0)

    def test_eviction_does_not_delete_and_stale_edit_is_ignored(self):
        self.obj["edited_timestamp"] = "2024-10-03T00:00:00Z"
        self.save()
        sync(self.fx.root, self.source)
        self.assertEqual(h.capture(self.fx), 0)
        count = len(h.records(self.fx))
        self.obj.update(content="old body", edited_timestamp="2024-10-02T00:00:00Z")
        self.save()
        self.assertEqual(sync(self.fx.root, self.source)["messages_written"], 0)
        self.path.unlink()
        self.assertEqual(sync(self.fx.root, self.source)["messages_written"], 0)
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(len(h.records(self.fx)), count)

    def test_an_evicted_channel_keeps_its_type(self):
        thread = {"id": CID, "type": 11, "guild_id": "300", "name": "thread", "parent_id": "101"}
        for cached in ([thread, self.obj], [self.obj]):         # then the cache drops the channel, not the message
            self.path.write_text(json.dumps(cached), encoding="utf-8")
            sync(self.fx.root, self.source)
            ch = json.loads((self.fx.root / "manifest.json").read_text(encoding="utf-8"))["channels"][CID]
            self.assertEqual((ch["type"], ch["name"], ch["parent_id"]), ("GuildPublicThread", "thread", "101"))

    def test_exclusion_by_server_category_or_name_as_the_reader_has_it(self):
        for pattern in ("GUILD", "CATEGORY", "CHANNEL"):
            with self.subTest(pattern):
                self.assertEqual(sync(self.fx.root, self.source, [pattern])["messages_written"], 0)

    def test_non_message_objects_and_credentials_not_imported(self):
        (self.source / "Local Storage").mkdir()
        (self.source / "Local Storage" / "token.json").write_text(json.dumps({"token": "private-secret", "content": "not a message"}))
        nan = json.dumps(dict(self.obj, embeds=[{"title": float("nan")}])).encode()      # the archive cannot hold a NaN
        self.path.write_bytes(b'header {"id":"1","author":{},"content":"not a message"} ' + nan)
        self.assertEqual(scan(self.source)[2]["messages_found"], 0)

    def test_task_checks_need_an_absolute_existing_desktop_path(self):     # README: SYSTEM's %APPDATA% is not the owner's
        f = self.fx.base / "file"
        f.write_text("x", encoding="utf-8")
        for path, ok in (("", False), ("relative\\discord", False), (str(f), False), (str(self.source), True)):
            with self.subTest(path=path):
                found = registry.get().apps[0].task_checks(SimpleNamespace(dc_sync=True, dc_desktop_path=path))
                self.assertEqual(found == [], ok, found)
