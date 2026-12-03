"""Capture of the claudecode archive: genesis, incremental partitions, a torn partition and a removed row."""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from appkit.archive import FetchError
from claudecode.origins import CcArchive
from .fixtures import Fixture, CID, MID, row
from tests.core import appfix as h


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)

    def test_genesis_noop_invariants_replay_and_added_partition(self):
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(len(h.records(self.fx)), 1)
        self.fx.write({CID: [[row()], [row("message-two", n=1)]]})
        self.assertEqual(h.capture(self.fx), 0)
        recs = h.records(self.fx)
        self.assertEqual([r["rev"] for r in recs], [1, 1])          # only the new rows are written
        self.assertEqual(len(h.by_key(recs)[f"cc:msg:{CID}:{MID}"]), 1)
        self.assertFalse(h.invariants(self.fx)[0])
        self.assertEqual(h.replay_diff(self.fx), 0)

    def test_damaged_partition_only_its_container(self):
        for field, value in ((None, None), ("rowCount", 2), ("container", "other")):      # torn, count, container
            with self.subTest(field=field):
                self.fx = Fixture()                         # each case on its own ledger
                self.addCleanup(h.force_rmtree, self.fx.base)
                man = self.fx.write({CID: [[row()], [row("message-two")]], "session-two": [[row("other")]]})
                path = self.fx.root / man["containers"][CID]["files"][-1]
                path.write_text("{" if field is None else json.dumps({**json.loads(path.read_text()), field: value}),
                                encoding="utf-8")
                self.assertEqual(h.capture(self.fx), 75)
                self.assertEqual([r["key"] for r in h.records(self.fx)], ["cc:msg:session-two:other"])

    def test_capture_ready_never_collects(self):      # ArchiveOrigin.fetch: a failed collection stops the read, nothing half-fetched
        ctx = SimpleNamespace(cfg=SimpleNamespace(cc_sync=True), inputs=SimpleNamespace(cc_archive=self.fx.root),
                              denylist=frozenset())
        for ready, collects in (("1", False), ("0", True)):
            with self.subTest(ready=ready):
                sync = Mock(return_value={"errors": 0})
                with patch.dict(sys.modules, {"claudecode.fetch": SimpleNamespace(sync_config=sync)}), \
                        patch.dict(os.environ, {"RAWLAYER_ARCHIVE_READY": ready}), patch("rawlayer.capture.precheck.check"):
                    CcArchive().read_once(ctx)
                    self.assertEqual(sync.called, collects)
                    if collects:
                        sync.return_value = {"errors": 1}
                        with self.assertRaisesRegex(FetchError, "collection_incomplete"):
                            CcArchive().read_once(ctx)

    def test_removed_row_is_suspect_and_commits_nothing(self):
        self.assertEqual(h.capture(self.fx), 0)
        self.fx.write({CID: [[]], "session-two": [[row("other")]]})
        self.assertEqual(h.capture(self.fx), 3)
        self.assertEqual(len(h.records(self.fx)), 1)
