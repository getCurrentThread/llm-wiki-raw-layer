# -*- coding: utf-8 -*-
"""The lint and progress answers: on the toy folder their counts are those lint_structural.py --json and
ingest_runner.py --dry-run print; what a log of killed, failed and running calls reads as; files that are missing, cut
off or replaced meanwhile; and that no name leaves the state folder."""
import collections
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.wikiview import fixtures
from wikiview import status, vault

import digest_runner
import ingest_runner as runner
import lint_structural

CALL = {"kind": "batch", "outcome": "ok", "files": 2, "done": 2, "restored": [], "restored_pages": 0, "cost_usd": 0.25,
        "seconds": 60}


def printed(main, *argv):
    """The JSON a command prints."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch("sys.argv", ["", *map(str, argv)]):
        main()
    return json.loads(out.getvalue())


class Status(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.make(self.enterContext(tempfile.TemporaryDirectory(prefix="llmw-status-")))
        self.site = SimpleNamespace(data=self.data, vault=lambda name: vault.load(name, self.data))

    def ask(self, handler, name="second-brain"):
        code, answer = status.ROUTES["GET", handler](self.site, {"vault": name}, None)
        self.assertEqual(code, 200)
        return json.loads(json.dumps(answer))

    def runs(self, *records, held=False):
        """The runs of a run.log that holds these records."""
        log = self.data / "jobs/ingest/run.log"
        log.write_text("".join(json.dumps({"time": f"2026-12-01T03:{i:02d}:00", **r}, ensure_ascii=False) + "\n"
                               for i, r in enumerate(records)), encoding="utf-8")
        lock = runner.locked(log.with_name("ingest.lock")) if held else contextlib.nullcontext()
        with lock:
            return self.ask("/api/progress")["ingest"]["runs"]

    def test_counts_are_those_the_scripts_print(self):
        self.agree()
        (self.data / "second-brain/raw/sources/gdrive/읽지 못한 문서 (0f0f0f0f).md").unlink()   # state.json keeps it
        self.agree()

    def agree(self):
        for name, state in vault.STATES.items():
            with self.subTest(name):
                root = self.data / name
                lint = printed(lint_structural.main, "--project", root, "--json")
                answer = self.ask("/api/lint", name)
                self.assertEqual(answer, {k: lint[k] for k in ("pages", "findings")})
                self.assertEqual(collections.Counter(f["type"] for f in answer["findings"]), lint["counts"])
                dry = printed(runner.main, "--vault", root, "--state", self.data / "jobs" / state, "--dry-run")
                found = self.ask("/api/progress", name)["ingest"]
                self.assertEqual(found["statuses"], {
                    "done": dry["done"], "pending": dry["pending_files"], "failed": len(dry["failed"]),
                    "oversize": dry["oversize"]["files"] - dry["oversize"]["files_done"]})
                self.assertEqual(found["parts"], {"files": dry["oversize"]["files"], "total": dry["oversize"]["parts"],
                                                  "done": dry["oversize"]["parts_done"]})

    def test_runs_of_the_toy_log(self):
        first, second, third = self.ask("/api/progress")["ingest"]["runs"]
        self.assertEqual(first, {"time": "2026-11-20T03:04:05", "end": "ended", "error": "", "calls": 1,
                                 "outcomes": {"ok": 1}, "done": 2, "parts": 0, "cost_usd": 0.31, "seconds": 58,
                                 "restored": 0})
        self.assertEqual(second, {"time": "2026-11-21T03:20:00", "end": "ended", "error": "", "calls": 2,
                                  "outcomes": {"ok": 1, "error": 1}, "done": 0, "parts": 1, "cost_usd": 0.62,
                                  "seconds": 116, "restored": 1})
        self.assertEqual((third["end"], third["error"], third["calls"]), ("error", "OSError", 0))

    def test_a_killed_run_ends_where_the_next_one_begins(self):
        killed, recover = {**CALL, "cost_usd": None}, {"kind": "recover", "restored": ["log.md"], "restored_pages": 2}
        run = {"kind": "run", "ran": 1}

        def seen(*records, **kw):
            return [(r["end"], r["calls"], r["cost_usd"], r["restored"]) for r in self.runs(*records, **kw)]
        self.assertEqual(seen(killed, recover, CALL, run), [("recovered", 1, 0, 3), ("ended", 1, .25, 0)])
        self.assertEqual(seen(killed, CALL, run), [("killed", 1, 0, 0), ("ended", 1, .25, 0)])  # between two calls
        self.assertEqual(seen(run, CALL, CALL), [("killed", 2, .5, 0)])     # the first run's call rolled out of the log
        self.assertEqual(seen(recover, CALL, held=True), [("recovered", 0, 0, 3), ("running", 1, .25, 0)])

    def test_running_and_idle(self):
        self.assertIs(self.ask("/api/progress")["held"], False)
        last = self.runs(CALL, {**CALL, "outcome": "error", "seconds": 7}, held=True)[-1]["last"]
        self.assertEqual(last, {"time": "2026-12-01T03:01:00", "outcome": "error", "seconds": 7, "cost_usd": 0.25})
        with runner.locked(self.data / "jobs/ingest/ingest.lock"):
            self.assertIs(self.ask("/api/progress")["held"], True)
            self.assertIs(self.ask("/api/progress", "dev-brain")["held"], False)

    def test_a_killed_run_is_not_the_one_that_goes_now(self):
        """The two runners share the lock. The real ingest runner goes here, with calls that end in an error, after an
        ingest and a digest that were killed between two calls."""
        root, state, digest = self.data / "dev-brain", self.data / "jobs/ingest-dev", self.data / "jobs/digest"
        fixtures.write(root / "raw/sources/claudecode/긴 대화 (0a0a0a0a)/2026-12.md", "가" * runner.BATCH_CHARS)
        digest.mkdir()
        call = {**CALL, "time": "2026-12-01T03:00:00"}
        runner.log(state, call)
        runner.log(digest, {**call, "kind": "digest"})
        seen = []

        def look(*_):
            answer = self.ask("/api/progress", "dev-brain")
            newest = [answer[part]["runs"][-1] for part in ("ingest", "digest")]
            seen.append([(run["end"], "last" in run) for run in newest])
            return {"rc": 1, "json": None, "stderr": "", "timeout": False}
        with runner.locked(state / "ingest.lock"):
            runner.run(root, state, (), 2, runner.OVERSIZE, False, look)
        runner.log(digest, {**call, "kind": "digest"})
        with runner.locked(state / "ingest.lock"):
            look()
        killed, running = ("killed", False), ("running", True)
        self.assertEqual(seen, [[killed, killed], [running, killed], [("ended", False), running]])

    def test_the_last_runs_only(self):
        runs = self.runs(*({"kind": "run", "ran": 0} for _ in range(20)))
        self.assertEqual([r["time"][14:16] for r in runs], [f"{i:02d}" for i in range(6, 20)])

    def test_lines_that_are_no_record(self):
        log = self.data / "jobs/ingest/run.log"
        whole = self.ask("/api/progress")
        with log.open("a", encoding="utf-8") as fh:
            fh.write('{"kind": "run", "ran": 0, "time": "2026-11-2')
        self.assertEqual(self.ask("/api/progress"), whole)
        # a line separator that JSON leaves alone inside a string does not end a line of the log
        self.assertEqual(len(self.runs({**CALL, "result": "a\u2028b\x85c"}, {"kind": "run", "ran": 1})), 1)

    def test_no_file_yet(self):
        for name in ("state.json", "run.log"):
            (self.data / "jobs/ingest" / name).unlink()
        self.assertEqual(self.ask("/api/progress"), {"held": False, "ingest": {
            "statuses": {"done": 0, "pending": 0, "oversize": 0, "failed": 0},
            "parts": {"files": 0, "total": 0, "done": 0}, "runs": []}})

    def test_state_replaced_while_it_is_read(self):
        """The one moment of the runner's os.replace is waited out; and the file is opened again only when it changed,
        since an open one makes that os.replace fail."""
        state, real, opened = self.data / "jobs/ingest/state.json", Path.open, []

        def look(path, *args, **kwargs):
            if path == state:
                opened.append(path)
                if len(opened) == 1:
                    raise PermissionError(13, "in use")
            return real(path, *args, **kwargs)
        with mock.patch.object(Path, "open", look), mock.patch("time.sleep"):
            before = self.ask("/api/progress")["ingest"]["statuses"]
            self.ask("/api/progress")
            self.assertEqual(len(opened), 2)
            s = runner.load_state(state.parent)
            s["files"][fixtures.GUIDE]["status"] = "failed"
            runner.save_state(state.parent, s)
            after = self.ask("/api/progress")["ingest"]["statuses"]
        self.assertEqual((after["done"], after["failed"]), (before["done"] - 1, before["failed"] + 1))

    def test_digests_are_dev_brains(self):
        digest = self.data / "jobs/digest"
        self.assertNotIn("digest", self.ask("/api/progress", "dev-brain"))
        digest.mkdir()
        runner.save_state(digest, {"v": 1, "digests": {
            "책장-도구|2026-11": {"status": "done", "parts": 3, "parts_done": 3}, "책장-도구|2026-12": {"status": "pending"}}})
        self.assertEqual(sorted(digest_runner.load_state(digest)["digests"]), ["책장-도구|2026-11", "책장-도구|2026-12"])
        for rec in ({"kind": "digest", "keys": ["책장-도구|2026-11"], "part": "3/3", "part_done": 1, "outcome": "error",
                     "done": 1, "restored": [], "outside_writes_undone": 2, "cost_usd": 0.5, "seconds": 9},
                    {"kind": "run", "ran": 1, "digests_done": 1}):
            runner.log(digest, {"time": "2026-12-01T04:00:00", **rec})
        found = self.ask("/api/progress", "dev-brain")["digest"]
        self.assertEqual(found["statuses"], {"done": 1, "pending": 1, "oversize": 0, "failed": 0})
        self.assertEqual(found["parts"], {"files": 1, "total": 3, "done": 3})
        self.assertEqual([(r["done"], r["parts"], r["restored"]) for r in found["runs"]], [(1, 1, 2)])
        self.assertNotIn("digest", self.ask("/api/progress"))

    def test_no_name_leaves_the_state_folder(self):
        trace = ("Traceback (most recent call last):\n  File \"C:\\x.py\", line 1, in run\n    f()\n    ~^^\n"
                 "subprocess.TimeoutExpired: 비밀 방\nsecond: 비밀 줄\n")
        self.runs({**CALL, "not_done": ["kakaotalk/비밀 방/2026-10.md"], "result": "비밀", "part": "1/2"},
                  {"kind": "run", "status": "error", "traceback": trace})
        answer = self.ask("/api/progress")
        self.assertEqual(answer["ingest"]["runs"][-1]["error"], "subprocess.TimeoutExpired")
        text = json.dumps(answer, ensure_ascii=False)
        self.assertTrue(text.isascii(), text)
        for rel in runner.load_state(self.data / "jobs/ingest")["files"]:
            self.assertNotIn(rel.split("/")[0], text)

    def test_lint_is_kept_until_a_page_changes(self):
        with mock.patch.object(lint_structural, "lint", wraps=lint_structural.lint) as lint:
            before = self.ask("/api/lint")
            self.assertEqual(self.ask("/api/lint"), before)
            self.assertEqual(lint.call_count, 1)
            fixtures.write(self.data / "second-brain/wiki/concepts/새-쪽.md", "[[어디에도-없는-쪽]]\n")
            after = self.ask("/api/lint")
        self.assertEqual(after["pages"], before["pages"] + 1)
        self.assertIn("어디에도-없는-쪽", [f.get("brokenTarget") for f in after["findings"]])

    def test_no_such_vault(self):
        for path in ("/api/lint", "/api/progress"):
            for query in ({"vault": "jobs"}, {}):
                with self.assertRaises(LookupError):
                    status.ROUTES["GET", path](self.site, query, None)


if __name__ == "__main__":
    unittest.main()
