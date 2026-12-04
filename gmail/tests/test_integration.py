"""Gmail search on a real capture ledger: incremental index == full rebuild across a label change, a delete and a
rename, the search envelope, and the protected schedule credentials. Not covered, on purpose: filters and modes, paging."""
import contextlib
import itertools
import json
import sqlite3
import unittest
from unittest.mock import patch
from rawlayer.capture.config import Config
from rawlayer.search import index
from gmail.apps import GmailConfig
from gmail.fetch import sync
from gmail.search import SPEC
from .fixtures import Fixture, Server, LABEL, MID, OTHER, raw_message
from tests.core import appfix as h


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fx, self.imap = Fixture(), Server()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.imap.messages[OTHER] = raw_message(OTHER, labels=["INBOX", LABEL], attachment=b"synthetic")
        sync(self.fx.root, self.imap.client())

    def build(self):
        self.assertEqual(h.capture(self.fx), 0)
        index.update(self.fx.data_root, SPEC)

    def query(self, *args):
        rc, out, err = h.run_rawsearch(["gmail", "--config", self.fx.config_path, "--json", "--fields", "all", *args])
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def snapshot(self):
        with contextlib.closing(sqlite3.connect(index.index_path(self.fx.data_root, SPEC))) as con:
            return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                    for t in ("msgs", "states", "labels", "membership", "counts")}

    def test_incremental_equals_rebuild_label_delete_rename(self):
        self.build()
        env = self.query("deployment")
        self.assertEqual((env["source"], env["total"], env["index"]["stale"]), ("gmail", 2, False))
        self.imap.messages[MID]["labelIds"] = ["INBOX", "TRASH"]
        del self.imap.messages[OTHER]
        self.imap.labels = ["Renamed synthetic label"]
        sync(self.fx.root, self.imap.client())
        self.build()
        self.assertEqual(self.query("deployment")["total"], 0)
        self.assertEqual(self.query("deployment", "--include-deleted")["total"], 2)
        incremental = self.snapshot()
        index.update(self.fx.data_root, SPEC, rebuild=True)
        self.assertEqual(incremental, self.snapshot())

    def test_schedule_credential_checks(self):
        """For all of gm_sync on or off, an empty or set user, and an app password path that is fine, missing, in a
        folder failing capture's precheck (ConfigError) or not allowed (FetchError): task_checks names the one problem
        that stops the task, and none when there is none (exhaustive; today's ConfigError fix)."""
        from rawlayer.capture.config import ConfigError
        app, cfg = GmailConfig("gmail"), Config(self.fx.config_path)
        (self.fx.base / "ok").mkdir()
        (self.fx.base / "ok" / "app_password.txt").write_text("synthetic")
        paths = {"ok": self.fx.base / "ok" / "app_password.txt", "missing": self.fx.base / "missing" / "app_password.txt",
                 "failing": self.fx.base / "failing" / "app_password.txt", "relative": "app_password.txt",
                 "archive": self.fx.root / "app_password.txt", "empty": ""}

        def precheck(path):
            if path.name == "failing":
                raise ConfigError("synthetic")
        protected = ["gm_sync requires a protected app password path"]
        want = {"ok": [], "missing": ["gm_sync requires the app password file"], "failing": protected,
                "relative": protected, "archive": protected, "empty": protected}
        with patch("rawlayer.capture.precheck.check", side_effect=precheck):
            for sync_on, user, path in itertools.product((False, True), ("", "owner@example.com"), paths):
                cfg.gm_sync, cfg.gm_imap_user, cfg.gm_imap_password_file = sync_on, user, str(paths[path])
                with self.subTest(sync=sync_on, user=user, path=path):
                    self.assertEqual(app.task_checks(cfg), [] if not sync_on else ["gm_sync requires gm_imap_user"]
                                     if not user else want[path])
