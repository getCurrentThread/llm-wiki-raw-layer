# -*- coding: utf-8 -*-
"""claudecode on the capture core (rawlayer/core): a crash at every commit step, idempotence, versions, vanished ->
suspect, a container gone, unstable and unreadable -> 75, refusals, no data in the public output, a damaged state,
replay == incremental, and the container facts the ledger checks re-derive."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import claudecode.origins as cc
from rawlayer.capture import canon, paths, precheck, publicout
from rawlayer.core import capture, ledger
from tests.core import appfix as h, ledgercheck
from .fixtures import Fixture, row

REPO = Path(__file__).resolve().parents[2]
STEPS = ("inflight", "segment", "manifest_part", "commit", "renamed", "finalize_one", "state")
S = {"s1": [[row("u1", "one"), row("u2", "two")]], "s2": [[row("u3", "three")], [row("u4", "four")]]}


def part(cid, i):
    return f"exports/{cid}/20241001T000000{i:06d}Z.json"


class Case(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(h.force_rmtree, self.fx.base)
        self.write(S)
        self.raw = self.fx.data_root / "raw"

    def write(self, sessions):
        """The archive holding exactly these sessions."""
        shutil.rmtree(self.fx.root / "exports", ignore_errors=True)
        self.fx.write(sessions)

    def run_capture(self):
        out = io.StringIO()
        with h.preserved_env(), h.no_git(), mock.patch.object(precheck, "prechecked"), contextlib.redirect_stdout(out):
            rc = capture.main("capture", str(self.fx.config_path))
        self.out = out.getvalue()
        return rc

    def mans(self):
        return [json.loads(p.read_bytes()) for _s, _r, p in ledger.manifests(self.raw)]

    def doc(self, i=-1):
        return self.mans()[i]["origins"]["cc_archive"]

    def recs(self, i=-1):
        return list(ledger.records(self.raw, self.mans()[i]))

    def heads(self):
        con = ledger.open_state(self.raw / ".state" / "state.sqlite")
        try:
            return (sorted(con.execute("SELECT origin, key, rev, op, h, src, kind, pending FROM heads")),
                    sorted(con.execute("SELECT * FROM hist")))
        finally:
            con.close()

    def sound(self):
        """Hash chain, nothing left mid-commit, replay == state, and the ledger checks (facts included)."""
        self.assertEqual((ledger.seal(self.raw), h.replay_diff(self.fx)), ({}, 0))
        self.assertEqual([p.name for p in self.raw.rglob("*") if p.name.endswith(".part") or p.name == "inflight.json"],
                         [])
        bad, nums = ledgercheck.check(self.raw)
        self.assertEqual(bad, {})
        self.assertTrue(nums["containers_checked"] or self.doc()["status"] != "ok")


class TestCapture(Case):
    def test_genesis_then_a_rerun_appends_nothing(self):
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual(self.doc()["counts"], {"put": 4, "absent": 0})
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual((len(self.mans()), self.mans()[-1]["segments"], self.doc()["counts"]["put"]), (2, [], 0))
        self.assertEqual(self.doc(0)["containers"], self.doc()["containers"])
        self.assertEqual(self.out.splitlines()[1:], ["  cc_archive status=ok put=0 absent=0"])
        self.sound()

    def test_records_segment_format_and_facts(self):
        self.assertEqual(self.run_capture(), 0)
        man = self.mans()[0]
        seg = man["segments"][0]
        self.assertRegex(seg["path"], r"^ledger/cc_archive/[0-9]{4}/seg-00000001-cc_archive-000\.jsonl\.gz$")
        recs = self.recs(0)
        self.assertEqual([(r["key"], r["rev"]) for r in recs], sorted((r["key"], r["rev"]) for r in recs))
        r = recs[0]
        self.assertEqual(set(r), set(ledgercheck.FIELDS))
        self.assertEqual((r["key"], r["h"], r["src"], r["derived"]),
                         ("cc:msg:s1:u1", canon.record_h(r["native"], {}), canon.source_id(part("s1", 0)), {}))
        path = Path(self.raw, *seg["path"].split("/"))
        self.assertEqual(path.read_bytes()[4:8], b"\0\0\0\0")              # gzip mtime 0
        self.assertFalse(os.access(path, os.W_OK))
        f = self.doc(0)["containers"]
        heads = {canon.source_id("manifest.json#container/" + c) for c in S}
        self.assertEqual({sid: v for sid, v in f.items() if sid in heads}, {sid: {"status": "ok"} for sid in heads})
        p0 = f[canon.source_id(part("s1", 0))]
        self.assertEqual((p0["status"], p0["kinds"]["msg"]["n"], p0["days"], p0["versions"]),
                         ("ok", 2, {"2024-10-01": 2}, 2))
        self.assertEqual(list(f), sorted(f))

    def test_a_new_version_is_put_and_every_version_of_a_pass_once(self):
        self.assertEqual(self.run_capture(), 0)
        # the same uuid in two new partitions with other text: both versions, the last one is the head
        self.write({**S, "s2": S["s2"] + [[row("u4", "four b")], [row("u4", "four c")]]})
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual([(r["key"], r["rev"], r["native"]["text"]) for r in self.recs()],
                         [("cc:msg:s2:u4", 2, "four b"), ("cc:msg:s2:u4", 3, "four c")])
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual(self.doc()["counts"]["put"], 0)
        # an older version seen again is in hist: only the head moves back to it
        self.write({**S, "s2": [S["s2"][0], [row("u4", "four c")], [row("u4", "four")]]})
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual([(r["rev"], r["native"]["text"]) for r in self.recs()], [(4, "four")])
        # the head's version under another container: put again there (a move)
        self.write({**S, "s2": [S["s2"][0], [row("u4", "four")], [row("u4", "four c")], [row("u4", "four")]]})
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual([(r["rev"], r["native"]["text"], r["src"]) for r in self.recs()],
                         [(5, "four", canon.source_id(part("s2", 3)))])
        self.sound()

    def test_a_vanished_key_makes_the_origin_suspect_and_commits_nothing(self):
        self.assertEqual(self.run_capture(), 0)
        before = self.heads()
        self.write({"s1": [[row("u1", "one")]], "s2": S["s2"], "s3": [[row("u9", "new")]]})
        self.assertEqual(self.run_capture(), 3)
        doc = self.doc()
        self.assertEqual((doc["status"], doc["counts"]["put"], doc["notes"], self.mans()[-1]["segments"]),
                         ("suspect", 0, {"vanished": 1}, []))
        self.assertEqual(self.heads(), before)
        self.sound()

    def test_a_container_gone_is_not_vanished(self):
        self.assertEqual(self.run_capture(), 0)
        self.write({"s1": S["s1"], "s2": S["s2"][:1]})
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual((self.doc()["status"], self.doc()["notes"]), ("ok", {"room_gone": 1}))

    def test_an_unstable_archive_is_75_and_commits_nothing(self):
        self.assertEqual(self.run_capture(), 0)
        self.write({**S, "s3": [[row("u9", "new")]]})
        real, passes = cc.containers, []

        def moving(root, data, notes):
            passes.append(1)
            yield from real(root, data, notes)
            (root / "manifest.json").write_bytes(data + b" ")
        with mock.patch.object(cc, "containers", moving), mock.patch.object(capture, "RETRY_SLEEP", 0):
            self.assertEqual(self.run_capture(), 75)
        self.assertEqual((len(passes), self.doc()["status"], self.doc()["notes"], self.doc()["containers"],
                          self.mans()[-1]["segments"]), (3, "unstable", {"unstable": 1}, {}, []))
        self.sound()

    def test_an_unreadable_archive_is_75(self):
        self.assertEqual(self.run_capture(), 0)
        (self.fx.root / "manifest.json").write_bytes(b"{not json")
        self.assertEqual(self.run_capture(), 75)
        self.assertEqual((self.doc()["status"], self.doc()["notes"], self.mans()[-1]["segments"]),
                         ("error", {"read_error": 1}, []))
        self.assertNotIn("origin error", self.out)

    def test_a_bad_container_is_75_and_the_rest_commits(self):
        self.write({**S, "s3": [[row("u9", "new")]]})
        p = self.fx.root / part("s1", 0)
        p.write_text(json.dumps({"container": "s1", "rowCount": 5, "rows": []}), encoding="utf-8")
        (self.fx.root / "exports" / "s9").mkdir()
        (self.fx.root / "exports" / "s9" / "x.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.run_capture(), 75)
        self.assertEqual((self.doc()["counts"]["put"], self.doc()["notes"]), (3, {"count_mismatch": 1, "orphan_file": 1}))
        self.assertEqual(self.doc()["containers"][canon.source_id(part("s1", 0))], {"status": "error"})
        self.write({"s2": S["s2"], "s3": [[row("u9", "new")]]})
        self.assertEqual(self.run_capture(), 0)              # s1 held nothing: nothing of it vanished

    def test_another_apps_ledger_is_refused(self):
        self.assertEqual(self.run_capture(), 0)
        other = {**self.mans()[0], "seq": 2, "segments": [],
                 "origins": {"other_archive": {**self.doc(), "containers": {"0" * 12: {"status": "ok"}}}}}
        (self.raw / "manifests" / "00000002-1700000000000-abcd.json").write_text(json.dumps(other), encoding="utf-8")
        self.assertEqual((self.run_capture(), len(self.mans()), self.out.strip()),
                         (2, 2, "refused: precondition or configuration"))

    def test_busy_and_refused(self):
        self.assertEqual(self.run_capture(), 0)
        fd = capture.lock(self.raw)
        try:
            self.assertEqual((self.run_capture(), self.out.strip()), (75, "capture busy"))
        finally:
            capture.unlock(fd)
        with mock.patch.object(paths, "DATA_PARENT", self.fx.base / "elsewhere"):    # the config rules refuse
            self.assertEqual((self.run_capture(), self.out.strip()), (2, "refused: precondition or configuration"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(capture.main("capture", str(self.fx.config_path), "cc_archive,nope"), 2)
        self.assertEqual(len(self.mans()), 1)

    def test_public_output_holds_no_data(self):
        self.write({**S, "sessQ": [[row("uuidQ", "privateQ")]]})
        self.assertEqual(self.run_capture(), 0)
        for m in self.mans():
            publicout.check(m)                             # every string registered vocabulary or a pattern
        self.assertRegex(self.out, r"^capture done run=[0-9]{13}-[0-9a-f]{4} seq=1 put=5 absent=0 suspect=0\n"
                                   r"  cc_archive status=ok put=5 absent=0\n$")
        self.assertFalse(any(w in json.dumps(self.mans()) + self.out for w in ("sessQ", "uuidQ", "privateQ")))

    def test_a_damaged_state_is_set_aside_and_refolded(self):
        self.assertEqual(self.run_capture(), 0)
        before = self.heads()
        (self.raw / ".state" / "state.sqlite").write_bytes(b"not a database!!" * 512)
        self.assertEqual((self.run_capture(), self.doc()["counts"]["put"]), (0, 0))
        self.assertIn("state damaged: set aside and rebuilt from the ledger", self.out)
        self.assertEqual((self.heads(), len(list((self.raw / ".state").glob("state.sqlite.bad-*")))), (before, 1))
        self.sound()

    def test_replay_equals_incremental(self):
        for sessions in (S, {**S, "s3": [[row("u9", "a")]]}, {**S, "s3": [[row("u9", "a")], [row("u9", "b"), row("u8", "c")]]}):
            self.write(sessions)
            self.assertEqual(self.run_capture(), 0)
        self.assertEqual(len(self.mans()), 3)
        self.sound()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(capture.main("replay", str(self.fx.config_path), check=True), 0)
        self.assertEqual(out.getvalue().splitlines(), ["seal prev_chain=0 segment_missing=0 segment_mismatch=0",
                                                       "replay check=yes differing_rows=0 head_seq=3"])
        (self.raw / ".state" / "state.sqlite").unlink()          # state is a cache: the next run refolds it
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual(self.doc()["counts"]["put"], 0)
        self.sound()

    def test_check_finds_a_state_off_the_ledger_and_rebuild_replaces_it(self):
        self.assertEqual(self.run_capture(), 0)
        con = ledger.open_state(self.raw / ".state" / "state.sqlite")
        con.execute("UPDATE heads SET rev = 99 WHERE key = 'cc:msg:s1:u1'")
        con.close()
        for check, rc, line in ((True, 1, "replay check=yes differing_rows=2 head_seq=1"),
                                (False, 0, "replay check=no differing_rows=2 head_seq=1"),
                                (True, 0, "replay check=yes differing_rows=0 head_seq=1")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(capture.main("replay", str(self.fx.config_path), check=check), rc)
            self.assertEqual(out.getvalue().splitlines()[-1], line)


class TestCrash(Case):
    """os._exit at each commit step of a run that has records: the next run gives the ledger of an
    uninterrupted run (the crashed run committed, or left nothing)."""

    CHANGED = {**S, "s3": [[row("u9", "new"), row("u8", "new too")]]}

    def child(self, step):
        code = (f"import os, sys\nsys.path.insert(0, {str(REPO)!r})\nfrom pathlib import Path\n"
                "from rawlayer import registry\nfrom rawlayer.capture import paths, precheck\n"
                f"paths.DATA_PARENT = Path({str(paths.DATA_PARENT)!r})\nregistry.select('claudecode')\n"
                "from rawlayer.core import capture, ledger\n"
                "precheck.prechecked = lambda p: None\ncapture.repo_info = lambda: ('0' * 40, False)\n"
                f"ledger.CRASH = lambda s: os._exit(9) if s == {step!r} else None\n"
                f"sys.exit(capture.main('capture', {str(self.fx.config_path)!r}))\n")
        return subprocess.run([sys.executable, "-s", "-B", "-c", code], cwd=REPO, capture_output=True,
                              timeout=120).returncode

    def test_each_step(self):
        self.assertEqual(self.run_capture(), 0)
        self.write(self.CHANGED)
        self.assertEqual(self.run_capture(), 0)
        ref = self.heads()
        for step in STEPS:
            with self.subTest(step=step):
                h.force_rmtree(self.raw)
                self.write(S)
                self.assertEqual(self.run_capture(), 0)
                self.write(self.CHANGED)
                self.assertEqual(self.child(step), 9)
                committed = step in ("commit", "renamed", "finalize_one", "state")
                self.assertEqual(len(ledger.manifests(self.raw)), 2 if committed else 1)
                self.assertEqual(self.run_capture(), 0)
                self.assertEqual(self.doc()["counts"]["put"], 0 if committed else 2)
                self.assertEqual(self.heads(), ref)
                self.sound()

    def test_a_part_no_commit_names_stays(self):
        self.assertEqual(self.run_capture(), 0)
        stray = self.raw / "manifests" / "00000002-1700000000000-abcd.json.part"
        stray.write_bytes(b"{")
        self.write(self.CHANGED)
        self.assertEqual(self.run_capture(), 0)
        self.assertEqual((self.doc()["counts"]["put"], stray.read_bytes()), (2, b"{"))       # evidence, never removed


if __name__ == "__main__":
    unittest.main()
