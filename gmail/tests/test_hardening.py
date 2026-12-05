"""The gmail archive reader on defective inputs: missing files, path escapes, a manifest changing during a read, leaks."""
import contextlib
import io
import json
import unittest
from collections import Counter
from unittest.mock import patch
from rawlayer.capture import fsio, publicout
from rawlayer.core import search as s
from rawlayer.core.capture import Failed
from gmail.fetch import sync, main
from gmail.origins import MAX_MS, containers, safe_rel
from gmail.search import APP
from appkit.archive import FetchError, load
from .fixtures import Fixture, Server, MID
from tests.core import appfix as h

SURROGATE, CONTROL = chr(0xD800), "a\x01"
# (file, change) of one bad record put next to the normal message: every bad timestamp and ID form
BAD_RECORDS = [("msg", {"internal_date_ms": ts}) for ts in (10 ** 18, 10 ** 30, MAX_MS + 1, -1, True, "1")] + \
    [("msg", {field: bad}) for field in ("id", "thread_id") for bad in (SURROGATE, CONTROL)] + \
    [(where, bad) for where in ("label", "state key", "state label") for bad in (SURROGATE, CONTROL)]


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        sync(self.fx.root, Server().client())

    def manifest(self):
        return load(self.fx.root / "manifest.json")

    def test_missing_partition_and_shard_exit_75(self):
        for field in ("files", "state_files"):
            with self.subTest(field=field):
                self.assertEqual(h.capture(self.fx), 0)
                path = self.fx.root / self.manifest()[field][0]
                data = path.read_bytes()
                path.unlink()
                self.assertEqual(h.capture(self.fx), 75)
                path.write_bytes(data)

    def test_manifest_is_checked_once_per_container_after_its_data(self):
        reads, original = [], fsio.read_shared

        def read(path):
            reads.append(path.name)
            return original(path)
        with patch("gmail.origins.fsio.read_shared", side_effect=read):
            for c in containers(self.fx.root, Counter()):
                reads.clear()
                list(c["rows"])
                self.assertEqual(reads.count("manifest.json"), 1)
        cs = containers(self.fx.root, Counter())
        self.fx.save("manifest.json", dict(self.manifest(), generation="changed"))
        with self.assertRaises(Failed):
            list(cs[0]["rows"])

    def test_a_manifest_changed_by_the_end_of_the_listing_fails_the_read(self):
        """The listing ends with a second read of manifest.json: changed by then, the read fails (exit 75) and notes
        nothing it counted, an orphan file included, as the old engine dropped the notes of its listed containers."""
        self.fx.save("exports/20000101T000000000000Z.json", {"version": 1, "messages": []})      # an orphan
        reads, original = [], fsio.read_shared

        def read(path):
            reads.append(path.name)
            moved = path.name == "manifest.json" and reads.count("manifest.json") == 2
            return original(path) + (b" " if moved else b"")
        with patch("gmail.origins.fsio.read_shared", side_effect=read):
            self.assertEqual(h.capture(self.fx), 75)
        doc = h.manifests(self.fx)[-1]["origins"]["gm_archive"]
        self.assertEqual((doc["status"], doc["notes"], doc["containers"]), ("error", {"read_error": 1}, {}))
        self.assertEqual(h.capture(self.fx), 0)
        self.assertEqual(h.manifests(self.fx)[-1]["origins"]["gm_archive"]["notes"], {"orphan_file": 1})

    def test_path_escape_rejected_without_open(self):
        man = self.manifest()
        man["files"] = ["exports/../outside.json"]
        self.fx.save("manifest.json", man)
        with patch("gmail.origins.fsio.read_shared", side_effect=AssertionError("opened")):
            self.assertEqual(h.capture(self.fx), 75)
        for value in ("exports/../outside.json", "exports\\bad.json", "C:/bad.json"):
            self.assertFalse(safe_rel(value, "exports"))

    def test_publicout_rejects_private_values_and_core_manifests_clean(self):
        self.assertEqual(h.capture(self.fx), 0)
        for man in h.manifests(self.fx):
            publicout.check(man)
            for secret in ("owner@example.com", "sender@example.org", "Synthetic deployment", MID):
                self.assertNotIn(secret, json.dumps(man))
        for secret in ("owner@example.com", "Synthetic deployment", "gm:msg:" + MID):
            with self.assertRaises(publicout.LeakError):
                publicout.check({"status": secret})

    def test_bad_timestamp_or_id_skips_only_its_record(self):
        """For all records with a timestamp outside 0..MAX_MS or an ID with a lone surrogate or a control character,
        put in the files of normal records: capture ends 0, every normal record is committed and no bad one, each bad
        one is counted (ts_bad, pk_bad), the ledger invariants hold and the index builds (invariant; today's canon
        kst_day and pk_text fix)."""
        self.assertEqual(h.capture(self.fx), 0)
        normal = {r["key"] for r in h.records(self.fx)}
        fx = Fixture()
        self.addCleanup(h.force_rmtree, fx.base)
        sync(fx.root, Server().client())
        man = load(fx.root / "manifest.json")
        part, labels, shard = load(fx.root / man["files"][0]), load(fx.root / "labels.json"), load(fx.root / "state/ab.json")
        for i, (where, bad) in enumerate(BAD_RECORDS):     # one file holds many bad records: each is skipped alone
            if where == "msg":
                part["messages"].append({**part["messages"][0], "id": f"abc9{i:02x}", **bad})
            elif where == "label":
                labels[bad] = {"id": bad, "name": "x", "type": "user"}
            else:
                ident, ids = ("ab" + bad, ["INBOX"]) if where == "state key" else (f"abf{i:x}", [bad])
                shard[ident] = {"label_ids": ids}
        fx.save(man["files"][0], part)
        fx.save("labels.json", labels)
        fx.save("state/ab.json", shard)
        self.assertEqual(h.capture(fx), 0)
        self.assertEqual({r["key"] for r in h.records(fx)}, normal)
        ts_bad = sum("internal_date_ms" in bad for _where, bad in BAD_RECORDS)
        self.assertEqual(h.manifests(fx)[-1]["origins"]["gm_archive"]["notes"],
                         {"pk_bad": len(BAD_RECORDS) - ts_bad, "ts_bad": ts_bad})
        self.assertEqual(h.invariants(fx)[0], {})
        s.update(fx.data_root, APP)

    def test_fetch_cli_exit_codes_and_no_private_value_in_output(self):
        for result, expected in (({"status": "ok", "errors": 0}, 0), ({"status": "ok", "errors": 1}, 75),
                                 (FetchError("auth_required"), 2), (FetchError("account_changed"), 2),
                                 ({"status": "owner@example.com"}, 1)):    # a leaking report is a defect
            out = io.StringIO()
            kw = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
            with patch("gmail.fetch.sync_config", **kw), patch("rawlayer.capture.precheck.check"), \
                    contextlib.redirect_stdout(out), self.subTest(expected=expected):
                self.assertEqual(main(["--config", str(self.fx.config_path)]), expected)
            self.assertNotIn("owner@example.com", out.getvalue())
